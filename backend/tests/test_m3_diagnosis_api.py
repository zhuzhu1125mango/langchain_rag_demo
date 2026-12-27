"""M3-03 只读诊断接口契约测试（POST /api/traces/{trace_id}/diagnosis）。

覆盖：
- T16 共享夹具端到端契约（与纯函数 diagnose_retrieval_failure 输出一致）；
- 身份 / Trace 归属 / 文档归属 / 知识库权限分层（401/404/403）；
- 普通 RAG 与 Agent 多次检索调用选择（未指定歧义、retrieval_id/call_id 精确指定）；
- 旧记录无证据、无标注、缺溯源、显式版本不存在、证据不足等返回语义；
- 伪造证据 / 服务器路径 / 跨文档 chunk_key 拒绝（422），响应不泄露正文、路径与内部 details；
- 全程只读（无 add/delete/commit/flush/rollback、仅 SELECT）。
"""

from __future__ import annotations

import json
import uuid
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from src.api.trace import create_trace_diagnosis, router as trace_router
from src.auth import CurrentUser, get_current_user
from src.config import settings
from src.database import get_db
from src.models.document import Document
from src.models.document_provenance import DocumentChunkProvenance, DocumentIngestionRun
from src.models.knowledge_base import KnowledgeBase
from src.models.request_trace import RequestTrace
from src.project_assistant.diagnostics import diagnose_retrieval_failure
from src.schemas.diagnosis import TraceDiagnosisRequest, TraceDiagnosisResponse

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
    """只支持 get/execute 的内存库替身；任何写操作立即失败。"""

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
        self.get_calls = 0
        self.statements: List[str] = []
        self.forbidden_writes: List[str] = []

    def _assert_clean(self):
        assert not self.forbidden_writes, f"只读接口执行了写操作：{self.forbidden_writes}"

    def add(self, *_args, **_kwargs):
        self.forbidden_writes.append("add")
        raise AssertionError("read-only endpoint called db.add")

    def add_all(self, *_args, **_kwargs):
        self.forbidden_writes.append("add_all")
        raise AssertionError("read-only endpoint called db.add_all")

    def delete(self, *_args, **_kwargs):
        self.forbidden_writes.append("delete")
        raise AssertionError("read-only endpoint called db.delete")

    def merge(self, *_args, **_kwargs):
        self.forbidden_writes.append("merge")
        raise AssertionError("read-only endpoint called db.merge")

    async def commit(self):
        self.forbidden_writes.append("commit")
        raise AssertionError("read-only endpoint called db.commit")

    async def flush(self):
        self.forbidden_writes.append("flush")
        raise AssertionError("read-only endpoint called db.flush")

    async def get(self, model, pk):
        self.get_calls += 1
        key = str(pk)
        if model is RequestTrace:
            return next((t for t in self.traces if str(t.id) == key), None)
        if model is Document:
            return next((d for d in self.docs if str(d.id) == key), None)
        raise AssertionError(f"unexpected db.get model: {model}")

    async def execute(self, stmt, *_args, **_kwargs):
        self.statements.append(str(stmt))
        entity = stmt.column_descriptions[0]["entity"] if stmt.column_descriptions else None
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
                kb for kb in self.kbs
                if str(kb.id) in wanted and (owner is None or kb.owner_id == owner)
            ]
            # validate_kb_ownership 执行 `for row in result.scalars()`（str UUID 集合）
            return _Result([str(kb.id) for kb in matched], scalar_values=True)
        raise AssertionError(f"unexpected execute entity: {entity}")


def _make_kb(kb_id: str = KB_UUID, owner_id: str = "user-a") -> KnowledgeBase:
    return KnowledgeBase(id=uuid.UUID(kb_id), name="产品手册", owner_id=owner_id)


def _make_doc(doc_uuid: str = DOC_UUID, owner_id: str = "user-a", kb_id: str = KB_UUID) -> Document:
    return Document(
        id=uuid.UUID(doc_uuid),
        filename="rag-architecture.md",
        file_path="/srv/secret-storage/internal/rag-architecture.md",
        file_type="md",
        size=4096,
        kb_id=uuid.UUID(kb_id),
        owner_id=owner_id,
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
        retrieval_evidence=_t16_evidence(),
        created_at=datetime(2026, 12, 26, 1, 30, 0, tzinfo=timezone.utc),
    )
    defaults.update(kwargs)
    return RequestTrace(**defaults)


def _make_run(
    version: int,
    created_at: datetime,
    *,
    completed_at: Optional[datetime] = None,
    doc_id: str = DOC_UUID,
    status: str = "completed",
    parse_status: str = "parsed",
    failure_stage: Optional[str] = None,
    failure_reason: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
) -> DocumentIngestionRun:
    return DocumentIngestionRun(
        id=f"run-{doc_id[:8]}-v{version}-{uuid.uuid4().hex[:6]}",
        document_id=doc_id,
        document_version=version,
        status=status,
        outcome="success" if status == "completed" else "failed",
        failure_stage=failure_stage,
        failure_reason=failure_reason,
        source_sha256="a" * 64,
        source_size=4096,
        source_file_type="md",
        parser_type="markdown_text",
        parser_version="1",
        parse_status=parse_status,
        parsed_chars=1200,
        parsed_sha256="b" * 64,
        parsed_document_count=1,
        chunk_strategy="markdown",
        chunk_size=500,
        chunk_overlap=50,
        chunk_count=4,
        chunk_status="completed",
        dropped_count=0,
        drop_reasons=[],
        truncated=False,
        truncation_reasons=[],
        vector_write_status="written",
        vector_count=4,
        details=details if details is not None else {"internal_note": "INTERNAL-DETAILS-TOKEN"},
        created_at=created_at,
        completed_at=completed_at if completed_at is not None else created_at,
    )


def _make_chunks(run: DocumentIngestionRun, count: int = 5) -> List[DocumentChunkProvenance]:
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
        for i in range(count)
    ]


def _client(db: FakeReadOnlyDb, user: Optional[CurrentUser]) -> TestClient:
    app = FastAPI()
    app.include_router(trace_router, prefix="/api")

    async def override_db():
        yield db

    async def override_user():
        return user

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = override_user
    return TestClient(app)


