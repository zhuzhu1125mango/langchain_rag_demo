"""P3a 默认关闭本地模型适配器的离线测试。

全部使用合成 SQLite 数据、脚本化/fake transport 与内存响应；不访问
127.0.0.1 之外的主机，也不发起任何真实 Ollama/OpenAI/HTTP 调用。
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List

import pytest
from src.models.personal_writing import (
    PersonalWritingGenerationBatch,
    PersonalWritingVersion,
)
from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_writing_service as service
from src.services.personal_local_model_adapter import (
    DEFAULT_LOCAL_ENDPOINT,
    LocalModelAdapter,
    validate_loopback_endpoint,
)
from test_p3a_b2b01_generation_batches import (
    _enable_settings,
    _gen_payload,
    _setup_writing,
)
from test_p3a_writing import env  # noqa: F401


@pytest.fixture(autouse=True)
def _reset_generation_globals():
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)
    yield
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)


class FakeLocalTransport:
    """记录请求并委托确定性离线 SimulatedGenerationModel 生成合成双稿。"""

    def __init__(self, **sim_kwargs: Any):
        self.simulator = gen_provider.SimulatedGenerationModel(**sim_kwargs)
        self.calls = 0
        self.requests: List[Dict[str, Any]] = []

    async def __call__(self, payload: Dict[str, Any]):
        self.calls += 1
        self.requests.append(payload)
        return await self.simulator.generate(request=payload)


class SlowTransport:
    def __init__(self, delay_sec: float = 1.0):
        self.delay_sec = delay_sec
        self.started = asyncio.Event()
        self.calls = 0

    async def __call__(self, payload: Dict[str, Any]):
        self.calls += 1
        self.started.set()
        await asyncio.sleep(self.delay_sec)
        return gen_provider.ProviderResult(variants={})


class CancelAwareTransport:
    def __init__(self):
        self.started = asyncio.Event()
        self.calls = 0

    async def __call__(self, payload: Dict[str, Any]):
        self.calls += 1
        self.started.set()
        cancel_check = payload["cancel_check"]
        while not await cancel_check():
            await asyncio.sleep(0.02)
        raise gen_provider.ProviderError("cancelled_by_user", "cancelled")


def _local_settings(**overrides: Any) -> gen_config.GenerationSettings:
    params = dict(
        enabled=True,
        routes=frozenset({"local"}),
        default_route="local",
        allow_mock=False,
        local_adapter_enabled=True,
        local_endpoint=DEFAULT_LOCAL_ENDPOINT,
        local_model="offline-test-model",
        timeout_sec=30,
    )
    params.update(overrides)
    return _enable_settings(**params)


# ---------------------------------------------------------------------------
# 配置、默认关闭与 endpoint 安全边界
# ---------------------------------------------------------------------------


def test_default_config_is_disabled_and_local_route_still_unavailable():
    settings = gen_config.load_settings({})
    assert settings.enabled is False
    assert settings.local_adapter_enabled is False
    assert settings.local_endpoint == DEFAULT_LOCAL_ENDPOINT
    assert "local" in settings.effective_routes

    provider = gen_provider.get_provider(settings, "local")
    assert isinstance(provider, gen_provider.DisabledProvider)


def test_explicit_env_config_enables_only_when_all_switches_present():
    settings = gen_config.load_settings(
        {
            "PERSONAL_WRITING_GENERATION_ENABLED": "true",
            "PERSONAL_WRITING_MODEL_ROUTES": "local",
            "PERSONAL_WRITING_LOCAL_MODEL_ENABLED": "true",
            "PERSONAL_WRITING_LOCAL_MODEL_ENDPOINT": "http://127.0.0.1:1234",
            "PERSONAL_WRITING_LOCAL_MODEL": "synthetic-local",
        }
    )
    assert settings.enabled is True
    assert settings.routes == frozenset({"local"})
    assert settings.local_adapter_enabled is True
    assert settings.local_endpoint == "http://127.0.0.1:1234"
    assert settings.local_model == "synthetic-local"

    provider = gen_provider.get_provider(settings, "local")
    assert isinstance(provider, LocalModelAdapter)
    assert provider.endpoint == "http://127.0.0.1:1234"
    assert provider.model == "synthetic-local"
    assert provider.transport is None


def test_factory_requires_enabled_whitelist_and_adapter_switch():
    # 总开关关闭：即使 local 白名单和 adapter 开关打开，也返回 Disabled。
    disabled_master = _local_settings(enabled=False)
    assert isinstance(
        gen_provider.get_provider(disabled_master, "local"),
        gen_provider.DisabledProvider,
    )

    # 白名单不含 local：工厂深度防御返回 Disabled。
    denied_route = _local_settings(routes=frozenset({"default"}))
    assert isinstance(
        gen_provider.get_provider(denied_route, "local"),
        gen_provider.DisabledProvider,
    )

    # adapter 独立开关关闭：即使总开关和路由允许，也不构造可调用 adapter。
    adapter_off = _local_settings(local_adapter_enabled=False)
    assert isinstance(
        gen_provider.get_provider(adapter_off, "local"),
        gen_provider.DisabledProvider,
    )


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://example.com:11434",
        "https://8.8.8.8/v1",
        "http://user:secret@127.0.0.1:11434",
        "http://127.0.0.1:11434?api_key=secret",
        "http://127.0.0.1:11434#fragment",
        "ftp://127.0.0.1:11434",
        "http://localhost.example.com:11434",
    ],
)
def test_rejects_non_loopback_or_unsafe_endpoint(endpoint):
    with pytest.raises(gen_provider.ProviderError) as exc_info:
        validate_loopback_endpoint(endpoint)
    assert exc_info.value.code == "model_invalid_request"


def test_accepts_loopback_literals_and_resolves_localhost():
    assert validate_loopback_endpoint("http://127.0.0.1:11434/v1") == (
        "http://127.0.0.1:11434/v1"
    )
    assert validate_loopback_endpoint("http://[::1]:11434") == "http://[::1]:11434"

    def fake_resolver(host, port, *, type):
        assert host == "localhost"
        return [(2, 1, 6, "", ("127.0.0.1", port))]

    assert (
        validate_loopback_endpoint("http://localhost:11434", resolver=fake_resolver)
        == "http://localhost:11434"
    )

    def external_resolver(host, port, *, type):
        return [(2, 1, 6, "", ("93.184.216.34", port))]

    with pytest.raises(gen_provider.ProviderError):
        validate_loopback_endpoint("http://localhost:11434", resolver=external_resolver)


def test_invalid_endpoint_does_not_invoke_transport():
    transport = FakeLocalTransport()
    with pytest.raises(gen_provider.ProviderError):
        LocalModelAdapter(
            endpoint="http://example.com",
            transport=transport,
        )
    assert transport.calls == 0


async def test_adapter_without_transport_is_unavailable_and_makes_no_call():
    adapter = LocalModelAdapter(endpoint=DEFAULT_LOCAL_ENDPOINT)
    with pytest.raises(gen_provider.ProviderError) as exc_info:
        await adapter.generate(request={"variants": ["original_voice"]})
    assert exc_info.value.code == "model_unavailable"


async def test_adapter_rejects_client_connection_overrides_before_transport():
    transport = FakeLocalTransport()
    adapter = LocalModelAdapter(transport=transport)
    with pytest.raises(gen_provider.ProviderError) as exc_info:
        await adapter.generate(
            request={
                "variants": ["original_voice"],
                "endpoint": "http://example.com",
                "base_url": "http://example.com",
                "model": "external-model",
                "api_key": "secret",
                "authorization": "Bearer secret",
            }
        )
    assert exc_info.value.code == "model_invalid_request"
    assert transport.calls == 0


async def test_adapter_sanitizes_transport_payload_and_normalizes_result():
    captured: Dict[str, Any] = {}

    async def transport(payload):
        captured.update(payload)
        return {
            "status": "ok",
            "variants": {"original_voice": {"title": "合成稿", "paragraphs": []}},
            "token_usage": {"total_tokens": 1},
        }

    adapter = LocalModelAdapter(transport=transport)
    result = await adapter.generate(
        request={
            "variants": ["original_voice"],
            "materials": [{"note_id": "n1"}],
        }
    )
    assert result.status == "ok"
    assert result.variants["original_voice"]["title"] == "合成稿"
    assert captured["variants"] == ["original_voice"]
    assert captured["materials"] == [{"note_id": "n1"}]
    assert "endpoint" not in captured
    assert "api_key" not in captured


async def test_adapter_preserves_excerpt_alignment_and_review_marker():
    quote = "合成原文摘录。"
    material = {
        "snapshot_id": "snap-local",
        "note_id": "note-local",
        "note_version": 1,
        "note_text": quote,
        "paragraphs": [
            {
                "paragraph_id": "p-local-1",
                "char_start": 0,
                "char_end": len(quote),
            }
        ],
    }
    outline_paragraphs = [
        {
            "paragraph_id": "o1",
            "role": "paragraph",
            "text": quote,
            "provenance": "auto_excerpt",
        },
        {
            "paragraph_id": "o2",
            "role": "paragraph",
            "text": "全新的改写措辞",
        },
    ]
    transport = FakeLocalTransport()
    adapter = LocalModelAdapter(transport=transport)

    result = await adapter.generate(
        request={
            "variants": ["original_voice"],
            "snapshot_id": "snap-local",
            "trusted_title": "合成作品",
            "outline": {"paragraphs": outline_paragraphs},
            "outline_paragraphs": outline_paragraphs,
            "materials": [material],
            "user_stated_base_ids": [],
            "heading_base_ids": [],
            "outline_bindings": {},
            "timeout_sec": 30,
        }
    )

    paragraphs = result.variants["original_voice"]["paragraphs"]
    excerpt = next(p for p in paragraphs if p["provenance"] == "auto_excerpt")
    assert excerpt["text"] == excerpt["citations"][0]["quote"] == quote
    rewritten = next(
        p for p in paragraphs if p["provenance"] == "rewritten_pending_review"
    )
    assert rewritten["review"]["status"] == "needs_verification"


# ---------------------------------------------------------------------------
# 服务层路由、请求字段与双稿原子性
# ---------------------------------------------------------------------------


def test_service_default_disabled_local_route_returns_503_without_transport(env):
    gen_config.configure(gen_config.GenerationSettings())
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="local-off")
    transport = FakeLocalTransport()
    gen_provider.set_test_provider(LocalModelAdapter(transport=transport))

    response = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="local-off-1", route="local"),
    )
    assert response.status_code == 503, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "model_unavailable"
    assert detail["batch"]["status"] == "failed"
    assert transport.calls == 0
    assert (
        env["session"]
        .query(PersonalWritingVersion)
        .filter_by(writing_id=wid, kind="draft")
        .count()
        == 0
    )


def test_service_rejects_unallowed_local_route_without_transport(env):
    _local_settings(routes=frozenset({"default"}), default_route="default")
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="local-deny")
    transport = FakeLocalTransport()
    gen_provider.set_test_provider(LocalModelAdapter(transport=transport))

    response = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="local-deny-1", route="local"),
    )
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == "external_provider_not_allowed"
    assert transport.calls == 0
    assert env["session"].query(PersonalWritingGenerationBatch).count() == 0


def test_service_rejects_client_endpoint_key_model_overrides(env):
    _local_settings()
    transport = FakeLocalTransport()
    gen_provider.set_test_provider(LocalModelAdapter(transport=transport))
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="local-override")

    payload = _gen_payload(snap, outline, req_id="local-override-1", route="local")
    payload.update(
        {
            "endpoint": "http://example.com",
            "base_url": "http://example.com",
            "model": "external-model",
            "api_key": "secret",
        }
    )
    response = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=payload,
    )
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == "invalid_request"
    assert transport.calls == 0


def test_service_local_fake_transport_success_creates_two_drafts(env):
    _local_settings()
    transport = FakeLocalTransport()
    adapter = LocalModelAdapter(transport=transport, timeout_sec=30)
    gen_provider.set_test_provider(adapter)

    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="local-ok")
    response = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="local-ok-1", route="local"),
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["batch"]["status"] == "succeeded"
    assert len(body["versions_summary"]) == 2
    assert transport.calls == 1
    assert transport.requests[0]["variants"] == [
        "original_voice",
        "literary_prose",
    ]
    assert "endpoint" not in transport.requests[0]
    assert "api_key" not in transport.requests[0]

    rows = (
        env["session"]
        .query(PersonalWritingVersion)
        .filter_by(writing_id=wid, kind="draft")
        .all()
    )
    assert len(rows) == 2
    for row in rows:
        paragraphs = row.content_json["paragraphs"]
        for paragraph in paragraphs:
            if paragraph.get("provenance") == "auto_excerpt":
                citations = paragraph.get("citations") or []
                assert citations
                assert paragraph["text"] == citations[0]["quote"]
            if paragraph.get("provenance") == "rewritten_pending_review":
                assert paragraph["review"]["status"] == "needs_verification"


def test_service_one_invalid_variant_fails_batch_with_zero_drafts(env):
    _local_settings()
    transport = FakeLocalTransport(
        faults_by_variant={"literary_prose": ["malformed_schema"]}
    )
    gen_provider.set_test_provider(LocalModelAdapter(transport=transport))

    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="local-bad")
    response = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="local-bad-1", route="local"),
    )
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "output_schema_invalid"
    assert detail["batch"]["status"] == "failed"
    assert detail["versions_summary"] == []
    assert (
        env["session"]
        .query(PersonalWritingVersion)
        .filter_by(writing_id=wid, kind="draft")
        .count()
        == 0
    )
    assert transport.calls == 1


def test_service_timeout_fails_batch_with_zero_drafts(env):
    _local_settings(timeout_sec=30)
    transport = SlowTransport(delay_sec=1.0)
    adapter = LocalModelAdapter(transport=transport, timeout_sec=0.05)
    gen_provider.set_test_provider(adapter)

    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="local-timeout")
    payload = _gen_payload(snap, outline, req_id="local-timeout-1", route="local")

    async def _run():
        with pytest.raises(service.PersonalWritingError) as exc_info:
            await service.generate(
                env["db"],
                user_id=env["user_a"],
                writing_id=wid,
                payload=payload,
            )
        return exc_info.value

    exc = asyncio.run(_run())
    assert exc.code == "model_timeout"
    assert exc.status_code == 504
    assert exc.extra["batch"]["status"] == "failed"
    assert exc.extra["versions_summary"] == []
    assert (
        env["session"]
        .query(PersonalWritingVersion)
        .filter_by(writing_id=wid, kind="draft")
        .count()
        == 0
    )


def test_service_cancel_during_local_transport_creates_no_drafts(env):
    _local_settings(timeout_sec=30)
    transport = CancelAwareTransport()
    adapter = LocalModelAdapter(transport=transport, timeout_sec=30)
    gen_provider.set_test_provider(adapter)

    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="local-cancel")
    payload = _gen_payload(snap, outline, req_id="local-cancel-1", route="local")

    async def _run():
        task = asyncio.create_task(
            service.generate(
                env["db"],
                user_id=env["user_a"],
                writing_id=wid,
                payload=payload,
            )
        )
        await transport.started.wait()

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
            payload={"client_request_id": "local-cancel-key"},
        )
        assert cancel_result.status_code == 200

        with pytest.raises(service.PersonalWritingError) as exc_info:
            await task
        return exc_info.value, batch.id

    exc, batch_id = asyncio.run(_run())
    assert exc.code == "batch_cancelled"
    assert exc.extra["batch"]["status"] == "cancelled"
    assert exc.extra["versions_summary"] == []
    assert (
        env["session"]
        .query(PersonalWritingVersion)
        .filter_by(writing_id=wid, kind="draft")
        .count()
        == 0
    )
    row = env["session"].get(PersonalWritingGenerationBatch, batch_id)
    assert row.status == "cancelled"
