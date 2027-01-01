"""P1-B：定稿/不同批次草稿作底稿时，逐段采纳新改写段不得静默丢来源。

反例（review-3a62e938 final-parent.py / partial.py / swap.py）：
- 独立手写段建定稿 v4 → 生成 v5/v6 → 将 v6 中有引用、needs_review 的改写段
  原样追加到 v4（正确 source_version_id、expected_version），保存 201 但读回
  退化为 user/manual、引用 0；
- 前一批次草稿作底稿时同样丢来源链接；
- 用户修改采纳段正文后不得冒充普通手写，也不得误挂旧证据；
- 非草稿/跨快照/来源身份不匹配组合必须显式拒绝并保留原编辑内容。

全部使用内存 SQLite、合成账号/笔记/文本与模拟 provider；无真实模型/网络。
"""

from __future__ import annotations

import asyncio
import json

import pytest

from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_memory_service as mem_svc
from src.services import personal_writing_service as writing_svc
from src.services.personal_writing_service import PROV_REWRITTEN
from test_p3a_b2b01_generation_batches import (
    _enable_settings,
    _gen_payload,
    _setup_writing,
)
from test_p3a_b2b02_r12_r14 import _generate
from test_p3a_writing import (  # noqa: F401
    _client,
    _confirm,
    _create_writing,
    _note,
    _snapshot,
    env,
)


@pytest.fixture(autouse=True)
def _reset_globals():
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)
    yield
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)


class _RewriteProvider(gen_provider.SimulatedGenerationModel):
    """受控改写：每个批次/变体产出一条有引用但 needs_review 的唯一改写段。"""

    async def generate(self, *, request):
        result = await super().generate(request=request)
        batch_id = str(request.get("batch_id") or "")
        for variant, variant_output in result.variants.items():
            fact = next(
                p for p in variant_output["paragraphs"] if p["role"] == "paragraph"
            )
            fact["text"] = f"P1B 改写正文 {variant} batch={batch_id}"
            fact["provenance"] = PROV_REWRITTEN
            fact["review"] = {
                "status": "needs_verification",
                "reason": "needs_verification",
            }
        return result


def _current_version(client, wid: str) -> int:
    resp = client.get(f"/api/personal/writings/{wid}")
    assert resp.status_code == 200, resp.text
    return int(resp.json()["writing"]["current_version"])