def _seed_default(*, doc_id: str = DOC_UUID, evidence=None, version: int = 1, run_created=None):
    doc = _make_doc(doc_id)
    kb = _make_kb()
    run_ts = run_created or datetime(2026, 12, 26, 1, 0, 0, tzinfo=timezone.utc)
    run = _make_run(version, run_ts, doc_id=doc_id)
    trace = _make_trace(
        id=TRACE_ID,
        retrieval_evidence=_t16_evidence() if evidence is None else evidence,
    )
    if doc_id != DOC_UUID:
        trace.retrieval_evidence = _replace_doc_id(trace.retrieval_evidence, doc_id)
    return (
        FakeReadOnlyDb(
            traces=[trace],
            docs=[doc],
            kbs=[kb],
            runs=[run],
            chunks=_make_chunks(run),
        ),
        trace,
    )


def _replace_doc_id(node: Any, new_doc_id: str) -> Any:
    if isinstance(node, str):
        return node.replace(DOC_UUID, new_doc_id)
    if isinstance(node, list):
        return [_replace_doc_id(x, new_doc_id) for x in node]
    if isinstance(node, dict):
        return {k: _replace_doc_id(v, new_doc_id) for k, v in node.items()}
    return node


# ---------------------------------------------------------------------------
# 1. T16 端到端契约对照
# ---------------------------------------------------------------------------


def test_t16_http_contract_matches_pure_function_and_response_schema():
    db, _ = _seed_default()
    with _client(db, USER_A) as client:
        resp = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"retrieval_id": "r1", "document_id": DOC_UUID, "chunk_index": 3},
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    validated = TraceDiagnosisResponse.model_validate(body)
    assert validated.mode == "recorded_trace"
    assert validated.is_simulation is False

    # 纯函数直接跑同一份 T16 证据 + 同一标注，结论一致（HTTP 只是鉴权与加载外壳）
    direct = diagnose_retrieval_failure(
        _t16_evidence(),
        {
            "retrieval_id": "r1",
            "document_id": DOC_UUID,
            "chunk_key": f"{DOC_UUID}#3",
            "chunk_index": 3,
            "answer_text": _make_trace().final_answer,
        },
    )
    assert body["diagnosis"]["conclusion"] == direct["conclusion"] == "first_missing"
    assert body["diagnosis"]["first_missing"] == direct["first_missing"] == "rerank_window_truncation"
    assert body["diagnosis"]["detail"] == direct["detail"]
    assert body["diagnosis"]["detail"]["target_rank"] == 4
    assert body["diagnosis"]["detail"]["rerank_window"] == 3
    assert body["provenance"]["document_version"] == 1
    assert body["provenance"]["version_basis"] == "at_trace_time"
    assert body["provenance"]["provenance_status"] == "known"
    db._assert_clean()


# ---------------------------------------------------------------------------
# 2. 身份、Trace / 文档 / 知识库归属与权限
# ---------------------------------------------------------------------------


def test_unauthenticated_and_missing_or_cross_user_trace():
    db, _ = _seed_default()
    with _client(db, CurrentUser(user_id="anon", is_authenticated=False)) as client:
        assert client.post(f"/api/traces/{TRACE_ID}/diagnosis", json={}).status_code == 401

    # Trace 不存在 → 404
    with _client(db, USER_A) as client:
        assert client.post("/api/traces/nonexistent/diagnosis", json={}).status_code == 404
    # 他人 Trace → 404（不暴露存在性）
    with _client(db, USER_B) as client:
        assert client.post(f"/api/traces/{TRACE_ID}/diagnosis", json={}).status_code == 404
    # 历史 user_id=None 记录：普通用户不可见，开发 default 可见
    db_null, _ = _seed_default()
    db_null.traces[0].user_id = None
    with _client(db_null, USER_A) as client:
        assert client.post(f"/api/traces/{TRACE_ID}/diagnosis", json={}).status_code == 404


@pytest.mark.skipif(settings.IN_DOCKER, reason="dev default 非 Docker 规则")
def test_default_user_can_diagnose_legacy_null_owner_trace():
    db, _ = _seed_default()
    db_null_trace = db.traces[0]
    db_null_trace.user_id = None
    default_user = CurrentUser(user_id="default", is_authenticated=True)
    with _client(db, default_user) as client:
        assert client.post(f"/api/traces/{TRACE_ID}/diagnosis", json={}).status_code == 200


def test_document_and_knowledge_base_permissions():
    # 目标文档属于他人 → 403（require_owner，非 default 用户）
    db, _ = _seed_default()
    db.docs[0].owner_id = "user-b"
    with _client(db, USER_A) as client:
        r = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"document_id": DOC_UUID, "chunk_index": 3},
        )
        assert r.status_code == 403

    # 文档 owner 与 KB owner 不一致或 KB 属于他人 → 知识库权限拒绝 403（validate_kb_ownership）
    db2, _ = _seed_default()
    db2.kbs[0].owner_id = "user-b"
    with _client(db2, USER_A) as client:
        r2 = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"document_id": DOC_UUID, "chunk_index": 3},
        )
        assert r2.status_code == 403

    # 目标文档不存在 → 404（区别于权限与证据不足）
    db3, _ = _seed_default()
    other_uuid = "99999999-8888-4777-8666-555555555555"
    with _client(db3, USER_A) as client:
        r3 = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"document_id": other_uuid, "chunk_index": 3},
        )
        assert r3.status_code == 404


# ---------------------------------------------------------------------------
# 3. 多检索调用选择与证据不足场景
# ---------------------------------------------------------------------------


def _agent_multi_evidence() -> Dict[str, Any]:
    base = _t16_evidence()
    second = deepcopy(base)
    # 第二次 Agent 调用：目标已正常召回且进入上下文（与 r1 的窗口截断结果不同）
    for st in second["stages"]:
        if st["name"] == "fusion":
            for c in st["candidates"]:
                if c["candidate_id"] == f"{DOC_UUID}#3":
                    c["rank"] = 1
                    c["disposition"] = "passed"
        if st["name"] == "rerank":
            for c in st["candidates"]:
                if c["candidate_id"] == f"{DOC_UUID}#3":
                    c["rank"] = 1
                    c["score"] = 0.91
                    c["disposition"] = "passed"
        st["retrieval_id"] = "r2"
    merged_stages = base["stages"] + second["stages"]
    r2_meta = {
        "retrieval_id": "r2",
        "path": "agent_kb_search",
        "call_id": "agent_step1_call2",
        "round": 1,
        "tool_name": "kb_search",
        "status": "done",
        "context": {"status": "included", "count": 1, "candidate_keys": [f"{DOC_UUID}#3"]},
    }
    base["retrievals"][0]["path"] = "pipeline_kb"
    base["retrievals"].append(r2_meta)
    base["stages"] = merged_stages
    base["context"] = {"status": "included", "count": 1, "candidate_keys": [f"{DOC_UUID}#3"]}
    return base


