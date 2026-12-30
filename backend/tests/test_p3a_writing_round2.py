"""B2a round2 整改回归（合成数据，隔离 SQLite，不调用模型）。

覆盖复核 d7f83f2 的阻断/高优问题：
- P0-1：来源删除/撤回后自动派生内容在详情、历史、source-map、重放、单篇/整账号导出、
  生成输入中均不泄漏；自动稿持久清除，手改稿显式决定（purge_auto / keep_independent）；
  先读后删/先删后读、新会话/重启读回一致。
- P1-2：幂等身份 = 用户+操作+作品+目标版本+父版本+载荷摘要；跨作品/跨操作同键 409；
  失效后重放不返回旧正文；save_outline 的 expected_version 必填。
- P1-3：拒绝版本内重复 paragraph_id 与矛盾衍生关系；未改文案同 ID（含 rename/reorder）
  可继承证据；事实改写降级“待核对”，显式 user_stated 不继承 evidence。
"""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from src.database import Base
import src.models as _models  # noqa: F401
from src.models import (
    PersonalMaterialSnapshot,
    PersonalSourceLink,
    PersonalWriting,
    PersonalWritingVersion,
    User,
)
from src.services import account_service
from src.services import personal_memory_service as mem_svc
from src.services import personal_notes_service as notes_service

from test_p3a_writing import (
    _AsyncFacade,
    _client,
    _confirm,
    _create_writing,
    _note,
    _snapshot,
    env,  # noqa: F401  # 复用同模块 fixture（pytest 从模块属性发现）
)


def _delete_note(env, nid: str, req: str, *, permanent: bool = True):
    return asyncio.run(
        notes_service.delete_note(
            env["db"],
            user_id=env["user_a"],
            note_id=nid,
            payload={
                "client_request_id": req,
                "expected_version": 1,
                "permanent": permanent,
            },
        )
    )


def _withdraw(env, snapshot_id: str):
    return asyncio.run(
        mem_svc.withdraw_snapshot_authorization(
            env["db"], user_id=env["user_a"], snapshot_id=snapshot_id
        )
    )


def _all_writing_text(env) -> str:
    rows = env["session"].query(PersonalWritingVersion).all()
    return json.dumps(
        [{"id": r.id, "content": r.content_json} for r in rows], ensure_ascii=False
    )


def _account_export_text(env) -> str:
    data = asyncio.run(account_service.export_user_data(env["db"], env["user_a"]))
    return json.dumps(data.get("personal_writings"), ensure_ascii=False)


# ---------------------------------------------------------------------------
# P0-1-A：从未手改的自动提纲，永久删除后全入口清除，重放封存，新会话一致
# ---------------------------------------------------------------------------


