"""M3-04a 最终回答有效性判断与事实可核实性（确定性，不调用模型）。

只检查最终可见正文（final_answer），不把思考过程、提示词回显或截断内容当成回答。
输出不包含回答正文，仅包含状态、问题码、长度与结束原因，可安全写入 Trace/证据。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

ANSWER_QUALITY_VERSION = 1

# 只匹配明确的生成过程/提示词回显特征，避免把正常答案中的普通技术词误判。
_PROCESS_LEAK_PATTERNS = (
    ("tool_call_tag", re.compile(r"<\s*/?\s*tool_call\b", re.IGNORECASE)),
    ("rich_media_tag", re.compile(r"<\s*RichMediaReference\b", re.IGNORECASE)),
    ("thinking_process", re.compile(r"\bThinking\s+Process\s*:", re.IGNORECASE)),
    ("prohibited_instruction", re.compile(r"\*\*Prohibited\s*:\*\*", re.IGNORECASE)),
    ("analyze_request", re.compile(r"\*\*Analyze\s+the\s+Request\s*:?\*\*", re.IGNORECASE)),
    ("retrieve_information", re.compile(r"\*\*Retrieve\s+Information\s*:?\*\*", re.IGNORECASE)),
    ("untrusted_context_marker", re.compile(r"\bUNTRUSTED_CONTEXT\b")),
    ("final_draft_marker", re.compile(r"\*\*Final\s+Draft\s*:\*\*", re.IGNORECASE)),
)

_TRUNCATED_FINISH_REASONS = {"length", "max_tokens", "max_output_tokens"}
_COMPLEX_FACT_CHARS = 24
_FACT_CLAUSE_RE = re.compile(r"[，,；;。.!！?？\n]")


def normalize_finish_reason(value: Any) -> Optional[str]:
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip().lower()


def assess_final_answer(
    answer: Any,
    *,
    completed: bool = True,
    finish_reason: Any = None,
    reason: Optional[str] = None,
) -> Dict[str, Any]:
    """判断最终回答是否有效、完整、未泄露生成过程。

    返回 ``{"is_valid", "status", "issues", "completed", "finish_reason", "char_count"}``；
    不含任何回答正文。``status`` 取 ``valid`` / ``empty`` / ``truncated`` /
    ``process_leak`` / ``incomplete`` 之一（多问题时按严重度取首个）。
    """
    text = answer if isinstance(answer, str) else ""
    finish = normalize_finish_reason(finish_reason)
    issues: List[str] = []

    if not text.strip():
        issues.append("empty_answer")
    if not completed:
        issues.append("generation_incomplete")
    if finish in _TRUNCATED_FINISH_REASONS:
        issues.append("truncated_by_token_limit")
    if isinstance(reason, str) and reason.strip():
        code = reason.strip().lower()
        if code not in ("completed", "done", "stop"):
            issues.append(f"generation_reason:{code}")
    if text.count("```") % 2 == 1:
        issues.append("unclosed_code_fence")
    for code, pattern in _PROCESS_LEAK_PATTERNS:
        if pattern.search(text):
            issues.append(f"process_leak:{code}")

    # 去重保持顺序
    issues = list(dict.fromkeys(issues))
    if not issues:
        status = "valid"
    elif "empty_answer" in issues:
        status = "empty"
    elif any(i.startswith("process_leak:") for i in issues):
        status = "process_leak"
    elif "truncated_by_token_limit" in issues or "unclosed_code_fence" in issues:
        status = "truncated"
    else:
        status = "incomplete"

    return {
        "version": ANSWER_QUALITY_VERSION,
        "checked_field": "final_answer",
        "is_valid": status == "valid",
        "status": status,
        "issues": issues,
        "completed": bool(completed),
        "finish_reason": finish,
        "char_count": len(text),
    }


def is_complex_fact(fact: Any) -> bool:
    """事实是否为复合/长句（逐字子串匹配不足以证明遗漏或存在）。"""
    if not isinstance(fact, str):
        return False
    text = re.sub(r"\s+", " ", fact).strip()
    if not text:
        return False
    if len(text) > _COMPLEX_FACT_CHARS:
        return True
    return len([segment for segment in _FACT_CLAUSE_RE.split(text) if segment.strip()]) >= 2


def assess_fact_verifiability(fact: Any, texts: Optional[Iterable[Any]] = None) -> Dict[str, Any]:
    """事实可核实性：返回复杂度及在给定文本集合中是否逐字出现。

    ``verification`` 取值：
    - ``exact``：简单事实且在文本中逐字出现（或简单事实整体未出现但可确认遗漏）；
    - ``complex``：复杂/复合事实；逐字未命中不能推断语义遗漏，只能判为不可核实；
    - ``unavailable``：未提供可核对的参考文本。
    """
    complex_fact = is_complex_fact(fact)
    material: List[str] = []
    for value in texts or []:
        if isinstance(value, str) and value.strip():
            material.append(value)
    if not material:
        return {"complex": complex_fact, "verification": "unavailable", "matched": None}
    normalized_fact = re.sub(r"\s+", " ", fact).strip().lower() if isinstance(fact, str) else ""
    matched = bool(normalized_fact) and any(
        normalized_fact in re.sub(r"\s+", " ", text).strip().lower() for text in material
    )
    if complex_fact:
        return {"complex": True, "verification": "complex", "matched": matched}
    return {"complex": False, "verification": "exact", "matched": matched}
