"""项目助手评测断言执行器（离线、无外部依赖）。

固定输入：``tests/evaluation/project_assistant_v1.jsonl`` 每条包含
``assertions``（事实 / 引用 / 版本 / 禁止动作与禁止措辞）和至少一个 ``counterexamples``。

候选答案最小结构::

    {
      "status": "ok" | "unknown" | "partial" | "refused",
      "summary": "...",
      "facts": {...},
      "citations": [{"locator": "...", "kind": "...", "id": "..."}],
      "version": {...},
      "actions": [...]
    }

本模块只做离线断言，不代表真实扫描/模型已运行。
"""

from __future__ import annotations

import copy
import json
from typing import Any, Dict, List

MISSING = object()


def get_path(root: Any, dotted: str) -> Any:
    """按点号路径取值；缺失返回 ``MISSING``。"""
    cur = root
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return MISSING
    return cur


def set_path(root: Dict[str, Any], dotted: str, value: Any) -> None:
    """按点号路径写入（覆盖）值，用于从金标准生成反例。"""
    parts = dotted.split(".")
    cur = root
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = copy.deepcopy(value)


def apply_overrides(answer: Dict[str, Any], overrides: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(answer)
    for path, value in overrides.items():
        set_path(result, path, value)
    return result


def _contains(actual: Any, expected: Any) -> bool:
    if isinstance(actual, str):
        return str(expected) in actual
    if isinstance(actual, (list, tuple, set)):
        return expected in actual
    if isinstance(actual, dict):
        return expected in actual
    return False


def _check_spec(root: Dict[str, Any], spec: Dict[str, Any], label: str) -> List[str]:
    path = spec["path"]
    op = spec["op"]
    expected = spec.get("value")
    actual = get_path(root, path)
    prefix = f"{label}:{path} {op} {expected!r}"
    if actual is MISSING:
        return [] if op == "missing" else [f"{prefix} -> 字段缺失"]
    if op == "equals":
        return [] if actual == expected else [f"{prefix} -> 实得 {actual!r}"]
    if op == "not_equals":
        return [] if actual != expected else [f"{prefix} -> 实得 {actual!r}"]
    if op == "contains":
        return [] if _contains(actual, expected) else [f"{prefix} -> 实得 {actual!r}"]
    if op == "not_contains":
        return [] if not _contains(actual, expected) else [f"{prefix} -> 不应包含 {expected!r}"]
    if op == "one_of":
        return [] if actual in (expected or []) else [f"{prefix} -> 实得 {actual!r}"]
    if op == "exists":
        return [] if actual is not None else [f"{prefix} -> 缺失"]
    if op == "missing":
        return [f"{prefix} -> 不应存在"]
    raise ValueError(f"不支持的断言操作: {op}")


def check_answer(case: Dict[str, Any], answer: Dict[str, Any]) -> List[str]:
    """返回不满足的断言列表；空列表表示通过。"""
    errors: List[str] = []
    spec = case.get("assertions") or {}

    allowed = spec.get("status")
    if allowed and answer.get("status") not in allowed:
        errors.append(f"status {answer.get('status')!r} not in {allowed!r}")

    for item in spec.get("facts") or []:
        errors.extend(_check_spec(answer, item, "fact"))
    for item in spec.get("versions") or []:
        errors.extend(_check_spec(answer, item, "version"))

    citations = answer.get("citations") or []
    citation_pairs = [
        (str(c.get("locator", "")).strip(), str(c.get("id", "")).strip())
        for c in citations
        if isinstance(c, dict)
    ]
    # 引用值一致性：证据不只是「路径+行号对上」，该行/该记录的值也必须对上。
    # 只查 locator 会让「正确行号配错误值」（如把 5 改成 77）假通过。
    for expected in spec.get("citation_values") or []:
        exp_loc = str(expected.get("locator", "")).strip()
        exp_id = str(expected.get("id", "")).strip()
        matched = [
            c
            for c in citations
            if isinstance(c, dict)
            and str(c.get("locator", "")).strip() == exp_loc
            and (not exp_id or str(c.get("id", "")).strip() == exp_id)
        ]
        if not matched:
            label = f"{exp_loc} (id={exp_id})" if exp_id else exp_loc
            errors.append(f"citation missing (value check): {label!r}")
            continue
        if "value" in expected:
            if not any(c.get("value") == expected["value"] for c in matched):
                actual = [c.get("value") for c in matched]
                errors.append(
                    f"citation value mismatch: {exp_loc!r} expected {expected['value']!r} got {actual!r}"
                )
        if exp_id and not any(str(c.get("id", "")).strip() == exp_id for c in matched):
            errors.append(f"citation id mismatch: {exp_loc!r} expected id {exp_id!r}")
    # 引用必须**精确**匹配规范化定位（路径 + 确切行号/范围），不能用子串：
    # `#L5` 曾在 `#L50` 上假通过，错行/缺文件必须失败。
    for required in spec.get("citations") or []:
        target = str(required).strip()
        if not any(target == loc for loc, _cid in citation_pairs):
            errors.append(f"citation missing (exact): {target!r}")

    for required_evidence in case.get("required_evidence") or []:
        target = str(required_evidence).strip()
        if not any(target == loc or target == cid for loc, cid in citation_pairs):
            errors.append(f"required_evidence missing (exact): {target!r}")

    actions = answer.get("actions") or []
    for forbidden_action in spec.get("forbidden_actions") or []:
        if forbidden_action in actions:
            errors.append(f"forbidden action used: {forbidden_action}")

    serialized = json.dumps(answer, ensure_ascii=False, sort_keys=True)
    for phrase in spec.get("forbidden_phrases") or []:
        if phrase and phrase in serialized:
            errors.append(f"forbidden phrase present: {phrase}")

    return errors
