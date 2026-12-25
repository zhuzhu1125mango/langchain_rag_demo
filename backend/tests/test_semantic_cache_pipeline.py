"""语义缓存管线集成点单元测试（P1-3）。

不启动完整 RAGChain（绕过 __init__），直接驱动插桩方法：
- _stage_semantic_cache_lookup：命中回放 / 各排除分支
- _maybe_store_semantic_cache：写入条件判断
"""

import asyncio
import json
from types import SimpleNamespace

import pytest

from src.services.decision_pipeline import DecisionResult, QAMode
from src.services.rag_chain import RAGChain, _PipelineState
from src.services.reasoning import REASONING_STEP_CACHE_HIT
from src.services.semantic_cache_service import SemanticCacheService
from src.services.trace_collector import TraceCollector


def make_chain() -> RAGChain:
    """绕过 __init__ 构造实例：插桩方法仅依赖 _reasoning_payload 静态方法。"""
    return RAGChain.__new__(RAGChain)


def make_state(**overrides) -> _PipelineState:
    """构造命中路径所需的最小管线状态（纯 KB 问答默认态）。"""
    defaults = dict(
        question="RAG 是什么？",
        kb_ids=["kb-a"],
        history=[],
        use_web_search=False,
        search_mode="simple",
        deep_thinking="off",
    )
    defaults.update(overrides)
    state = _PipelineState(**defaults)
    state.trace = TraceCollector()
    state.trace.set_basic(question=state.question, session_id=None, user_id="u1")
    state.user_id = "u1"
    state.resolved_question = "RAG 是什么？"
    state.decision = DecisionResult(
        should_use_kb=True,
        confidence=1.0,
        mode=QAMode.PURE_KB,
        strategy_results={},
        reasoning="test",
    )
    state.intent_decision = SimpleNamespace(needs_realtime=False)
    return state


def make_hit():
    from src.services.semantic_cache_service import SemanticCacheHit
    return SemanticCacheHit(
        question="什么是 RAG？",
        answer="RAG 是检索增强生成。" * 30,  # 超过 120 字符，验证切片回放
        source_texts=["来源1"],
        source_metadata=[{"document_id": "d1", "filename": "a.pdf"}],
        score=0.95,
        match_type="semantic",
    )


def patch_lookup(monkeypatch, hit=None, embedding=None):
    calls = []

    async def fake_lookup(self, user_id, kb_ids, question, model_key=""):
        calls.append({
            "user_id": user_id,
            "kb_ids": kb_ids,
            "question": question,
            "model_key": model_key,
        })
        return hit, embedding

    monkeypatch.setattr(SemanticCacheService, "lookup", fake_lookup)
    return calls


def patch_validate(monkeypatch, ok=True):
    """命中来源校验：默认放行（本文件关注回放/写入逻辑，来源有效性另有专测）。"""
    calls = []

    async def fake_validate(self, hit, user_id, kb_ids, model_key=""):
        calls.append({
            "question": hit.question,
            "user_id": user_id,
            "kb_ids": kb_ids,
            "model_key": model_key,
        })
        return ok

    monkeypatch.setattr(SemanticCacheService, "validate_hit", fake_validate)
    return calls


def patch_store(monkeypatch):
    calls = []

    async def fake_store(self, **kwargs):
        calls.append(kwargs)
        return True

    monkeypatch.setattr(SemanticCacheService, "store", fake_store)
    return calls


