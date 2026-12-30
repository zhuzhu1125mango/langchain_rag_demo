"""R1/R2 后端整改正式回归（隔离 SQLite + 合成数据，不调用模型、不读私人数据）。

R1 来源与版本继承：
- 漏传 parent_version_id 时按内容识别自动摘录，历史错标在读取/导出前纠正；
- 失效后历史版本/指定版本/MD/JSON/整账号导出/幂等重放均不带未授权原文；
- 真实手写不静默销毁；显式 keep_independent 保留但带风险警示；仅撤回授权同样脱敏；
- 重排保留段落 ID 仍继承证据；B 账号隔离。

R2 删除事务可靠性：
- 派生清理保存点隔离，内层写入失败不回滚外层笔记删除；
- failed 状态可观察（仅类别/错误类型，无 SQL 参数/正文）、可重试，重启新会话后可清零；
- 同一来源关联两篇作品时一篇故障一篇正常；跨账号不可见/不可重试；
- 外层提交失败时异常上抛，不返回成功 purged 响应。
"""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.orm import Session

from src.auth import CurrentUser, get_current_user
from src.api import config as config_api
from src.services import account_service
from src.services import personal_memory_service as mem_svc
from src.services import personal_notes_service as notes_service
from src.services import personal_writing_service as writing_svc
from tests import test_p3a_writing as tw
from tests.test_p3a_writing import env  # noqa: F401  # 复用 SQLite 内存夹具


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _strip_paragraphs(paragraphs):
    return [
        {k: p[k] for k in ("paragraph_id", "role", "text") if k in p}
        for p in paragraphs
    ]


def _marker_paragraph_index(version: dict, marker: str) -> int:
    for index, paragraph in enumerate(version["paragraphs"]):
        if marker in (paragraph.get("text") or ""):
            return index
    raise AssertionError(f"marker not found in version paragraphs: {version.get('version')}")


def _new_session(env):
    session = Session(env["engine"])
    return session, tw._AsyncFacade(session)


def _delete_note(env, user_id, note_id, request_id="del-perm"):
    return asyncio.run(
        notes_service.delete_note(
            env["db"],
            user_id=user_id,
            note_id=note_id,
            payload={
                "client_request_id": request_id,
                "permanent": True,
                "expected_version": 1,
            },
        )
    )


def _export_all_entries(client, root: str, marker: str, wid: str, max_version: int = 3):
    """覆盖默认 MD/JSON、指定历史版本、版本详情与作品详情，返回命中列表。"""
    leaks = []
    urls = [
        f"{root}/export?format=markdown",
        f"{root}/export?format=json",
        f"{root}",
    ]
    for version in range(1, max_version + 1):
        urls.extend(
            [
                f"{root}/export?format=markdown&version={version}",
                f"{root}/export?format=json&version={version}",
                f"{root}/versions/{version}",
            ]
        )
    for url in urls:
        resp = client.get(url)
        assert resp.status_code == 200, (url, resp.status_code, resp.text[:300])
        if marker in resp.text:
            leaks.append(url)
    return leaks


def _setup_writing_with_restore(env, client, user_id, *, marker, req_prefix="r1"):
    """建笔记→快照→写作 v1→提纲 v2 改写→v3 恢复原文（默认漏传 parent）。"""
    note_id = tw._note(env, user_id, f"{req_prefix}-note", title="合成随笔", body=marker)
    snap = tw._snapshot(client, [note_id], f"{req_prefix}-snap")
    created = tw._create_writing(client, snap["snapshot"]["id"], f"{req_prefix}-w")
    wid = created["writing"]["id"]
    v1 = created["version"]
    original = _strip_paragraphs(v1["paragraphs"])
    marker_index = _marker_paragraph_index(v1, marker)

    edited = [dict(p) for p in original]
    edited[marker_index]["text"] = "EDITED-GENUINE-REWRITE-771"
    v2_resp = client.post(
        f"/api/personal/writings/{wid}/outline",
        json={
            "client_request_id": f"{req_prefix}-outline2",
            "expected_version": 1,
            "paragraphs": edited,
        },
    )
    assert v2_resp.status_code == 201, v2_resp.text
    v2 = v2_resp.json()["version"]

    restore_payload = {
        "client_request_id": f"{req_prefix}-restore3",
        "expected_version": 2,
        "paragraphs": original,
        "title": "恢复稿",
    }
    return note_id, wid, v1, v2, original, marker_index, restore_payload


