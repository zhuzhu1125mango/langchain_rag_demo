"""P4 本地适配器/服务层边缘 P1 回归（SQLite + 进程内 loopback 模拟 HTTP）。

覆盖复核 review-b268bab2 新增反例（全部合成数据，不访问外网、不调用真实模型）：

1. 统一结果结构检查早于第一次字段读取：直接 provider 返回 ``status=[]``、
   非空 list variants、``None`` 等均固定码落 failed、零稿、可轮询、同键重放稳定、
   新键可立即提交；合法 dict 结果也能被归一化接受；
2. token/费用持久化范围：三个 token 计数 0..2147483647（PG Integer），费用
   0..2^63-1（PG BigInteger）；拒绝 bool/负数/字符串/超界；最大合法值可落库；
   SQLite 2**70 同会话回滚可见性陷阱由新会话验证排除；
3. 批次终态写入失败注入：回滚外层事务 + 独立短事务复核执行权后收敛 failed，
   绝不出现“草稿已提交但批次仍 running”；
4. 非法端口（localhost / 127.0.0.1 / [::1] / 非数字 / 0 / 65536）统一建批次前
   400、零批次零调用，修正配置后同键可成功；
5. LoopbackHttpTransport 响应大小上限；分别验证 to_thread 等待任务取消与底层
   HTTP 调用（socket）实际终止。

PostgreSQL 17 独占库回归见 ``test_p4_adapter_edge_postgres.py``。
"""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict

import pytest
from sqlalchemy.orm import Session

from src.models.personal_writing import (
    PersonalWritingGenerationBatch,
    PersonalWritingVersion,
)
from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_writing_service as writing_svc
from src.services import personal_local_model_adapter as adapter_mod
from src.services.personal_local_model_adapter import (
    LocalModelAdapter,
    LoopbackHttpTransport,
    validate_loopback_endpoint,
)

# 修复前尚无大小上限常量；用默认值让测试先以 red 运行。
MAX_RESPONSE_BYTES = getattr(adapter_mod, "MAX_RESPONSE_BYTES", 2 * 1024 * 1024)
from test_p3a_b2b01_generation_batches import _gen_payload, _setup_writing
from test_p3a_local_model_adapter_offline import (
    FakeLocalTransport,
    _local_settings,
)
from test_p3a_writing import env  # noqa: F401  # pytest fixture

INT32_MAX = 2_147_483_647
INT64_MAX = 9_223_372_036_854_775_807


@pytest.fixture(autouse=True)
def _reset_generation_globals():
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)
    yield
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)


def _new_session(env) -> Session:
    return Session(env["engine"])


# ---------------------------------------------------------------------------
# 1) 结果检查早于读取字段，覆盖 dict/对象与所有变体信封
# ---------------------------------------------------------------------------


class _DirectResultProvider(gen_provider.GenerationModelProvider):
    """绕过适配器，直接返回被污染的结果（含 None / list 等非法形态）。"""

    def __init__(self, mode: str):
        self.mode = mode

    async def generate(self, *, request):
        result = await FakeLocalTransport()(request)
        if self.mode == "status_list":
            result.status = []
        elif self.mode == "variants_list":
            result.variants = [{}]
        elif self.mode == "none_result":
            return None
        elif self.mode == "status_none":
            result.status = None
        elif self.mode == "variant_value_list":
            result.variants = {"original_voice": ["not-a-dict"]}
        return result


@pytest.mark.parametrize(
    "mode",
    [
        "status_list",
        "variants_list",
        "none_result",
        "status_none",
        "variant_value_list",
    ],
)
def test_malformed_direct_result_fails_before_field_read(env, mode):
    _local_settings()
    gen_provider.set_test_provider(_DirectResultProvider(mode))
    client, _, snap, _, wid, outline = _setup_writing(
        env, req_prefix=f"p4-shape-{mode}"
    )
    payload = _gen_payload(snap, outline, req_id=f"p4-shape-{mode}-1", route="local")

    response = client.post(f"/api/personal/writings/{wid}/generate", json=payload)
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "model_invalid_response"
    assert detail["batch"]["status"] == "failed"
    assert detail["versions_summary"] == []

    # 新会话验证：批次 failed、零草稿（不依赖请求会话的回滚可见性）。
    session2 = _new_session(env)
    try:
        row = session2.query(PersonalWritingGenerationBatch).one()
        assert row.status == "failed"
        assert row.error_code == "model_invalid_response"
        assert (
            session2.query(PersonalWritingVersion)
            .filter_by(writing_id=wid, kind="draft")
            .count()
            == 0
        )
        batch_id = row.id
    finally:
        session2.close()

    # 可轮询。
    poll = client.get(f"/api/personal/writings/{wid}/generation-batches/{batch_id}")
    assert poll.status_code == 200, poll.text
    assert poll.json()["batch"]["status"] == "failed"
    assert poll.json()["batch"]["error_code"] == "model_invalid_response"

    # 同键稳定重放：返回既有 failed 批次（200 replay），不新增批次/草稿。
    replay = client.post(f"/api/personal/writings/{wid}/generate", json=payload)
    assert replay.status_code == 200, replay.text
    assert replay.json().get("replay") is True
    assert replay.json()["batch"]["id"] == batch_id

    # 新键在修正 provider 后可立即提交成功。
    gen_provider.set_test_provider(LocalModelAdapter(transport=FakeLocalTransport()))
    ok_payload = _gen_payload(snap, outline, req_id=f"p4-shape-{mode}-2", route="local")
    ok = client.post(f"/api/personal/writings/{wid}/generate", json=ok_payload)
    assert ok.status_code == 201, ok.text
    assert ok.json()["batch"]["status"] == "succeeded"
    assert len(ok.json()["versions_summary"]) == 2