def test_agent_multiple_calls_ambiguous_then_explicit_retrieval_id():
    evidence = _agent_multi_evidence()
    db, _ = _seed_default(evidence=evidence)
    with _client(db, USER_A) as client:
        # 不指定调用：返回 200 + unknown / ambiguous_retrieval_call 与可选调用列表
        ambiguous = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"document_id": DOC_UUID, "chunk_index": 3},
        ).json()["diagnosis"]
        assert ambiguous["conclusion"] == "unknown"
        assert ambiguous["reason"] == "ambiguous_retrieval_call"
        assert ambiguous["evidence_status"] == "insufficient"
        assert len(ambiguous["available_retrievals"]) == 2

        # 指定 path=agent_kb_search 只有 1 个 → 选中该 Agent 调用
        by_path = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"path": "agent_kb_search", "document_id": DOC_UUID, "chunk_index": 3},
        ).json()["diagnosis"]
        assert by_path["retrieval"]["retrieval_id"] == "r2"
        assert by_path["retrieval"]["path"] == "agent_kb_search"

        # 按 call_id 指定 → 同样选中 r2
        by_call = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"call_id": "agent_step1_call2", "document_id": DOC_UUID, "chunk_index": 3},
        ).json()["diagnosis"]
        assert by_call["retrieval"]["retrieval_id"] == "r2"

        # 指定 r1 → T16 窗口截断结论
        by_rid = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"retrieval_id": "r1", "document_id": DOC_UUID, "chunk_index": 3},
        ).json()["diagnosis"]
        assert by_rid["first_missing"] == "rerank_window_truncation"


def _post_diagnosis(client: TestClient, **payload: Any):
    return client.post(f"/api/traces/{TRACE_ID}/diagnosis", json=payload)


def test_selected_call_identity_is_isolated_from_other_call():
    """M3-03a 反例：只改 r2 候选身份，不得改变选定 r1 的版本绑定或 HTTP 状态。"""
    evidence = _multi_evidence_with_call_ids()
    evidence = _inject_call_identity(evidence, "r1", vector_id="vec-3", sha_prefix="3" * 16)
    evidence = _inject_call_identity(evidence, "r2", vector_id="vec-other", sha_prefix="4" * 16)
    db, _ = _seed_default(evidence=evidence)
    with _client(db, USER_A) as client:
        for selector in (
            {"retrieval_id": "r1"},
            {"path": "pipeline_kb"},
            {"call_id": "pipeline_call1"},
        ):
            auto = _post_diagnosis(client, **selector, document_id=DOC_UUID, chunk_index=3)
            assert auto.status_code == 200, auto.text
            body = auto.json()
            assert body["provenance"]["document_version"] == 1
            assert body["provenance"]["version_basis"] == "at_trace_time"
            assert body["provenance"]["provenance_status"] == "known"
            assert body["diagnosis"]["retrieval"]["retrieval_id"] == "r1"
            assert body["diagnosis"]["first_missing"] == "rerank_window_truncation"

            explicit = _post_diagnosis(
                client,
                **selector,
                document_id=DOC_UUID,
                chunk_index=3,
                document_version=1,
            )
            assert explicit.status_code == 200, explicit.text
            explicit_body = explicit.json()
            assert explicit_body["provenance"]["document_version"] == 1
            assert explicit_body["provenance"]["version_basis"] == "explicit"
            assert explicit_body["diagnosis"]["first_missing"] == "rerank_window_truncation"
    db._assert_clean()


def test_other_call_identity_does_not_affect_selected_r2():
    """对称方向：选中 r2 时只取 r2 身份，r1 被改成冲突身份不影响 r2。"""
    evidence = _multi_evidence_with_call_ids()
    evidence = _inject_call_identity(evidence, "r2", vector_id="vec-3", sha_prefix="3" * 16)
    evidence = _inject_call_identity(evidence, "r1", vector_id="vec-bad", sha_prefix="4" * 16)
    db, _ = _seed_default(evidence=evidence)
    with _client(db, USER_A) as client:
        for selector in (
            {"retrieval_id": "r2"},
            {"path": "agent_kb_search"},
            {"call_id": "agent_step1_call2"},
        ):
            auto = _post_diagnosis(client, **selector, document_id=DOC_UUID, chunk_index=3)
            assert auto.status_code == 200, auto.text
            body = auto.json()
            assert body["provenance"]["document_version"] == 1
            assert body["provenance"]["version_basis"] == "at_trace_time"
            assert body["provenance"]["provenance_status"] == "known"
            assert body["diagnosis"]["retrieval"]["retrieval_id"] == "r2"

            explicit = _post_diagnosis(
                client,
                **selector,
                document_id=DOC_UUID,
                chunk_index=3,
                document_version=1,
            )
            assert explicit.status_code == 200, explicit.text
            assert explicit.json()["provenance"]["version_basis"] == "explicit"
    db._assert_clean()


def test_multi_call_unselected_remains_ambiguous_without_binding_or_defaulting():
    evidence = _multi_evidence_with_call_ids()
    evidence = _inject_call_identity(evidence, "r1", vector_id="vec-3", sha_prefix="3" * 16)
    evidence = _inject_call_identity(evidence, "r2", vector_id="vec-3", sha_prefix="3" * 16)
    db, _ = _seed_default(evidence=evidence)
    with _client(db, USER_A) as client:
        resp = _post_diagnosis(client, document_id=DOC_UUID, chunk_index=3)
        assert resp.status_code == 200
        body = resp.json()
        diag = body["diagnosis"]
        assert diag["conclusion"] == "unknown"
        assert diag["reason"] == "ambiguous_retrieval_call"
        assert diag["evidence_status"] == "insufficient"
        assert diag["retrieval"] is None
        assert len(diag["available_retrievals"]) == 2
        prov = body["provenance"]
        assert prov["document_version"] is None
        assert prov["version_basis"] == "retrieval_call_unresolved"
        assert prov["provenance_status"] == "unknown"
        assert prov["reason"] == "ambiguous_retrieval_call"

        # 多调用歧义下显式版本也不得被当作历史事实绑定，诊断仍保留歧义
        explicit = _post_diagnosis(
            client, document_id=DOC_UUID, chunk_index=3, document_version=1
        )
        assert explicit.status_code == 200, explicit.text
        explicit_body = explicit.json()
        assert explicit_body["provenance"]["document_version"] is None
        assert explicit_body["provenance"]["version_basis"] == "retrieval_call_unresolved"
        assert explicit_body["diagnosis"]["reason"] == "ambiguous_retrieval_call"
        assert (explicit_body["diagnosis"].get("ingestion") or {}).get("document_version") is None

        # 指定不存在的调用：保留对应机器可读原因，不默认首条
        for selector, reason in (
            ({"retrieval_id": "r9"}, "retrieval_not_found"),
            ({"call_id": "missing-call"}, "retrieval_call_not_found"),
            ({"path": "missing_path"}, "retrieval_path_not_found"),
        ):
            missing = _post_diagnosis(client, **selector, document_id=DOC_UUID, chunk_index=3)
            assert missing.status_code == 200, missing.text
            missing_body = missing.json()
            assert missing_body["diagnosis"]["reason"] == reason
            assert missing_body["provenance"]["version_basis"] == "retrieval_call_unresolved"
            assert missing_body["provenance"]["reason"] == reason
            assert missing_body["provenance"]["document_version"] is None
    db._assert_clean()


