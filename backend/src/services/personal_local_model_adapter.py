"""默认关闭的本机回环模型适配层（离线、可注入 transport）。

默认状态下不启用、也不装配真实 HTTP/Ollama/OpenAI transport：

- 只有生成总开关开启、``local`` 路由在服务端白名单内、且显式打开
  ``PERSONAL_WRITING_LOCAL_MODEL_ENABLED`` 时，provider 工厂才会构造本适配器；
  工厂默认构造的 :class:`LocalModelAdapter` 不注入 transport，调用即 503；
- endpoint 仅允许本机回环地址（``127.0.0.1``/``localhost``/``::1``，
  ``localhost`` 解析结果必须全部 loopback），拒绝用户信息、query/fragment 与
  外部主机；显式端口统一校验 1-65535，未指定才使用 scheme 默认端口；
- :class:`LoopbackHttpTransport` 是仅访问回环地址的 stdlib HTTP transport：
  不跟随任何 3xx 重定向、无外部主机回退、不发送 Authorization/Cookie，响应读取
  有大小上限，取消时会关闭底层 socket 以真正终止阻塞中的 HTTP 调用；
- 不读取、不接受、不转发任何 API key/Authorization；请求体中的 endpoint、
  base_url、model、api_key 等覆盖字段会被拒绝，更不会进入 transport；
- 测试通过构造参数注入 fake/slow sender 或进程内 ``127.0.0.1:0`` 模拟服务，
  仓库测试不发起真实外网/真实模型调用；真实 LM Studio/Ollama 协议映射由独立
  接入文档线负责，本模块只保证 transport 边界与可测性。
"""

from __future__ import annotations

import asyncio
import http.client
import ipaddress
import json
import logging
import socket
import threading
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple, Union
from urllib.parse import urlsplit

from src.services.personal_generation_provider import (
    GenerationModelProvider,
    ProviderError,
    ProviderResult,
    coerce_provider_result,
    validate_token_usage,
)

logger = logging.getLogger(__name__)

DEFAULT_LOCAL_ENDPOINT = "http://127.0.0.1:11434"
DEFAULT_LOCAL_MODEL = "local-offline-adapter"
# 合成 JSON 契约路径：本模块不连接任何真实模型服务，仅用于回环 HTTP transport
# 的路由/响应验证；真实接通需另行授权。
DEFAULT_HTTP_PATH = "/v1/generate"
# 回环响应体读取上限（2 MiB）：超限立即关闭连接并按固定错误码失败，避免无界读。
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
# 取消/超时后等待真实工作线程退出的有界时限（秒）。线程不可强杀，超时后
# 仍由 holder 的取消标记保证工作线程恢复运行时不会发送请求。
WORKER_JOIN_TIMEOUT_SEC = 5.0


class _CallCancelledError(Exception):
    """内部信号：工作线程在发送前观察到取消标记，禁止继续网络写入。"""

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

    # 统一端口校验（不按主机字符串特判）：urlsplit.port 对非数字/越界端口直接抛
    # ValueError；显式端口必须在 1-65535，未指定时由调用方按 scheme 取默认端口。
    try:
        explicit_port = parsed.port
    except ValueError as exc:
        raise ProviderError(
            "model_invalid_request",
            "本地模型 endpoint 端口非法（需为 1-65535 的整数）",
            http_status=400,
        ) from exc
    if explicit_port is not None and not (1 <= explicit_port <= 65535):
        raise ProviderError(
            "model_invalid_request",
            "本地模型 endpoint 端口超出 1-65535 范围",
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
        port = explicit_port or (443 if parsed.scheme == "https" else 80)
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
        """委托服务层共享校验：非负整数 + PG Integer/BigInteger 范围。"""

        return validate_token_usage(token_usage)

    @classmethod
    def _coerce_result(cls, raw: Any) -> ProviderResult:
        """对 dict 与 ProviderResult 对象执行同一套严格校验并归一化。

        实现复用 provider 模块的共享 :func:`coerce_provider_result`：不信任
        transport/注入 provider 的任何自由文本字段，``error_code`` 仅按状态映射到
        固定枚举，任何结构/枚举/用量异常统一转成 ``model_invalid_response``（502），
        由服务层落 failed 批次且零草稿。
        """

        return coerce_provider_result(raw)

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
    Union[
        Tuple[int, Dict[str, str], bytes], Awaitable[Tuple[int, Dict[str, str], bytes]]
    ],
]