def _version_view(client, wid: str, num: int) -> dict:
    resp = client.get(f"/api/personal/writings/{wid}/versions/{num}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _view_by_id(client, wid: str, version_id: str) -> dict:
    current = _current_version(client, wid)
    for num in range(1, current + 1):
        view = _version_view(client, wid, num)
        if view["version"]["id"] == version_id:
            return view
    raise AssertionError(f"version {version_id} not found")


def _core(p: dict) -> dict:
    return {k: p[k] for k in ("paragraph_id", "role", "text")}


def _save(client, wid: str, *, request_id: str, parent_id: str, expected: int,
          title: str, paragraphs: list[dict]):
    return client.post(
        f"/api/personal/writings/{wid}/versions",
        json={
            "client_request_id": request_id,
            "parent_version_id": parent_id,
            "expected_version": expected,
            "title": title,
            "paragraphs": paragraphs,
        },
    )


def _link_key(link: dict) -> tuple:
    return (
        link["source_note_id"],
        int(link["source_note_version"]),
        int(link["source_char_start"]),
        int(link["source_char_end"]),
        link["quote_hash"],
    )


def _links_for(view: dict, pid: str) -> list[dict]:
    return [l for l in view.get("source_links", []) if l.get("paragraph_id") == pid]


def _draft_by_variant(client, wid: str, gen_response_body: dict) -> dict:
    result = {}
    for item in gen_response_body["versions_summary"]:
        view = _version_view(client, wid, int(item["version"]))
        result[view["version"]["variant"]] = view
    return result


def _setup_final_base_with_new_drafts(env, prefix: str):
    """手写定稿底稿 v4 + 新批次 v5/v6（改写 provider）。"""
    _enable_settings()
    client, _nid, snap, _created, wid, outline = _setup_writing(env, req_prefix=prefix)
    gen1 = _generate(
        client, snap, outline, wid, f"{prefix}-gen1", provider=_RewriteProvider()
    )
    assert gen1.status_code == 201, gen1.text
    # 独立手写段建立定稿底稿（parent=提纲，expected=当前 v3）。
    base_save = _save(
        client,
        wid,
        request_id=f"{prefix}-manual-base",
        parent_id=outline["id"],
        expected=_current_version(client, wid),
        title="独立手写定稿底稿",
        paragraphs=[
            {
                "paragraph_id": "p1b-manual-intro",
                "role": "paragraph",
                "text": "P1B 独立手写引言，无来源证据。",
            }
        ],
    )
    assert base_save.status_code == 201, base_save.text
    base_final = base_save.json()["version"]
    assert base_final["kind"] == "final"
    gen2 = _generate(
        client, snap, outline, wid, f"{prefix}-gen2", provider=_RewriteProvider()
    )
    assert gen2.status_code == 201, gen2.text
    drafts = _draft_by_variant(client, wid, gen2.json())
    return client, snap, wid, outline, base_final, drafts


def test_p1b_final_base_adopts_rewritten_paragraph_with_evidence(env):
    client, snap, wid, _outline, base_final, drafts = _setup_final_base_with_new_drafts(
        env, "p1b-final"
    )
    source_view = drafts["literary_prose"]
    source_draft = source_view["version"]
    src_para = next(
        p
        for p in source_draft["paragraphs"]
        if p["role"] == "paragraph"
        and p.get("provenance") == PROV_REWRITTEN
        and p.get("citations")
    )
    pid = src_para["paragraph_id"]
    src_links = _links_for(source_view, pid)
    assert src_links
    expected_link_keys = sorted(_link_key(l) for l in src_links)

    parent_view = _view_by_id(client, wid, base_final["id"])
    old_paras = [
        _core(p) for p in parent_view["version"]["paragraphs"]
        if p["paragraph_id"] != pid
    ]
    adopted = _core(src_para)
    adopted["source_version_id"] = source_draft["id"]

    save = _save(
        client,
        wid,
        request_id="p1b-final-adopt",
        parent_id=base_final["id"],
        expected=_current_version(client, wid),
        title=base_final["title"],
        paragraphs=old_paras + [adopted],
    )
    assert save.status_code == 201, save.text
    saved_num = save.json()["version"]["version"]
    saved_view = _version_view(client, wid, saved_num)

    saved_para = next(p for p in saved_view["version"]["paragraphs"] if p["paragraph_id"] == pid)
    assert saved_para["text"] == src_para["text"]
    assert saved_para.get("provenance") == PROV_REWRITTEN
    assert saved_para.get("lineage_status") == "needs_review"
    review = saved_para.get("review") or {}
    assert review.get("status") in {"pending_review", "needs_verification"}
    assert review.get("reason") in {"fact_changed", "needs_verification"}

    saved_links = _links_for(saved_view, pid)
    assert sorted(_link_key(l) for l in saved_links) == expected_link_keys
    assert all(l.get("available") is not False for l in saved_links)
    # 手写引言逐段核对：仍是普通手写且无来源集合。
    intro = next(
        p for p in saved_view["version"]["paragraphs"]
        if p["paragraph_id"] == "p1b-manual-intro"
    )
    assert intro.get("provenance") == "user"
    assert intro.get("lineage_status") == "manual"
    assert _links_for(saved_view, "p1b-manual-intro") == []


def test_p1b_previous_batch_draft_base_adopts_new_draft_with_evidence(env):
    _enable_settings()
    client, _nid, snap, _created, wid, outline = _setup_writing(
        env, req_prefix="p1b-prev"
    )
    gen1 = _generate(
        client, snap, outline, wid, "p1b-prev-gen1", provider=_RewriteProvider()
    )
    assert gen1.status_code == 201, gen1.text
    batch1 = gen1.json()["batch"]["id"]
    drafts1 = _draft_by_variant(client, wid, gen1.json())
    parent_view = drafts1["original_voice"]
    parent_draft = parent_view["version"]

    gen2 = _generate(
        client, snap, outline, wid, "p1b-prev-gen2", provider=_RewriteProvider()
    )
    assert gen2.status_code == 201, gen2.text
    batch2 = gen2.json()["batch"]["id"]
    assert batch1 != batch2
    drafts2 = _draft_by_variant(client, wid, gen2.json())
    source_view = drafts2["literary_prose"]
    source_draft = source_view["version"]
    src_para = next(
        p
        for p in source_draft["paragraphs"]
        if p["role"] == "paragraph"
        and p.get("provenance") == PROV_REWRITTEN
        and p.get("citations")
    )
    pid = src_para["paragraph_id"]
    expected_link_keys = sorted(_link_key(l) for l in _links_for(source_view, pid))
    assert expected_link_keys
    parent_links_before = {
        p["paragraph_id"]: sorted(_link_key(l) for l in _links_for(parent_view, p["paragraph_id"]))
        for p in parent_draft["paragraphs"]
        if p.get("role") != "heading"
    }

    paragraphs = [
        _core(p) for p in parent_draft["paragraphs"] if p["paragraph_id"] != pid
    ]
    adopted = _core(src_para)
    adopted["source_version_id"] = source_draft["id"]
    paragraphs.append(adopted)
    save = _save(
        client,
        wid,
        request_id="p1b-prev-adopt",
        parent_id=parent_draft["id"],
        expected=_current_version(client, wid),
        title=parent_draft["title"],
        paragraphs=paragraphs,
    )
    assert save.status_code == 201, save.text
    saved_num = save.json()["version"]["version"]
    saved_view = _version_view(client, wid, saved_num)

    saved_para = next(p for p in saved_view["version"]["paragraphs"] if p["paragraph_id"] == pid)
    assert saved_para.get("provenance") == PROV_REWRITTEN
    assert saved_para.get("lineage_status") == "needs_review"
    assert (saved_para.get("review") or {}).get("status") in {
        "pending_review", "needs_verification"
    }
    assert sorted(_link_key(l) for l in _links_for(saved_view, pid)) == expected_link_keys

    # 底稿其余原样段落保持原来源集合与原审核语义。
    for kept_pid, before_keys in parent_links_before.items():
        if kept_pid == pid:
            continue
        assert sorted(_link_key(l) for l in _links_for(saved_view, kept_pid)) == before_keys


def test_p1b_final_base_adopts_exact_auto_excerpt_as_confirmed(env):
    _enable_settings()
    client, _nid, snap, _created, wid, outline = _setup_writing(
        env, req_prefix="p1b-auto"
    )
    gen1 = _generate(client, snap, outline, wid, "p1b-auto-gen1")
    assert gen1.status_code == 201, gen1.text
    base_save = _save(
        client,
        wid,
        request_id="p1b-auto-base",
        parent_id=outline["id"],
        expected=_current_version(client, wid),
        title="P1B 手写底稿",
        paragraphs=[{
            "paragraph_id": "p1b-auto-intro",
            "role": "paragraph",
            "text": "P1B 手写底稿引言。",
        }],
    )
    assert base_save.status_code == 201, base_save.text
    base_final = base_save.json()["version"]
    gen2 = _generate(client, snap, outline, wid, "p1b-auto-gen2")
    assert gen2.status_code == 201, gen2.text
    drafts = _draft_by_variant(client, wid, gen2.json())
    source_view = drafts["literary_prose"]
    source_draft = source_view["version"]
    src_para = next(
        p for p in source_draft["paragraphs"]
        if p.get("provenance") == "auto_excerpt" and p.get("citations")
    )
    pid = src_para["paragraph_id"]
    expected_keys = sorted(_link_key(l) for l in _links_for(source_view, pid))
    assert expected_keys

    adopted = _core(src_para)
    adopted["source_version_id"] = source_draft["id"]
    save = _save(
        client,
        wid,
        request_id="p1b-auto-adopt",
        parent_id=base_final["id"],
        expected=_current_version(client, wid),
        title=base_final["title"],
        paragraphs=[_core({"paragraph_id": "p1b-auto-intro", "role": "paragraph", "text": "P1B 手写底稿引言。"}), adopted],
    )
    assert save.status_code == 201, save.text
    saved_view = _version_view(client, wid, save.json()["version"]["version"])
    saved_para = next(p for p in saved_view["version"]["paragraphs"] if p["paragraph_id"] == pid)
    assert saved_para.get("provenance") == "auto_excerpt"
    assert saved_para.get("lineage_status") == "confirmed"
    assert (saved_para.get("review") or {}).get("status") == "ok"
    assert sorted(_link_key(l) for l in _links_for(saved_view, pid)) == expected_keys


@pytest.mark.parametrize("edit_mode", ["append", "negation", "other_known_excerpt"])
def test_p1b_modified_adoption_drops_mismatched_evidence_but_marks_review(env, edit_mode):
    client, _snap, wid, _outline, base_final, drafts = _setup_final_base_with_new_drafts(
        env, f"p1b-edit-{edit_mode}"
    )
    source_view = drafts["literary_prose"]
    source_draft = source_view["version"]
    facts = [p for p in source_draft["paragraphs"] if p.get("citations")]
    src_para = next(p for p in facts if p.get("provenance") == PROV_REWRITTEN)
    pid = src_para["paragraph_id"]
    adopted = _core(src_para)
    adopted["source_version_id"] = source_draft["id"]
    if edit_mode == "append":
        adopted["text"] = adopted["text"] + "（用户补写内容）"
    elif edit_mode == "negation":
        adopted["text"] = "并不是：" + adopted["text"]
    else:
        other = next(
            p for p in source_draft["paragraphs"]
            if p["paragraph_id"] != pid and p.get("provenance") == "auto_excerpt"
        )
        adopted["text"] = other["text"]
        assert adopted["text"] != src_para["text"]

    save = _save(
        client,
        wid,
        request_id=f"p1b-edit-{edit_mode}",
        parent_id=base_final["id"],
        expected=_current_version(client, wid),
        title=base_final["title"],
        paragraphs=[
            _core({"paragraph_id": "p1b-manual-intro", "role": "paragraph", "text": "P1B 独立手写引言，无来源证据。"}),
            adopted,
        ],
    )
    assert save.status_code == 201, save.text
    saved_view = _version_view(client, wid, save.json()["version"]["version"])
    saved_para = next(p for p in saved_view["version"]["paragraphs"] if p["paragraph_id"] == pid)
    assert saved_para["text"] == adopted["text"]
    # 修改后的采纳段不得冒充普通手写，也不得挂旧匹配证据。
    assert saved_para.get("provenance") == PROV_REWRITTEN
    assert saved_para.get("lineage_status") == "needs_review"
    review = saved_para.get("review") or {}
    assert review.get("status") in {"pending_review", "needs_verification"}
    assert _links_for(saved_view, pid) == []


@pytest.mark.parametrize(
    "mode,expected_status,expected_code,expected_reason",
    [
        ("outline", 400, "invalid_source_lineage", "source_version_not_draft"),
        ("final", 400, "invalid_source_lineage", "source_version_not_draft"),
        ("missing_pid", 400, "invalid_source_lineage", "source_paragraph_missing"),
        ("role_mismatch", 400, "invalid_source_lineage", "source_role_mismatch"),
        ("missing_version", 404, "version_not_found", None),
    ],
)
def test_p1b_rejects_unsupported_lineage_combinations_preserving_prior_version(
    env, mode, expected_status, expected_code, expected_reason
):
    client, _snap, wid, outline, base_final, drafts = _setup_final_base_with_new_drafts(
        env, f"p1b-reject-{mode}"
    )
    source_view = drafts["literary_prose"]
    source_draft = source_view["version"]
    src_para = next(
        p for p in source_draft["paragraphs"]
        if p.get("provenance") == PROV_REWRITTEN and p.get("citations")
    )
    prior_current = _current_version(client, wid)
    prior_view = _version_view(client, wid, prior_current)
    intro = _core({"paragraph_id": "p1b-request-intro", "role": "paragraph", "text": "P1B 独立手写引言，无来源证据。"})

    if mode == "outline":
        candidate = next(
            p for p in outline["paragraphs"] if p.get("role") == "paragraph"
        )
        part = _core(candidate)
        part["source_version_id"] = outline["id"]
    elif mode == "final":
        candidate = next(
            p for p in base_final["paragraphs"] if p.get("role") == "paragraph"
        )
        part = _core(candidate)
        part["source_version_id"] = base_final["id"]
    elif mode == "missing_pid":
        part = _core(src_para)
        part["paragraph_id"] = "p1b-ghost-pid"
        part["source_version_id"] = source_draft["id"]
    elif mode == "role_mismatch":
        part = _core(src_para)
        part["role"] = "heading"
        part["source_version_id"] = source_draft["id"]
    else:
        part = _core(src_para)
        part["source_version_id"] = "p1b-does-not-exist-version"
    payload = {
        "client_request_id": f"p1b-reject-{mode}",
        "parent_version_id": base_final["id"],
        "expected_version": prior_current,
        "title": base_final["title"],
        "paragraphs": [intro, part],
    }
    resp = client.post(f"/api/personal/writings/{wid}/versions", json=payload)
    assert resp.status_code == expected_status, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == expected_code, detail
    if expected_reason is not None:
        assert detail.get("reason") == expected_reason, detail

    # 明确拒绝且未写入任何新版本；上一版本、当前版本号与编辑内容均保持原样。
    assert _current_version(client, wid) == prior_current
    after_view = _version_view(client, wid, prior_current)
    assert after_view["version"]["id"] == prior_view["version"]["id"]
    assert after_view["version"]["paragraphs"] == prior_view["version"]["paragraphs"]
    assert after_view["source_links"] == prior_view["source_links"]
    # 编辑内容仍在请求对象中（客户端可保留并修正后重试）。
    assert payload["paragraphs"][1]["text"] == part["text"]


def test_p1b_withdrawn_old_reference_redacts_evidence_and_keeps_review(env):
    client, snap, wid, _outline, base_final, drafts = _setup_final_base_with_new_drafts(
        env, "p1b-withdraw"
    )
    source_view = drafts["literary_prose"]
    source_draft = source_view["version"]
    src_para = next(
        p for p in source_draft["paragraphs"]
        if p.get("provenance") == PROV_REWRITTEN and p.get("citations")
    )
    pid = src_para["paragraph_id"]
    before_links = _links_for(source_view, pid)
    quotes = [l.get("quote") for l in before_links if l.get("quote")]
    assert quotes

    adopted = _core(src_para)
    adopted["source_version_id"] = source_draft["id"]
    save = _save(
        client,
        wid,
        request_id="p1b-withdraw-adopt",
        parent_id=base_final["id"],
        expected=_current_version(client, wid),
        title=base_final["title"],
        paragraphs=[
            _core({"paragraph_id": "p1b-manual-intro", "role": "paragraph", "text": "P1B 独立手写引言，无来源证据。"}),
            adopted,
        ],
    )
    assert save.status_code == 201, save.text
    saved_num = save.json()["version"]["version"]
    before = _version_view(client, wid, saved_num)
    assert _links_for(before, pid)

    asyncio.run(
        mem_svc.withdraw_snapshot_authorization(
            env["db"], user_id=env["user_a"], snapshot_id=snap["snapshot"]["id"]
        )
    )
    env["session"].expire_all()

    after_view = _version_view(client, wid, saved_num)
    after_links = _links_for(after_view, pid)
    assert all(l.get("available") is False for l in after_links)
    for link in after_links:
        assert not link.get("quote")
    after_para = next(p for p in after_view["version"]["paragraphs"] if p["paragraph_id"] == pid)
    assert after_para.get("provenance") != "user"
    assert after_para.get("lineage_status") != "manual"
    assert after_para.get("lineage_status") == "needs_review"
    # 撤回后的 JSON 导出不得再出现旧引文原文。
    export = client.get(
        f"/api/personal/writings/{wid}/export?format=json&version={saved_num}"
    )
    assert export.status_code == 200, export.text
    for quote in quotes:
        assert quote not in export.text
    assert json.loads(export.text) is not None


def test_p1b_hint_lineage_scope_allows_final_and_cross_batch_parent_only():
    from types import SimpleNamespace

    writing = SimpleNamespace(id="w1", source_snapshot_id="snap-1")
    draft_same = SimpleNamespace(
        id="d1", kind="draft", generation_batch_id="b1", source_snapshot_id="snap-1"
    )
    draft_other_batch = SimpleNamespace(
        id="d2", kind="draft", generation_batch_id="b2", source_snapshot_id="snap-1"
    )
    final_parent = SimpleNamespace(
        id="f1", kind="final", generation_batch_id=None, source_snapshot_id="snap-1"
    )
    outline_parent = SimpleNamespace(id="o1", kind="outline", generation_batch_id=None)
    final_source = SimpleNamespace(
        id="f2", kind="final", generation_batch_id=None, source_snapshot_id="snap-1"
    )
    draft_other_snapshot = SimpleNamespace(
        id="d3", kind="draft", generation_batch_id="b3", source_snapshot_id="snap-other"
    )
    draft_no_batch = SimpleNamespace(
        id="d4", kind="draft", generation_batch_id=None, source_snapshot_id="snap-1"
    )

    assert writing_svc._hint_version_in_adoptable_lineage(draft_same, final_parent, writing)
    assert writing_svc._hint_version_in_adoptable_lineage(draft_same, draft_other_batch, writing)
    assert writing_svc._hint_version_in_adoptable_lineage(draft_other_batch, draft_same, writing)
    assert writing_svc._hint_version_in_adoptable_lineage(draft_same, outline_parent, writing)
    assert writing_svc._hint_version_in_adoptable_lineage(draft_same, None, writing)
    assert not writing_svc._hint_version_in_adoptable_lineage(final_source, final_parent, writing)
    assert not writing_svc._hint_version_in_adoptable_lineage(draft_other_snapshot, final_parent, writing)
    assert not writing_svc._hint_version_in_adoptable_lineage(draft_no_batch, final_parent, writing)