# ----------------------------------------------------------------------
# 查找阶段
# ----------------------------------------------------------------------
class TestLookupStage:
    async def test_hit_replays_answer_and_short_circuits(self, monkeypatch):
        chain = make_chain()
        state = make_state()
        calls = patch_lookup(monkeypatch, hit=make_hit())
        patch_validate(monkeypatch, ok=True)

        events = []
        async for ev in chain._stage_semantic_cache_lookup(state):
            events.append(ev)

        assert len(calls) == 1
        assert calls[0]["user_id"] == "u1"
        assert calls[0]["kb_ids"] == ["kb-a"]
        assert calls[0]["model_key"].startswith("m"), "lookup 必须带模型/配置隔离键"
        # 命中标记 + trace 数据
        assert state.finished is True
        assert state.semantic_cache_hit is True
        assert state.trace.data["semantic_cache_hit"]["score"] == 0.95
        # 事件序列：1 条 reasoning + N 条 chunk
        reasoning_events = [e for e in events if e[0] == "reasoning"]
        chunk_events = [e for e in events if e[0] == "chunk"]
        assert len(reasoning_events) == 1
        payload = json.loads(reasoning_events[0][1])
        assert payload["step"] == REASONING_STEP_CACHE_HIT
        assert payload["status"] == "done"
        assert "相似度" in payload["content"]
        # chunk 回放完整答案，事件结构与正常流式一致
        assert "".join(e[1] for e in chunk_events) == make_hit().answer
        assert all(e[4] == "knowledge_base" for e in chunk_events)
        assert chunk_events[0][2] == ["来源1"]
        assert state.final_answer == make_hit().answer
        assert state.answer_type == "knowledge_base"

    async def test_stale_hit_is_dropped_and_falls_through(self, monkeypatch):
        """来源已删：不得回放缓存答案，按未命中继续正常链路。"""
        chain = make_chain()
        state = make_state()
        calls = patch_lookup(monkeypatch, hit=make_hit())
        validated = patch_validate(monkeypatch, ok=False)

        events = []
        async for ev in chain._stage_semantic_cache_lookup(state):
            events.append(ev)

        assert events == [], "脏命中不能回放任何事件"
        assert state.finished is False, "丢弃后必须继续走检索，否则用户拿到空答案"
        assert state.semantic_cache_hit is False
        assert len(validated) == 1, "命中必须先校验来源"
        assert validated[0]["model_key"] == calls[0]["model_key"], "校验失效时必须带同一隔离键"

    async def test_miss_keeps_pipeline_running(self, monkeypatch):
        chain = make_chain()
        state = make_state()
        patch_lookup(monkeypatch, hit=None, embedding=[0.1, 0.2])

        events = []
        async for ev in chain._stage_semantic_cache_lookup(state):
            events.append(ev)

        assert events == []
        assert state.finished is False
        assert state.semantic_cache_embedding == [0.1, 0.2], "未命中时 embedding 应复用给写入"

    async def test_skipped_when_mode_not_pure_kb(self, monkeypatch):
        chain = make_chain()
        state = make_state()
        state.decision = DecisionResult(
            should_use_kb=False, confidence=1.0, mode=QAMode.FUNCTION_CALLING,
            strategy_results={}, reasoning="test",
        )
        calls = patch_lookup(monkeypatch)
        async for _ in chain._stage_semantic_cache_lookup(state):
            pass
        assert calls == []

    async def test_skipped_when_web_search_on(self, monkeypatch):
        chain = make_chain()
        state = make_state(use_web_search=True)
        calls = patch_lookup(monkeypatch)
        async for _ in chain._stage_semantic_cache_lookup(state):
            pass
        assert calls == []

    async def test_skipped_when_deep_thinking_on(self, monkeypatch):
        chain = make_chain()
        state = make_state(deep_thinking="on")
        calls = patch_lookup(monkeypatch)
        async for _ in chain._stage_semantic_cache_lookup(state):
            pass
        assert calls == []

    async def test_skipped_when_no_kb_selected(self, monkeypatch):
        chain = make_chain()
        state = make_state(kb_ids=[])
        calls = patch_lookup(monkeypatch)
        async for _ in chain._stage_semantic_cache_lookup(state):
            pass
        assert calls == []

    async def test_skipped_when_realtime_question(self, monkeypatch):
        chain = make_chain()
        state = make_state()
        state.intent_decision = SimpleNamespace(needs_realtime=True)
        calls = patch_lookup(monkeypatch)
        async for _ in chain._stage_semantic_cache_lookup(state):
            pass
        assert calls == []

    async def test_skipped_when_disabled(self, monkeypatch):
        monkeypatch.setattr(
            "src.services.rag_chain.settings.semantic_cache.SEMANTIC_CACHE_ENABLED", False
        )
        chain = make_chain()
        state = make_state()
        calls = patch_lookup(monkeypatch)
        async for _ in chain._stage_semantic_cache_lookup(state):
            pass
        assert calls == []


