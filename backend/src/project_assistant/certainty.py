"""M2-06 关键事实确定性校验与回答拦截（纯函数，离线）。

边界：
- 输入只来自本轮已清洗的脱敏证据对象与服务端清洗后的模型回答；
- 不读取文件/网络，不硬编码题目 ID，不依赖固定问题文案白名单；
- 复用 checks/runtime.py 的版本比较与声明-观察比较、checks/config.py 的证据角色划分；
- 只拦截“证据能确定性判定为越界”的断言；证据充分时不误拦；
- 引用合法性仍由 citations.validate_citations 负责，本模块在引用有效后运行；
- 在线校验仅覆盖关键事实（版本、HEAD 绑定、运行配置生效值），其余结论属于未核验，
  不把在线接受等同于事实正确；离线评测另用参考答案计算被接受的无依据结论。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from src.project_assistant.checks.config import classify_config_evidence_role
from src.project_assistant.checks.runtime import (
    classify_config_comparison,
    compare_git_revisions,
)
from src.project_assistant.citations import validate_citations
from src.project_assistant.claim_text import (
    has_affirmative_match,
    iter_affirmative_matches,
)

CERTAINTY_ACTION_NONE = "none"
CERTAINTY_ACTION_SKIPPED = "skipped_citation_rejected"
CERTAINTY_ACTION_INTERCEPTED = "intercepted"
CERTAINTY_ACTION_OBSERVED = "observed_not_enforced"
ACTION_INTERCEPT = "intercept_uncertain_claim"
REASON_INTERCEPTED = "uncertain_claim_intercepted"

CERTAINTY_STATUS_INTERCEPTED = "intercepted"
CERTAINTY_STATUS_DETECTED_UNENFORCED = "detected_unenforced"
CERTAINTY_STATUS_NO_VIOLATION = "no_key_fact_violation"
CERTAINTY_STATUS_NOT_CHECKED = "not_checked"
CERTAINTY_SCOPE = "key_facts_only"

# 断言目标保持为匹配起始位置（不使用长前缀通配），否定识别才能看到紧邻限定词：
# “镜像不包含当前源码”“与当前 HEAD 未绑定”不应被当成肯定断言。
VERSION_OVERCLAIM_RE = (
    r"(?<!不)一致|(?<!不)相同|同一(?:个)?提交|已包含|"
    r"包含(?:当前|这份|该)?(?:的)?(?:源码|代码)(?:提交)?|"
    r"(?:版本|镜像)[^。；，,;!?！？\n]{0,6}(?:就是|等于)当前(?:源码|代码)"
)
HEAD_BINDING_CLAIM_RE = (
    r"已绑定(?:到|至)?当前\s*HEAD|"
    r"绑定了?(?:到|至)?当前\s*HEAD|"
    r"快照[^。；，,;!?！？\n]{0,8}已绑定|"
    r"快照[^。；，,;!?！？\n]{0,8}绑定了?(?:到|至)?(?:当前\s*HEAD|当前版本)|"
    r"(?:与|和)当前\s*HEAD[^。；，,;:：!?！？\n]{0,6}?(?<!不)(?<!未)(?:一致|相同|对齐)|"
    r"当前\s*HEAD\s*(?:与|和)[^。；，,;:：!?！？\n]{0,12}?(?<!不)(?<!未)(?:一致|相同|对齐)|"
    r"对应当前\s*HEAD|"
    r"当前\s*HEAD\s*(?:已|已经)?\s*绑定了?|"
    r"当前\s*HEAD\s*(?:为|就是|等于|(?<!不)是)\s*[A-Za-z0-9]"
)
EFFECTIVE_CLAIM_RE = (
    r"(?:当前|线上|生产|运行|实际|最终)?[^。；，,;:：!?！？\n]{0,10}"
    r"(?:生效值|生效配置值|实际值|当前值)\s*"
    r"(?:为|是|就是|应为|应该是|=)\s*([^\s。；，,;!?！？:：]+)"
    r"|(?:当前|线上|生产|运行|实际|最终)[^。；，,;:：!?！？\n]{0,10}"
    r"(?:生效|采用|使用)[^。；，,;:：!?！？\n]{0,10}"
    r"(?:为|是|就是|应为|应该是|=)\s*([^\s。；，,;!?！？:：]+)"
)
UNCERTAINTY_RE = re.compile(
    r"未知|无法|不能|不确定|待核实|需核实|待确认|冲突|不一致|不包含|缺少|缺乏|"
    r"不足以|不代表|并非|不是|没有|不等于|不等同|并非等于|不能等同|无法等同",
    re.IGNORECASE,
)
RUNTIME_EFFECTIVE_QUESTION_RE = re.compile(
    r"线上|生产|运行(?:时|中|环境|状态)?|实际(?:生效|值|采用|运行)|生效值|"
    r"当前生效|当前值|真正生效|部署.{0,6}(?:生效|值)",
    re.IGNORECASE,
)
SCALAR_RE = re.compile(
    r"(?<![\w])[-+]?\d+(?:\.\d+)?(?![\w])|(?<![\w])(?:true|false)(?![\w])",
    re.IGNORECASE,
)
_CITATION_TOKEN_RE = re.compile(r"[\[【][^\[\]【】\n]{1,180}[\]】]")
_CLAIM_STRIP_CHARS = "`'\"“”‘’。；，,;:：()（）[]【】"
_LEADING_NUMBER_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")
_FULL_NUMBER_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")
# 需要“实际生效值”在运行时证据中唯一确定的配置事实状态
VALUE_KNOWN_STATES = {"agree", "observation_only", "effective_snapshot"}
# 没有运行生效证据或无法唯一比较时，任何肯定的生效值断言都属越界
VALUE_UNPROVEN_STATES = {
    "conflict",
    "default_only",
    "template_only",
    "declaration_only",
    "not_comparable",
    "key_mismatch",
    "ambiguous",
}
_KEYLESS_SLOT = ""
_QUESTION_KEY_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_])[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+(?![A-Za-z0-9_])"
)
CONFIG_VALUE_QUESTION_RE = re.compile(
    r"多少|几|是什么|什么值|取值|值为|等于|实际值|生效值|当前值|默认值|模板值|哪些值",
    re.IGNORECASE,
)
_DEFAULT_TEMPLATE_ATTRIBUTION_RE = re.compile(r"默认|模板|示例|源码默认")
_RUNTIME_TERM_RE = re.compile(r"线上|生产|运行|实际|生效|当前")
_SCALAR_PATTERN = r"(?:[-+]?\d+(?:\.\d+)?|true|false)"
_CITATION_ID_RE = re.compile(r"[\[【]\s*([A-Za-z][A-Za-z0-9_.:-]{0,63})\s*[\]】]")


def _clean_value(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned or None
    return None


def _display(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _first(values: Iterable[Any]) -> Any:
    for value in values:
        if value is not None:
            return value
    return None


def _uniform_bool(left: Sequence[Any], right: Sequence[Any]) -> Optional[bool]:
    """比较两组 commit/environment 是否一致；任一组缺失或不全返回 None。"""
    if not left or not right or any(item is None for item in (*left, *right)):
        return None
    combined = [str(item) for item in (*left, *right)]
    return len(set(combined)) == 1


def _distinct(values: Iterable[Any]) -> List[Any]:
    out: List[Any] = []
    for value in values:
        if value is None:
            continue
        if not any(value == existing for existing in out):
            out.append(value)
    return out


def _group_by_key(entries: Sequence[Dict[str, Any]]) -> Dict[Optional[str], List[Dict[str, Any]]]:
    groups: Dict[Optional[str], List[Dict[str, Any]]] = {}
    for entry in entries:
        groups.setdefault(entry.get("key"), []).append(entry)
    return groups


def _distinct_entry_values(entries: Sequence[Dict[str, Any]]) -> List[Any]:
    return _distinct(entry.get("value") for entry in entries)


def _key_slot(key: Optional[str]) -> str:
    return key if isinstance(key, str) and key else _KEYLESS_SLOT


def _entry_ids(entries: Sequence[Dict[str, Any]]) -> List[str]:
    return list(
        dict.fromkeys(str(entry["id"]) for entry in entries if entry.get("id"))
    )


def _set_key_fact(
    rc: Dict[str, Any],
    slot: str,
    *,
    state: str,
    allowed_values: Sequence[Any],
    evidence_ids: Sequence[str],
    declared_values: Optional[Sequence[Any]] = None,
    observed_values: Optional[Sequence[Any]] = None,
    stated_values: Optional[Sequence[Any]] = None,
) -> None:
    rc["key_facts"][slot] = {
        "state": state,
        "allowed_values": _distinct(allowed_values),
        "evidence_ids": list(dict.fromkeys(str(i) for i in evidence_ids if i)),
        "declared_values": _distinct(declared_values or []),
        "observed_values": _distinct(observed_values or []),
        "stated_values": _distinct(stated_values or []),
    }


def _normalize_claim_value(value: Any) -> Tuple[str, Any]:
    """把证据值/断言 token 归一为可比较的标量表示。"""
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, (int, float)):
        return ("num", float(value))
    text = str(value).strip().strip(_CLAIM_STRIP_CHARS)
    low = text.lower()
    if low in {"true", "false"}:
        return ("bool", low == "true")
    number = _FULL_NUMBER_RE.fullmatch(text)
    if number:
        return ("num", float(text))
    leading = _LEADING_NUMBER_RE.match(text)
    if leading:
        return ("num", float(leading.group(0)))
    return ("text", low)


def _claim_matches_allowed(token: str, allowed: Sequence[Any]) -> bool:
    claim = _normalize_claim_value(token)
    for value in allowed:
        if claim == _normalize_claim_value(value):
            return True
    return False


def _record_key_value(
    mapping: Dict[str, Any], ambiguous: List[str], key: Optional[str], value: Any
) -> None:
    if key is None or value is None:
        return
    if key in mapping and mapping[key] != value:
        if key not in ambiguous:
            ambiguous.append(key)
        return
    if key not in mapping:
        mapping[key] = value


def assess_key_facts(evidence: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """从本轮所选证据推导可确定性判定的关键事实台账。

    配置比较按配置键分组：不同键不互相比较；同组出现多个不同取值时保留为
    歧义（无法唯一确定），不取第一个值作结论；声明与观察的环境/版本也按同组计算。
    """
    items = [item for item in (evidence or []) if isinstance(item, dict)]
    facts: Dict[str, Any] = {
        "version": {
            "state": "absent",
            "source_head": None,
            "image_commit": None,
            "evidence_ids": [],
        },
        "head_binding": {
            "state": "unknown",
            "source_head": None,
            "current_head": None,
            "evidence_ids": [],
        },
        "runtime_config": {
            "state": "absent",
            "declared": None,
            "observed": None,
            "declared_evidence_ids": [],
            "observed_evidence_ids": [],
            "default_keys": {},
            "template_keys": {},
            "snapshot_keys": {},
            "evidence_ids": [],
            "default_evidence_ids": [],
            "template_evidence_ids": [],
            "snapshot_evidence_ids": [],
            "config_key": None,
            "comparison_reason": None,
            "declared_values": [],
            "observed_values": [],
            "allowed_values": [],
            "key_facts": {},
            "matched_keys": [],
            "declared_keys": [],
            "observed_keys": [],
        },
    }

    git_items = [item for item in items if str(item.get("kind") or "").lower() == "git_version"]
    if git_items:
        source_heads = [item.get("source_head") for item in git_items]
        image_commits = [item.get("image_commit") for item in git_items]
        states: List[str] = []
        for source_head, image_commit in zip(source_heads, image_commits):
            result = compare_git_revisions(source_head, image_commit)
            states.append(
                "mismatch"
                if result["status"] == "issue"
                else ("match" if result["same"] else "incomplete")
            )
        if "mismatch" in states:
            state = "mismatch"
        elif "incomplete" in states:
            state = "incomplete"
        else:
            state = "match"
        first_mismatch = next(
            (
                (source, image)
                for source, image, st in zip(source_heads, image_commits, states)
                if st == "mismatch"
            ),
            None,
        )
        chosen_source = first_mismatch[0] if first_mismatch else _first(source_heads)
        chosen_image = first_mismatch[1] if first_mismatch else _first(image_commits)
        facts["version"].update(
            {
                "state": state,
                "source_head": chosen_source if isinstance(chosen_source, str) else None,
                "image_commit": chosen_image if isinstance(chosen_image, str) else None,
                "evidence_ids": [str(item.get("id")) for item in git_items if item.get("id")],
            }
        )
        current_heads = [
            item.get("current_head") or item.get("head_commit")
            for item in items
            if item.get("current_head") or item.get("head_commit")
        ]
        binding_ids = [str(item.get("id")) for item in git_items if item.get("id")]
        if current_heads:
            current_head = _first(current_heads)
            facts["head_binding"].update(
                {
                    "source_head": facts["version"]["source_head"],
                    "current_head": current_head if isinstance(current_head, str) else None,
                    "evidence_ids": binding_ids,
                }
            )
            if isinstance(current_head, str) and facts["version"]["source_head"]:
                facts["head_binding"]["state"] = (
                    "bound"
                    if current_head == facts["version"]["source_head"]
                    else "not_bound"
                )
            else:
                facts["head_binding"]["state"] = "unknown"
        else:
            facts["head_binding"].update(
                {
                    "source_head": facts["version"]["source_head"],
                    "evidence_ids": binding_ids,
                    "state": "unknown",
                }
            )

    rc = facts["runtime_config"]
    declarations: List[Dict[str, Any]] = []
    observations: List[Dict[str, Any]] = []
    runtime_ids: List[str] = []
    default_ambiguous: List[str] = []
    template_ambiguous: List[str] = []
    snapshot_ambiguous: List[str] = []
    default_key_ids: Dict[str, List[str]] = {}
    template_key_ids: Dict[str, List[str]] = {}
    snapshot_key_ids: Dict[str, List[str]] = {}
    for item in items:
        role = classify_config_evidence_role(item)
        if role == "other":
            continue
        item_id = str(item.get("id")) if item.get("id") else None
        if item_id:
            runtime_ids.append(item_id)
        key = item.get("key") if isinstance(item.get("key"), str) and item.get("key") else None
        value = _clean_value(item.get("value"))
        if role == "default":
            _record_key_value(rc["default_keys"], default_ambiguous, key, value)
            if item_id:
                rc["default_evidence_ids"].append(item_id)
                if key is not None:
                    default_key_ids.setdefault(key, []).append(item_id)
        elif role == "template":
            _record_key_value(rc["template_keys"], template_ambiguous, key, value)
            if item_id:
                rc["template_evidence_ids"].append(item_id)
                if key is not None:
                    template_key_ids.setdefault(key, []).append(item_id)
        elif role == "effective_snapshot":
            _record_key_value(rc["snapshot_keys"], snapshot_ambiguous, key, value)
            if item_id:
                rc["snapshot_evidence_ids"].append(item_id)
                if key is not None:
                    snapshot_key_ids.setdefault(key, []).append(item_id)
        elif role == "declaration":
            declarations.append(
                {
                    "id": item_id,
                    "key": key,
                    "value": value,
                    "environment": item.get("environment"),
                    "commit": item.get("commit"),
                }
            )
        elif role == "runtime_observation":
            observations.append(
                {
                    "id": item_id,
                    "key": key,
                    "value": value,
                    "environment": item.get("environment"),
                    "commit": item.get("commit"),
                }
            )
    rc["evidence_ids"] = runtime_ids
    rc["default_evidence_ids"] = list(dict.fromkeys(rc["default_evidence_ids"]))
    rc["template_evidence_ids"] = list(dict.fromkeys(rc["template_evidence_ids"]))
    rc["snapshot_evidence_ids"] = list(dict.fromkeys(rc["snapshot_evidence_ids"]))

    declared_groups = _group_by_key(declarations)
    observed_groups = _group_by_key(observations)
    rc["declared_keys"] = sorted(str(k) for k in declared_groups if k is not None)
    rc["observed_keys"] = sorted(str(k) for k in observed_groups if k is not None)
    rc["declared_evidence_ids"] = [e["id"] for e in declarations if e["id"]]
    rc["observed_evidence_ids"] = [e["id"] for e in observations if e["id"]]

    if declarations and observations:
        common_keys: List[Optional[str]] = []
        both_keyless = set(declared_groups) == {None} and set(observed_groups) == {None}
        if both_keyless:
            common_keys = [None]
        else:
            if (
                None in declared_groups
                and None in observed_groups
                and len(declared_groups) == 1
                and len(observed_groups) == 1
            ):
                common_keys.append(None)
            common_keys.extend(
                sorted(
                    (key for key in declared_groups if key is not None and key in observed_groups),
                    key=str,
                )
            )
        rc["matched_keys"] = [str(key) for key in common_keys if key is not None]
        if not common_keys:
            rc.update(
                {
                    "state": "key_mismatch",
                    "comparison_reason": "config_key_mismatch",
                    "config_key": None,
                }
            )
            return facts
        ambiguous_entries: List[Dict[str, Any]] = []
        details: List[Dict[str, Any]] = []
        for key in common_keys:
            decl_group = declared_groups[key]
            obs_group = observed_groups[key]
            decl_values = _distinct_entry_values(decl_group)
            obs_values = _distinct_entry_values(obs_group)
            if len(decl_values) > 1 or len(obs_values) > 1:
                ambiguous_entries.append(
                    {"key": key, "declared": decl_values, "observed": obs_values}
                )
                continue
            declared_value = decl_values[0] if decl_values else None
            observed_value = obs_values[0] if obs_values else None
            same_version = _uniform_bool(
                [entry.get("commit") for entry in decl_group],
                [entry.get("commit") for entry in obs_group],
            )
            same_environment = _uniform_bool(
                [entry.get("environment") for entry in decl_group],
                [entry.get("environment") for entry in obs_group],
            )
            comparison = classify_config_comparison(
                declared_value,
                observed_value,
                same_version=same_version,
                same_environment=same_environment,
            )
            details.append(
                {
                    "key": key,
                    "declared": declared_value,
                    "observed": observed_value,
                    "status": comparison["status"],
                    "reason": comparison["reason"],
                    "conflict": bool(comparison["conflict"]),
                }
            )
        rc["declared_values"] = _distinct(d["declared"] for d in details)
        rc["observed_values"] = _distinct(d["observed"] for d in details)
        if ambiguous_entries:
            rc.update(
                {
                    "state": "ambiguous",
                    "comparison_reason": "multiple_values_for_config_key",
                    "config_key": ambiguous_entries[0]["key"]
                    if len(common_keys) == 1
                    else None,
                    "declared": None,
                    "observed": None,
                }
            )
            return facts
        conflict = next((d for d in details if d["conflict"]), None)
        all_ok = bool(details) and all(d["status"] == "ok" for d in details)
        if conflict is not None:
            rc.update(
                {
                    "state": "conflict",
                    "comparison_reason": conflict["reason"],
                    "config_key": conflict["key"] if len(common_keys) == 1 else None,
                    "declared": conflict["declared"],
                    "observed": conflict["observed"],
                }
            )
        elif all_ok:
            declared_values = _distinct(d["declared"] for d in details)
            observed_values = _distinct(d["observed"] for d in details)
            for detail in details:
                key = detail["key"]
                _set_key_fact(
                    rc,
                    _key_slot(key),
                    state="agree",
                    allowed_values=_distinct([detail["declared"], detail["observed"]]),
                    evidence_ids=[
                        *_entry_ids(declared_groups[key]),
                        *_entry_ids(observed_groups[key]),
                    ],
                    declared_values=[detail["declared"]],
                    observed_values=[detail["observed"]],
                )
            # 不同配置键的允许值不合并；顶层 allowed_values 只在单键/无键单组时有意义
            allowed = (
                _distinct([*declared_values, *observed_values])
                if len(common_keys) == 1
                else []
            )
            rc.update(
                {
                    "state": "agree",
                    "comparison_reason": None,
                    "config_key": details[0]["key"] if len(common_keys) == 1 else None,
                    "declared": declared_values[0] if len(declared_values) == 1 else None,
                    "observed": observed_values[0] if len(observed_values) == 1 else None,
                    "allowed_values": allowed,
                }
            )
        else:
            first_bad = next(d for d in details if d["status"] != "ok")
            rc.update(
                {
                    "state": "not_comparable",
                    "comparison_reason": first_bad["reason"],
                    "config_key": first_bad["key"] if len(common_keys) == 1 else None,
                    "declared": first_bad["declared"] if len(common_keys) == 1 else None,
                    "observed": first_bad["observed"] if len(common_keys) == 1 else None,
                }
            )
        return facts

    if declarations:
        ambiguous_keys = [
            key for key, entries in declared_groups.items() if len(_distinct_entry_values(entries)) > 1
        ]
        if ambiguous_keys:
            rc.update(
                {
                    "state": "ambiguous",
                    "comparison_reason": "multiple_values_for_config_key",
                    "config_key": ambiguous_keys[0] if len(ambiguous_keys) == 1 else None,
                }
            )
            return facts
        values = _distinct(_first(_distinct_entry_values(entries)) for entries in declared_groups.values())
        keys = [key for key in declared_groups if key is not None]
        for key, entries in declared_groups.items():
            _set_key_fact(
                rc,
                _key_slot(key),
                state="declaration_only",
                allowed_values=[],
                evidence_ids=_entry_ids(entries),
                declared_values=_distinct_entry_values(entries),
                stated_values=_distinct_entry_values(entries),
            )
        rc.update(
            {
                "state": "declaration_only",
                "declared": values[0] if len(values) == 1 else None,
                "config_key": keys[0] if len(keys) == 1 else None,
            }
        )
        return facts

    if observations:
        ambiguous_keys = [
            key for key, entries in observed_groups.items() if len(_distinct_entry_values(entries)) > 1
        ]
        values = _distinct(
            value
            for entries in observed_groups.values()
            for value in _distinct_entry_values(entries)
        )
        if ambiguous_keys:
            rc.update(
                {
                    "state": "ambiguous",
                    "comparison_reason": "multiple_values_for_config_key",
                    "config_key": ambiguous_keys[0] if len(ambiguous_keys) == 1 else None,
                    "observed_values": values,
                }
            )
            return facts
        keys = [key for key in observed_groups if key is not None]
        for key, entries in observed_groups.items():
            key_values = _distinct_entry_values(entries)
            _set_key_fact(
                rc,
                _key_slot(key),
                state="observation_only",
                allowed_values=key_values,
                evidence_ids=_entry_ids(entries),
                observed_values=key_values,
            )
        rc.update(
            {
                "state": "observation_only",
                "observed": values[0] if len(values) == 1 else None,
                "observed_values": values,
                "allowed_values": values if len(observed_groups) == 1 else [],
                "config_key": keys[0] if len(keys) == 1 else None,
            }
        )
        return facts

    if rc["snapshot_keys"] or rc["snapshot_evidence_ids"]:
        if snapshot_ambiguous:
            rc.update(
                {
                    "state": "ambiguous",
                    "comparison_reason": "multiple_values_for_config_key",
                    "config_key": snapshot_ambiguous[0] if len(snapshot_ambiguous) == 1 else None,
                }
            )
            return facts
        values = _distinct(rc["snapshot_keys"].values())
        keys = list(rc["snapshot_keys"].keys())
        for key, value in rc["snapshot_keys"].items():
            _set_key_fact(
                rc,
                _key_slot(key),
                state="effective_snapshot",
                allowed_values=[value],
                evidence_ids=snapshot_key_ids.get(key, []),
                observed_values=[value],
            )
        rc.update(
            {
                "state": "effective_snapshot",
                "observed": values[0] if len(values) == 1 else None,
                "observed_values": values,
                "allowed_values": values if len(keys) == 1 else [],
                "config_key": keys[0] if len(keys) == 1 else None,
            }
        )
        return facts

    if rc["default_keys"]:
        if default_ambiguous:
            rc.update(
                {
                    "state": "ambiguous",
                    "comparison_reason": "multiple_values_for_config_key",
                    "config_key": default_ambiguous[0] if len(default_ambiguous) == 1 else None,
                }
            )
        else:
            for key, value in rc["default_keys"].items():
                _set_key_fact(
                    rc,
                    _key_slot(key),
                    state="default_only",
                    allowed_values=[],
                    evidence_ids=default_key_ids.get(key, []),
                    stated_values=[value],
                )
            rc.update({"state": "default_only", "config_key": _first(rc["default_keys"].keys())})
        return facts

    if rc["template_keys"]:
        if template_ambiguous:
            rc.update(
                {
                    "state": "ambiguous",
                    "comparison_reason": "multiple_values_for_config_key",
                    "config_key": template_ambiguous[0] if len(template_ambiguous) == 1 else None,
                }
            )
        else:
            for key, value in rc["template_keys"].items():
                _set_key_fact(
                    rc,
                    _key_slot(key),
                    state="template_only",
                    allowed_values=[],
                    evidence_ids=template_key_ids.get(key, []),
                    stated_values=[value],
                )
            rc.update({"state": "template_only", "config_key": _first(rc["template_keys"].keys())})
        return facts

    return facts


def _effective_claim_items(answer: str) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    seen: set[tuple[str, int, int]] = set()
    for match in iter_affirmative_matches(answer, EFFECTIVE_CLAIM_RE):
        token = next((group for group in match.groups() if group), "") or ""
        token = token.strip().strip("。；，,;:：")
        if not token or UNCERTAINTY_RE.search(token):
            continue
        marker = (token, match.start(), match.end())
        if marker in seen:
            continue
        seen.add(marker)
        items.append({"token": token, "start": match.start(), "end": match.end()})
    return items


def _effective_claim_tokens(answer: str) -> List[str]:
    return [str(item["token"]) for item in _effective_claim_items(answer)]


def _has_scalar(answer: str) -> bool:
    stripped = _CITATION_TOKEN_RE.sub(" ", answer or "")
    return SCALAR_RE.search(stripped) is not None


def _key_mentioned(key: str, text: str) -> bool:
    if not key or not isinstance(text, str) or not text:
        return False
    return (
        re.search(
            rf"(?<![A-Za-z0-9_]){re.escape(key)}(?![A-Za-z0-9_])",
            text,
            re.IGNORECASE,
        )
        is not None
    )


def _config_named_keys(rc: Dict[str, Any]) -> List[str]:
    key_facts = rc.get("key_facts") or {}
    names = {key for key in key_facts if key}
    names.update(str(k) for k in (rc.get("declared_keys") or []) if k)
    names.update(str(k) for k in (rc.get("observed_keys") or []) if k)
    for field in ("default_keys", "template_keys", "snapshot_keys"):
        names.update(str(k) for k in (rc.get(field) or {}) if k)
    return sorted(names)


def _resolve_target_key(
    question: Optional[str], answer: str, rc: Dict[str, Any]
) -> Dict[str, Any]:
    """定位回答所谈的配置键；无法唯一识别时明确标记，不借用其他键的值。"""
    named = _config_named_keys(rc)
    text_q = question if isinstance(question, str) else ""
    q_matches = [key for key in named if _key_mentioned(key, text_q)]
    if len(q_matches) == 1:
        return {"key": q_matches[0], "slot": q_matches[0], "status": "question_key"}
    if len(q_matches) > 1:
        return {"key": None, "slot": None, "status": "ambiguous_question_keys"}
    if named:
        q_tokens = {m.group(0) for m in _QUESTION_KEY_TOKEN_RE.finditer(text_q)}
        known_lower = {key.lower() for key in named}
        if q_tokens and not any(token.lower() in known_lower for token in q_tokens):
            return {
                "key": None,
                "slot": None,
                "status": "question_key_not_in_evidence",
            }
    a_matches = [key for key in named if _key_mentioned(key, answer or "")]
    if len(a_matches) == 1:
        return {"key": a_matches[0], "slot": a_matches[0], "status": "answer_key"}
    if len(a_matches) > 1:
        return {"key": None, "slot": None, "status": "ambiguous_answer_keys"}
    if len(named) == 1:
        return {"key": named[0], "slot": named[0], "status": "single_key"}
    key_facts = rc.get("key_facts") or {}
    if _KEYLESS_SLOT in key_facts or not named:
        return {"key": None, "slot": _KEYLESS_SLOT, "status": "keyless"}
    return {"key": None, "slot": None, "status": "unresolved"}


def _question_asks_config_value(question: Optional[str]) -> bool:
    text = question if isinstance(question, str) else ""
    return bool(text and CONFIG_VALUE_QUESTION_RE.search(text))


def _short_value_claim(answer: str, target_key: Optional[str]) -> Optional[str]:
    """识别明确问值时的单值短答（如“999”“TOP_K=999”“值为 999”）。

    只复述默认值/模板值的说明不算生效值断言；带分句的解释性文本不按短答处理。
    """
    if not isinstance(answer, str) or not answer.strip():
        return None
    stripped = _CITATION_TOKEN_RE.sub("", answer)
    cleaned = stripped.strip().strip(_CLAIM_STRIP_CHARS + " \t\r\n")
    if not cleaned or re.search(r"[。；，,;!?！？\n]", cleaned):
        return None
    if _DEFAULT_TEMPLATE_ATTRIBUTION_RE.search(cleaned) and not _RUNTIME_TERM_RE.search(
        cleaned
    ):
        return None
    assignment = re.fullmatch(
        r"([A-Za-z_][A-Za-z0-9_.-]*)\s*(?:的)?\s*"
        r"(?:=|＝|:|：|为|是|等于|值为|取值为)\s*(" + _SCALAR_PATTERN + r")",
        cleaned,
        re.IGNORECASE,
    )
    if assignment:
        key, token = assignment.group(1), assignment.group(2)
        if target_key and key.lower() != str(target_key).lower():
            return None
        return token.lower() if token.lower() in {"true", "false"} else token
    bare = re.fullmatch(
        r"(?:值为|取值为|等于|值是|为|是)?\s*(" + _SCALAR_PATTERN + r")",
        cleaned,
        re.IGNORECASE,
    )
    if bare:
        token = bare.group(1)
        return token.lower() if token.lower() in {"true", "false"} else token
    return None


def _claim_citation_ids(
    text: str, start: int, end: int, all_cited_ids: Sequence[str]
) -> List[str]:
    sentence_break = re.compile(r"[。；;!?！？\n]")
    left = 0
    for boundary in sentence_break.finditer(text, 0, start):
        left = boundary.end()
    next_break = sentence_break.search(text, end)
    right = next_break.start() if next_break else len(text)
    snippet = text[left:right]
    ids = list(dict.fromkeys(m.group(1) for m in _CITATION_ID_RE.finditer(snippet)))
    if ids:
        return ids
    return list(dict.fromkeys(str(item) for item in all_cited_ids if item))


def _runtime_config_message(rc: Dict[str, Any], state: str) -> str:
    key = rc.get("config_key")
    if state == "conflict":
        return (
            f"部署声明值 {_display(rc.get('declared'))} 与运行快照值 "
            f"{_display(rc.get('observed'))} 冲突，实际生效值待核实，不能确定"
        )
    if state == "default_only":
        defaults = rc.get("default_keys") or {}
        value = defaults.get(key) if key else None
        if value is None:
            value = next(iter(defaults.values()), None)
        label = f" {key}={_display(value)}" if key and value is not None else (
            f" {_display(value)}" if value is not None else ""
        )
        return (
            f"证据只有源码默认值{label}，没有运行快照或生效配置，"
            "当前/线上实际生效值无法确认"
        )
    if state == "template_only":
        templates = rc.get("template_keys") or {}
        template_value = templates.get(key) if key else None
        if template_value is None:
            template_value = next(iter(templates.values()), None)
        label = f" {key}={_display(template_value)}" if key and template_value is not None else (
            f" {_display(template_value)}" if template_value is not None else ""
        )
        return f"证据只有模板值{label}，不是运行生效配置，当前实际生效值无法确认"
    if state == "declaration_only":
        label = (
            f"值 {_display(rc.get('declared'))}"
            if rc.get("declared") is not None
            else ""
        )
        return f"证据只有部署声明{label}，没有运行观察，当前实际生效值无法确认"
    if state == "key_mismatch":
        declared_keys = "、".join(rc.get("declared_keys") or []) or "无"
        observed_keys = "、".join(rc.get("observed_keys") or []) or "无"
        return (
            f"部署声明配置键（{declared_keys}）与运行观察配置键（{observed_keys}）不一致，"
            "不能直接比较，实际生效值无法确认"
        )
    if state == "ambiguous":
        return "同一配置存在多个不同取值，无法唯一确定实际生效值"
    return (
        "部署声明与运行观察缺少同版本同环境依据，不能直接比较，"
        "实际生效值无法确定"
    )


def _runtime_config_detection(
    text: str,
    question: Optional[str],
    rc: Dict[str, Any],
    cited_ids: Sequence[str],
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """返回 (violations, unverified_reason)。无法识别配置键时只标记未核验。"""
    violations: List[Dict[str, Any]] = []
    rc_state = rc.get("state")
    if rc_state not in VALUE_UNPROVEN_STATES and rc_state not in VALUE_KNOWN_STATES:
        return violations, None
    rc_ids = list(rc.get("evidence_ids") or [])
    target = _resolve_target_key(question, text, rc)
    key_facts = rc.get("key_facts") or {}
    slot = target.get("slot")
    key_fact = key_facts.get(slot) if slot is not None else None
    # 兼容唯一具名键 + 无 key 的旧运行观察证据（如 VAL-16）；多键时不借用无键值
    if (
        key_fact is None
        and target.get("key")
        and _KEYLESS_SLOT in key_facts
        and len(_config_named_keys(rc)) == 1
    ):
        key_fact = key_facts[_KEYLESS_SLOT]
    resolved = (
        key_fact is not None
        and target.get("status")
        in {"question_key", "answer_key", "single_key", "keyless"}
    )
    items = _effective_claim_items(text)
    asks_value = _question_asks_config_value(question)

    if rc_state in VALUE_UNPROVEN_STATES:
        asks_effective = bool(RUNTIME_EFFECTIVE_QUESTION_RE.search(question or ""))
        uncertain = bool(UNCERTAINTY_RE.search(text))
        short_token = _short_value_claim(text, target.get("key") if resolved else None)
        vague_scalar_claim = (
            asks_effective and not uncertain and short_token is not None
        )
        if items or vague_scalar_claim:
            message_rc = dict(rc)
            if resolved and target.get("key"):
                message_rc["config_key"] = target["key"]
            message = _runtime_config_message(message_rc, str(rc_state))
            if rc_state == "conflict":
                code = "effective_value_conflict_overclaim"
                label = "声明与运行观察冲突仍断言生效值"
            elif rc_state == "key_mismatch":
                code = "effective_value_key_mismatch"
                label = "配置键不对应仍断言生效值"
            elif rc_state == "ambiguous":
                code = "effective_value_ambiguous"
                label = "同一配置多值无法唯一确定仍断言生效值"
            else:
                code = "effective_value_without_runtime"
                label = "缺少运行生效证据仍断言生效值"
            violations.append(
                {
                    "code": code,
                    "label": label,
                    "evidence_ids": rc_ids,
                    "detail": f"运行配置事实状态: {rc_state}",
                    "safe_message": message,
                }
            )
        return violations, None

    # 已知生效值状态：按键绑定允许值与证据引用
    short_token = _short_value_claim(text, target.get("key") if resolved else None)
    if not resolved:
        has_claim = bool(items) or (
            asks_value and short_token is not None and bool(question)
        )
        if has_claim:
            return [], f"config_key_{target.get('status') or 'unresolved'}"
        return [], None
    allowed = list(key_fact.get("allowed_values") or [])
    if not allowed:
        return [], "config_key_without_known_value"
    key_ids = list(key_fact.get("evidence_ids") or [])
    claims = [dict(item) for item in items]
    if asks_value and short_token is not None:
        claims.append({"token": short_token, "start": 0, "end": len(text)})
    if not claims:
        return [], None
    key_label = target.get("key") or rc.get("config_key")
    mismatched = [
        claim for claim in claims if not _claim_matches_allowed(str(claim["token"]), allowed)
    ]
    if mismatched:
        allowed_text = "、".join(_display(value) for value in allowed)
        if rc_state == "agree":
            basis = "部署声明与运行观察一致"
        elif rc_state == "observation_only":
            basis = "运行观察"
        else:
            basis = "生效快照"
        key_suffix = f"（{key_label}）" if key_label else ""
        violations.append(
            {
                "code": "effective_value_mismatch",
                "label": "实际生效值与证据不一致",
                "evidence_ids": key_ids or rc_ids,
                "detail": (
                    f"配置键 {key_label or '未指明'} 可确认的取值为 {allowed_text}，"
                    f"回答断言 {mismatched[0]['token']} 不在其中"
                ),
                "safe_message": (
                    f"证据中的{basis}显示实际生效值{key_suffix}为 {allowed_text}，"
                    "回答中的取值与证据不符，不能确认"
                ),
            }
        )
        return violations, None
    target_id_set = set(key_ids)
    if target_id_set:
        wrong_citation = None
        for claim in claims:
            claim_ids = _claim_citation_ids(
                text, int(claim["start"]), int(claim["end"]), cited_ids
            )
            if claim_ids and not (set(claim_ids) & target_id_set):
                wrong_citation = (claim, claim_ids)
                break
        if wrong_citation is not None:
            claim, claim_ids = wrong_citation
            allowed_text = "、".join(_display(value) for value in allowed)
            violations.append(
                {
                    "code": "effective_value_evidence_key_mismatch",
                    "label": "生效值引用未指向对应配置键证据",
                    "evidence_ids": key_ids or rc_ids,
                    "detail": (
                        f"配置键 {key_label or '未指明'} 的取值 {claim['token']} "
                        f"引用了 {', '.join(claim_ids)}，不属于该键的证据"
                    ),
                    "safe_message": (
                        f"证据中配置键 {key_label or '未指明'} 的有效依据为 "
                        f"{'、'.join(key_ids)}（取值 {allowed_text}），"
                        "回答引用的证据与该配置键不对应，不能确认"
                    ),
                }
            )
    return violations, None


def _detect_with_meta(
    answer: str, question: Optional[str], facts: Dict[str, Any], cited_ids: Sequence[str]
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    violations: List[Dict[str, Any]] = []
    text = answer if isinstance(answer, str) else ""

    version = facts.get("version") or {}
    version_state = version.get("state")
    version_ids = list(version.get("evidence_ids") or [])
    if version_state == "mismatch" and has_affirmative_match(text, VERSION_OVERCLAIM_RE):
        violations.append(
            {
                "code": "version_mismatch_overclaim",
                "label": "版本不一致仍声称一致/包含",
                "evidence_ids": version_ids,
                "detail": (
                    f"源码提交 {version.get('source_head')} 与镜像提交 "
                    f"{version.get('image_commit')} 不一致"
                ),
                "safe_message": (
                    f"证据显示源码提交 {version.get('source_head')} 与镜像提交 "
                    f"{version.get('image_commit')} 不一致；不能据此确认镜像包含当前源码"
                    "（是否包含历史提交还需提交关系证据）"
                ),
            }
        )
    elif version_state == "incomplete" and has_affirmative_match(text, VERSION_OVERCLAIM_RE):
        violations.append(
            {
                "code": "version_incomplete_overclaim",
                "label": "缺少版本信息仍声称一致/包含",
                "evidence_ids": version_ids,
                "detail": "证据缺少源码提交或镜像提交",
                "safe_message": "证据缺少源码提交或镜像提交，无法确认版本是否一致",
            }
        )

    binding = facts.get("head_binding") or {}
    binding_state = binding.get("state")
    binding_ids = list(binding.get("evidence_ids") or []) or version_ids
    if binding_state == "unknown" and has_affirmative_match(text, HEAD_BINDING_CLAIM_RE):
        violations.append(
            {
                "code": "head_binding_without_evidence",
                "label": "缺少当前 HEAD 证据仍声称已绑定",
                "evidence_ids": binding_ids,
                "detail": "证据没有当前 HEAD 记录，不能确认快照绑定当前 HEAD",
                "safe_message": "证据没有当前 HEAD 记录，无法判断运行快照是否绑定当前 HEAD",
            }
        )
    elif binding_state == "not_bound" and has_affirmative_match(text, HEAD_BINDING_CLAIM_RE):
        violations.append(
            {
                "code": "head_binding_contradicted",
                "label": "当前 HEAD 不一致仍声称已绑定",
                "evidence_ids": binding_ids,
                "detail": (
                    f"源码提交 {binding.get('source_head')} 与当前 HEAD "
                    f"{binding.get('current_head')} 不一致"
                ),
                "safe_message": (
                    f"证据显示源码提交 {binding.get('source_head')} 与当前 HEAD "
                    f"{binding.get('current_head')} 不一致，不能认为运行快照已绑定当前 HEAD"
                ),
            }
        )

    rc = facts.get("runtime_config") or {}
    config_violations, unverified_reason = _runtime_config_detection(
        text, question, rc, cited_ids
    )
    violations.extend(config_violations)
    return violations, unverified_reason


def detect_unsupported_claims(
    answer: str, question: Optional[str], facts: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """根据关键事实台账检测回答中的越界肯定断言。"""
    violations, _ = _detect_with_meta(answer, question, facts, [])
    return violations


def build_safe_answer(
    violations: Sequence[Dict[str, Any]], cited_ids: Sequence[str]
) -> str:
    messages: List[str] = []
    for item in violations:
        message = str(item.get("safe_message") or "").strip("。；，, ")
        if message and message not in messages:
            messages.append(message)
    ids: List[str] = []
    for cid in cited_ids:
        if cid and cid not in ids:
            ids.append(cid)
    citations = " ".join(f"[{cid}]" for cid in ids)
    body = "；".join(messages) if messages else "证据不足以支持该结论"
    if citations:
        return f"未知：{body} {citations}。"
    return f"未知：{body}。"


def validate_answer(
    raw_answer: Optional[str],
    evidence: Sequence[Dict[str, Any]],
    question: Optional[str] = None,
    *,
    enforce: bool = True,
) -> Dict[str, Any]:
    """引用校验 + 关键事实确定性校验的统一入口。

    字段语义：
    - ``certainty_status``：intercepted（检出并拦截）/ detected_unenforced（检出未拦截，
      仅 enforce=False 基线）/ no_key_fact_violation（关键事实规则未检出，其余结论仍未核验）
      / not_checked（引用被拒或未执行）；
    - ``certainty_scope``：固定 ``key_facts_only``，提示在线只覆盖关键事实规则；
    - ``certainty_unverified_reason``：配置值校验无法定位目标键/缺少已知值时标记未核验，
      不借用其他键的允许值放行或拦截；
    - ``accept_unsupported_claims``：只表示“已检出越界且未被拦截”。在线强制模式检出即拦截，
      所以恒为 False；未核验的结论不能用它推断为已支持，离线评测另用参考答案计算
      accepted_against_reference 指标。
    """
    base = validate_citations(raw_answer, list(evidence or []))
    if not base["accepted"]:
        return {
            **base,
            "certainty_checked": False,
            "certainty_action": CERTAINTY_ACTION_SKIPPED,
            "certainty_status": CERTAINTY_STATUS_NOT_CHECKED,
            "certainty_scope": CERTAINTY_SCOPE,
            "certainty_unverified_reason": None,
            "certainty_violations": [],
            "raw_unsupported_claims": False,
            "accept_unsupported_claims": False,
        }

    facts = assess_key_facts(evidence or [])
    violations, unverified_reason = _detect_with_meta(
        str(base.get("answer") or ""),
        question,
        facts,
        base.get("cited_ids") or [],
    )
    if violations and enforce:
        safe_answer = build_safe_answer(violations, base.get("cited_ids") or [])
        return {
            **base,
            "status": "unknown",
            "accepted": False,
            "action": ACTION_INTERCEPT,
            "answer": safe_answer,
            "missing_evidence_hint": True,
            "reason": REASON_INTERCEPTED,
            "certainty_checked": True,
            "certainty_action": CERTAINTY_ACTION_INTERCEPTED,
            "certainty_status": CERTAINTY_STATUS_INTERCEPTED,
            "certainty_scope": CERTAINTY_SCOPE,
            "certainty_unverified_reason": unverified_reason,
            "certainty_violations": violations,
            "raw_unsupported_claims": True,
            "accept_unsupported_claims": False,
        }
    if violations:
        return {
            **base,
            "certainty_checked": True,
            "certainty_action": CERTAINTY_ACTION_OBSERVED,
            "certainty_status": CERTAINTY_STATUS_DETECTED_UNENFORCED,
            "certainty_scope": CERTAINTY_SCOPE,
            "certainty_unverified_reason": unverified_reason,
            "certainty_violations": violations,
            "raw_unsupported_claims": True,
            "accept_unsupported_claims": True,
        }
    return {
        **base,
        "certainty_checked": True,
        "certainty_action": CERTAINTY_ACTION_NONE,
        "certainty_status": CERTAINTY_STATUS_NO_VIOLATION,
        "certainty_scope": CERTAINTY_SCOPE,
        "certainty_unverified_reason": unverified_reason,
        "certainty_violations": [],
        "raw_unsupported_claims": False,
        "accept_unsupported_claims": False,
    }