def test_service_accepts_valid_dict_provider_result(env):
    """直接 provider 返回合规 dict（非 ProviderResult 对象）也应被归一化接受。"""

    class DictProvider(gen_provider.GenerationModelProvider):
        async def generate(self, *, request):
            result = await FakeLocalTransport()(request)
            return {
                "status": result.status,
                "variants": result.variants,
                "token_usage": result.token_usage,
            }

    _local_settings()
    gen_provider.set_test_provider(DictProvider())
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="p4-dict")
    response = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="p4-dict-1", route="local"),
    )
    assert response.status_code == 201, response.text
    assert response.json()["batch"]["status"] == "succeeded"
    assert len(response.json()["versions_summary"]) == 2


# ---------------------------------------------------------------------------
# 2) token / 费用范围
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "usage",
    [
        {"total_tokens": INT32_MAX + 1},
        {"prompt_tokens": INT32_MAX + 1},
        {"completion_tokens": INT32_MAX + 1},
        {"total_tokens": -1},
        {"total_tokens": "12"},
        {"total_tokens": True},
        {"estimated_cost_micros": INT64_MAX + 1},
        {"estimated_cost_micros": -1},
        {"estimated_cost_micros": "1"},
    ],
)
def test_shared_token_validator_rejects_out_of_range(usage):
    with pytest.raises(gen_provider.ProviderError) as exc_info:
        gen_provider.validate_token_usage(usage)
    assert exc_info.value.code == "model_invalid_response"


def test_shared_token_validator_accepts_boundaries():
    normalized = gen_provider.validate_token_usage(
        {
            "prompt_tokens": INT32_MAX,
            "completion_tokens": INT32_MAX,
            "total_tokens": INT32_MAX,
            "estimated_cost_micros": INT64_MAX,
        }
    )
    assert normalized["total_tokens"] == INT32_MAX
    assert normalized["estimated_cost_micros"] == INT64_MAX
    assert gen_provider.validate_token_usage(None) == {}


class _TokenProvider(gen_provider.GenerationModelProvider):
    def __init__(self, usage: Dict[str, Any]):
        self._usage = usage

    async def generate(self, *, request):
        result = await FakeLocalTransport()(request)
        result.token_usage = dict(self._usage)
        return result


@pytest.mark.parametrize(
    "usage",
    [
        {"total_tokens": INT32_MAX + 1},
        {"total_tokens": 2**70},  # SQLite 大整数回滚可见性陷阱
        {"estimated_cost_micros": INT64_MAX + 1},
        {"prompt_tokens": "bad"},
    ],
)
def test_service_token_overflow_fails_zero_drafts_new_session(env, usage):
    _local_settings()
    gen_provider.set_test_provider(_TokenProvider(usage))
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="p4-tok-bad")
    response = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="p4-tok-bad-1", route="local"),
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "model_invalid_response"

    # 请求会话先回滚，再用全新 Session 认定零稿与 failed 批次。
    env["session"].rollback()
    session2 = _new_session(env)
    try:
        row = session2.query(PersonalWritingGenerationBatch).one()
        assert row.status == "failed"
        assert row.error_code == "model_invalid_response"
        assert (
            session2.query(PersonalWritingVersion)
            .filter_by(writing_id=wid, kind="draft")
            .count()
            == 0
        )
    finally:
        session2.close()


