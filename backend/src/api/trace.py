"""链路追踪查询 API - Trace API（P1-2 全链路 Trace 可视化）

提供单次问答链路的查询接口：
1. GET /api/traces          — 分页列表（按当前用户隔离，支持会话/时间范围过滤）
2. GET /api/traces/{trace_id} — 链路详情（分阶段耗时、token 用量、检索结果等）

隔离规则：JWT/API Key 用户只能看到 user_id 与自身匹配的记录；
开发模式默认用户（user_id="default"）额外可见 user_id 为 NULL 的历史记录。
"""

import logging
import re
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
from src.project_assistant.diagnostics import (
    collect_retrievals,
    diagnose_retrieval_failure,
    resolve_retrieval_call,
)
from src.project_assistant.ingestion_provenance import (
    serialize_ingestion_run,
    serialize_unknown_provenance,
    serialize_version_summary,
)
from src.schemas.diagnosis import (
    TraceDiagnosisConflictDetail,
    TraceDiagnosisRequest,
    TraceDiagnosisResponse,
)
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


_TERMINAL_RUN_STATUSES = {"completed", "failed", "empty"}
_HEX16_RE = re.compile(r"^[0-9a-f]{16}$")


def _run_establishment(run: DocumentIngestionRun, trace_ts: Optional[datetime]) -> Tuple[bool, str]:
    """判断一次摄入 run 在 Trace 发生时是否已经完成并成立（不能拿未来结果解释历史）。

    成立条件：Trace 有可靠时间；run 已启动且到达终态；完成时刻不晚于 Trace 时刻。
    缺少完成时刻或仍为处理中均视为未成立，不用于历史确定性归因。
    """
    if trace_ts is None:
        return False, "trace_time_missing"
    created = _utc_naive(run.created_at)
    completed = _utc_naive(run.completed_at)
    if created is None:
        return False, "run_created_at_missing"
    if created > trace_ts:
        return False, "started_after_trace"
    if completed is None:
        return False, "run_completion_time_missing"
    if completed > trace_ts:
        return False, "completed_after_trace"
    if str(run.status or "").lower() not in _TERMINAL_RUN_STATUSES:
        return False, "run_not_terminal_at_trace"
    return True, "established_at_trace_time"


def _resolve_trace_retrieval_call(
    evidence: Optional[Dict[str, Any]],
    payload: TraceDiagnosisRequest,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], bool]:
    """按与诊断函数共享的规则唯一解析目标检索调用。

    返回 ``(selected_call, selection_error, has_retrieval_calls)``：
    - 证据缺失/无调用记录：``(None, None, False)``，沿用旧版无身份绑定语义；
    - 存在调用但未唯一命中（多调用歧义/指定不匹配）：``(None, error, True)``，
      不得再从其他调用收集身份或默认首条；
    - 唯一命中：``(call, None, True)``。
    """
    if not isinstance(evidence, dict) or not evidence:
        return None, None, False
    retrievals = collect_retrievals(evidence)
    if not retrievals:
        return None, None, False
    annotation: Dict[str, Any] = {}
    if payload.retrieval_id:
        annotation["retrieval_id"] = payload.retrieval_id
    if payload.path:
        annotation["path"] = payload.path
    if payload.call_id:
        annotation["call_id"] = payload.call_id
    selected, error = resolve_retrieval_call(retrievals, annotation)
    return selected, error, True


def _trace_target_identity(
    call: Optional[Dict[str, Any]],
    *,
    document_id: str,
    chunk_key: Optional[str],
    chunk_index: Optional[int],
) -> Dict[str, Any]:
    """从已唯一解析的检索调用范围内提取目标切片的可用身份。

    只遍历该调用自身绑定的阶段候选，避免其他调用的候选身份污染选定调用的版本绑定；
    合成占位值（非 16 位十六进制）不视为可比身份。
    """
    result: Dict[str, Any] = {"vector_ids": set(), "hash_prefixes": set(), "observed": False}
    if not isinstance(call, dict):
        return result
    stages = call.get("stages") if isinstance(call.get("stages"), list) else []
    for stage in stages:
        if not isinstance(stage, dict):
            continue
        for candidate in stage.get("candidates") or []:
            if not isinstance(candidate, dict):
                continue
            matched = False
            if chunk_key and candidate.get("candidate_id") == chunk_key:
                matched = True
            elif (
                candidate.get("document_id") == document_id
                and candidate.get("chunk_index") is not None
                and chunk_index is not None
            ):
                try:
                    matched = int(candidate.get("chunk_index")) == int(chunk_index)
                except (TypeError, ValueError):
                    matched = False
            if not matched:
                continue
            result["observed"] = True
            vector_id = candidate.get("vector_id")
            if isinstance(vector_id, str) and vector_id.strip():
                result["vector_ids"].add(vector_id.strip())
            prefix = candidate.get("content_sha256_prefix")
            if isinstance(prefix, str) and _HEX16_RE.match(prefix.strip().lower()):
                result["hash_prefixes"].add(prefix.strip().lower())
    return result


