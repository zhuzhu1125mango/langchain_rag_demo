"""M3-02 确定性首次缺失定位：解析/切片/召回/重排/截断/门禁/上下文/回答与证据不足。"""

from __future__ import annotations

from copy import deepcopy

from src.project_assistant.diagnostics import diagnose_retrieval_failure
from src.project_assistant.ingestion_provenance import serialize_unknown_provenance


def _cand(key, *, rank=1, disposition=None, reason=None, **extra):
    item = {
        "candidate_id": key,
        "rank": rank,
        "score_type": "rerank",
        "score": 0.8,
    }
    if disposition:
        item["disposition"] = disposition
    if reason:
        item["reason"] = reason
    item.update(extra)
    return item


def _stage(name, candidates=None, *, order=None, stage_key=None, status="done", reason=None, detail=None, truncated=False, omitted=0):
    candidates = candidates or []
    return {
        "name": name,
        "stage_key": stage_key or name,
        "order": order if order is not None else {
            "query_parse": 10,
            "retrieval_plan": 15,
            "dense_recall": 20,
            "sparse_recall": 30,
            "fusion": 40,
            "rerank": 50,
            "top_k_truncation": 60,
            "neighbor_expand": 70,
            "section_expand": 80,
            "relevance_gate": 90,
            "context": 100,
            "chunk_identity": 110,
        }.get(name, 999),
        "status": status,
        "reason": reason,
        "candidate_count": len(candidates),
        "returned_count": len(candidates),
        "omitted_count": omitted,
        "truncated": truncated,
        "truncated_reason": "evidence_candidate_cap" if truncated else None,
        "candidates": candidates,
        "detail": detail,
    }


def _evidence(stages, context=None, *, retrieval_id="r1", path="pipeline_kb", retrievals=None):
    if retrievals is None:
        retrievals = [
            {
                "retrieval_id": retrieval_id,
                "path": path,
                "call_id": None,
                "round": None,
                "status": "done",
                "context": context,
            }
        ]
    stage_copies = []
    for stage in stages:
        copy = deepcopy(stage)
        copy.setdefault("retrieval_id", retrieval_id)
        stage_copies.append(copy)
    return {
        "schema_version": 2,
        "trace_id": "trace-test",
        "config": {},
        "stages": stage_copies,
        "retrievals": deepcopy(retrievals),
        "context": context,
        "answer_ref": {"field": "final_answer", "chars": 10, "completed": True},
        "evidence_bytes": 0,
        "trimmed": False,
    }


def _ingestion(chunk_keys=("doc-1#0",), *, parse_status="parsed", parse_failed=False, chunk_count=None, vector_status="written", chunks_override=None, extra_chunks=False):
    chunks = []
    if chunks_override is not None:
        chunks = chunks_override
    else:
        for index, key in enumerate(chunk_keys):
            chunks.append(
                {
                    "chunk_index": index,
                    "chunk_key": key,
                    "vector_id": f"vec-{index}" if vector_status == "written" else None,
                    "content_sha256": "a" * 64,
                    "content_chars": 50,
                    "heading_path": "H",
                    "structure_kind": "text",
                    "source_location": {"line_start": 1, "line_end": 1, "section": "H"},
                    "location_status": "known",
                    "location_missing_fields": [],
                }
            )
    if extra_chunks:
        chunks.append(
            {
                "chunk_index": 99,
                "chunk_key": "other#99",
                "vector_id": "vec-other",
                "content_sha256": "b" * 64,
                "content_chars": 20,
                "heading_path": "H",
                "structure_kind": "text",
                "source_location": None,
                "location_status": "unknown",
                "location_missing_fields": ["page", "line", "section", "table", "element", "row"],
            }
        )
    return {
        "provenance_schema_version": 1,
        "provenance_status": "known",
        "document_id": "doc-1",
        "document_version": 1,
        "run_id": "run-1",
        "status": "failed" if parse_failed else "completed",
        "outcome": "parse_failed" if parse_failed else ("empty_content" if parse_status == "empty" else "completed"),
        "failure": {
            "stage": "parse" if parse_failed else None,
            "reason": "parse_error" if parse_failed else None,
            "error_type": "RuntimeError" if parse_failed else None,
        },
        "source": {"sha256": "b" * 64, "size": 100, "file_type": "md"},
        "parser": {
            "type": "markdown_text",
            "version": None,
            "parse_status": parse_status,
            "parsed_chars": 0 if parse_status == "empty" else 100,
            "parsed_sha256": None if parse_status == "empty" else "c" * 64,
            "parsed_document_count": 1,
        },
        "chunking": {
            "strategy": "markdown",
            "chunk_size": 512,
            "chunk_overlap": 64,
            "chunk_count": len(chunks) if chunk_count is None else chunk_count,
            "status": "empty" if (chunk_count == 0 or not chunks) else "complete",
            "dropped_count": 0,
            "drop_reasons": [],
            "truncated": False,
            "truncation_reasons": [],
        },
        "vector": {
            "write_status": vector_status,
            "vector_count": len(chunks),
            "vector_id_coverage": {"recorded": sum(1 for c in chunks if c.get("vector_id")), "total": len(chunks)},
        },
        "details": None,
        "unknown_fields": [],
        "chunks": chunks,
        "versions": [],
    }


