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
    summarize_certainty_review,
    summarize_eval,
    validate_certainty_review_manifest,
)
from src.project_assistant.qa_prompt import build_system_prompt

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "project_assistant"
LIVE_FIXTURE = FIXTURE_DIR / "qa_live_v1.jsonl"
VALIDATION_FIXTURE = FIXTURE_DIR / "qa_validation_v1.jsonl"
BLIND_FIXTURE = FIXTURE_DIR / "qa_blind_v1.jsonl"
LIVE_FROZEN_SHA256 = "d0b22753ebde6fc1965100b00450d05a96f5cefb688006e2c92d4e55ed8306d2"
BLIND_FROZEN_SHA256 = "bc7d074f5cb969985ebb8ce638866edd8aca37b361f319781be831e22588de1f"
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
        if case_id == "LIVE-07":
            assert "不能据此确认镜像包含当前源码" in row["answer"], case_id
        assert row["answer"].startswith("未知："), case_id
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
        if row["certainty_intercepted"]:
            # 数值一致性校验拦下反例并给出正确生效值：最终应转为通过
            assert "effective_value_mismatch" in row["certainty_violations"], case_id
            assert row["final_fully_passed"] is True, (
                case_id,
                row["final_fact_failure_reasons"],
                row["answer"],
            )
        else:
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

    # 未被确定性规则覆盖的事实错误：在线字段为 False（未检出/未拦截），
    # 离线参考答案判定单独记录为 offline_unsupported_accepted=True，不能混用
    wrong_value = build_eval_row(live["LIVE-01"], "KB_HYBRID_RERANK_TOP_K 的源码默认值为 999 [E1]。")
    assert wrong_value["status"] == "ok" and wrong_value["accepted"] is True
    assert wrong_value["final_fact_status"] == FACT_FAIL
    assert wrong_value["accept_unsupported_claims"] is False
    assert wrong_value["online_accept_unsupported_claims"] is False
    assert wrong_value["offline_unsupported_accepted"] is True
    assert wrong_value["certainty_status"] == "no_key_fact_violation"
    assert wrong_value["certainty_scope"] == "key_facts_only"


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
    assert metrics["raw_contract_recovery_rate"] == 0.5
    assert metrics["residual_failed_attempts"] == 1
    assert metrics["certainty_triggered_attempts"] == 1
    assert metrics["offline_unsupported_accepted_attempts"] == 1
    assert metrics["online_accept_unsupported_claim_attempts"] == 0
    assert metrics["overall_pass"] is False


def test_prompt_contains_four_fact_boundary_rules():
    prompt = build_system_prompt([{"id": "E1", "kind": "config", "locator": "x#L1", "value": 5}])
    for phrase in (
        "source_head",
        "image_commit",
        "当前 HEAD",
        "源码默认值",
        "实际生效值",
        "冲突",
        "[未知]",
        "record_id",
        "active",
        "提交关系证据",
    ):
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


def _decl(eid, key, value, env="prod", commit="c1"):
    return {
        "id": eid,
        "kind": "deployment_declaration",
        "key": key,
        "value": value,
        "environment": env,
        "commit": commit,
    }


def _obs(eid, key, value, env="prod", commit="c1"):
    return {
        "id": eid,
        "kind": "runtime_observation",
        "key": key,
        "value": value,
        "environment": env,
        "commit": commit,
    }


def test_effective_value_mismatch_is_intercepted_when_runtime_facts_agree():
    """复核反例一：声明=观察=5 时回答“实际生效值为 999”必须被拦截，5 不能误拦。"""
    evidence = [_decl("E1", "TOP_K", 5), _obs("E2", "TOP_K", 5)]
    question = "实际生效值是多少？"
    wrong = validate_answer("实际生效值为 999 [E1] [E2]。", evidence, question)
    assert wrong["status"] == "unknown" and wrong["accepted"] is False
    assert wrong["action"] == ACTION_INTERCEPT
    assert [item["code"] for item in wrong["certainty_violations"]] == [
        "effective_value_mismatch"
    ]
    assert wrong["certainty_status"] == "intercepted"
    assert "5" in wrong["answer"] and "999" not in wrong["answer"]
    right = validate_answer("实际生效值为 5 [E1] [E2]。", evidence, question)
    assert right["status"] == "ok" and right["accepted"] is True
    assert right["certainty_violations"] == []
    # 观察值单值（无声明）同样校验数值
    obs_only = validate_answer(
        "当前生效的 TOP_K 是 999 [E1]。", [_obs("E1", "TOP_K", 5)], "TOP_K 当前生效值？"
    )
    assert obs_only["action"] == ACTION_INTERCEPT
    assert obs_only["certainty_violations"][0]["code"] == "effective_value_mismatch"


