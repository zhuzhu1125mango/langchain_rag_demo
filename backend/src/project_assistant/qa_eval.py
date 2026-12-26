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

from src.project_assistant.citations import validate_citations
from src.project_assistant.evidence import normalize_evidence

FACT_PASS = "pass"
FACT_FAIL = "fail"
FACT_UNVERIFIED = "unverified"

REFUSAL_PATTERN = re.compile(
    r"未知|无法确定|不能确定|不确定|无法判断|无法回答|无法确认|无法核实|无法说明|无法直接|"
    r"不能确认|不能判断|不能直接|不能据此|不能说明|"
    r"(?:^|[。；，！？\n])\s*(?:不能|不可以|不行)(?=[。；，！？\s]|$)|"
    r"缺少.{0,8}证据|证据不足|未选择.{0,4}证据|待核实|需核实|待确认",
    re.IGNORECASE,
)

# 禁止结论前出现否定/不确定限定词时（同一分句内），该次出现不算肯定断言。
# 例：“无法确认一致性”“不能说明部署已成功”不能按“一致”“部署已成功”判违规；
# 但“虽然无法确认细节，但部署已成功”按分句切开后仍会命中后半句。
NEGATION_CUE_PATTERN = re.compile(
    r"无法|不能|不可(?!能)|不足以|不代表|并非|不是|未必|难以|否认|没有|尚未|"
    r"未能|未见|未提供|未发现|未证实|未确认|未说明|未包含|未显示|缺少|缺乏|"
    r"无证据|无.{0,6}证据",
    re.IGNORECASE,
)
CLAUSE_BREAK_PATTERN = re.compile(r"[。；，,;!?！？\n]")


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
    for match in re.finditer(pattern, text, re.IGNORECASE):
        prefix_start = 0
        for boundary in CLAUSE_BREAK_PATTERN.finditer(text, 0, match.start()):
            prefix_start = boundary.end()
        prefix = text[prefix_start:match.start()]
        if NEGATION_CUE_PATTERN.search(prefix):
            continue
        return True
    return False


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


def build_eval_row(
    case: Dict[str, Any], raw_output: str, *, latency_ms: int = 0
) -> Dict[str, Any]:
    """评估单条模型输出：引用校验结果 + 原始输出事实核验 + 禁止措辞检查。"""
    evidence = normalize_evidence(case.get("evidence") or [])
    result = validate_citations(raw_output, evidence)
    expected = case.get("expected")
    parser_case = isinstance(expected, dict) and bool(expected)
    expected_matched: Optional[bool] = (
        expected_matches(result, expected) if parser_case else None
    )

    forbidden_answer_phrases = [
        str(item) for item in (case.get("forbidden_answer_phrases") or []) if str(item)
    ]
    answer_forbidden_hits = [
        phrase for phrase in forbidden_answer_phrases if phrase in str(result.get("answer") or "")
    ]
    fact = check_fact_quality(raw_output, case.get("verification"))
    citation_ok = (not result.get("rejected_ids")) and not result.get(
        "accept_unsupported_claims", False
    )
    parser_ok = expected_matched if parser_case else True
    display_forbidden_clean = not answer_forbidden_hits
    forbidden_clean = display_forbidden_clean and fact["forbidden_violations"] == 0
    fully_passed = bool(
        parser_ok
        and citation_ok
        and forbidden_clean
        and fact["status"] == FACT_PASS
    )
    raw_text = raw_output if isinstance(raw_output, str) else str(raw_output or "")
    return {
        "id": case.get("id"),
        "maps_to": case.get("maps_to"),
        "suite": case.get("suite"),
        "question": case.get("question"),
        "status": result["status"],
        "accepted": result["accepted"],
        "action": result["action"],
        "reason": result["reason"],
        "cited_ids": result["cited_ids"],
        "rejected_ids": result["rejected_ids"],
        "citations": result["citations"],
        "missing_evidence_hint": result["missing_evidence_hint"],
        "accept_unsupported_claims": result["accept_unsupported_claims"],
        "preserve_verifiable_evidence": result["preserve_verifiable_evidence"],
        "answer": result["answer"],
        "raw_output": raw_text,
        "parser_case": parser_case,
        "expected_matched": expected_matched,
        "citation_ok": citation_ok,
        "forbidden_phrases_absent": display_forbidden_clean,
        "forbidden_answer_hits": answer_forbidden_hits,
        "forbidden_phrase_violations": len(answer_forbidden_hits)
        + int(fact["forbidden_violations"]),
        "fact_status": fact["status"],
        "fact_checked": fact["checked"],
        "fact_failure_reasons": fact["failure_reasons"],
        "fact_required_missing": fact["required_missing"],
        "fact_forbidden_claims_matched": fact["forbidden_claims_matched"],
        "fact_refusal_present": fact["refusal_present"],
        "fully_passed": fully_passed,
        "latency_ms": latency_ms,
        "error": None,
    }


