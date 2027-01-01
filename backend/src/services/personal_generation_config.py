"""B2b-01 个人写作生成的服务端受信配置（默认关闭、白名单显式为空即无路由）。

安全约束：
- PERSONAL_WRITING_GENERATION_ENABLED 默认 false；
- PERSONAL_WRITING_MODEL_ROUTES 未配置（None）用内置受信默认；显式空字符串/[]
  解析为空集合，任何路由都不允许且**不回退默认**；
- 仅允许服务端别名，请求体不得覆盖 endpoint/key/model；
- mock 路由只在 APP_ENV=test 或 PERSONAL_WRITING_ALLOW_MOCK=true 时可用。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import FrozenSet, Optional


def _truthy(value: Optional[str]) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _parse_routes(raw: Optional[str]) -> FrozenSet[str]:
    """解析逗号分隔或 JSON 数组/对象白名单；空值返回空集合（不回退默认）。"""
    text = (raw or "").strip()
    if not text:
        return frozenset()
    aliases: list[str] = []
    if text.startswith("[") or text.startswith("{"):
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            parsed = []
        if isinstance(parsed, list):
            aliases = [str(item) for item in parsed]
        elif isinstance(parsed, dict):
            aliases = [str(key) for key, value in parsed.items() if value]
    else:
        aliases = [part.strip() for part in text.split(",")]
    return frozenset(alias for alias in aliases if alias)


# 未配置 PERSONAL_WRITING_MODEL_ROUTES（None）时的内置受信别名；
# 显式配置为空字符串/[] 时解析为空 frozenset，任何路由都不允许（不得回退）。
DEFAULT_ALLOWED_ROUTES = frozenset({"default", "local"})


@dataclass(frozen=True)
class GenerationSettings:
    enabled: bool = False
    # None = 环境变量未配置（用内置默认）；frozenset() = 显式空白名单（硬拒绝）。
    routes: Optional[FrozenSet[str]] = None
    default_route: str = "default"
    allow_mock: bool = False
    # P3a 本地模型适配器独立默认关闭；即使路由白名单含 local，也不会解析真实调用。
    local_adapter_enabled: bool = False
    # P4：空字符串=不装配真实协议 transport（默认）；lms=LM Studio 非流式协议。
    local_protocol: str = ""
    local_endpoint: str = "http://127.0.0.1:11434"
    local_model: str = "local-offline-adapter"
    timeout_sec: int = 60
    max_variants: int = 2
    stale_running_sec: int = 300
    rate_limit_per_min: int = 10
    daily_batch_limit: int = 50
    daily_token_limit: int = 200000

    @property
    def effective_routes(self) -> FrozenSet[str]:
        if self.routes is None:
            return DEFAULT_ALLOWED_ROUTES
        return self.routes

    def route_allowed(self, alias: Optional[str]) -> bool:
        candidate = (alias or self.default_route or "").strip() or "default"
        return candidate in self.effective_routes

    def is_mock_route(self, alias: Optional[str]) -> bool:
        return (alias or self.default_route or "").strip() == "mock"


def load_settings(env: Optional[dict] = None) -> GenerationSettings:
    source = os.environ if env is None else env
    raw_routes = source.get("PERSONAL_WRITING_MODEL_ROUTES")
    # 严格区分“未配置”（None→内置默认）与“显式空集合”（"" / [] → frozenset()）。
    routes = None if raw_routes is None else _parse_routes(raw_routes)
    app_env = (source.get("APP_ENV") or source.get("ENV") or "").strip().lower()
    allow_mock = _truthy(source.get("PERSONAL_WRITING_ALLOW_MOCK")) or app_env in {
        "test",
        "testing",
    }
    local_adapter_enabled = _truthy(
        source.get("PERSONAL_WRITING_LOCAL_MODEL_ENABLED")
    )
    local_protocol = (
        source.get("PERSONAL_WRITING_LOCAL_PROTOCOL") or ""
    ).strip().lower()
    local_endpoint = (
        source.get("PERSONAL_WRITING_LOCAL_MODEL_ENDPOINT")
        or "http://127.0.0.1:11434"
    ).strip()
    local_model = (
        source.get("PERSONAL_WRITING_LOCAL_MODEL") or "local-offline-adapter"
    ).strip()
    try:
        timeout_sec = int(source.get("PERSONAL_WRITING_BATCH_TIMEOUT_SEC", "60"))
    except (TypeError, ValueError):
        timeout_sec = 60
    try:
        stale = int(source.get("PERSONAL_WRITING_STALE_RUNNING_SEC", "300"))
    except (TypeError, ValueError):
        stale = 300
    try:
        max_variants = int(source.get("PERSONAL_WRITING_MAX_VARIANTS", "2"))
    except (TypeError, ValueError):
        max_variants = 2

    def _nonneg_int(name: str, default: int) -> int:
        try:
            value = int(source.get(name, str(default)))
        except (TypeError, ValueError):
            return default
        return max(0, value)

    rate_limit = _nonneg_int("PERSONAL_WRITING_RATE_LIMIT_PER_MIN", 10)
    daily_batches = _nonneg_int("PERSONAL_WRITING_DAILY_BATCH_LIMIT", 50)
    daily_tokens = _nonneg_int("PERSONAL_WRITING_DAILY_TOKEN_LIMIT", 200000)
    return GenerationSettings(
        enabled=_truthy(source.get("PERSONAL_WRITING_GENERATION_ENABLED")),
        routes=routes,
        default_route=(source.get("PERSONAL_WRITING_DEFAULT_ROUTE") or "default").strip(),
        allow_mock=allow_mock,
        local_adapter_enabled=local_adapter_enabled,
        local_protocol=local_protocol,
        local_endpoint=local_endpoint,
        local_model=local_model,
        timeout_sec=max(5, timeout_sec),
        max_variants=max(1, min(4, max_variants)),
        stale_running_sec=max(30, stale),
        rate_limit_per_min=rate_limit,
        daily_batch_limit=daily_batches,
        daily_token_limit=daily_tokens,
    )


_cached: Optional[GenerationSettings] = None


def get_settings() -> GenerationSettings:
    global _cached
    if _cached is None:
        _cached = load_settings()
    return _cached


def reset_settings_cache() -> None:
    global _cached
    _cached = None


def configure(settings: GenerationSettings) -> None:
    """测试注入：直接替换缓存配置。"""
    global _cached
    _cached = settings
