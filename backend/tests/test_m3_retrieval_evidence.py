"""M3-01 请求级逐级检索证据：schema/收集器/并发隔离/采集点/migration。"""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.documents import Document

from src.config import settings
from src.project_assistant import retrieval_evidence as evidence
from src.project_assistant.retrieval_evidence import (
    MAX_CANDIDATES_PER_STAGE,
    RetrievalEvidenceCollector,
    bind_collector,
    candidate_from_item,
    get_collector,
    record_stage,
    reset_collector,
    snapshot_retrieval_config,
)
from src.services.decision_pipeline import QAMode
from src.services.kb_retrieval_service import KBRetrievalService
from src.services.milvus_service import MilvusService
from src.services.pipeline.finalize_stages import FinalizeStagesMixin
from src.services.pipeline.kb_stage import KbStageMixin
from src.services.pipeline.state import _PipelineState
from src.services.trace_collector import TraceCollector


def _raw(doc_id: str, chunk_index: int, score: float = 0.9, **extra):
    item = {
        "id": f"vec-{doc_id}-{chunk_index}",
        "document_id": doc_id,
        "chunk_index": chunk_index,
        "content": f"秘密正文-{doc_id}-{chunk_index}",
        "heading_path": f"部署 > {doc_id}",
        "source_kind": "raw",
        "score": score,
    }
    item.update(extra)
    return item


def test_candidate_contains_identity_digest_scores_but_no_content():
    item = _raw(
        "doc-a",
        2,
        0.91234567,
        dense_score=0.91234567,
        sparse_score=0.0,
        rrf_score=0.01639,
        rerank_score=0.77,
        score_source="rerank",
        structure_kind="table_row",
    )
    candidate = candidate_from_item(item, rank=1, score_type="rerank", score=0.77)
    assert candidate["candidate_id"] == "doc-a#2"
    assert candidate["vector_id"] == "vec-doc-a-2"
    assert candidate["document_id"] == "doc-a"
    assert candidate["chunk_index"] == 2
    assert candidate["rank"] == 1
    assert candidate["score_type"] == "rerank"
    assert candidate["score"] == 0.77
    assert candidate["rrf_score"] == 0.01639
    assert candidate["score_source"] == "rerank"
    assert candidate["structure_kind"] == "table_row"
    assert candidate["content_chars"] == len(item["content"])
    assert len(candidate["content_sha256_prefix"]) == 16
    assert not {"content", "page_content"} & set(candidate)
    assert item["content"] not in json.dumps(candidate, ensure_ascii=False)
    doc_candidate = candidate_from_item(
        Document(
            page_content="文档正文",
            metadata={"document_id": "doc-b", "chunk_index": 4, "rerank_score": 0.5},
        ),
        rank=2,
        score_type="rerank",
        score=0.5,
    )
    assert doc_candidate["candidate_id"] == "doc-b#4"
    assert "文档正文" not in json.dumps(doc_candidate, ensure_ascii=False)


def test_collector_orders_stages_caps_candidates_and_records_context_answer():
    collector = RetrievalEvidenceCollector("trace-1", config={"TOP_K": 3})
    many = [
        candidate_from_item(_raw("doc", i, score=0.1), rank=i, score_type="dense", score=0.1)
        for i in range(1, 61)
    ]
    collector.record_stage("rerank", latency_ms=7, candidates=many[:2])
    collector.record_stage("dense_recall", latency_ms=5, candidate_count=60, candidates=many)
    collector.record_stage("query_parse", detail={"query_count": 1})
    collector.record_context("included", candidates=[many[0]], count=1)
    collector.record_answer("最终回答", completed=True)
    payload = collector.finalize()
    names = [stage["name"] for stage in payload["stages"]]
    assert names[0] == "query_parse"
    assert names.index("dense_recall") < names.index("rerank")
    dense = next(stage for stage in payload["stages"] if stage["name"] == "dense_recall")
    assert dense["returned_count"] == MAX_CANDIDATES_PER_STAGE
    assert dense["omitted_count"] == 60 - MAX_CANDIDATES_PER_STAGE
    assert dense["truncated"] is True
    assert dense["truncated_reason"] == "evidence_candidate_cap"
    assert payload["context"]["status"] == "included"
    assert payload["context"]["candidate_keys"] == ["doc#1"]
    assert payload["answer_ref"]["chars"] == len("最终回答")
    assert payload["answer_ref"]["completed"] is True
    serialized = json.dumps(payload, ensure_ascii=False)
    assert "秘密正文" not in serialized


