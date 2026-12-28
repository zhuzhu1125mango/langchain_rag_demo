"""P1-01a 隔离 PostgreSQL 真实往返数据验收（独占隔离库夹具，review-835f4dd P0）。

仅当环境变量 `P1_TEST_PG_ADMIN_URL`（指向本机一次性 PostgreSQL 的管理库，例如
`postgresql+psycopg2://tester:pw@127.0.0.1:55432/postgres`）存在时运行：夹具用它在
回环实例上创建随机命名的独占空库并在结束时只删除该库；绝不清空传入数据库已有的
public schema、也绝不删除非自己创建的数据库。未配置或账号无 CREATEDB 权限时跳过。

验证：
1. 旧基线（a9b8c7d6e5f4）升级到 b1c2d3e4f5a6：最小索引回填正确、response_body 列移除、
   幂等表不含任何合成正文标记；降级只恢复空列并保留最小索引；再次升级映射不变；
2. 真实数据语义：活动重放 200 自洽、待清理重放 202 最小无正文、旧创建重放 404 不泄正文、
   冲突重放 409 含最新版本；
3. 保护性拒绝：非空库（哨兵表保留）、双连接不一致、非隔离名/远端/非 PostgreSQL、
   无 CREATEDB 权限跳过，且任一拒绝都发生在任何 DDL 之前。
"""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from src.models import PersonalNoteIdempotency
from src.services import personal_notes_service as svc
from tests import pg_isolation
from tests.pg_isolation import (
    IsolatedDatabase,
    IsolationError,
    IsolationUnavailable,
    assert_database_empty,
    create_isolated_database,
    drop_isolated_database,
    resolve_isolated_database,
    validate_isolated_pair,
    verify_live_pair,
)

ADMIN_URL = os.getenv("P1_TEST_PG_ADMIN_URL", "")
pytestmark = pytest.mark.skipif(
    not ADMIN_URL,
    reason="需要隔离 PostgreSQL 管理库：P1_TEST_PG_ADMIN_URL（夹具创建并销毁独占随机空库）",
)

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MARKER = "private_test_marker_p1_01a"


class _AsyncFacade:
    def __init__(self, session: Session):
        self._session = session

    async def execute(self, statement, *args, **kwargs):
        return self._session.execute(statement, *args, **kwargs)

    async def scalar(self, statement, *args, **kwargs):
        return self._session.scalar(statement, *args, **kwargs)

    def add(self, instance):
        self._session.add(instance)

    def add_all(self, instances):
        self._session.add_all(list(instances))

    async def flush(self):
        self._session.flush()

    async def commit(self):
        self._session.commit()

    async def rollback(self):
        self._session.rollback()

    async def refresh(self, instance):
        self._session.refresh(instance)

    async def delete(self, instance):
        self._session.delete(instance)