def test_call_order_swap_preserves_selection_identity_and_ambiguity():
    evidence = _multi_evidence_with_call_ids()
    evidence = _inject_call_identity(evidence, "r1", vector_id="vec-3", sha_prefix="3" * 16)
    evidence = _inject_call_identity(evidence, "r2", vector_id="vec-other", sha_prefix="4" * 16)
    swapped = deepcopy(evidence)
    swapped["retrievals"] = list(reversed(swapped["retrievals"]))
    swapped["stages"] = list(reversed(swapped["stages"]))

    for candidate_evidence in (evidence, swapped):
        db, _ = _seed_default(evidence=candidate_evidence)
        with _client(db, USER_A) as client:
            r1 = _post_diagnosis(
                client, retrieval_id="r1", document_id=DOC_UUID, chunk_index=3
            )
            assert r1.status_code == 200, r1.text
            assert r1.json()["provenance"]["version_basis"] == "at_trace_time"
            assert r1.json()["diagnosis"]["retrieval"]["retrieval_id"] == "r1"
            assert r1.json()["diagnosis"]["first_missing"] == "rerank_window_truncation"

            r1_explicit = _post_diagnosis(
                client,
                retrieval_id="r1",
                document_id=DOC_UUID,
                chunk_index=3,
                document_version=1,
            )
            assert r1_explicit.status_code == 200, r1_explicit.text
            assert r1_explicit.json()["provenance"]["version_basis"] == "explicit"

            # 顺序互换后 r2 仍按 r2 自身身份判定，不混入 r1
            r2 = _post_diagnosis(
                client, path="agent_kb_search", document_id=DOC_UUID, chunk_index=3
            )
            assert r2.status_code == 200, r2.text
            assert r2.json()["diagnosis"]["retrieval"]["retrieval_id"] == "r2"
            assert r2.json()["provenance"]["version_basis"] == "identity_mismatch"
            r2_explicit = _post_diagnosis(
                client,
                call_id="agent_step1_call2",
                document_id=DOC_UUID,
                chunk_index=3,
                document_version=1,
            )
            assert r2_explicit.status_code == 409
            assert r2_explicit.json()["detail"]["reason"] == "vector_id_mismatch"

            ambiguous = _post_diagnosis(client, document_id=DOC_UUID, chunk_index=3)
            assert ambiguous.status_code == 200
            assert ambiguous.json()["diagnosis"]["reason"] == "ambiguous_retrieval_call"
            assert len(ambiguous.json()["diagnosis"]["available_retrievals"]) == 2
            assert ambiguous.json()["provenance"]["version_basis"] == "retrieval_call_unresolved"


def test_same_call_identity_conflict_is_not_masked_by_other_call():
    evidence = _multi_evidence_with_call_ids()
    # 在选定 r1 内部制造身份冲突：首个阶段 vec-3，其余阶段 vec-other
    first = True
    for stage in evidence["stages"]:
        if stage.get("retrieval_id") != "r1":
            continue
        for candidate in stage.get("candidates") or []:
            if candidate.get("candidate_id") == f"{DOC_UUID}#3":
                candidate["vector_id"] = "vec-3" if first else "vec-other"
                candidate["content_sha256_prefix"] = ("3" * 16) if first else ("4" * 16)
                first = False
    evidence = _inject_call_identity(evidence, "r2", vector_id="vec-3", sha_prefix="3" * 16)
    db, _ = _seed_default(evidence=evidence)
    with _client(db, USER_A) as client:
        auto = _post_diagnosis(client, retrieval_id="r1", document_id=DOC_UUID, chunk_index=3)
        assert auto.status_code == 200, auto.text
        body = auto.json()
        assert body["provenance"]["version_basis"] == "identity_mismatch"
        assert body["provenance"]["provenance_status"] == "unknown"
        assert body["diagnosis"]["first_missing"] == "rerank_window_truncation"

        explicit = _post_diagnosis(
            client,
            retrieval_id="r1",
            document_id=DOC_UUID,
            chunk_index=3,
            document_version=1,
        )
        assert explicit.status_code == 409
        detail = explicit.json()["detail"]
        assert detail["code"] == "document_version_identity_mismatch"
        assert detail["reason"] == "ambiguous_trace_identity"

        # 仅修改 r2 身份，r1 同调用冲突的结论与 HTTP 状态不变
        evidence2 = deepcopy(evidence)
        evidence2 = _inject_call_identity(evidence2, "r2", vector_id="vec-yet-another", sha_prefix="5" * 16)
        db2, _ = _seed_default(evidence=evidence2)
        with _client(db2, USER_A) as client:
            explicit2 = _post_diagnosis(
                client,
                retrieval_id="r1",
                document_id=DOC_UUID,
                chunk_index=3,
                document_version=1,
            )
            assert explicit2.status_code == 409
            assert explicit2.json()["detail"]["reason"] == "ambiguous_trace_identity"


