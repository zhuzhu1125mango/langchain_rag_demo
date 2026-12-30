"""P2a-01 来源账本回归：预览指纹、快照、段落映射、来源解析与跨账号隔离。"""

from __future__ import annotations

import asyncio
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
from src.models import PersonalMaterialSnapshotParagraph, User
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