def test_p01_auto_only_purged_every_entry_and_replay_sealed(env):
    client, _ = _client(env, env["user_a"])
    marker = "SYNTHETIC-AUTO-PURGE-9101"
    nid = _note(env, env["user_a"], "n-purge", title="清除随笔", body=f"自动摘录标记 {marker} 正文。\n\n第二段。")
    snap = _snapshot(client, [nid], "snap-purge")
    sid = snap["snapshot"]["id"]
    created = _create_writing(client, sid, "w-purge")
    wid = created["writing"]["id"]
    assert marker in created["version"]["paragraphs"][1]["text"]

    _delete_note(env, nid, "del-purge", permanent=True)

    # 权威快照已失效
    snap_view = client.get(f"/api/personal/materials/snapshots/{sid}").json()
    assert snap_view["validity"]["valid"] is False

    # 详情 / v1 历史 / source-map / MD / JSON 均无合成标记
    detail = client.get(f"/api/personal/writings/{wid}")
    assert detail.status_code == 200
    assert marker not in detail.text
    v1 = client.get(f"/api/personal/writings/{wid}/versions/1")
    assert v1.status_code == 200 and marker not in v1.text
    smap = client.get(f"/api/personal/writings/{wid}/source-map?version=1")
    assert smap.status_code == 200 and marker not in smap.text
    md = client.get(f"/api/personal/writings/{wid}/export?format=markdown&version=1")
    assert md.status_code == 200 and marker not in md.text
    js = client.get(f"/api/personal/writings/{wid}/export?format=json&version=1")
    assert js.status_code == 200 and marker not in js.text

    # 持久化副本已清除（不是仅读取脱敏），状态 cleaned
    assert marker not in _all_writing_text(env)
    writing = env["session"].query(PersonalWriting).filter_by(id=wid).one()
    assert writing.derived_cleanup_status == "cleaned"
    assert writing.derived_cleanup_detail["paragraphs_purged"] >= 1

    # 整账号导出无标记
    assert marker not in _account_export_text(env)

    # 同请求创建重放被封存（不返回旧正文）
    replay = client.post(
        "/api/personal/writings",
        json={"client_request_id": "w-purge", "snapshot_id": sid, "title": "合成写作"},
    )
    assert replay.status_code == 409
    assert replay.json()["detail"]["code"] == "source_invalidated"
    assert marker not in replay.text

    # 新会话（新 Session）读回仍干净
    session2 = Session(env["engine"])
    try:
        client2, _ = _client(env, env["user_a"], session=session2)
        assert marker not in client2.get(f"/api/personal/writings/{wid}/versions/1").text
        assert marker not in client2.get(f"/api/personal/writings/{wid}/export?format=json&version=1").text
    finally:
        session2.close()


# ---------------------------------------------------------------------------
# P0-1-B：授权撤回（笔记保留）同样封住写作入口、确认/生成/保存重放
# ---------------------------------------------------------------------------


def test_p01_withdraw_seals_replay_and_generation(env):
    client, _ = _client(env, env["user_a"])
    marker = "SYNTHETIC-WITHDRAW-9202"
    nid = _note(env, env["user_a"], "n-wd", title="撤回随笔", body=f"撤回标记 {marker}。")
    snap = _snapshot(client, [nid], "snap-wd")
    sid = snap["snapshot"]["id"]
    created = _create_writing(client, sid, "w-wd")
    wid = created["writing"]["id"]
    v1 = created["version"]
    assert _confirm(client, wid, 1, "conf-wd").status_code == 201

    # 撤回前先落一个 failed 生成批次与一个人工保存（用于重放封存验证）
    gen_payload = {
        "client_request_id": "gen-wd",
        "snapshot_id": sid,
        "outline_version_id": v1["id"],
        "outline_sha256": v1["content_sha256"],
    }
    assert client.post(f"/api/personal/writings/{wid}/generate", json=gen_payload).status_code == 503
    save_body = {
        "client_request_id": "save-wd",
        "expected_version": 1,
        "paragraphs": [{"role": "paragraph", "text": "与来源无关的人工定稿。"}],
    }
    assert client.post(f"/api/personal/writings/{wid}/versions", json=save_body).status_code == 201

    _withdraw(env, sid)

    # 写作各入口不回原文
    assert marker not in client.get(f"/api/personal/writings/{wid}/versions/1").text
    assert marker not in client.get(f"/api/personal/writings/{wid}/export?format=markdown").text
    assert marker not in client.get(f"/api/personal/writings/{wid}/source-map").text

    # 确认 / 生成 / 保存 / 创建重放均被封存，不返回旧 body
    conf_replay = _confirm(client, wid, 1, "conf-wd")
    assert conf_replay.status_code == 409
    assert conf_replay.json()["detail"]["code"] == "source_invalidated"
    assert marker not in conf_replay.text

    gen_replay = client.post(f"/api/personal/writings/{wid}/generate", json=gen_payload)
    assert gen_replay.status_code == 409
    assert gen_replay.json()["detail"]["code"] == "source_invalidated"
    assert "batch" not in gen_replay.json().get("detail", {})

    save_replay = client.post(f"/api/personal/writings/{wid}/versions", json=save_body)
    assert save_replay.status_code == 409
    assert save_replay.json()["detail"]["code"] == "source_invalidated"

    # 撤回保留笔记本身（随笔库导出仍有正文），边界是写作/快照授权而非删笔记
    note_export = asyncio.run(
        __import__("src.services.personal_notes_service", fromlist=["export_notes"]).export_notes(
            env["db"], user_id=env["user_a"], fmt="json"
        )
    )
    assert marker in json.dumps(note_export, ensure_ascii=False)