def test_multi_call_selected_historical_time_and_future_version_rejection():
    evidence = _multi_evidence_with_call_ids()
    evidence = _inject_call_identity(evidence, "r1", vector_id="vec-3", sha_prefix="3" * 16)
    evidence = _inject_call_identity(evidence, "r2", vector_id="vec-other", sha_prefix="4" * 16)
    db, trace = _seed_default(
        evidence=evidence, run_created=datetime(2026, 12, 20, 1, 0, 0, tzinfo=timezone.utc)
    )
    run_v2 = _make_run(
        2,
        datetime(2026, 12, 27, 1, 0, 0, tzinfo=timezone.utc),
        status="failed",
        parse_status="failed",
        failure_stage="parse",
        failure_reason="parse_failed",
    )
    db.runs.append(run_v2)
    db.chunks.extend(_make_chunks(run_v2))
    with _client(db, USER_A) as client:
        auto = _post_diagnosis(client, retrieval_id="r1", document_id=DOC_UUID, chunk_index=3)
        assert auto.status_code == 200
        body = auto.json()
        assert body["provenance"]["document_version"] == 1
        assert body["provenance"]["version_basis"] == "at_trace_time"
        assert body["diagnosis"]["first_missing"] == "rerank_window_truncation"

        future = _post_diagnosis(
            client,
            retrieval_id="r1",
            document_id=DOC_UUID,
            chunk_index=3,
            document_version=2,
        )
        assert future.status_code == 409
        assert future.json()["detail"]["code"] == "document_version_not_established_at_trace_time"

        explicit_v1 = _post_diagnosis(
            client,
            retrieval_id="r1",
            document_id=DOC_UUID,
            chunk_index=3,
            document_version=1,
        )
        assert explicit_v1.status_code == 200
        assert explicit_v1.json()["provenance"]["version_basis"] == "explicit"

        # Trace 缺少可靠时间：选定 r1 也不把任何版本当作历史事实
        trace.created_at = None
        no_time = _post_diagnosis(client, retrieval_id="r1", document_id=DOC_UUID, chunk_index=3)
        assert no_time.status_code == 200
        no_time_body = no_time.json()
        assert no_time_body["provenance"]["version_basis"] == "trace_time_missing"
        assert no_time_body["provenance"]["reason"] == "trace_created_at_missing"
        assert no_time_body["provenance"]["document_version"] is None
        assert no_time_body["diagnosis"]["first_missing"] == "rerank_window_truncation"

        no_time_explicit = _post_diagnosis(
            client,
            retrieval_id="r1",
            document_id=DOC_UUID,
            chunk_index=3,
            document_version=1,
        )
        assert no_time_explicit.status_code == 409
        assert no_time_explicit.json()["detail"]["reason"] == "trace_time_missing"


def test_legacy_v1_evidence_selection_and_version_binding_compat():
    evidence = deepcopy(_t16_evidence())
    evidence["schema_version"] = 1
    evidence.pop("retrievals", None)
    for stage in evidence["stages"]:
        stage.pop("retrieval_id", None)
    evidence = _inject_call_identity(evidence, None, vector_id="vec-3", sha_prefix="3" * 16)
    db, _ = _seed_default(evidence=evidence)
    with _client(db, USER_A) as client:
        auto = _post_diagnosis(client, document_id=DOC_UUID, chunk_index=3)
        assert auto.status_code == 200, auto.text
        body = auto.json()
        assert body["diagnosis"]["retrieval"]["retrieval_id"] == "legacy"
        assert body["diagnosis"]["first_missing"] == "rerank_window_truncation"
        assert body["provenance"]["document_version"] == 1
        assert body["provenance"]["version_basis"] == "at_trace_time"

        explicit = _post_diagnosis(
            client, document_id=DOC_UUID, chunk_index=3, document_version=1
        )
        assert explicit.status_code == 200
        assert explicit.json()["provenance"]["version_basis"] == "explicit"
        assert explicit.json()["diagnosis"]["first_missing"] == "rerank_window_truncation"


def test_legacy_trace_missing_evidence_no_annotation_and_fact_only():
    db, trace = _seed_default(evidence=None)
    trace.retrieval_evidence = None
    trace.stages = [{"name": "kb_retrieval", "status": "done"}]
    with _client(db, USER_A) as client:
        legacy = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"document_id": DOC_UUID, "chunk_index": 3},
        ).json()["diagnosis"]
        assert legacy["conclusion"] == "unknown"
        assert legacy["evidence_status"] == "insufficient"

        # 无标注：不报错，返回 unknown / missing_target_annotation
        no_target = client.post(f"/api/traces/{TRACE_ID}/diagnosis", json={}).json()["diagnosis"]
        assert no_target["conclusion"] == "unknown"
        assert no_target["reason"] in {"retrieval_evidence_missing", "missing_target_annotation"}

    # 无目标但有证据 + 仅 fact：浏览器未提供 source_text/parsed_text，后端也不伪造文本 → unknown
    db2, _ = _seed_default()
    with _client(db2, USER_A) as client:
        fact_only = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"retrieval_id": "r1", "fact": "RAG 参数校验配置项"},
        ).json()
        assert fact_only["provenance"] is None
        assert fact_only["diagnosis"]["conclusion"] == "unknown"
        assert fact_only["diagnosis"]["evidence_status"] == "insufficient"
        # 只提交 document_id 不指定切片：不能定位具体 chunk，返回 target_chunk_not_specified
        doc_only = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"retrieval_id": "r1", "document_id": DOC_UUID},
        ).json()["diagnosis"]
        assert doc_only["conclusion"] == "unknown"
        assert doc_only["reason"] == "target_chunk_not_specified"


# ---------------------------------------------------------------------------
# 4. 文档版本选择、历史无溯源与缺失溯源
# ---------------------------------------------------------------------------


def test_document_version_selection_at_trace_time_and_missing_explicit_version():
    # v1 在 Trace 前完成，v2 在 Trace 之后重入库 → 不指定版本时选 v1（不拿新版本套旧 Trace）
    db, _ = _seed_default(run_created=datetime(2026, 12, 20, 1, 0, 0, tzinfo=timezone.utc))
    run_v2 = _make_run(2, datetime(2026, 12, 27, 1, 0, 0, tzinfo=timezone.utc), status="failed", parse_status="failed")
    db.runs.append(run_v2)
    db.chunks.extend(_make_chunks(run_v2))

    with _client(db, USER_A) as client:
        auto = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"retrieval_id": "r1", "document_id": DOC_UUID, "chunk_index": 3},
        ).json()
        assert auto["provenance"]["document_version"] == 1
        assert auto["provenance"]["version_basis"] == "at_trace_time"
        assert auto["provenance"]["available_versions"] == [2, 1]
        assert auto["diagnosis"]["first_missing"] == "rerank_window_truncation"

        # 显式指定未来 v2（晚于 Trace 的解析失败版本）→ 409 拒绝，不进入历史归因
        explicit_future = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"retrieval_id": "r1", "document_id": DOC_UUID, "chunk_index": 3, "document_version": 2},
        )
        assert explicit_future.status_code == 409
        detail = explicit_future.json()["detail"]
        assert detail["code"] == "document_version_not_established_at_trace_time"
        assert detail["reason"] == "started_after_trace"
        assert detail["requested_version"] == 2
        assert "parse" not in explicit_future.text

        # 显式指定 Trace 时已成立的 v1 → 历史对照允许，version_basis=explicit
        explicit_v1 = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"retrieval_id": "r1", "document_id": DOC_UUID, "chunk_index": 3, "document_version": 1},
        )
        assert explicit_v1.status_code == 200
        body_v1 = explicit_v1.json()
        assert body_v1["provenance"]["document_version"] == 1
        assert body_v1["provenance"]["version_basis"] == "explicit"
        assert body_v1["diagnosis"]["first_missing"] == "rerank_window_truncation"

        # 显式版本号不存在 → 404 目标无效（与无溯源的历史文档区分）
        missing = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"document_id": DOC_UUID, "chunk_index": 3, "document_version": 99},
        )
        assert missing.status_code == 404
        db._assert_clean()