def _run_identity_matches(
    chunks: List[DocumentChunkProvenance],
    identity: Optional[Dict[str, Any]],
    *,
    chunk_key: Optional[str],
    chunk_index: Optional[int],
) -> Tuple[Optional[bool], str]:
    """核对摄入版本的切片清单与 Trace 中目标切片的可用身份。

    返回 True（一致）/ False（冲突或无法验证）/ None（Trace 未提供可比身份）。
    """
    if not isinstance(identity, dict):
        return None, "no_trace_identity"
    vector_ids = identity.get("vector_ids") or set()
    hash_prefixes = identity.get("hash_prefixes") or set()
    if not vector_ids and not hash_prefixes:
        return None, "no_comparable_identity"
    if len(vector_ids) > 1 or len(hash_prefixes) > 1:
        return False, "ambiguous_trace_identity"
    target_chunk: Optional[DocumentChunkProvenance] = None
    for chunk in chunks or []:
        if chunk_key and getattr(chunk, "chunk_key", None) == chunk_key:
            target_chunk = chunk
            break
        if chunk_index is not None and getattr(chunk, "chunk_index", None) is not None:
            try:
                if int(chunk.chunk_index) == int(chunk_index):
                    target_chunk = chunk
                    break
            except (TypeError, ValueError):
                continue
    if target_chunk is None:
        return False, "target_chunk_not_in_version_manifest"
    if vector_ids:
        chunk_vector = getattr(target_chunk, "vector_id", None)
        if not chunk_vector:
            return False, "vector_id_missing_in_version"
        if str(chunk_vector) not in vector_ids:
            return False, "vector_id_mismatch"
    if hash_prefixes:
        chunk_sha = getattr(target_chunk, "content_sha256", None)
        if not isinstance(chunk_sha, str) or not chunk_sha:
            return False, "content_sha256_missing_in_version"
        if not any(chunk_sha.lower().startswith(prefix) for prefix in hash_prefixes):
            return False, "content_sha256_prefix_mismatch"
    return True, "identity_matched"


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
    - 历史归因只绑定 Trace 发生时已成立（已启动且完成时刻不晚于 Trace、到达终态）且与
      Trace 中目标切片可用身份一致的版本；未来/未完成/身份不一致的版本不传入诊断，
      无法绑定时 provenance 返回 unknown + 机器可读 reason，请求自身证据仍独立报告检索现象。
    - 状态码约定：401 未认证；403 目标文档或知识库无权限；404 Trace 不存在/越权或显式文档版本不存在；
      409 显式跨版本/未成立版本/身份不一致（机器可读 detail.code）；422 Schema 校验失败（含 extra 伪造字段）；
      200 包含证据不足 ``unknown/insufficient`` 与多调用歧义结果。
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
        available_versions = sorted({int(r.document_version) for r in runs}, reverse=True)
        latest_version = max(available_versions) if available_versions else None
        trace_ts = _utc_naive(trace.created_at)
        chunk_key = payload.canonical_chunk_key
        chunk_index = payload.chunk_index
        trace_evidence = getattr(trace, "retrieval_evidence", None)
        selected_call, call_selection_error, _ = _resolve_trace_retrieval_call(
            trace_evidence, payload
        )
        trace_identity = _trace_target_identity(
            selected_call,
            document_id=doc_id_str,
            chunk_key=chunk_key,
            chunk_index=chunk_index,
        )

        async def _load_run_chunks(run: DocumentIngestionRun) -> List[DocumentChunkProvenance]:
            result = await db.execute(
                select(DocumentChunkProvenance).where(DocumentChunkProvenance.run_id == run.id)
            )
            return sorted(list(result.scalars().all()), key=lambda c: int(c.chunk_index))

        selected_run: Optional[DocumentIngestionRun] = None
        selected_chunks: List[DocumentChunkProvenance] = []
        version_basis = "none"
        provenance_reason: Optional[str] = None

        if payload.document_version is not None:
            # 显式版本只允许「Trace 时已成立且与 Trace 身份一致」的历史版本；
            # 未来/未完成/身份不一致的跨版本选择直接拒绝，不进入历史归因。
            found = next(
                (r for r in runs if int(r.document_version) == int(payload.document_version)), None
            )
            if found is None:
                raise HTTPException(status_code=404, detail="目标文档版本不存在")
            established, establishment_reason = _run_establishment(found, trace_ts)
            if not established:
                conflict = TraceDiagnosisConflictDetail(
                    code="document_version_not_established_at_trace_time",
                    reason=establishment_reason,
                    message=(
                        "显式指定的文档版本在 Trace 发生时尚未完成/成立，不能作为历史确定性归因依据；"
                        "跨版本对照不属于本接口语义"
                    ),
                    requested_version=int(payload.document_version),
                    trace_created_at=trace.created_at.isoformat() if trace.created_at else None,
                    run_created_at=found.created_at.isoformat() if found.created_at else None,
                    run_completed_at=found.completed_at.isoformat() if found.completed_at else None,
                    run_status=found.status,
                )
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=conflict.model_dump(exclude_none=True),
                )
            if call_selection_error is not None:
                # 调用未唯一解析：不绑定任何版本，保留多调用歧义（由诊断函数报告原因）
                selected_run = None
                version_basis = "retrieval_call_unresolved"
                provenance_reason = str(
                    call_selection_error.get("reason") or "ambiguous_retrieval_call"
                )
            else:
                found_chunks = await _load_run_chunks(found)
                matched, identity_reason = _run_identity_matches(
                    found_chunks, trace_identity, chunk_key=chunk_key, chunk_index=chunk_index
                )
                if matched is False:
                    conflict = TraceDiagnosisConflictDetail(
                        code="document_version_identity_mismatch",
                        reason=identity_reason,
                        message="显式指定的文档版本与 Trace 中目标切片的可用身份不一致，不能作为历史确定性归因依据",
                        requested_version=int(payload.document_version),
                        trace_created_at=trace.created_at.isoformat() if trace.created_at else None,
                    )
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=conflict.model_dump(exclude_none=True),
                    )
                selected_run, selected_chunks, version_basis = found, found_chunks, "explicit"
        elif not runs:
            version_basis = "none"
            provenance_reason = "no_ingestion_provenance_record"
        elif call_selection_error is not None:
            # 多调用未唯一指定/指定不匹配：不得默认首条或跨调用拼接身份来绑定历史版本
            version_basis = "retrieval_call_unresolved"
            provenance_reason = str(
                call_selection_error.get("reason") or "ambiguous_retrieval_call"
            )
        elif trace_ts is None:
            # Trace 缺少可靠时间：无法判断当时生效版本，不把任何版本当作历史事实
            version_basis = "trace_time_missing"
            provenance_reason = "trace_created_at_missing"
        else:
            established_runs: List[DocumentIngestionRun] = []
            for run in sorted(runs, key=lambda r: int(r.document_version), reverse=True):
                ok, _ = _run_establishment(run, trace_ts)
                if ok:
                    established_runs.append(run)
            if not established_runs:
                version_basis = "no_version_at_trace_time"
                provenance_reason = "no_ingestion_run_established_at_trace_time"
            else:
                for run in established_runs:
                    run_chunks = await _load_run_chunks(run)
                    matched, _ = _run_identity_matches(
                        run_chunks, trace_identity, chunk_key=chunk_key, chunk_index=chunk_index
                    )
                    if matched is False:
                        continue
                    selected_run, selected_chunks, version_basis = run, run_chunks, "at_trace_time"
                    break
                if selected_run is None:
                    version_basis = "identity_mismatch"
                    provenance_reason = "no_established_version_matches_trace_identity"

        if selected_run is None:
            # 无法绑定历史版本：不把任何版本（尤其未来/未完成版本）的摄入结果当作历史事实；
            # 请求自身证据独立证明的检索现象仍由 diagnose_retrieval_failure 报告，缺依据则 unknown。
            provenance_payload = serialize_unknown_provenance(
                doc_id_str,
                reason=provenance_reason or "no_ingestion_provenance_record",
                versions=[serialize_version_summary(r) for r in runs],
            )
            provenance_payload["latest_version"] = latest_version
            provenance_payload.pop("details", None)
            provenance_summary = {
                "document_id": doc_id_str,
                "document_version": None,
                "version_basis": version_basis,
                "provenance_status": provenance_payload["provenance_status"],
                "latest_version": latest_version,
                "available_versions": available_versions,
                "reason": provenance_reason,
            }
        else:
            provenance_payload = serialize_ingestion_run(selected_run, selected_chunks)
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
        evidence_payload = getattr(trace, "retrieval_evidence", None)
        answer_ref = (
            evidence_payload.get("answer_ref")
            if isinstance(evidence_payload, dict)
            else None
        )
        if isinstance(answer_ref, dict):
            if isinstance(answer_ref.get("completed"), bool):
                annotation["answer_completed"] = answer_ref["completed"]
            finish_reason = answer_ref.get("finish_reason")
            if not isinstance(finish_reason, str):
                validity_meta = answer_ref.get("validity")
                if isinstance(validity_meta, dict):
                    finish_reason = validity_meta.get("finish_reason")
            if isinstance(finish_reason, str) and finish_reason.strip():
                annotation["answer_finish_reason"] = finish_reason.strip()
        # 旧证据（answer_ref 无 finish_reason/validity）也检查 answer 阶段 detail
        if isinstance(evidence_payload, dict):
            for stage in evidence_payload.get("stages") or []:
                if not isinstance(stage, dict) or stage.get("name") != "answer":
                    continue
                detail = stage.get("detail") or {}
                if "answer_completed" not in annotation and isinstance(detail.get("completed"), bool):
                    annotation["answer_completed"] = detail["completed"]
                if "answer_finish_reason" not in annotation and isinstance(detail.get("finish_reason"), str):
                    annotation["answer_finish_reason"] = detail["finish_reason"]
                break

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
