"""AC-01 账号注销持久清理与来源账本删除回归（隔离 SQLite + 假对象存储）。"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from src.api.personal_attachments import router as attachments_router
from src.api.personal_memory import router as personal_memory_router
from src.api.personal_notes import router as personal_notes_router
from src.auth import CurrentUser, get_current_user
from src.database import Base, get_db
import src.models as _models  # noqa: F401
from src.models import (
    PersonalMaterialSnapshot,
    PersonalMaterialSnapshotItem,
    PersonalMaterialSnapshotParagraph,
    PersonalNote,
    PersonalNoteAttachment,
    PersonalSourceLink,
    User,
)
from src.models.personal_cleanup import PersonalAccountCleanupTask
from src.models.personal_inflight_upload import PersonalInflightUpload
from src.services import account_service
from src.services import personal_attachment_service as att_svc
from src.services import personal_cleanup_service as cleanup_svc
from src.services import personal_notes_service as notes_svc
from src.services.personal_memory_service import quote_hash
from src.services.personal_attachment_service import get_attachment_storage as _GET_ATTACHMENT_STORAGE


@compiles(JSONB, "sqlite")
def _compile_jsonb_for_sqlite(type_, compiler, **kw):  # pragma: no cover
    return "JSON"


class _AsyncFacade:
    def __init__(self, session: Session):
        self._session = session

    async def execute(self, statement, *args, **kwargs):
        return self._session.execute(statement, *args, **kwargs)

    async def scalar(self, statement, *args, **kwargs):
        return self._session.scalar(statement, *args, **kwargs)

    def add(self, instance):
        self._session.add(instance)

    def add_all(self, instances):
        self._session.add_all(list(instances))

    async def flush(self):
        self._session.flush()

    async def commit(self):
        self._session.commit()

    async def rollback(self):
        self._session.rollback()

    async def refresh(self, instance):
        self._session.refresh(instance)


class FakeStorage:
    def __init__(self):
        self.objects = {}
        self.content_types = {}
        self.fail_delete_prefix = False

    async def put(self, key, data, content_type):
        if getattr(self, "fail_put", False):
            raise OSError("synthetic storage put failure")
        self.objects[key] = data
        self.content_types[key] = content_type

    async def get(self, key):
        return self.objects.get(key)

    async def delete(self, key):
        self.objects.pop(key, None)

    async def delete_prefix(self, prefix):
        if self.fail_delete_prefix:
            raise OSError("synthetic storage delete failure")
        keys = [key for key in self.objects if key.startswith(prefix)]
        for key in keys:
            self.objects.pop(key, None)
        return len(keys)


class InFlightFaultStorage(FakeStorage):
    """可在首个对象写入前阻塞，并可分别注入缩略图写失败/前缀删除失败。"""

    def __init__(self):
        super().__init__()
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.block_once = True
        self.fail_thumb_put = False

    async def put(self, key, data, content_type):
        if self.block_once:
            self.block_once = False
            self.started.set()
            await self.release.wait()
        if self.fail_thumb_put and key.endswith("thumb.webp"):
            raise OSError("synthetic thumbnail write failure")
        await super().put(key, data, content_type)


@pytest.fixture()
def env():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    @event.listens_for(engine, "connect")
    def _fk(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    session = Session(engine)
    user_a = str(uuid.uuid4())
    user_b = str(uuid.uuid4())
    session.add_all(
        [
            User(id=uuid.UUID(user_a), username="alice", password_hash="x"),
            User(id=uuid.UUID(user_b), username="bob", password_hash="x"),
        ]
    )
    session.commit()
    try:
        yield {
            "engine": engine,
            "session": session,
            "db": _AsyncFacade(session),
            "user_a": user_a,
            "user_b": user_b,
            "storage": FakeStorage(),
        }
    finally:
        session.close()
        engine.dispose()


def _api(env, user_id):
    app = FastAPI()
    app.include_router(personal_notes_router, prefix="/api")
    app.include_router(personal_memory_router, prefix="/api")
    app.include_router(attachments_router, prefix="/api")
    app.dependency_overrides[get_db] = lambda: env["db"]
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id=user_id, is_authenticated=True, auth_method="jwt"
    )
    app.dependency_overrides[_GET_ATTACHMENT_STORAGE] = lambda: env["storage"]
    return TestClient(app)


def _make_note(env, user_id, req, body="正文独立保存，检索词A 合成", title="合成随笔"):
    res = asyncio.run(
        notes_svc.create_note(
            env["db"],
            user_id=user_id,
            payload={
                "client_request_id": req,
                "title": title,
                "body": body,
                "event_time": "2026-12-27T23:40:00+08:00",
                "timezone": "Asia/Shanghai",
                "tags": ["合成"],
            },
        )
    )
    return res.body["note"]["id"]


def _upload(client, note_id, req):
    resp = client.post(
        f"/api/personal/notes/{note_id}/attachments",
        data={"caption": "合成说明", "client_request_id": req},
        files={"file": ("synthetic.jpg", _jpeg(), "image/jpeg")},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["attachment"]["id"]


def _jpeg():
    import io

    from PIL import Image

    img = Image.new("RGB", (16, 12), (100, 140, 180))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def _preview(client, selection):
    resp = client.post("/api/personal/notes/material-preview", json=selection)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _snapshot(client, req, selection):
    preview = _preview(client, selection)
    resp = client.post(
        "/api/personal/materials/snapshots",
        json={
            "client_request_id": req,
            "purpose": "writing",
            "selection_mode": "include_ids" if "include_note_ids" in selection else "filters",
            "selection": selection,
            "expected_selection_sha256": preview["selection_sha256"],
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["snapshot"]["id"]


def _patch_external(monkeypatch, env):
    async def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr("src.services.vector_store.VectorStoreManager.get_instance", _noop)
    monkeypatch.setattr("src.services.minio_service.MinioService.get_instance", _noop)
    monkeypatch.setattr("src.services.agent_memory.delete_session_memories", _noop)
    monkeypatch.setattr("src.api.knowledge_base.invalidate_kb_list_cache", _noop)
    monkeypatch.setattr(
        "src.services.personal_attachment_service.get_attachment_storage",
        lambda: env["storage"],
    )


def _count(session, model, *where):
    stmt = select(func.count()).select_from(model)
    for clause in where:
        stmt = stmt.where(clause)
    return int(session.scalar(stmt) or 0)


def test_ac01_full_delete_failure_restart_retry_and_cross_account_isolation(env, monkeypatch):
    _patch_external(monkeypatch, env)
    client_a = _api(env, env["user_a"])
    client_b = _api(env, env["user_b"])

    note_a1 = _make_note(env, env["user_a"], "a-note-1", body="检索词A 第一段\n\n第二段")
    note_a2 = _make_note(env, env["user_a"], "a-note-2", body="检索词A 第三段")
    note_b = _make_note(env, env["user_b"], "b-note-1", body="乙的私有内容")

    att_a1 = _upload(client_a, note_a1, "a-up-1")
    att_a2 = _upload(client_a, note_a2, "a-up-2")
    att_b = _upload(client_b, note_b, "b-up-1")

    snap_a1 = _snapshot(client_a, "a-snap-filter", {"q": "检索词A"})
    snap_a2 = _snapshot(client_a, "a-snap-ids", {"include_note_ids": [note_a1, note_a2]})
    snap_b = _snapshot(client_b, "b-snap", {"include_note_ids": [note_b]})

    env["session"].add(
        PersonalSourceLink(
            id=str(uuid.uuid4()),
            user_id=env["user_a"],
            target_type="writing_version",
            target_id=str(uuid.uuid4()),
            target_version=1,
            source_note_id=note_a1,
            source_note_version=1,
            source_char_start=0,
            source_char_end=4,
            quote_hash=quote_hash("检索词A"),
            snapshot_id=snap_a1,
            relation="quote",
            origin="rule",
        )
    )
    env["session"].commit()
    assert _count(env["session"], PersonalMaterialSnapshot) == 3
    assert _count(env["session"], PersonalSourceLink) == 1
    assert any(
        "检索词A" in str(row.selection_spec)
        for row in env["session"].scalars(select(PersonalMaterialSnapshot)).all()
    )

    # 账号导出明确来源账本边界：只含未失效快照元数据，不含正文/摘录
    exported = asyncio.run(account_service.export_user_data(env["db"], env["user_a"]))
    ledger = exported["personal_source_ledger"]
    assert "boundary" in ledger and "不包含随笔正文副本" in ledger["boundary"]
    assert sorted(row["id"] for row in ledger["snapshots"]) == sorted([snap_a1, snap_a2])
    assert all("selection_spec" in row and "items" in row for row in ledger["snapshots"])
    assert "检索词A" not in str(ledger.get("source_links", []))

    # 失效快照不进入导出
    row = env["session"].get(PersonalMaterialSnapshot, snap_a2)
    row.invalidated_at = datetime.now(timezone.utc)
    row.invalid_reason = "withdrawn"
    env["session"].commit()
    exported2 = asyncio.run(account_service.export_user_data(env["db"], env["user_a"]))
    assert [r["id"] for r in exported2["personal_source_ledger"]["snapshots"]] == [snap_a1]
    # 恢复原状供注销检查
    row.invalidated_at = None
    row.invalid_reason = None
    env["session"].commit()

    env["storage"].fail_delete_prefix = True
    outcome = asyncio.run(account_service.delete_user_account(env["db"], env["user_a"]))
    assert outcome["users"] == 1
    assert outcome["personal_attachments"] == 2
    assert outcome["personal_attachment_cleanup_failed"] == 1

    # 数据库内 A 的图片、随笔、快照、段落、来源链接和查询词均零残留
    assert _count(env["session"], User, User.username == "alice") == 0
    assert _count(env["session"], PersonalNote, PersonalNote.user_id == env["user_a"]) == 0
    assert _count(env["session"], PersonalNoteAttachment, PersonalNoteAttachment.user_id == env["user_a"]) == 0
    assert _count(env["session"], PersonalMaterialSnapshot, PersonalMaterialSnapshot.user_id == env["user_a"]) == 0
    assert _count(env["session"], PersonalMaterialSnapshotItem, PersonalMaterialSnapshotItem.user_id == env["user_a"]) == 0
    assert _count(
        env["session"],
        PersonalMaterialSnapshotParagraph,
        PersonalMaterialSnapshotParagraph.user_id == env["user_a"],
    ) == 0
    assert _count(env["session"], PersonalSourceLink, PersonalSourceLink.user_id == env["user_a"]) == 0
    assert _count(
        env["session"],
        PersonalMaterialSnapshot,
        PersonalMaterialSnapshot.user_id == env["user_a"],
    ) == 0
    assert not any(
        "检索词A" in str(row.selection_spec)
        for row in env["session"].scalars(select(PersonalMaterialSnapshot)).all()
    )

    # 失败期间有持久任务且可观察；原图与缩略图（共 4 个对象）仍在
    tasks = env["session"].scalars(select(PersonalAccountCleanupTask)).all()
    assert len(tasks) == 1
    task = tasks[0]
    assert task.storage_prefix == f"personal/{env['user_a']}/"
    assert task.status == "failed" and task.attempts == 1
    assert task.last_error == "storage_unavailable"
    assert len(env["storage"].objects) == 6  # A 4 + B 2
    assert _count(env["session"], PersonalNote, PersonalNote.user_id == env["user_b"]) == 1
    assert _count(env["session"], PersonalNoteAttachment, PersonalNoteAttachment.user_id == env["user_b"]) == 1
    assert _count(env["session"], PersonalMaterialSnapshot, PersonalMaterialSnapshot.user_id == env["user_b"]) == 1
    assert att_b in env["session"].scalars(select(PersonalNoteAttachment.id)).all()

    # 进程重启：新会话仍可看到任务；退避期内跳过，到期后清理成功并删除任务
    restarted_session = Session(env["engine"])
    restarted_db = _AsyncFacade(restarted_session)
    try:
        env["storage"].fail_delete_prefix = False
        early = asyncio.run(
            cleanup_svc.run_pending_account_cleanup_once(restarted_db, storage=env["storage"])
        )
        assert early["processed"] == 0 and early["skipped"] == 1
        later = asyncio.run(
            cleanup_svc.run_pending_account_cleanup_once(
                restarted_db,
                storage=env["storage"],
                now=datetime.now(timezone.utc) + timedelta(minutes=10),
            )
        )
        assert later["cleaned"] == 1 and later["failed"] == 0
        assert _count(restarted_session, PersonalAccountCleanupTask) == 0
        # 仅 A 前缀对象被清除；B 的对象、笔记、附件、快照完全不受影响
        assert len(env["storage"].objects) == 2
        assert all(key.startswith(f"personal/{env['user_b']}/") for key in env["storage"].objects)
        assert _count(restarted_session, PersonalNote, PersonalNote.user_id == env["user_b"]) == 1
        assert _count(restarted_session, PersonalNoteAttachment, PersonalNoteAttachment.user_id == env["user_b"]) == 1
        assert _count(restarted_session, PersonalMaterialSnapshot, PersonalMaterialSnapshot.user_id == env["user_b"]) == 1
        assert att_b in restarted_session.scalars(select(PersonalNoteAttachment.id)).all()
    finally:
        restarted_session.close()


def test_ac01_no_attachment_snapshot_cleanup_and_duplicate_tasks(env, monkeypatch):
    _patch_external(monkeypatch, env)
    client_a = _api(env, env["user_a"])
    note = _make_note(env, env["user_a"], "only-snap-note")
    snap = _snapshot(client_a, "only-snap", {"include_note_ids": [note]})
    assert _count(env["session"], PersonalMaterialSnapshot, PersonalMaterialSnapshot.user_id == env["user_a"]) == 1

    outcome = asyncio.run(account_service.delete_user_account(env["db"], env["user_a"]))
    assert outcome["users"] == 1
    assert outcome["personal_material_snapshots"] == 1
    assert _count(env["session"], PersonalMaterialSnapshot, PersonalMaterialSnapshot.user_id == env["user_a"]) == 0
    assert _count(env["session"], PersonalMaterialSnapshotItem, PersonalMaterialSnapshotItem.user_id == env["user_a"]) == 0
    assert _count(
        env["session"],
        PersonalMaterialSnapshotParagraph,
        PersonalMaterialSnapshotParagraph.user_id == env["user_a"],
    ) == 0
    assert _count(env["session"], PersonalAccountCleanupTask) == 0
    assert snap not in env["session"].scalars(select(PersonalMaterialSnapshot.id)).all()

    # 重复登记同一前缀只产生一个任务，重复执行幂等
    task1 = asyncio.run(
        cleanup_svc.register_account_cleanup_task(env["db"], user_id=env["user_b"])
    )
    task2 = asyncio.run(
        cleanup_svc.register_account_cleanup_task(env["db"], user_id=env["user_b"])
    )
    assert task1 == task2
    env["session"].commit()
    assert _count(env["session"], PersonalAccountCleanupTask) == 1
    first = asyncio.run(
        cleanup_svc.process_account_cleanup_task(env["db"], task_id=task1, storage=env["storage"])
    )
    assert first["cleaned"] == 1
    second = asyncio.run(
        cleanup_svc.process_account_cleanup_task(env["db"], task_id=task1, storage=env["storage"])
    )
    assert second["processed"] == 0 and second["cleaned"] == 0
    assert _count(env["session"], PersonalAccountCleanupTask) == 0


def test_ac01_upload_in_progress_delete_then_delayed_put_cleans_objects(env, monkeypatch):
    _patch_external(monkeypatch, env)

    class BlockingStorage(FakeStorage):
        def __init__(self):
            super().__init__()
            self.started = asyncio.Event()
            self.release = asyncio.Event()
            self.block_once = True

        async def put(self, key, data, content_type):
            if self.block_once:
                self.block_once = False
                self.started.set()
                await self.release.wait()
            self.objects[key] = data
            self.content_types[key] = content_type

    storage = BlockingStorage()
    monkeypatch.setattr(
        "src.services.personal_attachment_service.get_attachment_storage", lambda: storage
    )

    async def _run():
        note_id = await notes_svc.create_note(
            env["db"],
            user_id=env["user_a"],
            payload={
                "client_request_id": "upload-delete-note",
                "title": "上传中注销",
                "body": "正文",
                "event_time": "2026-12-27T10:00:00+08:00",
                "timezone": "Asia/Shanghai",
                "tags": [],
            },
        )
        note = note_id.body["note"]["id"]
        upload = asyncio.create_task(
            att_svc.upload_attachment(
                env["db"],
                user_id=env["user_a"],
                note_id=note,
                raw=_jpeg(),
                caption="延迟写对象",
                client_request_id="upload-delayed",
                storage=storage,
            )
        )
        await storage.started.wait()
        outcome = await account_service.delete_user_account(env["db"], env["user_a"])
        assert outcome["users"] == 1
        assert outcome["personal_attachments"] == 1
        # 注销时对象尚未写入，任务完成但随后延迟写入必须由上传激活复核清理
        storage.release.set()
        with pytest.raises(att_svc.AttachmentError) as exc_info:
            await upload
        assert exc_info.value.status_code == 404
        assert storage.objects == {}
        assert env["db"]._session.scalar(
            select(func.count()).select_from(PersonalAccountCleanupTask)
        ) == 0
        assert env["db"]._session.scalar(
            select(func.count()).select_from(PersonalNoteAttachment)
        ) == 0
        assert env["db"]._session.scalar(
            select(func.count()).select_from(PersonalNote)
        ) == 0

    asyncio.run(_run())

def _upload_service(env, user_id, note_id, request_id, storage):
    result = asyncio.run(
        att_svc.upload_attachment(
            env["db"],
            user_id=user_id,
            note_id=note_id,
            raw=_jpeg(),
            caption="合成附件",
            client_request_id=request_id,
            storage=storage,
        )
    )
    return result.body["attachment"]["id"]


def _inflight_rows(session):
    return list(session.scalars(select(PersonalInflightUpload)).all())


def test_ac01b_thumb_write_failure_after_delete_persists_and_attachment_retry(
    env, monkeypatch
):
    _patch_external(monkeypatch, env)
    storage = InFlightFaultStorage()
    monkeypatch.setattr(
        "src.services.personal_attachment_service.get_attachment_storage",
        lambda: storage,
    )

    storage.block_once = False
    note_b = _make_note(env, env["user_b"], "ac01b-thumb-b-note")
    att_b = _upload_service(env, env["user_b"], note_b, "ac01b-thumb-b-up", storage)
    storage.fail_thumb_put = True
    storage.block_once = True
    note_a = _make_note(env, env["user_a"], "ac01b-thumb-a-note")

    async def _run():
        upload = asyncio.create_task(
            att_svc.upload_attachment(
                env["db"],
                user_id=env["user_a"],
                note_id=note_a,
                raw=_jpeg(),
                caption="延迟缩略图故障",
                client_request_id="ac01b-thumb-a-up",
                storage=storage,
            )
        )
        await storage.started.wait()

        outcome = await account_service.delete_user_account(env["db"], env["user_a"])
        assert outcome["users"] == 1
        assert outcome["personal_attachments"] == 1
        task = env["session"].scalar(select(PersonalAccountCleanupTask))
        assert task is not None
        assert task.status == "pending"
        assert task.last_error == "inflight_upload_active"

        storage.fail_delete_prefix = True
        storage.release.set()
        with pytest.raises(att_svc.AttachmentError) as exc_info:
            await upload
        assert exc_info.value.status_code == 503

        assert len(storage.objects) == 3
        jobs = _inflight_rows(env["session"])
        assert len(jobs) == 1
        job = jobs[0]
        assert job.status == "pending_cleanup"
        assert job.attempts == 1
        assert job.last_error == "storage_unavailable"
        assert job.storage_prefix.startswith(f"personal/{env['user_a']}/")
        assert env["session"].scalar(
            select(func.count()).select_from(PersonalNoteAttachment)
        ) == 1
        assert env["session"].scalar(
            select(func.count())
            .select_from(PersonalNoteAttachment)
            .where(PersonalNoteAttachment.user_id == env["user_a"])
        ) == 0
        assert _count(env["session"], PersonalAccountCleanupTask) == 1

        restarted = Session(env["engine"], expire_on_commit=False)
        restarted_db = _AsyncFacade(restarted)
        try:
            storage.fail_delete_prefix = False
            attachment_result = await att_svc.cleanup_pending_attachments(
                restarted_db, storage=storage, force=True
            )
            assert attachment_result["inflight_cleaned"] == 1
            assert attachment_result["failed"] == 0
            assert len(storage.objects) == 2
            assert all(key.startswith(f"personal/{env['user_b']}/") for key in storage.objects)
            assert _count(restarted, PersonalInflightUpload) == 0

            account_result = await cleanup_svc.run_pending_account_cleanup_once(
                restarted_db, storage=storage, force=True
            )
            assert account_result["failed"] == 0
            assert _count(restarted, PersonalAccountCleanupTask) == 0
            assert _count(
                restarted,
                PersonalNoteAttachment,
                PersonalNoteAttachment.user_id == env["user_b"],
            ) == 1
            assert att_b in restarted.scalars(select(PersonalNoteAttachment.id)).all()
            assert _count(
                restarted, PersonalNote, PersonalNote.user_id == env["user_b"]
            ) == 1
            assert _count(
                restarted, PersonalNote, PersonalNote.user_id == env["user_a"]
            ) == 0
        finally:
            restarted.close()

    asyncio.run(_run())


def test_ac01b_two_objects_written_compensation_delete_failure_account_retry(
    env, monkeypatch
):
    _patch_external(monkeypatch, env)
    storage = InFlightFaultStorage()
    monkeypatch.setattr(
        "src.services.personal_attachment_service.get_attachment_storage",
        lambda: storage,
    )

    storage.block_once = False
    note_b = _make_note(env, env["user_b"], "ac01b-comp-b-note")
    att_b = _upload_service(env, env["user_b"], note_b, "ac01b-comp-b-up", storage)
    storage.block_once = True
    note_a = _make_note(env, env["user_a"], "ac01b-comp-a-note")

    async def _run():
        upload = asyncio.create_task(
            att_svc.upload_attachment(
                env["db"],
                user_id=env["user_a"],
                note_id=note_a,
                raw=_jpeg(),
                caption="延迟补偿故障",
                client_request_id="ac01b-comp-a-up",
                storage=storage,
            )
        )
        await storage.started.wait()

        outcome = await account_service.delete_user_account(env["db"], env["user_a"])
        assert outcome["users"] == 1
        assert outcome["personal_attachments"] == 1

        storage.fail_delete_prefix = True
        storage.release.set()
        with pytest.raises(att_svc.AttachmentError) as exc_info:
            await upload
        assert exc_info.value.status_code == 404

        assert len(storage.objects) == 4
        jobs = _inflight_rows(env["session"])
        assert len(jobs) == 1
        assert jobs[0].status == "pending_cleanup"
        assert jobs[0].attempts == 1
        assert env["session"].scalar(
            select(func.count()).select_from(PersonalNoteAttachment)
        ) == 1
        assert _count(env["session"], PersonalAccountCleanupTask) == 1

        restarted = Session(env["engine"], expire_on_commit=False)
        restarted_db = _AsyncFacade(restarted)
        try:
            storage.fail_delete_prefix = False
            account_result = await cleanup_svc.run_pending_account_cleanup_once(
                restarted_db, storage=storage, force=True
            )
            assert account_result["cleaned"] == 1
            assert account_result["failed"] == 0
            assert len(storage.objects) == 2
            assert all(key.startswith(f"personal/{env['user_b']}/") for key in storage.objects)
            assert _count(restarted, PersonalInflightUpload) == 0
            assert _count(restarted, PersonalAccountCleanupTask) == 0

            attachment_result = await att_svc.cleanup_pending_attachments(
                restarted_db, storage=storage, force=True
            )
            assert attachment_result["inflight_processed"] == 0
            assert attachment_result["failed"] == 0
            assert att_b in restarted.scalars(select(PersonalNoteAttachment.id)).all()
            assert _count(
                restarted, PersonalNote, PersonalNote.user_id == env["user_b"]
            ) == 1
            assert _count(
                restarted, PersonalNote, PersonalNote.user_id == env["user_a"]
            ) == 0
        finally:
            restarted.close()

    asyncio.run(_run())


def test_ac01b_upload_failure_uses_exact_prefix_and_spares_other_attachments(
    env, monkeypatch
):
    _patch_external(monkeypatch, env)
    storage = InFlightFaultStorage()
    storage.block_once = False
    monkeypatch.setattr(
        "src.services.personal_attachment_service.get_attachment_storage",
        lambda: storage,
    )

    note_a_ok = _make_note(env, env["user_a"], "ac01b-isolation-a-ok")
    att_a_ok = _upload_service(env, env["user_a"], note_a_ok, "ac01b-a-ok", storage)
    note_b = _make_note(env, env["user_b"], "ac01b-isolation-b")
    att_b = _upload_service(env, env["user_b"], note_b, "ac01b-b-ok", storage)
    note_a_bad = _make_note(env, env["user_a"], "ac01b-isolation-a-bad")

    storage.fail_thumb_put = True
    storage.fail_delete_prefix = True
    with pytest.raises(att_svc.AttachmentError) as exc_info:
        _upload_service(env, env["user_a"], note_a_bad, "ac01b-a-bad", storage)
    assert exc_info.value.status_code == 503

    jobs = _inflight_rows(env["session"])
    assert len(jobs) == 1
    failed_prefix = jobs[0].storage_prefix
    assert any(key.startswith(failed_prefix) for key in storage.objects)
    assert len(storage.objects) == 5

    storage.fail_delete_prefix = False
    result = asyncio.run(
        att_svc.cleanup_pending_attachments(env["db"], storage=storage, force=True)
    )
    assert result["failed"] == 0
    assert result["deleted"] >= 1
    assert len(storage.objects) == 4
    assert all(not key.startswith(failed_prefix) for key in storage.objects)

    session = env["session"]
    assert session.get(PersonalNoteAttachment, att_a_ok).status == "active"
    assert session.get(PersonalNoteAttachment, att_b).status == "active"
    failed_row = session.scalar(
        select(PersonalNoteAttachment).where(
            PersonalNoteAttachment.client_request_id == "ac01b-a-bad"
        )
    )
    assert failed_row is not None and failed_row.status == "deleted"
    assert _count(session, PersonalInflightUpload) == 0