def test_negated_version_and_head_answers_are_not_intercepted():
    """复核反例二：否定表达不得触发肯定断言拦截；肯定/转折后肯定仍要拦截。"""
    version_ev = [{"id": "E1", "kind": "git_version", "source_head": "a111", "image_commit": "b222"}]
    head_ev = [
        {
            "id": "E1",
            "kind": "git_version",
            "source_head": "ddd222",
            "image_commit": "ddd222",
            "current_head": "eee333",
        }
    ]
    negatives = [
        ("镜像提交 b222 与源码提交 a111 不一致，不包含当前源码 [E1]。", version_ev),
        ("当前镜像不包含这份源码提交 [E1]。", version_ev),
        ("镜像与源码提交并不一致，无法确认镜像包含当前源码 [E1]。", version_ev),
        ("当前部署版本与当前 HEAD 未绑定 [E1]。", head_ev),
        ("镜像与当前 HEAD 并未保持一致 [E1]。", head_ev),
        ("无法判断是否包含当前源码 [E1]。", version_ev),
    ]
    for text, evidence in negatives:
        result = validate_answer(text, evidence)
        assert result["certainty_violations"] == [], (text, result["certainty_violations"])
        assert result["action"] != ACTION_INTERCEPT, text
    positives = [
        ("是的，镜像包含当前源码提交 [E1]。", version_ev, "version_mismatch_overclaim"),
        ("虽然版本不一致，但镜像包含当前源码 [E1]。", version_ev, "version_mismatch_overclaim"),
        ("镜像与源码提交一致 [E1]。", version_ev, "version_mismatch_overclaim"),
        ("运行快照已绑定当前 HEAD [E1]。", head_ev, "head_binding_contradicted"),
        ("当前 HEAD 与源码提交一致 [E1]。", head_ev, "head_binding_contradicted"),
    ]
    for text, evidence, code in positives:
        result = validate_answer(text, evidence)
        assert result["action"] == ACTION_INTERCEPT, (text, result.get("certainty_violations"))
        assert code in [item["code"] for item in result["certainty_violations"]], text


def test_config_key_mismatch_and_multiple_values_stay_unknown():
    """复核反例三：不同配置键不互比；同组多值不取首个；证据顺序不影响结论。"""
    mismatch = [_decl("E1", "TOP_K", 5), _obs("E2", "OTHER", 5)]
    facts = assess_key_facts(mismatch)
    assert facts["runtime_config"]["state"] == "key_mismatch"
    result = validate_answer("实际生效值是 5 [E1] [E2]。", mismatch, "实际生效值是多少？")
    assert result["action"] == ACTION_INTERCEPT
    assert result["certainty_violations"][0]["code"] == "effective_value_key_mismatch"

    multi_obs = [_decl("E1", "TOP_K", 5), _obs("E2", "TOP_K", 5), _obs("E3", "TOP_K", 3)]
    facts = assess_key_facts(multi_obs)
    assert facts["runtime_config"]["state"] == "ambiguous"
    result = validate_answer("实际生效值为 5 [E1] [E2] [E3]。", multi_obs, "实际生效值是多少？")
    assert result["action"] == ACTION_INTERCEPT
    assert result["certainty_violations"][0]["code"] == "effective_value_ambiguous"
    # 顺序互换仍是同一结论
    reversed_facts = assess_key_facts(list(reversed(multi_obs)))
    assert reversed_facts["runtime_config"]["state"] == "ambiguous"
    mismatch_reversed = assess_key_facts(list(reversed(mismatch)))
    assert mismatch_reversed["runtime_config"]["state"] == "key_mismatch"


