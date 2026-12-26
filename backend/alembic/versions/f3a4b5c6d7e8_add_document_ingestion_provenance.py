"""add document ingestion provenance tables (M3-01c)

记录一次文档处理/重新入库的版本、原文摘要、解析器与切片统计、丢弃/截断原因、
切片内容摘要与来源位置，以及切片到 Milvus 向量 ID 的映射；不保存原文正文。
历史文档没有记录时由查询层显式返回 unknown，不伪造历史证据。

Revision ID: f3a4b5c6d7e8
Revises: e2f3a4b5c6d7
Create Date: 2026-12-27
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "f3a4b5c6d7e8"
down_revision: Union[str, Sequence[str], None] = "e2f3a4b5c6d7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _json_type():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "document_ingestion_runs",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("document_id", sa.String(length=36), nullable=False),
        sa.Column("document_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("outcome", sa.String(length=40), nullable=True),
        sa.Column("failure_stage", sa.String(length=32), nullable=True),
        sa.Column("failure_reason", sa.String(length=160), nullable=True),
        sa.Column("error_type", sa.String(length=128), nullable=True),
        sa.Column("source_sha256", sa.String(length=64), nullable=True),
        sa.Column("source_size", sa.Integer(), nullable=True),
        sa.Column("source_file_type", sa.String(length=32), nullable=True),
        sa.Column("parser_type", sa.String(length=64), nullable=True),
        sa.Column("parser_version", sa.String(length=64), nullable=True),
        sa.Column("parse_status", sa.String(length=24), nullable=True),
        sa.Column("parsed_chars", sa.Integer(), nullable=True),
        sa.Column("parsed_sha256", sa.String(length=64), nullable=True),
        sa.Column("parsed_document_count", sa.Integer(), nullable=True),
        sa.Column("chunk_strategy", sa.String(length=32), nullable=True),
        sa.Column("chunk_size", sa.Integer(), nullable=True),
        sa.Column("chunk_overlap", sa.Integer(), nullable=True),
        sa.Column("chunk_count", sa.Integer(), nullable=True),
        sa.Column("chunk_status", sa.String(length=24), nullable=True),
        sa.Column("dropped_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("drop_reasons", _json_type(), nullable=True),
        sa.Column("truncated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("truncation_reasons", _json_type(), nullable=True),
        sa.Column("vector_write_status", sa.String(length=24), nullable=True),
        sa.Column("vector_count", sa.Integer(), nullable=True),
        sa.Column("details", _json_type(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "document_id",
            "document_version",
            name="uq_document_ingestion_runs_doc_version",
        ),
    )
    op.create_index(
        "ix_document_ingestion_runs_document_id",
        "document_ingestion_runs",
        ["document_id"],
    )
    op.create_index(
        "ix_document_ingestion_runs_doc_version",
        "document_ingestion_runs",
        ["document_id", "document_version"],
    )

    op.create_table(
        "document_chunk_provenance",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column(
            "run_id",
            sa.String(length=36),
            sa.ForeignKey(
                "document_ingestion_runs.id",
                name="fk_document_chunk_provenance_run_id",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("document_id", sa.String(length=36), nullable=False),
        sa.Column("document_version", sa.Integer(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("chunk_key", sa.String(length=255), nullable=False),
        sa.Column("vector_id", sa.String(length=64), nullable=True),
        sa.Column("content_sha256", sa.String(length=64), nullable=True),
        sa.Column("content_chars", sa.Integer(), nullable=True),
        sa.Column("heading_path", sa.String(length=512), nullable=True),
        sa.Column("structure_kind", sa.String(length=32), nullable=True),
        sa.Column("source_location", _json_type(), nullable=True),
        sa.Column("location_status", sa.String(length=16), nullable=True),
        sa.Column("location_missing_fields", _json_type(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
        sa.UniqueConstraint(
            "run_id",
            "chunk_index",
            name="uq_document_chunk_provenance_run_chunk",
        ),
    )
    op.create_index(
        "ix_document_chunk_provenance_run_id",
        "document_chunk_provenance",
        ["run_id"],
    )
    op.create_index(
        "ix_document_chunk_provenance_document_id",
        "document_chunk_provenance",
        ["document_id"],
    )
    op.create_index(
        "ix_document_chunk_provenance_chunk_key",
        "document_chunk_provenance",
        ["chunk_key"],
    )
    op.create_index(
        "ix_document_chunk_provenance_vector_id",
        "document_chunk_provenance",
        ["vector_id"],
    )
    op.create_index(
        "ix_document_chunk_provenance_doc_chunk",
        "document_chunk_provenance",
        ["document_id", "chunk_index"],
    )
    op.create_index(
        "ix_document_chunk_provenance_doc_version",
        "document_chunk_provenance",
        ["document_id", "document_version"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_document_chunk_provenance_doc_version", table_name="document_chunk_provenance"
    )
    op.drop_index(
        "ix_document_chunk_provenance_doc_chunk", table_name="document_chunk_provenance"
    )
    op.drop_index(
        "ix_document_chunk_provenance_vector_id", table_name="document_chunk_provenance"
    )
    op.drop_index(
        "ix_document_chunk_provenance_chunk_key", table_name="document_chunk_provenance"
    )
    op.drop_index(
        "ix_document_chunk_provenance_document_id", table_name="document_chunk_provenance"
    )
    op.drop_index(
        "ix_document_chunk_provenance_run_id", table_name="document_chunk_provenance"
    )
    op.drop_table("document_chunk_provenance")
    op.drop_index(
        "ix_document_ingestion_runs_doc_version", table_name="document_ingestion_runs"
    )
    op.drop_index(
        "ix_document_ingestion_runs_document_id", table_name="document_ingestion_runs"
    )
    op.drop_table("document_ingestion_runs")