def test_collector_enforces_byte_budget_with_truncation_marking():
    collector = RetrievalEvidenceCollector("trace-budget", config={"TOP_K": 3}, max_bytes=1600)
    long_heading = "标题" * 120
    candidates = [
        candidate_from_item(
            _raw(f"doc-{i % 3}", i, heading_path=long_heading),
            rank=i,
            score_type="dense",
            score=0.5,
        )
        for i in range(1, 30)
    ]
    collector.record_stage("dense_recall", candidate_count=len(candidates), candidates=candidates)
    collector.record_stage("fusion", candidate_count=len(candidates), candidates=candidates)
    payload = collector.finalize()
    compact = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(compact) <= 1600
    assert payload["trimmed"] is True
    assert {stage["name"] for stage in payload["stages"]} == {"dense_recall", "fusion"}
    assert any(stage.get("truncated_reason") == "evidence_size_cap" for stage in payload["stages"])
    assert any(int(stage.get("omitted_count") or 0) > 0 for stage in payload["stages"])
    assert "秘密正文" not in compact.decode("utf-8")


def test_contextvar_collector_is_isolated_across_concurrent_tasks():
    async def worker(trace_id: str, delay: float):
        collector = RetrievalEvidenceCollector(trace_id, config={})
        token = bind_collector(collector)
        try:
            await asyncio.sleep(delay)
            assert get_collector() is collector
            record_stage("query_parse", detail={"trace": trace_id})
            return collector.finalize()
        finally:
            reset_collector(token)

    async def run():
        first, second = await asyncio.gather(worker("A", 0.02), worker("B", 0.0))
        assert get_collector() is None
        return first, second

    first, second = asyncio.run(run())
    assert first["trace_id"] == "A"
    assert second["trace_id"] == "B"
    assert all(stage["detail"]["trace"] == "A" for stage in first["stages"])
    assert all(stage["detail"]["trace"] == "B" for stage in second["stages"])


def test_record_stage_without_collector_is_noop():
    token = bind_collector(None)
    try:
        assert record_stage("query_parse") is None
        assert get_collector() is None
    finally:
        reset_collector(token)


def test_config_snapshot_reads_actual_settings(monkeypatch):
    monkeypatch.setattr(settings.processing, "TOP_K", 3)
    monkeypatch.setattr(settings.processing, "KB_HYBRID_RERANK_TOP_K", 3)
    monkeypatch.setattr(settings.processing, "KB_RRF_K", 60)
    snapshot = snapshot_retrieval_config()
    assert snapshot["TOP_K"] == 3
    assert snapshot["KB_HYBRID_RERANK_TOP_K"] == 3
    assert snapshot["rerank_window_effective"] == 3
    assert "KB_RELEVANCE_SCORE_THRESHOLD" in snapshot


