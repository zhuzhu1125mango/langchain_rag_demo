"""账号注销对象清理任务服务（持久重试，不依赖已删除的用户/笔记/附件行）。

关键约束：
- `register_account_cleanup_task` 只在调用者当前事务中添加任务，绝不 commit/rollback；
- 任务表独立于用户、笔记与附件级联，账号注销失败期间仍可观察、退避并在进程重启后重试；
- 只保存对象存储前缀和重试状态，不保存正文、图片或查询条件。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sqlalchemy import select

from src.models.personal_cleanup import PersonalAccountCleanupTask

CLEANUP_BACKOFF_BASE_S = 2.0
CLEANUP_BACKOFF_MAX_S = 300.0
CLEANUP_BACKOFF_EXP_CAP = 10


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
    # flush 以便同一事务中的重复登记/唯一约束立即生效；不提交调用者事务。
    flush = getattr(db, "flush", None)
    if flush is not None:
        await flush()
    return str(task.id)


async def process_account_cleanup_task(
    db: Any,
    *,
    task_id: str,
    storage: Any = None,
    now: Optional[datetime] = None,
    force: bool = False,
) -> Dict[str, Any]:
    """处理单个清理任务；成功删除任务行，失败记录可观察错误并保留重试。"""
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