# ---------------------------------------------------------------------------
# R1：漏传父版本 + 内容对照 + 全入口脱敏
# ---------------------------------------------------------------------------


def test_r1_missing_parent_content_match_and_all_exports_redacted(env):
    user_id = env["user_a"]
    client, _ = tw._client(env, user_id)
    marker = f"R1-MARKER-{uuid.uuid4().hex}"
    note_id, wid, v1, v2, original, marker_index, restore_payload = _setup_writing_with_restore(
        env, client, user_id, marker=marker
    )

    # 旧客户端只发 expected_version，不发 parent_version_id：服务端以最新 v2 为父。
    v3_resp = client.post(
        f"/api/personal/writings/{wid}/versions", json=restore_payload
    )
    assert v3_resp.status_code == 201, v3_resp.text
    v3 = v3_resp.json()["version"]
    assert v3["parent_version_id"] == v2["id"]  # 缺省回退最新版（乐观锁与底稿分离）
    assert v3["paragraphs"][marker_index]["provenance"] == "auto_excerpt"

    # 持久行的错误谱系也应在清理/读取前被纠正（v3 已落库为 auto_excerpt）。
    session, db = _new_session(env)
    try:
        row = session.execute(
            text("SELECT content_json FROM personal_writing_versions WHERE id=:id"),
            {"id": v3["id"]},
        ).scalar_one()
        persisted = json.loads(row) if isinstance(row, str) else row
        assert persisted["paragraphs"][marker_index]["provenance"] == "auto_excerpt"
    finally:
        session.close()

    # 彻底删除笔记：外层提交成功，作品因存在真实改写进入 pending_decision，但读取立即脱敏。
    result = _delete_note(env, user_id, note_id)
    assert result.status_code == 200
    assert result.body["delete_state"] == "deleted"
    assert result.body["derived_cleanup"]["snapshots_invalidated"] >= 1

    other, other_db = _new_session(env)
    try:
        note_state = other.execute(
            text("SELECT delete_state, current_revision FROM personal_notes WHERE id=:id"),
            {"id": note_id},
        ).one()
        assert note_state == ("deleted", 0)
        snapshot_invalid = other.execute(
            text(
                "SELECT invalidated_at IS NOT NULL FROM personal_material_snapshots "
                "WHERE id=(SELECT source_snapshot_id FROM personal_writings WHERE id=:w)"
            ),
            {"w": wid},
        ).scalar_one()
        assert bool(snapshot_invalid) is True
        status = other.execute(
            text("SELECT derived_cleanup_status FROM personal_writings WHERE id=:w"),
            {"w": wid},
        ).scalar_one()
        assert status in {"pending_decision", "cleaned"}

        fresh_client, _ = tw._client(env, user_id, session=other)
        root = f"/api/personal/writings/{wid}"
        leaks = _export_all_entries(fresh_client, root, marker, wid)
        assert leaks == [], f"未授权原文泄漏于：{leaks}"

        # 整账号导出同样无标记。
        account_export = asyncio.run(account_service.export_user_data(other_db, user_id))
        assert marker not in json.dumps(account_export, ensure_ascii=False)

        # 幂等重放删除不恢复正文、不泄漏。
        replay = _delete_note(env, user_id, note_id, request_id="del-perm")
        assert replay.status_code in (200, 202)
        leaks = _export_all_entries(fresh_client, root, marker, wid)
        assert leaks == []
    finally:
        other.close()


