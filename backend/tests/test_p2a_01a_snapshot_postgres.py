"""A1a 快照一致性 PostgreSQL 双连接验证（仅独占隔离随机库，不连接私人试用库）。"""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from sqlalchemy import create_engine, func, select, update
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.database import Base
import src.models as _models  # noqa: F401
from src.models import PersonalMaterialSnapshot, PersonalNote, User
from src.services import personal_memory_service as mem_svc
from src.services import personal_notes_service as notes_service
from src.services.personal_ledger_export import export_personal_source_ledger
from tests.pg_isolation import (
    IsolationUnavailable,
    drop_isolated_database,
    resolve_isolated_database,
)


def _admin_env():
    admin = os.getenv("P1_TEST_PG_ADMIN_URL", "")
    if admin:
        return {"P1_TEST_PG_ADMIN_URL": admin}
    # CI 集成任务已提供 POSTGRES_* 服务账号；仅用于创建/销毁随机独占测试库。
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


def _note_payload(req: str, title: str, body: str):
    return {
        "client_request_id": req,
        "title": title,
        "body": body,
        "event_time": "2026-12-27T10:00:00+08:00",
        "timezone": "Asia/Shanghai",
        "tags": [],
    }


async def _prepare_schema_async(isolated_db):
    sync_engine = create_engine(isolated_db.sync_url)
    try:
        Base.metadata.create_all(sync_engine)
    finally:
        sync_engine.dispose()
    engine = create_async_engine(isolated_db.async_url, pool_pre_ping=True)
    return engine


async def _new_user_and_note(SessionMaker, req: str, title: str, body: str):
    user_id = str(uuid.uuid4())
    async with SessionMaker() as db:
        db.add(User(id=uuid.UUID(user_id), username=f"u-{user_id[:8]}", password_hash="x"))
        await db.commit()
        created = await notes_service.create_note(
            db, user_id=user_id, payload=_note_payload(req, title, body)
        )
        note_id = created.body["note"]["id"]
        sel = await notes_service._build_material_selection(
            db, user_id=user_id, payload={"include_note_ids": [note_id]}
        )
        payload = {
            "client_request_id": f"snap-{req}",
            "purpose": "writing",
            "selection_mode": "include_ids",
            "selection": {"include_note_ids": [note_id]},
            "expected_selection_sha256": sel["selection_sha256"],
        }
    return user_id, note_id, payload


class _BlockingCommitSession:
    """代理 AsyncSession，在本事务已持锁并 flush 后暂停于 commit 前。"""

    def __init__(self, session, reached_commit: asyncio.Event, release: asyncio.Event):
        self._session = session
        self._reached_commit = reached_commit
        self._release = release
        self._block_once = True

    def __getattr__(self, name):
        return getattr(self._session, name)

    async def commit(self):
        if self._block_once:
            self._block_once = False
            self._reached_commit.set()
            await self._release.wait()
        return await self._session.commit()


