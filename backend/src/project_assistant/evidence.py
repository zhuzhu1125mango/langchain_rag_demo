"""M2-04 证据选择（离线、无外部依赖）。

边界：
- 证据对象只来自用户在前端勾选的脱敏证据；服务端再次做白名单清洗与限额校验；
- 不接受客户端指定服务器文件路径，也不按 locator/report_id 打开任何文件；
- 仅保留白名单标量字段；未知字段丢弃；非法 ID/超长/嵌套值直接拒绝（400）。
- 真实报告中的运行证据（版本提交、容器状态、测试结果等）字段必须完整保留，
  否则模型缺少事实依据；服务清单列表转换为有限标量摘要，不放开任意嵌套对象。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional

MAX_EVIDENCE_ITEMS = 20
MAX_EVIDENCE_JSON_BYTES = 32 * 1024
MAX_EVIDENCE_ID_LENGTH = 64
EVIDENCE_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,63}$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
MAX_SERVICE_ITEMS = 20
MAX_SERVICE_ITEM_CHARS = 80

# 字段白名单：顺序固定，输出稳定；其余未知字段一律丢弃，不进入提示词。
TEXT_FIELD_LIMITS: Dict[str, int] = {
    "kind": 40,
    "locator": 240,
    "key": 120,
    "environment": 60,
    "commit": 120,
    "observed_at": 80,
    "run_id": 120,
    "record_id": 120,
    "status": 40,
    "topic": 120,
    "statement": 500,
    "source": 120,
    "summary": 500,
    "location": 80,
    "target": 200,
    "project": 120,
    # 运行证据（M2-05 真实报告复核补齐）：版本/容器/测试结论缺少这些字段会丢失事实
    "source_head": 120,
    "image_commit": 120,
    "current_head": 120,
    "mode": 40,
    "unit": 40,
    "integration": 40,
    "services": 300,
}
NUMERIC_FIELDS = {"http_code", "curl_exit", "running"}
BOOLEAN_FIELDS = {"synthetic", "active", "historical"}
VALUE_MAX_TEXT = 300
ALLOWED_FIELDS = (
    "id",
    *TEXT_FIELD_LIMITS.keys(),
    "value",
    *sorted(NUMERIC_FIELDS),
    *sorted(BOOLEAN_FIELDS),
)


class EvidenceSelectionError(ValueError):
    """证据选择非法（API 返回 400）。"""


def _clean_text(value: str) -> str:
    text = _CONTROL_RE.sub("", value)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text.strip()


def _normalize_services(value: Any, *, evidence_id: str) -> str:
    """把服务清单收敛为有限标量摘要（不保留嵌套对象/任意数组）。"""
    if isinstance(value, str):
        cleaned = _clean_text(value)
        if len(cleaned) > TEXT_FIELD_LIMITS["services"]:
            raise EvidenceSelectionError(
                f"证据 {evidence_id} 的 services 超过 {TEXT_FIELD_LIMITS['services']} 字符上限"
            )
        return cleaned
    if isinstance(value, list):
        if len(value) > MAX_SERVICE_ITEMS:
            raise EvidenceSelectionError(
                f"证据 {evidence_id} 的 services 最多 {MAX_SERVICE_ITEMS} 项"
            )
        names: List[str] = []
        for raw_name in value:
            if not isinstance(raw_name, str):
                raise EvidenceSelectionError(
                    f"证据 {evidence_id} 的 services 只允许字符串数组"
                )
            name = _clean_text(raw_name)
            if not name:
                continue
            if len(name) > MAX_SERVICE_ITEM_CHARS:
                raise EvidenceSelectionError(
                    f"证据 {evidence_id} 的 services 单项超过 {MAX_SERVICE_ITEM_CHARS} 字符上限"
                )
            names.append(name)
        summary = "、".join(names) if names else "无"
        if len(summary) > TEXT_FIELD_LIMITS["services"]:
            raise EvidenceSelectionError(
                f"证据 {evidence_id} 的 services 摘要超过 {TEXT_FIELD_LIMITS['services']} 字符上限"
            )
        return summary
    raise EvidenceSelectionError(
        f"证据 {evidence_id} 的 services 只允许字符串或字符串数组摘要"
    )


def _normalize_scalar(field: str, value: Any, *, evidence_id: str) -> Any:
    if field in NUMERIC_FIELDS:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise EvidenceSelectionError(
                f"证据 {evidence_id} 的 {field} 必须是数字"
            )
        return value
    if field in BOOLEAN_FIELDS:
        if not isinstance(value, bool):
            raise EvidenceSelectionError(
                f"证据 {evidence_id} 的 {field} 必须是布尔值"
            )
        return value
    if field == "services":
        return _normalize_services(value, evidence_id=evidence_id)
    if field == "value":
        if value is None or isinstance(value, (bool, int, float)):
            return value
        if isinstance(value, str):
            cleaned = _clean_text(value)
            if len(cleaned) > VALUE_MAX_TEXT:
                raise EvidenceSelectionError(
                    f"证据 {evidence_id} 的 value 超过 {VALUE_MAX_TEXT} 字符上限"
                )
            return cleaned
        raise EvidenceSelectionError(
            f"证据 {evidence_id} 的 value 只允许标量（字符串/数字/布尔/空）"
        )
    if not isinstance(value, str):
        raise EvidenceSelectionError(f"证据 {evidence_id} 的 {field} 必须是字符串")
    cleaned = _clean_text(value)
    limit = TEXT_FIELD_LIMITS[field]
    if len(cleaned) > limit:
        raise EvidenceSelectionError(
            f"证据 {evidence_id} 的 {field} 超过 {limit} 字符上限"
        )
    return cleaned


def normalize_evidence(raw_items: Any) -> List[Dict[str, Any]]:
    """校验并清洗证据对象数组；返回只含白名单字段的新列表。"""
    if raw_items is None:
        return []
    if not isinstance(raw_items, list):
        raise EvidenceSelectionError("evidence 必须是数组")
    if len(raw_items) > MAX_EVIDENCE_ITEMS:
        raise EvidenceSelectionError(
            f"一次最多选择 {MAX_EVIDENCE_ITEMS} 条证据（收到 {len(raw_items)} 条）"
        )

    normalized: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(raw_items):
        if not isinstance(raw, dict):
            raise EvidenceSelectionError(f"evidence[{index}] 必须是对象")
        evidence_id = raw.get("id")
        if not isinstance(evidence_id, str) or not evidence_id.strip():
            raise EvidenceSelectionError(f"evidence[{index}] 缺少证据 id")
        evidence_id = _clean_text(evidence_id)
        if not EVIDENCE_ID_RE.match(evidence_id):
            raise EvidenceSelectionError(
                f"evidence[{index}] 的 id 非法：需以字母开头，仅含字母/数字/._:-，长度不超过 {MAX_EVIDENCE_ID_LENGTH}"
            )
        if evidence_id in seen_ids:
            raise EvidenceSelectionError(f"证据 id 重复：{evidence_id}")
        seen_ids.add(evidence_id)

        item: Dict[str, Any] = {"id": evidence_id}
        for field in ALLOWED_FIELDS:
            if field == "id" or field not in raw:
                continue
            value = raw[field]
            if value is None and field != "value":
                continue
            item[field] = _normalize_scalar(field, value, evidence_id=evidence_id)
        if "kind" not in item:
            item["kind"] = "evidence"
        normalized.append(item)

    serialized = json.dumps(normalized, ensure_ascii=False)
    if len(serialized.encode("utf-8")) > MAX_EVIDENCE_JSON_BYTES:
        raise EvidenceSelectionError(
            f"证据对象总大小超过 {MAX_EVIDENCE_JSON_BYTES // 1024} KB 上限"
        )
    return normalized


def evidence_ids(evidence: Iterable[Dict[str, Any]]) -> List[str]:
    return [str(item["id"]) for item in evidence]


def select_evidence_subset(
    evidence: List[Dict[str, Any]], requested_ids: Optional[Any]
) -> List[Dict[str, Any]]:
    """在会话已选证据内选择子集；未传=None 表示全部；传 [] 表示本轮不使用证据。"""
    if requested_ids is None:
        return list(evidence)
    if not isinstance(requested_ids, list):
        raise EvidenceSelectionError("evidence_ids 必须是数组")
    by_id = {str(item["id"]): item for item in evidence}
    selected: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for raw_id in requested_ids:
        if not isinstance(raw_id, str) or not raw_id.strip():
            raise EvidenceSelectionError("evidence_ids 中存在非法 ID")
        evidence_id = raw_id.strip()
        if evidence_id not in by_id:
            raise EvidenceSelectionError(
                f"证据 ID 不在当前会话已选证据中：{evidence_id}"
            )
        if evidence_id in seen:
            continue
        seen.add(evidence_id)
        selected.append(by_id[evidence_id])
    return selected


def collect_report_evidence(report: Dict[str, Any]) -> List[Dict[str, Any]]:
    """从只读报告中汇总脱敏证据并清洗（供评测脚本/测试使用，不读取外部文件）。"""
    if not isinstance(report, dict):
        raise EvidenceSelectionError("report 必须是对象")
    raw: List[Any] = []
    if isinstance(report.get("evidence"), list):
        raw.extend(report["evidence"])
    for group_key in ("config_checks", "runtime_checks", "handoff_checks"):
        container = report.get(group_key)
        if isinstance(container, dict) and isinstance(container.get("evidence"), list):
            raw.extend(container["evidence"])
    # 报告内证据数组可能为空；先按 ID 去重再交给 normalize 校验
    unique: List[Any] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        evidence_id = item.get("id")
        if isinstance(evidence_id, str) and evidence_id in seen:
            continue
        if isinstance(evidence_id, str):
            seen.add(evidence_id)
        unique.append(item)
    return normalize_evidence(unique)