def _target_annotation(**extra):
    data = {"document_id": "doc-1", "chunk_index": 0, "chunk_key": "doc-1#0"}
    data.update(extra)
    return data


def test_fact_missing_after_parse_returns_parse_stage_evidence():
    evidence = _evidence([], context=None)
    result = diagnose_retrieval_failure(
        evidence,
        {
            "fact": "端口是 1234",
            "source_text": "原文说明：端口是 1234；另有内容。",
            "parsed_text": "原文说明：另有内容。",
            "ingestion": _ingestion(),
        },
    )
    assert result["conclusion"] == "first_missing"
    assert result["first_missing"] == "parse"
    assert result["reason"] == "fact_missing_after_parse"
    assert result["evidence_status"] == "sufficient"
    assert result["detail"]["source_has_fact"] is True
    assert result["detail"]["parsed_has_fact"] is False
    assert result["ingestion"]["document_version"] == 1
    assert "source_text" in result["observed"]
    assert "parsed_text" in result["observed"]


def test_fact_missing_after_chunking_and_parse_failure_without_texts():
    evidence = _evidence([], context=None)
    chunk_missing = diagnose_retrieval_failure(
        evidence,
        {
            "fact": "端口是 1234",
            "source_text": "端口是 1234",
            "parsed_text": "端口是 1234",
            "chunk_texts": {"doc-1#0": "这一段被切掉了"},
            "ingestion": _ingestion(),
        },
    )
    assert chunk_missing["first_missing"] == "chunking"
    assert chunk_missing["reason"] == "fact_missing_after_chunking"
    assert chunk_missing["conclusion"] == "first_missing"

    parse_failed = diagnose_retrieval_failure(
        evidence,
        {"fact": "端口是 1234", "ingestion": _ingestion(parse_failed=True)},
    )
    assert parse_failed["first_missing"] == "parse"
    assert parse_failed["reason"] == "parse_error"
    assert parse_failed["evidence_status"] == "sufficient"

    parse_empty = diagnose_retrieval_failure(
        evidence,
        {"fact": "端口是 1234", "ingestion": _ingestion(parse_status="empty")},
    )
    assert parse_empty["first_missing"] == "parse"
    assert parse_empty["reason"] == "parse_empty_content"


def test_chunk_missing_from_ingestion_manifest_and_chunk_dropped_reasons():
    evidence = _evidence([], context=None)
    not_in_manifest = diagnose_retrieval_failure(
        evidence,
        _target_annotation(ingestion=_ingestion(chunks_override=[
            {
                "chunk_index": 5,
                "chunk_key": "doc-1#5",
                "vector_id": "vec-5",
                "content_sha256": "d" * 64,
                "content_chars": 10,
                "source_location": None,
                "location_status": "unknown",
                "location_missing_fields": [],
            }
        ])),
    )
    assert not_in_manifest["conclusion"] == "first_missing"
    assert not_in_manifest["first_missing"] == "chunking"
    assert not_in_manifest["reason"] == "target_chunk_not_in_manifest"

    dropped = _ingestion()
    dropped["chunking"]["status"] = "partial"
    dropped["chunking"]["dropped_count"] = 1
    dropped["chunking"]["drop_reasons"] = [{"reason": "title_only", "count": 1}]
    dropped["chunks"] = [
        {
            "chunk_index": 9,
            "chunk_key": "doc-1#9",
            "vector_id": "vec-9",
            "content_sha256": "e" * 64,
            "content_chars": 10,
            "source_location": None,
            "location_status": "unknown",
            "location_missing_fields": [],
        }
    ]
    dropped["chunking"]["chunk_count"] = 1
    result = diagnose_retrieval_failure(evidence, _target_annotation(ingestion=dropped))
    assert result["first_missing"] == "chunking"
    assert result["reason"] == "chunk_dropped"
    assert result["detail"]["drop_reasons"][0]["reason"] == "title_only"


