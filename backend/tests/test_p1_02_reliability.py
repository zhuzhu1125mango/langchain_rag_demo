"""P1-02 可靠性整改回归（P1-02b 幂等重放版本一致性 / P2 清理队列防饿死 / P2 双凭据）。

- 幂等重放恰好等于当前版本时返回 200 且 note.current_version == revision.version；
- 目标版本落后于当前版本时禁止回传旧正文，统一 409 version_conflict + 最新 current_version；
- 冲突错误记录重放时 current_version 跟随主表最新值；
- 清理队列 SQL 侧只截取到期任务：队首大量退避任务不能饿死后续新到期任务。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from src.auth import CurrentUser, get_current_user
from src.database import get_db
from src.api.personal_notes import router as personal_notes_router
from src.models import PersonalNote, PersonalNoteIdempotency
from src.services import personal_notes_service as svc

from test_p1_privacy_remediation import _new_engine, _AsyncFacade, _Maker, _build_env, _create_payload


def _env():
    engine = _new_engine()
    ids = [str(uuid.uuid4()) for _ in range(3)]
    session = __import__("sqlalchemy.orm", fromlist=["Session"]).Session(engine)
    data = _build_env(engine, session, ids[0], ids[1], ids[2])
    return data, session, engine


def _client(data):
    app = FastAPI()
    app.include_router(personal_notes_router, prefix="/api")
    holder = {"user": CurrentUser(user_id=data["user_a"], is_authenticated=True, auth_method="jwt")}
    app.dependency_overrides[get_db] = lambda: data["db"]
    app.dependency_overrides[get_current_user] = lambda: holder["user"]
    return TestClient(app), holder


def test_idempotent_replay_equal_current_is_consistent_and_stale_is_conflict():
    data, session, engine = _env()
    try:
        client, _ = _client(data)
        created = client.post("/api/personal/notes", json=_create_payload("p102b-c1", body="第一版"))
        assert created.status_code == 201
        note_id = created.json()["note"]["id"]

        # 创建响应丢失后原样重试：同请求身份命中重放，版本自洽
        replay_create = client.post("/api/personal/notes", json=_create_payload("p102b-c1", body="第一版"))
        assert replay_create.status_code == 200
        assert replay_create.headers.get("Idempotent-Replay") == "true"
        assert replay_create.json()["note"]["current_version"] == 1
        assert replay_create.json()["revision"]["version"] == 1
        assert replay_create.json()["revision"]["body"] == "第一版"

        v2 = client.patch(
            f"/api/personal/notes/{note_id}",
            json={"client_request_id": "p102b-u2", "expected_version": 1, "body": "第二版"},
        )
        assert v2.status_code == 200
        # v2 响应丢失重试：仍是当前版本 → 200 自洽
        replay_v2 = client.patch(
            f"/api/personal/notes/{note_id}",
            json={"client_request_id": "p102b-u2", "expected_version": 1, "body": "第二版"},
        )
        assert replay_v2.status_code == 200
        assert replay_v2.json()["note"]["current_version"] == 2
        assert replay_v2.json()["revision"]["version"] == 2

        v3 = client.patch(
            f"/api/personal/notes/{note_id}",
            json={"client_request_id": "p102b-u3", "expected_version": 2, "body": "第三版"},
        )
        assert v3.status_code == 200
        # 旧 v2 请求迟到重放：不允许返回「第二版 + current_version=3」
        stale_v2 = client.patch(
            f"/api/personal/notes/{note_id}",
            json={"client_request_id": "p102b-u2", "expected_version": 1, "body": "第二版"},
        )
        assert stale_v2.status_code == 409
        detail = stale_v2.json()["detail"]
        assert detail["code"] == "version_conflict"
        assert detail["current_version"] == 3
        assert "第二版" not in stale_v2.text
        # 旧创建重放同样不再返回旧正文
        stale_create = client.post("/api/personal/notes", json=_create_payload("p102b-c1", body="第一版"))
        assert stale_create.status_code == 409
        assert stale_create.json()["detail"]["current_version"] == 3
        assert "第一版" not in stale_create.text

        # 主表未被旧响应改写
        detail_now = client.get(f"/api/personal/notes/{note_id}")
        assert detail_now.status_code == 200
        assert detail_now.json()["note"]["current_version"] == 3
        assert detail_now.json()["current_revision"]["body"] == "第三版"
        assert session.scalar(select(func.count()).select_from(PersonalNote)) == 1
    finally:
        session.close()
        engine.dispose()


def test_conflict_replay_reports_latest_current_version():
    data, session, engine = _env()
    try:
        client, _ = _client(data)
        created = client.post("/api/personal/notes", json=_create_payload("p102b-f1", body="初始"))
        note_id = created.json()["note"]["id"]
        v2 = client.patch(
            f"/api/personal/notes/{note_id}",
            json={"client_request_id": "p102b-f2", "expected_version": 1, "body": "二版"},
        )
        assert v2.status_code == 200
        # 用过期 expected_version=1 的另一个请求触发 409，并落幂等冲突记录
        conflict = client.patch(
            f"/api/personal/notes/{note_id}",
            json={"client_request_id": "p102b-f3", "expected_version": 1, "body": "冲突稿"},
        )
        assert conflict.status_code == 409
        assert conflict.json()["detail"]["current_version"] == 2
        # 之后又有 v3，重放旧冲突请求应给出最新 current_version=3
        v3 = client.patch(
            f"/api/personal/notes/{note_id}",
            json={"client_request_id": "p102b-f4", "expected_version": 2, "body": "三版"},
        )
        assert v3.status_code == 200
        replay = client.patch(
            f"/api/personal/notes/{note_id}",
            json={"client_request_id": "p102b-f3", "expected_version": 1, "body": "冲突稿"},
        )
        assert replay.status_code == 409
        assert replay.json()["detail"]["current_version"] == 3
        assert "冲突稿" not in replay.text
        rows = session.query(PersonalNoteIdempotency).all()
        assert {r.client_request_id for r in rows} >= {"p102b-f3"}
        assert all(not hasattr(r, "response_body") for r in rows)
    finally:
        session.close()
        engine.dispose()


def test_cleanup_queue_not_starved_by_head_backoff_tasks():
    engine = _new_engine("sqlite://")
    session = __import__("sqlalchemy.orm", fromlist=["Session"]).Session(engine)
    user_a, user_b, admin = (str(uuid.uuid4()) for _ in range(3))
    data = _build_env(engine, session, user_a, user_b, admin, prefix="starve")
    now = datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc)
    try:
        # 构造 55 个更早删除但处于长退避（最近刚失败）的待清理项，超过旧扫描上限 50
        for i in range(55):
            note = PersonalNote(
                id=str(uuid.uuid4()),
                user_id=data["user_a"],
                space_key="personal",
                current_revision=1,
                delete_state="pending_cleanup",
                deleted_at=now - timedelta(hours=2, seconds=55 - i),
                current_event_time=now - timedelta(hours=2, seconds=55 - i),
                current_timezone="UTC",
                cleanup_attempts=8,
                cleanup_last_attempt_at=now - timedelta(seconds=1),
            )
            session.add(note)
        # 一个更新创建、已到期的新待清理项（从未尝试）
        fresh = PersonalNote(
            id=str(uuid.uuid4()),
            user_id=data["user_a"],
            space_key="personal",
            current_revision=1,
            delete_state="pending_cleanup",
            deleted_at=now - timedelta(seconds=5),
            current_event_time=now - timedelta(seconds=5),
            current_timezone="UTC",
            cleanup_attempts=0,
            cleanup_last_attempt_at=None,
        )
        session.add(fresh)
        session.commit()

        result = asyncio.run(svc.run_pending_cleanup_once(data["factory"], limit=1, now=now))
        assert result["purged"] == 1
        assert result["due"] == 1
        session.expire_all()
        purged = session.get(PersonalNote, fresh.id)
        assert purged is not None and purged.delete_state == "deleted" and purged.purged_at is not None
        remaining = session.query(PersonalNote).filter(PersonalNote.delete_state == "pending_cleanup").all()
        assert len(remaining) == 55
        assert all(n.cleanup_attempts == 8 for n in remaining)

        # 退避到期后仍能正常清理
        later = now + timedelta(seconds=400)
        result_later = asyncio.run(svc.run_pending_cleanup_once(data["factory"], limit=5, now=later))
        assert result_later["purged"] == 5
    finally:
        session.close()
        engine.dispose()