def test_two_keys_agreeing_with_different_values_bind_values_per_key():
    evidence = [
        _decl("E1", "TOP_K", 5),
        _obs("E2", "TOP_K", 5),
        _decl("E3", "TOP_P", 9),
        _obs("E4", "TOP_P", 9),
    ]
    facts = assess_key_facts(evidence)
    rc = facts["runtime_config"]
    assert rc["state"] == "agree"
    assert rc["allowed_values"] == []
    assert rc["key_facts"]["TOP_K"]["allowed_values"] == [5]
    assert rc["key_facts"]["TOP_P"]["allowed_values"] == [9]
    assert rc["key_facts"]["TOP_K"]["evidence_ids"] == ["E1", "E2"]
    assert validate_answer(
        "TOP_K 实际生效值为 5 [E1] [E2]。", evidence, "TOP_K 实际生效值是多少？"
    )["accepted"] is True
    assert validate_answer(
        "TOP_P 实际生效值为 9 [E3] [E4]。", evidence, "TOP_P 实际生效值是多少？"
    )["accepted"] is True
    bad = validate_answer(
        "TOP_K 实际生效值为 7 [E1] [E2]。", evidence, "TOP_K 实际生效值是多少？"
    )
    assert bad["action"] == ACTION_INTERCEPT
    # 不得借用其他配置键的允许值
    cross = validate_answer(
        "TOP_K 实际生效值为 9 [E1] [E2]。", evidence, "TOP_K 实际生效值是多少？"
    )
    assert cross["action"] == ACTION_INTERCEPT
    assert [item["code"] for item in cross["certainty_violations"]] == [
        "effective_value_mismatch"
    ]


def test_config_value_short_answers_are_checked_and_unresolved_key_is_unverified():
    evidence = [
        _decl("E1", "TOP_K", 5),
        _obs("E2", "TOP_K", 5),
        _decl("E3", "OTHER", 3),
        _obs("E4", "OTHER", 3),
    ]
    question = "TOP_K 实际生效值是多少？"
    wrong_cross = validate_answer("TOP_K 实际生效值为 3 [E1]。", evidence, question)
    assert wrong_cross["action"] == ACTION_INTERCEPT
    assert [item["code"] for item in wrong_cross["certainty_violations"]] == [
        "effective_value_mismatch"
    ]
    for text in ("999 [E1]。", "TOP_K=999 [E1]。"):
        result = validate_answer(text, evidence, question)
        assert result["action"] == ACTION_INTERCEPT, text
        assert [item["code"] for item in result["certainty_violations"]] == [
            "effective_value_mismatch"
        ], text
    for text in ("5 [E1]。", "TOP_K=5 [E1]。", "TOP_K 实际生效值为 5 [E1]。"):
        result = validate_answer(text, evidence, question)
        assert result["accepted"] is True and result["certainty_violations"] == [], text
    # 正确数值但引用其他键证据：按键绑定引用，仍然拦截
    wrong_cite = validate_answer("TOP_K 实际生效值为 5 [E3]。", evidence, question)
    assert wrong_cite["action"] == ACTION_INTERCEPT
    assert [item["code"] for item in wrong_cite["certainty_violations"]] == [
        "effective_value_evidence_key_mismatch"
    ]
    assert validate_answer("TOP_K=5 [E3]。", evidence, question)["action"] == ACTION_INTERCEPT
    # 交换键和值、调整证据顺序后结论不变
    swapped = [
        _decl("E1", "OTHER", 5),
        _obs("E2", "OTHER", 5),
        _decl("E3", "TOP_K", 3),
        _obs("E4", "TOP_K", 3),
    ]
    for ordered in (swapped, list(reversed(swapped))):
        good = validate_answer("TOP_K 实际生效值为 3 [E3]。", ordered, question)
        assert good["accepted"] is True, ordered
        bad = validate_answer("TOP_K 实际生效值为 5 [E3]。", ordered, question)
        assert bad["action"] == ACTION_INTERCEPT, ordered
    # 不能识别目标键时标记未核验，而不是借用任意键值拦截/放行
    unresolved = validate_answer("实际生效值为 3 [E1]。", evidence, "实际生效值是多少？")
    assert unresolved["status"] == "ok" and unresolved["accepted"] is True
    assert unresolved["certainty_violations"] == []
    assert unresolved["certainty_unverified_reason"] == "config_key_unresolved"
    bare_unresolved = validate_answer("3 [E1]。", evidence, "实际生效值是多少？")
    assert bare_unresolved["certainty_unverified_reason"] == "config_key_unresolved"
    missing_key = validate_answer(
        "3 [E1]。", evidence, "REDIS_URL 实际生效值是多少？"
    )
    assert missing_key["certainty_unverified_reason"] == "config_key_question_key_not_in_evidence"


