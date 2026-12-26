"""M2-01 配置核对：源码定义 / 模板 / 文档 / 脱敏配置快照。

支持的配置项（roadmap §3 M2-01 首批）：
``TOP_K``、``KB_HYBRID_RERANK_TOP_K``、``KB_SECTION_EXPAND_ENABLED``、
``KB_MULTI_QUERY_ENABLED``。

边界：
- 源码定义：只对 ``backend/src/config.py`` 做 AST 静态解析（不 import、不执行）；
- 模板：只读允许的模板文件（如 ``.env.example``，由 ``classify_path`` 判定为
  ``env_template``），不读取 ``.env`` / ``.env.prod`` 等真实环境文件；
- 文档：只扫描 M1 快照中已纳入的 Markdown 文本，提取提及与配置指南默认值；
- 脱敏快照：只接受 JSON（``schema_version=1``，``values`` 只含目标键的 int/bool），
  其他键/疑似凭据字段直接丢弃，不进入结果、证据或错误文案；
- 状态只用 ``ok / issue / unknown / skipped``，每项附理由与证据定位。
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from src.project_assistant.snapshot import _safe_target, classify_path

TARGET_KEYS = (
    "TOP_K",
    "KB_HYBRID_RERANK_TOP_K",
    "KB_SECTION_EXPAND_ENABLED",
    "KB_MULTI_QUERY_ENABLED",
)
TARGET_TYPES = {
    "TOP_K": int,
    "KB_HYBRID_RERANK_TOP_K": int,
    "KB_SECTION_EXPAND_ENABLED": bool,
    "KB_MULTI_QUERY_ENABLED": bool,
}
CONFIG_PATH = "backend/src/config.py"
# 证据角色：与 _evaluate_key 的层次一致——源码定义/模板只是默认值或模板值，
# 只有未标记历史且已绑定的快照才代表运行生效值；部署声明仍不等于实际生效。
CONFIG_DEFAULT_EVIDENCE_KINDS = frozenset({"config", "source"})
CONFIG_TEMPLATE_EVIDENCE_KINDS = frozenset({"template"})
CONFIG_EFFECTIVE_SNAPSHOT_KINDS = frozenset({"snapshot"})


def classify_config_evidence_role(item: Mapping[str, Any]) -> str:
    """把单条证据对象归类为配置核对中的角色，供问答关键事实校验复用。"""
    if not isinstance(item, Mapping):
        return "other"
    kind = str(item.get("kind") or "").strip().lower()
    if kind in CONFIG_DEFAULT_EVIDENCE_KINDS:
        return "default"
    if kind in CONFIG_TEMPLATE_EVIDENCE_KINDS:
        return "template"
    if kind in CONFIG_EFFECTIVE_SNAPSHOT_KINDS:
        return "historical_snapshot" if item.get("historical") is True else "effective_snapshot"
    if kind == "deployment_declaration":
        return "declaration"
    if kind == "runtime_observation":
        return "runtime_observation"
    if kind in {"doc", "document"}:
        return "doc"
    return "other"


TEMPLATE_PATH = ".env.example"
CONFIG_GUIDE_PATH = "docs/guide/configuration.md"
MAX_SNAPSHOT_BYTES = 64 * 1024
MAX_DOC_MENTIONS = 5

_ACTIVE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")
_COMMENT_RE = re.compile(r"^\s*#\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")
_INLINE_COMMENT_RE = re.compile(r"\s+#.*$")


class ConfigCheckError(Exception):
    """配置核对输入或工具错误（如模板路径不被允许）。"""


class ConfigSnapshotError(ConfigCheckError):
    """脱敏配置快照格式/类型不合法。"""


def _key_pattern(key: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![A-Za-z0-9_]){re.escape(key)}(?![A-Za-z0-9_])")


def parse_config_definitions(
    source_text: str, *, path: str = CONFIG_PATH, keys: Iterable[str] = TARGET_KEYS
) -> Dict[str, Dict[str, Any]]:
    """AST 静态提取目标配置字段的字面量默认值与定位（不 import）。"""
    wanted = set(keys)
    try:
        tree = ast.parse(source_text, filename=path)
    except SyntaxError as exc:
        raise ConfigCheckError(f"配置定义无法解析: {exc}") from exc
    found: Dict[str, Dict[str, Any]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.AnnAssign) or not isinstance(node.target, ast.Name):
            continue
        name = node.target.id
        if name not in wanted or name in found:
            continue
        annotation = ast.unparse(node.annotation) if node.annotation else ""
        value: Any = None
        literal_error: Optional[str] = None
        if node.value is None:
            literal_error = "no_default"
        else:
            try:
                value = ast.literal_eval(node.value)
            except (ValueError, SyntaxError, TypeError):
                literal_error = "non_literal_default"
        expected_type = TARGET_TYPES.get(name)
        if literal_error is None and expected_type is not None:
            if expected_type is bool and type(value) is not bool:
                literal_error = "default_type_mismatch"
            elif expected_type is int and type(value) is not int:
                literal_error = "default_type_mismatch"
        found[name] = {
            "key": name,
            "value": value,
            "annotation": annotation,
            "locator": f"{path}#L{node.lineno}",
            "line": node.lineno,
            "literal_error": literal_error,
        }
    return found


def _parse_value_text(text: str, expected_type: type) -> Any:
    cleaned = text.strip().strip("`").strip()
    if expected_type is bool:
        lowered = cleaned.lower()
        if lowered in {"true", "1", "yes", "on"}:
            return True
        if lowered in {"false", "0", "no", "off"}:
            return False
        raise ValueError(f"无法解析为布尔值: {cleaned[:20]}")
    if expected_type is int:
        if re.fullmatch(r"[+-]?\d+", cleaned):
            return int(cleaned)
        raise ValueError(f"无法解析为整数: {cleaned[:20]}")
    raise ValueError(f"不支持的配置类型: {expected_type}")


def parse_env_template(
    template_text: str,
    *,
    path: str = TEMPLATE_PATH,
    keys: Iterable[str] = TARGET_KEYS,
) -> Dict[str, Dict[str, Any]]:
    """解析环境模板中的目标键（未注释优先，其次注释形式），只保留目标键。"""
    wanted = set(keys)
    found: Dict[str, Dict[str, Any]] = {}
    for lineno, line in enumerate(template_text.splitlines(), start=1):
        active = True
        match = _ACTIVE_RE.match(line)
        if not match:
            match = _COMMENT_RE.match(line)
            active = False
        if not match:
            continue
        key = match.group(1)
        if key not in wanted:
            # 其他键（可能含凭据）不读取、不保存
            continue
        rest = match.group(2).strip()
        value_text = _INLINE_COMMENT_RE.sub("", " " + rest).strip() if " #" in rest or "\t#" in rest else rest
        if value_text.startswith("#"):
            value_text = ""
        entry = {
            "key": key,
            "documented": True,
            "active": active,
            "value_text": value_text,
            "line": lineno,
            "locator": f"{path}#L{lineno}",
        }
        if key not in found:
            found[key] = entry
        elif active and not found[key]["active"]:
            found[key] = entry
    return found


def _extract_guide_default(raw_cell: str) -> Tuple[Any, Optional[str]]:
    cleaned = raw_cell.strip()
    if not cleaned or cleaned in {"-", "—", "空"}:
        return None, None
    token = cleaned.split()[0].strip("`*_") if cleaned.split() else ""
    token = token.strip("（）()")
    lowered = token.lower()
    if lowered in {"true", "false"}:
        return lowered == "true", None
    if re.fullmatch(r"[+-]?\d+", token):
        return int(token), None
    return None, cleaned[:80]


def scan_docs(
    contents: Mapping[str, str],
    *,
    keys: Iterable[str] = TARGET_KEYS,
    guide_path: str = CONFIG_GUIDE_PATH,
) -> Dict[str, Dict[str, Any]]:
    """从 M1 快照的 Markdown 内容中提取目标键提及与配置指南默认值。"""
    wanted = list(keys)
    patterns = {key: _key_pattern(key) for key in wanted}
    mentions: Dict[str, List[Dict[str, Any]]] = {key: [] for key in wanted}
    guide_defaults: Dict[str, Dict[str, Any]] = {}
    for path in sorted(contents):
        if not path.endswith((".md", ".markdown")):
            continue
        text = contents[path]
        for lineno, line in enumerate(text.splitlines(), start=1):
            for key in wanted:
                if not patterns[key].search(line):
                    continue
                mention = {
                    "path": path,
                    "line": lineno,
                    "locator": f"{path}#L{lineno}",
                    "kind": "doc",
                }
                if path == guide_path and line.strip().startswith("|"):
                    cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
                    if (
                        len(cells) >= 3
                        and patterns[key].search(cells[0])
                        and not any(
                            other != key and patterns[other].search(cells[0]) for other in wanted
                        )
                    ):
                        parsed, raw = _extract_guide_default(cells[2])
                        mention["guide_default_raw"] = (cells[2] or "").strip()[:80]
                        if parsed is not None or raw is not None:
                            guide_defaults[key] = {
                                "value": parsed,
                                "raw": mention["guide_default_raw"],
                                "locator": mention["locator"],
                            }
                mentions[key].append(mention)
    result: Dict[str, Dict[str, Any]] = {}
    for key in wanted:
        ordered = sorted(
            mentions[key],
            key=lambda item: (0 if item["path"] == guide_path else 1, item["path"], item["line"]),
        )
        result[key] = {
            "present": bool(ordered),
            "mentions": ordered[:MAX_DOC_MENTIONS],
            "mention_count": len(ordered),
            "guide_default": guide_defaults.get(key),
        }
    return result


def load_config_snapshot(source: Any) -> Dict[str, Any]:
    """读取/校验维护者提供的脱敏配置快照 JSON（拒绝环境文件路径）。

    合法格式::

        {"schema_version": 1, "environment": "prod", "commit": "...",
         "observed_at": "...", "source": "用户提供",
         "values": {"TOP_K": 3, "KB_HYBRID_RERANK_TOP_K": 3,
                    "KB_SECTION_EXPAND_ENABLED": true,
                    "KB_MULTI_QUERY_ENABLED": false}}

    ``values`` 只保留目标键并校验类型；其他键（如凭据）直接丢弃、不进入任何输出。
    """
    if isinstance(source, (str, Path)):
        path = Path(source).expanduser()
        if path.suffix.lower() != ".json":
            raise ConfigSnapshotError("配置快照必须是脱敏 JSON 文件，不能读取 .env 等环境文件")
        if not path.exists() or not path.is_file():
            raise ConfigSnapshotError("配置快照不存在或不是文件")
        if path.stat().st_size > MAX_SNAPSHOT_BYTES:
            raise ConfigSnapshotError("配置快照过大（上限 64 KB），请只提供目标键")
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ConfigSnapshotError(f"配置快照读取/解析失败: {type(exc).__name__}") from exc
    elif isinstance(source, Mapping):
        payload = dict(source)
    else:
        raise ConfigSnapshotError("配置快照必须是 JSON 文件路径或字典")

    if payload.get("schema_version") != 1:
        raise ConfigSnapshotError("配置快照 schema_version 必须为 1")
    values = payload.get("values")
    if not isinstance(values, Mapping):
        raise ConfigSnapshotError("配置快照缺少 values 对象")
    def _clean_target_values(mapping: Mapping[str, Any], label: str) -> Dict[str, Any]:
        clean: Dict[str, Any] = {}
        for key in TARGET_KEYS:
            if key not in mapping:
                continue
            value = mapping[key]
            expected = TARGET_TYPES[key]
            if expected is bool:
                if type(value) is not bool:
                    raise ConfigSnapshotError(f"配置快照 {label} {key} 类型应为布尔值")
            elif type(value) is not int:
                raise ConfigSnapshotError(f"配置快照 {label} {key} 类型应为整数")
            clean[key] = value
        return clean

    clean_values = _clean_target_values(values, "values")
    declared_raw = payload.get("declared_values") or {}
    if not isinstance(declared_raw, Mapping):
        raise ConfigSnapshotError("配置快照 declared_values 必须是对象")
    declared_values = _clean_target_values(declared_raw, "declared_values")
    meta: Dict[str, str] = {}
    for field in ("environment", "commit", "observed_at", "source"):
        raw = payload.get(field)
        if isinstance(raw, str) and raw.strip():
            meta[field] = raw.strip()[:200]
    meta_missing = [field for field in ("environment", "commit", "observed_at") if field not in meta]
    observed_at_valid = False
    if "observed_at" in meta:
        try:
            parsed_dt = datetime.fromisoformat(meta["observed_at"])
            observed_at_valid = parsed_dt.tzinfo is not None or len(meta["observed_at"]) >= 19
        except ValueError:
            observed_at_valid = False
    source_kind = "unspecified"
    if "source" in meta:
        lowered = meta["source"].lower()
        if re.search(r"\b(?:synthetic|fixture|mock|fake|sample|test)\b", lowered) or any(
            token in lowered for token in ("示例", "合成", "测试")
        ):
            source_kind = "synthetic"
        else:
            source_kind = "declared"
    return {
        "schema_version": 1,
        "values": clean_values,
        "declared_values": declared_values,
        "meta_missing": meta_missing,
        "observed_at_valid": observed_at_valid,
        "source_kind": source_kind,
        **meta,
    }


def _value_repr(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _evaluate_key(
    key: str,
    definition: Optional[Dict[str, Any]],
    template_entry: Optional[Dict[str, Any]],
    docs_info: Dict[str, Any],
    snapshot: Optional[Dict[str, Any]],
    *,
    config_path: str,
    template_path: str,
    template_stale: bool = False,
    current_head: Optional[str] = None,
    expected_environment: Optional[str] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    expected_type = TARGET_TYPES[key]
    reasons: List[str] = []
    evidence: List[Dict[str, Any]] = []
    static_status = "ok"

    def add_evidence(kind: str, locator: str, value: Any = None, **extra: Any) -> str:
        eid = f"E-CFG-{key}-{len(evidence) + 1}"
        item = {"id": eid, "kind": kind, "key": key, "locator": locator}
        if value is not None:
            item["value"] = value
        item.update(extra)
        evidence.append(item)
        return eid

    def merge_status(new_status: str) -> None:
        nonlocal static_status
        order = {"ok": 0, "unknown": 1, "issue": 2}
        if order[new_status] > order[static_status]:
            static_status = new_status

    # 1) 源码定义
    if definition is None:
        reasons.append("definition_missing")
        merge_status("issue")
    elif definition.get("literal_error"):
        reasons.append(f"definition_{definition['literal_error']}")
        merge_status("issue")
        add_evidence("source", definition["locator"])
    else:
        add_evidence("source", definition["locator"], definition["value"])

    # 2) 模板（取自扫描快照中的非敏感条目；磁盘内容变化只由摘要比对提示重扫）
    template_value: Any = None
    template_parsed = False
    if template_entry is None:
        reasons.append("template_missing_key")
        merge_status("issue")
    else:
        raw_text = template_entry.get("value_text") or ""
        try:
            template_value = _parse_value_text(raw_text, expected_type)
            template_parsed = True
        except ValueError:
            reasons.append("template_value_unparsable")
            merge_status("issue")
        add_evidence(
            "template",
            template_entry["locator"],
            template_value if template_parsed else None,
            active=template_entry.get("active"),
        )
        if (
            template_parsed
            and definition is not None
            and not definition.get("literal_error")
            and template_value != definition["value"]
        ):
            reasons.append("template_default_mismatch")
            merge_status("issue")
    if template_stale:
        reasons.append("template_changed_since_scan")
        merge_status("unknown")

    # 3) 文档
    doc_default_conflict = False
    if docs_info.get("guide_default") and docs_info["guide_default"].get("value") is not None:
        guide_value = docs_info["guide_default"]["value"]
        if (
            definition is not None
            and not definition.get("literal_error")
            and guide_value != definition["value"]
        ):
            reasons.append("doc_default_mismatch")
            merge_status("issue")
            doc_default_conflict = True
    for mention in docs_info.get("mentions") or []:
        add_evidence("doc", mention["locator"])
    if not docs_info.get("present"):
        reasons.append("doc_mention_missing")
        merge_status("unknown")

    # 4) 脱敏配置快照：必须与当前扫描版本/必要元数据绑定才代表「当前生效值」
    snapshot_info: Dict[str, Any] = {"provided": snapshot is not None}
    effective_status = "unknown"
    binding_problem: Optional[str] = None
    if snapshot is None:
        reasons.append("config_snapshot_missing")
    else:
        for field in ("environment", "commit", "observed_at", "source"):
            if field in snapshot:
                snapshot_info[field] = snapshot[field]
        meta_missing = snapshot.get("meta_missing") or [
            field for field in ("environment", "commit", "observed_at") if field not in snapshot
        ]
        snapshot_info["meta_missing"] = list(meta_missing)
        commit = snapshot.get("commit")
        commit_matches = bool(commit and current_head and commit == current_head)
        env_mismatch = bool(
            expected_environment
            and snapshot.get("environment")
            and snapshot.get("environment") != expected_environment
        )
        if expected_environment:
            snapshot_info["expected_environment"] = expected_environment
        snapshot_info["commit_matches_current"] = commit_matches
        observed_at_valid = bool(snapshot.get("observed_at_valid"))
        if "observed_at" in snapshot:
            snapshot_info["observed_at_valid"] = observed_at_valid
        source_kind = snapshot.get("source_kind") or "unspecified"
        snapshot_info["source_kind"] = source_kind
        if meta_missing:
            binding_problem = "snapshot_meta_incomplete"
        elif not observed_at_valid:
            binding_problem = "snapshot_observed_at_invalid"
        elif not commit_matches:
            binding_problem = "snapshot_commit_mismatch"
        elif env_mismatch:
            binding_problem = "snapshot_environment_mismatch"
        elif source_kind == "synthetic":
            binding_problem = "snapshot_source_synthetic"
        elif source_kind == "unspecified":
            binding_problem = "snapshot_source_missing"
        if binding_problem:
            reasons.append(binding_problem)
            snapshot_info["historical"] = True

        if key not in snapshot["values"]:
            reasons.append("snapshot_key_missing")
            snapshot_info["present"] = False
        else:
            value = snapshot["values"][key]
            snapshot_info["present"] = True
            snapshot_info["value"] = value
            snapshot_info["locator"] = f"snapshot#values.{key}"
            add_evidence(
                "snapshot",
                f"snapshot#values.{key}",
                value,
                historical=bool(binding_problem),
            )
            if definition is not None and not definition.get("literal_error"):
                matches = value == definition["value"]
                snapshot_info["matches_default"] = matches
                snapshot_info["override"] = not matches
            if binding_problem:
                snapshot_info["matches_current"] = False
                effective_status = "unknown"
            else:
                declared_values = snapshot.get("declared_values") or {}
                if key in declared_values:
                    declared = declared_values[key]
                    snapshot_info["declared_value"] = declared
                    snapshot_info["declared_matches_observed"] = declared == value
                    if declared != value:
                        reasons.append("declared_vs_observed_conflict")
                        snapshot_info["conflict"] = True
                        snapshot_info["actual_value_pending"] = True
                        effective_status = "issue"
                    else:
                        effective_status = "ok"
                else:
                    effective_status = "ok"
                snapshot_info["matches_current"] = effective_status == "ok"

    if static_status == "issue" or effective_status == "issue":
        status = "issue"
    elif static_status == "unknown" or effective_status != "ok":
        status = "unknown"
    else:
        status = "ok"

    parts = []
    if definition and not definition.get("literal_error"):
        parts.append(f"源码默认 {_value_repr(definition['value'])}（{definition['locator']}）")
    else:
        parts.append("源码定义缺失或非字面量")
    if template_entry is not None:
        parts.append(
            f"模板 {template_path} 记载 {_value_repr(template_value) if template_parsed else '无法解析'}"
            f"（{template_entry['locator']}）"
        )
    else:
        parts.append("模板未记载该键")
    parts.append(f"文档提及 {docs_info.get('mention_count', 0)} 处")
    if snapshot is None:
        parts.append("当前生效值未知（未提供脱敏配置快照）")
    elif key not in snapshot["values"]:
        parts.append("当前生效值未知（快照未包含该键）")
    elif binding_problem:
        parts.append(
            f"快照记录值 {_value_repr(snapshot['values'][key])}（仅历史/未绑定当前版本: {binding_problem}），"
            "当前生效值未知"
        )
    elif snapshot_info.get("conflict"):
        parts.append(
            f"快照记录值 {_value_repr(snapshot['values'][key])} 与部署声明值 "
            f"{_value_repr(snapshot_info.get('declared_value'))} 冲突（实际值待核实；待核查覆盖来源）"
        )
    elif snapshot_info.get("override") is True and definition and not definition.get("literal_error"):
        parts.append(
            f"快照生效值 {_value_repr(snapshot['values'][key])}（覆盖源码默认，版本/环境/时间已绑定当前扫描）"
        )
    elif snapshot_info.get("matches_default") is True and definition and not definition.get("literal_error"):
        parts.append(f"快照生效值 {_value_repr(snapshot['values'][key])}（与源码默认一致，已绑定当前扫描）")
    else:
        parts.append(f"快照生效值 {_value_repr(snapshot['values'][key])}")

    if snapshot_info.get("conflict"):
        next_step = "核查覆盖来源：部署声明与实际运行快照不一致（如 .env.prod 或运行进程配置）后重跑"
    elif status == "issue":
        next_step = "核对源码定义、模板与配置指南默认值（配置快照只提供脱敏目标键）后重跑"
    elif status == "unknown":
        if template_stale:
            next_step = "模板在扫描后已变化，重新扫描仓库后再核对"
        elif snapshot is None:
            next_step = "导入仅含目标键的脱敏配置快照 JSON 后重跑"
        elif binding_problem == "snapshot_meta_incomplete":
            next_step = "在脱敏快照中补充 environment / commit / observed_at 后重跑"
        elif binding_problem == "snapshot_observed_at_invalid":
            next_step = "用合法的 ISO 8601 日期时间（含时区）填写 observed_at 后重跑"
        elif binding_problem == "snapshot_source_synthetic":
            next_step = "合成/测试样本不能作为当前生效值证据；请用维护者提供的真实脱敏快照后重跑"
        elif binding_problem == "snapshot_source_missing":
            next_step = "在脱敏快照中补充 source（采集来源）后重跑"
        elif binding_problem == "snapshot_commit_mismatch":
            next_step = "用当前 HEAD 重新采集脱敏配置快照 JSON 后重跑"
        elif binding_problem == "snapshot_environment_mismatch":
            next_step = "用匹配的目标环境重新采集脱敏配置快照 JSON 后重跑"
        elif key not in snapshot["values"]:
            next_step = "在脱敏快照 values 中补充该键或确认未配置"
        else:
            next_step = "补充配置文档或在 config.py 确认默认值后重跑"
    else:
        next_step = ""

    unique_reasons = sorted(set(reasons))
    check = {
        "id": f"CFG-{key}",
        "key": key,
        "status": status,
        "static_status": static_status,
        "effective_status": effective_status if snapshot is not None else "unknown",
        "summary": "；".join(parts),
        "reason": ",".join(unique_reasons) if unique_reasons else None,
        "next": next_step,
        "definition": (
            {
                "value": definition["value"],
                "annotation": definition["annotation"],
                "locator": definition["locator"],
                "literal_error": definition["literal_error"],
            }
            if definition
            else None
        ),
        "template": (
            {
                "documented": True,
                "active": template_entry["active"],
                "value_text": template_entry["value_text"],
                "value": template_value if template_parsed else None,
                "locator": template_entry["locator"],
            }
            if template_entry
            else None
        ),
        "docs": {
            "present": docs_info.get("present", False),
            "mention_count": docs_info.get("mention_count", 0),
            "mentions": docs_info.get("mentions") or [],
            "guide_default": docs_info.get("guide_default"),
            "guide_default_conflict": doc_default_conflict,
        },
        "snapshot": snapshot_info,
        "evidence_ids": [item["id"] for item in evidence],
    }
    return check, evidence


def _templates_from_snapshot_entries(
    entries: Mapping[str, Any], path: str
) -> Dict[str, Dict[str, Any]]:
    """从 M1 快照中已提取的非敏感模板条目还原目标键模板信息。"""
    out: Dict[str, Dict[str, Any]] = {}
    for key in TARGET_KEYS:
        entry = entries.get(key)
        if not isinstance(entry, Mapping):
            continue
        line = entry.get("line")
        if not isinstance(line, int):
            continue
        out[key] = {
            "key": key,
            "documented": True,
            "active": bool(entry.get("active")),
            "value_text": entry.get("value_text") or "",
            "line": line,
            "locator": f"{path}#L{line}",
        }
    return out


def build_config_checks(
    repo_root: str | Path,
    snapshot: Dict[str, Any],
    *,
    config_snapshot: Any = None,
    config_path: str = CONFIG_PATH,
    template_path: str = TEMPLATE_PATH,
    expected_environment: Optional[str] = None,
) -> Dict[str, Any]:
    """核对目标配置项并返回与报告 schema 对齐的 checks/evidence。

    ``snapshot`` 为 M1 内存快照（需含 ``contents`` 映射）；``config_snapshot`` 为
    脱敏快照路径/字典（缺省则当前生效值标记 unknown）。不读取任何真实环境文件。
    """
    root = Path(repo_root).expanduser().resolve()
    contents: Mapping[str, str] = snapshot.get("contents") or {}
    source_text = contents.get(config_path)
    if source_text is None:
        raise ConfigCheckError(f"M1 快照未包含配置定义文本: {config_path}")
    definitions = parse_config_definitions(source_text, path=config_path)

    kind, reason = classify_path(template_path)
    if kind != "env_template":
        raise ConfigCheckError(
            f"模板路径必须是允许的环境模板（如 .env.example），拒绝读取: {template_path} ({reason})"
        )
    template_target, bad = _safe_target(root, template_path)
    if bad is not None or template_target is None:
        raise ConfigCheckError(f"模板路径未通过安全校验: {template_path} ({bad})")
    scope_files = {item.get("path"): item for item in snapshot.get("scope", {}).get("files", [])}
    snapshot_template_entry = scope_files.get(template_path)
    template_stale = False
    template_binding: Dict[str, Any] = {"present_in_snapshot": bool(snapshot_template_entry)}
    if snapshot_template_entry is not None and snapshot_template_entry.get("kind") == "env_template":
        # 优先使用扫描时提取的脱敏模板条目，不在核对时重读磁盘改数据
        templates = _templates_from_snapshot_entries(
            snapshot_template_entry.get("template_entries") or {}, template_path
        )
        snapshot_sha = snapshot_template_entry.get("sha256")
        disk_sha: Optional[str] = None
        if template_target.is_file():
            try:
                disk_sha = hashlib.sha256(template_target.read_bytes()).hexdigest()
            except OSError:
                disk_sha = None
        template_binding.update(
            {"sha256": snapshot_sha, "disk_sha256": disk_sha}
        )
        if disk_sha is not None and snapshot_sha and disk_sha != snapshot_sha:
            template_stale = True
        template_binding["disk_matches_snapshot"] = (
            bool(disk_sha == snapshot_sha) if disk_sha is not None else None
        )
        template_binding["stale"] = template_stale
    else:
        # 快照未包含模板：不直接读磁盘绕过扫描边界，按模板缺项处理
        templates = {}
        template_binding["reason"] = "template_not_in_scan_snapshot"

    docs = scan_docs(contents)
    loaded_snapshot = load_config_snapshot(config_snapshot) if config_snapshot is not None else None
    current_head = snapshot.get("git", {}).get("head")

    checks: List[Dict[str, Any]] = []
    evidence: List[Dict[str, Any]] = []
    for key in TARGET_KEYS:
        check, key_evidence = _evaluate_key(
            key,
            definitions.get(key),
            templates.get(key),
            docs.get(key, {}),
            loaded_snapshot,
            config_path=config_path,
            template_path=template_path,
            template_stale=template_stale,
            current_head=current_head,
            expected_environment=expected_environment,
        )
        checks.append(check)
        evidence.extend(key_evidence)

    summary = {"ok": 0, "issue": 0, "unknown": 0, "skipped": 0}
    for check in checks:
        summary[check["status"]] = summary.get(check["status"], 0) + 1
    issues = [
        {"id": check["id"], "key": check["key"], "reason": check["reason"]}
        for check in checks
        if check["status"] == "issue"
    ]
    unknowns = [
        {"id": check["id"], "key": check["key"], "reason": check["reason"]}
        for check in checks
        if check["status"] == "unknown"
    ]
    return {
        "schema_version": 1,
        "mode": "config-check",
        "target_keys": list(TARGET_KEYS),
        "current_head": current_head,
        "expected_environment": expected_environment,
        "template_binding": template_binding,
        "snapshot_provided": loaded_snapshot is not None,
        "snapshot_meta": (
            {
                k: v
                for k, v in loaded_snapshot.items()
                if k not in ("values", "declared_values", "observed_at_valid", "source_kind")
            }
            if loaded_snapshot is not None
            else None
        ),
        "checks": checks,
        "evidence": evidence,
        "issues": issues,
        "unknowns": unknowns,
        "summary": summary,
    }
