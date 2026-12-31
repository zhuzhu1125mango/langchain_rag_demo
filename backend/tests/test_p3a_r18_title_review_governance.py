"""R18（P0）标题/review 来源治理 + 统一读时脱敏/持久清理正式回归（SQLite）。

固化 review-f48e4ec 的 natural.py / metadata.py 反例：

- 永久删除唯一来源笔记后，被删笔记标题不得经 auto heading → 变体 title →
  content_json.title → 版本详情/批次/MD/JSON/整账号导出残留；
- 模型注入的顶层 title、被替换的 auto_heading 正文、review.reason 自由文本
  不得进入响应、DB、批次或导出；
- 仅撤回授权、清理失败重试、重启新会话、跨账号隔离、手写标题保留。

全部使用内存 SQLite 与合成数据，无网络、无私人数据；PG 对应用例见
test_p3a_r18_title_review_postgres.py。
"""

from __future__ import annotations

import asyncio
import json

import pytest
from sqlalchemy.orm import Session

from src.models.personal_writing import (
    PersonalWriting,
    PersonalWritingGenerationBatch,
    PersonalWritingVersion,
)
from src.services import account_service
from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_memory_service as mem_svc
from src.services import personal_notes_service as notes_svc
from src.services import personal_source_governance as governance
from src.services import personal_writing_service as writing_svc
from test_p3a_b2b01_generation_batches import _enable_settings, _gen_payload
from test_p3a_b2b02_generation_validation import (
    _ScriptedProvider,
    _setup_with_secret,
)
from test_p3a_writing import (
    _client,
    _confirm,
    _create_writing,
    _note,
    _snapshot,
    env,  # noqa: F401
)

NOTE_TITLE = "R18_NOTE_TITLE_5521"
NOTE_BODY_MARKER = "R18_NOTE_BODY_5522"
WORK_TITLE = "R18_HAND_WORK_TITLE_8842"
INJ_TITLE = "R18_INJ_TITLE_7711"
INJ_HEADING = "R18_INJ_HEADING_7712"
INJ_REVIEW = "R18_INJ_REVIEW_7713"
INJ_REVIEW_SUMMARY = "R18_INJ_REVIEW_SUMMARY_7714"


@pytest.fixture(autouse=True)
def _reset_globals():
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)
    yield
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)


def _setup_natural(env, req_prefix: str, *, note_title: str = NOTE_TITLE,
                   work_title: str = WORK_TITLE, body_marker: str = NOTE_BODY_MARKER):
    client, _ = _client(env, env["user_a"])
    nid = _note(
        env,
        env["user_a"],
        f"{req_prefix}-note",
        title=note_title,
        body=f"第一段包含 {body_marker} 的合成正文，用于核对来源。\n\n第二段补充说明。",
    )
    snap = _snapshot(client, [nid], f"{req_prefix}-snap")
    created = _create_writing(client, snap["snapshot"]["id"], f"{req_prefix}-w",
                              title=work_title)
    wid = created["writing"]["id"]
    outline = created["version"]
    conf = _confirm(client, wid, outline["version"], f"{req_prefix}-conf")
    assert conf.status_code == 201, conf.text
    return client, nid, snap, wid, outline


def _generate(client, snap, outline, wid, req_id, *, variants=None, provider=None):
    if provider is not None:
        gen_provider.set_test_provider(provider)
    return client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id=req_id, variants=variants),
    )


def _account_blob(env, user_id=None):
    account = asyncio.run(
        account_service.export_user_data(env["db"], user_id or env["user_a"])
    )
    return json.dumps(account.get("personal_writings"), ensure_ascii=False)


def _delete_permanent(env, nid, req_id):
    deleted = asyncio.run(
        notes_svc.delete_note(
            env["db"],
            user_id=env["user_a"],
            note_id=nid,
            payload={
                "client_request_id": req_id,
                "expected_version": 1,
                "permanent": True,
            },
        )
    )
    assert deleted.status_code == 200, deleted.text
    env["session"].expire_all()
    return deleted


# ---------------------------------------------------------------------------
# 1. natural.py 反例：永久删除后五出口零来源标题/正文标记，手写作品名保留
# ---------------------------------------------------------------------------