def test_postgres_delete_first_rejects_and_create_first_then_delete_invalidates(isolated_db):
    async def _run():
        engine = await _prepare_schema_async(isolated_db)
        SessionMaker = async_sessionmaker(engine, expire_on_commit=False)
        try:
            # 场景 1：删除先持有行锁并提交 -> 创建快照等待后必须拒绝，不生成快照、不返回正文
            user1, note1, payload1 = await _new_user_and_note(
                SessionMaker, "pg-delete-first", "先删", "先删除的正文内容"
            )
            async with SessionMaker() as delete_session:
                locked = (
                    await delete_session.execute(
                        select(PersonalNote)
                        .where(PersonalNote.id == note1)
                        .with_for_update()
                    )
                ).scalars().first()
                assert locked is not None

                async def _create_new():
                    async with SessionMaker() as create_session:
                        return await mem_svc.create_snapshot(
                            create_session, user_id=user1, payload=payload1
                        )

                create_task = asyncio.create_task(_create_new())
                await asyncio.sleep(0.4)
                assert not create_task.done(), "创建事务应阻塞在笔记行锁上"
                deleted = await notes_service.delete_note(
                    delete_session,
                    user_id=user1,
                    note_id=note1,
                    payload={
                        "client_request_id": "pg-delete-first-del",
                        "expected_version": 1,
                        "permanent": True,
                    },
                )
                assert deleted.status_code == 200
                with pytest.raises(mem_svc.PersonalMemoryError) as exc_info:
                    await asyncio.wait_for(create_task, 5)
                assert exc_info.value.status_code == 409
                assert exc_info.value.code == "selection_changed"
                assert "先删除的正文内容" not in str(exc_info.value)
            async with SessionMaker() as check:
                assert int(
                    await check.scalar(
                        select(func.count()).select_from(PersonalMaterialSnapshot)
                    )
                    or 0
                ) == 0

            # 场景 2：创建先持锁并 flush -> 删除阻塞；创建提交后删除完成，详情/重放/分页立即失效
            user2, note2, payload2 = await _new_user_and_note(
                SessionMaker, "pg-create-first", "先创建", "创建后应失效的正文"
            )
            reached = asyncio.Event()
            release = asyncio.Event()
            raw_session = SessionMaker()
            blocker = _BlockingCommitSession(raw_session, reached, release)

            async def _create_blocked():
                try:
                    return await mem_svc.create_snapshot(
                        blocker, user_id=user2, payload=payload2
                    )
                finally:
                    await raw_session.close()

            create_task = asyncio.create_task(_create_blocked())
            await asyncio.wait_for(reached.wait(), 5)

            async def _delete_new():
                async with SessionMaker() as delete_session:
                    return await notes_service.delete_note(
                        delete_session,
                        user_id=user2,
                        note_id=note2,
                        payload={
                            "client_request_id": "pg-create-first-del",
                            "expected_version": 1,
                            "permanent": True,
                        },
                    )

            delete_task = asyncio.create_task(_delete_new())
            await asyncio.sleep(0.4)
            assert not delete_task.done(), "删除事务应阻塞在创建事务持有的笔记行锁上"
            release.set()
            created = await asyncio.wait_for(create_task, 5)
            assert created.status_code == 201
            snapshot_id = created.body["snapshot"]["id"]

            deleted2 = await asyncio.wait_for(delete_task, 5)
            assert deleted2.status_code == 200
            assert deleted2.body["delete_state"] == "deleted"

            async with SessionMaker() as read:
                detail = await mem_svc.get_snapshot(read, user_id=user2, snapshot_id=snapshot_id)
                page = await mem_svc.get_snapshot_items(
                    read, user_id=user2, snapshot_id=snapshot_id, limit=10
                )
                replay = await mem_svc.create_snapshot(read, user_id=user2, payload=payload2)
            for body in (detail.body, page, replay.body):
                assert body["validity"]["valid"] is False
                assert all(
                    item["valid"] is False and item["paragraphs"] == []
                    for item in body["items"]
                )
                assert "创建后应失效的正文" not in str(body)
            assert detail.body["snapshot"]["invalid_reason"] in {
                "source_deleted",
                "source_revision_missing",
            }
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_postgres_withdrawn_snapshot_priority_on_detail_pagination_replay(isolated_db):
    async def _run():
        engine = await _prepare_schema_async(isolated_db)
        SessionMaker = async_sessionmaker(engine, expire_on_commit=False)
        try:
            user, _note, payload = await _new_user_and_note(
                SessionMaker, "pg-withdrawn", "撤回", "撤回后不可返回的原文"
            )
            async with SessionMaker() as db:
                created = await mem_svc.create_snapshot(db, user_id=user, payload=payload)
                snapshot_id = created.body["snapshot"]["id"]
                await db.execute(
                    update(PersonalMaterialSnapshot)
                    .where(PersonalMaterialSnapshot.id == snapshot_id)
                    .values(invalidated_at=func.now(), invalid_reason="withdrawn")
                )
                await db.commit()

            async with SessionMaker() as db:
                detail = await mem_svc.get_snapshot(db, user_id=user, snapshot_id=snapshot_id)
                page = await mem_svc.get_snapshot_items(
                    db, user_id=user, snapshot_id=snapshot_id, limit=10
                )
                replay = await mem_svc.create_snapshot(db, user_id=user, payload=payload)
            for body in (detail.body, page, replay.body):
                assert body["validity"]["valid"] is False
                assert body["validity"]["withdrawn"] is True
                assert body["validity"]["invalid_reason"] == "withdrawn"
                assert all(
                    item["valid"] is False and item["paragraphs"] == []
                    for item in body["items"]
                )
                assert "撤回后不可返回的原文" not in str(body)
        finally:
            await engine.dispose()

    asyncio.run(_run())


async def _two_note_filter_snapshot_pg(SessionMaker, req: str, marker: str):
    """两篇同关键词随笔 + filters(q) 快照（A1b 反例的 PG 版本）。"""
    user_id = str(uuid.uuid4())
    async with SessionMaker() as db:
        db.add(User(id=uuid.UUID(user_id), username=f"u-{user_id[:8]}", password_hash="x"))
        await db.commit()
        n1 = (
            await notes_service.create_note(
                db,
                user_id=user_id,
                payload=_note_payload(req + "-n1", "甲", f"甲正文 {marker}\n\n甲二段"),
            )
        ).body["note"]["id"]
        n2 = (
            await notes_service.create_note(
                db,
                user_id=user_id,
                payload=_note_payload(req + "-n2", "乙", f"乙正文 {marker}\n\n乙二段"),
            )
        ).body["note"]["id"]
        sel = await notes_service._build_material_selection(
            db, user_id=user_id, payload={"q": marker}
        )
        payload = {
            "client_request_id": f"snap-{req}",
            "purpose": "writing",
            "selection_mode": "filters",
            "selection": {"q": marker},
            "expected_selection_sha256": sel["selection_sha256"],
        }
        created = await mem_svc.create_snapshot(db, user_id=user_id, payload=payload)
        snapshot_id = created.body["snapshot"]["id"]
    return user_id, n1, n2, snapshot_id, payload


