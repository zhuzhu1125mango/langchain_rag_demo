"""P3a writing persistence (writings, immutable versions, outline confirmations, generation batches)

Revision ID: b2a1c2d3e4f5
Revises: e4f5a6b7c8d9
Create Date: 2026-12-30
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "b2a1c2d3e4f5"
down_revision: Union[str, Sequence[str], None] = "e4f5a6b7c8d9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _json_type():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "personal_writings",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("space_key", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("current_version", sa.Integer(), nullable=False),
        sa.Column("source_snapshot_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cleanup_attempts", sa.Integer(), nullable=False),
        sa.Column("cleanup_last_error", sa.String(length=120), nullable=True),
        sa.CheckConstraint("space_key = 'personal'", name="ck_pw_writings_space_personal"),
        sa.CheckConstraint(
            "status IN ('draft', 'ready', 'archived', 'pending_cleanup', 'deleted')",
            name="ck_pw_writings_status",
        ),
        sa.CheckConstraint("current_version >= 0", name="ck_pw_writings_current_version"),
        sa.ForeignKeyConstraint(
            ["source_snapshot_id"],
            ["personal_material_snapshots.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_personal_writings_user_id", "personal_writings", ["user_id"])
    op.create_index("ix_pw_writings_user_updated", "personal_writings", ["user_id", "updated_at"])
    op.create_index("ix_pw_writings_user_status", "personal_writings", ["user_id", "status"])
    op.create_index("ix_pw_writings_user_space", "personal_writings", ["user_id", "space_key"])

    op.create_table(
        "personal_writing_versions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("writing_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("parent_version_id", sa.String(length=36), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("variant", sa.String(length=24), nullable=False),
        sa.Column("content_json", _json_type(), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("source_snapshot_id", sa.String(length=36), nullable=True),
        sa.Column("generation_batch_id", sa.String(length=36), nullable=True),
        sa.Column("client_request_id", sa.String(length=64), nullable=True),
        sa.Column("request_digest", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.CheckConstraint(
            "kind IN ('outline', 'draft', 'final')",
            name="ck_pw_versions_kind",
        ),
        sa.CheckConstraint(
            "variant IN ('none', 'original_voice', 'literary_prose', 'manual')",
            name="ck_pw_versions_variant",
        ),
        sa.ForeignKeyConstraint(["writing_id"], ["personal_writings.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["parent_version_id"],
            ["personal_writing_versions.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["source_snapshot_id"],
            ["personal_material_snapshots.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("writing_id", "version", name="uq_pw_versions_writing_version"),
        sa.UniqueConstraint("user_id", "client_request_id", name="uq_pw_versions_user_request"),
    )
    op.create_index(
        "ix_personal_writing_versions_user_id", "personal_writing_versions", ["user_id"]
    )
    op.create_index("ix_pw_versions_writing", "personal_writing_versions", ["writing_id"])
    op.create_index(
        "ix_pw_versions_user_writing", "personal_writing_versions", ["user_id", "writing_id"]
    )
    op.create_index("ix_pw_versions_kind", "personal_writing_versions", ["writing_id", "kind"])
    op.create_index(
        "ix_personal_writing_versions_writing_id",
        "personal_writing_versions",
        ["writing_id"],
    )

    op.create_table(
        "personal_outline_confirmations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("writing_id", sa.String(length=36), nullable=False),
        sa.Column("outline_version_id", sa.String(length=36), nullable=False),
        sa.Column("outline_version", sa.Integer(), nullable=False),
        sa.Column("outline_sha256", sa.String(length=64), nullable=False),
        sa.Column("snapshot_id", sa.String(length=36), nullable=False),
        sa.Column("snapshot_sha256", sa.String(length=64), nullable=False),
        sa.Column("client_request_id", sa.String(length=64), nullable=True),
        sa.Column("request_digest", sa.String(length=64), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.ForeignKeyConstraint(["writing_id"], ["personal_writings.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["outline_version_id"],
            ["personal_writing_versions.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["personal_material_snapshots.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id", "client_request_id", name="uq_pw_confirmations_user_request"
        ),
    )
    op.create_index(
        "ix_personal_outline_confirmations_user_id",
        "personal_outline_confirmations",
        ["user_id"],
    )
    op.create_index(
        "ix_pw_confirmations_writing", "personal_outline_confirmations", ["writing_id"]
    )
    op.create_index(
        "ix_pw_confirmations_user_writing_time",
        "personal_outline_confirmations",
        ["user_id", "writing_id", "confirmed_at"],
    )

    op.create_table(
        "personal_writing_generation_batches",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("writing_id", sa.String(length=36), nullable=False),
        sa.Column("client_request_id", sa.String(length=64), nullable=False),
        sa.Column("request_digest", sa.String(length=64), nullable=False),
        sa.Column("snapshot_id", sa.String(length=36), nullable=False),
        sa.Column("snapshot_sha256", sa.String(length=64), nullable=False),
        sa.Column("outline_version_id", sa.String(length=36), nullable=False),
        sa.Column("outline_sha256", sa.String(length=64), nullable=False),
        sa.Column("variants", _json_type(), nullable=False),
        sa.Column("model_route_id", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed', 'invalidated')",
            name="ck_pw_batches_status",
        ),
        sa.ForeignKeyConstraint(["writing_id"], ["personal_writings.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id", "client_request_id", name="uq_pw_batches_user_request"
        ),
    )
    op.create_index(
        "ix_personal_writing_generation_batches_user_id",
        "personal_writing_generation_batches",
        ["user_id"],
    )
    op.create_index(
        "ix_pw_batches_writing_created",
        "personal_writing_generation_batches",
        ["writing_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_pw_batches_writing_created", table_name="personal_writing_generation_batches"
    )
    op.drop_index(
        "ix_personal_writing_generation_batches_user_id",
        table_name="personal_writing_generation_batches",
    )
    op.drop_table("personal_writing_generation_batches")

    op.drop_index(
        "ix_pw_confirmations_user_writing_time",
        table_name="personal_outline_confirmations",
    )
    op.drop_index(
        "ix_pw_confirmations_writing", table_name="personal_outline_confirmations"
    )
    op.drop_index(
        "ix_personal_outline_confirmations_user_id",
        table_name="personal_outline_confirmations",
    )
    op.drop_table("personal_outline_confirmations")

    op.drop_index("ix_personal_writing_versions_writing_id", table_name="personal_writing_versions")
    op.drop_index("ix_pw_versions_kind", table_name="personal_writing_versions")
    op.drop_index("ix_pw_versions_user_writing", table_name="personal_writing_versions")
    op.drop_index("ix_pw_versions_writing", table_name="personal_writing_versions")
    op.drop_index(
        "ix_personal_writing_versions_user_id", table_name="personal_writing_versions"
    )
    op.drop_table("personal_writing_versions")

    op.drop_index("ix_pw_writings_user_space", table_name="personal_writings")
    op.drop_index("ix_pw_writings_user_status", table_name="personal_writings")
    op.drop_index("ix_pw_writings_user_updated", table_name="personal_writings")
    op.drop_index("ix_personal_writings_user_id", table_name="personal_writings")
    op.drop_table("personal_writings")
