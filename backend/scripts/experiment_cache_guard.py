"""M3 实验采集的缓存与后端实例隔离守卫（review-bcb6e37 A0）。

设计原则：
- 采集器绝不连接 Redis、绝不执行 FLUSHDB 或删除任何 Redis 键，也不读取/传递 Redis 密码；
- 实验后端必须显式以 SEMANTIC_CACHE_ENABLED=false 启动（精确匹配与语义缓存读写全部关闭）；
- 每次提问前后都核验目标后端就是指定实验实例（app_instance_id），且响应 Trace 中带有
  后端运行时观测到的缓存关闭与实例标识（runtime_observed / retrieval_evidence.config）；
- 任何实例不符、缓存未证明关闭、缓存命中、缺检索/生成阶段的样本一律判无效，不计入有效样本。
"""

from __future__ import annotations

from typing import Any, Dict, List

import requests


class ExperimentGuardError(RuntimeError):
    """实验缓存或实例守卫拒绝继续采集。"""

    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def assert_experiment_backend(
    session: requests.Session,
    base_url: str,
    expected_instance_id: str,
    timeout: float = 10.0,
) -> Dict[str, Any]:
    """调用后端 /health 验证：可达、是指定实验实例、语义缓存总开关已关闭。

    不读取也不修改任何共享 Redis；不满足条件立即抛 ExperimentGuardError。
    """
    if not expected_instance_id or not str(expected_instance_id).strip():
        raise ExperimentGuardError("expected_instance_id_missing", "必须显式指定实验后端实例标识")
    url = base_url.rstrip("/") + "/health"
    try:
        resp = session.get(url, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        raise ExperimentGuardError("health_unreachable", f"{type(exc).__name__}: {exc}") from exc
    if resp.status_code != 200:
        raise ExperimentGuardError("health_http_error", f"status={resp.status_code}")
    try:
        body = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise ExperimentGuardError("health_invalid_json", str(exc)) from exc
    if not isinstance(body, dict):
        raise ExperimentGuardError("health_invalid_body", type(body).__name__)
    actual_id = body.get("app_instance_id")
    if not isinstance(actual_id, str) or not actual_id or actual_id != expected_instance_id:
        raise ExperimentGuardError(
            "instance_mismatch", f"expected={expected_instance_id!r} actual={actual_id!r}"
        )
    if body.get("semantic_cache_enabled") is not False:
        raise ExperimentGuardError(
            "semantic_cache_not_disabled", f"semantic_cache_enabled={body.get('semantic_cache_enabled')!r}"
        )
    return {
        "app_instance_id": actual_id,
        "semantic_cache_enabled": False,
        "cache_policy": "backend_cache_disabled_no_redis_flush",
    }


def inspect_trace_cache_and_instance(trace: Dict[str, Any], expected_instance_id: str) -> List[str]:
    """核验单条已落库 Trace 的缓存隔离与实例身份（返回失败原因码列表，空列表为通过）。"""
    reasons: List[str] = []
    if not isinstance(trace, dict) or not trace:
        return ["trace_empty"]

    # 1. 任何缓存回放/命中标志都判无效
    if trace.get("semantic_cache_hit"):
        reasons.append("semantic_cache_hit_reported")
    stages = trace.get("stages") or []
    stage_names = {s.get("name") for s in stages if isinstance(s, dict)}
    # 缓存命中回放会跳过正常 generate；缺少正常检索/生成阶段同样不允许计入有效样本
    if "generate" not in stage_names or "kb_retrieval" not in stage_names:
        reasons.append("pipeline_not_executed_short_circuit")

    # 2. retrieval_evidence.config 中的配置快照必须明确记录缓存关闭
    rev = trace.get("retrieval_evidence") or {}
    cfg = rev.get("config") or {} if isinstance(rev, dict) else {}
    if not isinstance(cfg, dict) or cfg.get("SEMANTIC_CACHE_ENABLED") is not False:
        reasons.append("retrieval_config_cache_not_false")

    # 3. 生成阶段运行时观测：缓存关闭 + 当前 Trace 确实由指定实验后端实例生成
    obs = None
    for s in stages:
        if isinstance(s, dict) and s.get("name") == "runtime_observed":
            obs = s.get("detail") if isinstance(s.get("detail"), dict) else None
    if obs is None:
        reasons.append("runtime_observed_missing")
    else:
        if obs.get("semantic_cache_enabled") is not False:
            reasons.append("runtime_observed_cache_not_false")
        if obs.get("app_instance_id") != expected_instance_id:
            reasons.append("runtime_observed_instance_mismatch")
    if not expected_instance_id:
        reasons.append("expected_instance_id_empty")
    return reasons
