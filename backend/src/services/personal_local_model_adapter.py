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
import http.client
import ipaddress
import json
import socket
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple, Union
from urllib.parse import urlsplit

from src.services.personal_generation_provider import (
    GenerationModelProvider,
    ProviderError,
    ProviderResult,
)

DEFAULT_LOCAL_ENDPOINT = "http://127.0.0.1:11434"
DEFAULT_LOCAL_MODEL = "local-offline-adapter"
# 合成 JSON 契约路径：本 PR 不连接任何真实模型服务，仅用于回环 HTTP transport
# 的路由/响应验证；真实接通需另行授权。
DEFAULT_HTTP_PATH = "/v1/generate"

_ALLOWED_RESULT_STATUSES = frozenset({"ok", "partial", "refused"})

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
    def _validate_token_usage(token_usage: Any) -> Dict[str, int]:
        """token 用量必须是 ``{str: 非负整数}``；拒绝字符串/浮点/布尔/负数。"""

        if token_usage is None:
            return {}
        if not isinstance(token_usage, dict):
            raise ProviderError(
                "model_invalid_response",
                "本地模型返回 token_usage 结构非法",
                http_status=502,
            )
        normalized: Dict[str, int] = {}
        for key, value in token_usage.items():
            if not isinstance(key, str):
                raise ProviderError(
                    "model_invalid_response",
                    "本地模型 token_usage 键名非法",
                    http_status=502,
                )
            # bool 是 int 子类，必须显式拒绝（True/False 不是 token 数）。
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ProviderError(
                    "model_invalid_response",
                    "本地模型 token_usage 必须为非负整数",
                    http_status=502,
                )
            normalized[key] = value
        return normalized

    @classmethod
    def _validate_variants(cls, variants: Any) -> Dict[str, Dict[str, Any]]:
        """variants 必须是 ``{变体名: 对象}`` 的信封结构。

        变体内部 paragraphs/title 等深度 Schema 仍由服务端
        ``personal_generation_validation`` 严格校验并返回
        ``output_schema_invalid``，适配器只拦截信封级结构非法。
        """

        if not isinstance(variants, dict):
            raise ProviderError(
                "model_invalid_response",
                "本地模型返回结构缺少 variants 对象",
                http_status=502,
            )
        normalized: Dict[str, Dict[str, Any]] = {}
        for variant_name, variant_output in variants.items():
            if not isinstance(variant_name, str) or not variant_name:
                raise ProviderError(
                    "model_invalid_response",
                    "本地模型 variants 键名非法",
                    http_status=502,
                )
            if not isinstance(variant_output, dict):
                raise ProviderError(
                    "model_invalid_response",
                    "本地模型变体输出必须是对象",
                    http_status=502,
                )
            normalized[variant_name] = variant_output
        return normalized

    @classmethod
    def _coerce_result(cls, raw: Any) -> ProviderResult:
        """对 dict 与 ProviderResult 对象执行同一套严格校验并归一化。

        不信任 transport/注入 provider 的任何自由文本字段：``error_code`` 仅按
        状态映射到固定枚举，其余情况丢弃；任何结构/枚举/用量异常统一转成
        ``model_invalid_response``（502），由服务层落 failed 批次且零草稿。
        """

        if isinstance(raw, ProviderResult):
            status = raw.status
            variants = raw.variants
            token_usage = raw.token_usage
            raw_error_code = raw.error_code
        elif isinstance(raw, dict):
            status = raw.get("status", "ok")
            variants = raw.get("variants")
            token_usage = raw.get("token_usage")
            raw_error_code = raw.get("error_code")
        else:
            raise ProviderError(
                "model_invalid_response",
                "本地模型 transport 返回结构非法",
                http_status=502,
            )

        if not isinstance(status, str) or status not in _ALLOWED_RESULT_STATUSES:
            raise ProviderError(
                "model_invalid_response",
                "本地模型返回状态非法",
                http_status=502,
            )

        normalized_variants = cls._validate_variants(variants)
        normalized_usage = cls._validate_token_usage(token_usage)

        if status == "refused":
            # 固定拒答码；合成自由文本 error_code（含 marker）不得进入结果对象。
            normalized_error_code: Optional[str] = "model_refused"
        elif status == "partial":
            normalized_error_code = (
                "model_partial_output"
                if raw_error_code == "model_partial_output"
                else None
            )
        else:
            normalized_error_code = None

        return ProviderResult(
            variants=normalized_variants,
            token_usage=normalized_usage,
            status=status,
            error_code=normalized_error_code,
        )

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


# 测试可注入的同步/异步 sender 签名：
# (method, url, headers, body_bytes, timeout_sec) -> (status, headers, body_bytes)
HttpSender = Callable[
    [str, str, Dict[str, str], bytes, float],
    Union[Tuple[int, Dict[str, str], bytes], Awaitable[Tuple[int, Dict[str, str], bytes]]],
]