def test_milvus_search_hybrid_records_each_stage_and_window_truncation(monkeypatch):
    service = MilvusService()

    async def fake_dense(query, **kwargs):
        return [_raw("d1", 0, 0.91), _raw("d1", 1, 0.82), _raw("d2", 0, 0.73)]

    async def fake_sparse(query, **kwargs):
        return [_raw("d3", 0, 0.88), _raw("d1", 1, 0.77)]

    async def fake_rerank(query, candidates, top_k=5):
        ranked = []
        for index, item in enumerate(candidates):
            score = 0.95 - index * 0.1
            ranked.append(dict(item, rerank_score=score, score_source="rerank"))
        return sorted(ranked, key=lambda item: item["rerank_score"], reverse=True)[:top_k]

    monkeypatch.setattr(service, "search_dense", fake_dense)
    monkeypatch.setattr(service, "search_sparse", fake_sparse)
    monkeypatch.setattr("src.services.hybrid_search.rerank_results", fake_rerank)
    monkeypatch.setattr(settings.processing, "KB_RERANK_ENABLED", True)
    monkeypatch.setattr(settings.processing, "KB_RERANK_MODEL", "test-rerank-model")
    monkeypatch.setattr(settings.processing, "KB_RERANK_MIN_SCORE", 0.0)
    monkeypatch.setattr(settings.processing, "KB_HYBRID_SEARCH_TOP_K", 5)
    monkeypatch.setattr(settings.processing, "KB_HYBRID_RERANK_TOP_K", 2)
    monkeypatch.setattr(settings.processing, "KB_TABLE_FOLD_ENABLED", False)

    collector = RetrievalEvidenceCollector("trace-hybrid", config=snapshot_retrieval_config())

    async def run():
        token = bind_collector(collector)
        try:
            return await service.search_hybrid("问题", k=2, query_embedding=[0.1])
        finally:
            reset_collector(token)

    results = asyncio.run(run())
    payload = collector.finalize()
    serialized = json.dumps(payload, ensure_ascii=False)
    assert "秘密正文" not in serialized
    assert len(results) == 2
    stages = {stage["name"]: stage for stage in payload["stages"]}
    assert {"dense_recall", "sparse_recall", "fusion", "rerank"} <= set(stages)
    assert stages["dense_recall"]["candidate_count"] == 3
    assert stages["dense_recall"]["candidates"][0]["candidate_id"] == "d1#0"
    fusion = stages["fusion"]
    assert fusion["detail"]["rerank_window"] == 2
    assert fusion["detail"]["dropped_by_rerank_window"] == 2
    dropped = [c for c in fusion["candidates"] if c.get("disposition") == "dropped_rerank_window"]
    assert dropped and dropped[0]["reason"] == "rerank_window_truncation"
    rerank = stages["rerank"]
    assert rerank["detail"]["branch"] == "single"
    assert rerank["detail"]["rerank_pairs"] == 2
    assert [c["disposition"] for c in rerank["candidates"]] == ["selected", "selected"]


def test_milvus_search_hybrid_rerank_disabled_records_skip(monkeypatch):
    service = MilvusService()

    async def fake_dense(query, **kwargs):
        return [_raw("d1", 0, 0.9), _raw("d2", 0, 0.8)]

    async def fake_sparse(query, **kwargs):
        return []

    monkeypatch.setattr(service, "search_dense", fake_dense)
    monkeypatch.setattr(service, "search_sparse", fake_sparse)
    monkeypatch.setattr(settings.processing, "KB_RERANK_ENABLED", False)
    collector = RetrievalEvidenceCollector("trace-no-rerank", config=snapshot_retrieval_config())

    async def run():
        token = bind_collector(collector)
        try:
            return await service.search_hybrid("问题", k=1, query_embedding=[0.1])
        finally:
            reset_collector(token)

    results = asyncio.run(run())
    assert len(results) == 1
    stages = {stage["name"]: stage for stage in collector.finalize()["stages"]}
    assert stages["rerank"]["status"] == "skipped"
    assert stages["rerank"]["reason"] == "rerank_disabled"
    assert stages["rerank"]["detail"]["branch"] == "rrf_no_rerank"