def test_postgres_a1b_delete_marks_and_all_entries_consistent(isolated_db):
    """A1b 顺序回归（PG）：删除事务落标记后，导出/详情/分页/重放任意顺序一致。"""

    async def _run():
        engine = await _prepare_schema_async(isolated_db)
        SessionMaker = async_sessionmaker(engine, expire_on_commit=False)
        marker = "PG-A1B-SYNTHETIC-MARKER"
        try:
            user, n1, _n2, sid, payload = await _two_note_filter_snapshot_pg(
                SessionMaker, "pg-a1b-order", marker
            )

            async with SessionMaker() as db:
                deleted = await notes_service.delete_note(
                    db,
                    user_id=user,
                    note_id=n1,
                    payload={
                        "client_request_id": "pg-a1b-order-del",
                        "expected_version": 1,
                        "permanent": True,
                    },
                )
                assert deleted.status_code == 200

            # 新会话：权威标记已在删除事务中提交，导出在任何读取前即为空。
            async with SessionMaker() as db:
                row = await db.get(PersonalMaterialSnapshot, sid)
                assert row.invalidated_at is not None
                assert row.invalid_reason == "source_deleted"
                ledger = await export_personal_source_ledger(db, user_id=user)
                assert ledger["snapshots"] == []

                detail = await mem_svc.get_snapshot(db, user_id=user, snapshot_id=sid)
                page = await mem_svc.get_snapshot_items(
                    db, user_id=user, snapshot_id=sid, limit=10
                )
                replay = await mem_svc.create_snapshot(
                    db, user_id=user, payload=payload
                )

            for body in (detail.body, page, replay.body):
                assert body["validity"]["valid"] is False
                assert body["validity"]["invalid_reason"] == "source_deleted"
                assert all(
                    item["valid"] is False and item["paragraphs"] == []
                    for item in body["items"]
                )
                assert marker not in str(body)
                assert "甲正文" not in str(body) and "乙正文" not in str(body)
            assert detail.body["snapshot"]["selection_spec"]["redacted"] is True
            assert page["selection_spec"]["redacted"] is True

            # 先分页再导出（与“先导出”顺序互换），结果仍一致。
            async with SessionMaker() as db:
                await mem_svc.get_snapshot_items(
                    db, user_id=user, snapshot_id=sid, limit=10
                )
                ledger2 = await export_personal_source_ledger(db, user_id=user)
                assert ledger2["snapshots"] == []
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_postgres_a1b_concurrent_delete_and_export_read_committed(isolated_db):
    """A1b 并发回归（PG）：删除未提交时导出可见旧状态；提交后所有入口立即一致。"""

    async def _run():
        engine = await _prepare_schema_async(isolated_db)
        SessionMaker = async_sessionmaker(engine, expire_on_commit=False)
        marker = "PG-A1B-CONCURRENT-MARKER"
        try:
            user, n1, _n2, sid, _payload = await _two_note_filter_snapshot_pg(
                SessionMaker, "pg-a1b-concurrent", marker
            )

            # 会话 A 持有被删笔记行锁且不提交，阻塞删除事务 B。
            lock_session = SessionMaker()
            locked = (
                await lock_session.execute(
                    select(PersonalNote)
                    .where(PersonalNote.id == n1)
                    .with_for_update()
                )
            ).scalars().first()
            assert locked is not None

            async def _delete_new():
                async with SessionMaker() as delete_session:
                    return await notes_service.delete_note(
                        delete_session,
                        user_id=user,
                        note_id=n1,
                        payload={
                            "client_request_id": "pg-a1b-concurrent-del",
                            "expected_version": 1,
                            "permanent": True,
                        },
                    )

            delete_task = asyncio.create_task(_delete_new())
            await asyncio.sleep(0.5)
            assert not delete_task.done(), "删除事务应阻塞在笔记行锁上"

            # 读已提交：删除尚未提交，其他会话导出仍可见该有效快照（不提前失效）。
            async with SessionMaker() as export_session:
                ledger_before = await export_personal_source_ledger(
                    export_session, user_id=user
                )
                assert [s["id"] for s in ledger_before["snapshots"]] == [sid]

            # 释放 A 的锁（回滚），B 的删除完成并提交。
            await lock_session.rollback()
            await lock_session.close()
            deleted = await asyncio.wait_for(delete_task, 5)
            assert deleted.status_code == 200

            async with SessionMaker() as db:
                ledger_after = await export_personal_source_ledger(db, user_id=user)
                assert ledger_after["snapshots"] == []
                detail = await mem_svc.get_snapshot(db, user_id=user, snapshot_id=sid)
                page = await mem_svc.get_snapshot_items(
                    db, user_id=user, snapshot_id=sid, limit=10
                )
            assert detail.body["validity"]["valid"] is False
            assert page["validity"]["valid"] is False
            assert marker not in str(detail.body) and marker not in str(page)
        finally:
            await engine.dispose()

    asyncio.run(_run())