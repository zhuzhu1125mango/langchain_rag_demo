"""P1-04 个人随笔图片附件模型（私有对象、独立生命周期）。

- note_id 与 personal_notes.id 保持完全一致的 String(36) 类型，物理外键可迁移；
- 上传先创建 status='uploading' 占位（含随机对象键），对象写盘后复核归属/活动状态再激活；
- 删除立即进入 pending_cleanup（内容接口立刻 404），清理成功后保留最小删除墓碑并清空键/说明；
- 不保存原始文件名、EXIF 或原图二进制，不参与模型/向量链路。
"""

from __future__ import annotations

import uuid

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.sql import func

from src.database import Base


def _uuid_str() -> str:
    return str(uuid.uuid4())


class PersonalNoteAttachment(Base):
    __tablename__ = "personal_note_attachments"
    __table_args__ = (
        CheckConstraint("space_key = 'personal'", name="ck_personal_note_attachments_space_personal"),
        CheckConstraint(
            "status IN ('uploading', 'active', 'pending_cleanup', 'deleted')",
            name="ck_personal_note_attachments_status",
        ),
        UniqueConstraint(
            "user_id",
            "client_request_id",
            name="uq_personal_note_attachments_user_request",
        ),
        Index(
            "ix_personal_note_attachments_user_note_status",
            "user_id",
            "note_id",
            "status",
        ),
        Index(
            "ix_personal_note_attachments_user_status_attempt",
            "user_id",
            "status",
            "cleanup_last_attempt_at",
        ),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    user_id = Column(String(36), nullable=False, index=True)
    space_key = Column(String(16), nullable=False, default="personal")
    note_id = Column(
        String(36),
        ForeignKey("personal_notes.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status = Column(String(20), nullable=False, default="uploading")
    storage_prefix = Column(String(255), nullable=False)
    original_key = Column(String(255), nullable=False)
    thumb_key = Column(String(255), nullable=False)
    mime_type = Column(String(40), nullable=True)
    byte_size = Column(Integer, nullable=True)
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    thumb_byte_size = Column(Integer, nullable=True)
    sha256 = Column(String(64), nullable=True)
    caption = Column(String(200), nullable=True)
    sort_order = Column(Integer, nullable=True)
    metadata_version = Column(Integer, nullable=False, default=1)
    client_request_id = Column(String(64), nullable=False)
    request_digest = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now())
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    purged_at = Column(DateTime(timezone=True), nullable=True)
    cleanup_attempts = Column(Integer, nullable=False, default=0)
    cleanup_last_attempt_at = Column(DateTime(timezone=True), nullable=True)
    cleanup_last_error = Column(String(120), nullable=True)