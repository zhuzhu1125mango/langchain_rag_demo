"""A1 对照报告适配器严格绑定测试 + m3_04b_scoring 切片正文/版本歧义测试（脱敏合成夹具）。"""

from __future__ import annotations

import copy
import hashlib
import json
import statistics
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from convert_m3_04b_to_comparison import (  # noqa: E402
    ConversionError,
    build_comparison_report,
    main as adapter_main,
    validate_comparison_report,
)
from m3_04b_scoring import resolve_citations, resolve_final_sources  # noqa: E402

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
    "SEMANTIC_CACHE_ENABLED": False,
}
# A1b：夹具使用冻结注册表（仓库内真实 dev-lmstudio 注册表）的字节 SHA256；
# 应用内 ID 为 qwen35-4b、登记的上游模型名为 qwen3.5-4b，必须经注册表映射才能比对。
_REPO_ROOT = Path(__file__).resolve().parents[2]
_REGISTRY_REL = "backend/configs/model_registry.dev-lmstudio.json"
REGISTRY_PATH = _REPO_ROOT / _REGISTRY_REL
REGISTRY_SHA = hashlib.sha256(REGISTRY_PATH.read_bytes()).hexdigest()
APP_MODEL_ID = "qwen35-4b"
UPSTREAM_MODEL_NAME = "qwen3.5-4b"
FIXTURE_INSTANCE_ID = "exp-fixture-1"
GUARD_PREFLIGHT = {"app_instance_id": FIXTURE_INSTANCE_ID, "semantic_cache_enabled": False, "cache_policy": "backend_cache_disabled_no_redis_flush"}


