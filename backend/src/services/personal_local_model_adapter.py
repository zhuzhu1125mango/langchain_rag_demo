"""默认关闭的本机回环模型适配层（离线、可注入 transport）。

本轮不提供、也不启用真实 HTTP/Ollama/OpenAI transport：

- 只有生成总开关开启、``local`` 路由在服务端白名单内、且显式打开
  ``PERSONAL_WRITING_LOCAL_MODEL_ENABLED`` 时，provider 工厂才会构造本适配器；
- endpoint 仅允许本机回环地址，拒绝用户信息、查询参数与外部主机；本模块不提供
  会跟随重定向的 HTTP transport；
- 不读取、不接受、不转发任何 API key/Authorization；请求体中的 endpoint、
  base_url、model、api_key 等覆盖字段会被拒绝，更不会进入 transport；
- 测试通过构造参数注入 fake/slow callable，仓库测试不发起真实网络调用。
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from typing import Any, Awaitable, Callable, Dict, Optional, Union
from urllib.parse import urlsplit

from src.services.personal_generation_provider import (
    GenerationModelProvider,
    ProviderError,
    ProviderResult,
)

DEFAULT_LOCAL_ENDPOINT = "http://127.0.0.1:11434"
DEFAULT_LOCAL_MODEL = "local-offline-adapter"

# 客户端/请求上下文均不得覆盖这些连接与鉴权字段。服务层已有未知字段 400 预检，
# 这里在适配器边界再做一次纵深防御。
_FORBIDDEN_REQUEST_KEYS = frozenset(
    {
        "endpoint",
        "base_url",
        "baseUrl",
        "model",
        "model_name",
        "modelName",
        "api_key",
        "apiKey",
        "token",
        "authorization",
        "headers",
        "transport",
    }
)

TransportCallable = Callable[
    [Dict[str, Any]], Union[ProviderResult, Dict[str, Any], Awaitable[Any]]
]
LoopbackResolver = Callable[[str, Optional[int], int], Any]


def validate_loopback_endpoint(
    endpoint: str,
    *,
    resolver: LoopbackResolver = socket.getaddrinfo,
) -> str:
    """校验 endpoint 是无凭据的本机回环 HTTP(S) 地址。

    ``localhost`` 会显式解析并要求所有解析结果均为 loopback；IP 字面量直接按
    ``ipaddress`` 判断。任何外部主机、URL 用户信息、query/fragment 均拒绝。
    """

    if not isinstance(endpoint, str) or not endpoint.strip():
        raise ProviderError(
            "model_unavailable",
            "本地模型 endpoint 未配置",
            http_status=503,
        )

    raw = endpoint.strip()
    try:
        parsed = urlsplit(raw)
    except ValueError as exc:
        raise ProviderError(
            "model_invalid_request",
            "本地模型 endpoint 非法",
            http_status=400,
        ) from exc

    if parsed.scheme not in {"http", "https"}:
        raise ProviderError(
            "model_invalid_request",
            "本地模型 endpoint 仅允许 http/https 本机地址",
            http_status=400,
        )
    if parsed.username is not None or parsed.password is not None:
        raise ProviderError(
            "model_invalid_request",
            "本地模型 endpoint 不允许包含用户信息",
            http_status=400,
        )
    if parsed.query or parsed.fragment:
        raise ProviderError(
            "model_invalid_request",
            "本地模型 endpoint 不允许包含 query 或 fragment",
            http_status=400,
        )

    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ProviderError(
            "model_invalid_request",
            "本地模型 endpoint 缺少主机名",
            http_status=400,
        )

    if host in {"127.0.0.1", "::1"}:
        try:
            ip = ipaddress.ip_address(host)
        except ValueError as exc:
            raise ProviderError(
                "model_invalid_request",
                "本地模型 endpoint 主机非法",
                http_status=400,
            ) from exc
        if not ip.is_loopback:
            raise ProviderError(
                "model_invalid_request",
                "本地模型 endpoint 仅允许本机回环地址",
                http_status=400,
            )
        return raw

    if host == "localhost":
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            infos = resolver(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise ProviderError(
                "model_unavailable",
                "localhost 回环地址解析失败",
                http_status=503,
            ) from exc

        addresses = {str(info[4][0]) for info in infos if info and len(info) >= 5}
        if not addresses:
            raise ProviderError(
                "model_unavailable",
                "localhost 未解析到本机回环地址",
                http_status=503,
            )
        try:
            all_loopback = all(
                ipaddress.ip_address(address).is_loopback for address in addresses
            )
        except ValueError as exc:
            raise ProviderError(
                "model_invalid_request",
                "localhost 解析结果非法",
                http_status=400,
            ) from exc
        if not all_loopback:
            raise ProviderError(
                "model_invalid_request",
                "localhost 解析到非回环地址，已拒绝外发",
                http_status=400,
            )
        return raw

    raise ProviderError(
        "model_invalid_request",
        "本地模型 endpoint 仅允许 127.0.0.1、localhost 或 ::1",
        http_status=400,
    )


class LocalModelAdapter(GenerationModelProvider):
    """只负责受信请求规范化、超时/取消与 transport 结果归一化。

    生产环境若未注入 transport，``generate`` 会在任何调用前返回 503；本模块不
    内置真实网络客户端，因此默认状态不可能外发请求。
    """

    def __init__(
        self,
        *,
        endpoint: str = DEFAULT_LOCAL_ENDPOINT,
        model: str = DEFAULT_LOCAL_MODEL,
        transport: Optional[TransportCallable] = None,
        timeout_sec: float = 60,
        resolver: LoopbackResolver = socket.getaddrinfo,
    ) -> None:
        self.endpoint = validate_loopback_endpoint(endpoint, resolver=resolver)
        self.model = str(model or DEFAULT_LOCAL_MODEL).strip() or DEFAULT_LOCAL_MODEL
        self.transport = transport
        try:
            self.timeout_sec = max(0.01, float(timeout_sec))
        except (TypeError, ValueError):
            self.timeout_sec = 60.0

    @staticmethod
    def _reject_client_overrides(request: Dict[str, Any]) -> None:
        overrides = sorted(key for key in request if key in _FORBIDDEN_REQUEST_KEYS)
        if overrides:
            # 不回显具体值，避免密钥/URL 进入日志或异常响应。
            raise ProviderError(
                "model_invalid_request",
                "请求不允许覆盖本地模型连接或鉴权配置",
                http_status=400,
            )

    @staticmethod
    def _build_transport_payload(request: Dict[str, Any]) -> Dict[str, Any]:
        # 白名单复制服务端已构造的上下文字段；绝不复制 endpoint/key/model 等覆盖项。
        allowed_keys = (
            "batch_id",
            "variants",
            "snapshot_id",
            "trusted_title",
            "outline",
            "outline_title",
            "outline_paragraphs",
            "materials",
            "snapshot_items",
            "user_stated_base_ids",
            "heading_base_ids",
            "outline_bindings",
            "timeout_sec",
            "cancel_check",
        )
        return {key: request[key] for key in allowed_keys if key in request}

    @staticmethod
    def _coerce_result(raw: Any) -> ProviderResult:
        if isinstance(raw, ProviderResult):
            result = raw
        elif isinstance(raw, dict):
            variants = raw.get("variants")
            if not isinstance(variants, dict):
                raise ProviderError(
                    "model_invalid_response",
                    "本地模型返回结构缺少 variants 对象",
                    http_status=502,
                )
            status = raw.get("status", "ok")
            if status not in {"ok", "partial", "refused"}:
                raise ProviderError(
                    "model_invalid_response",
                    "本地模型返回状态非法",
                    http_status=502,
                )
            token_usage = raw.get("token_usage")
            result = ProviderResult(
                variants=variants,
                token_usage=dict(token_usage) if isinstance(token_usage, dict) else {},
                status=status,
                error_code=raw.get("error_code"),
            )
        else:
            raise ProviderError(
                "model_invalid_response",
                "本地模型 transport 返回结构非法",
                http_status=502,
            )

        if not isinstance(result.variants, dict):
            raise ProviderError(
                "model_invalid_response",
                "本地模型返回结构缺少 variants 对象",
                http_status=502,
            )
        return result

    @staticmethod
    async def _quiet_cancel(task: asyncio.Task[Any]) -> None:
        if not task.done():
            task.cancel()
        try:
            await task
        except BaseException:  # noqa: BLE001 - 超时/取消路径只负责回收任务
            pass

    async def _invoke_transport(self, payload: Dict[str, Any]) -> Any:
        if self.transport is None:
            raise ProviderError(
                "model_unavailable",
                "本地模型 transport 未配置；未发起模型调用",
                http_status=503,
            )
        result = self.transport(payload)
        if asyncio.iscoroutine(result) or hasattr(result, "__await__"):
            result = await result
        return result

    async def generate(self, *, request: Dict[str, Any]) -> ProviderResult:
        if not isinstance(request, dict):
            raise ProviderError(
                "model_invalid_request",
                "生成请求必须是对象",
                http_status=400,
            )
        self._reject_client_overrides(request)
        payload = self._build_transport_payload(request)
        cancel_check = payload.get("cancel_check")

        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.timeout_sec
        task = asyncio.create_task(self._invoke_transport(payload))

        try:
            while True:
                if cancel_check is not None:
                    cancelled = await cancel_check()
                    if cancelled:
                        await self._quiet_cancel(task)
                        raise ProviderError(
                            "cancelled_by_user",
                            "生成已被用户取消",
                            http_status=409,
                        )

                if task.done():
                    try:
                        raw = task.result()
                    except ProviderError:
                        raise
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        raise ProviderError(
                            "model_invalid_response",
                            "本地模型 transport 调用失败",
                            http_status=502,
                        ) from exc
                    return self._coerce_result(raw)

                remaining = deadline - loop.time()
                if remaining <= 0:
                    await self._quiet_cancel(task)
                    raise ProviderError(
                        "model_timeout",
                        "本地模型响应超时，可稍后重试",
                        retryable=True,
                        http_status=504,
                    )

                await asyncio.wait(
                    {task},
                    timeout=min(0.05, remaining),
                    return_when=asyncio.FIRST_COMPLETED,
                )
        except ProviderError:
            raise
        except asyncio.CancelledError:
            await self._quiet_cancel(task)
            raise
        except BaseException:
            await self._quiet_cancel(task)
            raise
