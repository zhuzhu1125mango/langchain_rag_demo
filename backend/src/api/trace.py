"""链路追踪查询 API - Trace API（P1-2 全链路 Trace 可视化）

提供单次问答链路的查询接口：
1. GET /api/traces          — 分页列表（按当前用户隔离，支持会话/时间范围过滤）
2. GET /api/traces/{trace_id} — 链路详情（分阶段耗时、token 用量、检索结果等）

隔离规则：JWT/API Key 用户只能看到 user_id 与自身匹配的记录；
开发模式默认用户（user_id="default"）额外可见 user_id 为 NULL 的历史记录。
"""

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from src.database import get_db
from src.auth import get_current_user, CurrentUser, require_owner
from src.models.document import Document
from src.models.document_provenance import DocumentChunkProvenance, DocumentIngestionRun
from src.models.request_trace import RequestTrace
from src.project_assistant.diagnostics import diagnose_retrieval_failure
from src.project_assistant.ingestion_provenance import (
    serialize_ingestion_run,
    serialize_unknown_provenance,
    serialize_version_summary,
)
from src.schemas.diagnosis import TraceDiagnosisRequest, TraceDiagnosisResponse
from src.utils.validators import validate_kb_ownership

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/traces", tags=["traces"])

# 列表返回的问题预览长度
_QUESTION_PREVIEW_LEN = 120


def _trace_user_filter(current_user: CurrentUser):
    """按当前用户构造 Trace 归属过滤条件。

    默认用户（开发模式匿名）可看到 user_id 为 NULL 的历史记录；
    JWT 用户只能看到自己的记录。
    """
    if current_user.user_id == "default":
        from sqlalchemy import or_

        return or_(RequestTrace.user_id.is_(None), RequestTrace.user_id == "default")
    return RequestTrace.user_id == current_user.user_id


def _serialize_summary(trace: RequestTrace) -> dict:
    """列表项摘要字段（不含大体积 JSON）。"""
    return {
        "id": trace.id,
        "session_id": trace.session_id,
        "question": (trace.question or "")[:_QUESTION_PREVIEW_LEN],
        "primary_mode": trace.primary_mode,
        "fallback_triggered": bool(trace.fallback_triggered),
        "total_latency_ms": trace.total_latency_ms,
        "stage_count": len(trace.stages) if trace.stages else 0,
        "has_retrieval_evidence": bool(getattr(trace, "retrieval_evidence", None)),
        "token_usage": trace.token_usage,
        "created_at": trace.created_at.isoformat() if trace.created_at else None,
    }


