"""B2a/P3a 写作持久化 PostgreSQL 隔离验证（仅独占随机库，不连接试用库）。

与 SQLite 用例互补：验证 JSONB 列、行锁/乐观锁、唯一约束与跨会话读回。
未配置 P1_TEST_PG_ADMIN_URL 或 POSTGRES_* 时跳过（CI 集成任务自动执行）。
"""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.database import Base
import src.models as _models  # noqa: F401
from src.models import User
from src.services import personal_memory_service as mem_svc
from src.services import personal_notes_service as notes_service
from src.services import personal_writing_service as writing_svc
from tests.pg_isolation import (
    IsolationUnavailable,
    drop_isolated_database,
    resolve_isolated_database,
)


def _admin_env():
    admin = os.getenv("P1_TEST_PG_ADMIN_URL", "")
    if admin:
        return {"P1_TEST_PG_ADMIN_URL": admin}
    user = os.getenv("POSTGRES_USER")
    password = os.getenv("POSTGRES_PASSWORD")
    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    dbname = os.getenv("POSTGRES_DB", "postgres")
    if not (user and password and host and port and dbname):
        return {}
    url = URL.create(
        "postgresql+psycopg2",
        username=user,
        password=password,
        host=host,
        port=int(port),
        database=dbname,
    )
    return {"P1_TEST_PG_ADMIN_URL": url.render_as_string(hide_password=False)}


@pytest.fixture()
def isolated_db():
    env = _admin_env()
    if not env.get("P1_TEST_PG_ADMIN_URL"):
        pytest.skip("需要 P1_TEST_PG_ADMIN_URL 或 POSTGRES_* 隔离测试库配置")
    try:
        db = resolve_isolated_database(env)
    except IsolationUnavailable as exc:
        pytest.skip(str(exc))
    try:
        yield db
    finally:
        if db.created:
            drop_isolated_database(db)


async def _prepare_schema_async(isolated_db):
    sync_engine = create_engine(isolated_db.sync_url)
    try:
        Base.metadata.create_all(sync_engine)
    finally:
        sync_engine.dispose()
    return create_async_engine(isolated_db.async_url, pool_pre_ping=True)


def _note_payload(req: str, title: str, body: str):
    return {
        "client_request_id": req,
        "title": title,
        "body": body,
        "event_time": "2026-12-27T10:00:00+08:00",
        "timezone": "Asia/Shanghai",
        "tags": ["合成"],
    }


async def _new_user_and_note(SessionMaker, req: str):
    user_id = str(uuid.uuid4())
    async with SessionMaker() as db:
        db.add(User(id=uuid.UUID(user_id), username=f"pw-{user_id[:8]}", password_hash="x"))
        await db.commit()
        created = await notes_service.create_note(
            db,
            user_id=user_id,
            payload=_note_payload(f"{req}-note", "PG 合成随笔", "PG 合成素材正文段落。"),
        )
        note_id = created.body["note"]["id"]
        selection = await notes_service._build_material_selection(
            db, user_id=user_id, payload={"include_note_ids": [note_id]}
        )
        snap_payload = {
            "client_request_id": f"{req}-snap",
            "purpose": "writing",
            "selection_mode": "include_ids",
            "selection": {"include_note_ids": [note_id]},
            "expected_selection_sha256": selection["selection_sha256"],
        }
    return user_id, snap_payload


