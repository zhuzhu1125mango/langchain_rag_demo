"""P1-04 个人随笔图片附件服务：私有存储、脱敏、占位激活、授权读取与清理闭环。"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import exists, func, select, update

from src.models.personal_note import PersonalNote
from src.models.personal_note_attachment import PersonalNoteAttachment
from src.services.personal_cleanup_service import (
    complete_inflight_upload,
    ensure_inflight_upload_cleanup,
    is_valid_inflight_upload_prefix,
    mark_inflight_upload_activated,
    process_inflight_upload_task,
    register_inflight_upload,
    run_pending_inflight_upload_cleanup_once,
)

logger = logging.getLogger("personal_attachment_service")

SPACE_KEY = "personal"
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 40_000_000
MAX_ATTACHMENTS_PER_NOTE = 20
MAX_CAPTION_LEN = 200
THUMB_MAX_EDGE = 320
UPLOAD_PLACEHOLDER_TTL_SECONDS = 900
CLEANUP_BACKOFF_BASE_S = 2.0
CLEANUP_BACKOFF_MAX_S = 300.0
CLEANUP_BACKOFF_EXP_CAP = 10

ALLOWED_MIME = {"image/jpeg", "image/png", "image/webp"}
PATCH_KEYS = {"client_request_id", "expected_metadata_version", "caption", "sort_order"}
DELETE_KEYS = {"client_request_id"}
REORDER_KEYS = {"client_request_id", "attachment_ids"}


class AttachmentError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.extra = extra or {}


@dataclass
class AttachmentResult:
    status_code: int
    body: Dict[str, Any]
    replay: bool = False


@dataclass
class ProcessedImage:
    original_bytes: bytes
    thumb_bytes: bytes
    mime_type: str
    width: int
    height: int
    sha256: str


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _format_iso(value: Optional[datetime]) -> Optional[str]:
    normalized = _ensure_utc(value)
    return normalized.isoformat() if normalized is not None else None


def _require_request_id(payload: Any) -> str:
    value = payload.get("client_request_id") if isinstance(payload, dict) else None
    if not isinstance(value, str) or not value.strip():
        raise AttachmentError(400, "invalid_request", "client_request_id 必填")
    value = value.strip()
    if len(value) > 64:
        raise AttachmentError(400, "invalid_request", "client_request_id 过长")
    return value


def _reject_unexpected_keys(payload: Any, allowed: set[str], *, allow_empty: bool = False) -> Dict[str, Any]:
    if payload is None and allow_empty:
        return {}
    if not isinstance(payload, dict):
        raise AttachmentError(400, "invalid_request", "请求体必须是 JSON 对象")
    unexpected = sorted(set(payload) - allowed)
    if unexpected:
        raise AttachmentError(400, "invalid_request", f"不支持的字段：{','.join(unexpected)}")
    return dict(payload)


def _normalize_caption(value: Any) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise AttachmentError(400, "invalid_caption", "caption 必须是字符串")
    cleaned = value.strip()
    if len(cleaned) > MAX_CAPTION_LEN:
        raise AttachmentError(400, "invalid_caption", f"caption 不能超过 {MAX_CAPTION_LEN} 字符")
    return cleaned


def _sniff_mime(raw: bytes) -> str:
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        raise AttachmentError(415, "unsupported_file_type", "不支持 GIF/动图，仅支持 JPEG/PNG/WebP")
    raise AttachmentError(415, "unsupported_file_type", "仅支持 JPEG/PNG/WebP 静态图片")


def _to_clean_image(image: Image.Image) -> Image.Image:
    """生成只含像素、不携带 EXIF/文本块/ICC 的干净图像。"""
    return Image.frombytes(image.mode, image.size, image.tobytes())


def process_image(raw: bytes) -> ProcessedImage:
    """解码、校验、去元数据、缩略图生成；所有错误都不携带服务端路径或原文件名。"""
    if not raw:
        raise AttachmentError(400, "empty_file", "图片文件为空")
    if len(raw) > MAX_IMAGE_BYTES:
        raise AttachmentError(413, "file_too_large", "图片不能超过 10 MiB")
    mime = _sniff_mime(raw)
    try:
        with Image.open(io.BytesIO(raw)) as probe:
            fmt = (probe.format or "").upper()
            if fmt not in {"JPEG", "PNG", "WEBP"}:
                raise AttachmentError(415, "unsupported_file_type", "仅支持 JPEG/PNG/WebP 静态图片")
            if getattr(probe, "n_frames", 1) > 1:
                raise AttachmentError(415, "unsupported_file_type", "不支持动图/多帧图片")
            width, height = probe.size
            if width <= 0 or height <= 0:
                raise AttachmentError(422, "invalid_image", "图片尺寸无效")
            if width * height > MAX_PIXELS:
                raise AttachmentError(422, "image_too_large", "图片像素总量超过 4000 万上限")
            probe.verify()
    except AttachmentError:
        raise
    except Image.DecompressionBombError:
        raise AttachmentError(422, "image_too_large", "图片像素总量超过上限")
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, EOFError):
        raise AttachmentError(422, "invalid_image", "图片损坏或无法解码")

    try:
        with Image.open(io.BytesIO(raw)) as opened:
            oriented = ImageOps.exif_transpose(opened)
            oriented.load()
            # 统一成无元数据的干净图像
            if mime == "image/jpeg":
                target_mode = "RGB"
            else:
                target_mode = "RGBA" if oriented.mode in ("RGBA", "LA", "PA") or "transparency" in oriented.info else "RGB"
            clean = Image.frombytes(oriented.mode, oriented.size, oriented.tobytes())
            if clean.mode != target_mode:
                clean = clean.convert(target_mode)
            clean = _to_clean_image(clean)
            out_w, out_h = clean.size

            original_buf = io.BytesIO()
            if mime == "image/jpeg":
                clean.save(original_buf, format="JPEG", quality=90, optimize=True)
            elif mime == "image/png":
                clean.save(original_buf, format="PNG", optimize=True)
            else:
                clean.save(original_buf, format="WEBP", quality=90, method=4)
            original_bytes = original_buf.getvalue()

            thumb = clean.copy()
            thumb.thumbnail((THUMB_MAX_EDGE, THUMB_MAX_EDGE), Image.Resampling.LANCZOS)
            thumb_clean = _to_clean_image(thumb)
            thumb_buf = io.BytesIO()
            thumb_clean.save(thumb_buf, format="WEBP", quality=80, method=4)
            thumb_bytes = thumb_buf.getvalue()
    except AttachmentError:
        raise
    except Image.DecompressionBombError:
        raise AttachmentError(422, "image_too_large", "图片像素总量超过上限")
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, EOFError):
        raise AttachmentError(422, "invalid_image", "图片损坏或无法解码")

    if len(original_bytes) > MAX_IMAGE_BYTES:
        raise AttachmentError(413, "file_too_large", "图片处理后的体积超过 10 MiB")
    if not original_bytes or not thumb_bytes:
        raise AttachmentError(422, "invalid_image", "图片编码失败")
    return ProcessedImage(
        original_bytes=original_bytes,
        thumb_bytes=thumb_bytes,
        mime_type=mime,
        width=out_w,
        height=out_h,
        sha256=hashlib.sha256(original_bytes).hexdigest(),
    )


class MinioAttachmentStorage:
    """私有对象存储封装：仅通过 MinIO 对象键访问，不生成公开 URL。"""

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        from src.services.minio_service import MinioService

        service = await MinioService.get_instance()
        await service.upload_bytes_async(key, data, content_type)

    async def get(self, key: str) -> Optional[bytes]:
        from src.services.minio_service import MinioService

        service = await MinioService.get_instance()
        return await service.download_bytes_async(key)

    async def delete(self, key: str) -> None:
        from src.services.minio_service import MinioService

        service = await MinioService.get_instance()
        await service.delete_file_async(key)

    async def delete_prefix(self, prefix: str) -> int:
        from src.services.minio_service import MinioService

        service = await MinioService.get_instance()
        return int(await service.delete_prefix_async(prefix) or 0)


def get_attachment_storage() -> MinioAttachmentStorage:
    return MinioAttachmentStorage()


def _resolve_storage(storage: Any = None) -> Any:
    return storage if storage is not None else get_attachment_storage()


def _error_code(exc: Exception) -> str:
    return "storage_unavailable" if not isinstance(exc, AttachmentError) else exc.code


def _serialize_attachment(att: PersonalNoteAttachment, *, include_status: bool = True) -> Dict[str, Any]:
    if att.status != "active":
        data: Dict[str, Any] = {
            "id": att.id,
            "note_id": att.note_id,
            "status": att.status,
        }
        if att.deleted_at is not None:
            data["deleted_at"] = _format_iso(att.deleted_at)
        return data
    data = {
        "id": att.id,
        "note_id": att.note_id,
        "mime_type": att.mime_type,
        "byte_size": att.byte_size,
        "thumb_byte_size": att.thumb_byte_size,
        "width": att.width,
        "height": att.height,
        "caption": att.caption or "",
        "sort_order": att.sort_order,
        "metadata_version": att.metadata_version,
        "created_at": _format_iso(att.created_at),
        "updated_at": _format_iso(att.updated_at),
    }
    if include_status:
        data["status"] = att.status
    return data


async def _load_note(
    db: Any, user_id: str, note_id: str, *, for_update: bool = False, fresh: bool = False
) -> Optional[PersonalNote]:
    stmt = select(PersonalNote).where(
        PersonalNote.id == str(note_id),
        PersonalNote.user_id == str(user_id),
        PersonalNote.space_key == SPACE_KEY,
    )
    if fresh:
        stmt = stmt.execution_options(populate_existing=True)
    if for_update:
        try:
            stmt = stmt.with_for_update()
        except Exception:
            pass
    return await db.scalar(stmt)


async def _load_active_note(
    db: Any, user_id: str, note_id: str, *, for_update: bool = False, fresh: bool = False
) -> PersonalNote:
    note = await _load_note(db, user_id, note_id, for_update=for_update, fresh=fresh)
    if note is None or note.delete_state != "active":
        raise AttachmentError(404, "not_found", "随笔不存在")
    return note


async def _load_attachment(
    db: Any,
    user_id: str,
    attachment_id: str,
    *,
    for_update: bool = False,
    fresh: bool = False,
) -> Optional[PersonalNoteAttachment]:
    stmt = select(PersonalNoteAttachment).where(
        PersonalNoteAttachment.id == str(attachment_id),
        PersonalNoteAttachment.user_id == str(user_id),
        PersonalNoteAttachment.space_key == SPACE_KEY,
    )
    if fresh:
        stmt = stmt.execution_options(populate_existing=True)
    if for_update:
        try:
            stmt = stmt.with_for_update()
        except Exception:
            pass
    return await db.scalar(stmt)


async def _active_list(
    db: Any, user_id: str, note_id: str, *, for_update: bool = False, fresh: bool = False
) -> List[PersonalNoteAttachment]:
    stmt = (
        select(PersonalNoteAttachment)
        .where(
            PersonalNoteAttachment.user_id == str(user_id),
            PersonalNoteAttachment.note_id == str(note_id),
            PersonalNoteAttachment.space_key == SPACE_KEY,
            PersonalNoteAttachment.status == "active",
        )
        .order_by(PersonalNoteAttachment.sort_order.asc(), PersonalNoteAttachment.id.asc())
    )
    if fresh:
        stmt = stmt.execution_options(populate_existing=True)
    if for_update:
        try:
            stmt = stmt.with_for_update()
        except Exception:
            pass
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def _count_live_attachments(db: Any, user_id: str, note_id: str, *, exclude_id: Optional[str] = None) -> int:
    stmt = (
        select(func.count())
        .select_from(PersonalNoteAttachment)
        .where(
            PersonalNoteAttachment.user_id == str(user_id),
            PersonalNoteAttachment.note_id == str(note_id),
            PersonalNoteAttachment.space_key == SPACE_KEY,
            PersonalNoteAttachment.status.in_(["uploading", "active"]),
        )
    )
    if exclude_id:
        stmt = stmt.where(PersonalNoteAttachment.id != exclude_id)
    return int(await db.scalar(stmt) or 0)


def _request_digest(note_id: str, caption: Optional[str], raw_sha256: str) -> str:
    payload = json.dumps(
        {"note_id": str(note_id), "caption": caption or "", "raw_sha256": raw_sha256},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def _cleanup_row(
    db: Any,
    att: PersonalNoteAttachment,
    *,
    storage: Any,
    now: datetime,
) -> bool:
    """清理一个附件的对象与敏感元数据；失败保留 pending_cleanup 供重试。"""
    try:
        prefix = att.storage_prefix
        if prefix:
            await storage.delete_prefix(prefix)
        else:
            for key in (att.original_key, att.thumb_key):
                if key:
                    await storage.delete(key)
    except Exception as exc:  # noqa: BLE001
        att.status = "pending_cleanup" if att.status != "deleted" else "pending_cleanup"
        att.cleanup_attempts = int(att.cleanup_attempts or 0) + 1
        att.cleanup_last_attempt_at = now
        att.cleanup_last_error = _error_code(exc)[:120]
        att.updated_at = now
        await db.commit()
        return False

    att.status = "deleted"
    att.deleted_at = att.deleted_at or now
    att.purged_at = now
    att.cleanup_attempts = int(att.cleanup_attempts or 0) + 1
    att.cleanup_last_attempt_at = now
    att.cleanup_last_error = None
    att.storage_prefix = ""
    att.original_key = ""
    att.thumb_key = ""
    att.mime_type = None
    att.byte_size = None
    att.width = None
    att.height = None
    att.thumb_byte_size = None
    att.sha256 = None
    att.caption = None
    att.sort_order = None
    att.updated_at = now
    await db.commit()
    return True


async def upload_attachment(
    db: Any,
    *,
    user_id: str,
    note_id: str,
    raw: bytes,
    caption: Any = None,
    client_request_id: Any = None,
    storage: Any = None,
) -> AttachmentResult:
    """占位登记 -> 处理与写对象 -> 激活前复核 -> active；失败清理对象。"""
    request_id = _require_request_id({"client_request_id": client_request_id})
    normalized_caption = _normalize_caption(caption)
    storage = _resolve_storage(storage)
    raw_sha = hashlib.sha256(raw).hexdigest()
    digest = _request_digest(note_id, normalized_caption, raw_sha)

    existing = await db.scalar(
        select(PersonalNoteAttachment).where(
            PersonalNoteAttachment.user_id == str(user_id),
            PersonalNoteAttachment.client_request_id == request_id,
        )
    )
    if existing is not None:
        if existing.request_digest != digest or existing.note_id != str(note_id):
            raise AttachmentError(409, "idempotency_conflict", "同一 client_request_id 的请求内容不一致")
        if existing.status == "active" and existing.note_id == str(note_id):
            return AttachmentResult(201, {"attachment": _serialize_attachment(existing)}, True)
        if existing.status == "uploading":
            raise AttachmentError(409, "upload_in_progress", "同一上传请求正在处理中")
        raise AttachmentError(409, "idempotency_conflict", "该上传请求已失效")

    await _load_active_note(db, user_id, note_id, for_update=True)
    # 先校验并处理图片：非法图片不创建占位、不写对象
    processed = process_image(raw)
    if await _count_live_attachments(db, user_id, note_id) >= MAX_ATTACHMENTS_PER_NOTE:
        raise AttachmentError(409, "attachment_limit_reached", "单条随笔最多上传 20 张图片")

    attachment_id = str(uuid.uuid4())
    prefix = f"personal/{user_id}/{note_id}/{attachment_id}/"
    original_key = f"{prefix}original"
    thumb_key = f"{prefix}thumb.webp"
    now = _utc_now()
    placeholder = PersonalNoteAttachment(
        id=attachment_id,
        user_id=str(user_id),
        space_key=SPACE_KEY,
        note_id=str(note_id),
        status="uploading",
        storage_prefix=prefix,
        original_key=original_key,
        thumb_key=thumb_key,
        caption=normalized_caption,
        metadata_version=1,
        client_request_id=request_id,
        request_digest=digest,
        created_at=now,
        updated_at=now,
        cleanup_attempts=0,
    )
    db.add(placeholder)
    await db.commit()

    # 首个存储写入前持久化独立清理依据；即使附件行随后被账号注销/级联删除，也能按前缀重试。
    inflight_id = await register_inflight_upload(
        db,
        user_id=user_id,
        attachment_id=attachment_id,
        note_id=str(note_id),
        storage_prefix=prefix,
        now=now,
    )
    await db.commit()

    try:
        await storage.put(original_key, processed.original_bytes, processed.mime_type)
        await storage.put(thumb_key, processed.thumb_bytes, "image/webp")
    except Exception:  # noqa: BLE001
        await _fail_and_cleanup_placeholder(
            db,
            attachment_id,
            user_id,
            note_id=str(note_id),
            prefix=prefix,
            inflight_id=inflight_id,
            storage=storage,
            reason="storage_unavailable",
        )
        raise AttachmentError(503, "storage_unavailable", "图片存储暂不可用，请稍后重试")

    # 激活前统一锁顺序：先锁所属随笔，再锁附件行；随笔删除/附件修改/重排均遵循同一顺序。
    fresh_note = await _load_note(db, user_id, note_id, for_update=True, fresh=True)
    fresh_att = await _load_attachment(db, user_id, attachment_id, for_update=True, fresh=True)
    if (
        fresh_att is None
        or fresh_att.status != "uploading"
        or fresh_note is None
        or fresh_note.delete_state != "active"
    ):
        # 对象已经写入：无论占位是否仍在（外键/注销可能已删除行），都必须清理对象前缀。
        if fresh_att is not None and fresh_att.status != "deleted":
            if fresh_att.status != "pending_cleanup":
                fresh_att.status = "pending_cleanup"
                fresh_att.deleted_at = fresh_att.deleted_at or _utc_now()
                fresh_att.cleanup_last_error = "activation_recheck_failed"
                fresh_att.updated_at = _utc_now()
                await db.commit()
            row_cleaned = await _cleanup_row(db, fresh_att, storage=storage, now=_utc_now())
            await _sync_inflight_after_row_cleanup(
                db,
                user_id=user_id,
                attachment_id=attachment_id,
                note_id=str(note_id),
                prefix=prefix,
                cleaned=row_cleaned,
                error="activation_recheck_failed",
                storage=storage,
            )
        else:
            await _cleanup_orphan_upload_prefix(
                db,
                user_id=user_id,
                attachment_id=attachment_id,
                note_id=str(note_id),
                prefix=prefix,
                storage=storage,
                reason="activation_recheck_failed",
            )
        raise AttachmentError(404, "not_found", "随笔不存在")

    # 激活前再次校验数量，防止并发占位超限
    if await _count_live_attachments(db, user_id, note_id, exclude_id=attachment_id) >= MAX_ATTACHMENTS_PER_NOTE:
        await _fail_and_cleanup_placeholder(db, attachment_id, user_id, storage=storage, reason="attachment_limit_reached")
        raise AttachmentError(409, "attachment_limit_reached", "单条随笔最多上传 20 张图片")

    active_rows = await _active_list(db, user_id, note_id, for_update=True, fresh=True)
    next_order = max((int(row.sort_order or 0) for row in active_rows), default=-1) + 1
    now = _utc_now()
    # 原子条件激活：只有附件仍为 uploading 且随笔仍 active 时，才允许在同一条 UPDATE 中转为 active。
    # 即使删除/注销在最后复核之后、提交之前提交，条件更新也不会复活已进入清理的附件。
    activation = (
        update(PersonalNoteAttachment)
        .where(
            PersonalNoteAttachment.id == attachment_id,
            PersonalNoteAttachment.user_id == str(user_id),
            PersonalNoteAttachment.space_key == SPACE_KEY,
            PersonalNoteAttachment.note_id == str(note_id),
            PersonalNoteAttachment.status == "uploading",
            exists(
                select(PersonalNote.id).where(
                    PersonalNote.id == str(note_id),
                    PersonalNote.user_id == str(user_id),
                    PersonalNote.space_key == SPACE_KEY,
                    PersonalNote.delete_state == "active",
                )
            ),
        )
        .values(
            status="active",
            mime_type=processed.mime_type,
            byte_size=len(processed.original_bytes),
            width=processed.width,
            height=processed.height,
            thumb_byte_size=len(processed.thumb_bytes),
            sha256=processed.sha256,
            caption=normalized_caption,
            sort_order=next_order,
            metadata_version=1,
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    result = await db.execute(activation)
    if int(getattr(result, "rowcount", 0) or 0) != 1:
        await db.rollback()
        await _cleanup_after_failed_activation(
            db,
            user_id=user_id,
            attachment_id=attachment_id,
            note_id=str(note_id),
            prefix=prefix,
            storage=storage,
        )
        raise AttachmentError(404, "not_found", "随笔不存在")
    await mark_inflight_upload_activated(db, upload_id=inflight_id, now=now)
    await db.commit()

    # 提交后再次复核最终状态：若删除在提交窗口内抢先完成，立即清理对象并返回 404。
    activated = await _load_attachment(db, user_id, attachment_id, fresh=True)
    current_note = await _load_note(db, user_id, note_id, fresh=True)
    if (
        activated is None
        or activated.status != "active"
        or current_note is None
        or current_note.delete_state != "active"
    ):
        if activated is not None and activated.status in ("pending_cleanup", "active"):
            if activated.status == "active":
                activated.status = "pending_cleanup"
                activated.deleted_at = activated.deleted_at or _utc_now()
                activated.cleanup_last_error = "activation_postcommit_recheck_failed"
                activated.updated_at = _utc_now()
                await db.commit()
            row_cleaned = await _cleanup_row(db, activated, storage=storage, now=_utc_now())
            await _sync_inflight_after_row_cleanup(
                db,
                user_id=user_id,
                attachment_id=attachment_id,
                note_id=str(note_id),
                prefix=prefix,
                cleaned=row_cleaned,
                error="activation_postcommit_recheck_failed",
                storage=storage,
            )
        else:
            await _cleanup_orphan_upload_prefix(
                db,
                user_id=user_id,
                attachment_id=attachment_id,
                note_id=str(note_id),
                prefix=prefix,
                storage=storage,
                reason="activation_postcommit_recheck_failed",
            )
        raise AttachmentError(404, "not_found", "随笔不存在")
    await complete_inflight_upload(db, upload_id=inflight_id, commit=True)
    return AttachmentResult(201, {"attachment": _serialize_attachment(activated)}, False)


async def _reconcile_account_cleanup_after_upload(
    db: Any, *, user_id: str, storage: Any, now: datetime
) -> None:
    """上传前缀已结束并清理后，允许被在途租约阻塞的账号任务立即做最终核对。"""
    from src.models.personal_cleanup import PersonalAccountCleanupTask
    from src.services.personal_cleanup_service import process_account_cleanup_task

    account_prefix = f"personal/{user_id}/"
    task = await db.scalar(
        select(PersonalAccountCleanupTask).where(
            PersonalAccountCleanupTask.storage_prefix == account_prefix
        )
    )
    if task is None:
        return
    try:
        await process_account_cleanup_task(
            db,
            task_id=str(task.id),
            storage=storage,
            now=now,
            force=True,
        )
    except Exception:  # noqa: BLE001 - 账号任务仍有独立后台重试，不能掩盖上传清理结果
        logger.warning("account cleanup reconciliation after upload failed")


async def _cleanup_orphan_upload_prefix(
    db: Any,
    *,
    user_id: str,
    attachment_id: str,
    note_id: Optional[str],
    prefix: str,
    storage: Any,
    reason: str,
    now: Optional[datetime] = None,
) -> bool:
    """附件行已消失时，使用独立在途记录按单次上传前缀清理，失败持久可重试。"""
    current = now or _utc_now()
    upload_id = await ensure_inflight_upload_cleanup(
        db,
        user_id=user_id,
        attachment_id=attachment_id,
        note_id=note_id,
        storage_prefix=prefix,
        error=reason,
        now=current,
    )
    outcome = await process_inflight_upload_task(
        db, task_id=upload_id, storage=storage, now=current, force=True
    )
    cleaned = bool(outcome.get("cleaned"))
    if cleaned:
        await _reconcile_account_cleanup_after_upload(
            db, user_id=user_id, storage=storage, now=current
        )
    return cleaned


async def _sync_inflight_after_row_cleanup(
    db: Any,
    *,
    user_id: str,
    attachment_id: str,
    note_id: Optional[str],
    prefix: str,
    cleaned: bool,
    error: str,
    storage: Any,
    now: Optional[datetime] = None,
) -> None:
    current = now or _utc_now()
    if cleaned:
        if is_valid_inflight_upload_prefix(prefix):
            await complete_inflight_upload(db, prefix=prefix, commit=True)
        await _reconcile_account_cleanup_after_upload(
            db, user_id=user_id, storage=storage, now=current
        )
        return
    if is_valid_inflight_upload_prefix(prefix):
        await ensure_inflight_upload_cleanup(
            db,
            user_id=user_id,
            attachment_id=attachment_id,
            note_id=note_id,
            storage_prefix=prefix,
            error=error,
            now=current,
        )


async def _cleanup_after_failed_activation(
    db: Any,
    *,
    user_id: str,
    attachment_id: str,
    note_id: Optional[str],
    prefix: str,
    storage: Any,
) -> None:
    now = _utc_now()
    att = await _load_attachment(db, user_id, attachment_id, fresh=True)
    if att is not None and att.status in ("uploading", "active", "pending_cleanup"):
        if att.status != "pending_cleanup":
            att.status = "pending_cleanup"
            att.deleted_at = att.deleted_at or now
            att.cleanup_last_error = "activation_recheck_failed"
            att.updated_at = now
            await db.commit()
        row_cleaned = await _cleanup_row(db, att, storage=storage, now=now)
        await _sync_inflight_after_row_cleanup(
            db,
            user_id=user_id,
            attachment_id=attachment_id,
            note_id=note_id,
            prefix=prefix,
            cleaned=row_cleaned,
            error="activation_recheck_failed",
            storage=storage,
            now=now,
        )
        return
    await _cleanup_orphan_upload_prefix(
        db,
        user_id=user_id,
        attachment_id=attachment_id,
        note_id=note_id,
        prefix=prefix,
        storage=storage,
        reason="activation_recheck_failed",
        now=now,
    )


async def _fail_and_cleanup_placeholder(
    db: Any,
    attachment_id: str,
    user_id: str,
    *,
    note_id: Optional[str] = None,
    prefix: str,
    inflight_id: Optional[str] = None,
    storage: Any,
    reason: str,
) -> None:
    now = _utc_now()
    att = await _load_attachment(db, user_id, attachment_id, fresh=True)
    if att is None:
        await _cleanup_orphan_upload_prefix(
            db,
            user_id=user_id,
            attachment_id=attachment_id,
            note_id=note_id,
            prefix=prefix,
            storage=storage,
            reason=reason,
            now=now,
        )
        return
    att.status = "pending_cleanup"
    att.deleted_at = att.deleted_at or now
    att.cleanup_last_error = reason[:120]
    att.updated_at = now
    await db.commit()
    row_cleaned = await _cleanup_row(db, att, storage=storage, now=now)
    await _sync_inflight_after_row_cleanup(
        db,
        user_id=user_id,
        attachment_id=attachment_id,
        note_id=note_id,
        prefix=prefix,
        cleaned=row_cleaned,
        error=reason,
        storage=storage,
        now=now,
    )


async def list_attachments(db: Any, *, user_id: str, note_id: str) -> Dict[str, Any]:
    await _load_active_note(db, user_id, note_id)
    items = await _active_list(db, user_id, note_id)
    return {"items": [_serialize_attachment(item) for item in items]}


async def patch_attachment(
    db: Any, *, user_id: str, attachment_id: str, payload: Any
) -> AttachmentResult:
    data = _reject_unexpected_keys(payload, PATCH_KEYS)
    _require_request_id(data)
    expected = data.get("expected_metadata_version")
    if not isinstance(expected, int) or isinstance(expected, bool) or expected < 1:
        raise AttachmentError(400, "invalid_request", "expected_metadata_version 必填且为正整数")
    has_caption = "caption" in data
    has_sort = "sort_order" in data
    if not has_caption and not has_sort:
        raise AttachmentError(400, "no_changes", "至少提供 caption 或 sort_order")

    # 统一锁顺序：先锁随笔行，再锁附件行及同随笔的活跃附件列表。
    initial = await _load_attachment(db, user_id, attachment_id)
    if initial is None or initial.status != "active":
        raise AttachmentError(404, "not_found", "附件不存在")
    await _load_active_note(db, user_id, initial.note_id, for_update=True, fresh=True)
    att = await _load_attachment(db, user_id, attachment_id, for_update=True, fresh=True)
    if att is None or att.status != "active":
        raise AttachmentError(404, "not_found", "附件不存在")
    if int(att.metadata_version or 0) != expected:
        raise AttachmentError(
            409,
            "version_conflict",
            "附件已有更新版本，请基于最新版本重试",
            {"current_metadata_version": int(att.metadata_version or 0)},
        )

    # 先保存原值并计算实际变化，避免在比较前就地改写 ORM 状态。
    original_caption = att.caption or ""
    original_sort = int(att.sort_order if att.sort_order is not None else 0)
    new_caption = _normalize_caption(data.get("caption")) if has_caption else original_caption
    new_sort: Optional[int] = None
    rows: List[PersonalNoteAttachment] = []
    if has_sort:
        raw_sort = data.get("sort_order")
        rows = await _active_list(db, user_id, att.note_id, for_update=True, fresh=True)
        if not isinstance(raw_sort, int) or isinstance(raw_sort, bool) or raw_sort < 0 or raw_sort >= len(rows):
            raise AttachmentError(400, "invalid_sort_order", "sort_order 超出范围")
        new_sort = raw_sort

    caption_changed = has_caption and new_caption != original_caption
    sort_changed = has_sort and new_sort != original_sort
    if not caption_changed and not sort_changed:
        raise AttachmentError(400, "no_changes", "内容没有变化")

    now = _utc_now()
    if sort_changed and new_sort is not None:
        old_index = next((i for i, row in enumerate(rows) if row.id == att.id), None)
        if old_index is None:
            raise AttachmentError(409, "version_conflict", "附件顺序已变化，请刷新后重试")
        rows.pop(old_index)
        rows.insert(new_sort, att)
        for index, row in enumerate(rows):
            if int(row.sort_order if row.sort_order is not None else -1) != index:
                row.sort_order = index
                row.updated_at = now
                if row.id != att.id:
                    row.metadata_version = int(row.metadata_version or 0) + 1
        att.sort_order = new_sort
    if has_caption:
        att.caption = new_caption
    att.metadata_version = int(att.metadata_version or 0) + 1
    att.updated_at = now
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    await db.refresh(att)
    return AttachmentResult(200, {"attachment": _serialize_attachment(att)}, False)


async def reorder_attachments(
    db: Any, *, user_id: str, note_id: str, payload: Any
) -> AttachmentResult:
    data = _reject_unexpected_keys(payload, REORDER_KEYS)
    _require_request_id(data)
    # 并发策略：先锁所属随笔行，再按稳定顺序锁定全部活跃附件行；
    # 同一随笔的并发重排因此串行执行，后到请求基于前一请求提交后的顺序重新校验。
    await _load_active_note(db, user_id, note_id, for_update=True, fresh=True)
    ids = data.get("attachment_ids")
    if not isinstance(ids, list) or not all(isinstance(value, str) and value for value in ids):
        raise AttachmentError(400, "invalid_attachment_order", "attachment_ids 必须是字符串数组")
    if len(set(ids)) != len(ids):
        raise AttachmentError(400, "invalid_attachment_order", "attachment_ids 不能重复")
    rows = await _active_list(db, user_id, note_id, for_update=True, fresh=True)
    active_ids = {row.id for row in rows}
    # 任意 ID 不属于当前随笔（含跨账号）统一 404
    if any(value not in active_ids for value in ids):
        raise AttachmentError(404, "not_found", "附件不存在")
    if len(ids) != len(rows) or set(ids) != active_ids:
        raise AttachmentError(400, "invalid_attachment_order", "attachment_ids 必须完整覆盖当前随笔的全部图片")
    by_id = {row.id: row for row in rows}
    now = _utc_now()
    for index, att_id in enumerate(ids):
        row = by_id[att_id]
        row.sort_order = index
        row.metadata_version = int(row.metadata_version or 0) + 1
        row.updated_at = now
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    ordered = [by_id[att_id] for att_id in ids]
    return AttachmentResult(200, {"items": [_serialize_attachment(item) for item in ordered]}, False)


async def delete_attachment(
    db: Any, *, user_id: str, attachment_id: str, payload: Any
) -> AttachmentResult:
    data = _reject_unexpected_keys(payload, DELETE_KEYS)
    _require_request_id(data)
    initial = await _load_attachment(db, user_id, attachment_id)
    if initial is None or initial.status == "deleted":
        raise AttachmentError(404, "not_found", "附件不存在")
    if initial.status == "pending_cleanup":
        return AttachmentResult(
            202,
            {
                "attachment_id": initial.id,
                "status": initial.status,
                "deleted_at": _format_iso(initial.deleted_at),
            },
            True,
        )
    if initial.status != "active":
        raise AttachmentError(404, "not_found", "附件不存在")
    # 与上传激活/修改/重排保持同一锁顺序：先随笔，后附件。
    await _load_active_note(db, user_id, initial.note_id, for_update=True, fresh=True)
    att = await _load_attachment(db, user_id, attachment_id, for_update=True, fresh=True)
    if att is None or att.status == "deleted":
        raise AttachmentError(404, "not_found", "附件不存在")
    if att.status == "pending_cleanup":
        return AttachmentResult(
            202,
            {
                "attachment_id": att.id,
                "status": att.status,
                "deleted_at": _format_iso(att.deleted_at),
            },
            True,
        )
    if att.status != "active":
        raise AttachmentError(404, "not_found", "附件不存在")
    now = _utc_now()
    att.status = "pending_cleanup"
    att.deleted_at = now
    att.updated_at = now
    att.cleanup_attempts = 0
    att.cleanup_last_error = None
    att.cleanup_last_attempt_at = None
    await db.commit()
    return AttachmentResult(
        202,
        {
            "attachment_id": att.id,
            "status": att.status,
            "deleted_at": _format_iso(att.deleted_at),
        },
        False,
    )


async def get_attachment_content(
    db: Any, *, user_id: str, attachment_id: str, variant: str = "original", storage: Any = None
) -> Tuple[bytes, str]:
    if variant not in ("original", "thumb"):
        raise AttachmentError(400, "invalid_variant", "variant 仅支持 original 或 thumb")
    att = await _load_attachment(db, user_id, attachment_id)
    if att is None or att.status != "active":
        raise AttachmentError(404, "not_found", "附件不存在")
    await _load_active_note(db, user_id, att.note_id)
    key = att.thumb_key if variant == "thumb" else att.original_key
    mime = "image/webp" if variant == "thumb" else (att.mime_type or "application/octet-stream")
    storage = _resolve_storage(storage)
    data = await storage.get(key)
    if data is None:
        raise AttachmentError(404, "not_found", "附件内容不存在")
    return data, mime


def _cleanup_backoff_seconds(attempts: int) -> float:
    if attempts <= 0:
        return 0.0
    return min(CLEANUP_BACKOFF_BASE_S * (2 ** min(attempts - 1, CLEANUP_BACKOFF_EXP_CAP)), CLEANUP_BACKOFF_MAX_S)


async def cleanup_attachment(
    db: Any, *, user_id: str, attachment_id: str, storage: Any = None, now: Optional[datetime] = None
) -> AttachmentResult:
    storage = _resolve_storage(storage)
    now = _ensure_utc(now) or _utc_now()
    att = await _load_attachment(db, user_id, attachment_id, for_update=True, fresh=True)
    if att is None or att.status == "deleted":
        raise AttachmentError(404, "not_found", "附件不存在")
    if att.status != "pending_cleanup":
        raise AttachmentError(409, "not_pending_cleanup", "附件当前不需要清理")
    if att.cleanup_attempts and att.cleanup_last_attempt_at:
        elapsed = (now - (_ensure_utc(att.cleanup_last_attempt_at) or now)).total_seconds()
        if elapsed < _cleanup_backoff_seconds(int(att.cleanup_attempts)):
            raise AttachmentError(409, "retry_too_soon", "清理重试过于频繁，请稍后再试")
    upload_prefix = att.storage_prefix
    ok = await _cleanup_row(db, att, storage=storage, now=now)
    if not ok:
        if upload_prefix and is_valid_inflight_upload_prefix(upload_prefix):
            await ensure_inflight_upload_cleanup(
                db,
                user_id=att.user_id,
                attachment_id=att.id,
                note_id=att.note_id,
                storage_prefix=upload_prefix,
                error="attachment_cleanup_failed",
                now=now,
            )
        raise AttachmentError(
            503,
            "cleanup_failed",
            "对象清理失败，可稍后重试",
            {
                "attachment_id": att.id,
                "status": "pending_cleanup",
                "cleanup_attempts": int(att.cleanup_attempts or 0),
            },
        )
    if upload_prefix:
        await complete_inflight_upload(db, prefix=upload_prefix, commit=True)
    return AttachmentResult(
        202,
        {
            "attachment_id": att.id,
            "status": "deleted",
            "purged_at": _format_iso(att.purged_at),
        },
        False,
    )


async def cleanup_pending_attachments(
    db: Any,
    *,
    storage: Any = None,
    limit: int = 20,
    now: Optional[datetime] = None,
    force: bool = False,
) -> Dict[str, int]:
    storage = _resolve_storage(storage)
    now = _ensure_utc(now) or _utc_now()
    result = await db.execute(
        select(PersonalNoteAttachment)
        .where(PersonalNoteAttachment.status == "pending_cleanup")
        .order_by(PersonalNoteAttachment.cleanup_last_attempt_at.asc().nullsfirst())
        .limit(limit)
    )
    rows = list(result.scalars().all())
    succeeded = 0
    failed = 0
    for att in rows:
        if not force and att.cleanup_attempts and att.cleanup_last_attempt_at:
            elapsed = (now - (_ensure_utc(att.cleanup_last_attempt_at) or now)).total_seconds()
            if elapsed < _cleanup_backoff_seconds(int(att.cleanup_attempts)):
                continue
        upload_prefix = att.storage_prefix
        if await _cleanup_row(db, att, storage=storage, now=now):
            succeeded += 1
            if upload_prefix:
                await complete_inflight_upload(db, prefix=upload_prefix, commit=True)
        else:
            failed += 1
            if upload_prefix and is_valid_inflight_upload_prefix(upload_prefix):
                await ensure_inflight_upload_cleanup(
                    db,
                    user_id=att.user_id,
                    attachment_id=att.id,
                    note_id=att.note_id,
                    storage_prefix=upload_prefix,
                    error="attachment_cleanup_failed",
                    now=now,
                )

    inflight_result = await run_pending_inflight_upload_cleanup_once(
        db, storage=storage, limit=limit, now=now, force=force
    )
    return {
        "processed": len(rows) + int(inflight_result.get("processed", 0)),
        "deleted": succeeded + int(inflight_result.get("cleaned", 0)),
        "failed": failed + int(inflight_result.get("failed", 0)),
        "inflight_processed": int(inflight_result.get("processed", 0)),
        "inflight_cleaned": int(inflight_result.get("cleaned", 0)),
        "inflight_failed": int(inflight_result.get("failed", 0)),
        "inflight_skipped": int(inflight_result.get("skipped", 0)),
    }


async def cleanup_expired_upload_placeholders(
    db: Any,
    *,
    storage: Any = None,
    now: Optional[datetime] = None,
    older_than_seconds: int = UPLOAD_PLACEHOLDER_TTL_SECONDS,
    limit: int = 20,
) -> Dict[str, int]:
    """回收过期未激活的 uploading 占位：标记待清理并删除已写对象。"""
    storage = _resolve_storage(storage)
    now = _ensure_utc(now) or _utc_now()
    cutoff = now - timedelta(seconds=older_than_seconds)
    result = await db.execute(
        select(PersonalNoteAttachment)
        .where(
            PersonalNoteAttachment.status == "uploading",
            PersonalNoteAttachment.created_at < cutoff,
        )
        .limit(limit)
    )
    rows = list(result.scalars().all())
    reclaimed = 0
    failed = 0
    for att in rows:
        upload_prefix = att.storage_prefix
        att.status = "pending_cleanup"
        att.deleted_at = now
        att.updated_at = now
        att.cleanup_last_error = "upload_expired"
        await db.commit()
        if await _cleanup_row(db, att, storage=storage, now=now):
            reclaimed += 1
            if upload_prefix:
                await complete_inflight_upload(db, prefix=upload_prefix, commit=True)
        else:
            failed += 1
            if upload_prefix and is_valid_inflight_upload_prefix(upload_prefix):
                await ensure_inflight_upload_cleanup(
                    db,
                    user_id=att.user_id,
                    attachment_id=att.id,
                    note_id=att.note_id,
                    storage_prefix=upload_prefix,
                    error="upload_expired",
                    now=now,
                )
    return {"reclaimed": reclaimed, "failed": failed, "scanned": len(rows)}


async def mark_note_attachments_pending_cleanup(
    db: Any, *, user_id: str, note_id: str, now: Optional[datetime] = None
) -> int:
    """随笔软删/彻底删除时联动：活跃与上传中附件立即进入待清理，内容接口随即 404。"""
    now = _ensure_utc(now) or _utc_now()
    stmt = select(PersonalNoteAttachment).where(
        PersonalNoteAttachment.user_id == str(user_id),
        PersonalNoteAttachment.note_id == str(note_id),
        PersonalNoteAttachment.status.in_(["uploading", "active"]),
    )
    try:
        stmt = stmt.with_for_update()
    except Exception:
        pass
    result = await db.execute(stmt)
    rows = list(result.scalars().all())
    for att in rows:
        att.status = "pending_cleanup"
        att.deleted_at = att.deleted_at or now
        att.updated_at = now
        att.cleanup_attempts = 0
        att.cleanup_last_error = None
        att.cleanup_last_attempt_at = None
    return len(rows)


async def list_user_attachment_metadata(db: Any, *, user_id: str) -> List[Dict[str, Any]]:
    """账号导出：仅返回 active 附件元数据，不内嵌二进制、存储键或 URL。"""
    result = await db.execute(
        select(PersonalNoteAttachment)
        .where(
            PersonalNoteAttachment.user_id == str(user_id),
            PersonalNoteAttachment.space_key == SPACE_KEY,
            PersonalNoteAttachment.status == "active",
        )
        .order_by(PersonalNoteAttachment.note_id.asc(), PersonalNoteAttachment.sort_order.asc())
    )
    items: List[Dict[str, Any]] = []
    for att in result.scalars().all():
        items.append(
            {
                "id": att.id,
                "note_id": att.note_id,
                "mime_type": att.mime_type,
                "width": att.width,
                "height": att.height,
                "caption": att.caption or "",
                "sort_order": att.sort_order,
                "created_at": _format_iso(att.created_at),
            }
        )
    return items


async def cleanup_account_attachments(db: Any, *, user_id: str, storage: Any = None) -> Dict[str, Any]:
    """兼容入口：仅在调用者当前事务登记持久清理任务，不提交/回滚调用者事务。

    真正的对象前缀删除由 personal_cleanup_service 在注销提交后或重启后重试执行；
    附件行即将随账号事务删除，不能依赖附件行本身保存重试状态。
    """
    from src.services.personal_cleanup_service import register_account_cleanup_task

    task_id = await register_account_cleanup_task(db, user_id=user_id)
    return {"cleanup_task_id": task_id, "failed": 0}