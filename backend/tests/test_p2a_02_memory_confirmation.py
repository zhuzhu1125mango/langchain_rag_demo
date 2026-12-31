"""P2a-02 候选事实 / 本人确认 / 纠正 / 撤回 / 时点查询 / 来源失效顺序测试。

全部使用合成数据与内存 SQLite（测试夹具），不读取任何私人试用数据。
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool


@compiles(JSONB, "sqlite")
def _compile_jsonb_for_sqlite(type_, compiler, **kw):  # pragma: no cover
    return "JSON"

from src.api.personal_memory import router as personal_memory_router
from src.api.personal_memory_confirm import router as memory_confirm_router
from src.api.personal_notes import router as personal_notes_router
from src.auth import CurrentUser, get_current_user
from src.database import Base, get_db
import src.models as _models  # noqa: F401
from src.models import (
    PersonalMemoryCandidate,
    PersonalMemoryItem,
    PersonalMemoryItemVersion,
    PersonalSourceLink,
    User,
)
from src.services import personal_memory_confirm_service as mem
from src.services import personal_notes_service as notes_service
from src.services.personal_memory_service import split_paragraphs


# ---------------------------------------------------------------------------
# 夹具（与 test_p2a_01_source_ledger.py 同一套内存 SQLite + 异步外观）
# ---------------------------------------------------------------------------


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


@pytest.fixture()
def env():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    @event.listens_for(engine, "connect")
    def _fk(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    session = Session(engine)
    user_a = str(uuid.uuid4())
    user_b = str(uuid.uuid4())
    session.add_all(
        [
            User(id=uuid.UUID(user_a), username="alice-a2", password_hash="x"),
            User(id=uuid.UUID(user_b), username="bob-a2", password_hash="x"),
        ]
    )
    session.commit()
    facade = _AsyncFacade(session)
    try:
        yield {"session": session, "db": facade, "user_a": user_a, "user_b": user_b}
    finally:
        session.close()
        engine.dispose()


def _client(env, user_id: str):
    app = FastAPI()
    app.include_router(personal_notes_router, prefix="/api")
    app.include_router(personal_memory_router, prefix="/api")
    app.include_router(memory_confirm_router, prefix="/api")
    holder = {"user": CurrentUser(user_id=user_id, is_authenticated=True, auth_method="jwt")}
    app.dependency_overrides[get_db] = lambda: env["db"]
    app.dependency_overrides[get_current_user] = lambda: holder["user"]
    return TestClient(app), holder


def _note(env, user_id: str, req: str, body: str, *, title: str = "合成随笔") -> str:
    result = asyncio.run(
        notes_service.create_note(
            env["db"],
            user_id=user_id,
            payload={
                "client_request_id": req,
                "title": title,
                "body": body,
                "event_time": "2026-12-27T10:00:00+08:00",
                "timezone": "Asia/Shanghai",
                "tags": [],
            },
        )
    )
    return result.body["note"]["id"]


def _first_link(body: str, note_id: str, *, version: int = 1, snapshot_id: Optional[str] = None):
    paragraphs = split_paragraphs(body)
    assert paragraphs, "测试正文至少需要一个段落"
    p = paragraphs[0]
    link = {
        "note_id": note_id,
        "note_version": version,
        "char_start": p["char_start"],
        "char_end": p["char_end"],
        "quote_hash": p["quote_hash"],
    }
    if snapshot_id:
        link["snapshot_id"] = snapshot_id
    return link


def _candidate_payload(
    request_id: str,
    note_id: str,
    body: str,
    *,
    candidate_type: str = "fact",
    statement: str = "合成候选陈述：每周三晚有编程练习",
    links: Optional[List[Dict[str, Any]]] = None,
    **extra,
) -> Dict[str, Any]:
    payload = {
        "client_request_id": request_id,
        "candidate_type": candidate_type,
        "statement": statement,
        "source_links": links if links is not None else [_first_link(body, note_id)],
    }
    payload.update(extra)
    return payload


def _create_candidate(client: TestClient, payload: Dict[str, Any]):
    return client.post("/api/personal/memory/candidates", json=payload)


def _confirm(client: TestClient, candidate_id: str, request_id: str, **extra):
    body = {"client_request_id": request_id, "expected_status": "candidate"}
    body.update(extra)
    return client.post(f"/api/personal/memory/candidates/{candidate_id}/confirm", json=body)


def _generation(env, user_id: str):
    return asyncio.run(mem.list_generation_ready_items(env["db"], user_id=user_id))


def _delete_note(env, user_id: str, note_id: str, request_id: str = "del-1", permanent: bool = True):
    return asyncio.run(
        notes_service.delete_note(
            env["db"],
            user_id=user_id,
            note_id=note_id,
            payload={
                "client_request_id": request_id,
                "expected_version": 1,
                "permanent": permanent,
            },
        )
    )


# ---------------------------------------------------------------------------
# 1. 候选创建校验、来源、幂等
# ---------------------------------------------------------------------------


def test_candidate_create_validation_source_and_idempotency(env):
    client, _ = _client(env, env["user_a"])
    body = "合成来源段落：我在准备 OD 笔试。\n\n第二段补充。"
    nid = _note(env, env["user_a"], "n-cand", body)

    # 非法类型 / 空陈述 / 无来源 / 结构非法
    assert _create_candidate(client, _candidate_payload("bad-type", nid, body, candidate_type="emotion")).status_code == 400
    assert _create_candidate(client, _candidate_payload("empty-stmt", nid, body, statement="   ")).status_code == 400
    no_links = _candidate_payload("no-links", nid, body, links=[])
    assert _create_candidate(client, no_links).status_code == 400
    bad_link = _candidate_payload("bad-link", nid, body, links=[{"note_id": nid}])
    assert _create_candidate(client, bad_link).status_code == 400

    # 来源不存在 / 他人来源统一 404
    missing = _candidate_payload(
        "missing-src", str(uuid.uuid4()), body,
        links=[_first_link(body, str(uuid.uuid4()))],
    )
    assert _create_candidate(client, missing).status_code == 404
    nid_b = _note(env, env["user_b"], "n-b", "他人合成正文")
    cross = _candidate_payload("cross-src", nid_b, "他人合成正文")
    assert _create_candidate(client, cross).status_code == 404

    # 哈希失配 409
    bad_hash_link = _first_link(body, nid)
    bad_hash_link["quote_hash"] = "0" * 64
    assert _create_candidate(
        client, _candidate_payload("bad-hash", nid, body, links=[bad_hash_link])
    ).status_code == 409

    # 成功创建：永远 candidate，落 candidate_from 链接
    ok = _create_candidate(client, _candidate_payload("cand-1", nid, body))
    assert ok.status_code == 201, ok.text
    cand = ok.json()["candidate"]
    assert cand["status"] == "candidate"
    assert cand["source_valid"] is True
    assert len(cand["source_links"]) == 1
    link_row = env["session"].execute(
        select(PersonalSourceLink).where(
            PersonalSourceLink.target_id == cand["id"],
            PersonalSourceLink.relation == "candidate_from",
        )
    ).scalars().one()
    assert link_row.target_type == "memory_candidate"

    # 幂等重放
    replay = _create_candidate(client, _candidate_payload("cand-1", nid, body))
    assert replay.status_code == 200
    assert replay.headers.get("Idempotent-Replay") == "true"
    assert replay.json()["candidate"]["id"] == cand["id"]

    # 同键不同内容 409
    conflict_payload = _candidate_payload("cand-1", nid, body, statement="被篡改的陈述")
    assert _create_candidate(client, conflict_payload).status_code == 409

    # 候选不得进入生成可用集合，也不出现在默认 items
    assert _generation(env, env["user_a"]) == []
    assert client.get("/api/personal/memory/items").json()["items"] == []

    # 列表/详情可读
    listed = client.get("/api/personal/memory/candidates").json()
    assert listed["next_cursor"] is None and len(listed["items"]) == 1
    detail = client.get(f"/api/personal/memory/candidates/{cand['id']}")
    assert detail.status_code == 200 and detail.json()["id"] == cand["id"]


def test_extract_returns_503_without_creating_candidates(env):
    client, _ = _client(env, env["user_a"])
    resp = client.post(
        "/api/personal/memory/candidates/extract",
        json={"client_request_id": "ext-1", "snapshot_id": str(uuid.uuid4())},
    )
    assert resp.status_code == 503
    assert resp.json()["detail"]["code"] == "model_unavailable"
    assert env["session"].query(PersonalMemoryCandidate).count() == 0


# ---------------------------------------------------------------------------
# 2. 确认、幂等、拒绝、意向语义
# ---------------------------------------------------------------------------


def test_confirm_creates_item_v1_idempotent_and_reject_flow(env):
    client, _ = _client(env, env["user_a"])
    body = "合成事实段落：每周三晚上练习算法题。"
    nid = _note(env, env["user_a"], "n-confirm", body)
    cand = _create_candidate(client, _candidate_payload("c-c1", nid, body)).json()["candidate"]

    r1 = _confirm(client, cand["id"], "conf-1")
    assert r1.status_code == 201, r1.text
    data = r1.json()
    item = data["item"]
    version = data["version"]
    assert item["status"] == "active" and item["current_version"] == 1
    assert item["kind"] == "fact"
    assert version["version"] == 1 and version["parent_version"] is None
    assert version["confirmation_source"] == "candidate_confirm"
    assert version["statement"] == "合成候选陈述：每周三晚有编程练习"
    assert data["candidate"]["status"] == "confirmed"

    # 来源链接复制到 item version
    copied = env["session"].execute(
        select(PersonalSourceLink).where(
            PersonalSourceLink.target_type == "memory_item_version",
            PersonalSourceLink.target_id == version["id"],
        )
    ).scalars().all()
    assert len(copied) == 1 and copied[0].relation == "evidence"

    # 同幂等键重放
    r2 = _confirm(client, cand["id"], "conf-1")
    assert r2.status_code == 200
    assert r2.headers.get("Idempotent-Replay") == "true"
    assert r2.json()["item"]["id"] == item["id"]

    # 新键重复确认 409，不产生第二个 item
    r3 = _confirm(client, cand["id"], "conf-2")
    assert r3.status_code == 409
    assert r3.json()["detail"]["code"] == "candidate_not_confirmable"
    assert env["session"].query(PersonalMemoryItem).count() == 1

    # 进入生成集合
    ready = _generation(env, env["user_a"])
    assert [x["item_id"] for x in ready] == [item["id"]]
    assert ready[0]["statement"].startswith("合成候选陈述")

    # 拒绝流：第二个候选拒绝后不可确认
    cand2 = _create_candidate(
        client,
        _candidate_payload("c-c2", nid, body, statement="另一条合成候选"),
    ).json()["candidate"]
    rej = client.post(
        f"/api/personal/memory/candidates/{cand2['id']}/reject",
        json={"client_request_id": "rej-1", "reason_code": "not_relevant"},
    )
    assert rej.status_code == 200 and rej.json()["candidate"]["status"] == "rejected"
    rej_replay = client.post(
        f"/api/personal/memory/candidates/{cand2['id']}/reject",
        json={"client_request_id": "rej-1", "reason_code": "not_relevant"},
    )
    assert rej_replay.status_code == 200
    assert rej_replay.headers.get("Idempotent-Replay") == "true"
    again = _confirm(client, cand2["id"], "conf-rej")
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "candidate_not_confirmable"
    assert env["session"].query(PersonalMemoryItem).count() == 1


def test_confirm_with_corrections_keeps_goal_as_goal_not_fact(env):
    client, _ = _client(env, env["user_a"])
    body = "合成随笔：最近在考虑要不要辞职换城市。"
    nid = _note(env, env["user_a"], "n-goal", body)
    cand = _create_candidate(
        client,
        _candidate_payload(
            "c-goal", nid, body, candidate_type="goal",
            statement="想辞职换城市发展",
        ),
    ).json()["candidate"]
    r = _confirm(
        client,
        cand["id"],
        "conf-goal",
        corrections={"statement": "目标：三个月内完成换城市求职准备"},
    )
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["item"]["kind"] == "goal"
    assert data["version"]["statement"] == "目标：三个月内完成换城市求职准备"
    # 意向不自动变成已发生事实：event_time 不被推断填充
    assert data["version"]["event_time"] is None


# ---------------------------------------------------------------------------
# 3. 纠正版本、乐观锁、400
# ---------------------------------------------------------------------------


def test_item_correction_creates_immutable_versions_and_conflict(env):
    client, _ = _client(env, env["user_a"])
    body = "合成事实：第一版陈述。"
    nid = _note(env, env["user_a"], "n-patch", body)
    cand = _create_candidate(client, _candidate_payload("c-patch", nid, body)).json()["candidate"]
    item_id = _confirm(client, cand["id"], "conf-patch").json()["item"]["id"]

    # 版本冲突
    conflict = client.patch(
        f"/api/personal/memory/items/{item_id}",
        json={"client_request_id": "p-bad", "expected_version": 99, "statement": "x"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "version_conflict"
    assert conflict.json()["detail"]["current_version"] == 1

    # 纠正产生 v2
    ok = client.patch(
        f"/api/personal/memory/items/{item_id}",
        json={
            "client_request_id": "p-1",
            "expected_version": 1,
            "statement": "纠正后的第二版陈述",
            "event_time": "2026-12-01T08:00:00+08:00",
        },
    )
    assert ok.status_code == 200, ok.text
    body2 = ok.json()
    assert body2["item"]["current_version"] == 2
    assert body2["version"]["version"] == 2
    assert body2["version"]["parent_version"] == 1
    assert body2["version"]["confirmation_source"] == "user_correct"

    detail = client.get(f"/api/personal/memory/items/{item_id}").json()
    assert [v["version"] for v in detail["versions"]] == [1, 2]
    assert detail["versions"][0]["statement"] == "合成候选陈述：每周三晚有编程练习"
    assert detail["versions"][0]["superseded_at"] is not None
    assert detail["versions"][1]["statement"] == "纠正后的第二版陈述"

    # 非法输入
    assert client.patch(
        f"/api/personal/memory/items/{item_id}",
        json={"client_request_id": "p-empty", "expected_version": 2, "statement": "  "},
    ).status_code == 400
    assert client.patch(
        f"/api/personal/memory/items/{item_id}",
        json={"client_request_id": "p-time", "expected_version": 2, "event_time": "not-a-time"},
    ).status_code == 400
    assert client.patch(
        f"/api/personal/memory/items/{item_id}",
        json={
            "client_request_id": "p-window",
            "expected_version": 2,
            "valid_from": "2026-03-01T00:00:00Z",
            "valid_to": "2026-02-01T00:00:00Z",
        },
    ).status_code == 400
    assert client.patch(
        f"/api/personal/memory/items/{item_id}",
        json={"client_request_id": "p-none", "expected_version": 2},
    ).status_code == 400

    # 幂等重放同一 PATCH
    replay = client.patch(
        f"/api/personal/memory/items/{item_id}",
        json={
            "client_request_id": "p-1",
            "expected_version": 1,
            "statement": "纠正后的第二版陈述",
            "event_time": "2026-12-01T08:00:00+08:00",
        },
    )
    assert replay.status_code == 200
    assert replay.headers.get("Idempotent-Replay") == "true"
    assert replay.json()["version"]["version"] == 2

    # 生成集合使用最新版本
    ready = _generation(env, env["user_a"])
    assert len(ready) == 1 and ready[0]["version"] == 2
    assert ready[0]["statement"] == "纠正后的第二版陈述"


# ---------------------------------------------------------------------------
# 4. 撤回 / 暂停 / 恢复
# ---------------------------------------------------------------------------


def test_withdraw_is_idempotent_blocks_generation_and_keeps_history(env):
    client, _ = _client(env, env["user_a"])
    body = "合成事实：待撤回条目。"
    nid = _note(env, env["user_a"], "n-wd", body)
    cand = _create_candidate(client, _candidate_payload("c-wd", nid, body)).json()["candidate"]
    item_id = _confirm(client, cand["id"], "conf-wd").json()["item"]["id"]

    bad = client.post(
        f"/api/personal/memory/items/{item_id}/withdraw",
        json={"client_request_id": "wd-bad", "expected_version": 9},
    )
    assert bad.status_code == 409

    r = client.post(
        f"/api/personal/memory/items/{item_id}/withdraw",
        json={"client_request_id": "wd-1", "expected_version": 1},
    )
    assert r.status_code == 200 and r.json()["item"]["status"] == "withdrawn"
    assert r.json()["item"]["withdrawn_at"]

    # 同键重放 + 新键重复撤回均幂等
    assert client.post(
        f"/api/personal/memory/items/{item_id}/withdraw",
        json={"client_request_id": "wd-1", "expected_version": 1},
    ).status_code == 200
    assert client.post(
        f"/api/personal/memory/items/{item_id}/withdraw",
        json={"client_request_id": "wd-2", "expected_version": 1},
    ).status_code == 200

    assert _generation(env, env["user_a"]) == []
    assert client.get("/api/personal/memory/items").json()["items"] == []

    # 本人可见历史与版本，但不可再纠正/暂停
    detail = client.get(f"/api/personal/memory/items/{item_id}")
    assert detail.status_code == 200
    assert detail.json()["status"] == "withdrawn"
    assert len(detail.json()["versions"]) == 1
    assert client.patch(
        f"/api/personal/memory/items/{item_id}",
        json={"client_request_id": "wd-patch", "expected_version": 1, "statement": "x"},
    ).status_code == 409
    assert client.post(
        f"/api/personal/memory/items/{item_id}/pause",
        json={"client_request_id": "wd-pause", "expected_version": 1},
    ).status_code == 409


def test_pause_resume_and_source_revalidation(env):
    client, _ = _client(env, env["user_a"])
    body = "合成事实：暂停恢复测试。"
    nid = _note(env, env["user_a"], "n-pause", body)
    cand = _create_candidate(client, _candidate_payload("c-pause", nid, body)).json()["candidate"]
    item_id = _confirm(client, cand["id"], "conf-pause").json()["item"]["id"]

    pause = client.post(
        f"/api/personal/memory/items/{item_id}/pause",
        json={"client_request_id": "pause-1", "expected_version": 1},
    )
    assert pause.status_code == 200 and pause.json()["item"]["status"] == "paused"
    assert client.get("/api/personal/memory/items").json()["items"] == []
    assert _generation(env, env["user_a"]) == []
    # 重复暂停幂等
    assert client.post(
        f"/api/personal/memory/items/{item_id}/pause",
        json={"client_request_id": "pause-2", "expected_version": 1},
    ).status_code == 200

    resume = client.post(
        f"/api/personal/memory/items/{item_id}/resume",
        json={"client_request_id": "resume-1", "expected_version": 1},
    )
    assert resume.status_code == 200 and resume.json()["item"]["status"] == "active"
    assert len(_generation(env, env["user_a"])) == 1

    # 来源删除后恢复必须被拒，且保持 paused、不进生成
    client.post(
        f"/api/personal/memory/items/{item_id}/pause",
        json={"client_request_id": "pause-3", "expected_version": 1},
    )
    _delete_note(env, env["user_a"], nid, "del-pause")
    blocked = client.post(
        f"/api/personal/memory/items/{item_id}/resume",
        json={"client_request_id": "resume-2", "expected_version": 1},
    )
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "source_invalidated"
    detail = client.get(f"/api/personal/memory/items/{item_id}").json()
    assert detail["status"] == "paused"
    assert detail["generation_eligible"] is False
    assert _generation(env, env["user_a"]) == []


# ---------------------------------------------------------------------------
# 5. 历史时点查询
# ---------------------------------------------------------------------------


def test_point_in_time_returns_effective_version_and_hides_future(env):
    client, _ = _client(env, env["user_a"])
    body = "合成事实：时点查询。"
    nid = _note(env, env["user_a"], "n-time", body)
    cand = _create_candidate(client, _candidate_payload("c-time", nid, body)).json()["candidate"]
    item_id = _confirm(client, cand["id"], "conf-time").json()["item"]["id"]

    t1 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    t2 = datetime(2026, 2, 1, tzinfo=timezone.utc)
    t3 = datetime(2026, 3, 1, tzinfo=timezone.utc)

    # v1 时间钉到 t1
    session = env["session"]
    item = session.get(PersonalMemoryItem, item_id)
    item.confirmed_at = t1
    v1 = session.execute(
        select(PersonalMemoryItemVersion).where(
            PersonalMemoryItemVersion.item_id == item_id,
            PersonalMemoryItemVersion.version == 1,
        )
    ).scalars().one()
    v1.created_at = t1
    session.commit()

    # 纠正产生 v2，并把创建时间钉到 t2
    patched = client.patch(
        f"/api/personal/memory/items/{item_id}",
        json={
            "client_request_id": "p-time",
            "expected_version": 1,
            "statement": "时点第二版陈述",
        },
    )
    assert patched.status_code == 200
    v2 = session.execute(
        select(PersonalMemoryItemVersion).where(
            PersonalMemoryItemVersion.item_id == item_id,
            PersonalMemoryItemVersion.version == 2,
        )
    ).scalars().one()
    v2.created_at = t2
    session.commit()

    # 撤回并把撤回时间钉到 t3
    withdrawn = client.post(
        f"/api/personal/memory/items/{item_id}/withdraw",
        json={"client_request_id": "wd-time", "expected_version": 2},
    )
    assert withdrawn.status_code == 200
    item = session.get(PersonalMemoryItem, item_id)
    item.withdrawn_at = t3
    session.commit()

    before = client.get("/api/personal/memory/items", params={"as_of": "2025-12-31T00:00:00Z"})
    assert before.status_code == 200 and before.json()["items"] == []

    jan = client.get("/api/personal/memory/items", params={"as_of": "2026-01-15T00:00:00Z"})
    assert jan.status_code == 200
    jan_items = jan.json()["items"]
    assert len(jan_items) == 1
    assert jan_items[0]["current_version"]["version"] == 1
    assert jan_items[0]["current_version"]["statement"] != "时点第二版陈述"
    assert jan_items[0]["status"] == "active"

    feb = client.get("/api/personal/memory/items", params={"as_of": "2026-02-15T00:00:00Z"})
    feb_items = feb.json()["items"]
    assert len(feb_items) == 1
    assert feb_items[0]["current_version"]["version"] == 2
    assert feb_items[0]["current_version"]["statement"] == "时点第二版陈述"

    # 撤回后默认 active 查询为空；显式 withdrawn 时点可见历史版本
    after = client.get("/api/personal/memory/items", params={"as_of": "2026-04-01T00:00:00Z"})
    assert after.json()["items"] == []
    withdrawn_view = client.get(
        "/api/personal/memory/items",
        params={"as_of": "2026-04-01T00:00:00Z", "status": "withdrawn"},
    )
    w_items = withdrawn_view.json()["items"]
    assert len(w_items) == 1
    assert w_items[0]["status"] == "withdrawn"
    assert w_items[0]["current_version"]["version"] == 2

    # 非法 as_of 400
    assert client.get("/api/personal/memory/items", params={"as_of": "bad"}).status_code == 400


# ---------------------------------------------------------------------------
# 6. 来源失效顺序测试（多排列，不依赖是否先读接口）
# ---------------------------------------------------------------------------

_ORDER_PERMUTATIONS = [
    ("cand_list", "cand_detail", "item_list", "item_detail", "confirm"),
    ("confirm", "cand_list", "cand_detail", "item_list", "item_detail"),
    ("item_list", "item_detail", "cand_list", "cand_detail", "confirm"),
    ("cand_detail", "confirm", "item_list", "item_detail", "cand_list"),
    ("item_detail", "cand_list", "confirm", "cand_detail", "item_list"),
    ("cand_list", "confirm", "item_detail", "item_list", "cand_detail"),
    ("confirm", "item_detail", "item_list", "cand_detail", "cand_list"),
    ("cand_detail", "item_list", "cand_list", "item_detail", "confirm"),
]


@pytest.mark.parametrize("order", _ORDER_PERMUTATIONS)
def test_source_invalidation_order_independent(env, order):
    client, _ = _client(env, env["user_a"])
    body = "合成来源失效顺序正文。"
    nid = _note(env, env["user_a"], f"n-order-{len(order)}", body)
    cand = _create_candidate(
        client, _candidate_payload(f"c-order-{len(order)}", nid, body)
    ).json()["candidate"]
    candidate_id = cand["id"]
    item_id: Optional[str] = None

    def run_action(action: str):
        nonlocal item_id
        if action == "cand_list":
            r = client.get("/api/personal/memory/candidates")
            assert r.status_code == 200
        elif action == "cand_detail":
            r = client.get(f"/api/personal/memory/candidates/{candidate_id}")
            assert r.status_code == 200
        elif action == "item_list":
            r = client.get("/api/personal/memory/items")
            assert r.status_code == 200
        elif action == "item_detail":
            if item_id is not None:
                r = client.get(f"/api/personal/memory/items/{item_id}")
                assert r.status_code == 200
        elif action == "confirm":
            r = _confirm(client, candidate_id, f"conf-order-{len(order)}-{action}")
            if r.status_code == 201:
                item_id = r.json()["item"]["id"]
            else:
                # 排列中 confirm 只会执行一次；若此前已确认（不会），忽略
                assert r.status_code in (200, 409)

    for action in order:
        run_action(action)

    # 删除来源（软删/彻底删在实时判定中等价：delete_state != active）
    _delete_note(env, env["user_a"], nid, f"del-order-{len(order)}")

    # 无论此前读过什么：候选详情实时标记失效
    detail = client.get(f"/api/personal/memory/candidates/{candidate_id}")
    assert detail.status_code == 200
    assert detail.json()["source_valid"] is False

    if item_id is None:
        # 未确认：确认必须被拒绝且不产生条目
        blocked = _confirm(client, candidate_id, "conf-after-delete")
        assert blocked.status_code == 409
        assert blocked.json()["detail"]["code"] == "source_invalidated"
        assert env["session"].query(PersonalMemoryItem).count() == 0
        assert _generation(env, env["user_a"]) == []
    else:
        # 已确认：立即从生成集合排除，详情标记不可用，但本人仍可审计查看
        assert _generation(env, env["user_a"]) == []
        item_detail = client.get(f"/api/personal/memory/items/{item_id}")
        assert item_detail.status_code == 200
        assert item_detail.json()["generation_eligible"] is False
        assert item_detail.json()["versions"][0]["source_available"] is False
        # 默认管理列表仍可见 active 条目（带失效标记），但不参与生成
        listed = client.get("/api/personal/memory/items").json()
        assert any(it["id"] == item_id for it in listed["items"])
        # 再建引用失效来源的候选同样被拒（404/409），不产生候选
        new_cand = _create_candidate(
            client, _candidate_payload("c-after-delete", nid, body)
        )
        assert new_cand.status_code in (404, 409)


def test_snapshot_invalidation_blocks_confirm_and_generation(env):
    client, _ = _client(env, env["user_a"])
    body = "合成快照失效正文。"
    nid = _note(env, env["user_a"], "n-snap", body)
    preview = client.post(
        "/api/personal/notes/material-preview", json={"include_note_ids": [nid]}
    ).json()
    snap = client.post(
        "/api/personal/materials/snapshots",
        json={
            "client_request_id": "snap-a2",
            "purpose": "writing",
            "selection_mode": "include_ids",
            "selection": {"include_note_ids": [nid]},
            "expected_selection_sha256": preview["selection_sha256"],
        },
    )
    assert snap.status_code == 201, snap.text
    snapshot_id = snap.json()["snapshot"]["id"]
    link = _first_link(body, nid, snapshot_id=snapshot_id)

    cand = _create_candidate(
        client,
        _candidate_payload(
            "c-snap", nid, body, links=[link], source_snapshot_id=snapshot_id
        ),
    ).json()["candidate"]
    item_id = _confirm(client, cand["id"], "conf-snap").json()["item"]["id"]
    assert len(_generation(env, env["user_a"])) == 1

    # 快照被标记失效（模拟 A1b 权威失效写入）
    from src.models import PersonalMaterialSnapshot

    row = env["session"].get(PersonalMaterialSnapshot, snapshot_id)
    row.invalidated_at = datetime.now(timezone.utc)
    row.invalid_reason = "source_deleted"
    env["session"].commit()

    assert _generation(env, env["user_a"]) == []
    detail = client.get(f"/api/personal/memory/items/{item_id}").json()
    assert detail["generation_eligible"] is False
    # 失效快照不能再创建候选
    blocked = _create_candidate(
        client,
        _candidate_payload(
            "c-snap-2", nid, body, links=[link], source_snapshot_id=snapshot_id
        ),
    )
    assert blocked.status_code == 409


# ---------------------------------------------------------------------------
# 7. 跨账号隔离
# ---------------------------------------------------------------------------


def test_cross_account_isolation_404(env):
    client_a, _ = _client(env, env["user_a"])
    client_b, _ = _client(env, env["user_b"])
    body = "合成 A 的私密陈述标记 ALPHA_SECRET_7781。"
    nid = _note(env, env["user_a"], "n-cross", body)
    cand = _create_candidate(client_a, _candidate_payload("c-cross", nid, body)).json()["candidate"]
    item_id = _confirm(client_a, cand["id"], "conf-cross").json()["item"]["id"]

    assert client_b.get("/api/personal/memory/candidates").json()["items"] == []
    assert client_b.get(f"/api/personal/memory/candidates/{cand['id']}").status_code == 404
    assert client_b.post(
        f"/api/personal/memory/candidates/{cand['id']}/confirm",
        json={"client_request_id": "b-conf"},
    ).status_code == 404
    assert client_b.post(
        f"/api/personal/memory/candidates/{cand['id']}/reject",
        json={"client_request_id": "b-rej"},
    ).status_code == 404
    assert client_b.get("/api/personal/memory/items").json()["items"] == []
    assert client_b.get(f"/api/personal/memory/items/{item_id}").status_code == 404
    for method, path in [
        ("patch", f"/api/personal/memory/items/{item_id}"),
        ("post", f"/api/personal/memory/items/{item_id}/withdraw"),
        ("post", f"/api/personal/memory/items/{item_id}/pause"),
        ("post", f"/api/personal/memory/items/{item_id}/resume"),
    ]:
        resp = getattr(client_b, method)(
            path, json={"client_request_id": "b-op", "expected_version": 1}
        )
        assert resp.status_code == 404, (method, path, resp.text)
        assert "ALPHA_SECRET_7781" not in resp.text

    # B 的生成集合也为空
    assert _generation(env, env["user_b"]) == []


# ---------------------------------------------------------------------------
# 8. 生成可用集合过滤
# ---------------------------------------------------------------------------


def test_generation_ready_filter_by_status_window_and_source(env):
    client, _ = _client(env, env["user_a"])
    body = "合成生成过滤正文。"
    nid = _note(env, env["user_a"], "n-gen", body)

    def make_item(rid: str, statement: str, **cand_kw):
        cand = _create_candidate(
            client, _candidate_payload(rid + "-c", nid, body, statement=statement, **cand_kw)
        ).json()["candidate"]
        return _confirm(client, cand["id"], rid + "-conf").json()["item"]["id"]

    active_id = make_item("g-active", "有效条目")
    paused_id = make_item("g-paused", "暂停条目")
    client.post(
        f"/api/personal/memory/items/{paused_id}/pause",
        json={"client_request_id": "g-pause", "expected_version": 1},
    )
    withdrawn_id = make_item("g-wd", "撤回条目")
    client.post(
        f"/api/personal/memory/items/{withdrawn_id}/withdraw",
        json={"client_request_id": "g-wd-op", "expected_version": 1},
    )
    expired_id = make_item("g-exp", "过期条目")
    client.patch(
        f"/api/personal/memory/items/{expired_id}",
        json={
            "client_request_id": "g-exp-patch",
            "expected_version": 1,
            "valid_to": "2020-01-01T00:00:00Z",
        },
    )
    future_id = make_item("g-future", "未生效条目")
    client.patch(
        f"/api/personal/memory/items/{future_id}",
        json={
            "client_request_id": "g-future-patch",
            "expected_version": 1,
            "valid_from": "2099-01-01T00:00:00Z",
        },
    )
    deleted_src_id = make_item("g-del", "来源将删除条目")

    # 显式 user_stated 无来源版本（直接落库，模拟用户手写记忆）
    now = datetime.now(timezone.utc)
    stated_item = PersonalMemoryItem(
        id=str(uuid.uuid4()),
        user_id=env["user_a"],
        space_key="personal",
        current_version=1,
        kind="fact",
        status="active",
        confirmed_at=now,
    )
    stated_version = PersonalMemoryItemVersion(
        id=str(uuid.uuid4()),
        item_id=stated_item.id,
        user_id=env["user_a"],
        version=1,
        statement="用户手写无原文来源条目",
        confirmation_source="user_stated",
        created_at=now,
    )
    env["session"].add_all([stated_item, stated_version])
    env["session"].commit()

    # 删除来源前：active/有效期内/来源有效/手写条目可生成；其余状态与时间窗口排除
    ready_before = {x["item_id"] for x in _generation(env, env["user_a"])}
    assert active_id in ready_before
    assert deleted_src_id in ready_before
    assert stated_item.id in ready_before
    assert paused_id not in ready_before
    assert withdrawn_id not in ready_before
    assert expired_id not in ready_before
    assert future_id not in ready_before

    _delete_note(env, env["user_a"], nid, "del-gen")

    # 来源删除后，所有引用该笔记的条目（含 active）立即排除；仅手写无来源条目保留
    ready_ids = {x["item_id"] for x in _generation(env, env["user_a"])}
    assert ready_ids == {stated_item.id}
    assert active_id not in ready_ids
    assert paused_id not in ready_ids
    assert withdrawn_id not in ready_ids
    assert expired_id not in ready_ids
    assert future_id not in ready_ids
    assert deleted_src_id not in ready_ids

    # ensure 单条复核：失效条目 409，不存在 404
    with pytest.raises(mem.PersonalMemoryError) as exc:
        asyncio.run(mem.ensure_item_generation_ready(env["db"], user_id=env["user_a"], item_id=deleted_src_id))
    assert exc.value.status_code == 409
    with pytest.raises(mem.PersonalMemoryError) as exc2:
        asyncio.run(mem.ensure_item_generation_ready(env["db"], user_id=env["user_a"], item_id=str(uuid.uuid4())))
    assert exc2.value.status_code == 404


# ---------------------------------------------------------------------------
# 9. 隐私：日志与错误响应不含正文
# ---------------------------------------------------------------------------


def test_no_statement_in_logs_or_cross_account_errors(env, caplog):
    caplog.set_level(logging.DEBUG)
    client_a, _ = _client(env, env["user_a"])
    client_b, _ = _client(env, env["user_b"])
    secret = "SYNTHETIC_LOG_SECRET_5521"
    body = f"合成正文包含标记 {secret}。"
    nid = _note(env, env["user_a"], "n-privacy", body)
    cand = _create_candidate(
        client_a,
        _candidate_payload("c-privacy", nid, body, statement=f"候选陈述 {secret}"),
    ).json()["candidate"]
    item_id = _confirm(client_a, cand["id"], "conf-privacy").json()["item"]["id"]
    client_a.patch(
        f"/api/personal/memory/items/{item_id}",
        json={"client_request_id": "p-privacy", "expected_version": 1, "statement": f"纠正 {secret}"},
    )
    client_a.post(
        f"/api/personal/memory/items/{item_id}/withdraw",
        json={"client_request_id": "wd-privacy", "expected_version": 2},
    )
    # 跨账号探测
    client_b.get(f"/api/personal/memory/items/{item_id}")
    client_b.post(
        f"/api/personal/memory/candidates/{cand['id']}/confirm",
        json={"client_request_id": "b-privacy"},
    )
    assert secret not in caplog.text
    # 错误响应不回显陈述/正文
    assert secret not in client_b.get(f"/api/personal/memory/items/{item_id}").text


# ---------------------------------------------------------------------------
# 10. 迁移单 head 守卫
# ---------------------------------------------------------------------------


def test_alembic_single_head_points_after_ac01b():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    ini = Path(__file__).resolve().parents[1] / "alembic.ini"
    cfg = Config(str(ini))
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert len(heads) == 1, heads
    # B2b-01 生成批次扩展后，单头为 b3b01c2d3e4f（接在 b2a2c3d4e5f6 之后）。
    assert heads[0] == "b3b01c2d3e4f"
    head_rev = script.get_revision(heads[0])
    assert head_rev.down_revision == "b2a2c3d4e5f6"
    # A2 迁移串联保持不变：AC-01b（a1b2c3d4e5f6）→ A2（a8e0519d48ef）。
    a2_rev = script.get_revision("a8e0519d48ef")
    assert a2_rev.down_revision == "a1b2c3d4e5f6"
    # 完整合并链：e4f5 → a1b2 → a8e0 → b2a1 → b2a2 → b3b01，沿链可走到 base，无断链
    chain = []
    current = head_rev
    while current is not None:
        assert current.revision not in chain
        chain.append(current.revision)
        current = script.get_revision(current.down_revision) if current.down_revision else None
    assert chain[:6] == [
        "b3b01c2d3e4f",
        "b2a2c3d4e5f6",
        "b2a1c2d3e4f5",
        "a8e0519d48ef",
        "a1b2c3d4e5f6",
        "e4f5a6b7c8d9",
    ]
    # 继续沿链可走到 base，无断链
    assert chain[-1] is not None and len(chain) >= 5
