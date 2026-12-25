"""M2-04 本地模型门禁测试（离线，不实例化真实外部客户端）。"""

from __future__ import annotations

import pytest

from src.project_assistant import model_gate
from src.project_assistant.model_gate import (
    ExternalModelBlockedError,
    LocalModelGate,
    LocalModelUnavailableError,
    ModelNotFoundError,
    NoLocalModelAvailableError,
    build_local_chat_model,
    list_local_chat_models,
    local_models_catalog,
    resolve_local_model,
)
from src.services.model_registry import (
    ModelConfig,
    ModelRegistry,
    ModelRegistryConfig,
    ProviderConfig,
    ResolvedModel,
    RouteConfig,
)


def make_registry(
    *,
    external_first: bool = False,
    include_external: bool = True,
    include_local: bool = True,
) -> ModelRegistry:
    providers = []
    models = []
    if include_local:
        providers.append(
            ProviderConfig(id="local-p", type="ollama", base_url="http://localhost:11434", external=False, enabled=True)
        )
        models.extend(
            [
                ModelConfig(
                    id="local-chat",
                    provider="local-p",
                    model="qwen-local",
                    display_name="本地聊天",
                    capabilities=["chat", "stream"],
                    user_selectable=True,
                ),
                ModelConfig(
                    id="local-embed",
                    provider="local-p",
                    model="local-embed",
                    capabilities=["embedding"],
                    embedding_dimension=1024,
                ),
            ]
        )
    if include_external:
        providers.append(
            ProviderConfig(
                id="ext-p",
                type="openai_compatible",
                base_url="https://api.example.com/v1",
                external=True,
                enabled=True,
                api_key="sk-test-not-used",
            )
        )
        models.append(
            ModelConfig(
                id="ext-chat",
                provider="ext-p",
                model="gpt-external",
                display_name="外部模型",
                capabilities=["chat", "stream"],
                user_selectable=True,
            )
        )
        models.append(
            ModelConfig(
                id="ext-embed",
                provider="ext-p",
                model="ext-embedding",
                capabilities=["embedding"],
                embedding_dimension=1024,
            )
        )
    # 必需路由 embedding/fast/answer 始终存在；无本地模型时用外部占位
    embed_primary = "local-embed" if include_local else "ext-embed"
    chat_primary = "ext-chat" if external_first or not include_local else "local-chat"
    local_fallback = ["local-chat"] if include_local and chat_primary != "local-chat" else []
    routes = {
        "embedding": RouteConfig(primary=embed_primary),
        "fast": RouteConfig(primary=chat_primary, fallbacks=local_fallback),
        "answer_direct": RouteConfig(
            primary=chat_primary,
            fallbacks=local_fallback,
            allow_external_fallback=True,
        ),
        "answer": RouteConfig(
            primary=chat_primary,
            fallbacks=local_fallback,
            allow_external_fallback=True,
        ),
    }
    return ModelRegistry(
        ModelRegistryConfig(providers=providers, models=models, routes=routes),
        source="test",
    )


def test_catalog_lists_only_local_chat_models():
    registry = make_registry()
    catalog = local_models_catalog(registry)
    assert catalog["available"] is True
    assert catalog["default_model_id"] == "local-chat"
    assert [m["id"] for m in catalog["models"]] == ["local-chat"]
    assert catalog["models"][0]["local"] is True
    assert catalog["policy"] == {"local_only": True, "external_fallback_allowed": False}
    assert "ext-chat" not in str(catalog)
    assert "sk-test" not in str(catalog)
    assert [m.model.id for m in list_local_chat_models(registry)] == ["local-chat"]


def test_catalog_when_no_local_model_reports_reason_not_exception():
    registry = make_registry(include_local=False)
    catalog = local_models_catalog(registry)
    assert catalog["available"] is False
    assert catalog["reason"] == "no_local_model"
    assert catalog["models"] == []
    assert catalog["default_model_id"] == ""
    with pytest.raises(NoLocalModelAvailableError):
        resolve_local_model(registry)


def test_explicit_external_model_is_blocked_even_if_enabled_and_selectable():
    registry = make_registry()
    with pytest.raises(ExternalModelBlockedError) as exc_info:
        resolve_local_model(registry, "ext-chat")
    assert exc_info.value.code == "external_model_blocked"
    assert exc_info.value.status_code == 403


def test_unknown_and_disabled_or_non_chat_models_rejected():
    registry = make_registry()
    with pytest.raises(ModelNotFoundError):
        resolve_local_model(registry, "missing")
    with pytest.raises(LocalModelUnavailableError):
        resolve_local_model(registry, "local-embed")
    config = registry.config.model_copy(deep=True)
    for model in config.models:
        if model.id == "local-chat":
            model.enabled = False
    disabled = ModelRegistry(config, source="test")
    with pytest.raises(LocalModelUnavailableError):
        resolve_local_model(disabled, "local-chat")


def test_default_resolution_skips_external_primary_even_with_external_fallback_allowed():
    registry = make_registry(external_first=True)
    resolved = resolve_local_model(registry)
    assert resolved.model.id == "local-chat"
    assert not resolved.provider.is_external()


def test_default_resolution_falls_back_to_first_local_when_routes_unusable():
    registry = make_registry(include_external=False)
    # 默认路由任务不可解析时，仍从本地聊天模型列表按 id 取第一个
    resolved = resolve_local_model(registry, default_tasks=("missing_task",))
    assert resolved.model.id == "local-chat"


def test_build_local_chat_model_constructs_single_local_route_without_fallbacks(monkeypatch):
    registry = make_registry(external_first=True)
    resolved = resolve_local_model(registry)
    captured = {}

    def fake_build_route(route, **kwargs):
        captured["route"] = route
        captured["kwargs"] = kwargs
        return "llm-sentinel"

    monkeypatch.setattr(model_gate, "build_route_models", fake_build_route)
    llm = build_local_chat_model(resolved)
    assert llm == "llm-sentinel"
    route = captured["route"]
    assert route.task == "project_qa"
    assert route.primary.model.id == "local-chat"
    assert route.fallbacks == []
    assert route.config.primary == "local-chat"
    assert route.config.fallbacks == []
    assert route.config.allow_external_fallback is False
    assert captured["kwargs"]["streaming"] is False
    assert captured["kwargs"]["think"] is False
    assert captured["kwargs"]["temperature"] == 0.0
    assert captured["kwargs"]["max_output_tokens"] <= 1024


def test_build_local_chat_model_rejects_external_resolved():
    external = ResolvedModel(
        model=ModelConfig(
            id="ext-chat",
            provider="ext-p",
            model="gpt-external",
            capabilities=["chat"],
        ),
        provider=ProviderConfig(
            id="ext-p",
            type="openai_compatible",
            base_url="https://api.example.com/v1",
            external=True,
        ),
        task="project_qa",
    )
    with pytest.raises(ExternalModelBlockedError):
        build_local_chat_model(external)


def test_local_model_gate_catalog_and_select_with_injected_builder():
    registry = make_registry()
    gate = LocalModelGate(registry, llm_builder=lambda resolved: f"llm:{resolved.model.id}")
    assert gate.catalog()["default_model_id"] == "local-chat"
    resolved, llm = gate.select()
    assert resolved.model.id == "local-chat"
    assert llm == "llm:local-chat"
    with pytest.raises(ExternalModelBlockedError):
        gate.select("ext-chat")
