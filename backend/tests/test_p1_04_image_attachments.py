"""P1-04 图片附件后端回归（SQLite 隔离库 + 假私有存储）。

覆盖 IMG01/IMG02/IMG03/IMG04/IMG05/IMG07/IMG08，以及：
- note_id 与 personal_notes.id 同为 String(36) 外键；
- 上传先登记 uploading 占位，激活前重新校验归属/活动状态；
- 上传中删除/账号注销清理对象；
- 删除后立即 404、清理失败保持 pending_cleanup 并可重试；
- EXIF/GPS 去除、缩略图独立保存、图片与 caption 不进入素材/模型输入。
"""

from __future__ import annotations

import asyncio
import io
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from src.api.personal_attachments import router as attachments_router
from src.api.personal_notes import router as personal_notes_router
from src.auth import CurrentUser, get_current_user
from src.database import Base, get_db
import src.models as _models  # noqa: F401
from src.models import (
    PersonalNote,
    PersonalNoteAttachment,
    PersonalNoteRevision,
    User,
)
from src.services import account_service
from src.services import personal_attachment_service as att_svc
from src.services import personal_notes_service as notes_svc
from src.services.personal_attachment_service import get_attachment_storage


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
        self.objects: Dict[str, bytes] = {}
        self.content_types: Dict[str, str] = {}
        self.fail_put = False
        self.fail_delete_prefix = False
        self.fail_get = False
        self.on_put = None

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        if self.fail_put:
            raise OSError("synthetic storage put failure")
        if self.on_put is not None:
            hook = self.on_put
            self.on_put = None
            hook(key)
        self.objects[key] = data
        self.content_types[key] = content_type

    async def get(self, key: str):
        if self.fail_get:
            raise OSError("synthetic storage get failure")
        return self.objects.get(key)

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)

    async def delete_prefix(self, prefix: str) -> int:
        if self.fail_delete_prefix:
            raise OSError("synthetic storage delete failure")
        keys = [key for key in self.objects if key.startswith(prefix)]
        for key in keys:
            self.objects.pop(key, None)
        return len(keys)


@pytest.fixture()
def env():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fk(dbapi_connection, _connection_record):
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
    facade = _AsyncFacade(session)
    storage = FakeStorage()
    try:
        yield {
            "session": session,
            "db": facade,
            "user_a": user_a,
            "user_b": user_b,
            "storage": storage,
        }
    finally:
        session.close()
        engine.dispose()


def _make_note(env, user_id: str | None = None, request_id: str | None = None) -> str:
    result = asyncio.run(
        notes_svc.create_note(
            env["db"],
            user_id=user_id or env["user_a"],
            payload={
                "client_request_id": request_id or f"note-{uuid.uuid4()}",
                "title": "合成随笔",
                "body": "正文独立保存，不应被附件影响。",
                "event_time": "2026-12-27T23:40:00+08:00",
                "timezone": "Asia/Shanghai",
                "tags": ["合成"],
            },
        )
    )
    return result.body["note"]["id"]


def _make_jpeg(width: int = 64, height: int = 48, *, with_exif: bool = False) -> bytes:
    img = Image.new("RGB", (width, height), (120, 160, 200))
    buf = io.BytesIO()
    if with_exif:
        exif = Image.Exif()
        exif[0x010F] = "SyntheticCamera"
        exif[0x010E] = "secret-caption"
        exif[0x0112] = 6
        exif[0x8825] = {
            1: "N",
            2: (31.0, 14.0, 0.0),
            3: "E",
            4: (121.0, 28.0, 0.0),
        }
        img.save(buf, format="JPEG", quality=92, exif=exif.tobytes())
    else:
        img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _make_png(width: int = 40, height: int = 30) -> bytes:
    img = Image.new("RGBA", (width, height), (20, 80, 140, 200))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _api(env, user_id: str | None = None, *, auth_method: str = "jwt", is_authenticated: bool = True):
    app = FastAPI()
    app.include_router(personal_notes_router, prefix="/api")
    app.include_router(attachments_router, prefix="/api")
    holder = {
        "user": CurrentUser(
            user_id=user_id if user_id is not None else env["user_a"],
            is_authenticated=is_authenticated,
            auth_method=auth_method,
        )
    }
    app.dependency_overrides[get_db] = lambda: env["db"]
    app.dependency_overrides[get_current_user] = lambda: holder["user"]
    app.dependency_overrides[get_attachment_storage] = lambda: env["storage"]
    return TestClient(app), holder


