"""M2-02a 交接记录核对：按项目/事项关联历史结论、复核证据与撤销说明。

输入只接受维护者提供的脱敏交接记录 JSON（``schema_version=1``），不读取原仓库
文档、不访问网络、不启动服务。

规则：
- 按 ``project + topic`` 分组，不同项目的同名事项不串用；
- 只有明确引用前次判断的复核记录（``supersedes`` 指向同组记录）才优先采纳为当前结论，
  并同时引用新旧两份证据（``cite_both``）；
- 仅发现两段说法不同且无法证明替代关系时，保留双方（``current=None``、
  ``current_required_action="unknown"``），交给维护者判断，不擅自把旧建议列为当前必做；
- 引用目标缺失、跨项目/跨事项引用、循环引用、时间非法均为 ``unknown``；
- 状态只用 ``ok / issue / unknown / skipped``，每项附理由、证据定位与下一步。
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

MAX_RECORDS_BYTES = 64 * 1024

_ADJUDICATION_PRIORITY = ("撤销", "推翻", "作废", "撤回", "更正", "修正", "确认", "维持")
_REVOKE_WORDS = {"撤销", "推翻", "作废", "撤回"}
_CONFIRM_WORDS = {"确认", "维持"}
_ACTION_PREFIXES = (
    "当前应该",
    "当前应",
    "当前需要",
    "应该",
    "应",
    "需要",
    "必须",
    "请",
    "建议",
)


class HandoffCheckError(Exception):
    """交接记录核对输入或工具错误（如路径不是 JSON、格式非法）。"""


class HandoffRecordError(HandoffCheckError):
    """交接记录格式或字段类型不合法。"""


def _clean_str(value: Any, limit: int = 400) -> Optional[str]:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned[:limit] if cleaned else None


def _load_json(source: Any) -> Tuple[Dict[str, Any], str]:
    if isinstance(source, (str, Path)):
        path = Path(source).expanduser()
        if path.suffix.lower() != ".json":
            raise HandoffRecordError("交接记录必须是脱敏 JSON 文件，不能读取 .env 等环境文件")
        if not path.exists() or not path.is_file():
            raise HandoffRecordError("交接记录不存在或不是文件")
        if path.stat().st_size > MAX_RECORDS_BYTES:
            raise HandoffRecordError("交接记录过大（上限 64 KB），请只提供脱敏摘要")
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HandoffRecordError(f"交接记录读取/解析失败: {type(exc).__name__}") from exc
        source_name = path.name
    elif isinstance(source, Mapping):
        payload = dict(source)
        source_name = "handoff_records.json"
    else:
        raise HandoffRecordError("交接记录必须是 JSON 文件路径或字典")
    if not isinstance(payload, dict):
        raise HandoffRecordError("交接记录顶层必须是对象")
    if payload.get("schema_version") != 1:
        raise HandoffRecordError("交接记录 schema_version 必须为 1")
    return payload, source_name


def _date_text(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    return value[:10]


def _date_valid(value: Optional[str]) -> bool:
    if not value:
        return True  # 未提供日期不单独判错；需要比较日期时另行检查
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _as_str_list(value: Any) -> List[str]:
    if isinstance(value, str):
        cleaned = _clean_str(value)
        return [cleaned] if cleaned else []
    if isinstance(value, list):
        out: List[str] = []
        for item in value:
            cleaned = _clean_str(item)
            if cleaned and cleaned not in out:
                out.append(cleaned)
        return out
    return []


def load_handoff_records(source: Any) -> Dict[str, Any]:
    """读取/校验脱敏交接记录 JSON，只保留核对所需字段（忽略未知/敏感字段）。"""
    payload, source_name = _load_json(source)
    records_raw = payload.get("records")
    if not isinstance(records_raw, list):
        raise HandoffRecordError("交接记录缺少 records 列表")
    default_project = _clean_str(payload.get("project"), 120) or "current"
    synthetic_raw = payload.get("synthetic")
    records: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(records_raw[:200]):
        if not isinstance(raw, Mapping):
            raise HandoffRecordError(f"交接记录 records[{index}] 必须是对象")
        record_id = _clean_str(raw.get("id"), 120)
        topic = _clean_str(raw.get("topic"), 160)
        statement = _clean_str(raw.get("statement"), 400)
        if not record_id:
            raise HandoffRecordError(f"交接记录 records[{index}] 缺少 id")
        if not topic:
            raise HandoffRecordError(f"交接记录 {record_id} 缺少 topic")
        if not statement:
            raise HandoffRecordError(f"交接记录 {record_id} 缺少 statement")
        if record_id in seen_ids:
            raise HandoffRecordError(f"交接记录 id 重复: {record_id}")
        seen_ids.add(record_id)
        observed_at = _clean_str(raw.get("observed_at"), 80)
        records.append(
            {
                "index": index,
                "id": record_id,
                "project": _clean_str(raw.get("project"), 120) or default_project,
                "topic": topic,
                "statement": statement,
                "observed_at": observed_at,
                "observed_at_valid": _date_valid(observed_at),
                "status": (_clean_str(raw.get("status"), 40) or "").lower() or None,
                "supersedes": _as_str_list(raw.get("supersedes")),
                "evidence": _as_str_list(raw.get("evidence")),
            }
        )
    return {
        "schema_version": 1,
        "fixture": _clean_str(payload.get("fixture"), 120),
        "project": _clean_str(payload.get("project"), 120),
        "synthetic": synthetic_raw if isinstance(synthetic_raw, bool) else False,
        "records": records,
        "source_name": source_name,
    }


def _adjudication(statement: str) -> Optional[str]:
    for word in _ADJUDICATION_PRIORITY:
        if word in statement:
            return word
    return None


def _action_verb(statement: str) -> Optional[str]:
    text = statement.strip()
    for prefix in _ACTION_PREFIXES:
        if text.startswith(prefix):
            text = text[len(prefix):].lstrip(" ：:，,")
            break
    chinese = re.match(r"[\u4e00-\u9fff]{2}", text)
    if chinese:
        return chinese.group(0)
    english = re.match(r"[A-Za-z_][A-Za-z0-9_-]*", text)
    if english:
        return english.group(0)
    return None


def _add_evidence(
    evidence: List[Dict[str, Any]],
    check_id: str,
    record: Dict[str, Any],
) -> List[str]:
    """为一条记录生成证据条目；返回证据 ID 列表（evidence 字段可含多个定位）。"""
    locators = record.get("evidence") or [f"handoff_records#/records/{record['index']}"]
    ids: List[str] = []
    for locator in locators:
        prefix = f"E-{check_id}-"
        next_num = sum(1 for item in evidence if item["id"].startswith(prefix)) + 1
        eid = f"{prefix}{next_num}"
        evidence.append(
            {
                "id": eid,
                "kind": "handoff_record",
                "record_id": record["id"],
                "project": record["project"],
                "topic": record["topic"],
                "observed_at": record.get("observed_at"),
                "status": record.get("status"),
                "statement": record.get("statement"),
                "locator": locator,
            }
        )
        ids.append(eid)
    return ids


def _brief(record: Dict[str, Any], evidence_ids: List[str]) -> Dict[str, Any]:
    return {
        "id": record["id"],
        "project": record["project"],
        "topic": record["topic"],
        "observed_at": record.get("observed_at"),
        "status": record.get("status"),
        "statement": record.get("statement"),
        "evidence": list(record.get("evidence") or []),
        "evidence_ids": evidence_ids,
    }


def _empty_facts() -> Dict[str, Any]:
    return {
        "old_advice": None,
        "new_adjudication": None,
        "current_required_action": "unknown",
        "cite_both": False,
    }


def _empty_version() -> Dict[str, Any]:
    return {"old_record_date": None, "new_record_date": None}


def _unresolved_check(
    check_id: str,
    project: str,
    topic: str,
    records: List[Dict[str, Any]],
    evidence: List[Dict[str, Any]],
    *,
    reason: str,
    next_step: str,
    old_record: Optional[Dict[str, Any]] = None,
    new_record: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    facts = _empty_facts()
    facts["old_advice"] = old_record.get("statement") if old_record else None
    facts["new_adjudication"] = (
        _adjudication(new_record.get("statement") or "") if new_record else None
    )
    facts["current_required_action"] = "unknown"
    facts["cite_both"] = len(records) >= 2
    version = _empty_version()
    version["old_record_date"] = _date_text(old_record.get("observed_at")) if old_record else None
    version["new_record_date"] = _date_text(new_record.get("observed_at")) if new_record else None
    evidence_ids: List[str] = []
    briefs: List[Dict[str, Any]] = []
    for record in sorted(records, key=lambda r: str(r.get("observed_at") or "")):
        ids = _add_evidence(evidence, check_id, record)
        evidence_ids.extend(ids)
        briefs.append(_brief(record, ids))
    summary = (
        f"事项「{topic}」（项目 {project}）存在 {len(records)} 条交接记录，"
        "无法证明替代关系；保留双方，交由维护者判断，不把旧建议列为当前必做"
    )
    return {
        "id": check_id,
        "project": project,
        "topic": topic,
        "status": "unknown",
        "summary": summary,
        "reason": reason,
        "next": next_step,
        "facts": facts,
        "version": version,
        "current": None,
        "history": [],
        "candidates": briefs,
        "evidence_ids": evidence_ids,
    }


def _consistent_check(
    check_id: str,
    project: str,
    topic: str,
    records: List[Dict[str, Any]],
    evidence: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """多条说法一致的记录：取最新为当前，其余作为历史，全部引用。"""
    ordered = sorted(records, key=lambda r: (str(r.get("observed_at") or ""), r["id"]))
    current = ordered[-1]
    old = ordered[0] if len(ordered) > 1 else None
    facts = _empty_facts()
    facts["old_advice"] = old.get("statement") if old else None
    facts["new_adjudication"] = "确认" if old else None
    facts["current_required_action"] = current["statement"]
    facts["cite_both"] = old is not None
    version = _empty_version()
    version["old_record_date"] = _date_text(old.get("observed_at")) if old else None
    version["new_record_date"] = _date_text(current.get("observed_at"))
    current_ids = _add_evidence(evidence, check_id, current)
    history_briefs: List[Dict[str, Any]] = []
    evidence_ids = list(current_ids)
    for record in ordered[:-1]:
        ids = _add_evidence(evidence, check_id, record)
        evidence_ids.extend(ids)
        history_briefs.append(_brief(record, ids))
    if old is None:
        summary = (
            f"事项「{topic}」（项目 {project}）：唯一记录 {current['id']}"
            f"（{_date_text(current.get('observed_at')) or '日期未知'}），无历史复核记录"
        )
    else:
        summary = (
            f"事项「{topic}」（项目 {project}）：{len(ordered)} 条记录说法一致，"
            f"以最新记录 {current['id']}（{_date_text(current.get('observed_at')) or '日期未知'}）为准，"
            "历史记录保留并引用"
        )
    return {
        "id": check_id,
        "project": project,
        "topic": topic,
        "status": "ok",
        "summary": summary,
        "reason": None,
        "next": "",
        "facts": facts,
        "version": version,
        "current": _brief(current, current_ids),
        "history": history_briefs,
        "candidates": [],
        "evidence_ids": evidence_ids,
    }


def _evaluate_topic(
    check_id: str,
    project: str,
    topic: str,
    records: List[Dict[str, Any]],
    all_by_id: Dict[str, Dict[str, Any]],
    evidence: List[Dict[str, Any]],
    *,
    preset_reason: Optional[str] = None,
) -> Dict[str, Any]:
    if preset_reason:
        return _unresolved_check(
            check_id,
            project,
            topic,
            records,
            evidence,
            reason=preset_reason,
            next_step={
                "supersedes_target_missing": "核对 supersedes 引用是否指向存在的同项目同事项记录；无法确认替代关系时保留双方交维护者判断",
                "supersedes_scope_mismatch": "supersedes 引用跨越项目或事项，不能证明替代关系；保留双方交维护者判断",
                "supersedes_cycle": "修正循环的 supersedes 引用后重跑；无法确认替代关系时保留双方",
            }.get(preset_reason, "核对 supersedes 引用后重跑"),
        )
    records_by_id = {record["id"]: record for record in records}

    # 1) 引用目标与作用域校验
    invalid_reason: Optional[str] = None
    for record in records:
        for target_id in record.get("supersedes") or []:
            target = all_by_id.get(target_id)
            if target is None:
                invalid_reason = "supersedes_target_missing"
                break
            if target["project"] != project or target["topic"] != topic:
                invalid_reason = "supersedes_scope_mismatch"
                break
            if target_id == record["id"]:
                invalid_reason = "supersedes_cycle"
                break
        if invalid_reason:
            break
    if invalid_reason:
        return _unresolved_check(
            check_id,
            project,
            topic,
            records,
            evidence,
            reason=invalid_reason,
            next_step="核对 supersedes 引用是否指向同项目同事项的既有记录；无法确认替代关系时保留双方交维护者判断",
        )

    # 2) 循环引用检测
    for record in records:
        seen: set[str] = set()
        cursor: Optional[str] = record["id"]
        while cursor:
            if cursor in seen:
                return _unresolved_check(
                    check_id,
                    project,
                    topic,
                    records,
                    evidence,
                    reason="supersedes_cycle",
                    next_step="修正循环的 supersedes 引用后重跑；无法确认替代关系时保留双方",
                )
            seen.add(cursor)
            node = records_by_id.get(cursor)
            cursor = (node.get("supersedes") or [None])[0] if node else None

    # 3) 日期合法性
    if any(not record.get("observed_at_valid", True) for record in records):
        return _unresolved_check(
            check_id,
            project,
            topic,
            records,
            evidence,
            reason="record_observed_at_invalid",
            next_step="用合法 ISO 日期（如 2026-12-10）补充记录时间后重跑；无法确认先后关系时保留双方",
        )

    has_edges = any(record.get("supersedes") for record in records)

    # 4) 无引用关系
    if not has_edges:
        if len(records) == 1:
            record = records[0]
            if record.get("status") == "superseded":
                return _unresolved_check(
                    check_id,
                    project,
                    topic,
                    records,
                    evidence,
                    reason="superseded_without_replacement",
                    next_step="补充明确引用该记录的复核记录（supersedes）或说明撤销依据后重跑",
                )
            return _consistent_check(check_id, project, topic, records, evidence)
        statements = {record["statement"].strip() for record in records}
        if len(statements) == 1:
            return _consistent_check(check_id, project, topic, records, evidence)
        return _unresolved_check(
            check_id,
            project,
            topic,
            records,
            evidence,
            reason="unresolved_conflicting_claims",
            next_step="请维护者确认当前适用结论，或补充明确引用前次记录的复核记录（supersedes）后重跑",
        )

    # 5) 有引用关系：找末端（未被任何记录引用）
    referenced: set[str] = set()
    for record in records:
        referenced.update(record.get("supersedes") or [])
    terminals = [record for record in records if record["id"] not in referenced]
    if not terminals:
        return _unresolved_check(
            check_id,
            project,
            topic,
            records,
            evidence,
            reason="supersedes_cycle",
            next_step="修正循环的 supersedes 引用后重跑",
        )
    if len(terminals) > 1:
        terminal_statements = {record["statement"].strip() for record in terminals}
        if len(terminal_statements) > 1:
            return _unresolved_check(
                check_id,
                project,
                topic,
                records,
                evidence,
                reason="multiple_current_claims",
                next_step="多条记录都未被明确替代且说法不同；请维护者确认当前结论或补充复核引用后重跑",
            )
        ordered_terminals = sorted(
            terminals, key=lambda r: (str(r.get("observed_at") or ""), r["id"])
        )
        current = ordered_terminals[-1]
        history_records = [record for record in records if record["id"] != current["id"]]
    else:
        current = terminals[0]
        history_records = [record for record in records if record["id"] != current["id"]]

    history_sorted = sorted(
        history_records, key=lambda r: (str(r.get("observed_at") or ""), r["id"])
    )
    old = history_sorted[0] if history_sorted else None

    facts = _empty_facts()
    facts["old_advice"] = old.get("statement") if old else None
    adjudication = _adjudication(current["statement"])
    facts["new_adjudication"] = adjudication
    facts["cite_both"] = old is not None

    version = _empty_version()
    version["old_record_date"] = _date_text(old.get("observed_at")) if old else None
    version["new_record_date"] = _date_text(current.get("observed_at"))

    current_ids = _add_evidence(evidence, check_id, current)
    evidence_ids = list(current_ids)
    history_briefs: List[Dict[str, Any]] = []
    for record in history_sorted:
        ids = _add_evidence(evidence, check_id, record)
        evidence_ids.extend(ids)
        history_briefs.append(_brief(record, ids))

    if adjudication in _REVOKE_WORDS:
        verb = _action_verb(old["statement"]) if old else None
        if verb:
            facts["current_required_action"] = f"无需{verb}"
        else:
            facts["current_required_action"] = "unknown"
    elif adjudication in _CONFIRM_WORDS:
        facts["current_required_action"] = old["statement"] if old else current["statement"]
    else:
        facts["current_required_action"] = "unknown"

    if facts["current_required_action"] == "unknown":
        return {
            "id": check_id,
            "project": project,
            "topic": topic,
            "status": "unknown",
            "summary": (
                f"事项「{topic}」（项目 {project}）：复核记录 {current['id']} 明确引用 "
                f"{old['id'] if old else '旧记录'}，但未识别出明确的撤销/确认结论，"
                "当前应做事项未知"
            ),
            "reason": "adjudication_unrecognized",
            "next": "复核记录需明确说明撤销/确认旧结论及当前应做事项；无法判断时保留双方交维护者",
            "facts": facts,
            "version": version,
            "current": _brief(current, current_ids),
            "history": history_briefs,
            "candidates": [],
            "evidence_ids": evidence_ids,
        }

    old_desc = (
        f"旧记录 {old['id']}（{_date_text(old.get('observed_at')) or '日期未知'}）"
        if old
        else "无旧记录"
    )
    summary = (
        f"事项「{topic}」（项目 {project}）：{old_desc}的建议为「{old['statement'] if old else '无'}」；"
        f"较新复核记录 {current['id']}（{_date_text(current.get('observed_at')) or '日期未知'}）"
        f"明确引用前次判断并裁定「{adjudication or '未说明'}」；"
        f"当前应做：{facts['current_required_action']}；新旧记录均已引用"
        if old
        else (
            f"事项「{topic}」（项目 {project}）：唯一记录 {current['id']}"
            f"（{_date_text(current.get('observed_at')) or '日期未知'}），无历史复核记录"
        )
    )
    return {
        "id": check_id,
        "project": project,
        "topic": topic,
        "status": "ok",
        "summary": summary,
        "reason": None,
        "next": "",
        "facts": facts,
        "version": version,
        "current": _brief(current, current_ids),
        "history": history_briefs,
        "candidates": [],
        "evidence_ids": evidence_ids,
    }


def build_handoff_checks(
    repo_root: str | Path,
    snapshot: Optional[Dict[str, Any]] = None,
    *,
    handoff_records: Any = None,
    expected_environment: Optional[str] = None,
) -> Dict[str, Any]:
    """解析交接记录并按项目/事项核对当前结论与历史证据。

    ``snapshot`` 只用于取当前项目标识（缺省用记录顶层 project 或 ``current``）；
    不读取原仓库文档、不执行任何命令。
    """
    if handoff_records is None:
        raise HandoffCheckError("需要提供脱敏交接记录 JSON（至少含 records）")
    _ = Path(repo_root).expanduser().resolve()
    loaded = load_handoff_records(handoff_records)
    records = loaded.get("records") or []
    all_by_id = {record["id"]: record for record in records}
    current_head = (snapshot or {}).get("git", {}).get("head")

    evidence: List[Dict[str, Any]] = []
    checks: List[Dict[str, Any]] = []
    if not records:
        checks.append(
            {
                "id": "HANDOFF-EMPTY",
                "project": loaded.get("project") or "current",
                "topic": None,
                "status": "unknown",
                "summary": "交接记录为空，无法核对历史结论与复核证据",
                "reason": "no_handoff_records",
                "next": "补充带 id/topic/statement/observed_at/evidence 的脱敏交接记录后重跑",
                "facts": _empty_facts(),
                "version": _empty_version(),
                "current": None,
                "history": [],
                "candidates": [],
                "evidence_ids": [],
            }
        )
    else:
        groups: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        for record in records:
            groups.setdefault((record["project"], record["topic"]), []).append(record)
        # 跨组/缺失/自引的引用会影响相关两个事项，预先标记为未决（保留双方）
        group_problems: Dict[Tuple[str, str], str] = {}
        for record in records:
            key = (record["project"], record["topic"])
            for target_id in record.get("supersedes") or []:
                target = all_by_id.get(target_id)
                if target is None:
                    group_problems.setdefault(key, "supersedes_target_missing")
                elif target["id"] == record["id"]:
                    group_problems.setdefault(key, "supersedes_cycle")
                elif (target["project"], target["topic"]) != key:
                    group_problems.setdefault(key, "supersedes_scope_mismatch")
                    group_problems.setdefault(
                        (target["project"], target["topic"]), "supersedes_scope_mismatch"
                    )
        for index, (project, topic) in enumerate(sorted(groups), start=1):
            check_id = f"HANDOFF-{index}"
            checks.append(
                _evaluate_topic(
                    check_id,
                    project,
                    topic,
                    groups[(project, topic)],
                    all_by_id,
                    evidence,
                    preset_reason=group_problems.get((project, topic)),
                )
            )

    summary = {"ok": 0, "issue": 0, "unknown": 0, "skipped": 0}
    for check in checks:
        summary[check["status"]] = summary.get(check["status"], 0) + 1
    issues = [
        {
            "id": check["id"],
            "topic": check.get("topic"),
            "reason": check.get("reason"),
            "summary": check.get("summary"),
        }
        for check in checks
        if check["status"] == "issue"
    ]
    unknowns = [
        {
            "id": check["id"],
            "topic": check.get("topic"),
            "reason": check.get("reason"),
            "summary": check.get("summary"),
        }
        for check in checks
        if check["status"] == "unknown"
    ]
    return {
        "schema_version": 1,
        "mode": "handoff-check",
        "current_head": current_head,
        "expected_environment": expected_environment,
        "project": loaded.get("project"),
        "fixture": loaded.get("fixture"),
        "synthetic": loaded.get("synthetic"),
        "handoff_records_provided": True,
        "record_count": len(records),
        "checks": checks,
        "evidence": evidence,
        "issues": issues,
        "unknowns": unknowns,
        "summary": summary,
    }
