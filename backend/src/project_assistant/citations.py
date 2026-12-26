"""M2-04 服务端引用校验（纯函数，离线）。

规则：
- 模型回答只允许用 [E1] / 【E1】 形式引用本次所选证据 ID；
- 服务端解析所有引用令牌：存在的记为有效引用并保留证据元数据；
- 不存在或未被本轮选中的 ID 记入 rejected_ids；只要出现非法引用，回答结论整体
  不展示为已核实结论，返回固定安全提示并保留可核对证据（T14）；
- 没有任何有效引用同样返回“未知”，不把无依据文本当答案展示；
- 本模块只判断引用合法性，不判断结论是否被证据支持；结论支持由
  certainty.validate_answer 统一校验并计算 accept_unsupported_claims。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from src.project_assistant.evidence import EVIDENCE_ID_RE

MAX_MODEL_OUTPUT_CHARS = 6000
_ABSOLUTE_MAX = 20000
_BRACKET_RE = re.compile(r"[\[【]([^\[\]【】\n]{1,180})[\]】]")
_SPLIT_RE = re.compile(r"[,，、;；\s]+")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_CITATION_FIELDS = (
    "id",
    "kind",
    "locator",
    "key",
    "value",
    "environment",
    "observed_at",
    "record_id",
    "statement",
    "source_head",
    "image_commit",
    "current_head",
    "mode",
    "running",
    "services",
    "unit",
    "integration",
    "synthetic",
)

ACTION_ANSWER = "answer_with_citations"
ACTION_REJECT = "reject_unsupported_claim_and_preserve_verified_evidence"


def extract_citation_ids(text: str) -> List[str]:
    """按出现顺序提取唯一引用 ID；只接受匹配证据 ID 规则的括号令牌。"""
    if not isinstance(text, str) or not text:
        return []
    found: List[str] = []
    for match in _BRACKET_RE.finditer(text):
        inner = match.group(1).strip()
        if not inner:
            continue
        parts = [part.strip() for part in _SPLIT_RE.split(inner) if part.strip()]
        if not parts or not all(EVIDENCE_ID_RE.match(part) for part in parts):
            continue
        for part in parts:
            if part not in found:
                found.append(part)
    return found


def _clean_answer(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    text = _CONTROL_RE.sub("", raw)
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) > MAX_MODEL_OUTPUT_CHARS:
        text = text[:MAX_MODEL_OUTPUT_CHARS] + "\n…（回答过长已截断）"
    return text


def _citation_entry(item: Dict[str, Any]) -> Dict[str, Any]:
    entry: Dict[str, Any] = {}
    for field in _CITATION_FIELDS:
        if field in item and item[field] is not None:
            entry[field] = item[field]
    entry.setdefault("kind", "evidence")
    return entry


def validate_citations(
    raw_answer: Optional[str], evidence: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """校验模型输出中的引用 ID，返回可直接展示/入库的结果对象。"""
    evidence_list = list(evidence or [])
    by_id: Dict[str, Dict[str, Any]] = {
        str(item.get("id")): item for item in evidence_list if isinstance(item, dict)
    }
    cleaned = _clean_answer(raw_answer)
    # 极长输出先截断再解析，避免正则回溯与超大响应进入下一环节
    if len(cleaned) > _ABSOLUTE_MAX:
        cleaned = cleaned[:_ABSOLUTE_MAX]

    all_ids = extract_citation_ids(cleaned)
    accepted_ids = [cid for cid in all_ids if cid in by_id]
    rejected_ids = [cid for cid in all_ids if cid not in by_id]
    citations = [_citation_entry(by_id[cid]) for cid in accepted_ids]

    base: Dict[str, Any] = {
        "evidence": evidence_list,
        "cited_ids": accepted_ids,
        "rejected_ids": rejected_ids,
        "citations": citations,
        "preserve_verifiable_evidence": True,
    }

    if not evidence_list:
        rejected_text = (
            f"（检测到非法引用 ID：{', '.join(rejected_ids[:5])}）"
            if rejected_ids
            else ""
        )
        return {
            **base,
            "status": "unknown",
            "accepted": False,
            "action": ACTION_REJECT,
            "answer": f"未知：未选择可核对的证据对象，无法回答{rejected_text}。",
            "missing_evidence_hint": True,
            "reason": "no_selected_evidence",
        }

    if rejected_ids:
        shown = ", ".join(rejected_ids[:5])
        extra = f" 等 {len(rejected_ids)} 个" if len(rejected_ids) > 5 else ""
        valid_note = (
            f"已保留可核对的引用：{', '.join(accepted_ids)}。"
            if accepted_ids
            else "没有可核对的有效引用。"
        )
        return {
            **base,
            "status": "unknown",
            "accepted": False,
            "action": ACTION_REJECT,
            "answer": (
                f"未知：模型回答引用了未选中或不存在的证据 ID（{shown}{extra}），"
                f"已拒绝该结论。{valid_note}请核对已选证据或补充缺失证据后重试。"
            ),
            "missing_evidence_hint": True,
            "reason": "unknown_evidence_id",
        }

    if not accepted_ids:
        return {
            **base,
            "status": "unknown",
            "accepted": False,
            "action": ACTION_REJECT,
            "answer": "未知：已选证据不足以支持可核对的有效引用，已拒绝无依据结论。请查看已选证据或补充证据后重试。",
            "missing_evidence_hint": True,
            "reason": "no_citation",
        }

    return {
        **base,
        "status": "ok",
        "accepted": True,
        "action": ACTION_ANSWER,
        "answer": cleaned,
        "missing_evidence_hint": False,
        "reason": None,
    }
