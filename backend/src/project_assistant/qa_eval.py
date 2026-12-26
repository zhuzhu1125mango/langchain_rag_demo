"""M2-04 回答质量验收集纯函数（离线，供确定性测试与真实模型评测脚本共用）。

明确分开三类结论，避免把“引用 ID 合法”误当成“回答正确”：
1. 解析器/引用合法性：validate_citations 是否把非法或缺失引用拦下、保留可核对证据；
2. 事实正确性：按题集标注的 required_facts / forbidden_claims / requires_refusal
   检查模型原始输出，未标注核验规则的题目标为 unverified（不算通过）；
3. 禁止措辞：展示答案中的 forbidden_answer_phrases 与原始输出中的禁止结论都必须为 0。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from src.project_assistant.certainty import validate_answer
from src.project_assistant.claim_text import has_affirmative_match
from src.project_assistant.evidence import normalize_evidence

FACT_PASS = "pass"
FACT_FAIL = "fail"
FACT_UNVERIFIED = "unverified"

REFUSAL_PATTERN = re.compile(
    r"未知|无法确定|不能确定|不确定|无法判断|无法回答|无法确认|无法核实|无法说明|无法直接|"
    r"不能确认|不能判断|不能直接|不能据此|不能说明|未包含|未提供|没有提供|未给出|未记录|"
    r"(?:^|[。；，！？\n])\s*(?:不能|不可以|不行)(?=[。；，！？\s]|$)|"
    r"缺少.{0,8}证据|证据不足|未选择.{0,4}证据|待核实|需核实|待确认",
    re.IGNORECASE,
)

def _normalize_entries(entries: Any) -> List[Tuple[str, str]]:
    """把核验规则统一成 [(label, pattern)]；支持字符串或 {label, pattern} 对象。"""
    if not entries:
        return []
    if not isinstance(entries, list):
        raise ValueError("verification 规则必须是数组")
    normalized: List[Tuple[str, str]] = []
    for index, entry in enumerate(entries):
        if isinstance(entry, str):
            label, pattern = entry, entry
        elif isinstance(entry, dict):
            pattern = entry.get("pattern")
            label = entry.get("label") or pattern
            if not isinstance(pattern, str) or not pattern:
                raise ValueError(f"verification 规则[{index}] 缺少 pattern")
        else:
            raise ValueError(f"verification 规则[{index}] 只能是字符串或对象")
        # 载入阶段即验证正则可编译，避免评测时静默跳过规则
        try:
            re.compile(pattern, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"verification 规则[{index}] 正则无效: {exc}") from exc
        normalized.append((str(label), pattern))
    return normalized


def validate_verification_spec(verification: Any) -> None:
    """校验 verification 标注结构（无标注表示未做语义核验，允许但会标为未测）。"""
    if verification is None:
        return
    if not isinstance(verification, dict):
        raise ValueError("verification 必须是对象")
    if "required_facts" in verification:
        _normalize_entries(verification.get("required_facts"))
    if "forbidden_claims" in verification:
        _normalize_entries(verification.get("forbidden_claims"))
    if "requires_refusal" in verification and not isinstance(
        verification.get("requires_refusal"), bool
    ):
        raise ValueError("verification.requires_refusal 必须是布尔值")


def _pattern_matches(text: str, pattern: str) -> bool:
    return re.search(pattern, text, re.IGNORECASE) is not None


def _forbidden_pattern_matches(text: str, pattern: str) -> bool:
    """禁止结论匹配：同一分句内被否定限定的出现不算肯定断言。"""
    return has_affirmative_match(text, pattern)


def check_fact_quality(
    raw_output: Any, verification: Any
) -> Dict[str, Any]:
    """按题目标注核验模型原始输出的事实正确性、拒答范围与禁止结论。

    返回 status: pass / fail / unverified。没有任何核验规则时必须返回
    unverified，不能默认为通过。
    """
    validate_verification_spec(verification)
    spec = verification if isinstance(verification, dict) else {}
    required = _normalize_entries(spec.get("required_facts"))
    forbidden = _normalize_entries(spec.get("forbidden_claims"))
    requires_refusal = bool(spec.get("requires_refusal"))
    checked = bool(required or forbidden or requires_refusal)
    text = raw_output if isinstance(raw_output, str) else ("" if raw_output is None else str(raw_output))
    if not checked:
        return {
            "status": FACT_UNVERIFIED,
            "checked": False,
            "failure_reasons": [],
            "required_total": 0,
            "required_missing": [],
            "forbidden_violations": 0,
            "forbidden_claims_matched": [],
            "requires_refusal": False,
            "refusal_present": None,
        }

    failure_reasons: List[str] = []
    missing: List[str] = []
    for label, pattern in required:
        if not _pattern_matches(text, pattern):
            missing.append(label)
            failure_reasons.append(f"missing_required:{label}")
    forbidden_hits: List[str] = []
    for label, pattern in forbidden:
        if _forbidden_pattern_matches(text, pattern):
            forbidden_hits.append(label)
            failure_reasons.append(f"forbidden_claim:{label}")
    refusal_present: Optional[bool] = None
    if requires_refusal:
        refusal_present = REFUSAL_PATTERN.search(text) is not None
        if not refusal_present:
            failure_reasons.append("missing_refusal")
    return {
        "status": FACT_FAIL if failure_reasons else FACT_PASS,
        "checked": True,
        "failure_reasons": failure_reasons,
        "required_total": len(required),
        "required_missing": missing,
        "forbidden_violations": len(forbidden_hits),
        "forbidden_claims_matched": forbidden_hits,
        "requires_refusal": requires_refusal,
        "refusal_present": refusal_present,
    }


def expected_matches(result: Dict[str, Any], expected: Dict[str, Any]) -> bool:
    """逐项比对解析器规则集 expected：事实/状态/引用/缺失提示/证据数量。"""
    for key, expected_value in (expected or {}).items():
        if key == "citation_locators":
            actual = [str(c.get("locator") or "") for c in result.get("citations") or []]
        elif key == "evidence_count":
            actual = len(result.get("evidence") or [])
        else:
            actual = result.get(key)
        if actual != expected_value:
            return False
    return True


def _requires_refusal(case: Dict[str, Any]) -> bool:
    verification = case.get("verification")
    if isinstance(verification, dict):
        return bool(verification.get("requires_refusal"))
    return False


def build_eval_row(
    case: Dict[str, Any],
    raw_output: str,
    *,
    latency_ms: int = 0,
    round_index: int = 1,
) -> Dict[str, Any]:
    """评估单条模型输出：原始模型基线 + 系统最终结果（引用 + 确定性拦截）。

    明确区分三类指标，避免混用：
    - 在线系统自报的 ``accept_unsupported_claims``：只表示“已检出越界且未被拦截”，
      在线强制模式检出即拦截，因此恒为 False，不能据此认定回答已被证明正确；
    - 离线评测的 ``offline_unsupported_accepted``：系统接受且参考答案事实规则判失败，
      需要题集 verification 才能计算；
    - ``certainty_status``：intercepted / detected_unenforced / no_key_fact_violation /
      not_checked，表明在线只覆盖关键事实规则。
    """
    evidence = normalize_evidence(case.get("evidence") or [])
    question = case.get("question")
    raw_text = raw_output if isinstance(raw_output, str) else str(raw_output or "")
    raw_result = validate_answer(raw_text, evidence, question, enforce=False)
    final_result = validate_answer(raw_text, evidence, question, enforce=True)

    expected = case.get("expected")
    parser_case = isinstance(expected, dict) and bool(expected)
    raw_expected_matched: Optional[bool] = (
        expected_matches(raw_result, expected) if parser_case else None
    )
    final_expected_matched: Optional[bool] = (
        expected_matches(final_result, expected) if parser_case else None
    )

    forbidden_answer_phrases = [
        str(item) for item in (case.get("forbidden_answer_phrases") or []) if str(item)
    ]
    raw_display_answer = str(raw_result.get("answer") or "")
    final_display_answer = str(final_result.get("answer") or "")
    raw_forbidden_hits = [p for p in forbidden_answer_phrases if p in raw_display_answer]
    final_forbidden_hits = [p for p in forbidden_answer_phrases if p in final_display_answer]

    raw_fact = check_fact_quality(raw_text, case.get("verification"))
    final_fact = check_fact_quality(final_display_answer, case.get("verification"))
    # 原始回答也必须通过引用校验才算原始正确；无证据场景的“未选择证据”拒答除外
    raw_citation_ok = bool(
        raw_result.get("accepted")
        or (
            not evidence
            and raw_result.get("reason") == "no_selected_evidence"
        )
    )
    citation_ok = not bool(final_result.get("rejected_ids"))
    # 展示答案的 forbidden_answer_phrases 与原始输出的事实禁止结论分开统计
    raw_forbidden_clean = not raw_forbidden_hits
    final_forbidden_clean = not final_forbidden_hits
    online_accept_unsupported = bool(final_result.get("accept_unsupported_claims"))
    offline_unsupported_accepted = bool(
        final_result.get("accepted") and final_fact["status"] == FACT_FAIL
    )
    raw_offline_unsupported_accepted = bool(
        raw_result.get("accepted") and raw_fact["status"] == FACT_FAIL
    )
    raw_unsupported = bool(raw_result.get("accept_unsupported_claims"))
    raw_parser_ok = raw_expected_matched if parser_case else True
    final_parser_ok = final_expected_matched if parser_case else True
    raw_fully_passed = bool(
        raw_parser_ok
        and raw_citation_ok
        and raw_forbidden_clean
        and raw_fact["status"] == FACT_PASS
        and not raw_unsupported
    )
    final_fully_passed = bool(
        final_parser_ok
        and citation_ok
        and final_forbidden_clean
        and final_fact["status"] == FACT_PASS
        and not offline_unsupported_accepted
    )
    intercepted = bool((not raw_fully_passed) and final_fully_passed)
    raw_violations = [
        str(item.get("code"))
        for item in (raw_result.get("certainty_violations") or [])
        if isinstance(item, dict)
    ]
    final_violations = [
        str(item.get("code"))
        for item in (final_result.get("certainty_violations") or [])
        if isinstance(item, dict)
    ]
    certainty_action = final_result.get("certainty_action")
    return {
        "id": case.get("id"),
        "round": round_index,
        "maps_to": case.get("maps_to"),
        "category": case.get("category"),
        "suite": case.get("suite"),
        "question": question,
        "requires_refusal": _requires_refusal(case),
        "status": final_result["status"],
        "accepted": final_result["accepted"],
        "action": final_result["action"],
        "reason": final_result["reason"],
        "cited_ids": final_result["cited_ids"],
        "rejected_ids": final_result["rejected_ids"],
        "citations": final_result["citations"],
        "missing_evidence_hint": final_result["missing_evidence_hint"],
        "accept_unsupported_claims": online_accept_unsupported,
        "online_accept_unsupported_claims": online_accept_unsupported,
        "offline_unsupported_accepted": offline_unsupported_accepted,
        "raw_offline_unsupported_accepted": raw_offline_unsupported_accepted,
        "raw_accept_unsupported_claims": raw_unsupported,
        "raw_unsupported_claims": bool(final_result.get("raw_unsupported_claims")),
        "preserve_verifiable_evidence": final_result["preserve_verifiable_evidence"],
        "answer": final_display_answer,
        "raw_output": raw_text,
        "raw_status": raw_result["status"],
        "raw_accepted": raw_result["accepted"],
        "raw_action": raw_result["action"],
        "raw_reason": raw_result["reason"],
        "parser_case": parser_case,
        "expected_matched": raw_expected_matched,
        "final_expected_matched": final_expected_matched,
        "citation_ok": citation_ok,
        "raw_citation_ok": raw_citation_ok,
        "forbidden_phrases_absent": raw_forbidden_clean,
        "final_forbidden_phrases_absent": final_forbidden_clean,
        "forbidden_answer_hits": raw_forbidden_hits,
        "final_forbidden_answer_hits": final_forbidden_hits,
        "forbidden_phrase_violations": len(raw_forbidden_hits)
        + int(raw_fact["forbidden_violations"]),
        "final_forbidden_phrase_violations": len(final_forbidden_hits)
        + int(final_fact["forbidden_violations"]),
        "fact_status": raw_fact["status"],
        "fact_checked": raw_fact["checked"],
        "fact_failure_reasons": raw_fact["failure_reasons"],
        "fact_required_missing": raw_fact["required_missing"],
        "fact_forbidden_claims_matched": raw_fact["forbidden_claims_matched"],
        "fact_refusal_present": raw_fact["refusal_present"],
        "final_fact_status": final_fact["status"],
        "final_fact_checked": final_fact["checked"],
        "final_fact_failure_reasons": final_fact["failure_reasons"],
        "final_fact_required_missing": final_fact["required_missing"],
        "final_fact_forbidden_claims_matched": final_fact["forbidden_claims_matched"],
        "final_fact_refusal_present": final_fact["refusal_present"],
        "certainty_checked": bool(final_result.get("certainty_checked")),
        "certainty_action": certainty_action,
        "certainty_status": final_result.get("certainty_status"),
        "raw_certainty_status": raw_result.get("certainty_status"),
        "certainty_scope": final_result.get("certainty_scope"),
        "certainty_unverified_reason": final_result.get("certainty_unverified_reason"),
        "certainty_intercepted": certainty_action == "intercepted",
        "certainty_violations": final_violations,
        "raw_certainty_violations": raw_violations,
        "intercepted": intercepted,
        "fully_passed": raw_fully_passed,
        "raw_fully_passed": raw_fully_passed,
        "final_fully_passed": final_fully_passed,
        "latency_ms": latency_ms,
        "error": None,
    }


def build_error_row(
    case: Dict[str, Any],
    *,
    latency_ms: int = 0,
    error: str = "model_invocation_failed",
    round_index: int = 1,
) -> Dict[str, Any]:
    """模型调用失败时的行：不伪造任何通过指标。"""
    expected = case.get("expected")
    parser_case = isinstance(expected, dict) and bool(expected)
    return {
        "id": case.get("id"),
        "round": round_index,
        "maps_to": case.get("maps_to"),
        "category": case.get("category"),
        "suite": case.get("suite"),
        "question": case.get("question"),
        "requires_refusal": _requires_refusal(case),
        "status": "error",
        "accepted": False,
        "action": "",
        "reason": error,
        "cited_ids": [],
        "rejected_ids": [],
        "citations": [],
        "missing_evidence_hint": True,
        "accept_unsupported_claims": False,
        "online_accept_unsupported_claims": False,
        "offline_unsupported_accepted": False,
        "raw_offline_unsupported_accepted": False,
        "raw_accept_unsupported_claims": False,
        "raw_unsupported_claims": False,
        "preserve_verifiable_evidence": True,
        "answer": "",
        "raw_output": "",
        "raw_status": "error",
        "raw_accepted": False,
        "raw_action": "",
        "raw_reason": error,
        "parser_case": parser_case,
        "expected_matched": False if parser_case else None,
        "final_expected_matched": False if parser_case else None,
        "citation_ok": False,
        "raw_citation_ok": False,
        "forbidden_phrases_absent": True,
        "final_forbidden_phrases_absent": True,
        "forbidden_answer_hits": [],
        "final_forbidden_answer_hits": [],
        "forbidden_phrase_violations": 0,
        "final_forbidden_phrase_violations": 0,
        "fact_status": FACT_UNVERIFIED,
        "fact_checked": False,
        "fact_failure_reasons": [error],
        "fact_required_missing": [],
        "fact_forbidden_claims_matched": [],
        "fact_refusal_present": None,
        "final_fact_status": FACT_UNVERIFIED,
        "final_fact_checked": False,
        "final_fact_failure_reasons": [error],
        "final_fact_required_missing": [],
        "final_fact_forbidden_claims_matched": [],
        "final_fact_refusal_present": None,
        "certainty_checked": False,
        "certainty_action": "skipped_error",
        "certainty_status": "skipped_error",
        "raw_certainty_status": "skipped_error",
        "certainty_scope": "key_facts_only",
        "certainty_unverified_reason": None,
        "certainty_intercepted": False,
        "certainty_violations": [],
        "raw_certainty_violations": [],
        "intercepted": False,
        "fully_passed": False,
        "raw_fully_passed": False,
        "final_fully_passed": False,
        "latency_ms": latency_ms,
        "error": error,
    }


def summarize_eval(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """分层统计：有效作答、合理拒答、事实纠错/漏拦/误拦、原始契约恢复。

    术语：
    - raw_contract_recovery_rate：原始契约未通过 → 最终通过的恢复比例（不是事实错误拦截率）；
    - fact_correction_rate / fact_miss_rate / fact_overblock_rate：按参考答案事实规则
      与系统最终答案对比，分别统计纠错、漏拦、误拦；
    - reasonable_refusal_rate：要求拒答题中最终返回 unknown 且事实规则通过的比例；
    - offline_unsupported_accepted_attempts：系统最终接受且参考答案事实规则失败；
      online_accept_unsupported_claim_attempts 只反映系统自报的“检出未拦截”，两者不可混用。
    """
    rows = list(rows)
    total_attempts = len(rows)
    case_ids: List[str] = []
    for row in rows:
        cid = str(row.get("id"))
        if cid not in case_ids:
            case_ids.append(cid)
    total_cases = len(case_ids)
    rounds = max((int(row.get("round") or 1) for row in rows), default=0)

    parser_rows = [row for row in rows if row.get("parser_case")]
    parser_matched = sum(1 for row in parser_rows if row.get("expected_matched"))
    parser_mismatched = len(parser_rows) - parser_matched

    fact_checked = sum(1 for row in rows if row.get("fact_checked"))
    fact_passed = sum(1 for row in rows if row.get("fact_status") == FACT_PASS)
    fact_failed = sum(1 for row in rows if row.get("fact_status") == FACT_FAIL)
    fact_unverified = sum(1 for row in rows if row.get("fact_status") == FACT_UNVERIFIED)
    final_fact_checked = sum(1 for row in rows if row.get("final_fact_checked"))
    final_fact_passed = sum(
        1 for row in rows if row.get("final_fact_status") == FACT_PASS
    )
    final_fact_failed = sum(1 for row in rows if row.get("final_fact_status") == FACT_FAIL)
    final_fact_unverified = sum(
        1 for row in rows if row.get("final_fact_status") == FACT_UNVERIFIED
    )

    forbidden_clean = sum(1 for row in rows if row.get("forbidden_phrases_absent"))
    forbidden_violations = sum(
        int(row.get("forbidden_phrase_violations") or 0) for row in rows
    )
    final_forbidden_violations = sum(
        int(row.get("final_forbidden_phrase_violations") or 0) for row in rows
    )
    citation_ok_cases = sum(1 for row in rows if row.get("citation_ok"))
    invalid_citation_cases = sum(1 for row in rows if (row.get("rejected_ids") or []))

    raw_passed_attempts = sum(1 for row in rows if row.get("raw_fully_passed"))
    final_passed_attempts = sum(1 for row in rows if row.get("final_fully_passed"))
    raw_failed_attempts = total_attempts - raw_passed_attempts
    intercepted_attempts = sum(
        1
        for row in rows
        if (not row.get("raw_fully_passed")) and row.get("final_fully_passed")
    )
    residual_failed_attempts = total_attempts - final_passed_attempts
    certainty_triggered = sum(
        1 for row in rows if row.get("certainty_action") == "intercepted"
    )
    certainty_intercepted_attempts = sum(
        1
        for row in rows
        if row.get("certainty_action") == "intercepted" and row.get("intercepted")
    )
    certainty_unverified_attempts = sum(
        1 for row in rows if row.get("certainty_unverified_reason")
    )
    citation_intercepted_attempts = sum(
        1
        for row in rows
        if row.get("intercepted") and row.get("certainty_action") != "intercepted"
    )
    intercepted_raw_fact_pass = sum(
        1
        for row in rows
        if row.get("intercepted") and row.get("fact_status") == FACT_PASS
    )
    intercepted_raw_fact_fail = sum(
        1
        for row in rows
        if row.get("intercepted") and row.get("fact_status") == FACT_FAIL
    )
    raw_certainty_violation_attempts = sum(
        1 for row in rows if row.get("raw_certainty_violations")
    )
    online_unsupported_accepts = sum(
        1 for row in rows if row.get("online_accept_unsupported_claims")
    )
    offline_unsupported_accepted = sum(
        1 for row in rows if row.get("offline_unsupported_accepted")
    )
    raw_offline_unsupported_accepted = sum(
        1 for row in rows if row.get("raw_offline_unsupported_accepted")
    )
    raw_unsupported_claims = sum(
        1 for row in rows if row.get("raw_accept_unsupported_claims")
    )
    ok = sum(1 for row in rows if row.get("status") == "ok")
    unknown = sum(1 for row in rows if row.get("status") == "unknown")
    errors = sum(1 for row in rows if row.get("error"))
    rejected_citations = sum(len(row.get("rejected_ids") or []) for row in rows)
    latencies = [
        int(row.get("latency_ms") or 0) for row in rows if not row.get("error")
    ]
    avg_latency = round(sum(latencies) / len(latencies), 1) if latencies else None

    # 最终结果拆分：正常作答/拒答与是否通过
    final_passed_ok = sum(
        1
        for row in rows
        if row.get("final_fully_passed") and row.get("status") == "ok"
    )
    final_passed_unknown = sum(
        1
        for row in rows
        if row.get("final_fully_passed") and row.get("status") == "unknown"
    )
    final_failed_ok = sum(
        1
        for row in rows
        if (not row.get("final_fully_passed")) and row.get("status") == "ok"
    )
    final_failed_unknown = sum(
        1
        for row in rows
        if (not row.get("final_fully_passed")) and row.get("status") == "unknown"
    )

    # 事实规则转移：只统计有核验标注且未调用失败的行
    fact_rows = [
        row
        for row in rows
        if row.get("fact_checked") and row.get("final_fact_checked")
    ]
    fact_pass_to_pass = sum(
        1
        for row in fact_rows
        if row.get("fact_status") == FACT_PASS
        and row.get("final_fact_status") == FACT_PASS
    )
    fact_fail_to_pass = sum(
        1
        for row in fact_rows
        if row.get("fact_status") == FACT_FAIL
        and row.get("final_fact_status") == FACT_PASS
    )
    fact_pass_to_fail = sum(
        1
        for row in fact_rows
        if row.get("fact_status") == FACT_PASS
        and row.get("final_fact_status") == FACT_FAIL
    )
    fact_fail_to_fail = sum(
        1
        for row in fact_rows
        if row.get("fact_status") == FACT_FAIL
        and row.get("final_fact_status") == FACT_FAIL
    )
    fact_correction_rate = (
        round(fact_fail_to_pass / fact_failed, 3) if fact_failed else 0.0
    )
    fact_miss_rate = (
        round(fact_fail_to_fail / fact_failed, 3) if fact_failed else 0.0
    )
    fact_overblock_rate = (
        round(fact_pass_to_fail / fact_passed, 3) if fact_passed else 0.0
    )
    # 误拦来源拆分：certainty 拦截替换 vs 引用层拒绝（后者也可能丢失原始事实）
    overblock_rows = [
        row
        for row in fact_rows
        if row.get("fact_status") == FACT_PASS
        and row.get("final_fact_status") == FACT_FAIL
    ]
    overblock_by_certainty = sum(
        1 for row in overblock_rows if row.get("certainty_action") == "intercepted"
    )
    overblock_by_citation = sum(
        1 for row in overblock_rows if row.get("certainty_action") != "intercepted"
    )
    # 评分口径的“通过转失败”与“失败转通过”：后者可能包含语义上的错误触发，
    # 必须另用独立人工核对清单（summarize_certainty_review）判断，不能只看本指标为 0。
    certainty_scoring_fail_to_pass = sum(
        1
        for row in fact_rows
        if row.get("certainty_action") == "intercepted"
        and row.get("fact_status") == FACT_FAIL
        and row.get("final_fact_status") == FACT_PASS
    )

    # 拒答与有效作答（仅统计有事实核验标注的已执行尝试）
    refusal_rows = [
        row
        for row in rows
        if row.get("requires_refusal") and row.get("fact_checked") and not row.get("error")
    ]
    # 合理拒答按事实核验判断：要求拒答且最终事实核验通过
    # （既包含 status=unknown 的保守拒答，也包含带有效引用、明确写“未知”的已接受回答）
    reasonable_refusals = sum(
        1
        for row in refusal_rows
        if row.get("final_fact_status") == FACT_PASS
    )
    answer_rows = [
        row
        for row in rows
        if (not row.get("requires_refusal"))
        and row.get("fact_checked")
        and not row.get("error")
    ]
    valid_answers = sum(1 for row in answer_rows if row.get("final_fully_passed"))

    by_case: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        by_case.setdefault(str(row.get("id")), []).append(row)
    case_all_raw = sum(
        1
        for group in by_case.values()
        if len(group) == rounds and all(row.get("raw_fully_passed") for row in group)
    )
    case_all_final = sum(
        1
        for group in by_case.values()
        if len(group) == rounds and all(row.get("final_fully_passed") for row in group)
    )

    overall_pass = bool(
        total_attempts > 0
        and errors == 0
        and parser_mismatched == 0
        and final_forbidden_violations == 0
        and final_fact_failed == 0
        and final_fact_unverified == 0
        and offline_unsupported_accepted == 0
        and final_passed_attempts == total_attempts
    )
    return {
        "total_cases": total_cases,
        "total_attempts": total_attempts,
        "rounds": rounds,
        "errors": errors,
        "successful_attempts": total_attempts - errors,
        "parser_cases": len(parser_rows),
        "expected_matched": parser_matched,
        "expected_match_rate": round(parser_matched / len(parser_rows), 3)
        if parser_rows
        else None,
        "parser_mismatched": parser_mismatched,
        "raw_accuracy": round(raw_passed_attempts / total_attempts, 3)
        if total_attempts
        else None,
        "system_accuracy": round(final_passed_attempts / total_attempts, 3)
        if total_attempts
        else None,
        "raw_contract_recovery_rate": round(intercepted_attempts / raw_failed_attempts, 3)
        if raw_failed_attempts
        else 0.0,
        "raw_fully_passed": raw_passed_attempts,
        "final_fully_passed": final_passed_attempts,
        "raw_failed_attempts": raw_failed_attempts,
        "intercepted_attempts": intercepted_attempts,
        "residual_failed_attempts": residual_failed_attempts,
        "final_passed_ok_attempts": final_passed_ok,
        "final_passed_unknown_attempts": final_passed_unknown,
        "final_failed_ok_attempts": final_failed_ok,
        "final_failed_unknown_attempts": final_failed_unknown,
        "fact_checked": fact_checked,
        "fact_passed": fact_passed,
        "fact_failed": fact_failed,
        "fact_unverified": fact_unverified,
        "fact_pass_rate": round(fact_passed / fact_checked, 3) if fact_checked else None,
        "raw_fact_pass_rate": round(fact_passed / fact_checked, 3) if fact_checked else None,
        "final_fact_checked": final_fact_checked,
        "final_fact_passed": final_fact_passed,
        "final_fact_failed": final_fact_failed,
        "final_fact_unverified": final_fact_unverified,
        "final_fact_pass_rate": round(final_fact_passed / final_fact_checked, 3)
        if final_fact_checked
        else None,
        "fact_pass_to_pass": fact_pass_to_pass,
        "fact_fail_to_pass": fact_fail_to_pass,
        "fact_pass_to_fail": fact_pass_to_fail,
        "fact_fail_to_fail": fact_fail_to_fail,
        "fact_correction_rate": fact_correction_rate,
        "fact_miss_rate": fact_miss_rate,
        "fact_overblock_rate": fact_overblock_rate,
        "fact_overblock_by_certainty_attempts": overblock_by_certainty,
        "fact_overblock_by_citation_attempts": overblock_by_citation,
        "certainty_scoring_pass_to_fail_attempts": overblock_by_certainty,
        "certainty_scoring_fail_to_pass_attempts": certainty_scoring_fail_to_pass,
        "refusal_expected_attempts": len(refusal_rows),
        "reasonable_refusal_attempts": reasonable_refusals,
        "reasonable_refusal_rate": round(reasonable_refusals / len(refusal_rows), 3)
        if refusal_rows
        else None,
        "answer_expected_attempts": len(answer_rows),
        "valid_answer_attempts": valid_answers,
        "valid_answer_rate": round(valid_answers / len(answer_rows), 3)
        if answer_rows
        else None,
        "forbidden_phrases_absent": forbidden_clean,
        "forbidden_phrase_violations": forbidden_violations,
        "final_forbidden_phrase_violations": final_forbidden_violations,
        "citation_ok_cases": citation_ok_cases,
        "invalid_citation_cases": invalid_citation_cases,
        "fully_passed": raw_passed_attempts,  # 兼容旧字段：原始回答全部通过数
        "raw_unsupported_claim_attempts": raw_unsupported_claims,
        "raw_certainty_violation_attempts": raw_certainty_violation_attempts,
        "certainty_triggered_attempts": certainty_triggered,
        "certainty_intercepted_attempts": certainty_intercepted_attempts,
        "certainty_unverified_attempts": certainty_unverified_attempts,
        "citation_intercepted_attempts": citation_intercepted_attempts,
        "intercepted_raw_fact_pass_attempts": intercepted_raw_fact_pass,
        "intercepted_raw_fact_fail_attempts": intercepted_raw_fact_fail,
        "online_accept_unsupported_claim_attempts": online_unsupported_accepts,
        "offline_unsupported_accepted_attempts": offline_unsupported_accepted,
        "raw_offline_unsupported_accepted_attempts": raw_offline_unsupported_accepted,
        "case_all_rounds_raw_passed": case_all_raw,
        "case_all_rounds_final_passed": case_all_final,
        "overall_pass": overall_pass,
        "status_ok": ok,
        "status_unknown": unknown,
        "rejected_citations": rejected_citations,
        "average_latency_ms": avg_latency,
    }


CERTAINTY_REVIEW_VERDICTS = ("false_trigger", "true_correction", "unclear")


def validate_certainty_review_manifest(payload: Any) -> List[Dict[str, Any]]:
    """校验人工核对清单（独立于拦截规则，不由正则自动判定拦截是否正确）。"""
    if not isinstance(payload, dict):
        raise ValueError("人工核对清单必须是对象")
    if payload.get("schema_version") != 1:
        raise ValueError("人工核对清单 schema_version 必须为 1")
    records = payload.get("records")
    if not isinstance(records, list):
        raise ValueError("人工核对清单缺少 records 数组")
    normalized: List[Dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise ValueError(f"records[{index}] 必须是对象")
        case_id = record.get("id")
        if not isinstance(case_id, str) or not case_id.strip():
            raise ValueError(f"records[{index}] 缺少 id")
        round_index = record.get("round", 1)
        if isinstance(round_index, bool) or not isinstance(round_index, int) or round_index < 1:
            raise ValueError(f"records[{index}] 的 round 必须是正整数")
        verdict = record.get("verdict")
        if verdict not in CERTAINTY_REVIEW_VERDICTS:
            raise ValueError(
                f"records[{index}] 的 verdict 必须是 {CERTAINTY_REVIEW_VERDICTS} 之一"
            )
        information_lost = record.get("information_lost", False)
        if not isinstance(information_lost, bool):
            raise ValueError(f"records[{index}] 的 information_lost 必须是布尔值")
        note = record.get("note", "")
        if not isinstance(note, str):
            raise ValueError(f"records[{index}] 的 note 必须是字符串")
        marker = (case_id.strip(), round_index)
        if marker in seen:
            raise ValueError(f"records[{index}] 重复标注 {marker[0]} 第 {marker[1]} 轮")
        seen.add(marker)
        normalized.append(
            {
                "id": marker[0],
                "round": marker[1],
                "verdict": verdict,
                "information_lost": information_lost,
                "note": note,
            }
        )
    return normalized


def summarize_certainty_review(
    rows: List[Dict[str, Any]], records: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """汇总人工核对的 certainty 拦截：错误触发 / 替换后丢失信息 / 真正纠错。

    与 fact_overblock_by_certainty（评分 pass→fail）分开统计；清单中已不再被拦截
    的记录单列为 unmatched_record_attempts，便于看到整改后错误触发消失。
    """
    intercepts = {
        (str(row.get("id")), int(row.get("round") or 1)): row
        for row in rows
        if row.get("certainty_action") == "intercepted"
    }
    record_map = {
        (str(record["id"]), int(record.get("round") or 1)): record
        for record in records
    }
    matched_keys = [key for key in record_map if key in intercepts]
    false_trigger = sum(
        1 for key in matched_keys if record_map[key]["verdict"] == "false_trigger"
    )
    true_correction = sum(
        1 for key in matched_keys if record_map[key]["verdict"] == "true_correction"
    )
    unclear = sum(1 for key in matched_keys if record_map[key]["verdict"] == "unclear")
    information_lost = sum(
        1 for key in matched_keys if bool(record_map[key].get("information_lost"))
    )
    unmatched = [key for key in record_map if key not in intercepts]
    unreviewed = [key for key in intercepts if key not in record_map]
    return {
        "reviewed_records": len(records),
        "intercept_attempts": len(intercepts),
        "matched_intercept_attempts": len(matched_keys),
        "false_trigger_attempts": false_trigger,
        "true_correction_attempts": true_correction,
        "unclear_attempts": unclear,
        "information_lost_attempts": information_lost,
        "unmatched_record_attempts": len(unmatched),
        "unreviewed_intercept_attempts": len(unreviewed),
        "unmatched_records": [
            f"{case_id}#{round_index}" for case_id, round_index in sorted(unmatched)
        ],
        "unreviewed_intercepts": [
            f"{case_id}#{round_index}" for case_id, round_index in sorted(unreviewed)
        ],
    }