def test_r1_explicit_parent_version_restores_real_lineage(env):
    user_id = env["user_a"]
    client, _ = tw._client(env, user_id)
    marker = f"R1-PARENT-{uuid.uuid4().hex}"
    note_id, wid, v1, v2, original, marker_index, restore_payload = _setup_writing_with_restore(
        env, client, user_id, marker=marker, req_prefix="r1p"
    )
    restore_payload["parent_version_id"] = v1["id"]
    v3_resp = client.post(
        f"/api/personal/writings/{wid}/versions", json=restore_payload
    )
    assert v3_resp.status_code == 201, v3_resp.text
    v3 = v3_resp.json()["version"]
    assert v3["parent_version_id"] == v1["id"]
    assert v3["paragraphs"][marker_index]["provenance"] == "auto_excerpt"

    result = _delete_note(env, user_id, note_id, request_id="del-parent")
    assert result.status_code == 200
    other, other_db = _new_session(env)
    try:
        fresh_client, _ = tw._client(env, user_id, session=other)
        leaks = _export_all_entries(
            fresh_client, f"/api/personal/writings/{wid}", marker, wid
        )
        assert leaks == []
    finally:
        other.close()


def test_r1_withdraw_authorization_redacts_without_deleting_note(env):
    user_id = env["user_a"]
    client, _ = tw._client(env, user_id)
    marker = f"R1-WITHDRAW-{uuid.uuid4().hex}"
    note_id = tw._note(env, user_id, "wd-note", title="撤回随笔", body=marker)
    snap = tw._snapshot(client, [note_id], "wd-snap")
    sid = snap["snapshot"]["id"]
    created = tw._create_writing(client, sid, "wd-w")
    wid = created["writing"]["id"]

    asyncio.run(
        mem_svc.withdraw_snapshot_authorization(
            env["db"], user_id=user_id, snapshot_id=sid, reason="authorization_withdrawn"
        )
    )

    # 笔记仍在（仅撤授权），但写作所有出口立即脱敏。
    note = asyncio.run(
        notes_service.get_note_detail(env["db"], user_id=user_id, note_id=note_id)
    )
    assert note["note"]["id"] == note_id
    other, _ = _new_session(env)
    try:
        fresh_client, _ = tw._client(env, user_id, session=other)
        leaks = _export_all_entries(
            fresh_client, f"/api/personal/writings/{wid}", marker, wid, max_version=1
        )
        assert leaks == []
        source_map = fresh_client.get(f"/api/personal/writings/{wid}/source-map")
        assert source_map.status_code == 200
        assert marker not in source_map.text
    finally:
        other.close()


def test_r1_genuine_handwritten_text_not_silently_destroyed(env):
    user_id = env["user_a"]
    client, _ = tw._client(env, user_id)
    marker = f"R1-AUTO-{uuid.uuid4().hex}"
    hand_marker = f"R1-HAND-{uuid.uuid4().hex}"
    note_id = tw._note(env, user_id, "hand-note", title="手写随笔", body=marker)
    snap = tw._snapshot(client, [note_id], "hand-snap")
    created = tw._create_writing(client, snap["snapshot"]["id"], "hand-w")
    wid = created["writing"]["id"]
    v1 = created["version"]

    # 人工定稿：一段真正手写（不命中任何已知自动摘录）。
    paragraphs = _strip_paragraphs(v1["paragraphs"])
    paragraphs.append({"role": "paragraph", "text": hand_marker})
    save = client.post(
        f"/api/personal/writings/{wid}/versions",
        json={
            "client_request_id": "hand-v2",
            "expected_version": 1,
            "title": "手写稿",
            "paragraphs": paragraphs,
        },
    )
    assert save.status_code == 201, save.text

    _delete_note(env, user_id, note_id, request_id="del-hand")
    other, _ = _new_session(env)
    try:
        fresh_client, _ = tw._client(env, user_id, session=other)
        root = f"/api/personal/writings/{wid}"
        # 自动摘录被遮蔽，真实手写保留（待核对标记），不被静默销毁。
        export_json = fresh_client.get(f"{root}/export?format=json")
        assert export_json.status_code == 200
        assert marker not in export_json.text
        assert hand_marker in export_json.text

        detail = fresh_client.get(root)
        assert detail.status_code == 200
        assert marker not in detail.text
        assert hand_marker in detail.text

        # 预览明确要求显式决定。
        preview = fresh_client.get(f"{root}/derived-cleanup/preview")
        assert preview.status_code == 200, preview.text
        body = preview.json()
        assert body["requires_explicit_decision"] is True
        assert body["counts"]["handwritten_paragraphs"] >= 1
    finally:
        other.close()


