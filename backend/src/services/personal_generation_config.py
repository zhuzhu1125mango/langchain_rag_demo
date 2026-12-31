"""B2b-01 个人写作生成的服务端受信配置（默认关闭、白名单显式为空即无路由）。

安全约束：
- PERSONAL_WRITING_GENERATION_ENABLED 默认 false；
- PERSONAL_WRITING_MODEL_ROUTES 缺省/显式空字符串都解析为空集合，**不会回退默认路由**；
- 仅允许服务端别名，请求体不得覆盖 endpoint/key/model；
- mock 路由只在 APP_ENV=test 或 PERSONAL_WRITING_ALLOW_MOCK=true 时可用。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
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


@dataclass(frozen=True)
class GenerationSettings:
    enabled: bool = False
    routes: FrozenSet[str] = field(default_factory=frozenset)
    default_route: str = "default"
    allow_mock: bool = False
    timeout_sec: int = 60
    max_variants: int = 2
    stale_running_sec: int = 300
    daily_batch_limit: int = 50
    daily_token_limit: int = 200000

    def route_allowed(self, alias: Optional[str]) -> bool:
        candidate = (alias or self.default_route or "").strip() or "default"
        return candidate in self.routes

    def is_mock_route(self, alias: Optional[str]) -> bool:
        return (alias or self.default_route or "").strip() == "mock"


def load_settings(env: Optional[dict] = None) -> GenerationSettings:
    source = os.environ if env is None else env
    routes = _parse_routes(source.get("PERSONAL_WRITING_MODEL_ROUTES"))
    app_env = (source.get("APP_ENV") or source.get("ENV") or "").strip().lower()
    allow_mock = _truthy(source.get("PERSONAL_WRITING_ALLOW_MOCK")) or app_env in {
        "test",
        "testing",
    }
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
    return GenerationSettings(
        enabled=_truthy(source.get("PERSONAL_WRITING_GENERATION_ENABLED")),
        routes=routes,
        default_route=(source.get("PERSONAL_WRITING_DEFAULT_ROUTE") or "default").strip(),
        allow_mock=allow_mock,
        timeout_sec=max(5, timeout_sec),
        max_variants=max(1, min(4, max_variants)),
        stale_running_sec=max(30, stale),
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
