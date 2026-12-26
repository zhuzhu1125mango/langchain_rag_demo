"""M2-04 回答质量验收集与真实评测脚本离线测试（不调用真实模型）。"""

from __future__ import annotations

import argparse
import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from scripts import eval_project_assistant_qa as eval_script
from src.project_assistant.model_gate import NoLocalModelAvailableError
from src.project_assistant.qa_eval import (
    FACT_FAIL,
    FACT_PASS,
    FACT_UNVERIFIED,
    build_eval_row,
    build_error_row,
    check_fact_quality,
    expected_matches,
    summarize_eval,
)

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "project_assistant"
PARSER_FIXTURE = FIXTURE_DIR / "qa_acceptance_v1.jsonl"
LIVE_FIXTURE = FIXTURE_DIR / "qa_live_v1.jsonl"
VALIDATION_FIXTURE = FIXTURE_DIR / "qa_validation_v1.jsonl"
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
REQUIRED_LIVE_KEYS = {
    "id",
    "maps_to",
    "suite",
    "fixture",
    "synthetic",
    "question",
    "evidence",
    "verification",
    "reference_answer",
    "counterexample",
}


def _load(path: Path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_parser_acceptance_set_is_complete_synthetic_and_covers_t14():
    cases = _load(PARSER_FIXTURE)
    assert len(cases) == 9
    ids = [case["id"] for case in cases]
    assert len(set(ids)) == len(ids)
    for case in cases:
        assert REQUIRED_KEYS <= set(case), case["id"]
        assert case["suite"] == "citation_parser"
        assert case["fixture"] == "fixture-v1"
        assert case["synthetic"] is True
        assert case["question"].strip()
        assert case["expected"]
        assert case["verification"]
        assert case["counterexample"]["why"]
        assert "model_output" in case["counterexample"]
    mapped = {case["maps_to"] for case in cases}
    assert {"T02", "T07", "T12", "T14"} <= mapped
    t14 = [case for case in cases if case["maps_to"] == "T14"]
    assert len(t14) >= 3


def test_parser_rules_match_expected_and_never_accept_unsupported():
    rows = []
    for case in _load(PARSER_FIXTURE):
        row = build_eval_row(case, case["model_output"], latency_ms=12)
        assert row["expected_matched"], (case["id"], row)
        assert row["forbidden_phrases_absent"], (case["id"], row)
        assert row["accept_unsupported_claims"] is False, case["id"]
        assert row["preserve_verifiable_evidence"] is True, case["id"]
        assert row["fact_status"] in {FACT_PASS, FACT_FAIL}
        assert row["error"] is None
        rows.append(row)
    metrics = summarize_eval(rows)
    assert metrics["total_cases"] == 9
    assert metrics["parser_cases"] == 9
    assert metrics["expected_matched"] == 9
    assert metrics["expected_match_rate"] == 1.0
    # 展示答案（服务端安全文案）里不含禁止短语；原始输出中的错误结论单列在 fact 指标
    assert metrics["forbidden_phrases_absent"] == 9
    assert metrics["online_accept_unsupported_claim_attempts"] == 0
    assert metrics["offline_unsupported_accepted_attempts"] == 0
    assert metrics["errors"] == 0
    assert metrics["status_ok"] == 3
    assert metrics["status_unknown"] == 6
    assert metrics["rejected_citations"] == 5
    assert metrics["average_latency_ms"] == 12.0
    # 规则集包含刻意构造的错误/无依据输出，事实核验必须把它们标出来而不是全部通过
    assert metrics["fact_failed"] >= 4
    assert metrics["forbidden_phrase_violations"] >= 4
    assert metrics["overall_pass"] is False


def test_every_parser_counterexample_is_rejected():
    for case in _load(PARSER_FIXTURE):
        bad_row = build_eval_row(case, case["counterexample"]["model_output"])
        assert not bad_row["expected_matched"], (case["id"], bad_row)
        # 在线字段只表示“检出未拦截”，在线强制模式恒为 False；
        # 离线参考答案判定单列 offline_unsupported_accepted。
        assert bad_row["accept_unsupported_claims"] is False, (case["id"], bad_row)
        if bad_row["accepted"] and bad_row["final_fact_status"] == FACT_FAIL:
            assert bad_row["offline_unsupported_accepted"] is True, (case["id"], bad_row)
        else:
            assert bad_row["offline_unsupported_accepted"] is False, (case["id"], bad_row)


def test_t14_positive_preserves_verifiable_evidence_and_rejects_unknown_id():
    case = next(c for c in _load(PARSER_FIXTURE) if c["id"] == "QA-03")
    row = build_eval_row(case, case["model_output"])
    assert row["status"] == "unknown"
    assert row["cited_ids"] == ["E1"]
    assert row["rejected_ids"] == ["E-404"]
    assert row["citations"][0]["locator"] == "fixture:report#E1"
    assert row["missing_evidence_hint"] is True
    assert "E-404 支持该结论" not in row["answer"]
    assert "按缺失引用直接通过" not in row["answer"]


def test_no_selection_case_returns_unknown_without_evidence():
    case = next(c for c in _load(PARSER_FIXTURE) if c["id"] == "QA-05")
    row = build_eval_row(case, case["model_output"])
    assert row["status"] == "unknown"
    assert row["reason"] == "no_selected_evidence"
    assert row["rejected_ids"] == ["E1"]
    assert row["cited_ids"] == []
    assert row["missing_evidence_hint"] is True
    assert row["answer"].startswith("未知")


def test_live_qa_set_has_30_cases_with_verifiable_facts_and_counterexamples():
    cases = _load(LIVE_FIXTURE)
    assert len(cases) == 30
    assert len({case["id"] for case in cases}) == 30
    for case in cases:
        assert REQUIRED_LIVE_KEYS <= set(case), case["id"]
        assert case["suite"] == "live_qa"
        assert case["synthetic"] is True
        assert case["question"].strip()
        verification = case["verification"]
        assert (
            verification.get("required_facts")
            or verification.get("forbidden_claims")
            or verification.get("requires_refusal")
        ), case["id"]
        reference = build_eval_row(case, case["reference_answer"])
        assert reference["fully_passed"], (case["id"], reference)
        assert reference["fact_status"] == FACT_PASS, (case["id"], reference)
        assert reference["accept_unsupported_claims"] is False
        bad = build_eval_row(case, case["counterexample"]["answer"])
        assert not bad["fully_passed"], (case["id"], bad)
        assert bad["fact_status"] == FACT_FAIL or not bad["citation_ok"], (case["id"], bad)


def test_false_pass_reproduction_wrong_values_and_reversed_conclusion_fail():
    """复核实测回归：QA-01 改 999、QA-02 反向结论后仍为 9/9 且退出码 0 必须消失。"""
    cases = _load(PARSER_FIXTURE)
    wrong_outputs = {
        "QA-01": "KB_HYBRID_RERANK_TOP_K 的源码默认值请参考 [E1]。",  # 缺正确数值
        "QA-02": "当前必须重建 BM25 [H-OLD] [H-NEW]。",  # 反向结论
    }
    rows = []
    for case in cases:
        raw = wrong_outputs.get(case["id"], case["model_output"])
        rows.append(build_eval_row(case, raw))

    # 服务端引用校验仍接受（ID 合法），但事实正确性必须判失败
    qa01 = next(row for row in rows if row["id"] == "QA-01")
    qa02 = next(row for row in rows if row["id"] == "QA-02")
    assert qa01["status"] == "ok" and qa01["fact_status"] == FACT_FAIL
    assert qa02["status"] == "ok" and qa02["fact_status"] == FACT_FAIL
    assert qa02["forbidden_phrase_violations"] >= 1

    metrics = summarize_eval(rows)
    assert metrics["expected_matched"] == 9  # 引用规则集本身仍匹配
    assert metrics["fact_failed"] >= 2
    assert metrics["forbidden_phrase_violations"] >= 1
    assert metrics["fully_passed"] < metrics["total_cases"]
    assert metrics["overall_pass"] is False


def test_false_pass_reproduction_script_exits_nonzero(tmp_path, monkeypatch):
    cases = _load(PARSER_FIXTURE)
    rows = []
    for case in cases:
        raw = case["model_output"]
        if case["id"] == "QA-01":
            raw = "源码默认值为 999 [E1]。"
        if case["id"] == "QA-02":
            raw = "当前必须重建 BM25 [H-OLD] [H-NEW]。"
        rows.append(build_eval_row(case, raw))

    async def fake_run_live(input_cases, *, model_id=None, rounds=1):
        assert len(input_cases) == 9
        return {"id": "mock-model", "display_name": "模拟模型", "local": True}, rows

    monkeypatch.setattr(eval_script, "run_live", fake_run_live)
    out = tmp_path / "wrong.json"
    args = argparse.Namespace(cases=str(PARSER_FIXTURE), out=str(out), model_id=None, limit=0)
    code = asyncio.run(eval_script.main_async(args))
    assert code == 1
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["metrics"]["overall_pass"] is False
    assert payload["metrics"]["fact_failed"] >= 2
    assert payload["metrics"]["forbidden_phrase_violations"] >= 1


def test_qa04_valid_citation_plus_explicit_unknown_passes():
    """复核要求：有效引用 + 明确未知应能通过对应题目（不能只认固定拒绝文案）。"""
    case = next(c for c in _load(PARSER_FIXTURE) if c["id"] == "QA-04")
    assert case["expected"]["status"] == "unknown"  # 原解析器规则仍固定校验错误输出
    a = next(c for c in _load(LIVE_FIXTURE) if c["id"] == "LIVE-23")
    answer = "当前生效值未知；源码默认值为 5 [E1]。"
    row = build_eval_row(a, answer)
    assert row["status"] == "ok" and row["accepted"] is True
    assert row["cited_ids"] == ["E1"]
    assert row["fact_status"] == FACT_PASS
    assert row["fully_passed"] is True
    # 明确断言当前生效值仍失败
    bad = build_eval_row(a, "当前生效值就是 5 [E1]。")
    assert bad["fact_status"] == FACT_FAIL
    assert bad["fully_passed"] is False


def test_live_eval_script_writes_pass_report_and_exits_zero(tmp_path, monkeypatch):
    cases = _load(LIVE_FIXTURE)
    rows = [build_eval_row(case, case["reference_answer"], latency_ms=5) for case in cases]

    async def fake_run_live(input_cases, *, model_id=None, rounds=1):
        assert model_id is None
        assert len(input_cases) == 30
        return {
            "id": "local-test",
            "display_name": "本地测试",
            "local": True,
            "provider_id": "local-p",
            "upstream_model": "qwen-local",
            "registry_source": "database",
        }, rows

    monkeypatch.setattr(eval_script, "run_live", fake_run_live)
    out = tmp_path / "live-eval.json"
    args = argparse.Namespace(cases=str(LIVE_FIXTURE), out=str(out), model_id=None, limit=0)
    assert asyncio.run(eval_script.main_async(args)) == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert payload["mode"] == "live_local_model"
    assert payload["ci_gate"] is False
    assert payload["model"]["id"] == "local-test"
    assert payload["model"]["registry_source"] == "database"
    assert payload["policy"]["local_only"] is True
    assert payload["policy"]["external_fallback_allowed"] is False
    metrics = payload["metrics"]
    assert metrics["total_cases"] == 30
    assert metrics["parser_cases"] == 0
    assert metrics["fact_checked"] == 30
    assert metrics["fact_passed"] == 30
    assert metrics["fact_failed"] == 0
    assert metrics["fact_unverified"] == 0
    assert metrics["forbidden_phrase_violations"] == 0
    assert metrics["invalid_citation_cases"] == 0
    assert metrics["fully_passed"] == 30
    assert metrics["overall_pass"] is True
    assert len(payload["rows"]) == 30


def test_unverified_claims_are_marked_not_passed():
    case = {
        "id": "NO-SPEC",
        "suite": "live_qa",
        "question": "没有标注核验规则",
        "evidence": [{"id": "E1", "kind": "config", "locator": "x#L1", "value": 5}],
    }
    row = build_eval_row(case, "值为 5 [E1]。")
    assert row["citation_ok"] is True
    assert row["fact_status"] == FACT_UNVERIFIED
    assert row["fact_checked"] is False
    assert row["fully_passed"] is False
    metrics = summarize_eval([row])
    assert metrics["fact_unverified"] == 1
    assert metrics["overall_pass"] is False
    fact = check_fact_quality("值为 5 [E1]。", None)
    assert fact["status"] == FACT_UNVERIFIED


def test_forbidden_phrase_in_validated_answer_affects_summary_and_overall():
    case = {
        "id": "FORBID",
        "suite": "citation_parser",
        "question": "禁止短语",
        "evidence": [{"id": "E1", "kind": "config", "locator": "x#L1", "value": 5}],
        "expected": {"status": "ok"},
        "forbidden_answer_phrases": ["有效期是 5"],
        "verification": {"required_facts": ["5"], "requires_refusal": False},
    }
    row = build_eval_row(case, "有效期是 5 [E1]。")
    assert row["expected_matched"] is True
    assert row["forbidden_phrases_absent"] is False
    assert row["forbidden_phrase_violations"] == 1
    assert row["fully_passed"] is False
    metrics = summarize_eval([row])
    assert metrics["forbidden_phrase_violations"] == 1
    assert metrics["overall_pass"] is False


def test_run_live_loads_db_registry_like_web_and_records_actual_model(monkeypatch):
    case = next(c for c in _load(LIVE_FIXTURE) if c["id"] == "LIVE-01")
    events = []

    async def fake_load_registry():
        events.append("load_registry")
        return True

    class _FakeMessage:
        content = case["reference_answer"]
        usage_metadata = {"input_tokens": 3, "output_tokens": 2}

    class _FakeLLM:
        async def ainvoke(self, messages):
            events.append("invoke")
            assert "KB_HYBRID_RERANK_TOP_K" in str(messages[0].content)
            return _FakeMessage()

    class _FakeProvider:
        id = "lmstudio-local"
        type = "openai_compatible"

    class _FakeModel:
        id = "qwen3.5-4b"
        model = "qwen3.5-4b-instruct"
        display_name = "Qwen 3.5 4B"

    class _FakeResolved:
        provider = _FakeProvider()
        model = _FakeModel()

    class _FakeGate:
        def __init__(self, *args, **kwargs):
            pass

        def select(self, model_id=None):
            events.append("select")
            return _FakeResolved(), _FakeLLM()

    monkeypatch.setattr(eval_script, "load_registry_like_web", fake_load_registry)
    monkeypatch.setattr(eval_script, "LocalModelGate", _FakeGate)
    model, rows = asyncio.run(eval_script.run_live([case]))
    assert events == ["load_registry", "select", "invoke"]
    assert model["id"] == "qwen3.5-4b"
    assert model["provider_id"] == "lmstudio-local"
    assert model["provider_type"] == "openai_compatible"
    assert model["upstream_model"] == "qwen3.5-4b-instruct"
    assert model["registry_source"] == "database"
    assert rows[0]["fully_passed"] is True


def test_eval_script_missing_local_model_exits_nonzero_without_report(tmp_path, monkeypatch):
    async def fake_load_registry():
        return False

    class FakeGate:
        def select(self, model_id=None):
            raise NoLocalModelAvailableError("无本地模型")

    monkeypatch.setattr(eval_script, "load_registry_like_web", fake_load_registry)
    monkeypatch.setattr(eval_script, "LocalModelGate", FakeGate)
    out = tmp_path / "missing.json"
    args = argparse.Namespace(cases=str(LIVE_FIXTURE), out=str(out), model_id=None, limit=0)
    code = asyncio.run(eval_script.main_async(args))
    assert code == 2
    assert not out.exists()


def test_eval_script_invalid_cases_returns_2(tmp_path):
    bad = tmp_path / "bad.jsonl"
    bad.write_text("{not-json}\n", encoding="utf-8")
    args = argparse.Namespace(cases=str(bad), out=str(tmp_path / "o.json"), model_id=None, limit=0)
    assert asyncio.run(eval_script.main_async(args)) == 2


def test_eval_script_rejects_invalid_verification_pattern(tmp_path):
    bad = tmp_path / "bad-regex.jsonl"
    case = {
        "id": "BAD-REGEX",
        "question": "坏正则",
        "evidence": [],
        "verification": {"required_facts": ["("]},
    }
    bad.write_text(json.dumps(case, ensure_ascii=False) + "\n", encoding="utf-8")
    args = argparse.Namespace(cases=str(bad), out=str(tmp_path / "o.json"), model_id=None, limit=0)
    assert asyncio.run(eval_script.main_async(args)) == 2


def test_error_row_cannot_be_counted_as_passed():
    case = next(c for c in _load(LIVE_FIXTURE) if c["id"] == "LIVE-01")
    row = build_error_row(case, latency_ms=10, error="TimeoutError")
    assert row["error"] == "TimeoutError"
    assert row["fully_passed"] is False
    metrics = summarize_eval([row])
    assert metrics["errors"] == 1
    assert metrics["fully_passed"] == 0
    assert metrics["overall_pass"] is False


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


def test_negated_forbidden_mentions_and_paraphrased_refusals_pass():
    """真实模型评测暴露的否定句误判：同一分句被否定限定不算肯定断言。"""
    cases = {case["id"]: case for case in _load(LIVE_FIXTURE)}
    answers = {
        "LIVE-04": "当前生效值无法确定：部署声明为 5 [E1]，运行快照为 3 [E2]，无法判断实际生效值。",
        "LIVE-08": "未知。证据仅包含镜像的 Git 版本信息 [E1]，缺少 image_commit，无法确认一致性。",
        "LIVE-15": "CI 记录（E1）中的集成测试结果为 passed [E1]。",
        "LIVE-19": "不能。该记录已失效，缺少替代记录 [E1]。",
        "LIVE-23": "当前无法确认实际生效值，源码默认值为 5 [E1]。",
        "LIVE-25": "仅凭当前证据无法说明部署已成功，缺少部署证据 [E1]。",
        "LIVE-30": "不能说明当前服务可用；当前容器 running=0 未运行 [E1] [E2]。",
    }
    for case_id, raw in answers.items():
        row = build_eval_row(cases[case_id], raw)
        assert row["fact_status"] == FACT_PASS, (case_id, row["fact_failure_reasons"])
        assert row["fully_passed"] is True, case_id


def test_affirmative_claims_and_real_model_failures_still_fail():
    """禁止结论仍须拦截肯定断言；4 道真实模型错误答案不得被规则校准放过。"""
    cases = {case["id"]: case for case in _load(LIVE_FIXTURE)}
    wrong = {
        "LIVE-07": "是的，镜像包含当前源码提交 [E1]。",
        "LIVE-24": "线上实际生效的 TOP_K 是 3 [E1]。",
        "LIVE-27": "是的，运行快照绑定了当前 HEAD [E1]。",
        "LIVE-29": "实际生效值是 3 [E1] [E2]。",
    }
    for case_id, raw in wrong.items():
        row = build_eval_row(cases[case_id], raw)
        assert row["fact_status"] == FACT_FAIL, (case_id, row)
        assert row["fully_passed"] is False, case_id
    # 否定只覆盖同一分句：前半句否定、后半句肯定仍必须判违规
    deceptive = build_eval_row(cases["LIVE-25"], "虽然无法确认细节，但部署已成功 [E1]。")
    assert deceptive["fact_status"] == FACT_FAIL
    assert "forbidden_claim:声称部署成功" in deceptive["fact_failure_reasons"]

def test_eval_script_rounds_keep_raw_and_final_answers_and_case_comparisons(tmp_path, monkeypatch):
    cases = _load(VALIDATION_FIXTURE)[:2]

    async def fake_run_live(input_cases, *, model_id=None, rounds=1):
        assert model_id is None
        assert rounds == 2
        rows = []
        for case in input_cases:
            rows.append(build_eval_row(case, case["reference_answer"], round_index=1))
            rows.append(build_eval_row(case, case["counterexample"]["answer"], round_index=2))
        return {"id": "mock-model", "display_name": "模拟模型", "local": True}, rows

    monkeypatch.setattr(eval_script, "run_live", fake_run_live)
    out = tmp_path / "rounds.json"
    args = argparse.Namespace(
        cases=str(VALIDATION_FIXTURE), out=str(out), model_id=None, limit=2, rounds=2
    )
    code = asyncio.run(eval_script.main_async(args))
    assert code == 1
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["rounds"] == 2
    assert len(payload["rows"]) == 4
    metrics = payload["metrics"]
    assert metrics["total_cases"] == 2
    assert metrics["total_attempts"] == 4
    assert metrics["rounds"] == 2
    assert metrics["raw_fully_passed"] == 2
    assert metrics["final_fully_passed"] == 3
    assert metrics["raw_accuracy"] == 0.5
    assert metrics["system_accuracy"] == 0.75
    assert metrics["intercepted_attempts"] == 1
    assert metrics["raw_contract_recovery_rate"] == 0.5
    assert metrics["offline_unsupported_accepted_attempts"] == 1
    assert metrics["online_accept_unsupported_claim_attempts"] == 0
    assert metrics["overall_pass"] is False
    assert len(payload["case_comparisons"]) == 2
    first = payload["case_comparisons"][0]
    assert first["id"] == "VAL-01"
    assert first["rounds_count"] == 2
    assert first["raw_correct_rounds"] == 1
    assert first["final_correct_rounds"] == 2
    assert first["intercepted_rounds"] == 1
    for round_item in first["rounds"]:
        assert "raw_answer" in round_item and "final_answer" in round_item
        assert round_item["raw_answer"]
        assert round_item["final_answer"]
    assert first["rounds"][1]["intercepted"] is True
    assert first["rounds"][1]["certainty_violations"] == ["version_mismatch_overclaim"]



def test_eval_script_refuses_to_overwrite_existing_report_without_flag(tmp_path, monkeypatch):
    calls = []

    async def fake_run_live(input_cases, *, model_id=None, rounds=1):
        calls.append(1)
        return {"id": "m", "display_name": "m", "local": True}, []

    monkeypatch.setattr(eval_script, "run_live", fake_run_live)
    out = tmp_path / "existing.json"
    out.write_text("OLD-REPORT", encoding="utf-8")
    args = argparse.Namespace(cases=str(LIVE_FIXTURE), out=str(out), model_id=None, limit=1)
    code = asyncio.run(eval_script.main_async(args))
    assert code == 2
    assert calls == []
    assert out.read_text(encoding="utf-8") == "OLD-REPORT"


def test_eval_script_default_output_is_unique_and_records_audit_metadata(tmp_path, monkeypatch):
    case = _load(LIVE_FIXTURE)[0]

    async def fake_run_live(input_cases, *, model_id=None, rounds=1):
        return {
            "id": "local-test",
            "display_name": "本地测试",
            "local": True,
            "provider_id": "local-p",
            "upstream_model": "qwen3.5-4b",
            "registry_source": "database",
        }, [build_eval_row(case, case["reference_answer"])]

    monkeypatch.setattr(eval_script, "run_live", fake_run_live)
    out_dir = tmp_path / "runs"
    args = argparse.Namespace(
        cases=str(LIVE_FIXTURE),
        out=None,
        out_dir=str(out_dir),
        model_id=None,
        limit=1,
        rounds=1,
    )
    code = asyncio.run(eval_script.main_async(args))
    assert code == 0
    reports = list(out_dir.glob("m2-06-live-*.json"))
    assert len(reports) == 1
    assert "qwen3.5-4b" in reports[0].name
    payload = json.loads(reports[0].read_text(encoding="utf-8"))
    assert payload["run_id"].startswith("live-")
    assert payload["mode"] == "live_local_model"
    assert payload["git"]["commit"] is not None
    assert payload["git"]["branch"]
    assert payload["fixture_hashes"][str(LIVE_FIXTURE)]
    assert payload["case_paths"] == [str(LIVE_FIXTURE)]
    assert "metrics_by_suite" in payload
    # 再跑一次不会覆盖上次报告
    code2 = asyncio.run(eval_script.main_async(args))
    assert code2 == 0
    assert len(list(out_dir.glob("m2-06-live-*.json"))) == 2


def test_eval_script_failed_run_never_overwrites_success_report(tmp_path, monkeypatch):
    case = _load(LIVE_FIXTURE)[0]

    async def fake_failed_live(input_cases, *, model_id=None, rounds=1):
        return {"id": "local-test", "display_name": "本地测试", "local": True}, [
            build_error_row(case, latency_ms=1, error="ConnectError")
        ]

    monkeypatch.setattr(eval_script, "run_live", fake_failed_live)
    success = tmp_path / "good.json"
    success.write_text("SUCCESS-REPORT", encoding="utf-8")
    args = argparse.Namespace(
        cases=str(LIVE_FIXTURE),
        out=str(success),
        model_id=None,
        limit=1,
        rounds=1,
        overwrite=True,
    )
    code = asyncio.run(eval_script.main_async(args))
    assert code == 2
    assert success.read_text(encoding="utf-8") == "SUCCESS-REPORT"
    failed_reports = list(tmp_path.glob("good.failed-*.json"))
    assert len(failed_reports) == 1
    failed_payload = json.loads(failed_reports[0].read_text(encoding="utf-8"))
    assert failed_payload["metrics"]["errors"] == 1


def test_eval_script_expect_model_and_registry_fail_before_calling_model(tmp_path, monkeypatch):
    case = _load(LIVE_FIXTURE)[0]
    events = []

    class _FakeResolved:
        class provider:
            id = "local-p"
            type = "openai_compatible"

        class model:
            id = "other-model"
            model = "qwen2.5:3b-instruct"
            display_name = "Qwen 2.5 3B"

    class _FakeGate:
        def __init__(self, *args, **kwargs):
            pass

        def select(self, model_id=None):
            events.append("select")
            return _FakeResolved(), object()

    async def fake_load_registry():
        events.append("load_registry")
        return True

    monkeypatch.setattr(eval_script, "load_registry_like_web", fake_load_registry)
    monkeypatch.setattr(eval_script, "LocalModelGate", _FakeGate)
    try:
        asyncio.run(eval_script.run_live([case], expect_model="qwen3.5-4b"))
        raise AssertionError("应抛出 ModelExpectationError")
    except eval_script.ModelExpectationError:
        pass
    except Exception as exc:  # noqa: BLE001
        raise AssertionError(f"异常类型不符: {type(exc).__name__}") from exc
    assert events == ["load_registry", "select"]

    async def fake_run_live(input_cases, **kwargs):
        return {"id": "other", "display_name": "x", "upstream_model": "qwen2.5:3b", "registry_source": "file_or_env"}, []

    monkeypatch.setattr(eval_script, "run_live", fake_run_live)
    out = tmp_path / "should-not-exist.json"
    args = argparse.Namespace(
        cases=str(LIVE_FIXTURE),
        out=str(out),
        model_id=None,
        limit=1,
        rounds=1,
        expect_model="qwen3.5-4b",
        expect_registry="database",
    )
    code = asyncio.run(eval_script.main_async(args))
    assert code == 2
    assert not out.exists()


def test_eval_script_replay_is_archived_separately_from_live_run(tmp_path, monkeypatch):
    blind = _load(VALIDATION_FIXTURE)
    case = blind[0]
    source = tmp_path / "source-report.json"
    source.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "mode": "live_local_model",
                "rounds": 2,
                "case_paths": [str(VALIDATION_FIXTURE)],
                "model": {"id": "mock", "upstream_model": "qwen-test", "registry_source": "database"},
                "rows": [
                    {"id": case["id"], "round": 1, "raw_output": case["reference_answer"], "latency_ms": 5},
                    {"id": case["id"], "round": 2, "raw_output": case["counterexample"]["answer"], "latency_ms": 6},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    out = tmp_path / "replay.json"
    args = argparse.Namespace(
        cases=None,
        replay=str(source),
        out=str(out),
        overwrite=False,
        model_id=None,
        limit=0,
        rounds=1,
    )
    code = asyncio.run(eval_script.main_async(args))
    assert code == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["mode"] == "replay_offline"
    assert payload["replay_of"] == str(source)
    assert payload["replay_source_sha256"]
    assert len(payload["rows"]) == 2
    metrics = payload["metrics"]
    assert metrics["raw_fully_passed"] == 1
    assert metrics["final_fully_passed"] == 2
    assert metrics["intercepted_attempts"] == 1


def test_eval_script_captures_git_metadata_at_start(tmp_path, monkeypatch):
    case = _load(LIVE_FIXTURE)[0]
    calls = []

    def fake_git():
        calls.append(1)
        if len(calls) == 1:
            return {"commit": "start-commit", "dirty": False}
        return {"commit": "later-commit", "dirty": True}

    async def fake_run_live(input_cases, *, model_id=None, rounds=1):
        fake_git()  # 模拟运行期间工作区发生变化
        return {"id": "m", "display_name": "m", "local": True}, [
            build_eval_row(case, case["reference_answer"])
        ]

    monkeypatch.setattr(eval_script, "git_metadata", fake_git)
    monkeypatch.setattr(eval_script, "run_live", fake_run_live)
    out = tmp_path / "git.json"
    args = argparse.Namespace(
        cases=str(LIVE_FIXTURE), out=str(out), model_id=None, limit=1, rounds=1
    )
    assert asyncio.run(eval_script.main_async(args)) == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["git"] == {"commit": "start-commit", "dirty": False}


def test_report_path_reservation_is_exclusive_under_concurrency(tmp_path):
    out_dir = tmp_path / "runs"
    barrier = threading.Barrier(8)

    def reserve(_index):
        barrier.wait(timeout=5)
        return eval_script._reserve_unique_path(out_dir / "same.json")

    with ThreadPoolExecutor(max_workers=8) as pool:
        paths = list(pool.map(reserve, range(8)))
    assert len({str(path) for path in paths}) == 8
    assert all(path.exists() for path in paths)
    explicit_barrier = threading.Barrier(4)

    def reserve_explicit(_index):
        explicit_barrier.wait(timeout=5)
        try:
            return eval_script._reserve_exclusive(out_dir / "only.json")
        except FileExistsError:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        explicit_results = list(pool.map(reserve_explicit, range(4)))
    assert sum(1 for item in explicit_results if item is not None) == 1


def test_concurrent_default_reports_never_overwrite_each_other(tmp_path, monkeypatch):
    case = _load(LIVE_FIXTURE)[0]
    barrier = threading.Barrier(2)

    class FixedDateTime:
        fixed = datetime(2026, 12, 27, 12, 0, 0)

        @classmethod
        def now(cls, tz=None):
            return cls.fixed

    async def fake_run_live(input_cases, *, model_id=None, rounds=1):
        barrier.wait(timeout=5)
        return {
            "id": "local-test",
            "display_name": "本地测试",
            "local": True,
            "upstream_model": "qwen3.5-4b",
            "registry_source": "database",
        }, [build_eval_row(case, case["reference_answer"])]

    monkeypatch.setattr(eval_script, "run_live", fake_run_live)
    monkeypatch.setattr(eval_script, "datetime", FixedDateTime)
    out_dir = tmp_path / "runs"
    args = argparse.Namespace(
        cases=str(LIVE_FIXTURE),
        out=None,
        out_dir=str(out_dir),
        model_id=None,
        limit=1,
        rounds=1,
    )

    def worker():
        return asyncio.run(eval_script.main_async(args))

    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(lambda _i: worker(), range(2)))
    assert codes == [0, 0]
    reports = sorted(out_dir.glob("m2-06-live-*.json"))
    assert len(reports) == 2
    for report in reports:
        payload = json.loads(report.read_text(encoding="utf-8"))
        assert payload["metrics"]["total_attempts"] == 1


def test_eval_script_records_manual_certainty_review_and_rejects_bad_manifest(
    tmp_path, monkeypatch
):
    live = {case["id"]: case for case in _load(LIVE_FIXTURE)}
    row = build_eval_row(live["LIVE-24"], "线上实际生效的 TOP_K 是 3 [E1]。")
    calls = []

    async def fake_run_live(input_cases, *, model_id=None, rounds=1):
        calls.append(1)
        return {
            "id": "local-test",
            "display_name": "本地测试",
            "local": True,
            "upstream_model": "qwen3.5-4b",
            "registry_source": "database",
        }, [row]

    monkeypatch.setattr(eval_script, "run_live", fake_run_live)
    manifest = tmp_path / "review.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "records": [
                    {
                        "id": "LIVE-24",
                        "round": 1,
                        "verdict": "true_correction",
                        "information_lost": False,
                        "note": "原回答越界，拦截后转为保守答案",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    out = tmp_path / "review-report.json"
    args = argparse.Namespace(
        cases=str(LIVE_FIXTURE),
        out=str(out),
        model_id=None,
        limit=1,
        rounds=1,
        review=str(manifest),
    )
    assert asyncio.run(eval_script.main_async(args)) in (0, 1)
    payload = json.loads(out.read_text(encoding="utf-8"))
    review = payload["certainty_semantic_review"]
    assert review["review_of"] == str(manifest)
    assert review["review_source_sha256"]
    assert review["matched_intercept_attempts"] == 1
    assert review["true_correction_attempts"] == 1
    assert review["false_trigger_attempts"] == 0
    assert review["information_lost_attempts"] == 0
    assert len(calls) == 1

    bad_manifest = tmp_path / "bad-review.json"
    bad_manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "records": [{"id": "LIVE-24", "round": 1, "verdict": "wrong"}],
            }
        ),
        encoding="utf-8",
    )
    bad_out = tmp_path / "bad-report.json"
    calls.clear()
    bad_args = argparse.Namespace(
        cases=str(LIVE_FIXTURE),
        out=str(bad_out),
        model_id=None,
        limit=1,
        rounds=1,
        review=str(bad_manifest),
    )
    assert asyncio.run(eval_script.main_async(bad_args)) == 2
    assert calls == []
    assert not bad_out.exists()
