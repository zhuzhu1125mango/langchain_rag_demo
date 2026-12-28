"""M3-04b 真实实验报告 → VIS-7C 单变量对照报告适配器（契约 v1）。

输入：
- `corrected-report.json`：`reevaluate_m3_04b.py` 输出的评分口径 v2 报告（含 30 轮
  strict 复核、目标切片、引用解析与耗时）；
- 两份原始 evidence JSON（baseline / variant）：用于取问题集、运行环境与输入哈希；
- Trace 转储目录：用于取每轮**实际生效配置**（`retrieval_evidence.config`）、
  检索/重排路径与文档 ID，交叉核对而非手填。

输出符合 `frontend/src/utils/comparisonReport.ts` 的 `schema_version: 1` 结构化对照契约：
- 单变量：`effective_switches` 由 30 份 Trace 的实际 config 推导；缺失/臂内不一致的
  配置项不猜测（记入冲突并阻止归因）；
- 结果：`strict_label == correct => hit`，`partial/incorrect => miss`（partial 不记为 hit，
  详情写在 evidence）；逐题逐轮对齐；
- 固定证据：dataset（问题集哈希）、model、index（doc_id/version/snapshot）均取自已记录的
  运行环境与 Trace，并写入两侧 `actual_fixed_evidence`；
- 分母/耗时：从逐轮记录计算，输出后由 `validate_comparison_report` 与原始报告逐项核对。

脚本只读输入，默认拒绝覆盖已有输出文件；不修改原始证据/报告。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
from m3_04b_scoring import SCORING_VERSION  # noqa: E402

CONVERTER_VERSION = "m3-04b-comparison-v1"
REPORT_SCHEMA_VERSION = 1
CORRECTED_REPORT_SCHEMA = "m3-04b-corrected-report-v2"
OUTCOME_MAPPING_NOTE = "strict_label == correct => hit；partial/incorrect => miss（partial 单独写入 evidence，不按 hit 计）"


class ConversionError(ValueError):
    pass


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_text(text: str) -> str:
    return _sha_bytes(text.encode("utf-8"))


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _switch_map(config: Dict[str, Any]) -> Dict[str, Any]:
    return {str(k).lower(): v for k, v in config.items()}


def _trace_config(trace: Dict[str, Any]) -> Dict[str, Any]:
    ev = trace.get("retrieval_evidence") or {}
    cfg = ev.get("config")
    if not isinstance(cfg, dict) or not cfg:
        raise ConversionError(f"trace {trace.get('id')} 缺少 retrieval_evidence.config")
    return _switch_map(cfg)


def _trace_path_flags(trace: Dict[str, Any]) -> Dict[str, Any]:
    ev = trace.get("retrieval_evidence") or {}
    stages = {s.get("name"): s for s in ev.get("stages") or []}
    fusion = stages.get("fusion") or {}
    rerank = stages.get("rerank") or {}
    fd = fusion.get("detail") or {}
    rd = rerank.get("detail") or {}
    retrievals = ev.get("retrievals") or []
    return {
        "fusion_selection": fd.get("selection"),
        "rrf_top_k": fd.get("rrf_top_k"),
        "rerank_status": rerank.get("status"),
        "rerank_reason": rerank.get("reason"),
        "rerank_branch": rd.get("branch"),
        "semantic_cache_hit": not retrievals,
        "retrieval_present": bool(retrievals),
    }


def _derive_effective_switches(
    side_rows: Sequence[tuple[str, Dict[str, Any]]],
    side_label: str,
    conflicts: List[str],
) -> Dict[str, Any]:
    """从一侧全部 Trace 推导该侧生效开关；缺失/臂内不一致不猜测。"""
    per_key: Dict[str, List[Any]] = defaultdict(list)
    missing_keys: List[str] = []
    for trace_id, cfg in side_rows:
        if not cfg:
            conflicts.append(f"{side_label} trace {trace_id} 缺少实际生效配置")
            continue
        for key in cfg:
            per_key[key].append(cfg[key])
    all_keys = sorted(per_key)
    if not all_keys:
        return {}
    result: Dict[str, Any] = {}
    for key in all_keys:
        values = per_key[key]
        if len(values) != len(side_rows):
            missing_keys.append(key)
            continue
        distinct = {_canonical(v) for v in values}
        if len(distinct) > 1:
            conflicts.append(f"{side_label} 配置项 {key} 在臂内不一致：{sorted(distinct)}")
            continue
        val = values[0]
        if val is None:
            conflicts.append(f"{side_label} 配置项 {key} 值为空（未知）")
            continue
        result[key] = val
    if missing_keys:
        conflicts.append(f"{side_label} 部分 trace 缺少配置项：{missing_keys}")
    return result


def build_comparison_report(
    corrected: Dict[str, Any],
    baseline_raw: Dict[str, Any],
    variant_raw: Dict[str, Any],
    traces: Dict[str, Dict[str, Any]],
    *,
    raw_hashes: Optional[Dict[str, str]] = None,
    corrected_hash: Optional[str] = None,
) -> Dict[str, Any]:
    if corrected.get("schema") != CORRECTED_REPORT_SCHEMA:
        raise ConversionError(f"不支持的更正报告 schema：{corrected.get('schema')!r}")
    rows: List[Dict[str, Any]] = corrected.get("rows") or []
    if not rows:
        raise ConversionError("更正报告没有 rows")
    raw_by_arm: Dict[int, Dict[str, Any]] = {
        int(baseline_raw.get("arm_top_k")): baseline_raw,
        int(variant_raw.get("arm_top_k")): variant_raw,
    }
    if len(raw_by_arm) != 2:
        raise ConversionError("基线/对照两份原始 evidence 的 arm_top_k 相同，无法形成单变量对照")
    arms = sorted(raw_by_arm)
    baseline_arm, variant_arm = arms[0], arms[1]
    base_env = baseline_raw.get("environment") or {}
    var_env = variant_raw.get("environment") or {}
    questions_spec = baseline_raw.get("questions_spec") or []
    if not questions_spec or questions_spec != (variant_raw.get("questions_spec") or []):
        raise ConversionError("两份 evidence 的 questions_spec 缺失或不一致")
    if not base_env.get("doc_id") or not base_env.get("snapshot_sha256"):
        raise ConversionError("原始 evidence 缺少 doc_id/snapshot_sha256")
    for field in ("doc_id", "document_version", "snapshot_sha256", "chunk_count", "model", "embedding_model"):
        if base_env.get(field) != var_env.get(field):
            raise ConversionError(f"两侧运行环境固定项 {field} 不一致：{base_env.get(field)!r} vs {var_env.get(field)!r}")

    question_ids = [str(q.get("id")) for q in questions_spec]
    question_by_id = {str(q.get("id")): q for q in questions_spec}
    rounds_present = sorted({int(r["round"]) for r in rows})
    if rounds_present != list(range(1, (max(rounds_present) if rounds_present else 0) + 1)):
        raise ConversionError(f"轮次不是从 1 开始的连续整数：{rounds_present}")
    rounds_planned = max(rounds_present) if rounds_present else 0
    planned_keys = {(arm, q, r) for arm in arms for q in question_ids for r in range(1, rounds_planned + 1)}
    row_by_key: Dict[tuple, Dict[str, Any]] = {}
    for r in rows:
        key = (int(r["arm_top_k"]), str(r["question_id"]), int(r["round"]))
        if key in row_by_key:
            raise ConversionError(f"更正报告存在重复轮次：{key}")
        row_by_key[key] = r
    if set(row_by_key) != planned_keys:
        raise ConversionError(
            f"更正报告的臂×题目×轮次与计划不一致：missing={sorted(planned_keys - set(row_by_key))}, "
            f"extra={sorted(set(row_by_key) - planned_keys)}"
        )

    def trace_for(row: Dict[str, Any]) -> Dict[str, Any]:
        tid = row.get("trace_id")
        t = traces.get(str(tid))
        if t is None:
            raise ConversionError(f"缺少 Trace 转储：{tid}")
        if t.get("id") and t.get("id") != tid:
            raise ConversionError(f"Trace id 不匹配：{tid} vs {t.get('id')}")
        if t.get("total_latency_ms") != row.get("total_latency_ms"):
            raise ConversionError(f"Trace {tid} 耗时与更正报告不一致")
        return t

    # 两侧 Trace 实际配置
    side_traces: Dict[int, List[tuple[str, Dict[str, Any]]]] = {baseline_arm: [], variant_arm: []}
    trace_by_row: Dict[tuple, Dict[str, Any]] = {}
    for key, row in row_by_key.items():
        arm = key[0]
        if arm not in raw_by_arm:
            raise ConversionError(f"row 的 arm_top_k={arm} 不在原始 evidence 中：{key}")
        t = trace_for(row)
        trace_by_row[key] = t
        side_traces[arm].append((str(row["trace_id"]), _trace_config(t)))

    config_conflicts: List[str] = []
    attribution_conflicts: List[str] = []
    round_conflicts: List[str] = []
    base_switches = _derive_effective_switches(side_traces[baseline_arm], f"baseline(TOP_K={baseline_arm})", config_conflicts)
    var_switches = _derive_effective_switches(side_traces[variant_arm], f"variant(TOP_K={variant_arm})", config_conflicts)
    # 两侧 key 集合必须一致
    missing_base = sorted(set(var_switches) - set(base_switches))
    missing_var = sorted(set(base_switches) - set(var_switches))
    if missing_base:
        config_conflicts.append(f"baseline 缺少配置项：{missing_base}")
    if missing_var:
        config_conflicts.append(f"variant 缺少配置项：{missing_var}")

    # 逐轮核对：配置 TOP_K == arm；融合/重排路径与缓存
    for key, row in row_by_key.items():
        t = trace_by_row[key]
        cfg = _trace_config(t)
        arm = int(row["arm_top_k"])
        label = f"arm={arm} {key[1]} r{key[2]}"
        if cfg.get("top_k") != arm:
            config_conflicts.append(f"{label} Trace TOP_K={cfg.get('top_k')} 与 arm={arm} 不一致")
        flags = _trace_path_flags(t)
        if flags["fusion_selection"] != "rrf_top_k":
            attribution_conflicts.append(f"{label} fusion.selection={flags['fusion_selection']!r}（非 rrf_top_k）")
        if not (flags["rerank_status"] == "skipped" and flags["rerank_reason"] == "rerank_disabled"):
            attribution_conflicts.append(
                f"{label} 重排阶段状态={flags['rerank_status']!r}/{flags['rerank_reason']!r}（非关闭重排正常 RRF 路径）"
            )
        if flags["semantic_cache_hit"]:
            attribution_conflicts.append(f"{label} 疑似语义缓存命中（无 retrieval 证据）")
        kb = t.get("kb_results") or []
        doc_id = base_env["doc_id"]
        for item in kb:
            if ((item.get("metadata") or {}).get("document_id")) != doc_id:
                attribution_conflicts.append(f"{label} kb_results 含非固定文档切片")
                break

    # 固定配置（全部取自已记录的环境/问题集/Trace）
    q_sha = _sha_text(_canonical(questions_spec))
    index_version = f"{base_env['doc_id']}@v{int(base_env.get('document_version') or 1)}"
    fixed = {
        "dataset": {"id": "m3-04b-question-set", "version": q_sha[:16]},
        "model": base_env["model"],
        "embedding_model": base_env.get("embedding_model"),
        "index": {
            "id": base_env["doc_id"],
            "version": index_version,
            "chunk_count": int(base_env.get("chunk_count") or 0),
            "snapshot_sha256": base_env["snapshot_sha256"],
        },
        "other": {
            "embedding_dimension": base_env.get("embedding_dimension"),
            "model_registry_sha256": base_env.get("model_registry_sha256"),
            "document_version": int(base_env.get("document_version") or 1),
            "snapshot_sha256": base_env["snapshot_sha256"],
        },
    }
    actual_fixed = {
        "dataset": fixed["dataset"],
        "model": fixed["model"],
        "index": fixed["index"],
    }

    # 结果行与耗时
    results: List[Dict[str, Any]] = []
    latencies: Dict[int, List[float]] = {baseline_arm: [], variant_arm: []}
    executed: Dict[int, int] = {baseline_arm: 0, variant_arm: 0}
    for rnd in range(1, rounds_planned + 1):
        for qid in question_ids:
            b = row_by_key[(baseline_arm, qid, rnd)]
            v = row_by_key[(variant_arm, qid, rnd)]
            outcomes: Dict[int, str] = {}
            statuses: Dict[int, str] = {}
            sides_evidence: List[str] = []
            for arm, row in ((baseline_arm, b), (variant_arm, v)):
                se = row.get("strict_eval") or {}
                label = se.get("label")
                latency = row.get("total_latency_ms")
                if isinstance(latency, (int, float)):
                    latencies[arm].append(float(latency))
                if label not in ("correct", "partial", "incorrect"):
                    outcomes[arm] = ""
                    statuses[arm] = "incomparable"
                    attribution_conflicts.append(f"{qid} r{rnd} arm={arm} 缺少人工严格复核标签（未知）")
                else:
                    outcomes[arm] = "hit" if label == "correct" else "miss"
                    statuses[arm] = "completed"
                    executed[arm] += 1
                target = row.get("target") or {}
                cites = row.get("citations") or {}
                flags = ",".join(se.get("flags") or []) or "-"
                sides_evidence.append(
                    f"arm{arm}: strict={label} flags={flags}; target={target.get('matches')} "
                    f"rank={target.get('rank_in_fusion')} in_top_k={target.get('in_top_k')} "
                    f"in_context={target.get('in_context')}; citation_support={cites.get('target_phrase_supported')}; "
                    f"latency_ms={latency}; trace={row.get('trace_id')}"
                )
            question = str((question_by_id.get(qid) or {}).get("question") or "")
            results.append(
                {
                    "question_id": qid,
                    "question": question,
                    "round": rnd,
                    "baseline": outcomes[baseline_arm],
                    "variant": outcomes[variant_arm],
                    "baseline_status": statuses[baseline_arm],
                    "variant_status": statuses[variant_arm],
                    "reason": f"{question} 第 {rnd} 轮严格复核结果",
                    "evidence": " | ".join(sides_evidence),
                }
            )

    # round_configs（供审查/元信息，非前端必需）
    def round_configs(arm: int) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for key in sorted(row_by_key, key=lambda k: (k[0], question_ids.index(k[1]), k[2])):
            row = row_by_key[key]
            if int(row["arm_top_k"]) != arm:
                continue
            t = trace_by_row[key]
            cfg = _trace_config(t)
            out.append(
                {
                    "question_id": key[1],
                    "round": key[2],
                    "runtime_present": True,
                    "status": "completed",
                    "actual_switches": cfg,
                    "run_path": _trace_path_flags(t),
                }
            )
        return out

    timings = {}
    for arm in arms:
        vals = latencies.get(arm, [])
        timings[str(arm)] = {
            "calls": len(vals),
            "mean_latency_ms": round(statistics.mean(vals), 2) if vals else None,
            "total_latency_ms": round(sum(vals), 2) if vals else None,
            "min_latency_ms": min(vals) if vals else None,
            "max_latency_ms": max(vals) if vals else None,
        }

    def runtime_meta(raw: Dict[str, Any], arm: int, file_name: str) -> Dict[str, Any]:
        env = raw.get("environment") or {}
        return {
            "file_name": file_name,
            "sha256": (raw_hashes or {}).get(str(arm), "unknown"),
            "bytes": None,
            "script": "backend/scripts/run_m3_04b.py",
            "collector_version": raw.get("collector_version") or "m3-04b-collector-unknown",
            "source_kind": "real",
            "collected_at": raw.get("started_at"),
            "cell_mode": "baseline" if arm == baseline_arm else "variant",
            "threshold": None,
            "runtime_config": base_switches if arm == baseline_arm else var_switches,
            "matrix_summary": {
                "arm_top_k": arm,
                "model": env.get("model"),
                "embedding_model": env.get("embedding_model"),
                "snapshot_sha256": env.get("snapshot_sha256"),
                "doc_id": env.get("doc_id"),
                "document_version": env.get("document_version"),
                "chunk_count": env.get("chunk_count"),
            },
        }

    file_by_arm = {
        int(item.get("arm_top_k")): item.get("file_name")
        for item in (corrected.get("inputs", {}).get("raw_files") or [])
        if item.get("arm_top_k") is not None
    }
    baseline_name = file_by_arm.get(baseline_arm) or "baseline.json"
    variant_name = file_by_arm.get(variant_arm) or "variant.json"
    report = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "report_id": f"m3-04b-topk{baseline_arm}-vs-topk{variant_arm}-{q_sha[:8]}",
        "title": "M3-04b 受控预实验：TOP_K 3 基线 vs 6 对照（VIS-7C 结构化对照）",
        "synthetic": False,
        "source_kind": "real",
        "source": {"baseline": "real", "variant": "real", "combined": "real", "synthetic_any": False},
        "fixed": fixed,
        "declared_fixed": fixed,
        "fixed_conflicts": [],
        "config_conflicts": config_conflicts,
        "attribution_conflicts": attribution_conflicts,
        "question_conflicts": [],
        "round_conflicts": round_conflicts,
        "round_warnings": [],
        "questions": question_ids,
        "rounds": rounds_planned,
        "rounds_planned": rounds_planned,
        "results": results,
        "denominators": {
            "baseline": {"answered": executed[baseline_arm], "total": len(question_ids) * rounds_planned},
            "variant": {"answered": executed[variant_arm], "total": len(question_ids) * rounds_planned},
        },
        "baseline": {
            "effective_switches": base_switches,
            "actual_fixed_evidence": actual_fixed,
            "fixed_verification": {"status": "verified", "verified": True, "actual": actual_fixed, "missing_required": [], "conflicts": []},
        },
        "variant": {
            "effective_switches": var_switches,
            "actual_fixed_evidence": actual_fixed,
            "fixed_verification": {"status": "verified", "verified": True, "actual": actual_fixed, "missing_required": [], "conflicts": []},
        },
        "config_evidence": {
            "baseline": {
                "runtime_config_switches": base_switches,
                "round_configs": round_configs(baseline_arm),
                "actual_fixed_evidence": actual_fixed,
            },
            "variant": {
                "runtime_config_switches": var_switches,
                "round_configs": round_configs(variant_arm),
                "actual_fixed_evidence": actual_fixed,
            },
        },
        "timings": timings,
        "model": fixed["model"],
        "index": fixed["index"],
        "dataset": fixed["dataset"],
        "question_set": [
            {
                "question_id": qid,
                "stable_id": qid,
                "question_identity": f"id:{qid}",
                "question": str(question_by_id[qid].get("question") or ""),
                "facts": [str(question_by_id[qid].get("target_fact") or "")],
                "kb_ids": [str(base_env.get("kb_id"))] if base_env.get("kb_id") else [],
                "baseline_occurrences": sum(1 for r in rows if r["question_id"] == qid and int(r["arm_top_k"]) == baseline_arm),
                "variant_occurrences": sum(1 for r in rows if r["question_id"] == qid and int(r["arm_top_k"]) == variant_arm),
            }
            for qid in question_ids
        ],
        "execution_status": {
            "baseline": {
                "answer_enabled": True,
                "planned_rounds": rounds_planned,
                "question_count": len(question_ids),
                "answered_questions": len(question_ids),
                "coverage_questions": len(question_ids),
                "failed_questions": 0,
                "skipped_expansion_questions": 0,
                "failed_runs": 0,
                "execution_status": "completed",
            },
            "variant": {
                "answer_enabled": True,
                "planned_rounds": rounds_planned,
                "question_count": len(question_ids),
                "answered_questions": len(question_ids),
                "coverage_questions": len(question_ids),
                "failed_questions": 0,
                "skipped_expansion_questions": 0,
                "failed_runs": 0,
                "execution_status": "completed",
            },
        },
        "source_reports": {
            "baseline": runtime_meta(baseline_raw, baseline_arm, baseline_name),
            "variant": runtime_meta(variant_raw, variant_arm, variant_name),
        },
        "timings_detail": {
            "per_arm": timings,
            "source": "Trace total_latency_ms（逐轮）",
            "baseline_arm": baseline_arm,
            "variant_arm": variant_arm,
        },
        "conversion_metadata": {
            "tool": "backend/scripts/convert_m3_04b_to_comparison.py",
            "converter_version": CONVERTER_VERSION,
            "converted_at": datetime.now(timezone.utc).isoformat(),
            "scoring_version": SCORING_VERSION,
            "input_hashes": {
                "baseline_raw": (raw_hashes or {}).get(str(baseline_arm), "unknown"),
                "variant_raw": (raw_hashes or {}).get(str(variant_arm), "unknown"),
                "corrected_report": corrected_hash or "unknown",
            },
            "snapshot_sha256": base_env["snapshot_sha256"],
            "outcome_definition": OUTCOME_MAPPING_NOTE,
        },
        "conversion_contract": {
            "tool": "backend/scripts/convert_m3_04b_to_comparison.py",
            "converter_version": CONVERTER_VERSION,
            "coverage_to_outcome": OUTCOME_MAPPING_NOTE,
            "round_pairing": "按题目 ID 与真实 round 号配对；无复用/跳过/失败/计划外单元时两侧各 15 个有效配对。",
            "config_checks": "effective_switches 只取 30 份 Trace 的 retrieval_evidence.config 且臂内一致、两侧键集相同的项；TOP_K 必须等于该轮 arm；缺失/不一致写入 config_conflicts，不猜测。",
            "trigger_path_checks": "逐轮要求 fusion.selection=rrf_top_k、rerank.status=skipped/reason=rerank_disabled、存在 retrieval 证据（非缓存）、kb_results 文档为固定 doc_id；不满足写入 attribution_conflicts。",
            "source_status": "两侧均为真实采集 real（固定快照、真实本地模型与隔离 dev 栈），非合成/回放。",
            "fixed_evidence": "dataset/model/embedding/index 由两侧原始 evidence 的运行环境与 questions_spec 哈希生成，并作为两侧 actual_fixed_evidence；未手填常量值。",
            "timing": "耗时来自每轮 Trace total_latency_ms，逐臂统计写入 timings/per_arm，并与更正报告逐行核对。",
            "source_warnings": [],
            "round_warnings": [],
        },
    }
    return report


def validate_comparison_report(
    report: Dict[str, Any],
    corrected: Dict[str, Any],
    baseline_raw: Optional[Dict[str, Any]] = None,
    variant_raw: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """对适配结果做独立一致性核验（导入前/测试共用），返回核验摘要。"""
    rows = corrected.get("rows") or []
    results = report.get("results") or []
    base = report["baseline"]["effective_switches"]
    var = report["variant"]["effective_switches"]
    changed = [k for k in sorted(set(base) | set(var)) if _canonical(base.get(k)) != _canonical(var.get(k))]
    if changed != ["top_k"]:
        raise ConversionError(f"单变量核验失败：变化键={changed}")
    if base.get("top_k") != report["timings_detail"]["baseline_arm"] or var.get("top_k") != report["timings_detail"]["variant_arm"]:
        raise ConversionError("effective_switches.top_k 与臂不一致")
    if results.__len__() != len(rows) // 2:
        raise ConversionError(f"结果行数 {len(results)} 不等于计划单元 {len(rows)//2}")
    for arm in (report["timings_detail"]["baseline_arm"], report["timings_detail"]["variant_arm"]):
        expected = [
            r for r in rows if int(r["arm_top_k"]) == arm
        ]
        if report["timings"][str(arm)]["calls"] != len(expected):
            raise ConversionError(f"arm={arm} 调用数 {report['timings'][str(arm)]['calls']} != {len(expected)}")
        if report["denominators"]["baseline" if arm == report["timings_detail"]["baseline_arm"] else "variant"]["answered"] != len(expected):
            raise ConversionError(f"arm={arm} 分母与调用数不一致")
        mean = round(statistics.mean([float(r["total_latency_ms"]) for r in expected]), 2)
        if abs(report["timings"][str(arm)]["mean_latency_ms"] - mean) > 0.01:
            raise ConversionError(f"arm={arm} 平均耗时与逐轮不一致")
        corrected_arm = (corrected.get("summary", {}).get("per_arm") or {}).get(str(arm)) or {}
        if corrected_arm.get("mean_latency_ms") is not None and abs(float(corrected_arm["mean_latency_ms"]) - mean) > 0.011:
            raise ConversionError(
                f"arm={arm} 平均耗时与更正报告不一致：{report['timings'][str(arm)]['mean_latency_ms']} vs {corrected_arm['mean_latency_ms']}"
            )
    for side in ("baseline", "variant"):
        switches = report[side]["effective_switches"]
        if not switches or any(v is None for v in switches.values()):
            raise ConversionError(f"{side} effective_switches 存在缺失值")
    if report.get("config_conflicts") or report.get("attribution_conflicts") or report.get("round_conflicts"):
        raise ConversionError(
            f"存在冲突，不能作为干净对照：config={report.get('config_conflicts')}, "
            f"attribution={report.get('attribution_conflicts')}, round={report.get('round_conflicts')}"
        )
    executed = {
        "baseline": sum(1 for r in results if r.get("baseline") in ("hit", "miss")),
        "variant": sum(1 for r in results if r.get("variant") in ("hit", "miss")),
    }
    hits = {
        "baseline": sum(1 for r in results if r.get("baseline") == "hit"),
        "variant": sum(1 for r in results if r.get("variant") == "hit"),
    }
    for side in ("baseline", "variant"):
        if report["denominators"][side]["answered"] != executed[side]:
            raise ConversionError(f"{side} 声明分母与结果不一致")
    return {
        "results_rows": len(results),
        "denominators": report["denominators"],
        "changed_switches": changed,
        "top_k": {report["timings_detail"]["baseline_arm"]: base["top_k"], report["timings_detail"]["variant_arm"]: var["top_k"]},
        "mean_latency_ms": {k: v["mean_latency_ms"] for k, v in report["timings"].items()},
        "trials_per_arm": {k: v["calls"] for k, v in report["timings"].items()},
        "source_kind": report["source_kind"],
        "outcomes": {
            "baseline_hits": hits["baseline"],
            "variant_hits": hits["variant"],
            "baseline_misses": executed["baseline"] - hits["baseline"],
            "variant_misses": executed["variant"] - hits["variant"],
        },
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--corrected-report", required=True)
    parser.add_argument("--baseline-raw", required=True)
    parser.add_argument("--variant-raw", required=True)
    parser.add_argument("--traces-dir", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--force", action="store_true", help="允许覆盖已有输出（默认拒绝）")
    args = parser.parse_args(argv)

    corrected_path = Path(args.corrected_report)
    base_path = Path(args.baseline_raw)
    var_path = Path(args.variant_raw)
    out_path = Path(args.out)
    if out_path.exists() and not args.force:
        raise SystemExit(f"输出文件已存在（默认拒绝覆盖）：{out_path}")
    if any(out_path.resolve() == p.resolve() for p in (corrected_path, base_path, var_path)):
        raise SystemExit("输出路径不得指向输入文件")
    corrected = _load_json(corrected_path)
    baseline = _load_json(base_path)
    variant = _load_json(var_path)
    traces: Dict[str, Dict[str, Any]] = {}
    for r in corrected.get("rows") or []:
        tid = str(r.get("trace_id"))
        tp = Path(args.traces_dir) / f"{tid}.json"
        if not tp.exists():
            raise SystemExit(f"缺少 Trace 转储：{tp}")
        traces[tid] = _load_json(tp)
    report = build_comparison_report(
        corrected,
        baseline,
        variant,
        traces,
        raw_hashes={
            str(int(baseline["arm_top_k"])): _sha_bytes(base_path.read_bytes()),
            str(int(variant["arm_top_k"])): _sha_bytes(var_path.read_bytes()),
        },
        corrected_hash=_sha_bytes(corrected_path.read_bytes()),
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out_path)
    summary = validate_comparison_report(report, corrected, baseline, variant)
    print("comparison report:", out_path)
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