def test_r18_natural_delete_title_gone_from_all_outputs(env):
    _enable_settings()
    client, nid, snap, wid, outline = _setup_natural(env, "r18nat")

    r = _generate(client, snap, outline, wid, "r18nat-gen")
    assert r.status_code == 201, r.text
    body = r.json()
    version_nums = [v["version"] for v in body["versions_summary"]]
    batch_id = body["batch"]["id"]
    assert len(version_nums) == 2

    # 删除前：生成稿标题已受信化（作品手写名），绝不使用笔记标题。
    # R20：仅允许“本人已授权、来源正确（source_note_id==nid）且 available=true”
    # 的独立 source_links[] 展示 note_title；排除该字段后整个响应仍不得含笔记标题。
    for num in version_nums:
        before = client.get(f"/api/personal/writings/{wid}/versions/{num}").json()
        assert before["version"]["title"] == WORK_TITLE
        titled_links = [
            link
            for link in before.get("source_links", [])
            if link.get("note_title") == NOTE_TITLE
        ]
        assert titled_links, "前置条件：授权来源链接应可展示 note_title"
        for link in titled_links:
            assert link["available"] is True
            assert link["source_note_id"] == nid
            link.pop("note_title")
        assert NOTE_TITLE not in json.dumps(before, ensure_ascii=False)

    _delete_permanent(env, nid, "r18nat-del")

    # 触发读路径 reconcile（GET 作品详情）。
    root = client.get(f"/api/personal/writings/{wid}")
    assert root.status_code == 200, root.text
    assert root.json()["writing"]["derived_cleanup_status"] == "cleaned"

    forbidden = [NOTE_TITLE, NOTE_BODY_MARKER]
    for num in version_nums:
        detail = client.get(f"/api/personal/writings/{wid}/versions/{num}")
        assert detail.status_code == 200
        for marker in forbidden:
            assert marker not in detail.text, f"version {num} 残留 {marker}"

        md = client.get(
            f"/api/personal/writings/{wid}/export?format=markdown&version={num}"
        )
        assert md.status_code == 200
        for marker in forbidden:
            assert marker not in md.text, f"markdown {num} 残留 {marker}"
        # 手写作品名作为安全标题保留在 MD 标题/文件名语义中。
        assert WORK_TITLE in md.text

        j = client.get(
            f"/api/personal/writings/{wid}/export?format=json&version={num}"
        )
        assert j.status_code == 200
        for marker in forbidden:
            assert marker not in j.text, f"json {num} 残留 {marker}"
        assert j.json()["content"]["title"] == WORK_TITLE
        assert j.json()["version"]["title"] == WORK_TITLE

    poll = client.get(f"/api/personal/writings/{wid}/generation-batches/{batch_id}")
    assert poll.status_code == 200
    for marker in forbidden:
        assert marker not in poll.text

    # 整账号 personal_writings 分区。
    account_blob = _account_blob(env)
    for marker in forbidden:
        assert marker not in account_blob
    assert WORK_TITLE in account_blob

    # DB 行本体：版本 JSON 与批次 progress/error_message 均无来源标题。
    for version in env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, kind="draft"
    ):
        raw = json.dumps(version.content_json, ensure_ascii=False)
        for marker in forbidden:
            assert marker not in raw
        assert version.content_json["title"] == WORK_TITLE
    batch_row = env["session"].query(PersonalWritingGenerationBatch).filter_by(
        id=batch_id
    ).one()
    assert NOTE_TITLE not in json.dumps(batch_row.progress or {}, ensure_ascii=False)
    assert NOTE_TITLE not in (batch_row.error_message or "")

    writing = env["session"].query(PersonalWriting).filter_by(id=wid).one()
    assert writing.derived_cleanup_status == "cleaned"
    assert (writing.derived_cleanup_detail or {}).get("verified") is True


# ---------------------------------------------------------------------------
# 2. metadata.py 反例：注入 title / heading 正文 / review 自由文本被服务端治理
# ---------------------------------------------------------------------------