def test_service_max_token_values_persist(env):
    _local_settings()
    usage = {
        "prompt_tokens": INT32_MAX,
        "completion_tokens": INT32_MAX,
        "total_tokens": INT32_MAX,
        "estimated_cost_micros": INT64_MAX,
    }
    gen_provider.set_test_provider(_TokenProvider(usage))
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="p4-tok-max")
    response = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="p4-tok-max-1", route="local"),
    )
    assert response.status_code == 201, response.text

    session2 = _new_session(env)
    try:
        row = session2.query(PersonalWritingGenerationBatch).one()
        assert row.status == "succeeded"
        assert row.prompt_tokens == INT32_MAX
        assert row.completion_tokens == INT32_MAX
        assert row.total_tokens == INT32_MAX
        assert row.estimated_cost_micros == INT64_MAX
        assert (
            session2.query(PersonalWritingVersion)
            .filter_by(writing_id=wid, kind="draft")
            .count()
            == 2
        )
    finally:
        session2.close()


def test_adapter_coerce_applies_same_token_range():
    with pytest.raises(gen_provider.ProviderError):
        LocalModelAdapter._coerce_result(
            {
                "status": "ok",
                "variants": {"original_voice": {"paragraphs": []}},
                "token_usage": {"total_tokens": INT32_MAX + 1},
            }
        )


# ---------------------------------------------------------------------------
# 3) 终态写入失败：回滚 + 独立短事务收敛，不留活动批次/已提交草稿
# ---------------------------------------------------------------------------


def test_terminal_commit_failure_rolls_back_and_converges(env, monkeypatch):
    _local_settings()
    gen_provider.set_test_provider(LocalModelAdapter(transport=FakeLocalTransport()))
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="p4-commit-fail")
    payload = _gen_payload(snap, outline, req_id="p4-commit-fail-1", route="local")

    # 仅在成功终态 persist 内部的那次 commit 注入失败；收敛短事务的 commit 放行。
    facade = env["db"]
    real_commit = facade.commit
    real_persist = writing_svc._persist_batch_terminal
    state = {"terminal": False}

    async def wrapped_persist(db, batch_id, **kwargs):
        if kwargs.get("status") == "succeeded":
            state["terminal"] = True
        return await real_persist(db, batch_id, **kwargs)

    async def flaky_commit():
        if state["terminal"]:
            state["terminal"] = False
            raise RuntimeError("injected terminal commit failure")
        await real_commit()

    monkeypatch.setattr(writing_svc, "_persist_batch_terminal", wrapped_persist)
    monkeypatch.setattr(facade, "commit", flaky_commit)

    response = client.post(f"/api/personal/writings/{wid}/generate", json=payload)
    assert response.status_code == 502, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "model_persist_failed"
    assert detail["batch"]["status"] == "failed"

    # 全新会话：零草稿（草稿随外层事务回滚/补偿清理），批次已由独立短事务收敛。
    session2 = _new_session(env)
    try:
        row = session2.query(PersonalWritingGenerationBatch).one()
        assert row.status == "failed"
        assert row.error_code == "model_persist_failed"
        assert (
            session2.query(PersonalWritingVersion)
            .filter_by(writing_id=wid, kind="draft")
            .count()
            == 0
        )
    finally:
        session2.close()


def test_terminal_persist_exception_converges_without_drafts(env, monkeypatch):
    _local_settings()
    gen_provider.set_test_provider(LocalModelAdapter(transport=FakeLocalTransport()))
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="p4-persist-fail")
    payload = _gen_payload(snap, outline, req_id="p4-persist-fail-1", route="local")

    real_persist = writing_svc._persist_batch_terminal

    async def flaky_persist(db, batch_id, **kwargs):
        if kwargs.get("status") == "succeeded":
            raise RuntimeError("injected terminal persist failure")
        return await real_persist(db, batch_id, **kwargs)

    monkeypatch.setattr(writing_svc, "_persist_batch_terminal", flaky_persist)

    response = client.post(f"/api/personal/writings/{wid}/generate", json=payload)
    assert response.status_code == 502, response.text
    assert response.json()["detail"]["code"] == "model_persist_failed"

    session2 = _new_session(env)
    try:
        row = session2.query(PersonalWritingGenerationBatch).one()
        assert row.status == "failed"
        assert row.error_code == "model_persist_failed"
        assert (
            session2.query(PersonalWritingVersion)
            .filter_by(writing_id=wid, kind="draft")
            .count()
            == 0
        )
    finally:
        session2.close()


