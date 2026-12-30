"""P2a 个人记忆基础模型（来源账本、素材快照与段落引用）。

- 快照只冻结“笔记 ID + 修订版本 + 段落范围/哈希”，不保存正文副本；
- 每篇笔记在快照中只有一个 item，可包含多个有序段落子项；
- 所有查询必须同时带 user_id 与 space_key='personal'；
- 来源链接为未来文章/记忆版本提供可核验引用，不进入任何公共/项目空间。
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


class PersonalMaterialSnapshot(Base):
    """冻结的素材集合。内容不可变，只允许追加失效标记。"""

    __tablename__ = "personal_material_snapshots"
    __table_args__ = (
        CheckConstraint("space_key = 'personal'", name="ck_pm_snapshots_space_personal"),
        CheckConstraint("item_count >= 0", name="ck_pm_snapshots_item_count"),
        UniqueConstraint(
            "user_id", "client_request_id",
            name="uq_pm_snapshots_user_request",
        ),
        Index("ix_pm_snapshots_user_created", "user_id", "created_at"),
        Index("ix_pm_snapshots_user_space", "user_id", "space_key"),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    user_id = Column(String(36), nullable=False, index=True)
    space_key = Column(String(16), nullable=False, default="personal")
    purpose = Column(String(32), nullable=False)
    selection_mode = Column(String(16), nullable=False)
    selection_spec = Column(JSONType, nullable=False, default=dict)
    selection_sha256 = Column(String(64), nullable=False)
    snapshot_sha256 = Column(String(64), nullable=False)
    item_count = Column(Integer, nullable=False, default=0)
    client_request_id = Column(String(64), nullable=False)
    request_digest = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    invalidated_at = Column(DateTime(timezone=True), nullable=True)
    invalid_reason = Column(String(64), nullable=True)


class PersonalMaterialSnapshotItem(Base):
    """快照中的单篇素材（只存引用，不存标题/正文副本）。"""

    __tablename__ = "personal_material_snapshot_items"
    __table_args__ = (
        UniqueConstraint(
            "snapshot_id", "item_index",
            name="uq_pm_snapshot_items_snapshot_index",
        ),
        UniqueConstraint(
            "snapshot_id", "note_id", "note_version",
            name="uq_pm_snapshot_items_snapshot_note_version",
        ),
        Index("ix_pm_snapshot_items_snapshot", "snapshot_id"),
        Index("ix_pm_snapshot_items_note", "note_id", "note_version"),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    snapshot_id = Column(
        String(36),
        ForeignKey("personal_material_snapshots.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(String(36), nullable=False)
    item_index = Column(Integer, nullable=False)
    note_id = Column(String(36), nullable=False)
    note_version = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class PersonalMaterialSnapshotParagraph(Base):
    """快照段落引用：稳定段落 ID + 原文零基左闭右开 Unicode 码点范围。"""

    __tablename__ = "personal_material_snapshot_paragraphs"
    __table_args__ = (
        UniqueConstraint(
            "snapshot_item_id", "paragraph_index",
            name="uq_pm_snapshot_paragraphs_item_index",
        ),
        UniqueConstraint(
            "snapshot_item_id", "paragraph_id",
            name="uq_pm_snapshot_paragraphs_item_paragraph_id",
        ),
        Index("ix_pm_snapshot_paragraphs_item", "snapshot_item_id"),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    snapshot_item_id = Column(
        String(36),
        ForeignKey("personal_material_snapshot_items.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(String(36), nullable=False)
    paragraph_id = Column(String(36), nullable=False)
    paragraph_index = Column(Integer, nullable=False)
    char_start = Column(Integer, nullable=False)
    char_end = Column(Integer, nullable=False)
    quote_hash = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class PersonalSourceLink(Base):
    """来源链接账本：指向具体修订、字符范围与关系语义。

    删除来源后不删除历史链接（解析时返回 source_available=false）。
    """

    __tablename__ = "personal_source_links"
    __table_args__ = (
        CheckConstraint(
            "target_type IN ('writing_version', 'memory_candidate', 'memory_item_version')",
            name="ck_personal_source_links_target_type",
        ),
        CheckConstraint(
            "relation IN ('quote', 'paraphrase', 'evidence', 'candidate_from', 'suggestion')",
            name="ck_personal_source_links_relation",
        ),
        CheckConstraint(
            "origin IN ('model', 'user_edit', 'rule')",
            name="ck_personal_source_links_origin",
        ),
        Index("ix_personal_source_links_user_target", "user_id", "target_type", "target_id"),
        Index("ix_personal_source_links_snapshot", "snapshot_id"),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    user_id = Column(String(36), nullable=False, index=True)
    space_key = Column(String(16), nullable=False, default="personal")
    target_type = Column(String(32), nullable=False)
    target_id = Column(String(36), nullable=False)
    target_version = Column(Integer, nullable=True)
    target_ordinal = Column(Integer, nullable=True)
    source_note_id = Column(String(36), nullable=False)
    source_note_version = Column(Integer, nullable=False)
    source_char_start = Column(Integer, nullable=False)
    source_char_end = Column(Integer, nullable=False)
    quote_hash = Column(String(64), nullable=False)
    snapshot_id = Column(
        String(36),
        ForeignKey("personal_material_snapshots.id", ondelete="SET NULL"),
        nullable=True,
    )
    relation = Column(String(24), nullable=False, default="quote")
    origin = Column(String(16), nullable=False, default="rule")
    batch_id = Column(String(36), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())