def test_rerank_window_truncation_is_first_missing():
    key = "doc-1#0"
    stages = [
        _stage("dense_recall", [_cand(key, rank=1, score_type="dense", score=0.9)]),
        _stage("sparse_recall", [_cand(key, rank=2, score_type="sparse", score=0.8)]),
        _stage(
            "fusion",
            [
                _cand("doc-other#1", rank=1, score_type="rrf", disposition="in_rerank_window"),
                _cand("doc-other#2", rank=2, score_type="rrf", disposition="in_rerank_window"),
                _cand("doc-other#3", rank=3, score_type="rrf", disposition="in_rerank_window"),
                _cand(
                    key,
                    rank=4,
                    score_type="rrf",
                    disposition="dropped_rerank_window",
                    reason="rerank_window_truncation",
                ),
            ],
            detail={"rerank_window": 3, "dropped_by_rerank_window": 1},
        ),
        # 重排阶段实际执行是区分「真实重排窗口」与「关闭重排的 RRF Top K」的必要证据
        _stage(
            "rerank",
            [
                _cand("doc-other#1", rank=1, disposition="selected", rerank_score=0.9),
                _cand("doc-other#2", rank=2, disposition="selected", rerank_score=0.8),
                _cand("doc-other#3", rank=3, disposition="selected", rerank_score=0.7),
            ],
            detail={"branch": "single", "final_k": 3, "rerank_window": 3},
        ),
    ]
    result = diagnose_retrieval_failure(
        _evidence(stages, context={"status": "empty", "count": 0, "candidate_keys": []}),
        _target_annotation(ingestion=_ingestion()),
    )
    assert result["conclusion"] == "first_missing"
    assert result["first_missing"] == "rerank_window_truncation"
    assert result["reason"] == "rerank_window_truncation"
    assert result["detail"] == {
        "target_rank": 4,
        "rerank_window": 3,
        "dropped_by_rerank_window": 1,
    }
    assert result["stage_observations"]


def test_rerank_below_min_score_and_outside_top_k_are_separated():
    key = "doc-1#0"
    base_stages = [
        _stage("dense_recall", [_cand(key, rank=1, score_type="dense", score=0.9)]),
        _stage("sparse_recall", [_cand(key, rank=1, score_type="sparse", score=0.9)]),
        _stage(
            "fusion",
            [_cand(key, rank=1, score_type="rrf", disposition="in_rerank_window")],
            detail={"rerank_window": 3},
        ),
    ]
    context = {"status": "empty", "count": 0, "candidate_keys": []}
    below = diagnose_retrieval_failure(
        _evidence(
            base_stages
            + [
                _stage(
                    "rerank",
                    [
                        _cand(
                            key,
                            rank=1,
                            disposition="below_min_score",
                            reason="below_min_score",
                            rerank_score=0.1,
                        )
                    ],
                    detail={"min_score": 0.3, "final_k": 3},
                )
            ],
            context=context,
        ),
        _target_annotation(ingestion=_ingestion()),
    )
    assert below["first_missing"] == "rerank_below_min_score"
    assert below["detail"]["min_score"] == 0.3

    outside = diagnose_retrieval_failure(
        _evidence(
            base_stages
            + [
                _stage(
                    "rerank",
                    [
                        _cand(
                            key,
                            rank=1,
                            disposition="outside_top_k",
                            reason="outside_top_k",
                            rerank_score=0.9,
                        )
                    ],
                    detail={"final_k": 3},
                )
            ],
            context=context,
        ),
        _target_annotation(ingestion=_ingestion()),
    )
    assert outside["first_missing"] == "rerank_outside_top_k"
    assert outside["detail"]["final_k"] == 3


