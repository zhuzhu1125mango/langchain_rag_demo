"""VIS-7A T16 前后端联调契约（真实 HTTP 路由，内存只读 DB 替身）。

覆盖：
- ``GET /api/traces/trace-t16`` 返回的 ``retrieval_evidence`` 与共享夹具
  ``tests/fixtures/t16_evidence_v2.json`` 完全一致，目标候选为合法文档 UUID
  ``11111111-2222-4333-8444-555555555555#3``（dense/sparse/fusion 第 4 名，重排窗口 3 未包含）；
- ``GET /api/traces/`` 列表的 ``has_retrieval_evidence`` 与记录一致（T16=true、旧记录=false）；
- ``POST /api/traces/trace-t16/diagnosis`` 以 UUID 目标（document_id+chunk_index 或 UUID chunk_key）
  走真实 HTTP 返回 ``first_missing=rerank_window_truncation``、``target_rank=4``、``rerank_window=3``；
- 非法/非 UUID 目标（如 ``doc-t16``、``chunk_key=doc-t16#3``）返回 422；
- 全程只读：不调用 add/commit/flush、不修改 Trace 证据，不依赖生产库。
"""

from __future__ import annotations

import json
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.trace import router as trace_router
from src.auth import CurrentUser, get_current_user
from src.database import get_db
from src.models.document import Document
from src.models.document_provenance import DocumentChunkProvenance, DocumentIngestionRun
from src.models.knowledge_base import KnowledgeBase
from src.models.request_trace import RequestTrace

DOC_UUID = "11111111-2222-4333-8444-555555555555"
KB_UUID = "22222222-3333-4444-8555-666666666666"
TRACE_ID = "trace-t16"
T16_JSON = Path(__file__).parent / "fixtures" / "t16_evidence_v2.json"

USER_A = CurrentUser(user_id="user-a", is_authenticated=True)
USER_B = CurrentUser(user_id="user-b", is_authenticated=True)


def _t16_evidence() -> Dict[str, Any]:
    return json.loads(T16_JSON.read_text(encoding="utf-8"))


class _Result:
    def __init__(self, items: List[Any], *, scalar_values: bool = False):
        self._items = items
        self._scalar_values = scalar_values

    def scalars(self):
        return self

    def __iter__(self):
        if self._scalar_values:
            return iter([str(x) for x in self._items])
        return iter(self._items)

    def all(self):
        if self._scalar_values:
            return [str(x) for x in self._items]
        return list(self._items)


