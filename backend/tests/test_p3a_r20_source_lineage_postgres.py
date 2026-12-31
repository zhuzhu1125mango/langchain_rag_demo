"""R20 PostgreSQL 独占隔离回归（随机库，仅允许本轮临时 PG17，绝不连 5433）。

覆盖：生成草稿独立来源链接、整版采纳保留、同文异篇、撤回后不可用/导出无原文。
未配置 P1_TEST_PG_ADMIN_URL 时跳过；夹具只创建/删除 p1_isolated_* 随机库。
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid

import pytest

from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_memory_service as mem_svc
from src.services import personal_notes_service as notes_service
from src.services import personal_writing_service as writing_svc
from tests.pg_isolation import (
    IsolationUnavailable,
    drop_isolated_database,
    resolve_isolated_database,
)
from tests.test_p3a_b2b01_postgres import _enable, _prepare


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
        "variants": variants or ["original_voice"],
        "model_route": "mock",
    }


def _link_key(link):
    return (
        link["source_note_id"],
        int(link["source_note_version"]),
        int(link["source_char_start"]),
        int(link["source_char_end"]),
        link["quote_hash"],
    )


def _cite_key(cite):
    return (
        cite["note_id"],
        int(cite["note_version"]),
        int(cite["char_start"]),
        int(cite["char_end"]),
        str(cite["quote_hash"]),
    )


async def _setup_writing(SessionMaker, req, *, two_notes=False):
    user_id = str(uuid.uuid4())
    async with SessionMaker() as db:
        from src.models import User

        db.add(User(id=uuid.UUID(user_id), username=f"r20-{req[:8]}", password_hash="x"))
        await db.commit()

        note_ids = []
        bodies = (
            ["R20 PG 同文异篇专属正文，验证两条独立来源链接身份绑定。"] * 2
            if two_notes
            else ["PG 合成素材第一段。\n\n第二段。"]
        )
        titles = ["R20PG同文甲", "R20PG同文乙"] if two_notes else ["PG 生成素材"]
        for idx, (title, body) in enumerate(zip(titles, bodies)):
            created_note = await notes_service.create_note(
                db,
                user_id=user_id,
                payload={
                    "client_request_id": f"{req}-note-{idx}",
                    "title": title,
                    "body": body,
                    "event_time": "2026-12-31T10:00:00+08:00",
                    "timezone": "Asia/Shanghai",
                    "tags": ["合成"],
                },
            )
            note_ids.append(created_note.body["note"]["id"])

        selection = await notes_service._build_material_selection(
            db, user_id=user_id, payload={"include_note_ids": note_ids}
        )
        snap = await mem_svc.create_snapshot(
            db,
            user_id=user_id,
            payload={
                "client_request_id": f"{req}-snap",
                "purpose": "writing",
                "selection_mode": "include_ids",
                "selection": {"include_note_ids": note_ids},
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
                "title": "PG R20 写作",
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
    return user_id, snapshot_id, wid, outline, note_ids


async def _adopt(db, user_id, wid, draft_view, request_id):
    detail = await writing_svc.get_writing_detail(db, user_id=user_id, writing_id=wid)
    current = detail["current_version"]
    draft = draft_view["version"]
    paragraphs = [
        {k: p[k] for k in ("paragraph_id", "role", "text")}
        for p in draft["paragraphs"]
    ]
    saved = await writing_svc.save_version(
        db,
        user_id=user_id,
        writing_id=wid,
        payload={
            "client_request_id": request_id,
            "parent_version_id": draft["id"],
            "expected_version": current,
            "title": draft["title"],
            "paragraphs": paragraphs,
        },
    )
    assert saved.status_code == 201, saved.body
    final_num = saved.body["version"]["version"]
    return await writing_svc.get_version(
        db, user_id=user_id, writing_id=wid, version=final_num
    )


def test_pg_r20_draft_links_and_whole_adopt(isolated_db):
    async def _run():
        engine, SessionMaker = await _prepare(isolated_db)
        try:
            user_id, snapshot_id, wid, outline, _notes = await _setup_writing(
                SessionMaker, "pgr20one"
            )
            _enable()
            async with SessionMaker() as db:
                gen = await writing_svc.generate(
                    db,
                    user_id=user_id,
                    writing_id=wid,
                    payload=_payload(snapshot_id, outline, "pgr20one-gen"),
                )
                assert gen.status_code == 201, gen.body
                num = gen.body["versions_summary"][0]["version"]
                draft_view = await writing_svc.get_version(
                    db, user_id=user_id, writing_id=wid, version=num
                )
                nested = [
                    cite
                    for p in draft_view["version"]["paragraphs"]
                    for cite in (p.get("citations") or [])
                ]
                assert nested
                draft_keys = sorted(_link_key(l) for l in draft_view["source_links"])
                assert draft_keys == sorted(_cite_key(c) for c in nested)

                final_view = await _adopt(
                    db, user_id, wid, draft_view, "pgr20one-save"
                )
                final_keys = sorted(
                    _link_key(l) for l in final_view["source_links"]
                )
                assert final_keys == draft_keys

                smap = await writing_svc.get_source_map(
                    db, user_id=user_id, writing_id=wid,
                    version=final_view["version"]["version"],
                )
                map_keys = sorted(
                    _link_key(l)
                    for item in smap["items"]
                    for l in item["source_links"]
                )
                assert map_keys == draft_keys

                content, _media, _filename = await writing_svc.export_writing(
                    db,
                    user_id=user_id,
                    writing_id=wid,
                    fmt="json",
                    version=final_view["version"]["version"],
                )
                payload = json.loads(content)
                assert sorted(_link_key(l) for l in payload["source_links"]) == draft_keys

                md, _media, _filename = await writing_svc.export_writing(
                    db,
                    user_id=user_id,
                    writing_id=wid,
                    fmt="markdown",
                    version=final_view["version"]["version"],
                )
                assert "## 来源附录" in md
                assert all(key[4] in md for key in draft_keys)
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_pg_r20_same_text_two_notes(isolated_db):
    async def _run():
        engine, SessionMaker = await _prepare(isolated_db)
        try:
            user_id, snapshot_id, wid, outline, note_ids = await _setup_writing(
                SessionMaker, "pgr20two", two_notes=True
            )
            _enable()
            async with SessionMaker() as db:
                gen = await writing_svc.generate(
                    db,
                    user_id=user_id,
                    writing_id=wid,
                    payload=_payload(snapshot_id, outline, "pgr20two-gen"),
                )
                assert gen.status_code == 201, gen.body
                num = gen.body["versions_summary"][0]["version"]
                draft_view = await writing_svc.get_version(
                    db, user_id=user_id, writing_id=wid, version=num
                )
                keys = {_link_key(l) for l in draft_view["source_links"]}
                assert {k[0] for k in keys} == set(note_ids)
                assert len(keys) >= 2

                final_view = await _adopt(
                    db, user_id, wid, draft_view, "pgr20two-save"
                )
                final_keys = {_link_key(l) for l in final_view["source_links"]}
                assert final_keys == keys
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_pg_r20_withdraw_exports_clean(isolated_db):
    async def _run():
        engine, SessionMaker = await _prepare(isolated_db)
        try:
            user_id, snapshot_id, wid, outline, _notes = await _setup_writing(
                SessionMaker, "pgr20wd"
            )
            _enable()
            async with SessionMaker() as db:
                gen = await writing_svc.generate(
                    db,
                    user_id=user_id,
                    writing_id=wid,
                    payload=_payload(snapshot_id, outline, "pgr20wd-gen"),
                )
                assert gen.status_code == 201, gen.body
                num = gen.body["versions_summary"][0]["version"]
                before = await writing_svc.get_version(
                    db, user_id=user_id, writing_id=wid, version=num
                )
                quotes = [l.get("quote") for l in before["source_links"] if l.get("quote")]
                assert before["source_links"]

                await mem_svc.withdraw_snapshot_authorization(
                    db, user_id=user_id, snapshot_id=snapshot_id
                )

                after = await writing_svc.get_version(
                    db, user_id=user_id, writing_id=wid, version=num
                )
                assert all(l["available"] is False for l in after["source_links"])
                content, _m, _f = await writing_svc.export_writing(
                    db, user_id=user_id, writing_id=wid, fmt="json", version=num
                )
                for quote in quotes:
                    assert quote not in content
        finally:
            await engine.dispose()

    asyncio.run(_run())
