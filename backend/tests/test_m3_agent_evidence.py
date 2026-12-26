"""M3-01c Agent kb_search 证据：多轮/并行身份、路径区分、并发隔离、权限与关闭采集。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from langchain_core.documents import Document

from src.config import settings
from src.project_assistant import retrieval_evidence as ev
from src.services.agent_orchestrator import AgentOrchestrator
from src.services.decision_pipeline import QAMode
from src.services.kb_retrieval_service import KBRetrievalService
from src.services.pipeline.kb_stage import KbStageMixin
from src.services.pipeline.state import _PipelineState
from src.services.tools.plugins.kb_search_tool import KBSearchTool
from src.services.trace_collector import TraceCollector


class _FakeVectorStore:
    def __init__(self, docs_by_query=None, delay_map=None):
        self.docs_by_query = docs_by_query or {}
        self.delay_map = delay_map or {}
        self.calls = []

    def _docs(self, query):
        if query in self.docs_by_query:
            return self.docs_by_query[query]
        return [
            Document(
                page_content=f"秘密正文-{query}",
                metadata={
                    "document_id": "doc-a",
                    "chunk_index": 1,
                    "heading_path": "H",
                    "rerank_score": 0.9,
                    "score": 0.9,
                    "score_source": "rerank",
                    "source_kind": "raw",
                    "source": "a.md",
                },
            )
        ]

    async def search_hybrid(self, query, **kwargs):
        delay = self.delay_map.get(query)
        if delay:
            await asyncio.sleep(delay)
        self.calls.append(("hybrid", query, kwargs))
        return self._docs(query)

    async def search_hybrid_multi(self, queries, **kwargs):
        self.calls.append(("hybrid_multi", list(queries), kwargs))
        return self._docs(queries[0])

    async def search_dense(self, query, **kwargs):
        self.calls.append(("dense", query, kwargs))
        return self._docs(query)


class _FakeLLM:
    def __init__(self, responses):
        self.responses = list(responses)
        self.prompts = []

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        self.prompts.append(messages[0].content if messages else "")
        return self.responses.pop(0)


class _FakeToolManager:
    def __init__(self, tools):
        self.registry = {tool.name: tool for tool in tools}

    async def execute_parallel(self, calls):
        coros = [
            self.registry[call["tool_name"]].execute(**call.get("arguments", {}))
            for call in calls
        ]
        return list(await asyncio.gather(*coros))


def _ns(tool_calls=None, content=""):
    return SimpleNamespace(tool_calls=tool_calls or [], content=content)


async def _collect(agen):
    return [event async for event in agen]


@pytest.mark.asyncio
async def test_agent_multi_round_kb_search_has_independent_retrieval_identities():
    store = _FakeVectorStore()
    service = KBRetrievalService(vector_store=store)
    tool = KBSearchTool(kb_retrieval_service=service, kb_ids=["kb-1"])
    llm = _FakeLLM(
        [
            _ns(tool_calls=[{"name": "kb_search", "args": {"query": "第一问"}}]),
            _ns(tool_calls=[{"name": "kb_search", "args": {"query": "第二问"}}]),
            _ns(content="最终答案"),
        ]
    )
    orchestrator = AgentOrchestrator(llm=llm, tool_manager=_FakeToolManager([tool]))
    collector = ev.RetrievalEvidenceCollector("trace-multi-round")

    token = ev.bind_collector(collector)
    try:
        with patch("src.utils.validators.kb_ids_owned", AsyncMock(return_value=True)):
            events = await _collect(
                orchestrator.run_stream("问题", kb_ids=["kb-1"], owner_id="user-a")
            )
    finally:
        ev.reset_collector(token)

    assert events[-1][0] == "result"
    payload = collector.finalize()
    assert payload["schema_version"] == 2
    assert payload["trace_id"] == "trace-multi-round"
    retrievals = payload["retrievals"]
    assert len(retrievals) == 2
    assert [r["retrieval_id"] for r in retrievals] == ["r1", "r2"]
    assert {r["path"] for r in retrievals} == {"agent_kb_search"}
    assert [r["round"] for r in retrievals] == [1, 2]
    assert [r["call_id"] for r in retrievals] == ["agent_step1_call1", "agent_step2_call1"]
    assert [r["query_preview"] for r in retrievals] == ["第一问", "第二问"]
    assert all(r["permission_check"] == "passed" for r in retrievals)
    assert all(r["status"] == "done" for r in retrievals)
    assert all(r["kb_scope"]["kb_ids"] == ["kb-1"] for r in retrievals)
    assert all(r["context"]["status"] == "included" for r in retrievals)
    # 每次调用拥有自己的阶段记录与上下文
    for retrieval in retrievals:
        own_stages = [
            s for s in payload["stages"] if s.get("retrieval_id") == retrieval["retrieval_id"]
        ]
        assert own_stages
        names = {stage["name"] for stage in own_stages}
        assert {"retrieval_plan", "top_k_truncation", "context", "chunk_identity"} <= names
    assert payload["context"]["candidate_keys"] == ["doc-a#1"]
    # 默认不保存正文
    serialized = json.dumps(payload, ensure_ascii=False)
    assert "秘密正文" not in serialized
    assert "最终答案" not in serialized


@pytest.mark.asyncio
async def test_agent_parallel_same_round_calls_do_not_mix_context():
    store = _FakeVectorStore(
        docs_by_query={
            "甲": [
                Document(
                    page_content="甲正文",
                    metadata={
                        "document_id": "doc-jia",
                        "chunk_index": 0,
                        "score": 0.8,
                        "rerank_score": 0.8,
                        "score_source": "rerank",
                        "source_kind": "raw",
                        "source": "jia.md",
                    },
                )
            ],
            "乙": [
                Document(
                    page_content="乙正文",
                    metadata={
                        "document_id": "doc-yi",
                        "chunk_index": 2,
                        "score": 0.7,
                        "rerank_score": 0.7,
                        "score_source": "rerank",
                        "source_kind": "raw",
                        "source": "yi.md",
                    },
                )
            ],
        },
        delay_map={"甲": 0.02, "乙": 0.0},
    )
    service = KBRetrievalService(vector_store=store)
    tool = KBSearchTool(kb_retrieval_service=service, kb_ids=["kb-1"])
    llm = _FakeLLM(
        [
            _ns(
                tool_calls=[
                    {"name": "kb_search", "args": {"query": "甲"}},
                    {"name": "kb_search", "args": {"query": "乙"}},
                ]
            ),
            _ns(content="答案"),
        ]
    )
    orchestrator = AgentOrchestrator(llm=llm, tool_manager=_FakeToolManager([tool]))
    collector = ev.RetrievalEvidenceCollector("trace-parallel")

    token = ev.bind_collector(collector)
    try:
        with patch("src.utils.validators.kb_ids_owned", AsyncMock(return_value=True)):
            await _collect(orchestrator.run_stream("问题", kb_ids=["kb-1"], owner_id="user-a"))
    finally:
        ev.reset_collector(token)

    payload = collector.finalize()
    retrievals = payload["retrievals"]
    assert len(retrievals) == 2
    assert {r["call_id"] for r in retrievals} == {
        "agent_step1_call1",
        "agent_step1_call2",
    }
    assert {r["round"] for r in retrievals} == {1}
    assert len({r["retrieval_id"] for r in retrievals}) == 2
    by_call = {r["call_id"]: r for r in retrievals}
    assert by_call["agent_step1_call1"]["context"]["candidate_keys"] == ["doc-jia#0"]
    assert by_call["agent_step1_call2"]["context"]["candidate_keys"] == ["doc-yi#2"]
    assert by_call["agent_step1_call1"]["query_preview"] == "甲"
    assert by_call["agent_step1_call2"]["query_preview"] == "乙"


@pytest.mark.asyncio
async def test_concurrent_users_do_not_share_evidence_and_permission_denied_is_traceable():
    store = _FakeVectorStore(
        docs_by_query={
            "alice-q": [
                Document(
                    page_content="alice 的秘密正文",
                    metadata={
                        "document_id": "doc-alice",
                        "chunk_index": 1,
                        "score": 0.9,
                        "rerank_score": 0.9,
                        "score_source": "rerank",
                        "source_kind": "raw",
                        "source": "alice.md",
                    },
                )
            ],
            "bob-q": [
                Document(
                    page_content="bob 的秘密正文",
                    metadata={
                        "document_id": "doc-bob",
                        "chunk_index": 3,
                        "score": 0.8,
                        "rerank_score": 0.8,
                        "score_source": "rerank",
                        "source_kind": "raw",
                        "source": "bob.md",
                    },
                )
            ],
        },
        delay_map={"alice-q": 0.02, "bob-q": 0.01},
    )
    service = KBRetrievalService(vector_store=store)
    shared_tool = KBSearchTool(kb_retrieval_service=service, kb_ids=["kb-a", "kb-b"])

    async def worker(owner_id, query, kb_ids):
        collector = ev.RetrievalEvidenceCollector(f"trace-{owner_id}")
        token = ev.bind_collector(collector)
        try:
            result = await shared_tool.execute(
                query=query,
                kb_ids=kb_ids,
                _owner_id=owner_id,
                _evidence_context={
                    "path": "agent_kb_search",
                    "round": 1,
                    "call_id": f"{owner_id}-call1",
                },
            )
        finally:
            ev.reset_collector(token)
        return collector, result

    async def owned(kb_ids, owner_id):
        return owner_id == "alice"

    with patch("src.utils.validators.kb_ids_owned", owned):
        alice, alice_result = await worker("alice", "alice-q", ["kb-a"])
        bob, bob_result = await worker("bob", "bob-q", ["kb-b"])
        # 并发重跑一遍，覆盖交错调度
        (alice2, _alice2_result), (bob2, _bob2_result) = await asyncio.gather(
            worker("alice", "alice-q", ["kb-a"]),
            worker("bob", "bob-q", ["kb-b"]),
        )

    alice_payload = alice.finalize()
    bob_payload = bob.finalize()
    assert alice_result.success and "alice 的秘密正文" in alice_result.output
    assert not bob_result.success and bob_result.error == "无权访问所选知识库，已拒绝检索。"
    assert "_evidence_context" not in alice_result.input_arguments
    assert "_owner_id" not in alice_result.input_arguments

    assert alice_payload["trace_id"] == "trace-alice"
    assert len(alice_payload["retrievals"]) == 1
    alice_r = alice_payload["retrievals"][0]
    assert alice_r["call_id"] == "alice-call1"
    assert alice_r["permission_check"] == "passed"
    assert alice_r["status"] == "done"
    assert alice_r["kb_scope"]["kb_ids"] == ["kb-a"]
    assert alice_r["context"]["candidate_keys"] == ["doc-alice#1"]
    assert "bob 的秘密正文" not in json.dumps(alice_payload, ensure_ascii=False)

    assert bob_payload["trace_id"] == "trace-bob"
    assert len(bob_payload["retrievals"]) == 1
    bob_r = bob_payload["retrievals"][0]
    assert bob_r["permission_check"] == "failed"
    assert bob_r["status"] == "denied"
    assert bob_r["reason"] == "kb_access_denied"
    assert bob_r["kb_scope"]["kb_ids"] == ["kb-b"]
    assert bob_r["context"] is None
    assert bob_payload["stages"] == []
    assert "alice 的秘密正文" not in json.dumps(bob_payload, ensure_ascii=False)

    assert alice2.finalize()["retrievals"][0]["path"] == "agent_kb_search"
    assert bob2.finalize()["retrievals"][0]["status"] == "denied"


@pytest.mark.asyncio
async def test_disabling_evidence_keeps_kb_search_behavior_identical():
    docs = [
        Document(
            page_content="片段内容",
            metadata={
                "document_id": "d1",
                "chunk_index": 0,
                "heading_path": "H",
                "source": "a.md",
                "source_kind": "raw",
                "score": 0.9,
                "rerank_score": 0.9,
                "score_source": "rerank",
            },
        )
    ]
    store_a = _FakeVectorStore(docs_by_query={"查询": docs})
    store_b = _FakeVectorStore(docs_by_query={"查询": docs})
    tool_a = KBSearchTool(kb_retrieval_service=KBRetrievalService(vector_store=store_a))
    tool_b = KBSearchTool(kb_retrieval_service=KBRetrievalService(vector_store=store_b))

    # 关闭采集（未绑定 collector）
    assert ev.get_collector() is None
    result_off = await tool_a.execute(query="查询", kb_ids=["kb1"])

    # 开启采集：返回文本、来源与检索参数保持一致
    collector = ev.RetrievalEvidenceCollector("trace-on")
    token = ev.bind_collector(collector)
    try:
        result_on = await tool_b.execute(
            query="查询",
            kb_ids=["kb1"],
            _evidence_context={"path": "agent_kb_search", "round": 1, "call_id": "c1"},
        )
    finally:
        ev.reset_collector(token)

    assert result_off.success and result_on.success
    assert result_off.output == result_on.output
    assert result_off.sources == result_on.sources
    assert result_off.input_arguments == result_on.input_arguments
    assert store_a.calls == store_b.calls
    payload = collector.finalize()
    assert payload["retrievals"][0]["status"] == "done"
    assert payload["context"]["candidate_keys"] == ["d1#0"]
    assert "片段内容" not in json.dumps(payload, ensure_ascii=False)


@pytest.mark.asyncio
async def test_pipeline_kb_path_and_agent_tool_path_are_distinguished(monkeypatch):
    class _FakeStage(KbStageMixin):
        def __init__(self):
            self.query_rewriter = SimpleNamespace()

        def _reasoning_payload(self, *args, **kwargs):
            return json.dumps(kwargs, ensure_ascii=False)

        async def _retrieve_documents(self, question, kb_ids, **kwargs):
            return [
                Document(
                    page_content="管线命中正文",
                    metadata={
                        "document_id": "doc-pipe",
                        "chunk_index": 4,
                        "heading_path": "H > 1",
                        "rerank_score": 0.8,
                        "score": 0.8,
                        "score_source": "rerank",
                        "source_kind": "raw",
                        "source": "pipe.md",
                    },
                )
            ]

        async def _calculate_relevance(self, question, docs):
            return 0.8, True

        def _extract_source_info(self, docs):
            return (
                [d.page_content for d in docs],
                [
                    {"document_id": d.metadata["document_id"], "chunk_index": d.metadata["chunk_index"]}
                    for d in docs
                ],
            )

    monkeypatch.setattr(settings.processing, "KB_MULTI_QUERY_ENABLED", False)
    trace = TraceCollector("trace-both-paths")
    collector = ev.RetrievalEvidenceCollector("trace-both-paths")
    state = _PipelineState(
        question="原问题",
        kb_ids=["kb-pipe"],
        history=[],
        use_web_search=False,
        search_mode="simple",
        trace=trace,
        resolved_question="解析后问题",
        use_kb=True,
        user_id="user-a",
        decision=SimpleNamespace(mode=QAMode.PURE_KB),
        retrieval_evidence_collector=collector,
    )

    async def run_pipeline():
        return [event async for event in _FakeStage()._stage_kb_retrieval(state)]

    await run_pipeline()
    assert ev.get_collector() is None

    # 同一请求随后发生 Agent 工具检索（独立调用身份）
    store = _FakeVectorStore()
    tool = KBSearchTool(
        kb_retrieval_service=KBRetrievalService(vector_store=store), kb_ids=["kb-pipe"]
    )
    token = ev.bind_collector(collector)
    try:
        with patch("src.utils.validators.kb_ids_owned", AsyncMock(return_value=True)):
            await tool.execute(
                query="工具问题",
                kb_ids=["kb-pipe"],
                _owner_id="user-a",
                _evidence_context={
                    "path": "agent_kb_search",
                    "round": 2,
                    "call_id": "agent_step2_call1",
                },
            )
    finally:
        ev.reset_collector(token)

    payload = collector.finalize()
    paths = [r["path"] for r in payload["retrievals"]]
    assert paths == ["pipeline_kb", "agent_kb_search"]
    assert [r["retrieval_id"] for r in payload["retrievals"]] == ["r1", "r2"]
    assert payload["retrievals"][0]["permission_check"] == "pipeline_preauthorized"
    assert payload["retrievals"][0]["kb_scope"]["kb_ids"] == ["kb-pipe"]
    assert payload["retrievals"][1]["permission_check"] == "passed"
    assert payload["retrievals"][1]["call_id"] == "agent_step2_call1"
    pipeline_stages = [
        s for s in payload["stages"] if s.get("retrieval_id") == "r1"
    ]
    agent_stages = [
        s for s in payload["stages"] if s.get("retrieval_id") == "r2"
    ]
    assert {s["name"] for s in pipeline_stages} >= {
        "query_parse",
        "context",
        "chunk_identity",
    }
    assert {s["name"] for s in agent_stages} >= {"retrieval_plan", "context"}
    assert payload["retrievals"][0]["context"]["candidate_keys"] == ["doc-pipe#4"]
