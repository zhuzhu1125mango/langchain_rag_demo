"""M3-01c 摄入溯源：位置/摘要/丢弃/版本/历史 unknown、SQLite 持久化与迁移。"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import tempfile
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session

from src.database import Base
from src.models import Document, DocumentChunkProvenance, DocumentIngestionRun
from src.project_assistant import ingestion_provenance as prov
from src.services.chunking import _split_html_structured
from src.services.document_processor import process_document
from src.services import document_tasks


@compiles(JSONB, "sqlite")
def _compile_jsonb_for_sqlite(type_, compiler, **kw):  # pragma: no cover - 方言适配
    return "JSON"


class _AsyncFacade:
    """把同步 SQLite Session 包装成 document_tasks 需要的异步会话外观。"""

    def __init__(self, session: Session):
        self._session = session

    async def execute(self, stmt, *args, **kwargs):
        return self._session.execute(stmt, *args, **kwargs)

    async def commit(self):
        self._session.commit()

    async def rollback(self):
        self._session.rollback()

    async def refresh(self, obj):
        self._session.refresh(obj)

    async def flush(self):
        self._session.flush()

    async def delete(self, obj):
        self._session.delete(obj)

    def add(self, obj):
        self._session.add(obj)

    def add_all(self, objs):
        self._session.add_all(list(objs))


class _Maker:
    def __init__(self, facade):
        self._facade = facade

    async def __aenter__(self):
        return self._facade

    async def __aexit__(self, *args):
        return False


@pytest.fixture()
def sqlite_env():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = Session(engine)
    facade = _AsyncFacade(session)
    try:
        yield session, facade
    finally:
        session.close()
        engine.dispose()


class _FakeVector:
    def __init__(self):
        self.added = []
        self.seq = 0
        self.deleted = []
        self.milvus_service = SimpleNamespace()
        self.milvus_service.delete_by_document_id = self._counted_delete

    async def _counted_delete(self, document_id):
        self.deleted.append(document_id)

    async def delete_by_document_id(self, document_id):
        self.deleted.append(document_id)

    async def add_documents(self, chunks, kb_id):
        self.seq += 1
        copied = list(chunks)
        for index, chunk in enumerate(copied):
            chunk.metadata["milvus_vector_id"] = f"vec-v{self.seq}-{index}"
        self.added.append((copied, kb_id))
        return len(copied)


def _patch_document_task_env(monkeypatch, facade, vector, *, process=None):
    monkeypatch.setattr(document_tasks, "async_session_maker", lambda: _Maker(facade))

    async def _get_vector():
        return vector

    monkeypatch.setattr(
        document_tasks,
        "VectorStoreManager",
        SimpleNamespace(get_instance=_get_vector),
    )

    class _Analyzer:
        @staticmethod
        def analyze_document_content(content):
            return ("technical", ["test"], "it")

        @staticmethod
        def evaluate_quality(content):
            return {"overall_score": 80, "overall_grade": "B"}

    monkeypatch.setattr(document_tasks, "DocumentAnalyzer", _Analyzer)

    async def _noop(*args, **kwargs):
        return None

    async def _llm(*args, **kwargs):
        return None

    monkeypatch.setattr(document_tasks, "notify_task_progress", _noop)
    monkeypatch.setattr(document_tasks, "notify_task_completed", _noop)
    monkeypatch.setattr(document_tasks, "notify_task_failed", _noop)
    monkeypatch.setattr(document_tasks, "notify_doc_list_changed", _noop)
    monkeypatch.setattr(document_tasks, "update_upload_progress", lambda *a, **k: None)
    monkeypatch.setattr(document_tasks, "analyze_document_with_llm", _llm)
    monkeypatch.setattr(document_tasks, "_maybe_compile_wiki", _noop)
    monkeypatch.setattr(
        "src.services.audit_service.record_audit", _noop
    )
    monkeypatch.setattr(
        "src.api.knowledge_base.invalidate_kb_list_cache", _noop
    )
    if process is not None:
        monkeypatch.setattr(document_tasks, "process_document", process)


def _seed_document(session: Session, path: str, *, doc_id: str | None = None) -> Document:
    doc_uuid = uuid.UUID(doc_id) if doc_id else uuid.uuid4()
    doc = Document(
        id=doc_uuid,
        filename=os.path.basename(path),
        file_path=path,
        file_type=Path(path).suffix or ".md",
        size=os.path.getsize(path) if os.path.exists(path) else 0,
        kb_id=None,
        owner_id="user-a",
        status="draft",
        processing_status="processing",
        processing_message="",
        processing_progress=0,
        chunks_count=0,
        tags=[],
    )
    session.add(doc)
    session.commit()
    return doc


def test_location_extraction_known_partial_and_unknown():
    known, status, missing = prov.extract_source_location(
        {"page": 3, "heading_path": "手册 > 部署"}
    )
    assert status == "known"
    assert known["page_start"] == 3 and known["page_end"] == 3
    assert known["section"] == "手册 > 部署"
    assert "page" not in missing and "section" not in missing
    assert "line" in missing and "table" in missing

    partial, status2, missing2 = prov.extract_source_location({"heading_path": "仅章节"})
    assert status2 == "partial"
    assert partial == {"section": "仅章节"}
    assert "page" in missing2 and "line" in missing2

    unknown, status3, missing3 = prov.extract_source_location({})
    assert status3 == "unknown"
    assert unknown is None
    assert set(missing3) == set(prov.LOCATION_FIELDS)


def test_txt_provenance_marks_location_unknown_without_fabricating():
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as fh:
        fh.write("纯文本内容，无页码行号。")
        path = fh.name
    try:
        data = {}
        chunks = process_document(path, provenance=data)
        manifest = prov.build_chunk_manifest(chunks, "doc-txt")
        assert data["parser_type"] == "text_utf8"
        assert data["source_sha256"] and data["parsed_sha256"]
        assert data["parse_status"] == "parsed"
        assert manifest
        assert all(item["location_status"] == "unknown" for item in manifest)
        assert manifest[0]["source_location"] is None
        assert set(manifest[0]["location_missing_fields"]) == set(prov.LOCATION_FIELDS)
    finally:
        os.unlink(path)


def test_markdown_provenance_records_lines_sections_tables_and_code():
    content = (
        "# 手册\n\n介绍。\n\n## 部署\n\n步骤一。\n\n"
        "| 项 | 值 |\n| --- | --- |\n| TOP_K | 3 |\n\n"
        "```python\nprint('x')\n```\n"
    )
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as fh:
        fh.write(content)
        path = fh.name
    try:
        data = {}
        chunks = process_document(path, provenance=data)
        manifest = prov.build_chunk_manifest(chunks, "doc-md")
        by_kind = {}
        for item in manifest:
            by_kind.setdefault(item["structure_kind"], item)
        assert data["chunk_strategy"] == "markdown"
        assert data["source_sha256"]
        assert by_kind["text"]["source_location"]["line_start"] >= 1
        assert by_kind["text"]["source_location"]["section"] == "手册"
        table = by_kind["table_row"]
        assert table["source_location"]["table_index"] == 1
        assert table["source_location"]["table_row_index"] == 1
        assert table["source_location"]["line_start"] >= 1
        assert table["heading_path"] == "手册 > 部署"
        code = next(item for item in manifest if item["structure_kind"] == "code")
        assert code["source_location"]["line_start"] <= code["source_location"]["line_end"]
    finally:
        os.unlink(path)


def test_chunk_drop_and_truncation_reasons_are_recorded():
    stats = {}
    chunks = _split_html_structured("<h1>Only Title</h1>", 500, 50, stats=stats)
    assert chunks == []
    assert stats["dropped"] == [{"reason": "title_only", "count": 1}]
    payload = prov.build_run_payload(
        document_id="doc-drop",
        document_version=1,
        provenance_data={
            "source_sha256": "a" * 64,
            "source_size": 20,
            "parser_type": "unstructured_html",
            "parse_status": "parsed",
            "parsed_chars": 20,
            "parsed_sha256": "b" * 64,
            "chunk_strategy": "html",
            "chunk_size": 500,
            "chunk_overlap": 50,
        },
        chunk_manifest=[],
        status="empty",
        dropped=stats["dropped"],
        truncated=[{"reason": "max_document_chars_exceeded", "count": 1}],
    )
    assert payload["status"] == "empty"
    assert payload["dropped_count"] == 1
    assert payload["drop_reasons"][0]["reason"] == "title_only"
    assert payload["truncated"] is True
    assert payload["truncation_reasons"][0]["reason"] == "max_document_chars_exceeded"


def test_unknown_and_partial_serialization_is_explicit():
    unknown = prov.serialize_unknown_provenance("doc-old")
    assert unknown["provenance_status"] == "unknown"
    assert unknown["document_version"] is None
    assert unknown["parser"]["parse_status"] == "unknown"
    assert unknown["chunking"]["status"] == "unknown"
    assert unknown["chunks"] == []
    assert "source" in unknown["unknown_fields"]
    assert "document_version" in unknown["unknown_fields"]

    run = DocumentIngestionRun(
        id="run-partial",
        document_id="doc-partial",
        document_version=1,
        status="completed",
        parser_type="text_utf8",
        parse_status="parsed",
        chunk_strategy="recursive",
        chunk_count=0,
    )
    serialized = prov.serialize_ingestion_run(run, [])
    assert serialized["provenance_status"] == "partial"
    assert "source_sha256" in serialized["unknown_fields"]
    assert "chunk_strategy" not in serialized["unknown_fields"]


def test_process_document_persists_versions_and_vector_links(sqlite_env, monkeypatch):
    session, facade = sqlite_env
    content = "# 手册\n\n## 部署\n\nTOP_K=3。\n\n| 项 | 值 |\n| --- | --- |\n| PORT | 8000 |\n"
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as fh:
        fh.write(content)
        path = fh.name
    try:
        doc = _seed_document(session, path)
        vector = _FakeVector()
        _patch_document_task_env(monkeypatch, facade, vector)

        asyncio.run(
            document_tasks.process_document_async(
                str(doc.id), path, "kb-1", "task-1", None, None
            )
        )
        runs = list(
            session.scalars(
                select(DocumentIngestionRun).order_by(DocumentIngestionRun.document_version)
            ).all()
        )
        assert len(runs) == 1
        first = runs[0]
        assert first.document_version == 1
        assert first.status == "completed"
        assert first.parser_type == "markdown_text"
        assert first.parse_status == "parsed"
        assert first.source_sha256 and first.parsed_sha256
        assert first.chunk_strategy == "markdown"
        assert first.chunk_count == doc.chunks_count > 0
        assert first.vector_write_status == "written"
        first_chunks = list(
            session.scalars(
                select(DocumentChunkProvenance)
                .where(DocumentChunkProvenance.run_id == first.id)
                .order_by(DocumentChunkProvenance.chunk_index)
            ).all()
        )
        assert len(first_chunks) == first.chunk_count
        assert all(chunk.vector_id and chunk.vector_id.startswith("vec-v1-") for chunk in first_chunks)
        assert any(chunk.structure_kind == "table_row" for chunk in first_chunks)
        assert any(
            chunk.source_location and "section" in chunk.source_location
            for chunk in first_chunks
        )
        # 溯源表不保存正文：列里没有正文，内容摘要可核对
        assert "content" not in DocumentChunkProvenance.__table__.columns
        first_vector_ids = {chunk.vector_id for chunk in first_chunks}
        first_content_hashes = {chunk.content_sha256 for chunk in first_chunks}

        # 同一文档重新入库：版本递增，新旧运行与向量记录可区分
        asyncio.run(
            document_tasks.process_document_async(
                str(doc.id), path, "kb-1", "task-2", None, None
            )
        )
        runs = list(
            session.scalars(
                select(DocumentIngestionRun).order_by(DocumentIngestionRun.document_version)
            ).all()
        )
        assert [run.document_version for run in runs] == [1, 2]
        assert runs[0].id != runs[1].id
        second_chunks = list(
            session.scalars(
                select(DocumentChunkProvenance).where(
                    DocumentChunkProvenance.run_id == runs[1].id
                )
            ).all()
        )
        second_vector_ids = {chunk.vector_id for chunk in second_chunks}
        assert second_vector_ids and not (first_vector_ids & second_vector_ids)
        assert all(vid.startswith("vec-v2-") for vid in second_vector_ids)
        # 内容摘要相同（文本未变），但归属 run/版本与向量 ID 不同
        assert {chunk.content_sha256 for chunk in second_chunks} == first_content_hashes

        loaded = asyncio.run(prov.load_document_provenance(facade, str(doc.id)))
        assert loaded["provenance_status"] in {"known", "partial"}
        assert loaded["document_version"] == 2
        assert [v["document_version"] for v in loaded["versions"]] == [2, 1]
        assert len(loaded["chunks"]) == runs[1].chunk_count
        old = asyncio.run(
            prov.load_document_provenance(facade, str(doc.id), version=1)
        )
        assert old["document_version"] == 1
        assert old["run_id"] == runs[0].id
        missing_version = asyncio.run(
            prov.load_document_provenance(facade, str(doc.id), version=99)
        )
        assert missing_version["provenance_status"] == "unknown"
        assert missing_version["reason"] == "document_version_not_found"
        assert missing_version["versions"][0]["document_version"] == 2
    finally:
        os.unlink(path)


def test_process_document_records_parse_failure_and_empty_content(sqlite_env, monkeypatch):
    session, facade = sqlite_env
    # 1) 解析失败：文件不存在
    doc_fail = _seed_document(session, "/nonexistent/missing.md")
    vector = _FakeVector()
    _patch_document_task_env(monkeypatch, facade, vector)
    asyncio.run(
        document_tasks.process_document_async(
            str(doc_fail.id), "/nonexistent/missing.md", "kb-1", "task-fail", None, None
        )
    )
    failed_run = session.scalars(select(DocumentIngestionRun)).first()
    assert failed_run.status == "failed"
    assert failed_run.failure_stage == "parse"
    assert failed_run.failure_reason == "parse_error"
    assert failed_run.error_type in {"FileNotFoundError", "OSError"}
    assert doc_fail.processing_status == "failed"

    # 2) 空内容：不报错但记录 empty，不伪造切片/向量
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as fh:
        path = fh.name
    try:
        doc_empty = _seed_document(session, path)
        vector2 = _FakeVector()
        _patch_document_task_env(monkeypatch, facade, vector2)
        asyncio.run(
            document_tasks.process_document_async(
                str(doc_empty.id), path, "kb-1", "task-empty", None, None
            )
        )
        runs = list(
            session.scalars(
                select(DocumentIngestionRun)
                .where(DocumentIngestionRun.document_id == str(doc_empty.id))
                .order_by(DocumentIngestionRun.document_version)
            ).all()
        )
        assert len(runs) == 1
        empty_run = runs[0]
        assert empty_run.parse_status == "empty"
        assert empty_run.status == "empty"
        assert empty_run.outcome == "empty_content"
        assert empty_run.chunk_count == 0
        assert empty_run.vector_write_status == "skipped_empty"
        assert not list(
            session.scalars(
                select(DocumentChunkProvenance).where(
                    DocumentChunkProvenance.run_id == empty_run.id
                )
            ).all()
        )
    finally:
        os.unlink(path)


def test_add_provenance_objects_flushes_run_before_chunks_with_fk_enforced():
    """真实外键开启时，run 必须先于 chunk 落库，不能依赖 mapper 名称顺序。"""
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fk(dbapi_connection, _connection_record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    session = Session(engine)
    facade = _AsyncFacade(session)
    try:
        document_id = str(uuid.uuid4())
        manifest = [{"chunk_index": 0, "chunk_key": f"{document_id}#0"}]
        run_payload = prov.build_run_payload(
            document_id=document_id,
            document_version=1,
            chunk_manifest=manifest,
            status="processing",
            vector_write_status="pending",
        )
        run = prov.build_run_model(run_payload)
        chunks = prov.build_chunk_models(run.id, document_id, 1, manifest)
        assert asyncio.run(prov.add_provenance_objects(facade, [run, *chunks])) is True
        session.commit()
        assert session.scalar(select(func.count()).select_from(DocumentIngestionRun)) == 1
        assert session.scalar(select(func.count()).select_from(DocumentChunkProvenance)) == 1
        stored = session.scalar(select(DocumentChunkProvenance))
        assert stored is not None and stored.run_id == run.id
    finally:
        session.close()
        engine.dispose()


def test_load_provenance_history_without_records_returns_unknown(sqlite_env):
    _session, facade = sqlite_env
    payload = asyncio.run(prov.load_document_provenance(facade, "historical-doc"))
    assert payload["provenance_status"] == "unknown"
    assert payload["reason"] == "no_ingestion_provenance_record"
    assert payload["chunks"] == []
    assert payload["versions"] == []
    assert "parser" in payload["unknown_fields"]


def test_provenance_migration_revision_chain_and_calls(monkeypatch):
    backend_root = Path(__file__).resolve().parents[1]
    migration_path = (
        backend_root
        / "alembic"
        / "versions"
        / "f3a4b5c6d7e8_add_document_ingestion_provenance.py"
    )
    spec = importlib.util.spec_from_file_location("provenance_migration", migration_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "f3a4b5c6d7e8"
    assert module.down_revision == "e2f3a4b5c6d7"
    calls = []

    class FakeOp:
        @staticmethod
        def create_table(name, *columns, **kwargs):
            calls.append(("create_table", name))

        @staticmethod
        def drop_table(name):
            calls.append(("drop_table", name))

        @staticmethod
        def create_index(name, table, columns, **kwargs):
            calls.append(("create_index", name))

        @staticmethod
        def drop_index(name, table_name=None, **kwargs):
            calls.append(("drop_index", name))

    monkeypatch.setattr(module, "op", FakeOp)
    module.upgrade()
    assert [c[1] for c in calls if c[0] == "create_table"] == [
        "document_ingestion_runs",
        "document_chunk_provenance",
    ]
    calls.clear()
    module.downgrade()
    assert [c[1] for c in calls if c[0] == "drop_table"] == [
        "document_chunk_provenance",
        "document_ingestion_runs",
    ]