def test_r18_metadata_injected_title_heading_review_neutralized(env):
    _enable_settings()
    client, nid, body_marker, snap, wid, outline = _setup_with_secret(
        env, req_prefix="r18meta"
    )

    def _mutate(request, result):
        output = result.variants["original_voice"]
        output["title"] = f"{INJ_TITLE} TITLE"
        heading_idx = next(
            i for i, p in enumerate(output["paragraphs"])
            if p.get("role") == "heading" or p.get("provenance") == "auto_heading"
        )
        output["paragraphs"][heading_idx]["text"] = f"{INJ_HEADING} HEADING"
        review_para = next(
            p for p in output["paragraphs"] if isinstance(p.get("review"), dict)
        )
        review_para["review"] = {
            "status": "needs_verification",
            "reason": f"{INJ_REVIEW} REVIEW",
            "summary": INJ_REVIEW_SUMMARY,
            "note": "free text must be dropped",
        }

    r = _generate(
        client, snap, outline, wid, "r18meta-gen",
        variants=["original_voice"], provider=_ScriptedProvider(mutate=_mutate),
    )
    assert r.status_code == 201, r.text
    version_num = r.json()["versions_summary"][0]["version"]

    # 响应体在落库前即被治理。
    assert INJ_TITLE not in r.text
    assert INJ_HEADING not in r.text
    assert INJ_REVIEW not in r.text
    assert INJ_REVIEW_SUMMARY not in r.text

    detail = client.get(f"/api/personal/writings/{wid}/versions/{version_num}").json()
    version = detail["version"]
    assert version["title"] == "合成写作"
    for para in version["paragraphs"]:
        assert INJ_HEADING not in (para.get("text") or "")
        review = para.get("review")
        if isinstance(review, dict):
            assert set(review) <= {"status", "reason"}
            if "reason" in review:
                assert review["reason"] in governance.ALLOWED_REVIEW_REASONS
            assert INJ_REVIEW not in json.dumps(review, ensure_ascii=False)
            assert INJ_REVIEW_SUMMARY not in json.dumps(review, ensure_ascii=False)

    # 永久删除后五个出口仍无注入标记与来源正文标记。
    _delete_permanent(env, nid, "r18meta-del")
    for marker in (INJ_TITLE, INJ_HEADING, INJ_REVIEW, INJ_REVIEW_SUMMARY, body_marker):
        got = client.get(f"/api/personal/writings/{wid}/versions/{version_num}")
        assert marker not in got.text
        md = client.get(
            f"/api/personal/writings/{wid}/export?format=markdown&version={version_num}"
        )
        assert marker not in md.text
        j = client.get(
            f"/api/personal/writings/{wid}/export?format=json&version={version_num}"
        )
        assert marker not in j.text
    poll = client.get(
        f"/api/personal/writings/{wid}/generation-batches/{r.json()['batch']['id']}"
    )
    for marker in (INJ_TITLE, INJ_REVIEW, INJ_REVIEW_SUMMARY, body_marker):
        assert marker not in poll.text
    assert body_marker not in _account_blob(env)


# ---------------------------------------------------------------------------
# 3. 仅撤回授权：作品侧零来源标题，私人笔记本身仍可导出
# ---------------------------------------------------------------------------


def test_r18_withdraw_authorization_keeps_note_export(env):
    _enable_settings()
    client, nid, snap, wid, outline = _setup_natural(
        env, "r18wd", note_title="R18_WD_TITLE_6631",
        body_marker="R18_WD_BODY_6632", work_title="R18_WD_WORK_6633",
    )
    r = _generate(client, snap, outline, wid, "r18wd-gen")
    assert r.status_code == 201, r.text
    num = r.json()["versions_summary"][0]["version"]

    asyncio.run(
        mem_svc.withdraw_snapshot_authorization(
            env["db"], user_id=env["user_a"], snapshot_id=snap["snapshot"]["id"]
        )
    )
    env["session"].expire_all()

    got = client.get(f"/api/personal/writings/{wid}/versions/{num}")
    assert "R18_WD_TITLE_6631" not in got.text
    j = client.get(
        f"/api/personal/writings/{wid}/export?format=json&version={num}"
    )
    assert "R18_WD_TITLE_6631" not in j.text
    writings_blob = _account_blob(env)
    assert "R18_WD_TITLE_6631" not in writings_blob

    account = asyncio.run(
        account_service.export_user_data(env["db"], env["user_a"])
    )
    notes_blob = json.dumps(account.get("personal_notes"), ensure_ascii=False)
    assert "R18_WD_TITLE_6631" in notes_blob


# ---------------------------------------------------------------------------
# 4. 清理失败：读路径先遮蔽；重试（含新 session）后 DB 字段确实清零
# ---------------------------------------------------------------------------