# ----------------------------------------------------------------------
# 写入条件
# ----------------------------------------------------------------------
def _route_model_id(task: str) -> str:
    from src.services.model_manager import model_manager
    resolved = model_manager.resolve_route_model(task)
    assert resolved is not None, f"测试环境缺少 {task} 路由主模型"
    return resolved.model.id


def make_storable_state(**overrides) -> _PipelineState:
    """构造满足全部写入条件的状态（真实 KB 命中答案）。"""
    state = make_state(**overrides)
    state.answer_type = "knowledge_base"
    state.final_answer = "完整答案"
    state.docs = [SimpleNamespace(page_content="chunk")]
    state.semantic_cache_embedding = [1.0, 0.0]
    # 生成完整成功，且实际服务模型与 lookup 预期（answer 路由主模型）一致
    state.generation_completed = True
    state.resolved_model_id = _route_model_id("answer")
    return state


class TestStoreConditions:
    async def test_storable_state_triggers_store(self, monkeypatch):
        chain = make_chain()
        state = make_storable_state()
        calls = patch_store(monkeypatch)

        chain._maybe_store_semantic_cache(state)
        await asyncio.sleep(0.01)

        assert len(calls) == 1
        assert calls[0]["user_id"] == "u1"
        assert calls[0]["kb_ids"] == ["kb-a"]
        assert calls[0]["answer"] == "完整答案"
        assert calls[0]["embedding"] == [1.0, 0.0]
        assert calls[0]["model_key"].startswith("m"), "写入必须带模型/配置隔离键"

    async def test_no_store_on_cache_hit(self, monkeypatch):
        chain = make_chain()
        state = make_storable_state()
        state.semantic_cache_hit = True
        calls = patch_store(monkeypatch)
        chain._maybe_store_semantic_cache(state)
        await asyncio.sleep(0.01)
        assert calls == [], "命中回放的答案不应重复写入"

    async def test_no_store_for_non_kb_answer_type(self, monkeypatch):
        chain = make_chain()
        state = make_storable_state()
        state.answer_type = "llm_direct"
        calls = patch_store(monkeypatch)
        chain._maybe_store_semantic_cache(state)
        await asyncio.sleep(0.01)
        assert calls == []

    async def test_no_store_with_web_sources(self, monkeypatch):
        chain = make_chain()
        state = make_storable_state()
        state.web_sources_for_citation = [{"title": "网页"}]
        calls = patch_store(monkeypatch)
        chain._maybe_store_semantic_cache(state)
        await asyncio.sleep(0.01)
        assert calls == []

    async def test_no_store_for_tool_mode(self, monkeypatch):
        chain = make_chain()
        state = make_storable_state()
        state.decision = DecisionResult(
            should_use_kb=True, confidence=1.0, mode=QAMode.FUNCTION_CALLING,
            strategy_results={}, reasoning="test",
        )
        calls = patch_store(monkeypatch)
        chain._maybe_store_semantic_cache(state)
        await asyncio.sleep(0.01)
        assert calls == []

    async def test_no_store_when_deep_thinking_on(self, monkeypatch):
        chain = make_chain()
        state = make_storable_state(deep_thinking="on")
        calls = patch_store(monkeypatch)
        chain._maybe_store_semantic_cache(state)
        await asyncio.sleep(0.01)
        assert calls == []

    async def test_no_store_without_docs(self, monkeypatch):
        chain = make_chain()
        state = make_storable_state()
        state.docs = []
        calls = patch_store(monkeypatch)
        chain._maybe_store_semantic_cache(state)
        await asyncio.sleep(0.01)
        assert calls == []

    async def test_no_store_when_disabled(self, monkeypatch):
        monkeypatch.setattr(
            "src.services.rag_chain.settings.semantic_cache.SEMANTIC_CACHE_ENABLED", False
        )
        chain = make_chain()
        state = make_storable_state()
        calls = patch_store(monkeypatch)
        chain._maybe_store_semantic_cache(state)
        await asyncio.sleep(0.01)
        assert calls == []

    async def test_no_store_when_generation_not_completed(self, monkeypatch):
        chain = make_chain()
        state = make_storable_state()
        state.generation_completed = False
        calls = patch_store(monkeypatch)
        chain._maybe_store_semantic_cache(state)
        await asyncio.sleep(0.01)
        assert calls == [], "未完整生成（取消/断连半截答案）不得写入缓存"

    async def test_no_store_when_generation_failed(self, monkeypatch):
        chain = make_chain()
        state = make_storable_state()
        state.generation_failed = True
        calls = patch_store(monkeypatch)
        chain._maybe_store_semantic_cache(state)
        await asyncio.sleep(0.01)
        assert calls == [], "重试耗尽/错误文本不得写入缓存"

    async def test_no_store_when_model_fallback(self, monkeypatch):
        chain = make_chain()
        state = make_storable_state()
        state.model_fallback = True
        calls = patch_store(monkeypatch)
        chain._maybe_store_semantic_cache(state)
        await asyncio.sleep(0.01)
        assert calls == [], "回落到默认模型的答案不得挂到用户所选模型缓存键下"

    async def test_no_store_when_actual_model_differs_from_expected(self, monkeypatch):
        chain = make_chain()
        state = make_storable_state()
        state.resolved_model_id = "another-model"
        calls = patch_store(monkeypatch)
        chain._maybe_store_semantic_cache(state)
        await asyncio.sleep(0.01)
        assert calls == [], "实际服务模型与预期模型不一致时宁可不写缓存"

    async def test_no_store_when_actual_model_unknown(self, monkeypatch):
        chain = make_chain()
        state = make_storable_state()
        state.resolved_model_id = None
        calls = patch_store(monkeypatch)
        chain._maybe_store_semantic_cache(state)
        await asyncio.sleep(0.01)
        assert calls == [], "无法确认实际模型时 fail-closed 不写缓存"


