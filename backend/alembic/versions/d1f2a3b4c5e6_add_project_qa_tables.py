"""add project_qa_conversations / project_qa_turns (M2-04)

带引用追问的会话与轮次表：
- project_qa_conversations 固定 user_id + project_id + snapshot_id 作用域与
  已清洗的脱敏证据（JSON）；按用户隔离查询；
- project_qa_turns 记录同一会话内的有序轮次、安全答案、被接受/拒绝的引用 ID、
  引用元数据与 trace_id；唯一约束保证 (conversation_id, sequence) 不重复。

Revision ID: d1f2a3b4c5e6
Revises: c9d0e1f2a3b4
Create Date: 2026-12-26
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "d1f2a3b4c5e6"
down_revision: Union[str, Sequence[str], None] = "c9d0e1f2a3b4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _json_type():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "project_qa_conversations",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("project_id", sa.String(length=120), nullable=False),
        sa.Column("snapshot_id", sa.String(length=120), nullable=False),
        sa.Column("report_id", sa.String(length=120), nullable=True),
        sa.Column("evidence", _json_type(), nullable=False),
        sa.Column("model_id", sa.String(length=128), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_project_qa_conversations_user_id",
        "project_qa_conversations",
        ["user_id"],
    )
    op.create_index(
        "ix_project_qa_conversations_scope",
        "project_qa_conversations",
        ["user_id", "project_id", "snapshot_id"],
    )

    op.create_table(
        "project_qa_turns",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column(
            "conversation_id",
            sa.String(length=36),
            sa.ForeignKey(
                "project_qa_conversations.id",
                name="fk_project_qa_turns_conversation_id",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("evidence_ids", _json_type(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("answer", sa.Text(), nullable=False),
        sa.Column("accepted", sa.Boolean(), nullable=False),
        sa.Column("action", sa.String(length=96), nullable=False),
        sa.Column("cited_ids", _json_type(), nullable=False),
        sa.Column("rejected_ids", _json_type(), nullable=False),
        sa.Column("citations", _json_type(), nullable=False),
        sa.Column("missing_evidence_hint", sa.Boolean(), nullable=False),
        sa.Column("model_id", sa.String(length=128), nullable=True),
        sa.Column("trace_id", sa.String(length=36), nullable=True),
        sa.Column("reason", sa.String(length=96), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
        sa.UniqueConstraint(
            "conversation_id",
            "sequence",
            name="uq_project_qa_turns_conversation_sequence",
        ),
    )
    op.create_index(
        "ix_project_qa_turns_conversation_id",
        "project_qa_turns",
        ["conversation_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_project_qa_turns_conversation_id", table_name="project_qa_turns")
    op.drop_table("project_qa_turns")
    op.drop_index(
        "ix_project_qa_conversations_scope", table_name="project_qa_conversations"
    )
    op.drop_index(
        "ix_project_qa_conversations_user_id", table_name="project_qa_conversations"
    )
    op.drop_table("project_qa_conversations")
