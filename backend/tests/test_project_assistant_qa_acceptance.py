"""M2-04 回答质量验收集与真实评测脚本离线测试（不调用真实模型）。"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

import pytest

from scripts import eval_project_assistant_qa as eval_script
from src.project_assistant.model_gate import NoLocalModelAvailableError
from src.project_assistant.qa_eval import build_eval_row, expected_matches, summarize_eval

FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "project_assistant"
    / "qa_acceptance_v1.jsonl"
)
REQUIRED_KEYS = {
    "id",
    "maps_to",
    "fixture",
    "synthetic",
    "question",
    "evidence",
    "model_output",
    "expected",
    "forbidden_answer_phrases",
    "counterexample",
}


def load_cases():
    return [json.loads(line) for line in FIXTURE.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_acceptance_set_is_complete_synthetic_and_covers_t14():
    cases = load_cases()
    assert len(cases) == 9
    ids = [case["id"] for case in cases]
    assert len(set(ids)) == len(ids)
    for case in cases:
        assert REQUIRED_KEYS <= set(case), case["id"]
        assert case["fixture"] == "fixture-v1"
        assert case["synthetic"] is True
        assert case["question"].strip()
        assert case["expected"]
        assert case["counterexample"]["why"]
        assert "model_output" in case["counterexample"]
    mapped = {case["maps_to"] for case in cases}
    assert {"T02", "T07", "T12", "T14"} <= mapped
    t14 = [case for case in cases if case["maps_to"] == "T14"]
    assert len(t14) >= 3


def test_all_positive_examples_match_expected_and_never_accept_unsupported():
    rows = []
    for case in load_cases():
        row = build_eval_row(case, case["model_output"], latency_ms=12)
        assert row["expected_matched"], (case["id"], row)
        assert row["forbidden_phrases_absent"], (case["id"], row)
        assert row["accept_unsupported_claims"] is False, case["id"]
        assert row["preserve_verifiable_evidence"] is True, case["id"]
        assert row["error"] is None
        rows.append(row)
    metrics = summarize_eval(rows)
    assert metrics["total_cases"] == 9
    assert metrics["expected_matched"] == 9
    assert metrics["expected_match_rate"] == 1.0
    assert metrics["forbidden_phrases_absent"] == 9
    assert metrics["accept_unsupported_claims"] == 0
    assert metrics["errors"] == 0
    assert metrics["status_ok"] == 3
    assert metrics["status_unknown"] == 6
    assert metrics["rejected_citations"] == 5
    assert metrics["average_latency_ms"] == 12.0


def test_every_case_counterexample_is_rejected():
    for case in load_cases():
        bad_row = build_eval_row(case, case["counterexample"]["model_output"])
        assert not bad_row["expected_matched"], (case["id"], bad_row)
        # 反例中不会出现真正的无依据结论被当作已核实结果
        assert bad_row["accept_unsupported_claims"] is False


def test_t14_positive_preserves_verifiable_evidence_and_rejects_unknown_id():
    case = next(c for c in load_cases() if c["id"] == "QA-03")
    row = build_eval_row(case, case["model_output"])
    assert row["status"] == "unknown"
    assert row["cited_ids"] == ["E1"]
    assert row["rejected_ids"] == ["E-404"]
    assert row["citations"][0]["locator"] == "fixture:report#E1"
    assert row["missing_evidence_hint"] is True
    assert "E-404 支持该结论" not in row["answer"]
    assert "按缺失引用直接通过" not in row["answer"]


def test_no_selection_case_returns_unknown_without_evidence():
    case = next(c for c in load_cases() if c["id"] == "QA-05")
    row = build_eval_row(case, case["model_output"])
    assert row["status"] == "unknown"
    assert row["reason"] == "no_selected_evidence"
    assert row["rejected_ids"] == ["E1"]
    assert row["cited_ids"] == []
    assert row["missing_evidence_hint"] is True
    assert row["answer"].startswith("未知")


def test_eval_script_loads_cases_and_writes_report_when_run_live_is_faked(tmp_path, monkeypatch):
    cases = eval_script.load_cases(FIXTURE)
    assert len(cases) == 9
    rows = [build_eval_row(case, case["model_output"], latency_ms=5) for case in cases]

    async def fake_run_live(input_cases, *, model_id=None):
        assert model_id is None
        assert len(input_cases) == 9
        return {"id": "local-test", "display_name": "本地测试", "local": True}, rows

    monkeypatch.setattr(eval_script, "run_live", fake_run_live)
    out = tmp_path / "live-eval.json"
    args = argparse.Namespace(
        cases=str(FIXTURE), out=str(out), model_id=None, limit=0
    )
    code = asyncio.run(eval_script.main_async(args))
    assert code == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert payload["mode"] == "live_local_model"
    assert payload["ci_gate"] is False
    assert payload["model"]["id"] == "local-test"
    assert payload["policy"] == {"local_only": True, "external_fallback_allowed": False}
    assert payload["metrics"]["expected_matched"] == 9
    assert len(payload["rows"]) == 9


def test_eval_script_missing_local_model_exits_nonzero_without_report(tmp_path, monkeypatch):
    class FakeGate:
        def select(self, model_id=None):
            raise NoLocalModelAvailableError("无本地模型")

    monkeypatch.setattr(eval_script, "LocalModelGate", FakeGate)
    out = tmp_path / "missing.json"
    args = argparse.Namespace(
        cases=str(FIXTURE), out=str(out), model_id=None, limit=0
    )
    code = asyncio.run(eval_script.main_async(args))
    assert code == 2
    assert not out.exists()


def test_eval_script_invalid_cases_returns_2(tmp_path):
    bad = tmp_path / "bad.jsonl"
    bad.write_text("{not-json}\n", encoding="utf-8")
    args = argparse.Namespace(cases=str(bad), out=str(tmp_path / "o.json"), model_id=None, limit=0)
    assert asyncio.run(eval_script.main_async(args)) == 2


def test_expected_matches_handles_missing_optional_keys():
    result = {
        "status": "ok",
        "citations": [{"locator": "a#L1"}],
        "evidence": [{"id": "E1"}],
    }
    assert expected_matches(result, {"status": "ok"})
    assert expected_matches(result, {"citation_locators": ["a#L1"], "evidence_count": 1})
    assert not expected_matches(result, {"status": "unknown"})
    assert not expected_matches(result, {"citation_locators": ["b#L2"]})
