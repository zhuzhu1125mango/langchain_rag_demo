"""P1 个人随笔隐私整改回归（P0 幂等不落敏感响应 / P0 整账号导出权限 / P1 待清理闭环）。

覆盖：
- 创建/修改幂等记录仅保存最小去重索引，任何表都不含正文/标题/标签；
- 活动状态按记录修订重建响应；软删除、彻底删除、后台清理后旧创建/修改请求不返回正文也不重建记录；
- 版本冲突重放与并发重试（唯一约束回放路径）保持语义且不存敏感内容；
- 整账号导出与个人随笔共用个人 JWT 身份门槛（JWT/用户 API Key/全局 API Key/匿名/管理员/跨账号矩阵）；
- 待清理任务持久化、失败退避重试、重启恢复、与手动彻底删除并发及真实 API 轮询最终状态；
- 账号注销清理全部个人随笔数据且无敏感残留。
"""

from __future__ import annotations

import asyncio
import hashlib
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from src.api.auth import router as auth_router
from src.api.personal_notes import router as personal_notes_router
from src.auth import CurrentUser, create_access_token, get_current_user
from src.config import settings
from src.database import Base, get_db
import src.models as _models  # noqa: F401
from src.models import (
    PersonalNote,
    PersonalNoteIdempotency,
    PersonalNoteRevision,
    PersonalTag,
    User,
    UserApiKey,
)
from src.services import account_service
from src.services import personal_notes_service as svc


@compiles(JSONB, "sqlite")
def _compile_jsonb_for_sqlite(type_, compiler, **kw):  # pragma: no cover - 方言适配
    return "JSON"


MARKER = "私密标记-不能落幂等表"
MARKER2 = "第二版私密标记-同样不能残留"


class _AsyncFacade:
    """同步 SQLite Session 的异步外观（与生产 AsyncSession 接口子集一致）。"""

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

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _Maker:
    """把单会话 facade 包装成 `async with session_factory()` 外观。"""

    def __init__(self, facade: _AsyncFacade):
        self._facade = facade

    def __call__(self):
        return self

    async def __aenter__(self):
        return self._facade

    async def __aexit__(self, *args):
        return False


def _build_env(engine, session: Session, user_a: str, user_b: str, user_admin: str, prefix: str = ""):
    session.add_all(
        [
            User(id=uuid.UUID(user_a), username=f"{prefix}privacy_a", password_hash="x"),
            User(id=uuid.UUID(user_b), username=f"{prefix}privacy_b", password_hash="x"),
            User(
                id=uuid.UUID(user_admin),
                username=f"{prefix}privacy_admin",
                password_hash="x",
                is_admin=True,
            ),
        ]
    )
    session.commit()
    facade = _AsyncFacade(session)
    return {
        "engine": engine,
        "session": session,
        "db": facade,
        "factory": _Maker(facade),
        "user_a": user_a,
        "user_b": user_b,
        "user_admin": user_admin,
    }


