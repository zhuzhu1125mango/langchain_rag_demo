"""模型 Provider / Model / Route 注册表（P1）。

配置来源优先级：
1. ``MODEL_REGISTRY_FILE`` 指定的 JSON 文件
2. 默认 ``backend/data/model_registry.json``（存在时）
3. 以上都不存在 → 从现有 ``OLLAMA_*`` 环境变量自动生成 legacy registry

业务层只通过 ModelManager 获取模型；不要在各服务里直接依赖 ChatOllama。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.config import BASE_DIR, settings

logger = logging.getLogger("rag_system")

BACKEND_ROOT = os.path.dirname(BASE_DIR)
DEFAULT_REGISTRY_PATH = os.path.join(BACKEND_ROOT, "data", "model_registry.json")

SUPPORTED_PROVIDER_TYPES = {"ollama", "openai_compatible"}
SUPPORTED_CAPABILITIES = {"chat", "stream", "tools", "reasoning", "vision", "embedding", "rerank"}
TOOL_REQUIRED_TASKS = {"agent_decision"}
ALL_CHAT_TASKS = {
    "answer",
    "answer_direct",
    "fast",
    "intent_router",
    "title_generation",
    "query_rewrite",
    "verifier",
    "agent_decision",
    "wiki_compile",
    "doc_analyze",
}


class ModelRegistryError(RuntimeError):
    """模型注册表配置错误。"""


def _normalize_ollama_base_url(host: Optional[str]) -> Optional[str]:
    """把 OLLAMA_HOST（host / host:port / URL）规范成 ChatOllama 可用的 URL。"""
    if not host:
        return None
    host = host.strip().rstrip("/")
    if host.startswith(("http://", "https://")):
        return host
    if re.match(r"^[^/:]+:\d+$", host):
        return f"http://{host}"
    return f"http://{host}:11434"


class ProviderConfig(BaseModel):
    """模型服务连接。"""

    model_config = ConfigDict(extra="ignore")

    id: str
    type: str = "ollama"
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    api_key_env: Optional[str] = None
    api_key_required: bool = True
    headers: Dict[str, str] = Field(default_factory=dict)
    timeout_s: float = 60.0
    enabled: bool = True
    external: Optional[bool] = None

    def is_external(self) -> bool:
        if self.external is not None:
            return self.external
        return self.type != "ollama"

    def resolved_api_key(self) -> Optional[str]:
        if self.api_key:
            return self.api_key
        if self.api_key_env:
            return os.getenv(self.api_key_env)
        return None


class ModelConfig(BaseModel):
    """Provider 下的具体模型。"""

    model_config = ConfigDict(extra="ignore")

    id: str
    provider: str
    model: str
    display_name: str = ""
    capabilities: List[str] = Field(default_factory=lambda: ["chat", "stream"])
    # 是否出现在「用户可选模型」目录里。False 的模型只能由路由间接使用。
    user_selectable: bool = False
    # 管理员停用开关。停用后仍在配置里（可随时重新启用），但路由/目录/用户选模
    # 都必须视为不可用；此前 _model_config 丢掉了这个字段，停用只是界面上的假象。
    enabled: bool = True
    # 思考能否用协议关掉：auto（按 provider 协议推断）/ switchable / always_on。
    # 与 capabilities 里的 reasoning 是两件事：会思考 ≠ 关得掉思考。
    reasoning_control: str = "auto"
    context_window: int = 0
    max_output_tokens: int = 0
    embedding_dimension: int = 0
    temperature: Optional[float] = None
    # 成本估算单价（每 1K tokens）；未配置时成本记为未知
    input_cost_per_1k: Optional[float] = None
    output_cost_per_1k: Optional[float] = None
    price_currency: str = "USD"

    def has(self, capability: str) -> bool:
        return capability in self.capabilities

    def is_available(self, provider: "ProviderConfig") -> bool:
        """模型可被实际调用：Provider 与模型自身都处于启用状态。"""
        return bool(provider.enabled and self.enabled)


class RouteConfig(BaseModel):
    """任务到模型的映射。"""

    model_config = ConfigDict(extra="ignore")

    primary: str
    fallbacks: List[str] = Field(default_factory=list)
    reasoning: str = "auto"  # native | prompt | disabled | auto
    temperature: Optional[float] = None
    max_output_tokens: Optional[int] = None
    timeout_s: Optional[float] = None
    allow_external_fallback: bool = False


class ModelRegistryConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    version: int = 1
    providers: List[ProviderConfig] = Field(default_factory=list)
    models: List[ModelConfig] = Field(default_factory=list)
    routes: Dict[str, RouteConfig] = Field(default_factory=dict)


@dataclass(frozen=True)
class ResolvedModel:
    model: ModelConfig
    provider: ProviderConfig
    task: str
    fallback: bool = False


# 思考可控性的三种取值（`resolve_thinking_control` 返回其中之一）
THINKING_OFF = "off"                # 模型不会思考
THINKING_SWITCHABLE = "switchable"  # 能通过协议参数关掉
THINKING_ALWAYS_ON = "always_on"    # 会思考但关不掉


def resolve_thinking_control(model: ModelConfig, provider: ProviderConfig) -> str:
    """这个模型的思考能不能被关掉。

    三种事实要分开，混在一起就会在界面上骗人：
    - `capabilities` 里没有 `reasoning` → 模型压根不会思考（off）
    - 有 `reasoning` 且协议能关 → switchable
    - 有 `reasoning` 但关不掉 → always_on（LM Studio 上的 qwen3 就是这种：
      发 `reasoning_effort` / `chat_template_kwargs.enable_thinking` /
      `enable_thinking` / `think` 都照样思考）

    `auto` 的推断刻意保守：只有 Ollama 的 `think` 是明确协议，才判可关；
    `openai_compatible` 那边关思考的参数五花八门，而且很多端点会把不认识的字段
    静默丢掉、照样思考——猜错的代价是「开关点了没反应」，比没有开关更糟。
    所以默认 always_on，管理员确认端点真的照做后再改成 switchable。
    """
    if not model.has("reasoning"):
        return THINKING_OFF
    declared = (model.reasoning_control or "auto").strip().lower()
    if declared in (THINKING_SWITCHABLE, THINKING_ALWAYS_ON):
        return declared
    if provider.type == "ollama":
        return THINKING_SWITCHABLE
    return THINKING_ALWAYS_ON


@dataclass
class ResolvedRoute:
    task: str
    primary: ResolvedModel
    fallbacks: List[ResolvedModel] = field(default_factory=list)
    config: Optional[RouteConfig] = None
    source: str = "legacy"


class ModelRegistry:
    """已校验的注册表快照。"""

    def __init__(self, config: ModelRegistryConfig, source: str):
        self.config = config
        self.source = source
        self.providers: Dict[str, ProviderConfig] = {p.id: p for p in config.providers}
        self.models: Dict[str, ModelConfig] = {m.id: m for m in config.models}
        self.routes: Dict[str, RouteConfig] = dict(config.routes)
        self._validate()

    @classmethod
    def load(cls, path: Optional[str] = None) -> "ModelRegistry":
        registry_path = Path(path or settings.model.MODEL_REGISTRY_FILE or DEFAULT_REGISTRY_PATH)
        if not registry_path.is_absolute():
            registry_path = Path(BACKEND_ROOT) / registry_path
        if not registry_path.exists():
            logger.info("模型注册文件不存在，使用 OLLAMA_* legacy 配置: %s", registry_path)
            return cls.bootstrap_legacy(source="legacy-env")

        try:
            raw = json.loads(registry_path.read_text(encoding="utf-8"))
            config = ModelRegistryConfig.model_validate(raw)
        except (OSError, json.JSONDecodeError, ValidationError) as exc:
            raise ModelRegistryError(f"模型注册文件解析失败: {registry_path}: {exc}") from exc
        return cls(config, source=str(registry_path))

    @classmethod
    def bootstrap_legacy(cls, source: str = "legacy-env") -> "ModelRegistry":
        answer = settings.model.OLLAMA_MODEL_NAME or ""
        direct = settings.model.OLLAMA_DIRECT_MODEL_NAME or answer
        fast = settings.model.FAST_LLM_MODEL_NAME or direct
        embedding = settings.model.EMBEDDING_MODEL_NAME or ""
        reasoning_caps = ["reasoning"] if settings.model.OLLAMA_SUPPORTS_THINKING else []

        providers = [
            ProviderConfig(
                id="legacy-ollama",
                type="ollama",
                base_url=_normalize_ollama_base_url(settings.model.OLLAMA_HOST),
                api_key_required=False,
                external=False,
            )
        ]
        models = [
            ModelConfig(
                id="legacy-answer",
                provider="legacy-ollama",
                model=answer,
                display_name="本地推理模型",
                capabilities=["chat", "stream", "tools", *reasoning_caps],
                context_window=settings.model.OLLAMA_NUM_CTX,
            ),
            ModelConfig(
                id="legacy-direct",
                provider="legacy-ollama",
                model=direct,
                display_name="本地直答模型",
                capabilities=["chat", "stream", "tools"],
                context_window=settings.model.OLLAMA_NUM_CTX,
            ),
            ModelConfig(
                id="legacy-fast",
                provider="legacy-ollama",
                model=fast,
                display_name="本地轻量模型",
                capabilities=["chat", "stream", "tools"],
                context_window=settings.model.OLLAMA_NUM_CTX,
            ),
            ModelConfig(
                id="legacy-embedding",
                provider="legacy-ollama",
                model=embedding,
                display_name="本地向量模型",
                capabilities=["embedding"],
                embedding_dimension=settings.model.EMBEDDING_DIMENSION,
            ),
        ]

        title_model = settings.title_generation.TITLE_GENERATION_MODEL
        intent_model = settings.intent_router.INTENT_ROUTER_LLM_MODEL
        rewrite_model = settings.search.QUERY_REWRITE_MODEL
        wiki_model = settings.wiki_compile.WIKI_COMPILE_MODEL or None

        # 兼容旧的单任务模型覆盖：仍作为 Ollama 模型加入 legacy 路由
        extra_models: List[ModelConfig] = []
        route_overrides: Dict[str, str] = {}
        for task, name in (
            ("title_generation", title_model),
            ("intent_router", intent_model),
            ("query_rewrite", rewrite_model),
            ("wiki_compile", wiki_model),
        ):
            if name and name not in {m.model for m in models}:
                model_id = f"legacy-{task}"
                extra_models.append(
                    ModelConfig(
                        id=model_id,
                        provider="legacy-ollama",
                        model=name,
                        display_name="本地任务模型",
                        capabilities=["chat", "stream"],
                        context_window=settings.model.OLLAMA_NUM_CTX,
                    )
                )
                route_overrides[task] = model_id

        models.extend(extra_models)

        # P3：可选 rerank 路由（仅当 env 配置了 Ollama 托管的 reranker 模型）
        rerank_model = settings.processing.KB_RERANK_MODEL
        if (
            settings.processing.KB_RERANK_ENABLED
            and rerank_model
            and (settings.processing.KB_RERANK_PROVIDER or "").lower() == "ollama"
        ):
            models.append(
                ModelConfig(
                    id="legacy-rerank",
                    provider="legacy-ollama",
                    model=rerank_model,
                    display_name="本地重排序模型",
                    capabilities=["rerank"],
                )
            )

        routes: Dict[str, RouteConfig] = {
            "answer": RouteConfig(primary="legacy-answer", fallbacks=["legacy-fast"]),
            "answer_direct": RouteConfig(primary="legacy-direct", fallbacks=["legacy-fast"]),
            "fast": RouteConfig(primary="legacy-fast", fallbacks=["legacy-direct", "legacy-answer"]),
            "intent_router": RouteConfig(primary=route_overrides.get("intent_router", "legacy-fast")),
            "title_generation": RouteConfig(primary=route_overrides.get("title_generation", "legacy-fast")),
            "query_rewrite": RouteConfig(primary=route_overrides.get("query_rewrite", "legacy-fast")),
            "verifier": RouteConfig(primary="legacy-fast"),
            "agent_decision": RouteConfig(primary="legacy-fast", fallbacks=["legacy-answer"]),
            "wiki_compile": RouteConfig(primary=route_overrides.get("wiki_compile", "legacy-fast")),
            "doc_analyze": RouteConfig(primary="legacy-fast"),
            "embedding": RouteConfig(primary="legacy-embedding"),
        }
        if any(model.id == "legacy-rerank" for model in models):
            routes["rerank"] = RouteConfig(primary="legacy-rerank")
        return cls(ModelRegistryConfig(providers=providers, models=models, routes=routes), source=source)

    def _validate(self) -> None:
        if not self.providers:
            raise ModelRegistryError("模型注册表缺少 providers")
        if not self.models:
            raise ModelRegistryError("模型注册表缺少 models")

        provider_ids = [p.id for p in self.config.providers]
        model_ids = [m.id for m in self.config.models]
        if len(provider_ids) != len(set(provider_ids)):
            raise ModelRegistryError("providers.id 不能重复")
        if len(model_ids) != len(set(model_ids)):
            raise ModelRegistryError("models.id 不能重复")

        for provider in self.config.providers:
            if provider.type not in SUPPORTED_PROVIDER_TYPES:
                raise ModelRegistryError(f"不支持的 provider.type: {provider.type}")
            if provider.type != "ollama" and not provider.base_url:
                raise ModelRegistryError(f"provider {provider.id} 缺少 base_url")
            if provider.api_key:
                logger.debug(
                    "provider %s 使用运行时注入的 api_key（DB 解密 / 本地开发）",
                    provider.id,
                )

        missing_routes = {"answer", "fast", "embedding"} - set(self.routes)
        if missing_routes:
            raise ModelRegistryError(f"模型注册表缺少必需路由: {sorted(missing_routes)}")

        for model in self.config.models:
            provider = self.providers.get(model.provider)
            if provider is None:
                raise ModelRegistryError(f"model {model.id} 引用了不存在的 provider: {model.provider}")
            unknown_caps = set(model.capabilities) - SUPPORTED_CAPABILITIES
            if unknown_caps:
                raise ModelRegistryError(f"model {model.id} 含未知能力: {sorted(unknown_caps)}")
            if model.has("embedding"):
                dimension = model.embedding_dimension or settings.model.EMBEDDING_DIMENSION
                if dimension <= 0:
                    raise ModelRegistryError(f"embedding 模型 {model.id} 必须声明正整数维度")
                if dimension != settings.model.EMBEDDING_DIMENSION:
                    # P3：维度以 registry 为权威；变更需先重建索引，由 apply 闸门拦截，
                    # 这里不再直接拒绝，否则无法在管理页保存目标配置并触发迁移。
                    logger.warning(
                        "embedding 模型 %s 维度 %d 与当前 EMBEDDING_DIMENSION=%d 不一致，"
                        "应用配置前需重建 Milvus 索引",
                        model.id,
                        dimension,
                        settings.model.EMBEDDING_DIMENSION,
                    )
            for price_field in ("input_cost_per_1k", "output_cost_per_1k"):
                price = getattr(model, price_field)
                if price is not None and price < 0:
                    raise ModelRegistryError(f"model {model.id} 的 {price_field} 不能为负数")

        embedding_route = self.routes["embedding"]
        embedding_model = self.models.get(embedding_route.primary)
        if embedding_model is None or not embedding_model.has("embedding"):
            raise ModelRegistryError(f"embedding route 主模型必须声明 embedding: {embedding_route.primary}")

        for task, route in self.config.routes.items():
            if route.primary not in self.models:
                raise ModelRegistryError(f"route {task} 的 primary 不存在: {route.primary}")
            for fallback in route.fallbacks:
                if fallback not in self.models:
                    raise ModelRegistryError(f"route {task} 的 fallback 不存在: {fallback}")
            primary = self.models[route.primary]
            if task in TOOL_REQUIRED_TASKS and not primary.has("tools"):
                raise ModelRegistryError(f"route {task} 的主模型不支持 tools: {route.primary}")
            if route.reasoning == "native" and not primary.has("reasoning"):
                logger.warning("route %s 声明 native reasoning，但主模型未声明 reasoning", task)

    def get_model(self, model_id: str) -> ResolvedModel:
        model = self.models.get(model_id)
        if model is None:
            raise ModelRegistryError(f"模型不存在: {model_id}")
        provider = self.providers.get(model.provider)
        if provider is None:
            raise ModelRegistryError(f"模型 {model_id} 的 provider 不存在: {model.provider}")
        return ResolvedModel(model=model, provider=provider, task="")

    def resolve(self, task: str, *, require_tools: Optional[bool] = None) -> ResolvedRoute:
        route = self.routes.get(task)
        if route is None and task in ALL_CHAT_TASKS:
            route = self.routes.get("fast")
        if route is None:
            raise ModelRegistryError(f"未配置模型路由: {task}")

        primary = self.get_model(route.primary)
        if not primary.provider.enabled:
            raise ModelRegistryError(f"route {task} 的主 provider 已停用: {primary.provider.id}")
        if not primary.model.enabled:
            raise ModelRegistryError(f"route {task} 的主模型已停用: {primary.model.id}")

        needs_tools = task in TOOL_REQUIRED_TASKS if require_tools is None else require_tools
        fallbacks: List[ResolvedModel] = []
        for model_id in route.fallbacks:
            candidate = self.get_model(model_id)
            if not candidate.provider.enabled or not candidate.model.enabled:
                continue
            if needs_tools and not candidate.model.has("tools"):
                logger.warning("route %s 跳过不支持 tools 的 fallback: %s", task, model_id)
                continue
            if (
                not route.allow_external_fallback
                and not primary.provider.is_external()
                and candidate.provider.is_external()
            ):
                logger.warning("route %s 跳过外部 fallback（未允许数据出域）: %s", task, model_id)
                continue
            fallbacks.append(candidate)

        return ResolvedRoute(
            task=task,
            primary=ResolvedModel(primary.model, primary.provider, task),
            fallbacks=[ResolvedModel(f.model, f.provider, task, fallback=True) for f in fallbacks],
            config=route,
            source=self.source,
        )

    def get_model_name(self, task: str) -> Optional[str]:
        route = self.routes.get(task)
        if route is None:
            return None
        model = self.models.get(route.primary)
        return model.model if model else None

    def _fingerprint_payload(self, *, include_connection_secrets: bool) -> dict:
        providers = []
        for provider in sorted(self.config.providers, key=lambda p: p.id):
            entry = {
                "id": provider.id,
                "type": provider.type,
                "base_url": provider.base_url,
                "api_key_env": provider.api_key_env,
                "api_key_required": bool(provider.api_key_required),
                "enabled": bool(provider.enabled),
                "external": provider.external,
                "timeout_s": provider.timeout_s,
            }
            if include_connection_secrets:
                # 只写入摘要，明文/哈希原值都不进入指纹输出或日志；
                # 用于「轮换 API Key / headers 后必须重建客户端」的判断。
                resolved = provider.resolved_api_key() or ""
                entry["api_key_digest"] = (
                    hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:16]
                    if resolved
                    else ""
                )
                headers_raw = json.dumps(
                    provider.headers or {}, ensure_ascii=False, sort_keys=True
                )
                entry["headers_digest"] = hashlib.sha256(
                    headers_raw.encode("utf-8")
                ).hexdigest()[:16]
                entry["verify_ssl"] = bool(getattr(provider, "verify_ssl", True))
            providers.append(entry)
        models = []
        for model in sorted(self.config.models, key=lambda m: m.id):
            data = model.model_dump()
            data["capabilities"] = sorted(data.get("capabilities") or [])
            data.pop("provider", None)
            data["provider"] = model.provider
            models.append(data)
        routes = {
            task: route.model_dump()
            for task, route in sorted(self.config.routes.items())
        }
        return {
            "version": self.config.version,
            "providers": providers,
            "models": models,
            "routes": routes,
        }

    def config_fingerprint(self) -> str:
        """可持久化的配置指纹（用于缓存隔离，不依赖进程内 revision）。

        只纳入影响答案/路由/模型身份的字段，排除 provider 明文 api_key 与
        headers；列表按 id 排序，capabilities 排序，保证同一份 DB 配置在服务
        重启或不同进程得到相同指纹。API Key 轮换不改变答案语义，因此不使缓存失效。
        """
        payload = self._fingerprint_payload(include_connection_secrets=False)
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def client_fingerprint(self) -> str:
        """模型客户端连接指纹：包含 API Key/headers 摘要，密钥轮换时必须重建客户端。

        输出仍是不可逆摘要，可安全用于内部代次比较，不进入报告/日志。
        """
        payload = self._fingerprint_payload(include_connection_secrets=True)
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def validate_runnable(self) -> None:
        """正式应用前校验所有实际会解析的路由/模型都可用（不修改当前配置）。

        草稿阶段可以保留停用的模型/主路由；但应用一份「answer 主模型已停用」的
        配置会让管理页显示成功、随后每个请求在路由解析处抛错。这里在替换在线
        注册表前逐条验证，失败原样保留上一份可用配置。
        """
        errors: List[str] = []
        for task in sorted(ALL_CHAT_TASKS):
            try:
                self.resolve(task)
            except ModelRegistryError as exc:
                errors.append(str(exc))
        try:
            self.get_embedding_model()
        except ModelRegistryError as exc:
            errors.append(str(exc))
        if errors:
            # 去重保序：同一根因（如 fast 停用）可能在多个任务重复出现
            seen: List[str] = []
            for item in errors:
                if item not in seen:
                    seen.append(item)
            raise ModelRegistryError("模型配置不可用，保留上一份配置: " + "；".join(seen))

    def get_embedding_model(self) -> ResolvedModel:
        route = self.routes.get("embedding")
        if route is None:
            raise ModelRegistryError("未配置 embedding route")
        model = self.get_model(route.primary)
        if not model.model.has("embedding"):
            raise ModelRegistryError(f"embedding route 主模型未声明 embedding: {route.primary}")
        if not model.model.enabled or not model.provider.enabled:
            raise ModelRegistryError(
                f"embedding route 主模型已停用: {route.primary} "
                f"(model_enabled={model.model.enabled}, provider_enabled={model.provider.enabled})"
            )
        return model

    def enabled_model_ids(self) -> List[str]:
        result = []
        for model in self.config.models:
            provider = self.providers.get(model.provider)
            if provider is not None and provider.enabled and model.enabled:
                result.append(model.id)
        return result