class FakeReadOnlyDb:
    """只支持 get/execute/scalar 的内存库替身；任何写操作立即失败。"""

    def __init__(
        self,
        *,
        traces: Optional[List[RequestTrace]] = None,
        docs: Optional[List[Document]] = None,
        kbs: Optional[List[KnowledgeBase]] = None,
        runs: Optional[List[DocumentIngestionRun]] = None,
        chunks: Optional[List[DocumentChunkProvenance]] = None,
    ):
        self.traces = traces or []
        self.docs = docs or []
        self.kbs = kbs or []
        self.runs = runs or []
        self.chunks = chunks or []
        self.forbidden_writes: List[str] = []

    def _assert_clean(self):
        assert not self.forbidden_writes, f"只读链路执行了写操作：{self.forbidden_writes}"

    def add(self, *_args, **_kwargs):
        self.forbidden_writes.append("add")
        raise AssertionError("read-only endpoint called db.add")

    def add_all(self, *_args, **_kwargs):
        self.forbidden_writes.append("add_all")
        raise AssertionError("read-only endpoint called db.add_all")

    def delete(self, *_args, **_kwargs):
        self.forbidden_writes.append("delete")
        raise AssertionError("read-only endpoint called db.delete")

    async def commit(self):
        self.forbidden_writes.append("commit")
        raise AssertionError("read-only endpoint called db.commit")

    async def flush(self):
        self.forbidden_writes.append("flush")
        raise AssertionError("read-only endpoint called db.flush")

    async def scalar(self, _stmt):
        return len(self.traces)

    async def get(self, model, pk):
        key = str(pk)
        if model is RequestTrace:
            return next((t for t in self.traces if str(t.id) == key), None)
        if model is Document:
            return next((d for d in self.docs if str(d.id) == key), None)
        raise AssertionError(f"unexpected db.get model: {model}")

    async def execute(self, stmt, *_args, **_kwargs):
        entity = stmt.column_descriptions[0]["entity"] if stmt.column_descriptions else None
        if entity is RequestTrace:
            ordered = sorted(
                self.traces,
                key=lambda t: t.created_at or datetime.min.replace(tzinfo=timezone.utc),
                reverse=True,
            )
            return _Result(ordered)
        if entity is DocumentIngestionRun:
            params = stmt.compile().params
            doc_id = next((str(v) for k, v in params.items() if k.startswith("document_id") and isinstance(v, str)), None)
            return _Result([r for r in self.runs if doc_id is None or r.document_id == doc_id])
        if entity is DocumentChunkProvenance:
            params = stmt.compile().params
            run_id = next((str(v) for k, v in params.items() if k.startswith("run_id") and isinstance(v, str)), None)
            return _Result([c for c in self.chunks if run_id is None or c.run_id == run_id])
        if entity is KnowledgeBase:
            params = stmt.compile().params
            wanted = {str(v) for vals in params.values() if isinstance(vals, (list, tuple, set)) for v in vals}
            owner = next((v for k, v in params.items() if k.startswith("owner_id")), None)
            matched = [
                kb for kb in self.kbs if str(kb.id) in wanted and (owner is None or kb.owner_id == owner)
            ]
            return _Result([str(kb.id) for kb in matched], scalar_values=True)
        raise AssertionError(f"unexpected execute entity: {entity}")


def _make_kb() -> KnowledgeBase:
    return KnowledgeBase(id=uuid.UUID(KB_UUID), name="产品手册", owner_id="user-a")


def _make_doc() -> Document:
    return Document(
        id=uuid.UUID(DOC_UUID),
        filename="rag-architecture.md",
        file_path="/srv/secret-storage/internal/rag-architecture.md",
        file_type="md",
        size=4096,
        kb_id=uuid.UUID(KB_UUID),
        owner_id="user-a",
        status="published",
        processing_status="completed",
    )


def _make_trace(**kwargs) -> RequestTrace:
    defaults = dict(
        id=TRACE_ID,
        session_id="s-2",
        user_id="user-a",
        question="重排窗口为什么没有包含目标片段？",
        primary_mode="kb",
        final_answer="内部答案片段 SECRET-ANSWER-BODY，不应回传给诊断接口。",
        total_latency_ms=2380,
        fallback_triggered=False,
        stages=[
            {"name": "intent_route", "status": "done", "latency_ms": 11},
            {"name": "kb_retrieval", "status": "done", "latency_ms": 1410, "detail": {"rerank_pairs": 3}},
            {"name": "generate", "status": "done", "latency_ms": 959},
        ],
        token_usage={"prompt_tokens": 640, "completion_tokens": 128, "estimated": False},
        retrieval_evidence=_t16_evidence(),
        created_at=datetime(2026, 12, 26, 1, 30, 0, tzinfo=timezone.utc),
    )
    defaults.update(kwargs)
    return RequestTrace(**defaults)


def _make_run() -> DocumentIngestionRun:
    created = datetime(2026, 12, 20, 1, 0, 0, tzinfo=timezone.utc)
    return DocumentIngestionRun(
        id=f"run-{DOC_UUID[:8]}-v1",
        document_id=DOC_UUID,
        document_version=1,
        status="completed",
        outcome="success",
        failure_stage=None,
        failure_reason=None,
        source_sha256="a" * 64,
        source_size=4096,
        source_file_type="md",
        parser_type="markdown_text",
        parser_version="1",
        parse_status="parsed",
        parsed_chars=1200,
        parsed_sha256="b" * 64,
        parsed_document_count=1,
        chunk_strategy="markdown",
        chunk_size=500,
        chunk_overlap=50,
        chunk_count=5,
        chunk_status="completed",
        dropped_count=0,
        drop_reasons=[],
        truncated=False,
        truncation_reasons=[],
        vector_write_status="written",
        vector_count=5,
        details={"internal_note": "INTERNAL-DETAILS-TOKEN"},
        created_at=created,
        completed_at=created,
    )


