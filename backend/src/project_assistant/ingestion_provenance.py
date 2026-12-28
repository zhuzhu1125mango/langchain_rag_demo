"""M3-01c 文档摄入溯源：纯计算、持久化助手与序列化。

职责：
- 记录原始文件摘要、解析器类型、解析结果摘要（不保存正文）、切片策略与参数、
  切片内容摘要/长度/来源位置、切片到向量 ID 的映射，以及解析失败/空内容/
  切片丢弃/截断原因；
- 历史文档没有溯源记录时显式返回 ``unknown``，不伪造历史版本；
- 所有写入均为 best-effort，溯源异常不影响文档处理主流程。
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger("rag_system")

PROVENANCE_SCHEMA_VERSION = 1
LOCATION_FIELDS = ("page", "line", "section", "table", "element", "row")

# 稳定解析器类型（与具体 loader 类名解耦；OCR 会额外带 backend）
PARSER_TYPE_BY_EXT = {
    ".txt": "text_utf8",
    ".md": "markdown_text",
    ".markdown": "markdown_text",
    ".pdf": "pypdf",
    ".csv": "csv",
    ".json": "json",
    ".docx": "unstructured_word",
    ".doc": "unstructured_word",
    ".xlsx": "unstructured_excel",
    ".xls": "unstructured_excel",
    ".pptx": "unstructured_powerpoint",
    ".ppt": "unstructured_powerpoint",
    ".html": "unstructured_html",
    ".htm": "unstructured_html",
    ".epub": "unstructured_epub",
}

_DROP_REASON_LABELS = {
    "title_only": "仅标题片段跳过",
    "empty_element": "空元素跳过",
    "header_footer": "页眉页脚跳过",
    "empty_section": "空章节跳过",
}


def _iso_now() -> datetime:
    return datetime.now(timezone.utc)


def file_sha256(path: str, chunk_size: int = 1024 * 1024) -> Optional[str]:
    """流式计算本地文件 SHA-256；不可读返回 None（不编造摘要）。"""
    try:
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            while True:
                block = handle.read(chunk_size)
                if not block:
                    break
                digest.update(block)
        return digest.hexdigest()
    except OSError:
        return None


def text_sha256(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8", errors="ignore")).hexdigest()


def documents_sha256(documents: Sequence[Any]) -> str:
    """解析结果摘要：对文档 page_content 按空行连接后取 SHA-256（不保存正文）。"""
    parts: List[str] = []
    for doc in documents:
        content = doc.get("page_content") if isinstance(doc, dict) else getattr(doc, "page_content", "")
        parts.append(content if isinstance(content, str) else "")
    return text_sha256("\n\n".join(parts))


def detect_parser_type(ext: str, *, ocr_backend: Optional[str] = None) -> str:
    if ocr_backend:
        return f"ocr:{ocr_backend}"
    normalized = (ext or "").lower()
    if normalized and not normalized.startswith("."):
        normalized = f".{normalized}"
    return PARSER_TYPE_BY_EXT.get(normalized, "unknown")


def normalize_reason_counts(
    raw: Optional[Sequence[Any]], labels: Optional[Dict[str, str]] = None
) -> Tuple[int, List[Dict[str, Any]]]:
    """把字符串/字典原因列表归一为 ``[{"reason","count","label"?}]`` 与总数。"""
    order: List[str] = []
    counts: Dict[str, int] = {}
    source = raw or []
    if isinstance(source, str):
        source = [source]
    for item in source:
        if isinstance(item, dict):
            reason = str(item.get("reason") or "").strip()
            count = item.get("count", 1)
        else:
            reason = str(item or "").strip()
            count = 1
        if not reason:
            continue
        try:
            value = max(int(count), 0)
        except (TypeError, ValueError):
            value = 1
        if value == 0:
            continue
        if reason not in counts:
            order.append(reason)
            counts[reason] = 0
        counts[reason] += value
    result: List[Dict[str, Any]] = []
    for reason in order:
        entry: Dict[str, Any] = {"reason": reason, "count": counts[reason]}
        if labels and reason in labels:
            entry["label"] = labels[reason]
        result.append(entry)
    return sum(counts.values()), result


def extract_source_location(metadata: Optional[Dict[str, Any]]) -> Tuple[Optional[Dict[str, Any]], str, List[str]]:
    """从切片 metadata 提取已知来源位置；缺失字段不猜测，列入 missing。"""
    meta = metadata if isinstance(metadata, dict) else {}
    location: Dict[str, Any] = {}

    page = meta.get("source_page_start", meta.get("page"))
    if isinstance(page, (int, float)) and not isinstance(page, bool):
        page_int = int(page)
        location["page_start"] = page_int
        page_end = meta.get("source_page_end", page_int)
        if isinstance(page_end, (int, float)) and not isinstance(page_end, bool):
            location["page_end"] = int(page_end)
        else:
            location["page_end"] = page_int

    line_start = meta.get("source_line_start")
    line_end = meta.get("source_line_end", line_start)
    if isinstance(line_start, (int, float)) and not isinstance(line_start, bool):
        location["line_start"] = int(line_start)
        if isinstance(line_end, (int, float)) and not isinstance(line_end, bool):
            location["line_end"] = int(line_end)
        else:
            location["line_end"] = int(line_start)

    element_start = meta.get("source_element_start")
    element_end = meta.get("source_element_end", element_start)
    if isinstance(element_start, (int, float)) and not isinstance(element_start, bool):
        location["element_start"] = int(element_start)
        if isinstance(element_end, (int, float)) and not isinstance(element_end, bool):
            location["element_end"] = int(element_end)
        else:
            location["element_end"] = int(element_start)

    for field in ("table_index", "table_row_index"):
        value = meta.get(field)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            location[field] = int(value)

    row = meta.get("row")
    if isinstance(row, (int, float)) and not isinstance(row, bool):
        location["row"] = int(row)

    section = meta.get("heading_path")
    if isinstance(section, str) and section.strip():
        location["section"] = section.strip()[:512]

    has_coordinate = any(
        key in location
        for key in (
            "page_start",
            "line_start",
            "element_start",
            "table_index",
            "table_row_index",
            "row",
        )
    )
    has_section = "section" in location
    if has_coordinate:
        status = "known"
    elif has_section:
        status = "partial"
    else:
        status = "unknown"

    known_fields = set()
    if "page_start" in location:
        known_fields.add("page")
    if "line_start" in location:
        known_fields.add("line")
    if has_section:
        known_fields.add("section")
    if any(k in location for k in ("table_index", "table_row_index")):
        known_fields.add("table")
    if "element_start" in location:
        known_fields.add("element")
    if "row" in location:
        known_fields.add("row")
    missing = [field for field in LOCATION_FIELDS if field not in known_fields]
    return (location or None), status, missing


def structure_kind_of(metadata: Optional[Dict[str, Any]]) -> str:
    meta = metadata if isinstance(metadata, dict) else {}
    if meta.get("is_table_row"):
        return "table_row"
    if meta.get("is_table"):
        return "table_block"
    if meta.get("is_code"):
        return "code"
    return "text"


def build_chunk_manifest(chunks: Sequence[Any], document_id: str) -> List[Dict[str, Any]]:
    """从切片对象生成溯源清单（只含 hash/长度/位置，不含正文）。"""
    manifest: List[Dict[str, Any]] = []
    for fallback_index, chunk in enumerate(chunks or []):
        meta = getattr(chunk, "metadata", None) or {}
        if not isinstance(meta, dict):
            meta = {}
        content = getattr(chunk, "page_content", "")
        if not isinstance(content, str):
            content = str(content or "")
        raw_index = meta.get("chunk_index", fallback_index)
        try:
            chunk_index = int(raw_index)
        except (TypeError, ValueError):
            chunk_index = fallback_index
        location, status, missing = extract_source_location(meta)
        heading = meta.get("heading_path")
        manifest.append(
            {
                "chunk_index": chunk_index,
                "chunk_key": f"{document_id}#{chunk_index}",
                "content_sha256": text_sha256(content),
                "content_chars": len(content),
                "heading_path": (str(heading)[:512] if heading else None),
                "structure_kind": structure_kind_of(meta),
                "source_location": location,
                "location_status": status,
                "location_missing_fields": missing,
            }
        )
    return manifest


def build_run_payload(
    *,
    document_id: str,
    document_version: int,
    provenance_data: Optional[Dict[str, Any]] = None,
    chunk_manifest: Optional[Sequence[Dict[str, Any]]] = None,
    status: str = "processing",
    outcome: Optional[str] = None,
    failure_stage: Optional[str] = None,
    failure_reason: Optional[str] = None,
    error_type: Optional[str] = None,
    source_sha256: Optional[str] = None,
    source_size: Optional[int] = None,
    source_file_type: Optional[str] = None,
    parser_type: Optional[str] = None,
    parse_status: Optional[str] = None,
    parsed_chars: Optional[int] = None,
    parsed_sha256: Optional[str] = None,
    parsed_document_count: Optional[int] = None,
    chunk_strategy: Optional[str] = None,
    chunk_size: Optional[int] = None,
    chunk_overlap: Optional[int] = None,
    dropped: Optional[Sequence[Any]] = None,
    truncated: Optional[Sequence[Any]] = None,
    vector_write_status: Optional[str] = None,
    vector_count: Optional[int] = None,
    details: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    data = dict(provenance_data or {})
    manifest = list(chunk_manifest or [])
    dropped_count, dropped_reasons = normalize_reason_counts(
        dropped if dropped is not None else data.get("dropped"),
        _DROP_REASON_LABELS,
    )
    trunc_count, trunc_reasons = normalize_reason_counts(
        truncated if truncated is not None else data.get("truncated"),
    )

    def _pick(value: Any, key: str, default: Any = None) -> Any:
        return value if value is not None else data.get(key, default)

    chunk_count = len(manifest) if manifest else int(data.get("chunk_count", 0) or 0)
    if chunk_count == 0:
        computed_chunk_status = "empty"
    elif dropped_count > 0 or trunc_count > 0:
        computed_chunk_status = "partial"
    else:
        computed_chunk_status = "complete"

    payload: Dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "document_id": str(document_id),
        "document_version": int(document_version),
        "status": status,
        "outcome": outcome,
        "failure_stage": failure_stage,
        "failure_reason": failure_reason,
        "error_type": error_type,
        "source_sha256": _pick(source_sha256, "source_sha256"),
        "source_size": _pick(source_size, "source_size"),
        "source_file_type": _pick(source_file_type, "source_file_type"),
        "parser_type": _pick(parser_type, "parser_type"),
        "parser_version": data.get("parser_version"),
        "parse_status": _pick(parse_status, "parse_status"),
        "parsed_chars": _pick(parsed_chars, "parsed_chars"),
        "parsed_sha256": _pick(parsed_sha256, "parsed_sha256"),
        "parsed_document_count": _pick(parsed_document_count, "parsed_document_count"),
        "chunk_strategy": _pick(chunk_strategy, "chunk_strategy"),
        "chunk_size": _pick(chunk_size, "chunk_size"),
        "chunk_overlap": _pick(chunk_overlap, "chunk_overlap"),
        "chunk_count": chunk_count,
        "chunk_status": data.get("chunk_status") or computed_chunk_status,
        "dropped_count": dropped_count,
        "drop_reasons": dropped_reasons or None,
        "truncated": bool(trunc_count > 0),
        "truncation_reasons": trunc_reasons or None,
        "vector_write_status": vector_write_status or data.get("vector_write_status"),
        "vector_count": vector_count if vector_count is not None else data.get("vector_count"),
        "details": (
            details
            if details is not None
            else (
                data.get("details")
                or {
                    "parser": data.get("parser_details"),
                    "chunk_stats": data.get("chunk_stats"),
                }
                or None
            )
        ),
    }
    return payload


def build_run_model(payload: Dict[str, Any]):
    from src.models.document_provenance import DocumentIngestionRun

    return DocumentIngestionRun(**payload)


def build_chunk_models(run_id: str, document_id: str, document_version: int, manifest: Sequence[Dict[str, Any]]):
    from src.models.document_provenance import DocumentChunkProvenance

    models = []
    for item in manifest:
        models.append(
            DocumentChunkProvenance(
                run_id=run_id,
                document_id=str(document_id),
                document_version=int(document_version),
                chunk_index=int(item["chunk_index"]),
                chunk_key=str(item["chunk_key"]),
                vector_id=item.get("vector_id"),
                content_sha256=item.get("content_sha256"),
                content_chars=item.get("content_chars"),
                heading_path=item.get("heading_path"),
                structure_kind=item.get("structure_kind"),
                source_location=item.get("source_location"),
                location_status=item.get("location_status"),
                location_missing_fields=item.get("location_missing_fields"),
            )
        )
    return models


async def next_document_version(db: Any, document_id: str) -> int:
    """返回该文档下一次入库的版本号（历史无记录时为 1）。"""
    try:
        from sqlalchemy import func, select

        from src.models.document_provenance import DocumentIngestionRun

        result = await db.execute(
            select(func.max(DocumentIngestionRun.document_version)).where(
                DocumentIngestionRun.document_id == str(document_id)
            )
        )
        current = result.scalar()
        if current is None:
            return 1
        return int(current) + 1
    except Exception as exc:  # noqa: BLE001 —— 假会话/旧库/迁移未执行时按首次入库记
        logger.debug("读取文档版本失败，按首次入库记: %s", exc)
        return 1


@asynccontextmanager
async def _provenance_savepoint(db: Any):
    """为一次溯源写入提供可回滚的保存点（SAVEPOINT）。

    优先使用会话自身的 ``begin_nested()``（AsyncSession / sync Session）；
    兼容测试中把同步 Session 包成异步外观的会话（暴露 ``_session``）。
    """
    begin_nested = getattr(db, "begin_nested", None)
    if callable(begin_nested):
        cm = begin_nested()
        if hasattr(cm, "__aenter__"):
            async with cm:
                yield
            return
        cm.__enter__()
        try:
            yield
        except BaseException:
            cm.__exit__(*sys.exc_info())
            raise
        else:
            cm.__exit__(None, None, None)
        return
    underlying = getattr(db, "_session", None)
    if underlying is not None and callable(getattr(underlying, "begin_nested", None)):
        cm = underlying.begin_nested()
        cm.__enter__()
        try:
            yield
        except BaseException:
            cm.__exit__(*sys.exc_info())
            raise
        else:
            cm.__exit__(None, None, None)
        return
    raise RuntimeError("当前数据库会话不支持保存点事务，无法安全写入溯源对象")


def _is_version_conflict(exc: BaseException) -> bool:
    """判断异常是否为同文档同版本唯一约束冲突（跨 SQLite / PostgreSQL 文本）。"""
    orig = getattr(exc, "orig", None)
    parts = [str(exc), str(orig) if orig is not None else ""]
    for obj in (exc, orig):
        if obj is None:
            continue
        constraint = getattr(obj, "constraint_name", None)
        if constraint:
            parts.append(str(constraint))
        diag = getattr(obj, "diag", None)
        diag_constraint = getattr(diag, "constraint_name", None) if diag is not None else None
        if diag_constraint:
            parts.append(str(diag_constraint))
    text = " ".join(parts).lower()
    if "uq_document_ingestion_runs_doc_version" in text:
        return True
    return (
        "document_ingestion_runs" in text
        and ("document_version" in text or "doc_version" in text)
        and any(word in text for word in ("unique", "duplicate"))
    )


async def add_provenance_objects(
    db: Any,
    objects: Sequence[Any],
    *,
    max_version_retries: int = 3,
) -> bool:
    """best-effort 把溯源对象加入会话；失败返回 False 不抛错。

    事务边界：
    - 父 run 与子 chunk 的写入、两次 flush 全部包在同一个保存点内；任何一次失败
      只回滚保存点，不留孤立父行/半完成子行，外层会话保持可用；
    - 同一文档同版本唯一约束冲突时，回滚保存点后读取最新版本并顺延重试
      （覆盖顺序重复与并发摄入竞争），重试耗尽返回 False；
    - 真实 PostgreSQL 上 ``document_chunk_provenance.run_id`` 外键指向
      ``document_ingestion_runs.id``：同时包含 run 与 chunk 时先写 run 并 flush，
      再写 chunk 并 flush，不依赖 mapper 名称顺序。
    """
    if not objects:
        return True
    items = list(objects)
    runs = [
        obj for obj in items if getattr(obj, "__tablename__", "") == "document_ingestion_runs"
    ]
    chunks = [obj for obj in items if obj not in runs]
    add_all = getattr(db, "add_all", None)
    add = getattr(db, "add", None)
    flush = getattr(db, "flush", None)

    def _add(batch: Sequence[Any]) -> bool:
        if not batch:
            return True
        if callable(add_all):
            add_all(list(batch))
            return True
        if callable(add):
            for item in batch:
                add(item)
            return True
        return False

    attempts = 0
    while True:
        try:
            async with _provenance_savepoint(db):
                if not _add(items if not (runs and chunks) else runs):
                    raise RuntimeError("当前数据库会话不支持 add/add_all")
                if callable(flush):
                    await flush()
                if runs and chunks:
                    if not _add(chunks):
                        raise RuntimeError("当前数据库会话不支持 add/add_all")
                    await flush()
            return True
        except Exception as exc:  # noqa: BLE001
            if runs and _is_version_conflict(exc) and attempts < max_version_retries:
                attempts += 1
                old_version = getattr(runs[0], "document_version", None)
                document_id = str(getattr(runs[0], "document_id", ""))
                new_version = await next_document_version(db, document_id)
                if old_version is not None and new_version <= int(old_version):
                    new_version = int(old_version) + 1
                for obj in [*runs, *chunks]:
                    if hasattr(obj, "document_version"):
                        obj.document_version = new_version
                logger.warning(
                    "摄入溯源版本冲突，自动顺延版本 document_id=%s version=%s→%s（重试 %d/%d）",
                    document_id,
                    old_version,
                    new_version,
                    attempts,
                    max_version_retries,
                )
                continue
            logger.warning(
                "写入摄入溯源对象失败（已回滚保存点，会话保持可用）: %s: %s",
                type(exc).__name__,
                exc,
            )
            return False


def _iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _run_unknown_fields(run: Any, chunks: Sequence[Any]) -> List[str]:
    fields: List[str] = []
    if not run.source_sha256:
        fields.append("source_sha256")
    if run.source_size is None:
        fields.append("source_size")
    if not run.parser_type:
        fields.append("parser_type")
    if run.parse_status in (None, "unknown"):
        fields.append("parse_status")
    if run.parsed_sha256 is None and run.parsed_chars is None:
        fields.append("parsed_result")
    if run.chunk_strategy is None:
        fields.append("chunk_strategy")
    if run.chunk_count is None:
        fields.append("chunk_count")
    if run.vector_write_status is None:
        fields.append("vector_write_status")
    if chunks and any(not getattr(chunk, "vector_id", None) for chunk in chunks):
        fields.append("chunk_vector_ids")
    return fields


def serialize_chunk_provenance(chunk: Any) -> Dict[str, Any]:
    return {
        "chunk_index": chunk.chunk_index,
        "chunk_key": chunk.chunk_key,
        "vector_id": chunk.vector_id,
        "content_sha256": chunk.content_sha256,
        "content_chars": chunk.content_chars,
        "heading_path": chunk.heading_path,
        "structure_kind": chunk.structure_kind,
        "source_location": chunk.source_location,
        "location_status": chunk.location_status or "unknown",
        "location_missing_fields": chunk.location_missing_fields or list(LOCATION_FIELDS),
    }


def serialize_ingestion_run(run: Any, chunks: Sequence[Any]) -> Dict[str, Any]:
    chunk_items = [serialize_chunk_provenance(chunk) for chunk in chunks]
    unknown_fields = _run_unknown_fields(run, chunks)
    return {
        "provenance_schema_version": PROVENANCE_SCHEMA_VERSION,
        "provenance_status": "known" if not unknown_fields else "partial",
        "document_id": run.document_id,
        "document_version": run.document_version,
        "run_id": run.id,
        "status": run.status,
        "outcome": run.outcome,
        "failure": {
            "stage": run.failure_stage,
            "reason": run.failure_reason,
            "error_type": run.error_type,
        },
        "source": {
            "sha256": run.source_sha256,
            "size": run.source_size,
            "file_type": run.source_file_type,
        },
        "parser": {
            "type": run.parser_type,
            "version": run.parser_version,
            "parse_status": run.parse_status,
            "parsed_chars": run.parsed_chars,
            "parsed_sha256": run.parsed_sha256,
            "parsed_document_count": run.parsed_document_count,
        },
        "chunking": {
            "strategy": run.chunk_strategy,
            "chunk_size": run.chunk_size,
            "chunk_overlap": run.chunk_overlap,
            "chunk_count": run.chunk_count,
            "status": run.chunk_status,
            "dropped_count": run.dropped_count,
            "drop_reasons": run.drop_reasons or [],
            "truncated": bool(run.truncated),
            "truncation_reasons": run.truncation_reasons or [],
        },
        "vector": {
            "write_status": run.vector_write_status,
            "vector_count": run.vector_count,
            "vector_id_coverage": {
                "recorded": sum(1 for chunk in chunks if chunk.vector_id),
                "total": len(chunks),
            },
        },
        "details": run.details,
        "unknown_fields": unknown_fields,
        "chunks": chunk_items,
        "created_at": _iso(run.created_at),
        "completed_at": _iso(run.completed_at),
    }


def serialize_version_summary(run: Any) -> Dict[str, Any]:
    return {
        "document_version": run.document_version,
        "run_id": run.id,
        "status": run.status,
        "outcome": run.outcome,
        "failure_stage": run.failure_stage,
        "parser_type": run.parser_type,
        "parse_status": run.parse_status,
        "chunk_strategy": run.chunk_strategy,
        "chunk_count": run.chunk_count,
        "vector_write_status": run.vector_write_status,
        "created_at": _iso(run.created_at),
        "completed_at": _iso(run.completed_at),
    }


def serialize_unknown_provenance(
    document_id: str,
    *,
    reason: str = "no_ingestion_provenance_record",
    versions: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """历史文档缺少溯源信息时的显式 unknown 响应，不编造任何字段。"""
    return {
        "provenance_schema_version": PROVENANCE_SCHEMA_VERSION,
        "provenance_status": "unknown",
        "status": "unknown",
        "reason": reason,
        "document_id": str(document_id),
        "document_version": None,
        "run_id": None,
        "failure": {"stage": None, "reason": reason, "error_type": None},
        "source": {"sha256": None, "size": None, "file_type": None},
        "parser": {
            "type": None,
            "version": None,
            "parse_status": "unknown",
            "parsed_chars": None,
            "parsed_sha256": None,
            "parsed_document_count": None,
        },
        "chunking": {
            "strategy": None,
            "chunk_size": None,
            "chunk_overlap": None,
            "chunk_count": None,
            "status": "unknown",
            "dropped_count": None,
            "drop_reasons": [],
            "truncated": None,
            "truncation_reasons": [],
        },
        "vector": {
            "write_status": None,
            "vector_count": None,
            "vector_id_coverage": {"recorded": 0, "total": 0},
        },
        "details": None,
        "unknown_fields": [
            "document_version",
            "source",
            "parser",
            "chunking",
            "vector",
            "chunks",
        ],
        "chunks": [],
        "versions": list(versions or []),
        "created_at": None,
        "completed_at": None,
    }


async def load_document_provenance(
    db: Any, document_id: str, *, version: Optional[int] = None
) -> Dict[str, Any]:
    """读取文档溯源：指定版本或最新版本；无记录时显式返回 unknown（不伪造）。"""
    from sqlalchemy import select

    from src.models.document_provenance import (
        DocumentChunkProvenance,
        DocumentIngestionRun,
    )

    result = await db.execute(
        select(DocumentIngestionRun)
        .where(DocumentIngestionRun.document_id == str(document_id))
        .order_by(DocumentIngestionRun.document_version.desc())
    )
    runs = list(result.scalars().all())
    versions = [serialize_version_summary(run) for run in runs]
    if not runs:
        return serialize_unknown_provenance(document_id, versions=[])
    selected = None
    if version is not None:
        selected = next((run for run in runs if int(run.document_version) == int(version)), None)
        if selected is None:
            return serialize_unknown_provenance(
                document_id, reason="document_version_not_found", versions=versions
            )
    else:
        selected = runs[0]
    chunks_result = await db.execute(
        select(DocumentChunkProvenance)
        .where(DocumentChunkProvenance.run_id == selected.id)
        .order_by(DocumentChunkProvenance.chunk_index.asc())
    )
    chunks = list(chunks_result.scalars().all())
    payload = serialize_ingestion_run(selected, chunks)
    payload["versions"] = versions
    payload["latest_version"] = runs[0].document_version
    return payload