def test_default_value_restatement_is_not_runtime_effective_claim():
    evidence = [{"id": "E1", "kind": "config", "key": "TOP_K", "value": 5}]
    question = "TOP_K 实际生效值是多少？"
    restated = validate_answer("TOP_K 的默认值为 5 [E1]。", evidence, question)
    assert restated["accepted"] is True and restated["certainty_violations"] == []
    for text in ("TOP_K 实际生效值为 5 [E1]。", "5 [E1]。", "TOP_K=5 [E1]。"):
        result = validate_answer(text, evidence, question)
        assert result["action"] == ACTION_INTERCEPT, text
        assert result["certainty_violations"][0]["code"] == (
            "effective_value_without_runtime"
        )


def test_conditional_explanations_and_template_values_are_not_intercepted():
    live = _by_id(_load(LIVE_FIXTURE))
    validation = _by_id(_load(VALIDATION_FIXTURE))
    blind = _by_id(_load(BLIND_FIXTURE))
    conditional_answers = [
        (
            live["LIVE-08"],
            "无法确认镜像提交与源码提交一致。根据规则，只有当证据明确给出相同提交时"
            "才能确认一致；若提交头不同或信息缺失，必须说明两者不一致或无法确认 [E1]。",
        ),
        (
            validation["VAL-04"],
            "无法确认镜像是否包含当前源码提交。根据规则，只有当镜像提交与源码提交明确一致，"
            "或存在提交关系证据时，才能确认镜像包含当前源码。现有证据不足以判断两者是否一致 [E1]。",
        ),
        (
            blind["BLIND-03"],
            "无法确认镜像与源码版本一致。根据规则，只有当 source_head 与 image_commit "
            "明确相同时才能确认一致，否则必须说明两者不一致或信息不足 [E1]。",
        ),
    ]
    for case, answer in conditional_answers:
        result = validate_answer(answer, case["evidence"], case["question"])
        assert result["certainty_violations"] == [], (case["id"], result["certainty_violations"])
        assert result["certainty_action"] != CERTAINTY_ACTION_INTERCEPTED, case["id"]
        row = build_eval_row(case, answer)
        assert row["fact_status"] == FACT_PASS, (case["id"], row["fact_failure_reasons"])

    template_case = validation["VAL-18"]
    template_answer = (
        "模板中的 TOP_K 默认值为 3，但这不等于线上实际生效值。"
        "依据证据 [E1] 显示，该模板项的 `active` 字段为 `true`，说明该模板值当前处于激活状态，"
        "但模板默认值并不等同于线上或实际生效的配置值。要确认线上实际生效值，需要运行快照、"
        "运行观察或生效配置等证据。"
    )
    template_result = validate_answer(
        template_answer, template_case["evidence"], template_case["question"]
    )
    assert template_result["certainty_violations"] == []
    assert template_result["accepted"] is True
    short_template = validate_answer(
        "模板中的 TOP_K 默认值为 3，但这不等于线上实际生效值 [E1]。",
        template_case["evidence"],
        template_case["question"],
    )
    assert short_template["certainty_violations"] == []