def test_r1_keep_independent_retains_with_risk_warning_and_b_account_isolated(env):
    user_id = env["user_a"]
    other_user = env["user_b"]
    client, _ = tw._client(env, user_id)
    marker = f"R1-KEEP-{uuid.uuid4().hex}"
    note_id = tw._note(env, user_id, "keep-note", title="保留随笔", body=marker)
    snap = tw._snapshot(client, [note_id], "keep-snap")
    created = tw._create_writing(client, snap["snapshot"]["id"], "keep-w")
    wid = created["writing"]["id"]
    v1 = created["version"]

    # 加入真实手写段，使删除后进入 pending_decision 而非自动清除，用户才可显式保留原文。
    hand_paragraphs = _strip_paragraphs(v1["paragraphs"])
    hand_paragraphs.append({"role": "paragraph", "text": f"KEEP-HAND-{uuid.uuid4().hex}"})
    hand_save = client.post(
        f"/api/personal/writings/{wid}/versions",
        json={
            "client_request_id": "keep-hand-v2",
            "expected_version": 1,
            "title": "保留稿",
            "paragraphs": hand_paragraphs,
        },
    )
    assert hand_save.status_code == 201, hand_save.text

    _delete_note(env, user_id, note_id, request_id="del-keep")
    # 先看预览（存在手写字段，要求显式决定）。
    preview = client.get(f"/api/personal/writings/{wid}/derived-cleanup/preview")
    assert preview.status_code == 200, preview.text
    assert preview.json()["requires_explicit_decision"] is True

    decision = client.post(
        f"/api/personal/writings/{wid}/derived-cleanup",
        json={
            "client_request_id": "keep-decision-1",
            "decision": "keep_independent",
        },
    )
    assert decision.status_code == 200, decision.text
    assert decision.json()["writing"]["preservation_decision"] == "keep_independent"

    # 显式保留允许原文保留，但导出必须带风险警示。
    export_md = client.get(f"/api/personal/writings/{wid}/export?format=markdown")
    assert export_md.status_code == 200
    assert marker in export_md.text
    assert "风险" in export_md.text or "保留" in export_md.text
    export_json = client.get(f"/api/personal/writings/{wid}/export?format=json")
    assert export_json.json()["warning"]

    # B 账号：详情/导出/预览/决定/重试全部 404，账号导出无 A 的作品。
    b_client, _ = tw._client(env, other_user)
    assert b_client.get(f"/api/personal/writings/{wid}").status_code == 404
    assert (
        b_client.get(f"/api/personal/writings/{wid}/export?format=json").status_code == 404
    )
    assert (
        b_client.get(f"/api/personal/writings/{wid}/derived-cleanup/preview").status_code
        == 404
    )
    assert (
        b_client.post(
            f"/api/personal/writings/{wid}/derived-cleanup",
            json={"client_request_id": "b-keep", "decision": "purge_auto"},
        ).status_code
        == 404
    )
    assert (
        b_client.post(f"/api/personal/writings/{wid}/derived-cleanup/retry").status_code
        == 404
    )
    other, other_db = _new_session(env)
    try:
        b_export = asyncio.run(account_service.export_user_data(other_db, other_user))
        assert marker not in json.dumps(b_export, ensure_ascii=False)
        assert b_export.get("personal_writings", {}).get("writings") == []
    finally:
        other.close()


def test_r1_reorder_preserves_paragraph_identity_and_lineage(env):
    user_id = env["user_a"]
    client, _ = tw._client(env, user_id)
    marker = f"R1-REORDER-{uuid.uuid4().hex}"
    note_id = tw._note(env, user_id, "reorder-note", title="重排随笔", body=marker)
    snap = tw._snapshot(client, [note_id], "reorder-snap")
    created = tw._create_writing(client, snap["snapshot"]["id"], "reorder-w")
    wid = created["writing"]["id"]
    v1 = created["version"]
    original = _strip_paragraphs(v1["paragraphs"])
    assert len(original) >= 2
    reordered = list(reversed(original))

    resp = client.post(
        f"/api/personal/writings/{wid}/outline",
        json={
            "client_request_id": "reorder-outline2",
            "expected_version": 1,
            "paragraphs": reordered,
        },
    )
    assert resp.status_code == 201, resp.text
    v2 = resp.json()["version"]
    # 重排后 marker 段落仍为 auto_excerpt（按 paragraph_id 继承，不因子序号变化误判）。
    new_marker_index = _marker_paragraph_index(v2, marker)
    assert v2["paragraphs"][new_marker_index]["provenance"] == "auto_excerpt"

    _delete_note(env, user_id, note_id, request_id="del-reorder")
    other, _ = _new_session(env)
    try:
        fresh_client, _ = tw._client(env, user_id, session=other)
        leaks = _export_all_entries(
            fresh_client, f"/api/personal/writings/{wid}", marker, wid, max_version=2
        )
        assert leaks == []
    finally:
        other.close()


