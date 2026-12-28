"""把两份 collect_section_scores.py 报告转换为 VIS-7C 统一单变量对照报告。

契约（显式、不猜测）：
- 输入是 collect_section_scores.py --out 生成的 JSON（包含 config / runtime_config /
  thresholds / records / summary / attribution）；
- 每侧选择 baseline（不回填基准）或 simulation（按显式 --*-threshold 选阈值单元）；
  报告含多个阈值且未显式给阈值时直接报错，不猜测阈值；
- 逐题逐轮按真实轮号配对：新采集报告使用 `round_runs`（round/status/coverage/runtime/
  run_path）；旧报告只有压缩后的 coverage_runs 且 failed_runs>0 时，失败轮次位置未知，
  保持未知/不可比，不猜测轮次；
- 覆盖率只接受有限且位于 [0, 1] 的数值；coverage == 1.0 => hit，0 <= coverage < 1 => miss；
  未启用 answer、失败、复用、无效覆盖率保留各自状态，不伪造 hit/miss；
- 逐题逐轮核对实际生效配置、知识库范围、预期事实、真实触发路径与固定证据；
  人工 --fixed-json 不能覆盖真实运行证据，冲突完整传递给前端阻断字段；
- 稳定题目标识优先使用显式 question_id / id；缺失时以问题文本哈希作为身份键，
  同名重复记录不丢弃，冲突完整保留；
- 来源状态按输入分别记录（real / synthetic / historical_replay / unknown），任一侧
  合成时全局 synthetic=true 且保留两侧独立状态，未知不默认真实；
- 真实轮次解析统一走 resolve_round_runs：同轮重复内容冲突保留原始记录并标不可比，
  完全重复显式告警，非法/计划外轮号不忽略也不扩充计划；
- 触发路径按被测变量与两侧语义核对：重排回退/零候选/仅 dense/字段 null/缓存/生成失败/
  未实际触发均记入 attribution_conflicts（独立于配置可比与结果可比），阻断归因；
- 固定配置区分人工声明与两侧真实运行证据确认（fixed_verification）；
- 默认拒绝覆盖已有输出文件，输出路径不得指向任一输入文件，并发写入仅允许一次成功。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

CONVERTER_VERSION = "m3-03b-2"

SWITCH_KEYS = (
    "top_k",
    "kb_enable_hybrid_search",
    "kb_rerank_enabled",
    "kb_rerank_top_k",
    "kb_rerank_provider",
    "kb_rerank_model",
    "kb_multi_query_enabled",
    "kb_multi_query_rerank_max_subquery",
    "kb_multi_query_channel_top_k",
    "search_enable_multi_query",
    "kb_neighbor_expand_enabled",
    "kb_section_expand_enabled",
    "kb_table_fold_enabled",
    "kb_section_expand_min_section_score",
    "kb_section_expand_skip_score",
    "kb_section_expand_title_gap",
)

CELL_RUNTIME_TO_SWITCH = {
    "top_k": "top_k",
    "multi_query_enabled": "kb_multi_query_enabled",
    "multi_query_rerank_max_subquery": "kb_multi_query_rerank_max_subquery",
    "rerank_enabled": "kb_rerank_enabled",
    "rerank_top_k": "kb_rerank_top_k",
    "section_expand_enabled": "kb_section_expand_enabled",
    "section_expand_title_gap": "kb_section_expand_title_gap",
    "section_expand_skip_score": "kb_section_expand_skip_score",
    "section_expand_min_section_score": "kb_section_expand_min_section_score",
}

TRIGGER_PATH_KEYS = (
    "rewritten_queries",
    "multi_query_attempted",
    "multi_query_rewrite_error",
    "rerank_branch",
    "rerank_candidates",
    "score_sources",
    "rerank_fallback",
    "semantic_cache_hit",
    "generation_failed",
)

SOURCE_KIND_LABELS = {
    "real": "真实采集",
    "synthetic": "合成数据",
    "historical_replay": "历史回放",
    "mixed": "混合来源",
    "unknown": "未知来源",
}


class ConversionError(ValueError):
    """输入报告或参数不满足转换契约。"""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _canonical(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return repr(value)


def _same_value(left: Any, right: Any) -> bool:
    return _canonical(left) == _canonical(right)


def _valid_coverage(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0.0 or number > 1.0:
        return None
    return number


def _normalize_source_kind(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if not text:
        return None
    if text in ("real", "collected", "live"):
        return "real"
    if text in ("synthetic", "simulated", "mock", "fixture"):
        return "synthetic"
    if text in ("historical_replay", "replay", "historical"):
        return "historical_replay"
    return "unknown"


def _source_status(data: Dict[str, Any]) -> str:
    source = data.get("source")
    kind: Optional[str] = None
    if isinstance(source, dict):
        kind = _normalize_source_kind(
            source.get("kind") or source.get("source_kind") or source.get("type")
        )
    elif isinstance(source, str):
        kind = _normalize_source_kind(source)
    if kind is None:
        kind = _normalize_source_kind(data.get("source_kind"))
    if kind is None:
        # 旧版转换器固定写过 synthetic=false，不能据此推断真实来源。
        if data.get("synthetic") is True:
            kind = "synthetic"
        else:
            kind = "unknown"
    if data.get("synthetic") is True:
        kind = "synthetic"
    return kind


def _combined_source_kind(baseline: str, variant: str) -> str:
    if baseline == variant:
        return baseline
    if baseline == "unknown" and variant == "unknown":
        return "unknown"
    return "mixed"


def _collected_at(data: Dict[str, Any]) -> Optional[str]:
    candidates = [data.get("collected_at")]
    source = data.get("source")
    if isinstance(source, dict):
        candidates.append(source.get("collected_at"))
    runtime = data.get("runtime_config")
    if isinstance(runtime, dict):
        candidates.append(runtime.get("collected_at"))
    candidates.append(data.get("generated_at"))
    for item in candidates:
        if isinstance(item, str) and item.strip():
            return item.strip()
    return None


def _collector_version(data: Dict[str, Any]) -> Optional[str]:
    value = data.get("collector_version")
    if isinstance(value, str) and value.strip():
        return value.strip()
    runtime = data.get("runtime_config")
    if isinstance(runtime, dict):
        runtime_value = runtime.get("collector_version")
        if isinstance(runtime_value, str) and runtime_value.strip():
            return runtime_value.strip()
    return None


def _report_thresholds(data: Dict[str, Any]) -> List[float]:
    thresholds = data.get("thresholds")
    if not isinstance(thresholds, list) or not thresholds:
        runtime = data.get("runtime_config")
        if isinstance(runtime, dict):
            thresholds = runtime.get("thresholds")
    if not isinstance(thresholds, list):
        thresholds = []
    result: List[float] = []
    for item in thresholds:
        try:
            result.append(float(item))
        except (TypeError, ValueError):
            continue
    return result


def _resolve_threshold(data: Dict[str, Any], explicit: Optional[float], label: str) -> float:
    if explicit is not None:
        return float(explicit)
    thresholds = _report_thresholds(data)
    if len(thresholds) == 1:
        return thresholds[0]
    if not thresholds:
        raise ConversionError(f"{label} 报告未包含 thresholds，无法选择 simulation 单元。")
    raise ConversionError(
        f"{label} 报告包含多个阈值 {thresholds}，请显式指定 --{label}-threshold，不猜测。"
    )


def select_cell(record: Dict[str, Any], mode: str, threshold: Optional[float]) -> Optional[Dict[str, Any]]:
    if mode == "baseline":
        cell = record.get("baseline")
        return cell if isinstance(cell, dict) else None
    if mode == "simulation":
        simulations = record.get("simulations")
        if not isinstance(simulations, dict):
            return None
        for key, value in simulations.items():
            try:
                if threshold is not None and abs(float(key) - float(threshold)) < 1e-9:
                    return value if isinstance(value, dict) else None
            except (TypeError, ValueError):
                continue
        return None
    raise ConversionError(f"未知单元模式：{mode}")


def _record_identity(record: Dict[str, Any]) -> Tuple[str, Optional[str]]:
    explicit = str(
        record.get("question_id") or record.get("id") or record.get("question_key") or ""
    ).strip()
    question = str(record.get("question") or "").strip()
    if explicit:
        return f"id:{explicit}", explicit
    if question:
        digest = hashlib.sha256(question.encode("utf-8")).hexdigest()[:16]
        return f"text:{digest}", None
    return "", None


def _round_entry_signature(entry: Dict[str, Any]) -> str:
    """逐轮记录的内容签名：用于判定同轮重复是完全重复还是内容冲突。"""
    return _canonical(
        {
            "round": entry.get("round"),
            "status": entry.get("status"),
            "coverage": entry.get("coverage"),
            "failed": entry.get("failed"),
            "error": entry.get("error"),
            "reused_from": entry.get("reused_from"),
            "note": entry.get("note"),
            "runtime": entry.get("runtime"),
            "run_path": entry.get("run_path"),
        }
    )


def resolve_round_runs(cell: Dict[str, Any], planned_rounds: int) -> Dict[str, Any]:
    """统一真实轮次解析入口：解析、校验与冲突检测只在这里做一次。

    - round_runs：按真实 round 号分组；同轮重复且内容完全一致时显式告警并保留一条，
      内容冲突时标不可比并保留全部原始记录（按内容排序，结果不依赖输入顺序）；
    - 非法轮号（bool/非整数/<1）与超出计划的轮号记录为冲突，不忽略也不扩充计划；
    - 旧 runtime_runs / coverage_runs 保持兼容，失败轮次位置未知时不猜测。
    """
    result: Dict[str, Any] = {
        "mode": "none",
        "entries": {},
        "duplicate_conflicts": [],
        "duplicate_identical": [],
        "invalid_rounds": [],
        "out_of_plan_rounds": [],
        "raw_conflicts": [],
    }
    round_runs = cell.get("round_runs")
    if isinstance(round_runs, list) and round_runs:
        result["mode"] = "round_runs"
        grouped: Dict[int, List[Dict[str, Any]]] = {}
        for entry in round_runs:
            if not isinstance(entry, dict):
                result["invalid_rounds"].append({"raw_round": None, "entry": entry})
                continue
            raw_round = entry.get("round")
            if isinstance(raw_round, bool) or not isinstance(raw_round, int) or raw_round < 1:
                result["invalid_rounds"].append({"raw_round": raw_round, "entry": entry})
                continue
            if planned_rounds >= 1 and raw_round > planned_rounds:
                result["out_of_plan_rounds"].append(raw_round)
            grouped.setdefault(raw_round, []).append(entry)
        for round_number in sorted(grouped):
            entries = grouped[round_number]
            signatures = {_round_entry_signature(item) for item in entries}
            if len(signatures) == 1:
                if len(entries) > 1:
                    result["duplicate_identical"].append(round_number)
                result["entries"][round_number] = entries[0]
            else:
                result["duplicate_conflicts"].append(round_number)
                result["raw_conflicts"].append(
                    {
                        "round": round_number,
                        "kind": "duplicate_conflict",
                        "entries": sorted(entries, key=_round_entry_signature),
                    }
                )
        result["invalid_rounds"].sort(key=lambda item: _canonical(item))
        result["out_of_plan_rounds"] = sorted(set(result["out_of_plan_rounds"]))
        for item in result["invalid_rounds"]:
            result["raw_conflicts"].append(
                {
                    "round": item.get("raw_round"),
                    "kind": "invalid_round",
                    "entries": [item.get("entry")],
                }
            )
        for round_number in result["out_of_plan_rounds"]:
            result["raw_conflicts"].append(
                {
                    "round": round_number,
                    "kind": "out_of_plan_round",
                    "entries": sorted(grouped.get(round_number, []), key=_round_entry_signature),
                }
            )
        return result
    legacy_runs = cell.get("runtime_runs")
    if isinstance(legacy_runs, list) and legacy_runs:
        result["mode"] = "runtime_runs"
        for index, runtime in enumerate(legacy_runs, 1):
            if isinstance(runtime, dict):
                result["entries"][index] = {
                    "round": index,
                    "runtime": runtime,
                    "run_path": None,
                    "status": None,
                    "coverage": None,
                }
        return result
    if isinstance(cell.get("coverage_runs"), list):
        result["mode"] = "coverage_runs"
    return result


def _actual_switches_from_runtime(runtime: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(runtime, dict):
        return {}
    switches: Dict[str, Any] = {}
    for source_key, target_key in CELL_RUNTIME_TO_SWITCH.items():
        if source_key in runtime:
            switches[target_key] = runtime[source_key]
    return switches


def _cell_has_execution(
    cell: Dict[str, Any], round_number: int, resolution: Optional[Dict[str, Any]] = None
) -> bool:
    resolution = resolution or resolve_round_runs(cell, 0)
    if resolution["mode"] == "round_runs":
        return (
            round_number in resolution["entries"]
            or round_number in resolution["duplicate_conflicts"]
        )
    runs = cell.get("coverage_runs")
    if isinstance(runs, list) and len(runs) >= round_number:
        return True
    if int(cell.get("failed_runs") or 0) > 0:
        return True
    return cell.get("coverage") is not None


PATH_NULLABLE_KEYS = ("multi_query_rewrite_error",)
PATH_REQUIRED_NON_NULL_KEYS = tuple(
    key for key in TRIGGER_PATH_KEYS if key not in PATH_NULLABLE_KEYS
)
VALID_RERANK_EXECUTION_BRANCHES = ("single", "multi_max_subquery")


def _validate_round_path(
    side_label: str,
    display: str,
    round_number: int,
    runtime_round: Dict[str, Any],
    run_path: Dict[str, Any],
    switches: Dict[str, Any],
    status: Optional[str],
) -> List[str]:
    """按被测变量与两侧语义核对一轮实际触发路径，返回归因证据冲突。"""
    issues: List[str] = []
    prefix = f"{side_label} 题目 {display} 第 {round_number} 轮"
    missing_or_null = [
        key
        for key in PATH_REQUIRED_NON_NULL_KEYS
        if key not in run_path or run_path.get(key) is None
    ]
    if missing_or_null:
        issues.append(f"{prefix}真实触发路径字段缺失或为 null：" + "、".join(missing_or_null))
    if isinstance(runtime_round, dict) and run_path:
        runtime_path = {
            key: runtime_round[key] for key in TRIGGER_PATH_KEYS if key in runtime_round
        }
        mismatched = [
            key
            for key in TRIGGER_PATH_KEYS
            if key in run_path
            and key in runtime_path
            and not _same_value(run_path[key], runtime_path[key])
        ]
        if mismatched:
            issues.append(f"{prefix}run_path 与 runtime 不一致：" + "、".join(mismatched))

    sources_raw = run_path.get("score_sources")
    if sources_raw is not None and not isinstance(sources_raw, list):
        issues.append(f"{prefix}score_sources 类型非法：{sources_raw!r}")
        sources: List[str] = []
    else:
        sources = [str(item) for item in (sources_raw or [])]
    rewritten_raw = run_path.get("rewritten_queries")
    if rewritten_raw is not None and not isinstance(rewritten_raw, list):
        issues.append(f"{prefix}rewritten_queries 类型非法：{rewritten_raw!r}")
        rewritten: List[Any] = []
    else:
        rewritten = list(rewritten_raw or [])
    candidates = run_path.get("rerank_candidates")
    candidates_valid = isinstance(candidates, int) and not isinstance(candidates, bool)
    if candidates is not None and not candidates_valid:
        issues.append(f"{prefix}rerank_candidates 类型非法：{candidates!r}")
    branch = run_path.get("rerank_branch")
    if branch is not None and not isinstance(branch, str):
        issues.append(f"{prefix}rerank_branch 类型非法：{branch!r}")
    for bool_key in (
        "multi_query_attempted",
        "rerank_fallback",
        "semantic_cache_hit",
        "generation_failed",
    ):
        value = run_path.get(bool_key)
        if value is not None and not isinstance(value, bool):
            issues.append(f"{prefix}{bool_key} 类型非法：{value!r}")
    if run_path.get("semantic_cache_hit") is True:
        issues.append(f"{prefix}命中语义缓存，结果非独立执行")
    if run_path.get("generation_failed") is True:
        issues.append(f"{prefix}生成失败，结果非有效执行")

    normalized_status = str(status or "").strip().lower()
    if normalized_status in ("failed", "not_run", "reused", "invalid"):
        return list(dict.fromkeys(issues))

    rerank_enabled = switches.get("kb_rerank_enabled")
    if rerank_enabled is True:
        if run_path.get("rerank_fallback") is True:
            issues.append(f"{prefix}重排回退（rerank_fallback=true），重排未实际执行")
        if branch not in VALID_RERANK_EXECUTION_BRANCHES:
            issues.append(f"{prefix}重排分支 {branch!r} 非有效执行分支")
        if not candidates_valid or candidates <= 0:
            issues.append(f"{prefix}重排候选数 {candidates!r} 无效或为 0，重排未实际执行")
        if not sources or any(source in ("dense", "rrf") for source in sources):
            issues.append(f"{prefix}分数来源 {sources!r} 表明重排未实际生效")
        if not any(source == "rerank" for source in sources):
            issues.append(f"{prefix}分数来源 {sources!r} 缺少 rerank 实际执行证据")
        if (
            switches.get("kb_multi_query_rerank_max_subquery") is True
            and len(rewritten) > 1
            and branch != "multi_max_subquery"
        ):
            issues.append(f"{prefix}子查询感知重排分支应为 multi_max_subquery，实际 {branch!r}")
    elif rerank_enabled is False:
        if "rerank" in sources:
            issues.append(f"{prefix}重排未开启但分数来源包含 rerank，路径互相矛盾")
        if candidates_valid and candidates > 0:
            issues.append(f"{prefix}重排未开启但候选数为 {candidates}，路径互相矛盾")
        if not sources:
            issues.append(f"{prefix}score_sources 为空，无法确认实际检索路径")
        if branch == "multi_max_subquery":
            issues.append(f"{prefix}重排未开启但分支为 multi_max_subquery，路径互相矛盾")

    if switches.get("kb_multi_query_enabled") is True:
        if run_path.get("multi_query_attempted") is not True:
            issues.append(f"{prefix}多查询开关开启但未实际尝试改写")
        if run_path.get("multi_query_rewrite_error"):
            issues.append(
                f"{prefix}多查询改写失败（{run_path.get('multi_query_rewrite_error')!r}），未实际执行"
            )
        if len(rewritten) <= 1:
            issues.append(f"{prefix}多查询未产生多个子查询（rewritten_queries={len(rewritten)}）")
    if switches.get("kb_multi_query_rerank_max_subquery") is True:
        if len(rewritten) <= 1:
            issues.append(f"{prefix}子查询感知重排未触发（rewritten_queries={len(rewritten)}）")
        elif rerank_enabled is True and branch != "multi_max_subquery":
            issues.append(
                f"{prefix}子查询感知重排未进入 multi_max_subquery 分支（实际 {branch!r}）"
            )
    if (
        switches.get("kb_section_expand_enabled") is True
        and isinstance(runtime_round, dict)
        and runtime_round.get("section_expand_enabled") is False
    ):
        issues.append(f"{prefix}整节回填开关开启但实际未执行")
    return list(dict.fromkeys(issues))


def derive_effective_switches(
    data: Dict[str, Any],
    records: Sequence[Dict[str, Any]],
    mode: str,
    threshold: Optional[float],
    *,
    side_label: str,
    identity_display: Dict[str, str],
    rounds: int,
    answer_enabled: bool,
) -> Dict[str, Any]:
    """派生侧生效开关，逐题逐轮核对实际配置、真实轮次结构与触发路径。"""
    runtime = data.get("runtime_config") if isinstance(data.get("runtime_config"), dict) else {}
    switches: Dict[str, Any] = {}
    for key in SWITCH_KEYS:
        if key in runtime:
            switches[key] = runtime[key]

    config_conflicts: List[str] = []
    attribution_conflicts: List[str] = []
    round_evidence: List[Dict[str, Any]] = []
    round_conflicts: List[str] = []
    round_conflict_records: List[Dict[str, Any]] = []
    round_warnings: List[str] = []
    actual_values: Dict[str, List[Any]] = {}
    round_contexts: List[Dict[str, Any]] = []
    for record in records:
        identity, _explicit = _record_identity(record)
        display = identity_display.get(identity, identity or "未知题目")
        cell = select_cell(record, mode, threshold)
        if not cell:
            continue
        if cell.get("skipped_expansion"):
            round_evidence.append(
                {
                    "question_id": display,
                    "status": "reused",
                    "reason": "回填未触发，复用基准结果（不计入实际有效配置核对）",
                }
            )
            continue
        if record.get("error"):
            continue
        resolution = resolve_round_runs(cell, rounds)
        for round_number in resolution["duplicate_identical"]:
            round_warnings.append(
                f"{side_label} 题目 {display} 第 {round_number} 轮存在完全重复的逐轮记录，已显式告警并保留一条"
            )
        for round_number in resolution["duplicate_conflicts"]:
            round_conflicts.append(
                f"{side_label} 题目 {display} 第 {round_number} 轮存在冲突的重复逐轮记录，标不可比并排除有效分母"
            )
        for item in resolution["invalid_rounds"]:
            round_conflicts.append(
                f"{side_label} 题目 {display} 存在非法轮号 {item.get('raw_round')!r}，不忽略也不扩充计划，不支持归因"
            )
        for round_number in resolution["out_of_plan_rounds"]:
            round_conflicts.append(
                f"{side_label} 题目 {display} 存在计划外轮号 {round_number}（计划 {rounds} 轮），不扩充计划且不支持归因"
            )
        for raw in resolution["raw_conflicts"]:
            round_conflict_records.append(
                {
                    "side": side_label,
                    "question_id": display,
                    "kind": raw.get("kind"),
                    "round": raw.get("round"),
                    "entries": raw.get("entries"),
                }
            )
        for round_number in range(1, rounds + 1):
            if round_number in resolution["duplicate_conflicts"]:
                round_evidence.append(
                    {
                        "question_id": display,
                        "round": round_number,
                        "runtime_present": False,
                        "status": "duplicate_conflict",
                        "actual_switches": {},
                        "run_path": {},
                        "conflict": True,
                    }
                )
                continue
            info = resolution["entries"].get(round_number)
            runtime_round = info.get("runtime") if info else None
            run_path = (
                info.get("run_path")
                if info and isinstance(info.get("run_path"), dict)
                else (
                    {
                        key: runtime_round[key]
                        for key in TRIGGER_PATH_KEYS
                        if isinstance(runtime_round, dict) and key in runtime_round
                    }
                    if isinstance(runtime_round, dict)
                    else {}
                )
            )
            actual_switches = _actual_switches_from_runtime(runtime_round)
            round_evidence.append(
                {
                    "question_id": display,
                    "round": round_number,
                    "runtime_present": isinstance(runtime_round, dict),
                    "status": info.get("status") if info else None,
                    "actual_switches": actual_switches,
                    "run_path": run_path,
                }
            )
            if isinstance(runtime_round, dict):
                round_contexts.append(
                    {
                        "question_id": display,
                        "round": round_number,
                        "runtime": runtime_round,
                        "run_path": run_path,
                        "status": info.get("status") if info else None,
                    }
                )
                for key, value in actual_switches.items():
                    actual_values.setdefault(key, []).append(value)
                missing_path = [key for key in TRIGGER_PATH_KEYS if key not in runtime_round]
                if missing_path:
                    config_conflicts.append(
                        f"{side_label} 题目 {display} 第 {round_number} 轮缺少真实触发路径字段："
                        + "、".join(missing_path)
                    )
            elif answer_enabled and _cell_has_execution(cell, round_number, resolution):
                format_note = (
                    "round_runs"
                    if resolution["mode"] == "round_runs"
                    else ("runtime_runs" if resolution["mode"] == "runtime_runs" else "coverage_runs")
                )
                config_conflicts.append(
                    f"{side_label} 题目 {display} 第 {round_number} 轮缺少实际运行配置记录（{format_note}）"
                )

    # 缺失/空值优先由真实运行记录补全；已记录值不静默改写，只报告漂移。
    for key in SWITCH_KEYS:
        if key not in switches or switches[key] is None:
            values = [value for value in actual_values.get(key, []) if value is not None]
            if values:
                switches[key] = values[0]

    for evidence in round_evidence:
        if "round" not in evidence or evidence.get("status") == "duplicate_conflict":
            continue
        for key, actual in (evidence.get("actual_switches") or {}).items():
            if actual is None:
                config_conflicts.append(
                    f"{side_label} 题目 {evidence['question_id']} 第 {evidence['round']} 轮"
                    f"实际生效配置 {key} 为 null，无法确认"
                )
                continue
            if key not in switches or switches.get(key) is None:
                switches[key] = actual
                continue
            expected = switches.get(key)
            if not _same_value(actual, expected):
                config_conflicts.append(
                    f"{side_label} 题目 {evidence['question_id']} 第 {evidence['round']} 轮"
                    f"实际生效配置 {key} 与侧配置不一致（实际 {actual!r} vs 配置 {expected!r}）"
                )

    for context in round_contexts:
        issues = _validate_round_path(
            side_label,
            context["question_id"],
            context["round"],
            context["runtime"],
            context["run_path"],
            switches,
            context["status"],
        )
        if issues:
            attribution_conflicts.extend(issues)
        for evidence in round_evidence:
            if (
                evidence.get("question_id") == context["question_id"]
                and evidence.get("round") == context["round"]
            ):
                evidence["path_issues"] = issues
                break

    return {
        "switches": switches,
        "config_conflicts": list(dict.fromkeys(config_conflicts)),
        "attribution_conflicts": list(dict.fromkeys(attribution_conflicts)),
        "round_evidence": round_evidence,
        "round_conflicts": list(dict.fromkeys(round_conflicts)),
        "round_conflict_records": round_conflict_records,
        "round_warnings": list(dict.fromkeys(round_warnings)),
    }


def _actual_fixed_evidence(data: Dict[str, Any]) -> Dict[str, Any]:
    runtime = data.get("runtime_config") if isinstance(data.get("runtime_config"), dict) else {}
    actual: Dict[str, Any] = {}
    for key in ("model", "llm_model", "chat_model"):
        value = runtime.get(key)
        if isinstance(value, str) and value.strip():
            actual["model"] = value.strip()
            break
    if runtime.get("index") is not None:
        actual["index"] = runtime["index"]
    for key in ("embedding_model", "rerank_model"):
        if runtime.get(key) is not None:
            actual[key] = runtime[key]
    dataset = runtime.get("dataset")
    dataset_version = runtime.get("dataset_version") or runtime.get("question_set_version")
    if isinstance(dataset, dict):
        actual["dataset"] = dataset
    elif dataset is not None and str(dataset).strip():
        if dataset_version is not None:
            actual["dataset"] = {"id": str(dataset), "version": dataset_version}
        else:
            actual["dataset"] = str(dataset)
    elif runtime.get("question_set") is not None:
        actual["dataset"] = runtime["question_set"]
    return actual


def _compare_fixed_actual(
    declared: Dict[str, Any], actual: Dict[str, Any]
) -> List[str]:
    conflicts: List[str] = []
    for key, actual_value in actual.items():
        if key in declared and declared[key] is not None and not _same_value(declared[key], actual_value):
            conflicts.append(
                f"固定配置 {key} 与真实运行证据冲突（声明 {declared[key]!r} vs 实际 {actual_value!r}）"
            )
    declared_index = declared.get("index")
    if isinstance(declared_index, dict):
        for key in ("embedding_model", "rerank_model"):
            if key in declared_index and key in actual and not _same_value(declared_index[key], actual[key]):
                conflicts.append(
                    f"固定配置 index.{key} 与真实运行证据冲突（声明 {declared_index[key]!r} vs 实际 {actual[key]!r}）"
                )
    for key in ("embedding_model", "rerank_model"):
        if key in declared and key in actual and not _same_value(declared[key], actual[key]):
            conflicts.append(
                f"固定配置 {key} 与真实运行证据冲突（声明 {declared[key]!r} vs 实际 {actual[key]!r}）"
            )
    return conflicts


REQUIRED_FIXED_KEYS = ("dataset", "model", "index")


def _fixed_side_verification(
    actual: Dict[str, Any], conflicts: List[str]
) -> Dict[str, Any]:
    missing_required = [key for key in REQUIRED_FIXED_KEYS if actual.get(key) is None]
    if conflicts:
        status = "conflict"
    elif not missing_required:
        status = "verified"
    elif actual:
        status = "partial"
    else:
        status = "declared_only"
    return {
        "status": status,
        "verified": status == "verified",
        "actual": actual,
        "missing_required": missing_required,
        "conflicts": conflicts,
    }


def _has_coverage_evidence(
    records: Sequence[Dict[str, Any]], mode: str, threshold: Optional[float]
) -> bool:
    for record in records:
        cell = select_cell(record, mode, threshold)
        if not isinstance(cell, dict):
            continue
        if cell.get("coverage") is not None:
            return True
        runs = cell.get("coverage_runs")
        if isinstance(runs, list) and runs:
            return True
        round_runs = cell.get("round_runs")
        if isinstance(round_runs, list) and any(
            isinstance(entry, dict) and entry.get("coverage") is not None for entry in round_runs
        ):
            return True
    return False


def _source_attribution_conflicts(
    data: Dict[str, Any],
    records: Sequence[Dict[str, Any]],
    mode: str,
    threshold: Optional[float],
    *,
    side_label: str,
    answer_enabled: bool,
) -> List[str]:
    """核对源报告自身声明与实际记录是否自洽（attribution / answer 开关）。"""
    conflicts: List[str] = []
    attribution = data.get("attribution")
    if isinstance(attribution, dict):
        if attribution.get("ready") is False:
            conflicts.append(
                f"{side_label} 源报告 attribution.ready=false（实际问答路径归因证据不完整），不支持归因"
            )
        if "triggered_rounds" in attribution:
            triggered = attribution.get("triggered_rounds")
            if (
                isinstance(triggered, (int, float))
                and not isinstance(triggered, bool)
                and triggered <= 0
            ):
                conflicts.append(
                    f"{side_label} 源报告 attribution.triggered_rounds=0（实验未实际触发），不支持归因"
                )
    if not answer_enabled and _has_coverage_evidence(records, mode, threshold):
        conflicts.append(
            f"{side_label} 源报告未启用回答评测（answer_enabled=false）但存在覆盖率/回答记录，"
            "证据矛盾，不支持归因"
        )
    return conflicts


def _planned_rounds(data: Dict[str, Any], records: Sequence[Dict[str, Any]], label: str) -> int:
    runtime = data.get("runtime_config")
    planned: Optional[int] = None
    if isinstance(runtime, dict) and runtime.get("planned_rounds") is not None:
        try:
            value = int(runtime["planned_rounds"])
            if value >= 1:
                planned = value
        except (TypeError, ValueError):
            planned = None
    observed = 0
    for record in records:
        cells = [record.get("baseline")]
        simulations = record.get("simulations")
        if isinstance(simulations, dict):
            cells.extend(simulations.values())
        for cell in cells:
            if not isinstance(cell, dict):
                continue
            runs = cell.get("coverage_runs")
            if isinstance(runs, list):
                observed = max(observed, len(runs))
            round_runs = cell.get("round_runs")
            if isinstance(round_runs, list):
                for entry in round_runs:
                    if not isinstance(entry, dict):
                        continue
                    raw_round = entry.get("round")
                    if (
                        isinstance(raw_round, int)
                        and not isinstance(raw_round, bool)
                        and raw_round >= 1
                    ):
                        observed = max(observed, raw_round)
            total_runs = cell.get("total_runs")
            if isinstance(total_runs, int) and not isinstance(total_runs, bool):
                observed = max(observed, total_runs)
    if planned is None:
        if observed == 0:
            raise ConversionError(f"{label} 报告缺少 planned_rounds 且没有 coverage_runs，无法确定轮次。")
        planned = observed
    if planned < 1:
        raise ConversionError(f"{label} 报告轮次非法：{planned}")
    return planned


def _side_outcome(
    cell: Optional[Dict[str, Any]],
    round_number: int,
    rounds: int,
    answer_enabled: bool,
    record_error: Optional[str],
) -> Tuple[str, str, str]:
    """返回 (hit/miss 或空, status 或空, reason)。按真实轮号读取，不猜测。"""
    if record_error:
        return "", "failed", f"题目采集失败：{record_error}"
    if cell is None:
        return "", "not_run", "报告缺少该题目/该阈值单元"
    if cell.get("skipped_expansion"):
        return "", "reused", str(cell.get("note") or "回填未触发，复用基准结果")

    resolution = resolve_round_runs(cell, rounds)
    if resolution["mode"] == "round_runs":
        if round_number in resolution["duplicate_conflicts"]:
            return (
                "",
                "incomparable",
                f"第 {round_number} 轮存在冲突的重复逐轮记录，标不可比，不计入有效分母",
            )
        entry = resolution["entries"].get(round_number)
        if entry is None:
            failed_runs = int(cell.get("failed_runs") or 0)
            if failed_runs > 0:
                return (
                    "",
                    "incomparable",
                    f"缺少第 {round_number} 轮逐轮记录（存在失败轮次但位置未知），保持未知不猜测",
                )
            return "", "not_run", f"缺少第 {round_number} 轮逐轮记录"
        status = str(entry.get("status") or "").strip().lower()
        if status == "reused" or entry.get("reused_from"):
            return "", "reused", str(entry.get("note") or "结果复用，未重新执行")
        if status == "failed" or entry.get("failed") is True:
            error = str(entry.get("error") or "").strip()
            return "", "failed", f"第 {round_number} 轮失败" + (f"：{error}" if error else "")
        if status == "invalid":
            return (
                "",
                "incomparable",
                f"第 {round_number} 轮覆盖率无效：{entry.get('reason') or entry.get('coverage')!r}",
            )
        raw_coverage = entry.get("coverage")
        if raw_coverage is None:
            return "", "not_run", f"第 {round_number} 轮未运行或缺少覆盖率记录"
        coverage = _valid_coverage(raw_coverage)
        if coverage is None:
            return "", "incomparable", f"第 {round_number} 轮覆盖率非法：{raw_coverage!r}"
        run_path = entry.get("run_path") if isinstance(entry.get("run_path"), dict) else {}
        if run_path.get("semantic_cache_hit") is True:
            return "", "reused", f"第 {round_number} 轮命中语义缓存，结果非独立执行"
        return ("hit" if coverage >= 1.0 else "miss"), "", f"第 {round_number} 轮 coverage={coverage:g}"

    runs = cell.get("coverage_runs")
    failed_runs = int(cell.get("failed_runs") or 0)
    if isinstance(runs, list) and runs:
        if failed_runs > 0:
            return (
                "",
                "incomparable",
                f"历史报告缺少失败轮次位置（failed_runs={failed_runs}），无法按真实轮次配对，保持未知",
            )
        if round_number > len(runs):
            return "", "not_run", f"缺少第 {round_number} 轮覆盖率记录"
        raw_coverage = runs[round_number - 1]
        coverage = _valid_coverage(raw_coverage)
        if coverage is None:
            return "", "incomparable", f"第 {round_number} 轮覆盖率非法：{raw_coverage!r}"
        return ("hit" if coverage >= 1.0 else "miss"), "", f"第 {round_number} 轮 coverage={coverage:g}"
    if isinstance(runs, list) and len(runs) == 0 and failed_runs > 0:
        if rounds == 1:
            return "", "failed", f"第 1 轮失败（failed_runs={failed_runs}）"
        return (
            "",
            "incomparable",
            f"历史报告缺少失败轮次位置（failed_runs={failed_runs}），无法按真实轮次配对，保持未知",
        )

    coverage_value = cell.get("coverage")
    if coverage_value is not None and rounds == 1:
        coverage = _valid_coverage(coverage_value)
        if coverage is None:
            return "", "incomparable", f"覆盖率非法：{coverage_value!r}"
        return ("hit" if coverage >= 1.0 else "miss"), "", f"coverage={coverage:g}"
    if coverage_value is None:
        if failed_runs > 0:
            if rounds == 1:
                return "", "failed", f"第 1 轮失败（failed_runs={failed_runs}）"
            return (
                "",
                "incomparable",
                f"历史报告缺少失败轮次位置（failed_runs={failed_runs}），无法按真实轮次配对，保持未知",
            )
        if not answer_enabled:
            return "", "not_run", "源报告未启用 --answer，缺少答案覆盖评估"
        return "", "not_run", "源报告未提供该单元答案覆盖率"
    return "", "not_run", "缺少分轮覆盖率记录（coverage_runs）"


def _execution_status(
    data: Dict[str, Any],
    records: Sequence[Dict[str, Any]],
    mode: str,
    threshold: Optional[float],
    answer_enabled: bool,
) -> Dict[str, Any]:
    answered_questions = 0
    failed_questions = 0
    skipped_expansion = 0
    failed_runs = 0
    coverage_questions = 0
    for record in records:
        has_error = bool(record.get("error"))
        if has_error:
            failed_questions += 1
        cell = select_cell(record, mode, threshold)
        if not cell:
            continue
        if cell.get("skipped_expansion"):
            skipped_expansion += 1
            continue
        failed_runs += int(cell.get("failed_runs") or 0)
        if has_error:
            continue
        runs = cell.get("coverage_runs")
        resolution = resolve_round_runs(cell, 0)
        if isinstance(runs, list) and runs:
            coverage_questions += 1
            answered_questions += 1
        elif resolution["mode"] == "round_runs" and any(
            str((entry or {}).get("status") or "").strip().lower() == "completed"
            for entry in resolution["entries"].values()
        ):
            coverage_questions += 1
            answered_questions += 1
        elif cell.get("coverage") is not None:
            coverage_questions += 1
            answered_questions += 1
    runtime = data.get("runtime_config") if isinstance(data.get("runtime_config"), dict) else {}
    return {
        "answer_enabled": bool(answer_enabled),
        "planned_rounds": runtime.get("planned_rounds"),
        "question_count": len(records),
        "answered_questions": answered_questions,
        "coverage_questions": coverage_questions,
        "failed_questions": failed_questions,
        "skipped_expansion_questions": skipped_expansion,
        "failed_runs": failed_runs,
        "execution_status": "completed" if failed_questions == 0 else "partial",
    }


def _row_signature(item: Dict[str, Any]) -> str:
    return _canonical(
        {
            "baseline": item.get("baseline"),
            "variant": item.get("variant"),
            "baseline_status": item.get("baseline_status"),
            "variant_status": item.get("variant_status"),
            "incomparable_reason": item.get("incomparable_reason"),
        }
    )


def convert_reports(
    baseline_data: Dict[str, Any],
    variant_data: Dict[str, Any],
    *,
    baseline_name: str = "baseline.json",
    variant_name: str = "variant.json",
    baseline_sha256: Optional[str] = None,
    variant_sha256: Optional[str] = None,
    baseline_bytes: Optional[int] = None,
    variant_bytes: Optional[int] = None,
    baseline_mode: str = "baseline",
    variant_mode: str = "baseline",
    baseline_threshold: Optional[float] = None,
    variant_threshold: Optional[float] = None,
    fixed: Optional[Dict[str, Any]] = None,
    title: Optional[str] = None,
    report_id: Optional[str] = None,
    converted_at: Optional[str] = None,
) -> Dict[str, Any]:
    if not isinstance(baseline_data, dict) or not isinstance(variant_data, dict):
        raise ConversionError("输入报告必须是 JSON 对象。")
    base_records = baseline_data.get("records")
    var_records = variant_data.get("records")
    if not isinstance(base_records, list) or not isinstance(var_records, list):
        raise ConversionError("输入报告缺少 records 数组。")
    if not base_records or not var_records:
        raise ConversionError("输入报告的 records 为空，无法转换。")
    if not all(isinstance(item, dict) for item in base_records + var_records):
        raise ConversionError("records 中存在非对象条目。")

    base_runtime = baseline_data.get("runtime_config") if isinstance(baseline_data.get("runtime_config"), dict) else {}
    var_runtime = variant_data.get("runtime_config") if isinstance(variant_data.get("runtime_config"), dict) else {}
    base_answer_enabled = bool(base_runtime.get("answer_enabled"))
    var_answer_enabled = bool(var_runtime.get("answer_enabled"))

    resolved_base_threshold = (
        _resolve_threshold(baseline_data, baseline_threshold, "baseline")
        if baseline_mode == "simulation"
        else None
    )
    resolved_var_threshold = (
        _resolve_threshold(variant_data, variant_threshold, "variant")
        if variant_mode == "simulation"
        else None
    )

    base_rounds = _planned_rounds(baseline_data, base_records, "baseline")
    var_rounds = _planned_rounds(variant_data, var_records, "variant")
    source_warnings: List[str] = []
    if base_rounds != var_rounds:
        source_warnings.append(
            f"两侧 planned_rounds 不一致（baseline={base_rounds}，variant={var_rounds}），按较大值 {max(base_rounds, var_rounds)} 对齐，缺失轮次保留未运行。"
        )
    rounds = max(base_rounds, var_rounds)

    identities: Dict[str, Dict[str, Any]] = {}
    identity_order: List[str] = []
    for side, records in (("baseline", base_records), ("variant", var_records)):
        for record in records:
            identity, explicit = _record_identity(record)
            if not identity:
                source_warnings.append(f"{side} 报告中存在空题目，无法建立题目身份，已记录为无效条目。")
                continue
            if identity not in identities:
                identities[identity] = {
                    "identity": identity,
                    "explicit": explicit,
                    "baseline": [],
                    "variant": [],
                }
                identity_order.append(identity)
            identities[identity][side].append(record)
    if not identity_order:
        raise ConversionError("两侧报告均没有可对齐的题目。")

    explicit_ids = {item["explicit"] for item in identities.values() if item.get("explicit")}
    identity_display: Dict[str, str] = {}
    generated_index = 0
    for identity in identity_order:
        explicit = identities[identity].get("explicit")
        if explicit:
            identity_display[identity] = explicit
            continue
        while True:
            generated_index += 1
            candidate = f"Q{generated_index}"
            if candidate not in explicit_ids:
                identity_display[identity] = candidate
                break

    question_conflicts: List[str] = []
    config_conflicts: List[str] = []
    for identity in identity_order:
        display = identity_display[identity]
        info = identities[identity]
        base_occ = info["baseline"]
        var_occ = info["variant"]
        for side_label, occurrences in (("baseline", base_occ), ("variant", var_occ)):
            if len(occurrences) > 1:
                question_conflicts.append(
                    f"{side_label} 题目 {display} 重复出现 {len(occurrences)} 条记录，不自动去重/丢弃，冲突完整保留"
                )
                signatures = {
                    _canonical(
                        {
                            "question": item.get("question"),
                            "facts": item.get("facts"),
                            "kb_ids": item.get("kb_ids"),
                        }
                    )
                    for item in occurrences
                }
                if len(signatures) > 1:
                    question_conflicts.append(
                        f"{side_label} 题目 {display} 重复记录之间的问题文本/预期事实/知识库范围不一致"
                    )
        if base_occ and var_occ:
            base_meta = base_occ[0]
            var_meta = var_occ[0]
            if str(base_meta.get("question") or "").strip() != str(var_meta.get("question") or "").strip():
                config_conflicts.append(
                    f"题目 {display} 问题文本不一致（baseline={str(base_meta.get('question') or '')[:32]!r} vs variant={str(var_meta.get('question') or '')[:32]!r}）"
                )
            base_facts = [str(item) for item in (base_meta.get("facts") or [])]
            var_facts = [str(item) for item in (var_meta.get("facts") or [])]
            if sorted(base_facts) != sorted(var_facts):
                config_conflicts.append(
                    f"题目 {display} 预期事实不一致（baseline={base_facts} vs variant={var_facts}）"
                )
            base_kb = [str(item) for item in (base_meta.get("kb_ids") or [])]
            var_kb = [str(item) for item in (var_meta.get("kb_ids") or [])]
            if sorted(base_kb) != sorted(var_kb):
                config_conflicts.append(
                    f"题目 {display} 知识库范围不一致（baseline={base_kb} vs variant={var_kb}）"
                )

    results: List[Dict[str, Any]] = []
    for identity in identity_order:
        display = identity_display[identity]
        info = identities[identity]
        base_occ = info["baseline"]
        var_occ = info["variant"]
        occurrence_count = max(len(base_occ), len(var_occ))
        for round_number in range(1, rounds + 1):
            for occurrence_index in range(occurrence_count):
                base_record = base_occ[occurrence_index] if occurrence_index < len(base_occ) else None
                var_record = var_occ[occurrence_index] if occurrence_index < len(var_occ) else None
                base_cell = (
                    select_cell(base_record, baseline_mode, resolved_base_threshold)
                    if base_record is not None
                    else None
                )
                var_cell = (
                    select_cell(var_record, variant_mode, resolved_var_threshold)
                    if var_record is not None
                    else None
                )
                base_error = (
                    str(base_record.get("error"))
                    if base_record is not None and base_record.get("error")
                    else ("baseline 报告缺少该题目" if base_record is None else None)
                )
                var_error = (
                    str(var_record.get("error"))
                    if var_record is not None and var_record.get("error")
                    else ("variant 报告缺少该题目" if var_record is None else None)
                )
                base_outcome, base_status, base_reason = _side_outcome(
                    base_cell,
                    round_number,
                    rounds,
                    base_answer_enabled,
                    base_error,
                )
                var_outcome, var_status, var_reason = _side_outcome(
                    var_cell,
                    round_number,
                    rounds,
                    var_answer_enabled,
                    var_error,
                )
                base_resolution = (
                    resolve_round_runs(base_cell, rounds) if isinstance(base_cell, dict) else None
                )
                var_resolution = (
                    resolve_round_runs(var_cell, rounds) if isinstance(var_cell, dict) else None
                )
                round_conflict = bool(
                    (base_resolution and round_number in base_resolution["duplicate_conflicts"])
                    or (var_resolution and round_number in var_resolution["duplicate_conflicts"])
                )
                question_text = str(
                    (base_record or var_record or {}).get("question") or ""
                ).strip()
                evidence_parts = [part for part in (base_reason, var_reason) if part]
                reason_text = "；".join(dict.fromkeys(evidence_parts))
                item: Dict[str, Any] = {
                    "question_id": display,
                    "question": question_text,
                    "round": round_number,
                    "baseline": base_outcome,
                    "variant": var_outcome,
                    "reason": reason_text,
                    "evidence": f"baseline={base_reason or '未记录'}；variant={var_reason or '未记录'}",
                }
                if base_status:
                    item["baseline_status"] = base_status
                if var_status:
                    item["variant_status"] = var_status
                if round_conflict:
                    item["conflict"] = True
                    item["incomparable_reason"] = reason_text or "同一题目与轮次存在冲突的重复逐轮记录"
                results.append(item)

    planned_total = len(identity_order) * rounds
    grouped_rows: Dict[Tuple[str, int], List[Dict[str, Any]]] = {}
    for item in results:
        grouped_rows.setdefault((str(item["question_id"]), int(item["round"])), []).append(item)
    base_answered = 0
    var_answered = 0
    for rows in grouped_rows.values():
        signatures = {_row_signature(item) for item in rows}
        if len(signatures) > 1:
            continue
        row = rows[0]
        if row.get("baseline") in ("hit", "miss"):
            base_answered += 1
        if row.get("variant") in ("hit", "miss"):
            var_answered += 1

    base_derived = derive_effective_switches(
        baseline_data,
        base_records,
        baseline_mode,
        resolved_base_threshold,
        side_label="baseline",
        identity_display=identity_display,
        rounds=rounds,
        answer_enabled=base_answer_enabled,
    )
    var_derived = derive_effective_switches(
        variant_data,
        var_records,
        variant_mode,
        resolved_var_threshold,
        side_label="variant",
        identity_display=identity_display,
        rounds=rounds,
        answer_enabled=var_answer_enabled,
    )
    base_switches = base_derived["switches"]
    var_switches = var_derived["switches"]
    config_conflicts.extend(base_derived["config_conflicts"])
    config_conflicts.extend(var_derived["config_conflicts"])
    config_conflicts = list(dict.fromkeys(config_conflicts))
    base_round_evidence = base_derived["round_evidence"]
    var_round_evidence = var_derived["round_evidence"]
    round_conflicts = list(dict.fromkeys(base_derived["round_conflicts"] + var_derived["round_conflicts"]))
    round_conflict_records = (
        base_derived["round_conflict_records"] + var_derived["round_conflict_records"]
    )
    round_warnings = list(dict.fromkeys(base_derived["round_warnings"] + var_derived["round_warnings"]))

    attribution_conflicts: List[str] = []
    attribution_conflicts.extend(base_derived["attribution_conflicts"])
    attribution_conflicts.extend(var_derived["attribution_conflicts"])
    attribution_conflicts.extend(
        _source_attribution_conflicts(
            baseline_data,
            base_records,
            baseline_mode,
            resolved_base_threshold,
            side_label="baseline",
            answer_enabled=base_answer_enabled,
        )
    )
    attribution_conflicts.extend(
        _source_attribution_conflicts(
            variant_data,
            var_records,
            variant_mode,
            resolved_var_threshold,
            side_label="variant",
            answer_enabled=var_answer_enabled,
        )
    )
    attribution_conflicts = list(dict.fromkeys(attribution_conflicts))

    declared_fixed = fixed if isinstance(fixed, dict) else {}
    base_actual_fixed = _actual_fixed_evidence(baseline_data)
    var_actual_fixed = _actual_fixed_evidence(variant_data)
    base_fixed_conflicts = _compare_fixed_actual(declared_fixed, base_actual_fixed)
    var_fixed_conflicts = _compare_fixed_actual(declared_fixed, var_actual_fixed)
    cross_fixed_conflicts: List[str] = []
    for key in sorted(set(base_actual_fixed) | set(var_actual_fixed)):
        base_value = base_actual_fixed.get(key)
        var_value = var_actual_fixed.get(key)
        if base_value is not None and var_value is not None and not _same_value(base_value, var_value):
            cross_fixed_conflicts.append(
                f"两侧真实运行证据不一致：{key}（baseline={base_value!r} vs variant={var_value!r}）"
            )
    fixed_conflicts = list(
        dict.fromkeys(base_fixed_conflicts + var_fixed_conflicts + cross_fixed_conflicts)
    )
    base_fixed_verification = _fixed_side_verification(
        base_actual_fixed, list(dict.fromkeys(base_fixed_conflicts + cross_fixed_conflicts))
    )
    var_fixed_verification = _fixed_side_verification(
        var_actual_fixed, list(dict.fromkeys(var_fixed_conflicts + cross_fixed_conflicts))
    )
    fixed_verified = bool(
        base_fixed_verification["verified"] and var_fixed_verification["verified"]
    )
    if fixed_verified:
        fixed_verification_status = "verified"
    elif base_fixed_verification["status"] == "conflict" or var_fixed_verification["status"] == "conflict":
        fixed_verification_status = "conflict"
    elif declared_fixed or base_actual_fixed or var_actual_fixed:
        fixed_verification_status = "declared_only"
    else:
        fixed_verification_status = "missing"
    effective_fixed = dict(declared_fixed)
    for source in (base_actual_fixed, var_actual_fixed):
        for key, value in source.items():
            if key not in effective_fixed or effective_fixed.get(key) is None:
                effective_fixed[key] = value
            elif not _same_value(effective_fixed[key], value):
                # 真实运行证据优先于人工声明；冲突同时保留在 fixed_conflicts 中阻断归因。
                effective_fixed[key] = value

    base_source_kind = _source_status(baseline_data)
    var_source_kind = _source_status(variant_data)
    combined_source_kind = _combined_source_kind(base_source_kind, var_source_kind)
    synthetic_any = "synthetic" in (base_source_kind, var_source_kind)
    base_collected_at = _collected_at(baseline_data)
    var_collected_at = _collected_at(variant_data)
    base_execution = _execution_status(
        baseline_data, base_records, baseline_mode, resolved_base_threshold, base_answer_enabled
    )
    var_execution = _execution_status(
        variant_data, var_records, variant_mode, resolved_var_threshold, var_answer_enabled
    )
    base_hash = baseline_sha256 or sha256_bytes(
        json.dumps(baseline_data, ensure_ascii=False, sort_keys=True).encode("utf-8")
    )
    var_hash = variant_sha256 or sha256_bytes(
        json.dumps(variant_data, ensure_ascii=False, sort_keys=True).encode("utf-8")
    )
    generated_id = report_id or f"section-scores-{base_hash[:8]}-vs-{var_hash[:8]}"
    conversion_time = converted_at or _now_iso()

    question_set = []
    for identity in identity_order:
        display = identity_display[identity]
        info = identities[identity]
        representative = (info["baseline"] or info["variant"] or [{}])[0]
        question_set.append(
            {
                "question_id": display,
                "stable_id": info.get("explicit") or identity.split(":", 1)[1],
                "question_identity": identity,
                "question": str(representative.get("question") or "").strip(),
                "facts": representative.get("facts") if isinstance(representative.get("facts"), list) else [],
                "kb_ids": representative.get("kb_ids") if isinstance(representative.get("kb_ids"), list) else [],
                "baseline_occurrences": len(info["baseline"]),
                "variant_occurrences": len(info["variant"]),
            }
        )

    output = {
        "schema_version": 1,
        "report_id": generated_id,
        "title": title or "collect_section_scores 双报告单变量对照（转换）",
        "synthetic": bool(synthetic_any),
        "source_kind": combined_source_kind,
        "source": {
            "baseline": base_source_kind,
            "variant": var_source_kind,
            "combined": combined_source_kind,
            "synthetic_any": bool(synthetic_any),
        },
        "fixed": effective_fixed,
        "declared_fixed": declared_fixed,
        "fixed_conflicts": fixed_conflicts,
        "fixed_verification": {
            "required_keys": list(REQUIRED_FIXED_KEYS),
            "status": fixed_verification_status,
            "verified": fixed_verified,
            "declared_only": fixed_verification_status == "declared_only",
            "baseline": base_fixed_verification,
            "variant": var_fixed_verification,
        },
        "config_conflicts": config_conflicts,
        "attribution_conflicts": attribution_conflicts,
        "question_conflicts": question_conflicts,
        "round_conflicts": round_conflicts,
        "round_conflict_records": round_conflict_records,
        "round_warnings": round_warnings,
        "config_evidence": {
            "baseline": {
                "runtime_config_switches": {
                    key: base_runtime[key] for key in SWITCH_KEYS if key in base_runtime
                },
                "round_configs": base_round_evidence,
                "actual_fixed_evidence": base_actual_fixed,
            },
            "variant": {
                "runtime_config_switches": {
                    key: var_runtime[key] for key in SWITCH_KEYS if key in var_runtime
                },
                "round_configs": var_round_evidence,
                "actual_fixed_evidence": var_actual_fixed,
            },
            "conflicts": config_conflicts,
            "attribution_conflicts": attribution_conflicts,
            "fixed_conflicts": fixed_conflicts,
            "question_conflicts": question_conflicts,
            "round_conflicts": round_conflicts,
            "round_warnings": round_warnings,
        },
        "baseline": {
            "effective_switches": base_switches,
            "fixed_verification": base_fixed_verification,
        },
        "variant": {
            "effective_switches": var_switches,
            "fixed_verification": var_fixed_verification,
        },
        "questions": [identity_display[identity] for identity in identity_order],
        "rounds": rounds,
        "results": results,
        "denominators": {
            "baseline": {"answered": base_answered, "total": planned_total},
            "variant": {"answered": var_answered, "total": planned_total},
        },
        "model": effective_fixed.get("model"),
        "index": effective_fixed.get("index"),
        "dataset": effective_fixed.get("dataset"),
        "rounds_planned": rounds,
        "question_set": question_set,
        "execution_status": {
            "baseline": base_execution,
            "variant": var_execution,
        },
        "source_reports": {
            "baseline": {
                "file_name": baseline_name,
                "sha256": base_hash,
                "bytes": baseline_bytes
                if baseline_bytes is not None
                else len(json.dumps(baseline_data, ensure_ascii=False).encode("utf-8")),
                "script": "collect_section_scores.py",
                "collector_version": _collector_version(baseline_data),
                "source_kind": base_source_kind,
                "collected_at": base_collected_at,
                "cell_mode": baseline_mode,
                "threshold": resolved_base_threshold,
                "thresholds": _report_thresholds(baseline_data),
                "runtime_config": base_runtime,
                "effective_switches": base_switches,
                "execution_status": base_execution,
            },
            "variant": {
                "file_name": variant_name,
                "sha256": var_hash,
                "bytes": variant_bytes
                if variant_bytes is not None
                else len(json.dumps(variant_data, ensure_ascii=False).encode("utf-8")),
                "script": "collect_section_scores.py",
                "collector_version": _collector_version(variant_data),
                "source_kind": var_source_kind,
                "collected_at": var_collected_at,
                "cell_mode": variant_mode,
                "threshold": resolved_var_threshold,
                "thresholds": _report_thresholds(variant_data),
                "runtime_config": var_runtime,
                "effective_switches": var_switches,
                "execution_status": var_execution,
            },
        },
        "conversion_metadata": {
            "tool": "backend/scripts/convert_section_scores_reports.py",
            "converter_version": CONVERTER_VERSION,
            "converted_at": conversion_time,
            "input_hashes": {"baseline": base_hash, "variant": var_hash},
            "input_collected_at": {
                "baseline": base_collected_at,
                "variant": var_collected_at,
            },
            "input_bytes": {
                "baseline": baseline_bytes
                if baseline_bytes is not None
                else len(json.dumps(baseline_data, ensure_ascii=False).encode("utf-8")),
                "variant": variant_bytes
                if variant_bytes is not None
                else len(json.dumps(variant_data, ensure_ascii=False).encode("utf-8")),
            },
        },
        "conversion_contract": {
            "tool": "backend/scripts/convert_section_scores_reports.py",
            "converter_version": CONVERTER_VERSION,
            "converted_at": conversion_time,
            "coverage_to_outcome": "coverage == 1.0 => hit; 0 <= coverage < 1 => miss; 非法覆盖率/未评估/失败/复用保留原状态",
            "round_pairing": "统一 resolve_round_runs：按真实 round 号配对；同轮重复冲突保留原始记录并标不可比，完全重复显式告警，非法/计划外轮号不忽略也不扩充计划；旧报告缺少失败轮次位置时保持未知不猜测",
            "config_checks": "逐题逐轮核对实际运行配置、知识库范围、预期事实与固定证据；人工声明不覆盖真实证据",
            "trigger_path_checks": "按被测变量与两侧语义核对触发路径：重排回退/零候选/仅 dense/字段 null/缓存/生成失败/未实际触发记入 attribution_conflicts，独立于配置与结果可比性",
            "source_status": "按输入分别记录 real/synthetic/historical_replay/unknown；任一侧合成时 synthetic=true，未知不默认真实",
            "fixed_evidence": "model/index/dataset 区分人工声明与两侧真实运行证据（fixed_verification）；仅人工声明不得作为真实实验结论",
            "source_warnings": source_warnings,
            "round_warnings": round_warnings,
        },
    }
    return output


def _load_json(path: Path) -> Tuple[Dict[str, Any], bytes]:
    raw = path.read_bytes()
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConversionError(f"{path} 不是有效的 UTF-8 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise ConversionError(f"{path} 顶层必须是 JSON 对象。")
    return data, raw


def _parse_fixed(value: Optional[str]) -> Dict[str, Any]:
    if not value:
        return {}
    candidate = Path(value)
    if candidate.exists():
        data, _ = _load_json(candidate)
        return data
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise ConversionError(f"--fixed-json 既不是存在的文件也不是有效 JSON：{exc}") from exc
    if not isinstance(parsed, dict):
        raise ConversionError("--fixed-json 必须是 JSON 对象。")
    return parsed


def _same_path(left: Path, right: Path) -> bool:
    try:
        left_key = os.path.normcase(str(left.resolve()))
        right_key = os.path.normcase(str(right.resolve()))
    except OSError:
        left_key = os.path.normcase(str(left))
        right_key = os.path.normcase(str(right))
    if left_key == right_key:
        return True
    try:
        return left.exists() and right.exists() and os.path.samefile(left, right)
    except OSError:
        return False


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="转换两份 collect_section_scores.py 报告为 VIS-7C 统一对照报告")
    parser.add_argument("--baseline", required=True, help="基线 collect_section_scores.py JSON 报告")
    parser.add_argument("--variant", required=True, help="对照 collect_section_scores.py JSON 报告")
    parser.add_argument("--out", required=True, help="输出统一对照报告 JSON 路径（默认拒绝覆盖已有文件）")
    parser.add_argument("--baseline-mode", choices=("baseline", "simulation"), default="baseline")
    parser.add_argument("--variant-mode", choices=("baseline", "simulation"), default="baseline")
    parser.add_argument("--baseline-threshold", type=float, default=None)
    parser.add_argument("--variant-threshold", type=float, default=None)
    parser.add_argument("--fixed-json", default=None, help="显式固定配置 JSON 文件或 JSON 字符串（缺省保持未知）")
    parser.add_argument("--title", default=None)
    parser.add_argument("--report-id", default=None)
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="显式允许覆盖已有输出文件（默认拒绝；始终禁止输出指向任一输入文件）",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        baseline_path = Path(args.baseline)
        variant_path = Path(args.variant)
        out_path = Path(args.out)
        if _same_path(out_path, baseline_path) or _same_path(out_path, variant_path):
            raise ConversionError("输出路径不能指向任一输入报告文件。")
        if args.fixed_json:
            fixed_candidate = Path(args.fixed_json)
            if fixed_candidate.exists() and _same_path(out_path, fixed_candidate):
                raise ConversionError("输出路径不能指向 --fixed-json 输入文件。")
        if out_path.exists() and not args.overwrite:
            raise ConversionError("输出文件已存在，默认拒绝覆盖（如需覆盖请显式 --overwrite）。")
        baseline_data, baseline_raw = _load_json(baseline_path)
        variant_data, variant_raw = _load_json(variant_path)
        fixed = _parse_fixed(args.fixed_json)
        output = convert_reports(
            baseline_data,
            variant_data,
            baseline_name=baseline_path.name,
            variant_name=variant_path.name,
            baseline_sha256=sha256_bytes(baseline_raw),
            variant_sha256=sha256_bytes(variant_raw),
            baseline_bytes=len(baseline_raw),
            variant_bytes=len(variant_raw),
            baseline_mode=args.baseline_mode,
            variant_mode=args.variant_mode,
            baseline_threshold=args.baseline_threshold,
            variant_threshold=args.variant_threshold,
            fixed=fixed,
            title=args.title,
            report_id=args.report_id,
        )
        payload = json.dumps(output, ensure_ascii=False, indent=2)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if args.overwrite:
            temp_path = out_path.with_name(f".{out_path.name}.tmp-{os.getpid()}-{time.time_ns()}")
            try:
                temp_path.write_text(payload, encoding="utf-8")
                os.replace(temp_path, out_path)
            finally:
                if temp_path.exists():
                    temp_path.unlink(missing_ok=True)
        else:
            try:
                fd = os.open(str(out_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            except FileExistsError as exc:
                raise ConversionError("输出文件已存在（并发写入保护），拒绝覆盖。") from exc
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
    except ConversionError as exc:
        print(f"转换失败：{exc}", file=sys.stderr)
        return 2
    print(f"已写入统一对照报告：{out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
