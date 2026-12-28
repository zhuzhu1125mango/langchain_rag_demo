"""P1-01 个人随笔模型（个人空间，独立于工程项目空间）。

- 个人随笔、不可变修订、标签索引与写请求幂等记录；
- 所有业务查询必须同时带 user_id 与 space_key='personal'；
- 修订平时只追加（不可原地覆盖）；用户主动彻底删除或清理任务可清除全部敏感字段，
  只保留不可逆删除墓碑；
- 不存附件，不写入向量库/通用 Trace。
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
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from src.database import Base

JSONType = JSON().with_variant(JSONB(astext_type=Text()), "postgresql")


def _uuid_str() -> str:
    return str(uuid.uuid4())


class PersonalNote(Base):
    """个人随笔主记录（当前指向一个不可变修订）。"""

    __tablename__ = "personal_notes"
    __table_args__ = (
        CheckConstraint("space_key = 'personal'", name="ck_personal_notes_space_personal"),
        CheckConstraint(
            "delete_state IN ('active', 'pending_cleanup', 'deleted')",
            name="ck_personal_notes_delete_state",
        ),
        Index(
            "ix_personal_notes_user_state_time",
            "user_id",
            "delete_state",
            "current_event_time",
        ),
        Index("ix_personal_notes_user_space", "user_id", "space_key"),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    user_id = Column(String(36), nullable=False, index=True)
    space_key = Column(String(16), nullable=False, default="personal")
    current_revision = Column(Integer, nullable=False, default=1)
    # 当前修订的事件时间/时区镜像，用于时间线排序与范围过滤；事实来源仍是修订表
    current_event_time = Column(DateTime(timezone=True), nullable=False)
    current_timezone = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now())
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    purged_at = Column(DateTime(timezone=True), nullable=True)
    delete_state = Column(String(16), nullable=False, default="active")
    cleanup_attempts = Column(Integer, nullable=False, default=0)
    # 待清理任务闭环：最近一次失败尝试时间与不含正文的失败类别（用于重试退避与可见诊断）
    cleanup_last_attempt_at = Column(DateTime(timezone=True), nullable=True)
    cleanup_last_error = Column(String(120), nullable=True)
    create_request_id = Column(String(64), nullable=True)


class PersonalNoteRevision(Base):
    """个人随笔修订（不可变：只插入；彻底删除/清理/注销可清除）。"""

    __tablename__ = "personal_note_revisions"
    __table_args__ = (
        UniqueConstraint(
            "note_id",
            "version",
            name="uq_personal_note_revisions_note_version",
        ),
        Index(
            "ix_personal_note_revisions_user_note",
            "user_id",
            "note_id",
        ),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    note_id = Column(
        String(36),
        ForeignKey("personal_notes.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(String(36), nullable=False, index=True)
    version = Column(Integer, nullable=False)
    parent_version = Column(Integer, nullable=True)
    title = Column(String(200), nullable=True)
    body = Column(Text, nullable=False)
    event_time = Column(DateTime(timezone=True), nullable=False)
    timezone = Column(String(64), nullable=False)
    tags = Column(JSONType, nullable=False, default=list)
    source = Column(String(16), nullable=False, default="create")
    client_request_id = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class PersonalTag(Base):
    """个人标签查询索引（当前有效修订的规范化标签，可由修订重建）。"""

    __tablename__ = "personal_tags"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "tag_normalized",
            "note_id",
            name="uq_personal_tags_user_tag_note",
        ),
        Index("ix_personal_tags_user_tag", "user_id", "tag_normalized"),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    user_id = Column(String(36), nullable=False, index=True)
    tag_normalized = Column(String(64), nullable=False)
    note_id = Column(
        String(36),
        ForeignKey("personal_notes.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    revision_version = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class PersonalNoteIdempotency(Base):
    """写请求幂等记录：键覆盖 user + client_request_id，摘要覆盖操作/目标/请求内容。

    只保存去重凭据与最小结果索引（操作、目标/随笔 ID、修订号、状态码、错误码）；
    绝不持久化响应正文、标题、标签等敏感内容。活动记录重放时按当前权限与指定修订
    从主表重建响应；删除后旧请求既不返回正文也不重新创建记录。
    """

    __tablename__ = "personal_note_idempotency"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "client_request_id",
            name="uq_personal_note_idempotency_user_request",
        ),
        Index("ix_personal_note_idempotency_user", "user_id"),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    user_id = Column(String(36), nullable=False)
    client_request_id = Column(String(64), nullable=False)
    operation = Column(String(16), nullable=False)
    target_id = Column(String(36), nullable=False)
    request_digest = Column(String(64), nullable=False)
    status_code = Column(Integer, nullable=False)
    note_id = Column(String(36), nullable=True, index=True)
    revision_version = Column(Integer, nullable=True)
    error_code = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
