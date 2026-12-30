"""账号注销后仍需重试的私有对象清理任务（与用户/笔记/附件级联完全独立）。

只保存执行清理所必需的存储前缀与重试状态；不保存正文、图片、说明或用户外键。
账号注销事务中登记，对象前缀删除成功后删除任务，失败按指数退避由后台或重启后重试。
"""

from __future__ import annotations

import uuid

from sqlalchemy import CheckConstraint, Column, DateTime, Integer, String, UniqueConstraint
from sqlalchemy.sql import func

from src.database import Base


def _uuid_str() -> str:
    return str(uuid.uuid4())


class PersonalAccountCleanupTask(Base):
    __tablename__ = "personal_account_cleanup_tasks"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'failed')",
            name="ck_personal_account_cleanup_tasks_status",
        ),
        UniqueConstraint(
            "storage_prefix",
            name="uq_personal_account_cleanup_tasks_prefix",
        ),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    storage_prefix = Column(String(255), nullable=False, unique=True)
    status = Column(String(16), nullable=False, default="pending")
    attempts = Column(Integer, nullable=False, default=0)
    last_attempt_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(String(120), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now())