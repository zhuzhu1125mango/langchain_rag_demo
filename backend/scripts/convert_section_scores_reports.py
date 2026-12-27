"""把两份 collect_section_scores.py 报告转换为 VIS-7C 统一单变量对照报告。

契约（显式、不猜测）：
- 输入是 collect_section_scores.py --out 生成的 JSON（包含 config / runtime_config /
  thresholds / records / summary / attribution）；
- 每侧选择 baseline（不回填基准）或 simulation（按显式 --*-threshold 选阈值单元）；
  报告含多个阈值且未显式给阈值时直接报错，不猜测阈值；
- 实际生效开关优先取选中单元的 runtime_runs[0]（真实执行配置），缺失时回退到
  runtime_config；两侧键集原样保留，缺字段/缺值不补猜，交给 VIS-7Ca 拒绝归因；
- 模型/索引/题集固定配置必须由 --fixed-json 显式提供；未提供时保留空 fixed（未知），
  不根据模型名或文件路径猜测；
- 覆盖率到命中映射：coverage == 1.0 记为 hit，0 <= coverage < 1 记为 miss；未启用
  --answer 或没有覆盖率记录时保留 not_run / failed / reused 状态与原因，不伪造 hit/miss；
- 输出包含 source_reports（文件名、字节数、SHA-256、runtime_config、阈值、执行状态）、
  question_set、model/index/dataset（未提供则为 null）、rounds、execution_status。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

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


class ConversionError(ValueError):
    """输入报告或参数不满足转换契约。"""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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


def derive_effective_switches(
    data: Dict[str, Any],
    records: Sequence[Dict[str, Any]],
    mode: str,
    threshold: Optional[float],
) -> Dict[str, Any]:
    runtime = data.get("runtime_config")
    switches: Dict[str, Any] = {}
    if isinstance(runtime, dict):
        for key in SWITCH_KEYS:
            if key in runtime:
                switches[key] = runtime[key]
    # 选中单元的 runtime_runs 记录的是该单元真实执行配置；有则覆盖，不凭空补全。
    for record in records:
        cell = select_cell(record, mode, threshold)
        if not cell:
            continue
        runs = cell.get("runtime_runs")
        if not isinstance(runs, list) or not runs or not isinstance(runs[0], dict):
            continue
        run = runs[0]
        for source_key, target_key in CELL_RUNTIME_TO_SWITCH.items():
            if source_key in run:
                switches[target_key] = run[source_key]
        break
    return switches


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
        for key in ("baseline", "simulations"):
            value = record.get(key)
            if key == "baseline" and isinstance(value, dict):
                runs = value.get("coverage_runs")
                if isinstance(runs, list):
                    observed = max(observed, len(runs))
            elif key == "simulations" and isinstance(value, dict):
                for cell in value.values():
                    if isinstance(cell, dict) and isinstance(cell.get("coverage_runs"), list):
                        observed = max(observed, len(cell["coverage_runs"]))
    if planned is None:
        if observed == 0:
            raise ConversionError(f"{label} 报告缺少 planned_rounds 且没有 coverage_runs，无法确定轮次。")
        planned = observed
    if planned < 1:
        raise ConversionError(f"{label} 报告轮次非法：{planned}")
    return planned


def _side_outcome(
    cell: Optional[Dict[str, Any]],
    round_index: int,
    rounds: int,
    answer_enabled: bool,
    record_error: Optional[str],
) -> Tuple[str, str, str]:
    """返回 (hit/miss 或空, status 或空, reason)。"""
    if record_error:
        return "", "failed", f"题目采集失败：{record_error}"
    if cell is None:
        return "", "not_run", "报告缺少该题目/该阈值单元"
    if cell.get("skipped_expansion"):
        return "", "reused", str(cell.get("note") or "回填未触发，复用基准结果")
    runs = cell.get("coverage_runs")
    if isinstance(runs, list) and round_index < len(runs) and runs[round_index] is not None:
        try:
            coverage = float(runs[round_index])
        except (TypeError, ValueError):
            return "", "incomparable", f"覆盖率记录非法：{runs[round_index]!r}"
        return ("hit" if coverage >= 1.0 else "miss"), "", f"coverage={coverage:g}"
    if isinstance(runs, list) and len(runs) > 0:
        failed_runs = int(cell.get("failed_runs") or 0)
        if failed_runs > 0:
            return "", "failed", f"第 {round_index + 1} 轮失败（failed_runs={failed_runs}）"
        return "", "not_run", "缺少该轮覆盖率记录"
    coverage = cell.get("coverage")
    if coverage is not None and rounds == 1:
        try:
            value = float(coverage)
        except (TypeError, ValueError):
            return "", "incomparable", f"覆盖率非法：{coverage!r}"
        return ("hit" if value >= 1.0 else "miss"), "", f"coverage={value:g}"
    if coverage is None:
        if int(cell.get("failed_runs") or 0) > 0:
            return "", "failed", f"运行失败（failed_runs={cell.get('failed_runs')}）"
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
        if isinstance(runs, list) and runs:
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


def _question_key(record: Dict[str, Any]) -> str:
    return str(record.get("question") or "").strip()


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

    base_by_question: Dict[str, Dict[str, Any]] = {}
    var_by_question: Dict[str, Dict[str, Any]] = {}
    question_order: List[str] = []
    question_meta: Dict[str, Dict[str, Any]] = {}
    duplicate_warnings: List[str] = []
    for record in base_records:
        question = _question_key(record)
        if not question:
            source_warnings.append("baseline 报告中存在空题目，已跳过。")
            continue
        if question in base_by_question:
            duplicate_warnings.append(f"baseline 题目重复：{question[:24]}")
            continue
        base_by_question[question] = record
        question_order.append(question)
        question_meta[question] = {
            "question": question,
            "facts": record.get("facts") if isinstance(record.get("facts"), list) else [],
            "kb_ids": record.get("kb_ids") if isinstance(record.get("kb_ids"), list) else [],
        }
    for record in var_records:
        question = _question_key(record)
        if not question:
            source_warnings.append("variant 报告中存在空题目，已跳过。")
            continue
        if question in var_by_question:
            duplicate_warnings.append(f"variant 题目重复：{question[:24]}")
            continue
        var_by_question[question] = record
        if question not in base_by_question:
            question_order.append(question)
            question_meta[question] = {
                "question": question,
                "facts": record.get("facts") if isinstance(record.get("facts"), list) else [],
                "kb_ids": record.get("kb_ids") if isinstance(record.get("kb_ids"), list) else [],
            }
    source_warnings.extend(duplicate_warnings)
    if set(base_by_question) != set(var_by_question):
        source_warnings.append("两侧题集不完全一致：缺失题目保留未运行/不可比状态，不补猜结果。")
    if not question_order:
        raise ConversionError("两侧报告均没有可对齐的题目。")

    question_ids = {question: f"Q{index + 1}" for index, question in enumerate(question_order)}
    results: List[Dict[str, Any]] = []
    base_answered = 0
    var_answered = 0
    for question in question_order:
        base_record = base_by_question.get(question)
        var_record = var_by_question.get(question)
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
        base_error = str(base_record.get("error")) if base_record and base_record.get("error") else None
        var_error = str(var_record.get("error")) if var_record and var_record.get("error") else None
        for round_index in range(rounds):
            base_outcome, base_status, base_reason = _side_outcome(
                base_cell,
                round_index,
                rounds,
                base_answer_enabled,
                base_error if base_record is not None else "baseline 报告缺少该题目",
            )
            var_outcome, var_status, var_reason = _side_outcome(
                var_cell,
                round_index,
                rounds,
                var_answer_enabled,
                var_error if var_record is not None else "variant 报告缺少该题目",
            )
            if base_outcome in ("hit", "miss"):
                base_answered += 1
            if var_outcome in ("hit", "miss"):
                var_answered += 1
            evidence_parts = [part for part in (base_reason, var_reason) if part]
            item: Dict[str, Any] = {
                "question_id": question_ids[question],
                "question": question,
                "round": round_index + 1,
                "baseline": base_outcome,
                "variant": var_outcome,
                "reason": "；".join(dict.fromkeys(evidence_parts)),
                "evidence": f"{baseline_mode}={base_reason or '未记录'}；{variant_mode}={var_reason or '未记录'}",
            }
            if base_status:
                item["baseline_status"] = base_status
            if var_status:
                item["variant_status"] = var_status
            results.append(item)

    planned_total = len(question_order) * rounds
    base_switches = derive_effective_switches(
        baseline_data, base_records, baseline_mode, resolved_base_threshold
    )
    var_switches = derive_effective_switches(
        variant_data, var_records, variant_mode, resolved_var_threshold
    )
    fixed_record = fixed if isinstance(fixed, dict) else {}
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
    output = {
        "schema_version": 1,
        "report_id": generated_id,
        "title": title or "collect_section_scores 双报告单变量对照（转换）",
        "synthetic": False,
        "fixed": fixed_record,
        "baseline": {"effective_switches": base_switches},
        "variant": {"effective_switches": var_switches},
        "questions": [question_ids[question] for question in question_order],
        "rounds": rounds,
        "results": results,
        "denominators": {
            "baseline": {"answered": base_answered, "total": planned_total},
            "variant": {"answered": var_answered, "total": planned_total},
        },
        "model": fixed_record.get("model"),
        "index": fixed_record.get("index"),
        "dataset": fixed_record.get("dataset"),
        "rounds_planned": rounds,
        "question_set": [
            {
                "question_id": question_ids[question],
                "question": question,
                "facts": question_meta[question]["facts"],
                "kb_ids": question_meta[question]["kb_ids"],
            }
            for question in question_order
        ],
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
                "cell_mode": variant_mode,
                "threshold": resolved_var_threshold,
                "thresholds": _report_thresholds(variant_data),
                "runtime_config": var_runtime,
                "effective_switches": var_switches,
                "execution_status": var_execution,
            },
        },
        "conversion_contract": {
            "tool": "backend/scripts/convert_section_scores_reports.py",
            "coverage_to_outcome": "coverage == 1.0 => hit; 0 <= coverage < 1 => miss; 未评估/失败/复用保留原状态",
            "fixed_evidence": "model/index/dataset 仅来自 --fixed-json 显式提供；未提供保持 null/未知，不猜测",
            "source_warnings": source_warnings,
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="转换两份 collect_section_scores.py 报告为 VIS-7C 统一对照报告")
    parser.add_argument("--baseline", required=True, help="基线 collect_section_scores.py JSON 报告")
    parser.add_argument("--variant", required=True, help="对照 collect_section_scores.py JSON 报告")
    parser.add_argument("--out", required=True, help="输出统一对照报告 JSON 路径")
    parser.add_argument("--baseline-mode", choices=("baseline", "simulation"), default="baseline")
    parser.add_argument("--variant-mode", choices=("baseline", "simulation"), default="baseline")
    parser.add_argument("--baseline-threshold", type=float, default=None)
    parser.add_argument("--variant-threshold", type=float, default=None)
    parser.add_argument("--fixed-json", default=None, help="显式固定配置 JSON 文件或 JSON 字符串（缺省保持未知）")
    parser.add_argument("--title", default=None)
    parser.add_argument("--report-id", default=None)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        baseline_path = Path(args.baseline)
        variant_path = Path(args.variant)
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
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    except ConversionError as exc:
        print(f"转换失败：{exc}", file=sys.stderr)
        return 2
    print(f"已写入统一对照报告：{out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