@router.get("/")
async def list_traces(
    session_id: Optional[str] = Query(None, description="按会话 ID 过滤"),
    start: Optional[datetime] = Query(None, description="起始时间（含）"),
    end: Optional[datetime] = Query(None, description="结束时间（含）"),
    limit: int = Query(20, ge=1, le=100, description="每页数量"),
    offset: int = Query(0, ge=0, description="偏移量"),
    db: AsyncSession = Depends(get_db),
    current_user: CurrentUser = Depends(get_current_user),
):
    """查询当前用户的链路追踪列表（按创建时间倒序分页）。"""
    conditions = [_trace_user_filter(current_user)]
    if session_id:
        conditions.append(RequestTrace.session_id == session_id)
    if start:
        conditions.append(RequestTrace.created_at >= start)
    if end:
        conditions.append(RequestTrace.created_at <= end)

    total = await db.scalar(select(func.count()).select_from(RequestTrace).where(*conditions))
    result = await db.execute(
        select(RequestTrace)
        .where(*conditions)
        .order_by(RequestTrace.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    items = [_serialize_summary(t) for t in result.scalars().all()]

    return {"total": int(total or 0), "items": items}


async def _get_owned_trace_or_404(
    db: AsyncSession, trace_id: str, current_user: CurrentUser
) -> RequestTrace:
    """按用户归属加载 Trace；跨用户/不存在统一 404（避免泄露存在性）。"""
    trace = await db.get(RequestTrace, trace_id)
    if trace is None:
        raise HTTPException(status_code=404, detail="链路记录不存在")

    owner_id = trace.user_id
    is_default_user = current_user.user_id == "default"
    if owner_id and owner_id != current_user.user_id:
        raise HTTPException(status_code=404, detail="链路记录不存在")
    if owner_id is None and not is_default_user:
        raise HTTPException(status_code=404, detail="链路记录不存在")
    return trace


def _utc_naive(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _select_provenance_run(
    runs: List[DocumentIngestionRun],
    *,
    trace_created_at: Optional[datetime],
    requested_version: Optional[int],
) -> Tuple[Optional[DocumentIngestionRun], str]:
    """选择本次诊断使用的摄入版本：显式版本优先，否则取 Trace 发生时刻已存在的最新版本。"""
    ordered = sorted(runs, key=lambda r: int(r.document_version), reverse=True)
    if requested_version is not None:
        found = next((r for r in ordered if int(r.document_version) == int(requested_version)), None)
        if found is None:
            raise HTTPException(status_code=404, detail="目标文档版本不存在")
        return found, "explicit"

    trace_ts = _utc_naive(trace_created_at)
    if trace_ts is not None:
        eligible = [
            r for r in ordered if _utc_naive(r.created_at) is not None and _utc_naive(r.created_at) <= trace_ts
        ]
        if eligible:
            return eligible[0], "at_trace_time"
        if ordered:
            # 所有已记录摄入都晚于 Trace：不能假装知道 Trace 当时的版本，退到最早记录版本并显式标注口径
            return ordered[-1], "earliest_recorded_after_trace"
    if ordered:
        return ordered[0], "latest_no_trace_time"
    return None, "none"


@router.post("/{trace_id}/diagnosis", response_model=TraceDiagnosisResponse)
async def create_trace_diagnosis(
    trace_id: str,
    payload: TraceDiagnosisRequest,
    db: AsyncSession = Depends(get_db),
    current_user: CurrentUser = Depends(get_current_user),
):
    """只读确定性检索失败定位（M3-03）。

    - 只执行 SELECT：证据取自服务端 Trace，溯源按用户权限从服务端库读取；
      不接收客户端伪造证据/正文/服务器路径，不调用大模型，不修改配置、索引或任何数据。
    - 状态码约定：401 未认证；403 目标文档或知识库无权限；404 Trace 不存在/越权或显式文档版本不存在；
      422 Schema 校验失败（含 extra 伪造字段）；200 包含证据不足 ``unknown/insufficient`` 与多调用歧义结果。
    """
    if not current_user.is_authenticated:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="请先登录")

    # 1) 先校验 Trace 归属（越权返回 404，与 GET /traces/{id} 一致）
    trace = await _get_owned_trace_or_404(db, trace_id, current_user)

    # 2) 若指定目标文档：校验文档与知识库权限，并加载对应版本溯源
    provenance_payload: Optional[Dict[str, Any]] = None
    provenance_summary: Optional[Dict[str, Any]] = None
    doc_id_str: Optional[str] = payload.document_id

    if doc_id_str is not None:
        doc = await db.get(Document, uuid.UUID(doc_id_str))
        if doc is None:
            raise HTTPException(status_code=404, detail="目标文档不存在")

        # 文档归属 + 所属知识库对象级权限（fail-closed）
        require_owner(doc.owner_id, current_user)
        if getattr(doc, "kb_id", None) is not None:
            await validate_kb_ownership(db, [str(doc.kb_id)], current_user)

        runs_result = await db.execute(
            select(DocumentIngestionRun).where(DocumentIngestionRun.document_id == doc_id_str)
        )
        runs: List[DocumentIngestionRun] = list(runs_result.scalars().all())
        selected_run, version_basis = _select_provenance_run(
            runs,
            trace_created_at=trace.created_at,
            requested_version=payload.document_version,
        )
        available_versions = sorted({int(r.document_version) for r in runs}, reverse=True)
        latest_version = max(available_versions) if available_versions else None

        if selected_run is None:
            # 历史文档没有任何溯源记录：按证据不足返回 unknown，不伪造历史解析/切片信息
            provenance_payload = serialize_unknown_provenance(doc_id_str)
            provenance_summary = {
                "document_id": doc_id_str,
                "document_version": None,
                "version_basis": "none",
                "provenance_status": provenance_payload["provenance_status"],
                "latest_version": None,
                "available_versions": available_versions,
                "reason": provenance_payload.get("reason"),
            }
        else:
            chunks_result = await db.execute(
                select(DocumentChunkProvenance).where(DocumentChunkProvenance.run_id == selected_run.id)
            )
            chunks = sorted(
                list(chunks_result.scalars().all()), key=lambda c: int(c.chunk_index)
            )
            provenance_payload = serialize_ingestion_run(selected_run, chunks)
            provenance_payload["versions"] = [serialize_version_summary(r) for r in runs]
            provenance_payload["latest_version"] = latest_version
            # 不把内部 details（可能含部署相关细节）传入诊断或响应
            provenance_payload.pop("details", None)
            provenance_summary = {
                "document_id": doc_id_str,
                "document_version": int(selected_run.document_version),
                "version_basis": version_basis,
                "provenance_status": provenance_payload["provenance_status"],
                "latest_version": latest_version,
                "available_versions": available_versions,
                "reason": None,
            }

    # 3) 仅组装服务端可信字段：运行证据来自 Trace、溯源来自 DB、回答来自 Trace.final_answer
    annotation: Dict[str, Any] = {}
    if payload.retrieval_id:
        annotation["retrieval_id"] = payload.retrieval_id
    if payload.call_id:
        annotation["call_id"] = payload.call_id
    if payload.path:
        annotation["path"] = payload.path
    if doc_id_str is not None:
        annotation["document_id"] = doc_id_str
    canonical_chunk_key = payload.canonical_chunk_key
    if canonical_chunk_key is not None:
        annotation["chunk_key"] = canonical_chunk_key
        annotation["chunk_index"] = payload.chunk_index
    if payload.fact:
        annotation["fact"] = payload.fact
    if provenance_payload is not None:
        annotation["ingestion"] = provenance_payload
    if isinstance(trace.final_answer, str) and trace.final_answer.strip():
        annotation["answer_text"] = trace.final_answer

    result = diagnose_retrieval_failure(
        evidence=getattr(trace, "retrieval_evidence", None),
        annotation=annotation,
    )

    return {
        "api_version": 1,
        "mode": "recorded_trace",
        "is_simulation": False,
        "trace_id": trace.id,
        "trace_created_at": trace.created_at.isoformat() if trace.created_at else None,
        "provenance": provenance_summary,
        "diagnosis": result,
    }


@router.get("/{trace_id}")
async def get_trace(
    trace_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: CurrentUser = Depends(get_current_user),
):
    """查询单条链路追踪详情（跨用户访问返回 404，避免泄露存在性）。"""
    trace = await _get_owned_trace_or_404(db, trace_id, current_user)

    return {
        "id": trace.id,
        "session_id": trace.session_id,
        "user_id": trace.user_id,
        "question": trace.question,
        "resolved_question": trace.resolved_question,
        "intent_decision": trace.intent_decision,
        "primary_mode": trace.primary_mode,
        "tool_calls": trace.tool_calls,
        "search_results": trace.search_results,
        "kb_results": trace.kb_results,
        "stages": trace.stages,
        "token_usage": trace.token_usage,
        "retrieval_evidence": getattr(trace, "retrieval_evidence", None),
        "fallback_triggered": bool(trace.fallback_triggered),
        "fallback_reason": trace.fallback_reason,
        "output_pollution_detected": bool(trace.output_pollution_detected),
        "final_answer": trace.final_answer,
        "total_latency_ms": trace.total_latency_ms,
        "created_at": trace.created_at.isoformat() if trace.created_at else None,
    }
