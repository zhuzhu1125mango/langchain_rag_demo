"""P1-04 personal note image attachments (private objects, placeholder activation, cleanup)

Revision ID: d3e4f5a6b7c8
Revises: b1c2d3e4f5a6
Create Date: 2026-12-30
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "d3e4f5a6b7c8"
down_revision: Union[str, Sequence[str], None] = "c2d3e4f5a6b7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "personal_note_attachments",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("space_key", sa.String(length=16), nullable=False),
        sa.Column("note_id", sa.String(length=36), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("storage_prefix", sa.String(length=255), nullable=False),
        sa.Column("original_key", sa.String(length=255), nullable=False),
        sa.Column("thumb_key", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=40), nullable=True),
        sa.Column("byte_size", sa.Integer(), nullable=True),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("thumb_byte_size", sa.Integer(), nullable=True),
        sa.Column("sha256", sa.String(length=64), nullable=True),
        sa.Column("caption", sa.String(length=200), nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=True),
        sa.Column("metadata_version", sa.Integer(), nullable=False),
        sa.Column("client_request_id", sa.String(length=64), nullable=False),
        sa.Column("request_digest", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cleanup_attempts", sa.Integer(), nullable=False),
        sa.Column("cleanup_last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cleanup_last_error", sa.String(length=120), nullable=True),
        sa.CheckConstraint("space_key = 'personal'", name="ck_personal_note_attachments_space_personal"),
        sa.CheckConstraint(
            "status IN ('uploading', 'active', 'pending_cleanup', 'deleted')",
            name="ck_personal_note_attachments_status",
        ),
        sa.ForeignKeyConstraint(["note_id"], ["personal_notes.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id",
            "client_request_id",
            name="uq_personal_note_attachments_user_request",
        ),
    )
    op.create_index(
        "ix_personal_note_attachments_user_id",
        "personal_note_attachments",
        ["user_id"],
    )
    op.create_index(
        "ix_personal_note_attachments_note_id",
        "personal_note_attachments",
        ["note_id"],
    )
    op.create_index(
        "ix_personal_note_attachments_user_note_status",
        "personal_note_attachments",
        ["user_id", "note_id", "status"],
    )
    op.create_index(
        "ix_personal_note_attachments_user_status_attempt",
        "personal_note_attachments",
        ["user_id", "status", "cleanup_last_attempt_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_personal_note_attachments_user_status_attempt", table_name="personal_note_attachments")
    op.drop_index("ix_personal_note_attachments_user_note_status", table_name="personal_note_attachments")
    op.drop_index("ix_personal_note_attachments_note_id", table_name="personal_note_attachments")
    op.drop_index("ix_personal_note_attachments_user_id", table_name="personal_note_attachments")
    op.drop_table("personal_note_attachments")