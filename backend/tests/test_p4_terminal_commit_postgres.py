"""P4 终态提交异常补偿真实 PostgreSQL 17 回归（独占临时库）。

复核反例来源：`.local/project-assistant/review-4ba3499f/commit_probe.py`。
仅在设置 ``P1_TEST_PG_ADMIN_URL`` 时运行；全部使用合成 provider 与数据。

覆盖：
1. 正常对照、成功提交前失败、数据库已提交但确认丢失、拒答终态提交失败四类回放；
2. 提交后确认丢失保留两稿并返回 201；同键重试返回既有批次（replay），不建第二批；
3. 失败批次同键重试返回既有 failed 批次（replay），不再次调用模型；
4. 原始异常合成 marker 不进入日志；日志仅含固定错误码/阶段/批次关联 ID。
"""

from __future__ import annotations

import asyncio
import logging

import pytest
from sqlalchemy import func, select

from src.models import PersonalWritingGenerationBatch, PersonalWritingVersion
from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_writing_service as writing_svc
from src.services.personal_local_model_adapter import LocalModelAdapter
from test_p3a_b2b01_postgres import (  # noqa: F401
    _prepare,
    _setup,
    isolated_db,
)
from test_p3c_local_adapter_postgres import (
    _draft_count,
    _enable_local,
    _payload,
)

pytestmark = pytest.mark.skipif(
    not __import__("os").getenv("P1_TEST_PG_ADMIN_URL"),
    reason="需要 P1_TEST_PG_ADMIN_URL 指向临时独占 PG17",
)

MARKER = "SYNTH_TEST_DB_EXCEPTION_MARKER"


@pytest.fixture(autouse=True)
def _reset_globals():
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)
    yield
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)


@pytest.mark.parametrize(
    "case", ["before_commit", "after_commit", "refusal_commit", "normal"]
)
def test_pg_terminal_commit_probe_cases(isolated_db, case, caplog):
    async def _run():
        engine, SessionMaker = await _prepare(isolated_db)
        try:
            user_id, _, snapshot_id, wid, outline = await _setup(
                SessionMaker, f"p4term-{case}"
            )
            _enable_local()

            async def fake(payload):
                if case == "refusal_commit":
                    return {"status": "refused", "variants": {}}
                return await gen_provider.SimulatedGenerationModel().generate(
                    request=payload
                )

            gen_provider.set_test_provider(LocalModelAdapter(transport=fake))
            payload = _payload(snapshot_id, outline, f"p4term-{case}-1")

            outcome = None
            error_code = None
            body = None
            caplog.clear()
            with caplog.at_level(logging.DEBUG, logger="rag_system"):
                async with SessionMaker() as db:
                    real_commit = db.commit
                    real_persist = writing_svc._persist_batch_terminal
                    state = {"armed": False, "done": False}

                    async def wrapped_persist(*args, **kwargs):
                        state["armed"] = True
                        return await real_persist(*args, **kwargs)

                    async def flaky_commit():
                        if state["armed"] and not state["done"] and case != "normal":
                            state["done"] = True
                            if case == "after_commit":
                                await real_commit()
                            raise RuntimeError(MARKER)
                        await real_commit()

                    import src.services.personal_writing_service as svc_mod

                    svc_mod._persist_batch_terminal = wrapped_persist
                    db.commit = flaky_commit  # type: ignore[method-assign]
                    try:
                        try:
                            response = await writing_svc.generate(
                                db,
                                user_id=user_id,
                                writing_id=wid,
                                payload=payload,
                            )
                            outcome = response.status_code
                            body = response.body
                        except writing_svc.PersonalWritingError as exc:
                            outcome = exc.status_code
                            error_code = exc.code
                            body = exc.extra
                            await db.rollback()
                    finally:
                        svc_mod._persist_batch_terminal = real_persist

            # 新会话（独立数据库会话）读回真实状态。
            async with SessionMaker() as db:
                batches = (
                    await db.execute(
                        select(PersonalWritingGenerationBatch).where(
                            PersonalWritingGenerationBatch.writing_id == wid
                        )
                    )
                ).scalars().all()
                assert len(batches) == 1
                batch = batches[0]
                drafts = await _draft_count(db, wid)
                observed = (outcome, batch.status, batch.error_code, drafts)
                if case in ("after_commit", "normal"):
                    assert outcome == 201, observed
                    assert batch.status == "succeeded"
                    assert batch.error_code is None
                    assert drafts == 2
                    if case == "after_commit":
                        assert body["batch"]["status"] == "succeeded"
                        assert len(body["versions_summary"]) == 2
                        assert marker_not_in_caplog(caplog)
                        assert "code=model_persist_failed" in caplog.text
                        # 同键重试：返回既有 succeeded 批次，不建第二批、不新增草稿。
                        replay = await writing_svc.generate(
                            db, user_id=user_id, writing_id=wid, payload=payload
                        )
                        assert replay.status_code == 200
                        assert replay.replay is True
                        assert replay.body["batch"]["id"] == batch.id
                        assert replay.body["batch"]["status"] == "succeeded"
                        assert await _draft_count(db, wid) == 2
                        assert (
                            await db.execute(
                                select(func.count())
                                .select_from(PersonalWritingGenerationBatch)
                                .where(
                                    PersonalWritingGenerationBatch.writing_id == wid
                                )
                            )
                        ).scalar_one() == 1
                else:
                    assert outcome == 502, observed
                    assert error_code == "model_persist_failed"
                    assert batch.status == "failed"
                    assert batch.error_code == "model_persist_failed"
                    assert drafts == 0
                    assert marker_not_in_caplog(caplog)
                    assert "writing.generation_terminal_commit_failed" in caplog.text
                    # 同键重试 failed 批次：返回既有批次 replay，不重复调用模型、不建第二批。
                    replay = await writing_svc.generate(
                        db, user_id=user_id, writing_id=wid, payload=payload
                    )
                    assert replay.status_code == 200
                    assert replay.replay is True
                    assert replay.body["batch"]["id"] == batch.id
                    assert replay.body["batch"]["status"] == "failed"
                    assert await _draft_count(db, wid) == 0
                    assert (
                        await db.execute(
                            select(func.count())
                            .select_from(PersonalWritingGenerationBatch)
                            .where(PersonalWritingGenerationBatch.writing_id == wid)
                        )
                    ).scalar_one() == 1
        finally:
            await engine.dispose()

    asyncio.run(_run())


def marker_not_in_caplog(caplog) -> bool:
    return MARKER not in caplog.text
