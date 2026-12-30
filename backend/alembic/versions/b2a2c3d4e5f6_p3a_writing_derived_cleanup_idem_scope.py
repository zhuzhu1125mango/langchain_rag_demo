"""P3a B2a round2: derived-content cleanup state and scoped idempotency identity

Revision ID: b2a2c3d4e5f6
Revises: b2a1c2d3e4f5
Create Date: 2026-12-30

- personal_writings: P0-1 派生摘录失效/可重试清理状态与显式保留决定；
- personal_writing_versions: P1-2 幂等身份范围列（操作/目标版本/父版本）。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "b2a2c3d4e5f6"
down_revision: Union[str, Sequence[str], None] = "b2a1c2d3e4f5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _json_type():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.add_column(
        "personal_writings",
        sa.Column(
            "derived_cleanup_status",
            sa.String(length=20),
            nullable=False,
            server_default="none",
        ),
    )
    op.add_column(
        "personal_writings",
        sa.Column(
            "derived_cleanup_attempts",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "personal_writings",
        sa.Column("derived_cleanup_last_error", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "personal_writings",
        sa.Column("derived_cleaned_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "personal_writings",
        sa.Column("preservation_decision", sa.String(length=20), nullable=True),
    )
    op.add_column(
        "personal_writings",
        sa.Column("derived_cleanup_detail", _json_type(), nullable=True),
    )

    op.add_column(
        "personal_writing_versions",
        sa.Column("operation", sa.String(length=24), nullable=True),
    )
    op.add_column(
        "personal_writing_versions",
        sa.Column("idem_target_version", sa.Integer(), nullable=True),
    )
    op.add_column(
        "personal_writing_versions",
        sa.Column("idem_parent_version_id", sa.String(length=36), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("personal_writing_versions", "idem_parent_version_id")
    op.drop_column("personal_writing_versions", "idem_target_version")
    op.drop_column("personal_writing_versions", "operation")

    op.drop_column("personal_writings", "derived_cleanup_detail")
    op.drop_column("personal_writings", "preservation_decision")
    op.drop_column("personal_writings", "derived_cleaned_at")
    op.drop_column("personal_writings", "derived_cleanup_last_error")
    op.drop_column("personal_writings", "derived_cleanup_attempts")
    op.drop_column("personal_writings", "derived_cleanup_status")