# ---------------------------------------------------------------------------
# 4) 非法端口统一建批次前 400
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://localhost:99999",
        "http://127.0.0.1:99999",
        "http://[::1]:99999",
        "http://localhost:abc",
        "http://127.0.0.1:0",
        "http://127.0.0.1:65536",
        "http://[::1]:-1",
    ],
)
def test_invalid_port_rejected_before_batch(env, endpoint):
    _local_settings(local_endpoint=endpoint)
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="p4-port-bad")
    payload = _gen_payload(snap, outline, req_id="p4-port-bad-1", route="local")

    response = client.post(f"/api/personal/writings/{wid}/generate", json=payload)
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == "model_invalid_request"
    assert env["session"].query(PersonalWritingGenerationBatch).count() == 0
    assert (
        env["session"]
        .query(PersonalWritingVersion)
        .filter_by(writing_id=wid, kind="draft")
        .count()
        == 0
    )

    # 修正配置后同一请求键可立即成功。
    env["session"].rollback()
    _local_settings()
    gen_provider.set_test_provider(LocalModelAdapter(transport=FakeLocalTransport()))
    retry = client.post(f"/api/personal/writings/{wid}/generate", json=payload)
    assert retry.status_code == 201, retry.text
    assert retry.json()["batch"]["status"] == "succeeded"


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://127.0.0.1:1",
        "http://127.0.0.1:65535",
        "http://[::1]:11434",
        "http://127.0.0.1",
    ],
)
def test_valid_literal_ports_pass_validation(endpoint):
    # 不发起连接：仅校验构造期端口收敛。
    transport = LoopbackHttpTransport(endpoint)
    assert transport.endpoint == endpoint


def test_localhost_default_port_passes_with_loopback_resolver():
    def resolver(host, port, type=socket.SOCK_STREAM):
        assert port == 80
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    assert (
        validate_loopback_endpoint("http://localhost", resolver=resolver)
        == "http://localhost"
    )


def test_localhost_explicit_port_validated_before_resolver():
    def resolver(*args, **kwargs):
        raise AssertionError("非法端口不得触发解析/外发")

    with pytest.raises(gen_provider.ProviderError) as exc_info:
        validate_loopback_endpoint("http://localhost:99999", resolver=resolver)
    assert exc_info.value.http_status == 400


# ---------------------------------------------------------------------------
# 5) HTTP transport 响应上限 + 取消语义（等待任务 vs 底层 socket）
# ---------------------------------------------------------------------------


class _P4Handler(BaseHTTPRequestHandler):
    server_version = "P4Loopback/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, *args: Any) -> None:
        return

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        mode = getattr(self.server, "mode", "ok")
        try:
            if mode == "large":
                total = MAX_RESPONSE_BYTES + 4096
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(total))
                self.end_headers()
                chunk = b"x" * 65536
                remaining = total
                while remaining > 0:
                    n = min(len(chunk), remaining)
                    self.wfile.write(chunk[:n])
                    self.wfile.flush()
                    remaining -= n
                return
            if mode == "hang":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.server.entered.set()  # type: ignore[attr-defined]
                for _ in range(200):  # 最长 20s，等待客户端关闭
                    self.wfile.write(b"{}")
                    self.wfile.flush()
                    time.sleep(0.1)
                return
            body = b'{"status":"ok","variants":{}}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            # 客户端取消/关闭连接：服务端线程必须能退出。
            pass
        finally:
            if mode == "hang":
                self.server.closed.set()  # type: ignore[attr-defined]


class _P4Server:
    def __init__(self, *, mode: str):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _P4Handler)
        self.httpd.daemon_threads = True
        self.httpd.mode = mode
        self.httpd.entered = threading.Event()
        self.httpd.closed = threading.Event()
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    def __enter__(self) -> "_P4Server":
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


def test_http_transport_rejects_oversized_response():
    with _P4Server(mode="large") as server:
        transport = LoopbackHttpTransport(server.base_url, timeout_sec=10)
        with pytest.raises(gen_provider.ProviderError) as exc_info:
            asyncio.run(transport({"variants": ["original_voice"]}))
        assert exc_info.value.code == "model_invalid_response"
        assert "大小" in exc_info.value.message


async def test_http_transport_awaiter_task_cancel_propagates():
    """注入 async sender：验证 to_thread/await 等待任务本身可被取消。"""

    entered = asyncio.Event()

    async def sender(*args: Any):
        entered.set()
        await asyncio.Event().wait()

    transport = LoopbackHttpTransport("http://127.0.0.1:11434", sender=sender)
    task = asyncio.create_task(transport({"variants": ["original_voice"]}))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert task.cancelled()


async def test_http_transport_cancel_terminates_underlying_socket():
    """真实回环 HTTP：取消等待任务后，底层阻塞 read 的 HTTP 调用必须实际终止。"""

    with _P4Server(mode="hang") as server:
        transport = LoopbackHttpTransport(server.base_url, timeout_sec=30)
        task = asyncio.create_task(transport({"variants": ["original_voice"]}))
        assert await asyncio.to_thread(server.httpd.entered.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # 客户端关闭 socket 后，服务端阻塞写线程必须在限定时间内退出。
        assert await asyncio.to_thread(server.httpd.closed.wait, 5)