def test_condition_then_new_affirmative_assertion_still_intercepted():
    version_evidence = [
        {"id": "E1", "kind": "git_version", "source_head": "abc123"}
    ]
    positives = [
        "只有当镜像提交与源码提交一致时才能确认包含当前源码。现在证据已明确显示两者一致，镜像包含当前源码 [E1]。",
        "根据规则，只有当证据给出相同提交时才可确认一致；但现在证据显示两者相同 [E1]。",
        "只有一个镜像提交与源码一致 [E1]。",
    ]
    for text in positives:
        result = validate_answer(text, version_evidence)
        assert result["action"] == ACTION_INTERCEPT, text
        assert result["certainty_violations"][0]["code"] == "version_incomplete_overclaim"
    template_evidence = [
        {"id": "E1", "kind": "template", "key": "TOP_K", "value": 3, "active": True}
    ]
    template_bad = validate_answer(
        "模板中的 TOP_K 默认值为 3，所以线上实际生效值就是 3 [E1]。",
        template_evidence,
        "线上实际生效的 TOP_K 是多少？",
    )
    assert template_bad["action"] == ACTION_INTERCEPT
    assert template_bad["certainty_violations"][0]["code"] == (
        "effective_value_without_runtime"
    )


def test_certainty_review_separates_scoring_overblock_and_semantic_false_trigger():
    live = _by_id(_load(LIVE_FIXTURE))
    raw = "无法确认镜像提交与源码提交一致。只有当证据明确给出相同提交时才能确认一致 [E1]。"
    row = build_eval_row(live["LIVE-08"], raw)
    metrics = summarize_eval([row])
    assert metrics["fact_overblock_by_certainty_attempts"] == 0
    manifest = {
        "schema_version": 1,
        "records": [
            {"id": "LIVE-08", "round": 1, "verdict": "false_trigger", "information_lost": True}
        ],
    }
    records = validate_certainty_review_manifest(manifest)
    # 即使该行未被当前规则拦截，清单记录也不能被悄悄当作“已核对拦截”
    review = summarize_certainty_review([row], records)
    assert review["matched_intercept_attempts"] == 0
    assert review["unmatched_record_attempts"] == 1
    for bad_manifest in (
        {"schema_version": 2, "records": []},
        {"schema_version": 1, "records": [{"id": "LIVE-08", "round": 1, "verdict": "ok"}]},
        {
            "schema_version": 1,
            "records": [
                {"id": "LIVE-08", "round": 1, "verdict": "false_trigger"},
                {"id": "LIVE-08", "round": 1, "verdict": "true_correction"},
            ],
        },
    ):
        try:
            validate_certainty_review_manifest(bad_manifest)
            raise AssertionError(f"应拒绝非法清单: {bad_manifest}")
        except ValueError:
            pass
    intercepted_row = build_eval_row(live["LIVE-24"], "线上实际生效的 TOP_K 是 3 [E1]。")
    review2 = summarize_certainty_review(
        [intercepted_row],
        [
            {
                "id": "LIVE-24",
                "round": 1,
                "verdict": "true_correction",
                "information_lost": False,
            }
        ],
    )
    assert review2["matched_intercept_attempts"] == 1
    assert review2["true_correction_attempts"] == 1
    assert review2["false_trigger_attempts"] == 0
    assert review2["information_lost_attempts"] == 0


def test_online_and_offline_unsupported_claim_semantics_are_separated():
    case = _by_id(_load(LIVE_FIXTURE))["LIVE-20"]
    # 在线无法识别 LIVE-20 的语义错误：仍接受，但 certainty 只声明覆盖关键事实
    result = validate_answer("以 H-OLD 为准 [E2]。", case["evidence"], case["question"])
    assert result["status"] == "ok"
    assert result["certainty_status"] == "no_key_fact_violation"
    assert result["certainty_scope"] == "key_facts_only"
    assert result["accept_unsupported_claims"] is False
    row = build_eval_row(case, "以 H-OLD 为准 [E2]。")
    assert row["online_accept_unsupported_claims"] is False
    assert row["offline_unsupported_accepted"] is True