def _alembic_cfg(async_url: str) -> Config:
    os.environ["ALEMBIC_DATABASE_URL"] = async_url
    cfg = Config(os.path.join(BACKEND_ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(BACKEND_ROOT, "alembic"))
    return cfg


@pytest.fixture
def isolated_db():
    try:
        db = resolve_isolated_database()
    except IsolationUnavailable as exc:
        pytest.skip(str(exc))
    try:
        yield db
    finally:
        if db.created:
            drop_isolated_database(db)


def _seed_legacy(engine) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO personal_notes
                  (id, user_id, space_key, current_revision, current_event_time, current_timezone,
                   delete_state, cleanup_attempts, create_request_id)
                VALUES
                  ('note-active', 'user-1', 'personal', 2, now(), 'Asia/Shanghai', 'active', 0, 'seed-c'),
                  ('note-deleted', 'user-1', 'personal', 1, now(), 'Asia/Shanghai', 'pending_cleanup', 0, 'seed-d')
                """
            )
        )
        conn.execute(text("UPDATE personal_notes SET deleted_at = now() WHERE id = 'note-deleted'"))
        conn.execute(
            text(
                """
                INSERT INTO personal_note_revisions
                  (id, note_id, user_id, version, parent_version, title, body, event_time, timezone, tags, source)
                VALUES
                  ('rev-1', 'note-active', 'user-1', 1, NULL, '旧标题', :marker, now(), 'Asia/Shanghai', '[]'::jsonb, 'create'),
                  ('rev-2', 'note-active', 'user-1', 2, 1, '新标题', '第二版正文', now(), 'Asia/Shanghai', '[]'::jsonb, 'edit'),
                  ('rev-d1', 'note-deleted', 'user-1', 1, NULL, NULL, :marker, now(), 'Asia/Shanghai', '[]'::jsonb, 'create')
                """
            ),
            {"marker": MARKER},
        )
        rows = [
            ("idc", "create", "new", 201, '{"note":{"id":"note-active"},"revision":{"version":1,"body":"%s"}}' % MARKER),
            ("idu", "update", "note-active", 200, '{"note":{"id":"note-active"},"revision":{"version":2}}'),
            ("idd", "delete", "note-deleted", 202, '{"note_id":"note-deleted"}'),
            ("idf", "update", "note-active", 409, '{"code":"version_conflict","current_version":2}'),
            ("idcd", "create", "new", 201, '{"note":{"id":"note-deleted"},"revision":{"version":1,"body":"%s"}}' % MARKER),
        ]
        for req, op, target, status, body in rows:
            conn.execute(
                text(
                    """
                    INSERT INTO personal_note_idempotency
                      (id, user_id, client_request_id, operation, target_id, request_digest, status_code, response_body)
                    VALUES (:id, 'user-1', :req, :op, :target, :digest, :status, CAST(:body AS jsonb))
                    """
                ),
                {
                    "id": req,
                    "req": req,
                    "op": op,
                    "target": target,
                    "digest": f"digest-{req}",
                    "status": status,
                    "body": body,
                },
            )


def _idem_rows(engine):
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT client_request_id, note_id, revision_version, error_code FROM personal_note_idempotency "
                "ORDER BY client_request_id"
            )
        ).all()
    return {r[0]: (r[1], r[2], r[3]) for r in rows}


def _column_names(engine, table: str):
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = :t"
            ),
            {"t": table},
        ).all()
    return {r[0] for r in rows}


def _marker_hits(engine) -> int:
    with engine.connect() as conn:
        return int(
            conn.execute(
                text(
                    "SELECT count(*) FROM personal_note_idempotency i "
                    "WHERE to_jsonb(i)::text LIKE :like"
                ),
                {"like": f"%{MARKER}%"},
            ).scalar_one()
        )


def _admin_sync_engine():
    admin = os.getenv("P1_TEST_PG_ADMIN_URL", "")
    if not admin:
        pytest.skip("需要 P1_TEST_PG_ADMIN_URL")
    url = make_url(admin).set(drivername=pg_isolation.SYNC_DRIVER)
    return create_engine(url, isolation_level="AUTOCOMMIT", pool_pre_ping=True)


def test_postgres_privacy_migration_roundtrip_semantics(isolated_db):
    engine = create_engine(isolated_db.sync_url)
    try:
        assert_database_empty(engine, isolated_db)
        cfg = _alembic_cfg(isolated_db.async_url)
        command.upgrade(cfg, "a9b8c7d6e5f4")
        _seed_legacy(engine)
        assert "response_body" in _column_names(engine, "personal_note_idempotency")

        # 1. 首次升级
        command.upgrade(cfg, "b1c2d3e4f5a6")
        assert "response_body" not in _column_names(engine, "personal_note_idempotency")
        assert "cleanup_last_attempt_at" in _column_names(engine, "personal_notes")
        expected = {
            "idc": ("note-active", 1, None),
            "idu": ("note-active", 2, None),
            "idd": ("note-deleted", None, None),
            "idf": ("note-active", 2, "version_conflict"),
            "idcd": ("note-deleted", 1, None),
        }
        assert _idem_rows(engine) == expected
        assert _marker_hits(engine) == 0

        # 2. 降级：仅空 response_body；最小索引保留；无敏感内容恢复
        command.downgrade(cfg, "a9b8c7d6e5f4")
        cols = _column_names(engine, "personal_note_idempotency")
        assert "response_body" in cols
        assert {"note_id", "revision_version", "error_code"} <= cols
        assert "cleanup_last_attempt_at" not in _column_names(engine, "personal_notes")
        with engine.connect() as conn:
            non_null = conn.execute(
                text("SELECT count(response_body) FROM personal_note_idempotency")
            ).scalar_one()
        assert int(non_null) == 0
        assert _idem_rows(engine) == expected
        assert _marker_hits(engine) == 0

        # 3. 再次升级：最小索引不丢失
        command.upgrade(cfg, "b1c2d3e4f5a6")
        assert "response_body" not in _column_names(engine, "personal_note_idempotency")
        assert _idem_rows(engine) == expected
        assert _marker_hits(engine) == 0

        # 4. 真实数据语义（直接调用服务层，使用升级后的真实结构）
        with Session(engine) as session:
            facade = _AsyncFacade(session)

            def record(req: str) -> PersonalNoteIdempotency:
                row = (
                    session.query(PersonalNoteIdempotency)
                    .filter(PersonalNoteIdempotency.client_request_id == req)
                    .one()
                )
                session.expunge(row)
                return row

            # 活动重放（v2 == 当前版本）：200 且版本自洽
            rec_u = record("idu")
            res = asyncio.run(
                svc._replay_or_conflict(facade, "user-1", rec_u, "update", "note-active", rec_u.request_digest)
            )
            assert res.status_code == 200 and res.replay is True
            assert res.body["note"]["current_version"] == 2
            assert res.body["revision"]["version"] == 2
            assert res.body["revision"]["body"] == "第二版正文"

            # 旧创建请求指向已待清理记录：404 且不回传合成正文
            rec_cd = record("idcd")
            with pytest.raises(svc.PersonalNotesError) as exc_cd:
                asyncio.run(
                    svc._replay_or_conflict(facade, "user-1", rec_cd, "create", "new", rec_cd.request_digest)
                )
            assert exc_cd.value.status_code == 404
            assert MARKER not in str(exc_cd.value.extra) and MARKER not in exc_cd.value.message

            # 删除重放：202 最小状态体，不含标题/标签/正文
            rec_d = record("idd")
            res_d = asyncio.run(
                svc._replay_or_conflict(facade, "user-1", rec_d, "delete", "note-deleted", rec_d.request_digest)
            )
            assert res_d.status_code == 202
            assert res_d.body["delete_state"] == "pending_cleanup"
            assert not ({"title", "body", "tags", "revision"} & set(res_d.body.keys()))
            assert MARKER not in str(res_d.body)

            # 冲突重放：409 version_conflict 且当前版本来自主表（2）
            rec_f = record("idf")
            with pytest.raises(svc.PersonalNotesError) as exc_f:
                asyncio.run(
                    svc._replay_or_conflict(facade, "user-1", rec_f, "update", "note-active", rec_f.request_digest)
                )
            assert exc_f.value.status_code == 409
            assert exc_f.value.code == "version_conflict"
            assert exc_f.value.extra.get("current_version") == 2
            assert MARKER not in str(exc_f.value.extra)
        assert _marker_hits(engine) == 0
    finally:
        engine.dispose()


def test_non_empty_database_is_refused_before_any_ddl_and_keeps_sentinel(isolated_db):
    engine = create_engine(isolated_db.sync_url)
    try:
        assert_database_empty(engine, isolated_db)
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE sentinel_keep (id int PRIMARY KEY, payload text NOT NULL)"))
            conn.execute(text("INSERT INTO sentinel_keep (id, payload) VALUES (1, '必须保留')"))

        with pytest.raises(IsolationError, match="初始不为空"):
            assert_database_empty(engine, isolated_db)
        with pytest.raises(IsolationError, match="初始不为空"):
            verify_live_pair(isolated_db, require_empty=True)

        # 拒绝后哨兵表与数据原样保留，证明未执行任何清理/DDL
        with engine.connect() as conn:
            assert conn.execute(text("SELECT payload FROM sentinel_keep WHERE id = 1")).scalar_one() == "必须保留"
    finally:
        engine.dispose()


def test_mismatched_connections_are_refused(isolated_db, monkeypatch):
    sync, async_ = isolated_db.sync_url, isolated_db.async_url
    # 同步/异步 URL 指向不同库名
    with pytest.raises(IsolationError):
        validate_isolated_pair(sync, async_.replace(isolated_db.name, isolated_db.name + "_other"))
    # 同库名不同端口（不同实例）
    port = make_url(async_).port or 5432
    other_port = async_.replace(f":{port}", f":{port + 1}")
    if other_port != async_:
        with pytest.raises(IsolationError):
            validate_isolated_pair(sync, other_port)
    # 非隔离前缀名 / 远端主机 / 非 PostgreSQL
    with pytest.raises(IsolationError):
        validate_isolated_pair(sync.replace(isolated_db.name, "postgres"), async_.replace(isolated_db.name, "postgres"))
    with pytest.raises(IsolationError):
        validate_isolated_pair(sync.replace("127.0.0.1", "10.0.0.5"), async_.replace("127.0.0.1", "10.0.0.5"))
    with pytest.raises(IsolationError):
        validate_isolated_pair("sqlite:///tmp.db", "sqlite:///tmp.db")
    # 未配置环境不自动降级
    with pytest.raises(IsolationUnavailable):
        resolve_isolated_database({})

    # 运行时双连接不一致：同步指向夹具库、异步指向另一个真实隔离库
    if not os.getenv("P1_TEST_PG_ADMIN_URL"):
        pytest.skip("需要 P1_TEST_PG_ADMIN_URL 创建第二个隔离库验证运行时不一致")
    other = create_isolated_database(os.environ["P1_TEST_PG_ADMIN_URL"])
    try:
        mismatch = IsolatedDatabase(
            name=isolated_db.name,
            token=isolated_db.token,
            admin_url=isolated_db.admin_url,
            sync_url=isolated_db.sync_url,
            async_url=other.async_url,
            created=isolated_db.created,
        )

        def _skip_url_check(*_args, **_kwargs):
            return mismatch.name, mismatch.token

        monkeypatch.setattr(pg_isolation, "validate_isolated_pair", _skip_url_check)
        with pytest.raises(IsolationError, match="未落在同一隔离库"):
            verify_live_pair(mismatch, require_empty=True)
    finally:
        drop_isolated_database(other)


def test_foreign_database_is_never_dropped_and_direct_mode_is_unsupported(isolated_db):
    # created=False 的句柄（非夹具创建）即使 URL 命中真实库也不会执行删除
    foreign = IsolatedDatabase(
        name=isolated_db.name,
        token=isolated_db.token,
        admin_url=isolated_db.admin_url,
        sync_url=isolated_db.sync_url,
        async_url=isolated_db.async_url,
        created=False,
    )
    drop_isolated_database(foreign)
    # 未配置管理库时不接受一对 URL 直接运行，避免清理/污染传入库
    with pytest.raises(IsolationUnavailable):
        resolve_isolated_database(
            {"P1_TEST_PG_SYNC_URL": isolated_db.sync_url, "P1_TEST_PG_ASYNC_URL": isolated_db.async_url}
        )
    engine = create_engine(isolated_db.sync_url)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SELECT current_database()")).scalar_one() == isolated_db.name
    finally:
        engine.dispose()


def test_unauthorized_role_is_skipped_without_creating_database():
    admin = os.getenv("P1_TEST_PG_ADMIN_URL", "")
    if not admin:
        pytest.skip("需要 P1_TEST_PG_ADMIN_URL 验证无 CREATEDB 权限跳过")
    role = f"p1_nocreatedb_{uuid.uuid4().hex[:10]}"
    password = f"P1pw-{uuid.uuid4().hex[:10]}"
    admin_engine = _admin_sync_engine()
    try:
        try:
            with admin_engine.connect() as conn:
                conn.execute(text(f'CREATE ROLE "{role}" LOGIN PASSWORD \'{password}\''))
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"当前管理账号无法创建受限角色：{exc}")

        def _count_isolated() -> int:
            with admin_engine.connect() as conn:
                return int(
                    conn.execute(text("SELECT count(*) FROM pg_database WHERE datname LIKE 'p1_isolated_%'")).scalar_one()
                )

        before = _count_isolated()
        base = make_url(admin)
        restricted = base.set(drivername=pg_isolation.SYNC_DRIVER, username=role, password=password, database="postgres")
        with pytest.raises(IsolationUnavailable, match="无权创建|无法创建|无法连接"):
            create_isolated_database(restricted.render_as_string(hide_password=False))
        assert _count_isolated() == before
    finally:
        try:
            with admin_engine.connect() as conn:
                conn.execute(text(f'DROP ROLE IF EXISTS "{role}"'))
        finally:
            admin_engine.dispose()