def test_r18_purge_failure_read_mask_and_retry_verifies_db(env, monkeypatch):
    _enable_settings()
    client, nid, snap, wid, outline = _setup_natural(env, "r18retry")
    r = _generate(client, snap, outline, wid, "r18retry-gen")
    assert r.status_code == 201, r.text
    nums = [v["version"] for v in r.json()["versions_summary"]]

    calls = {"n": 0}
    original_verify = writing_svc._verify_purge_clean

    async def _flaky_verify(db, versions, batches, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return ["version[2]:title_not_safe"]
        return await original_verify(db, versions, batches, **kwargs)

    monkeypatch.setattr(writing_svc, "_verify_purge_clean", _flaky_verify)

    # 删除事务内首次清理核实失败 → failed（保存点回滚），删除仍 200。
    deleted = asyncio.run(
        notes_svc.delete_note(
            env["db"], user_id=env["user_a"], note_id=nid,
            payload={"client_request_id": "r18retry-del",
                     "expected_version": 1, "permanent": True},
        )
    )
    assert deleted.status_code == 200
    env["session"].expire_all()

    writing = env["session"].query(PersonalWriting).filter_by(id=wid).one()
    assert writing.derived_cleanup_status == "failed"
    assert writing.derived_cleanup_last_error  # 安全错误码，不含来源原文

    # 失败状态下读路径仍即时遮蔽。
    for num in nums:
        got = client.get(f"/api/personal/writings/{wid}/versions/{num}")
        assert NOTE_TITLE not in got.text

    # 恢复核实函数，用全新同步 session（模拟重启）触发重试。
    monkeypatch.setattr(writing_svc, "_verify_purge_clean", original_verify)
    env["session"].expire_all()
    fresh_session = Session(env["engine"])
    try:
        fresh_client, _ = _client(env, env["user_a"], session=fresh_session)
        for num in nums:
            got = fresh_client.get(f"/api/personal/writings/{wid}/versions/{num}")
            assert got.status_code == 200
            assert NOTE_TITLE not in got.text
        root = fresh_client.get(f"/api/personal/writings/{wid}")
        assert root.json()["writing"]["derived_cleanup_status"] == "cleaned"
    finally:
        fresh_session.close()

    # 重试后 DB 行本体确实清除（不是仅段落计数判定）。
    env["session"].expire_all()
    for version in env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, kind="draft"
    ):
        assert NOTE_TITLE not in json.dumps(version.content_json, ensure_ascii=False)
        assert version.content_json["title"] == WORK_TITLE


# ---------------------------------------------------------------------------
# 5. keep_independent 与手写标题正向保留；跨账号隔离
# ---------------------------------------------------------------------------


def test_r18_keep_independent_preserves_hand_title_and_cross_account_404(env):
    _enable_settings()
    client, nid, snap, wid, outline = _setup_natural(env, "r18keep")
    r = _generate(client, snap, outline, wid, "r18keep-gen")
    assert r.status_code == 201, r.text
    num = r.json()["versions_summary"][0]["version"]

    writing = env["session"].query(PersonalWriting).filter_by(id=wid).one()
    writing.preservation_decision = "keep_independent"
    env["session"].commit()

    _delete_permanent(env, nid, "r18keep-del")

    root = client.get(f"/api/personal/writings/{wid}")
    assert root.status_code == 200
    assert WORK_TITLE in root.text
    md = client.get(
        f"/api/personal/writings/{wid}/export?format=markdown&version={num}"
    )
    assert WORK_TITLE in md.text

    # 纯函数边界：非生成版本且来源未失效时，手写标题原样保留。
    kept, changed = governance.govern_version_title(
        "用户手写的作品标题",
        trusted_title=WORK_TITLE,
        generated=False,
        source_titles={NOTE_TITLE},
        source_invalid=False,
    )
    assert kept == "用户手写的作品标题" and changed is False
    # 来源失效且命中已知来源标题时，非生成版本才替换。
    replaced, changed = governance.govern_version_title(
        NOTE_TITLE,
        trusted_title=WORK_TITLE,
        generated=False,
        source_titles={NOTE_TITLE},
        source_invalid=True,
    )
    assert replaced == WORK_TITLE and changed is True

    # 跨账号不可读。
    other_client, _ = _client(env, env["user_b"])
    assert other_client.get(f"/api/personal/writings/{wid}").status_code == 404
    assert other_client.get(
        f"/api/personal/writings/{wid}/versions/{num}"
    ).status_code == 404
    account_b = asyncio.run(
        account_service.export_user_data(env["db"], env["user_b"])
    )
    assert WORK_TITLE not in json.dumps(
        account_b.get("personal_writings"), ensure_ascii=False
    )
