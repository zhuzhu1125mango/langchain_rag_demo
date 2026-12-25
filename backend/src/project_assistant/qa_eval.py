"""M2-04 回答质量验收集纯函数（离线，供确定性测试与真实模型评测脚本共用）。"""

from __future__ import annotations

from typing import Any, Dict, List

from src.project_assistant.citations import validate_citations
from src.project_assistant.evidence import normalize_evidence


def expected_matches(result: Dict[str, Any], expected: Dict[str, Any]) -> bool:
    """逐项比对验收集 expected：事实/状态/引用/缺失提示/证据数量。"""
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
    """用服务端引用校验评估单条模型输出，返回可写入报告的行。"""
    evidence = normalize_evidence(case.get("evidence") or [])
    result = validate_citations(raw_output, evidence)
    expected = case.get("expected") or {}
    forbidden_ok = all(
        phrase not in str(result.get("answer") or "")
        for phrase in case.get("forbidden_answer_phrases") or []
    )
    return {
        "id": case.get("id"),
        "maps_to": case.get("maps_to"),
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
        "expected_matched": expected_matches(result, expected),
        "forbidden_phrases_absent": forbidden_ok,
        "latency_ms": latency_ms,
        "error": None,
    }


def summarize_eval(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    total = len(rows)
    matched = sum(1 for row in rows if row.get("expected_matched"))
    forb_ok = sum(1 for row in rows if row.get("forbidden_phrases_absent"))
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
    return {
        "total_cases": total,
        "expected_matched": matched,
        "expected_match_rate": round(matched / total, 3) if total else None,
        "forbidden_phrases_absent": forb_ok,
        "status_ok": ok,
        "status_unknown": unknown,
        "errors": errors,
        "rejected_citations": rejected_citations,
        "accept_unsupported_claims": unsupported_accepts,
        "average_latency_ms": avg_latency,
    }
