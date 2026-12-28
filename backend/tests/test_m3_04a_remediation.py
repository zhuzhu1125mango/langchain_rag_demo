"""M3-04a 纠偏回归：RFF/Top-K 语义、重排回退/低分/窗口区分、回答有效性判断与证据分层。

A3：关闭重排时融合阶段必须标记 RRF Top K；诊断区分
    - RRF Top K 截断（top_k_truncation / rrf_top_k_truncation）
    - 真实重排窗口截断（rerank_window_truncation，需重排阶段确实执行）
    - 重排低分过滤（rerank_below_min_score）
    - 重排回退（top_k_truncation / rerank_fallback_top_k）
A4：回答有效性（过程/提示词泄露、截断、未完成）与复合事实/缺失最终上下文时
    不得给出 evidence_status=sufficient 的确定性生成根因。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, Optional

from src.config import settings
from src.project_assistant.answer_quality import (
    assess_fact_verifiability,
    assess_final_answer,
    is_complex_fact,
)
from src.project_assistant.diagnostics import diagnose_retrieval_failure
from src.project_assistant.retrieval_evidence import (
    RetrievalEvidenceCollector,
    bind_collector,
    reset_collector,
    snapshot_retrieval_config,
)
from src.services.milvus_service import MilvusService

DOC = "doc-1"
KEY = "doc-1#0"


def _raw(doc: str, idx: int, score: float) -> Dict[str, Any]:
    return {
        "id": f"vec-{doc}-{idx}",
        "score": score,
        "document_id": doc,
        "chunk_index": idx,
        "content": "候选正文",
        "metadata": {"document_id": doc, "chunk_index": idx},
    }


def _cand(
    key: str,
    *,
    rank: int,
    disposition: Optional[str] = None,
    reason: Optional[str] = None,
    score_type: str = "rrf",
    score: Optional[float] = 0.5,
    rerank_score: Optional[float] = None,
) -> Dict[str, Any]:
    cand: Dict[str, Any] = {
        "candidate_id": key,
        "rank": rank,
        "score_type": score_type,
        "score": score,
    }
    if disposition:
        cand["disposition"] = disposition
    if reason:
        cand["reason"] = reason
    if rerank_score is not None:
        cand["rerank_score"] = rerank_score
    return cand


def _stage(
    name: str,
    candidates: list,
    *,
    status: str = "done",
    reason: Optional[str] = None,
    detail: Optional[Dict[str, Any]] = None,
    stage_key: Optional[str] = None,
) -> Dict[str, Any]:
    return {
        "name": name,
        "stage_key": stage_key or name,
        "status": status,
        "reason": reason,
        "candidate_count": len(candidates),
        "candidates": candidates,
        "detail": detail or {},
    }


def _evidence(stages: list, *, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    ctx = context or {"status": "empty", "count": 0, "candidate_keys": []}
    return {
        "schema_version": 2,
        "stages": stages,
        "context": ctx,
        "retrievals": [
            {
                "retrieval_id": "r1",
                "path": "kb",
                "status": "done",
                "context": ctx,
            }
        ],
    }


def _annotation(**overrides: Any) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "retrieval_id": "r1",
        "document_id": DOC,
        "chunk_key": KEY,
        "chunk_index": 0,
        "fact": "事实甲",
        "ingestion": {
            "provenance_status": "known",
            "document_version": 1,
            "chunks": [
                {
                    "chunk_index": 0,
                    "chunk_key": KEY,
                    "vector_id": "vec-doc-1-0",
                    "content_sha256": "a" * 64,
                }
            ],
        },
    }
    data.update(overrides)
    return data


def _recall_and_fusion(fusion_candidates: list, fusion_detail: Dict[str, Any]) -> list:
    return [
        _stage(
            "dense_recall",
            [_cand(KEY, rank=1, score_type="dense", score=0.1)],
            detail={"limit": 20, "limit_reached": False},
        ),
        _stage(
            "sparse_recall",
            [_cand(KEY, rank=1, score_type="sparse", score=0.1)],
            detail={"limit": 20, "limit_reached": False},
        ),
        _stage("fusion", fusion_candidates, detail=fusion_detail),
    ]


def _context_includes(key: str = KEY) -> Dict[str, Any]:
    return {"status": "included", "count": 1, "candidate_keys": [key]}


# ---------------------------------------------------------------------------
# A3 证据采集：关闭重排不再写 rerank_window
# ---------------------------------------------------------------------------


def _run_search(monkeypatch, *, multi: bool = False, k: int = 1, queries=None):
    service = MilvusService()

    async def fake_dense(query, **kwargs):
        return [_raw("d1", 0, 0.9), _raw("d2", 0, 0.8), _raw("d3", 0, 0.7)]

    async def fake_sparse(query, **kwargs):
        return []

    monkeypatch.setattr(service, "search_dense", fake_dense)
    monkeypatch.setattr(service, "search_sparse", fake_sparse)
    monkeypatch.setattr(settings.processing, "KB_RERANK_ENABLED", False)
    monkeypatch.setattr(settings.processing, "KB_MULTI_QUERY_CHANNEL_TOP_K", 5)
    monkeypatch.setattr(settings.processing, "KB_MULTI_QUERY_PER_QUERY_QUOTA", 0)
    collector = RetrievalEvidenceCollector("trace-a3", config=snapshot_retrieval_config())

    async def run():
        token = bind_collector(collector)
        try:
            if multi:
                return await service.search_hybrid_multi(
                    queries or ["原问题", "子查询"], k=k, query_embedding=[0.1]
                )
            return await service.search_hybrid("问题", k=k, query_embedding=[0.1])
        finally:
            reset_collector(token)

    results = asyncio.run(run())
    return results, collector.finalize()


def test_a3_single_and_multi_disabled_rerank_record_rrf_top_k(monkeypatch):
    for multi in (False, True):
        results, payload = _run_search(monkeypatch, multi=multi, k=1)
        assert len(results) == 1
        stages = {stage["name"]: stage for stage in payload["stages"]}
        fusion = stages["fusion"]
        assert fusion["detail"]["selection"] == "rrf_top_k"
        assert fusion["detail"]["rerank_applied"] is False
        assert fusion["detail"]["rrf_top_k"] == 1
        assert "rerank_window" not in fusion["detail"]
        assert fusion["detail"]["dropped_by_rrf_top_k"] == 2
        assert "dropped_by_rerank_window" not in fusion["detail"]
        dropped = [
            c for c in fusion["candidates"] if c.get("disposition") == "dropped_rrf_top_k"
        ]
        assert len(dropped) == 2
        assert all(c.get("reason") == "rrf_top_k_truncation" for c in dropped)
        assert not any(
            c.get("disposition") == "dropped_rerank_window" for c in fusion["candidates"]
        )
        rerank = stages["rerank"]
        assert rerank["status"] == "skipped"
        assert rerank["reason"] == "rerank_disabled"
        assert rerank["detail"]["branch"] == "rrf_no_rerank"
        assert rerank["detail"]["selection"] == "rrf_top_k"
        assert "rerank_window" not in rerank["detail"]


def test_a3_disabled_rerank_k_equals_or_differs_from_window(monkeypatch):
    # K=3（等于 rerank_top_k 默认 3）与 K=5（大于窗口）都应标记 RRF Top K，而非窗口
    for k in (3, 5):
        _, payload = _run_search(monkeypatch, multi=False, k=k)
        stages = {stage["name"]: stage for stage in payload["stages"]}
        fusion = stages["fusion"]
        assert fusion["detail"]["rrf_top_k"] == k
        assert fusion["detail"]["dropped_by_rrf_top_k"] == max(3 - k, 0)
        assert "rerank_window" not in fusion["detail"]
        # 只有 k 小于候选数时才出现 dropped_rrf_top_k
        dropped = [
            c for c in fusion["candidates"] if c.get("disposition") == "dropped_rrf_top_k"
        ]
        assert len(dropped) == max(3 - k, 0)


def test_a3_diagnostics_rrf_top_k_not_misreported_as_rerank_window():
    stages = _recall_and_fusion(
        [
            _cand("doc-other#1", rank=1, disposition="in_rrf_top_k"),
            _cand("doc-other#2", rank=2, disposition="in_rrf_top_k"),
            _cand("doc-other#3", rank=3, disposition="in_rrf_top_k"),
            _cand(
                "doc-other#4",
                rank=4,
                disposition="dropped_rrf_top_k",
                reason="rrf_top_k_truncation",
            ),
        ],
        {
            "selection": "rrf_top_k",
            "rrf_top_k": 3,
            "dropped_by_rrf_top_k": 1,
            "rerank_applied": False,
            "rerank_window": None,
        },
    )
    stages.append(
        _stage(
            "rerank",
            [],
            status="skipped",
            reason="rerank_disabled",
            detail={"branch": "rrf_no_rerank", "selection": "rrf_top_k", "rrf_top_k": 3},
        )
    )
    # 目标为融合第 4 名（真实 M3-04a Q2/Q4 形态）
    fusion = stages[2]
    fusion["candidates"][-1]["candidate_id"] = KEY
    result = diagnose_retrieval_failure(
        _evidence(stages, context=_context_includes() if False else {"status": "empty", "count": 0, "candidate_keys": []}),
        _annotation(),
    )
    assert result["conclusion"] == "first_missing"
    assert result["first_missing"] == "top_k_truncation"
    assert result["reason"] == "rrf_top_k_truncation"
    assert result["evidence_status"] == "sufficient"
    assert result["first_missing"] != "rerank_window_truncation"
    assert result["detail"]["rrf_top_k"] == 3
    assert result["detail"]["target_rank"] == 4
    assert result["detail"]["selection"] == "rrf_top_k"
    assert result["detail"]["rerank_applied"] is False
    assert "rerank_window" not in result["detail"]


def test_a3_legacy_evidence_rerank_disabled_is_reinterpreted_as_rrf_top_k():
    stages = _recall_and_fusion(
        [
            _cand("doc-other#1", rank=1, disposition="in_rerank_window"),
            _cand("doc-other#2", rank=2, disposition="in_rerank_window"),
            _cand("doc-other#3", rank=3, disposition="in_rerank_window"),
            _cand(
                KEY,
                rank=4,
                disposition="dropped_rerank_window",
                reason="rerank_window_truncation",
            ),
        ],
        {"rerank_window": 3, "dropped_by_rerank_window": 1},
    )
    stages.append(
        _stage(
            "rerank",
            [],
            status="skipped",
            reason="rerank_disabled",
            detail={"branch": "rrf_no_rerank", "final_k": 3},
        )
    )
    result = diagnose_retrieval_failure(
        _evidence(stages, context={"status": "empty", "count": 0, "candidate_keys": []}),
        _annotation(),
    )
    assert result["first_missing"] == "top_k_truncation"
    assert result["reason"] == "rrf_top_k_truncation"
    assert result["evidence_status"] == "sufficient"
    assert result["detail"]["legacy_evidence_reinterpreted"] is True
    assert result["detail"]["original_reason"] == "rerank_window_truncation"
    assert result["detail"]["rrf_top_k"] == 3


def test_a3_missing_rerank_evidence_is_unknown_not_window():
    stages = _recall_and_fusion(
        [
            _cand("doc-other#1", rank=1, disposition="in_rerank_window"),
            _cand("doc-other#2", rank=2, disposition="in_rerank_window"),
            _cand("doc-other#3", rank=3, disposition="in_rerank_window"),
            _cand(
                KEY,
                rank=4,
                disposition="dropped_rerank_window",
                reason="rerank_window_truncation",
            ),
        ],
        {"rerank_window": 3, "dropped_by_rerank_window": 1},
    )
    result = diagnose_retrieval_failure(
        _evidence(stages, context={"status": "empty", "count": 0, "candidate_keys": []}),
        _annotation(),
    )
    assert result["conclusion"] == "unknown"
    assert result["first_missing"] is None
    assert result["reason"] == "rerank_window_evidence_missing"
    assert result["evidence_status"] == "insufficient"


def test_a3_rerank_fallback_and_below_min_score_are_distinct():
    context = {"status": "empty", "count": 0, "candidate_keys": []}
    fusion = _recall_and_fusion(
        [_cand(KEY, rank=1, disposition="in_rerank_window")],
        {"selection": "rerank_window", "rerank_window": 3, "rerank_applied": True},
    )
    fallback = diagnose_retrieval_failure(
        _evidence(
            fusion
            + [
                _stage(
                    "rerank",
                    [
                        _cand(
                            KEY,
                            rank=1,
                            disposition="outside_top_k",
                            reason="rerank_fallback_top_k",
                            rerank_score=None,
                        )
                    ],
                    status="fallback",
                    reason="rerank_fallback",
                    detail={"branch": "rrf_fallback", "fallback": True, "final_k": 1, "rerank_window": 1},
                )
            ],
            context=context,
        ),
        _annotation(),
    )
    assert fallback["first_missing"] == "top_k_truncation"
    assert fallback["reason"] == "rerank_fallback_top_k"
    assert fallback["detail"]["rerank_fallback"] is True

    # 低分过滤仍是 rerank_below_min_score，不被合并
    below = diagnose_retrieval_failure(
        _evidence(
            fusion
            + [
                _stage(
                    "rerank",
                    [
                        _cand(
                            KEY,
                            rank=1,
                            disposition="below_min_score",
                            reason="below_min_score",
                            rerank_score=0.1,
                        )
                    ],
                    detail={"branch": "single", "min_score": 0.3, "final_k": 1},
                )
            ],
            context=context,
        ),
        _annotation(),
    )
    assert below["first_missing"] == "rerank_below_min_score"

    # 真实重排正常执行、目标被挤出 final_k：rerank_outside_top_k
    outside = diagnose_retrieval_failure(
        _evidence(
            fusion
            + [
                _stage(
                    "rerank",
                    [
                        _cand(
                            KEY,
                            rank=2,
                            disposition="outside_top_k",
                            reason="outside_top_k",
                            rerank_score=0.9,
                        )
                    ],
                    detail={"branch": "single", "final_k": 1},
                )
            ],
            context=context,
        ),
        _annotation(),
    )
    assert outside["first_missing"] == "rerank_outside_top_k"


def test_a3_t16_control_still_real_rerank_window():
    fixture = Path(__file__).parent / "fixtures" / "t16_evidence_v2.json"
    evidence = json.loads(fixture.read_text(encoding="utf-8"))
    result = diagnose_retrieval_failure(
        evidence,
        {
            "document_id": "11111111-2222-4333-8444-555555555555",
            "chunk_index": 3,
            "fact": "重排窗口为什么没有包含目标片段",
        },
    )
    assert result["first_missing"] == "rerank_window_truncation"
    assert result["evidence_status"] == "sufficient"


# ---------------------------------------------------------------------------
# A4 回答有效性 + 事实可核实性 + 证据分层
# ---------------------------------------------------------------------------


def test_a4_answer_validity_classifies_process_leak_truncation_and_valid():
    valid = assess_final_answer("答案：2。", completed=True, finish_reason="stop")
    assert valid["is_valid"] is True and valid["status"] == "valid"

    empty = assess_final_answer("   \n", completed=True, finish_reason="stop")
    assert empty["is_valid"] is False and empty["status"] == "empty"
    assert "empty_answer" in empty["issues"]

    leak = assess_final_answer(
        "<tool_call> tags, <RichMediaReference>, thinking process. **Prohibited:** ... Thinking Process:",
        completed=True,
        finish_reason="length",
    )
    assert leak["is_valid"] is False and leak["status"] == "process_leak"
    assert any(i.startswith("process_leak:") for i in leak["issues"])
    assert "truncated_by_token_limit" in leak["issues"]
    assert "body" not in json.dumps(leak)  # 输出不包含回答正文

    truncated = assess_final_answer("开头完整但结尾被截断", completed=True, finish_reason="length")
    assert truncated["is_valid"] is False and truncated["status"] == "truncated"

    incomplete = assess_final_answer("写到一半", completed=False, finish_reason="stop")
    assert incomplete["is_valid"] is False and incomplete["status"] == "incomplete"

    fence = assess_final_answer("```json\n{\"a\": 1}", completed=True, finish_reason="stop")
    assert fence["is_valid"] is False and "unclosed_code_fence" in fence["issues"]

    # 未记录结束原因但正文正常：仍可用（历史回答兼容）
    legacy_ok = assess_final_answer("正常答案。", completed=True, finish_reason=None)
    assert legacy_ok["is_valid"] is True


def test_a4_fact_complexity_and_verifiability():
    assert is_complex_fact("TOP_K=3") is False
    assert is_complex_fact("个人记忆需独立归属、生命周期和清理索引，不直接沿用共享 memory 命名空间") is True
    simple = assess_fact_verifiability("TOP_K=3", ["当前配置 TOP_K=3"])
    assert simple == {"complex": False, "verification": "exact", "matched": True}
    complex_f = assess_fact_verifiability("甲，乙，丙", ["甲，乙，丙"])
    assert complex_f["complex"] is True and complex_f["matched"] is True
    unavailable = assess_fact_verifiability("事实", [])
    assert unavailable["verification"] == "unavailable"


def _chunk_reached_stages() -> list:
    return _recall_and_fusion(
        [_cand(KEY, rank=1, disposition="in_rerank_window")],
        {"selection": "rerank_window", "rerank_window": 3, "rerank_applied": True},
    ) + [
        _stage("rerank", [_cand(KEY, rank=1, disposition="selected", rerank_score=0.9)], detail={"final_k": 1, "rerank_window": 1}),
        _stage("top_k_truncation", [_cand(KEY, rank=1, disposition="selected")], detail={"limit": 1}),
        _stage("relevance_gate", [_cand(KEY, rank=1, disposition="in_context")], detail={"threshold": 0.3}),
    ]


def test_a4_invalid_answer_blocks_fact_present_and_generation_attribution():
    stages = _chunk_reached_stages()
    context_text = "这里包含目标事实甲。"
    leaked_answer = (
        "<RichMediaReference> **Prohibited:** 我先把思考过程写出来。事实甲出现在这里。"
        " **Final Draft:** 开头"
    )
    result = diagnose_retrieval_failure(
        _evidence(stages, context=_context_includes()),
        _annotation(
            fact="事实甲",
            answer_text=leaked_answer,
            context_text=context_text,
            answer_finish_reason="length",
        ),
    )
    assert result["conclusion"] == "unknown"
    assert result["first_missing"] is None
    assert result["reason"] == "answer_invalid"
    assert result["evidence_status"] == "insufficient"
    assert result["detail"]["answer_validity"]["is_valid"] is False
    assert "truncated_by_token_limit" in result["detail"]["answer_validity"]["issues"]
    # 即便泄露文本里出现事实甲，也不得判为 fact_present
    assert result["conclusion"] != "fact_present"


def test_a4_missing_final_context_downgrades_generation_attribution_to_partial():
    stages = _chunk_reached_stages()
    result = diagnose_retrieval_failure(
        _evidence(stages, context=_context_includes()),
        _annotation(fact="事实甲", answer_text="回答没有采用目标事实。"),
    )
    assert result["conclusion"] == "reached_context"
    assert result["first_missing"] is None
    assert result["reason"] == "final_context_evidence_missing"
    assert result["evidence_status"] == "partial"
    assert result["evidence_status"] != "sufficient"


def test_a4_simple_fact_missing_in_answer_requires_context_and_valid_answer():
    stages = _chunk_reached_stages()
    result = diagnose_retrieval_failure(
        _evidence(stages, context=_context_includes()),
        _annotation(
            fact="事实甲",
            context_text="最终上下文包含目标事实甲。",
            answer_text="最终完整回答没有提到目标信息。",
        ),
    )
    assert result["conclusion"] == "first_missing"
    assert result["first_missing"] == "answer_generation"
    assert result["reason"] == "fact_missing_in_answer"
    assert result["evidence_status"] == "sufficient"
    assert result["detail"]["context_has_fact"] is True


def test_a4_complex_fact_missing_or_non_verbatim_cannot_be_sufficient():
    stages = _chunk_reached_stages()
    complex_fact = "个人记忆需独立归属、生命周期和清理索引，不直接沿用共享 memory 命名空间"
    # 上下文逐字包含复合事实但回答没有逐字出现：不得判 fact_missing_in_answer sufficient
    context_has = diagnose_retrieval_failure(
        _evidence(stages, context=_context_includes()),
        _annotation(
            fact=complex_fact,
            context_text=f"最终上下文：{complex_fact}。",
            answer_text="可以用共享记忆。",
        ),
    )
    assert context_has["conclusion"] == "unknown"
    assert context_has["reason"] == "complex_fact_missing_in_answer_unverifiable"
    assert context_has["evidence_status"] == "insufficient"

    # 上下文不含该复合事实：也不得直接判 context_omission sufficient
    context_missing = diagnose_retrieval_failure(
        _evidence(stages, context=_context_includes()),
        _annotation(
            fact=complex_fact,
            context_text="最终上下文只有别的说明。",
            answer_text="可以用共享记忆。",
        ),
    )
    assert context_missing["conclusion"] == "unknown"
    assert context_missing["reason"] == "complex_fact_missing_in_context_unverifiable"
    assert context_missing["evidence_status"] == "insufficient"

    # 目标切片文本不含复合事实逐字片段（Q4/Q5 标注非原文连续串）：不得判 chunking sufficient
    chunk_missing = diagnose_retrieval_failure(
        _evidence(stages, context=_context_includes()),
        _annotation(
            fact=complex_fact,
            chunk_texts={KEY: "原文措辞不同：个人记忆独立管理。"},
            context_text="最终上下文只有别的说明。",
            answer_text="可以用共享记忆。",
        ),
    )
    assert chunk_missing["conclusion"] == "unknown"
    assert chunk_missing["reason"] == "complex_fact_not_verbatim_in_target_chunk"
    assert chunk_missing["evidence_status"] == "insufficient"


def test_a4_valid_answer_with_exact_complex_fact_is_fact_present():
    stages = _chunk_reached_stages()
    complex_fact = "个人记忆需独立归属、生命周期和清理索引，不直接沿用共享 memory 命名空间"
    result = diagnose_retrieval_failure(
        _evidence(stages, context=_context_includes()),
        _annotation(
            fact=complex_fact,
            context_text=f"最终上下文：{complex_fact}。",
            answer_text=f"结论：{complex_fact}。",
        ),
    )
    assert result["conclusion"] == "fact_present"
    assert result["reason"] == "fact_in_answer"
    assert result["evidence_status"] == "sufficient"


def test_a4_truncated_answer_with_fact_in_context_is_invalid_not_generation_missing():
    stages = _chunk_reached_stages()
    result = diagnose_retrieval_failure(
        _evidence(stages, context=_context_includes()),
        _annotation(
            fact="事实甲",
            context_text="最终上下文包含目标事实甲。",
            answer_text="答案写到一半被截断（没有目标信息）",
            answer_finish_reason="length",
        ),
    )
    assert result["conclusion"] == "unknown"
    assert result["reason"] == "answer_invalid"
    assert result["detail"]["answer_validity"]["issues"] == ["truncated_by_token_limit"]