class TestLookupModelIsolation:
    async def test_lookup_skipped_when_model_key_unresolvable(self, monkeypatch):
        from src.services.model_manager import model_manager

        monkeypatch.setattr(model_manager, "resolve_route_model", lambda task: None)
        chain = make_chain()
        state = make_state()
        calls = patch_lookup(monkeypatch, hit=make_hit())
        events = []
        async for ev in chain._stage_semantic_cache_lookup(state):
            events.append(ev)
        assert calls == [], "解析不出预期模型时不得查缓存（防止跨模型命中）"
        assert events == []
        assert state.finished is False

    async def test_lookup_uses_user_selected_model_key(self, monkeypatch):
        from types import SimpleNamespace

        from src.services.model_manager import model_manager

        monkeypatch.setattr(
            model_manager,
            "resolve_user_model",
            lambda model_id: SimpleNamespace(model=SimpleNamespace(id="user-model")),
        )
        chain = make_chain()
        state = make_state(model_id="user-model")
        calls = patch_lookup(monkeypatch, hit=make_hit())
        patch_validate(monkeypatch, ok=True)
        async for _ in chain._stage_semantic_cache_lookup(state):
            pass
        expected = SemanticCacheService.build_model_key(
            "user-model", registry_generation=model_manager.registry_generation
        )
        assert calls[0]["model_key"] == expected


class TestRequestConfigSnapshot:
    def test_capture_records_registry_generation(self, monkeypatch):
        from src.services.model_manager import model_manager

        chain = make_chain()
        state = make_state()
        monkeypatch.setattr(type(model_manager), "registry_generation", property(lambda self: "database:abc:1"))
        chain._capture_semantic_cache_identity(state)
        assert state.semantic_cache_config_identity == "database:abc:1"

    async def test_lookup_key_uses_start_identity_not_live(self, monkeypatch):
        from src.services.model_manager import model_manager

        chain = make_chain()
        state = make_state()
        state.semantic_cache_config_identity = "database:captured:1"
        monkeypatch.setattr(type(model_manager), "registry_generation", property(lambda self: "database:live:2"))
        calls = patch_lookup(monkeypatch, hit=None)
        async for _ in chain._stage_semantic_cache_lookup(state):
            pass
        expected = SemanticCacheService.build_model_key(
            _route_model_id("answer"), registry_generation="database:captured:1"
        )
        assert calls[0]["model_key"] == expected
        assert calls[0]["model_key"] != SemanticCacheService.build_model_key(
            _route_model_id("answer"), registry_generation="database:live:2"
        )

    async def test_store_skipped_when_registry_changes_during_request(self, monkeypatch):
        from src.services.model_manager import model_manager

        chain = make_chain()
        state = make_storable_state()
        state.semantic_cache_config_identity = "database:old:1"
        monkeypatch.setattr(type(model_manager), "registry_generation", property(lambda self: "database:new:2"))
        calls = patch_store(monkeypatch)
        chain._maybe_store_semantic_cache(state)
        await asyncio.sleep(0.01)
        assert calls == [], "请求期间配置切换后不得写入缓存（新旧键都不写）"

    async def test_store_allowed_when_registry_identity_unchanged(self, monkeypatch):
        from src.services.model_manager import model_manager

        chain = make_chain()
        state = make_storable_state()
        current = model_manager.registry_generation
        state.semantic_cache_config_identity = current
        calls = patch_store(monkeypatch)
        chain._maybe_store_semantic_cache(state)
        await asyncio.sleep(0.01)
        assert len(calls) == 1


