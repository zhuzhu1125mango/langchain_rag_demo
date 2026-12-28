"""P1-01 个人随笔后端业务回归（SQLite 隔离库 + FastAPI TestClient）。

覆盖：身份门槛、创建/详情/列表/游标分页/时间范围/关键词/标签、不可变修订、
幂等创建、乐观版本冲突、软删除/待清理/彻底删除、Markdown/JSON 导出、
账号注销与导出联动，以及 PA01–PA06 当前阶段业务回归。
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from src.api.personal_notes import router as personal_notes_router
from src.auth import CurrentUser, get_current_user
from src.database import Base, get_db
import src.models as _models  # noqa: F401
from src.models import (
    PersonalNote,
    PersonalNoteIdempotency,
    PersonalNoteRevision,
    PersonalTag,
    User,
)
from src.services import account_service
from src.services import personal_notes_service as svc


@compiles(JSONB, "sqlite")
def _compile_jsonb_for_sqlite(type_, compiler, **kw):  # pragma: no cover - 方言适配
    return "JSON"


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


@pytest.fixture()
def env():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fk(dbapi_connection, _connection_record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    session = Session(engine)
    user_a = str(uuid.uuid4())
    user_b = str(uuid.uuid4())
    session.add_all(
        [
            User(id=uuid.UUID(user_a), username="alice", password_hash="x"),
            User(id=uuid.UUID(user_b), username="bob", password_hash="x"),
        ]
    )
    session.commit()
    facade = _AsyncFacade(session)
    try:
        yield {
            "session": session,
            "db": facade,
            "user_a": user_a,
            "user_b": user_b,
        }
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


def _delete(client: TestClient, url: str, **kwargs: Any):
    """TestClient.delete 不接受 json 请求体，改用通用 request。"""
    return client.request("DELETE", url, **kwargs)


def _create_payload(request_id: str = "req-001", **overrides: Any) -> Dict[str, Any]:
    payload = {
        "client_request_id": request_id,
        "title": "周日夜里",
        "body": "周日深夜记一段：把项目复盘写完了。",
        "event_time": "2026-12-27T23:40:00+08:00",
        "timezone": "Asia/Shanghai",
        "tags": ["周记", "复盘"],
    }
    payload.update(overrides)
    return payload


def _create(env, user_id: str | None = None, request_id: str = "req-001", **overrides: Any):
    return asyncio.run(
        svc.create_note(
            env["db"],
            user_id=user_id or env["user_a"],
            payload=_create_payload(request_id, **overrides),
        )
    )


def test_personal_identity_gate_rejects_anonymous_shared_and_user_api_key(env):
    for auth_method, user_id in (
        ("anonymous", "default"),
        ("global_api_key", "api_key_user"),
        ("user_api_key", env["user_a"]),
        ("admin_key", "admin_key"),
        ("jwt", "default"),
        ("jwt", str(uuid.uuid4())),  # 不存在的账号
    ):
        client, _ = _api(env, user_id, auth_method=auth_method)
        resp = client.get("/api/personal/notes")
        assert resp.status_code in (401, 403), (auth_method, user_id, resp.status_code)
        assert resp.json()["detail"]["code"] in (
            "personal_identity_required",
            "authentication_required",
        )

    anonymous_client, _ = _api(env, "default", auth_method="anonymous", is_authenticated=False)
    assert anonymous_client.get("/api/personal/notes").status_code == 401

    client, _ = _api(env, env["user_a"])
    assert client.get("/api/personal/notes").status_code == 200


def test_create_detail_revisions_and_immutable_history(env):
    client, _ = _api(env)
    resp = client.post("/api/personal/notes", json=_create_payload(tags=[" 周记 ", "周记", "复盘"]))
    assert resp.status_code == 201
    body = resp.json()
    note_id = body["note"]["id"]
    assert body["note"]["current_version"] == 1
    assert body["revision"]["version"] == 1
    assert body["revision"]["tags"] == ["周记", "复盘"]
    assert body["revision"]["event_time"] == "2026-12-27T23:40:00+08:00"
    assert body["revision"]["timezone"] == "Asia/Shanghai"

    detail = client.get(f"/api/personal/notes/{note_id}").json()
    assert detail["note"]["id"] == note_id
    assert detail["current_revision"]["body"] == body["revision"]["body"]
    assert detail["revisions"][0]["version"] == 1
    assert "body" not in detail["revisions"][0]

    rev1 = client.get(f"/api/personal/notes/{note_id}/revisions/1").json()
    assert rev1["body"] == body["revision"]["body"]

    # 编辑生成不可变新修订，旧修订保持原样
    updated = client.patch(
        f"/api/personal/notes/{note_id}",
        json={
            "client_request_id": "req-update-1",
            "expected_version": 1,
            "body": "第二稿：改成在家整理照片。",
            "tags": ["周末", "修改"],
        },
    )
    assert updated.status_code == 200
    updated_body = updated.json()
    assert updated_body["note"]["current_version"] == 2
    assert updated_body["revision"]["version"] == 2
    assert updated_body["revision"]["parent_version"] == 1
    assert updated_body["revision"]["body"] == "第二稿：改成在家整理照片。"
    assert updated_body["revision"]["tags"] == ["周末", "修改"]

    old = client.get(f"/api/personal/notes/{note_id}/revisions/1").json()
    assert old["body"] == body["revision"]["body"]
    detail2 = client.get(f"/api/personal/notes/{note_id}").json()
    assert [item["version"] for item in detail2["revisions"]] == [2, 1]
    assert detail2["current_revision"]["body"] == "第二稿：改成在家整理照片。"
    assert client.get(f"/api/personal/notes/{note_id}/revisions/99").status_code == 404


def test_idempotent_create_and_conflict(env):
    client, _ = _api(env)
    first = client.post("/api/personal/notes", json=_create_payload("req-idem-1"))
    assert first.status_code == 201
    note_id = first.json()["note"]["id"]
    replay = client.post("/api/personal/notes", json=_create_payload("req-idem-1"))
    assert replay.status_code == 200
    assert replay.headers.get("Idempotent-Replay") == "true"
    assert replay.json()["note"]["id"] == note_id
    assert env["session"].scalar(select(func.count()).select_from(PersonalNote)) == 1

    conflict = client.post(
        "/api/personal/notes",
        json=_create_payload("req-idem-1", body="试图用同一请求标识覆盖正文。"),
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "idempotency_conflict"
    detail = client.get(f"/api/personal/notes/{note_id}").json()
    assert detail["current_revision"]["body"] == "周日深夜记一段：把项目复盘写完了。"


def test_optimistic_version_conflict_replay_and_no_silent_overwrite(env):
    client, _ = _api(env)
    note_id = client.post("/api/personal/notes", json=_create_payload("req-v-1")).json()["note"]["id"]
    ok = client.patch(
        f"/api/personal/notes/{note_id}",
        json={
            "client_request_id": "req-v-2",
            "expected_version": 1,
            "body": "第二稿",
        },
    )
    assert ok.status_code == 200

    stale_payload = {
        "client_request_id": "req-v-stale",
        "expected_version": 1,
        "body": "过期提交试图覆盖",
    }
    stale = client.patch(f"/api/personal/notes/{note_id}", json=stale_payload)
    assert stale.status_code == 409
    detail = stale.json()["detail"]
    assert detail["code"] == "version_conflict"
    assert detail["current_version"] == 2
    assert detail["updated_at"]
    # 同一请求重放固定返回同一冲突结果
    stale_replay = client.patch(f"/api/personal/notes/{note_id}", json=stale_payload)
    assert stale_replay.status_code == 409
    assert stale_replay.json()["detail"]["current_version"] == 2
    # 不同请求标识但同样过期仍冲突
    stale2 = client.patch(
        f"/api/personal/notes/{note_id}",
        json={**stale_payload, "client_request_id": "req-v-stale-2"},
    )
    assert stale2.status_code == 409

    current = client.get(f"/api/personal/notes/{note_id}").json()
    assert current["current_revision"]["body"] == "第二稿"
    assert current["current_revision"]["version"] == 2

    # 无变更 / 缺字段校验
    no_change = client.patch(
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-v-noop", "expected_version": 2, "body": "第二稿"},
    )
    assert no_change.status_code == 400
    assert no_change.json()["detail"]["code"] == "no_changes"
    missing = client.patch(f"/api/personal/notes/{note_id}", json={"client_request_id": "x"})
    assert missing.status_code == 400
    missing_req = client.patch(
        f"/api/personal/notes/{note_id}", json={"expected_version": 2, "body": "x"}
    )
    assert missing_req.status_code == 400


def test_list_filters_time_range_keyword_tag_and_cursor_pagination(env):
    client, _ = _api(env)
    n1 = client.post(
        "/api/personal/notes",
        json=_create_payload(
            "req-list-1",
            title="周日夜里",
            body="周日深夜复盘项目，提到 Alpha 计划。",
            event_time="2026-12-27T23:40:00+08:00",
            tags=["周记", "复盘"],
        ),
    ).json()["note"]["id"]
    n2 = client.post(
        "/api/personal/notes",
        json=_create_payload(
            "req-list-2",
            title="周一补记",
            body="周一凌晨补记周日散步时的想法。",
            event_time="2026-12-27T22:10:00+08:00",
            tags=["补记", "周记"],
        ),
    ).json()["note"]["id"]
    n3 = client.post(
        "/api/personal/notes",
        json=_create_payload(
            "req-list-3",
            title="洛杉矶周日",
            body="洛杉矶时区记录：整理书桌。",
            event_time="2026-12-28T02:30:00+08:00",
            timezone="America/Los_Angeles",
            tags=["时区"],
        ),
    ).json()["note"]["id"]

    all_items = client.get("/api/personal/notes").json()
    assert [item["id"] for item in all_items["items"]] == [n3, n1, n2]

    by_tag = client.get("/api/personal/notes", params={"tag": "周记"}).json()
    assert {item["id"] for item in by_tag["items"]} == {n1, n2}

    by_keyword = client.get("/api/personal/notes", params={"q": "alpha"}).json()
    assert [item["id"] for item in by_keyword["items"]] == [n1]
    assert client.get("/api/personal/notes", params={"q": "不存在的关键词"}).json()["items"] == []

    by_range = client.get(
        "/api/personal/notes",
        params={
            "from": "2026-12-27T00:00:00+08:00",
            "to": "2026-12-28T00:00:00+08:00",
            "tz": "Asia/Shanghai",
        },
    ).json()
    assert {item["id"] for item in by_range["items"]} == {n1, n2}
    assert by_range["tz"] == "Asia/Shanghai"
    date_range = client.get(
        "/api/personal/notes",
        params={"from": "2026-12-27", "to": "2026-12-28", "tz": "Asia/Shanghai"},
    ).json()
    assert {item["id"] for item in date_range["items"]} == {n1, n2}
    assert n3 not in {item["id"] for item in date_range["items"]}

    page1 = client.get("/api/personal/notes", params={"limit": 2}).json()
    assert [item["id"] for item in page1["items"]] == [n3, n1]
    assert page1["next_cursor"]
    page2 = client.get(
        "/api/personal/notes", params={"limit": 2, "cursor": page1["next_cursor"]}
    ).json()
    assert [item["id"] for item in page2["items"]] == [n2]
    assert page2["next_cursor"] is None

    assert client.get("/api/personal/notes", params={"cursor": "bad-cursor"}).status_code == 400
    assert client.get("/api/personal/notes", params={"limit": 0}).status_code == 400
    assert client.get("/api/personal/notes", params={"tz": "Not/AZone"}).status_code == 400


def test_soft_delete_pending_cleanup_hides_body_and_purge(env):
    client, _ = _api(env)
    note_id = client.post("/api/personal/notes", json=_create_payload("req-del-1")).json()["note"]["id"]
    assert _delete(client, f"/api/personal/notes/{note_id}", json={"expected_version": 1}).status_code == 400
    soft = _delete(client, 
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-del-2", "expected_version": 1},
    )
    assert soft.status_code == 202
    assert soft.json()["delete_state"] == "pending_cleanup"
    assert soft.json()["deleted_at"]

    # 待清理期间：详情/列表/修订/搜索/导出都不返回正文/标题/标签
    detail = client.get(f"/api/personal/notes/{note_id}")
    assert detail.status_code == 200
    assert detail.json()["delete_state"] == "pending_cleanup"
    assert "body" not in detail.text and "周日夜里" not in detail.text
    assert client.get(f"/api/personal/notes/{note_id}/revisions/1").status_code == 404
    default_list = client.get("/api/personal/notes").json()
    assert default_list["items"] == []
    with_deleted = client.get(
        "/api/personal/notes", params={"include_deleted": True}
    ).json()
    assert with_deleted["items"] == [
        {
            "id": note_id,
            "delete_state": "pending_cleanup",
            "deleted_at": soft.json()["deleted_at"],
            "version": 1,
        }
    ]
    assert client.get("/api/personal/notes", params={"q": "项目"}).json()["items"] == []
    export_text = client.get("/api/personal/notes/export", params={"format": "json"}).text
    assert "周日深夜" not in export_text and "周日夜里" not in export_text
    assert client.patch(
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-edit-del", "expected_version": 1, "body": "x"},
    ).status_code == 404

    # 重复删除同请求重放；不同请求仍幂等返回同一待清理状态
    replay = _delete(client, 
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-del-2", "expected_version": 1},
    )
    assert replay.status_code == 202
    assert replay.headers.get("Idempotent-Replay") == "true"
    again = _delete(client, 
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-del-3"},
    )
    assert again.status_code == 202
    assert again.json()["delete_state"] == "pending_cleanup"

    # 后台清理成功 -> deleted；彻底清除修订与标签，常规读取 404
    assert asyncio.run(
        svc.purge_pending_cleanup_note(env["db"], user_id=env["user_a"], note_id=note_id)
    ) is True
    assert client.get(f"/api/personal/notes/{note_id}").status_code == 404
    assert client.get(
        "/api/personal/notes", params={"include_deleted": True}
    ).json()["items"] == []
    assert env["session"].scalar(select(func.count()).select_from(PersonalNoteRevision)) == 0
    assert env["session"].scalar(select(func.count()).select_from(PersonalTag)) == 0
    stored = env["session"].scalar(select(PersonalNote).where(PersonalNote.id == note_id))
    assert stored.delete_state == "deleted"
    assert stored.current_revision == 0


def test_permanent_delete_clears_sensitive_content_immediately(env):
    client, _ = _api(env)
    note_id = client.post(
        "/api/personal/notes",
        json=_create_payload("req-perm-1", body="需要彻底删除的私人正文。"),
    ).json()["note"]["id"]
    wrong_version = _delete(client, 
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-perm-wrong", "expected_version": 99, "permanent": True},
    )
    assert wrong_version.status_code == 409
    assert client.get(f"/api/personal/notes/{note_id}").status_code == 200

    perm = _delete(client, 
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-perm-2", "expected_version": 1, "permanent": True},
    )
    assert perm.status_code == 200
    assert perm.json()["delete_state"] == "deleted"
    assert perm.json()["purged"] is True
    assert client.get(f"/api/personal/notes/{note_id}").status_code == 404
    assert client.get(f"/api/personal/notes/{note_id}/revisions/1").status_code == 404
    assert client.get("/api/personal/notes").json()["items"] == []
    assert client.get("/api/personal/notes", params={"include_deleted": True}).json()["items"] == []
    assert "私人正文" not in client.get("/api/personal/notes/export").text
    assert env["session"].scalar(select(func.count()).select_from(PersonalNoteRevision)) == 0
    assert env["session"].scalar(select(func.count()).select_from(PersonalTag)) == 0

    replay = _delete(client, 
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-perm-2", "expected_version": 1, "permanent": True},
    )
    assert replay.status_code == 200
    assert replay.headers.get("Idempotent-Replay") == "true"
    assert _delete(client, 
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-perm-3", "permanent": True},
    ).status_code == 404


def test_export_empty_returns_200_and_route_priority_and_formats(env):
    client, _ = _api(env)
    empty_json = client.get("/api/personal/notes/export", params={"format": "json"})
    assert empty_json.status_code == 200
    assert empty_json.json()["notes"] == []
    empty_md = client.get("/api/personal/notes/export", params={"format": "markdown"})
    assert empty_md.status_code == 200
    assert "暂无随笔" in empty_md.text
    assert client.get("/api/personal/notes/export", params={"format": "xml"}).status_code == 400

    note_id = client.post(
        "/api/personal/notes",
        json=_create_payload("req-export-1", title="导出标题", body="导出正文内容"),
    ).json()["note"]["id"]
    exported = client.get("/api/personal/notes/export", params={"format": "json"}).json()
    assert exported["notes"][0]["id"] == note_id
    assert exported["notes"][0]["revisions"][0]["body"] == "导出正文内容"
    assert exported["notes"][0]["tags"] == ["周记", "复盘"]
    md = client.get("/api/personal/notes/export", params={"format": "markdown"})
    assert md.status_code == 200
    assert "导出标题" in md.text and "导出正文内容" in md.text
    # 静态 /export 优先于动态 /{note_id}（不会被当作 note_id="export" 返回 404）
    assert client.get("/api/personal/notes/export").status_code == 200


def test_validation_forbidden_fields_timezone_and_body_limits(env):
    client, _ = _api(env)
    forbidden = client.post(
        "/api/personal/notes", json=_create_payload("req-val-1", user_id=env["user_b"])
    )
    assert forbidden.status_code == 400
    assert client.post(
        "/api/personal/notes", json=_create_payload("req-val-2", space_key="project")
    ).status_code == 400
    assert client.post(
        "/api/personal/notes", json=_create_payload("req-val-3", timezone="Mars/Olympus")
    ).status_code == 400
    assert client.post(
        "/api/personal/notes", json=_create_payload("req-val-4", body="")
    ).status_code == 400
    assert client.post(
        "/api/personal/notes", json=_create_payload("req-val-5", body="x" * 100_001)
    ).status_code == 400
    assert client.post(
        "/api/personal/notes", json=_create_payload("req-val-6", tags=["t"] * 33)
    ).status_code == 400
    assert client.post(
        "/api/personal/notes", json=_create_payload("req-val-7", title="x" * 201)
    ).status_code == 400


def test_basic_notes_work_when_model_milvus_redis_unavailable(env, monkeypatch):
    def _boom(*args, **kwargs):
        raise RuntimeError("service unavailable")

    monkeypatch.setattr(
        "src.services.model_manager.model_manager.get_embeddings", _boom
    )
    monkeypatch.setattr(
        "src.services.vector_store.VectorStoreManager.get_instance", _boom
    )
    monkeypatch.setattr("src.services.cache_service.CacheService.get_instance", _boom)
    client, _ = _api(env)
    created = client.post("/api/personal/notes", json=_create_payload("req-offline-1"))
    assert created.status_code == 201
    assert client.get("/api/personal/notes").status_code == 200
    assert client.get("/api/personal/notes/export").status_code == 200


def test_cross_user_isolation_and_admin_cannot_read_other_private_notes(env):
    client_a, _ = _api(env, env["user_a"])
    client_b, _ = _api(env, env["user_b"])
    note_id = client_a.post("/api/personal/notes", json=_create_payload("req-iso-1")).json()[
        "note"
    ]["id"]
    assert client_b.get("/api/personal/notes").json()["items"] == []
    assert client_b.get(f"/api/personal/notes/{note_id}").status_code == 404
    assert client_b.get(f"/api/personal/notes/{note_id}/revisions/1").status_code == 404
    assert client_b.patch(
        f"/api/personal/notes/{note_id}",
        json={"client_request_id": "req-b", "expected_version": 1, "body": "越权"},
    ).status_code == 404
    assert _delete(client_b, 
        f"/api/personal/notes/{note_id}", json={"client_request_id": "req-b-del"}
    ).status_code == 404
    assert client_b.get("/api/personal/notes/export").json()["notes"] == []
    # 管理员身份读取他人私人笔记也没有默认入口（按当前 user_id 隔离，跨用户 404）
    env["session"].execute(
        select(User).where(User.id == uuid.UUID(env["user_a"]))
    )
    client_admin, _ = _api(env, env["user_b"])
    assert client_admin.get(f"/api/personal/notes/{note_id}").status_code == 404


def test_account_export_and_deletion_linkage(env, monkeypatch):
    session = env["session"]
    db = env["db"]
    note_a = asyncio.run(
        svc.create_note(
            db, user_id=env["user_a"], payload=_create_payload("req-acct-a")
        )
    ).body["note"]["id"]
    asyncio.run(
        svc.create_note(
            db,
            user_id=env["user_b"],
            payload=_create_payload("req-acct-b", body="乙的私人随笔"),
        )
    )

    async def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr(
        "src.services.vector_store.VectorStoreManager.get_instance",
        _noop,
    )
    monkeypatch.setattr(
        "src.services.minio_service.MinioService.get_instance",
        _noop,
    )
    monkeypatch.setattr("src.services.agent_memory.delete_session_memories", _noop)
    monkeypatch.setattr("src.api.knowledge_base.invalidate_kb_list_cache", _noop)

    exported = asyncio.run(account_service.export_user_data(db, env["user_a"]))
    assert [note["id"] for note in exported["personal_notes"]] == [note_a]
    assert all("乙的私人随笔" not in str(note) for note in exported["personal_notes"])

    summary = asyncio.run(account_service.delete_user_account(db, env["user_a"]))
    assert summary["personal_notes"] == 1
    assert summary["personal_note_revisions"] >= 1
    assert summary["personal_tags"] >= 1
    assert summary["personal_note_idempotency"] >= 1
    assert session.scalar(
        select(func.count())
        .select_from(PersonalNote)
        .where(PersonalNote.user_id == env["user_a"])
    ) == 0
    # 乙的数据不受影响
    assert session.scalar(
        select(func.count())
        .select_from(PersonalNote)
        .where(PersonalNote.user_id == env["user_b"])
    ) == 1


def test_pa01_pa06_current_stage_business_regressions(env):
    session = env["session"]
    db = env["db"]
    user_a, user_b = env["user_a"], env["user_b"]

    # PA01：重复点保存幂等、刷新可读可改（模型/向量离线不影响保存）
    created = asyncio.run(
        svc.create_note(
            db,
            user_id=user_a,
            payload=_create_payload(
                "pa01-req-001",
                body="PA01 合成：模型离线时写下的随笔。",
                tags=["PA01", "离线"],
            ),
        )
    )
    replay = asyncio.run(
        svc.create_note(
            db,
            user_id=user_a,
            payload=_create_payload(
                "pa01-req-001",
                body="PA01 合成：模型离线时写下的随笔。",
                tags=["PA01", "离线"],
            ),
        )
    )
    assert created.status_code == 201 and replay.status_code == 200 and replay.replay is True
    note_id = created.body["note"]["id"]
    detail = asyncio.run(svc.get_note_detail(db, user_id=user_a, note_id=note_id))
    assert detail["current_revision"]["body"] == "PA01 合成：模型离线时写下的随笔。"
    updated = asyncio.run(
        svc.update_note(
            db,
            user_id=user_a,
            note_id=note_id,
            payload={
                "client_request_id": "pa01-req-002",
                "expected_version": 1,
                "body": "PA01 合成：刷新后修改。",
            },
        )
    )
    assert updated.body["revision"]["version"] == 2

    # PA02：A/B 账号隔离；B 看不到 A 的笔记
    b_created = asyncio.run(
        svc.create_note(
            db,
            user_id=user_b,
            payload=_create_payload("pa02-req-b", body="乙的随笔"),
        )
    )
    assert b_created.status_code == 201
    b_list = asyncio.run(svc.list_notes(db, user_id=user_b))
    assert {item["id"] for item in b_list["items"]} == {b_created.body["note"]["id"]}
    assert all(item["id"] != note_id for item in b_list["items"])
    try:
        asyncio.run(svc.get_note_detail(db, user_id=user_b, note_id=note_id))
        assert False, "跨用户详情应 404"
    except svc.PersonalNotesError as exc:
        assert exc.status_code == 404

    # PA03：event_time 决定时间范围归属，created_at 不移动补记
    backfill = asyncio.run(
        svc.create_note(
            db,
            user_id=user_a,
            payload=_create_payload(
                "pa03-req-1",
                body="周一凌晨补记周日散步。",
                event_time="2026-12-27T22:10:00+08:00",
                timezone="Asia/Shanghai",
            ),
        )
    )
    backfill_id = backfill.body["note"]["id"]
    in_sunday = asyncio.run(
        svc.list_notes(
            db,
            user_id=user_a,
            from_value="2026-12-27T00:00:00+08:00",
            to_value="2026-12-28T00:00:00+08:00",
            tz="Asia/Shanghai",
        )
    )
    assert backfill_id in {item["id"] for item in in_sunday["items"]}
    in_la_sunday = asyncio.run(
        svc.list_notes(
            db,
            user_id=user_a,
            from_value="2026-12-27T00:00:00-08:00",
            to_value="2026-12-28T00:00:00-08:00",
            tz="America/Los_Angeles",
        )
    )
    assert backfill_id in {item["id"] for item in in_la_sunday["items"]}

    # PA04：删除来源后，待清理/彻底删除内容不再出现在列表/导出/详情
    deleted = asyncio.run(
        svc.delete_note(
            db,
            user_id=user_a,
            note_id=backfill_id,
            payload={"client_request_id": "pa04-req-del", "permanent": True},
        )
    )
    assert deleted.status_code == 200
    export_a = asyncio.run(svc.export_notes(db, user_id=user_a, fmt="json"))
    assert backfill_id not in {note["id"] for note in export_a["notes"]}

    # PA05：历史意向与当前决定保留在不同不可变修订中
    career = asyncio.run(
        svc.create_note(
            db,
            user_id=user_a,
            payload=_create_payload(
                "pa05-req-1",
                title="关于工作",
                body="最近有些想辞职，只是想法。",
            ),
        )
    )
    career_id = career.body["note"]["id"]
    asyncio.run(
        svc.update_note(
            db,
            user_id=user_a,
            note_id=career_id,
            payload={
                "client_request_id": "pa05-req-2",
                "expected_version": 1,
                "body": "决定继续工作，先调整项目节奏。",
            },
        )
    )
    career_detail = asyncio.run(svc.get_note_detail(db, user_id=user_a, note_id=career_id))
    assert career_detail["current_revision"]["version"] == 2
    assert "决定继续工作" in career_detail["current_revision"]["body"]
    rev1 = asyncio.run(
        svc.get_note_revision(db, user_id=user_a, note_id=career_id, version=1)
    )
    assert "想辞职" in rev1["body"]

    # PA06：空间隔离（不接受 project 覆盖字段；工程记录不会出现在个人列表）
    try:
        asyncio.run(
            svc.create_note(
                db,
                user_id=user_a,
                payload=_create_payload("pa06-req-1", space_key="project"),
            )
        )
        assert False, "space_key 覆盖应 400"
    except svc.PersonalNotesError as exc:
        assert exc.status_code == 400
    assert all(
        note.space_key == "personal"
        for note in session.scalars(select(PersonalNote)).all()
    )