def test_milvus_search_hybrid_multi_records_query_channels_and_quota(monkeypatch):
    service = MilvusService()

    async def fake_dense(query, **kwargs):
        if query == "原问题":
            return [_raw("d1", 0, 0.9), _raw("d2", 0, 0.7)]
        return [_raw("d3", 0, 0.85)]

    async def fake_sparse(query, **kwargs):
        return [_raw("d4", 0, 0.6)] if query == "原问题" else []

    monkeypatch.setattr(service, "search_dense", fake_dense)
    monkeypatch.setattr(service, "search_sparse", fake_sparse)
    monkeypatch.setattr(settings.processing, "KB_RERANK_ENABLED", False)
    monkeypatch.setattr(settings.processing, "KB_MULTI_QUERY_PER_QUERY_QUOTA", 1)
    monkeypatch.setattr(settings.processing, "KB_MULTI_QUERY_CHANNEL_TOP_K", 5)
    collector = RetrievalEvidenceCollector("trace-multi", config=snapshot_retrieval_config())

    async def run():
        token = bind_collector(collector)
        try:
            return await service.search_hybrid_multi(
                ["原问题", "子查询"], k=2, query_embedding=[0.1]
            )
        finally:
            reset_collector(token)

    results = asyncio.run(run())
    assert results
    payload = collector.finalize()
    stages = payload["stages"]
    dense_keys = [s["stage_key"] for s in stages if s["name"] == "dense_recall"]
    sparse_keys = [s["stage_key"] for s in stages if s["name"] == "sparse_recall"]
    assert dense_keys == ["q0_dense", "q1_dense"]
    assert sparse_keys == ["q0_sparse", "q1_sparse"]
    fusion = next(s for s in stages if s["name"] == "fusion")
    assert fusion["detail"]["query_count"] == 2
    assert fusion["detail"]["quota_reserved"] == 1
    assert fusion["detail"]["channel_counts"]["q0_dense"] == 2
    rerank = next(s for s in stages if s["name"] == "rerank")
    assert rerank["reason"] == "rerank_disabled"


def test_kb_retrieval_service_records_plan_truncation_and_expansions(monkeypatch):
    class FakeVectorStore:
        async def search_hybrid(self, question, **kwargs):
            return [
                Document(
                    page_content="正文A",
                    metadata={
                        "document_id": "doc",
                        "chunk_index": 1,
                        "heading_path": "H1",
                        "rerank_score": 0.9,
                        "score": 0.9,
                        "score_source": "rerank",
                    },
                ),
                Document(
                    page_content="正文B",
                    metadata={
                        "document_id": "doc",
                        "chunk_index": 2,
                        "heading_path": "H1",
                        "rerank_score": 0.8,
                        "score": 0.8,
                        "score_source": "rerank",
                    },
                ),
            ]

        async def expand_neighbors(self, docs, budget_chars=None):
            return docs + [
                Document(
                    page_content="邻块正文",
                    metadata={
                        "document_id": "doc",
                        "chunk_index": 0,
                        "heading_path": "H1",
                        "rerank_score": 0.9,
                        "score_source": "rerank",
                        "neighbor_expand": True,
                    },
                )
            ]

        async def expand_sections(self, docs, **kwargs):
            return docs + [
                Document(
                    page_content="整节正文",
                    metadata={
                        "document_id": "doc",
                        "chunk_index": 3,
                        "heading_path": "H1",
                        "rerank_score": 0.8,
                        "score_source": "rerank",
                        "section_expand": True,
                    },
                )
            ]

    monkeypatch.setattr(settings.processing, "TOP_K", 1)
    monkeypatch.setattr(settings.processing, "KB_ENABLE_HYBRID_SEARCH", True)
    monkeypatch.setattr(settings.processing, "KB_NEIGHBOR_EXPAND_ENABLED", True)
    monkeypatch.setattr(settings.processing, "KB_SECTION_EXPAND_ENABLED", True)
    monkeypatch.setattr(settings.processing, "KB_NEIGHBOR_EXPAND_BUDGET_CHARS", 1000)
    monkeypatch.setattr(settings.processing, "KB_SECTION_EXPAND_BUDGET_CHARS", 1000)
    monkeypatch.setattr(settings.processing, "KB_SECTION_EXPAND_SKIP_SCORE", 0.99)
    service = KBRetrievalService(vector_store=FakeVectorStore())
    collector = RetrievalEvidenceCollector("trace-kb", config=snapshot_retrieval_config())

    async def run():
        token = bind_collector(collector)
        try:
            return await service.retrieve("问题", kb_ids=["kb1"])
        finally:
            reset_collector(token)

    docs = asyncio.run(run())
    assert len(docs) == 3
    payload = collector.finalize()
    stages = {stage["name"]: stage for stage in payload["stages"]}
    assert stages["retrieval_plan"]["detail"]["branch"] == "hybrid"
    trunc = stages["top_k_truncation"]
    assert trunc["reason"] == "top_k_truncation"
    assert trunc["detail"]["before"] == 2
    assert trunc["detail"]["after"] == 1
    assert trunc["detail"]["dropped"] == 1
    assert [c["disposition"] for c in trunc["candidates"]] == ["selected", "dropped_top_k"]
    assert stages["neighbor_expand"]["candidate_count"] == 1
    assert stages["section_expand"]["candidate_count"] == 1
    assert "正文" not in json.dumps(payload, ensure_ascii=False)