# ---------------------------------------------------------------------------
# P0-1-C：同一来源多篇；手改稿显式决定；保留稿警示；purge 保留纯手写段
# ---------------------------------------------------------------------------


def test_p01_multi_writings_edited_decision_purge_and_keep(env):
    client, _ = _client(env, env["user_a"])
    marker = "SYNTHETIC-MULTI-9303"
    nid = _note(
        env, env["user_a"], "n-multi", title="多篇随笔",
        body=f"第一段含 {marker}。\n\n第二段来源内容。",
    )
    snap = _snapshot(client, [nid], "snap-multi")
    sid = snap["snapshot"]["id"]

    # wA：从未手改（自动稿）
    w_a = _create_writing(client, sid, "w-a")["writing"]["id"]

    # wB：改提纲 v2 + 定稿 v3（含一个无 ID 的全新手写段）
    w_b = _create_writing(client, sid, "w-b")["writing"]["id"]
    v1_b = client.get(f"/api/personal/writings/{w_b}/versions/1").json()["version"]
    edited = []
    for p in v1_b["paragraphs"]:
        text = p["text"] + "（人工修改）" if p["role"] == "paragraph" else p["text"]
        edited.append({"paragraph_id": p["paragraph_id"], "role": p["role"], "text": text})
    assert client.post(
        f"/api/personal/writings/{w_b}/outline",
        json={"client_request_id": "ob", "expected_version": 1, "paragraphs": edited},
    ).status_code == 201
    v2_b = client.get(f"/api/personal/writings/{w_b}/versions/2").json()["version"]
    final_paras = [
        {"paragraph_id": p["paragraph_id"], "role": p["role"], "text": p["text"]}
        for p in v2_b["paragraphs"]
    ] + [{"role": "paragraph", "text": "完全独立的手写收尾，不含来源标记。"}]
    assert client.post(
        f"/api/personal/writings/{w_b}/versions",
        json={"client_request_id": "sb", "expected_version": 2, "paragraphs": final_paras},
    ).status_code == 201

    # wC：复制 v1 自动摘录并追加一段真实手写（R1：纯复制自动稿不算手写，
    # 必须含真正手写段才进入待决定），稍后由用户显式选择保留。
    w_c = _create_writing(client, sid, "w-c")["writing"]["id"]
    v1_c = client.get(f"/api/personal/writings/{w_c}/versions/1").json()["version"]
    wc_paragraphs = [
        {"paragraph_id": p["paragraph_id"], "role": p["role"], "text": p["text"]}
        for p in v1_c["paragraphs"]
    ] + [{"role": "paragraph", "text": "wC 独立手写补充段落，不属于任何自动摘录。"}]
    assert client.post(
        f"/api/personal/writings/{w_c}/versions",
        json={
            "client_request_id": "sc",
            "expected_version": 1,
            "paragraphs": wc_paragraphs,
        },
    ).status_code == 201

    _delete_note(env, nid, "del-multi", permanent=True)

    # wA 自动清除；wB/wC 因含真实手写进入待决定，不静默销毁手改
    wa = env["session"].query(PersonalWriting).filter_by(id=w_a).one()
    wb = env["session"].query(PersonalWriting).filter_by(id=w_b).one()
    wc = env["session"].query(PersonalWriting).filter_by(id=w_c).one()
    assert wa.derived_cleanup_status == "cleaned"
    assert wb.derived_cleanup_status == "pending_decision"
    assert wc.derived_cleanup_status == "pending_decision"

    # wB 读取：v1 自动段遮蔽；改写段保留但带待核对警示；纯手写新段保留
    b_v1 = client.get(f"/api/personal/writings/{w_b}/versions/1").json()
    assert marker not in json.dumps(b_v1, ensure_ascii=False)
    b_v3 = client.get(f"/api/personal/writings/{w_b}/versions/3").json()
    assert b_v3["warning"]
    assert any(p["text"] == "完全独立的手写收尾，不含来源标记。" for p in b_v3["paragraphs"])

    # wB 显式 purge_auto：自动/改写派生段持久清除，纯手写段保留
    purge = client.post(
        f"/api/personal/writings/{w_b}/derived-cleanup",
        json={"client_request_id": "dec-b", "decision": "purge_auto"},
    )
    assert purge.status_code == 200, purge.text
    b_rows = [
        r.content_json
        for r in env["session"].query(PersonalWritingVersion).filter_by(writing_id=w_b).all()
    ]
    assert marker not in json.dumps(b_rows, ensure_ascii=False)
    b_export = client.get(f"/api/personal/writings/{w_b}/export?format=json").text
    assert marker not in b_export
    assert "完全独立的手写收尾，不含来源标记。" in b_export

    # wC 显式 keep_independent：内容保留、链接解除、带可能含原文警示
    keep = client.post(
        f"/api/personal/writings/{w_c}/derived-cleanup",
        json={"client_request_id": "dec-c", "decision": "keep_independent"},
    )
    assert keep.status_code == 200, keep.text
    assert keep.json()["writing"]["preservation_decision"] == "keep_independent"
    c_v2 = client.get(f"/api/personal/writings/{w_c}/versions/2").json()
    assert marker in json.dumps(c_v2, ensure_ascii=False)
    assert c_v2["warning"] and "保留为独立稿" in c_v2["warning"]
    c_md = client.get(f"/api/personal/writings/{w_c}/export?format=markdown").text
    assert marker in c_md and "保留为独立稿" in c_md
    # 整账号导出：wA/wB 无标记，wC 保留稿带警示出现
    account_export = _account_export_text(env)
    assert marker in account_export  # 仅来自显式保留的 wC
    assert "保留为独立稿" in account_export

    # 重复同一决定幂等；改决定被 409 锁定
    again = client.post(
        f"/api/personal/writings/{w_c}/derived-cleanup",
        json={"client_request_id": "dec-c", "decision": "keep_independent"},
    )
    assert again.status_code == 200 and again.json().get("replay") is True
    switch = client.post(
        f"/api/personal/writings/{w_c}/derived-cleanup",
        json={"client_request_id": "dec-c2", "decision": "purge_auto"},
    )
    assert switch.status_code == 409
    assert switch.json()["detail"]["code"] == "decision_locked"


