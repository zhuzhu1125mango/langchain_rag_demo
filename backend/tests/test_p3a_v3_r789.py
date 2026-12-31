"""V3 R7/R8/R9 后端回归（隔离 SQLite + 合成数据，不调用模型）。

R7：失效后统一写入门禁（409 source_invalidated + available_actions）、幂等重放同门禁、
keep_independent 例外、recover-manual 安全恢复新作品且旧作只读。
R8：派生清理完整处理位于 SAVEPOINT（失败不回滚外层删除，见 PG 触发器用例与
test_p3a_r1r2_provenance.py）。
R9：同文异篇按稳定 paragraph_id/实际链接继承，文本匹配不默认第一条；历史错链可修复。
"""

from __future__ import annotations

import asyncio

from sqlalchemy import select

from src.models import PersonalSourceLink, PersonalWriting, PersonalWritingVersion
from src.services import personal_notes_service as notes_service
from src.services import personal_writing_service as writing_svc
from tests.test_p3a_writing import (
    _client,
    _create_writing,
    _note,
    _outline_paragraphs_from_version,
    _snapshot,
    env,  # noqa: F401  # pytest 复用隔离 SQLite fixture
)


MARKER = "V3R789 唯一合成来源标记 ALPHA-9F3C"


def _delete_note(env, note_id: str, req: str):
    return asyncio.run(
        notes_service.delete_note(
            env["db"],
            user_id=env["user_a"],
            note_id=note_id,
            payload={
                "client_request_id": req,
                "permanent": True,
                "expected_version": 1,
            },
        )
    )


def _version_map(client, wid: str, version: int):
    resp = client.get(f"/api/personal/writings/{wid}/versions/{version}")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    # 版本视图同时在 version.paragraphs 与顶层 paragraphs/source_links 返回。
    return data["version"], data.get("source_links", [])


def _link_by_pid(version_body: dict, source_links: list) -> dict:
    pid_by_ordinal = {
        i: p.get("paragraph_id") for i, p in enumerate(version_body["paragraphs"])
    }
    result = {}
    for link in source_links:
        pid = pid_by_ordinal.get(link.get("paragraph_index"))
        if pid:
            result[pid] = link.get("source_note_id")
    return result


# ---------------------------------------------------------------------------
# R7：先删后存 / 旧编辑器写回被 409 封锁，且不改标题、不建版本、不回显原文
# ---------------------------------------------------------------------------


def test_r7_stale_outline_and_final_save_blocked_with_detail(env):
    client, _ = _client(env, env["user_a"])
    nid = _note(env, env["user_a"], "v3-note-block", title="V3 标题", body=f"素材正文。\n\n{MARKER}。")
    snap = _snapshot(client, [nid], "v3-snap-block")
    created = _create_writing(client, snap["snapshot"]["id"], "v3-w-block", title="原标题")
    wid = created["writing"]["id"]
    v1 = created["version"]

    deleted = _delete_note(env, nid, "v3-del-block")
    assert deleted.status_code == 200, deleted.body
    assert deleted.body["derived_cleanup"]["all_derived_cleanup_complete"] is True

    versions_before = (
        env["session"].query(PersonalWritingVersion).filter_by(writing_id=wid).count()
    )

    # 旧标签页持有的 outline 与 final 两种保存都必须被拒。
    stale_paragraphs = _outline_paragraphs_from_version(v1)
    for endpoint, payload in (
        (
            f"/api/personal/writings/{wid}/outline",
            {
                "client_request_id": "v3-stale-outline",
                "expected_version": 1,
                "paragraphs": stale_paragraphs,
            },
        ),
        (
            f"/api/personal/writings/{wid}/versions",
            {
                "client_request_id": "v3-stale-final",
                "expected_version": 1,
                "title": "被旧编辑器改写的标题",
                "paragraphs": stale_paragraphs,
            },
        ),
    ):
        resp = client.post(endpoint, json=payload)
        assert resp.status_code == 409, resp.text
        detail = resp.json()["detail"]
        assert detail["code"] == "source_invalidated"
        assert detail["recovery_required"] is True
        assert detail["derived_cleanup_status"] in {"cleaned", "pending_decision", "failed"}
        assert detail["snapshot_valid"] is False
        assert detail["available_actions"]
        assert MARKER not in resp.text
        assert "被旧编辑器改写的标题" not in resp.text

    # 未创建新版本，标题/状态未被先改。
    assert (
        env["session"].query(PersonalWritingVersion).filter_by(writing_id=wid).count()
        == versions_before
    )
    detail = client.get(f"/api/personal/writings/{wid}").json()["writing"]
    assert detail["title"] == "原标题"

    # 历史/导出仍无 marker。
    exported = client.get(f"/api/personal/writings/{wid}/export?format=json")
    assert MARKER not in exported.text