def test_kb_retrieval_service_records_dense_fallback_and_error(monkeypatch):
    class FailingHybrid:
        async def search_hybrid(self, question, **kwargs):
            raise RuntimeError("hybrid down")

        async def search_dense(self, question, **kwargs):
            return [
                Document(
                    page_content="降级正文",
                    metadata={"document_id": "doc", "chunk_index": 9, "score": 0.5, "score_source": "dense"},
                )
            ]

    class BothFail(FailingHybrid):
        async def search_dense(self, question, **kwargs):
            raise RuntimeError("dense down")

    monkeypatch.setattr(settings.processing, "TOP_K", 3)
    monkeypatch.setattr(settings.processing, "KB_ENABLE_HYBRID_SEARCH", True)
    monkeypatch.setattr(settings.processing, "KB_NEIGHBOR_EXPAND_ENABLED", False)
    monkeypatch.setattr(settings.processing, "KB_SECTION_EXPAND_ENABLED", False)
    collector = RetrievalEvidenceCollector("trace-fallback", config={})

    async def run_fallback():
        token = bind_collector(collector)
        try:
            return await KBRetrievalService(vector_store=FailingHybrid()).retrieve("问题", kb_ids=["kb"])
        finally:
            reset_collector(token)

    docs = asyncio.run(run_fallback())
    assert len(docs) == 1
    stages = {stage["name"]: stage for stage in collector.finalize()["stages"]}
    assert stages["retrieval_plan"]["status"] == "fallback"
    assert stages["retrieval_plan"]["detail"]["branch"] == "dense_fallback"
    assert stages["neighbor_expand"]["status"] == "skipped"
    assert stages["section_expand"]["status"] == "skipped"

    collector2 = RetrievalEvidenceCollector("trace-error", config={})

    async def run_error():
        token = bind_collector(collector2)
        try:
            await KBRetrievalService(vector_store=BothFail()).retrieve("问题", kb_ids=["kb"])
        finally:
            reset_collector(token)

    with pytest.raises(RuntimeError):
        asyncio.run(run_error())
    plan = next(stage for stage in collector2.finalize()["stages"] if stage["name"] == "retrieval_plan")
    assert plan["status"] == "error"
    assert plan["reason"] == "retrieval_failed"


def test_kb_stage_records_query_gate_context_and_chunk_identity(monkeypatch):
    class FakeKbStage(KbStageMixin):
        def __init__(self):
            self.query_rewriter = SimpleNamespace()

        def _reasoning_payload(self, *args, **kwargs):
            return json.dumps(kwargs, ensure_ascii=False)

        async def _retrieve_documents(self, question, kb_ids, **kwargs):
            return [
                Document(
                    page_content="命中正文",
                    metadata={
                        "document_id": "doc",
                        "chunk_index": 5,
                        "heading_path": "H > 1",
                        "rerank_score": 0.8,
                        "score": 0.8,
                        "score_source": "rerank",
                    },
                )
            ]

        async def _calculate_relevance(self, question, docs):
            return 0.8, True

        def _extract_source_info(self, docs):
            texts = [doc.page_content for doc in docs]
            metadata = [
                {
                    "document_id": doc.metadata.get("document_id"),
                    "chunk_index": doc.metadata.get("chunk_index"),
                }
                for doc in docs
            ]
            return texts, metadata

    monkeypatch.setattr(settings.processing, "KB_MULTI_QUERY_ENABLED", False)
    trace = TraceCollector("trace-stage")
    state = _PipelineState(
        question="原问题",
        kb_ids=["kb"],
        history=[],
        use_web_search=False,
        search_mode="simple",
        trace=trace,
        resolved_question="解析后问题",
        use_kb=True,
        decision=SimpleNamespace(mode=QAMode.PURE_KB),
    )

    async def run():
        events = []
        async for event in FakeKbStage()._stage_kb_retrieval(state):
            events.append(event)
        return events

    events = asyncio.run(run())
    assert events
    collector = state.retrieval_evidence_collector
    assert collector is not None
    assert get_collector() is None  # 检索期间绑定后已复位
    collector.record_answer("最终回答", completed=True)
    payload = collector.finalize()
    names = {stage["name"] for stage in payload["stages"]}
    assert {"query_parse", "relevance_gate", "context", "chunk_identity", "answer"} <= names
    assert payload["context"]["status"] == "included"
    assert payload["context"]["candidate_keys"] == ["doc#5"]
    assert payload["answer_ref"]["completed"] is True
    serialized = json.dumps(payload, ensure_ascii=False)
    assert "命中正文" not in serialized and "最终回答" not in serialized