# ---------------------------------------------------------------------------
# 4b. 历史时点归因：未来/未完成/无时间/身份不一致不得作为历史确定性依据
# ---------------------------------------------------------------------------


def _inject_target_identity(
    evidence: Dict[str, Any], *, vector_id: Optional[str] = None, sha_prefix: Optional[str] = None
) -> Dict[str, Any]:
    ev = deepcopy(evidence)
    for stage in ev.get("stages", []):
        for candidate in stage.get("candidates", []) or []:
            if candidate.get("candidate_id") == f"{DOC_UUID}#3":
                if vector_id is not None:
                    candidate["vector_id"] = vector_id
                if sha_prefix is not None:
                    candidate["content_sha256_prefix"] = sha_prefix
    return ev


def _inject_call_identity(
    evidence: Dict[str, Any],
    retrieval_id: Optional[str],
    *,
    vector_id: Optional[str] = None,
    sha_prefix: Optional[str] = None,
) -> Dict[str, Any]:
    """仅修改指定检索调用（retrieval_id=None 表示 v1/legacy 顶层阶段）内的目标候选身份。"""
    ev = deepcopy(evidence)
    for stage in ev.get("stages", []):
        stage_rid = stage.get("retrieval_id")
        if retrieval_id is not None and stage_rid != retrieval_id:
            continue
        if retrieval_id is None and stage_rid is not None:
            continue
        for candidate in stage.get("candidates", []) or []:
            if candidate.get("candidate_id") == f"{DOC_UUID}#3":
                if vector_id is not None:
                    candidate["vector_id"] = vector_id
                if sha_prefix is not None:
                    candidate["content_sha256_prefix"] = sha_prefix
    return ev


def _multi_evidence_with_call_ids() -> Dict[str, Any]:
    ev = _agent_multi_evidence()
    ev["retrievals"][0]["call_id"] = "pipeline_call1"
    return ev


def _replace_runs(db: FakeReadOnlyDb, runs: List[DocumentIngestionRun]) -> None:
    db.runs = list(runs)
    db.chunks = []
    for run in runs:
        db.chunks.extend(_make_chunks(run))


def test_future_only_version_is_not_used_for_historical_attribution():
    """反例 1：仅有晚于 Trace 的摄入版本 → 不得用其 parse_failed 解释历史 Trace。"""
    db, _ = _seed_default()
    run_v2 = _make_run(
        2,
        datetime(2026, 12, 27, 1, 0, 0, tzinfo=timezone.utc),
        status="failed",
        parse_status="failed",
        failure_stage="parse",
        failure_reason="parse_failed",
    )
    _replace_runs(db, [run_v2])

    with _client(db, USER_A) as client:
        resp = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"retrieval_id": "r1", "document_id": DOC_UUID, "chunk_index": 3},
        )
    assert resp.status_code == 200
    body = resp.json()
    prov = body["provenance"]
    assert prov["version_basis"] == "no_version_at_trace_time"
    assert prov["document_version"] is None
    assert prov["provenance_status"] == "unknown"
    assert prov["reason"] == "no_ingestion_run_established_at_trace_time"
    assert prov["latest_version"] == 2
    assert prov["available_versions"] == [2]
    diag = body["diagnosis"]
    # 请求自身证据仍独立证明窗口截断；未来版本的 parse_failed 不传入诊断
    assert diag["conclusion"] == "first_missing"
    assert diag["first_missing"] == "rerank_window_truncation"
    assert diag["evidence_status"] == "sufficient"
    assert diag["first_missing"] != "parse"
    assert diag["reason"] != "parse_failed"
    assert diag["ingestion"]["provenance_status"] == "unknown"
    assert diag["ingestion"]["document_version"] is None
    db._assert_clean()


def test_run_started_before_but_completed_after_trace_is_not_established():
    """反例 2：摄入提前启动但完成/失败晚于 Trace → 未在 Trace 时成立，不用于归因。"""
    trace_time = datetime(2026, 12, 26, 1, 30, 0, tzinfo=timezone.utc)
    run_v2 = _make_run(
        2,
        trace_time - timedelta(minutes=5),
        completed_at=datetime(2026, 12, 27, 1, 0, 0, tzinfo=timezone.utc),
        status="failed",
        parse_status="failed",
        failure_stage="parse",
        failure_reason="parse_failed",
    )

    # 仅该 run：无可绑定版本
    db, _ = _seed_default()
    _replace_runs(db, [run_v2])
    with _client(db, USER_A) as client:
        resp = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"retrieval_id": "r1", "document_id": DOC_UUID, "chunk_index": 3},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["provenance"]["version_basis"] == "no_version_at_trace_time"
    assert body["provenance"]["document_version"] is None
    assert body["provenance"]["reason"] == "no_ingestion_run_established_at_trace_time"
    assert body["diagnosis"]["first_missing"] == "rerank_window_truncation"
    assert body["diagnosis"]["first_missing"] != "parse"
    assert body["diagnosis"]["ingestion"]["provenance_status"] == "unknown"

    # v1 已在 Trace 前完成 + v2 启动早于 Trace 但次日才完成 → 仍选 v1 作为历史版本
    db2, _ = _seed_default(run_created=datetime(2026, 12, 20, 1, 0, 0, tzinfo=timezone.utc))
    db2.runs.append(run_v2)
    db2.chunks.extend(_make_chunks(run_v2))
    with _client(db2, USER_A) as client:
        auto = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"retrieval_id": "r1", "document_id": DOC_UUID, "chunk_index": 3},
        )
    assert auto.status_code == 200
    auto_body = auto.json()
    assert auto_body["provenance"]["document_version"] == 1
    assert auto_body["provenance"]["version_basis"] == "at_trace_time"
    assert auto_body["diagnosis"]["first_missing"] == "rerank_window_truncation"
    assert auto_body["diagnosis"]["ingestion"]["document_version"] == 1


