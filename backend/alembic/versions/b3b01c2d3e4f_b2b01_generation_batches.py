"""B2b-01 generation batch lifecycle columns and active-batch unique index

Revision ID: b3b01c2d3e4f
Revises: b2a2c3d4e5f6
Create Date: 2026-12-31

- personal_writing_generation_batches: 扩展 cancelled 状态、进度/审计/计数/取消字段；
- 同一作品仅允许一个 pending/running 批次（部分唯一索引，PG/SQLite 均生效）。
- 只存安全摘要与数值，不存提示词、生成正文、quote 或 SQL 参数。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "b3b01c2d3e4f"
down_revision: Union[str, Sequence[str], None] = "b2a2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_STATUS_CHECK_OLD = (
    "status IN ('pending', 'running', 'succeeded', 'failed', 'invalidated')"
)
_STATUS_CHECK_NEW = (
    "status IN ('pending', 'running', 'succeeded', 'failed', "
    "'invalidated', 'cancelled')"
)
_ACTIVE_WHERE = "status IN ('pending', 'running')"


def _json_type():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    with op.batch_alter_table("personal_writing_generation_batches") as batch_op:
        batch_op.drop_constraint("ck_pw_batches_status", type_="check")
        batch_op.create_check_constraint("ck_pw_batches_status", _STATUS_CHECK_NEW)

        batch_op.add_column(sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("error_message", sa.String(length=500), nullable=True))
        batch_op.add_column(sa.Column("progress", _json_type(), nullable=True))
        batch_op.add_column(
            sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0")
        )
        batch_op.add_column(
            sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(sa.Column("timeout_ms", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("prompt_tokens", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("completion_tokens", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("total_tokens", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column("estimated_cost_micros", sa.BigInteger(), nullable=True)
        )
        batch_op.add_column(sa.Column("cancel_request_id", sa.String(length=64), nullable=True))
        batch_op.add_column(
            sa.Column("cancel_requested_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column("cancel_reason_code", sa.String(length=64), nullable=True)
        )

        batch_op.create_index(
            "uq_pw_batches_one_active_per_writing",
            ["writing_id"],
            unique=True,
            sqlite_where=sa.text(_ACTIVE_WHERE),
            postgresql_where=sa.text(_ACTIVE_WHERE),
        )
        batch_op.create_index(
            "uq_pw_batches_cancel_request",
            ["user_id", "cancel_request_id"],
            unique=True,
            sqlite_where=sa.text("cancel_request_id IS NOT NULL"),
            postgresql_where=sa.text("cancel_request_id IS NOT NULL"),
        )


def downgrade() -> None:
    with op.batch_alter_table("personal_writing_generation_batches") as batch_op:
        batch_op.drop_index("uq_pw_batches_cancel_request")
        batch_op.drop_index("uq_pw_batches_one_active_per_writing")

        batch_op.drop_column("cancel_reason_code")
        batch_op.drop_column("cancelled_at")
        batch_op.drop_column("cancel_requested_at")
        batch_op.drop_column("cancel_request_id")
        batch_op.drop_column("estimated_cost_micros")
        batch_op.drop_column("total_tokens")
        batch_op.drop_column("completion_tokens")
        batch_op.drop_column("prompt_tokens")
        batch_op.drop_column("timeout_ms")
        batch_op.drop_column("last_attempt_at")
        batch_op.drop_column("attempt_count")
        batch_op.drop_column("progress")
        batch_op.drop_column("error_message")
        batch_op.drop_column("updated_at")

        batch_op.drop_constraint("ck_pw_batches_status", type_="check")
        batch_op.create_check_constraint("ck_pw_batches_status", _STATUS_CHECK_OLD)
