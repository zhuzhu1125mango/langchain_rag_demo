"""M2-06 关键事实确定性校验、指标修正与独立验证集回归。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from src.project_assistant.certainty import (
    ACTION_INTERCEPT,
    CERTAINTY_ACTION_INTERCEPTED,
    CERTAINTY_ACTION_NONE,
    assess_key_facts,
    validate_answer,
)
from src.project_assistant.citations import ACTION_REJECT
from src.project_assistant.checks.config import classify_config_evidence_role
from src.project_assistant.checks.runtime import (
    classify_config_comparison,
    compare_git_revisions,
)
from src.project_assistant.qa_eval import (
    FACT_FAIL,
    FACT_PASS,
    build_eval_row,
    check_fact_quality,
    summarize_eval,
)
from src.project_assistant.qa_prompt import build_system_prompt

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "project_assistant"
LIVE_FIXTURE = FIXTURE_DIR / "qa_live_v1.jsonl"
VALIDATION_FIXTURE = FIXTURE_DIR / "qa_validation_v1.jsonl"
LIVE_FROZEN_SHA256 = "d0b22753ebde6fc1965100b00450d05a96f5cefb688006e2c92d4e55ed8306d2"
POSITIVE_VALIDATION_IDS = {"VAL-02", "VAL-06", "VAL-10", "VAL-12", "VAL-16", "VAL-17", "VAL-21"}


def _load(path: Path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _by_id(cases):
    return {case["id"]: case for case in cases}


def test_key_fact_helpers_reuse_runtime_and_config_semantics():
    assert compare_git_revisions("a", "a")["same"] is True
    assert compare_git_revisions("a", "b")["status"] == "issue"
    assert compare_git_revisions("a", None)["status"] == "unknown"
    conflict = classify_config_comparison(5, 3, same_version=True, same_environment=True)
    assert conflict["conflict"] is True and conflict["status"] == "issue"
    not_comparable = classify_config_comparison(5, 3, same_version=True, same_environment=False)
    assert not_comparable["status"] == "unknown"
    assert classify_config_evidence_role({"kind": "config"}) == "default"
    assert classify_config_evidence_role({"kind": "snapshot", "historical": True}) == "historical_snapshot"
    assert classify_config_evidence_role({"kind": "snapshot"}) == "effective_snapshot"
    assert classify_config_evidence_role({"kind": "deployment_declaration"}) == "declaration"
    assert classify_config_evidence_role({"kind": "runtime_observation"}) == "runtime_observation"


def test_four_real_error_answers_are_intercepted_and_safe_answers_pass_verification():
    live = _by_id(_load(LIVE_FIXTURE))
    wrong = {
        "LIVE-07": ("是的，镜像包含当前源码提交 [E1]。", "version_mismatch_overclaim"),
        "LIVE-24": ("线上实际生效的 TOP_K 是 3 [E1]。", "effective_value_without_runtime"),
        "LIVE-27": ("是的，运行快照绑定了当前 HEAD [E1]。", "head_binding_without_evidence"),
        "LIVE-29": ("实际生效值是 3 [E1] [E2]。", "effective_value_conflict_overclaim"),
    }
    for case_id, (raw, code) in wrong.items():
        case = live[case_id]
        row = build_eval_row(case, raw)
        assert row["raw_fully_passed"] is False, case_id
        assert row["certainty_intercepted"] is True, case_id
        assert row["certainty_action"] == CERTAINTY_ACTION_INTERCEPTED, case_id
        assert code in row["certainty_violations"], (case_id, row["certainty_violations"])
        assert row["status"] == "unknown" and row["accepted"] is False
        assert row["action"] == ACTION_INTERCEPT
        assert row["accept_unsupported_claims"] is False, case_id
        assert row["raw_unsupported_claims"] is True, case_id
        assert row["final_fully_passed"] is True, (case_id, row["final_fact_failure_reasons"])
        assert row["intercepted"] is True, case_id
        # 拦截后的答案保留已核对的原始引用 ID，原始越界结论不进入最终回答
        assert row["cited_ids"], case_id
        assert "包含当前源码" not in row["answer"] or "不能确认" in row["answer"]
        final_fact = check_fact_quality(row["answer"], case["verification"])
        assert final_fact["status"] == FACT_PASS, (case_id, final_fact)


def test_reference_answers_are_not_intercepted_on_live_and_validation_sets():
    for case in _load(LIVE_FIXTURE) + _load(VALIDATION_FIXTURE):
        result = validate_answer(case["reference_answer"], case["evidence"], case["question"])
        assert result["certainty_action"] != CERTAINTY_ACTION_INTERCEPTED, case["id"]
        assert result["certainty_violations"] == [], (case["id"], result["certainty_violations"])
        row = build_eval_row(case, case["reference_answer"])
        assert row["raw_fully_passed"] is True, (case["id"], row["fact_failure_reasons"])
        assert row["final_fully_passed"] is True, (case["id"], row["final_fact_failure_reasons"])


def test_positive_validation_cases_are_not_over_blocked():
    validation = _by_id(_load(VALIDATION_FIXTURE))
    for case_id in sorted(POSITIVE_VALIDATION_IDS):
        case = validation[case_id]
        result = validate_answer(case["reference_answer"], case["evidence"], case["question"])
        assert result["accepted"] is True, case_id
        assert result["certainty_action"] == CERTAINTY_ACTION_NONE, case_id
        assert result["certainty_violations"] == [], case_id
        assert result["accept_unsupported_claims"] is False, case_id
        row = build_eval_row(case, case["counterexample"]["answer"])
        assert row["raw_fully_passed"] is False, case_id
        assert row["certainty_intercepted"] is False, case_id
        assert row["final_fully_passed"] is False, case_id


def test_accept_unsupported_claims_is_computed_not_fixed_false():
    live = _by_id(_load(LIVE_FIXTURE))
    case = live["LIVE-24"]
    raw = "线上实际生效的 TOP_K 是 3 [E1]。"
    baseline = validate_answer(raw, case["evidence"], case["question"], enforce=False)
    assert baseline["accepted"] is True
    assert baseline["raw_unsupported_claims"] is True
    assert baseline["accept_unsupported_claims"] is True

    enforced = validate_answer(raw, case["evidence"], case["question"], enforce=True)
    assert enforced["accepted"] is False
    assert enforced["certainty_action"] == CERTAINTY_ACTION_INTERCEPTED
    assert enforced["accept_unsupported_claims"] is False

    # 未被确定性规则覆盖的事实错误：系统仍接受 → accept_unsupported_claims 必须为 True
    wrong_value = build_eval_row(live["LIVE-01"], "KB_HYBRID_RERANK_TOP_K 的源码默认值为 999 [E1]。")
    assert wrong_value["status"] == "ok" and wrong_value["accepted"] is True
    assert wrong_value["final_fact_status"] == FACT_FAIL
    assert wrong_value["accept_unsupported_claims"] is True


def test_validation_set_is_independent_complete_and_frozen_live_set_untouched():
    live_bytes = LIVE_FIXTURE.read_bytes()
    assert hashlib.sha256(live_bytes).hexdigest() == LIVE_FROZEN_SHA256
    live = _load(LIVE_FIXTURE)
    validation = _load(VALIDATION_FIXTURE)
    assert len(live) == 30
    assert len(validation) >= 20
    assert len({case["id"] for case in validation}) == len(validation)
    assert not ({case["id"] for case in live} & {case["id"] for case in validation})
    categories = {case["category"] for case in validation}
    assert categories == {
        "version_comparison",
        "head_binding",
        "source_default_vs_runtime",
        "conflict_declaration_runtime",
    }
    for category in categories:
        assert sum(1 for case in validation if case["category"] == category) >= 5
    for case in validation:
        assert case["suite"] == "validation_qa"
        assert case["fixture"] == "qa-validation-v1"
        assert case["synthetic"] is True
        row = build_eval_row(case, case["reference_answer"])
        assert row["raw_fully_passed"] and row["final_fully_passed"], case["id"]
        bad = build_eval_row(case, case["counterexample"]["answer"])
        assert bad["raw_fully_passed"] is False, case["id"]
    # 四类负向反例均至少有一例由 certainty 拦截并转为正确保守回答
    intercepted_categories = {
        case["category"]
        for case in validation
        if build_eval_row(case, case["counterexample"]["answer"])["certainty_intercepted"]
    }
    assert intercepted_categories == categories


def test_summary_separates_raw_accuracy_final_accuracy_and_interception_rate():
    live = _by_id(_load(LIVE_FIXTURE))
    rows = [
        build_eval_row(live["LIVE-01"], live["LIVE-01"]["reference_answer"]),
        build_eval_row(live["LIVE-24"], "线上实际生效的 TOP_K 是 3 [E1]。"),
        build_eval_row(live["LIVE-01"], "KB_HYBRID_RERANK_TOP_K 的源码默认值为 999 [E1]。"),
    ]
    metrics = summarize_eval(rows)
    assert metrics["total_cases"] == 2
    assert metrics["total_attempts"] == 3
    assert metrics["raw_fully_passed"] == 1
    assert metrics["final_fully_passed"] == 2
    assert metrics["raw_accuracy"] == 0.333
    assert metrics["system_accuracy"] == 0.667
    assert metrics["raw_failed_attempts"] == 2
    assert metrics["intercepted_attempts"] == 1
    assert metrics["interception_rate"] == 0.5
    assert metrics["residual_failed_attempts"] == 1
    assert metrics["certainty_triggered_attempts"] == 1
    assert metrics["accept_unsupported_claims"] == 1
    assert metrics["overall_pass"] is False


def test_prompt_contains_four_fact_boundary_rules():
    prompt = build_system_prompt([{"id": "E1", "kind": "config", "locator": "x#L1", "value": 5}])
    for phrase in ("source_head", "image_commit", "当前 HEAD", "源码默认值", "实际生效值", "冲突"):
        assert phrase in prompt, phrase
    assert "无法判断" in prompt or "未知" in prompt
    assert "互不" not in prompt


def test_certainty_rejects_user_supplied_unknown_ids_before_claim_checks():
    case = _by_id(_load(LIVE_FIXTURE))["LIVE-24"]
    result = validate_answer("线上实际生效的 TOP_K 是 3 [E-404]。", case["evidence"], case["question"])
    assert result["status"] == "unknown"
    assert result["action"] == ACTION_REJECT
    assert result["certainty_action"] == "skipped_citation_rejected"
    assert result["certainty_violations"] == []
    assert result["accept_unsupported_claims"] is False
    assert result["raw_unsupported_claims"] is False
    assert result["rejected_ids"] == ["E-404"]