# ---------------------------------------------------------------------------
# P0-1-D：先读后删 vs 先删后读顺序一致
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("read_first", [True, False])
def test_p01_read_delete_order_consistent(env, read_first):
    client, _ = _client(env, env["user_a"])
    marker = f"SYNTHETIC-ORDER-9404-{'first' if read_first else 'last'}"
    nid = _note(env, env["user_a"], f"n-order-{read_first}", title="顺序随笔", body=f"顺序标记 {marker}。")
    snap = _snapshot(client, [nid], f"snap-order-{read_first}")
    sid = snap["snapshot"]["id"]
    wid = _create_writing(client, sid, f"w-order-{read_first}")["writing"]["id"]

    if read_first:
        assert marker in client.get(f"/api/personal/writings/{wid}/versions/1").text
        assert marker in client.get(f"/api/personal/writings/{wid}/export?format=json").text

    _delete_note(env, nid, f"del-order-{read_first}", permanent=True)

    for path in [
        f"/api/personal/writings/{wid}",
        f"/api/personal/writings/{wid}/versions/1",
        f"/api/personal/writings/{wid}/source-map?version=1",
        f"/api/personal/writings/{wid}/export?format=markdown&version=1",
        f"/api/personal/writings/{wid}/export?format=json&version=1",
    ]:
        resp = client.get(path)
        assert resp.status_code == 200, (path, resp.text)
        assert marker not in resp.text, path


