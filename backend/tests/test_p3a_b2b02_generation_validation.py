"""B2b-02 生成严格校验与服务端引用核对回归（隔离 SQLite，纯离线合成数据）。

覆盖：
- 严格 Schema：顶层/段落/review/citation 未知字段、缺失、类型、枚举；
- paragraph_id 全稿唯一（文本不同也拒）；
- user_stated 只能由服务端提纲派生，模型伪造拒绝；
- 事实/改写段必须有有效 citation；
- citation 服务端独立核对：note 归属/版本/区间/quote/hash/快照成员/段落身份，
  同文异篇按 note_id+版本+范围拒绝，绝不按文本匹配放行；
- 拒答/空稿/部分/任一变体校验失败 → 整批零版本（双版本原子）；
- 错误响应与批次 progress 只含安全错误名，不含 quote/正文/SQL 参数；
- 成功双 draft 版本详情持久化 citations/review/provenance。
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import pytest

from src.models.personal_writing import (
    PersonalWritingGenerationBatch,
    PersonalWritingVersion,
)
from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_generation_validation as gen_validation
from src.services import personal_memory_service as mem_svc
from src.services import personal_writing_service as service
from test_p3a_b2b01_generation_batches import (
    _enable_settings,
    _gen_payload,
    _setup_writing,
)
from test_p3a_writing import _client, _create_writing, _note, _snapshot, env  # noqa: F401

SNAPSHOT = "snap-unit"
NOTE_A = "note-a"
NOTE_B = "note-b"
BODY_A = "合成笔记A：周末在南京老门东散步，看到城墙下的梧桐叶。"
BODY_B = "合成笔记B：咖啡馆的手冲带有柑橘和蜂蜜香气。"


@pytest.fixture(autouse=True)
def _reset_generation_globals():
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)
    yield
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)


# ---------------------------------------------------------------------------
# 纯校验器夹具
# ---------------------------------------------------------------------------


def _material(
    *,
    note_id: str = NOTE_A,
    version: int = 1,
    text: str = BODY_A,
    pid: str = "p-a1",
    start: int = 0,
    end: Optional[int] = None,
    active: bool = True,
) -> Dict[str, Any]:
    end = len(text) if end is None else end
    return {
        "snapshot_id": SNAPSHOT,
        "note_id": note_id,
        "note_version": version,
        "note_active": active,
        "note_text": text,
        "paragraphs": [
            {
                "paragraph_id": pid,
                "char_start": start,
                "char_end": end,
                "quote_hash": mem_svc.quote_hash(text[start:end]),
            }
        ],
    }


def _valid_citation(material: Dict[str, Any], *, pid: Optional[str] = None) -> Dict[str, Any]:
    member = material["paragraphs"][0]
    quote = material["note_text"][member["char_start"] : member["char_end"]]
    return {
        "snapshot_id": SNAPSHOT,
        "note_id": material["note_id"],
        "note_version": material["note_version"],
        "char_start": member["char_start"],
        "char_end": member["char_end"],
        "quote": quote,
        "quote_hash": mem_svc.quote_hash(quote),
        "paragraph_id": pid or member["paragraph_id"],
    }


def _valid_output(*, user_stated: bool = False) -> Dict[str, Any]:
    citation = _valid_citation(_material())
    fact = {
        "paragraph_id": "p-o2",
        "role": "paragraph",
        "text": "老门东的午后",
        "provenance": "rewritten_pending_review",
        "citations": [citation],
        "review": {"status": "needs_verification", "reason": None},
    }
    if user_stated:
        fact = {
            "paragraph_id": "p-o9",
            "role": "paragraph",
            "text": "这是我本人的陈述",
            "provenance": "user_stated",
            "citations": [],
            "review": {"status": "ok", "reason": None},
        }
    return {
        "title": "合成周末随笔",
        "status": "ok",
        "warnings": [],
        "missing_points": [],
        "paragraphs": [
            {
                "paragraph_id": "p-o1",
                "role": "heading",
                "text": "一、城墙与梧桐",
                "provenance": "auto_heading",
                "citations": [],
                "review": {"status": "ok", "reason": None},
            },
            fact,
        ],
    }


def _schema_errors(output, basis=None, heading_basis=None):
    return gen_validation.validate_output_schema(
        output,
        user_stated_base_ids=basis if basis is not None else set(),
        heading_base_ids={"o1"} if heading_basis is None else heading_basis,
    )


def _citation_errors(output, materials):
    return gen_validation.verify_citations(
        output, snapshot_id=SNAPSHOT, materials=materials
    )


# ---------------------------------------------------------------------------
# 1. 严格 Schema
# ---------------------------------------------------------------------------


def test_schema_accepts_canonical_output():
    assert _schema_errors(_valid_output()) == []


def test_top_level_unknown_field_rejected():
    out = _valid_output()
    out["unexpected_top"] = "x"
    errors = _schema_errors(out)
    assert any(e == "unknown_top_level_field" for e in errors), errors
    # R12：错误列表不得回显未知键名。
    assert all("unexpected_top" not in e for e in errors)


def test_top_level_missing_required_rejected():
    out = _valid_output()
    del out["status"]
    errors = _schema_errors(out)
    assert "missing_top_level_field" in errors, errors
    # 缺失字段名不得拼进错误码（固定枚举 bad_status 允许包含 status 单词）。
    assert not any("missing_top_level:status" in e for e in errors)


def test_paragraph_unknown_field_rejected():
    out = _valid_output()
    out["paragraphs"][1]["bogus"] = 1
    errors = _schema_errors(out)
    assert any("paragraph[1]_unknown_field" in e for e in errors), errors
    assert all("bogus" not in e for e in errors)


def test_review_unknown_field_rejected():
    out = _valid_output()
    out["paragraphs"][1]["review"]["extra"] = True
    errors = _schema_errors(out)
    assert any("review_unknown_field" in e for e in errors), errors
    assert all("extra" not in e for e in errors)


def test_citation_unknown_field_rejected():
    out = _valid_output()
    out["paragraphs"][1]["citations"][0]["extra"] = 1
    errors = _schema_errors(out)
    assert any("citation[0]_unknown_field" in e for e in errors), errors
    assert all("extra" not in e for e in errors)


def test_bad_enums_and_types_rejected():
    out = _valid_output()
    out["status"] = "done"
    out["paragraphs"][1]["provenance"] = "made_up"
    out["paragraphs"][1]["review"]["status"] = "maybe"
    out["paragraphs"][1]["citations"][0]["note_version"] = "1"
    errors = _schema_errors(out)
    assert any("bad_status" in e for e in errors)
    assert any("bad_provenance" in e for e in errors)
    assert any("bad_review_status" in e for e in errors)
    assert any("bad_note_version" in e for e in errors)


def test_duplicate_paragraph_id_rejected_even_different_text():
    out = _valid_output()
    out["paragraphs"][1]["paragraph_id"] = out["paragraphs"][0]["paragraph_id"]
    out["paragraphs"][1]["text"] = "完全不同的文本"
    errors = _schema_errors(out)
    assert any("duplicate_paragraph_id" in e for e in errors), errors


def test_bad_paragraph_id_format_rejected():
    out = _valid_output()
    out["paragraphs"][1]["paragraph_id"] = "not-a-pid"
    errors = _schema_errors(out)
    assert any("bad_paragraph_id" in e for e in errors), errors


def test_forged_user_stated_without_server_basis_rejected():
    out = _valid_output(user_stated=True)
    errors = _schema_errors(out, basis=set())
    assert any("user_stated_without_server_basis" in e for e in errors), errors


def test_user_stated_with_server_basis_accepted_without_citation():
    out = _valid_output(user_stated=True)
    errors = _schema_errors(out, basis={"o9"})
    assert errors == [], errors


def test_user_stated_with_citation_rejected():
    out = _valid_output(user_stated=True)
    out["paragraphs"][1]["citations"] = [_valid_citation(_material())]
    errors = _schema_errors(out, basis={"o9"})
    assert any("user_stated_must_not_cite" in e for e in errors), errors


def test_fact_paragraph_without_citation_rejected():
    for provenance in ("auto_excerpt", "rewritten_pending_review"):
        out = _valid_output()
        para = out["paragraphs"][1]
        para["provenance"] = provenance
        para["citations"] = []
        errors = _schema_errors(out)
        assert any("fact_paragraph_without_citation" in e for e in errors), (provenance, errors)


def test_heading_allows_empty_citations():
    out = _valid_output()
    out["paragraphs"][0]["citations"] = []
    assert _schema_errors(out) == []


# ---------------------------------------------------------------------------
# 2. 服务端 citation 独立核对
# ---------------------------------------------------------------------------


def test_citation_valid_passes():
    materials = [_material()]
    assert _citation_errors(_valid_output(), materials) == []


@pytest.mark.parametrize(
    "mutate,expected",
    [
        (lambda c: c.update(note_id="note-ghost"), "note_not_in_snapshot"),
        (lambda c: c.update(note_version=99), "note_not_in_snapshot"),
        (lambda c: c.update(char_end=99999), "range_out_of_bounds"),
        (lambda c: c.update(quote="被篡改的引用文本"), "quote_range_mismatch"),
        (lambda c: c.update(quote_hash="0" * 64), "quote_hash_mismatch"),
        (lambda c: c.update(snapshot_id="snap-other"), "snapshot_identity_mismatch"),
        (lambda c: c.update(paragraph_id="p-other-member"), "paragraph_identity_mismatch"),
    ],
)
def test_citation_mismatches_rejected(mutate, expected):
    materials = [_material()]
    out = _valid_output()
    cite = out["paragraphs"][1]["citations"][0]
    mutate(cite)
    errors = _citation_errors(out, materials)
    assert any(expected in e for e in errors), (expected, errors)


def test_citation_range_not_contained_in_snapshot_member():
    # 区间落在成员段落之外（即使 quote/hash 自洽）也拒绝。
    material = _material(text=BODY_A)
    out = _valid_output()
    cite = out["paragraphs"][1]["citations"][0]
    cite["char_start"] = 0
    cite["char_end"] = 4
    cite["quote"] = BODY_A[0:4]
    cite["quote_hash"] = mem_svc.quote_hash(cite["quote"])
    # 成员范围是整段 [0,len)，实际包含；改为构造一个仅覆盖子区间的成员材料。
    material["paragraphs"][0]["char_start"] = 10
    material["paragraphs"][0]["char_end"] = 20
    errors = _citation_errors(out, [material])
    assert any("snapshot_membership_denied" in e for e in errors), errors


def test_same_text_different_note_rejected_by_identity():
    # 同文异篇：note-b 正文与 note-a 完全相同，但不在快照成员中；
    # 模型复用 quote/hash/范围也必须按 note_id+版本身份拒绝，不得文本匹配放行。
    note_a = _material(note_id=NOTE_A, text=BODY_A, pid="p-a1")
    note_b = _material(note_id=NOTE_B, text=BODY_A, pid="p-b1")
    out = _valid_output()
    cite = out["paragraphs"][1]["citations"][0]
    cite.update(
        note_id=NOTE_B,
        note_version=note_b["note_version"],
        paragraph_id="p-b1",
    )
    errors = _citation_errors(out, [note_a])  # 快照只含 note-a
    assert any("note_not_in_snapshot" in e for e in errors), errors


def test_deleted_note_rejected():
    material = _material(active=False)
    errors = _citation_errors(_valid_output(), [material])
    assert any("note_unavailable" in e for e in errors), errors


# ---------------------------------------------------------------------------
# 3. 服务层集成（SQLite + 脚本化 provider）
# ---------------------------------------------------------------------------


class _ScriptedProvider(gen_provider.GenerationModelProvider):
    """默认委托严格模拟器；可对返回结果做变异或直接给定变体输出。"""

    def __init__(self, *, mutate=None, outputs: Optional[Dict[str, Any]] = None):
        self._sim = gen_provider.SimulatedGenerationModel()
        self._mutate = mutate
        self._outputs = outputs
        self.requests: List[Dict[str, Any]] = []

    async def generate(self, *, request):
        self.requests.append(request)
        if self._outputs is not None:
            return gen_provider.ProviderResult(
                status="ok", variants=self._outputs, token_usage={"total_tokens": 7}
            )
        result = await self._sim.generate(request=request)
        if self._mutate is not None:
            self._mutate(request, result)
        return result


def _first_citation(result: gen_provider.ProviderResult, variant: str = "original_voice"):
    for para in result.variants[variant]["paragraphs"]:
        if para.get("citations"):
            return para["citations"][0]
    raise AssertionError("no citation in simulated output")


def _setup_with_secret(env, req_prefix: str = "sec"):
    """构造含唯一合成标记正文的作品，用于断言错误响应不回显原文。"""
    client, _ = _client(env, env["user_a"])
    # 注意：避免使用 secret/token 等键名赋值高熵字面量，以免 gitleaks 误报。
    marker = "合成引用标记-9f3a2c71"
    nid = _note(
        env,
        env["user_a"],
        f"{req_prefix}-note",
        title="合成素材",
        body=f"第一段包含 {marker} 的合成正文，用于核对引用。\n\n第二段补充说明。",
    )
    snap = _snapshot(client, [nid], f"{req_prefix}-snap")
    created = _create_writing(client, snap["snapshot"]["id"], f"{req_prefix}-w")
    wid = created["writing"]["id"]
    outline = created["version"]
    from test_p3a_writing import _confirm

    conf = _confirm(client, wid, outline["version"], f"{req_prefix}-conf")
    assert conf.status_code == 201, conf.text
    return client, nid, marker, snap, wid, outline


def test_service_strict_mock_success_persists_citations_and_review(env):
    _enable_settings()
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="b2b02ok")
    r = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="b2b02ok-1"),
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["batch"]["status"] == "succeeded"
    assert len(body["versions_summary"]) == 2

    for summary in body["versions_summary"]:
        vr = client.get(f"/api/personal/writings/{wid}/versions/{summary['version']}")
        assert vr.status_code == 200, vr.text
        paragraphs = vr.json()["version"]["paragraphs"]
        fact_paras = [p for p in paragraphs if p["provenance"] in {
            "auto_excerpt", "rewritten_pending_review"
        }]
        assert fact_paras, paragraphs
        for para in fact_paras:
            assert para["citations"], para
            cite = para["citations"][0]
            assert cite["note_id"] and cite["quote_hash"]
            assert para["review"]["status"] in {"ok", "needs_verification"}


def test_service_unknown_citation_fails_batch_without_versions(env):
    _enable_settings()
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="unk")

    def _mutate(request, result):
        cite = _first_citation(result)
        cite["note_id"] = "note-ghost"

    gen_provider.set_test_provider(_ScriptedProvider(mutate=_mutate))
    r = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="unk-1", variants=["original_voice"]),
    )
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "citation_invalid"
    assert detail["batch"]["status"] == "failed"
    assert detail["versions_summary"] == []
    assert env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, kind="draft"
    ).count() == 0
    row = env["session"].query(PersonalWritingGenerationBatch).one()
    assert row.error_code == "citation_invalid"
    errors = row.progress["validation_errors"]
    assert any("note_not_in_snapshot" in e for e in errors), errors


def test_service_malformed_schema_fails_with_safe_errors(env):
    _enable_settings()
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="mal")
    gen_provider.set_test_provider(
        gen_provider.SimulatedGenerationModel(fault="malformed_schema")
    )
    r = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="mal-1", variants=["original_voice"]),
    )
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "output_schema_invalid"
    assert detail["versions_summary"] == []
    assert env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, kind="draft"
    ).count() == 0
    row = env["session"].query(PersonalWritingGenerationBatch).one()
    assert any("missing_top_level" in e or "paragraphs_not_list" in e
               for e in row.progress["validation_errors"])


def test_service_duplicate_pid_and_forged_user_stated_rejected(env):
    for fault, expected in [
        ("duplicate_pid", "output_schema_invalid"),
        ("forged_user_stated", "output_schema_invalid"),
    ]:
        _enable_settings()
        client, _, snap, _, wid, outline = _setup_writing(env, req_prefix=f"dup-{fault}")
        gen_provider.set_test_provider(
            gen_provider.SimulatedGenerationModel(fault=fault)
        )
        r = client.post(
            f"/api/personal/writings/{wid}/generate",
            json=_gen_payload(snap, outline, req_id=f"dup-{fault}-1",
                              variants=["original_voice"]),
        )
        assert r.status_code == 409, (fault, r.text)
        assert r.json()["detail"]["code"] == expected
        assert env["session"].query(PersonalWritingVersion).filter_by(
            writing_id=wid, kind="draft"
        ).count() == 0


def test_service_second_variant_failure_is_atomic_no_versions(env):
    _enable_settings()
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="atom")

    def _mutate(request, result):
        # 第一版保持合法；第二版注入不存在的 citation。
        cite = _first_citation(result, "literary_prose")
        cite["note_id"] = "note-ghost"

    gen_provider.set_test_provider(_ScriptedProvider(mutate=_mutate))
    r = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="atom-1"),
    )
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "citation_invalid"
    # 第一版即使已在内存构造，也不得落库。
    assert env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, kind="draft"
    ).count() == 0
    assert r.json()["detail"]["versions_summary"] == []


def test_service_refused_output_creates_no_draft(env):
    _enable_settings()
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="ref")
    refused_output = {
        "title": "t",
        "status": "refused",
        "warnings": [],
        "missing_points": [],
        "paragraphs": [],
    }
    gen_provider.set_test_provider(_ScriptedProvider(outputs={"original_voice": refused_output}))
    r = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="ref-1", variants=["original_voice"]),
    )
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "model_refused"
    assert detail["versions_summary"] == []
    assert env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, kind="draft"
    ).count() == 0


@pytest.mark.parametrize(
    "mutate_name",
    [
        "wrong_note_version",
        "out_of_range",
        "quote_mismatch",
        "hash_mismatch",
        "same_text_other_note",
        "member_identity",
    ],
)
def test_service_citation_mismatch_matrix_no_versions(env, mutate_name):
    _enable_settings()
    client, nid, snap, _, wid, outline = _setup_writing(env, req_prefix=f"cite-{mutate_name}")

    # 同文异篇：额外建一篇正文相同但不进快照的笔记。
    other_nid = None
    if mutate_name == "same_text_other_note":
        other_nid = _note(
            env,
            env["user_a"],
            f"cite-{mutate_name}-other",
            title="同文异篇",
            body="合成素材第一段，用于离线生成。\n\n合成素材第二段。",
        )

    def _mutate(request, result):
        cite = _first_citation(result)
        if mutate_name == "wrong_note_version":
            cite["note_version"] = 99
        elif mutate_name == "out_of_range":
            cite["char_end"] = 99999
        elif mutate_name == "quote_mismatch":
            tampered = "被篡改的引用文本"
            cite["quote"] = tampered
            # 同步段落正文以通过 schema 对齐检查，确保失败点落在服务端 quote 核对。
            for para in result.variants["original_voice"]["paragraphs"]:
                if para.get("citations") and para["citations"][0] is cite:
                    para["text"] = tampered
        elif mutate_name == "hash_mismatch":
            cite["quote_hash"] = "0" * 64
        elif mutate_name == "same_text_other_note":
            cite["note_id"] = other_nid
            cite["note_version"] = 1
        elif mutate_name == "member_identity":
            cite["paragraph_id"] = "p-not-a-member"

    gen_provider.set_test_provider(_ScriptedProvider(mutate=_mutate))
    r = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id=f"cite-{mutate_name}-1",
                          variants=["original_voice"]),
    )
    assert r.status_code == 409, (mutate_name, r.text)
    assert r.json()["detail"]["code"] == "citation_invalid"
    assert env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, kind="draft"
    ).count() == 0


def test_error_and_progress_never_contain_quote_or_body(env):
    _enable_settings()
    client, _, secret, snap, wid, outline = _setup_with_secret(env, req_prefix="safe")

    def _mutate(request, result):
        cite = _first_citation(result)
        cite["quote"] = f"泄露片段 {secret}"
        cite["quote_hash"] = "0" * 64

    gen_provider.set_test_provider(_ScriptedProvider(mutate=_mutate))
    r = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="safe-1", variants=["original_voice"]),
    )
    assert r.status_code == 409, r.text
    assert secret not in r.text
    row = env["session"].query(PersonalWritingGenerationBatch).one()
    progress_text = json.dumps(row.progress, ensure_ascii=False)
    assert secret not in progress_text
    assert "泄露片段" not in progress_text
    # validation_errors 只允许安全错误名（字母/下划线/数字/方括号/冒号/逗号/连字符）。
    for err in row.progress["validation_errors"]:
        assert all(ch.isalnum() or ch in "_[]:,-." for ch in err), err
    # 批次详情轮询同样不含正文。
    got = client.get(
        f"/api/personal/writings/{wid}/generation-batches/{row.id}"
    )
    assert got.status_code == 200
    assert secret not in got.text


def test_failed_batch_poll_versions_summary_empty(env):
    _enable_settings()
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="poll")

    def _mutate(request, result):
        _first_citation(result)["note_id"] = "note-ghost"

    gen_provider.set_test_provider(_ScriptedProvider(mutate=_mutate))
    r = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="poll-1", variants=["original_voice"]),
    )
    assert r.status_code == 409
    batch_id = r.json()["detail"]["batch"]["id"]
    got = client.get(f"/api/personal/writings/{wid}/generation-batches/{batch_id}")
    assert got.status_code == 200
    body = got.json()
    assert body["batch"]["status"] == "failed"
    assert body["versions_summary"] == []