def test_pg_writing_full_flow_and_isolation(isolated_db):
    async def _run():
        engine = await _prepare_schema_async(isolated_db)
        SessionMaker = async_sessionmaker(engine, expire_on_commit=False)
        try:
            user_id, snap_payload = await _new_user_and_note(SessionMaker, "pgw")
            other_id = str(uuid.uuid4())
            async with SessionMaker() as db:
                db.add(User(id=uuid.UUID(other_id), username="pgw-other", password_hash="x"))
                await db.commit()

            async with SessionMaker() as db:
                snap = await mem_svc.create_snapshot(db, user_id=user_id, payload=snap_payload)
                snapshot_id = snap.body["snapshot"]["id"]

                created = await writing_svc.create_writing(
                    db,
                    user_id=user_id,
                    payload={
                        "client_request_id": "pgw-create",
                        "snapshot_id": snapshot_id,
                        "title": "PG 合成写作",
                    },
                )
                assert created.status_code == 201
                wid = created.body["writing"]["id"]
                outline_v1 = created.body["version"]

                # 人工修改提纲 v2（保留段落 id）
                paragraphs = [
                    {
                        "paragraph_id": p["paragraph_id"],
                        "role": p["role"],
                        "text": f"{p['text']}（PG 修改）",
                    }
                    for p in outline_v1["paragraphs"]
                ]
                outline2 = await writing_svc.save_outline(
                    db,
                    user_id=user_id,
                    writing_id=wid,
                    payload={
                        "client_request_id": "pgw-outline2",
                        "expected_version": 1,
                        "paragraphs": paragraphs,
                    },
                )
                assert outline2.status_code == 201
                v2 = outline2.body["version"]

                confirmed = await writing_svc.confirm_outline(
                    db,
                    user_id=user_id,
                    writing_id=wid,
                    version=2,
                    payload={"client_request_id": "pgw-confirm"},
                )
                assert confirmed.status_code == 201

                saved = await writing_svc.save_version(
                    db,
                    user_id=user_id,
                    writing_id=wid,
                    payload={
                        "client_request_id": "pgw-save3",
                        "expected_version": 2,
                        "title": "PG 合成定稿",
                        "paragraphs": [
                            {
                                "paragraph_id": p["paragraph_id"],
                                "role": p["role"],
                                "text": "PG 人工定稿正文。",
                            }
                            for p in v2["paragraphs"]
                        ],
                    },
                )
                assert saved.status_code == 201
                v3 = saved.body["version"]

                # 生成入口 503 + 批次重放
                gen_payload = {
                    "client_request_id": "pgw-gen",
                    "snapshot_id": snapshot_id,
                    "outline_version_id": v2["id"],
                    "outline_sha256": v2["content_sha256"],
                }
                with pytest.raises(writing_svc.PersonalWritingError) as exc_info:
                    await writing_svc.generate(
                        db, user_id=user_id, writing_id=wid, payload=gen_payload
                    )
                assert exc_info.value.status_code == 503
                batch_id = exc_info.value.extra["batch"]["id"]

            # 新会话读回（模拟刷新）
            async with SessionMaker() as db:
                detail = await writing_svc.get_writing_detail(
                    db, user_id=user_id, writing_id=wid
                )
                assert [v["version"] for v in detail["versions_summary"]] == [1, 2, 3]
                assert detail["confirmation_status"]["current"] is True
                version3 = await writing_svc.get_version(
                    db, user_id=user_id, writing_id=wid, version=3
                )
                assert version3["version"]["content_sha256"] == v3["content_sha256"]
                # P1-3：v2 事实改写后证据 detach，v3 复制改写文案不再继承原文 evidence。
                assert version3["source_availability"]["total"] == 0

                exported, media_type, filename = await writing_svc.export_writing(
                    db, user_id=user_id, writing_id=wid, fmt="json"
                )
                assert "application/json" in media_type
                assert filename.endswith(".json")
                assert "PG 人工定稿正文。" in exported

                batch = await writing_svc.get_batch(
                    db, user_id=user_id, writing_id=wid, batch_id=batch_id
                )
                assert batch["batch"]["status"] == "failed"

                # 跨账号统一 404
                with pytest.raises(writing_svc.PersonalWritingError) as exc_other:
                    await writing_svc.get_writing_detail(
                        db, user_id=other_id, writing_id=wid
                    )
                assert exc_other.value.status_code == 404

                # 乐观锁冲突
                with pytest.raises(writing_svc.PersonalWritingError) as exc_conflict:
                    await writing_svc.save_version(
                        db,
                        user_id=user_id,
                        writing_id=wid,
                        payload={
                            "client_request_id": "pgw-stale",
                            "expected_version": 2,
                            "paragraphs": [{"role": "paragraph", "text": "过期"}],
                        },
                    )
                assert exc_conflict.value.status_code == 409

        finally:
            await engine.dispose()

    asyncio.run(_run())
