"""在途个人图片上传的独立清理依据。

该表刻意不设置指向 users / personal_notes / personal_note_attachments 的外键：
账号注销和附件级联删除提交后，仍需保留“某次上传前缀可能已有对象”的证据，
供新进程、账号清理任务和附件清理重试重新发现。

只保存对象前缀、租约和重试状态，不保存图片、正文、说明或请求内容。
"""

from __future__ import annotations

import uuid

from sqlalchemy import CheckConstraint, Column, DateTime, Index, Integer, String, UniqueConstraint
from sqlalchemy.sql import func

from src.database import Base


def _uuid_str() -> str:
    return str(uuid.uuid4())


class PersonalInflightUpload(Base):
    __tablename__ = "personal_inflight_uploads"
    __table_args__ = (
        CheckConstraint(
            "status IN ('in_flight', 'activated', 'pending_cleanup')",
            name="ck_personal_inflight_uploads_status",
        ),
        UniqueConstraint(
            "storage_prefix",
            name="uq_personal_inflight_uploads_prefix",
        ),
        Index(
            "ix_personal_inflight_uploads_user_status",
            "user_id",
            "status",
        ),
        Index(
            "ix_personal_inflight_uploads_lease",
            "status",
            "lease_expires_at",
        ),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    user_id = Column(String(36), nullable=False, index=True)
    attachment_id = Column(String(36), nullable=False, index=True)
    note_id = Column(String(36), nullable=True, index=True)
    storage_prefix = Column(String(255), nullable=False, unique=True)
    status = Column(String(16), nullable=False, default="in_flight")
    attempts = Column(Integer, nullable=False, default=0)
    lease_expires_at = Column(DateTime(timezone=True), nullable=True)
    last_attempt_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(String(120), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now())
