"""R20：生成草稿独立来源链接谱系 + 保存/逐段采纳精确继承正式回归。

反例来源：review-f48e4ec/recheck/lineage.py（生成草稿只有嵌套 citations，
整版保存后 personal_source_links/source-map/JSON 来源附录全部丢失）。

全部使用内存 SQLite 与合成数据，无网络、无私人数据；PG 对应用例见
test_p3a_r20_source_lineage_postgres.py。
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from src.models.personal_memory import PersonalSourceLink
from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_memory_service as mem_svc
from src.services import personal_writing_service as writing_svc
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


def _link_key(link: dict) -> tuple:
    return (
        link["source_note_id"],
        int(link["source_note_version"]),
        int(link["source_char_start"]),
        int(link["source_char_end"]),
        link["quote_hash"],
    )


def _citation_key(cite: dict) -> tuple:
    return (
        cite["note_id"],
        int(cite["note_version"]),
        int(cite["char_start"]),
        int(cite["char_end"]),
        str(cite["quote_hash"]),
    )


def _version_view(client, wid, num):
    resp = client.get(f"/api/personal/writings/{wid}/versions/{num}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _version_detail(client, wid, num):
    return _version_view(client, wid, num)["version"]


def _version_links(client, wid, num):
    return _version_view(client, wid, num)["source_links"]


def _source_map(client, wid, num):
    resp = client.get(f"/api/personal/writings/{wid}/source-map?version={num}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _export(client, wid, num, fmt):
    resp = client.get(
        f"/api/personal/writings/{wid}/export?format={fmt}&version={num}"
    )
    assert resp.status_code == 200, resp.text
    return resp


def _draft_by_variant(client, wid, summary):
    drafts = {}
    for item in summary:
        view = _version_view(client, wid, item["version"])
        detail = view["version"]
        detail["_source_links"] = view["source_links"]
        drafts[detail["variant"]] = detail
    return drafts


def _save(client, wid, *, request_id, parent_id, expected_version, title, paragraphs):
    return client.post(
        f"/api/personal/writings/{wid}/versions",
        json={
            "client_request_id": request_id,
            "parent_version_id": parent_id,
            "expected_version": expected_version,
            "title": title,
            "paragraphs": paragraphs,
        },
    )


# ---------------------------------------------------------------------------
# 1. 生成草稿 v2 自身必须有独立 source_links / source-map / JSON 来源链接
# ---------------------------------------------------------------------------


def test_r20_generated_draft_persists_independent_links_sqlite(env):
    _enable_settings()
    client, nid, snap, created, wid, outline = _setup_writing(
        env, req_prefix="r20-draft"
    )

    resp = _generate(client, snap, outline, wid, "r20-draft-gen", variants=["original_voice"])
    assert resp.status_code == 201, resp.text
    summary = resp.json()["versions_summary"]
    assert len(summary) == 1
    draft_num = summary[0]["version"]
    draft = _version_detail(client, wid, draft_num)
    draft_links = _version_links(client, wid, draft_num)

    nested = [
        cite
        for para in draft["paragraphs"]
        for cite in (para.get("citations") or [])
    ]
    assert nested, "前置条件：模拟提供方应产出嵌套 citations"
    assert draft_links, "R20：生成草稿必须落独立 personal_source_links"

    nested_keys = sorted(_citation_key(c) for c in nested)
    link_keys = sorted(_link_key(l) for l in draft_links)
    assert link_keys == nested_keys, (link_keys, nested_keys)

    # 每个独立链接必须保持段落身份（target_ordinal 与所在段落一致）。
    for link in draft_links:
        assert link["paragraph_id"] == draft["paragraphs"][link["paragraph_index"]][
            "paragraph_id"
        ]
        assert link["snapshot_id"] == snap["snapshot"]["id"]
        assert link["available"] is True

    # source-map 同事务可读，且按段落聚合数量一致。
    smap = _source_map(client, wid, draft_num)
    map_links = [
        link
        for item in smap["items"]
        for link in item["source_links"]
    ]
    assert sorted(_link_key(l) for l in map_links) == link_keys

    # JSON 导出来源附录结构化保留（不能只靠正文/导出 200 判定）。
    payload = _export(client, wid, draft_num, "json").json()
    assert sorted(_link_key(l) for l in payload["source_links"]) == link_keys

    # Markdown 来源附录包含笔记定位与 hash 对应关系。
    md = _export(client, wid, draft_num, "markdown").text
    assert "## 来源附录" in md
    assert nid in md
    for key in link_keys:
        assert key[4] in md

    # DB 行确实存在（不只是读时拼装）。
    rows = (
        env["session"]
        .query(PersonalSourceLink)
        .filter_by(target_type="writing_version", target_id=draft["id"])
        .all()
    )
    assert len(rows) == len(nested)
    assert all(r.batch_id is not None for r in rows)


# ---------------------------------------------------------------------------
# 2. 整版原样采纳（前端只发 ID/角色/正文）后独立链接与附录不丢
# ---------------------------------------------------------------------------


def test_r20_whole_adopt_preserves_lineage_all_exits_sqlite(env):
    _enable_settings()
    client, nid, snap, created, wid, outline = _setup_writing(
        env, req_prefix="r20-adopt"
    )
    gen = _generate(client, snap, outline, wid, "r20-adopt-gen", variants=["original_voice"])
    assert gen.status_code == 201, gen.text
    draft_num = gen.json()["versions_summary"][0]["version"]
    draft = _version_detail(client, wid, draft_num)
    expected_keys = sorted(
        _link_key(l) for l in _version_links(client, wid, draft_num)
    )
    assert expected_keys

    current = client.get(f"/api/personal/writings/{wid}").json()["writing"][
        "current_version"
    ]
    # 前端契约：只回传 paragraph_id/role/text，不回传任何来源字段。
    paragraphs = [
        {k: p[k] for k in ("paragraph_id", "role", "text")}
        for p in draft["paragraphs"]
    ]
    save = _save(
        client,
        wid,
        request_id="r20-adopt-save",
        parent_id=draft["id"],
        expected_version=current,
        title=draft["title"],
        paragraphs=paragraphs,
    )
    assert save.status_code == 201, save.text
    final_num = save.json()["version"]["version"]

    final = _version_detail(client, wid, final_num)
    final_links = _version_links(client, wid, final_num)
    assert sorted(_link_key(l) for l in final_links) == expected_keys
    smap = _source_map(client, wid, final_num)
    map_keys = sorted(
        _link_key(l)
        for item in smap["items"]
        for l in item["source_links"]
    )
    assert map_keys == expected_keys
    json_payload = _export(client, wid, final_num, "json").json()
    assert sorted(_link_key(l) for l in json_payload["source_links"]) == expected_keys
    md = _export(client, wid, final_num, "markdown").text
    assert nid in md and "## 来源附录" in md

    # 历史草稿版本的链接仍在（历史版本详情/列表不被新保存覆盖）。
    old_draft = _version_detail(client, wid, draft_num)
    assert sorted(
        _link_key(l) for l in _version_links(client, wid, draft_num)
    ) == expected_keys
    listing = client.get(f"/api/personal/writings/{wid}").json()
    nums = {v["version"] for v in listing["versions_summary"]}
    assert {draft_num, final_num}.issubset(nums)


# ---------------------------------------------------------------------------
# 3. 同文异篇：同一事实段可对应两条独立链接（note_id/版本/区间/hash 各自正确）
# ---------------------------------------------------------------------------


def test_r20_same_text_two_notes_two_links_sqlite(env):
    _enable_settings()
    client, _ = _client(env, env["user_a"])
    body = "R20 同文异篇专属正文，用于验证两条独立来源链接身份绑定。"
    n1 = _note(env, env["user_a"], "r20-same-n1", title="R20同文甲", body=body)
    n2 = _note(env, env["user_a"], "r20-same-n2", title="R20同文乙", body=body)
    snap = _snapshot(client, [n1, n2], "r20-same-snap")
    created = _create_writing(client, snap["snapshot"]["id"], "r20-same-w")
    wid = created["writing"]["id"]
    outline = created["version"]
    assert _confirm(client, wid, outline["version"], "r20-same-conf").status_code == 201

    gen = _generate(client, snap, outline, wid, "r20-same-gen")
    assert gen.status_code == 201, gen.text
    draft_num = gen.json()["versions_summary"][0]["version"]
    draft = _version_detail(client, wid, draft_num)
    draft_links = _version_links(client, wid, draft_num)

    nested_by_pid: dict[str, set] = {}
    for para in draft["paragraphs"]:
        for cite in para.get("citations") or []:
            nested_by_pid.setdefault(para["paragraph_id"], set()).add(
                _citation_key(cite)
            )
    links_by_pid: dict[str, set] = {}
    for link in draft_links:
        links_by_pid.setdefault(link["paragraph_id"], set()).add(_link_key(link))

    assert nested_by_pid, "前置条件：应存在嵌套 citations"
    # 结构化独立链接必须与嵌套 citation 按段落逐一对应（单来源=1，同文异篇=2）。
    assert links_by_pid == nested_by_pid
    total_links = sum(len(keys) for keys in links_by_pid.values())
    total_cites = sum(len(keys) for keys in nested_by_pid.values())
    assert total_links == total_cites >= 2
    all_note_ids = {k[0] for keys in links_by_pid.values() for k in keys}
    assert {n1, n2}.issubset(all_note_ids)

    # 无论两篇同文笔记绑定在同一段还是相邻两段，每条链接的区间/hash 都必须
    # 与各自笔记版本一致，不允许互相串号。
    for keys in links_by_pid.values():
        for key in keys:
            assert key[1] >= 1
            assert key[3] > key[2]
            assert key[4]
    double = {pid: keys for pid, keys in links_by_pid.items() if len(keys) >= 2}
    if double:
        for keys in double.values():
            assert {k[0] for k in keys} == {n1, n2}
    else:
        bound_pids = {
            note_id: {pid for pid, keys in links_by_pid.items()
                      if any(k[0] == note_id for k in keys)}
            for note_id in (n1, n2)
        }
        assert bound_pids[n1] and bound_pids[n2]
        assert bound_pids[n1].isdisjoint(bound_pids[n2]), "同文异篇应按提纲段落分别绑定"

    # 整版采纳后双链接保留。
    current = client.get(f"/api/personal/writings/{wid}").json()["writing"][
        "current_version"
    ]
    paragraphs = [
        {k: p[k] for k in ("paragraph_id", "role", "text")}
        for p in draft["paragraphs"]
    ]
    save = _save(
        client,
        wid,
        request_id="r20-same-save",
        parent_id=draft["id"],
        expected_version=current,
        title=draft["title"],
        paragraphs=paragraphs,
    )
    assert save.status_code == 201, save.text
    final_num = save.json()["version"]["version"]
    final = _version_detail(client, wid, final_num)
    final_by_pid: dict[str, set] = {}
    for link in _version_links(client, wid, final_num):
        final_by_pid.setdefault(link["paragraph_id"], set()).add(_link_key(link))
    assert final_by_pid == links_by_pid


# ---------------------------------------------------------------------------
# 4. 逐段混合采纳：按 变体+pid+原 draft 版本精确继承；实质改写不伪造证据
# ---------------------------------------------------------------------------


def test_r20_mixed_adoption_exact_variant_and_rewrite_sqlite(env):
    _enable_settings()
    client, nid, snap, created, wid, outline = _setup_writing(
        env, req_prefix="r20-mix"
    )
    gen = _generate(client, snap, outline, wid, "r20-mix-gen")
    assert gen.status_code == 201, gen.text
    summaries = gen.json()["versions_summary"]
    assert len(summaries) == 2
    drafts = _draft_by_variant(client, wid, summaries)
    draft_a = drafts["original_voice"]
    draft_b = drafts["literary_prose"]
    assert draft_a["id"] != draft_b["id"]

    a_facts = [
        p for p in draft_a["paragraphs"]
        if p["role"] != "heading" and (p.get("citations") or [])
    ]
    b_facts = [
        p for p in draft_b["paragraphs"]
        if p["role"] != "heading" and (p.get("citations") or [])
    ]
    assert a_facts and b_facts
    a_pids = {p["paragraph_id"] for p in a_facts}
    # B 采纳段优先选与 A 事实段不同 pid 的段落；同 pid 时在最终稿中排除 A 同段。
    b_fact = next(
        (p for p in b_facts if p["paragraph_id"] not in a_pids), b_facts[0]
    )
    b_pid = b_fact["paragraph_id"]
    a_keep = next(
        (p for p in a_facts if p["paragraph_id"] != b_pid), None
    )
    a_keep_pid = a_keep["paragraph_id"] if a_keep else None
    # 改写段使用与 B 采纳段、A 保留段都不同 pid 的段落（优先 heading）。
    rewrite_src = next(
        (
            p for p in draft_a["paragraphs"]
            if p["paragraph_id"] not in {b_pid, a_keep_pid}
        ),
        None,
    )
    assert rewrite_src is not None
    rewrite_pid = rewrite_src["paragraph_id"]
    # 被排除的 A 变体原文（与 B 采纳段同 pid 时，A 文本不得进入最终稿）。
    excluded_a_text = next(
        p["text"] for p in draft_a["paragraphs"] if p["paragraph_id"] == b_pid
    )

    final_paragraphs = []
    for p in draft_a["paragraphs"]:
        if p["paragraph_id"] in {b_pid, rewrite_pid}:
            continue
        item = {k: p[k] for k in ("paragraph_id", "role", "text")}
        if a_keep_pid and p["paragraph_id"] == a_keep_pid:
            # 显式来源版本提示：服务端必须复核，且只能引用存储的草稿版本。
            item["source_version_id"] = draft_a["id"]
        final_paragraphs.append(item)

    # 来自 B 变体的段落，精确指向 B 草稿（parent 是 A，也不得串号）。
    final_paragraphs.append(
        {
            "paragraph_id": b_pid,
            "role": b_fact["role"],
            "text": b_fact["text"],
            "source_version_id": draft_b["id"],
        }
    )
    # 实质改写段：同 pid 但正文被改动，不得继承任何证据。
    final_paragraphs.append(
        {
            "paragraph_id": rewrite_pid,
            "role": rewrite_src["role"],
            "text": rewrite_src["text"] + "（R20 人工实质改写，内容已变化）",
        }
    )

    current = client.get(f"/api/personal/writings/{wid}").json()["writing"][
        "current_version"
    ]
    save = _save(
        client,
        wid,
        request_id="r20-mix-save",
        parent_id=draft_a["id"],
        expected_version=current,
        title=draft_a["title"],
        paragraphs=final_paragraphs,
    )
    assert save.status_code == 201, save.text
    final_num = save.json()["version"]["version"]
    final = _version_detail(client, wid, final_num)
    final_by_pid: dict[str, list] = {}
    for link in _version_links(client, wid, final_num):
        final_by_pid.setdefault(link["paragraph_id"], []).append(link)

    # 提交几段就落几段；被排除的 A 变体原文不得作为 A 段复制（同 pid 时由 B 段替代）。
    assert len(final["paragraphs"]) == len(final_paragraphs)
    submitted_pids = {p["paragraph_id"] for p in final_paragraphs}
    assert {p["paragraph_id"] for p in final["paragraphs"]} == submitted_pids
    final_texts = {p["text"] for p in final["paragraphs"]}
    if excluded_a_text != b_fact["text"]:
        assert excluded_a_text not in final_texts

    # A 保留段按 A 草稿精确继承。
    if a_keep_pid is not None:
        a_expected = sorted(
            _link_key(l)
            for l in draft_a["_source_links"]
            if l["paragraph_id"] == a_keep_pid
        )
        assert a_expected
        assert sorted(
            _link_key(l) for l in final_by_pid.get(a_keep_pid, [])
        ) == a_expected

    # B 段精确继承 B 变体，不被 parent=A 串号。
    b_expected = sorted(
        _link_key(l)
        for l in draft_b["_source_links"]
        if l["paragraph_id"] == b_pid
    )
    assert b_expected, "前置条件：B 变体事实段应有链接"
    assert sorted(_link_key(l) for l in final_by_pid.get(b_pid, [])) == b_expected

    # 改写段无独立证据，且被标记待核实。
    assert final_by_pid.get(rewrite_pid, []) == []
    rewrite_para = next(
        p for p in final["paragraphs"] if p["paragraph_id"] == rewrite_pid
    )
    assert rewrite_para.get("lineage_status") == "needs_review"
    review = rewrite_para.get("review") or {}
    # R18 读时治理会把 review 收敛为固定安全枚举；关键是待核实标记存在且无证据链接。
    assert review.get("status") == "pending_review"
    assert review.get("reason") in {"needs_verification", "fact_changed"}

    # 客户端伪造的来源原文/引用字段不被信任：额外塞 quote/note_id 不影响结果。
    forged_pid = a_keep_pid or b_pid
    forged_source = next(
        p for p in draft_a["paragraphs"] if p["paragraph_id"] == forged_pid
    )
    forged = [
        {
            "paragraph_id": forged_pid,
            "role": "paragraph",
            "text": forged_source["text"],
            "source_version_id": draft_a["id"],
            "source_note_id": "forged-note",
            "quote": "FORGED_QUOTE_MARKER_R20",
            "citations": [{"note_id": "forged-note", "quote": "FORGED_QUOTE_MARKER_R20"}],
        }
    ]
    # 新请求需新 expected/request id；仅验证白名单过滤不会 500 且伪造字段不落库。
    current2 = client.get(f"/api/personal/writings/{wid}").json()["writing"][
        "current_version"
    ]
    save2 = _save(
        client,
        wid,
        request_id="r20-mix-forged",
        parent_id=final["id"],
        expected_version=current2,
        title=final["title"],
        paragraphs=forged,
    )
    assert save2.status_code == 201, save2.text
    forged_num = save2.json()["version"]["version"]
    forged_detail = _version_detail(client, wid, forged_num)
    blob = json.dumps(forged_detail, ensure_ascii=False)
    assert "FORGED_QUOTE_MARKER_R20" not in blob
    assert "forged-note" not in blob


# ---------------------------------------------------------------------------
# 5. 撤回授权后独立链接不可用、导出无原文（结构化链接仍在但 available=false）
# ---------------------------------------------------------------------------


def test_r20_withdraw_marks_links_unavailable_and_exports_clean_sqlite(env):
    _enable_settings()
    client, nid, snap, created, wid, outline = _setup_writing(
        env, req_prefix="r20-wd"
    )
    gen = _generate(client, snap, outline, wid, "r20-wd-gen", variants=["original_voice"])
    assert gen.status_code == 201, gen.text
    draft_num = gen.json()["versions_summary"][0]["version"]
    before_links = _version_links(client, wid, draft_num)
    assert before_links

    asyncio.run(
        mem_svc.withdraw_snapshot_authorization(
            env["db"], user_id=env["user_a"], snapshot_id=snap["snapshot"]["id"]
        )
    )
    env["session"].expire_all()

    # 撤回后读路径先遮蔽；R12 对账可能进一步持久删除独立链接行（清理覆盖独立链接）。
    # 两种状态都合法：残留行必须 available=false 且无 quote；被清理则为空。
    after_links = _version_links(client, wid, draft_num)
    assert all(l["available"] is False for l in after_links)
    for link in after_links:
        assert not link.get("quote")

    # 持久层链接表本身不保存 quote 原文；是否删除行由 R12 清理对账决定。
    smap = _source_map(client, wid, draft_num)
    for item in smap["items"]:
        for link in item["source_links"]:
            assert link["available"] is False
            assert not link.get("quote")

    j = _export(client, wid, draft_num, "json")
    assert j.status_code == 200
    jpayload = j.json()
    assert all(l["available"] is False for l in jpayload["source_links"])
    # 任何解析原文都不得出现在 JSON 导出中（无论链接被遮蔽还是已清理）。
    for link in before_links:
        if link.get("quote"):
            assert link["quote"] not in j.text

    md = _export(client, wid, draft_num, "markdown")
    for link in before_links:
        if link.get("quote"):
            assert link["quote"] not in md.text
    assert "## 来源附录" in md.text


# ---------------------------------------------------------------------------
# 6. swap 反例：第一段 pid 下正文换成第二段原文，不得挂回第一段旧 hash
#    （无 hint 与带 hint 两次保存都必须安全：正确重定位到第二段或降级待核对）
# ---------------------------------------------------------------------------


def _current_version(client, wid):
    return client.get(f"/api/personal/writings/{wid}").json()["writing"][
        "current_version"
    ]


def _save_draft_shape(client, wid, *, request_id, parent_id, expected, title, paragraphs):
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


def test_r20_swap_paragraph_text_never_keeps_old_hash_sqlite(env):
    _enable_settings()
    client, nid, snap, created, wid, outline = _setup_writing(
        env, req_prefix="r20-swap"
    )
    gen = _generate(client, snap, outline, wid, "r20-swap-gen", variants=["original_voice"])
    assert gen.status_code == 201, gen.text
    draft_num = gen.json()["versions_summary"][0]["version"]
    draft = _version_detail(client, wid, draft_num)

    facts = [p for p in draft["paragraphs"] if p["role"] != "heading" and p.get("citations")]
    assert len(facts) >= 2
    f1, f2 = facts[0], facts[1]
    f1_pid, f2_pid = f1["paragraph_id"], f2["paragraph_id"]
    f1_keys = {_citation_key(c) for c in f1["citations"]}
    f2_keys = {_citation_key(c) for c in f2["citations"]}
    assert f1_keys and f2_keys and f1_keys.isdisjoint(f2_keys)

    def _build_paragraphs(*, with_hint: bool):
        paragraphs = []
        for p in draft["paragraphs"]:
            item = {k: p[k] for k in ("paragraph_id", "role", "text")}
            if p["paragraph_id"] == f1_pid:
                # 保留第一段 pid，但正文替换为第二段原文。
                item["text"] = f2["text"]
                if with_hint:
                    item["source_version_id"] = draft["id"]
            paragraphs.append(item)
        return paragraphs

    for mode, request_id in (("ui", "r20-swap-ui"), ("hint", "r20-swap-hint")):
        expected = _current_version(client, wid)
        save = _save_draft_shape(
            client, wid,
            request_id=request_id,
            parent_id=draft["id"],
            expected=expected,
            title=draft["title"],
            paragraphs=_build_paragraphs(with_hint=(mode == "hint")),
        )
        assert save.status_code == 201, save.text
        final_num = save.json()["version"]["version"]
        view = _version_view(client, wid, final_num)
        saved_para = next(
            p for p in view["version"]["paragraphs"] if p["paragraph_id"] == f1_pid
        )
        assert saved_para["text"] == f2["text"]
        swapped_links = [
            link for link in view["source_links"]
            if link["paragraph_id"] == f1_pid
        ]
        # 核心阻断：不得出现第一段旧 hash/区间。
        assert not any(_link_key(l) in f1_keys for l in swapped_links)
        if swapped_links:
            # 允许按当前正文正确重定位到第二段来源，且必须与第二段引用一致。
            assert {_link_key(l) for l in swapped_links} == f2_keys
            assert saved_para.get("lineage_status") == "confirmed"
        else:
            # 或保守降级为待核对，绝不误继承。
            assert saved_para.get("lineage_status") == "needs_review"


# ---------------------------------------------------------------------------
# 7. partial 反例：改写草稿段的页面形状保存不得退化为 user/manual；
#    带真实 source_version_id 的改写稿不得误标 confirmed
# ---------------------------------------------------------------------------


def test_r20_rewritten_draft_status_and_hint_sqlite(env):
    _enable_settings()
    client, nid, snap, created, wid, outline = _setup_writing(
        env, req_prefix="r20-partial"
    )

    class _RewriteProvider(gen_provider.SimulatedGenerationModel):
        async def generate(self, *, request):
            result = await super().generate(request=request)
            for variant_output in result.variants.values():
                fact = next(
                    p for p in variant_output["paragraphs"] if p["role"] == "paragraph"
                )
                fact["text"] = "R20 受控改写正文，措辞已变化。"
                fact["provenance"] = "rewritten_pending_review"
                fact["review"] = {
                    "status": "needs_verification",
                    "reason": "needs_verification",
                }
            return result

    gen = _generate(
        client, snap, outline, wid, "r20-partial-gen",
        variants=["original_voice"], provider=_RewriteProvider(),
    )
    assert gen.status_code == 201, gen.text
    draft_num = gen.json()["versions_summary"][0]["version"]
    draft = _version_detail(client, wid, draft_num)
    fact = next(p for p in draft["paragraphs"] if p["role"] == "paragraph")
    pid = fact["paragraph_id"]
    assert fact.get("citations")

    # 1) 页面真实形状：只发 id/role/text，parent=所选草稿。
    expected = _current_version(client, wid)
    ui_paragraphs = [
        {k: p[k] for k in ("paragraph_id", "role", "text")}
        for p in draft["paragraphs"]
    ]
    save = _save_draft_shape(
        client, wid, request_id="r20-partial-ui", parent_id=draft["id"],
        expected=expected, title=draft["title"], paragraphs=ui_paragraphs,
    )
    assert save.status_code == 201, save.text
    ui_num = save.json()["version"]["version"]
    ui_view = _version_view(client, wid, ui_num)
    ui_para = next(p for p in ui_view["version"]["paragraphs"] if p["paragraph_id"] == pid)
    # C：页面形状保存不得退化为 user/manual 且丢来源；原样保留改写段定位，
    # 但必须维持待核对，不得升级 confirmed。
    assert ui_para.get("lineage_status") == "needs_review"
    assert ui_para.get("provenance") != "user"
    ui_links = [l for l in ui_view["source_links"] if l["paragraph_id"] == pid]
    assert ui_links, "原样页面形状保存应保留来源定位"
    assert all(l.get("available") is not False for l in ui_links)

    # 2) 带真实草稿版本 hint 且正文与存储改写稿完全一致：可保留来源定位，
    #    但必须保留待核对语义，不得 confirmed。
    expected = _current_version(client, wid)
    hint_paragraphs = [
        {k: p[k] for k in ("paragraph_id", "role", "text")}
        for p in draft["paragraphs"]
    ]
    for item in hint_paragraphs:
        if item["paragraph_id"] == pid:
            item["source_version_id"] = draft["id"]
    save2 = _save_draft_shape(
        client, wid, request_id="r20-partial-hint", parent_id=draft["id"],
        expected=expected, title=draft["title"], paragraphs=hint_paragraphs,
    )
    assert save2.status_code == 201, save2.text
    hint_num = save2.json()["version"]["version"]
    hint_view = _version_view(client, wid, hint_num)
    hint_para = next(
        p for p in hint_view["version"]["paragraphs"] if p["paragraph_id"] == pid
    )
    hint_links = [l for l in hint_view["source_links"] if l["paragraph_id"] == pid]
    assert hint_links, "原样采纳改写稿可保留来源定位"
    assert hint_para.get("lineage_status") == "needs_review"
    assert hint_para.get("lineage_status") != "confirmed"
    assert (hint_para.get("review") or {}).get("status") in {
        "pending_review", "needs_verification"
    }

    # 3) hint 后再手动改措辞：不得复制旧证据，仍待核对。
    expected = _current_version(client, wid)
    edited_paragraphs = [
        {k: p[k] for k in ("paragraph_id", "role", "text")}
        for p in draft["paragraphs"]
    ]
    for item in edited_paragraphs:
        if item["paragraph_id"] == pid:
            item["text"] = item["text"] + "（再次人工改写）"
            item["source_version_id"] = draft["id"]
    save3 = _save_draft_shape(
        client, wid, request_id="r20-partial-edited", parent_id=draft["id"],
        expected=expected, title=draft["title"], paragraphs=edited_paragraphs,
    )
    assert save3.status_code == 201, save3.text
    edited_num = save3.json()["version"]["version"]
    edited_view = _version_view(client, wid, edited_num)
    edited_para = next(
        p for p in edited_view["version"]["paragraphs"] if p["paragraph_id"] == pid
    )
    assert edited_para.get("lineage_status") == "needs_review"
    assert [l for l in edited_view["source_links"] if l["paragraph_id"] == pid] == []


# ---------------------------------------------------------------------------
# 8. source_version_id 谱系校验：跨批次/非草稿/快照不一致/提纲父级
# ---------------------------------------------------------------------------


def test_r20_hint_lineage_scope_rules():
    writing = SimpleNamespace(id="w1", source_snapshot_id="snap-1")
    draft_same = SimpleNamespace(
        id="d1", kind="draft", generation_batch_id="b1",
        source_snapshot_id="snap-1",
    )
    draft_other_batch = SimpleNamespace(
        id="d2", kind="draft", generation_batch_id="b2",
        source_snapshot_id="snap-1",
    )
    outline_parent = SimpleNamespace(
        id="o1", kind="outline", generation_batch_id=None,
    )
    final_version = SimpleNamespace(
        id="f1", kind="final", generation_batch_id=None,
        source_snapshot_id="snap-1",
    )
    draft_other_snapshot = SimpleNamespace(
        id="d3", kind="draft", generation_batch_id="b1",
        source_snapshot_id="snap-other",
    )

    assert writing_svc._hint_version_in_adoptable_lineage(
        draft_same, draft_same, writing
    )
    assert writing_svc._hint_version_in_adoptable_lineage(
        draft_same, outline_parent, writing
    )
    # P1-B：来源是同一作品当前快照的生成草稿即可采纳（编辑底稿可为定稿或
    # 其他批次草稿，不再因底稿批次不匹配而静默丢来源）。
    assert writing_svc._hint_version_in_adoptable_lineage(
        draft_other_batch, draft_same, writing
    )
    assert not writing_svc._hint_version_in_adoptable_lineage(
        final_version, draft_same, writing
    )
    assert not writing_svc._hint_version_in_adoptable_lineage(
        draft_other_snapshot, outline_parent, writing
    )
    assert writing_svc._hint_version_in_adoptable_lineage(
        draft_same, None, writing
    )