def test_explicit_future_or_incomplete_version_is_rejected():
    """反例 3：显式指定未来/未完成版本 → 409 机器可读拒绝，不返回历史根因。"""
    db, trace = _seed_default(run_created=datetime(2026, 12, 20, 1, 0, 0, tzinfo=timezone.utc))
    future = _make_run(
        2,
        datetime(2026, 12, 27, 1, 0, 0, tzinfo=timezone.utc),
        status="failed",
        parse_status="failed",
        failure_stage="parse",
        failure_reason="parse_failed",
    )
    slow = _make_run(
        3,
        trace.created_at - timedelta(minutes=5),
        completed_at=datetime(2026, 12, 27, 2, 0, 0, tzinfo=timezone.utc),
        status="failed",
        parse_status="failed",
        failure_stage="parse",
        failure_reason="parse_failed",
    )
    unfinished = _make_run(4, trace.created_at - timedelta(minutes=1), status="processing", parse_status="parsing")
    unfinished.completed_at = None
    db.runs.extend([future, slow, unfinished])
    for run in (future, slow, unfinished):
        db.chunks.extend(_make_chunks(run))

    with _client(db, USER_A) as client:
        cases = [(2, "started_after_trace"), (3, "completed_after_trace"), (4, "run_completion_time_missing")]
        for version, expected_reason in cases:
            resp = client.post(
                f"/api/traces/{TRACE_ID}/diagnosis",
                json={"retrieval_id": "r1", "document_id": DOC_UUID, "chunk_index": 3, "document_version": version},
            )
            assert resp.status_code == 409, f"v{version} 应拒绝，实际 {resp.status_code}"
            detail = resp.json()["detail"]
            assert detail["code"] == "document_version_not_established_at_trace_time"
            assert detail["reason"] == expected_reason
            assert detail["requested_version"] == version
            assert "first_missing" not in resp.text

        # Trace 缺少时间时显式版本同样无法验证成立 → 409
        original_created = trace.created_at
        trace.created_at = None
        missing_time = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"retrieval_id": "r1", "document_id": DOC_UUID, "chunk_index": 3, "document_version": 1},
        )
        trace.created_at = original_created
        assert missing_time.status_code == 409
        assert missing_time.json()["detail"]["reason"] == "trace_time_missing"
        db._assert_clean()


def test_trace_without_reliable_time_does_not_bind_latest_version():
    """反例 4：Trace 缺少可靠时间 → 不绑定最新版本，仅用请求自身证据。"""
    db, trace = _seed_default()
    trace.created_at = None
    # 即使唯一版本解析失败，也不能在无时间信息时把它当作历史事实
    db.runs[0].status = "failed"
    db.runs[0].parse_status = "failed"
    db.runs[0].failure_stage = "parse"
    db.runs[0].failure_reason = "parse_failed"
    with _client(db, USER_A) as client:
        resp = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"retrieval_id": "r1", "document_id": DOC_UUID, "chunk_index": 3},
        )
    assert resp.status_code == 200
    body = resp.json()
    prov = body["provenance"]
    assert prov["version_basis"] == "trace_time_missing"
    assert prov["document_version"] is None
    assert prov["provenance_status"] == "unknown"
    assert prov["reason"] == "trace_created_at_missing"
    assert prov["available_versions"] == [1]
    diag = body["diagnosis"]
    assert diag["first_missing"] == "rerank_window_truncation"
    assert diag["first_missing"] != "parse"
    assert diag["evidence_status"] == "sufficient"
    assert diag["ingestion"]["provenance_status"] == "unknown"
    db._assert_clean()


def test_identity_mismatch_is_not_bound_and_matching_historical_version_is_selected():
    """已成立版本须与 Trace 中目标切片身份一致；不一致不绑定，可回退到身份一致的历史版本。"""
    trace_time = datetime(2026, 12, 26, 1, 30, 0, tzinfo=timezone.utc)

    # 1) 仅 v1 且身份冲突（Trace 记录的 vector_id 与版本清单不同）→ identity_mismatch，不传摄入
    evidence = _inject_target_identity(_t16_evidence(), vector_id="vec-trace-actual")
    db, _ = _seed_default(evidence=evidence)
    db.runs[0].status = "failed"
    db.runs[0].parse_status = "failed"
    db.runs[0].failure_stage = "parse"
    db.runs[0].failure_reason = "parse_failed"
    with _client(db, USER_A) as client:
        resp = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"retrieval_id": "r1", "document_id": DOC_UUID, "chunk_index": 3},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["provenance"]["version_basis"] == "identity_mismatch"
    assert body["provenance"]["document_version"] is None
    assert body["provenance"]["provenance_status"] == "unknown"
    assert body["provenance"]["reason"] == "no_established_version_matches_trace_identity"
    assert body["diagnosis"]["first_missing"] == "rerank_window_truncation"
    assert body["diagnosis"]["first_missing"] != "parse"

    # 2) v1/v2 都在 Trace 前完成，但只有 v1 的切片身份与 Trace 一致 → 选 v1 而不是较新的 v2
    evidence_v1 = _inject_target_identity(_t16_evidence(), vector_id="vec-3")
    db2, _ = _seed_default(evidence=evidence_v1, run_created=datetime(2026, 12, 20, 1, 0, 0, tzinfo=timezone.utc))
    run_v2 = _make_run(2, trace_time - timedelta(hours=2))
    db2.runs.append(run_v2)
    chunks_v2 = _make_chunks(run_v2)
    for chunk in chunks_v2:
        chunk.vector_id = f"vec-v2-{chunk.chunk_index}"
        chunk.content_sha256 = "f" * 64
    db2.chunks.extend(chunks_v2)
    with _client(db2, USER_A) as client:
        auto = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"retrieval_id": "r1", "document_id": DOC_UUID, "chunk_index": 3},
        )
    assert auto.status_code == 200
    auto_body = auto.json()
    assert auto_body["provenance"]["document_version"] == 1
    assert auto_body["provenance"]["version_basis"] == "at_trace_time"

    # 3) 显式指定身份冲突的 v2 → 409 机器可读拒绝
    with _client(db2, USER_A) as client:
        conflict = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"retrieval_id": "r1", "document_id": DOC_UUID, "chunk_index": 3, "document_version": 2},
        )
    assert conflict.status_code == 409
    detail = conflict.json()["detail"]
    assert detail["code"] == "document_version_identity_mismatch"
    assert detail["reason"] == "vector_id_mismatch"
    db._assert_clean()
    db2._assert_clean()


