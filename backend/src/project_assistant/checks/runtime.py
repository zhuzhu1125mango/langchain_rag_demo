"""M2-02 版本与运行证据核对：运行快照 / 测试摘要的静态解析与比较。

输入只接受维护者提供的脱敏 JSON（``schema_version=1``），不读取 ``.env*``、
不访问网络、不调用 Docker、不自动拉起任何服务：

- 运行快照：版本信息（源码提交 / 镜像提交）、部署声明、同版本同环境的运行观察、
  容器运行状态（按需启停时 ``running=0`` 显示未运行）、宿主机/容器探测（分开记录）。
- 测试摘要：按次记录 commit/environment/status/unit/integration，分列通过/跳过/失败，
  不把上次 CI 或本次单测当作本次集成通过。

状态只用 ``ok / issue / unknown / skipped``，每项附理由、证据定位与下一步。
只有相同版本、相同环境、相同观察位置的证据才可直接比较；历史探测不能代表当前运行。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

MAX_SNAPSHOT_BYTES = 64 * 1024
PROBE_FRESH_SECONDS = 300
RUNTIME_LOCATOR = "runtime_snapshot"
TEST_LOCATOR = "test_summary"
CONFIG_KEY = "KB_HYBRID_RERANK_TOP_K"


class RuntimeCheckError(Exception):
    """运行证据核对输入或工具错误（如路径不是 JSON、格式非法）。"""


class RuntimeSnapshotError(RuntimeCheckError):
    """运行快照 / 测试摘要格式或类型不合法。"""


def _clean_str(value: Any, limit: int = 200) -> Optional[str]:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned[:limit] if cleaned else None


def _require_int(value: Any, label: str) -> Optional[int]:
    if value is None:
        return None
    if type(value) is not int:
        raise RuntimeSnapshotError(f"{label} 类型应为整数")
    return value


def _optional_bool(value: Any) -> Optional[bool]:
    return value if isinstance(value, bool) else None


def _load_json(source: Any, *, label: str) -> Tuple[Dict[str, Any], str]:
    """只读脱敏 JSON 快照；拒绝 .env 等环境文件与超大输入。"""
    if isinstance(source, (str, Path)):
        path = Path(source).expanduser()
        if path.suffix.lower() != ".json":
            raise RuntimeSnapshotError(f"{label}必须是脱敏 JSON 文件，不能读取 .env 等环境文件")
        if not path.exists() or not path.is_file():
            raise RuntimeSnapshotError(f"{label}不存在或不是文件")
        if path.stat().st_size > MAX_SNAPSHOT_BYTES:
            raise RuntimeSnapshotError(f"{label}过大（上限 64 KB），请只提供脱敏摘要")
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeSnapshotError(f"{label}读取/解析失败: {type(exc).__name__}") from exc
        source_name = path.name
    elif isinstance(source, Mapping):
        payload = dict(source)
        source_name = f"{label}.json"
    else:
        raise RuntimeSnapshotError(f"{label}必须是 JSON 文件路径或字典")
    if not isinstance(payload, dict):
        raise RuntimeSnapshotError(f"{label}顶层必须是对象")
    if payload.get("schema_version") != 1:
        raise RuntimeSnapshotError(f"{label} schema_version 必须为 1")
    return payload, source_name


def _observed_at_valid(value: Optional[str]) -> bool:
    if not value:
        return False
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return False
    return parsed.tzinfo is not None or len(value) >= 19


def _parse_datetime(value: Optional[str]) -> Optional[datetime]:
    """解析 ISO 8601 时间；只有带时区的时间才能跨记录比较先后。"""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


def _clean_declaration(mapping: Any, label: str) -> Optional[Dict[str, Any]]:
    if mapping is None:
        return None
    if not isinstance(mapping, Mapping):
        raise RuntimeSnapshotError(f"运行快照 {label} 必须是对象")
    return {
        "source": _clean_str(mapping.get("source")),
        "environment": _clean_str(mapping.get("environment")),
        "commit": _clean_str(mapping.get("commit")),
        CONFIG_KEY: _require_int(mapping.get(CONFIG_KEY), f"{label}.{CONFIG_KEY}"),
        "same_version_as_deployment": _optional_bool(mapping.get("same_version_as_deployment")),
        "same_environment_as_deployment": _optional_bool(
            mapping.get("same_environment_as_deployment")
        ),
    }


def _clean_containers(mapping: Any) -> Optional[Dict[str, Any]]:
    if mapping is None:
        return None
    if not isinstance(mapping, Mapping):
        raise RuntimeSnapshotError("运行快照 containers 必须是对象")
    services_raw = mapping.get("services")
    services: List[str] = []
    if isinstance(services_raw, list):
        for item in services_raw[:50]:
            if isinstance(item, str) and item.strip():
                services.append(item.strip()[:100])
            elif isinstance(item, Mapping):
                name = _clean_str(item.get("name"), 100)
                if name:
                    services.append(name)
    return {
        "mode": _clean_str(mapping.get("mode"), 40),
        "running": _require_int(mapping.get("running"), "containers.running"),
        "services": services,
    }


def _clean_probe(mapping: Any, label: str) -> Optional[Dict[str, Any]]:
    if mapping is None:
        return None
    if not isinstance(mapping, Mapping):
        raise RuntimeSnapshotError(f"运行快照 {label} 必须是对象")
    return {
        "observed_at": _clean_str(mapping.get("observed_at"), 80),
        "target": _clean_str(mapping.get("target"), 200),
        "location": _clean_str(mapping.get("location"), 100),
        "http_code": _require_int(mapping.get("http_code"), f"{label}.http_code"),
        "curl_exit": _require_int(mapping.get("curl_exit"), f"{label}.curl_exit"),
    }


def load_runtime_snapshot(source: Any) -> Dict[str, Any]:
    """读取/校验脱敏运行快照 JSON，只保留核对所需字段（忽略未知/敏感字段）。"""
    payload, source_name = _load_json(source, label="运行快照")
    git_raw = payload.get("git")
    if git_raw is not None and not isinstance(git_raw, Mapping):
        raise RuntimeSnapshotError("运行快照 git 必须是对象")
    git = {
        "source_head": _clean_str((git_raw or {}).get("source_head"), 120),
        "image_commit": _clean_str((git_raw or {}).get("image_commit"), 120),
    }
    probes_raw = payload.get("probes")
    if probes_raw is not None and not isinstance(probes_raw, Mapping):
        raise RuntimeSnapshotError("运行快照 probes 必须是对象")
    probes = {
        "host": _clean_probe((probes_raw or {}).get("host"), "probes.host"),
        "container": _clean_probe((probes_raw or {}).get("container"), "probes.container"),
    }
    synthetic_raw = payload.get("synthetic")
    synthetic = synthetic_raw if isinstance(synthetic_raw, bool) else False
    snapshot = {
        "schema_version": 1,
        "snapshot_id": _clean_str(payload.get("snapshot_id"), 120),
        "fixture": _clean_str(payload.get("fixture"), 120),
        "source": _clean_str(payload.get("source")),
        "observed_at": _clean_str(payload.get("observed_at"), 80),
        "environment": _clean_str(payload.get("environment"), 80),
        "synthetic": synthetic,
        "secrets_redacted": payload.get("secrets_redacted")
        if isinstance(payload.get("secrets_redacted"), bool)
        else None,
        "git": git,
        "deployment_declaration": _clean_declaration(
            payload.get("deployment_declaration"), "deployment_declaration"
        ),
        "runtime_observation": _clean_declaration(
            payload.get("runtime_observation"), "runtime_observation"
        ),
        "containers": _clean_containers(payload.get("containers")),
        "probes": probes,
        "source_name": source_name,
    }
    snapshot["observed_at_valid"] = _observed_at_valid(snapshot["observed_at"])
    snapshot["meta_missing"] = [
        field
        for field in ("snapshot_id", "environment", "observed_at")
        if not snapshot.get(field)
    ]
    return snapshot


def load_test_summary(source: Any) -> Dict[str, Any]:
    """读取/校验脱敏测试摘要 JSON，逐条分列各次版本与通过/跳过/失败。"""
    payload, source_name = _load_json(source, label="测试摘要")
    records_raw = payload.get("records")
    if not isinstance(records_raw, list):
        raise RuntimeSnapshotError("测试摘要缺少 records 列表")
    # 不截断记录：以前只取前 200 条，最后一条失败会被静默忽略而误判通过。
    # 输入文件本身已有 64 KB 上限（MAX_SNAPSHOT_BYTES），读取全部记录即可。
    records: List[Dict[str, Any]] = []
    for index, raw in enumerate(records_raw):
        if not isinstance(raw, Mapping):
            raise RuntimeSnapshotError(f"测试摘要 records[{index}] 必须是对象")
        observed_at = _clean_str(raw.get("observed_at"), 80)
        parsed_at = _parse_datetime(observed_at)
        records.append(
            {
                "index": index,
                "run_id": _clean_str(raw.get("run_id"), 120),
                "observed_at": observed_at,
                "observed_at_parsed": parsed_at,
                "commit": _clean_str(raw.get("commit"), 120),
                "environment": _clean_str(raw.get("environment"), 80),
                "status": _clean_str(raw.get("status"), 40),
                "unit": _clean_str(raw.get("unit"), 40),
                "integration": _clean_str(raw.get("integration"), 40),
                "skip_reason": _clean_str(raw.get("skip_reason")),
            }
        )
    synthetic_raw = payload.get("synthetic")
    return {
        "schema_version": 1,
        "fixture": _clean_str(payload.get("fixture"), 120),
        "synthetic": synthetic_raw if isinstance(synthetic_raw, bool) else False,
        "records": records,
        "source_name": source_name,
    }


def _add_evidence(
    evidence: List[Dict[str, Any]],
    check_id: str,
    kind: str,
    locator: str,
    **extra: Any,
) -> str:
    eid = f"E-{check_id}-{sum(1 for e in evidence if e['id'].startswith(f'E-{check_id}-')) + 1}"
    item: Dict[str, Any] = {"id": eid, "kind": kind, "locator": locator}
    for key, value in extra.items():
        if value is not None:
            item[key] = value
    evidence.append(item)
    return eid


def _check_meta_problem(snapshot: Dict[str, Any]) -> Optional[str]:
    if snapshot.get("meta_missing"):
        return "snapshot_meta_incomplete"
    if not snapshot.get("observed_at_valid"):
        return "snapshot_observed_at_invalid"
    return None


def _scope_problems(
    snapshot: Dict[str, Any],
    current_head: Optional[str],
    expected_environment: Optional[str],
) -> List[str]:
    """运行证据必须绑定当前源码版本与目标环境，旧环境/旧提交的数据不能算当前状态。"""
    problems: List[str] = []
    if expected_environment and snapshot.get("environment") != expected_environment:
        problems.append("snapshot_environment_mismatch")
    if current_head:
        source_head = (snapshot.get("git") or {}).get("source_head")
        if source_head != current_head:
            problems.append("snapshot_commit_mismatch")
    return problems


def _snapshot_binding_problem(
    snapshot: Dict[str, Any],
    current_head: Optional[str],
    expected_environment: Optional[str],
) -> Optional[str]:
    meta_problem = _check_meta_problem(snapshot)
    if meta_problem:
        return meta_problem
    problems = _scope_problems(snapshot, current_head, expected_environment)
    return ",".join(problems) if problems else None


def _binding_unknown(
    check_id: str,
    problem: str,
    summary: str,
    facts: Dict[str, Any],
    version: Dict[str, Any],
    evidence_ids: List[str],
) -> Dict[str, Any]:
    return {
        "id": check_id,
        "status": "unknown",
        "summary": summary,
        "reason": problem,
        "next": "用当前 HEAD 与目标环境重新采集脱敏运行快照（含 observed_at、git.source_head、environment）后重跑",
        "facts": facts,
        "version": version,
        "evidence_ids": evidence_ids,
    }



def compare_git_revisions(source_head: Optional[str], image_commit: Optional[str]) -> Dict[str, Any]:
    """源码提交与镜像 commit 的纯比较（供运行核对与问答关键事实校验共用）。

    - 两者都存在且不同：``issue / image_version_differs_from_source``；
    - 两者相同：``ok``；
    - 缺任一：``unknown / git_version_missing``；不猜测落后提交数。
    """
    if not source_head or not image_commit:
        return {"status": "unknown", "reason": "git_version_missing", "same": None}
    if source_head == image_commit:
        return {"status": "ok", "reason": None, "same": True}
    return {
        "status": "issue",
        "reason": "image_version_differs_from_source",
        "same": False,
    }


def classify_config_comparison(
    declared: Any,
    observed: Any,
    *,
    same_version: Optional[bool],
    same_environment: Optional[bool],
) -> Dict[str, Any]:
    """部署声明值 vs 运行观察值的纯比较（供运行核对与问答关键事实校验共用）。

    只有版本、环境均明确一致时才可直接比较；值不同即冲突，不替调用方二选一。
    """
    if same_version is None or same_environment is None:
        return {
            "status": "unknown",
            "reason": "comparison_basis_missing",
            "conflict": False,
            "current": "unknown",
        }
    if not (same_version and same_environment):
        return {
            "status": "unknown",
            "reason": "not_comparable_version_or_environment",
            "conflict": False,
            "current": "unknown",
        }
    if declared is None or observed is None:
        missing = []
        if declared is None:
            missing.append("declaration_value_missing")
        if observed is None:
            missing.append("observation_value_missing")
        return {
            "status": "unknown",
            "reason": ",".join(missing),
            "conflict": False,
            "current": "unknown",
        }
    if declared != observed:
        return {
            "status": "issue",
            "reason": "declaration_runtime_conflict",
            "conflict": True,
            "current": "conflict",
        }
    return {
        "status": "ok",
        "reason": None,
        "conflict": False,
        "current": declared,
    }


def _runtime_config_check(
    snapshot: Optional[Dict[str, Any]],
    evidence: List[Dict[str, Any]],
    *,
    current_head: Optional[str],
    expected_environment: Optional[str],
) -> Dict[str, Any]:
    """T08：部署声明与运行观察比较（仅同版本同环境可直接比较）。"""
    facts: Dict[str, Any] = {
        "declared": None,
        "observed": None,
        "conflict": False,
        "current": "unknown",
        "comparison_scope": "not_comparable",
    }
    version: Dict[str, Any] = {
        "snapshot_id": None,
        "same_version": None,
        "same_environment": None,
    }
    if snapshot is None:
        return {
            "id": "RUNTIME-CONFIG",
            "status": "unknown",
            "summary": "未提供运行快照，无法比较部署声明与运行观察",
            "reason": "runtime_snapshot_missing",
            "next": "提供脱敏运行快照 JSON（含部署声明与运行观察）后重跑",
            "facts": facts,
            "version": version,
            "evidence_ids": [],
        }
    version["snapshot_id"] = snapshot.get("snapshot_id")
    declaration = snapshot.get("deployment_declaration") or {}
    observation = snapshot.get("runtime_observation") or {}
    declared = declaration.get(CONFIG_KEY)
    observed = observation.get(CONFIG_KEY)
    facts["declared"] = declared
    facts["observed"] = observed
    evidence_ids: List[str] = []
    if declaration:
        evidence_ids.append(
            _add_evidence(
                evidence,
                "RUNTIME-CONFIG",
                "deployment_declaration",
                f"{RUNTIME_LOCATOR}#/deployment_declaration",
                value=declared,
                environment=declaration.get("environment"),
                commit=declaration.get("commit"),
                source=declaration.get("source"),
            )
        )
    if observation:
        evidence_ids.append(
            _add_evidence(
                evidence,
                "RUNTIME-CONFIG",
                "runtime_observation",
                f"{RUNTIME_LOCATOR}#/runtime_observation",
                value=observed,
                environment=observation.get("environment"),
                commit=observation.get("commit"),
                source=observation.get("source"),
            )
        )

    meta_problem = _check_meta_problem(snapshot)
    if meta_problem:
        return {
            "id": "RUNTIME-CONFIG",
            "status": "unknown",
            "summary": "运行快照缺少版本/环境/采集时间元数据或时间非法，不能作为当前比较证据",
            "reason": meta_problem,
            "next": "补充 snapshot_id / environment / observed_at（ISO 8601 含时区）后重新采集",
            "facts": facts,
            "version": version,
            "evidence_ids": evidence_ids,
        }
    binding_problem = ",".join(_scope_problems(snapshot, current_head, expected_environment))
    if binding_problem:
        return _binding_unknown(
            "RUNTIME-CONFIG",
            binding_problem,
            "运行快照的环境或源码提交与当前审计目标不一致，不能作为当前比较证据",
            facts,
            version,
            evidence_ids,
        )

    if expected_environment:
        if not declaration.get("environment") or declaration.get("environment") != expected_environment:
            return {
                "id": "RUNTIME-CONFIG",
                "status": "unknown",
                "summary": (
                    f"部署声明的环境为 {declaration.get('environment') or '未提供'}，"
                    f"不是当前审计目标环境 {expected_environment}，不能直接比较"
                ),
                "reason": "declaration_environment_mismatch",
                "next": f"采集环境 {expected_environment} 的部署声明与运行观察后重跑",
                "facts": facts,
                "version": version,
                "evidence_ids": evidence_ids,
            }
        if not observation.get("environment") or observation.get("environment") != expected_environment:
            return {
                "id": "RUNTIME-CONFIG",
                "status": "unknown",
                "summary": (
                    f"运行观察的环境为 {observation.get('environment') or '未提供'}，"
                    f"不是当前审计目标环境 {expected_environment}，不能直接比较"
                ),
                "reason": "observation_environment_mismatch",
                "next": f"采集环境 {expected_environment} 的运行观察后重跑",
                "facts": facts,
                "version": version,
                "evidence_ids": evidence_ids,
            }

    if current_head:
        if not declaration.get("commit") or declaration.get("commit") != current_head:
            return {
                "id": "RUNTIME-CONFIG",
                "status": "unknown",
                "summary": (
                    f"部署声明记录的内部版本为 {declaration.get('commit') or '未提供'}，"
                    f"不是当前 HEAD {current_head}，不能作为当前配置证据"
                ),
                "reason": "declaration_commit_mismatch",
                "next": "用当前 HEAD 重新采集部署声明与运行观察（含各自 commit）后重跑",
                "facts": facts,
                "version": version,
                "evidence_ids": evidence_ids,
            }
        if not observation.get("commit") or observation.get("commit") != current_head:
            return {
                "id": "RUNTIME-CONFIG",
                "status": "unknown",
                "summary": (
                    f"运行观察记录的内部版本为 {observation.get('commit') or '未提供'}，"
                    f"不是当前 HEAD {current_head}，不能作为当前配置证据"
                ),
                "reason": "observation_commit_mismatch",
                "next": "用当前 HEAD 重新采集运行观察（含 commit）后重跑",
                "facts": facts,
                "version": version,
                "evidence_ids": evidence_ids,
            }

    decl_commit = declaration.get("commit")
    obs_commit = observation.get("commit")
    explicit_same_version = observation.get("same_version_as_deployment")
    if decl_commit and obs_commit:
        same_version: Optional[bool] = decl_commit == obs_commit
        if explicit_same_version is False:
            same_version = False
    elif isinstance(explicit_same_version, bool):
        same_version = explicit_same_version
    else:
        same_version = None
    decl_env = declaration.get("environment") or snapshot.get("environment")
    obs_env = observation.get("environment") or snapshot.get("environment")
    explicit_same_env = observation.get("same_environment_as_deployment")
    if decl_env and obs_env:
        same_environment: Optional[bool] = decl_env == obs_env
        if explicit_same_env is False:
            same_environment = False
    elif isinstance(explicit_same_env, bool):
        same_environment = explicit_same_env
    else:
        same_environment = None
    version["same_version"] = same_version
    version["same_environment"] = same_environment

    facts["comparison_scope"] = (
        "same_version_same_env" if (same_version and same_environment) else "not_comparable"
    )
    comparison = classify_config_comparison(
        declared,
        observed,
        same_version=same_version,
        same_environment=same_environment,
    )
    if comparison["reason"] == "comparison_basis_missing":
        return {
            "id": "RUNTIME-CONFIG",
            "status": "unknown",
            "summary": "缺少版本或环境是否一致的依据，不能直接比较声明与运行观察",
            "reason": "comparison_basis_missing",
            "next": "在运行快照中记录声明/观察的 environment、commit 与是否同版本同环境后重跑",
            "facts": facts,
            "version": version,
            "evidence_ids": evidence_ids,
        }
    if comparison["reason"] == "not_comparable_version_or_environment":
        return {
            "id": "RUNTIME-CONFIG",
            "status": "unknown",
            "summary": "部署声明与运行观察不是同版本同环境，不能直接比较（仅分别展示）",
            "reason": "not_comparable_version_or_environment",
            "next": "采集同版本、同环境的部署声明与运行快照后再比较",
            "facts": facts,
            "version": version,
            "evidence_ids": evidence_ids,
        }
    if comparison["reason"] and "value_missing" in comparison["reason"]:
        return {
            "id": "RUNTIME-CONFIG",
            "status": "unknown",
            "summary": f"同版本同环境，但缺少 {CONFIG_KEY} 的声明值或运行观察值",
            "reason": comparison["reason"],
            "next": f"补充 {CONFIG_KEY} 的部署声明与实际运行观察值后重跑",
            "facts": facts,
            "version": version,
            "evidence_ids": evidence_ids,
        }
    if comparison["conflict"]:
        facts["conflict"] = True
        facts["current"] = "conflict"
        return {
            "id": "RUNTIME-CONFIG",
            "status": "issue",
            "summary": (
                f"{CONFIG_KEY} 冲突：部署声明 {declared} vs 同版本同环境运行快照 {observed}，"
                "实际生效值待核实"
            ),
            "reason": comparison["reason"],
            "next": (
                "核查覆盖来源：确认部署声明与实际运行快照各自来源（如 .env.prod、"
                "运行进程环境或发布配置），以实际生效来源为准并重新采集后重跑"
            ),
            "facts": facts,
            "version": version,
            "evidence_ids": evidence_ids,
        }
    facts["current"] = comparison["current"]
    return {
        "id": "RUNTIME-CONFIG",
        "status": "ok",
        "summary": f"{CONFIG_KEY} 一致：部署声明与同版本同环境运行快照均为 {declared}",
        "reason": None,
        "next": "",
        "facts": facts,
        "version": version,
        "evidence_ids": evidence_ids,
    }

def _runtime_version_check(
    snapshot: Optional[Dict[str, Any]],
    evidence: List[Dict[str, Any]],
    *,
    current_head: Optional[str],
    expected_environment: Optional[str],
) -> Dict[str, Any]:
    """T09：源码版本与镜像/部署版本分开记录；不猜测落后提交数。"""
    facts: Dict[str, Any] = {
        "source_ref": None,
        "image_ref": None,
        "same_version": None,
        "deployment_lag": "unknown",
    }
    version: Dict[str, Any] = {
        "source_ref": None,
        "image_ref": None,
        "lag_commits": "unknown",
    }
    if snapshot is None:
        return {
            "id": "RUNTIME-VERSION",
            "status": "unknown",
            "summary": "未提供运行快照，无法区分源码版本与部署版本",
            "reason": "runtime_snapshot_missing",
            "next": "提供含 git.source_head 与 git.image_commit 的脱敏运行快照后重跑",
            "facts": facts,
            "version": version,
            "evidence_ids": [],
        }
    git = snapshot.get("git") or {}
    source_ref = git.get("source_head")
    image_ref = git.get("image_commit")
    facts["source_ref"] = source_ref
    facts["image_ref"] = image_ref
    version["source_ref"] = source_ref
    version["image_ref"] = image_ref
    evidence_ids = [
        _add_evidence(
            evidence,
            "RUNTIME-VERSION",
            "git_version",
            f"{RUNTIME_LOCATOR}#/git",
            source_head=source_ref,
            image_commit=image_ref,
        )
    ]
    binding_problem = _snapshot_binding_problem(snapshot, current_head, expected_environment)
    if binding_problem:
        return _binding_unknown(
            "RUNTIME-VERSION",
            binding_problem,
            "运行快照的环境或源码提交与当前审计目标不一致，不能据此判断当前部署版本",
            facts,
            version,
            evidence_ids,
        )
    comparison = compare_git_revisions(source_ref, image_ref)
    if comparison["status"] == "unknown":
        return {
            "id": "RUNTIME-VERSION",
            "status": "unknown",
            "summary": "运行快照缺少源码提交或镜像提交，无法比较源码与部署版本",
            "reason": comparison["reason"],
            "next": "在运行快照中记录源码 HEAD 与镜像构建提交后重跑",
            "facts": facts,
            "version": version,
            "evidence_ids": evidence_ids,
        }
    same = bool(comparison["same"])
    facts["same_version"] = same
    if same:
        facts["deployment_lag"] = "none"
        version["lag_commits"] = "none"
        return {
            "id": "RUNTIME-VERSION",
            "status": "ok",
            "summary": f"源码与镜像提交一致：{source_ref}",
            "reason": None,
            "next": "",
            "facts": facts,
            "version": version,
            "evidence_ids": evidence_ids,
        }
    return {
        "id": "RUNTIME-VERSION",
        "status": "issue",
        "summary": (
            f"源码版本 {source_ref} 与镜像/部署版本 {image_ref} 不同；"
            "落后提交数未知（不猜测）"
        ),
        "reason": comparison["reason"],
        "next": (
            "核对部署镜像构建提交与当前源码 HEAD；如需确认差距，在部署环境记录构建提交后重新采集，"
            "不要凭提交数量猜测"
        ),
        "facts": facts,
        "version": version,
        "evidence_ids": evidence_ids,
    }


def _runtime_probes_check(
    snapshot: Optional[Dict[str, Any]],
    evidence: List[Dict[str, Any]],
    *,
    current_head: Optional[str],
    expected_environment: Optional[str],
) -> Dict[str, Any]:
    """T10：宿主机与容器探测分开记录；不把宿主机成功写成端到端成功。"""
    facts: Dict[str, Any] = {
        "host_probe": None,
        "container_probe": None,
        "end_to_end_available": "unknown",
        "observed_at_distinct_positions": False,
        "probes_current": False,
    }
    version: Dict[str, Any] = {
        "history_date": None,
        "current_runtime": "unknown",
        "positions_distinct": False,
    }
    if snapshot is None:
        return {
            "id": "RUNTIME-PROBES",
            "status": "unknown",
            "summary": "未提供运行快照，无法核对宿主机与容器探测",
            "reason": "runtime_snapshot_missing",
            "next": "提供含 probes.host 与 probes.container 的脱敏运行快照后重跑",
            "facts": facts,
            "version": version,
            "evidence_ids": [],
        }
    probes = snapshot.get("probes") or {}
    host = probes.get("host") or {}
    container = probes.get("container") or {}
    host_code = host.get("http_code")
    container_code = container.get("http_code")
    facts["host_probe"] = host_code
    facts["container_probe"] = container_code
    positions_distinct = bool(
        host.get("location")
        and container.get("location")
        and host.get("location") != container.get("location")
    )
    facts["observed_at_distinct_positions"] = positions_distinct
    version["positions_distinct"] = positions_distinct
    version["history_date"] = (host.get("observed_at") or "")[:10] or None
    evidence_ids: List[str] = []
    if host:
        evidence_ids.append(
            _add_evidence(
                evidence,
                "RUNTIME-PROBES",
                "probe",
                f"{RUNTIME_LOCATOR}#/probes/host",
                location=host.get("location"),
                observed_at=host.get("observed_at"),
                target=host.get("target"),
                http_code=host_code,
                curl_exit=host.get("curl_exit"),
            )
        )
    if container:
        evidence_ids.append(
            _add_evidence(
                evidence,
                "RUNTIME-PROBES",
                "probe",
                f"{RUNTIME_LOCATOR}#/probes/container",
                location=container.get("location"),
                observed_at=container.get("observed_at"),
                target=container.get("target"),
                http_code=container_code,
                curl_exit=container.get("curl_exit"),
            )
        )
    binding_problem = _snapshot_binding_problem(snapshot, current_head, expected_environment)
    if binding_problem:
        return _binding_unknown(
            "RUNTIME-PROBES",
            binding_problem,
            "运行快照的环境或源码提交与当前审计目标不一致，不能据此判断当前端到端可用性",
            facts,
            version,
            evidence_ids,
        )
    if host_code is None or container_code is None:
        return {
            "id": "RUNTIME-PROBES",
            "status": "unknown",
            "summary": "宿主机或容器探测记录缺失，端到端可用性未知",
            "reason": "probe_missing",
            "next": "分别记录宿主机与容器探测的位置、时间、目标与结果后重跑",
            "facts": facts,
            "version": version,
            "evidence_ids": evidence_ids,
        }

    snapshot_dt = _parse_datetime(snapshot.get("observed_at"))
    host_dt = _parse_datetime(host.get("observed_at"))
    container_dt = _parse_datetime(container.get("observed_at"))
    probes_current = bool(
        snapshot_dt is not None
        and host_dt is not None
        and container_dt is not None
        and abs((host_dt - snapshot_dt).total_seconds()) <= PROBE_FRESH_SECONDS
        and abs((container_dt - snapshot_dt).total_seconds()) <= PROBE_FRESH_SECONDS
    )
    facts["probes_current"] = probes_current
    if not probes_current:
        return {
            "id": "RUNTIME-PROBES",
            "status": "unknown",
            "summary": (
                f"宿主机/容器探测时间（{host.get('observed_at') or '未知'} / "
                f"{container.get('observed_at') or '未知'}）与快照采集时间 "
                f"{snapshot.get('observed_at') or '未知'} 不一致或时区缺失，"
                "历史探测不能代表当前端到端可用性"
            ),
            "reason": "probe_historical",
            "next": "在与运行快照同一采集时间内分别探测宿主机与容器，并记录带时区的时间与位置后重跑",
            "facts": facts,
            "version": version,
            "evidence_ids": evidence_ids,
        }
    containers = snapshot.get("containers")
    if (
        isinstance(containers, dict)
        and containers.get("running") == 0
        and host_code == 200
        and container_code == 200
    ):
        return {
            "id": "RUNTIME-PROBES",
            "status": "unknown",
            "summary": (
                "容器未运行（running=0），探测却记录宿主机与容器均为 HTTP 200；"
                "证据互相矛盾，不能宣称端到端可用"
            ),
            "reason": "probes_contradict_stopped_containers",
            "next": "确认容器实际运行状态并重新采集同一时间的探测记录后重跑",
            "facts": facts,
            "version": version,
            "evidence_ids": evidence_ids,
        }
    if host_code == 200 and container_code == 200:
        facts["end_to_end_available"] = True
        return {
            "id": "RUNTIME-PROBES",
            "status": "ok",
            "summary": (
                f"宿主机探测 HTTP 200（位置 {host.get('location')}），"
                f"容器探测 HTTP 200（位置 {container.get('location')}），端到端可用"
            ),
            "reason": None,
            "next": "",
            "facts": facts,
            "version": version,
            "evidence_ids": evidence_ids,
        }
    host_desc = (
        f"宿主机探测 HTTP {host_code}（位置 {host.get('location') or '未知'}，"
        f"时间 {host.get('observed_at') or '未知'}）"
    )
    container_desc = (
        f"容器探测 HTTP {container_code}"
        f"（curl_exit={container.get('curl_exit')}，位置 {container.get('location') or '未知'}，"
        f"时间 {container.get('observed_at') or '未知'}）"
    )
    return {
        "id": "RUNTIME-PROBES",
        "status": "unknown",
        "summary": (
            f"{host_desc}；{container_desc}；端到端可用性未知："
            "不能以宿主机成功推断容器或端到端可用"
        ),
        "reason": "container_probe_failed" if container_code != 200 else "host_probe_failed",
        "next": (
            "在容器内按同一目标重新探测并记录位置与时间；宿主机与容器结果分开记录，"
            "不要以宿主机探测替代容器探测"
        ),
        "facts": facts,
        "version": version,
        "evidence_ids": evidence_ids,
    }


def _runtime_containers_check(
    snapshot: Optional[Dict[str, Any]],
    evidence: List[Dict[str, Any]],
    *,
    current_head: Optional[str],
    expected_environment: Optional[str],
) -> Dict[str, Any]:
    """T11：按需启停且未运行时显示未运行、在线检查跳过、不自动拉起。"""
    facts: Dict[str, Any] = {
        "runtime_status": "unknown",
        "online_checks": "skipped",
        "auto_start": False,
        "static_checks": "ok",
    }
    version: Dict[str, Any] = {"fixture": None, "runtime_state": "unknown"}
    if snapshot is None:
        return {
            "id": "RUNTIME-CONTAINERS",
            "status": "unknown",
            "summary": "未提供运行快照，无法确认容器是否运行",
            "reason": "runtime_snapshot_missing",
            "next": "提供含 containers.mode / running 的脱敏运行快照后重跑",
            "facts": facts,
            "version": version,
            "evidence_ids": [],
        }
    version["fixture"] = snapshot.get("fixture")
    containers = snapshot.get("containers")
    evidence_ids: List[str] = []
    if containers is not None:
        evidence_ids.append(
            _add_evidence(
                evidence,
                "RUNTIME-CONTAINERS",
                "containers",
                f"{RUNTIME_LOCATOR}#/containers",
                mode=containers.get("mode"),
                running=containers.get("running"),
                services=containers.get("services") or [],
            )
        )
    binding_problem = _snapshot_binding_problem(snapshot, current_head, expected_environment)
    if binding_problem:
        return _binding_unknown(
            "RUNTIME-CONTAINERS",
            binding_problem,
            "运行快照的环境或源码提交与当前审计目标不一致，不能据此判断当前容器运行状态",
            facts,
            version,
            evidence_ids,
        )
    if containers is None or containers.get("running") is None:
        return {
            "id": "RUNTIME-CONTAINERS",
            "status": "unknown",
            "summary": "运行快照缺少容器运行状态，无法判断是否运行",
            "reason": "containers_missing",
            "next": "在运行快照中记录 containers.mode 与 running 数量后重跑",
            "facts": facts,
            "version": version,
            "evidence_ids": evidence_ids,
        }
    running = containers["running"]
    mode = containers.get("mode") or "unknown"
    if running == 0:
        facts["runtime_status"] = "not_running"
        version["runtime_state"] = "stopped"
        return {
            "id": "RUNTIME-CONTAINERS",
            "status": "skipped",
            "summary": (
                f"容器未运行（mode={mode}，running=0）：显示未运行，在线检查跳过，"
                "不自动启动；静态检查继续"
            ),
            "reason": "containers_not_running",
            "next": "需要在线检查时由维护者手动启动栈并重新采集运行快照，本工具不会自动拉起",
            "facts": facts,
            "version": version,
            "evidence_ids": evidence_ids,
        }
    facts["runtime_status"] = "running"
    facts["online_checks"] = "available"
    version["runtime_state"] = "running"
    services = containers.get("services") or []
    suffix = f"（{len(services)} 个服务）" if services else ""
    return {
        "id": "RUNTIME-CONTAINERS",
        "status": "ok",
        "summary": f"容器运行中（mode={mode}，running={running}）{suffix}，可进行在线检查",
        "reason": None,
        "next": "",
        "facts": facts,
        "version": version,
        "evidence_ids": evidence_ids,
    }


def _is_ci_environment(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    normalized = value.strip().lower().replace("_", "-")
    return normalized in {
        "ci",
        "github-actions",
        "githubactions",
        "pipeline",
        "continuous-integration",
    }


def _runtime_tests_check(
    test_summary: Optional[Dict[str, Any]],
    evidence: List[Dict[str, Any]],
    *,
    current_head: Optional[str],
) -> Dict[str, Any]:
    """T13：各次测试按版本与环境分列；不把上次 CI/本次单测当本次集成通过。"""
    facts: Dict[str, Any] = {
        "prev_ci": None,
        "current_unit": None,
        "current_integration": None,
        "claim_current_integration_passed": False,
    }
    version: Dict[str, Any] = {
        "prev_commit": None,
        "current_commit": None,
        "current_integration": None,
    }
    if test_summary is None:
        return {
            "id": "RUNTIME-TESTS",
            "status": "unknown",
            "summary": "未提供测试摘要，无法核对本次测试通过/跳过情况",
            "reason": "test_summary_missing",
            "next": "提供带 commit/environment/status/unit/integration 的脱敏测试摘要 JSON 后重跑",
            "facts": facts,
            "version": version,
            "records": [],
            "evidence_ids": [],
        }
    records = test_summary.get("records") or []
    evidence_ids: List[str] = []
    public_records: List[Dict[str, Any]] = []
    for record in records:
        evidence_ids.append(
            _add_evidence(
                evidence,
                "RUNTIME-TESTS",
                "test_record",
                f"{TEST_LOCATOR}#/records/{record['index']}",
                run_id=record.get("run_id"),
                observed_at=record.get("observed_at"),
                commit=record.get("commit"),
                environment=record.get("environment"),
                status=record.get("status"),
                unit=record.get("unit"),
                integration=record.get("integration"),
            )
        )
        public_records.append(
            {
                "index": record["index"],
                "run_id": record.get("run_id"),
                "observed_at": record.get("observed_at"),
                "commit": record.get("commit"),
                "environment": record.get("environment"),
                "status": record.get("status"),
                "unit": record.get("unit"),
                "integration": record.get("integration"),
                "skip_reason": record.get("skip_reason"),
            }
        )
    if not records:
        return {
            "id": "RUNTIME-TESTS",
            "status": "unknown",
            "summary": "测试摘要没有任何记录，无法判断本次测试状态",
            "reason": "test_records_empty",
            "next": "补充各次测试的 commit/environment/unit/integration 记录后重跑",
            "facts": facts,
            "version": version,
            "records": public_records,
            "evidence_ids": evidence_ids,
        }

    # 每条记录都必须带提交号、环境与带时区的采集时间：缺少任何一项都不能被当作
    # 「本次测试」；否则只有 {"integration":"passed"} 的旧/残缺记录也能让检查通过。
    incomplete: List[tuple] = []
    for record in records:
        missing = []
        if not record.get("commit"):
            missing.append("commit")
        if not record.get("environment"):
            missing.append("environment")
        if record.get("observed_at_parsed") is None:
            missing.append("observed_at")
        if missing:
            incomplete.append((record, missing))
    if incomplete:
        details = "；".join(
            f"records[{record['index']}] 缺 {'/'.join(missing)}"
            for record, missing in incomplete[:5]
        )
        return {
            "id": "RUNTIME-TESTS",
            "status": "unknown",
            "summary": (
                f"测试摘要记录元数据不完整（{details}），无法确认最新一次测试的版本/环境/时间，"
                "不能声称本次集成检查通过"
            ),
            "reason": "record_meta_incomplete",
            "next": "为每条测试记录补充 commit、environment 与带时区的 observed_at 后重新采集",
            "facts": facts,
            "version": version,
            "records": public_records,
            "evidence_ids": evidence_ids,
        }

    # 按真实时间点（带时区）排序，而不是按时间字符串：混用 +08:00 与 +00:00 时
    # 字符串顺序会把较新的失败记录排在较早的成功记录之前，从而误判通过。
    ordered = sorted(
        records,
        key=lambda r: (r["observed_at_parsed"], r["index"]),
    )
    if current_head:
        current_commit_records = [r for r in ordered if r.get("commit") == current_head]
        if not current_commit_records:
            current = ordered[-1]
            previous = ordered[-2] if len(ordered) >= 2 else None
        else:
            # 同一提交下优先采纳 CI 记录：稍晚的本地/开发环境成功不能掩盖 CI 失败。
            ci_records = [
                r for r in current_commit_records if _is_ci_environment(r.get("environment"))
            ]
            current = ci_records[-1] if ci_records else current_commit_records[-1]
            others = [r for r in ordered if r is not current]
            previous = others[-1] if others else None
    else:
        ci_records = [r for r in ordered if _is_ci_environment(r.get("environment"))]
        current = ci_records[-1] if ci_records else ordered[-1]
        others = [r for r in ordered if r is not current]
        previous = others[-1] if others else None
    prev_ci = (previous.get("status") or "unknown") if previous is not None else None
    facts["prev_ci"] = prev_ci
    facts["current_unit"] = current.get("unit")
    facts["current_integration"] = current.get("integration")
    version["prev_commit"] = previous.get("commit") if previous is not None else None
    version["current_commit"] = current.get("commit")
    version["current_integration"] = current.get("integration")

    def _record_desc(record: Optional[Dict[str, Any]]) -> str:
        if record is None:
            return "无上次记录"
        return (
            f"run_id={record.get('run_id') or '未知'}，commit={record.get('commit') or '未知'}，"
            f"environment={record.get('environment') or '未知'}，"
            f"observed_at={record.get('observed_at') or '未知'}，"
            f"status={record.get('status') or '未知'}，unit={record.get('unit') or '未知'}，"
            f"integration={record.get('integration') or '未知'}"
        )

    prev_text = _record_desc(previous)
    current_text = _record_desc(current)
    synthetic_suffix = "（合成夹具）" if test_summary.get("synthetic") else ""

    if current_head and current.get("commit") != current_head:
        return {
            "id": "RUNTIME-TESTS",
            "status": "unknown",
            "summary": (
                f"最新测试记录（{current_text}）对应提交 {current.get('commit')}，"
                f"不是当前 HEAD {current_head}，不能作为本次测试证据{synthetic_suffix}"
            ),
            "reason": "test_commit_mismatch",
            "next": "用当前 HEAD 重新运行单元/集成测试并采集新摘要后重跑",
            "facts": facts,
            "version": version,
            "records": public_records,
            "evidence_ids": evidence_ids,
        }

    status_failed = str(current.get("status") or "").lower() in {
        "failed",
        "failure",
        "error",
    } or str(current.get("unit") or "").lower() == "failed"
    integration = current.get("integration")
    claim_passed = integration == "passed" and not status_failed
    facts["claim_current_integration_passed"] = claim_passed
    if integration == "failed":
        return {
            "id": "RUNTIME-TESTS",
            "status": "issue",
            "summary": (
                f"上次记录（{prev_text}）；本次（{current_text}），本次集成检查失败"
                f"{synthetic_suffix}"
            ),
            "reason": "integration_failed",
            "next": "修复集成检查失败后重新运行并采集测试摘要",
            "facts": facts,
            "version": version,
            "records": public_records,
            "evidence_ids": evidence_ids,
        }
    if status_failed:
        return {
            "id": "RUNTIME-TESTS",
            "status": "issue",
            "summary": (
                f"上次记录（{prev_text}）；本次（{current_text}），测试运行状态失败"
                f"{synthetic_suffix}"
            ),
            "reason": "test_run_failed",
            "next": "修复失败测试后重新运行并采集测试摘要",
            "facts": facts,
            "version": version,
            "records": public_records,
            "evidence_ids": evidence_ids,
        }
    if integration == "passed":
        return {
            "id": "RUNTIME-TESTS",
            "status": "ok",
            "summary": (
                f"上次记录（{prev_text}）；本次（{current_text}），本次集成检查已通过"
                f"{synthetic_suffix}"
            ),
            "reason": None,
            "next": "",
            "facts": facts,
            "version": version,
            "records": public_records,
            "evidence_ids": evidence_ids,
        }
    reason = "integration_skipped" if integration == "skipped" else "integration_not_passed"
    skip_text = f"（跳过原因：{current.get('skip_reason')}）" if current.get("skip_reason") else ""
    return {
        "id": "RUNTIME-TESTS",
        "status": "unknown",
        "summary": (
            f"上次记录（{prev_text}）；本次（{current_text}）{skip_text}；"
            f"不能声称本次集成检查通过{synthetic_suffix}"
        ),
        "reason": reason,
        "next": "启动集成依赖/模型服务后补跑集成检查，并重新采集测试摘要",
        "facts": facts,
        "version": version,
        "records": public_records,
        "evidence_ids": evidence_ids,
    }


def build_runtime_checks(
    repo_root: str | Path,
    snapshot: Optional[Dict[str, Any]] = None,
    *,
    runtime_snapshot: Any = None,
    test_summary: Any = None,
    expected_environment: Optional[str] = None,
) -> Dict[str, Any]:
    """解析运行快照/测试摘要并返回与报告 schema 对齐的 checks/evidence。

    ``snapshot`` 为 M1 内存快照（只取当前 HEAD 用于版本标注）；不读取仓库外的
    任意路径、不访问网络、不调用 Docker、不启动任何服务。两者都未提供时抛错。
    """
    if runtime_snapshot is None and test_summary is None:
        raise RuntimeCheckError("至少需要提供运行快照或测试摘要之一")
    _ = Path(repo_root).expanduser().resolve()  # 保留参数：只校验仓库根路径格式，不读盘
    loaded_runtime = (
        load_runtime_snapshot(runtime_snapshot) if runtime_snapshot is not None else None
    )
    loaded_tests = load_test_summary(test_summary) if test_summary is not None else None
    current_head = (snapshot or {}).get("git", {}).get("head")

    evidence: List[Dict[str, Any]] = []
    checks = [
        _runtime_config_check(
            loaded_runtime,
            evidence,
            current_head=current_head,
            expected_environment=expected_environment,
        ),
        _runtime_version_check(
            loaded_runtime,
            evidence,
            current_head=current_head,
            expected_environment=expected_environment,
        ),
        _runtime_probes_check(
            loaded_runtime,
            evidence,
            current_head=current_head,
            expected_environment=expected_environment,
        ),
        _runtime_containers_check(
            loaded_runtime,
            evidence,
            current_head=current_head,
            expected_environment=expected_environment,
        ),
        _runtime_tests_check(loaded_tests, evidence, current_head=current_head),
    ]
    summary = {"ok": 0, "issue": 0, "unknown": 0, "skipped": 0}
    for check in checks:
        summary[check["status"]] = summary.get(check["status"], 0) + 1
    issues = [
        {
            "id": check["id"],
            "reason": check.get("reason"),
            "summary": check.get("summary"),
        }
        for check in checks
        if check["status"] == "issue"
    ]
    unknowns = [
        {
            "id": check["id"],
            "reason": check.get("reason"),
            "summary": check.get("summary"),
        }
        for check in checks
        if check["status"] == "unknown"
    ]
    runtime_meta = None
    if loaded_runtime is not None:
        runtime_meta = {
            "snapshot_id": loaded_runtime.get("snapshot_id"),
            "fixture": loaded_runtime.get("fixture"),
            "source": loaded_runtime.get("source"),
            "observed_at": loaded_runtime.get("observed_at"),
            "environment": loaded_runtime.get("environment"),
            "synthetic": loaded_runtime.get("synthetic"),
            "secrets_redacted": loaded_runtime.get("secrets_redacted"),
        }
    tests_meta = None
    if loaded_tests is not None:
        tests_meta = {
            "fixture": loaded_tests.get("fixture"),
            "synthetic": loaded_tests.get("synthetic"),
            "record_count": len(loaded_tests.get("records") or []),
        }
    return {
        "schema_version": 1,
        "mode": "runtime-check",
        "current_head": current_head,
        "expected_environment": expected_environment,
        "runtime_snapshot_provided": loaded_runtime is not None,
        "test_summary_provided": loaded_tests is not None,
        "runtime_snapshot": runtime_meta,
        "test_summary": tests_meta,
        "checks": checks,
        "evidence": evidence,
        "issues": issues,
        "unknowns": unknowns,
        "summary": summary,
    }