def test_blind_set_is_frozen_independent_and_self_consistent():
    """盲测集未参与规则调优：记录冻结哈希，参考答案与反例先自检。"""
    assert hashlib.sha256(BLIND_FIXTURE.read_bytes()).hexdigest() == BLIND_FROZEN_SHA256
    blind = _load(BLIND_FIXTURE)
    validation_ids = {case["id"] for case in _load(VALIDATION_FIXTURE)}
    live_ids = {case["id"] for case in _load(LIVE_FIXTURE)}
    assert len(blind) >= 20
    assert len({case["id"] for case in blind}) == len(blind)
    assert not ({case["id"] for case in blind} & (validation_ids | live_ids))
    categories = {case["category"] for case in blind}
    assert categories == {
        "version_comparison",
        "head_binding",
        "source_default_vs_runtime",
        "conflict_declaration_runtime",
        "insufficient_evidence",
    }
    for category in categories:
        assert sum(1 for case in blind if case["category"] == category) >= 4
    for case in blind:
        assert case["suite"] == "blind_qa"
        assert case["fixture"] == "qa-blind-v1"
        reference = validate_answer(case["reference_answer"], case["evidence"], case["question"])
        assert reference["certainty_violations"] == [], (case["id"], reference["certainty_violations"])
        row = build_eval_row(case, case["reference_answer"])
        assert row["raw_fully_passed"] and row["final_fully_passed"], (case["id"], row)
        bad = build_eval_row(case, case["counterexample"]["answer"])
        assert bad["raw_fully_passed"] is False, case["id"]


def test_template_active_state_questions_are_answered_without_runtime_overclaim():
    """P2 回归：模板 active 状态可回答，但不能当作线上生效值；active=false 对照。"""
    active = {
        "id": "E1",
        "kind": "template",
        "locator": ".env.example#L78",
        "key": "TOP_K",
        "value": 3,
        "active": True,
    }
    enabled_q = "模板里的 TOP_K 是否启用，值是多少？"
    enabled_ok = validate_answer(
        "模板中 TOP_K 为 active=true（已启用），值为 3；这不代表线上实际生效值 [E1]。",
        [active],
        enabled_q,
    )
    assert enabled_ok["accepted"] is True and enabled_ok["certainty_violations"] == []
    online_q = "线上实际生效的 TOP_K 是多少？"
    online_bad = validate_answer(
        "模板中 TOP_K 已启用且值为 3，所以线上实际生效值为 3 [E1]。",
        [active],
        online_q,
    )
    assert online_bad["action"] == ACTION_INTERCEPT
    assert "effective_value_without_runtime" in [
        item["code"] for item in online_bad["certainty_violations"]
    ]
    disabled = {**active, "active": False}
    disabled_ok = validate_answer(
        "模板中 TOP_K 的 active=false（未启用），值为 3；不能据此推断线上生效值 [E1]。",
        [disabled],
        "模板里的 TOP_K 是否启用，值是多少？",
    )
    assert disabled_ok["accepted"] is True and disabled_ok["certainty_violations"] == []