def _upload(
    client: TestClient,
    note_id: str,
    raw: bytes,
    *,
    filename: str = "synthetic-secret-name.jpg",
    content_type: str = "image/jpeg",
    caption: str = "合成图片说明",
    request_id: str | None = None,
):
    return client.post(
        f"/api/personal/notes/{note_id}/attachments",
        data={"client_request_id": request_id or f"up-{uuid.uuid4()}", "caption": caption},
        files={"file": (filename, raw, content_type)},
    )


def test_img01_upload_strips_exif_gps_and_serves_thumb_independently(env):
    client, _ = _api(env)
    note_id = _make_note(env)
    raw = _make_jpeg(64, 48, with_exif=True)
    assert b"SyntheticCamera" in raw
    resp = _upload(client, note_id, raw, caption="  周末的窗边  ")
    assert resp.status_code == 201, resp.text
    body = resp.json()["attachment"]
    attachment_id = body["id"]
    assert body["caption"] == "周末的窗边"
    assert body["mime_type"] == "image/jpeg"
    # orientation=6 自动纠正，宽高对调
    assert (body["width"], body["height"]) == (48, 64)
    assert body["thumb_byte_size"] < body["byte_size"] or body["thumb_byte_size"] > 0
    serialized = json.dumps(resp.json(), ensure_ascii=False)
    assert "synthetic-secret-name" not in serialized
    assert "original_key" not in serialized and "thumb_key" not in serialized
    assert "storage_prefix" not in serialized
    assert "personal/" not in serialized

    assert len(env["storage"].objects) == 2
    orig_keys = [key for key in env["storage"].objects if key.endswith("/original")]
    thumb_keys = [key for key in env["storage"].objects if key.endswith("/thumb.webp")]
    assert len(orig_keys) == 1 and len(thumb_keys) == 1
    assert orig_keys[0] == f"personal/{env['user_a']}/{note_id}/{attachment_id}/original"
    assert thumb_keys[0] == f"personal/{env['user_a']}/{note_id}/{attachment_id}/thumb.webp"

    saved_original = env["storage"].objects[orig_keys[0]]
    assert b"SyntheticCamera" not in saved_original
    assert b"secret-caption" not in saved_original
    with Image.open(io.BytesIO(saved_original)) as img:
        assert dict(img.getexif()) == {}
        assert img.size == (48, 64)
    with Image.open(io.BytesIO(env["storage"].objects[thumb_keys[0]])) as thumb:
        assert dict(thumb.getexif()) == {}
        assert max(thumb.size) <= 320
        assert thumb.format == "WEBP"

    content = client.get(f"/api/personal/attachments/{attachment_id}/content")
    assert content.status_code == 200
    assert content.content == saved_original
    assert content.headers["cache-control"] == "private, no-store"
    assert content.headers["x-content-type-options"] == "nosniff"
    assert content.headers["content-disposition"].startswith("inline")
    thumb_resp = client.get(f"/api/personal/attachments/{attachment_id}/content?variant=thumb")
    assert thumb_resp.status_code == 200
    assert thumb_resp.headers["content-type"].startswith("image/webp")
    assert thumb_resp.content == env["storage"].objects[thumb_keys[0]]
    assert client.get(f"/api/personal/attachments/{attachment_id}/content?variant=original").headers[
        "content-type"
    ].startswith("image/jpeg")


