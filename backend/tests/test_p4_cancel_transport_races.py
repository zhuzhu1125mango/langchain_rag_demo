"""P4 取消分层回归：取消早于连接/建连中不得发送；阻塞读/超时/正常返回线程退出。

全部使用 127.0.0.1:0 进程内模拟 HTTP 服务与合成数据，不访问外网、不调用真实模型。
复核反例来源：`.local/project-assistant/review-4ba3499f/cancel_probe.py`。
"""

from __future__ import annotations

import asyncio
import http.client
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List
from unittest.mock import patch

import pytest

from src.models.personal_writing import (
    PersonalWritingGenerationBatch,
    PersonalWritingVersion,
)
from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_writing_service as service
from src.services.personal_local_model_adapter import (
    LocalModelAdapter,
    LoopbackHttpTransport,
)
from test_p3a_b2b01_generation_batches import _gen_payload, _setup_writing
from test_p3a_local_model_adapter_offline import _local_settings
from test_p3a_writing import env  # noqa: F401  # pytest fixture


@pytest.fixture(autouse=True)
def _reset_generation_globals():
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)
    yield
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)


class _CancelProbeHandler(BaseHTTPRequestHandler):
    server_version = "P4CancelProbe/1.0"

    def log_message(self, *args: Any) -> None:
        return

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self.server.received += 1  # type: ignore[attr-defined]
        self.server.received_event.set()  # type: ignore[attr-defined]
        mode = getattr(self.server, "mode", "ok")
        if mode == "hang":
            # 读完请求后不返回响应；阻塞等待客户端 shutdown/close 再退出。
            self.connection.settimeout(0.05)
            while not self.server.stop_event.is_set():  # type: ignore[attr-defined]
                try:
                    if self.connection.recv(1) == b"":
                        break
                except TimeoutError:
                    continue
                except OSError:
                    break
            self.server.closed_event.set()  # type: ignore[attr-defined]
            return
        body = b'{"status":"ok","variants":{}}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass


class _CancelProbeServer:
    def __init__(self, *, mode: str = "ok"):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _CancelProbeHandler)
        self.httpd.daemon_threads = True
        self.httpd.mode = mode
        self.httpd.received = 0
        self.httpd.received_event = threading.Event()
        self.httpd.closed_event = threading.Event()
        self.httpd.stop_event = threading.Event()
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    @property
    def received(self) -> int:
        return int(self.httpd.received)

    @property
    def received_event(self) -> threading.Event:
        return self.httpd.received_event

    @property
    def closed_event(self) -> threading.Event:
        return self.httpd.closed_event

    def __enter__(self) -> "_CancelProbeServer":
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.httpd.stop_event.set()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


class _TrackingTransport(LoopbackHttpTransport):
    """记录真实工作线程（_send_sync）是否已退出，可选在建连前等待闸门。"""

    def __init__(self, endpoint: str, *, gate: threading.Event | None = None, **kwargs):
        super().__init__(endpoint, **kwargs)
        self.done = threading.Event()
        self.worker_started = threading.Event()
        self._gate = gate

    def _send_sync(self, *args: Any, **kwargs: Any):
        self.worker_started.set()
        try:
            if self._gate is not None:
                assert self._gate.wait(5)
            return super()._send_sync(*args, **kwargs)
        finally:
            self.done.set()


def test_cancel_before_connect_sends_nothing_and_joins_worker():
    gate = threading.Event()
    with _CancelProbeServer() as server:
        transport = _TrackingTransport(server.base_url, gate=gate, timeout_sec=3)

        async def _run():
            task = asyncio.create_task(transport({"variants": ["original_voice"]}))
            assert await asyncio.to_thread(transport.worker_started.wait, 3)
            task.cancel()
            # 取消处理器必须等待工作线程；0.2s 后释放线程，让它观察到取消标记。
            asyncio.get_running_loop().call_later(0.2, gate.set)
            with pytest.raises(asyncio.CancelledError):
                await task
            # 取消返回时真实工作线程已退出（不是仅包装任务被取消）。
            assert transport.done.is_set()

        asyncio.run(_run())
        assert server.received == 0


