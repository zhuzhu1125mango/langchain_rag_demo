"""账号注销与在途上传对象清理任务服务（持久重试，不依赖已删除的用户/附件行）。

关键约束：
- `register_account_cleanup_task` 只在调用者当前事务中添加任务，绝不 commit/rollback；
- 任务表独立于用户、笔记与附件级联，账号注销失败期间仍可观察、退避并在进程重启后重试；
- 在途上传使用独立的 `personal_inflight_uploads` 证据表，精确到单次上传前缀；
- 只保存对象存储前缀和重试状态，不保存正文、图片或查询条件。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from sqlalchemy import delete, select

from src.models.personal_cleanup import PersonalAccountCleanupTask
from src.models.personal_inflight_upload import PersonalInflightUpload
from src.models.personal_note_attachment import PersonalNoteAttachment

CLEANUP_BACKOFF_BASE_S = 2.0
CLEANUP_BACKOFF_MAX_S = 300.0
CLEANUP_BACKOFF_EXP_CAP = 10
INFLIGHT_LEASE_SECONDS = 900


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def cleanup_backoff_seconds(attempts: int) -> float:
    if attempts <= 0:
        return 0.0
    return min(
        CLEANUP_BACKOFF_BASE_S * (2 ** min(attempts - 1, CLEANUP_BACKOFF_EXP_CAP)),
        CLEANUP_BACKOFF_MAX_S,
    )


def _storage_prefix_for_user(user_id: str) -> str:
    return f"personal/{str(user_id)}/"


def _validate_prefix(prefix: str) -> str:
    value = str(prefix or "")
    if (
        not value.startswith("personal/")
        or not value.endswith("/")
        or ".." in value
        or len(value) > 255
    ):
        raise ValueError("invalid cleanup storage prefix")
    return value


def _prefix_user_id(prefix: str) -> Optional[str]:
    parts = _validate_prefix(prefix).strip("/").split("/")
    if len(parts) >= 2 and parts[0] == "personal" and parts[1]:
        return parts[1]
    return None


def _validate_upload_prefix(prefix: str) -> str:
    value = _validate_prefix(prefix)
    parts = value.strip("/").split("/")
    if len(parts) < 4 or not all(parts[1:4]):
        raise ValueError("invalid upload cleanup storage prefix")
    return value


def is_valid_inflight_upload_prefix(prefix: str) -> bool:
    try:
        _validate_upload_prefix(prefix)
    except ValueError:
        return False
    return True


async def register_account_cleanup_task(
    db: Any,
    *,
    user_id: Optional[str] = None,
    storage_prefix: Optional[str] = None,
    now: Optional[datetime] = None,
) -> str:
    """在当前事务登记注销对象清理任务；重复前缀复用已有任务（不提交事务）。"""
    prefix = _validate_prefix(storage_prefix if storage_prefix is not None else _storage_prefix_for_user(str(user_id or "")))
    existing = (
        await db.execute(
            select(PersonalAccountCleanupTask).where(
                PersonalAccountCleanupTask.storage_prefix == prefix
            )
        )
    ).scalars().first()
    if existing is not None:
        return str(existing.id)
    current = _ensure_utc(now) or _utc_now()
    task = PersonalAccountCleanupTask(
        id=str(uuid.uuid4()),
        storage_prefix=prefix,
        status="pending",
        attempts=0,
        last_attempt_at=None,
        last_error=None,
        created_at=current,
        updated_at=current,
    )
    db.add(task)
    flush = getattr(db, "flush", None)
    if flush is not None:
        await flush()
    return str(task.id)


async def register_inflight_upload(
    db: Any,
    *,
    user_id: str,
    attachment_id: str,
    note_id: Optional[str] = None,
    storage_prefix: str,
    lease_seconds: int = INFLIGHT_LEASE_SECONDS,
    now: Optional[datetime] = None,
) -> str:
    """在首个存储写入前登记独立于附件行的在途上传证据；不提交调用者事务。"""
    prefix = _validate_upload_prefix(storage_prefix)
    existing = (
        await db.execute(
            select(PersonalInflightUpload).where(
                PersonalInflightUpload.storage_prefix == prefix
            )
        )
    ).scalars().first()
    if existing is not None:
        return str(existing.id)

    current = _ensure_utc(now) or _utc_now()
    lease = max(60, min(int(lease_seconds or INFLIGHT_LEASE_SECONDS), 3600))
    row = PersonalInflightUpload(
        id=str(uuid.uuid4()),
        user_id=str(user_id),
        attachment_id=str(attachment_id),
        note_id=str(note_id) if note_id else None,
        storage_prefix=prefix,
        status="in_flight",
        attempts=0,
        lease_expires_at=current + timedelta(seconds=lease),
        last_attempt_at=None,
        last_error=None,
        created_at=current,
        updated_at=current,
    )
    db.add(row)
    flush = getattr(db, "flush", None)
    if flush is not None:
        await flush()
    return str(row.id)


async def _get_inflight_upload(
    db: Any,
    *,
    upload_id: Optional[str] = None,
    prefix: Optional[str] = None,
) -> Optional[PersonalInflightUpload]:
    stmt = select(PersonalInflightUpload)
    if upload_id is not None:
        stmt = stmt.where(PersonalInflightUpload.id == str(upload_id))
    elif prefix is not None:
        stmt = stmt.where(PersonalInflightUpload.storage_prefix == _validate_upload_prefix(prefix))
    else:
        return None
    return (await db.execute(stmt)).scalars().first()


async def ensure_inflight_upload_cleanup(
    db: Any,
    *,
    user_id: str,
    attachment_id: str,
    note_id: Optional[str] = None,
    storage_prefix: str,
    error: str = "upload_cleanup_required",
    now: Optional[datetime] = None,
) -> str:
    """确保某次上传前缀有持久可重试清理记录；已存在的在途/激活记录转为待清理。"""
    prefix = _validate_upload_prefix(storage_prefix)
    row = await _get_inflight_upload(db, prefix=prefix)
    current = _ensure_utc(now) or _utc_now()
    if row is None:
        upload_id = await register_inflight_upload(
            db,
            user_id=user_id,
            attachment_id=attachment_id,
            note_id=note_id,
            storage_prefix=prefix,
            now=current,
        )
        row = await _get_inflight_upload(db, upload_id=upload_id)
    if row is not None and row.status != "pending_cleanup":
        row.status = "pending_cleanup"
    if row is not None:
        row.last_error = str(error or "upload_cleanup_required")[:120]
        row.updated_at = current
        flush = getattr(db, "flush", None)
        if flush is not None:
            await flush()
        return str(row.id)
    raise RuntimeError("inflight upload record unavailable")


async def mark_inflight_upload_activated(
    db: Any, *, upload_id: str, now: Optional[datetime] = None
) -> None:
    row = await _get_inflight_upload(db, upload_id=upload_id)
    if row is None:
        return
    current = _ensure_utc(now) or _utc_now()
    if row.status == "in_flight":
        row.status = "activated"
    row.updated_at = current
    await db.flush()


async def complete_inflight_upload(
    db: Any,
    *,
    upload_id: Optional[str] = None,
    prefix: Optional[str] = None,
    now: Optional[datetime] = None,
    commit: bool = True,
) -> bool:
    if prefix is not None and not is_valid_inflight_upload_prefix(prefix):
        # 历史测试/旧数据可能只有宽松前缀；它们没有新的独立证据行。
        return True
    row = await _get_inflight_upload(db, upload_id=upload_id, prefix=prefix)
    if row is None:
        return True
    await db.execute(
        delete(PersonalInflightUpload).where(PersonalInflightUpload.id == row.id)
    )
    if commit:
        await db.commit()
    else:
        await db.flush()
    return True


async def process_inflight_upload_task(
    db: Any,
    *,
    task_id: str,
    storage: Any = None,
    now: Optional[datetime] = None,
    force: bool = False,
) -> Dict[str, Any]:
    """按单次上传前缀清理；成功删除证据行，失败保留 pending_cleanup 供重试。"""
    current = _ensure_utc(now) or _utc_now()
    row = await _get_inflight_upload(db, upload_id=task_id)
    if row is None:
        return {"processed": 0, "cleaned": 0, "failed": 0, "skipped": 0, "task_id": str(task_id)}

    task_id_value = str(row.id)
    prefix_value = row.storage_prefix

    if row.status == "activated":
        # 已提交激活的上传可能是有效图片；只有调用方在激活后复核失败时才会先转 pending。
        return {
            "processed": 0,
            "cleaned": 0,
            "failed": 0,
            "skipped": 1,
            "task_id": task_id_value,
            "reason": "activated_upload",
        }

    if row.status == "in_flight":
        lease = _ensure_utc(row.lease_expires_at)
        if not force and lease is not None and lease > current:
            return {
                "processed": 0,
                "cleaned": 0,
                "failed": 0,
                "skipped": 1,
                "task_id": task_id_value,
                "reason": "inflight_lease_active",
            }
        row.status = "pending_cleanup"
        row.last_error = "inflight_lease_expired"
        row.updated_at = current
        await db.flush()

    if not force and row.attempts and row.last_attempt_at:
        elapsed = (current - (_ensure_utc(row.last_attempt_at) or current)).total_seconds()
        if elapsed < cleanup_backoff_seconds(int(row.attempts or 0)):
            return {
                "processed": 0,
                "cleaned": 0,
                "failed": 0,
                "skipped": 1,
                "task_id": task_id_value,
            }

    if storage is None:
        from src.services import personal_attachment_service as attachment_service

        storage = attachment_service.get_attachment_storage()

    try:
        removed = int(await storage.delete_prefix(prefix_value) or 0)
    except Exception as exc:  # noqa: BLE001 - 存储故障转为持久重试状态
        row.status = "pending_cleanup"
        row.attempts = int(row.attempts or 0) + 1
        row.last_attempt_at = current
        row.updated_at = current
        code = getattr(exc, "code", None) or "storage_unavailable"
        row.last_error = str(code)[:120]
        attempts_value = int(row.attempts)
        error_value = row.last_error
        await db.commit()
        return {
            "processed": 1,
            "cleaned": 0,
            "failed": 1,
            "skipped": 0,
            "task_id": task_id_value,
            "attempts": attempts_value,
            "error": error_value,
        }

    await db.execute(
        delete(PersonalInflightUpload).where(PersonalInflightUpload.id == task_id_value)
    )
    await db.commit()
    return {
        "processed": 1,
        "cleaned": 1,
        "failed": 0,
        "skipped": 0,
        "task_id": task_id_value,
        "objects_removed": removed,
    }


async def run_pending_inflight_upload_cleanup_once(
    db: Any,
    *,
    storage: Any = None,
    limit: int = 20,
    now: Optional[datetime] = None,
    force: bool = False,
) -> Dict[str, int]:
    """扫描精确到上传前缀的待清理记录；单条失败不中断其他上传。"""
    current = _ensure_utc(now) or _utc_now()
    rows = list(
        (
            await db.execute(
                select(PersonalInflightUpload)
                .where(PersonalInflightUpload.status == "pending_cleanup")
                .order_by(
                    PersonalInflightUpload.last_attempt_at.asc().nullsfirst(),
                    PersonalInflightUpload.created_at.asc(),
                )
                .limit(max(1, int(limit)))
            )
        )
        .scalars()
        .all()
    )
    # 附件行仍存在时由附件清理队列主责，避免同一前缀在一轮中重复删除/计数；
    # 账号注销级联删除附件行后，独立证据表会重新成为唯一可重试落点。
    pending_attachment_prefixes = set(
        (
            await db.execute(
                select(PersonalNoteAttachment.storage_prefix).where(
                    PersonalNoteAttachment.status == "pending_cleanup",
                    PersonalNoteAttachment.storage_prefix != "",
                )
            )
        )
        .scalars()
        .all()
    )
    processed = cleaned = failed = skipped = 0
    for row in rows:
        if row.storage_prefix in pending_attachment_prefixes:
            skipped += 1
            continue
        try:
            outcome = await process_inflight_upload_task(
                db,
                task_id=str(row.id),
                storage=storage,
                now=current,
                force=force,
            )
        except Exception:  # noqa: BLE001 - 单条失败进入下一轮重试
            try:
                await db.rollback()
            except Exception:  # noqa: BLE001
                pass
            failed += 1
            continue
        processed += int(outcome.get("processed", 0))
        cleaned += int(outcome.get("cleaned", 0))
        failed += int(outcome.get("failed", 0))
        skipped += int(outcome.get("skipped", 0))
    return {
        "processed": processed,
        "cleaned": cleaned,
        "failed": failed,
        "skipped": skipped,
    }


async def _process_account_inflight_rows(
    db: Any,
    *,
    user_id: str,
    storage: Any,
    current: datetime,
    force: bool,
) -> Dict[str, Any]:
    rows = list(
        (
            await db.execute(
                select(PersonalInflightUpload)
                .where(PersonalInflightUpload.user_id == str(user_id))
                .order_by(PersonalInflightUpload.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    active = [
        row
        for row in rows
        if row.status == "in_flight"
        and (row.lease_expires_at is None or _ensure_utc(row.lease_expires_at) > current)
    ]
    if active:
        return {"deferred": len(active), "failed": 0, "remaining": len(rows)}

    failed = 0
    processed = 0
    for row in rows:
        if row.status == "activated":
            continue
        outcome = await process_inflight_upload_task(
            db,
            task_id=str(row.id),
            storage=storage,
            now=current,
            force=force,
        )
        processed += int(outcome.get("processed", 0))
        failed += int(outcome.get("failed", 0))

    remaining = list(
        (
            await db.execute(
                select(PersonalInflightUpload).where(
                    PersonalInflightUpload.user_id == str(user_id),
                    PersonalInflightUpload.status.in_(["in_flight", "pending_cleanup"]),
                )
            )
        )
        .scalars()
        .all()
    )
    return {
        "deferred": 0,
        "failed": failed,
        "remaining": len(remaining),
        "processed": processed,
    }


async def process_account_cleanup_task(
    db: Any,
    *,
    task_id: str,
    storage: Any = None,
    now: Optional[datetime] = None,
    force: bool = False,
) -> Dict[str, Any]:
    """处理单个账号清理任务；成功删除任务行，失败记录可观察错误并保留重试。"""
    current = _ensure_utc(now) or _utc_now()
    task = (
        await db.execute(
            select(PersonalAccountCleanupTask).where(PersonalAccountCleanupTask.id == str(task_id))
        )
    ).scalars().first()
    if task is None:
        return {"processed": 0, "cleaned": 0, "failed": 0, "skipped": 0, "task_id": str(task_id)}
    task_id_value = str(task.id)
    prefix_value = task.storage_prefix
    if not force and task.attempts and task.last_attempt_at:
        elapsed = (current - (_ensure_utc(task.last_attempt_at) or current)).total_seconds()
        if elapsed < cleanup_backoff_seconds(int(task.attempts or 0)):
            return {
                "processed": 0,
                "cleaned": 0,
                "failed": 0,
                "skipped": 1,
                "task_id": task_id_value,
            }

    if storage is None:
        from src.services import personal_attachment_service as attachment_service

        storage = attachment_service.get_attachment_storage()

    user_id = _prefix_user_id(prefix_value)
    inflight_summary: Dict[str, Any] = {"deferred": 0, "failed": 0, "remaining": 0}
    if user_id:
        inflight_summary = await _process_account_inflight_rows(
            db,
            user_id=user_id,
            storage=storage,
            current=current,
            force=force,
        )
        if int(inflight_summary.get("deferred", 0)) > 0:
            # 当次空前缀不能代表在途上传最终完成；保留账号任务，等待写入结束或租约到期。
            task.status = "pending"
            task.last_attempt_at = current
            task.updated_at = current
            task.last_error = "inflight_upload_active"
            await db.commit()
            return {
                "processed": 0,
                "cleaned": 0,
                "failed": 0,
                "skipped": 1,
                "deferred": int(inflight_summary["deferred"]),
                "task_id": task_id_value,
            }
        if int(inflight_summary.get("failed", 0)) > 0 or int(inflight_summary.get("remaining", 0)) > 0:
            task.status = "failed"
            task.attempts = int(task.attempts or 0) + 1
            task.last_attempt_at = current
            task.updated_at = current
            task.last_error = "inflight_upload_cleanup_pending"
            await db.commit()
            return {
                "processed": 1,
                "cleaned": 0,
                "failed": 1,
                "skipped": 0,
                "task_id": task_id_value,
                "attempts": int(task.attempts),
                "error": task.last_error,
            }

    try:
        removed = int(await storage.delete_prefix(prefix_value) or 0)
    except Exception as exc:  # noqa: BLE001 - 存储故障转为可重试任务状态
        task.status = "failed"
        task.attempts = int(task.attempts or 0) + 1
        task.last_attempt_at = current
        task.updated_at = current
        code = getattr(exc, "code", None) or "storage_unavailable"
        task.last_error = str(code)[:120]
        attempts_value = int(task.attempts)
        error_value = task.last_error
        await db.commit()
        return {
            "processed": 1,
            "cleaned": 0,
            "failed": 1,
            "skipped": 0,
            "task_id": task_id_value,
            "attempts": attempts_value,
            "error": error_value,
        }

    # 账号前缀已做最终清扫；同用户的陈旧激活证据也随账号任务一起移除。
    if user_id:
        await db.execute(
            delete(PersonalInflightUpload).where(
                PersonalInflightUpload.user_id == str(user_id)
            )
        )
    await db.execute(
        PersonalAccountCleanupTask.__table__.delete().where(
            PersonalAccountCleanupTask.id == task_id_value
        )
    )
    await db.commit()
    return {
        "processed": 1,
        "cleaned": 1,
        "failed": 0,
        "skipped": 0,
        "task_id": task_id_value,
        "objects_removed": removed,
    }


async def run_pending_account_cleanup_once(
    db: Any,
    *,
    storage: Any = None,
    limit: int = 20,
    now: Optional[datetime] = None,
    force: bool = False,
) -> Dict[str, int]:
    """扫描到期注销清理任务；单条失败不会中断其他任务。"""
    current = _ensure_utc(now) or _utc_now()
    rows = list(
        (
            await db.execute(
                select(PersonalAccountCleanupTask)
                .order_by(
                    PersonalAccountCleanupTask.last_attempt_at.asc().nullsfirst(),
                    PersonalAccountCleanupTask.created_at.asc(),
                )
                .limit(max(1, int(limit)))
            )
        )
        .scalars()
        .all()
    )
    processed = cleaned = failed = skipped = 0
    for task in rows:
        try:
            outcome = await process_account_cleanup_task(
                db, task_id=str(task.id), storage=storage, now=current, force=force
            )
        except Exception:  # noqa: BLE001 - 单条失败进入下一轮重试
            try:
                await db.rollback()
            except Exception:  # noqa: BLE001
                pass
            failed += 1
            continue
        processed += int(outcome.get("processed", 0))
        cleaned += int(outcome.get("cleaned", 0))
        failed += int(outcome.get("failed", 0))
        skipped += int(outcome.get("skipped", 0))
    return {
        "processed": processed,
        "cleaned": cleaned,
        "failed": failed,
        "skipped": skipped,
    }
