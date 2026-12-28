"""personal notes privacy remediation (P1): minimal idempotency index + cleanup status

- personal_note_idempotency 增加 note_id / revision_version / error_code，删除 response_body，
  并迁移历史行：从旧响应提取最小索引后清除全部历史敏感响应（正文/标题/标签/回答）；
- personal_notes 增加 cleanup_last_attempt_at / cleanup_last_error，支撑持久化清理重试与可见状态。

Revision ID: b1c2d3e4f5a6
Revises: a9b8c7d6e5f4
Create Date: 2026-12-28
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "b1c2d3e4f5a6"
down_revision: Union[str, Sequence[str], None] = "a9b8c7d6e5f4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _json_type():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.add_column(
        "personal_notes",
        sa.Column("cleanup_last_attempt_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "personal_notes",
        sa.Column("cleanup_last_error", sa.String(length=120), nullable=True),
    )

    op.add_column(
        "personal_note_idempotency",
        sa.Column("note_id", sa.String(length=36), nullable=True),
    )
    op.add_column(
        "personal_note_idempotency",
        sa.Column("revision_version", sa.Integer(), nullable=True),
    )
    op.add_column(
        "personal_note_idempotency",
        sa.Column("error_code", sa.String(length=64), nullable=True),
    )
    op.create_index(
        "ix_personal_note_idempotency_note_id",
        "personal_note_idempotency",
        ["note_id"],
    )

    # 历史幂等记录只回填最小去重索引，随后整列删除（不在新表结构保留响应正文）。
    bind = op.get_bind()
    dialect = bind.dialect.name if bind is not None else "postgresql"
    if dialect == "postgresql":
        op.execute(
            sa.text(
                """
                UPDATE personal_note_idempotency
                SET note_id = COALESCE(
                        NULLIF(response_body->'note'->>'id', ''),
                        NULLIF(response_body->>'note_id', ''),
                        CASE WHEN target_id <> 'new' THEN target_id ELSE NULL END
                    ),
                    revision_version = COALESCE(
                        NULLIF(response_body->'revision'->>'version', '')::int,
                        NULLIF(response_body->>'current_version', '')::int
                    ),
                    error_code = COALESCE(
                        NULLIF(response_body->>'code', ''),
                        NULLIF(response_body->>'error_code', '')
                    )
                """
            )
        )
    elif dialect == "sqlite":
        # 仅用于本地 SQLite 迁移演练：按同一规则提取索引，再删除旧响应列。
        op.execute(
            sa.text(
                """
                UPDATE personal_note_idempotency
                SET note_id = COALESCE(
                        NULLIF(json_extract(response_body, '$.note.id'), ''),
                        NULLIF(json_extract(response_body, '$.note_id'), ''),
                        CASE WHEN target_id <> 'new' THEN target_id ELSE NULL END
                    ),
                    revision_version = COALESCE(
                        CAST(json_extract(response_body, '$.revision.version') AS INTEGER),
                        CAST(json_extract(response_body, '$.current_version') AS INTEGER)
                    ),
                    error_code = COALESCE(
                        NULLIF(json_extract(response_body, '$.code'), ''),
                        NULLIF(json_extract(response_body, '$.error_code'), '')
                    )
                """
            )
        )
    op.drop_column("personal_note_idempotency", "response_body")


def downgrade() -> None:
    # 敏感响应已被清除，降级不回填历史内容（仅恢复空列以兼容旧结构）。
    op.add_column(
        "personal_note_idempotency",
        sa.Column("response_body", _json_type(), nullable=True),
    )
    op.drop_index(
        "ix_personal_note_idempotency_note_id", table_name="personal_note_idempotency"
    )
    op.drop_column("personal_note_idempotency", "error_code")
    op.drop_column("personal_note_idempotency", "revision_version")
    op.drop_column("personal_note_idempotency", "note_id")
    op.drop_column("personal_notes", "cleanup_last_error")
    op.drop_column("personal_notes", "cleanup_last_attempt_at")