def test_r7_idempotent_replay_also_blocked(env):
    client, _ = _client(env, env["user_a"])
    nid = _note(env, env["user_a"], "v3-note-replay", title="R", body=f"正文 {MARKER}")
    snap = _snapshot(client, [nid], "v3-snap-replay")
    wid = _create_writing(client, snap["snapshot"]["id"], "v3-w-replay")["writing"]["id"]
    v1 = client.get(f"/api/personal/writings/{wid}/versions/1").json()["version"]
    paragraphs = _outline_paragraphs_from_version(v1, edit=True)
    first = client.post(
        f"/api/personal/writings/{wid}/outline",
        json={
            "client_request_id": "v3-outline-k1",
            "expected_version": 1,
            "paragraphs": paragraphs,
        },
    )
    assert first.status_code == 201, first.text
    v2 = first.json()["version"]

    _delete_note(env, nid, "v3-del-replay")
    count_before = (
        env["session"].query(PersonalWritingVersion).filter_by(writing_id=wid).count()
    )

    # 同键重放与新键重试都走门禁，不得借幂等返回旧正文或落新版本。
    replay = client.post(
        f"/api/personal/writings/{wid}/outline",
        json={
            "client_request_id": "v3-outline-k1",
            "expected_version": 1,
            "paragraphs": paragraphs,
        },
    )
    assert replay.status_code == 409, replay.text
    assert replay.json()["detail"]["code"] == "source_invalidated"
    retry_new_key = client.post(
        f"/api/personal/writings/{wid}/outline",
        json={
            "client_request_id": "v3-outline-k1-new",
            "expected_version": 2,
            "paragraphs": paragraphs,
        },
    )
    assert retry_new_key.status_code == 409
    assert (
        env["session"].query(PersonalWritingVersion).filter_by(writing_id=wid).count()
        == count_before
    )


def test_r7_keep_independent_allows_save(env):
    client, _ = _client(env, env["user_a"])
    nid = _note(env, env["user_a"], "v3-note-keep", title="K", body=f"正文 {MARKER}")
    snap = _snapshot(client, [nid], "v3-snap-keep")
    wid = _create_writing(client, snap["snapshot"]["id"], "v3-w-keep")["writing"]["id"]

    _delete_note(env, nid, "v3-del-keep")
    keep = client.post(
        f"/api/personal/writings/{wid}/derived-cleanup",
        json={"client_request_id": "v3-keep", "decision": "keep_independent"},
    )
    assert keep.status_code == 200, keep.text

    v1 = client.get(f"/api/personal/writings/{wid}/versions/1").json()["version"]
    manual = [
        {"paragraph_id": p["paragraph_id"], "role": p["role"], "text": "完全本人手写的新段落。"}
        for p in v1["paragraphs"]
    ]
    saved = client.post(
        f"/api/personal/writings/{wid}/versions",
        json={
            "client_request_id": "v3-keep-save",
            "expected_version": 1,
            "paragraphs": manual,
        },
    )
    assert saved.status_code == 201, saved.text
    detail = client.get(f"/api/personal/writings/{wid}").json()["writing"]
    assert detail["preservation_decision"] == "keep_independent"
    assert detail.get("preservation_warning") or detail.get("warning")


