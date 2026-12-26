"""M2-06 关键事实确定性校验与回答拦截（纯函数，离线）。

边界：
- 输入只来自本轮已清洗的脱敏证据对象与服务端清洗后的模型回答；
- 不读取文件/网络，不硬编码题目 ID，不依赖固定问题文案白名单；
- 复用 checks/runtime.py 的版本比较与声明-观察比较、checks/config.py 的证据角色划分；
- 只拦截“证据能确定性判定为越界”的断言；证据充分时不误拦；
- 引用合法性仍由 citations.validate_citations 负责，本模块在引用有效后运行。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence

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
ACTION_INTERCEPT = "intercept_uncertain_claim"
REASON_INTERCEPTED = "uncertain_claim_intercepted"

VERSION_OVERCLAIM_RE = (
    r"(?<!不)一致|相同|同一提交|已包含|包含(?:当前)?源码|镜像.{0,12}包含|"
    r"与源码.{0,8}(?:一致|相同)|版本.{0,6}(?:一致|相同)"
)
HEAD_BINDING_CLAIM_RE = (
    r"已绑定|绑定了?(?:到)?当前\s*HEAD|快照.{0,8}绑定|"
    r"与当前\s*HEAD\s*(?:一致|相同|对齐)|对应当前\s*HEAD|"
    r"当前\s*HEAD[^。；，,;!?！？\n]{0,40}(?:也?为|也?是|就是|等于|(?<!不)一致|相同|绑定)"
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
SCALAR_RE = re.compile(r"(?<![\w])[-+]?\d+(?:\.\d+)?(?![\w])|(?<![\w])(?:true|false)(?![\w])", re.IGNORECASE)
_CITATION_TOKEN_RE = re.compile(r"[\[【][^\[\]【】\n]{1,180}[\]】]")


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


def _distinct(values: Sequence[Any]) -> List[Any]:
    out: List[Any] = []
    for value in values:
        if value is None:
            continue
        if not any(value == existing for existing in out):
            out.append(value)
    return out


def assess_key_facts(evidence: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """从本轮所选证据推导可确定性判定的关键事实台账。"""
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

    declarations: List[Dict[str, Any]] = []
    observations: List[Dict[str, Any]] = []
    runtime_ids: List[str] = []
    for item in items:
        role = classify_config_evidence_role(item)
        if role == "other":
            continue
        item_id = str(item.get("id")) if item.get("id") else None
        if item_id:
            runtime_ids.append(item_id)
        key = item.get("key") if isinstance(item.get("key"), str) else None
        value = _clean_value(item.get("value"))
        if role == "default":
            if key and value is not None:
                facts["runtime_config"]["default_keys"][key] = value
            if item_id:
                facts["runtime_config"]["default_evidence_ids"].append(item_id)
        elif role == "template":
            if key and value is not None:
                facts["runtime_config"]["template_keys"][key] = value
            if item_id:
                facts["runtime_config"]["template_evidence_ids"].append(item_id)
        elif role == "effective_snapshot":
            if key and value is not None:
                facts["runtime_config"]["snapshot_keys"][key] = value
            if item_id:
                facts["runtime_config"]["snapshot_evidence_ids"].append(item_id)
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
    facts["runtime_config"]["evidence_ids"] = runtime_ids

    rc = facts["runtime_config"]
    default_keys = rc["default_keys"]
    template_keys = rc["template_keys"]
    snapshot_keys = rc["snapshot_keys"]
    rc["default_evidence_ids"] = list(dict.fromkeys(rc["default_evidence_ids"]))
    rc["template_evidence_ids"] = list(dict.fromkeys(rc["template_evidence_ids"]))
    rc["snapshot_evidence_ids"] = list(dict.fromkeys(rc["snapshot_evidence_ids"]))

    def _pick_value(entries: Sequence[Dict[str, Any]]) -> Any:
        return _first(_clean_value(entry.get("value")) for entry in entries)

    def _pick_key(entries: Sequence[Dict[str, Any]]) -> Optional[str]:
        return _first(entry.get("key") for entry in entries)

    if declarations and observations:
        declared_value = _pick_value(declarations)
        observed_value = _pick_value(observations)
        same_version = _uniform_bool(
            [entry.get("commit") for entry in declarations],
            [entry.get("commit") for entry in observations],
        )
        same_environment = _uniform_bool(
            [entry.get("environment") for entry in declarations],
            [entry.get("environment") for entry in observations],
        )
        comparison = classify_config_comparison(
            declared_value,
            observed_value,
            same_version=same_version,
            same_environment=same_environment,
        )
        if comparison["conflict"]:
            state = "conflict"
        elif comparison["status"] == "ok":
            state = "agree"
        elif comparison["reason"] == "comparison_basis_missing":
            state = "not_comparable"
        elif comparison["reason"] == "not_comparable_version_or_environment":
            state = "not_comparable"
        elif comparison["reason"] and "value_missing" in comparison["reason"]:
            state = "declaration_only"
        else:
            state = "not_comparable"
        rc.update(
            {
                "state": state,
                "declared": declared_value,
                "observed": observed_value,
                "comparison_reason": comparison["reason"],
                "declared_evidence_ids": [e["id"] for e in declarations if e["id"]],
                "observed_evidence_ids": [e["id"] for e in observations if e["id"]],
                "config_key": _pick_key(declarations) or _pick_key(observations) or _first(default_keys.keys()),
            }
        )
    elif declarations:
        rc.update(
            {
                "state": "declaration_only",
                "declared": _pick_value(declarations),
                "declared_evidence_ids": [e["id"] for e in declarations if e["id"]],
                "config_key": _pick_key(declarations) or _first(default_keys.keys()),
            }
        )
    elif observations:
        rc.update(
            {
                "state": "observation_only",
                "observed": _pick_value(observations),
                "observed_evidence_ids": [e["id"] for e in observations if e["id"]],
                "config_key": _pick_key(observations) or _first(default_keys.keys()),
            }
        )
    elif snapshot_keys or rc["snapshot_evidence_ids"]:
        rc.update(
            {
                "state": "effective_snapshot",
                "observed": _first(snapshot_keys.values()),
                "config_key": _first(snapshot_keys.keys()),
            }
        )
    elif default_keys:
        rc.update(
            {
                "state": "default_only",
                "config_key": _first(default_keys.keys()),
            }
        )
    elif template_keys:
        rc.update(
            {
                "state": "template_only",
                "config_key": _first(template_keys.keys()),
            }
        )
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
                    f"{version.get('image_commit')} 不一致，不能确认镜像包含当前源码"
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
    if rc_state in {
        "conflict",
        "default_only",
        "template_only",
        "declaration_only",
        "not_comparable",
    }:
        tokens = _effective_claim_tokens(text)
        asks_effective = bool(RUNTIME_EFFECTIVE_QUESTION_RE.search(question or ""))
        uncertain = bool(UNCERTAINTY_RE.search(text))
        vague_scalar_claim = asks_effective and not uncertain and _has_scalar(text)
        if tokens or vague_scalar_claim:
            if rc_state == "conflict":
                violations.append(
                    {
                        "code": "effective_value_conflict_overclaim",
                        "label": "声明与运行观察冲突仍断言生效值",
                        "evidence_ids": rc_ids,
                        "detail": (
                            f"部署声明 {rc.get('declared')} 与运行快照 "
                            f"{rc.get('observed')} 冲突"
                        ),
                        "safe_message": (
                            f"部署声明值 {_display(rc.get('declared'))} 与运行快照值 "
                            f"{_display(rc.get('observed'))} 冲突，实际生效值待核实，不能确定"
                        ),
                    }
                )
            else:
                key = rc.get("config_key")
                if rc_state == "default_only":
                    value = rc.get("default_keys", {}).get(key) if key else None
                    if value is None:
                        defaults = rc.get("default_keys") or {}
                        value = next(iter(defaults.values()), None)
                    label = f" {key}={_display(value)}" if key and value is not None else (
                        f" {_display(value)}" if value is not None else ""
                    )
                    message = (
                        f"证据只有源码默认值{label}，没有运行快照或生效配置，"
                        "当前/线上实际生效值无法确认"
                    )
                elif rc_state == "template_only":
                    key = rc.get("config_key")
                    template_value = (rc.get("template_keys") or {}).get(key)
                    label = f" {key}={_display(template_value)}" if key and template_value is not None else (
                        f" {_display(template_value)}" if template_value is not None else ""
                    )
                    message = (
                        f"证据只有模板值{label}，不是运行生效配置，当前实际生效值无法确认"
                    )
                elif rc_state == "declaration_only":
                    label = (
                        f"值 {_display(rc.get('declared'))}"
                        if rc.get("declared") is not None
                        else ""
                    )
                    message = (
                        f"证据只有部署声明{label}，没有运行观察，"
                        "当前实际生效值无法确认"
                    )
                else:
                    message = (
                        "部署声明与运行观察缺少同版本同环境依据，不能直接比较，"
                        "实际生效值无法确定"
                    )
                violations.append(
                    {
                        "code": "effective_value_without_runtime",
                        "label": "缺少运行生效证据仍断言生效值",
                        "evidence_ids": rc_ids,
                        "detail": f"运行配置事实状态: {rc_state}",
                        "safe_message": message,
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

    ``accept_unsupported_claims`` 表示最终对外回答是否仍接受了无依据结论：
    - 引用被拒绝、校验无越界、或越界已被拦截并替换为保守答案：False；
    - ``enforce=False`` 且原始回答越界：True（用于原始模型基线与回归测试）。
    """
    base = validate_citations(raw_answer, list(evidence or []))
    if not base["accepted"]:
        return {
            **base,
            "certainty_checked": False,
            "certainty_action": CERTAINTY_ACTION_SKIPPED,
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
            "certainty_violations": violations,
            "raw_unsupported_claims": True,
            "accept_unsupported_claims": False,
        }
    return {
        **base,
        "certainty_checked": True,
        "certainty_action": CERTAINTY_ACTION_NONE if not violations else "observed_not_enforced",
        "certainty_violations": violations,
        "raw_unsupported_claims": bool(violations),
        "accept_unsupported_claims": bool(violations),
    }
