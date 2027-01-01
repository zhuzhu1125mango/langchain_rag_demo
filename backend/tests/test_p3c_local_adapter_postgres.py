"""P3c 本地模型适配器修复的真实 PostgreSQL 17 回归（临时独占集群）。

仅在设置 ``P1_TEST_PG_ADMIN_URL`` 时运行（见
``.local/project-assistant/p3c-local-adapter/`` 证据目录）；否则整体 skip。

覆盖：

1. 非法 endpoint 建批次前预检：PG 中零批次/零草稿，修正配置后同键可提交；
2. refused + 合成自由文本 error_code：固定 ``model_refused`` 落 JSONB，
   新会话轮询/重放/账号导出均无 marker；
3. 未知 status / 非法 token 用量：PG 批次 failed、零草稿、错误码固定；
4. 进程内回环 HTTP 模拟服务 + 真实 PG：双稿原子提交并在新会话读回。

全部 provider 均为合成 fake 或 127.0.0.1 模拟 HTTP，不访问外网/真实模型。
"""

from __future__ import annotations

import asyncio
import json
import os

import pytest
from sqlalchemy import func, select, text

from src.models import PersonalWritingGenerationBatch, PersonalWritingVersion
from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_writing_service as writing_svc
from src.services.personal_local_model_adapter import (
    LocalModelAdapter,
    LoopbackHttpTransport,
)
from test_p3a_b2b01_postgres import (  # noqa: F401
    _prepare,
    _setup,
    isolated_db,
)
from test_p3c_local_adapter_contract import (
    MARKER,
    _LoopbackModelServer,
)

pytestmark = pytest.mark.skipif(
    not os.getenv("P1_TEST_PG_ADMIN_URL"),
    reason="需要 P1_TEST_PG_ADMIN_URL 指向临时独占 PG17",
)


@pytest.fixture(autouse=True)
def _reset_globals():
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)
    yield
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)


def _enable_local(*, endpoint: str = "http://127.0.0.1:11434"):
    gen_config.configure(
        gen_config.GenerationSettings(
            enabled=True,
            routes=frozenset({"local"}),
            default_route="local",
            allow_mock=False,
            local_adapter_enabled=True,
            local_endpoint=endpoint,
            local_model="pg-synth-local",
            timeout_sec=30,
            stale_running_sec=300,
        )
    )


def _payload(snapshot_id: str, outline: dict, req_id: str) -> dict:
    return {
        "client_request_id": req_id,
        "snapshot_id": snapshot_id,
        "outline_version_id": outline["id"],
        "outline_sha256": outline["content_sha256"],
        "variants": ["original_voice", "literary_prose"],
        "model_route": "local",
    }


async def _batch_count(db, writing_id: str) -> int:
    return int(
        (
            await db.execute(
                select(func.count())
                .select_from(PersonalWritingGenerationBatch)
                .where(PersonalWritingGenerationBatch.writing_id == writing_id)
            )
        ).scalar_one()
    )


async def _draft_count(db, writing_id: str) -> int:
    return int(
        (
            await db.execute(
                select(func.count())
                .select_from(PersonalWritingVersion)
                .where(
                    PersonalWritingVersion.writing_id == writing_id,
                    PersonalWritingVersion.kind == "draft",
                )
            )
        ).scalar_one()
    )


async def _raw_batch(db, batch_id: str) -> dict:
    row = (
        await db.execute(
            text(
                """
                SELECT status, error_code, error_message,
                       progress::text AS progress_text,
                       prompt_tokens, completion_tokens, total_tokens
                FROM personal_writing_generation_batches
                WHERE id = :bid
                """
            ),
            {"bid": batch_id},
        )
    ).mappings().one()
    return dict(row)


