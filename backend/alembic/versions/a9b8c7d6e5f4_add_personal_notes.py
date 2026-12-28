"""add personal_notes / personal_note_revisions / personal_tags / personal_note_idempotency (P1-01)

个人随笔数据模型：不可变修订、标签索引、写请求幂等记录与软删除/彻底删除状态。
仅用于个人空间，不关联工程知识库/向量库。

Revision ID: a9b8c7d6e5f4
Revises: f3a4b5c6d7e8
Create Date: 2026-12-28
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "a9b8c7d6e5f4"
down_revision: Union[str, Sequence[str], None] = "f3a4b5c6d7e8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _json_type():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "personal_notes",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("space_key", sa.String(length=16), nullable=False),
        sa.Column("current_revision", sa.Integer(), nullable=False),
        sa.Column("current_event_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("current_timezone", sa.String(length=64), nullable=False),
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
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delete_state", sa.String(length=16), nullable=False),
        sa.Column("cleanup_attempts", sa.Integer(), nullable=False),
        sa.Column("create_request_id", sa.String(length=64), nullable=True),
        sa.CheckConstraint("space_key = 'personal'", name="ck_personal_notes_space_personal"),
        sa.CheckConstraint(
            "delete_state IN ('active', 'pending_cleanup', 'deleted')",
            name="ck_personal_notes_delete_state",
        ),
    )
    op.create_index("ix_personal_notes_user_id", "personal_notes", ["user_id"])
    op.create_index(
        "ix_personal_notes_user_state_time",
        "personal_notes",
        ["user_id", "delete_state", "current_event_time"],
    )
    op.create_index(
        "ix_personal_notes_user_space", "personal_notes", ["user_id", "space_key"]
    )

    op.create_table(
        "personal_note_revisions",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column(
            "note_id",
            sa.String(length=36),
            sa.ForeignKey("personal_notes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("parent_version", sa.Integer(), nullable=True),
        sa.Column("title", sa.String(length=200), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("event_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("tags", _json_type(), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("client_request_id", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
        sa.UniqueConstraint(
            "note_id",
            "version",
            name="uq_personal_note_revisions_note_version",
        ),
    )
    op.create_index(
        "ix_personal_note_revisions_note_id",
        "personal_note_revisions",
        ["note_id"],
    )
    op.create_index(
        "ix_personal_note_revisions_user_id",
        "personal_note_revisions",
        ["user_id"],
    )
    op.create_index(
        "ix_personal_note_revisions_user_note",
        "personal_note_revisions",
        ["user_id", "note_id"],
    )

    op.create_table(
        "personal_tags",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("tag_normalized", sa.String(length=64), nullable=False),
        sa.Column(
            "note_id",
            sa.String(length=36),
            sa.ForeignKey("personal_notes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("revision_version", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
        sa.UniqueConstraint(
            "user_id",
            "tag_normalized",
            "note_id",
            name="uq_personal_tags_user_tag_note",
        ),
    )
    op.create_index("ix_personal_tags_user_id", "personal_tags", ["user_id"])
    op.create_index("ix_personal_tags_note_id", "personal_tags", ["note_id"])
    op.create_index(
        "ix_personal_tags_user_tag",
        "personal_tags",
        ["user_id", "tag_normalized"],
    )

    op.create_table(
        "personal_note_idempotency",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("client_request_id", sa.String(length=64), nullable=False),
        sa.Column("operation", sa.String(length=16), nullable=False),
        sa.Column("target_id", sa.String(length=36), nullable=False),
        sa.Column("request_digest", sa.String(length=64), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("response_body", _json_type(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
        sa.UniqueConstraint(
            "user_id",
            "client_request_id",
            name="uq_personal_note_idempotency_user_request",
        ),
    )
    op.create_index(
        "ix_personal_note_idempotency_user",
        "personal_note_idempotency",
        ["user_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_personal_note_idempotency_user", table_name="personal_note_idempotency"
    )
    op.drop_table("personal_note_idempotency")

    op.drop_index("ix_personal_tags_user_tag", table_name="personal_tags")
    op.drop_index("ix_personal_tags_note_id", table_name="personal_tags")
    op.drop_index("ix_personal_tags_user_id", table_name="personal_tags")
    op.drop_table("personal_tags")

    op.drop_index(
        "ix_personal_note_revisions_user_note", table_name="personal_note_revisions"
    )
    op.drop_index(
        "ix_personal_note_revisions_user_id", table_name="personal_note_revisions"
    )
    op.drop_index(
        "ix_personal_note_revisions_note_id", table_name="personal_note_revisions"
    )
    op.drop_table("personal_note_revisions")

    op.drop_index("ix_personal_notes_user_space", table_name="personal_notes")
    op.drop_index("ix_personal_notes_user_state_time", table_name="personal_notes")
    op.drop_index("ix_personal_notes_user_id", table_name="personal_notes")
    op.drop_table("personal_notes")