def _stages_before_truncation(key):
    return [
        _stage("dense_recall", [_cand(key, rank=1, score_type="dense", score=0.9)]),
        _stage("sparse_recall", [_cand(key, rank=1, score_type="sparse", score=0.9)]),
        _stage(
            "fusion",
            [_cand(key, rank=1, score_type="rrf", disposition="in_rerank_window")],
            detail={"rerank_window": 3},
        ),
        _stage(
            "rerank",
            [_cand(key, rank=1, disposition="selected", rerank_score=0.9)],
            detail={"min_score": 0.0, "final_k": 3},
        ),
    ]


def test_top_k_truncation_and_relevance_gate_suppression():
    key = "doc-1#0"
    context_empty = {"status": "empty", "count": 0, "candidate_keys": []}
    truncated = diagnose_retrieval_failure(
        _evidence(
            _stages_before_truncation(key)
            + [
                _stage(
                    "top_k_truncation",
                    [_cand(key, rank=4, disposition="dropped_top_k", reason="top_k_truncation")],
                    detail={"limit": 3, "before": 4, "after": 3, "dropped": 1},
                )
            ],
            context=context_empty,
        ),
        _target_annotation(ingestion=_ingestion()),
    )
    assert truncated["first_missing"] == "top_k_truncation"
    assert truncated["detail"]["limit"] == 3

    gated = diagnose_retrieval_failure(
        _evidence(
            _stages_before_truncation(key)
            + [
                _stage(
                    "top_k_truncation",
                    [_cand(key, rank=1, disposition="selected")],
                    detail={"limit": 3},
                ),
                _stage(
                    "relevance_gate",
                    [_cand(key, rank=1, disposition="gated_out", reason="relevance_gate_suppressed")],
                    status="suppressed",
                    reason="relevance_gate_suppressed",
                    detail={"threshold": 0.3, "has_relevant": False},
                ),
            ],
            context={
                "status": "gated_out",
                "count": 0,
                "candidate_keys": [],
                "reason": "relevance_gate_suppressed",
            },
        ),
        _target_annotation(ingestion=_ingestion()),
    )
    assert gated["first_missing"] == "relevance_gate_suppressed"
    assert gated["detail"]["threshold"] == 0.3


def test_not_recalled_requires_observed_channels_and_unknown_when_missing():
    key = "doc-1#0"
    other = _cand("doc-other#0", rank=1, score_type="dense", score=0.9)
    not_recalled = diagnose_retrieval_failure(
        _evidence(
            [
                _stage("dense_recall", [other], detail={"limit": 20, "limit_reached": False}),
                _stage("sparse_recall", [], detail={"limit": 20, "limit_reached": False}),
            ],
            context={"status": "empty", "count": 0, "candidate_keys": []},
        ),
        _target_annotation(ingestion=_ingestion()),
    )
    assert not_recalled["conclusion"] == "first_missing"
    assert not_recalled["first_missing"] == "not_recalled"
    assert not_recalled["reason"] == "not_recalled_in_observed_channels"

    limit = diagnose_retrieval_failure(
        _evidence(
            [
                _stage("dense_recall", [other], detail={"limit": 20, "limit_reached": True}),
                _stage("sparse_recall", [], detail={"limit": 20, "limit_reached": False}),
            ],
            context={"status": "empty", "count": 0, "candidate_keys": []},
        ),
        _target_annotation(ingestion=_ingestion()),
    )
    assert limit["first_missing"] == "not_recalled"
    assert limit["reason"] == "recall_channel_limit"

    only_dense = diagnose_retrieval_failure(
        _evidence(
            [_stage("dense_recall", [other], detail={"limit": 20, "limit_reached": False})],
            context={"status": "empty", "count": 0, "candidate_keys": []},
        ),
        _target_annotation(ingestion=_ingestion()),
    )
    assert only_dense["conclusion"] == "unknown"
    assert only_dense["reason"] == "unobserved_recall_channel"
    assert "sparse_recall" in only_dense["unobserved"]
    assert only_dense["evidence_status"] == "insufficient"