def test_img02_invalid_files_rejected_without_objects_or_active_rows(env, monkeypatch):
    client, _ = _api(env)
    note_id = _make_note(env)
    cases = [
        (b"<svg xmlns='http://www.w3.org/2000/svg'></svg>", "image/svg+xml", 415),
        (b"GIF89a" + b"0" * 32, "image/gif", 415),
        (b"\xff\xd8\xff\xe0broken", "image/jpeg", 422),
        (b"", "image/jpeg", 400),
        (b"a" * (att_svc.MAX_IMAGE_BYTES + 1), "image/jpeg", 413),
    ]
    for index, (raw, mime, expected) in enumerate(cases):
        resp = _upload(client, note_id, raw, filename=f"bad-{index}.bin", content_type=mime, request_id=f"bad-{index}")
        assert resp.status_code == expected, (index, resp.status_code, resp.text)
    # 像素超限（通过缩小测试阈值验证真实检查逻辑）
    monkeypatch.setattr(att_svc, "MAX_PIXELS", 100)
    resp = _upload(client, note_id, _make_jpeg(64, 48), request_id="bad-pixels")
    assert resp.status_code == 422
    monkeypatch.setattr(att_svc, "MAX_PIXELS", 40_000_000)
    assert env["storage"].objects == {}
    rows = env["session"].scalars(select(PersonalNoteAttachment)).all()
    assert rows == []
    # 不存在的笔记/别人的笔记统一 404
    assert _upload(client, "missing-note", _make_jpeg(), request_id="missing").status_code == 404
    other_note = _make_note(env, env["user_b"])
    assert _upload(client, other_note, _make_jpeg(), request_id="cross-upload").status_code == 404
    # 正文随笔仍可继续保存（附件失败不阻塞正文）
    updated = asyncio.run(
        notes_svc.update_note(
            env["db"],
            user_id=env["user_a"],
            note_id=note_id,
            payload={
                "client_request_id": "note-update-after-bad-image",
                "expected_version": 1,
                "body": "图片失败后正文仍可保存。",
            },
        )
    )
    assert updated.status_code == 200


def test_img03_upload_placeholder_recheck_and_upload_failure_cleanup(env):
    client, _ = _api(env)
    note_id = _make_note(env)
    # 1) 上传中随笔被软删：激活前复核失败，写出的对象被清理，绝不产生 active
    def delete_note_mid_upload(_key: str):
        note = env["session"].scalar(select(PersonalNote).where(PersonalNote.id == note_id))
        note.delete_state = "pending_cleanup"
        note.deleted_at = datetime.now(timezone.utc)
        env["session"].commit()

    env["storage"].on_put = delete_note_mid_upload
    resp = _upload(client, note_id, _make_jpeg(), request_id="mid-delete-1")
    assert resp.status_code == 404
    assert env["storage"].objects == {}
    rows = env["session"].scalars(select(PersonalNoteAttachment)).all()
    assert len(rows) == 1
    assert rows[0].status in ("deleted", "pending_cleanup")
    assert rows[0].status != "active"
    assert rows[0].original_key == "" or rows[0].status == "pending_cleanup"

    # 2) 新笔记 + 存储写入失败：占位不激活，转待清理/已清理，返回 503
    note2 = _make_note(env, request_id="note-for-storage-failure")
    env["storage"].fail_put = True
    resp2 = _upload(client, note2, _make_jpeg(), request_id="storage-fail-1")
    assert resp2.status_code == 503
    rows2 = env["session"].scalars(
        select(PersonalNoteAttachment).where(PersonalNoteAttachment.note_id == note2)
    ).all()
    assert len(rows2) == 1
    assert rows2[0].status in ("deleted", "pending_cleanup")
    assert env["storage"].objects == {}

    # 3) 过期 uploading 占位可回收
    env["storage"].fail_put = False
    old_att = PersonalNoteAttachment(
        id=str(uuid.uuid4()),
        user_id=env["user_a"],
        space_key="personal",
        note_id=_make_note(env, request_id="note-expired-placeholder"),
        status="uploading",
        storage_prefix="personal/orphan/",
        original_key="personal/orphan/original",
        thumb_key="personal/orphan/thumb.webp",
        client_request_id="expired-placeholder-1",
        created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        updated_at=datetime.now(timezone.utc) - timedelta(hours=1),
    )
    env["session"].add(old_att)
    env["session"].commit()
    env["storage"].objects["personal/orphan/original"] = b"orphan-original"
    env["storage"].objects["personal/orphan/thumb.webp"] = b"orphan-thumb"
    result = asyncio.run(
        att_svc.cleanup_expired_upload_placeholders(
            env["db"], storage=env["storage"], now=datetime.now(timezone.utc)
        )
    )
    assert result["reclaimed"] == 1
    env["session"].refresh(old_att)
    assert old_att.status == "deleted"
    assert env["storage"].objects == {}


