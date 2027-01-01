"""P4 边缘 P1 修复的真实 PostgreSQL 17 独占库回归。

仅在设置 ``P1_TEST_PG_ADMIN_URL`` 时运行（临时集群证据见
``.local/project-assistant/p4-adapter-edge/``）；否则整体 skip。

覆盖：

1. PG Integer 列越界 ``total_tokens=2147483648``（review pg_probe 反例）与
   直接 provider 返回 list/None 等非法结果：新会话验证 failed、零草稿；
2. 最大合法 token（2147483647）与 BigInteger 费用上界（2^63-1）可落库读回；
3. 非法端口建批次前 400、零批次；
4. 终态提交失败注入：回滚 + 独立短事务收敛，新会话无活动批次/无草稿。

全部 provider 均为合成 fake，不访问外网/真实模型。
"""

from __future__ import annotations

import asyncio
import os

import pytest
from sqlalchemy import select

from src.models import PersonalWritingGenerationBatch
from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_writing_service as writing_svc
from test_p3a_b2b01_postgres import (  # noqa: F401
    _prepare,
    _setup,
    isolated_db,
)
from test_p3c_local_adapter_postgres import (
    _draft_count,
    _enable_local,
    _payload,
    _raw_batch,
)

pytestmark = pytest.mark.skipif(
    not os.getenv("P1_TEST_PG_ADMIN_URL"),
    reason="需要 P1_TEST_PG_ADMIN_URL 指向临时独占 PG17",
)

INT32_MAX = 2_147_483_647
INT64_MAX = 9_223_372_036_854_775_807


@pytest.fixture(autouse=True)
def _reset_globals():
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)
    yield
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)


class _MutateProvider(gen_provider.GenerationModelProvider):
    def __init__(self, mutate):
        self._mutate = mutate

    async def generate(self, *, request):
        result = await gen_provider.SimulatedGenerationModel().generate(request=request)
        return self._mutate(result)


def _mutate_overflow(result: gen_provider.ProviderResult):
    result.token_usage = {"total_tokens": INT32_MAX + 1}
    return result


def _mutate_direct_list(result: gen_provider.ProviderResult):
    result.variants = [{}]
    return result


def _mutate_status_list(result: gen_provider.ProviderResult):
    result.status = []
    return result


def _return_none(_result):
    return None