def test_pg_invalid_endpoint_preflight_no_batch_and_retry(isolated_db):
    async def _run():
        engine, SessionMaker = await _prepare(isolated_db)
        try:
            user_id, _, snapshot_id, wid, outline = await _setup(
                SessionMaker, "p3cpg-preflight"
            )
            _enable_local(endpoint="invalid-endpoint")
            payload = _payload(snapshot_id, outline, "p3cpg-preflight-1")

            async with SessionMaker() as db:
                with pytest.raises(writing_svc.PersonalWritingError) as exc_info:
                    await writing_svc.generate(
                        db, user_id=user_id, writing_id=wid, payload=payload
                    )
                assert exc_info.value.status_code == 400
                assert exc_info.value.code == "model_invalid_request"
                assert await _batch_count(db, wid) == 0
                assert await _draft_count(db, wid) == 0

            # 修正配置并注入合成 provider；同一请求键在新会话立即提交成功。
            _enable_local()

            class _OkProvider(gen_provider.GenerationModelProvider):
                async def generate(self, *, request):
                    return await gen_provider.SimulatedGenerationModel().generate(
                        request=request
                    )

            gen_provider.set_test_provider(_OkProvider())
            async with SessionMaker() as db:
                result = await writing_svc.generate(
                    db, user_id=user_id, writing_id=wid, payload=payload
                )
                assert result.status_code == 201, result.body
                assert result.body["batch"]["status"] == "succeeded"
                assert len(result.body["versions_summary"]) == 2
                assert await _batch_count(db, wid) == 1
                assert await _draft_count(db, wid) == 2
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_pg_refused_marker_never_persisted_or_exported(isolated_db):
    async def _run():
        engine, SessionMaker = await _prepare(isolated_db)
        try:
            user_id, _, snapshot_id, wid, outline = await _setup(
                SessionMaker, "p3cpg-refuse"
            )
            _enable_local()

            async def refused_transport(payload):
                return {
                    "status": "refused",
                    "variants": {},
                    "error_code": MARKER,
                }

            gen_provider.set_test_provider(
                LocalModelAdapter(transport=refused_transport)
            )
            payload = _payload(snapshot_id, outline, "p3cpg-refuse-1")

            async with SessionMaker() as db:
                with pytest.raises(writing_svc.PersonalWritingError) as exc_info:
                    await writing_svc.generate(
                        db, user_id=user_id, writing_id=wid, payload=payload
                    )
                assert exc_info.value.status_code == 409
                assert exc_info.value.code == "model_refused"
                batch_id = exc_info.value.extra["batch"]["id"]
                assert await _draft_count(db, wid) == 0

            # 新会话读回：ORM + 裸 SQL（JSONB 文本）双重断言。
            async with SessionMaker() as db:
                row = await db.get(PersonalWritingGenerationBatch, batch_id)
                assert row.status == "failed"
                assert row.error_code == "model_refused"
                assert MARKER not in (row.error_message or "")
                assert MARKER not in json.dumps(row.progress or {}, ensure_ascii=False)
                raw = await _raw_batch(db, batch_id)
                assert raw["error_code"] == "model_refused"
                for column in ("error_message", "progress_text"):
                    assert MARKER not in (raw[column] or "")

                got = await writing_svc.get_batch(
                    db, user_id=user_id, writing_id=wid, batch_id=batch_id
                )
                assert got["batch"]["error_code"] == "model_refused"
                assert MARKER not in json.dumps(got, ensure_ascii=False, default=str)

                # 同键重放（failed 批次 replay 体）。
                replay = await writing_svc.generate(
                    db, user_id=user_id, writing_id=wid, payload=payload
                )
                assert replay.status_code == 200
                assert replay.replay is True
                assert MARKER not in json.dumps(
                    replay.body, ensure_ascii=False, default=str
                )

                exported = await writing_svc.export_personal_writings(
                    db, user_id=user_id
                )
                assert MARKER not in json.dumps(
                    exported, ensure_ascii=False, default=str
                )
        finally:
            await engine.dispose()

    asyncio.run(_run())


class _MutateResultProvider(gen_provider.GenerationModelProvider):
    def __init__(self, mutate):
        self._mutate = mutate

    async def generate(self, *, request):
        result = await gen_provider.SimulatedGenerationModel().generate(
            request=request
        )
        self._mutate(result)
        return result


@pytest.mark.parametrize(
    "mutate_name",
    ["unknown_status", "string_prompt_tokens", "negative_total_tokens"],
)
def test_pg_contract_violations_fail_zero_drafts(
    isolated_db, mutate_name
):
    async def _run():
        engine, SessionMaker = await _prepare(isolated_db)
        try:
            user_id, _, snapshot_id, wid, outline = await _setup(
                SessionMaker, f"p3cpg-contract-{mutate_name}"
            )
            _enable_local()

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
            payload = _payload(
                snapshot_id, outline, f"p3cpg-contract-{mutate_name}-1"
            )

            async with SessionMaker() as db:
                with pytest.raises(writing_svc.PersonalWritingError) as exc_info:
                    await writing_svc.generate(
                        db, user_id=user_id, writing_id=wid, payload=payload
                    )
                assert exc_info.value.status_code == 409
                assert exc_info.value.code == "model_invalid_response"
                batch_id = exc_info.value.extra["batch"]["id"]
                assert await _draft_count(db, wid) == 0

            async with SessionMaker() as db:
                row = await db.get(PersonalWritingGenerationBatch, batch_id)
                assert row.status == "failed"
                assert row.error_code == "model_invalid_response"
                raw = await _raw_batch(db, batch_id)
                assert raw["error_code"] == "model_invalid_response"
                assert await _draft_count(db, wid) == 0
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_pg_real_loopback_http_success_atomic_two_drafts(isolated_db):
    async def _run(server: _LoopbackModelServer):
        engine, SessionMaker = await _prepare(isolated_db)
        try:
            user_id, _, snapshot_id, wid, outline = await _setup(
                SessionMaker, "p3cpg-http"
            )
            _enable_local(endpoint=server.base_url)
            transport = LoopbackHttpTransport(
                server.base_url, model="pg-synth-http", timeout_sec=30
            )
            gen_provider.set_test_provider(
                LocalModelAdapter(transport=transport, timeout_sec=30)
            )
            payload = _payload(snapshot_id, outline, "p3cpg-http-1")

            async with SessionMaker() as db:
                result = await writing_svc.generate(
                    db, user_id=user_id, writing_id=wid, payload=payload
                )
                assert result.status_code == 201, result.body
                batch_id = result.body["batch"]["id"]
                assert result.body["batch"]["status"] == "succeeded"
                assert len(result.body["versions_summary"]) == 2

            # 新会话读回双稿与 token_usage JSONB。
            async with SessionMaker() as db:
                got = await writing_svc.get_batch(
                    db, user_id=user_id, writing_id=wid, batch_id=batch_id
                )
                assert got["batch"]["status"] == "succeeded"
                assert len(got["versions_summary"]) == 2
                assert await _draft_count(db, wid) == 2
                raw = await _raw_batch(db, batch_id)
                assert raw["status"] == "succeeded"
                assert raw["total_tokens"] is not None
                assert "authorization" not in json.dumps(
                    server.requests, ensure_ascii=False
                ).lower()
            assert len(server.requests) == 1
            assert server.requests[0]["path"] == "/v1/generate"
            assert (
                server.requests[0]["payload"]["model"] == "pg-synth-http"
            )
        finally:
            await engine.dispose()

    with _LoopbackModelServer() as server:
        asyncio.run(_run(server))