def test_img03_caption_reorder_versions_and_note_revision_unchanged(env):
    client, _ = _api(env)
    note_id = _make_note(env)
    ids: List[str] = []
    for index in range(3):
        resp = _upload(client, note_id, _make_jpeg(20 + index, 20), caption=f"图 {index}", request_id=f"up-{index}")
        assert resp.status_code == 201, resp.text
        ids.append(resp.json()["attachment"]["id"])
    # 幂等重放返回同一附件
    replay = _upload(client, note_id, _make_jpeg(20, 20), caption="图 0", request_id="up-0")
    assert replay.status_code == 201
    assert replay.headers.get("Idempotent-Replay") == "true"
    assert replay.json()["attachment"]["id"] == ids[0]
    # 同请求 ID 不同内容 -> 409
    conflict = _upload(client, note_id, _make_png(20, 20), caption="changed", request_id="up-0")
    assert conflict.status_code == 409

    listed = client.get(f"/api/personal/notes/{note_id}/attachments").json()["items"]
    assert [item["id"] for item in listed] == ids
    # PATCH caption + 乐观锁
    patched = client.patch(
        f"/api/personal/attachments/{ids[1]}",
        json={
            "client_request_id": "patch-1",
            "expected_metadata_version": 1,
            "caption": "改后的说明",
        },
    )
    assert patched.status_code == 200
    assert patched.json()["attachment"]["caption"] == "改后的说明"
    assert patched.json()["attachment"]["metadata_version"] == 2
    stale = client.patch(
        f"/api/personal/attachments/{ids[1]}",
        json={"client_request_id": "patch-stale", "expected_metadata_version": 1, "caption": "旧版本冲突"},
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "version_conflict"
    assert stale.json()["detail"]["current_metadata_version"] == 2

    # 重排：合法覆盖全部 active 附件
    reordered = client.post(
        f"/api/personal/notes/{note_id}/attachments/reorder",
        json={"client_request_id": "reorder-1", "attachment_ids": [ids[2], ids[0], ids[1]]},
    )
    assert reordered.status_code == 200
    assert [item["id"] for item in reordered.json()["items"]] == [ids[2], ids[0], ids[1]]
    listed2 = client.get(f"/api/personal/notes/{note_id}/attachments").json()["items"]
    assert [item["id"] for item in listed2] == [ids[2], ids[0], ids[1]]
    assert [item["sort_order"] for item in listed2] == [0, 1, 2]
    # 重复/缺失 -> 400；跨账号/不属于本笔记 -> 404
    dup = client.post(
        f"/api/personal/notes/{note_id}/attachments/reorder",
        json={"client_request_id": "reorder-dup", "attachment_ids": [ids[0], ids[0]]},
    )
    assert dup.status_code == 400
    missing = client.post(
        f"/api/personal/notes/{note_id}/attachments/reorder",
        json={"client_request_id": "reorder-missing", "attachment_ids": [ids[0], ids[1]]},
    )
    assert missing.status_code == 400
    foreign = client.post(
        f"/api/personal/notes/{note_id}/attachments/reorder",
        json={"client_request_id": "reorder-foreign", "attachment_ids": [ids[2], ids[0], ids[1], "other"]},
    )
    assert foreign.status_code == 404
    # 附件说明/排序不改写随笔正文修订
    rev_count = env["session"].scalar(
        select(func.count()).select_from(PersonalNoteRevision).where(PersonalNoteRevision.note_id == note_id)
    )
    note = env["session"].scalar(select(PersonalNote).where(PersonalNote.id == note_id))
    assert rev_count == 1
    assert note.current_revision == 1


def test_img04_auth_cross_account_and_identity_gates(env):
    client_a, _ = _api(env)
    note_a = _make_note(env, env["user_a"])
    resp = _upload(client_a, note_a, _make_jpeg(), caption="甲的私密说明", request_id="private-a")
    attachment_id = resp.json()["attachment"]["id"]

    client_b, _ = _api(env, env["user_b"])
    assert client_b.get(f"/api/personal/notes/{note_a}/attachments").status_code == 404
    assert client_b.patch(
        f"/api/personal/attachments/{attachment_id}",
        json={"client_request_id": "b-patch", "expected_metadata_version": 1, "caption": "越权"},
    ).status_code == 404
    assert client_b.get(f"/api/personal/attachments/{attachment_id}/content").status_code == 404
    assert client_b.get(f"/api/personal/attachments/{attachment_id}/content?variant=thumb").status_code == 404
    assert client_b.request(
        "DELETE", f"/api/personal/attachments/{attachment_id}", json={"client_request_id": "b-del"}
    ).status_code == 404
    for response in (
        client_b.get(f"/api/personal/attachments/{attachment_id}/content"),
        client_b.get(f"/api/personal/notes/{note_a}/attachments"),
    ):
        text = response.text
        assert "甲的私密说明" not in text
        assert "personal/" not in text
        assert "thumb.webp" not in text

    anon, _ = _api(env, env["user_a"], is_authenticated=False)
    assert anon.get(f"/api/personal/attachments/{attachment_id}/content").status_code == 401
    shared, _ = _api(env, "api_key_user", auth_method="api_key")
    assert shared.get(f"/api/personal/attachments/{attachment_id}/content").status_code == 403
    missing_user, _ = _api(env, str(uuid.uuid4()))
    assert missing_user.get(f"/api/personal/attachments/{attachment_id}/content").status_code == 403


def test_img05_delete_immediate_404_cleanup_failure_retry_and_note_link(env):
    client, _ = _api(env)
    note_id = _make_note(env)
    attachment_id = _upload(client, note_id, _make_jpeg(), caption="删除前说明", request_id="for-delete").json()["attachment"]["id"]
    resp = client.request(
        "DELETE", f"/api/personal/attachments/{attachment_id}", json={"client_request_id": "del-1"}
    )
    assert resp.status_code == 202
    assert resp.json()["status"] == "pending_cleanup"
    assert client.get(f"/api/personal/attachments/{attachment_id}/content").status_code == 404
    assert client.get(f"/api/personal/attachments/{attachment_id}/content?variant=thumb").status_code == 404
    listed = client.get(f"/api/personal/notes/{note_id}/attachments").json()["items"]
    assert listed == []
    # 幂等重放 pending_cleanup
    replay = client.request(
        "DELETE", f"/api/personal/attachments/{attachment_id}", json={"client_request_id": "del-1"}
    )
    assert replay.status_code == 202
    assert replay.json()["attachment_id"] == attachment_id

    # 模拟存储失败：保持 pending_cleanup，错误类别可见且可重试
    env["storage"].fail_delete_prefix = True
    failed = asyncio.run(
        att_svc.cleanup_pending_attachments(env["db"], storage=env["storage"], force=True)
    )
    assert failed["failed"] == 1
    row = env["session"].scalar(select(PersonalNoteAttachment).where(PersonalNoteAttachment.id == attachment_id))
    assert row.status == "pending_cleanup"
    assert row.cleanup_attempts == 1
    assert row.cleanup_last_error == "storage_unavailable"
    assert row.caption is not None
    # 退避期内重试接口拒绝（409），更新尝试时间后重试成功
    too_soon = client.post(
        f"/api/personal/attachments/{attachment_id}/cleanup/retry",
        json={"client_request_id": "retry-early"},
    )
    assert too_soon.status_code == 409
    row.cleanup_last_attempt_at = datetime.now(timezone.utc) - timedelta(minutes=10)
    env["session"].commit()
    env["storage"].fail_delete_prefix = False
    retried = client.post(
        f"/api/personal/attachments/{attachment_id}/cleanup/retry",
        json={"client_request_id": "retry-ok"},
    )
    assert retried.status_code == 202, retried.text
    assert retried.json()["status"] == "deleted"
    env["session"].refresh(row)
    assert row.status == "deleted"
    assert row.caption is None
    assert row.original_key == "" and row.thumb_key == ""
    assert row.mime_type is None and row.sha256 is None
    assert env["storage"].objects == {}
    # 已清理后再删除返回 404
    assert client.request(
        "DELETE", f"/api/personal/attachments/{attachment_id}", json={"client_request_id": "del-again"}
    ).status_code == 404

    # 笔记软删联动：活跃附件进入 pending_cleanup，内容立刻 404；清理后不删除正文修订（由笔记清理负责）
    note2 = _make_note(env, request_id="note-for-delete-link")
    att2 = _upload(client, note2, _make_jpeg(), caption="随笔记删除", request_id="att-with-note").json()["attachment"]["id"]
    deleted_note = client.request(
        "DELETE", f"/api/personal/notes/{note2}", json={"client_request_id": "note-del-1"}
    )
    assert deleted_note.status_code == 202
    assert client.get(f"/api/personal/attachments/{att2}/content").status_code == 404
    row2 = env["session"].scalar(select(PersonalNoteAttachment).where(PersonalNoteAttachment.id == att2))
    assert row2.status == "pending_cleanup"
    cleaned = asyncio.run(att_svc.cleanup_pending_attachments(env["db"], storage=env["storage"], force=True))
    assert cleaned["deleted"] >= 1
    env["session"].refresh(row2)
    assert row2.status == "deleted"
    assert env["storage"].objects == {}
    # 清理附件不删除随笔记录（仍由笔记清理队列管理）
    assert env["session"].scalar(select(PersonalNote).where(PersonalNote.id == note2)) is not None


def test_img07_attachment_service_has_no_model_imports():
    # 静态边界：附件服务不导入任何模型/向量/缓存模块
    import inspect

    source = inspect.getsource(att_svc)
    for forbidden in ("rag_chain", "vector_store", "embedding", "litellm", "openai"):
        assert forbidden not in source.lower()


def test_img07_caption_not_in_material_preview(env):
    client, _ = _api(env)
    note_id = _make_note(env)
    resp = _upload(client, note_id, _make_jpeg(), caption="绝不能进入模型的秘密说明", request_id="no-model-caption")
    assert resp.status_code == 201
    preview = asyncio.run(
        notes_svc.preview_material_selection(
            env["db"], user_id=env["user_a"], payload={"include_note_ids": [note_id]}
        )
    )
    dumped = json.dumps(preview, ensure_ascii=False)
    assert "绝不能进入模型的秘密说明" not in dumped
    assert "attachment" not in dumped.lower()


def test_img08_account_export_metadata_and_delete_prefix_cleanup(env, monkeypatch):
    client, _ = _api(env)
    note_id = _make_note(env)
    att_id = _upload(client, note_id, _make_jpeg(), caption="账号导出说明", request_id="export-att").json()["attachment"]["id"]
    exported = asyncio.run(account_service.export_user_data(env["db"], env["user_a"]))
    assert [item["id"] for item in exported["personal_attachments"]] == [att_id]
    item = exported["personal_attachments"][0]
    assert item["caption"] == "账号导出说明"
    assert "original_key" not in item and "thumb_key" not in item
    assert "base64" not in json.dumps(exported["personal_attachments"])
    assert env["storage"].objects  # 仍在对象存储，导出不内嵌二进制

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
    summary = asyncio.run(account_service.delete_user_account(env["db"], env["user_a"]))
    assert summary["personal_attachments"] == 1
    assert env["storage"].objects == {}
    assert env["session"].scalar(
        select(func.count())
        .select_from(PersonalNoteAttachment)
        .where(PersonalNoteAttachment.user_id == env["user_a"])
    ) == 0


def test_img08_account_cleanup_failure_keeps_retryable_row(env, monkeypatch):
    """完整注销链路：存储失败后账号仍注销，但持久清理任务保留，恢复后可重试清空对象。"""
    from src.models.personal_cleanup import PersonalAccountCleanupTask
    from src.services.personal_cleanup_service import run_pending_account_cleanup_once

    client, _ = _api(env, env["user_b"])
    note_id = _make_note(env, env["user_b"])
    att_id = _upload(client, note_id, _make_jpeg(), caption="乙的待清理", request_id="b-account-fail").json()["attachment"]["id"]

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

    env["storage"].fail_delete_prefix = True
    outcome = asyncio.run(account_service.delete_user_account(env["db"], env["user_b"]))
    assert outcome["users"] == 1
    assert outcome["personal_attachments"] == 1
    assert env["session"].scalar(
        select(func.count())
        .select_from(PersonalNoteAttachment)
        .where(PersonalNoteAttachment.user_id == env["user_b"])
    ) == 0
    tasks = env["session"].scalars(select(PersonalAccountCleanupTask)).all()
    assert len(tasks) == 1
    assert tasks[0].attempts == 1 and tasks[0].last_error == "storage_unavailable"
    assert len(env["storage"].objects) == 2

    env["storage"].fail_delete_prefix = False
    retried = asyncio.run(
        run_pending_account_cleanup_once(env["db"], storage=env["storage"], force=True)
    )
    assert retried["cleaned"] == 1
    assert env["session"].scalar(select(func.count()).select_from(PersonalAccountCleanupTask)) == 0
    assert env["storage"].objects == {}


def test_model_schema_foreign_key_type_matches_personal_notes():
    assert PersonalNote.__table__.c.id.type.length == 36
    fk = list(PersonalNoteAttachment.__table__.c.note_id.foreign_keys)[0]
    assert fk.column is PersonalNote.__table__.c.id
    assert PersonalNoteAttachment.__table__.c.note_id.type.length == 36
    assert str(fk.column.type) == str(PersonalNoteAttachment.__table__.c.note_id.type)