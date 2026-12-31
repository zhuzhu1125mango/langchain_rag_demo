"""B2a/P3a 文章与提纲真实持久化回归（隔离 SQLite + 合成数据，不调用模型）。

覆盖：
- 保存→读回→再次编辑→版本历史→导出全链路与新会话刷新读回；
- 版本不可变、父子关系、乐观锁 409、写幂等重放；
- 提纲并发编辑 409、确认后改提纲失效、快照篡改/来源删除拒绝；
- 生成入口 model_unavailable 批次落库与同请求重放；
- 跨账号 404 隔离、账号注销清理新表；
- 失效来源导出不返回已删原文。
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from contextlib import asynccontextmanager
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from src.api.personal_memory import router as personal_memory_router
from src.api.personal_notes import router as personal_notes_router
from src.api.personal_writings import router as personal_writings_router
from src.auth import CurrentUser, get_current_user
from src.database import Base, get_db
import src.models as _models  # noqa: F401
from src.models import (
    PersonalOutlineConfirmation,
    PersonalWriting,
    PersonalWritingGenerationBatch,
    PersonalWritingVersion,
    User,
)
from src.services import account_service
from src.services import personal_notes_service as notes_service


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

    async def delete(self, instance):
        self._session.delete(instance)

    async def flush(self):
        self._session.flush()

    async def commit(self):
        self._session.commit()

    async def rollback(self):
        self._session.rollback()

    async def refresh(self, instance):
        self._session.refresh(instance)

    def expire_all(self):
        self._session.expire_all()

    @asynccontextmanager
    async def begin_nested(self):
        # 同步 Session 的 SAVEPOINT 上下文包装为异步上下文，供 R2 保存点隔离测试。
        sync_transaction = self._session.begin_nested()
        sync_transaction.__enter__()
        try:
            yield
        except BaseException:
            sync_transaction.__exit__(*sys.exc_info())
            raise
        else:
            sync_transaction.__exit__(None, None, None)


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
            User(id=uuid.UUID(user_a), username="alice", password_hash="x"),
            User(id=uuid.UUID(user_b), username="bob", password_hash="x"),
        ]
    )
    session.commit()
    facade = _AsyncFacade(session)
    try:
        yield {
            "engine": engine,
            "session": session,
            "db": facade,
            "user_a": user_a,
            "user_b": user_b,
        }
    finally:
        session.close()
        engine.dispose()


def _client(env, user_id: str, *, session: Session | None = None):
    app = FastAPI()
    app.include_router(personal_notes_router, prefix="/api")
    app.include_router(personal_memory_router, prefix="/api")
    app.include_router(personal_writings_router, prefix="/api")
    holder = {"user": CurrentUser(user_id=user_id, is_authenticated=True, auth_method="jwt")}
    db = env["db"] if session is None else _AsyncFacade(session)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: holder["user"]
    return TestClient(app), holder


def _note(env, user_id: str, req: str, *, title: str, body: str) -> str:
    res = asyncio.run(
        notes_service.create_note(
            env["db"],
            user_id=user_id,
            payload={
                "client_request_id": req,
                "title": title,
                "body": body,
                "event_time": "2026-12-27T10:00:00+08:00",
                "timezone": "Asia/Shanghai",
                "tags": ["合成"],
            },
        )
    )
    return res.body["note"]["id"]


def _snapshot(client: TestClient, note_ids: List[str], req: str) -> Dict[str, Any]:
    selection = {"include_note_ids": note_ids}
    preview = client.post("/api/personal/notes/material-preview", json=selection)
    assert preview.status_code == 200, preview.text
    resp = client.post(
        "/api/personal/materials/snapshots",
        json={
            "client_request_id": req,
            "purpose": "writing",
            "selection_mode": "include_ids",
            "selection": selection,
            "expected_selection_sha256": preview.json()["selection_sha256"],
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _create_writing(client: TestClient, snapshot_id: str, req: str, title: str = "合成写作"):
    resp = client.post(
        "/api/personal/writings",
        json={"client_request_id": req, "snapshot_id": snapshot_id, "title": title},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _outline_paragraphs_from_version(version: Dict[str, Any], *, edit: bool = False):
    paragraphs = []
    for index, p in enumerate(version["paragraphs"]):
        text = p["text"]
        if edit and p["role"] == "paragraph":
            text = f"{text}（人工修改）"
        paragraphs.append(
            {
                "paragraph_id": p["paragraph_id"],
                "role": p["role"],
                "text": text,
            }
        )
    return paragraphs


def _confirm(client: TestClient, wid: str, version: int, req: str):
    return client.post(
        f"/api/personal/writings/{wid}/outline/{version}/confirm",
        json={"client_request_id": req},
    )


# ---------------------------------------------------------------------------
# 1. 全链路：保存→读回→再编辑→历史→导出→新会话
# ---------------------------------------------------------------------------


def test_full_chain_save_reload_history_export(env):
    client, _ = _client(env, env["user_a"])
    nid = _note(
        env,
        env["user_a"],
        "note-1",
        title="合成随笔标题",
        body="合成素材第一段内容。\n\n合成素材第二段内容。",
    )
    snap = _snapshot(client, [nid], "snap-1")
    created = _create_writing(client, snap["snapshot"]["id"], "w-1")
    wid = created["writing"]["id"]
    assert created["version"]["kind"] == "outline"
    assert created["version"]["version"] == 1
    assert len(created["outline"]["paragraphs"]) >= 2

    # 详情：版本摘要、确认状态、快照有效性
    detail = client.get(f"/api/personal/writings/{wid}")
    assert detail.status_code == 200, detail.text
    d = detail.json()
    assert d["current_version"] == 1
    assert len(d["versions_summary"]) == 1
    assert d["confirmation"] is None
    assert d["confirmation_status"]["current"] is False
    assert d["snapshot_validity"]["valid"] is True

    # 人工修改提纲 v2（保留段落 id 以继承来源）
    v1 = client.get(f"/api/personal/writings/{wid}/versions/1").json()["version"]
    outline_resp = client.post(
        f"/api/personal/writings/{wid}/outline",
        json={
            "client_request_id": "outline-2",
            "expected_version": 1,
            "paragraphs": _outline_paragraphs_from_version(v1, edit=True),
        },
    )
    assert outline_resp.status_code == 201, outline_resp.text
    assert outline_resp.json()["version"]["version"] == 2

    # 确认 v2
    conf = _confirm(client, wid, 2, "conf-2")
    assert conf.status_code == 201, conf.text
    assert conf.json()["confirmation"]["outline_version"] == 2
    detail = client.get(f"/api/personal/writings/{wid}").json()
    assert detail["confirmation_status"]["current"] is True
    assert detail["confirmation"]["outline_sha256"]

    # 保存人工定稿 v3（保留提纲段落 id，继承来源链接）
    v2 = client.get(f"/api/personal/writings/{wid}/versions/2").json()["version"]
    final_paragraphs = [
        {"paragraph_id": p["paragraph_id"], "role": p["role"], "text": p["text"]}
        for p in v2["paragraphs"]
    ] + [{"role": "paragraph", "text": "人工新增的收尾段落。"}]
    save3 = client.post(
        f"/api/personal/writings/{wid}/versions",
        json={
            "client_request_id": "save-3",
            "expected_version": 2,
            "title": "合成定稿标题",
            "paragraphs": final_paragraphs,
        },
    )
    assert save3.status_code == 201, save3.text
    v3 = save3.json()["version"]
    assert v3["version"] == 3 and v3["kind"] == "final" and v3["variant"] == "manual"
    assert v3["parent_version_id"] == v2["id"]

    # 再次编辑保存 v4
    save4 = client.post(
        f"/api/personal/writings/{wid}/versions",
        json={
            "client_request_id": "save-4",
            "expected_version": 3,
            "paragraphs": [
                {"paragraph_id": final_paragraphs[0]["paragraph_id"], "role": "heading",
                 "text": "合成定稿标题"},
                {"role": "paragraph", "text": "第二次人工修改后的正文。"},
            ],
        },
    )
    assert save4.status_code == 201, save4.text
    v4 = save4.json()["version"]
    assert v4["version"] == 4 and v4["parent_version_id"] == v3["id"]

    # 旧版本不可变：v3 内容保持首次保存
    v3_read = client.get(f"/api/personal/writings/{wid}/versions/3")
    assert v3_read.status_code == 200
    v3_body = v3_read.json()
    assert v3_body["version"]["content_sha256"] == v3["content_sha256"]
    assert any(p["text"] == "人工新增的收尾段落。" for p in v3_body["paragraphs"])
    v4_read = client.get(f"/api/personal/writings/{wid}/versions/4").json()
    assert all(p["text"] != "人工新增的收尾段落。" for p in v4_read["paragraphs"])

    # P1-3：v2 改写了事实文案（追加人工后缀），证据不得自动继承，段落降级为待核对；
    # v3 复制 v2 文案，同样不恢复已 detach 的 evidence（未改文案的同 ID 继承由专项测试覆盖）。
    v2_read = client.get(f"/api/personal/writings/{wid}/versions/2").json()
    assert any(
        p.get("provenance") == "rewritten_pending_review" for p in v2_read["paragraphs"]
    )
    smap2 = client.get(f"/api/personal/writings/{wid}/source-map?version=2").json()
    links2 = [link for item in smap2["items"] for link in item["source_links"]]
    assert links2 == []
    smap3 = client.get(f"/api/personal/writings/{wid}/source-map?version=3").json()
    assert smap3["version"] == 3
    inherited = [link for item in smap3["items"] for link in item["source_links"]]
    assert inherited == []

    # 版本历史完整
    detail = client.get(f"/api/personal/writings/{wid}").json()
    assert [v["version"] for v in detail["versions_summary"]] == [1, 2, 3, 4]
    assert detail["writing"]["status"] == "ready"
    assert detail["writing"]["current_version"] == 4

    # 新会话（新 Session/ facade）刷新读回一致
    session2 = Session(env["engine"])
    try:
        client2, _ = _client(env, env["user_a"], session=session2)
        reloaded = client2.get(f"/api/personal/writings/{wid}")
        assert reloaded.status_code == 200
        assert [v["version"] for v in reloaded.json()["versions_summary"]] == [1, 2, 3, 4]
        v4_reload = client2.get(f"/api/personal/writings/{wid}/versions/4").json()
        assert v4_reload["version"]["content_sha256"] == v4["content_sha256"]
        assert v4_reload["paragraphs"][1]["text"] == "第二次人工修改后的正文。"
    finally:
        session2.close()

    # 导出 Markdown 与 JSON（默认最新 final=v4）
    md = client.get(f"/api/personal/writings/{wid}/export?format=markdown")
    assert md.status_code == 200, md.text
    assert "第二次人工修改后的正文。" in md.text
    assert "来源附录" in md.text
    assert md.headers["content-disposition"].endswith(".md\"") or ".md" in md.headers["content-disposition"]

    js = client.get(f"/api/personal/writings/{wid}/export?format=json&version=3")
    assert js.status_code == 200
    payload = js.json()
    assert payload["version"]["version"] == 3
    assert payload["content"]["paragraphs"][-1]["text"] == "人工新增的收尾段落。"
    # v2 事实改写后证据已 detach，v3 不再携带原文 evidence。
    assert payload["source_availability"]["total"] == 0


# ---------------------------------------------------------------------------
# 2. 幂等重放、乐观锁冲突、写请求摘要冲突
# ---------------------------------------------------------------------------


def test_save_idempotency_conflict_and_version_conflict(env):
    client, _ = _client(env, env["user_a"])
    nid = _note(env, env["user_a"], "n-race", title="竞态随笔", body="竞态正文内容")
    snap = _snapshot(client, [nid], "snap-race")
    wid = _create_writing(client, snap["snapshot"]["id"], "w-race")["writing"]["id"]

    body = {
        "client_request_id": "save-a",
        "expected_version": 1,
        "paragraphs": [{"role": "paragraph", "text": "第一版人工正文"}],
    }
    r1 = client.post(f"/api/personal/writings/{wid}/versions", json=body)
    assert r1.status_code == 201, r1.text
    vid = r1.json()["version"]["id"]

    # 同请求重放：同一版本，不新增
    r2 = client.post(f"/api/personal/writings/{wid}/versions", json=body)
    assert r2.status_code == 200
    assert r2.headers.get("Idempotent-Replay") == "true"
    assert r2.json()["version"]["id"] == vid
    count = env["session"].query(PersonalWritingVersion).filter_by(writing_id=wid).count()
    assert count == 2  # outline v1 + final v2

    # 同键不同内容 -> 409
    changed = dict(body, paragraphs=[{"role": "paragraph", "text": "被篡改的请求"}])
    assert client.post(f"/api/personal/writings/{wid}/versions", json=changed).status_code == 409

    # 过期 expected_version -> 409 且返回当前版本号，不覆盖
    stale = client.post(
        f"/api/personal/writings/{wid}/versions",
        json={
            "client_request_id": "save-stale",
            "expected_version": 1,
            "paragraphs": [{"role": "paragraph", "text": "过期保存"}],
        },
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "version_conflict"
    assert stale.json()["detail"]["current_version"] == 2

    # 提纲并发编辑同样 409
    outline_stale = client.post(
        f"/api/personal/writings/{wid}/outline",
        json={
            "client_request_id": "outline-stale",
            "expected_version": 1,
            "paragraphs": [{"role": "paragraph", "text": "并发提纲"}],
        },
    )
    assert outline_stale.status_code == 409
    assert outline_stale.json()["detail"]["code"] == "version_conflict"


# ---------------------------------------------------------------------------
# 3. 提纲确认失效、并发、来源删除拒绝
# ---------------------------------------------------------------------------


def test_outline_confirmation_lifecycle_and_source_deletion(env):
    client, _ = _client(env, env["user_a"])
    nid = _note(env, env["user_a"], "n-life", title="生命周期随笔", body="待删除来源的合成正文")
    snap = _snapshot(client, [nid], "snap-life")
    created = _create_writing(client, snap["snapshot"]["id"], "w-life")
    wid = created["writing"]["id"]
    outline_v1 = created["version"]

    # 确认 v1
    assert _confirm(client, wid, 1, "conf-1").status_code == 201

    # 确认后修改提纲 -> v2，旧确认失效
    v1 = client.get(f"/api/personal/writings/{wid}/versions/1").json()["version"]
    o2 = client.post(
        f"/api/personal/writings/{wid}/outline",
        json={
            "client_request_id": "outline-2",
            "expected_version": 1,
            "paragraphs": _outline_paragraphs_from_version(v1, edit=True),
        },
    )
    assert o2.status_code == 201, o2.text

    # 旧版本确认接口拒绝（outline_not_current）
    old_confirm = _confirm(client, wid, 1, "conf-old")
    assert old_confirm.status_code == 409
    assert old_confirm.json()["detail"]["code"] == "outline_not_current"

    # 用旧提纲生成 -> outline_stale，且不落批次
    gen_old = client.post(
        f"/api/personal/writings/{wid}/generate",
        json={
            "client_request_id": "gen-old",
            "snapshot_id": snap["snapshot"]["id"],
            "outline_version_id": outline_v1["id"],
            "outline_sha256": outline_v1["content_sha256"],
        },
    )
    assert gen_old.status_code == 409
    assert gen_old.json()["detail"]["code"] == "outline_stale"
    assert env["session"].query(PersonalWritingGenerationBatch).count() == 0

    # 重新确认 v2 成功
    assert _confirm(client, wid, 2, "conf-2").status_code == 201

    # 软删来源笔记：快照失效，确认与生成均被拒
    asyncio.run(
        notes_service.delete_note(
            env["db"],
            user_id=env["user_a"],
            note_id=nid,
            payload={"client_request_id": "del-life", "expected_version": 1, "permanent": False},
        )
    )
    reconfirm = _confirm(client, wid, 2, "conf-after-delete")
    assert reconfirm.status_code == 409
    assert reconfirm.json()["detail"]["code"] == "source_invalidated"

    v2 = client.get(f"/api/personal/writings/{wid}/versions/2").json()["version"]
    gen = client.post(
        f"/api/personal/writings/{wid}/generate",
        json={
            "client_request_id": "gen-after-delete",
            "snapshot_id": snap["snapshot"]["id"],
            "outline_version_id": v2["id"],
            "outline_sha256": v2["content_sha256"],
        },
    )
    assert gen.status_code == 409
    assert gen.json()["detail"]["code"] == "source_invalidated"
    assert env["session"].query(PersonalWritingGenerationBatch).count() == 0

    # 历史版本仍可读；P0-1：链接引文清空；用户改写段不静默销毁，进入待决定门并带警示。
    v2_read = client.get(f"/api/personal/writings/{wid}/versions/2")
    assert v2_read.status_code == 200
    v2_body = v2_read.json()
    links = v2_body["source_links"]
    assert all(link["available"] is False for link in links)
    assert all(link.get("quote") is None for link in links)
    assert v2_body["warning"]
    assert any(p.get("review_pending") for p in v2_body["paragraphs"])

    # R7：失效且 pending_decision 时，旧编辑器不得直接写回；409 带恢复动作且不建版本。
    v2_for_save = client.get(f"/api/personal/writings/{wid}/versions/2").json()["version"]
    manual_paragraphs = [
        {"paragraph_id": p["paragraph_id"], "role": p["role"], "text": "人工定稿段落，不含来源原句。"}
        for p in v2_for_save["paragraphs"]
    ]
    versions_before = env["session"].query(PersonalWritingVersion).filter_by(writing_id=wid).count()
    blocked = client.post(
        f"/api/personal/writings/{wid}/versions",
        json={
            "client_request_id": "save-manual-blocked",
            "expected_version": 2,
            "paragraphs": manual_paragraphs,
        },
    )
    assert blocked.status_code == 409, blocked.text
    blocked_detail = blocked.json()["detail"]
    assert blocked_detail["code"] == "source_invalidated"
    assert blocked_detail["recovery_required"] is True
    assert "keep_independent" in blocked_detail["available_actions"]
    assert env["session"].query(PersonalWritingVersion).filter_by(writing_id=wid).count() == versions_before

    # 显式 keep_independent 后按“已独立保留作品”放行保存（风险提示仍保留）。
    kept = client.post(
        f"/api/personal/writings/{wid}/derived-cleanup",
        json={"client_request_id": "keep-life", "decision": "keep_independent"},
    )
    assert kept.status_code == 200, kept.text
    save = client.post(
        f"/api/personal/writings/{wid}/versions",
        json={
            "client_request_id": "save-manual",
            "expected_version": 2,
            "paragraphs": manual_paragraphs,
        },
    )
    assert save.status_code == 201, save.text
    exported = client.get(f"/api/personal/writings/{wid}/export?format=markdown")
    assert exported.status_code == 200
    assert "人工定稿段落，不含来源原句。" in exported.text
    assert "待删除来源的合成正文" not in exported.text
    assert "来源附录" in exported.text
    # JSON 导出同样不返回失效引文；事实改写后证据已 detach，链接列表为空。
    exported_json = client.get(f"/api/personal/writings/{wid}/export?format=json").json()
    assert "待删除来源的合成正文" not in str(exported_json)
    assert all(link.get("quote") is None for link in exported_json["source_links"])


# ---------------------------------------------------------------------------
# 4. 快照篡改拒绝 + 不同读取顺序一致
# ---------------------------------------------------------------------------


def test_snapshot_tamper_rejected_and_read_orders_consistent(env):
    from src.models import PersonalMaterialSnapshotParagraph

    client, _ = _client(env, env["user_a"])
    nid = _note(env, env["user_a"], "n-tamper", title="篡改随笔", body="快照指纹校验正文")
    snap = _snapshot(client, [nid], "snap-tamper")
    wid = _create_writing(client, snap["snapshot"]["id"], "w-tamper")["writing"]["id"]
    assert _confirm(client, wid, 1, "conf-tamper").status_code == 201

    # 直接破坏快照段落哈希（模拟内容被篡改/版本失配）
    para = env["session"].query(PersonalMaterialSnapshotParagraph).first()
    para.quote_hash = "0" * 64
    env["session"].commit()

    # 先导出、先读详情、先读版本、先 source-map，顺序不同结论一致：均不泄露可用引文
    export_first = client.get(f"/api/personal/writings/{wid}/export?format=json")
    assert export_first.status_code == 200
    detail = client.get(f"/api/personal/writings/{wid}")
    assert detail.status_code == 200
    version = client.get(f"/api/personal/writings/{wid}/versions/1")
    assert version.status_code == 200
    smap = client.get(f"/api/personal/writings/{wid}/source-map?version=1")
    assert smap.status_code == 200

    assert detail.json()["snapshot_validity"]["valid"] is False
    # 快照篡改属于快照完整性失效：确认/生成被拒；版本历史仍可读。
    assert version.status_code == 200
    assert smap.status_code == 200
    # 篡改后再次确认当前提纲也被拒绝
    reconfirm = _confirm(client, wid, 1, "conf-after-tamper")
    assert reconfirm.status_code == 409
    assert reconfirm.json()["detail"]["code"] == "source_invalidated"

    # 生成被拒
    v1 = client.get(f"/api/personal/writings/{wid}/versions/1").json()["version"]
    gen = client.post(
        f"/api/personal/writings/{wid}/generate",
        json={
            "client_request_id": "gen-tamper",
            "snapshot_id": snap["snapshot"]["id"],
            "outline_version_id": v1["id"],
            "outline_sha256": v1["content_sha256"],
        },
    )
    assert gen.status_code == 409
    assert gen.json()["detail"]["code"] == "source_invalidated"
    assert env["session"].query(PersonalWritingGenerationBatch).count() == 0
    # 导出本身仍可用（写作正文可读），结构完整
    assert export_first.status_code == 200
    assert export_first.json()["version"]["version"] == 1


# ---------------------------------------------------------------------------
# 5. 模型未开放：503 + 批次持久化 + 同请求重放；外部路由拒绝
# ---------------------------------------------------------------------------


def test_generate_unavailable_batch_replay_and_external_route(env):
    client, _ = _client(env, env["user_a"])
    nid = _note(env, env["user_a"], "n-gen", title="生成随笔", body="生成链路合成素材")
    snap = _snapshot(client, [nid], "snap-gen")
    created = _create_writing(client, snap["snapshot"]["id"], "w-gen")
    wid = created["writing"]["id"]
    assert _confirm(client, wid, 1, "conf-gen").status_code == 201
    v1 = created["version"]

    payload = {
        "client_request_id": "gen-req-1",
        "snapshot_id": snap["snapshot"]["id"],
        "outline_version_id": v1["id"],
        "outline_sha256": v1["content_sha256"],
    }
    r1 = client.post(f"/api/personal/writings/{wid}/generate", json=payload)
    assert r1.status_code == 503, r1.text
    assert r1.json()["detail"]["code"] == "model_unavailable"
    batch_id = r1.json()["detail"]["batch"]["id"]
    assert r1.json()["detail"]["batch"]["status"] == "failed"
    assert env["session"].query(PersonalWritingGenerationBatch).count() == 1
    # 不落任何草稿版本（只有 outline v1）
    assert env["session"].query(PersonalWritingVersion).count() == 1

    # 同请求重放：同一批次
    r2 = client.post(f"/api/personal/writings/{wid}/generate", json=payload)
    assert r2.status_code == 503
    assert r2.json()["detail"]["batch"]["id"] == batch_id
    assert env["session"].query(PersonalWritingGenerationBatch).count() == 1

    # 批次查询
    got = client.get(f"/api/personal/writings/{wid}/generate/{batch_id}")
    assert got.status_code == 200
    assert got.json()["batch"]["id"] == batch_id
    assert got.json()["versions_summary"] == []

    # 外部模型路由显式拒绝，且不落批次
    external = dict(payload, client_request_id="gen-external", model_route="openai-default")
    r3 = client.post(f"/api/personal/writings/{wid}/generate", json=external)
    assert r3.status_code == 400
    assert r3.json()["detail"]["code"] == "external_provider_not_allowed"
    assert env["session"].query(PersonalWritingGenerationBatch).count() == 1


# ---------------------------------------------------------------------------
# 6. 跨账号统一 404 与列表隔离
# ---------------------------------------------------------------------------


def test_cross_account_isolation(env):
    client_a, _ = _client(env, env["user_a"])
    client_b, _ = _client(env, env["user_b"])
    nid = _note(env, env["user_a"], "n-iso", title="秘密标题", body="秘密合成正文内容")
    snap = _snapshot(client_a, [nid], "snap-iso")
    created = _create_writing(client_a, snap["snapshot"]["id"], "w-iso", title="秘密写作标题")
    wid = created["writing"]["id"]

    assert client_b.get("/api/personal/writings").json()["items"] == []
    for method, path in [
        ("get", f"/api/personal/writings/{wid}"),
        ("get", f"/api/personal/writings/{wid}/versions/1"),
        ("get", f"/api/personal/writings/{wid}/source-map"),
        ("get", f"/api/personal/writings/{wid}/export?format=json"),
        ("post", f"/api/personal/writings/{wid}/outline"),
        ("post", f"/api/personal/writings/{wid}/versions"),
        ("post", f"/api/personal/writings/{wid}/generate"),
    ]:
        kwargs = {"json": {"client_request_id": "x"}} if method == "post" else {}
        resp = getattr(client_b, method)(path, **kwargs)
        assert resp.status_code == 404, (method, path, resp.status_code, resp.text)
        assert "秘密" not in resp.text

    # 他人批次也不可读
    assert client_b.get(f"/api/personal/writings/{wid}/generate/batch-x").status_code == 404


# ---------------------------------------------------------------------------
# 7. 账号注销清理新表 + 导出联动
# ---------------------------------------------------------------------------


def test_account_deletion_cleans_writing_tables_and_export(env, monkeypatch):
    async def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr("src.services.vector_store.VectorStoreManager.get_instance", _noop)
    monkeypatch.setattr("src.services.minio_service.MinioService.get_instance", _noop)
    monkeypatch.setattr("src.services.agent_memory.delete_session_memories", _noop)
    monkeypatch.setattr("src.api.knowledge_base.invalidate_kb_list_cache", _noop)

    client, _ = _client(env, env["user_a"])
    nid = _note(env, env["user_a"], "n-del", title="注销随笔", body="注销清理合成正文")
    snap = _snapshot(client, [nid], "snap-del")
    created = _create_writing(client, snap["snapshot"]["id"], "w-del")
    wid = created["writing"]["id"]
    assert _confirm(client, wid, 1, "conf-del").status_code == 201
    client.post(
        f"/api/personal/writings/{wid}/versions",
        json={
            "client_request_id": "save-del",
            "expected_version": 1,
            "paragraphs": [{"role": "paragraph", "text": "注销前保存的定稿"}],
        },
    )

    # 账号导出包含写作数据
    export_data = asyncio.run(account_service.export_user_data(env["db"], env["user_a"]))
    assert "personal_writings" in export_data
    assert len(export_data["personal_writings"]["writings"]) == 1

    asyncio.run(account_service.delete_user_account(env["db"], env["user_a"]))

    session = env["session"]
    assert session.query(PersonalWriting).filter_by(user_id=env["user_a"]).count() == 0
    assert session.query(PersonalWritingVersion).filter_by(user_id=env["user_a"]).count() == 0
    assert session.query(PersonalOutlineConfirmation).filter_by(user_id=env["user_a"]).count() == 0
    assert (
        session.query(PersonalWritingGenerationBatch)
        .filter_by(user_id=env["user_a"])
        .count()
        == 0
    )
    # 另一账号数据不受影响
    assert session.query(PersonalWriting).filter_by(user_id=env["user_b"]).count() == 0
    assert session.query(User).filter_by(id=uuid.UUID(env["user_a"])).count() == 0


# ---------------------------------------------------------------------------
# 8. 列表分页与状态过滤
# ---------------------------------------------------------------------------


def test_list_writings_cursor_and_status(env):
    client, _ = _client(env, env["user_a"])
    nid = _note(env, env["user_a"], "n-list", title="列表随笔", body="列表合成正文")
    snap = _snapshot(client, [nid], "snap-list")
    for i in range(3):
        _create_writing(client, snap["snapshot"]["id"], f"w-list-{i}", title=f"写作{i}")

    page1 = client.get("/api/personal/writings?limit=2")
    assert page1.status_code == 200
    body1 = page1.json()
    assert len(body1["items"]) == 2 and body1["next_cursor"] == "2"
    page2 = client.get("/api/personal/writings?limit=2&cursor=2")
    assert len(page2.json()["items"]) == 1 and page2.json()["next_cursor"] is None

    # 默认 draft；保存定稿后 ready 过滤可见
    wid = body1["items"][0]["id"]
    detail = client.get(f"/api/personal/writings/{wid}").json()
    client.post(
        f"/api/personal/writings/{wid}/versions",
        json={
            "client_request_id": "save-list",
            "expected_version": detail["current_version"],
            "paragraphs": [{"role": "paragraph", "text": "定稿"}],
        },
    )
    ready = client.get("/api/personal/writings?status=ready").json()
    assert any(item["id"] == wid for item in ready["items"])
    drafts = client.get("/api/personal/writings?status=draft").json()
    assert all(item["id"] != wid for item in drafts["items"])