def test_identity_matched_by_content_sha256_prefix_and_missing_chunk_is_not_bound():
    """内容摘要前缀可作为身份：匹配则绑定；版本清单缺失目标切片则不能绑定。"""
    target_sha = "3" * 64
    matching_evidence = _inject_target_identity(_t16_evidence(), sha_prefix=target_sha[:16])
    db, _ = _seed_default(evidence=matching_evidence)
    with _client(db, USER_A) as client:
        matched = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"retrieval_id": "r1", "document_id": DOC_UUID, "chunk_index": 3},
        )
    assert matched.status_code == 200
    assert matched.json()["provenance"]["version_basis"] == "at_trace_time"
    assert matched.json()["provenance"]["document_version"] == 1

    # Trace 观测到目标切片身份，但版本清单里没有该切片 → 不绑定
    evidence_missing_chunk = _inject_target_identity(_t16_evidence(), sha_prefix="a" * 16)
    db2, _ = _seed_default(evidence=evidence_missing_chunk)
    db2.chunks = [chunk for chunk in db2.chunks if chunk.chunk_index != 3]
    with _client(db2, USER_A) as client:
        resp = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"retrieval_id": "r1", "document_id": DOC_UUID, "chunk_index": 3},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["provenance"]["version_basis"] == "identity_mismatch"
    assert body["provenance"]["document_version"] is None
    assert body["diagnosis"]["first_missing"] == "rerank_window_truncation"
    db._assert_clean()
    db2._assert_clean()


def test_historical_document_without_provenance_returns_unknown_not_forged():
    db, _ = _seed_default()
    db.runs = []
    db.chunks = []
    with _client(db, USER_A) as client:
        resp = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"retrieval_id": "r1", "document_id": DOC_UUID, "chunk_index": 3},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["provenance"]["provenance_status"] == "unknown"
        assert body["provenance"]["document_version"] is None
        assert body["provenance"]["version_basis"] == "none"
        assert body["provenance"]["available_versions"] == []
        # 无溯源时不会伪造解析失败/切片丢失；按检索证据定位（本例到重排窗口截断）或 unknown
        assert body["diagnosis"]["conclusion"] in {"first_missing", "unknown"}
        if body["diagnosis"]["conclusion"] == "first_missing":
            assert body["diagnosis"]["first_missing"] not in {"parse", "chunking", "indexing"}


# ---------------------------------------------------------------------------
# 5. 防伪造、敏感信息不泄露与 Schema 边界
# ---------------------------------------------------------------------------


def test_client_cannot_spoof_evidence_ingestion_or_server_paths():
    db, _ = _seed_default()
    forged_bodies = [
        {"retrieval_evidence": _t16_evidence()},
        {"evidence": {"stages": []}},
        {"stages": [{"name": "fake"}]},
        {"ingestion": {"parser": {"parse_status": "parsed"}}},
        {"provenance": {"provenance_status": "known"}},
        {"source_text": "伪造原文"},
        {"parsed_text": "伪造解析文本"},
        {"chunk_texts": [f"{DOC_UUID}#3"]},
        {"answer_text": "伪造回答"},
        {"file_path": "/etc/passwd"},
        {"source_path": "C:/Windows/System32/secrets.env"},
        {"fact": "正常事实", "model_api_key": "sk-test"},
    ]
    with _client(db, USER_A) as client:
        for extra in forged_bodies:
            body = {"document_id": DOC_UUID, "chunk_index": 3, **extra}
            resp = client.post(f"/api/traces/{TRACE_ID}/diagnosis", json=body)
            assert resp.status_code == 422, f"应拒绝伪造字段 {list(extra.keys())}，实际 {resp.status_code}"

        # 跨文档 chunk_key、非法 UUID、不一致 chunk_index、负版本号 → 422
        bad_targets = [
            {"document_id": DOC_UUID, "chunk_key": "99999999-8888-4777-8666-555555555555#3"},
            {"document_id": DOC_UUID, "chunk_index": 3, "chunk_key": f"{DOC_UUID}#4"},
            {"document_id": "doc-not-uuid", "chunk_index": 3},
            {"document_id": DOC_UUID, "document_version": 0},
            {"chunk_index": 3},  # 只有 chunk_index 无 document_id
        ]
        for bad in bad_targets:
            assert client.post(f"/api/traces/{TRACE_ID}/diagnosis", json=bad).status_code == 422


def test_response_never_leaks_server_paths_details_or_full_answer():
    db, _ = _seed_default()
    db.runs[0].details = {"source_path": "/srv/secret-storage/internal/rag-architecture.md", "token": "INTERNAL-DETAILS-TOKEN"}
    with _client(db, USER_A) as client:
        resp = client.post(
            f"/api/traces/{TRACE_ID}/diagnosis",
            json={"retrieval_id": "r1", "document_id": DOC_UUID, "chunk_index": 3},
        )
    assert resp.status_code == 200
    raw = resp.text
    assert "/srv/secret-storage" not in raw
    assert "INTERNAL-DETAILS-TOKEN" not in raw
    assert "SECRET-ANSWER-BODY" not in raw
    assert "file_path" not in raw


def test_request_schema_rejects_extra_fields_and_normalizes_target():
    with pytest.raises(ValidationError):
        TraceDiagnosisRequest.model_validate({"retrieval_evidence": {}})
    model = TraceDiagnosisRequest.model_validate(
        {"document_id": DOC_UUID.upper(), "chunk_key": f"{DOC_UUID}#03"}
    )
    assert model.document_id == DOC_UUID
    assert model.chunk_index == 3
    assert model.canonical_chunk_key == f"{DOC_UUID}#3"


async def test_direct_call_executes_only_selects_and_is_repeatable():
    db, trace = _seed_default()
    snapshot = deepcopy(trace.retrieval_evidence)
    req = TraceDiagnosisRequest.model_validate({"retrieval_id": "r1", "document_id": DOC_UUID, "chunk_index": 3})
    first = await create_trace_diagnosis(TRACE_ID, req, db=db, current_user=USER_A)
    second = await create_trace_diagnosis(TRACE_ID, req, db=db, current_user=USER_A)
    db._assert_clean()
    assert db.get_calls >= 2
    assert first["diagnosis"] == second["diagnosis"]
    assert trace.retrieval_evidence == snapshot


def test_unauthenticated_request_helper_direct():
    # 直接调用函数时未认证 → 401
    db, _ = _seed_default()
    anon = CurrentUser(user_id="anon", is_authenticated=False)
    with pytest.raises(HTTPException) as exc:
        import asyncio

        asyncio.run(create_trace_diagnosis(TRACE_ID, TraceDiagnosisRequest(), db=db, current_user=anon))
    assert exc.value.status_code == 401