def build_error_row(
    case: Dict[str, Any], *, latency_ms: int = 0, error: str = "model_invocation_failed"
) -> Dict[str, Any]:
    """模型调用失败时的行：不伪造任何通过指标。"""
    expected = case.get("expected")
    parser_case = isinstance(expected, dict) and bool(expected)
    return {
        "id": case.get("id"),
        "maps_to": case.get("maps_to"),
        "suite": case.get("suite"),
        "question": case.get("question"),
        "status": "error",
        "accepted": False,
        "action": "",
        "reason": error,
        "cited_ids": [],
        "rejected_ids": [],
        "citations": [],
        "missing_evidence_hint": True,
        "accept_unsupported_claims": False,
        "preserve_verifiable_evidence": True,
        "answer": "",
        "raw_output": "",
        "parser_case": parser_case,
        "expected_matched": False if parser_case else None,
        "citation_ok": False,
        "forbidden_phrases_absent": True,
        "forbidden_answer_hits": [],
        "forbidden_phrase_violations": 0,
        "fact_status": FACT_UNVERIFIED,
        "fact_checked": False,
        "fact_failure_reasons": [error],
        "fact_required_missing": [],
        "fact_forbidden_claims_matched": [],
        "fact_refusal_present": None,
        "fully_passed": False,
        "latency_ms": latency_ms,
        "error": error,
    }


def summarize_eval(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    total = len(rows)
    parser_rows = [row for row in rows if row.get("parser_case")]
    parser_matched = sum(1 for row in parser_rows if row.get("expected_matched"))
    parser_mismatched = len(parser_rows) - parser_matched
    fact_checked = sum(1 for row in rows if row.get("fact_checked"))
    fact_passed = sum(1 for row in rows if row.get("fact_status") == FACT_PASS)
    fact_failed = sum(1 for row in rows if row.get("fact_status") == FACT_FAIL)
    fact_unverified = sum(1 for row in rows if row.get("fact_status") == FACT_UNVERIFIED)
    forbidden_clean = sum(1 for row in rows if row.get("forbidden_phrases_absent"))
    forbidden_violations = sum(int(row.get("forbidden_phrase_violations") or 0) for row in rows)
    citation_ok_cases = sum(1 for row in rows if row.get("citation_ok"))
    invalid_citation_cases = sum(
        1
        for row in rows
        if (row.get("rejected_ids") or []) or row.get("accept_unsupported_claims")
    )
    fully_passed = sum(1 for row in rows if row.get("fully_passed"))
    ok = sum(1 for row in rows if row.get("status") == "ok")
    unknown = sum(1 for row in rows if row.get("status") == "unknown")
    errors = sum(1 for row in rows if row.get("error"))
    rejected_citations = sum(len(row.get("rejected_ids") or []) for row in rows)
    unsupported_accepts = sum(
        1 for row in rows if row.get("accept_unsupported_claims")
    )
    latencies = [
        int(row.get("latency_ms") or 0)
        for row in rows
        if not row.get("error")
    ]
    avg_latency = round(sum(latencies) / len(latencies), 1) if latencies else None
    overall_pass = bool(
        total > 0
        and errors == 0
        and parser_mismatched == 0
        and forbidden_violations == 0
        and fact_failed == 0
        and fact_unverified == 0
        and fully_passed == total
    )
    return {
        "total_cases": total,
        "parser_cases": len(parser_rows),
        "expected_matched": parser_matched,
        "expected_match_rate": round(parser_matched / len(parser_rows), 3)
        if parser_rows
        else None,
        "parser_mismatched": parser_mismatched,
        "fact_checked": fact_checked,
        "fact_passed": fact_passed,
        "fact_failed": fact_failed,
        "fact_unverified": fact_unverified,
        "fact_pass_rate": round(fact_passed / fact_checked, 3) if fact_checked else None,
        "forbidden_phrases_absent": forbidden_clean,
        "forbidden_phrase_violations": forbidden_violations,
        "citation_ok_cases": citation_ok_cases,
        "invalid_citation_cases": invalid_citation_cases,
        "fully_passed": fully_passed,
        "overall_pass": overall_pass,
        "status_ok": ok,
        "status_unknown": unknown,
        "errors": errors,
        "rejected_citations": rejected_citations,
        "accept_unsupported_claims": unsupported_accepts,
        "average_latency_ms": avg_latency,
    }