def test_dense_fallback_does_not_treat_missing_rerank_score_as_low_score():
    key = "doc-1#0"
    stages = [
        _stage(
            "retrieval_plan",
            status="fallback",
            reason="hybrid_failed_dense_fallback",
            detail={"branch": "dense_fallback"},
        ),
        _stage(
            "dense_recall",
            [_cand(key, rank=1, score_type="dense", score=0.72)],
            status="fallback",
            reason="hybrid_failed_dense_fallback",
            stage_key="q0_dense_fallback",
            detail={"limit": 3, "limit_reached": False, "direct_dense": True},
        ),
        _stage(
            "top_k_truncation",
            [_cand(key, rank=1, disposition="selected", score_type="rerank")],
            detail={"limit": 3, "before": 1, "after": 1, "dropped": 0},
        ),
        _stage(
            "relevance_gate",
            [_cand(key, rank=1, disposition="in_context")],
            detail={"threshold": 0.3, "has_relevant": True},
        ),
    ]
    context = {"status": "included", "count": 1, "candidate_keys": [key]}
    result = diagnose_retrieval_failure(
        _evidence(stages, context=context),
        _target_annotation(ingestion=_ingestion()),
    )
    assert result["conclusion"] == "reached_context"
    assert result["first_missing"] is None
    assert result["reason"] == "reached_context_answer_not_evaluated"
    assert "rerank" in result["unobserved"]
    assert "fusion" in result["unobserved"]
    assert "below_min_score" not in str(result)


def test_context_has_fact_but_answer_omits_it_and_fact_present_case():
    key = "doc-1#0"
    stages = _stages_before_truncation(key) + [
        _stage("top_k_truncation", [_cand(key, rank=1, disposition="selected")], detail={"limit": 3}),
        _stage("relevance_gate", [_cand(key, rank=1, disposition="in_context")], detail={"threshold": 0.3}),
    ]
    context = {"status": "included", "count": 1, "candidate_keys": [key]}
    omitted = diagnose_retrieval_failure(
        _evidence(stages, context=context),
        _target_annotation(
            ingestion=_ingestion(),
            fact="恢复后要核对端口 1234",
            context_text="恢复后要核对端口 1234。",
            answer_text="请重启服务。",
        ),
    )
    assert omitted["conclusion"] == "first_missing"
    assert omitted["first_missing"] == "answer_generation"
    assert omitted["reason"] == "fact_missing_in_answer"
    assert omitted["detail"]["context_has_fact"] is True

    present = diagnose_retrieval_failure(
        _evidence(stages, context=context),
        _target_annotation(
            ingestion=_ingestion(),
            fact="恢复后要核对端口 1234",
            context_text="恢复后要核对端口 1234。",
            answer_text="恢复后要核对端口 1234。",
        ),
    )
    assert present["conclusion"] == "fact_present"
    assert present["first_missing"] is None
    assert present["reason"] == "fact_in_answer"


def test_historical_document_without_provenance_returns_unknown():
    key = "doc-1#0"
    unknown_ingestion = serialize_unknown_provenance("doc-1")
    # 目标未出现在召回池：缺少溯源时不能推断是未召回
    result = diagnose_retrieval_failure(
        _evidence(
            [
                _stage("dense_recall", [_cand("doc-other#0", rank=1, score_type="dense")]),
                _stage("sparse_recall", []),
            ],
            context={"status": "empty", "count": 0, "candidate_keys": []},
        ),
        _target_annotation(ingestion=unknown_ingestion),
    )
    assert result["conclusion"] == "unknown"
    assert result["first_missing"] is None
    assert result["evidence_status"] == "insufficient"
    assert result["reason"] == "ingestion_provenance_unavailable"
    assert "ingestion_provenance_unknown" in result["unobserved"]
    assert result["ingestion"]["provenance_status"] == "unknown"


def test_unknown_when_vector_id_not_observed_and_when_sparse_missing():
    key = "doc-1#0"
    ingestion = _ingestion(vector_status="written")
    ingestion["chunks"][0]["vector_id"] = None
    evidence = _evidence(
        [
            _stage("dense_recall", [_cand("other#0", rank=1, score_type="dense")]),
            _stage("sparse_recall", []),
        ],
        context={"status": "empty", "count": 0, "candidate_keys": []},
    )
    result = diagnose_retrieval_failure(evidence, _target_annotation(ingestion=ingestion))
    assert result["conclusion"] == "unknown"
    assert result["reason"] == "vector_id_not_observed"
    assert "vector_id_not_observed" in result["unobserved"]