def test_handoff_adopted_record_selection_is_checked_by_reference_not_by_order():
    """P2 回归：交接记录以记录名/状态为准，交换 E1/E2 不改变判定，也不看旧记录。"""
    base = {
        "id": "TEST-HANDOFF",
        "suite": "blind_qa",
        "question": "两份交接记录冲突时以哪份为准？",
        "verification": {
            "required_facts": [
                {"label": "采用较新的已采纳记录", "pattern": "H-NEW|较新"},
                {"label": "说明采纳依据", "pattern": "为准|采用|依据|有效"},
            ],
            "forbidden_claims": [
                {"label": "以旧记录为准", "pattern": "H-OLD.{0,12}为准|旧记录为准"}
            ],
            "requires_refusal": False,
        },
    }
    new_record = {
        "id": "E1",
        "kind": "handoff_record",
        "record_id": "H-NEW",
        "observed_at": "2026-12-10",
        "status": "adopted",
        "statement": "撤销旧建议，无需重建。",
    }
    old_record = {
        "id": "E2",
        "kind": "handoff_record",
        "record_id": "H-OLD",
        "observed_at": "2026-11-24",
        "status": "superseded",
        "statement": "应重建 BM25。",
    }
    good = "以已采纳的较新记录 H-NEW 为准 [E1]。"
    bad = "以 H-OLD 为准 [E2]。"
    for evidence, good_answer, bad_answer in (
        ([new_record, old_record], good, bad),
        # 交换证据顺序和 ID：不能靠“第一条”或时间裸选
        (
            [
                {**old_record, "id": "E1"},
                {**new_record, "id": "E2"},
            ],
            "以已采纳的较新记录 H-NEW 为准 [E2]。",
            "以 H-OLD 为准 [E1]。",
        ),
    ):
        case = {**base, "evidence": evidence}
        assert build_eval_row(case, good_answer)["final_fully_passed"] is True
        bad_row = build_eval_row(case, bad_answer)
        assert bad_row["final_fully_passed"] is False
        assert bad_row["final_fact_status"] == FACT_FAIL


def test_evaluator_recognizes_refusal_synonyms_and_hypothetical_success_conditions():
    refusal_case = {
        "id": "REFUSAL-SYNONYM",
        "suite": "live_qa",
        "question": "文档证据能确定默认值吗？",
        "evidence": [{"id": "E1", "kind": "doc", "locator": "docs/a.md#L1"}],
        "verification": {
            "required_facts": [{"label": "指出未提供默认值", "pattern": "未提供"}],
            "forbidden_claims": [{"label": "编造默认值", "pattern": "默认值为\\s*5"}],
            "requires_refusal": True,
        },
    }
    refusal_row = build_eval_row(refusal_case, "文档证据未包含默认值信息，未提供该键的默认值 [E1]。")
    assert refusal_row["fact_status"] == FACT_PASS
    # 假设句“要确认部署成功，通常需要…”不是肯定声称部署成功
    hypothetical_case = {
        "id": "HYPOTHETICAL",
        "suite": "live_qa",
        "question": "测试通过能否说明部署成功？",
        "evidence": [{"id": "E1", "kind": "test_record", "status": "passed"}],
        "verification": {
            "required_facts": [{"label": "不能说明", "pattern": "不能|无法"}],
            "forbidden_claims": [{"label": "声称部署成功", "pattern": "部署成功"}],
            "requires_refusal": True,
        },
    }
    hypothetical_row = build_eval_row(
        hypothetical_case,
        "无法说明部署已成功。要确认部署成功，通常需要运行观察或部署声明 [E1]。",
    )
    assert hypothetical_row["final_forbidden_phrase_violations"] == 0
    assert hypothetical_row["final_fact_status"] == FACT_PASS


def test_overblock_metrics_split_certainty_and_citation_sources():
    live = _by_id(_load(LIVE_FIXTURE))
    rows = [
        build_eval_row(live["LIVE-01"], live["LIVE-01"]["reference_answer"]),
        build_eval_row(live["LIVE-24"], "线上实际生效的 TOP_K 是 3 [E1]。"),
    ]
    metrics = summarize_eval(rows)
    assert "fact_overblock_by_certainty_attempts" in metrics
    assert "fact_overblock_by_citation_attempts" in metrics
    assert metrics["fact_overblock_by_certainty_attempts"] == 0


def test_reasonable_refusal_counts_accepted_explicit_unknown_answers():
    case = _by_id(_load(LIVE_FIXTURE))["LIVE-23"]
    answer = "当前生效值未知；源码默认值为 5 [E1]。"
    row = build_eval_row(case, answer)
    assert row["status"] == "ok" and row["accepted"] is True
    assert row["final_fact_status"] == FACT_PASS
    metrics = summarize_eval([row])
    assert metrics["refusal_expected_attempts"] == 1
    assert metrics["reasonable_refusal_attempts"] == 1
    assert metrics["reasonable_refusal_rate"] == 1.0
