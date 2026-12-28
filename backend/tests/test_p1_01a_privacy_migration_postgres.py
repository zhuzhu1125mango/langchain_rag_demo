"""P1-01a 隔离 PostgreSQL 真实往返数据验收（需要显式提供隔离测试库）。

仅当环境变量 P1_TEST_PG_ASYNC_URL / P1_TEST_PG_SYNC_URL 指向**一次性隔离数据库**时运行，
不对生产库/开发库运行。验证：
1. 旧基线（a9b8c7d6e5f4）升级到 b1c2d3e4f5a6：创建/修改/删除/冲突行的最小索引回填正确，
   response_body 列被移除且幂等表不含任何合成正文标记；
2. 降级回 a9b8c7d6e5f4：只恢复空 response_body，不恢复敏感内容；保留非敏感最小索引；
3. 再次升级：最小索引不丢失（创建/修改/删除/冲突映射保持）；
4. 真实数据语义：活动重放 200 自洽、待清理重放 202 最小无正文、旧创建重放 404 不泄正文、
   冲突重放 409 含最新版本。
"""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from src.models import PersonalNoteIdempotency
from src.services import personal_notes_service as svc

PG_ASYNC_URL = os.getenv("P1_TEST_PG_ASYNC_URL", "")
PG_SYNC_URL = os.getenv("P1_TEST_PG_SYNC_URL", "")
pytestmark = pytest.mark.skipif(
    not (PG_ASYNC_URL and PG_SYNC_URL),
    reason="需要隔离 PostgreSQL 测试库（P1_TEST_PG_ASYNC_URL / P1_TEST_PG_SYNC_URL）",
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


def _alembic_cfg() -> Config:
    os.environ["ALEMBIC_DATABASE_URL"] = PG_ASYNC_URL
    cfg = Config(os.path.join(BACKEND_ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(BACKEND_ROOT, "alembic"))
    return cfg


def _reset_schema(engine) -> None:
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))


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


def test_postgres_privacy_migration_roundtrip_semantics():
    engine = create_engine(PG_SYNC_URL)
    try:
        _reset_schema(engine)
        cfg = _alembic_cfg()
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