@pytest.mark.parametrize(
    "case,mutate",
    [
        ("overflow", _mutate_overflow),
        ("direct_list", _mutate_direct_list),
        ("status_list", _mutate_status_list),
        ("none_result", _return_none),
    ],
)
def test_pg_invalid_results_fail_zero_drafts_new_session(isolated_db, case, mutate):
    async def _run():
        engine, SessionMaker = await _prepare(isolated_db)
        try:
            user_id, _, snapshot_id, wid, outline = await _setup(
                SessionMaker, f"p4pg-{case}"
            )
            _enable_local()
            gen_provider.set_test_provider(_MutateProvider(mutate))
            payload = _payload(snapshot_id, outline, f"p4pg-{case}-1")

            async with SessionMaker() as db:
                with pytest.raises(writing_svc.PersonalWritingError) as exc_info:
                    await writing_svc.generate(
                        db, user_id=user_id, writing_id=wid, payload=payload
                    )
                assert exc_info.value.status_code == 409
                assert exc_info.value.code == "model_invalid_response"
                batch_id = exc_info.value.extra["batch"]["id"]
                assert await _draft_count(db, wid) == 0

            # 全新会话 + 裸 SQL 认定：批次 failed 且无草稿（复现 pg_probe 场景）。
            async with SessionMaker() as db:
                row = await db.get(PersonalWritingGenerationBatch, batch_id)
                assert row.status == "failed"
                assert row.error_code == "model_invalid_response"
                raw = await _raw_batch(db, batch_id)
                assert raw["status"] == "failed"
                assert raw["error_code"] == "model_invalid_response"
                assert await _draft_count(db, wid) == 0
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_pg_max_token_and_cost_values_persist(isolated_db):
    async def _run():
        engine, SessionMaker = await _prepare(isolated_db)
        try:
            user_id, _, snapshot_id, wid, outline = await _setup(
                SessionMaker, "p4pg-max"
            )
            _enable_local()

            def _mutate(result: gen_provider.ProviderResult):
                result.token_usage = {
                    "prompt_tokens": INT32_MAX,
                    "completion_tokens": INT32_MAX,
                    "total_tokens": INT32_MAX,
                    "estimated_cost_micros": INT64_MAX,
                }
                return result

            gen_provider.set_test_provider(_MutateProvider(_mutate))
            payload = _payload(snapshot_id, outline, "p4pg-max-1")

            async with SessionMaker() as db:
                result = await writing_svc.generate(
                    db, user_id=user_id, writing_id=wid, payload=payload
                )
                assert result.status_code == 201, result.body
                batch_id = result.body["batch"]["id"]

            async with SessionMaker() as db:
                row = await db.get(PersonalWritingGenerationBatch, batch_id)
                assert row.status == "succeeded"
                assert row.prompt_tokens == INT32_MAX
                assert row.completion_tokens == INT32_MAX
                assert row.total_tokens == INT32_MAX
                assert row.estimated_cost_micros == INT64_MAX
                assert await _draft_count(db, wid) == 2
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_pg_invalid_port_preflight_no_batch(isolated_db):
    async def _run():
        engine, SessionMaker = await _prepare(isolated_db)
        try:
            user_id, _, snapshot_id, wid, outline = await _setup(
                SessionMaker, "p4pg-port"
            )
            _enable_local(endpoint="http://127.0.0.1:99999")
            payload = _payload(snapshot_id, outline, "p4pg-port-1")

            async with SessionMaker() as db:
                with pytest.raises(writing_svc.PersonalWritingError) as exc_info:
                    await writing_svc.generate(
                        db, user_id=user_id, writing_id=wid, payload=payload
                    )
                assert exc_info.value.status_code == 400
                assert exc_info.value.code == "model_invalid_request"
                batches = (
                    (
                        await db.execute(
                            select(PersonalWritingGenerationBatch).where(
                                PersonalWritingGenerationBatch.writing_id == wid
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert batches == []

            # 修正配置 + 合成 provider，同键新会话可成功。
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
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_pg_terminal_commit_failure_converges(isolated_db, monkeypatch):
    async def _run():
        engine, SessionMaker = await _prepare(isolated_db)
        try:
            user_id, _, snapshot_id, wid, outline = await _setup(
                SessionMaker, "p4pg-commit"
            )
            _enable_local()

            class _OkProvider(gen_provider.GenerationModelProvider):
                async def generate(self, *, request):
                    return await gen_provider.SimulatedGenerationModel().generate(
                        request=request
                    )

            gen_provider.set_test_provider(_OkProvider())
            payload = _payload(snapshot_id, outline, "p4pg-commit-1")

            async with SessionMaker() as db:
                real_commit = db.commit
                real_persist = writing_svc._persist_batch_terminal
                state = {"terminal": False}

                async def wrapped_persist(session, batch_id, **kwargs):
                    if kwargs.get("status") == "succeeded":
                        state["terminal"] = True
                    return await real_persist(session, batch_id, **kwargs)

                async def flaky_commit():
                    if state["terminal"]:
                        state["terminal"] = False
                        raise RuntimeError("injected pg terminal commit failure")
                    return await real_commit()

                monkeypatch.setattr(
                    writing_svc, "_persist_batch_terminal", wrapped_persist
                )
                db.commit = flaky_commit  # type: ignore[method-assign]
                with pytest.raises(writing_svc.PersonalWritingError) as exc_info:
                    await writing_svc.generate(
                        db, user_id=user_id, writing_id=wid, payload=payload
                    )
                assert exc_info.value.status_code == 502
                assert exc_info.value.code == "model_persist_failed"

            # 全新会话：零草稿、批次 failed 收敛，无 running 活动批次。
            async with SessionMaker() as db:
                row = (
                    await db.execute(
                        select(PersonalWritingGenerationBatch).where(
                            PersonalWritingGenerationBatch.writing_id == wid
                        )
                    )
                ).scalar_one()
                assert row.status == "failed"
                assert row.error_code == "model_persist_failed"
                assert await _draft_count(db, wid) == 0
                active = (
                    (
                        await db.execute(
                            select(PersonalWritingGenerationBatch).where(
                                PersonalWritingGenerationBatch.writing_id == wid,
                                PersonalWritingGenerationBatch.status.in_(
                                    ["pending", "running"]
                                ),
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert active == []
        finally:
            await engine.dispose()

    asyncio.run(_run())
