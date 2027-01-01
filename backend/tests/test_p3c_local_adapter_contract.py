"""P3c 本地模型适配器三项 P1 修复 + 回环 HTTP transport 回归（SQLite/进程内）。

覆盖（全部合成数据，不访问外网、不调用真实模型）：

1. 启用 local 但 endpoint 非法：建批次前受控预检失败，零批次/零草稿，修正配置后
   同一请求键可立即提交；
2. transport 返回 refused + 合成自由文本 error_code：409 零稿，固定
   ``model_refused`` 落库；marker 在响应、轮询、重放、导出、日志均不可见；
3. 未知 status / 字符串 prompt_tokens / 负 total_tokens：适配器与服务端最终
   写入守卫均受控失败、零稿（PostgreSQL 回归见
   ``test_p3c_local_adapter_postgres.py``）；
4. ``LoopbackHttpTransport`` 仅回环、不跟随重定向、无外部回退、拒绝覆盖字段；
   进程内 ``127.0.0.1:0`` 模拟 HTTP 服务验证路由、超时、取消与双稿原子性。
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List

import pytest

from src.models.personal_writing import (
    PersonalWritingGenerationBatch,
    PersonalWritingVersion,
)
from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_writing_service as writing_svc
from src.services.personal_local_model_adapter import (
    DEFAULT_LOCAL_ENDPOINT,
    LocalModelAdapter,
    LoopbackHttpTransport,
)
from test_p3a_b2b01_generation_batches import _gen_payload, _setup_writing
from test_p3a_local_model_adapter_offline import (
    FakeLocalTransport,
    _local_settings,
)
from test_p3a_writing import env  # noqa: F401  # pytest fixture

MARKER = "SYNTH_PRIVATE_ERROR_444"


@pytest.fixture(autouse=True)
def _reset_generation_globals():
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)
    yield
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)


# ---------------------------------------------------------------------------
# 进程内回环模拟 HTTP 服务（仅绑定 127.0.0.1 随机端口）
# ---------------------------------------------------------------------------


class _SynthModelHandler(BaseHTTPRequestHandler):
    server_version = "SynthLoopback/1.0"

    def log_message(self, *args: Any) -> None:  # 静音测试服务器日志
        return

    def _read_body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            data = {}
        self.server.requests.append(  # type: ignore[attr-defined]
            {
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "payload": data,
            }
        )
        return data if isinstance(data, dict) else {}

    def do_POST(self) -> None:  # noqa: N802
        payload = self._read_body()
        mode = getattr(self.server, "mode", "ok")
        if mode == "redirect":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/elsewhere")
            self.end_headers()
            return
        if mode == "slow":
            time.sleep(1.5)
        status_code = int(getattr(self.server, "status_code", 200))
        if status_code != 200:
            body = b"{}"
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        # 复用确定性离线模拟器生成合成双稿（在服务线程内独立事件循环）。
        result = asyncio.run(
            gen_provider.SimulatedGenerationModel().generate(request=payload)
        )
        body = json.dumps(dataclasses.asdict(result), ensure_ascii=False).encode(
            "utf-8"
        )
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _LoopbackModelServer:
    def __init__(self, *, mode: str = "ok", status_code: int = 200):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _SynthModelHandler)
        self.httpd.daemon_threads = True
        self.httpd.mode = mode
        self.httpd.status_code = status_code
        self.httpd.requests: List[Dict[str, Any]] = []
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    @property
    def requests(self) -> List[Dict[str, Any]]:
        return self.httpd.requests

    def __enter__(self) -> "_LoopbackModelServer":
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


# ---------------------------------------------------------------------------
# P1-1：非法 endpoint 建批次前预检
# ---------------------------------------------------------------------------


def test_invalid_endpoint_preflight_creates_no_batch_and_retry_succeeds(env):
    _local_settings(local_endpoint="invalid-endpoint")
    client, _, snap, _, wid, outline = _setup_writing(
        env, req_prefix="p3c-preflight"
    )
    payload = _gen_payload(
        snap, outline, req_id="p3c-preflight-1", route="local"
    )

    response = client.post(f"/api/personal/writings/{wid}/generate", json=payload)
    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "model_invalid_request"
    # 预检失败不返回批次账本，也没有任何活跃批次残留。
    assert "batch" not in detail
    assert (
        env["session"].query(PersonalWritingGenerationBatch).count() == 0
    )
    assert (
        env["session"]
        .query(PersonalWritingVersion)
        .filter_by(writing_id=wid, kind="draft")
        .count()
        == 0
    )

    # 模拟连接归还：清理失败请求的只读事务，修正配置后同一请求键立即提交。
    env["session"].rollback()
    _local_settings()
    gen_provider.set_test_provider(
        LocalModelAdapter(transport=FakeLocalTransport())
    )

    retry = client.post(f"/api/personal/writings/{wid}/generate", json=payload)
    assert retry.status_code == 201, retry.text
    body = retry.json()
    assert body["batch"]["status"] == "succeeded"
    assert len(body["versions_summary"]) == 2
    assert (
        env["session"]
        .query(PersonalWritingVersion)
        .filter_by(writing_id=wid, kind="draft")
        .count()
        == 2
    )


def test_factory_without_injected_transport_still_unavailable(env):
    # 锁定边界：即使开关/白名单/适配器开关全部打开，工厂默认不注入真实 transport，
    # 适配器 generate 仍在任何网络调用前返回 503（批次走既有终态收敛）。
    settings = _local_settings()
    provider = gen_provider.get_provider(settings, "local")
    assert isinstance(provider, LocalModelAdapter)
    assert provider.transport is None

    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="p3c-nohttp")
    response = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="p3c-nohttp-1", route="local"),
    )
    assert response.status_code == 503, response.text
    assert response.json()["detail"]["code"] == "model_unavailable"
    assert (
        env["session"]
        .query(PersonalWritingVersion)
        .filter_by(writing_id=wid, kind="draft")
        .count()
        == 0
    )


# ---------------------------------------------------------------------------
# P1-2：refused 自由文本 error_code 不得落库/外露
# ---------------------------------------------------------------------------


def test_refused_free_text_error_code_hidden_everywhere(env, caplog):
    _local_settings()

    async def refused_transport(payload: Dict[str, Any]):
        return {
            "status": "refused",
            "variants": {},
            "error_code": MARKER,
        }

    gen_provider.set_test_provider(
        LocalModelAdapter(transport=refused_transport)
    )
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="p3c-refuse")
    payload = _gen_payload(
        snap, outline, req_id="p3c-refuse-1", route="local"
    )

    with caplog.at_level(logging.DEBUG, logger="rag_system"):
        response = client.post(
            f"/api/personal/writings/{wid}/generate", json=payload
        )

    assert response.status_code == 409, response.text
    assert MARKER not in response.text
    assert response.json()["detail"]["code"] == "model_refused"

    row = env["session"].query(PersonalWritingGenerationBatch).one()
    assert row.status == "failed"
    assert row.error_code == "model_refused"
    assert MARKER not in (row.error_message or "")
    assert MARKER not in json.dumps(row.progress or {}, ensure_ascii=False)
    assert (
        env["session"]
        .query(PersonalWritingVersion)
        .filter_by(writing_id=wid, kind="draft")
        .count()
        == 0
    )

    # 轮询响应不可见 marker，且错误码为固定枚举。
    poll = client.get(
        f"/api/personal/writings/{wid}/generation-batches/{row.id}"
    )
    assert poll.status_code == 200, poll.text
    assert MARKER not in poll.text
    assert poll.json()["batch"]["error_code"] == "model_refused"

    # 同键重放（failed 批次重放返回 200 replay 体）同样不可见。
    replay = client.post(f"/api/personal/writings/{wid}/generate", json=payload)
    assert replay.status_code == 200, replay.text
    assert replay.json().get("replay") is True
    assert MARKER not in replay.text

    # 账号导出（含 generation_batches 元数据）不可见。
    exported = asyncio.run(
        writing_svc.export_personal_writings(env["db"], user_id=env["user_a"])
    )
    assert MARKER not in json.dumps(exported, ensure_ascii=False, default=str)

    # 单作品 JSON 导出不可见。
    writing_export = client.get(
        f"/api/personal/writings/{wid}/export?format=json"
    )
    assert writing_export.status_code == 200, writing_export.text
    assert MARKER not in writing_export.text

    # 日志不可见（服务层统一固定文案，不记录 provider 自由文本）。
    assert MARKER not in caplog.text


def test_adapter_coerces_refused_error_code_to_fixed_enum():
    result = LocalModelAdapter._coerce_result(
        {
            "status": "refused",
            "variants": {},
            "error_code": MARKER,
        }
    )
    assert result.status == "refused"
    assert result.error_code == "model_refused"

    # 直接注入 ProviderResult 对象也必须被归一化。
    obj = gen_provider.ProviderResult(
        status="refused", variants={}, error_code=MARKER
    )
    normalized = LocalModelAdapter._coerce_result(obj)
    assert normalized.error_code == "model_refused"


# ---------------------------------------------------------------------------
# P1-3：响应契约严格校验（适配器 + 服务端守卫）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        {"status": "unexpected", "variants": {}},
        {
            "status": "ok",
            "variants": {"original_voice": {"paragraphs": []}},
            "token_usage": {"prompt_tokens": "not-an-integer"},
        },
        {
            "status": "ok",
            "variants": {"original_voice": {"paragraphs": []}},
            "token_usage": {"total_tokens": -10},
        },
        {
            "status": "ok",
            "variants": {"original_voice": {"paragraphs": []}},
            "token_usage": {"total_tokens": True},
        },
        {"status": "ok", "variants": ["not-a-dict"]},
    ],
)
def test_adapter_coerce_rejects_invalid_contract(raw):
    with pytest.raises(gen_provider.ProviderError) as exc_info:
        LocalModelAdapter._coerce_result(raw)
    assert exc_info.value.code == "model_invalid_response"


class _MutateResultProvider(gen_provider.GenerationModelProvider):
    """绕过适配器直接注入被污染的 ProviderResult 对象，验证服务端最终守卫。"""

    def __init__(self, mutate):
        self._mutate = mutate

    async def generate(self, *, request):
        result = await FakeLocalTransport()(request)
        self._mutate(result)
        return result


@pytest.mark.parametrize(
    "mutate_name",
    ["unknown_status", "string_prompt_tokens", "negative_total_tokens"],
)
def test_service_guard_rejects_polluted_provider_result_zero_drafts(
    env, mutate_name
):
    _local_settings()

    def _mutate(result: gen_provider.ProviderResult) -> None:
        if mutate_name == "unknown_status":
            result.status = "unexpected"
        elif mutate_name == "string_prompt_tokens":
            result.token_usage = {
                "prompt_tokens": "not-an-integer",
                "total_tokens": 1,
            }
        else:
            result.token_usage = {"total_tokens": -10}

    gen_provider.set_test_provider(_MutateResultProvider(_mutate))
    client, _, snap, _, wid, outline = _setup_writing(
        env, req_prefix=f"p3c-contract-{mutate_name}"
    )
    response = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(
            snap, outline, req_id=f"p3c-contract-{mutate_name}-1", route="local"
        ),
    )
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "model_invalid_response"
    assert detail["batch"]["status"] == "failed"
    assert detail["versions_summary"] == []

    row = env["session"].query(PersonalWritingGenerationBatch).one()
    assert row.status == "failed"
    assert row.error_code == "model_invalid_response"
    assert (
        env["session"]
        .query(PersonalWritingVersion)
        .filter_by(writing_id=wid, kind="draft")
        .count()
        == 0
    )


def test_service_dict_contract_violation_fails_zero_drafts(env):
    _local_settings()

    async def bad_transport(payload: Dict[str, Any]):
        return {
            "status": "ok",
            "variants": {"original_voice": {"title": "x", "paragraphs": []}},
            "token_usage": {"prompt_tokens": "bad", "total_tokens": -1},
        }

    gen_provider.set_test_provider(
        LocalModelAdapter(transport=bad_transport)
    )
    client, _, snap, _, wid, outline = _setup_writing(
        env, req_prefix="p3c-contract-dict"
    )
    response = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(
            snap, outline, req_id="p3c-contract-dict-1", route="local"
        ),
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "model_invalid_response"
    assert (
        env["session"]
        .query(PersonalWritingVersion)
        .filter_by(writing_id=wid, kind="draft")
        .count()
        == 0
    )


# ---------------------------------------------------------------------------
# P1-4：真实回环 HTTP transport 安全边界与模拟 HTTP 验证
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://example.com:11434",
        "https://8.8.8.8/v1",
        "http://user:secret@127.0.0.1:11434",
        "http://127.0.0.1:11434?api_key=secret",
        "http://127.0.0.1:11434#frag",
        "ftp://127.0.0.1:11434",
    ],
)
def test_http_transport_rejects_unsafe_endpoint(endpoint):
    with pytest.raises(gen_provider.ProviderError):
        LoopbackHttpTransport(endpoint)


def test_http_transport_rejects_request_overrides_before_send():
    calls: List[Any] = []

    def sender(*args: Any):
        calls.append(args)
        return 200, {}, b'{"status":"ok","variants":{}}'

    transport = LoopbackHttpTransport(
        DEFAULT_LOCAL_ENDPOINT, sender=sender
    )
    with pytest.raises(gen_provider.ProviderError) as exc_info:
        asyncio.run(
            transport(
                {
                    "variants": ["original_voice"],
                    "endpoint": "http://example.com",
                    "base_url": "http://example.com",
                    "model": "external-model",
                    "api_key": "secret",
                    "authorization": "Bearer secret",
                }
            )
        )
    assert exc_info.value.code == "model_invalid_request"
    assert calls == []


def test_http_transport_does_not_follow_redirects():
    calls: List[str] = []

    def sender(method, url, headers, body, timeout):
        calls.append(url)
        return 302, {"Location": "http://127.0.0.1:1/elsewhere"}, b""

    transport = LoopbackHttpTransport(
        "http://127.0.0.1:11434", sender=sender
    )
    with pytest.raises(gen_provider.ProviderError) as exc_info:
        asyncio.run(transport({"variants": ["original_voice"]}))
    assert exc_info.value.code == "model_invalid_response"
    # 只发一次 POST，绝不跟随 Location（即使是回环地址）。
    assert len(calls) == 1


def test_http_transport_maps_connection_failure_without_external_fallback():
    def sender(*args: Any):
        raise OSError("connection refused")

    transport = LoopbackHttpTransport(
        "http://127.0.0.1:11434", sender=sender
    )
    with pytest.raises(gen_provider.ProviderError) as exc_info:
        asyncio.run(transport({"variants": ["original_voice"]}))
    assert exc_info.value.code == "model_unavailable"
    assert exc_info.value.http_status == 503


async def test_http_transport_async_sender_cancel_propagates():
    entered = asyncio.Event()

    async def sender(*args: Any):
        entered.set()
        await asyncio.Event().wait()

    transport = LoopbackHttpTransport(
        "http://127.0.0.1:11434", sender=sender
    )
    adapter = LocalModelAdapter(transport=transport, timeout_sec=30)

    async def cancel_check() -> bool:
        return entered.is_set()

    task = asyncio.create_task(
        adapter.generate(
            request={
                "variants": ["original_voice"],
                "cancel_check": cancel_check,
            }
        )
    )
    await entered.wait()
    with pytest.raises(gen_provider.ProviderError) as exc_info:
        await task
    assert exc_info.value.code == "cancelled_by_user"


def test_http_transport_real_loopback_server_routing_and_payload():
    with _LoopbackModelServer() as server:
        transport = LoopbackHttpTransport(
            server.base_url,
            model="synth-http-model",
            timeout_sec=10,
        )
        result = asyncio.run(
            transport(
                {
                    "variants": ["original_voice", "literary_prose"],
                    "trusted_title": "合成作品",
                    "materials": [],
                    "cancel_check": lambda: None,
                }
            )
        )
        assert result["status"] == "ok"
        assert set(result["variants"]) == {
            "original_voice",
            "literary_prose",
        }
        assert len(server.requests) == 1
        recorded = server.requests[0]
        assert recorded["path"] == "/v1/generate"
        assert recorded["headers"].get("content-type", "").startswith(
            "application/json"
        )
        assert "authorization" not in recorded["headers"]
        assert recorded["payload"]["model"] == "synth-http-model"
        assert "cancel_check" not in recorded["payload"]
        assert "api_key" not in recorded["payload"]


def test_http_transport_real_loopback_timeout_maps_504():
    with _LoopbackModelServer(mode="slow") as server:
        transport = LoopbackHttpTransport(
            server.base_url, timeout_sec=0.3
        )
        with pytest.raises(gen_provider.ProviderError) as exc_info:
            asyncio.run(transport({"variants": ["original_voice"]}))
        assert exc_info.value.code == "model_timeout"
        assert exc_info.value.http_status == 504


def test_service_over_real_loopback_http_success_atomic_two_drafts(env):
    _local_settings()
    with _LoopbackModelServer() as server:
        transport = LoopbackHttpTransport(
            server.base_url, model="synth-http-model", timeout_sec=30
        )
        gen_provider.set_test_provider(
            LocalModelAdapter(transport=transport, timeout_sec=30)
        )
        client, _, snap, _, wid, outline = _setup_writing(
            env, req_prefix="p3c-http-ok"
        )
        response = client.post(
            f"/api/personal/writings/{wid}/generate",
            json=_gen_payload(
                snap, outline, req_id="p3c-http-ok-1", route="local"
            ),
        )
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["batch"]["status"] == "succeeded"
        assert len(body["versions_summary"]) == 2
        assert (
            env["session"]
            .query(PersonalWritingVersion)
            .filter_by(writing_id=wid, kind="draft")
            .count()
            == 2
        )
        # 服务端确实收到一次回环 POST，且没有鉴权头。
        assert len(server.requests) == 1
        assert "authorization" not in server.requests[0]["headers"]


def test_service_over_real_loopback_http_500_zero_drafts(env):
    _local_settings()
    with _LoopbackModelServer(status_code=500) as server:
        transport = LoopbackHttpTransport(
            server.base_url, timeout_sec=10
        )
        gen_provider.set_test_provider(
            LocalModelAdapter(transport=transport, timeout_sec=10)
        )
        client, _, snap, _, wid, outline = _setup_writing(
            env, req_prefix="p3c-http-500"
        )
        response = client.post(
            f"/api/personal/writings/{wid}/generate",
            json=_gen_payload(
                snap, outline, req_id="p3c-http-500-1", route="local"
            ),
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["code"] == "model_invalid_response"
        assert (
            env["session"]
            .query(PersonalWritingVersion)
            .filter_by(writing_id=wid, kind="draft")
            .count()
            == 0
        )
