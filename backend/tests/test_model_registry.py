"""Provider / Model / Route registry（P1）测试。

不访问真实 Ollama/OpenAI：只验证配置解析、路由解析、能力校验、fallback 策略
与适配器构造。
"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.config import settings
from src.services import model_adapters
from src.services.model_manager import ModelManager
from src.services.model_registry import (
    ModelConfig,
    ModelRegistry,
    ModelRegistryError,
    ProviderConfig,
    ResolvedModel,
    ResolvedRoute,
    RouteConfig,
)


def _write_registry(path: Path, *, with_tools: bool = True, embedding_dimension: int = 1024) -> None:
    caps = ["chat", "stream"] + (["tools"] if with_tools else [])
    data = {
        "version": 1,
        "providers": [
            {"id": "local", "type": "ollama", "base_url": "http://127.0.0.1:11434", "external": False},
            {
                "id": "remote",
                "type": "openai_compatible",
                "base_url": "https://api.example.com/v1",
                "api_key": "dummy",
                "external": True,
            },
        ],
        "models": [
            {
                "id": "local-chat",
                "provider": "local",
                "model": "local-chat:1b",
                "capabilities": caps,
                "context_window": 4096,
            },
            {
                "id": "remote-chat",
                "provider": "remote",
                "model": "remote-chat",
                "capabilities": ["chat", "stream", "tools"],
                "context_window": 8192,
            },
            {
                "id": "local-embed",
                "provider": "local",
                "model": "local-embed",
                "capabilities": ["embedding"],
                "embedding_dimension": embedding_dimension,
            },
        ],
        "routes": {
            "answer": {"primary": "local-chat", "fallbacks": ["remote-chat"]},
            "answer_direct": {"primary": "local-chat", "fallbacks": ["remote-chat"]},
            "fast": {"primary": "local-chat"},
            "agent_decision": {"primary": "local-chat", "fallbacks": ["remote-chat"]},
            "embedding": {"primary": "local-embed"},
        },
    }
    path.write_text(json.dumps(data), encoding="utf-8")


def test_legacy_bootstrap_uses_ollama_env(monkeypatch):
    monkeypatch.setattr(settings.model, "OLLAMA_MODEL_NAME", "answer-model")
    monkeypatch.setattr(settings.model, "OLLAMA_DIRECT_MODEL_NAME", "direct-model")
    monkeypatch.setattr(settings.model, "FAST_LLM_MODEL_NAME", "fast-model")
    monkeypatch.setattr(settings.model, "EMBEDDING_MODEL_NAME", "embedding-model")
    monkeypatch.setattr(settings.model, "EMBEDDING_DIMENSION", 1024)

    registry = ModelRegistry.bootstrap_legacy()

    assert registry.get_model_name("answer") == "answer-model"
    assert registry.get_model_name("answer_direct") == "direct-model"
    assert registry.get_model_name("fast") == "fast-model"
    assert registry.get_embedding_model().model.model == "embedding-model"
    assert registry.resolve("answer").primary.provider.type == "ollama"


def test_file_registry_resolves_primary_and_fallback(tmp_path):
    path = tmp_path / "model_registry.json"
    _write_registry(path)
    registry = ModelRegistry.load(str(path))
    registry.routes["answer"].allow_external_fallback = True

    route = registry.resolve("answer")

    assert route.primary.model.id == "local-chat"
    assert route.fallbacks[0].model.id == "remote-chat"
    assert route.primary.provider.is_external() is False
    assert route.fallbacks[0].provider.is_external() is True


def test_external_fallback_requires_opt_in(tmp_path):
    path = tmp_path / "model_registry.json"
    _write_registry(path)
    registry = ModelRegistry.load(str(path))

    blocked = registry.resolve("answer")
    assert [item.model.id for item in blocked.fallbacks] == []

    registry.routes["answer"].allow_external_fallback = True
    allowed = registry.resolve("answer")
    assert [item.model.id for item in allowed.fallbacks] == ["remote-chat"]


def test_agent_decision_requires_tool_capability(tmp_path):
    path = tmp_path / "model_registry.json"
    _write_registry(path, with_tools=False)

    with pytest.raises(ModelRegistryError, match="不支持 tools"):
        ModelRegistry.load(str(path))


def test_embedding_dimension_mismatch_requires_rebuild_but_loads(tmp_path, monkeypatch):
    """P3：维度以 registry 为权威；允许保存不同维度配置，由 apply 闸门要求先重建。"""
    monkeypatch.setattr(settings.model, "EMBEDDING_DIMENSION", 1024)
    path = tmp_path / "model_registry.json"
    _write_registry(path, embedding_dimension=768)

    registry = ModelRegistry.load(str(path))

    assert registry.get_embedding_model().model.embedding_dimension == 768


@pytest.mark.asyncio
async def test_chat_model_group_falls_back_on_primary_error():
    from langchain_core.runnables import RunnableLambda

    from src.services.model_adapters import ChatModelGroup

    def boom(_):
        raise RuntimeError("primary down")

    group = ChatModelGroup([RunnableLambda(boom), RunnableLambda(lambda _: "fallback-ok")])

    assert await group.ainvoke("hello") == "fallback-ok"


def test_route_models_dedupe_same_provider_model(monkeypatch):
    provider = type(
        "P",
        (),
        {"id": "p", "type": "openai_compatible", "base_url": "http://localhost:1/v1", "is_external": lambda self: False},
    )()
    model = type(
        "M",
        (),
        {"id": "m", "model": "same", "capabilities": ["chat"], "has": lambda self, cap: cap in self.capabilities},
    )()
    primary = ResolvedModel(model=model, provider=provider, task="answer")
    route = ResolvedRoute(
        task="answer",
        primary=primary,
        fallbacks=[ResolvedModel(model=model, provider=provider, task="answer", fallback=True)],
        config=RouteConfig(primary="m"),
    )

    calls = []

    def fake_build(item, **kwargs):
        calls.append(item.model.id)
        return object()

    monkeypatch.setattr(model_adapters, "build_chat_model", fake_build)
    model_adapters.build_route_models(route, streaming=False, think=None)

    assert calls == ["m"]


def test_openai_adapter_builds_with_key():
    provider = ProviderConfig(
        id="remote",
        type="openai_compatible",
        base_url="https://api.example.com/v1",
        api_key="dummy",
        external=True,
    )
    model = ModelConfig(
        id="remote-chat",
        provider="remote",
        model="gpt-4.1-mini",
        capabilities=["chat", "stream", "tools"],
        max_output_tokens=128,
    )
    llm = model_adapters.build_chat_model(
        ResolvedModel(model=model, provider=provider, task="answer"),
        streaming=True,
        think=False,
    )

    assert llm.model_name == "gpt-4.1-mini"
    assert llm.openai_api_base == "https://api.example.com/v1"


def test_openai_adapter_requires_key():
    provider = type(
        "P",
        (),
        {
            "id": "remote",
            "type": "openai_compatible",
            "base_url": "https://api.example.com/v1",
            "api_key": None,
            "api_key_env": None,
            "api_key_required": True,
            "headers": {},
            "timeout_s": 30,
            "resolved_api_key": lambda self: None,
        },
    )()
    model = type(
        "M",
        (),
        {
            "id": "m",
            "model": "remote-chat",
            "capabilities": ["chat"],
            "has": lambda self, cap: cap in self.capabilities,
            "temperature": None,
            "max_output_tokens": 0,
        },
    )()
    resolved = ResolvedModel(model=model, provider=provider, task="answer")

    with pytest.raises(ModelRegistryError, match="API Key"):
        model_adapters.build_chat_model(resolved, streaming=False, think=False)


def test_startup_validation_accepts_registry_without_ollama_env(tmp_path, monkeypatch):
    """有 registry 文件时，启动校验不应再强制 OLLAMA_* 三项。"""
    path = tmp_path / "model_registry.json"
    _write_registry(path)
    monkeypatch.setattr(settings.model, "MODEL_REGISTRY_FILE", str(path))
    monkeypatch.setattr(settings.model, "OLLAMA_MODEL_NAME", None)
    monkeypatch.setattr(settings.model, "FAST_LLM_MODEL_NAME", None)
    monkeypatch.setattr(settings.model, "EMBEDDING_MODEL_NAME", None)

    from src.main import _validate_model_config

    asyncio.run(_validate_model_config())


def test_model_manager_reloads_registry_file(tmp_path, monkeypatch):
    path = tmp_path / "model_registry.json"
    _write_registry(path)
    monkeypatch.setattr(settings.model, "MODEL_REGISTRY_FILE", str(path))
    manager = ModelManager()

    assert asyncio.run(manager.get_model_for_task("answer")) == "local-chat:1b"

    data = json.loads(path.read_text(encoding="utf-8"))
    data["models"][0]["model"] = "local-chat:2b"
    path.write_text(json.dumps(data), encoding="utf-8")
    manager.reload_registry()

    assert asyncio.run(manager.get_model_for_task("answer")) == "local-chat:2b"


def test_embedding_cache_reloads_when_provider_address_or_key_changes(tmp_path, monkeypatch):
    path = tmp_path / "model_registry.json"
    _write_registry(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    provider = next(item for item in data["providers"] if item["id"] == "local")
    provider["base_url"] = "http://host.docker.internal:11434"
    provider["api_key"] = "key-a"
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(settings.model, "MODEL_REGISTRY_FILE", str(path))
    built = []

    def _fake_build(resolved):
        built.append(
            {
                "base_url": resolved.provider.base_url,
                "api_key": resolved.provider.resolved_api_key(),
                "model": resolved.model.model,
            }
        )
        return object()

    monkeypatch.setattr("src.services.model_manager.build_embeddings", _fake_build)
    manager = ModelManager()

    first = manager.get_embeddings()
    key1 = manager.embedding_model_key
    assert built == [
        {
            "base_url": "http://host.docker.internal:11434",
            "api_key": "key-a",
            "model": "local-embed",
        }
    ]
    assert manager.get_embeddings() is first
    assert len(built) == 1

    # 同一模型/路由，仅 provider 地址变化：缓存键变化并重建实例
    provider["base_url"] = "http://127.0.0.1:11434"
    path.write_text(json.dumps(data), encoding="utf-8")
    manager.reload_registry()
    second = manager.get_embeddings()
    key2 = manager.embedding_model_key
    assert key1 != key2
    assert second is not first
    assert built[-1]["base_url"] == "http://127.0.0.1:11434"
    assert len(built) == 2

    # 仅 API Key 变化也必须重载实例
    provider["api_key"] = "key-b"
    path.write_text(json.dumps(data), encoding="utf-8")
    manager.reload_registry()
    third = manager.get_embeddings()
    assert third is not second
    assert built[-1]["api_key"] == "key-b"
    assert manager.embedding_model_key != key2


def test_disabled_primary_model_is_rejected_and_fallbacks_skip_disabled(tmp_path):
    path = tmp_path / "model_registry.json"
    _write_registry(path)
    registry = ModelRegistry.load(str(path))
    registry.routes["answer"].allow_external_fallback = True

    registry.models["local-chat"].enabled = False
    with pytest.raises(ModelRegistryError, match="主模型已停用"):
        registry.resolve("answer")
    assert "local-chat" not in registry.enabled_model_ids()

    # 主模型启用、fallback 停用：fallback 必须被跳过而不是尝试调用
    registry.models["local-chat"].enabled = True
    registry.models["remote-chat"].enabled = False
    route = registry.resolve("answer")
    assert [item.model.id for item in route.fallbacks] == []


def test_disabled_embedding_model_is_rejected(tmp_path):
    path = tmp_path / "model_registry.json"
    _write_registry(path)
    registry = ModelRegistry.load(str(path))
    registry.models["local-embed"].enabled = False

    with pytest.raises(ModelRegistryError, match="embedding route 主模型已停用"):
        registry.get_embedding_model()
    assert registry.enabled_model_ids() == ["local-chat", "remote-chat"]


def test_user_selected_local_model_does_not_fallback_to_external_without_opt_in(
    tmp_path, monkeypatch
):
    """用户选本地模型：route 主模型是外部时，未允许数据出域也不得把问题兜到外部。"""
    from src.services import model_manager as mm_module
    from src.services.model_manager import ModelManager

    data = {
        "version": 1,
        "providers": [
            {"id": "local", "type": "ollama", "base_url": "http://127.0.0.1:11434", "external": False},
            {
                "id": "remote",
                "type": "openai_compatible",
                "base_url": "https://api.example.com/v1",
                "api_key": "dummy",
                "external": True,
            },
        ],
        "models": [
            {
                "id": "local-a",
                "provider": "local",
                "model": "local-a",
                "capabilities": ["chat", "stream"],
                "user_selectable": True,
            },
            {
                "id": "local-b",
                "provider": "local",
                "model": "local-b",
                "capabilities": ["chat", "stream", "tools"],
            },
            {
                "id": "remote-chat",
                "provider": "remote",
                "model": "remote-chat",
                "capabilities": ["chat", "stream", "tools"],
            },
            {
                "id": "local-embed",
                "provider": "local",
                "model": "local-embed",
                "capabilities": ["embedding"],
                "embedding_dimension": 1024,
            },
        ],
        "routes": {
            "answer": {
                "primary": "remote-chat",
                "fallbacks": ["local-b"],
                "allow_external_fallback": False,
            },
            "answer_direct": {
                "primary": "remote-chat",
                "fallbacks": ["local-b"],
                "allow_external_fallback": False,
            },
            "agent_decision": {"primary": "local-b", "fallbacks": []},
            "fast": {"primary": "local-b", "fallbacks": []},
            "embedding": {
                "primary": "local-embed",
                "fallbacks": [],
            },
        },
    }
    path = tmp_path / "model_registry.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    registry = ModelRegistry.load(str(path))

    manager = ModelManager()
    monkeypatch.setattr(manager, "_get_registry", lambda: registry)
    captured = {}
    monkeypatch.setattr(
        mm_module, "build_route_models", lambda route, **kwargs: captured.setdefault("route", route)
    )

    manager.build_user_model_group("local-a", task="answer", think=False)

    route = captured["route"]
    assert route.primary.model.id == "local-a"
    fallback_ids = [item.model.id for item in route.fallbacks]
    assert "remote-chat" not in fallback_ids, "未允许 external fallback 时不得兜底到外部 Provider"
    assert "local-b" in fallback_ids, "同档位的本地模型仍应可作为兜底"


def test_apply_registry_config_rejects_disabled_primary_and_keeps_previous(tmp_path):
    path = tmp_path / "model_registry.json"
    _write_registry(path)
    valid = ModelRegistry.load(str(path)).config

    manager = ModelManager()
    applied = manager.apply_registry_config(valid, source="database")
    previous = manager.registry
    assert applied.resolve("answer").primary.model.id == "local-chat"

    # 应用将 answer 路由主模型停用的配置：必须在替换前失败，旧配置保持可用
    bad = valid.model_copy(deep=True)
    for model in bad.models:
        if model.id == "local-chat":
            model.enabled = False
    with pytest.raises(ModelRegistryError, match="主模型已停用"):
        manager.apply_registry_config(bad, source="database")
    assert manager.registry is previous
    assert manager.resolve_route_model("answer").model.id == "local-chat"

    # 停用主模型所属 Provider 同样在应用前被拒绝
    bad_provider = valid.model_copy(deep=True)
    for provider in bad_provider.providers:
        if provider.id == "local":
            provider.enabled = False
    with pytest.raises(ModelRegistryError, match="主.*provider 已停用|主 provider 已停用"):
        manager.apply_registry_config(bad_provider, source="database")
    assert manager.registry is previous

    # 换到另一可用主模型则允许应用
    moved = valid.model_copy(deep=True)
    for route in moved.routes.values():
        pass
    fast_fallbacks = moved.routes["answer"].fallbacks
    swapped = moved.model_copy(deep=True)
    # 让 local-chat 仍可用，但 answer 主模型改为 remote-chat 并允许外部（仅验证应用可通过）
    swapped.routes["answer"].primary = "remote-chat"
    swapped.routes["answer"].allow_external_fallback = True
    manager.apply_registry_config(swapped, source="database")
    assert manager.resolve_route_model("answer").model.id == "remote-chat"
    assert fast_fallbacks is not None


def test_registry_generation_is_cross_process_stable(tmp_path):
    path = tmp_path / "model_registry.json"
    _write_registry(path)
    base = ModelRegistry.load(str(path)).config

    m1 = ModelManager()
    m2 = ModelManager()
    m1.apply_registry_config(base, source="database")
    m2.apply_registry_config(base.model_copy(deep=True), source="database")
    assert m1.registry_generation == m2.registry_generation

    changed = base.model_copy(deep=True)
    for model in changed.models:
        if model.id == "local-chat":
            model.model = "local-chat:different-model"
    m3 = ModelManager()
    m3.apply_registry_config(changed, source="database")
    assert m3.registry_generation != m1.registry_generation


def test_cache_model_key_changes_with_subquery_rerank_switch(monkeypatch):
    from src.services.semantic_cache_service import SemanticCacheService

    monkeypatch.setattr(settings.processing, "KB_MULTI_QUERY_RERANK_MAX_SUBQUERY", False)
    off = SemanticCacheService.build_model_key("local-chat", registry_generation="database:abc:1")
    monkeypatch.setattr(settings.processing, "KB_MULTI_QUERY_RERANK_MAX_SUBQUERY", True)
    on = SemanticCacheService.build_model_key("local-chat", registry_generation="database:abc:1")
    assert off != on


def test_api_key_rotation_refreshes_client_generation_but_not_cache_identity(tmp_path, monkeypatch):
    path = tmp_path / "model_registry.json"
    _write_registry(path)
    base = ModelRegistry.load(str(path)).config
    rotated = base.model_copy(deep=True)
    for provider in rotated.providers:
        if provider.id == "remote":
            provider.api_key = "rotated-key-xyz"

    m1 = ModelManager()
    m2 = ModelManager()
    m1.apply_registry_config(base, source="database")
    m2.apply_registry_config(rotated, source="database")

    # 密钥轮换：缓存身份不变（答案语义未变），客户端刷新代次必须变化
    assert m2.registry_generation == m1.registry_generation
    assert m2.client_generation != m1.client_generation
    assert "rotated-key-xyz" not in m2.client_generation

    # 真实 _refresh_models_if_needed：检测到 client_generation 变化后重建客户端
    import src.services.rag_chain as rag_chain_module
    from src.services.rag_chain import RAGChain

    calls = []

    async def fake_get_chat_llm(task, **kwargs):
        calls.append(task)
        return SimpleNamespace(labels=[])

    m2.get_chat_llm = fake_get_chat_llm
    monkeypatch.setattr(rag_chain_module, "model_manager", m2)

    chain = RAGChain(vector_store=None, strategy_manager=None)
    chain._model_generation = m1.client_generation
    asyncio.run(chain._refresh_models_if_needed())

    assert {"answer", "answer_direct", "fast", "agent_decision"}.issubset(set(calls))
    assert chain._model_generation == m2.client_generation
    calls.clear()
    asyncio.run(chain._refresh_models_if_needed())
    assert calls == [], "代次未变时不应重复重建客户端"
