"""P3a 文章与提纲持久化模型（不调用模型的保存/读回/版本/确认/批次账本）。

- 所有表均带 user_id + space_key='personal' 隔离，查询必须同时限定；
- personal_writing_versions 为不可变版本：只插入，不 UPDATE 正文（注销清理除外）；
- 提纲确认只追加审计记录，生成时只读取“最新且仍匹配当前提纲/快照”的确认；
- 生成批次表本轮只承载幂等重放与 model_unavailable 失败记录，不保存提示词/响应正文；
- 段落来源复用 personal_source_links（target_type='writing_version'）。
"""

from __future__ import annotations

import uuid

from sqlalchemy import (
    BigInteger,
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
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from src.database import Base

JSONType = JSON().with_variant(JSONB(astext_type=Text()), "postgresql")


def _uuid_str() -> str:
    return str(uuid.uuid4())


class PersonalWriting(Base):
    """写作对象：一篇文章的聚合根，current_version 指向最新版本号。"""

    __tablename__ = "personal_writings"
    __table_args__ = (
        CheckConstraint("space_key = 'personal'", name="ck_pw_writings_space_personal"),
        CheckConstraint(
            "status IN ('draft', 'ready', 'archived', 'pending_cleanup', 'deleted')",
            name="ck_pw_writings_status",
        ),
        CheckConstraint("current_version >= 0", name="ck_pw_writings_current_version"),
        Index("ix_pw_writings_user_updated", "user_id", "updated_at"),
        Index("ix_pw_writings_user_status", "user_id", "status"),
        Index("ix_pw_writings_user_space", "user_id", "space_key"),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    user_id = Column(String(36), nullable=False, index=True)
    space_key = Column(String(16), nullable=False, default="personal")
    title = Column(String(200), nullable=True)
    status = Column(String(20), nullable=False, default="draft")
    current_version = Column(Integer, nullable=False, default=0)
    source_snapshot_id = Column(
        String(36),
        ForeignKey("personal_material_snapshots.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now())
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    purged_at = Column(DateTime(timezone=True), nullable=True)
    cleanup_attempts = Column(Integer, nullable=False, default=0)
    cleanup_last_error = Column(String(120), nullable=True)
    # P0-1/A3：来源撤回/删除后自动派生内容的失效与可重试清理状态。
    # none=无失效；pending=自动稿待清理；cleaned=自动副本已清除；failed=清理失败可重试；
    # pending_decision=含用户手改，等待“清除自动副本/保留为独立稿”明确选择；preserved=用户显式保留。
    derived_cleanup_status = Column(
        String(20), nullable=False, default="none", server_default="none"
    )
    derived_cleanup_attempts = Column(
        Integer, nullable=False, default=0, server_default="0"
    )
    derived_cleanup_last_error = Column(String(120), nullable=True)
    derived_cleaned_at = Column(DateTime(timezone=True), nullable=True)
    # keep_independent=解除来源引用并保留为独立稿（读取/导出带可能含原文警示）；
    # purge_auto=已清除自动派生副本、保留用户手写段落。
    preservation_decision = Column(String(20), nullable=True)
    derived_cleanup_detail = Column(JSONType, nullable=True)


class PersonalWritingVersion(Base):
    """不可变写作版本（提纲 / 模型草稿 / 用户定稿）。

    content_json 规范化结构：
    {"title": "...", "paragraphs": [{"paragraph_id", "role", "text", ...}]}
    """

    __tablename__ = "personal_writing_versions"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('outline', 'draft', 'final')",
            name="ck_pw_versions_kind",
        ),
        CheckConstraint(
            "variant IN ('none', 'original_voice', 'literary_prose', 'manual')",
            name="ck_pw_versions_variant",
        ),
        UniqueConstraint(
            "writing_id", "version", name="uq_pw_versions_writing_version"
        ),
        UniqueConstraint(
            "user_id", "client_request_id", name="uq_pw_versions_user_request"
        ),
        Index("ix_pw_versions_writing", "writing_id"),
        Index("ix_pw_versions_user_writing", "user_id", "writing_id"),
        Index("ix_pw_versions_kind", "writing_id", "kind"),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    writing_id = Column(
        String(36),
        ForeignKey("personal_writings.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(String(36), nullable=False, index=True)
    version = Column(Integer, nullable=False)
    parent_version_id = Column(
        String(36),
        ForeignKey("personal_writing_versions.id", ondelete="SET NULL"),
        nullable=True,
    )
    kind = Column(String(16), nullable=False)
    variant = Column(String(24), nullable=False, default="none")
    content_json = Column(JSONType, nullable=False, default=dict)
    content_sha256 = Column(String(64), nullable=False)
    source_snapshot_id = Column(
        String(36),
        ForeignKey("personal_material_snapshots.id", ondelete="SET NULL"),
        nullable=True,
    )
    generation_batch_id = Column(String(36), nullable=True)
    client_request_id = Column(String(64), nullable=True)
    request_digest = Column(String(64), nullable=True)
    # P1-2：幂等身份范围（用户+操作+作品+目标版本+父版本+载荷摘要）。
    # 历史行（若有）可为空，查重时按“范围缺失即不匹配”处理，避免跨操作串结果。
    operation = Column(String(24), nullable=True)
    idem_target_version = Column(Integer, nullable=True)
    idem_parent_version_id = Column(String(36), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class PersonalOutlineConfirmation(Base):
    """提纲确认审计记录（只追加）；生成只读取最新且匹配当前提纲/快照的一条。"""

    __tablename__ = "personal_outline_confirmations"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "client_request_id", name="uq_pw_confirmations_user_request"
        ),
        Index("ix_pw_confirmations_writing", "writing_id"),
        Index(
            "ix_pw_confirmations_user_writing_time",
            "user_id",
            "writing_id",
            "confirmed_at",
        ),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    user_id = Column(String(36), nullable=False, index=True)
    writing_id = Column(
        String(36),
        ForeignKey("personal_writings.id", ondelete="CASCADE"),
        nullable=False,
    )
    outline_version_id = Column(
        String(36),
        ForeignKey("personal_writing_versions.id", ondelete="CASCADE"),
        nullable=False,
    )
    outline_version = Column(Integer, nullable=False)
    outline_sha256 = Column(String(64), nullable=False)
    snapshot_id = Column(
        String(36),
        ForeignKey("personal_material_snapshots.id", ondelete="CASCADE"),
        nullable=False,
    )
    snapshot_sha256 = Column(String(64), nullable=False)
    client_request_id = Column(String(64), nullable=True)
    request_digest = Column(String(64), nullable=True)
    confirmed_at = Column(DateTime(timezone=True), server_default=func.now())


class PersonalWritingGenerationBatch(Base):
    """生成批次账本：幂等重放、入参绑定与失败原因；不存提示词/响应正文。"""

    __tablename__ = "personal_writing_generation_batches"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed', "
            "'invalidated', 'cancelled')",
            name="ck_pw_batches_status",
        ),
        UniqueConstraint(
            "user_id", "client_request_id", name="uq_pw_batches_user_request"
        ),
        Index("ix_pw_batches_writing_created", "writing_id", "created_at"),
        # B2b-01：同一作品同时只允许一个非终态批次（PG/SQLite 均生效的部分唯一索引）。
        Index(
            "uq_pw_batches_one_active_per_writing",
            "writing_id",
            unique=True,
            sqlite_where=text("status IN ('pending', 'running')"),
            postgresql_where=text("status IN ('pending', 'running')"),
        ),
        # 取消幂等键按用户唯一（NULL 不冲突），避免同一取消键跨批次复用。
        Index(
            "uq_pw_batches_cancel_request",
            "user_id",
            "cancel_request_id",
            unique=True,
            sqlite_where=text("cancel_request_id IS NOT NULL"),
            postgresql_where=text("cancel_request_id IS NOT NULL"),
        ),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    user_id = Column(String(36), nullable=False, index=True)
    writing_id = Column(
        String(36),
        ForeignKey("personal_writings.id", ondelete="CASCADE"),
        nullable=False,
    )
    client_request_id = Column(String(64), nullable=False)
    request_digest = Column(String(64), nullable=False)
    snapshot_id = Column(String(36), nullable=False)
    snapshot_sha256 = Column(String(64), nullable=False)
    outline_version_id = Column(String(36), nullable=False)
    outline_sha256 = Column(String(64), nullable=False)
    variants = Column(JSONType, nullable=False, default=list)
    model_route_id = Column(String(64), nullable=True)
    status = Column(String(20), nullable=False, default="pending")
    error_code = Column(String(64), nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    # B2b-01 审计/可观测字段：只存安全摘要、计数与时间戳，不存提示词/正文/quote/SQL 参数。
    updated_at = Column(DateTime(timezone=True), nullable=True)
    error_message = Column(String(500), nullable=True)
    progress = Column(JSONType, nullable=True)
    attempt_count = Column(Integer, nullable=False, server_default="0", default=0)
    last_attempt_at = Column(DateTime(timezone=True), nullable=True)
    timeout_ms = Column(Integer, nullable=True)
    prompt_tokens = Column(Integer, nullable=True)
    completion_tokens = Column(Integer, nullable=True)
    total_tokens = Column(Integer, nullable=True)
    estimated_cost_micros = Column(BigInteger, nullable=True)
    cancel_request_id = Column(String(64), nullable=True)
    cancel_requested_at = Column(DateTime(timezone=True), nullable=True)
    cancelled_at = Column(DateTime(timezone=True), nullable=True)
    cancel_reason_code = Column(String(64), nullable=True)
