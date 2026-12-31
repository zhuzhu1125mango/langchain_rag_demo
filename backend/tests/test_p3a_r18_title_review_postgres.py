"""R18 PostgreSQL 独占隔离回归（随机库，仅允许临时 PG17，绝不连 5433）。

覆盖：永久删除后标题/review 在版本、批次、MD/JSON 导出、整账号分区与 DB JSONB
中零残留；模型注入 title/heading/review 被服务端治理；清理后 DB 核实。
未配置 P1_TEST_PG_ADMIN_URL 时跳过。
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid

import pytest
from sqlalchemy import select

from src.models import PersonalWritingGenerationBatch, PersonalWritingVersion, User
from src.services import account_service
from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_memory_service as mem_svc
from src.services import personal_notes_service as notes_svc
from src.services import personal_writing_service as writing_svc
from tests.pg_isolation import (
    IsolationUnavailable,
    drop_isolated_database,
    resolve_isolated_database,
)
from tests.test_p3a_b2b01_postgres import _enable, _prepare
from tests.test_p3a_b2b02_generation_validation import _ScriptedProvider

NOTE_TITLE = "PG_R18_NOTE_TITLE_6621"
NOTE_BODY = "PG_R18_NOTE_BODY_6622"
WORK_TITLE = "PG_R18_WORK_TITLE_8842"
INJ_TITLE = "PG_R18_INJ_TITLE_7711"
INJ_HEADING = "PG_R18_INJ_HEADING_7712"
INJ_REVIEW = "PG_R18_INJ_REVIEW_7713"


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


async def _setup_r18(SessionMaker, req: str, *, note_title=NOTE_TITLE,
                     note_body=NOTE_BODY, work_title=WORK_TITLE):
    user_id = str(uuid.uuid4())
    other_id = str(uuid.uuid4())
    async with SessionMaker() as db:
        db.add_all([
            User(id=uuid.UUID(user_id), username=f"r18-{req[:8]}", password_hash="x"),
            User(id=uuid.UUID(other_id), username=f"r18o-{req[:8]}", password_hash="x"),
        ])
        await db.commit()
        created_note = await notes_svc.create_note(
            db,
            user_id=user_id,
            payload={
                "client_request_id": f"{req}-note",
                "title": note_title,
                "body": f"第一段包含 {note_body} 的合成正文。\n\n第二段。",
                "event_time": "2026-12-31T10:00:00+08:00",
                "timezone": "Asia/Shanghai",
                "tags": ["合成"],
            },
        )
        note_id = created_note.body["note"]["id"]
        selection = await notes_svc._build_material_selection(
            db, user_id=user_id, payload={"include_note_ids": [note_id]}
        )
        snap = await mem_svc.create_snapshot(
            db,
            user_id=user_id,
            payload={
                "client_request_id": f"{req}-snap",
                "purpose": "writing",
                "selection_mode": "include_ids",
                "selection": {"include_note_ids": [note_id]},
                "expected_selection_sha256": selection["selection_sha256"],
            },
        )
        snapshot_id = snap.body["snapshot"]["id"]
        created = await writing_svc.create_writing(
            db,
            user_id=user_id,
            payload={
                "client_request_id": f"{req}-w",
                "snapshot_id": snapshot_id,
                "title": work_title,
            },
        )
        wid = created.body["writing"]["id"]
        outline = created.body["version"]
        conf = await writing_svc.confirm_outline(
            db,
            user_id=user_id,
            writing_id=wid,
            version=outline["version"],
            payload={"client_request_id": f"{req}-conf"},
        )
        assert conf.status_code == 201, conf.body
    return user_id, other_id, note_id, snapshot_id, wid, outline


def _payload(snapshot_id, outline, req_id, *, variants=None):
    return {
        "client_request_id": req_id,
        "snapshot_id": snapshot_id,
        "outline_version_id": outline["id"],
        "outline_sha256": outline["content_sha256"],
        "variants": variants or ["original_voice", "literary_prose"],
        "model_route": "mock",
    }


def test_pg_r18_natural_delete_scrubs_title_everywhere(isolated_db):
    async def _run():
        engine, SessionMaker = await _prepare(isolated_db)
        try:
            user_id, other_id, note_id, snapshot_id, wid, outline = await _setup_r18(
                SessionMaker, "pgr18nat"
            )
            _enable()

            async with SessionMaker() as db:
                result = await writing_svc.generate(
                    db, user_id=user_id, writing_id=wid,
                    payload=_payload(snapshot_id, outline, "pgr18nat-gen"),
                )
                assert result.status_code == 201, result.body
                nums = [v["version"] for v in result.body["versions_summary"]]
                batch_id = result.body["batch"]["id"]
                assert len(nums) == 2

            async with SessionMaker() as db:
                deleted = await notes_svc.delete_note(
                    db,
                    user_id=user_id,
                    note_id=note_id,
                    payload={"client_request_id": "pgr18nat-del",
                             "expected_version": 1, "permanent": True},
                )
                assert deleted.status_code == 200

            async with SessionMaker() as db:
                for num in nums:
                    view = await writing_svc.get_version(
                        db, user_id=user_id, writing_id=wid, version=num
                    )
                    blob = json.dumps(view, ensure_ascii=False, default=str)
                    assert NOTE_TITLE not in blob
                    assert NOTE_BODY not in blob

                    md, _, _ = await writing_svc.export_writing(
                        db, user_id=user_id, writing_id=wid, fmt="markdown", version=num
                    )
                    assert NOTE_TITLE not in md and NOTE_BODY not in md
                    assert WORK_TITLE in md

                    js, _, _ = await writing_svc.export_writing(
                        db, user_id=user_id, writing_id=wid, fmt="json", version=num
                    )
                    assert NOTE_TITLE not in js and NOTE_BODY not in js
                    assert json.loads(js)["content"]["title"] == WORK_TITLE

                batch = await writing_svc.get_batch(
                    db, user_id=user_id, writing_id=wid, batch_id=batch_id
                )
                assert NOTE_TITLE not in json.dumps(batch, ensure_ascii=False, default=str)

                account = await account_service.export_user_data(db, user_id)
                writings = json.dumps(
                    account.get("personal_writings"), ensure_ascii=False, default=str
                )
                assert NOTE_TITLE not in writings and NOTE_BODY not in writings
                assert WORK_TITLE in writings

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
                    raw = json.dumps(draft.content_json, ensure_ascii=False, default=str)
                    assert NOTE_TITLE not in raw and NOTE_BODY not in raw
                    assert draft.content_json["title"] == WORK_TITLE

                row = (
                    await db.execute(
                        select(PersonalWritingGenerationBatch).where(
                            PersonalWritingGenerationBatch.id == batch_id
                        )
                    )
                ).scalar_one()
                assert NOTE_TITLE not in json.dumps(row.progress or {}, ensure_ascii=False)
                assert NOTE_TITLE not in (row.error_message or "")

                writing = await writing_svc.get_writing_detail(
                    db, user_id=user_id, writing_id=wid
                )
                assert writing["writing"]["derived_cleanup_status"] == "cleaned"

                # 跨账号隔离。
                with pytest.raises(writing_svc.PersonalWritingError) as exc:
                    await writing_svc.get_version(
                        db, user_id=other_id, writing_id=wid, version=nums[0]
                    )
                assert exc.value.status_code == 404
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_pg_r18_metadata_injection_neutralized(isolated_db):
    async def _run():
        engine, SessionMaker = await _prepare(isolated_db)
        try:
            user_id, _other, note_id, snapshot_id, wid, outline = await _setup_r18(
                SessionMaker, "pgr18meta",
                note_title="PG_R18_META_NOTE_6701", note_body="PG_R18_META_BODY_6702",
                work_title="PG_R18_META_WORK_6703",
            )
            _enable()

            def _mutate(request, result):
                output = result.variants["original_voice"]
                output["title"] = f"{INJ_TITLE} TITLE"
                heading_idx = next(
                    i for i, p in enumerate(output["paragraphs"])
                    if p.get("role") == "heading" or p.get("provenance") == "auto_heading"
                )
                output["paragraphs"][heading_idx]["text"] = f"{INJ_HEADING} HEADING"
                review_para = next(
                    p for p in output["paragraphs"] if isinstance(p.get("review"), dict)
                )
                review_para["review"] = {
                    "status": "needs_verification",
                    "reason": f"{INJ_REVIEW} REVIEW",
                    "summary": "must drop",
                }

            gen_provider.set_test_provider(_ScriptedProvider(mutate=_mutate))

            async with SessionMaker() as db:
                result = await writing_svc.generate(
                    db, user_id=user_id, writing_id=wid,
                    payload=_payload(snapshot_id, outline, "pgr18meta-gen",
                                     variants=["original_voice"]),
                )
                assert result.status_code == 201, result.body
                num = result.body["versions_summary"][0]["version"]
                assert INJ_TITLE not in json.dumps(result.body, ensure_ascii=False)

            async with SessionMaker() as db:
                view = await writing_svc.get_version(
                    db, user_id=user_id, writing_id=wid, version=num
                )
                blob = json.dumps(view, ensure_ascii=False, default=str)
                assert INJ_TITLE not in blob
                assert INJ_HEADING not in blob
                assert INJ_REVIEW not in blob
                assert view["version"]["title"] == "PG_R18_META_WORK_6703"

                deleted = await notes_svc.delete_note(
                    db,
                    user_id=user_id,
                    note_id=note_id,
                    payload={"client_request_id": "pgr18meta-del",
                             "expected_version": 1, "permanent": True},
                )
                assert deleted.status_code == 200

            async with SessionMaker() as db:
                view = await writing_svc.get_version(
                    db, user_id=user_id, writing_id=wid, version=num
                )
                blob = json.dumps(view, ensure_ascii=False, default=str)
                for marker in (INJ_TITLE, INJ_HEADING, INJ_REVIEW,
                               "PG_R18_META_NOTE_6701", "PG_R18_META_BODY_6702"):
                    assert marker not in blob
                js, _, _ = await writing_svc.export_writing(
                    db, user_id=user_id, writing_id=wid, fmt="json", version=num
                )
                for marker in (INJ_TITLE, INJ_HEADING, INJ_REVIEW,
                               "PG_R18_META_NOTE_6701"):
                    assert marker not in js
        finally:
            await engine.dispose()

    asyncio.run(_run())
