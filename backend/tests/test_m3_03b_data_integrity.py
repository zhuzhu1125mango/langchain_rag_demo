"""M3-03b 实验数据完整性整改：采集器→转换器→前端链夹具与保护回归。"""

from __future__ import annotations

import copy
import importlib.util
import json
import math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from scripts.collect_section_scores import aggregate_runs, load_questions
from scripts.convert_section_scores_reports import ConversionError, convert_reports

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "section_scores"
FRONTEND_FIXTURE_DIR = ROOT / "frontend" / "src" / "utils" / "__tests__" / "fixtures"


def load_chain_module():
    path = FIXTURE_DIR / "chain_scenarios.py"
    spec = importlib.util.spec_from_file_location("chain_scenarios", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CHAIN = load_chain_module()


def _runtime(top_k: int = 5, rerank: bool = False) -> dict:
    return CHAIN.make_runtime(top_k=top_k, rerank=rerank)


def _cell(runs: list[dict], facts: list[str] | None = None) -> dict:
    return aggregate_runs(runs, facts or ["事实A"])


def _report(records: list[dict], *, top_k: int = 5, rounds: int = 2) -> dict:
    return CHAIN.make_report(records, top_k=top_k, rounds=rounds, source={"kind": "real"})


def test_collector_round_runs_preserve_true_round_status_coverage_runtime_and_path():
    agg = aggregate_runs(
        [
            {
                "round": 1,
                "coverage": None,
                "failed": True,
                "error": "timeout",
                "runtime": _runtime(top_k=4),
                "elapsed_s": 1.0,
            },
            {
                "round": 2,
                "coverage": 0.0,
                "failed": False,
                "matched": [],
                "missing": ["事实A"],
                "runtime": _runtime(top_k=4),
                "elapsed_s": 1.0,
            },
        ],
        ["事实A"],
    )
    assert agg["coverage"] == 0.0
    assert agg["coverage_runs"] == [0.0]
    assert agg["failed_runs"] == 1 and agg["total_runs"] == 2
    round_runs = agg["round_runs"]
    assert [item["round"] for item in round_runs] == [1, 2]
    assert [item["status"] for item in round_runs] == ["failed", "completed"]
    assert round_runs[0]["coverage"] is None and round_runs[0]["error"] == "timeout"
    assert round_runs[1]["coverage"] == 0.0
    for item in round_runs:
        assert item["runtime"]["top_k"] == 4
        assert "score_sources" in item["run_path"]
        assert item["run_path"]["rerank_branch"] == "single"


def test_collector_rejects_invalid_coverage_from_hit_and_miss():
    agg = aggregate_runs(
        [
            {"round": 1, "coverage": float("nan"), "runtime": _runtime()},
            {"round": 2, "coverage": float("inf"), "runtime": _runtime()},
            {"round": 3, "coverage": -0.1, "runtime": _runtime()},
            {"round": 4, "coverage": 1.2, "runtime": _runtime()},
            {"round": 5, "coverage": True, "runtime": _runtime()},
        ],
        ["事实A"],
    )
    assert agg["coverage"] is None
    assert agg["coverage_runs"] == []
    assert agg["invalid_runs"] == 5
    assert [item["status"] for item in agg["round_runs"]] == ["invalid"] * 5
    assert all(item["coverage"] is None for item in agg["round_runs"])


def test_collector_question_identity_uses_explicit_id_not_only_text(tmp_path: Path):
    payload = {
        "questions": [
            {"id": "q-a", "question": "同名问题", "facts": ["f"]},
            {"id": "q-b", "question": "同名问题", "facts": ["f"]},
            {"question": "无显式题号", "facts": ["f"]},
            {"question": "无显式题号", "facts": ["f"]},
        ]
    }
    path = tmp_path / "questions.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    questions, _, _ = load_questions(str(path), [], ["kb1"])
    assert [item["question_id"] for item in questions[:2]] == ["q-a", "q-b"]
    assert questions[2]["question_id"] == questions[3]["question_id"]
    assert questions[2]["question_id"].startswith("q-")


def test_converter_round_misaligned_no_valid_pair_and_no_improvement():
    output = CHAIN.build_scenarios()["round-misaligned"]
    results = {(item["question_id"], item["round"]): item for item in output["results"]}
    assert results[("Q1", 1)]["baseline_status"] == "failed"
    assert results[("Q1", 1)]["variant"] == "hit"
    assert results[("Q1", 2)]["baseline"] == "miss"
    assert results[("Q1", 2)]["variant_status"] == "failed"
    assert output["denominators"] == {
        "baseline": {"answered": 1, "total": 2},
        "variant": {"answered": 1, "total": 2},
    }
    assert output["config_conflicts"] == []
    assert output["source_kind"] == "real" and output["synthetic"] is False


def test_converter_mid_failure_keeps_true_round_positions():
    output = CHAIN.build_scenarios()["mid-failure"]
    results = {(item["question_id"], item["round"]): item for item in output["results"]}
    assert results[("Q1", 1)]["baseline"] == "hit" and results[("Q1", 1)]["variant"] == "hit"
    assert results[("Q1", 2)]["baseline_status"] == "failed"
    assert results[("Q1", 2)]["variant"] == "hit"
    assert results[("Q1", 3)]["baseline"] == "miss"
    assert results[("Q1", 3)]["variant_status"] == "failed"
    assert output["denominators"] == {
        "baseline": {"answered": 2, "total": 3},
        "variant": {"answered": 2, "total": 3},
    }


def test_converter_all_failed_and_reused_have_zero_valid_pairs():
    all_failed = CHAIN.build_scenarios()["all-failed"]
    assert all(item.get("baseline_status") == "failed" for item in all_failed["results"])
    assert all(item.get("variant_status") == "failed" for item in all_failed["results"])
    assert all_failed["denominators"] == {
        "baseline": {"answered": 0, "total": 2},
        "variant": {"answered": 0, "total": 2},
    }

    reused = CHAIN.build_scenarios()["reused"]
    assert all(item.get("variant_status") == "reused" for item in reused["results"])
    assert all(item.get("variant") == "" for item in reused["results"])
    assert reused["denominators"] == {
        "baseline": {"answered": 2, "total": 2},
        "variant": {"answered": 0, "total": 2},
    }


def test_converter_normal_success_allows_single_variable_attribution_inputs():
    output = CHAIN.build_scenarios()["normal"]
    assert output["config_conflicts"] == []
    assert output["fixed_conflicts"] == []
    assert output["question_conflicts"] == []
    assert output["denominators"] == {
        "baseline": {"answered": 4, "total": 4},
        "variant": {"answered": 4, "total": 4},
    }
    base_switches = output["baseline"]["effective_switches"]
    var_switches = output["variant"]["effective_switches"]
    changed = [key for key in base_switches if base_switches[key] != var_switches[key]]
    assert changed == ["kb_rerank_enabled"]


def test_converter_legacy_report_missing_failed_position_stays_unknown():
    output = CHAIN.build_scenarios()["legacy-unknown-position"]
    for item in output["results"]:
        assert item.get("baseline_status") == "incomparable"
        assert item.get("baseline") == ""
        assert "缺少失败轮次位置" in item["reason"]
    assert output["denominators"]["baseline"]["answered"] == 0
    assert output["denominators"]["variant"]["answered"] == 2


def test_converter_invalid_coverage_never_hit_or_miss():
    output = CHAIN.build_scenarios()["invalid-coverage"]
    for item in output["results"]:
        assert item.get("variant_status") == "incomparable"
        assert item.get("variant") == ""
        assert "覆盖率非法" in item["reason"]
    assert output["denominators"]["variant"]["answered"] == 0

    # 直接经采集器传入非有限数，也不得进入 hit/miss
    base = _report(
        [
            CHAIN.make_record(
                "Q1",
                "非有限覆盖",
                ["事实A"],
                ["kb-demo"],
                [
                    {"round": 1, "coverage": float("nan"), "failed": False, "runtime": _runtime(top_k=4)},
                    {"round": 2, "coverage": float("inf"), "failed": False, "runtime": _runtime(top_k=4)},
                ],
            )
        ],
        top_k=4,
        rounds=2,
    )
    var = _report(
        [
            CHAIN.make_record(
                "Q1",
                "非有限覆盖",
                ["事实A"],
                ["kb-demo"],
                [
                    CHAIN.run(1, top_k=5, coverage=1.0),
                    CHAIN.run(2, top_k=5, coverage=1.0),
                ],
            )
        ],
        top_k=5,
        rounds=2,
    )
    converted = convert_reports(base, var, fixed=CHAIN.FIXED_JSON, converted_at=CHAIN.FIXED_TIME)
    for item in converted["results"]:
        assert item.get("baseline_status") == "incomparable"
        assert item.get("baseline") == ""


def test_converter_config_drift_kb_and_facts_conflicts_are_propagated():
    scenarios = CHAIN.build_scenarios()
    topk = scenarios["topk-drift"]
    assert any("实际生效配置 top_k" in text and "99" in text for text in topk["config_conflicts"])
    kb = scenarios["kb-drift"]
    assert any("知识库范围不一致" in text for text in kb["config_conflicts"])
    facts = scenarios["facts-drift"]
    assert any("预期事实不一致" in text for text in facts["config_conflicts"])


def test_converter_duplicate_conflicting_results_are_not_dropped():
    output = CHAIN.build_scenarios()["duplicate-conflict"]
    assert output["question_conflicts"]
    rows = [item for item in output["results"] if item["question_id"] == "Q1" and item["round"] == 1]
    assert len(rows) == 2
    assert {row["variant"] for row in rows} == {"hit", "miss"}
    assert output["denominators"]["baseline"]["answered"] == 0
    assert output["denominators"]["variant"]["answered"] == 0


def test_converter_fixed_declaration_cannot_override_actual_runtime_evidence():
    output = CHAIN.build_scenarios()["fixed-actual-conflict"]
    assert output["declared_fixed"]["model"] == "declared-model-not-actual"
    assert output["fixed"]["model"] == "local-model-explicit"
    assert any("固定配置 model 与真实运行证据冲突" in text for text in output["fixed_conflicts"])


def test_converter_source_statuses_are_independent_and_unknown_not_real():
    scenarios = CHAIN.build_scenarios()
    mixed = scenarios["source-mixed"]
    assert mixed["synthetic"] is True
    assert mixed["source_kind"] == "mixed"
    assert mixed["source"]["baseline"] == "real"
    assert mixed["source"]["variant"] == "synthetic"

    unknown = scenarios["source-unknown"]
    assert unknown["synthetic"] is False
    assert unknown["source_kind"] == "unknown"
    assert unknown["source"]["baseline"] == "unknown"
    assert unknown["source"]["variant"] == "unknown"
    assert unknown["source_reports"]["baseline"]["collected_at"] is None

    base = json.loads((FIXTURE_DIR / "baseline_report.json").read_text(encoding="utf-8"))
    var = json.loads((FIXTURE_DIR / "variant_report.json").read_text(encoding="utf-8"))
    for report in (base, var):
        report["synthetic"] = True
    both_synthetic = convert_reports(base, var, fixed=CHAIN.FIXED_JSON)
    assert both_synthetic["synthetic"] is True
    assert both_synthetic["source_kind"] == "synthetic"
    assert both_synthetic["source"]["baseline"] == "synthetic"
    assert both_synthetic["source"]["variant"] == "synthetic"

    replay_base = copy.deepcopy(base)
    replay_var = copy.deepcopy(var)
    for report in (replay_base, replay_var):
        report["synthetic"] = False
        report["source"] = {"kind": "historical_replay"}
    replay = convert_reports(replay_base, replay_var, fixed=CHAIN.FIXED_JSON)
    assert replay["synthetic"] is False
    assert replay["source_kind"] == "historical_replay"


def test_converter_metadata_preserves_input_hashes_collected_and_conversion_time():
    base = json.loads((FIXTURE_DIR / "baseline_report.json").read_text(encoding="utf-8"))
    var = json.loads((FIXTURE_DIR / "variant_report.json").read_text(encoding="utf-8"))
    base["collected_at"] = "2026-12-27T01:02:03Z"
    var["collected_at"] = "2026-12-27T04:05:06Z"
    output = convert_reports(
        base,
        var,
        baseline_name="baseline_report.json",
        variant_name="variant_report.json",
        fixed=CHAIN.FIXED_JSON,
        converted_at="2026-12-28T07:08:09+00:00",
    )
    meta = output["conversion_metadata"]
    assert meta["converted_at"] == "2026-12-28T07:08:09+00:00"
    assert meta["converter_version"]
    assert meta["input_hashes"]["baseline"] == output["source_reports"]["baseline"]["sha256"]
    assert meta["input_hashes"]["variant"] == output["source_reports"]["variant"]["sha256"]
    assert output["source_reports"]["baseline"]["collected_at"] == "2026-12-27T01:02:03Z"
    assert output["source_reports"]["variant"]["collected_at"] == "2026-12-27T04:05:06Z"
    assert output["conversion_contract"]["source_warnings"] == []


def test_cli_refuses_output_to_input_and_default_overwrite_and_allows_explicit_overwrite(
    tmp_path: Path, capsys
):
    converter = __import__("scripts.convert_section_scores_reports", fromlist=["x"])
    baseline_path = FIXTURE_DIR / "baseline_report.json"
    variant_path = FIXTURE_DIR / "variant_report.json"
    original_base = baseline_path.read_bytes()
    original_variant = variant_path.read_bytes()

    assert (
        converter.main(
            ["--baseline", str(baseline_path), "--variant", str(variant_path), "--out", str(baseline_path)]
        )
        == 2
    )
    assert (
        converter.main(
            ["--baseline", str(baseline_path), "--variant", str(variant_path), "--out", str(variant_path)]
        )
        == 2
    )
    assert baseline_path.read_bytes() == original_base
    assert variant_path.read_bytes() == original_variant

    out_path = tmp_path / "converted.json"
    out_path.write_text("existing-converted-report", encoding="utf-8")
    assert (
        converter.main(
            ["--baseline", str(baseline_path), "--variant", str(variant_path), "--out", str(out_path)]
        )
        == 2
    )
    assert out_path.read_text(encoding="utf-8") == "existing-converted-report"

    assert (
        converter.main(
            [
                "--baseline",
                str(baseline_path),
                "--variant",
                str(variant_path),
                "--out",
                str(out_path),
                "--overwrite",
            ]
        )
        == 0
    )
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    assert payload["conversion_metadata"]["input_hashes"]["baseline"]


def test_cli_concurrent_same_output_only_one_succeeds(tmp_path: Path):
    converter = __import__("scripts.convert_section_scores_reports", fromlist=["x"])
    baseline_path = FIXTURE_DIR / "baseline_report.json"
    variant_path = FIXTURE_DIR / "variant_report.json"
    out_path = tmp_path / "concurrent.json"

    def run_once(_index: int) -> int:
        return converter.main(
            ["--baseline", str(baseline_path), "--variant", str(variant_path), "--out", str(out_path)]
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        codes = list(pool.map(run_once, range(4)))
    assert codes.count(0) == 1
    assert codes.count(2) == 3
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert payload["conversion_metadata"]["converter_version"]


def test_frontend_chain_fixtures_equal_collector_converter_output():
    scenarios = CHAIN.build_scenarios()
    for name, filename in CHAIN.SCENARIO_FILES.items():
        fixture_path = FRONTEND_FIXTURE_DIR / filename
        assert fixture_path.exists(), f"缺少前端链夹具：{fixture_path}"
        committed = json.loads(fixture_path.read_text(encoding="utf-8"))
        assert committed == scenarios[name], f"前端链夹具与采集器→转换器输出不一致：{filename}"