def _sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _canonical_trace_sha(t: dict) -> str:
    return _sha_bytes(json.dumps(t, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def _dict_digest(d: dict) -> str:
    return _sha_bytes(json.dumps(d, ensure_ascii=False).encode())


def _trace(tid: str, question: str, answer: str, topk: int, latency: int, chunk: int) -> dict:
    cfg = dict(BASE_CONFIG, TOP_K=topk)
    return {
        "id": tid,
        "question": question,
        "total_latency_ms": latency,
        "final_answer": answer,
        "kb_results": [{"metadata": {"document_id": "doc-1", "chunk_index": chunk}, "page_content": "正文"}],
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


def make_fixture(tag: str = "batchA"):
    """构造 2 题 × 3 轮 × 2 臂 = 12 轮完全自洽的脱敏证据（计划分母 6/臂）。"""
    rows, calls_by_arm, traces = [], {3: [], 6: []}, {}
    labels = {}
    for arm, topk, prefix, base_lat in ((3, 3, f"{tag}-arm3", 100), (6, 6, f"{tag}-arm6", 150)):
        for rnd in (1, 2, 3):
            for qi, q in enumerate(QUESTIONS):
                lab = "correct" if not (q["id"] == "Q2" and arm == 3 and rnd == 1) else "incorrect"
                labels[(arm, q["id"], rnd)] = lab
                tid = f"{prefix}-{q['id']}-r{rnd}"
                lat = base_lat + rnd * 10 + qi
                ci = 1 + qi
                ans = f"{q['target_phrase']} 结论 [{1}]"
                trace = _trace(tid, q["question"], ans, topk, lat, ci)
                obs = {
                    "resolved_model_id": APP_MODEL_ID,
                    "prompt_template_sha256": "c" * 64,
                    "effective_prompt_template_sha256": hashlib.sha256(f"eff-tpl-{q['id']}".encode("utf-8")).hexdigest(),
                    "question_rule_profile": "field_list" if q["id"] == "Q2" else "goal_single",
                    "semantic_cache_enabled": False,
                    "app_instance_id": FIXTURE_INSTANCE_ID,
                }
                trace["stages"] = [{"name": "runtime_observed", "detail": copy.deepcopy(obs)}]
                traces[tid] = trace
                calls_by_arm[arm].append({
                    "question_id": q["id"], "round": rnd, "arm_top_k": arm, "status": "completed",
                    "attempts": [{"attempt": 1, "outcome": "completed", "trace_id": tid,
                                  "guard_preflight": copy.deepcopy(GUARD_PREFLIGHT),
                                  "runtime_observed": copy.deepcopy(obs),
                                  "ask": {"answer": ans, "end_event": {"sources": [{"index": 1, "document_id": "doc-1", "chunk_index": ci, "source_type": "kb"}]}}}],
                })
                rows.append({
                    "arm_top_k": arm, "question_id": q["id"], "round": rnd, "trace_id": tid, "status": "completed",
                    "total_latency_ms": lat, "answer": ans, "answer_sha256": _sha_bytes(ans.encode("utf-8")),
                    "strict_eval": {"label": lab, "flags": [] if lab == "correct" else ["flag-x"], "rationale": "r"},
                    "target": {"matches": [ci], "chunk_index": ci, "in_top_k": True, "in_context": True, "rank_in_fusion": 1},
                    "citations": {"target_phrase_supported": lab == "correct"},
                })

    def _raw(arm: int) -> dict:
        return {
            "schema": "m3-04b-raw-evidence-v2", "arm_top_k": arm, "collector_version": "m3-04b-collector-v2.1-no-flush",
            "started_at": "2026-12-29T00:00:00+00:00", "rounds_planned": 3, "planned_calls": 6, "calls_completed": 6,
            "selected_questions": ["Q1", "Q2"],
            "environment": {
                "doc_id": "doc-1", "document_version": 1, "snapshot_sha256": "a" * 64, "chunk_count": 3,
                "model": UPSTREAM_MODEL_NAME, "embedding_model": "embed-x", "embedding_dimension": 8,
                "model_registry_file": _REGISTRY_REL,
                "model_registry_sha256": REGISTRY_SHA, "kb_id": "kb-1", "controlled_variables": {"TOP_K": str(arm)},
                "expected_instance_id": FIXTURE_INSTANCE_ID,
            },
            "cache_policy": {
                "mode": "backend_cache_disabled_no_redis_flush",
                "redis_flush_performed": False,
                "expected_instance_id": FIXTURE_INSTANCE_ID,
                "preflight_health": copy.deepcopy(GUARD_PREFLIGHT),
            },
            "questions_spec": QUESTIONS,
            "calls": calls_by_arm[arm],
        }

    base_raw, var_raw = _raw(3), _raw(6)
    raw_files = [
        {"arm_top_k": 3, "file_name": f"{tag}-base.json", "sha256": _sha_bytes(f"{tag}-base-bytes".encode())},
        {"arm_top_k": 6, "file_name": f"{tag}-var.json", "sha256": _sha_bytes(f"{tag}-var-bytes".encode())},
    ]
    trace_shas = {tid: _canonical_trace_sha(t) for tid, t in sorted(traces.items())}
    corrected = {
        "schema": "m3-04b-corrected-report-v2",
        "inputs": {
            "snapshot_sha256": "a" * 64, "chunk_count": 3, "raw_files": raw_files,
            "trace_dumps_canonical_sha256": trace_shas,
        },
        "summary": {
            "per_arm": {
                "3": {"mean_latency_ms": round(statistics.mean(r["total_latency_ms"] for r in rows if r["arm_top_k"] == 3), 2)},
                "6": {"mean_latency_ms": round(statistics.mean(r["total_latency_ms"] for r in rows if r["arm_top_k"] == 6), 2)},
            }
        },
        "rows": rows,
    }
    return corrected, base_raw, var_raw, traces


def _recompute_means(corr):
    for k in ("3", "6"):
        vals = [r["total_latency_ms"] for r in corr["rows"] if r["arm_top_k"] == int(k)]
        corr["summary"]["per_arm"][k]["mean_latency_ms"] = round(statistics.mean(vals), 2) if vals else None


def _assert_six_counterexample_denied(corr, a, b, traces, expect_preserve_denom=False):
    given_hashes = {"3": _dict_digest(a), "6": _dict_digest(b)}
    try:
        o = build_comparison_report(corr, a, b, traces, raw_hashes=given_hashes, corrected_hash=_dict_digest(corr))
    except ConversionError:
        return "build_rejected"
    with pytest.raises(ConversionError):
        validate_comparison_report(o, corr, a, b)
    # 未直接抛错的路径必须带明确冲突或非 real 来源，且前端可据冲突关闭归因
    has_blocker = bool(
        o["config_conflicts"] or o["attribution_conflicts"] or o["round_conflicts"] or o["fixed_conflicts"]
        or o["source_kind"] != "real"
    )
    assert has_blocker
    if expect_preserve_denom:
        assert o["denominators"]["baseline"]["total"] == 6
        assert o["denominators"]["variant"]["total"] == 6
        assert o["rounds_planned"] == 3 and o["rounds"] == 3
    return "validate_rejected_with_conflicts"


def test_clean_fixture_builds_and_validates_and_preserves_full_contract():
    corr, a, b, traces = make_fixture()
    for hashes in (None, {"3": _dict_digest(a), "6": _dict_digest(b)}, {"3": corr["inputs"]["raw_files"][0]["sha256"], "6": corr["inputs"]["raw_files"][1]["sha256"]}):
        report = build_comparison_report(corr, a, b, traces, raw_hashes=hashes, corrected_hash=_dict_digest(corr))
        s = validate_comparison_report(report, corr, a, b)
        assert report["schema_version"] == 1 and report["source_kind"] == "real"
        assert report["conversion_metadata"]["converter_version"] == "m3-04b-comparison-v3"
        assert report["contract_version"] == "m3-04b-strict-observation-contract-v3"
        assert report["view_mode"] == "strict"
        assert report["conversion_metadata"]["is_clean_real"] is True
        assert report["model_registry_verification"]["status"] == "mapped"
        assert report["model_registry_verification"]["resolved_runtime_model_id"] == APP_MODEL_ID
        assert report["model_registry_verification"]["registered_upstream_model"] == UPSTREAM_MODEL_NAME
        assert report["model_registry_verification"]["matched_route"] == "answer"
        assert report["questions"] == ["Q1", "Q2"] and report["rounds"] == 3 and len(report["results"]) == 6
        assert s["trials_per_arm"] == {"3": 6, "6": 6}
        assert s["denominators"] == {"baseline": {"answered": 6, "total": 6}, "variant": {"answered": 6, "total": 6}}
        assert s["changed_switches"] == ["top_k"]
        assert report["baseline"]["actual_fixed_evidence"] == report["variant"]["actual_fixed_evidence"]
        assert report["baseline"]["fixed_verification"]["verified"] is True


def test_six_review_counterexamples_all_denied_and_planned_denominator_preserved():
    # 1. 清空一臂 calls
    c, a, b, t = make_fixture()
    a["calls"] = []
    a["calls_completed"] = 0
    assert _assert_six_counterexample_denied(c, a, b, t, expect_preserve_denom=True) != "build_rejected"

    # 2. 对照臂标 synthetic
    c, a, b, t = make_fixture()
    b.update(source_kind="synthetic", synthetic=True)
    assert _assert_six_counterexample_denied(c, a, b, t) != "build_rejected"

    # 3. 模型注册表哈希不一致
    c, a, b, t = make_fixture()
    b["environment"]["model_registry_sha256"] = "f" * 64
    assert _assert_six_counterexample_denied(c, a, b, t) == "build_rejected"

    # 4. 两题复用同一 Trace 并同步时长与均值
    c, a, b, t = make_fixture()
    u = next(r for r in c["rows"] if r["arm_top_k"] == 3)
    w = next(r for r in c["rows"] if r["arm_top_k"] == 3 and r is not u)
    w.update(trace_id=u["trace_id"], total_latency_ms=u["total_latency_ms"])
    _recompute_means(c)
    assert _assert_six_counterexample_denied(c, a, b, t) == "build_rejected"

    # 5. 两臂同时移除第 3 轮并更新均值：计划分母仍须 6/臂而非 4/臂
    c, a, b, t = make_fixture()
    c["rows"] = [x for x in c["rows"] if x["round"] < 3]
    _recompute_means(c)
    assert _assert_six_counterexample_denied(c, a, b, t, expect_preserve_denom=True) != "build_rejected"

    # 6. 原批（另一批次）evidence 搭配当前更正报告与 Trace
    c, a, b, t = make_fixture("batchA")
    other_c, other_a, other_b, _ = make_fixture("batchB")
    assert _assert_six_counterexample_denied(c, other_a, other_b, t) == "build_rejected"
    assert other_c is not c


@pytest.mark.parametrize("mode", ["wrong_answer", "trace_question_tampered", "trace_canonical_tampered", "raw_hash_mismatch", "unobserved_model_mismatch"])
def test_other_binding_tampering_rejected(mode):
    c, a, b, t = make_fixture()
    if mode == "wrong_answer":
        c["rows"][0]["answer"] = "被篡改的答案"
    elif mode == "trace_question_tampered":
        next(iter(t.values()))["question"] = "另一个问题？"
    elif mode == "trace_canonical_tampered":
        next(iter(t.values()))["final_answer"] = "篡改 trace"
        next(iter(c["rows"]))["answer"] = "篡改 trace"
    elif mode == "raw_hash_mismatch":
        with pytest.raises(ConversionError):
            build_comparison_report(c, a, b, t, raw_hashes={"3": "0" * 64, "6": _dict_digest(b)})
        return
    elif mode == "unobserved_model_mismatch":
        for tr in t.values():
            if tr["id"].startswith("batchA-arm6"):
                tr["stages_obs"] = None
        # 模拟运行时观测模型跨臂不一致
        for tr in t.values():
            obs_stage = {"name": "runtime_observed", "detail": {"resolved_model_id": "model-x", "prompt_template_sha256": "c" * 64}}
            if tr["id"].startswith("batchA-arm6"):
                obs_stage = {"name": "runtime_observed", "detail": {"resolved_model_id": "model-y", "prompt_template_sha256": "c" * 64}}
            tr["stages"] = list(tr.get("stages") or []) + [obs_stage]
            # 同步 canonical 哈希使哈希层通过，专测运行时观测一致性
        c["inputs"]["trace_dumps_canonical_sha256"] = {tid: _canonical_trace_sha(tr) for tid, tr in t.items()}
        o = build_comparison_report(c, a, b, t)
        assert o["attribution_conflicts"] or o["fixed_conflicts"]
        with pytest.raises(ConversionError):
            validate_comparison_report(o, c, a, b)
        return
    with pytest.raises(ConversionError):
        build_comparison_report(c, a, b, t)


def test_cli_rejects_file_bytes_not_matching_declared_sha(tmp_path):
    c, a, b, t = make_fixture()
    # 写入真实文件并以真实文件字节 sha 作为声明值
    pa, pb = tmp_path / "base.json", tmp_path / "var.json"
    pa.write_text(json.dumps(a, ensure_ascii=False), encoding="utf-8")
    pb.write_text(json.dumps(b, ensure_ascii=False), encoding="utf-8")
    c["inputs"]["raw_files"][0]["sha256"] = hashlib.sha256(pa.read_bytes()).hexdigest()
    c["inputs"]["raw_files"][1]["sha256"] = hashlib.sha256(pb.read_bytes()).hexdigest()
    pc = tmp_path / "corr.json"
    pc.write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")
    tdir = tmp_path / "traces"
    tdir.mkdir()
    for tid, tr in t.items():
        (tdir / f"{tid}.json").write_text(json.dumps(tr, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "out.json"
    assert adapter_main(["--corrected-report", str(pc), "--baseline-raw", str(pa), "--variant-raw", str(pb), "--traces-dir", str(tdir), "--out", str(out)]) == 0
    assert out.exists()

    # 篡改 raw 文件字节（不改更正报告声明）后 CLI 必须拒绝且不覆盖新输出
    b2 = copy.deepcopy(b)
    b2["environment"]["model"] = "model-tampered"
    pb.write_text(json.dumps(b2, ensure_ascii=False), encoding="utf-8")
    out2 = tmp_path / "out2.json"
    with pytest.raises(SystemExit):
        adapter_main(["--corrected-report", str(pc), "--baseline-raw", str(pa), "--variant-raw", str(pb), "--traces-dir", str(tdir), "--out", str(out2)])
    assert not out2.exists()


# ---------------- m3_04b_scoring 同键正文/版本歧义 ----------------

def _kb(ci: int, content: str, ver=None) -> dict:
    meta = {"document_id": "d", "chunk_index": ci}
    if ver is not None:
        meta["document_version"] = ver
    return {"metadata": meta, "page_content": content}


def _end_event():
    return {"sources": [{"index": 1, "document_id": "d", "chunk_index": 1, "source_type": "kb"}]}


@pytest.mark.parametrize("kb", [[_kb(1, "X"), _kb(1, "Y")], [_kb(1, "Y"), _kb(1, "X")]])
def test_conflicting_chunk_texts_are_ambiguous_not_order_dependent(kb):
    z = resolve_final_sources(_end_event(), "d", kb, None, "X")
    assert z["status"] == "ambiguous_sources"
    assert z["by_index"]["1"]["status"] == "ambiguous"
    assert z["by_index"]["1"]["reason"] == "conflicting_chunk_texts"
    assert z["by_index"]["1"]["contains_target_phrase"] is None
    c = resolve_citations("包含 X 的结论 [1]", _end_event(), "d", kb, None, "X")
    assert c["target_phrase_supported"] is None and c["mapping_status"] == "ambiguous_sources"
    assert c["unknown_citations"]


def test_identical_duplicate_chunk_text_dedups_cleanly():
    z = resolve_final_sources(_end_event(), "d", [_kb(1, "X"), _kb(1, "X")], None, "X")
    assert z["status"] == "ok" and z["by_index"]["1"]["contains_target_phrase"] is True


@pytest.mark.parametrize("pair", [[_kb(1, "X", 1), _kb(1, "X", 2)], [_kb(1, "X", 2), _kb(1, "X", 1)]])
def test_conflicting_document_versions_are_ambiguous(pair):
    z = resolve_final_sources(_end_event(), "d", pair, None, "X")
    assert z["status"] == "ambiguous_sources" and z["by_index"]["1"]["reason"] == "conflicting_document_versions"


def test_observed_environment_cross_checked_and_collector_helper_never_prefills():
    import run_m3_04b as collector
    calls = [{
        "status": "completed",
        "attempts": [{
            "outcome": "completed",
            "analysis": {"effective_config": {"TOP_K": 3, "SEMANTIC_CACHE_ENABLED": False}},
            "runtime_observed": {"resolved_model_id": "qwen35-4b", "prompt_template_sha256": "d" * 64, "app_instance_id": "inst-1"},
        }],
    }]
    obs = collector._build_observed_environment(calls)
    assert obs["top_k_values"] == [3] and obs["resolved_model_ids"] == ["qwen35-4b"]
    assert obs["complete_observation"] is True and obs["observed_completed_calls"] == 1

    # 适配器交叉核对：observed_environment 观测到 top_k 与臂不符 → 拒绝干净归因
    c, a, b, t = make_fixture()
    a["observed_environment"] = {"top_k_values": [6], "semantic_cache_enabled_values": [False]}
    o = build_comparison_report(c, a, b, t)
    assert any("观测到的 TOP_K" in x for x in o["config_conflicts"])
    with pytest.raises(ConversionError):
        validate_comparison_report(o, c, a, b)