class LoopbackHttpTransport:
    """仅访问已校验回环 endpoint 的真实 HTTP transport（stdlib，无第三方依赖）。

    安全边界：

    - 构造即复用 :func:`validate_loopback_endpoint`：仅
      ``127.0.0.1`` / ``localhost``（解析结果必须全部 loopback）/ ``::1``，
      拒绝用户信息、query/fragment 与外部主机；
    - 不跟随任何 3xx 重定向（``http.client`` 本身不自动跟随，这里再显式拒绝），
      也没有任何外部主机回退：连接失败只报 ``model_unavailable``；
    - 不发送 Authorization/Cookie；请求体只含适配器白名单上下文字段与构造期
      ``model``，请求中的 endpoint/base_url/model/api_key 等覆盖字段在适配器与
      本层双重拒绝；
    - 默认同步实现经 ``asyncio.to_thread`` 执行，超时/取消由
      :class:`LocalModelAdapter` 统一收敛；测试可注入进程内 fake sender 或
      绑定 ``127.0.0.1:0`` 的模拟 HTTP 服务，不发起任何外网/真实模型调用。
    """

    def __init__(
        self,
        endpoint: str,
        *,
        model: str = DEFAULT_LOCAL_MODEL,
        path: str = DEFAULT_HTTP_PATH,
        timeout_sec: float = 60,
        sender: Optional[HttpSender] = None,
        resolver: LoopbackResolver = socket.getaddrinfo,
    ) -> None:
        self.endpoint = validate_loopback_endpoint(endpoint, resolver=resolver)
        self.model = str(model or DEFAULT_LOCAL_MODEL).strip() or DEFAULT_LOCAL_MODEL
        self.path = self._validate_path(path)
        try:
            self.timeout_sec = max(0.01, float(timeout_sec))
        except (TypeError, ValueError):
            self.timeout_sec = 60.0
        self._sender = sender
        self._parsed = urlsplit(self.endpoint)

    @staticmethod
    def _validate_path(path: Any) -> str:
        if (
            not isinstance(path, str)
            or not path.startswith("/")
            or path.startswith("//")
            or "://" in path
            or "?" in path
            or "#" in path
        ):
            raise ProviderError(
                "model_invalid_request",
                "本地模型 HTTP path 非法",
                http_status=400,
            )
        return path

    def _request_target(self) -> Tuple[str, str]:
        """返回 (url, request_path)；保留 endpoint 自带的 path 前缀。"""

        parsed = self._parsed
        base_path = parsed.path.rstrip("/")
        request_path = base_path + self.path if base_path else self.path
        url = f"{parsed.scheme}://{parsed.netloc}{request_path}"
        return url, request_path

    def _build_wire_payload(self, request: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(request, dict):
            raise ProviderError(
                "model_invalid_request",
                "生成请求必须是对象",
                http_status=400,
            )
        # 复用适配器的覆盖拒绝与白名单复制；cancel_check 是协程函数，禁止进 JSON。
        LocalModelAdapter._reject_client_overrides(request)
        wire = LocalModelAdapter._build_transport_payload(request)
        wire.pop("cancel_check", None)
        # model 只来自服务端构造配置，绝不接受请求覆盖。
        wire["model"] = self.model
        return wire

    def _send_sync(
        self,
        request_path: str,
        headers: Dict[str, str],
        body: bytes,
    ) -> Tuple[int, Dict[str, str], bytes]:
        parsed = self._parsed
        host = parsed.hostname or ""
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        conn_cls = (
            http.client.HTTPSConnection
            if parsed.scheme == "https"
            else http.client.HTTPConnection
        )
        # 直接使用 http.client：它不会自动跟随 Location，也不会改连其他主机。
        conn = conn_cls(host, port, timeout=self.timeout_sec)
        try:
            conn.request("POST", request_path, body=body, headers=headers)
            response = conn.getresponse()
            raw = response.read()
            return response.status, dict(response.getheaders()), raw
        finally:
            conn.close()

    async def __call__(
        self, payload: Dict[str, Any]
    ) -> Union[ProviderResult, Dict[str, Any]]:
        wire = self._build_wire_payload(payload)
        body = json.dumps(wire, ensure_ascii=False).encode("utf-8")
        url, request_path = self._request_target()
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
        }

        try:
            if self._sender is not None:
                outcome = self._sender(
                    "POST", url, dict(headers), body, self.timeout_sec
                )
                if asyncio.iscoroutine(outcome) or hasattr(outcome, "__await__"):
                    outcome = await outcome
                status, _response_headers, raw = outcome
            else:
                status, _response_headers, raw = await asyncio.to_thread(
                    self._send_sync, request_path, headers, body
                )
        except ProviderError:
            raise
        except asyncio.CancelledError:
            raise
        except (TimeoutError, socket.timeout) as exc:
            raise ProviderError(
                "model_timeout",
                "本地模型 HTTP 响应超时，可稍后重试",
                retryable=True,
                http_status=504,
            ) from exc
        except (OSError, http.client.HTTPException) as exc:
            # 连接被拒/DNS/协议错误：只报固定安全码，不回显底层地址或异常文本，
            # 也不存在任何外部主机回退。
            raise ProviderError(
                "model_unavailable",
                "本地模型 HTTP 连接失败；未使用外部回退",
                http_status=503,
            ) from exc

        if isinstance(status, int) and 300 <= status < 400:
            # 显式拒绝重定向（即使 Location 仍指向回环也不跟随）。
            raise ProviderError(
                "model_invalid_response",
                "本地模型 HTTP 重定向已拒绝（transport 不跟随重定向）",
                http_status=502,
            )
        if not isinstance(status, int) or not (200 <= status < 300):
            # 不读取/回显错误响应体，避免不受信自由文本进入异常与日志。
            raise ProviderError(
                "model_invalid_response",
                f"本地模型 HTTP 响应状态异常：{status!r}",
                http_status=502,
            )

        try:
            if isinstance(raw, (bytes, bytearray)):
                data = json.loads(bytes(raw).decode("utf-8"))
            else:
                data = json.loads(str(raw))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ProviderError(
                "model_invalid_response",
                "本地模型 HTTP 响应不是合法 JSON 对象",
                http_status=502,
            ) from exc
        if not isinstance(data, dict):
            raise ProviderError(
                "model_invalid_response",
                "本地模型 HTTP 响应结构非法",
                http_status=502,
            )
        return data
