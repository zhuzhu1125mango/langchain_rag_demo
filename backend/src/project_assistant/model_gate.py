"""M2-04 本地模型门禁：复用模型注册表，首版仅允许本地模型且禁止外部降级。

规则：
- 目录只列出启用、支持 chat、Provider 非 external 的模型；
- 显式选择外部模型直接拒绝（不再尝试替换成本地模型）；
- 未指定模型时按 answer_direct → answer 路由候选取第一个本地可用模型
  （跳过外部/停用/不支持 chat），仍无则取排序后的本地聊天模型；
- 构造 LLM 时只含单个本地模型，fallbacks=[]、allow_external_fallback=False，
  不挂工具、关闭思考、低温度、限制最大输出与超时。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

from src.services.model_adapters import build_route_models
from src.services.model_registry import (
    ModelRegistry,
    ModelRegistryError,
    ResolvedModel,
    ResolvedRoute,
    RouteConfig,
)

DEFAULT_ROUTE_TASKS = ("answer_direct", "answer")
PROJECT_QA_TASK = "project_qa"
PROJECT_QA_MAX_OUTPUT_TOKENS = 1024
PROJECT_QA_TIMEOUT_S = 60.0
PROJECT_QA_TEMPERATURE = 0.0


class LocalModelGateError(RuntimeError):
    """本地模型门禁错误基类（API 按 code/status_code 映射）。"""

    code = "model_unavailable"
    status_code = 400

    def __init__(self, message: Optional[str] = None):
        super().__init__(message or self.code)


class ModelNotFoundError(LocalModelGateError):
    code = "model_not_found"
    status_code = 404


class ExternalModelBlockedError(LocalModelGateError):
    code = "external_model_blocked"
    status_code = 403


class LocalModelUnavailableError(LocalModelGateError):
    code = "model_unavailable"
    status_code = 400


class NoLocalModelAvailableError(LocalModelGateError):
    code = "no_local_model"
    status_code = 503


def is_local_model(resolved: ResolvedModel) -> bool:
    """Provider 未显式标注且类型非 ollama 时按外部处理（与注册表约定一致）。"""
    return not resolved.provider.is_external()


def _eligible_local_chat(resolved: ResolvedModel) -> bool:
    return (
        is_local_model(resolved)
        and resolved.model.is_available(resolved.provider)
        and resolved.model.has("chat")
    )


def _all_resolved_models(registry: ModelRegistry) -> List[ResolvedModel]:
    models: List[ResolvedModel] = []
    for model in registry.config.models:
        provider = registry.providers.get(model.provider)
        if provider is None:
            continue
        models.append(ResolvedModel(model=model, provider=provider, task=PROJECT_QA_TASK))
    return models


def list_local_chat_models(registry: ModelRegistry) -> List[ResolvedModel]:
    """所有可用本地聊天模型（按 id 稳定排序）。"""
    resolved = [item for item in _all_resolved_models(registry) if _eligible_local_chat(item)]
    return sorted(resolved, key=lambda item: item.model.id)


def _default_local_from_routes(
    registry: ModelRegistry, default_tasks: Tuple[str, ...]
) -> Optional[ResolvedModel]:
    for task in default_tasks:
        try:
            route = registry.resolve(task)
        except ModelRegistryError:
            continue
        for candidate in [route.primary, *route.fallbacks]:
            if _eligible_local_chat(candidate):
                return candidate
    return None


def resolve_local_model(
    registry: ModelRegistry,
    model_id: Optional[str] = None,
    *,
    default_tasks: Tuple[str, ...] = DEFAULT_ROUTE_TASKS,
) -> ResolvedModel:
    """解析并返回唯一的本地聊天模型；任何外部/停用/非聊天模型都拒绝。"""
    if model_id:
        try:
            resolved = registry.get_model(str(model_id))
        except ModelRegistryError as exc:
            raise ModelNotFoundError(f"模型不存在: {model_id}") from exc
        if not is_local_model(resolved):
            raise ExternalModelBlockedError(
                f"项目追问首版只允许本地模型，已拒绝外部模型: {model_id}"
            )
        if not resolved.model.is_available(resolved.provider):
            raise LocalModelUnavailableError(f"模型当前不可用或已停用: {model_id}")
        if not resolved.model.has("chat"):
            raise LocalModelUnavailableError(f"模型不支持聊天能力: {model_id}")
        return resolved

    if len(default_tasks) > 0:
        from_route = _default_local_from_routes(registry, default_tasks)
        if from_route is not None:
            return from_route

    candidates = list_local_chat_models(registry)
    if candidates:
        return candidates[0]
    raise NoLocalModelAvailableError("当前模型注册表中没有可用的本地聊天模型")


def model_descriptor(resolved: ResolvedModel) -> Dict[str, Any]:
    """对外返回的模型摘要：不暴露 base_url、密钥或费用等管理面字段。"""
    return {
        "id": resolved.model.id,
        "display_name": resolved.model.display_name or resolved.model.model,
        "local": True,
    }


def local_models_catalog(
    registry: Optional[ModelRegistry],
    *,
    default_tasks: Tuple[str, ...] = DEFAULT_ROUTE_TASKS,
) -> Dict[str, Any]:
    """GET /models 响应：模型不可用时也返回结构化原因而非异常。"""
    policy = {"local_only": True, "external_fallback_allowed": False}
    if registry is None:
        return {
            "available": False,
            "reason": "registry_unavailable",
            "default_model_id": "",
            "models": [],
            "policy": policy,
        }
    candidates = list_local_chat_models(registry)
    if not candidates:
        return {
            "available": False,
            "reason": "no_local_model",
            "default_model_id": "",
            "models": [],
            "policy": policy,
        }
    try:
        default = resolve_local_model(registry, None, default_tasks=default_tasks)
        default_id = default.model.id
    except LocalModelGateError:
        default_id = candidates[0].model.id
    return {
        "available": True,
        "reason": None,
        "default_model_id": default_id,
        "models": [
            {
                **model_descriptor(item),
                "is_default": item.model.id == default_id,
            }
            for item in candidates
        ],
        "policy": policy,
    }


def build_local_chat_model(
    resolved: ResolvedModel,
    *,
    temperature: float = PROJECT_QA_TEMPERATURE,
    max_output_tokens: Optional[int] = None,
    timeout: float = PROJECT_QA_TIMEOUT_S,
) -> Any:
    """只用该本地模型构造单一模型组；无 fallback，不可能触发外部降级。"""
    if not is_local_model(resolved):
        raise ExternalModelBlockedError("禁止用外部模型构造项目追问模型")
    configured_max = int(resolved.model.max_output_tokens or 0)
    limit = max_output_tokens or PROJECT_QA_MAX_OUTPUT_TOKENS
    if configured_max > 0:
        limit = min(limit, configured_max)
    route_config = RouteConfig(
        primary=resolved.model.id,
        fallbacks=[],
        reasoning="disabled",
        temperature=temperature,
        max_output_tokens=limit,
        timeout_s=timeout,
        allow_external_fallback=False,
    )
    route = ResolvedRoute(
        task=PROJECT_QA_TASK,
        primary=ResolvedModel(
            model=resolved.model, provider=resolved.provider, task=PROJECT_QA_TASK
        ),
        fallbacks=[],
        config=route_config,
        source="project-assistant-local-only",
    )
    return build_route_models(
        route,
        streaming=False,
        think=False,
        temperature=temperature,
        max_output_tokens=limit,
        timeout=timeout,
    )


class LocalModelGate:
    """默认门禁实现：注入 registry 或默认读取 model_manager.registry。"""

    def __init__(
        self,
        registry_source: Optional[Any] = None,
        *,
        llm_builder: Callable[[ResolvedModel], Any] = build_local_chat_model,
    ):
        self._registry_source = registry_source
        self._llm_builder = llm_builder

    def _registry(self) -> Optional[ModelRegistry]:
        source = self._registry_source
        if source is None:
            from src.services.model_manager import model_manager

            try:
                return model_manager.registry
            except Exception:
                return None
        if callable(source):
            return source()
        return source

    def catalog(self) -> Dict[str, Any]:
        try:
            registry = self._registry()
        except Exception:
            registry = None
        return local_models_catalog(registry)

    def resolve(self, model_id: Optional[str] = None) -> ResolvedModel:
        registry = self._registry()
        if registry is None:
            raise NoLocalModelAvailableError("模型注册表当前不可用")
        return resolve_local_model(registry, model_id)

    def select(self, model_id: Optional[str] = None) -> Tuple[ResolvedModel, Any]:
        resolved = self.resolve(model_id)
        try:
            llm = self._llm_builder(resolved)
        except LocalModelGateError:
            raise
        except Exception as exc:  # noqa: BLE001 —— 构造失败按本地模型不可用返回
            raise LocalModelUnavailableError(
                f"本地模型初始化失败: {type(exc).__name__}"
            ) from exc
        return resolved, llm
