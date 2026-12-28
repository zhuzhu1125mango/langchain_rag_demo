"""M3-04b → VIS-7C 对照报告适配器测试（使用脱敏合成夹具，不依赖本地实验文件）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from convert_m3_04b_to_comparison import (  # noqa: E402
    ConversionError,
    build_comparison_report,
    validate_comparison_report,
)

QUESTIONS = [
    {"id": "Q1", "question": "问题一？", "target_fact": "事实一", "target_phrase": "目标短语一"},
    {"id": "Q2", "question": "问题二？", "target_fact": "事实二", "target_phrase": "目标短语二"},
]
BASE_CONFIG = {
    "TOP_K": 3,
    "KB_RERANK_ENABLED": False,
    "KB_HYBRID_RERANK_TOP_K": 3,
    "KB_RRF_K": 60,
    "KB_MULTI_QUERY_ENABLED": False,
    "KB_SECTION_EXPAND_ENABLED": False,
    "KB_NEIGHBOR_EXPAND_ENABLED": False,
}


def _raw(arm: int, topk: int) -> dict:
    return {
        "schema": "m3-04b-raw-evidence-v2",
        "arm_top_k": arm,
        "collector_version": "m3-04b-collector-v2",
        "started_at": "2026-12-28T00:00:00+00:00",
        "environment": {
            "doc_id": "doc-1",
            "document_version": 1,
            "snapshot_sha256": "a" * 64,
            "chunk_count": 3,
            "model": "model-x",
            "embedding_model": "embed-x",
            "embedding_dimension": 8,
            "model_registry_sha256": "b" * 64,
            "kb_id": "kb-1",
            "controlled_variables": {"TOP_K": str(topk)},
        },
        "questions_spec": QUESTIONS,
    }


def _trace(trace_id: str, topk: int, latency: int, chunk: int, phrase: str) -> dict:
    cfg = dict(BASE_CONFIG, TOP_K=topk)
    return {
        "id": trace_id,
        "total_latency_ms": latency,
        "final_answer": f"答案 [{1}]",
        "kb_results": [{"metadata": {"document_id": "doc-1", "chunk_index": chunk}, "page_content": f"{phrase} 正文"}],
        "retrieval_evidence": {
            "config": cfg,
            "retrievals": [{"retrieval_id": "r1", "path": "pipeline_kb", "status": "done"}],
            "context": {"candidate_keys": [f"doc-1#{chunk}"]},
            "stages": [
                {"name": "fusion", "detail": {"selection": "rrf_top_k", "rrf_top_k": topk}, "candidates": []},
                {"name": "rerank", "status": "skipped", "reason": "rerank_disabled", "detail": {"branch": "rrf_no_rerank"}},
            ],
        },
    }


def _fixture():
    rows = []
    traces = {}
    labels = {("Q1", "r1"): {"b": "correct", "v": "correct"}, ("Q2", "r1"): {"b": "incorrect", "v": "correct"}}
    for arm, topk, prefix, latency_base in ((3, 3, "arm3", 100), (6, 6, "arm6", 150)):
        for qi, q in enumerate(QUESTIONS):
            key = (q["id"], "r1")
            lab = labels[key]["b" if arm == 3 else "v"]
            tid = f"{prefix}-{q['id']}-r1"
            latency = latency_base + qi * 10
            chunk = 1 + qi
            traces[tid] = _trace(tid, topk, latency, chunk, q["target_phrase"])
            rows.append(
                {
                    "arm_top_k": arm,
                    "question_id": q["id"],
                    "round": 1,
                    "trace_id": tid,
                    "status": "completed",
                    "total_latency_ms": latency,
                    "strict_eval": {"label": lab, "flags": [] if lab == "correct" else ["flag-x"], "rationale": "r"},
                    "target": {"matches": [chunk], "chunk_index": chunk, "in_top_k": True, "in_context": True, "rank_in_fusion": 1},
                    "citations": {"target_phrase_supported": lab == "correct"},
                }
            )
    corrected = {
        "schema": "m3-04b-corrected-report-v2",
        "inputs": {
            "raw_files": [
                {"arm_top_k": 3, "file_name": "base.json", "sha256": "c" * 64},
                {"arm_top_k": 6, "file_name": "var.json", "sha256": "d" * 64},
            ]
        },
        "summary": {"per_arm": {"3": {"mean_latency_ms": 105.0}, "6": {"mean_latency_ms": 155.0}}},
        "rows": rows,
    }
    return corrected, _raw(3, 3), _raw(6, 6), traces


def test_adapter_builds_single_variable_real_report_with_consistent_denominators_and_timing():
    corrected, base_raw, var_raw, traces = _fixture()
    report = build_comparison_report(corrected, base_raw, var_raw, traces, raw_hashes={"3": "1" * 64, "6": "2" * 64}, corrected_hash="3" * 64)
    assert report["schema_version"] == 1
    assert report["source_kind"] == "real"
    assert report["questions"] == ["Q1", "Q2"] and report["rounds"] == 1
    assert len(report["results"]) == 2
    assert report["results"][0]["baseline"] == "hit" and report["results"][0]["variant"] == "hit"
    assert report["results"][1]["baseline"] == "miss" and report["results"][1]["variant"] == "hit"
    base_sw = report["baseline"]["effective_switches"]
    var_sw = report["variant"]["effective_switches"]
    assert base_sw["top_k"] == 3 and var_sw["top_k"] == 6
    assert [k for k in base_sw if base_sw[k] != var_sw.get(k)] == ["top_k"]
    assert report["denominators"] == {"baseline": {"answered": 2, "total": 2}, "variant": {"answered": 2, "total": 2}}
    assert report["timings"]["3"]["calls"] == 2 and report["timings"]["3"]["mean_latency_ms"] == 105.0
    assert report["timings"]["6"]["calls"] == 2 and report["timings"]["6"]["mean_latency_ms"] == 155.0
    assert report["fixed"]["model"] == "model-x"
    assert report["fixed"]["embedding_model"] == "embed-x"
    assert report["fixed"]["index"]["id"] == "doc-1"
    assert report["baseline"]["actual_fixed_evidence"] == report["variant"]["actual_fixed_evidence"]
    assert report["conversion_metadata"]["input_hashes"]["corrected_report"] == "3" * 64
    assert report["source_reports"]["baseline"]["sha256"] == "1" * 64
    assert not report["config_conflicts"] and not report["attribution_conflicts"] and not report["round_conflicts"]
    summary = validate_comparison_report(report, corrected)
    assert summary["trials_per_arm"] == {"3": 2, "6": 2}
    assert summary["outcomes"] == {"baseline_hits": 1, "variant_hits": 2, "baseline_misses": 1, "variant_misses": 0}
    # 固定证据三要素可被对照契约识别为 verified
    assert report["fixed"]["dataset"]["version"]
    assert report["baseline"]["fixed_verification"]["status"] == "verified"


def test_missing_config_and_path_anomalies_are_unknown_conflicts_not_filled():
    corrected, base_raw, var_raw, traces = _fixture()
    # 臂内缺失一个配置项 + 一条 trace 走重排失败回退路径
    del traces["arm3-Q1-r1"]["retrieval_evidence"]["config"]["KB_RRF_K"]
    traces["arm6-Q2-r1"]["retrieval_evidence"]["stages"][1] = {
        "name": "rerank",
        "status": "failed",
        "reason": "rerank_fallback",
        "detail": {"branch": "rrf_fallback"},
    }
    report = build_comparison_report(corrected, base_raw, var_raw, traces)
    assert any("kb_rrf_k" in c for c in report["config_conflicts"])
    assert "kb_rrf_k" not in report["baseline"]["effective_switches"]
    assert any("arm=6 Q2 r1" in c for c in report["attribution_conflicts"])
    # 禁止为通过归因手填：结果仍生成但冲突明确，严格核验应拒绝
    with pytest.raises(ConversionError):
        validate_comparison_report(report, corrected)
    # 缺失文件/重复轮次等硬不一致直接拒绝
    bad = dict(corrected)
    bad["rows"] = corrected["rows"][:-1]
    with pytest.raises(ConversionError):
        build_comparison_report(bad, base_raw, var_raw, traces)
    with pytest.raises(ConversionError):
        build_comparison_report({"schema": "other"}, base_raw, var_raw, traces)


def test_missing_strict_label_marks_result_unknown_and_conflict():
    corrected, base_raw, var_raw, traces = _fixture()
    for r in corrected["rows"]:
        if r["arm_top_k"] == 3 and r["question_id"] == "Q1":
            r["strict_eval"] = {"label": None, "flags": ["missing_manual_review"]}
    report = build_comparison_report(corrected, base_raw, var_raw, traces)
    row = next(r for r in report["results"] if r["question_id"] == "Q1")
    assert row["baseline"] == "" and row["baseline_status"] == "incomparable"
    assert report["denominators"]["baseline"]["answered"] == 1
    assert any("缺少人工严格复核" in c for c in report["attribution_conflicts"])