# ---------------------------------------------------------------------------
# R2：保存点隔离 / 失败可观察可重试 / 双作品 / 外层提交失败
# ---------------------------------------------------------------------------


def test_r2_cleanup_failure_isolated_committed_and_retryable(env):
    user_id = env["user_a"]
    client, _ = tw._client(env, user_id)
    marker = f"R2-FAIL-{uuid.uuid4().hex}"
    note_id = tw._note(env, user_id, "r2-note", title="故障随笔", body=marker)
    snap = tw._snapshot(client, [note_id], "r2-snap")
    created = tw._create_writing(client, snap["snapshot"]["id"], "r2-w")
    wid = created["writing"]["id"]

    # 真实数据库写入失败注入：阻止版本 JSON 更新（清理 UPDATE 必失败）。
    env["session"].execute(
        text(
            """
            CREATE TRIGGER fail_purge BEFORE UPDATE OF content_json
            ON personal_writing_versions
            BEGIN SELECT RAISE(ABORT, 'synthetic cleanup failure'); END
            """
        )
    )
    env["session"].commit()

    result = _delete_note(env, user_id, note_id, request_id="del-r2-fail")
    assert result.status_code == 200
    # 外层删除事务已提交：响应显式携带未完成清理，而不是声称全部彻底。
    assert result.body["derived_cleanup"]["all_derived_cleanup_complete"] is False
    assert result.body["derived_cleanup_warning"]

    other, other_db = _new_session(env)
    try:
        note_row = other.execute(
            text("SELECT delete_state, current_revision FROM personal_notes WHERE id=:id"),
            {"id": note_id},
        ).one()
        assert note_row == ("deleted", 0)
        revision_count = other.execute(
            text("SELECT count(*) FROM personal_note_revisions WHERE note_id=:id"),
            {"id": note_id},
        ).scalar_one()
        assert revision_count == 0
        snapshot_invalid = other.execute(
            text(
                "SELECT invalidated_at IS NOT NULL FROM personal_material_snapshots WHERE id=:s"
            ),
            {"s": snap["snapshot"]["id"]},
        ).scalar_one()
        assert bool(snapshot_invalid) is True

        status, attempts, last_error, detail_json = other.execute(
            text(
                "SELECT derived_cleanup_status, derived_cleanup_attempts, "
                "derived_cleanup_last_error, derived_cleanup_detail "
                "FROM personal_writings WHERE id=:w"
            ),
            {"w": wid},
        ).one()
        assert status == "failed"
        assert attempts >= 1
        assert last_error == "derived_cleanup_write_failed"
        detail = json.loads(detail_json) if isinstance(detail_json, str) else detail_json
        assert detail["last_error"]["category"] == "derived_cleanup_write_failed"
        assert detail["last_error"]["error_type"]
        # 错误字段不得持久化原始 SQL 错误文本、SQL 参数或私人文本。
        serialized = json.dumps(detail, ensure_ascii=False)
        assert "synthetic cleanup failure" not in serialized
        assert marker not in serialized

        # 失败期间读取立即脱敏（依赖实时来源状态，不依赖清理成功）。
        fresh_client, _ = tw._client(env, user_id, session=other)
        export_json = fresh_client.get(f"/api/personal/writings/{wid}/export?format=json")
        assert export_json.status_code == 200
        assert marker not in export_json.text

        # 重启语义：丢弃触发器（模拟故障消除），新 session 重试后清零。
        other.execute(text("DROP TRIGGER fail_purge"))
        other.commit()
        retry = asyncio.run(
            writing_svc.retry_derived_cleanup(other_db, user_id=user_id, writing_id=wid)
        )
        assert retry.status_code == 200
        assert retry.body["writing"]["derived_cleanup_status"] == "cleaned"

        other.expire_all()
        final_status = other.execute(
            text("SELECT derived_cleanup_status FROM personal_writings WHERE id=:w"),
            {"w": wid},
        ).scalar_one()
        assert final_status == "cleaned"
        final_export = fresh_client.get(
            f"/api/personal/writings/{wid}/export?format=markdown"
        )
        assert marker not in final_export.text
    finally:
        other.close()


