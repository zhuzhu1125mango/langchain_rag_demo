"""VIS-7Cb：collect_section_scores.py 双报告转换契约回归。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "convert_section_scores_reports.py"
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "section_scores"


def load_module():
    spec = importlib.util.spec_from_file_location("convert_section_scores_reports", SCRIPT_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CONVERTER = load_module()


def load_fixture(name: str):
    path = FIXTURE_DIR / name
    raw = path.read_bytes()
    return json.loads(raw.decode("utf-8")), raw


def test_converts_real_script_structure_and_preserves_hashes_and_unknowns():
    baseline, baseline_raw = load_fixture("baseline_report.json")
    variant, variant_raw = load_fixture("variant_report.json")
    output = CONVERTER.convert_reports(
        baseline,
        variant,
        baseline_name="baseline_report.json",
        variant_name="variant_report.json",
        baseline_sha256=hashlib.sha256(baseline_raw).hexdigest(),
        variant_sha256=hashlib.sha256(variant_raw).hexdigest(),
        baseline_bytes=len(baseline_raw),
        variant_bytes=len(variant_raw),
    )

    assert output["schema_version"] == 1
    assert output["synthetic"] is False
    assert output["fixed"] == {}
    assert output["model"] is None
    assert output["index"] is None
    assert output["dataset"] is None
    assert output["rounds"] == 2
    assert output["questions"] == ["Q1", "Q2", "Q3", "Q4", "Q5"]
    assert len(output["question_set"]) == 5
    assert output["question_set"][0]["question"].startswith("示例问题一")
    assert output["question_set"][0]["facts"] == ["事实A", "事实B"]
    assert output["question_set"][0]["kb_ids"] == ["kb-demo"]
    assert output["source_reports"]["baseline"]["sha256"] == hashlib.sha256(baseline_raw).hexdigest()
    assert output["source_reports"]["variant"]["sha256"] == hashlib.sha256(variant_raw).hexdigest()
    assert output["source_reports"]["baseline"]["bytes"] == len(baseline_raw)
    assert output["source_reports"]["baseline"]["script"] == "collect_section_scores.py"
    assert output["execution_status"]["variant"]["failed_questions"] == 1
    assert output["execution_status"]["baseline"]["execution_status"] == "completed"

    base_switches = output["baseline"]["effective_switches"]
    var_switches = output["variant"]["effective_switches"]
    assert set(base_switches) == set(var_switches)
    changed = [key for key in base_switches if base_switches[key] != var_switches[key]]
    assert changed == ["kb_rerank_enabled"]
    assert base_switches["kb_rerank_enabled"] is False
    assert var_switches["kb_rerank_enabled"] is True
    assert base_switches["top_k"] == 5

    results = {(item["question_id"], item["round"]): item for item in output["results"]}
    assert len(results) == 10
    assert results[("Q1", 1)]["baseline"] == "hit" and results[("Q1", 1)]["variant"] == "hit"
    assert results[("Q2", 1)]["baseline"] == "hit" and results[("Q2", 1)]["variant"] == "miss"
    assert results[("Q2", 2)]["baseline"] == "miss" and results[("Q2", 2)]["variant"] == "hit"
    assert results[("Q3", 1)]["baseline"] == "miss" and results[("Q3", 1)]["variant"] == "miss"
    assert results[("Q5", 1)]["variant_status"] == "failed"
    assert "desensitized generation timeout" in results[("Q5", 1)]["reason"]
    assert output["denominators"] == {
        "baseline": {"answered": 10, "total": 10},
        "variant": {"answered": 8, "total": 10},
    }


def test_simulation_cell_requires_explicit_threshold_and_preserves_reuse_status():
    baseline, _ = load_fixture("baseline_report.json")
    variant, _ = load_fixture("variant_report.json")
    with pytest.raises(CONVERTER.ConversionError) as exc:
        CONVERTER.convert_reports(
            baseline, variant, variant_mode="simulation", variant_threshold=None
        )
    assert "多个阈值" in str(exc.value)

    output = CONVERTER.convert_reports(
        baseline,
        variant,
        variant_mode="simulation",
        variant_threshold=0.4,
        fixed={
            "dataset": {"id": "desensitized-ds", "version": "v1"},
            "model": "local-model-explicit",
            "index": {"version": "idx-desensitized"},
        },
    )
    assert output["source_reports"]["variant"]["cell_mode"] == "simulation"
    assert output["source_reports"]["variant"]["threshold"] == 0.4
    results = {(item["question_id"], item["round"]): item for item in output["results"]}
    assert results[("Q4", 1)]["variant_status"] == "reused"
    assert "skip_score" in results[("Q4", 1)]["reason"]
    assert output["model"] == "local-model-explicit"
    assert output["index"] == {"version": "idx-desensitized"}
    assert output["dataset"] == {"id": "desensitized-ds", "version": "v1"}
    assert output["fixed"]["model"] == "local-model-explicit"
    assert output["execution_status"]["variant"]["skipped_expansion_questions"] == 1


def test_missing_answer_evidence_keeps_not_run_and_failed_does_not_guess():
    base = {
        "runtime_config": {"planned_rounds": 1, "answer_enabled": False},
        "records": [
            {
                "question": "Q-unanswered",
                "facts": ["f"],
                "baseline": {"coverage": None, "coverage_runs": [], "failed_runs": 0},
            },
            {
                "question": "Q-failed",
                "facts": ["f"],
                "error": "generation failed",
                "baseline": {"coverage": None, "coverage_runs": [], "failed_runs": 1},
            },
        ],
    }
    variant = {
        "runtime_config": {"planned_rounds": 1, "answer_enabled": False},
        "records": [
            {
                "question": "Q-unanswered",
                "facts": ["f"],
                "baseline": {"coverage": None, "coverage_runs": [], "failed_runs": 0},
            },
            {
                "question": "Q-failed",
                "facts": ["f"],
                "baseline": {"coverage": None, "coverage_runs": [], "failed_runs": 0},
            },
        ],
    }
    output = CONVERTER.convert_reports(base, variant)
    results = {item["question_id"]: item for item in output["results"]}
    assert results["Q1"]["baseline_status"] == "not_run"
    assert results["Q1"]["variant_status"] == "not_run"
    assert "未启用 --answer" in results["Q1"]["reason"]
    assert results["Q2"]["baseline_status"] == "failed"
    assert results["Q2"]["variant_status"] == "not_run"
    assert output["denominators"]["baseline"] == {"answered": 0, "total": 2}
    assert output["denominators"]["variant"] == {"answered": 0, "total": 2}


def test_fixed_must_be_explicit_and_cli_writes_output(tmp_path: Path):
    baseline_path = FIXTURE_DIR / "baseline_report.json"
    variant_path = FIXTURE_DIR / "variant_report.json"
    out_path = tmp_path / "converted.json"
    code = CONVERTER.main(
        [
            "--baseline",
            str(baseline_path),
            "--variant",
            str(variant_path),
            "--out",
            str(out_path),
        ]
    )
    assert code == 0
    data = json.loads(out_path.read_text(encoding="utf-8"))
    assert data["source_reports"]["baseline"]["sha256"] == hashlib.sha256(
        baseline_path.read_bytes()
    ).hexdigest()
    assert data["fixed"] == {}
    assert data["model"] is None
    assert data["index"] is None

    bad_code = CONVERTER.main(
        [
            "--baseline",
            str(baseline_path),
            "--variant",
            str(variant_path),
            "--out",
            str(tmp_path / "bad.json"),
            "--fixed-json",
            "not-json",
        ]
    )
    assert bad_code == 2