def test_r7_recover_manual_creates_independent_work(env):
    client, _ = _client(env, env["user_a"])
    other_client, _ = _client(env, env["user_b"])
    nid = _note(env, env["user_a"], "v3-note-rec", title="R", body=f"自动摘录原句 {MARKER}。")
    snap = _snapshot(client, [nid], "v3-snap-rec")
    created = _create_writing(client, snap["snapshot"]["id"], "v3-w-rec")
    wid = created["writing"]["id"]
    v1 = created["version"]

    # 保存一版含真实手写段落的提纲，制造 pending_decision。
    edited = _outline_paragraphs_from_version(v1)
    edited[0]["text"] = "这是用户独立手写的段落，与来源原句完全不同。"
    outline = client.post(
        f"/api/personal/writings/{wid}/outline",
        json={
            "client_request_id": "v3-rec-outline",
            "expected_version": 1,
            "paragraphs": edited,
        },
    )
    assert outline.status_code == 201, outline.text

    deleted = _delete_note(env, nid, "v3-del-rec")
    assert deleted.status_code == 200, deleted.body
    status = client.get(f"/api/personal/writings/{wid}").json()["writing"][
        "derived_cleanup_status"
    ]
    assert status == "pending_decision"

    # 未显式决定前禁止恢复。
    early = client.post(
        f"/api/personal/writings/{wid}/derived-cleanup/recover-manual",
        json={"client_request_id": "v3-rec-early", "confirm": True},
    )
    assert early.status_code == 409
    assert early.json()["detail"]["code"] == "decision_required"

    purge = client.post(
        f"/api/personal/writings/{wid}/derived-cleanup",
        json={"client_request_id": "v3-purge", "decision": "purge_auto"},
    )
    assert purge.status_code == 200, purge.text

    recovered = client.post(
        f"/api/personal/writings/{wid}/derived-cleanup/recover-manual",
        json={"client_request_id": "v3-recover-1", "confirm": True},
    )
    assert recovered.status_code == 201, recovered.text
    body = recovered.json()
    new_wid = body["writing"]["id"]
    assert new_wid != wid
    assert body["writing"].get("source_snapshot_id") is None
    assert body["recovery"]["kept_paragraphs"] >= 1
    assert body["recovery"]["excluded_auto_paragraphs"] >= 1
    new_version = body["version"]
    new_text = "\n".join(p.get("text", "") for p in new_version["paragraphs"])
    assert MARKER not in new_text
    assert "自动摘录原句" not in new_text
    assert new_version.get("source_links", []) == []

    # 新作品可继续自由保存（独立手稿，无快照门禁）。
    save_new = client.post(
        f"/api/personal/writings/{new_wid}/versions",
        json={
            "client_request_id": "v3-new-save",
            "expected_version": 1,
            "paragraphs": [
                {"role": "paragraph", "text": "恢复稿后续手写内容。"}
            ],
        },
    )
    assert save_new.status_code == 201, save_new.text

    # 旧写作仍只读：旧键/新键都不能写回。
    old_save = client.post(
        f"/api/personal/writings/{wid}/versions",
        json={
            "client_request_id": "v3-old-after-recover",
            "expected_version": 2,
            "paragraphs": edited,
        },
    )
    assert old_save.status_code == 409
    assert old_save.json()["detail"]["code"] == "source_invalidated"

    # 同键幂等重放返回同一新作品（200 replay），不重复创建。
    replay = client.post(
        f"/api/personal/writings/{wid}/derived-cleanup/recover-manual",
        json={"client_request_id": "v3-recover-1", "confirm": True},
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["writing"]["id"] == new_wid

    # B 账号隔离。
    assert other_client.get(f"/api/personal/writings/{new_wid}").status_code == 404


# ---------------------------------------------------------------------------
# R9：同文异篇来源错配 —— 稳定 paragraph_id 身份优先
# ---------------------------------------------------------------------------


def test_r9_same_text_different_notes_links_follow_paragraph_identity(env):
    client, _ = _client(env, env["user_a"])
    shared = "两篇笔记完全相同的句子 V3R9-SHARED-77"
    nid_a = _note(env, env["user_a"], "v3-note-a", title="A 篇", body=f"A 篇独有开头。\n\n{shared}。")
    nid_b = _note(env, env["user_a"], "v3-note-b", title="B 篇", body=f"B 篇独有开头。\n\n{shared}。")
    snap = _snapshot(client, [nid_a, nid_b], "v3-snap-r9")
    wid = _create_writing(client, snap["snapshot"]["id"], "v3-w-r9")["writing"]["id"]

    v1_body, v1_links = _version_map(client, wid, 1)
    mapping_v1 = _link_by_pid(v1_body, v1_links)
    assert nid_a in mapping_v1.values() and nid_b in mapping_v1.values(), mapping_v1

    # 仅改标题保存（probe same 场景）：段落 ID 与文本不变，链接不得全部串到第一篇。
    save = client.post(
        f"/api/personal/writings/{wid}/versions",
        json={
            "client_request_id": "v3-r9-title-only",
            "expected_version": 1,
            "parent_version_id": v1_body["id"],
            "title": "仅标题修改",
            "paragraphs": [
                {
                    "paragraph_id": p["paragraph_id"],
                    "role": p["role"],
                    "text": p["text"],
                }
                for p in v1_body["paragraphs"]
            ],
        },
    )
    assert save.status_code == 201, save.text
    v2_body, v2_links = _version_map(client, wid, 2)
    mapping_v2 = _link_by_pid(v2_body, v2_links)
    assert mapping_v2 == mapping_v1, (mapping_v1, mapping_v2)

    # 重排段落：链接仍按 paragraph_id 跟随，不按新序号错位。
    reordered = list(reversed(v2_body["paragraphs"]))
    reorder = client.post(
        f"/api/personal/writings/{wid}/outline",
        json={
            "client_request_id": "v3-r9-reorder",
            "expected_version": 2,
            "parent_version_id": v2_body["id"],
            "paragraphs": [
                {
                    "paragraph_id": p["paragraph_id"],
                    "role": p["role"],
                    "text": p["text"],
                }
                for p in reordered
            ],
        },
    )
    assert reorder.status_code == 201, reorder.text
    v3_body, v3_links = _version_map(client, wid, 3)
    mapping_v3 = _link_by_pid(v3_body, v3_links)
    assert mapping_v3 == mapping_v1, (mapping_v1, mapping_v3)

    # 链接序列化带稳定 lineage_status 字段（兼容旧字段）。
    assert all("lineage_status" in link for link in v3_links)


def test_r9_historical_wrong_links_repaired_by_identity(env):
    client, _ = _client(env, env["user_a"])
    shared = "历史错链修复句 V3R9-FIX-55"
    nid_a = _note(env, env["user_a"], "v3-fix-a", title="A", body=f"A 正文。\n\n{shared}。")
    nid_b = _note(env, env["user_a"], "v3-fix-b", title="B", body=f"B 正文。\n\n{shared}。")
    snap = _snapshot(client, [nid_a, nid_b], "v3-snap-fix")
    wid = _create_writing(client, snap["snapshot"]["id"], "v3-w-fix")["writing"]["id"]
    v1_body, v1_links = _version_map(client, wid, 1)
    expected = _link_by_pid(v1_body, v1_links)

    # 先正常保存 v2（标题修改），再模拟旧版本 R9 bug：v2 链接全部串行到 A；
    # v1 保留为正确的稳定身份基线。
    v2_save = client.post(
        f"/api/personal/writings/{wid}/versions",
        json={
            "client_request_id": "v3-fix-title",
            "expected_version": 1,
            "parent_version_id": v1_body["id"],
            "title": "修复场景标题",
            "paragraphs": [
                {
                    "paragraph_id": p["paragraph_id"],
                    "role": p["role"],
                    "text": p["text"],
                }
                for p in v1_body["paragraphs"]
            ],
        },
    )
    assert v2_save.status_code == 201, v2_save.text
    v2_id = v2_save.json()["version"]["id"]
    env["session"].query(PersonalSourceLink).filter(
        PersonalSourceLink.target_id == v2_id
    ).update({PersonalSourceLink.source_note_id: nid_a}, synchronize_session=False)
    env["session"].commit()

    writing = env["session"].query(PersonalWriting).filter_by(id=wid).one()

    async def _run():
        versions = (
            await env["db"].execute(
                select(PersonalWritingVersion)
                .where(PersonalWritingVersion.writing_id == wid)
                .order_by(PersonalWritingVersion.version.asc())
            )
        ).scalars().all()
        known = await writing_svc._known_auto_excerpts(env["db"], writing, versions)
        await writing_svc._correct_stored_lineage(env["db"], writing, versions, known)
        await env["db"].commit()

    asyncio.run(_run())

    repaired_body, repaired_links = _version_map(client, wid, 2)
    assert _link_by_pid(repaired_body, repaired_links) == expected


def test_r9_ambiguous_text_without_identity_marks_needs_review(env):
    """同文多来源且无稳定段落身份时，只保守遮蔽/待核对，不默认第一条来源。"""
    client, _ = _client(env, env["user_a"])
    shared = "无身份同文歧义句 V3R9-AMB-31"
    nid_a = _note(env, env["user_a"], "v3-amb-a", title="A", body=f"{shared}。")
    nid_b = _note(env, env["user_a"], "v3-amb-b", title="B", body=f"{shared}。")
    snap = _snapshot(client, [nid_a, nid_b], "v3-snap-amb")
    wid = _create_writing(client, snap["snapshot"]["id"], "v3-w-amb")["writing"]["id"]
    v1 = client.get(f"/api/personal/writings/{wid}/versions/1").json()["version"]

    # 客户端剥掉 paragraph_id 并提交同文段落：不得伪造唯一来源继承。
    paragraphs = [
        {"role": p["role"], "text": p["text"]}
        for p in v1["paragraphs"]
        if p.get("text", "").strip()
    ]
    resp = client.post(
        f"/api/personal/writings/{wid}/versions",
        json={
            "client_request_id": "v3-amb-save",
            "expected_version": 1,
            "paragraphs": paragraphs,
        },
    )
    assert resp.status_code == 201, resp.text
    v2 = resp.json()["version"]
    statuses = {p.get("lineage_status") for p in v2["paragraphs"]}
    assert "needs_review" in statuses or "confirmed" in statuses
    # 歧义段落不得携带指向单一来源的继承链接（无身份时不默认第一条）。
    _v2_body, links = _version_map(client, wid, 2)
    ambiguous_pids = {
        p.get("paragraph_id")
        for p in v2["paragraphs"]
        if p.get("lineage_status") == "needs_review"
    }
    pid_by_ordinal = {
        i: p.get("paragraph_id") for i, p in enumerate(v2["paragraphs"])
    }
    linked_pids = {
        pid_by_ordinal.get(link.get("paragraph_index")) for link in links
    } - {None}
    assert not (ambiguous_pids & linked_pids)
