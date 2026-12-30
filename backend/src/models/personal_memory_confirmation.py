"""P2a-02 候选事实、本人确认、纠正版本与幂等记录模型。

边界（与 docs/design/v2.0-personal-writing-execution-plan.md §3.2 对齐）：

- ``personal_memory_candidates`` 永远以 ``candidate`` 状态新建，只能经本人确认
  后生成 ``personal_memory_items``；候选不直接进入生成输入；
- ``personal_memory_items`` 只有本人明确确认才创建，``current_version`` 指向
  当前不可变版本；
- ``personal_memory_item_versions`` 只追加（纠正产生新版本，旧版本保留审计）；
- 所有业务表均带 ``user_id`` + ``space_key='personal'`` 隔离；
- 来源引用复用 P2a-01 的 ``personal_source_links``（relation='candidate_from' /
  target_type='memory_candidate'|'memory_item_version'），本模块不复制正文。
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
    Text,
    UniqueConstraint,
)
from sqlalchemy.sql import func

from src.database import Base


def _uuid_str() -> str:
    return str(uuid.uuid4())


CANDIDATE_TYPES = ("fact", "preference", "goal", "decision", "event")
CANDIDATE_STATUSES = ("candidate", "confirmed", "rejected", "expired", "withdrawn", "superseded")
ITEM_STATUSES = ("active", "paused", "withdrawn", "superseded")
CONFIRMATION_SOURCES = ("candidate_confirm", "user_correct", "user_stated")


class PersonalMemoryCandidate(Base):
    """候选事实/偏好/目标/决定/事件：未确认前不得用于生成或展示为已确认事实。"""

    __tablename__ = "personal_memory_candidates"
    __table_args__ = (
        CheckConstraint("space_key = 'personal'", name="ck_pmc_space_personal"),
        CheckConstraint(
            "candidate_type IN ('fact','preference','goal','decision','event')",
            name="ck_pmc_candidate_type",
        ),
        CheckConstraint(
            "status IN ('candidate','confirmed','rejected','expired','withdrawn','superseded')",
            name="ck_pmc_status",
        ),
        UniqueConstraint(
            "user_id", "client_request_id",
            name="uq_pmc_user_request",
        ),
        Index("ix_pmc_user_status_created", "user_id", "status", "created_at"),
        Index("ix_pmc_user_space", "user_id", "space_key"),
        Index("ix_pmc_source_snapshot", "source_snapshot_id"),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    user_id = Column(String(36), nullable=False, index=True)
    space_key = Column(String(16), nullable=False, default="personal")
    candidate_type = Column(String(16), nullable=False)
    statement = Column(Text, nullable=False)
    # 事情发生时间（与有效期、确认时间分开保存）
    event_time = Column(DateTime(timezone=True), nullable=True)
    valid_from = Column(DateTime(timezone=True), nullable=True)
    valid_to = Column(DateTime(timezone=True), nullable=True)
    status = Column(String(16), nullable=False, default="candidate")
    source_snapshot_id = Column(
        String(36),
        ForeignKey("personal_material_snapshots.id", ondelete="SET NULL"),
        nullable=True,
    )
    extraction_batch_id = Column(String(36), nullable=True)
    client_request_id = Column(String(64), nullable=False)
    request_digest = Column(String(64), nullable=False)
    # 确认后回填生成的记忆条目，便于候选/条目双向审计
    confirmed_item_id = Column(String(36), nullable=True)
    reject_reason = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class PersonalMemoryItem(Base):
    """本人确认后的记忆条目；状态机 active ↔ paused，active/paused → withdrawn。"""

    __tablename__ = "personal_memory_items"
    __table_args__ = (
        CheckConstraint("space_key = 'personal'", name="ck_pmi_space_personal"),
        CheckConstraint(
            "kind IN ('fact','preference','goal','decision','event')",
            name="ck_pmi_kind",
        ),
        CheckConstraint(
            "status IN ('active','paused','withdrawn','superseded')",
            name="ck_pmi_status",
        ),
        Index("ix_pmi_user_status_updated", "user_id", "status", "updated_at"),
        Index("ix_pmi_user_space", "user_id", "space_key"),
        Index("ix_pmi_source_candidate", "source_candidate_id"),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    user_id = Column(String(36), nullable=False, index=True)
    space_key = Column(String(16), nullable=False, default="personal")
    current_version = Column(Integer, nullable=False, default=1)
    kind = Column(String(16), nullable=False)
    status = Column(String(16), nullable=False, default="active")
    source_candidate_id = Column(String(36), nullable=True)
    confirmed_at = Column(DateTime(timezone=True), nullable=False)
    withdrawn_at = Column(DateTime(timezone=True), nullable=True)
    confirm_request_id = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class PersonalMemoryItemVersion(Base):
    """记忆条目不可变版本：纠正只追加新版本，旧版本保留可审计。"""

    __tablename__ = "personal_memory_item_versions"
    __table_args__ = (
        UniqueConstraint("item_id", "version", name="uq_pmiv_item_version"),
        Index("ix_pmiv_user_item_version", "user_id", "item_id", "version"),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    item_id = Column(
        String(36),
        ForeignKey("personal_memory_items.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(String(36), nullable=False, index=True)
    version = Column(Integer, nullable=False)
    parent_version = Column(Integer, nullable=True)
    statement = Column(Text, nullable=False)
    event_time = Column(DateTime(timezone=True), nullable=True)
    valid_from = Column(DateTime(timezone=True), nullable=True)
    valid_to = Column(DateTime(timezone=True), nullable=True)
    # candidate_confirm=候选确认（可带确认时纠正）；user_correct=事后 PATCH 纠正；
    # user_stated=用户手写、无原文证据（必须显式标记，不冒充来源引用）
    confirmation_source = Column(String(24), nullable=False)
    change_request_id = Column(String(64), nullable=True)
    superseded_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class PersonalMemoryStatusTransition(Base):
    """记忆条目状态转换历史（P1-4）：独立于不可变内容版本，记录每次
    pause/resume/withdraw 的生效时间，供 as_of 历史时点重建。

    历史视图只用于审计回看，不能授予当前生成资格。
    """

    __tablename__ = "personal_memory_status_transitions"
    __table_args__ = (
        CheckConstraint(
            "action IN ('pause','resume','withdraw')",
            name="ck_pmst_action",
        ),
        Index("ix_pmst_user_item_effective", "user_id", "item_id", "effective_at"),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    user_id = Column(String(36), nullable=False, index=True)
    item_id = Column(
        String(36),
        ForeignKey("personal_memory_items.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    action = Column(String(16), nullable=False)
    from_status = Column(String(16), nullable=True)
    to_status = Column(String(16), nullable=False)
    effective_at = Column(DateTime(timezone=True), nullable=False)
    request_id = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class PersonalMemoryIdempotency(Base):
    """记忆写操作幂等记录：键覆盖 user + client_request_id，摘要覆盖操作/目标/请求。

    只存去重凭据与最小结果索引（操作、目标 ID、状态码、错误码），不存响应正文，
    避免把陈述正文复制进幂等表。
    """

    __tablename__ = "personal_memory_idempotency"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "client_request_id",
            name="uq_pmid_user_request",
        ),
        Index("ix_pmid_user", "user_id"),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    user_id = Column(String(36), nullable=False)
    client_request_id = Column(String(64), nullable=False)
    operation = Column(String(32), nullable=False)
    target_id = Column(String(36), nullable=False)
    request_digest = Column(String(64), nullable=False)
    status_code = Column(Integer, nullable=False)
    error_code = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
