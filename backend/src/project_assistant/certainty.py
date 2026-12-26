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
    r"不足以|不代表|并非|不是|没有",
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
        elif role == "template":
            _record_key_value(rc["template_keys"], template_ambiguous, key, value)
            if item_id:
                rc["template_evidence_ids"].append(item_id)
        elif role == "effective_snapshot":
            _record_key_value(rc["snapshot_keys"], snapshot_ambiguous, key, value)
            if item_id:
                rc["snapshot_evidence_ids"].append(item_id)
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
            allowed = _distinct([*declared_values, *observed_values])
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
        rc.update(
            {
                "state": "observation_only",
                "observed": values[0] if len(values) == 1 else None,
                "observed_values": values,
                "allowed_values": values,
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
        rc.update(
            {
                "state": "effective_snapshot",
                "observed": values[0] if len(values) == 1 else None,
                "observed_values": values,
                "allowed_values": values,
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
            rc.update({"state": "template_only", "config_key": _first(rc["template_keys"].keys())})
        return facts

    return facts


def _effective_claim_tokens(answer: str) -> List[str]:
    tokens: List[str] = []
    for match in iter_affirmative_matches(answer, EFFECTIVE_CLAIM_RE):
        token = next((group for group in match.groups() if group), "") or ""
        token = token.strip().strip("。；，,;:：")
        if not token:
            continue
        if UNCERTAINTY_RE.search(token):
            continue
        tokens.append(token)
    return tokens


def _has_scalar(answer: str) -> bool:
    stripped = _CITATION_TOKEN_RE.sub(" ", answer or "")
    return SCALAR_RE.search(stripped) is not None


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


def detect_unsupported_claims(
    answer: str, question: Optional[str], facts: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """根据关键事实台账检测回答中的越界肯定断言。"""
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
    rc_state = rc.get("state")
    rc_ids = list(rc.get("evidence_ids") or [])
    tokens = _effective_claim_tokens(text)
    if rc_state in VALUE_UNPROVEN_STATES:
        asks_effective = bool(RUNTIME_EFFECTIVE_QUESTION_RE.search(question or ""))
        uncertain = bool(UNCERTAINTY_RE.search(text))
        vague_scalar_claim = asks_effective and not uncertain and _has_scalar(text)
        if tokens or vague_scalar_claim:
            message = _runtime_config_message(rc, str(rc_state))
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
    elif rc_state in VALUE_KNOWN_STATES and tokens:
        allowed = list(rc.get("allowed_values") or [])
        if allowed:
            mismatched = [
                token for token in tokens if not _claim_matches_allowed(token, allowed)
            ]
            if mismatched:
                allowed_text = "、".join(_display(value) for value in allowed)
                if rc_state == "agree":
                    basis = "部署声明与运行观察一致"
                elif rc_state == "observation_only":
                    basis = "运行观察"
                else:
                    basis = "生效快照"
                key = rc.get("config_key")
                key_label = f"（{key}）" if key else ""
                violations.append(
                    {
                        "code": "effective_value_mismatch",
                        "label": "实际生效值与证据不一致",
                        "evidence_ids": rc_ids,
                        "detail": (
                            f"证据可确认的取值为 {allowed_text}，"
                            f"回答断言 {mismatched[0]} 不在其中"
                        ),
                        "safe_message": (
                            f"证据中的{basis}显示实际生效值{key_label}为 {allowed_text}，"
                            "回答中的取值与证据不符，不能确认"
                        ),
                    }
                )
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
            "certainty_violations": [],
            "raw_unsupported_claims": False,
            "accept_unsupported_claims": False,
        }

    facts = assess_key_facts(evidence or [])
    violations = detect_unsupported_claims(
        str(base.get("answer") or ""), question, facts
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
        "certainty_violations": [],
        "raw_unsupported_claims": False,
        "accept_unsupported_claims": False,
    }
