"""personal notes privacy remediation (P1): minimal idempotency index + cleanup status

- personal_note_idempotency 增加 note_id / revision_version / error_code，删除 response_body，
  并迁移历史行：从旧响应提取最小索引后清除全部历史敏感响应（正文/标题/标签/回答）；
- personal_notes 增加 cleanup_last_attempt_at / cleanup_last_error，支撑持久化清理重试与可见状态。

回退策略（P1-01a 复核整改）：
- 降级仅恢复**空** response_body 列（绝不恢复已清除的私人内容），并移除清理状态列；
- 降级保留 note_id / revision_version / error_code 及索引（不含任何正文的最小去重索引），
  再次升级时不会丢失创建/修改/删除/冲突请求的映射，避免「降级后重升导致幂等语义退化」；
- 升级按当前 schema 状态幂等执行（列/索引已存在则跳过；仅对仍含 response_body 的行回填）。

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

IDEMPOTENCY_INDEX = "ix_personal_note_idempotency_note_id"


def _json_type():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def _inspector(bind):
    if bind is None:
        return None
    try:
        return sa.inspect(bind)
    except Exception:  # pragma: no cover - 静态 FakeOp / 离线校验
        return None


def _has_column(inspector, table: str, column: str) -> bool:
    if inspector is None:
        return False
    try:
        return column in {col["name"] for col in inspector.get_columns(table)}
    except Exception:
        return False


def _has_index(inspector, table: str, index: str) -> bool:
    if inspector is None:
        return False
    try:
        return index in {idx["name"] for idx in inspector.get_indexes(table)}
    except Exception:
        return False


def _backfill_from_response_body(dialect: str) -> None:
    if dialect == "postgresql":
        op.execute(
            sa.text(
                """
                UPDATE personal_note_idempotency
                SET note_id = COALESCE(
                        note_id,
                        NULLIF(response_body->'note'->>'id', ''),
                        NULLIF(response_body->>'note_id', ''),
                        CASE WHEN target_id <> 'new' THEN target_id ELSE NULL END
                    ),
                    revision_version = COALESCE(
                        revision_version,
                        NULLIF(response_body->'revision'->>'version', '')::int,
                        NULLIF(response_body->>'current_version', '')::int
                    ),
                    error_code = COALESCE(
                        error_code,
                        NULLIF(response_body->>'code', ''),
                        NULLIF(response_body->>'error_code', '')
                    )
                WHERE response_body IS NOT NULL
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
                        note_id,
                        NULLIF(json_extract(response_body, '$.note.id'), ''),
                        NULLIF(json_extract(response_body, '$.note_id'), ''),
                        CASE WHEN target_id <> 'new' THEN target_id ELSE NULL END
                    ),
                    revision_version = COALESCE(
                        revision_version,
                        CAST(json_extract(response_body, '$.revision.version') AS INTEGER),
                        CAST(json_extract(response_body, '$.current_version') AS INTEGER)
                    ),
                    error_code = COALESCE(
                        error_code,
                        NULLIF(json_extract(response_body, '$.code'), ''),
                        NULLIF(json_extract(response_body, '$.error_code'), '')
                    )
                WHERE response_body IS NOT NULL
                """
            )
        )


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name if bind is not None else "postgresql"
    inspector = _inspector(bind)

    for table, column, ddl in (
        (
            "personal_notes",
            "cleanup_last_attempt_at",
            sa.Column("cleanup_last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        ),
        (
            "personal_notes",
            "cleanup_last_error",
            sa.Column("cleanup_last_error", sa.String(length=120), nullable=True),
        ),
        (
            "personal_note_idempotency",
            "note_id",
            sa.Column("note_id", sa.String(length=36), nullable=True),
        ),
        (
            "personal_note_idempotency",
            "revision_version",
            sa.Column("revision_version", sa.Integer(), nullable=True),
        ),
        (
            "personal_note_idempotency",
            "error_code",
            sa.Column("error_code", sa.String(length=64), nullable=True),
        ),
    ):
        if not _has_column(inspector, table, column):
            op.add_column(table, ddl)

    if not _has_index(inspector, "personal_note_idempotency", IDEMPOTENCY_INDEX):
        op.create_index(
            IDEMPOTENCY_INDEX,
            "personal_note_idempotency",
            ["note_id"],
        )

    # 历史幂等记录只回填最小去重索引，随后删除响应列（新表结构不再保留正文）。
    # 若降级后重新升级，最小索引列已在且 response_body 为空，则不会覆盖既有映射。
    has_legacy_body = inspector is None or _has_column(
        inspector, "personal_note_idempotency", "response_body"
    )
    if has_legacy_body:
        _backfill_from_response_body(dialect)
        op.drop_column("personal_note_idempotency", "response_body")


def downgrade() -> None:
    bind = op.get_bind()
    inspector = _inspector(bind)

    if not _has_column(inspector, "personal_note_idempotency", "response_body"):
        op.add_column(
            "personal_note_idempotency",
            sa.Column("response_body", _json_type(), nullable=True),
        )
    for column in ("cleanup_last_error", "cleanup_last_attempt_at"):
        if inspector is None or _has_column(inspector, "personal_notes", column):
            op.drop_column("personal_notes", column)

    # 明确保留 note_id / revision_version / error_code 与 ix_personal_note_idempotency_note_id：
    # 它们只含非敏感去重索引，用于再次升级后恢复活动/删除/冲突请求的重放语义；
    # 已清除的私人正文绝不回填。