class _HttpCallHolder:
    """跨线程持有当前 http.client 连接、原始 socket 与可观察取消状态。

    Python 3.12 中 ``HTTPConnection.getresponse()`` 后会清空 ``conn.sock``
    （socket 归 response 的 fp 所有），因此必须在 ``connect()`` 后自行捕获
    原始 socket，取消时才能从事件循环线程 shutdown 打断工作线程的阻塞 read。

    取消语义分三层：

    - ``cancel()`` 先置位不可逆取消标记，再对已发布 socket 执行 shutdown；
    - 取消线程不调用 ``conn.close()``，避免工作线程随后调用 ``request()`` 时
      因 ``conn.sock is None`` 触发 http.client 的隐式自动重连（auto_open），
      关闭连接统一由工作线程 finally 完成；
    - 工作线程在建连前、建连后发布 socket、以及真正发送前均复核取消标记，
      取消已经生效时绝不发送请求。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancelled = False
        self.conn: Optional[http.client.HTTPConnection] = None
        self.sock: Optional[socket.socket] = None

    @property
    def cancelled(self) -> bool:
        with self._lock:
            return self._cancelled

    def is_cancelled(self) -> bool:
        with self._lock:
            return self._cancelled

    def set_connection(self, conn: Optional[http.client.HTTPConnection]) -> None:
        with self._lock:
            self.conn = conn

    def publish_socket(
        self, conn: http.client.HTTPConnection, sock: Optional[socket.socket]
    ) -> bool:
        """记录已建连 socket；返回 False 表示取消已生效，调用方不得继续发送。"""
        with self._lock:
            self.conn = conn
            self.sock = sock
            return not self._cancelled

    def release(self, conn: Optional[http.client.HTTPConnection] = None) -> None:
        """工作线程退出时清空连接/socket 引用；不清除取消标记。"""
        with self._lock:
            if conn is None or self.conn is conn:
                self.sock = None
                self.conn = None

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True
            sock = self.sock
        if sock is not None:
            # 只 shutdown 唤醒阻塞 recv；不在此线程 close fd，避免与 request 竞态/重连。
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    # 兼容旧内部命名：close 与取消语义一致。
    def close(self) -> None:
        self.cancel()


def _consume_task_result(task: asyncio.Task[Any]) -> None:
    """回收工作任务的异常，避免取消超时后遗留 “exception never retrieved”。"""
    if task.cancelled():
        return
    try:
        task.exception()
    except BaseException:  # noqa: BLE001 - 仅消费异常
        pass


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

    @staticmethod
    def _read_limited(response: http.client.HTTPResponse) -> bytes:
        """分块读取响应体并强制大小上限，超限立即中止，避免无界 read()。"""

        chunks = []
        total = 0
        while True:
            chunk = response.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_RESPONSE_BYTES:
                raise ProviderError(
                    "model_invalid_response",
                    "本地模型 HTTP 响应大小超过上限，已中止读取",
                    http_status=502,
                )
            chunks.append(chunk)
        return b"".join(chunks)

    def _send_sync(
        self,
        request_path: str,
        headers: Dict[str, str],
        body: bytes,
        holder: Optional[_HttpCallHolder] = None,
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
        # 显式 connect 已足够；关闭 auto_open 防止取消/关闭后 request() 隐式重连。
        conn.auto_open = False
        response: Optional[http.client.HTTPResponse] = None
        if holder is not None:
            holder.set_connection(conn)
        try:
            if holder is not None and holder.is_cancelled():
                raise _CallCancelledError()
            # 显式 connect 后立即捕获原始 socket：getresponse() 会清空 conn.sock。
            conn.connect()
            if holder is not None:
                if not holder.publish_socket(conn, conn.sock):
                    raise _CallCancelledError()
                # 建连完成、发送前再次核验：取消已生效时不得发送请求。
                if holder.is_cancelled():
                    raise _CallCancelledError()
            conn.request("POST", request_path, body=body, headers=headers)
            response = conn.getresponse()
            raw = self._read_limited(response)
            return response.status, dict(response.getheaders()), raw
        finally:
            if response is not None:
                try:
                    response.close()
                except Exception:  # noqa: BLE001
                    pass
            if holder is not None:
                holder.release(conn)
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    async def _await_worker_exit(worker_task: asyncio.Task[Any]) -> bool:
        """有界等待并核实真实工作线程退出（task.done() = 线程函数已返回）。"""
        if worker_task.done():
            _consume_task_result(worker_task)
            return True
        try:
            await asyncio.wait_for(
                asyncio.shield(worker_task), timeout=WORKER_JOIN_TIMEOUT_SEC
            )
        except asyncio.TimeoutError:
            if not worker_task.done():
                # 固定超时事件：不声称所有不可控阻塞都能在 5 秒内终止，只记录
                # 本次有界等待已到期、取消标记仍会阻止恢复后的发送。
                logger.warning(
                    "local_adapter.worker_join_timeout timeout_sec=%s",
                    WORKER_JOIN_TIMEOUT_SEC,
                )
            return worker_task.done()
        except BaseException:  # noqa: BLE001 - 清理路径不掩盖取消/超时语义
            return worker_task.done()
        _consume_task_result(worker_task)
        return True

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

        holder = _HttpCallHolder()
        worker_task: Optional[asyncio.Task[Any]] = None
        try:
            if self._sender is not None:
                outcome = self._sender(
                    "POST", url, dict(headers), body, self.timeout_sec
                )
                if asyncio.iscoroutine(outcome) or hasattr(outcome, "__await__"):
                    outcome = await outcome
                status, _response_headers, raw = outcome
            else:
                # 用 create_task 包裹 to_thread，但绝不直接 await 该任务（直接 await
                # 会把取消传播给包装任务并立刻返回，不能证明线程已退出）。shield
                # 保留真实工作任务，取消分支先置取消标记、shutdown 在途 socket，
                # 再有界等待并核实线程真正退出后才传播取消语义。
                worker_task = asyncio.create_task(
                    asyncio.to_thread(
                        self._send_sync, request_path, headers, body, holder
                    )
                )
                worker_task.add_done_callback(_consume_task_result)
                status, _response_headers, raw = await asyncio.shield(worker_task)
        except asyncio.CancelledError:
            # 取消不等于线程终止：先发终止信号并关闭在途连接，再等待真实工作
            # 线程退出（有界）；超时未退出时取消标记仍阻止其建连后发送请求。
            holder.cancel()
            if worker_task is not None:
                await self._await_worker_exit(worker_task)
            raise
        except _CallCancelledError:
            holder.cancel()
            if worker_task is not None:
                await self._await_worker_exit(worker_task)
            raise asyncio.CancelledError() from None
        except ProviderError:
            holder.cancel()
            if worker_task is not None:
                await self._await_worker_exit(worker_task)
            raise
        except (TimeoutError, socket.timeout) as exc:
            # 连接/读取超时：工作线程已因 socket 超时退出（或取消标记阻止继续），
            # 只报固定安全码，不回显底层异常文本。
            holder.cancel()
            if worker_task is not None:
                await self._await_worker_exit(worker_task)
            raise ProviderError(
                "model_timeout",
                "本地模型 HTTP 响应超时，可稍后重试",
                retryable=True,
                http_status=504,
            ) from exc
        except (OSError, http.client.HTTPException) as exc:
            # 连接被拒/DNS/协议错误：只报固定安全码，不回显底层地址或异常文本，
            # 也不存在任何外部主机回退。
            holder.cancel()
            if worker_task is not None:
                await self._await_worker_exit(worker_task)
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