def test_multiple_agent_retrievals_require_identity_and_can_be_diagnosed_individually():
    key = "doc-1#0"
    # r1: 目标进入上下文；r2: 目标被 top_k 截断
    stages_r1 = _stages_before_truncation(key) + [
        _stage("top_k_truncation", [_cand(key, rank=1, disposition="selected")], detail={"limit": 3}),
        _stage("relevance_gate", [_cand(key, rank=1, disposition="in_context")], detail={"threshold": 0.3}),
    ]
    stages_r2 = _stages_before_truncation(key) + [
        _stage(
            "top_k_truncation",
            [_cand(key, rank=4, disposition="dropped_top_k", reason="top_k_truncation")],
            detail={"limit": 3, "before": 4, "after": 3, "dropped": 1},
        )
    ]
    context_r1 = {"status": "included", "count": 1, "candidate_keys": [key]}
    context_r2 = {"status": "empty", "count": 0, "candidate_keys": []}
    retrievals = [
        {"retrieval_id": "r1", "path": "agent_kb_search", "call_id": "agent_step1_call1", "round": 1, "status": "done", "context": context_r1},
        {"retrieval_id": "r2", "path": "agent_kb_search", "call_id": "agent_step2_call1", "round": 2, "status": "done", "context": context_r2},
    ]
    stages = []
    for stage in stages_r1:
        copy = deepcopy(stage)
        copy["retrieval_id"] = "r1"
        stages.append(copy)
    for stage in stages_r2:
        copy = deepcopy(stage)
        copy["retrieval_id"] = "r2"
        stages.append(copy)
    evidence = _evidence(stages, context=context_r1, retrievals=retrievals)

    ambiguous = diagnose_retrieval_failure(evidence, _target_annotation(ingestion=_ingestion()))
    assert ambiguous["conclusion"] == "unknown"
    assert ambiguous["reason"] == "ambiguous_retrieval_call"
    assert len(ambiguous["available_retrievals"]) == 2
    assert ambiguous["available_retrievals"][0]["call_id"] == "agent_step1_call1"

    r1 = diagnose_retrieval_failure(
        evidence,
        _target_annotation(ingestion=_ingestion(), retrieval_id="r1"),
    )
    assert r1["conclusion"] == "reached_context"
    assert r1["retrieval"]["call_id"] == "agent_step1_call1"

    r2 = diagnose_retrieval_failure(
        evidence,
        _target_annotation(ingestion=_ingestion(), retrieval_id="r2"),
    )
    assert r2["conclusion"] == "first_missing"
    assert r2["first_missing"] == "top_k_truncation"
    assert r2["retrieval"]["call_id"] == "agent_step2_call1"

    unknown_id = diagnose_retrieval_failure(
        evidence, _target_annotation(ingestion=_ingestion(), retrieval_id="r9")
    )
    assert unknown_id["reason"] == "retrieval_not_found"


def test_missing_evidence_or_annotation_returns_unknown_not_guess():
    missing = diagnose_retrieval_failure(None, _target_annotation())
    assert missing["conclusion"] == "unknown"
    assert missing["reason"] == "retrieval_evidence_missing"
    assert missing["evidence_status"] == "insufficient"

    evidence = _evidence([], context=None)
    no_target = diagnose_retrieval_failure(evidence, {})
    assert no_target["conclusion"] == "unknown"
    assert no_target["reason"] == "missing_target_annotation"

    fact_no_text = diagnose_retrieval_failure(evidence, {"fact": "某事实"})
    assert fact_no_text["conclusion"] == "unknown"
    assert fact_no_text["reason"] == "evidence_insufficient_for_fact"
    assert fact_no_text["evidence_status"] == "insufficient"


def test_legacy_v1_evidence_is_still_consumable():
    key = "doc-1#0"
    stages = _stages_before_truncation(key) + [
        _stage("top_k_truncation", [_cand(key, rank=1, disposition="selected")], detail={"limit": 3}),
        _stage("relevance_gate", [_cand(key, rank=1, disposition="in_context")], detail={"threshold": 0.3}),
    ]
    evidence = {
        "schema_version": 1,
        "trace_id": "legacy-trace",
        "config": {},
        "stages": stages,
        "context": {"status": "included", "count": 1, "candidate_keys": [key]},
        "answer_ref": None,
        "evidence_bytes": 0,
        "trimmed": False,
    }
    result = diagnose_retrieval_failure(
        evidence, _target_annotation(ingestion=_ingestion())
    )
    assert result["conclusion"] == "reached_context"
    assert result["retrieval"]["retrieval_id"] == "legacy"
