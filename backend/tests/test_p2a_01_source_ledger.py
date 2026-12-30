"""P2a-01 来源账本回归：预览指纹、快照、段落映射、来源解析与跨账号隔离。"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from src.api.personal_memory import router as personal_memory_router
from src.api.personal_notes import router as personal_notes_router
from src.auth import CurrentUser, get_current_user
from src.database import Base, get_db
import src.models as _models  # noqa: F401
from src.models import (
    PersonalMaterialSnapshot,
    PersonalMaterialSnapshotParagraph,
    PersonalNote,
    PersonalNoteRevision,
    User,
)
from src.services import account_service
from src.services import personal_memory_service as memory_service
from src.services import personal_notes_service as notes_service
from src.services.personal_memory_service import quote_hash, split_paragraphs


@compiles(JSONB, "sqlite")
def _compile_jsonb_for_sqlite(type_, compiler, **kw):  # pragma: no cover
    return "JSON"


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
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _fk(dbapi_connection, _record):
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
        yield {"session": session, "db": facade, "user_a": user_a, "user_b": user_b}
    finally:
        session.close()
        engine.dispose()


def _client(env, user_id: str):
    app = FastAPI()
    app.include_router(personal_notes_router, prefix="/api")
    app.include_router(personal_memory_router, prefix="/api")
    holder = {"user": CurrentUser(user_id=user_id, is_authenticated=True, auth_method="jwt")}
    app.dependency_overrides[get_db] = lambda: env["db"]
    app.dependency_overrides[get_current_user] = lambda: holder["user"]
    return TestClient(app), holder


def _note(env, user_id: str, req: str, *, title: str, body: str, tags=None, event_time="2026-12-27T10:00:00+08:00"):
    res = asyncio.run(
        notes_service.create_note(
            env["db"],
            user_id=user_id,
            payload={
                "client_request_id": req,
                "title": title,
                "body": body,
                "event_time": event_time,
                "timezone": "Asia/Shanghai",
                "tags": tags or [],
            },
        )
    )
    return res.body["note"]["id"]


def _preview(client: TestClient, selection: Dict[str, Any]):
    resp = client.post("/api/personal/notes/material-preview", json=selection)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _snapshot_payload(req: str, mode: str, selection: Dict[str, Any], sha: str | None):
    payload = {
        "client_request_id": req,
        "purpose": "writing",
        "selection_mode": mode,
        "selection": selection,
    }
    if sha is not None:
        payload["expected_selection_sha256"] = sha
    return payload


def test_paragraph_mapping_crlf_emoji_whitespace_and_hash():
    body = "  第一段🙂\r\n  第二行  \r\n\r\n\r\n  第三段 same\r\n\r\n第四段 same"
    paras = split_paragraphs(body)
    assert len(paras) == 3
    assert paras[0]["char_start"] == 2
    assert paras[0]["quote"] == "第一段🙂\r\n  第二行"
    assert body[paras[0]["char_start"] : paras[0]["char_end"]] == paras[0]["quote"]
    assert paras[1]["quote"] == "第三段 same"
    assert paras[2]["quote"] == "第四段 same"
    # emoji 只计 1 个 Unicode 码点；CRLF 在原始正文中占 2 个码点
    assert paras[0]["char_end"] - paras[0]["char_start"] == len(paras[0]["quote"])
    assert quote_hash("a\r\nb") == quote_hash("a\nb")
    assert quote_hash("  e\u0301 ") == quote_hash("é")


def test_snapshot_preview_fingerprint_idempotency_and_scope(env):
    client, _ = _client(env, env["user_a"])
    ids = []
    for i in range(4):
        ids.append(
            _note(
                env,
                env["user_a"],
                f"n-{i}",
                title=f"标题{i}",
                body=f"第{i}段正文\n\n第二段🙂",
                tags=["共同"] if i < 3 else ["其他"],
                event_time=f"2026-12-{27+i:02d}T10:00:00+08:00",
            )
        )
    selection = {"include_note_ids": ids[:3], "exclude_note_ids": [ids[3]]}
    preview = _preview(client, selection)
    assert preview["item_count"] == 3
    payload = _snapshot_payload("snap-1", "include_ids", selection, preview["selection_sha256"])

    r1 = client.post("/api/personal/materials/snapshots", json=payload)
    assert r1.status_code == 201, r1.text
    body = r1.json()
    snap = body["snapshot"]
    assert snap["item_count"] == 3
    assert snap["selection_mode"] == "include_ids"
    assert snap["selection_sha256"] == preview["selection_sha256"]
    assert len(snap["snapshot_sha256"]) == 64
    assert [it["note_id"] for it in body["items"]] == ids[:3]
    assert ids[3] not in [it["note_id"] for it in body["items"]]
    assert all(it["paragraphs"][0]["quote"] for it in body["items"])

    # 幂等重放返回同一快照与当前有效性，不按新数据重建
    r2 = client.post("/api/personal/materials/snapshots", json=payload)
    assert r2.status_code == 200
    assert r2.headers.get("Idempotent-Replay") == "true"
    assert r2.json()["snapshot"]["id"] == snap["id"]
    assert r2.json()["snapshot"]["snapshot_sha256"] == snap["snapshot_sha256"]

    # 同请求键不同内容 -> 409
    changed = dict(payload)
    changed["purpose"] = "memory_extraction"
    assert client.post("/api/personal/materials/snapshots", json=changed).status_code == 409

    # 快照只存引用，不存正文副本
    para_rows = env["session"].execute(select(PersonalMaterialSnapshotParagraph)).scalars().all()
    assert para_rows
    assert not hasattr(para_rows[0], "body")
    assert not hasattr(para_rows[0], "quote")

    got = client.get(f"/api/personal/materials/snapshots/{snap['id']}")
    assert got.status_code == 200
    assert got.json()["validity"]["valid"] is True
    assert got.json()["items"][0]["paragraphs"][0]["quote"] == "第0段正文"


def test_snapshot_rejects_empty_missing_fingerprint_and_stale_preview(env):
    client, _ = _client(env, env["user_a"])
    n1 = _note(env, env["user_a"], "n1", title="一", body="段落", tags=["标签"])
    n2 = _note(env, env["user_a"], "n2", title="二", body="段落", tags=["标签"])

    # 未选择 / 空列表 / filters 空条件 / 全排除 都不得静默扩为整库
    sha = "0" * 64
    assert client.post("/api/personal/materials/snapshots", json=_snapshot_payload("e1", "include_ids", {}, sha)).status_code == 400
    assert client.post("/api/personal/materials/snapshots", json=_snapshot_payload("e2", "include_ids", {"include_note_ids": []}, sha)).status_code == 400
    assert client.post("/api/personal/materials/snapshots", json=_snapshot_payload("e3", "filters", {}, sha)).status_code == 400
    assert client.post("/api/personal/materials/snapshots", json=_snapshot_payload("e4", "filters", {"tags": []}, sha)).status_code == 400
    all_excl_sha = _preview(client, {"include_note_ids": [n1], "exclude_note_ids": [n1]})["selection_sha256"]
    assert client.post(
        "/api/personal/materials/snapshots",
        json=_snapshot_payload("e5", "include_ids", {"include_note_ids": [n1], "exclude_note_ids": [n1]}, all_excl_sha),
    ).status_code == 400

    preview = _preview(client, {"tags": ["标签"]})
    assert preview["item_count"] == 2
    missing = _snapshot_payload("m1", "include_ids", {"include_note_ids": [n1]}, None)
    assert client.post("/api/personal/materials/snapshots", json=missing).status_code == 400
    bad = _snapshot_payload("m2", "include_ids", {"include_note_ids": [n1]}, "bad")
    assert client.post("/api/personal/materials/snapshots", json=bad).status_code == 400

    # 预览后新增匹配笔记 / 修改内容 / 删除 -> 指纹变化 409
    old_sha = preview["selection_sha256"]
    n3 = _note(env, env["user_a"], "n3", title="三", body="段落", tags=["标签"])
    stale = _snapshot_payload("s1", "filters", {"tags": ["标签"]}, old_sha)
    r = client.post("/api/personal/materials/snapshots", json=stale)
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "selection_changed"

    # filters 模式明确采用过滤结果：重新预览后可创建
    preview2 = _preview(client, {"tags": ["标签"]})
    assert preview2["item_count"] == 3
    ok = client.post(
        "/api/personal/materials/snapshots",
        json=_snapshot_payload("s2", "filters", {"tags": ["标签"]}, preview2["selection_sha256"]),
    )
    assert ok.status_code == 201
    assert ok.json()["snapshot"]["item_count"] == 3

    # 修改 n2 后旧指纹失效
    asyncio.run(
        notes_service.update_note(
            env["db"],
            user_id=env["user_a"],
            note_id=n2,
            payload={
                "client_request_id": "u2",
                "expected_version": 1,
                "title": "二改",
                "body": "段落已改",
                "event_time": "2026-12-27T10:00:00+08:00",
                "timezone": "Asia/Shanghai",
                "tags": ["标签"],
            },
        )
    )
    stale2 = _snapshot_payload("s3", "filters", {"tags": ["标签"]}, preview2["selection_sha256"])
    assert client.post("/api/personal/materials/snapshots", json=stale2).status_code == 409
    # 未选 n3 但 include 显式三条（含 n3）会随内容变化；这里只验证新指纹可成功
    p3 = _preview(client, {"include_note_ids": [n1, n2]})
    assert client.post(
        "/api/personal/materials/snapshots",
        json=_snapshot_payload("s4", "include_ids", {"include_note_ids": [n1, n2]}, p3["selection_sha256"]),
    ).status_code == 201


def test_snapshot_multiple_paragraphs_resolve_and_invalid_after_delete(env):
    client_a, _ = _client(env, env["user_a"])
    client_b, _ = _client(env, env["user_b"])
    body = "第一段🙂 重复句\n\n第二段\n\n第三段 重复句"
    nid = _note(env, env["user_a"], "multi", title="多段", body=body)
    preview = _preview(client_a, {"include_note_ids": [nid]})
    r = client_a.post(
        "/api/personal/materials/snapshots",
        json=_snapshot_payload("snap-m", "include_ids", {"include_note_ids": [nid]}, preview["selection_sha256"]),
    )
    assert r.status_code == 201
    item = r.json()["items"][0]
    paras = item["paragraphs"]
    assert len(paras) == 3
    # 同篇第 1、3 段都可独立引用；重复句不混淆
    first, third = paras[0], paras[2]
    assert first["quote"] == "第一段🙂 重复句"
    assert third["quote"] == "第三段 重复句"
    assert first["paragraph_id"] != third["paragraph_id"]
    assert body[first["char_start"] : first["char_end"]] == first["quote"]
    assert body[third["char_start"] : third["char_end"]] == third["quote"]

    loc = client_a.post(
        "/api/personal/sources/locate-paragraph", json={"note_id": nid, "note_version": 1}
    )
    assert loc.status_code == 200
    assert [p["paragraph_id"] for p in loc.json()["paragraphs"]] == [
        p["paragraph_id"] for p in paras
    ]

    links = [
        {"note_id": nid, "note_version": 1, "char_start": first["char_start"], "char_end": first["char_end"], "quote_hash": first["quote_hash"]},
        {"note_id": nid, "note_version": 1, "char_start": third["char_start"], "char_end": third["char_end"], "quote_hash": third["quote_hash"]},
    ]
    res = client_a.post("/api/personal/sources/resolve", json={"links": links})
    assert res.status_code == 200
    assert [x["available"] for x in res.json()["results"]] == [True, True]
    assert res.json()["results"][0]["quote"] == "第一段🙂 重复句"
    assert res.json()["results"][1]["quote"] == "第三段 重复句"

    # 错哈希拒绝
    bad = dict(links[0], quote_hash="0" * 64)
    bad_res = client_a.post("/api/personal/sources/resolve", json={"links": [bad]}).json()["results"][0]
    assert bad_res["available"] is False and bad_res["reason"] == "source_version_mismatch"

    # 跨账号统一 404 / unavailable，不泄露存在性
    assert client_b.get(f"/api/personal/materials/snapshots/{r.json()['snapshot']['id']}").status_code == 404
    cross = client_b.post("/api/personal/sources/resolve", json={"links": links}).json()["results"]
    assert all(x["available"] is False and x["reason"] == "unavailable" for x in cross)
    assert client_b.post("/api/personal/sources/locate-paragraph", json={"note_id": nid, "note_version": 1}).status_code == 404

    # 删除来源后快照失效，不回传正文
    asyncio.run(
        notes_service.delete_note(
            env["db"], user_id=env["user_a"], note_id=nid,
            payload={"client_request_id": "del-1", "expected_version": 1, "permanent": False},
        )
    )
    got = client_a.get(f"/api/personal/materials/snapshots/{r.json()['snapshot']['id']}")
    assert got.status_code == 200
    assert got.json()["validity"]["valid"] is False
    assert got.json()["items"][0]["valid"] is False
    assert got.json()["items"][0]["paragraphs"] == []
    assert got.json()["snapshot"]["invalidated_at"] is not None
    assert "第一段" not in got.text

    # 删除后解析也失败
    after = client_a.post("/api/personal/sources/resolve", json={"links": links}).json()["results"]
    assert all(x["available"] is False for x in after)


def test_snapshot_pagination_and_stable_sha(env):
    client, _ = _client(env, env["user_a"])
    ids = [_note(env, env["user_a"], f"p{i}", title=f"题{i}", body=f"段{i}\n\n补充{i}") for i in range(3)]
    preview = _preview(client, {"include_note_ids": ids})
    payload = _snapshot_payload("pg", "include_ids", {"include_note_ids": ids}, preview["selection_sha256"])
    r1 = client.post("/api/personal/materials/snapshots", json=payload).json()
    page1 = client.get(f"/api/personal/materials/snapshots/{r1['snapshot']['id']}/items?limit=2")
    assert page1.status_code == 200
    assert len(page1.json()["items"]) == 2 and page1.json()["next_cursor"] == "2"
    page2 = client.get(
        f"/api/personal/materials/snapshots/{r1['snapshot']['id']}/items?limit=2&cursor=2"
    )
    assert len(page2.json()["items"]) == 1 and page2.json()["next_cursor"] is None
    all_paras = [p["paragraph_id"] for it in r1["items"] for p in it["paragraphs"]]
    ids_from_pages = [p["paragraph_id"] for it in page1.json()["items"] + page2.json()["items"] for p in it["paragraphs"]]
    assert all_paras == ids_from_pages

    # 相同输入再次创建（新 request id）应生成相同 snapshot_sha256
    payload2 = dict(payload, client_request_id="pg-2")
    r2 = client.post("/api/personal/materials/snapshots", json=payload2).json()
    assert r2["snapshot"]["snapshot_sha256"] == r1["snapshot"]["snapshot_sha256"]


def test_filters_whitespace_all_excluded_stale_and_invalid_types_return_400(env):
    client, _ = _client(env, env["user_a"])
    n1 = _note(env, env["user_a"], "f1", title="一", body="检索词 合成", tags=["共同"])
    n2 = _note(env, env["user_a"], "f2", title="二", body="另一条", tags=["其他"])

    # 空白 q / 空白标签必须按规范化后的条件判空，不能冻结整库
    for selection in ({"q": "   "}, {"tags": ["   ", "\t"]}, {"tags": ["  "], "tag_mode": "all"}):
        preview = _preview(client, selection)
        payload = _snapshot_payload(
            f"ws-{len(str(selection))}", "filters", selection, preview["selection_sha256"]
        )
        resp = client.post("/api/personal/materials/snapshots", json=payload)
        assert resp.status_code == 400, resp.text
        assert resp.json()["detail"]["code"] == "filter_required"

    # 全排除：有效筛选但结果为空 -> 400 empty_selection（而不是冻结为空快照）
    preview = _preview(client, {"exclude_note_ids": [n1, n2]})
    assert preview["item_count"] == 0
    resp = client.post(
        "/api/personal/materials/snapshots",
        json=_snapshot_payload(
            "all-excluded",
            "filters",
            {"exclude_note_ids": [n1, n2]},
            preview["selection_sha256"],
        ),
    )
    assert resp.status_code == 400 and resp.json()["detail"]["code"] == "empty_selection"

    # 删除最后一条后，持旧指纹创建必须 409 selection_changed，不能继续冻结旧内容
    n3 = _note(env, env["user_a"], "f3", title="待删", body="唯一筛选命中词")
    preview = _preview(client, {"q": "唯一筛选命中词"})
    assert preview["item_count"] == 1
    asyncio.run(
        notes_service.delete_note(
            env["db"],
            user_id=env["user_a"],
            note_id=n3,
            payload={"client_request_id": "del-last", "expected_version": 1, "permanent": True},
        )
    )
    stale = client.post(
        "/api/personal/materials/snapshots",
        json=_snapshot_payload(
            "deleted-last-stale",
            "filters",
            {"q": "唯一筛选命中词"},
            preview["selection_sha256"],
        ),
    )
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"]["code"] == "selection_changed"
    assert "唯一筛选命中词" not in stale.text

    # 异常参数类型统一 400，不产生 500
    bad_cases = [
        ("filters", {"q": ["bad"]}),
        ("filters", {"tags": "bad"}),
        ("filters", {"tags": [123]}),
        ("filters", {"exclude_note_ids": "bad"}),
        ("filters", {"date": 123}),
        ("filters", {"include_note_ids": [n1]}),
        ("include_ids", {"include_note_ids": "bad"}),
        ("include_ids", {"include_note_ids": [123]}),
        ("include_ids", {"include_note_ids": []}),
    ]
    for idx, (mode, selection) in enumerate(bad_cases):
        payload = _snapshot_payload(f"bad-type-{idx}", mode, selection, "0" * 64)
        response = client.post("/api/personal/materials/snapshots", json=payload)
        assert response.status_code == 400, (selection, response.text)
        assert response.json()["detail"]["code"] in {
            "invalid_request",
            "invalid_tags",
            "invalid_selection",
            "invalid_range",
            "empty_selection",
        }


def test_withdrawn_snapshot_detail_pagination_and_replay_reject_content(env):
    from datetime import datetime, timezone

    from src.models import PersonalMaterialSnapshot

    client, _ = _client(env, env["user_a"])
    nid = _note(env, env["user_a"], "withdraw-note", title="撤回来源", body="绝对不应返回的原文摘录")
    preview = _preview(client, {"include_note_ids": [nid]})
    payload = _snapshot_payload(
        "withdraw-snap", "include_ids", {"include_note_ids": [nid]}, preview["selection_sha256"]
    )
    created = client.post("/api/personal/materials/snapshots", json=payload)
    assert created.status_code == 201
    sid = created.json()["snapshot"]["id"]

    row = env["session"].get(PersonalMaterialSnapshot, sid)
    row.invalidated_at = datetime.now(timezone.utc)
    row.invalid_reason = "withdrawn"
    env["session"].commit()

    replay = client.post("/api/personal/materials/snapshots", json=payload)
    assert replay.status_code == 200, replay.text
    detail = client.get(f"/api/personal/materials/snapshots/{sid}")
    paged = client.get(f"/api/personal/materials/snapshots/{sid}/items?limit=10")
    for resp in (replay, detail, paged):
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["validity"]["valid"] is False
        assert body["validity"]["withdrawn"] is True
        assert body["validity"]["invalid_reason"] == "withdrawn"
        assert all(item["valid"] is False and item["paragraphs"] == [] for item in body["items"])
        assert "绝对不应返回的原文摘录" not in resp.text
    assert replay.json()["snapshot"]["invalid_reason"] == "withdrawn"
    assert detail.json()["snapshot"]["invalid_reason"] == "withdrawn"


def test_same_request_concurrent_replay_conflict_and_other_integrity_error(env, monkeypatch):
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session

    from src.models import PersonalMaterialSnapshot
    from src.services import personal_memory_service as mem_svc

    user = env["user_a"]
    nid = _note(env, user, "race-note", title="并发", body="并发快照正文")
    client, _ = _client(env, user)
    params = {"include_note_ids": [nid]}
    preview = _preview(client, params)
    payload = _snapshot_payload("same-key", "include_ids", params, preview["selection_sha256"])

    db = env["db"]
    original_flush = db.flush

    async def interleave():
        db.flush = original_flush
        with Session(env["session"].get_bind()) as second:
            sibling = _AsyncFacade(second)
            winner = await mem_svc.create_snapshot(sibling, user_id=user, payload=payload)
            assert winner.status_code == 201
        await original_flush()

    db.flush = interleave
    replay = asyncio.run(mem_svc.create_snapshot(db, user_id=user, payload=payload))
    assert replay.status_code == 200 and replay.replay is True
    assert replay.body["validity"]["valid"] is True
    assert env["session"].query(PersonalMaterialSnapshot).count() == 1

    # 同 key 不同内容 -> 409，不覆盖首次快照
    conflict_payload = dict(payload, purpose="selection_export")
    conflict = client.post("/api/personal/materials/snapshots", json=conflict_payload)
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "idempotency_conflict"

    # 其他数据库完整性错误必须原样抛出，不伪装为并发冲突或成功
    nid2 = _note(env, user, "other-error-note", title="错误", body="其他完整性错误")
    params2 = {"include_note_ids": [nid2]}
    preview2 = _preview(client, params2)
    payload2 = _snapshot_payload("other-error", "include_ids", params2, preview2["selection_sha256"])
    db2 = env["db"]
    original_flush2 = db2.flush

    async def bad_flush():
        db2.flush = original_flush2
        raise IntegrityError("simulated other constraint", {}, Exception("other_constraint"))

    db2.flush = bad_flush
    with pytest.raises(IntegrityError):
        asyncio.run(mem_svc.create_snapshot(db2, user_id=user, payload=payload2))
    assert env["session"].query(PersonalMaterialSnapshot).filter_by(client_request_id="other-error").count() == 0


def test_delete_before_first_flush_rejects_creation_without_body(env):
    from sqlalchemy.orm import Session

    from src.models import PersonalMaterialSnapshot
    from src.services import personal_memory_service as mem_svc

    user = env["user_a"]
    nid = _note(env, user, "race-delete-note", title="先删", body="不应返回的正文")
    client, _ = _client(env, user)
    params = {"include_note_ids": [nid]}
    preview = _preview(client, params)
    payload = _snapshot_payload("delete-before-flush", "include_ids", params, preview["selection_sha256"])

    db = env["db"]
    original_flush = db.flush

    async def interleave():
        db.flush = original_flush
        with Session(env["session"].get_bind()) as second:
            sibling = _AsyncFacade(second)
            deletion = await notes_service.delete_note(
                sibling,
                user_id=user,
                note_id=nid,
                payload={"client_request_id": "delete-race", "expected_version": 1, "permanent": True},
            )
            assert deletion.status_code == 200
        await original_flush()

    db.flush = interleave
    with pytest.raises(mem_svc.PersonalMemoryError) as exc_info:
        asyncio.run(mem_svc.create_snapshot(db, user_id=user, payload=payload))
    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "selection_changed"
    assert "不应返回的正文" not in str(exc_info.value)
    assert env["session"].query(PersonalMaterialSnapshot).filter_by(client_request_id="delete-before-flush").count() == 0


def test_create_then_delete_snapshot_replay_and_pagination_no_quote(env):
    from src.models import PersonalMaterialSnapshot

    user = env["user_a"]
    client, _ = _client(env, user)
    nid = _note(env, user, "create-delete-note", title="创建后删", body="创建后立即删除的正文摘录")
    preview = _preview(client, {"include_note_ids": [nid]})
    payload = _snapshot_payload(
        "create-delete-snap", "include_ids", {"include_note_ids": [nid]}, preview["selection_sha256"]
    )
    created = client.post("/api/personal/materials/snapshots", json=payload)
    assert created.status_code == 201
    sid = created.json()["snapshot"]["id"]
    asyncio.run(
        notes_service.delete_note(
            env["db"],
            user_id=user,
            note_id=nid,
            payload={"client_request_id": "del-after-create", "expected_version": 1, "permanent": True},
        )
    )
    # 先重放（尚未 GET 标记失效），再查详情与分页，全部拒绝原文摘录
    replay = client.post("/api/personal/materials/snapshots", json=payload)
    assert replay.status_code == 200, replay.text
    detail = client.get(f"/api/personal/materials/snapshots/{sid}")
    paged = client.get(f"/api/personal/materials/snapshots/{sid}/items?limit=10")
    for resp in (replay, detail, paged):
        body = resp.json()
        assert body["validity"]["valid"] is False
        assert all(item["valid"] is False and item["paragraphs"] == [] for item in body["items"])
        assert "创建后立即删除的正文摘录" not in resp.text
    assert env["session"].get(PersonalMaterialSnapshot, sid).invalid_reason == "source_deleted"


# ---------------------------------------------------------------------------
# A1b（review-e296de9 §3）：快照失效语义统一、读取顺序无关、隐私最小化
# ---------------------------------------------------------------------------

A1B_MARKER = "SYNTHETIC-A1B-QUERY-检索词"


def _a1b_two_note_filter_snapshot(env, client, req: str = "a1b-snap"):
    """两篇同关键词随笔 + filters(q) 快照，复现复核反例结构。"""
    n1 = _note(
        env, env["user_a"], req + "-n1", title="甲随笔",
        body=f"甲正文 {A1B_MARKER}\n\n甲第二段",
    )
    n2 = _note(
        env, env["user_a"], req + "-n2", title="乙随笔",
        body=f"乙正文 {A1B_MARKER}\n\n乙第二段",
    )
    selection = {"q": A1B_MARKER}
    preview = _preview(client, selection)
    payload = _snapshot_payload(
        req, "filters", selection, preview["selection_sha256"]
    )
    created = client.post("/api/personal/materials/snapshots", json=payload)
    assert created.status_code == 201, created.text
    sid = created.json()["snapshot"]["id"]
    return n1, n2, sid, payload


def _a1b_delete_note(env, note_id: str, req: str, *, permanent: bool = True):
    return asyncio.run(
        notes_service.delete_note(
            env["db"],
            user_id=env["user_a"],
            note_id=note_id,
            payload={
                "client_request_id": req,
                "expected_version": 1,
                "permanent": permanent,
            },
        )
    )


def _a1b_export_snapshot_ids(env):
    data = asyncio.run(account_service.export_user_data(env["db"], env["user_a"]))
    ledger = data["personal_source_ledger"]
    return [row["id"] for row in ledger["snapshots"]], ledger


def _assert_a1b_invalid_detail(resp):
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["validity"]["valid"] is False
    assert body["validity"]["invalid_reason"] == "source_deleted"
    assert body["snapshot"]["invalidated_at"] is not None
    assert body["snapshot"]["invalid_reason"] == "source_deleted"
    # 失效详情最小化 selection_spec：不回传合成查询词/原文片段
    spec = body["snapshot"]["selection_spec"]
    assert spec.get("redacted") is True
    assert A1B_MARKER not in resp.text
    assert "甲正文" not in resp.text and "乙正文" not in resp.text
    # 整批无摘录（含未删除的另一篇来源）
    assert all(
        item["valid"] is False and item["paragraphs"] == []
        for item in body["items"]
    )


def _assert_a1b_invalid_page(resp):
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["validity"]["valid"] is False
    assert body["validity"]["invalid_reason"] == "source_deleted"
    assert body["selection_spec"].get("redacted") is True
    assert A1B_MARKER not in resp.text
    assert "甲正文" not in resp.text and "乙正文" not in resp.text
    assert all(
        item["valid"] is False and item["paragraphs"] == []
        for item in body["items"]
    )


@pytest.mark.parametrize("first_action", ["export", "page", "detail", "replay"])
def test_a1b_delete_invalidates_batch_independent_of_read_order(env, first_action):
    client, _ = _client(env, env["user_a"])
    n1, n2, sid, payload = _a1b_two_note_filter_snapshot(env, client)
    url = f"/api/personal/materials/snapshots/{sid}"

    # 删除事务提交后、任何读取接口被调用前：权威失效标记已落库。
    deleted = _a1b_delete_note(env, n1, "a1b-del-1", permanent=True)
    assert deleted.status_code == 200
    env["session"].expire_all()
    row = env["session"].get(PersonalMaterialSnapshot, sid)
    assert row.invalidated_at is not None
    assert row.invalid_reason == "source_deleted"

    # 四种“第一个调用的接口”顺序：先导出 / 先分页 / 先详情 / 未读直接幂等重放
    if first_action == "export":
        ids, ledger = _a1b_export_snapshot_ids(env)
        assert ids == []
        assert A1B_MARKER not in json.dumps(ledger["snapshots"], ensure_ascii=False)
    elif first_action == "page":
        _assert_a1b_invalid_page(client.get(url + "/items?limit=10"))
    elif first_action == "detail":
        _assert_a1b_invalid_detail(client.get(url))
    else:
        replay = client.post("/api/personal/materials/snapshots", json=payload)
        assert replay.status_code == 200, replay.text
        _assert_a1b_invalid_detail(replay)

    # 任意顺序之后，再统一走全部入口：导出一致为空，详情/分页/重放均无摘录。
    ids, ledger = _a1b_export_snapshot_ids(env)
    assert ids == []
    assert A1B_MARKER not in json.dumps(ledger["snapshots"], ensure_ascii=False)

    _assert_a1b_invalid_detail(client.get(url))
    _assert_a1b_invalid_page(client.get(url + "/items?limit=10"))
    replay = client.post("/api/personal/materials/snapshots", json=payload)
    assert replay.status_code == 200
    _assert_a1b_invalid_detail(replay)

    # 未删除的另一篇笔记仍为 active（删除只影响被删来源与含它的快照整批）。
    detail_n2 = asyncio.run(
        notes_service.get_note_detail(env["db"], user_id=env["user_a"], note_id=n2)
    )
    assert detail_n2["note"]["delete_state"] == "active"


def test_a1b_permanent_delete_vs_authorization_withdrawal_separate(env):
    client, _ = _client(env, env["user_a"])

    # 情形一：永久删除笔记 → source_deleted，笔记/修订清除，快照整批失效且导出不可见
    n1 = _note(env, env["user_a"], "a1b-perm-n1", title="永久删", body="永久删除正文 A1B")
    prev1 = _preview(client, {"include_note_ids": [n1]})
    payload1 = _snapshot_payload(
        "a1b-perm-snap", "include_ids",
        {"include_note_ids": [n1]}, prev1["selection_sha256"],
    )
    sid1 = client.post("/api/personal/materials/snapshots", json=payload1).json()["snapshot"]["id"]
    _a1b_delete_note(env, n1, "a1b-perm-del", permanent=True)
    env["session"].expire_all()
    assert env["session"].get(PersonalNote, n1).delete_state == "deleted"
    assert (
        env["session"].query(PersonalNoteRevision)
        .filter_by(note_id=n1).count()
    ) == 0
    assert env["session"].get(PersonalMaterialSnapshot, sid1).invalid_reason == "source_deleted"

    ids1, _ = _a1b_export_snapshot_ids(env)
    assert sid1 not in ids1
    detail1 = client.get(f"/api/personal/materials/snapshots/{sid1}")
    assert "永久删除正文 A1B" not in detail1.text
    assert detail1.json()["snapshot"]["selection_spec"]["redacted"] is True

    # 情形二：仅撤回快照使用授权（withdrawn）→ 笔记保留、整库导出仍含正文；
    # 快照在详情/分页/重放/账号导出中按失效处理且无摘录，绝不误删笔记。
    n2 = _note(env, env["user_a"], "a1b-with-n2", title="撤回授权", body="撤回授权但保留的正文 A1B")
    prev2 = _preview(client, {"include_note_ids": [n2]})
    payload2 = _snapshot_payload(
        "a1b-with-snap", "include_ids",
        {"include_note_ids": [n2]}, prev2["selection_sha256"],
    )
    sid2 = client.post("/api/personal/materials/snapshots", json=payload2).json()["snapshot"]["id"]
    asyncio.run(
        memory_service.withdraw_snapshot_authorization(
            env["db"], user_id=env["user_a"], snapshot_id=sid2
        )
    )
    env["session"].expire_all()
    note2 = env["session"].get(PersonalNote, n2)
    assert note2.delete_state == "active"
    assert (
        env["session"].query(PersonalNoteRevision)
        .filter_by(note_id=n2).count()
    ) == 1

    notes_export = asyncio.run(
        notes_service.export_notes(env["db"], user_id=env["user_a"], fmt="json")
    )
    assert any(item["id"] == n2 for item in notes_export["notes"])
    assert "撤回授权但保留的正文 A1B" in json.dumps(notes_export, ensure_ascii=False)

    detail2 = client.get(f"/api/personal/materials/snapshots/{sid2}")
    body2 = detail2.json()
    assert body2["validity"]["valid"] is False
    assert body2["validity"]["withdrawn"] is True
    assert body2["snapshot"]["invalid_reason"] == "withdrawn"
    assert "撤回授权但保留的正文 A1B" not in detail2.text

    page2 = client.get(f"/api/personal/materials/snapshots/{sid2}/items?limit=10")
    assert page2.status_code == 200
    assert page2.json()["validity"]["withdrawn"] is True
    assert all(item["paragraphs"] == [] for item in page2.json()["items"])
    assert "撤回授权但保留的正文 A1B" not in page2.text

    replay2 = client.post("/api/personal/materials/snapshots", json=payload2)
    assert replay2.status_code == 200
    assert replay2.json()["validity"]["withdrawn"] is True
    assert "撤回授权但保留的正文 A1B" not in replay2.text

    ids2, _ = _a1b_export_snapshot_ids(env)
    assert sid2 not in ids2
    # 撤回授权不影响其他有效快照：这里两个快照均失效，导出为空但不删任何笔记。
    assert ids2 == []
    assert env["session"].get(PersonalNote, n2).delete_state == "active"


def test_a1b_ensure_snapshot_usable_precheck_blocks_generation(env):
    client, _ = _client(env, env["user_a"])
    n1 = _note(env, env["user_a"], "a1b-pre-n1", title="生成前复核", body="生成前复核正文 A1B")
    preview = _preview(client, {"include_note_ids": [n1]})
    payload = _snapshot_payload(
        "a1b-pre-snap", "include_ids",
        {"include_note_ids": [n1]}, preview["selection_sha256"],
    )
    sid = client.post("/api/personal/materials/snapshots", json=payload).json()["snapshot"]["id"]

    usable = asyncio.run(
        memory_service.ensure_snapshot_usable(
            env["db"], user_id=env["user_a"], snapshot_id=sid
        )
    )
    assert usable.id == sid

    _a1b_delete_note(env, n1, "a1b-pre-del", permanent=True)
    with pytest.raises(memory_service.PersonalMemoryError) as exc_info:
        asyncio.run(
            memory_service.ensure_snapshot_usable(
                env["db"], user_id=env["user_a"], snapshot_id=sid
            )
        )
    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "snapshot_invalidated"
    assert exc_info.value.extra["invalid_reason"] == "source_deleted"

    # 授权撤回对应独立错误码，且同样阻断生成。
    n2 = _note(env, env["user_a"], "a1b-pre-n2", title="撤回生成", body="撤回生成正文 A1B")
    preview2 = _preview(client, {"include_note_ids": [n2]})
    payload2 = _snapshot_payload(
        "a1b-pre-snap2", "include_ids",
        {"include_note_ids": [n2]}, preview2["selection_sha256"],
    )
    sid2 = client.post("/api/personal/materials/snapshots", json=payload2).json()["snapshot"]["id"]
    asyncio.run(
        memory_service.withdraw_snapshot_authorization(
            env["db"], user_id=env["user_a"], snapshot_id=sid2
        )
    )
    with pytest.raises(memory_service.PersonalMemoryError) as exc_info2:
        asyncio.run(
            memory_service.ensure_snapshot_usable(
                env["db"], user_id=env["user_a"], snapshot_id=sid2
            )
        )
    assert exc_info2.value.code == "snapshot_withdrawn"