def _make_chunks(run: DocumentIngestionRun) -> List[DocumentChunkProvenance]:
    return [
        DocumentChunkProvenance(
            id=str(uuid.uuid4()),
            run_id=run.id,
            document_id=run.document_id,
            document_version=run.document_version,
            chunk_index=i,
            chunk_key=f"{run.document_id}#{i}",
            vector_id=f"vec-{i}",
            content_sha256=f"{i}" * 64,
            content_chars=120,
            heading_path="架构",
            structure_kind="paragraph",
            source_location={"line_start": i * 10 + 1, "line_end": i * 10 + 9},
            location_status="known",
            location_missing_fields=[],
        )
        for i in range(5)
    ]


def _seed_default() -> FakeReadOnlyDb:
    run = _make_run()
    old_trace = _make_trace(
        id="trace-old-01",
        question="RAG 原理讨论中知识库命中了哪些内容？",
        retrieval_evidence=None,
        created_at=datetime(2026, 12, 20, 0, 15, 0, tzinfo=timezone.utc),
    )
    return FakeReadOnlyDb(
        traces=[_make_trace(), old_trace],
        docs=[_make_doc()],
        kbs=[_make_kb()],
        runs=[run],
        chunks=_make_chunks(run),
    )


def _client(db: FakeReadOnlyDb, user: Optional[CurrentUser] = USER_A) -> TestClient:
    app = FastAPI()
    app.include_router(trace_router, prefix="/api")

    async def override_db():
        yield db

    async def override_user():
        return user

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = override_user
    return TestClient(app)


def _stage(evidence: Dict[str, Any], name: str, retrieval_id: Optional[str] = "r1") -> Dict[str, Any]:
    for stage in evidence["stages"]:
        if stage.get("name") == name and (retrieval_id is None or stage.get("retrieval_id") == retrieval_id):
            return stage
    raise AssertionError(f"stage not found: {name}/{retrieval_id}")


def _candidate(stage: Dict[str, Any], candidate_id: str) -> Dict[str, Any]:
    for candidate in stage.get("candidates") or []:
        if candidate.get("candidate_id") == candidate_id:
            return candidate
    raise AssertionError(f"candidate not found in {stage.get('name')}: {candidate_id}")