def test_finalize_side_effects_attaches_retrieval_evidence(monkeypatch):
    async def fake_synthesis(state):
        return None

    monkeypatch.setattr(
        "src.services.wiki_synthesis_service.maybe_schedule_synthesis", fake_synthesis
    )

    class FakeFinalize(FinalizeStagesMixin):
        def _maybe_store_semantic_cache(self, state):
            return None

        async def _update_conversation_summary(self, history, session_id):
            return ""

    trace = TraceCollector("trace-finalize")
    trace.save_background = lambda: None
    collector = RetrievalEvidenceCollector("trace-finalize", config={"TOP_K": 3})
    collector.record_stage("query_parse", detail={"query_count": 1})
    state = _PipelineState(
        question="q",
        kb_ids=["kb"],
        history=[],
        use_web_search=False,
        search_mode="simple",
        trace=trace,
        final_answer="回答正文",
        generation_completed=True,
        retrieval_evidence_collector=collector,
    )

    asyncio.run(FakeFinalize()._finalize_side_effects(state))
    stored = trace.data["retrieval_evidence"]
    assert stored["schema_version"] == 2
    assert stored["trace_id"] == "trace-finalize"
    assert stored["answer_ref"]["chars"] == len("回答正文")
    assert stored["answer_ref"]["completed"] is True
    assert any(stage["name"] == "answer" for stage in stored["stages"])
    assert "回答正文" not in json.dumps(stored, ensure_ascii=False)


def test_trace_collector_persists_retrieval_evidence_column_and_api_returns_it():
    from src.models.request_trace import RequestTrace
    from src.api.trace import get_trace
    from src.auth import CurrentUser

    trace = TraceCollector("trace-api")
    trace.set_basic(question="q", session_id="s", user_id="user-a")
    payload = {"schema_version": 1, "trace_id": "trace-api", "stages": [], "evidence_bytes": 2}
    trace.set_retrieval_evidence(payload)
    record_payload = trace._to_record_payload()
    assert record_payload["retrieval_evidence"] == payload
    built = RequestTrace(**record_payload)
    assert built.retrieval_evidence == payload

    class FakeDb:
        async def get(self, model, pk):
            return built

    async def run():
        return await get_trace(
            "trace-api",
            db=FakeDb(),
            current_user=CurrentUser(user_id="user-a", is_authenticated=True),
        )

    resp = asyncio.run(run())
    assert resp["retrieval_evidence"] == payload


def test_retrieval_evidence_migration_revision_and_calls(monkeypatch):
    backend_root = Path(__file__).resolve().parents[1]
    migration_path = (
        backend_root
        / "alembic"
        / "versions"
        / "e2f3a4b5c6d7_add_request_trace_retrieval_evidence.py"
    )
    spec = importlib.util.spec_from_file_location("retrieval_evidence_migration", migration_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "e2f3a4b5c6d7"
    assert module.down_revision == "d1f2a3b4c5e6"
    calls = []

    class FakeOp:
        @staticmethod
        def add_column(table, column):
            calls.append(("add_column", table, column.name))

        @staticmethod
        def drop_column(table, column):
            calls.append(("drop_column", table, column))

    monkeypatch.setattr(module, "op", FakeOp)
    module.upgrade()
    module.downgrade()
    assert calls == [
        ("add_column", "request_traces", "retrieval_evidence"),
        ("drop_column", "request_traces", "retrieval_evidence"),
    ]