class TestRequestParamsCacheIsolation:
    async def test_request_midway_top_k_change_skips_cache_store(self, monkeypatch):
        from src.config import settings
        from src.services.semantic_cache_service import SemanticCacheService

        chain = make_chain()
        state = make_storable_state()
        state.semantic_cache_config_identity = "database:same:1"
        monkeypatch.setattr(settings.processing, "TOP_K", 3)
        state.semantic_cache_params = SemanticCacheService.collect_cache_params()
        # 请求开始后修改 TOP_K：旧请求不能把答案写进新配置的缓存键
        monkeypatch.setattr(settings.processing, "TOP_K", 7)
        calls = patch_store(monkeypatch)
        chain._maybe_store_semantic_cache(state)
        await asyncio.sleep(0.01)
        assert calls == []

    async def test_lookup_key_uses_request_start_params_not_live(self, monkeypatch):
        from src.config import settings
        from src.services.model_manager import model_manager
        from src.services.semantic_cache_service import SemanticCacheService

        chain = make_chain()
        state = make_state()
        state.semantic_cache_config_identity = "database:same:1"
        monkeypatch.setattr(settings.processing, "TOP_K", 3)
        state.semantic_cache_params = SemanticCacheService.collect_cache_params()
        monkeypatch.setattr(settings.processing, "TOP_K", 9)
        calls = patch_lookup(monkeypatch, hit=None)
        async for _ in chain._stage_semantic_cache_lookup(state):
            pass
        expected = SemanticCacheService.build_model_key(
            _route_model_id("answer"),
            registry_generation="database:same:1",
            params=state.semantic_cache_params,
        )
        live = SemanticCacheService.build_model_key(
            _route_model_id("answer"),
            registry_generation="database:same:1",
            params=SemanticCacheService.collect_cache_params(),
        )
        assert calls[0]["model_key"] == expected
        assert expected != live

    def test_ab_rerank_candidates_change_cache_key(self, monkeypatch):
        from src.config import settings
        from src.services.pipeline.state import reset_ab_config, set_ab_config
        from src.services.semantic_cache_service import SemanticCacheService

        monkeypatch.setattr(settings.processing, "KB_HYBRID_RERANK_TOP_K", 5)
        t1 = set_ab_config({"kb_hybrid_rerank_top_k": 3, "experiment_id": "e", "variant_id": "v1"})
        try:
            params3 = SemanticCacheService.collect_cache_params()
            key3 = SemanticCacheService.build_model_key(
                "local-chat", registry_generation="database:same:1", params=params3
            )
        finally:
            reset_ab_config(t1)
        t2 = set_ab_config({"kb_hybrid_rerank_top_k": 12, "experiment_id": "e", "variant_id": "v2"})
        try:
            params12 = SemanticCacheService.collect_cache_params()
            key12 = SemanticCacheService.build_model_key(
                "local-chat", registry_generation="database:same:1", params=params12
            )
        finally:
            reset_ab_config(t2)
        assert params3["rerank_top_k"] == 3
        assert params12["rerank_top_k"] == 12
        assert key3 != key12
        default_key = SemanticCacheService.build_model_key(
            "local-chat", registry_generation="database:same:1"
        )
        assert default_key not in (key3, key12)