def test_get_trace_t16_returns_shared_fixture_evidence_over_http():
    db = _seed_default()
    snapshot = deepcopy(db.traces[0].retrieval_evidence)
    with _client(db) as client:
        resp = client.get(f"/api/traces/{TRACE_ID}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["id"] == TRACE_ID
    evidence = body["retrieval_evidence"]
    # GET 详情返回的证据与共享夹具完全一致（含合法 UUID 目标候选）
    assert evidence == _t16_evidence()
    assert evidence["schema_version"] == 2
    assert evidence["retrievals"][0]["retrieval_id"] == "r1"
    assert evidence["retrievals"][0]["path"] == "pipeline_kb"

    target_id = f"{DOC_UUID}#3"
    fusion = _stage(evidence, "fusion")
    target_fusion = _candidate(fusion, target_id)
    assert target_fusion["rank"] == 4
    assert target_fusion["score_type"] == "rrf"
    assert target_fusion["score"] == 0.028169
    assert target_fusion["document_id"] == DOC_UUID
    assert target_fusion["chunk_index"] == 3
    assert target_fusion["heading_path"] == f"{DOC_UUID} > 章节 4"
    assert target_fusion["content_sha256_prefix"] == f"sha-{DOC_UUID}-3"
    assert fusion["detail"]["rerank_window"] == 3

    dense_target = _candidate(_stage(evidence, "dense_recall"), target_id)
    assert dense_target["rank"] == 4 and dense_target["score"] == 0.6205
    sparse_target = _candidate(_stage(evidence, "sparse_recall"), target_id)
    assert sparse_target["rank"] == 4 and sparse_target["score"] == 1.902

    rerank = _stage(evidence, "rerank")
    assert [c["candidate_id"] for c in rerank["candidates"]] == ["doc-a#0", "doc-b#4", "doc-c#1"]
    assert target_id not in [c["candidate_id"] for c in rerank["candidates"]]
    assert rerank["detail"]["rerank_pairs"] == 3
    # 未出现旧合成 ID
    assert "doc-t16" not in resp.text

    with _client(db) as client:
        list_resp = client.get("/api/traces/")
    assert list_resp.status_code == 200, list_resp.text
    items = {item["id"]: item for item in list_resp.json()["items"]}
    assert items[TRACE_ID]["has_retrieval_evidence"] is True
    assert items["trace-old-01"]["has_retrieval_evidence"] is False
    db._assert_clean()
    assert db.traces[0].retrieval_evidence == snapshot


def test_post_diagnosis_t16_uuid_target_reports_rerank_window_truncation():
    db = _seed_default()
    snapshot = deepcopy(db.traces[0].retrieval_evidence)
    with _client(db) as client:
        resp = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"retrieval_id": "r1", "document_id": DOC_UUID, "chunk_index": 3},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["mode"] == "recorded_trace"
        assert body["is_simulation"] is False
        diagnosis = body["diagnosis"]
        assert diagnosis["conclusion"] == "first_missing"
        assert diagnosis["first_missing"] == "rerank_window_truncation"
        assert diagnosis["detail"]["target_rank"] == 4
        assert diagnosis["detail"]["rerank_window"] == 3
        assert diagnosis["retrieval"]["retrieval_id"] == "r1"
        assert body["provenance"]["document_version"] == 1
        assert body["provenance"]["version_basis"] == "at_trace_time"

        # 等价 UUID chunk_key（<uuid>#3）同样被接受并得出相同结论
        by_chunk_key = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"retrieval_id": "r1", "chunk_key": f"{DOC_UUID}#3"},
        )
        assert by_chunk_key.status_code == 200, by_chunk_key.text
        key_diagnosis = by_chunk_key.json()["diagnosis"]
        assert key_diagnosis["first_missing"] == "rerank_window_truncation"
        assert key_diagnosis["detail"]["target_rank"] == 4
        assert key_diagnosis["detail"]["rerank_window"] == 3
    db._assert_clean()
    assert db.traces[0].retrieval_evidence == snapshot


def test_non_uuid_or_legacy_doc_t16_target_is_rejected_422():
    db = _seed_default()
    snapshot = deepcopy(db.traces[0].retrieval_evidence)
    invalid_bodies = [
        {"retrieval_id": "r1", "document_id": "doc-t16", "chunk_index": 3},
        {"retrieval_id": "r1", "chunk_key": "doc-t16#3"},
        {"retrieval_id": "r1", "document_id": "doc-t16", "chunk_key": "doc-t16#3"},
        {"retrieval_id": "r1", "document_id": DOC_UUID, "chunk_key": "doc-t16#3"},
        {"document_id": "doc-t16"},
    ]
    with _client(db) as client:
        for body in invalid_bodies:
            resp = client.post(f"/api/traces/{TRACE_ID}/diagnosis", json=body)
            assert resp.status_code == 422, f"{body} 应返回 422，实际 {resp.status_code}: {resp.text}"
            assert "first_missing" not in resp.text
    db._assert_clean()
    assert db.traces[0].retrieval_evidence == snapshot


def test_get_trace_t16_cross_user_and_missing_trace_stay_404():
    db = _seed_default()
    with _client(db, USER_B) as client:
        assert client.get(f"/api/traces/{TRACE_ID}").status_code == 404
        assert client.get("/api/traces/nonexistent").status_code == 404
    with _client(db, USER_A) as client:
        assert client.get("/api/traces/nonexistent").status_code == 404
    db._assert_clean()
