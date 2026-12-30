"""AC-01b persistent inflight upload cleanup evidence

Revision ID: a1b2c3d4e5f6
Revises: e4f5a6b7c8d9
Create Date: 2026-12-30
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "a1b2c3d4e5f6"
down_revision: Union[str, Sequence[str], None] = "e4f5a6b7c8d9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "personal_inflight_uploads",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("attachment_id", sa.String(length=36), nullable=False),
        sa.Column("note_id", sa.String(length=36), nullable=True),
        sa.Column("storage_prefix", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=120), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.CheckConstraint(
            "status IN ('in_flight', 'activated', 'pending_cleanup')",
            name="ck_personal_inflight_uploads_status",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "storage_prefix",
            name="uq_personal_inflight_uploads_prefix",
        ),
    )
    op.create_index(
        "ix_personal_inflight_uploads_user_id",
        "personal_inflight_uploads",
        ["user_id"],
    )
    op.create_index(
        "ix_personal_inflight_uploads_attachment_id",
        "personal_inflight_uploads",
        ["attachment_id"],
    )
    op.create_index(
        "ix_personal_inflight_uploads_note_id",
        "personal_inflight_uploads",
        ["note_id"],
    )
    op.create_index(
        "ix_personal_inflight_uploads_user_status",
        "personal_inflight_uploads",
        ["user_id", "status"],
    )
    op.create_index(
        "ix_personal_inflight_uploads_lease",
        "personal_inflight_uploads",
        ["status", "lease_expires_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_personal_inflight_uploads_lease", table_name="personal_inflight_uploads")
    op.drop_index("ix_personal_inflight_uploads_user_status", table_name="personal_inflight_uploads")
    op.drop_index("ix_personal_inflight_uploads_note_id", table_name="personal_inflight_uploads")
    op.drop_index("ix_personal_inflight_uploads_attachment_id", table_name="personal_inflight_uploads")
    op.drop_index("ix_personal_inflight_uploads_user_id", table_name="personal_inflight_uploads")
    op.drop_table("personal_inflight_uploads")
