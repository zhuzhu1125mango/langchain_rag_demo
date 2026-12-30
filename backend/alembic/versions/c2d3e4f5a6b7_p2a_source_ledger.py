"""P2a-01 personal source ledger (snapshots, paragraph refs, source links)

Revision ID: c2d3e4f5a6b7
Revises: b1c2d3e4f5a6
Create Date: 2026-12-30
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "c2d3e4f5a6b7"
down_revision: Union[str, Sequence[str], None] = "b1c2d3e4f5a6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _json_type():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "personal_material_snapshots",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("space_key", sa.String(length=16), nullable=False),
        sa.Column("purpose", sa.String(length=32), nullable=False),
        sa.Column("selection_mode", sa.String(length=16), nullable=False),
        sa.Column("selection_spec", _json_type(), nullable=False),
        sa.Column("selection_sha256", sa.String(length=64), nullable=False),
        sa.Column("snapshot_sha256", sa.String(length=64), nullable=False),
        sa.Column("item_count", sa.Integer(), nullable=False),
        sa.Column("client_request_id", sa.String(length=64), nullable=False),
        sa.Column("request_digest", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.Column("invalidated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("invalid_reason", sa.String(length=64), nullable=True),
        sa.CheckConstraint("space_key = 'personal'", name="ck_pm_snapshots_space_personal"),
        sa.CheckConstraint("item_count >= 0", name="ck_pm_snapshots_item_count"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "client_request_id", name="uq_pm_snapshots_user_request"),
    )
    op.create_index("ix_pm_snapshots_user_created", "personal_material_snapshots", ["user_id", "created_at"])
    op.create_index("ix_pm_snapshots_user_space", "personal_material_snapshots", ["user_id", "space_key"])
    op.create_index("ix_personal_material_snapshots_user_id", "personal_material_snapshots", ["user_id"])

    op.create_table(
        "personal_material_snapshot_items",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("snapshot_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("item_index", sa.Integer(), nullable=False),
        sa.Column("note_id", sa.String(length=36), nullable=False),
        sa.Column("note_version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.ForeignKeyConstraint(["snapshot_id"], ["personal_material_snapshots.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("snapshot_id", "item_index", name="uq_pm_snapshot_items_snapshot_index"),
        sa.UniqueConstraint("snapshot_id", "note_id", "note_version", name="uq_pm_snapshot_items_snapshot_note_version"),
    )
    op.create_index("ix_personal_material_snapshot_items_snapshot_id", "personal_material_snapshot_items", ["snapshot_id"])
    op.create_index("ix_personal_material_snapshot_items_snapshot", "personal_material_snapshot_items", ["snapshot_id"])
    op.create_index("ix_pm_snapshot_items_note", "personal_material_snapshot_items", ["note_id", "note_version"])

    op.create_table(
        "personal_material_snapshot_paragraphs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("snapshot_item_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("paragraph_id", sa.String(length=36), nullable=False),
        sa.Column("paragraph_index", sa.Integer(), nullable=False),
        sa.Column("char_start", sa.Integer(), nullable=False),
        sa.Column("char_end", sa.Integer(), nullable=False),
        sa.Column("quote_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.ForeignKeyConstraint(["snapshot_item_id"], ["personal_material_snapshot_items.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("snapshot_item_id", "paragraph_index", name="uq_pm_snapshot_paragraphs_item_index"),
        sa.UniqueConstraint("snapshot_item_id", "paragraph_id", name="uq_pm_snapshot_paragraphs_item_paragraph_id"),
    )
    op.create_index("ix_personal_material_snapshot_paragraphs_snapshot_item_id", "personal_material_snapshot_paragraphs", ["snapshot_item_id"])
    op.create_index("ix_pm_snapshot_paragraphs_item", "personal_material_snapshot_paragraphs", ["snapshot_item_id"])

    op.create_table(
        "personal_source_links",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("space_key", sa.String(length=16), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=False),
        sa.Column("target_id", sa.String(length=36), nullable=False),
        sa.Column("target_version", sa.Integer(), nullable=True),
        sa.Column("target_ordinal", sa.Integer(), nullable=True),
        sa.Column("source_note_id", sa.String(length=36), nullable=False),
        sa.Column("source_note_version", sa.Integer(), nullable=False),
        sa.Column("source_char_start", sa.Integer(), nullable=False),
        sa.Column("source_char_end", sa.Integer(), nullable=False),
        sa.Column("quote_hash", sa.String(length=64), nullable=False),
        sa.Column("snapshot_id", sa.String(length=36), nullable=True),
        sa.Column("relation", sa.String(length=24), nullable=False),
        sa.Column("origin", sa.String(length=16), nullable=False),
        sa.Column("batch_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
        sa.CheckConstraint(
            "target_type IN ('writing_version', 'memory_candidate', 'memory_item_version')",
            name="ck_personal_source_links_target_type",
        ),
        sa.CheckConstraint(
            "relation IN ('quote', 'paraphrase', 'evidence', 'candidate_from', 'suggestion')",
            name="ck_personal_source_links_relation",
        ),
        sa.CheckConstraint(
            "origin IN ('model', 'user_edit', 'rule')",
            name="ck_personal_source_links_origin",
        ),
        sa.ForeignKeyConstraint(["snapshot_id"], ["personal_material_snapshots.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_personal_source_links_user_id", "personal_source_links", ["user_id"])
    op.create_index("ix_personal_source_links_user_target", "personal_source_links", ["user_id", "target_type", "target_id"])
    op.create_index("ix_personal_source_links_snapshot", "personal_source_links", ["snapshot_id"])


def downgrade() -> None:
    op.drop_index("ix_personal_source_links_snapshot", table_name="personal_source_links")
    op.drop_index("ix_personal_source_links_user_target", table_name="personal_source_links")
    op.drop_index("ix_personal_source_links_user_id", table_name="personal_source_links")
    op.drop_table("personal_source_links")
    op.drop_index("ix_pm_snapshot_paragraphs_item", table_name="personal_material_snapshot_paragraphs")
    op.drop_index("ix_personal_material_snapshot_paragraphs_snapshot_item_id", table_name="personal_material_snapshot_paragraphs")
    op.drop_table("personal_material_snapshot_paragraphs")
    op.drop_index("ix_pm_snapshot_items_note", table_name="personal_material_snapshot_items")
    op.drop_index("ix_personal_material_snapshot_items_snapshot", table_name="personal_material_snapshot_items")
    op.drop_index("ix_personal_material_snapshot_items_snapshot_id", table_name="personal_material_snapshot_items")
    op.drop_table("personal_material_snapshot_items")
    op.drop_index("ix_personal_material_snapshots_user_id", table_name="personal_material_snapshots")
    op.drop_index("ix_pm_snapshots_user_space", table_name="personal_material_snapshots")
    op.drop_index("ix_pm_snapshots_user_created", table_name="personal_material_snapshots")
    op.drop_table("personal_material_snapshots")