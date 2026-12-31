"""R12/R14 PostgreSQL 独占隔离回归（随机库，仅允许临时 PG17 55617）。"""

from __future__ import annotations

import asyncio
import json
import os

import pytest
from sqlalchemy import select

from src.models.personal_memory import PersonalMaterialSnapshotItem
from src.models.personal_writing import PersonalWritingVersion
from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_notes_service as notes_svc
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


def _payload(snapshot_id, outline, req_id, *, variants=None):
    return {
        "client_request_id": req_id,
        "snapshot_id": snapshot_id,
        "outline_version_id": outline["id"],
        "outline_sha256": outline["content_sha256"],
        "variants": variants or ["original_voice", "literary_prose"],
        "model_route": "mock",
    }


def test_pg_r12_delete_scrubs_nested_citations(isolated_db):
    async def _run():
        engine, SessionMaker = await _prepare(isolated_db)
        try:
            user_id, _other, snapshot_id, wid, outline = await _setup(SessionMaker, "pgr12")
            _enable()
            marker = "PG 合成素材第一段"

            async with SessionMaker() as db:
                result = await writing_svc.generate(
                    db, user_id=user_id, writing_id=wid,
                    payload=_payload(snapshot_id, outline, "pgr12-gen"),
                )
                assert result.status_code == 201, result.body
                version_num = result.body["versions_summary"][0]["version"]
                item = (
                    await db.execute(
                        select(PersonalMaterialSnapshotItem).where(
                            PersonalMaterialSnapshotItem.snapshot_id == snapshot_id
                        )
                    )
                ).scalars().first()
                note_id = item.note_id

            async with SessionMaker() as db:
                deleted = await notes_svc.delete_note(
                    db,
                    user_id=user_id,
                    note_id=note_id,
                    payload={
                        "client_request_id": "pgr12-del",
                        "expected_version": 1,
                        "permanent": True,
                    },
                )
                assert deleted.status_code == 200

            async with SessionMaker() as db:
                view = await writing_svc.get_version(
                    db, user_id=user_id, writing_id=wid, version=version_num
                )
                assert marker not in json.dumps(view, ensure_ascii=False)
                export = await writing_svc.export_personal_writings(db, user_id=user_id)
                assert marker not in json.dumps(export, ensure_ascii=False)
                drafts = (
                    await db.execute(
                        select(PersonalWritingVersion).where(
                            PersonalWritingVersion.writing_id == wid,
                            PersonalWritingVersion.kind == "draft",
                        )
                    )
                ).scalars().all()
                assert drafts
                for draft in drafts:
                    assert marker not in json.dumps(draft.content_json, ensure_ascii=False)
                    for para in (draft.content_json or {}).get("paragraphs", []):
                        for cite in para.get("citations") or []:
                            assert cite.get("quote") is None
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_pg_r14_second_variant_partial_atomic(isolated_db):
    async def _run():
        engine, SessionMaker = await _prepare(isolated_db)
        try:
            user_id, _other, snapshot_id, wid, outline = await _setup(SessionMaker, "pgr14")
            _enable()
            gen_provider.set_test_provider(
                gen_provider.SimulatedGenerationModel(
                    faults_by_variant={"literary_prose": ["partial_output"]}
                )
            )
            async with SessionMaker() as db:
                with pytest.raises(writing_svc.PersonalWritingError) as exc_info:
                    await writing_svc.generate(
                        db, user_id=user_id, writing_id=wid,
                        payload=_payload(snapshot_id, outline, "pgr14-gen"),
                    )
                assert exc_info.value.status_code == 409
                assert exc_info.value.code == "output_partial"
                assert exc_info.value.extra["versions_summary"] == []

            async with SessionMaker() as db:
                drafts = (
                    await db.execute(
                        select(PersonalWritingVersion).where(
                            PersonalWritingVersion.writing_id == wid,
                            PersonalWritingVersion.kind == "draft",
                        )
                    )
                ).scalars().all()
                assert drafts == []
        finally:
            await engine.dispose()

    asyncio.run(_run())