def test_r2_two_writings_one_fails_one_clean_and_cross_account(env):
    user_id = env["user_a"]
    other_user = env["user_b"]
    client, _ = tw._client(env, user_id)
    marker = f"R2-TWO-{uuid.uuid4().hex}"
    note_id = tw._note(env, user_id, "two-note", title="双作品随笔", body=marker)
    snap = tw._snapshot(client, [note_id], "two-snap")
    sid = snap["snapshot"]["id"]
    w1 = tw._create_writing(client, sid, "two-w1", title="故障作品")["writing"]["id"]
    w2 = tw._create_writing(client, sid, "two-w2", title="正常作品")["writing"]["id"]

    # 仅让 w1 的版本 UPDATE 失败（触发器按 NEW.writing_id 定向）。
    env["session"].execute(
        text(
            f"""
            CREATE TRIGGER fail_w1 BEFORE UPDATE OF content_json
            ON personal_writing_versions
            WHEN NEW.writing_id = '{w1}'
            BEGIN SELECT RAISE(ABORT, 'synthetic w1 failure'); END
            """
        )
    )
    env["session"].commit()

    result = _delete_note(env, user_id, note_id, request_id="del-two")
    assert result.status_code == 200
    statuses = {
        item["writing_id"]: item["status"]
        for item in result.body["derived_cleanup"]["writings"]
    }
    assert statuses[w1] == "failed"
    assert statuses[w2] == "cleaned"

    other, other_db = _new_session(env)
    try:
        status_w1 = other.execute(
            text("SELECT derived_cleanup_status FROM personal_writings WHERE id=:w"),
            {"w": w1},
        ).scalar_one()
        status_w2 = other.execute(
            text("SELECT derived_cleanup_status FROM personal_writings WHERE id=:w"),
            {"w": w2},
        ).scalar_one()
        assert status_w1 == "failed"
        assert status_w2 == "cleaned"

        # B 账号看不到 w1，也不能重试。
        b_client, _ = tw._client(env, other_user, session=other)
        assert (
            b_client.post(
                f"/api/personal/writings/{w1}/derived-cleanup/retry"
            ).status_code
            == 404
        )

        other.execute(text("DROP TRIGGER fail_w1"))
        other.commit()
        retry = asyncio.run(
            writing_svc.retry_derived_cleanup(other_db, user_id=user_id, writing_id=w1)
        )
        assert retry.status_code == 200
        assert retry.body["writing"]["derived_cleanup_status"] == "cleaned"
    finally:
        other.close()


def test_r2_outer_commit_failure_raises_without_success_body(env, monkeypatch):
    user_id = env["user_a"]
    client, _ = tw._client(env, user_id)
    marker = f"R2-COMMIT-{uuid.uuid4().hex}"
    note_id = tw._note(env, user_id, "commit-note", title="提交故障随笔", body=marker)
    snap = tw._snapshot(client, [note_id], "commit-snap")
    tw._create_writing(client, snap["snapshot"]["id"], "commit-w")

    # 用全新会话删除，避免身份映射中的过期快照触发内部 commit；仅让最终提交失败。
    session = Session(env["engine"])
    db = tw._AsyncFacade(session)

    async def _boom():
        raise RuntimeError("synthetic outer commit failure")

    monkeypatch.setattr(db, "commit", _boom)
    with pytest.raises(RuntimeError, match="outer commit failure"):
        asyncio.run(
            notes_service.delete_note(
                db,
                user_id=user_id,
                note_id=note_id,
                payload={
                    "client_request_id": "del-commit-fail",
                    "permanent": True,
                    "expected_version": 1,
                },
            )
        )
    session.rollback()
    session.close()

    # 外层事务确实未提交：笔记仍 active。
    check_session = Session(env["engine"])
    try:
        state = check_session.execute(
            text("SELECT delete_state FROM personal_notes WHERE id=:id"),
            {"id": note_id},
        ).scalar_one()
        assert state == "active"
    finally:
        check_session.close()


