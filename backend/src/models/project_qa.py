"""项目助手带引用追问的会话与轮次模型（M2-04）。

隔离边界：
- 会话归属固定为 user_id + project_id + snapshot_id（创建时冻结）；
- 每次追问历史只读取同一 conversation_id 的轮次；
- 不复用普通聊天 Session、语义缓存或检索索引；
- user_id 沿用现有 String(64) 约定（与 Badcase/RequestTrace 一致，不新增 UUID 外键），
  账号注销与数据导出由 account_service 显式清理/包含会话与轮次；
- 表结构由 Alembic 迁移 d1f2a3b4c5e6 创建。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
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


class ProjectQaConversation(Base):
    __tablename__ = "project_qa_conversations"
    __table_args__ = (
        Index(
            "ix_project_qa_conversations_scope",
            "user_id",
            "project_id",
            "snapshot_id",
        ),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    user_id = Column(String(64), nullable=False, index=True)
    project_id = Column(String(120), nullable=False)
    snapshot_id = Column(String(120), nullable=False)
    report_id = Column(String(120), nullable=True)
    # 仅保存已白名单清洗的脱敏证据对象
    evidence = Column(JSONType, nullable=False, default=list)
    model_id = Column(String(128), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ProjectQaTurn(Base):
    __tablename__ = "project_qa_turns"
    __table_args__ = (
        UniqueConstraint(
            "conversation_id",
            "sequence",
            name="uq_project_qa_turns_conversation_sequence",
        ),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    conversation_id = Column(
        String(36),
        ForeignKey("project_qa_conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sequence = Column(Integer, nullable=False)
    question = Column(Text, nullable=False)
    evidence_ids = Column(JSONType, nullable=False, default=list)
    status = Column(String(16), nullable=False, default="unknown")
    answer = Column(Text, nullable=False, default="")
    accepted = Column(Boolean, nullable=False, default=False)
    action = Column(String(96), nullable=False, default="")
    cited_ids = Column(JSONType, nullable=False, default=list)
    rejected_ids = Column(JSONType, nullable=False, default=list)
    citations = Column(JSONType, nullable=False, default=list)
    missing_evidence_hint = Column(Boolean, nullable=False, default=False)
    model_id = Column(String(128), nullable=True)
    trace_id = Column(String(36), nullable=True)
    reason = Column(String(96), nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
