"""文档摄入溯源模型（M3-01c）。

隔离与兼容边界：
- 只记录文档版本、内容摘要、解析器/切片配置、切片元数据与向量 ID 等溯源信息，
  默认不保存原文正文或解析结果全文；原文仍在既有 MinIO/文件存储中。
- 历史文档没有记录时由查询层显式返回 ``unknown``，不反向编造历史版本。
- ``document_id`` 为外部文档 UUID 字符串（与 Document.id 一致），不加跨表外键，
  避免与既有 UUID 列在不同数据库方言上的类型差异；文档删除/账号注销由服务层
  显式清理（并保留 ``run_id`` 内部级联）。
- 表结构由 Alembic 迁移 ``f3a4b5c6d7e8`` 创建。
"""

from __future__ import annotations

import uuid

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from src.database import Base

JSONType = JSON().with_variant(JSONB(astext_type=Text()), "postgresql")


def _uuid_str() -> str:
    return str(uuid.uuid4())


class DocumentIngestionRun(Base):
    """一次文档处理/重新入库的溯源快照（不可变元数据 + 状态更新）。"""

    __tablename__ = "document_ingestion_runs"
    __table_args__ = (
        UniqueConstraint(
            "document_id",
            "document_version",
            name="uq_document_ingestion_runs_doc_version",
        ),
        Index(
            "ix_document_ingestion_runs_doc_version",
            "document_id",
            "document_version",
        ),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    document_id = Column(String(36), nullable=False, index=True)
    document_version = Column(Integer, nullable=False)

    # processing / completed / empty / failed
    status = Column(String(24), nullable=False, default="processing")
    outcome = Column(String(40), nullable=True)
    failure_stage = Column(String(32), nullable=True)
    failure_reason = Column(String(160), nullable=True)
    error_type = Column(String(128), nullable=True)

    # 原始文件（摘要与大小，不保存原文）
    source_sha256 = Column(String(64), nullable=True)
    source_size = Column(Integer, nullable=True)
    source_file_type = Column(String(32), nullable=True)

    # 解析阶段（解析器类型/结果摘要/是否为空或失败）
    parser_type = Column(String(64), nullable=True)
    parser_version = Column(String(64), nullable=True)
    parse_status = Column(String(24), nullable=True)
    parsed_chars = Column(Integer, nullable=True)
    parsed_sha256 = Column(String(64), nullable=True)
    parsed_document_count = Column(Integer, nullable=True)

    # 切片阶段（策略/参数/数量/丢弃与截断原因）
    chunk_strategy = Column(String(32), nullable=True)
    chunk_size = Column(Integer, nullable=True)
    chunk_overlap = Column(Integer, nullable=True)
    chunk_count = Column(Integer, nullable=True)
    chunk_status = Column(String(24), nullable=True)
    dropped_count = Column(Integer, nullable=False, default=0)
    drop_reasons = Column(JSONType, nullable=True)
    truncated = Column(Boolean, nullable=False, default=False)
    truncation_reasons = Column(JSONType, nullable=True)

    # 向量写入阶段
    vector_write_status = Column(String(24), nullable=True)
    vector_count = Column(Integer, nullable=True)

    # 解析器能力、位置可用性与其余脱敏统计
    details = Column(JSONType, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    completed_at = Column(DateTime(timezone=True), nullable=True)


class DocumentChunkProvenance(Base):
    """切片与向量记录来源映射（仅存 hash/长度/位置/元数据，不存正文）。"""

    __tablename__ = "document_chunk_provenance"
    __table_args__ = (
        UniqueConstraint(
            "run_id",
            "chunk_index",
            name="uq_document_chunk_provenance_run_chunk",
        ),
        Index(
            "ix_document_chunk_provenance_doc_chunk",
            "document_id",
            "chunk_index",
        ),
        Index(
            "ix_document_chunk_provenance_doc_version",
            "document_id",
            "document_version",
        ),
    )

    id = Column(String(36), primary_key=True, default=_uuid_str)
    run_id = Column(
        String(36),
        ForeignKey("document_ingestion_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    document_id = Column(String(36), nullable=False, index=True)
    document_version = Column(Integer, nullable=False)
    chunk_index = Column(Integer, nullable=False)
    chunk_key = Column(String(255), nullable=False, index=True)
    vector_id = Column(String(64), nullable=True, index=True)

    content_sha256 = Column(String(64), nullable=True)
    content_chars = Column(Integer, nullable=True)
    heading_path = Column(String(512), nullable=True)
    structure_kind = Column(String(32), nullable=True)

    source_location = Column(JSONType, nullable=True)
    location_status = Column(String(16), nullable=True)
    location_missing_fields = Column(JSONType, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
