"""add request_traces.retrieval_evidence (M3-01)

请求级逐级检索证据 JSON（JSONB on PostgreSQL）：候选 ID/排名/分数类型/截断原因/耗时与
生效配置快照；默认不保存正文。历史记录允许为空。

Revision ID: e2f3a4b5c6d7
Revises: d1f2a3b4c5e6
Create Date: 2026-12-27
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "e2f3a4b5c6d7"
down_revision: Union[str, Sequence[str], None] = "d1f2a3b4c5e6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _json_type():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.add_column(
        "request_traces",
        sa.Column("retrieval_evidence", _json_type(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("request_traces", "retrieval_evidence")
