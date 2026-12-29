"""A2 v2 字段与跨阶段范围核验测试（冻结集原判据不变，含复核 5 个原反例回放）。"""

import hashlib
import json
from pathlib import Path

from src.services.field_list_verifier import verify_field_list_answer
from src.services.scope_boundary_verifier import verify_scope_boundary

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "field_list_and_scope_regression_v2.json"
MANIFEST = Path(__file__).resolve().parent / "fixtures" / "field_list_and_scope_regression_v2.manifest.json"


def _doc():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_frozen_v2_hash_matches_manifest():
    raw = FIXTURE.read_bytes().decode("utf-8").replace("\r\n", "\n").encode("utf-8")
    m = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert hashlib.sha256(raw).hexdigest() == m["sha256_lf"]


def test_all_45_frozen_v2_field_cases_pass_exact_criteria():
    for c in _doc()["field_cases"]:
        src = {int(k): v for k, v in c["sources"].items()}
        r = verify_field_list_answer(
            c["answer"], required_fields=c["required_fields"], adjacent_fields=c["adjacent_fields"],
            source_texts_by_index=src, target_clause_substring=c["target_clause_substring"],
            profile="v2", count_requested=c["count_requested"],
        )
        assert r["passed"] is c["expected_pass"], (c["case_id"], r)
        for issue in c["expected_issues"]:
            assert issue in r["issues"], (c["case_id"], issue, r["issues"])
        for k, v in c["expected_checks"].items():
            assert r["checks"][k] is v, (c["case_id"], k, r["checks"])


def test_all_8_frozen_scope_cases_pass_exact_criteria():
    for c in _doc()["scope_cases"]:
        s2c = {int(k): int(v) for k, v in c["source_index_to_chunk"].items()}
        ct = {int(k): v for k, v in c["chunk_texts_by_index"].items()}
        r = verify_scope_boundary(
            c["answer"], question=c["question"], target_chunk_indices=c["target_chunk_indices"],
            source_index_to_chunk=s2c, chunk_texts_by_index=ct,
        )
        assert r["passed"] is c["expected_pass"], (c["case_id"], r)
        for issue in c["expected_issues"]:
            assert issue in r["issues"], (c["case_id"], issue, r["issues"])


def test_review_replay_5_exact_strings_now_fail():
    src = {1: "甲、乙、丙", 2: "无关"}
    samples = [
        "字段：甲、乙、丙、无关项。共4项 [1]",
        "1. 甲 [1]\n2. 乙 [1]\n3. 非丙 [1]",
        "1. 甲 [1]\n2. 乙 [2]\n3. 丙 [2]",
        "1. 甲 [1]\n2. 乙 [1]\n3. 丙 [1]\n共计九项",
        "1. 甲 [1]\n2. 乙 [1]\n3. 丙 [1]\n此外：丁、戊。",
    ]
    for s in samples:
        r = verify_field_list_answer(
            s, required_fields=["甲", "乙", "丙"], source_texts_by_index=src,
            target_clause_substring="甲、乙、丙", profile="v2",
        )
        assert r["passed"] is False, s


def test_default_profile_v2_and_explicit_v1_omitted_count():
    # 默认 profile=v2：count_requested=False 时漏报总数允许通过，count_requested=True 时漏报失败；
    # 显式 profile="v1" 仍保留旧版宽松行为（不强制逐项引用/额外字段）。
    kw = dict(required_fields=["甲", "乙"], source_texts_by_index={1: "甲、乙"}, target_clause_substring="甲、乙")
    text = "1. 甲 [1]\n2. 乙 [1]"
    assert verify_field_list_answer(text, **kw)["passed"] is True
    assert verify_field_list_answer(text, profile="v1", count_requested=True, **kw)["passed"] is True
    assert verify_field_list_answer(text, profile="v2", count_requested=False, **kw)["passed"] is True
    assert verify_field_list_answer(text, profile="v2", count_requested=True, **kw)["passed"] is False
    diff_text = "1. 甲 [1]\n2. 乙 [1]\n3. 丙 [1]\n此外：丁、戊。"
    kw3 = dict(required_fields=["甲", "乙", "丙"], source_texts_by_index={1: "甲、乙、丙"}, target_clause_substring="甲、乙、丙")
    assert verify_field_list_answer(diff_text, profile="v1", **kw3)["passed"] is True
    assert verify_field_list_answer(diff_text, **kw3)["passed"] is False


def test_reviewer_replay_exact_call_signature_rejects_all_five_counterexamples():
    # review-bcb6e37-replay.py 原样调用签名：不传 profile、不传 expected_total、不传 count_requested
    cases = [
        "字段：甲、乙、丙、无关项。共4项 [1]",
        "1. 甲 [1]\n2. 乙 [1]\n3. 非丙 [1]",
        "1. 甲 [1]\n2. 乙 [2]\n3. 丙 [2]",
        "1. 甲 [1]\n2. 乙 [1]\n3. 丙 [1]\n共计九项",
        "1. 甲 [1]\n2. 乙 [1]\n3. 丙 [1]\n此外：丁、戊。",
    ]
    for txt in cases:
        z = verify_field_list_answer(
            txt,
            required_fields=["甲", "乙", "丙"],
            source_texts_by_index={1: "甲、乙、丙", 2: "无关"},
            target_clause_substring="甲、乙、丙",
        )
        assert z["passed"] is False, (txt, z)


def test_historical_completion_date_turned_into_future_deadline_detected():
    ct = {
        10: "P1-02 目标页面验收以用户试用为准。",
        62: "P1-00 进度行：2026-12-28：契约/原型/夹具已提交（14 passed）；仅设计、不建表。",
    }
    s2c = {1: 10, 4: 62}
    ans = "完成证据需满足：2026-12-28 前提交契约、原型与夹具 [1] [4]。"
    r = verify_scope_boundary(
        ans, question="P1-02 首个可用页面的验收要点是什么？", target_chunk_indices=[10],
        source_index_to_chunk=s2c, chunk_texts_by_index=ct,
    )
    assert not r["passed"]
    assert "date_role_distortion" in r["issues"]
    assert any(d["reason"] in ("cited_source_lacks_date_or_role_reversed", "date_from_uncited_source_block") for d in r["date_issues"])
    # 同句不误判真正一致的历史完成表述
    ok_ans = "历史记录中 2026-12-28 契约已提交（设计阶段） [4]。"  # 仍会因跨切片引用判范围，但不报日期反转
    r2 = verify_scope_boundary(
        ok_ans, question="P1-02 首个可用页面的验收要点是什么？", target_chunk_indices=[10],
        source_index_to_chunk=s2c, chunk_texts_by_index=ct,
    )
    assert not r2["date_issues"]


def test_dual_eval_summary_preserves_original_labels_and_recomputes_v3():
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from dual_evaluate_m3_04b import summarize_q
    rows = [
        {"question_id": "X", "arm_top_k": 3, "original_strict_label": "correct", "rescore_v3_label": "partial",
         "scope_v3": {"passed": False}, "field_v2_applicable": False, "field_v2": None},
        {"question_id": "X", "arm_top_k": 3, "original_strict_label": "incorrect", "rescore_v3_label": "incorrect",
         "scope_v3": {"passed": False}, "field_v2_applicable": True, "field_v2": {"passed": False}},
    ]
    s = summarize_q(rows, "X", 3)
    assert s["original_correct"] == 1  # 原判据列不被动
    assert s["rescore_correct"] == 0 and s["rescore_partial"] == 1 and s["rescore_incorrect"] == 1
    assert s["field_pass"] == 0 and s["scope_pass"] == 0
