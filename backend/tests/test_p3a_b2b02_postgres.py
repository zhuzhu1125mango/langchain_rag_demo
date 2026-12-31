"""B2b-02 PostgreSQL 独占隔离验证（随机库，绝不连接 5433/postgres-dev）。

覆盖：严格校验失败批次的 JSONB validation_errors 读回、citation 错配整批零版本、
双 draft 成功后 citations/review 随 JSONB 持久化并在新会话读回。
未配置 P1_TEST_PG_ADMIN_URL 时跳过。
"""

from __future__ import annotations

import asyncio
import os

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.models import PersonalWritingGenerationBatch, PersonalWritingVersion
from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_writing_service as writing_svc
from tests.pg_isolation import (
    IsolationUnavailable,
    drop_isolated_database,
    resolve_isolated_database,
)
from tests.test_p3a_b2b01_postgres import _enable, _prepare, _setup


@pytest.fixture(autouse=True)
def _reset_globals():
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)
    yield
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)


@pytest.fixture()
def isolated_db():
    admin = os.getenv("P1_TEST_PG_ADMIN_URL", "")
    env = {"P1_TEST_PG_ADMIN_URL": admin} if admin else {}
    if not admin:
        pytest.skip("需要 P1_TEST_PG_ADMIN_URL 指向临时独占 PG17")
    try:
        db = resolve_isolated_database(env)
    except IsolationUnavailable as exc:
        pytest.skip(str(exc))
    try:
        yield db
    finally:
        if db.created:
            drop_isolated_database(db)


class _MutateProvider(gen_provider.GenerationModelProvider):
    def __init__(self, mutate):
        self._mutate = mutate

    async def generate(self, *, request):
        result = await gen_provider.SimulatedGenerationModel().generate(request=request)
        self._mutate(result)
        return result


def _payload(snapshot_id, outline, req_id, *, variants=None):
    return {
        "client_request_id": req_id,
        "snapshot_id": snapshot_id,
        "outline_version_id": outline["id"],
        "outline_sha256": outline["content_sha256"],
        "variants": variants or ["original_voice", "literary_prose"],
        "model_route": "mock",
    }


def test_pg_b2b02_validation_atomicity_and_jsonb(isolated_db):
    async def _run():
        engine, SessionMaker = await _prepare(isolated_db)
        try:
            # ---- 成功：双 draft，citations/review 落 JSONB ----
            user_id, _other, snapshot_id, wid, outline = await _setup(SessionMaker, "pgb02ok")
            _enable()
            async with SessionMaker() as db:
                result = await writing_svc.generate(
                    db,
                    user_id=user_id,
                    writing_id=wid,
                    payload=_payload(snapshot_id, outline, "pgb02ok-gen"),
                )
                assert result.status_code == 201, result.body
                batch_id = result.body["batch"]["id"]
                assert len(result.body["versions_summary"]) == 2

            async with SessionMaker() as db:
                drafts = (
                    await db.execute(
                        select(PersonalWritingVersion).where(
                            PersonalWritingVersion.writing_id == wid,
                            PersonalWritingVersion.kind == "draft",
                        )
                    )
                ).scalars().all()
                assert len(drafts) == 2
                for draft in drafts:
                    paragraphs = (draft.content_json or {}).get("paragraphs") or []
                    assert paragraphs
                    assert any(p.get("citations") for p in paragraphs), paragraphs
                    assert all("review" in p for p in paragraphs)

            # ---- citation 错配：整批失败、零版本、JSONB 安全错误读回 ----
            user_id2, _other2, snapshot_id2, wid2, outline2 = await _setup(
                SessionMaker, "pgb02bad"
            )

            def _ghost_note(result):
                for variant_output in result.variants.values():
                    for para in variant_output["paragraphs"]:
                        if para.get("citations"):
                            para["citations"][0]["note_id"] = "note-does-not-exist"
                            return

            gen_provider.set_test_provider(_MutateProvider(_ghost_note))
            async with SessionMaker() as db:
                with pytest.raises(writing_svc.PersonalWritingError) as exc_info:
                    await writing_svc.generate(
                        db,
                        user_id=user_id2,
                        writing_id=wid2,
                        payload=_payload(
                            snapshot_id2, outline2, "pgb02bad-gen",
                            variants=["original_voice"],
                        ),
                    )
                assert exc_info.value.status_code == 409
                assert exc_info.value.code == "citation_invalid"
                failed_batch_id = exc_info.value.extra["batch"]["id"]
                assert exc_info.value.extra["versions_summary"] == []

            async with SessionMaker() as db:
                drafts2 = (
                    await db.execute(
                        select(PersonalWritingVersion).where(
                            PersonalWritingVersion.writing_id == wid2,
                            PersonalWritingVersion.kind == "draft",
                        )
                    )
                ).scalars().all()
                assert drafts2 == []
                batch = (
                    await db.execute(
                        select(PersonalWritingGenerationBatch).where(
                            PersonalWritingGenerationBatch.id == failed_batch_id
                        )
                    )
                ).scalar_one()
                assert batch.status == "failed"
                assert batch.error_code == "citation_invalid"
                errors = (batch.progress or {}).get("validation_errors") or []
                assert errors and any("note_not_in_snapshot" in e for e in errors), errors
                # 安全字段：不得出现 quote 原文键值之外的正文（错误名仅枚举/索引）。
                assert all(isinstance(e, str) for e in errors)
        finally:
            await engine.dispose()

    asyncio.run(_run())