def _new_engine(url: str = "sqlite://"):
    kwargs: Dict[str, Any] = {}
    if url == "sqlite://":
        kwargs = {
            "connect_args": {"check_same_thread": False},
            "poolclass": StaticPool,
        }
    engine = create_engine(url, **kwargs)

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fk(dbapi_connection, _connection_record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    return engine


@pytest.fixture()
def env():
    engine = _new_engine()
    user_a, user_b, user_admin = (str(uuid.uuid4()) for _ in range(3))
    session = Session(engine)
    data = _build_env(engine, session, user_a, user_b, user_admin)
    try:
        yield data
    finally:
        session.close()
        engine.dispose()


def _api(env, user_id: str | None = None, *, auth_method: str = "jwt", is_authenticated: bool = True):
    app = FastAPI()
    app.include_router(personal_notes_router, prefix="/api")
    holder = {
        "user": CurrentUser(
            user_id=user_id if user_id is not None else env["user_a"],
            is_authenticated=is_authenticated,
            auth_method=auth_method,
        )
    }
    app.dependency_overrides[get_db] = lambda: env["db"]
    app.dependency_overrides[get_current_user] = lambda: holder["user"]
    return TestClient(app), holder


def _create_payload(request_id: str = "req-001", **overrides: Any) -> Dict[str, Any]:
    payload = {
        "client_request_id": request_id,
        "title": "标题也敏感-隐私标题",
        "body": MARKER,
        "event_time": "2026-12-27T23:40:00+08:00",
        "timezone": "Asia/Shanghai",
        "tags": ["敏感标签甲", "敏感标签乙"],
    }
    payload.update(overrides)
    return payload


def _delete(client: TestClient, url: str, **kwargs: Any):
    return client.request("DELETE", url, **kwargs)


def _rows(session: Session, model: Any) -> List[Any]:
    return list(session.execute(select(model)).scalars().all())


def _assert_no_sensitive_in_personal_tables(session: Session, *markers: str, models=None) -> None:
    checked = models or (PersonalNote, PersonalNoteRevision, PersonalTag, PersonalNoteIdempotency)
    for model in checked:
        for row in _rows(session, model):
            for column in model.__table__.columns:
                value = getattr(row, column.name)
                text = str(value)
                for marker in markers:
                    assert marker not in text, (model.__name__, column.name, text)


def _poll_api_until_gone(client: TestClient, note_id: str, *, rounds: int = 60):
    """通过真实 HTTP API 轮询删除状态，直到彻底清理为 404（不手调内部清理函数）。"""
    detail = None
    for _ in range(rounds):
        detail = client.get(f"/api/personal/notes/{note_id}")
        if detail.status_code == 404:
            return detail
        time.sleep(0.01)
    raise AssertionError(f"待清理随笔在轮询后仍未彻底清理: {detail.status_code if detail else None}")


def test_idempotency_rows_store_only_minimal_index(env):
    client, _ = _api(env)
    session = env["session"]
    created = client.post("/api/personal/notes", json=_create_payload("req-min-1"))
    assert created.status_code == 201
    note_id = created.json()["note"]["id"]
    updated = client.patch(
        f"/api/personal/notes/{note_id}",
        json={
            "client_request_id": "req-min-2",
            "expected_version": 1,
            "body": MARKER2,
            "title": "新敏感标题",
            "tags": ["新敏感标签"],
        },
    )
    assert updated.status_code == 200

    rows = _rows(session, PersonalNoteIdempotency)
    assert len(rows) == 2
    by_req = {row.client_request_id: row for row in rows}
    assert by_req["req-min-1"].operation == "create"
    assert by_req["req-min-1"].target_id == "new"
    assert by_req["req-min-1"].note_id == note_id
    assert by_req["req-min-1"].revision_version == 1
    assert by_req["req-min-2"].operation == "update"
    assert by_req["req-min-2"].note_id == note_id
    assert by_req["req-min-2"].revision_version == 2
    assert not hasattr(PersonalNoteIdempotency, "response_body")
    assert "response_body" not in {c.name for c in PersonalNoteIdempotency.__table__.columns}
    _assert_no_sensitive_in_personal_tables(
        session,
        MARKER,
        MARKER2,
        "标题也敏感",
        "新敏感标题",
        "敏感标签甲",
        "敏感标签乙",
        "新敏感标签",
        models=(PersonalNoteIdempotency,),
    )


def test_active_replay_rebuilds_recorded_revision_from_main_tables(env):
    client, _ = _api(env)
    first = client.post("/api/personal/notes", json=_create_payload("req-rb-1"))
    note_id = first.json()["note"]["id"]
    v2 = client.patch(
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-rb-2", "expected_version": 1, "body": MARKER2},
    )
    v3 = client.patch(
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-rb-3", "expected_version": 2, "body": "第三稿"},
    )
    assert v2.status_code == 200 and v3.status_code == 200

    # 旧请求重放时目标版本已不是当前版本（v3）：禁止返回「旧正文 + 新版本号」，
    # 统一返回 409 版本冲突并携带当前版本，避免客户端用旧正文覆盖新版本。
    replay_create = client.post("/api/personal/notes", json=_create_payload("req-rb-1"))
    assert replay_create.status_code == 409
    assert replay_create.headers.get("Idempotent-Replay") is None
    assert replay_create.json()["detail"]["code"] == "version_conflict"
    assert replay_create.json()["detail"]["current_version"] == 3
    assert MARKER not in replay_create.text and MARKER2 not in replay_create.text

    replay_update = client.patch(
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-rb-2", "expected_version": 1, "body": MARKER2},
    )
    assert replay_update.status_code == 409
    assert replay_update.json()["detail"]["current_version"] == 3
    assert MARKER2 not in replay_update.text
    # 当前版本自身的幂等重放仍返回 200 且响应自洽（revision.version == note.current_version）
    replay_latest = client.patch(
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-rb-3", "expected_version": 2, "body": "第三稿"},
    )
    assert replay_latest.status_code == 200
    assert replay_latest.headers.get("Idempotent-Replay") == "true"
    assert replay_latest.json()["note"]["current_version"] == 3
    assert replay_latest.json()["revision"]["version"] == 3
    assert env["session"].scalar(select(func.count()).select_from(PersonalNote)) == 1
    _assert_no_sensitive_in_personal_tables(env["session"], MARKER, MARKER2, models=(PersonalNoteIdempotency,))


def test_soft_delete_blocks_body_replay_and_worker_cleanup_closes_loop(env, monkeypatch):
    client, _ = _api(env)
    session = env["session"]
    created = client.post("/api/personal/notes", json=_create_payload("req-soft-1"))
    note_id = created.json()["note"]["id"]
    updated = client.patch(
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-soft-2", "expected_version": 1, "body": MARKER2},
    )
    assert updated.status_code == 200
    soft = _delete(
        client,
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-soft-del", "expected_version": 2},
    )
    assert soft.status_code == 202

    # 软删待清理：重放旧创建/修改不得返回任何正文，也不得重建记录
    replay_create = client.post("/api/personal/notes", json=_create_payload("req-soft-1"))
    replay_update = client.patch(
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-soft-2", "expected_version": 1, "body": MARKER2},
    )
    assert replay_create.status_code == 404
    assert replay_update.status_code == 404
    for resp in (replay_create, replay_update):
        assert MARKER not in resp.text and MARKER2 not in resp.text and "敏感" not in resp.text
    assert env["session"].scalar(select(func.count()).select_from(PersonalNote)) == 1
    assert client.get(f"/api/personal/notes/{note_id}").json()["delete_state"] == "pending_cleanup"
    _assert_no_sensitive_in_personal_tables(session, MARKER, MARKER2, "标题也敏感", models=(PersonalNoteIdempotency,))

    # 失败注入：第一次清理抛错（异常消息含敏感标记也不能写入失败记录）
    original_purge = svc.purge_pending_cleanup_note
    state = {"calls": 0}

    async def flaky_purge(db, *, user_id: str, note_id: str):
        state["calls"] += 1
        if state["calls"] == 1:
            raise RuntimeError(f"temporary failure {MARKER2}")
        return await original_purge(db, user_id=user_id, note_id=note_id)

    monkeypatch.setattr(svc, "purge_pending_cleanup_note", flaky_purge)
    now = datetime.now(timezone.utc)
    first_round = asyncio.run(svc.run_pending_cleanup_once(env["factory"], now=now))
    assert first_round["failed"] == 1 and first_round["purged"] == 0
    # API 仍可见删除状态，正文仍不可读
    detail = client.get(f"/api/personal/notes/{note_id}")
    assert detail.status_code == 200 and detail.json()["delete_state"] == "pending_cleanup"
    assert "body" not in detail.json() and MARKER not in detail.text
    stored = session.scalar(select(PersonalNote).where(PersonalNote.id == note_id))
    assert stored.delete_state == "pending_cleanup"
    assert stored.cleanup_attempts == 1
    assert stored.cleanup_last_error == "RuntimeError"  # 只记类别，不含异常消息
    assert stored.cleanup_last_attempt_at is not None
    _assert_no_sensitive_in_personal_tables(session, MARKER, MARKER2, models=(PersonalNoteIdempotency,))

    # 退避期内不重复尝试
    early = asyncio.run(svc.run_pending_cleanup_once(env["factory"], now=now + timedelta(seconds=1)))
    assert early["due"] == 0 and state["calls"] == 1
    # 退避期过后重试成功
    later = asyncio.run(svc.run_pending_cleanup_once(env["factory"], now=now + timedelta(minutes=1)))
    assert later["purged"] == 1 and state["calls"] == 2

    # API 轮询确认最终 404；旧请求重放仍 404 不返回正文、不重建
    gone = _poll_api_until_gone(client, note_id)
    assert gone.status_code == 404
    stored = session.scalar(select(PersonalNote).where(PersonalNote.id == note_id))
    assert stored.delete_state == "deleted" and stored.current_revision == 0
    assert stored.cleanup_last_error is None
    assert session.scalar(select(func.count()).select_from(PersonalNoteRevision)) == 0
    assert session.scalar(select(func.count()).select_from(PersonalTag)) == 0
    replay_create_after = client.post("/api/personal/notes", json=_create_payload("req-soft-1"))
    replay_update_after = client.patch(
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-soft-2", "expected_version": 1, "body": MARKER2},
    )
    assert replay_create_after.status_code == 404
    assert replay_update_after.status_code == 404
    assert client.post("/api/personal/notes", json=_create_payload("req-soft-1")).status_code == 404
    assert session.scalar(select(func.count()).select_from(PersonalNote)) == 1  # 旧创建请求未重建
    replay_delete = _delete(
        client,
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-soft-del", "expected_version": 2},
    )
    assert replay_delete.status_code == 200
    assert replay_delete.json()["delete_state"] == "deleted"
    assert replay_delete.json()["purged"] is True
    assert MARKER not in replay_delete.text and "body" not in replay_delete.json()
    _assert_no_sensitive_in_personal_tables(session, MARKER, MARKER2)


def test_permanent_delete_and_conflict_replays_never_leak_or_recreate(env):
    client, _ = _api(env)
    session = env["session"]
    created = client.post("/api/personal/notes", json=_create_payload("req-perm-1"))
    note_id = created.json()["note"]["id"]
    stale_payload = {
        "client_request_id": "req-perm-stale",
        "expected_version": 99,
        "body": "不会生效",
        "tags": ["敏感标签甲"],
    }
    stale = client.patch(f"/api/personal/notes/{note_id}", json=stale_payload)
    assert stale.status_code == 409
    stale_record = session.scalar(
        select(PersonalNoteIdempotency).where(
            PersonalNoteIdempotency.client_request_id == "req-perm-stale"
        )
    )
    assert stale_record.note_id == note_id
    assert stale_record.revision_version == 1
    assert stale_record.error_code == "version_conflict"
    _assert_no_sensitive_in_personal_tables(
        session, MARKER, "不会生效", "敏感标签甲", models=(PersonalNoteIdempotency,)
    )
    upd = client.patch(
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-perm-upd", "expected_version": 1, "body": "编辑后的敏感正文"},
    )
    assert upd.status_code == 200
    replay_stale = client.patch(f"/api/personal/notes/{note_id}", json=stale_payload)
    assert replay_stale.status_code == 409
    # 冲突重放回传主表最新版本（v2），而不是记录时点的旧版本
    assert replay_stale.json()["detail"]["current_version"] == 2

    perm = _delete(
        client,
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-perm-del", "expected_version": 2, "permanent": True},
    )
    assert perm.status_code == 200 and perm.json()["purged"] is True
    create_replay_after = client.post("/api/personal/notes", json=_create_payload("req-perm-1"))
    update_replay_after = client.patch(
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-perm-upd", "expected_version": 1, "body": "编辑后的敏感正文"},
    )
    assert create_replay_after.status_code == 404
    assert update_replay_after.status_code == 404
    # 历史冲突记录重放：可返回 409（不含正文），也绝不返回正文或重建记录
    stale_replay_after = client.patch(
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-perm-stale", "expected_version": 99, "body": "不会生效", "tags": ["敏感标签甲"]},
    )
    assert stale_replay_after.status_code in (404, 409)
    for repl in (create_replay_after, update_replay_after, stale_replay_after):
        assert MARKER not in repl.text and "编辑后的敏感正文" not in repl.text and "不会生效" not in repl.text
    replay_perm = _delete(
        client,
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-perm-del", "expected_version": 2, "permanent": True},
    )
    assert replay_perm.status_code == 200
    assert replay_perm.json()["delete_state"] == "deleted"
    assert MARKER not in replay_perm.text
    assert session.scalar(select(func.count()).select_from(PersonalNote)) == 1
    assert session.scalar(select(func.count()).select_from(PersonalNoteRevision)) == 0
    assert session.scalar(select(func.count()).select_from(PersonalTag)) == 0
    _assert_no_sensitive_in_personal_tables(session, MARKER, "不会生效", "敏感标签甲", "编辑后的敏感正文")


def test_cleanup_worker_recovers_after_restart_and_handles_race_with_permanent_delete(tmp_path):
    db_file = tmp_path / "privacy_restart.db"
    url = f"sqlite:///{db_file.as_posix()}"

    # 第一个“进程”：创建并软删除，留下持久化待清理队列
    engine1 = _new_engine(url)
    session1 = Session(engine1)
    user_a, user_b, user_admin = (str(uuid.uuid4()) for _ in range(3))
    env1 = _build_env(engine1, session1, user_a, user_b, user_admin)
    client1, _ = _api(env1)
    n1 = client1.post("/api/personal/notes", json=_create_payload("req-restart-1")).json()["note"]["id"]
    n2 = client1.post("/api/personal/notes", json=_create_payload("req-restart-2", body="并发彻底删除正文")).json()["note"]["id"]
    assert _delete(client1, f"/api/personal/notes/{n1}", json={"client_request_id": "d1"}).status_code == 202
    assert _delete(client1, f"/api/personal/notes/{n2}", json={"client_request_id": "d2"}).status_code == 202
    session1.close()
    engine1.dispose()

    # 第二个“进程”：重启后从数据库扫描恢复，并验证手动彻底删除与清理并发
    engine2 = _new_engine(url)
    session2 = Session(engine2)
    facade2 = _AsyncFacade(session2)
    env2 = {
        "engine": engine2,
        "session": session2,
        "db": facade2,
        "factory": _Maker(facade2),
        "user_a": user_a,
        "user_b": user_b,
        "user_admin": user_admin,
    }
    client2, _ = _api(env2)
    # 注意：重启后的 service 不依赖进程内状态，直接按持久化 delete_state 恢复
    perm = _delete(
        client2,
        f"/api/personal/notes/{n2}",
        json={"client_request_id": "perm-race", "permanent": True},
    )
    assert perm.status_code == 200
    now = datetime.now(timezone.utc)
    result = asyncio.run(svc.run_pending_cleanup_once(env2["factory"], now=now))
    assert result["purged"] == 1
    # 真实 API 轮询确认两者都到最终 404
    assert _poll_api_until_gone(client2, n1).status_code == 404
    assert _poll_api_until_gone(client2, n2).status_code == 404
    remaining = _rows(session2, PersonalNote)
    states = {row.id: row.delete_state for row in remaining}
    assert states[n1] == "deleted" and states[n2] == "deleted"
    assert session2.scalar(select(func.count()).select_from(PersonalNoteRevision)) == 0
    _assert_no_sensitive_in_personal_tables(session2, MARKER, "并发彻底删除正文")
    session2.close()
    engine2.dispose()


def test_periodic_cleanup_loop_runs_and_stops():
    async def _run():
        calls = {"n": 0}

        class _EmptyFactory:
            def __call__(self):
                return self

            async def __aenter__(self):
                calls["n"] += 1

                class _Db:
                    async def execute(self, stmt):
                        class _R:
                            def all(self_inner):
                                return []

                        return _R()

                return _Db()

            async def __aexit__(self, *args):
                return False

        task = asyncio.create_task(svc.periodic_personal_notes_cleanup(0.02, session_factory=_EmptyFactory()))
        await asyncio.sleep(0.12)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return calls["n"]

    assert asyncio.run(_run()) >= 1


def test_account_export_identity_matrix_shares_personal_jwt_boundary(env, monkeypatch):
    session = env["session"]
    app = FastAPI()
    app.include_router(auth_router, prefix="/api")
    app.dependency_overrides[get_db] = lambda: env["db"]

    saved = (
        settings.security.SECRET_KEY,
        settings.security.API_KEY,
        settings.security.ADMIN_KEY,
        settings.security.USER_API_KEYS_ENABLED,
    )
    settings.security.SECRET_KEY = "x" * 40
    settings.security.API_KEY = None
    settings.security.ADMIN_KEY = "admin-emergency-key"
    settings.security.USER_API_KEYS_ENABLED = True
    monkeypatch.setattr("src.database.async_session_maker", env["factory"])
    try:
        # 为 A 创建一条私人随笔；为 B 创建一条用于跨账号检查
        note_a = asyncio.run(
            svc.create_note(
                env["db"], user_id=env["user_a"], payload=_create_payload("req-auth-a")
            )
        ).body["note"]["id"]
        asyncio.run(
            svc.create_note(
                env["db"],
                user_id=env["user_b"],
                payload=_create_payload("req-auth-b", body="乙的私人正文-不可导出给甲"),
            )
        )
        user_key_plain = "rag_user_key_privacy_test_plain"
        session.add(
            UserApiKey(
                id=uuid.uuid4(),
                user_id=uuid.UUID(env["user_a"]),
                name="privacy-test",
                key_hash=hashlib.sha256(user_key_plain.encode()).hexdigest(),
                key_prefix=user_key_plain[:12],
            )
        )
        session.commit()
        client = TestClient(app)

        # 1) 有效个人 JWT（A）：200，只含 A 自己的随笔，不含 B
        token_a = create_access_token(env["user_a"])
        ok = client.get("/api/auth/account/export", headers={"Authorization": f"Bearer {token_a}"})
        assert ok.status_code == 200
        exported_a = ok.json()
        assert [n["id"] for n in exported_a["personal_notes"]] == [note_a]
        assert "乙的私人正文-不可导出给甲" not in ok.text
        exported_notes = exported_a["personal_notes"][0]["revisions"][0]["body"]
        assert MARKER in exported_notes  # 自己的活动随笔可携带导出

        # 2) 跨账号：B 的 JWT 只能导出 B 自己，看不到 A
        token_b = create_access_token(env["user_b"])
        ok_b = client.get("/api/auth/account/export", headers={"Authorization": f"Bearer {token_b}"})
        assert ok_b.status_code == 200
        assert all(n["id"] != note_a for n in ok_b.json()["personal_notes"])
        assert MARKER not in ok_b.text

        # 3) 用户 API Key（属于 A）：与个人随笔接口同一边界，403 且不返回任何私人数据
        for headers in (
            {"X-API-Key": user_key_plain},
            {"X-API-Key": user_key_plain, "Authorization": f"Bearer {token_a}"},
        ):
            resp = client.get("/api/auth/account/export", headers=headers)
            assert resp.status_code == 403
            assert resp.json()["detail"]["code"] == "personal_identity_required"
            assert MARKER not in resp.text

        # 4) 全局共享 API Key：403
        settings.security.API_KEY = "global-shared-key"
        resp_global = client.get("/api/auth/account/export", headers={"X-API-Key": "global-shared-key"})
        assert resp_global.status_code == 403
        assert resp_global.json()["detail"]["code"] == "personal_identity_required"
        assert MARKER not in resp_global.text

        # 5) 匿名：开发模式（未配置 API_KEY）无凭据被个人门槛 403；带无效凭据/配置密钥后 401
        settings.security.API_KEY = None
        anon = client.get("/api/auth/account/export")
        assert anon.status_code == 403
        assert anon.json()["detail"]["code"] == "personal_identity_required"
        settings.security.API_KEY = "global-shared-key"
        anon2 = client.get("/api/auth/account/export")
        assert anon2.status_code == 401

        # 6) 管理员：有效管理员 JWT 可导出自己的数据（不含 A 的私人随笔）；
        #    管理员应急 Key（X-Admin-Key）也不能进入整账号导出
        token_admin = create_access_token(env["user_admin"])
        admin_export = client.get(
            "/api/auth/account/export", headers={"Authorization": f"Bearer {token_admin}"}
        )
        assert admin_export.status_code == 200
        assert admin_export.json()["personal_notes"] == []
        assert MARKER not in admin_export.text
        admin_key_resp = client.get(
            "/api/auth/account/export",
            headers={"X-Admin-Key": "admin-emergency-key"},
        )
        assert admin_key_resp.status_code in (401, 403)
        assert MARKER not in admin_key_resp.text

        # 7) 匿名 API Key 的伪 JWT / 非 UUID sub 不能绕过
        bad_jwt = client.get(
            "/api/auth/account/export", headers={"Authorization": "Bearer not-a-jwt"}
        )
        assert bad_jwt.status_code == 401
    finally:
        (
            settings.security.SECRET_KEY,
            settings.security.API_KEY,
            settings.security.ADMIN_KEY,
            settings.security.USER_API_KEYS_ENABLED,
        ) = saved


def test_account_deletion_clears_all_personal_artifact_and_idempotency(env, monkeypatch):
    session = env["session"]
    db = env["db"]
    created = asyncio.run(
        svc.create_note(db, user_id=env["user_a"], payload=_create_payload("req-acct-1"))
    )
    note_id = created.body["note"]["id"]
    asyncio.run(
        svc.update_note(
            db,
            user_id=env["user_a"],
            note_id=note_id,
            payload={
                "client_request_id": "req-acct-2",
                "expected_version": 1,
                "body": MARKER2,
            },
        )
    )
    asyncio.run(
        svc.delete_note(
            db,
            user_id=env["user_a"],
            note_id=note_id,
            payload={"client_request_id": "req-acct-3", "permanent": True},
        )
    )

    async def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr("src.services.vector_store.VectorStoreManager.get_instance", _noop)
    monkeypatch.setattr("src.services.minio_service.MinioService.get_instance", _noop)
    monkeypatch.setattr("src.services.agent_memory.delete_session_memories", _noop)
    monkeypatch.setattr("src.api.knowledge_base.invalidate_kb_list_cache", _noop)

    summary = asyncio.run(account_service.delete_user_account(db, env["user_a"]))
    assert summary["personal_notes"] == 1
    assert summary["personal_note_idempotency"] == 3
    for model in (PersonalNote, PersonalNoteRevision, PersonalTag, PersonalNoteIdempotency):
        assert session.scalar(select(func.count()).select_from(model)) == 0
    _assert_no_sensitive_in_personal_tables(session, MARKER, MARKER2, "标题也敏感")


def test_historical_idempotency_rows_migration_extracts_index_and_drops_body():
    """迁移静态校验：新增最小字段、删除 response_body，并对历史行先回填后清除。"""
    import importlib.util
    from pathlib import Path

    path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "b1c2d3e4f5a6_personal_notes_privacy_remediation.py"
    )
    spec = importlib.util.spec_from_file_location("privacy_migration", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "b1c2d3e4f5a6"
    assert module.down_revision == "a9b8c7d6e5f4"

    calls: List[Any] = []

    class _Bind:
        class dialect:
            name = "sqlite"

    class FakeOp:
        @staticmethod
        def get_bind():
            return _Bind()

        @staticmethod
        def add_column(table, column):
            calls.append(("add_column", table, column.name))

        @staticmethod
        def create_index(name, table, cols):
            calls.append(("create_index", name, table, tuple(cols)))

        @staticmethod
        def execute(stmt):
            calls.append(("execute", str(stmt)))

        @staticmethod
        def drop_column(table, col):
            calls.append(("drop_column", table, col))

        @staticmethod
        def drop_index(name, table_name=None):
            calls.append(("drop_index", name, table_name))

    module.op = FakeOp
    try:
        module.upgrade()
        added = [c for c in calls if c[0] == "add_column"]
        assert ("add_column", "personal_notes", "cleanup_last_attempt_at") in added
        assert ("add_column", "personal_notes", "cleanup_last_error") in added
        assert ("add_column", "personal_note_idempotency", "note_id") in added
        assert ("add_column", "personal_note_idempotency", "revision_version") in added
        assert ("add_column", "personal_note_idempotency", "error_code") in added
        # 必须先回填索引（execute）再丢弃 response_body 列
        ex_idx = [i for i, c in enumerate(calls) if c[0] == "execute"]
        drop_idx = [i for i, c in enumerate(calls) if c == ("drop_column", "personal_note_idempotency", "response_body")]
        assert ex_idx and drop_idx and ex_idx[0] < drop_idx[0]
        sql = calls[ex_idx[0]][1]
        assert "note_id" in sql and "revision_version" in sql and "error_code" in sql
        assert "response_body" in sql

        calls.clear()
        module.downgrade()
        added = [c for c in calls if c[0] == "add_column"]
        # 降级只恢复空 response_body 并移除清理状态列；保留最小去重索引列，不回填敏感正文
        assert ("add_column", "personal_note_idempotency", "response_body") in added
        cols = [c[2] for c in calls if c[0] == "drop_column"]
        assert "cleanup_last_attempt_at" in cols and "cleanup_last_error" in cols
        assert "note_id" not in cols and "revision_version" not in cols and "error_code" not in cols
        assert not any(c[0] == "drop_index" for c in calls)
    finally:
        module.op = None


def test_concurrent_duplicate_create_replays_single_note(tmp_path):
    """并发重复提交同一创建请求：唯一约束回滚后走重放，只落一条记录且不泄露正文。"""
    import threading
    from sqlalchemy import text

    db_file = tmp_path / "privacy_concurrent.db"
    engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 20},
    )

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_connection, _connection_record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")
        dbapi_connection.execute("PRAGMA journal_mode=WAL")
        dbapi_connection.execute("PRAGMA busy_timeout=10000")

    Base.metadata.create_all(engine)
    user_id = str(uuid.uuid4())
    with Session(engine) as seed:
        seed.add(User(id=uuid.UUID(user_id), username="concurrent_user", password_hash="x"))
        seed.commit()

    barrier = threading.Barrier(2)
    results: List[Any] = []
    errors: List[BaseException] = []
    lock = threading.Lock()

    def _worker():
        session = Session(engine)
        facade = _AsyncFacade(session)
        try:
            barrier.wait(timeout=10)
            res = asyncio.run(
                svc.create_note(
                    facade, user_id=user_id, payload=_create_payload("req-concurrent-1")
                )
            )
            with lock:
                results.append(res)
        except BaseException as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)
        finally:
            session.close()

    threads = [threading.Thread(target=_worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert not errors, errors
    assert len(results) == 2, results
    statuses = sorted(r.status_code for r in results)
    assert statuses == [200, 201], statuses
    assert sum(1 for r in results if r.replay) == 1
    assert {r.body["note"]["id"] for r in results} == {results[0].body["note"]["id"]}
    with Session(engine) as check:
        assert check.scalar(select(func.count()).select_from(PersonalNote)) == 1
        assert check.scalar(select(func.count()).select_from(PersonalNoteRevision)) == 1
        idem = check.scalar(select(PersonalNoteIdempotency))
        assert idem is not None and idem.note_id == results[0].body["note"]["id"]
        _assert_no_sensitive_in_personal_tables(check, MARKER, "标题也敏感", models=(PersonalNoteIdempotency,))
    engine.dispose()