# ---------------------------------------------------------------------------
# P0-1-E：文件 SQLite 新引擎（模拟重启新进程）读回一致
# ---------------------------------------------------------------------------


def test_p01_restart_new_engine_readback(tmp_path):
    db_path = tmp_path / "restart.db"
    engine = create_engine(
        f"sqlite:///{db_path}", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    session = Session(engine)
    uid = str(uuid.uuid4())
    session.add(User(id=uuid.UUID(uid), username="restart", password_hash="x"))
    session.commit()
    facade = _AsyncFacade(session)
    env = {"engine": engine, "session": session, "db": facade, "user_a": uid, "user_b": str(uuid.uuid4())}
    try:
        client, _ = _client(env, uid)
        marker = "SYNTHETIC-RESTART-9505"
        nid = _note(env, uid, "n-restart", title="重启随笔", body=f"重启标记 {marker}。")
        snap = _snapshot(client, [nid], "snap-restart")
        sid = snap["snapshot"]["id"]
        wid = _create_writing(client, sid, "w-restart")["writing"]["id"]
        _delete_note(env, nid, "del-restart", permanent=True)
        assert marker not in client.get(f"/api/personal/writings/{wid}/versions/1").text
    finally:
        session.close()
        engine.dispose()

    # 全新引擎/会话模拟进程重启
    engine2 = create_engine(
        f"sqlite:///{db_path}", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    session2 = Session(engine2)
    try:
        facade2 = _AsyncFacade(session2)
        env2 = {"engine": engine2, "session": session2, "db": facade2, "user_a": uid, "user_b": str(uuid.uuid4())}
        client2, _ = _client(env2, uid)
        resp = client2.get(f"/api/personal/writings/{wid}/versions/1")
        assert resp.status_code == 200
        assert marker not in resp.text
        assert marker not in client2.get(
            f"/api/personal/writings/{wid}/export?format=json&version=1"
        ).text
    finally:
        session2.close()
        engine2.dispose()


# ---------------------------------------------------------------------------
# P1-2：复合幂等身份与跨作品/跨操作 409
# ---------------------------------------------------------------------------


def test_p12_scoped_idempotency_cross_target_and_operation(env):
    client, _ = _client(env, env["user_a"])

    def make_writing(name: str) -> str:
        nid = _note(env, env["user_a"], f"n-{name}", title=name, body=f"素材内容 {name}")
        sid = _snapshot(client, [nid], f"snap-{name}")["snapshot"]["id"]
        return _create_writing(client, sid, f"w-{name}", name)["writing"]["id"]

    a, b = make_writing("alpha"), make_writing("beta")

    # 确认：同键跨作品 -> 409，且 B 仍未确认
    assert _confirm(client, a, 1, "confirm-shared").status_code == 201
    b_confirm = _confirm(client, b, 1, "confirm-shared")
    assert b_confirm.status_code == 409
    assert b_confirm.json()["detail"]["code"] == "idempotency_scope_conflict"
    b_detail = client.get(f"/api/personal/writings/{b}").json()
    assert b_detail["confirmation"] is None

    # 提纲保存：同目标同意图重放 200 同版本；跨作品 409
    outline_body = {
        "client_request_id": "outline-shared",
        "expected_version": 1,
        "paragraphs": [{"role": "paragraph", "text": "共享提纲正文"}],
    }
    r1 = client.post(f"/api/personal/writings/{a}/outline", json=outline_body)
    assert r1.status_code == 201, r1.text
    vid = r1.json()["version"]["id"]
    r2 = client.post(f"/api/personal/writings/{a}/outline", json=outline_body)
    assert r2.status_code == 200
    assert r2.json()["version"]["id"] == vid
    r3 = client.post(f"/api/personal/writings/{b}/outline", json=outline_body)
    assert r3.status_code == 409
    assert r3.json()["detail"]["code"] == "idempotency_scope_conflict"

    # 同键跨操作（outline -> versions）必须 409，不得把 outline 结果当版本保存
    r4 = client.post(
        f"/api/personal/writings/{a}/versions",
        json={
            "client_request_id": "outline-shared",
            "expected_version": 2,
            "paragraphs": [{"role": "paragraph", "text": "人工版本正文"}],
        },
    )
    assert r4.status_code == 409
    assert r4.json()["detail"]["code"] == "idempotency_scope_conflict"

    # 同键不同载荷摘要 -> 409
    changed = dict(outline_body, paragraphs=[{"role": "paragraph", "text": "被篡改载荷"}])
    assert client.post(f"/api/personal/writings/{a}/outline", json=changed).status_code == 409

    # save_outline 缺 expected_version 明确 400（不再缺省放行）
    missing = client.post(
        f"/api/personal/writings/{a}/outline",
        json={"client_request_id": "outline-missing", "paragraphs": [{"role": "paragraph", "text": "x"}]},
    )
    assert missing.status_code == 400
    assert missing.json()["detail"]["code"] == "expected_version_required"


# ---------------------------------------------------------------------------
# P1-3：段落身份、重复 ID、矛盾衍生、证据继承与事实改写降级
# ---------------------------------------------------------------------------


def test_p13_paragraph_identity_and_evidence_inheritance(env):
    client, _ = _client(env, env["user_a"])
    nid = _note(env, env["user_a"], "n-pid", title="段落随笔", body="第一段事实。\n\n第二段事实。")
    sid = _snapshot(client, [nid], "snap-pid")["snapshot"]["id"]
    wid = _create_writing(client, sid, "w-pid")["writing"]["id"]
    v1 = client.get(f"/api/personal/writings/{wid}/versions/1").json()["version"]
    paras = v1["paragraphs"]
    assert len(paras) >= 3
    pid0, pid1 = paras[1]["paragraph_id"], paras[2]["paragraph_id"]

    # 版本内重复 paragraph_id -> 400
    dup = client.post(
        f"/api/personal/writings/{wid}/outline",
        json={
            "client_request_id": "o-dup",
            "expected_version": 1,
            "paragraphs": [
                {"paragraph_id": pid0, "role": "paragraph", "text": "甲"},
                {"paragraph_id": pid0, "role": "paragraph", "text": "乙"},
            ],
        },
    )
    assert dup.status_code == 400
    assert dup.json()["detail"]["code"] == "duplicate_paragraph_id"

    # 矛盾衍生关系（同段同时指向两个父段落）-> 400
    contradiction = client.post(
        f"/api/personal/writings/{wid}/outline",
        json={
            "client_request_id": "o-contradict",
            "expected_version": 1,
            "paragraphs": [
                {
                    "paragraph_id": pid0,
                    "derived_from_paragraph_id": pid1,
                    "role": "paragraph",
                    "text": "矛盾身份",
                }
            ],
        },
    )
    assert contradiction.status_code == 400
    assert contradiction.json()["detail"]["code"] == "contradictory_paragraph_relation"

    # rename/reorder 保留 ID 且文案未变：视为同段，证据继承
    reordered = list(reversed(paras))
    r2 = client.post(
        f"/api/personal/writings/{wid}/outline",
        json={
            "client_request_id": "o-reorder",
            "expected_version": 1,
            "paragraphs": [
                {"paragraph_id": p["paragraph_id"], "role": p["role"], "text": p["text"]}
                for p in reordered
            ],
        },
    )
    assert r2.status_code == 201, r2.text
    smap2 = client.get(f"/api/personal/writings/{wid}/source-map?version=2").json()
    inherited = [link for item in smap2["items"] for link in item["source_links"]]
    assert inherited and all(link["available"] for link in inherited)

    # 事实改写（同 ID 改文案）：不继承 evidence，标记待核对
    v2_full = client.get(f"/api/personal/writings/{wid}/versions/2").json()["version"]
    changed_paras = []
    for p in v2_full["paragraphs"]:
        if p["paragraph_id"] == pid0:
            changed_paras.append(
                {"paragraph_id": pid0, "role": p["role"], "text": "改写后的全新事实陈述。"}
            )
        else:
            changed_paras.append(
                {"paragraph_id": p["paragraph_id"], "role": p["role"], "text": p["text"]}
            )
    r3 = client.post(
        f"/api/personal/writings/{wid}/outline",
        json={
            "client_request_id": "o-change",
            "expected_version": 2,
            "paragraphs": changed_paras,
        },
    )
    assert r3.status_code == 201, r3.text
    v3_body = client.get(f"/api/personal/writings/{wid}/versions/3").json()
    changed_p = next(p for p in v3_body["paragraphs"] if p["paragraph_id"] == pid0)
    assert changed_p["provenance"] == "rewritten_pending_review"
    assert changed_p["review"]["status"] == "pending_review"
    smap3 = client.get(f"/api/personal/writings/{wid}/source-map?version=3").json()
    changed_item = next(item for item in smap3["items"] if item["paragraph_id"] == pid0)
    assert changed_item["source_links"] == []

    # 用户显式声明本人陈述：user_stated，仍不挂 evidence
    stated_paras = [
        dict(p) for p in changed_paras
    ]
    for p in stated_paras:
        if p["paragraph_id"] == pid0:
            p["user_stated"] = True
    r4 = client.post(
        f"/api/personal/writings/{wid}/outline",
        json={
            "client_request_id": "o-stated",
            "expected_version": 3,
            "paragraphs": stated_paras,
        },
    )
    assert r4.status_code == 201, r4.text
    v4_body = client.get(f"/api/personal/writings/{wid}/versions/4").json()
    stated_p = next(p for p in v4_body["paragraphs"] if p["paragraph_id"] == pid0)
    assert stated_p["provenance"] == "user_stated"
    smap4 = client.get(f"/api/personal/writings/{wid}/source-map?version=4").json()
    stated_item = next(item for item in smap4["items"] if item["paragraph_id"] == pid0)
    assert stated_item["source_links"] == []


# ---------------------------------------------------------------------------
# 合并主干后注销联动：写作四表 + 快照/来源链接同事务清除（在途上传由 AC-01b 测试覆盖）
# ---------------------------------------------------------------------------


def test_p01_account_deletion_clears_writings_snapshots_and_links(env, monkeypatch):
    async def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr("src.services.vector_store.VectorStoreManager.get_instance", _noop)
    monkeypatch.setattr("src.services.minio_service.MinioService.get_instance", _noop)
    monkeypatch.setattr("src.services.agent_memory.delete_session_memories", _noop)
    monkeypatch.setattr("src.api.knowledge_base.invalidate_kb_list_cache", _noop)

    client, _ = _client(env, env["user_a"])
    nid = _note(env, env["user_a"], "n-acct", title="注销联动", body="注销联动合成正文。")
    snap = _snapshot(client, [nid], "snap-acct")
    sid = snap["snapshot"]["id"]
    wid = _create_writing(client, sid, "w-acct")["writing"]["id"]
    assert _confirm(client, wid, 1, "conf-acct").status_code == 201

    assert env["session"].query(PersonalMaterialSnapshot).filter_by(user_id=env["user_a"]).count() == 1
    assert env["session"].query(PersonalSourceLink).filter_by(user_id=env["user_a"]).count() >= 1

    asyncio.run(account_service.delete_user_account(env["db"], env["user_a"]))

    session = env["session"]
    assert session.query(PersonalWriting).filter_by(user_id=env["user_a"]).count() == 0
    assert session.query(PersonalWritingVersion).filter_by(user_id=env["user_a"]).count() == 0
    assert session.query(PersonalMaterialSnapshot).filter_by(user_id=env["user_a"]).count() == 0
    assert session.query(PersonalSourceLink).filter_by(user_id=env["user_a"]).count() == 0
    assert session.query(User).filter_by(id=uuid.UUID(env["user_a"])).count() == 0