# ---------------------------------------------------------------------------
# 列表增强：搜索 / 排序 / 定稿过滤 / 分页
# ---------------------------------------------------------------------------


def test_list_writings_search_sort_final_filter_and_pagination(env):
    user_id = env["user_a"]
    client, _ = tw._client(env, user_id)
    snap1 = tw._snapshot(
        client, [tw._note(env, user_id, "list-n1", title="列表一", body="列表素材甲")], "list-s1"
    )
    snap2 = tw._snapshot(
        client, [tw._note(env, user_id, "list-n2", title="列表二", body="列表素材乙")], "list-s2"
    )
    alpha = tw._create_writing(client, snap1["snapshot"]["id"], "list-w1", title="Alpha 文章")
    beta = tw._create_writing(client, snap2["snapshot"]["id"], "list-w2", title="Beta 草稿")
    alpha_id = alpha["writing"]["id"]

    # Alpha 保存一个人工定稿。
    save = client.post(
        f"/api/personal/writings/{alpha_id}/versions",
        json={
            "client_request_id": "list-alpha-final",
            "expected_version": 1,
            "title": "Alpha 文章",
            "paragraphs": [{"role": "paragraph", "text": "Alpha 定稿正文"}],
        },
    )
    assert save.status_code == 201, save.text

    searched = client.get("/api/personal/writings", params={"q": "Alpha"})
    assert searched.status_code == 200
    items = searched.json()["items"]
    assert [i["id"] for i in items] == [alpha_id]
    assert items[0]["has_final"] is True
    assert items[0]["latest_final_version"] == 2

    title_asc = client.get("/api/personal/writings", params={"sort": "title_asc"}).json()["items"]
    assert [i["title"] for i in title_asc] == ["Alpha 文章", "Beta 草稿"]

    finals = client.get("/api/personal/writings", params={"has_final": "true"}).json()["items"]
    assert [i["id"] for i in finals] == [alpha_id]
    drafts = client.get("/api/personal/writings", params={"has_final": "false"}).json()["items"]
    assert [i["id"] for i in drafts] == [beta["writing"]["id"]]

    ready = client.get("/api/personal/writings", params={"status": "ready"}).json()["items"]
    assert [i["id"] for i in ready] == [alpha_id]

    page1 = client.get("/api/personal/writings", params={"limit": 1, "sort": "created_desc"}).json()
    assert len(page1["items"]) == 1
    assert page1["next_cursor"] == "1"
    page2 = client.get(
        "/api/personal/writings",
        params={"limit": 1, "sort": "created_desc", "cursor": page1["next_cursor"]},
    ).json()
    assert len(page2["items"]) == 1
    assert page2["next_cursor"] is None

    bad_sort = client.get("/api/personal/writings", params={"sort": "nope"})
    assert bad_sort.status_code == 400


# ---------------------------------------------------------------------------
# R4：受信任服务端环境标识
# ---------------------------------------------------------------------------


def test_config_info_returns_trusted_server_environment():
    app = FastAPI()
    app.include_router(config_api.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id=str(uuid.uuid4()), is_authenticated=True, auth_method="jwt"
    )
    from fastapi.testclient import TestClient

    client = TestClient(app)
    resp = client.get("/api/config/info")
    assert resp.status_code == 200, resp.text
    environment = resp.json()["environment"]
    assert environment["app_env"]
    assert isinstance(environment["is_production"], bool)
    assert isinstance(environment["in_docker"], bool)
    assert environment["database_driver"].startswith("postgresql")
    assert environment["database_isolation"] == "server_managed"
    # 不得泄漏数据库凭据。
    assert "password" not in json.dumps(environment).lower()
    assert "isolation_notice" in environment
