"""M3-03b 跨层夹具场景：collect_section_scores.aggregate_runs → convert_section_scores_reports → 前端分析。

这些函数只生成脱敏合成数据，不调用模型/数据库；用于保证前端链夹具确实来自采集器与转换器，
而不是手工改写的期望 JSON。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from scripts.collect_section_scores import aggregate_runs
from scripts.convert_section_scores_reports import convert_reports

FIXED_TIME = "2026-12-28T00:00:00+00:00"
FIXED_JSON = {
    "dataset": {"id": "desensitized-ds", "version": "v1"},
    "model": "local-model-explicit",
    "index": {"version": "idx-desensitized"},
}
ACTUAL_FIXED = {
    "dataset": {"id": "desensitized-ds", "version": "v1"},
    "model": "local-model-explicit",
    "index": {"version": "idx-desensitized"},
}


def runtime_config(*, top_k: int = 5, rerank: bool = False, rounds: int = 2) -> Dict[str, Any]:
    return {
        "top_k": top_k,
        "kb_enable_hybrid_search": True,
        "kb_rerank_enabled": rerank,
        "kb_rerank_top_k": 12,
        "kb_rerank_provider": "local",
        "kb_rerank_model": "rerank-desensitized",
        "kb_multi_query_enabled": False,
        "kb_multi_query_rerank_max_subquery": False,
        "kb_multi_query_channel_top_k": 5,
        "search_enable_multi_query": False,
        "kb_neighbor_expand_enabled": False,
        "kb_section_expand_enabled": False,
        "kb_table_fold_enabled": True,
        "kb_section_expand_min_section_score": 0.4,
        "kb_section_expand_skip_score": 0.9,
        "kb_section_expand_title_gap": 0.15,
        "thresholds": [0.4],
        "planned_rounds": rounds,
        "answer_enabled": True,
    }


def make_runtime(*, top_k: int, rerank: bool = False) -> Dict[str, Any]:
    return {
        "top_k": top_k,
        "multi_query_enabled": False,
        "multi_query_rerank_max_subquery": False,
        "rerank_enabled": rerank,
        "rerank_top_k": 12,
        "section_expand_enabled": False,
        "section_expand_title_gap": 0.15,
        "section_expand_skip_score": 0.9,
        "section_expand_min_section_score": 0.4,
        "rewritten_queries": ["示例问题"],
        "multi_query_attempted": False,
        "multi_query_rewrite_error": None,
        "rerank_branch": "single",
        "rerank_candidates": 5 if rerank else 0,
        "score_sources": ["rerank"] if rerank else ["dense"],
        "rerank_fallback": False,
        "semantic_cache_hit": False,
        "generation_failed": False,
    }


def run(
    round_number: int,
    *,
    top_k: int,
    rerank: bool = False,
    coverage: Optional[float],
    failed: bool = False,
    error: str = "desensitized generation timeout",
) -> Dict[str, Any]:
    runtime = make_runtime(top_k=top_k, rerank=rerank)
    matched = ["事实A"] if coverage == 1.0 else []
    missing = ["事实A"] if coverage != 1.0 else []
    return {
        "round": round_number,
        "coverage": None if failed else coverage,
        "failed": failed,
        "error": error if failed else None,
        "matched": matched,
        "missing": missing,
        "answer_len": 20 if not failed else 0,
        "elapsed_s": 1.0,
        "runtime": runtime,
    }


def make_record(
    question_id: str,
    question: str,
    facts: Sequence[str],
    kb_ids: Sequence[str],
    runs: Sequence[Dict[str, Any]],
    *,
    error: Optional[str] = None,
    simulations: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    cell = aggregate_runs(list(runs), list(facts))
    record: Dict[str, Any] = {
        "question_id": question_id,
        "question": question,
        "kb_ids": list(kb_ids),
        "facts": list(facts),
        "baseline": cell,
        "simulations": simulations or {},
        "threshold_order": [0.4],
        "error": error,
    }
    return record


def make_report(
    records: Sequence[Dict[str, Any]],
    *,
    top_k: int,
    rerank: bool = False,
    rounds: int = 2,
    source: Optional[Dict[str, Any]] = None,
    collected_at: Optional[str] = "2026-12-28T00:00:00Z",
    include_actual_fixed: bool = True,
) -> Dict[str, Any]:
    runtime = runtime_config(top_k=top_k, rerank=rerank, rounds=rounds)
    if include_actual_fixed:
        runtime.update(ACTUAL_FIXED)
    report: Dict[str, Any] = {
        "config": {"input": "desensitized/questions.json", "answer": True, "rounds": rounds, "thresholds": [0.4]},
        "runtime_config": runtime,
        "thresholds": [0.4],
        "records": list(records),
        "summary": [],
        "attribution": {},
    }
    if source is not None:
        report["source"] = source
    if collected_at is not None:
        report["collected_at"] = collected_at
        report["collector_version"] = "m3-03b-1"
    return report


def convert(
    baseline: Dict[str, Any],
    variant: Dict[str, Any],
    *,
    fixed: Optional[Dict[str, Any]] = None,
    variant_mode: str = "baseline",
    variant_threshold: Optional[float] = None,
) -> Dict[str, Any]:
    return convert_reports(
        baseline,
        variant,
        baseline_name="baseline.json",
        variant_name="variant.json",
        fixed=FIXED_JSON if fixed is None else fixed,
        variant_mode=variant_mode,
        variant_threshold=variant_threshold,
        converted_at=FIXED_TIME,
    )


def _normal_report(*, top_k: int, rerank: bool) -> Dict[str, Any]:
    return make_report(
        [
            make_record(
                "Q1",
                "示例问题一：检索策略说明",
                ["事实A"],
                ["kb-demo"],
                [run(1, top_k=top_k, rerank=rerank, coverage=1.0)],
            )
        ],
        top_k=top_k,
        rerank=rerank,
        rounds=1,
        source={"kind": "real"},
    )


def build_scenarios() -> Dict[str, Dict[str, Any]]:
    scenarios: Dict[str, Dict[str, Any]] = {}

    # 1. 首轮失败错位：基线 [失败, 未命中]，对照 [命中, 失败]
    base = make_report(
        [
            make_record(
                "Q1",
                "示例问题一：失败轮次错位",
                ["事实A"],
                ["kb-demo"],
                [
                    run(1, top_k=4, coverage=None, failed=True),
                    run(2, top_k=4, coverage=0.0),
                ],
            )
        ],
        top_k=4,
        rounds=2,
        source={"kind": "real"},
    )
    var = make_report(
        [
            make_record(
                "Q1",
                "示例问题一：失败轮次错位",
                ["事实A"],
                ["kb-demo"],
                [
                    run(1, top_k=5, coverage=1.0),
                    run(2, top_k=5, coverage=None, failed=True),
                ],
            )
        ],
        top_k=5,
        rounds=2,
        source={"kind": "real"},
    )
    scenarios["round-misaligned"] = convert(base, var)

    # 2. 中途失败：3 轮，失败轮号保留，不前后错位
    base = make_report(
        [
            make_record(
                "Q1",
                "示例问题二：中途失败",
                ["事实A"],
                ["kb-demo"],
                [
                    run(1, top_k=4, coverage=1.0),
                    run(2, top_k=4, coverage=None, failed=True),
                    run(3, top_k=4, coverage=0.0),
                ],
            )
        ],
        top_k=4,
        rounds=3,
        source={"kind": "real"},
    )
    var = make_report(
        [
            make_record(
                "Q1",
                "示例问题二：中途失败",
                ["事实A"],
                ["kb-demo"],
                [
                    run(1, top_k=5, coverage=1.0),
                    run(2, top_k=5, coverage=1.0),
                    run(3, top_k=5, coverage=None, failed=True),
                ],
            )
        ],
        top_k=5,
        rounds=3,
        source={"kind": "real"},
    )
    scenarios["mid-failure"] = convert(base, var)

    # 3. 全失败：两侧都没有有效配对
    base = make_report(
        [
            make_record(
                "Q1",
                "示例问题三：全部失败",
                ["事实A"],
                ["kb-demo"],
                [
                    run(1, top_k=4, coverage=None, failed=True),
                    run(2, top_k=4, coverage=None, failed=True),
                ],
            )
        ],
        top_k=4,
        rounds=2,
        source={"kind": "real"},
    )
    var = make_report(
        [
            make_record(
                "Q1",
                "示例问题三：全部失败",
                ["事实A"],
                ["kb-demo"],
                [
                    run(1, top_k=5, coverage=None, failed=True),
                    run(2, top_k=5, coverage=None, failed=True),
                ],
            )
        ],
        top_k=5,
        rounds=2,
        source={"kind": "real"},
    )
    scenarios["all-failed"] = convert(base, var)

    # 4. 结果复用：对照 simulation 单元 skipped_expansion，复用基准结果
    base = make_report(
        [
            make_record(
                "Q1",
                "示例问题四：回填跳过复用",
                ["事实A"],
                ["kb-demo"],
                [
                    run(1, top_k=4, coverage=1.0),
                    run(2, top_k=4, coverage=0.0),
                ],
            )
        ],
        top_k=4,
        rounds=2,
        source={"kind": "real"},
    )
    variant_baseline = aggregate_runs(
        [
            run(1, top_k=5, coverage=1.0),
            run(2, top_k=5, coverage=0.0),
        ],
        ["事实A"],
    )
    reused_cell = {
        **variant_baseline,
        "skipped_expansion": True,
        "note": "首块分高于 skip，回填未触发，阈值不影响结果",
        "round_runs": [
            {**item, "status": "reused", "original_status": item.get("status"), "reused_from": "baseline"}
            for item in variant_baseline["round_runs"]
        ],
    }
    var = make_report(
        [
            make_record(
                "Q1",
                "示例问题四：回填跳过复用",
                ["事实A"],
                ["kb-demo"],
                [
                    run(1, top_k=5, coverage=1.0),
                    run(2, top_k=5, coverage=0.0),
                ],
                simulations={"0.4": reused_cell},
            )
        ],
        top_k=5,
        rounds=2,
        source={"kind": "real"},
    )
    scenarios["reused"] = convert(
        base, var, variant_mode="simulation", variant_threshold=0.4
    )

    # 5. 正常成功：固定配置一致、仅一个实际生效变量变化、全部轮次有效
    base = make_report(
        [
            make_record(
                "Q1",
                "示例问题一：检索策略说明",
                ["事实A"],
                ["kb-demo"],
                [
                    run(1, top_k=5, rerank=False, coverage=0.0),
                    run(2, top_k=5, rerank=False, coverage=1.0),
                ],
            ),
            make_record(
                "Q2",
                "示例问题二：失败重试边界",
                ["事实A"],
                ["kb-demo"],
                [
                    run(1, top_k=5, rerank=False, coverage=1.0),
                    run(2, top_k=5, rerank=False, coverage=0.0),
                ],
            ),
        ],
        top_k=5,
        rerank=False,
        rounds=2,
        source={"kind": "real"},
    )
    var = make_report(
        [
            make_record(
                "Q1",
                "示例问题一：检索策略说明",
                ["事实A"],
                ["kb-demo"],
                [
                    run(1, top_k=5, rerank=True, coverage=1.0),
                    run(2, top_k=5, rerank=True, coverage=1.0),
                ],
            ),
            make_record(
                "Q2",
                "示例问题二：失败重试边界",
                ["事实A"],
                ["kb-demo"],
                [
                    run(1, top_k=5, rerank=True, coverage=1.0),
                    run(2, top_k=5, rerank=True, coverage=0.0),
                ],
            ),
        ],
        top_k=5,
        rerank=True,
        rounds=2,
        source={"kind": "real"},
    )
    scenarios["normal"] = convert(base, var)

    # 6. 第二轮 top_k 漂移为 99
    base = make_report(
        [
            make_record(
                "Q1",
                "示例问题一：配置漂移",
                ["事实A"],
                ["kb-demo"],
                [
                    run(1, top_k=4, coverage=1.0),
                    run(2, top_k=4, coverage=1.0),
                ],
            )
        ],
        top_k=4,
        rounds=2,
        source={"kind": "real"},
    )
    var = make_report(
        [
            make_record(
                "Q1",
                "示例问题一：配置漂移",
                ["事实A"],
                ["kb-demo"],
                [
                    run(1, top_k=5, coverage=1.0),
                    run(2, top_k=5, coverage=1.0),
                ],
            )
        ],
        top_k=5,
        rounds=2,
        source={"kind": "real"},
    )
    var["records"][0]["baseline"]["round_runs"][1]["runtime"]["top_k"] = 99
    scenarios["topk-drift"] = convert(base, var)

    # 7. 相同问题更换知识库范围
    base = make_report(
        [
            make_record(
                "Q1",
                "示例问题一：知识库范围核对",
                ["事实A"],
                ["kb-demo"],
                [run(1, top_k=5, coverage=1.0)],
            )
        ],
        top_k=5,
        rounds=1,
        source={"kind": "real"},
    )
    var = make_report(
        [
            make_record(
                "Q1",
                "示例问题一：知识库范围核对",
                ["事实A"],
                ["kb-other"],
                [run(1, top_k=5, coverage=1.0)],
            )
        ],
        top_k=5,
        rounds=1,
        source={"kind": "real"},
    )
    scenarios["kb-drift"] = convert(base, var)

    # 8. 相同问题改变预期事实
    base = make_report(
        [
            make_record(
                "Q1",
                "示例问题一：预期事实核对",
                ["事实A"],
                ["kb-demo"],
                [run(1, top_k=5, coverage=1.0)],
            )
        ],
        top_k=5,
        rounds=1,
        source={"kind": "real"},
    )
    var = make_report(
        [
            make_record(
                "Q1",
                "示例问题一：预期事实核对",
                ["事实B"],
                ["kb-demo"],
                [run(1, top_k=5, coverage=1.0)],
            )
        ],
        top_k=5,
        rounds=1,
        source={"kind": "real"},
    )
    scenarios["facts-drift"] = convert(base, var)

    # 9. 同名问题追加反向冲突结果
    base = make_report(
        [
            make_record(
                "Q1",
                "示例问题一：重复结果冲突",
                ["事实A"],
                ["kb-demo"],
                [run(1, top_k=5, rerank=False, coverage=1.0)],
            )
        ],
        top_k=5,
        rerank=False,
        rounds=1,
        source={"kind": "real"},
    )
    var = make_report(
        [
            make_record(
                "Q1",
                "示例问题一：重复结果冲突",
                ["事实A"],
                ["kb-demo"],
                [run(1, top_k=5, rerank=True, coverage=1.0)],
            ),
            make_record(
                "Q1",
                "示例问题一：重复结果冲突",
                ["事实A"],
                ["kb-demo"],
                [run(1, top_k=5, rerank=True, coverage=0.0)],
            ),
        ],
        top_k=5,
        rerank=True,
        rounds=1,
        source={"kind": "real"},
    )
    scenarios["duplicate-conflict"] = convert(base, var)

    # 10. 一侧真实一侧合成：混合来源且全局提示合成
    base = _normal_report(top_k=5, rerank=False)
    base["source"] = {"kind": "real"}
    var = _normal_report(top_k=5, rerank=True)
    var["source"] = {"kind": "synthetic"}
    scenarios["source-mixed"] = convert(base, var)

    # 11. 未知来源：不默认真实
    base = make_report(
        [
            make_record(
                "Q1",
                "示例问题一：未知来源",
                ["事实A"],
                ["kb-demo"],
                [run(1, top_k=5, coverage=1.0)],
            )
        ],
        top_k=5,
        rounds=1,
        source=None,
        collected_at=None,
        include_actual_fixed=True,
    )
    var = make_report(
        [
            make_record(
                "Q1",
                "示例问题一：未知来源",
                ["事实A"],
                ["kb-demo"],
                [run(1, top_k=5, rerank=True, coverage=1.0)],
            )
        ],
        top_k=5,
        rerank=True,
        rounds=1,
        source=None,
        collected_at=None,
        include_actual_fixed=True,
    )
    scenarios["source-unknown"] = convert(base, var)

    # 12. 人工声明固定字段与真实运行证据冲突
    base = make_report(
        [
            make_record(
                "Q1",
                "示例问题一：固定字段冲突",
                ["事实A"],
                ["kb-demo"],
                [run(1, top_k=5, rerank=False, coverage=1.0)],
            )
        ],
        top_k=5,
        rerank=False,
        rounds=1,
        source={"kind": "real"},
    )
    var = make_report(
        [
            make_record(
                "Q1",
                "示例问题一：固定字段冲突",
                ["事实A"],
                ["kb-demo"],
                [run(1, top_k=5, rerank=True, coverage=1.0)],
            )
        ],
        top_k=5,
        rerank=True,
        rounds=1,
        source={"kind": "real"},
    )
    scenarios["fixed-actual-conflict"] = convert(
        base,
        var,
        fixed={
            "dataset": {"id": "desensitized-ds", "version": "v1"},
            "model": "declared-model-not-actual",
            "index": {"version": "idx-desensitized"},
        },
    )

    # 13. 旧报告缺少失败轮次位置：保持未知，不猜测轮次
    base = {
        "runtime_config": {"planned_rounds": 2, "answer_enabled": True, **runtime_config(top_k=5, rerank=False, rounds=2)},
        "thresholds": [0.4],
        "source": {"kind": "real"},
        "records": [
            {
                "question": "示例问题一：旧报告失败位置未知",
                "kb_ids": ["kb-demo"],
                "facts": ["事实A"],
                "baseline": {
                    "coverage": 1.0,
                    "coverage_runs": [1.0],
                    "failed_runs": 1,
                    "total_runs": 2,
                },
            }
        ],
    }
    var = {
        "runtime_config": {"planned_rounds": 2, "answer_enabled": True, **runtime_config(top_k=5, rerank=False, rounds=2)},
        "thresholds": [0.4],
        "source": {"kind": "real"},
        "records": [
            {
                "question": "示例问题一：旧报告失败位置未知",
                "kb_ids": ["kb-demo"],
                "facts": ["事实A"],
                "baseline": {
                    "coverage": 0.0,
                    "coverage_runs": [0.0, 0.0],
                    "failed_runs": 0,
                    "total_runs": 2,
                },
            }
        ],
    }
    scenarios["legacy-unknown-position"] = convert(base, var)

    # 14. 非法覆盖率（负数 / 超出 1）不纳入 hit/miss
    base = make_report(
        [
            make_record(
                "Q1",
                "示例问题一：非法覆盖率",
                ["事实A"],
                ["kb-demo"],
                [
                    run(1, top_k=4, coverage=1.0),
                    run(2, top_k=4, coverage=0.0),
                ],
            )
        ],
        top_k=4,
        rounds=2,
        source={"kind": "real"},
    )
    var = make_report(
        [
            make_record(
                "Q1",
                "示例问题一：非法覆盖率",
                ["事实A"],
                ["kb-demo"],
                [
                    run(1, top_k=5, coverage=1.0),
                    run(2, top_k=5, coverage=0.0),
                ],
            )
        ],
        top_k=5,
        rounds=2,
        source={"kind": "real"},
    )
    var["records"][0]["baseline"]["round_runs"][0]["coverage"] = -0.1
    var["records"][0]["baseline"]["round_runs"][1]["coverage"] = 1.2
    scenarios["invalid-coverage"] = convert(base, var)

    return scenarios


SCENARIO_FILES = {
    "round-misaligned": "section-scores-chain-round-misaligned.json",
    "mid-failure": "section-scores-chain-mid-failure.json",
    "all-failed": "section-scores-chain-all-failed.json",
    "reused": "section-scores-chain-reused.json",
    "normal": "section-scores-chain-normal.json",
    "topk-drift": "section-scores-chain-topk-drift.json",
    "kb-drift": "section-scores-chain-kb-drift.json",
    "facts-drift": "section-scores-chain-facts-drift.json",
    "duplicate-conflict": "section-scores-chain-duplicate-conflict.json",
    "source-mixed": "section-scores-chain-source-mixed.json",
    "source-unknown": "section-scores-chain-source-unknown.json",
    "fixed-actual-conflict": "section-scores-chain-fixed-actual-conflict.json",
    "legacy-unknown-position": "section-scores-chain-legacy-unknown-position.json",
    "invalid-coverage": "section-scores-chain-invalid-coverage.json",
}