def test_cancel_during_connect_sends_nothing_and_joins_worker():
    waiting = threading.Event()
    release = threading.Event()
    original_connect = http.client.HTTPConnection.connect

    def slow_connect(conn):
        waiting.set()
        assert release.wait(5)
        return original_connect(conn)

    with _CancelProbeServer() as server:
        transport = _TrackingTransport(server.base_url, timeout_sec=3)
        with patch.object(http.client.HTTPConnection, "connect", slow_connect):
            async def _run():
                task = asyncio.create_task(transport({"variants": ["original_voice"]}))
                assert await asyncio.to_thread(waiting.wait, 3)
                task.cancel()
                asyncio.get_running_loop().call_later(0.2, release.set)
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert transport.done.is_set()

            asyncio.run(_run())
            assert server.received == 0


def test_cancel_during_blocking_read_joins_worker_and_closes_socket():
    with _CancelProbeServer(mode="hang") as server:
        transport = _TrackingTransport(server.base_url, timeout_sec=10)

        async def _run():
            task = asyncio.create_task(transport({"variants": ["original_voice"]}))
            assert await asyncio.to_thread(server.received_event.wait, 3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert transport.done.is_set()

        asyncio.run(_run())
        assert server.received == 1
        assert server.closed_event.wait(3)


def test_timeout_joins_worker_and_closes_socket():
    with _CancelProbeServer(mode="hang") as server:
        transport = _TrackingTransport(server.base_url, timeout_sec=10)
        adapter = LocalModelAdapter(transport=transport, timeout_sec=0.2)

        async def _run():
            with pytest.raises(gen_provider.ProviderError) as exc_info:
                await adapter.generate(request={"variants": ["original_voice"]})
            assert exc_info.value.code == "model_timeout"
            assert exc_info.value.http_status == 504
            assert transport.done.is_set()

        asyncio.run(_run())
        assert server.received == 1
        assert server.closed_event.wait(3)


def test_normal_return_worker_already_exited():
    with _CancelProbeServer() as server:
        transport = _TrackingTransport(server.base_url, timeout_sec=3)
        result = asyncio.run(transport({"variants": ["original_voice"]}))
        assert result["status"] == "ok"
        assert transport.done.is_set()
        assert server.received == 1


def test_service_cancel_before_connect_leaves_no_draft_and_no_worker(env):
    """服务层取消：取消键已落库后 worker 才被放行，服务端计数 0、零草稿、线程退出。"""

    gate = threading.Event()
    with _CancelProbeServer() as server:
        transport = _TrackingTransport(server.base_url, gate=gate, timeout_sec=30)
        adapter = LocalModelAdapter(transport=transport, timeout_sec=30)
        _local_settings()
        gen_provider.set_test_provider(adapter)
        client, _, snap, _, wid, outline = _setup_writing(
            env, req_prefix="p4-cancel-service"
        )
        payload = _gen_payload(
            snap, outline, req_id="p4-cancel-service-1", route="local"
        )

        async def _run():
            task = asyncio.create_task(
                service.generate(
                    env["db"],
                    user_id=env["user_a"],
                    writing_id=wid,
                    payload=payload,
                )
            )
            assert await asyncio.to_thread(transport.worker_started.wait, 5)
            batch = None
            for _ in range(100):
                batch = (
                    env["session"]
                    .query(PersonalWritingGenerationBatch)
                    .filter_by(writing_id=wid)
                    .order_by(PersonalWritingGenerationBatch.created_at.desc())
                    .first()
                )
                if batch is not None and batch.status == "running":
                    break
                await asyncio.sleep(0.02)
            assert batch is not None and batch.status == "running"

            cancel_result = await service.cancel_batch(
                env["db"],
                user_id=env["user_a"],
                writing_id=wid,
                batch_id=batch.id,
                payload={"client_request_id": "p4-cancel-service-key"},
            )
            assert cancel_result.status_code == 200
            # 让适配器的 50ms cancel_check 轮询发出取消并进入线程等待。
            await asyncio.sleep(0.3)
            gate.set()
            with pytest.raises(service.PersonalWritingError) as exc_info:
                await task
            return exc_info.value, batch.id

        error, batch_id = asyncio.run(_run())
        assert error.code == "batch_cancelled"
        assert error.extra["batch"]["status"] == "cancelled"
        assert error.extra["versions_summary"] == []
        assert transport.done.is_set()
        assert server.received == 0
        row = env["session"].get(PersonalWritingGenerationBatch, batch_id)
        assert row.status == "cancelled"
        assert (
            env["session"]
            .query(PersonalWritingVersion)
            .filter_by(writing_id=wid, kind="draft")
            .count()
            == 0
        )
