"""B2b-01 PostgreSQL 独占隔离验证（随机库，绝不连接 5433/postgres-dev）。

覆盖：JSONB 审计字段、部分唯一活跃批次索引、行锁取消、重启回收、跨账号 404、
成功双 draft 版本在新会话读回。未配置 P1_TEST_PG_ADMIN_URL 时跳过。
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.database import Base
import src.models as _models  # noqa: F401
from src.models import (
    PersonalWritingGenerationBatch,
    PersonalWritingVersion,
    User,
)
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


@pytest.fixture(autouse=True)
def _reset_globals():
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)
    yield
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)


def _admin_env():
    admin = os.getenv("P1_TEST_PG_ADMIN_URL", "")
    return {"P1_TEST_PG_ADMIN_URL": admin} if admin else {}


@pytest.fixture()
def isolated_db():
    env = _admin_env()
    if not env.get("P1_TEST_PG_ADMIN_URL"):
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


async def _prepare(isolated_db):
    sync_engine = create_engine(isolated_db.sync_url)
    try:
        Base.metadata.create_all(sync_engine)
    finally:
        sync_engine.dispose()
    engine = create_async_engine(isolated_db.async_url, pool_pre_ping=True)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def _setup(SessionMaker, req: str):
    user_id = str(uuid.uuid4())
    other_id = str(uuid.uuid4())
    async with SessionMaker() as db:
        db.add_all([
            User(id=uuid.UUID(user_id), username=f"b2b-{req[:8]}", password_hash="x"),
            User(id=uuid.UUID(other_id), username=f"b2b-o-{req[:8]}", password_hash="x"),
        ])
        await db.commit()
        created_note = await notes_service.create_note(
            db,
            user_id=user_id,
            payload={
                "client_request_id": f"{req}-note",
                "title": "PG 生成素材",
                "body": "PG 合成素材第一段。\n\n第二段。",
                "event_time": "2026-12-31T10:00:00+08:00",
                "timezone": "Asia/Shanghai",
                "tags": ["合成"],
            },
        )
        note_id = created_note.body["note"]["id"]
        selection = await notes_service._build_material_selection(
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
            payload={"client_request_id": f"{req}-w", "snapshot_id": snapshot_id, "title": "PG 写作"},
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
    return user_id, other_id, snapshot_id, wid, outline


def _enable():
    gen_config.configure(
        gen_config.GenerationSettings(
            enabled=True,
            routes=frozenset({"mock"}),
            default_route="mock",
            allow_mock=True,
            timeout_sec=30,
            stale_running_sec=300,
        )
    )


def test_pg_generation_happy_cancel_reclaim_and_isolation(isolated_db):
    async def _run():
        engine, SessionMaker = await _prepare(isolated_db)
        try:
            user_id, other_id, snapshot_id, wid, outline = await _setup(SessionMaker, "pgb2b")
            _enable()
            payload = {
                "client_request_id": "pgb2b-gen",
                "snapshot_id": snapshot_id,
                "outline_version_id": outline["id"],
                "outline_sha256": outline["content_sha256"],
                "variants": ["original_voice", "literary_prose"],
                "model_route": "mock",
            }

            async with SessionMaker() as db:
                result = await writing_svc.generate(
                    db, user_id=user_id, writing_id=wid, payload=payload
                )
                assert result.status_code == 201, result.body
                batch_id = result.body["batch"]["id"]
                assert result.body["batch"]["status"] == "succeeded"
                assert len(result.body["versions_summary"]) == 2

            # 新会话读回
            async with SessionMaker() as db:
                got = await writing_svc.get_batch(
                    db, user_id=user_id, writing_id=wid, batch_id=batch_id
                )
                assert got["batch"]["status"] == "succeeded"
                assert {v["variant"] for v in got["versions_summary"]} == {
                    "original_voice",
                    "literary_prose",
                }
                assert all(v["kind"] == "draft" for v in got["versions_summary"])
                listing = await writing_svc.list_batches(
                    db, user_id=user_id, writing_id=wid
                )
                assert listing["count"] == 1

                # 跨账号 404
                with pytest.raises(writing_svc.PersonalWritingError) as exc:
                    await writing_svc.get_batch(
                        db, user_id=other_id, writing_id=wid, batch_id=batch_id
                    )
                assert exc.value.status_code == 404

            # 取消幂等（直接构造 pending 批次）
            async with SessionMaker() as db:
                now = datetime.now(timezone.utc)
                pending = PersonalWritingGenerationBatch(
                    id=str(uuid.uuid4()),
                    user_id=user_id,
                    writing_id=wid,
                    client_request_id="pgb2b-cancel-x",
                    request_digest="d-cancel",
                    snapshot_id=snapshot_id,
                    snapshot_sha256=outline["content_sha256"],
                    outline_version_id=outline["id"],
                    outline_sha256=outline["content_sha256"],
                    variants=["original_voice"],
                    model_route_id="mock",
                    status="pending",
                    created_at=now,
                    updated_at=now,
                )
                db.add(pending)
                await db.commit()
                c1 = await writing_svc.cancel_batch(
                    db,
                    user_id=user_id,
                    writing_id=wid,
                    batch_id=pending.id,
                    payload={"client_request_id": "pgb2b-ck"},
                )
                assert c1.status_code == 200
                assert c1.body["batch"]["status"] == "cancelled"
                c2 = await writing_svc.cancel_batch(
                    db,
                    user_id=user_id,
                    writing_id=wid,
                    batch_id=pending.id,
                    payload={"client_request_id": "pgb2b-ck"},
                )
                assert c2.status_code == 200 and c2.replay is True
                with pytest.raises(writing_svc.PersonalWritingError) as exc2:
                    await writing_svc.cancel_batch(
                        db,
                        user_id=user_id,
                        writing_id=wid,
                        batch_id=pending.id,
                        payload={"client_request_id": "pgb2b-ck-2"},
                    )
                assert exc2.value.status_code == 409

            # 重启回收
            async with SessionMaker() as db:
                old = datetime.now(timezone.utc) - timedelta(hours=1)
                stale = PersonalWritingGenerationBatch(
                    id=str(uuid.uuid4()),
                    user_id=user_id,
                    writing_id=wid,
                    client_request_id="pgb2b-stale",
                    request_digest="d-stale",
                    snapshot_id=snapshot_id,
                    snapshot_sha256=outline["content_sha256"],
                    outline_version_id=outline["id"],
                    outline_sha256=outline["content_sha256"],
                    variants=["original_voice"],
                    model_route_id="mock",
                    status="running",
                    started_at=old,
                    created_at=old,
                    updated_at=old,
                )
                db.add(stale)
                await db.commit()
                reclaimed = await writing_svc.reclaim_stale_batches(db, writing_id=wid)
                assert reclaimed >= 1
                fresh = (
                    await db.execute(
                        select(PersonalWritingGenerationBatch).where(
                            PersonalWritingGenerationBatch.id == stale.id
                        )
                    )
                ).scalar_one()
                assert fresh.status == "failed"
                assert fresh.error_code == "stale_batch_reclaimed"

            # 部分唯一索引：同作品两个活跃批次必须被 PG 拒绝
            async with SessionMaker() as db:
                base = dict(
                    user_id=user_id,
                    writing_id=wid,
                    request_digest="d-active",
                    snapshot_id=snapshot_id,
                    snapshot_sha256=outline["content_sha256"],
                    outline_version_id=outline["id"],
                    outline_sha256=outline["content_sha256"],
                    variants=["original_voice"],
                    model_route_id="mock",
                    status="pending",
                    created_at=datetime.now(timezone.utc),
                    updated_at=datetime.now(timezone.utc),
                )
                db.add(PersonalWritingGenerationBatch(
                    id=str(uuid.uuid4()), client_request_id="pgb2b-active-1", **base
                ))
                await db.commit()
                db.add(PersonalWritingGenerationBatch(
                    id=str(uuid.uuid4()), client_request_id="pgb2b-active-2", **base
                ))
                with pytest.raises(IntegrityError):
                    await db.commit()
                await db.rollback()

            # 版本确实落库且回指批次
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
                assert all(v.generation_batch_id == batch_id for v in drafts)
        finally:
            await engine.dispose()

    asyncio.run(_run())


class _R13PgLateProvider(gen_provider.SimulatedGenerationModel):
    def __init__(self, outcome: str):
        super().__init__()
        self.outcome = outcome
        self.started = asyncio.Event()
        self.gate = asyncio.Event()

    async def generate(self, *, request):
        self.started.set()
        await self.gate.wait()
        if self.outcome == "error":
            raise gen_provider.ProviderError(
                "provider_timeout", "late provider failure", http_status=504
            )
        return await super().generate(request=request)


async def _wait_pg_running(SessionMaker, writing_id: str):
    for _ in range(100):
        async with SessionMaker() as db:
            row = (
                await db.execute(
                    select(PersonalWritingGenerationBatch).where(
                        PersonalWritingGenerationBatch.writing_id == writing_id
                    )
                )
            ).scalars().first()
            if row is not None and row.status == "running":
                return row.id
        await asyncio.sleep(0.02)
    raise AssertionError("PG batch did not reach running")


@pytest.mark.parametrize("late_outcome", ["success", "error"])
def test_r13_pg_dual_session_reclaimed_late_result_fenced(
    isolated_db, late_outcome
):
    async def _run():
        engine, SessionMaker = await _prepare(isolated_db)
        try:
            user_id, _, snapshot_id, wid, outline = await _setup(
                SessionMaker, f"r13pg-{late_outcome}"
            )
            _enable()
            provider = _R13PgLateProvider(late_outcome)
            gen_provider.set_test_provider(provider)
            payload = {
                "client_request_id": f"r13pg-{late_outcome}-gen",
                "snapshot_id": snapshot_id,
                "outline_version_id": outline["id"],
                "outline_sha256": outline["content_sha256"],
                "variants": ["original_voice", "literary_prose"],
                "model_route": "mock",
            }

            async with SessionMaker() as db:
                task = asyncio.create_task(
                    writing_svc.generate(
                        db, user_id=user_id, writing_id=wid, payload=payload
                    )
                )
                await provider.started.wait()
                batch_id = await _wait_pg_running(SessionMaker, wid)

                # 第二会话：时间注入模拟 20 分钟租约过期，并通过 get_batch 触发回收。
                async with SessionMaker() as reclaim_db:
                    stale = (
                        await reclaim_db.execute(
                            select(PersonalWritingGenerationBatch).where(
                                PersonalWritingGenerationBatch.id == batch_id
                            )
                        )
                    ).scalar_one()
                    stale.started_at = datetime.now(timezone.utc) - timedelta(minutes=20)
                    stale.updated_at = stale.started_at
                    await reclaim_db.commit()
                    got = await writing_svc.get_batch(
                        reclaim_db,
                        user_id=user_id,
                        writing_id=wid,
                        batch_id=batch_id,
                    )
                    assert got["batch"]["status"] == "failed"
                    assert got["batch"]["error_code"] == "stale_batch_reclaimed"

                # 模型提供方仍在等待时，主执行会话不得持有 idle-in-transaction 连接。
                async with SessionMaker() as activity_db:
                    idle_in_tx = (
                        await activity_db.execute(
                            text(
                                """
                                SELECT pid, state, left(query, 120) AS query
                                FROM pg_stat_activity
                                WHERE datname = current_database()
                                  AND state = 'idle in transaction'
                                """
                            )
                        )
                    ).all()
                    assert idle_in_tx == []

                provider.gate.set()
                with pytest.raises(writing_svc.PersonalWritingError) as exc_info:
                    await task
                assert exc_info.value.code == "batch_terminal_conflict"
                assert exc_info.value.extra["batch"]["status"] == "failed"
                assert (
                    exc_info.value.extra["batch"]["error_code"]
                    == "stale_batch_reclaimed"
                )

            async with SessionMaker() as verify_db:
                row = (
                    await verify_db.execute(
                        select(PersonalWritingGenerationBatch).where(
                            PersonalWritingGenerationBatch.id == batch_id
                        )
                    )
                ).scalar_one()
                assert row.status == "failed"
                assert row.error_code == "stale_batch_reclaimed"
                drafts = (
                    await verify_db.execute(
                        select(PersonalWritingVersion).where(
                            PersonalWritingVersion.generation_batch_id == batch_id
                        )
                    )
                ).scalars().all()
                assert drafts == []
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_r13_pg_reclaim_cancel_concurrency_has_single_consistent_terminal(isolated_db):
    async def _run():
        engine, SessionMaker = await _prepare(isolated_db)
        try:
            user_id, _, snapshot_id, wid, outline = await _setup(
                SessionMaker, "r13pg-race"
            )
            _enable()

            for index in range(3):
                batch_id = str(uuid.uuid4())
                old = datetime.now(timezone.utc) - timedelta(minutes=20)
                async with SessionMaker() as db:
                    db.add(
                        PersonalWritingGenerationBatch(
                            id=batch_id,
                            user_id=user_id,
                            writing_id=wid,
                            client_request_id=f"r13pg-race-{index}",
                            request_digest=f"d-race-{index}",
                            snapshot_id=snapshot_id,
                            snapshot_sha256=outline["content_sha256"],
                            outline_version_id=outline["id"],
                            outline_sha256=outline["content_sha256"],
                            variants=["original_voice"],
                            model_route_id="mock",
                            status="running",
                            attempt_count=1,
                            started_at=old,
                            created_at=old,
                            updated_at=old,
                        )
                    )
                    await db.commit()

                async def _reclaim():
                    async with SessionMaker() as db:
                        return await writing_svc.reclaim_stale_batches(
                            db, writing_id=wid
                        )

                async def _cancel():
                    async with SessionMaker() as db:
                        try:
                            result = await writing_svc.cancel_batch(
                                db,
                                user_id=user_id,
                                writing_id=wid,
                                batch_id=batch_id,
                                payload={
                                    "client_request_id": f"r13pg-race-ck-{index}"
                                },
                            )
                            return result.status_code, result.body["batch"]["status"]
                        except writing_svc.PersonalWritingError as exc:
                            return exc.status_code, exc.code

                reclaim_result, cancel_result = await asyncio.gather(
                    _reclaim(), _cancel()
                )
                assert reclaim_result in (0, 1)
                assert cancel_result[0] in (200, 409)

                async with SessionMaker() as db:
                    row = (
                        await db.execute(
                            select(PersonalWritingGenerationBatch).where(
                                PersonalWritingGenerationBatch.id == batch_id
                            )
                        )
                    ).scalar_one()
                    assert row.status in {"failed", "cancelled"}
                    if row.status == "failed":
                        assert row.error_code == "stale_batch_reclaimed"
                    else:
                        assert row.error_code == "cancelled_by_user"
                    drafts = (
                        await db.execute(
                            select(PersonalWritingVersion).where(
                                PersonalWritingVersion.generation_batch_id == batch_id
                            )
                        )
                    ).scalars().all()
                    assert drafts == []
        finally:
            await engine.dispose()

    asyncio.run(_run())
