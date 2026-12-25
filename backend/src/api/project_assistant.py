"""项目助手带引用追问 API（M2-04）。

鉴权复用 `get_current_user`：会话按当前 user_id 隔离，跨用户读取返回 404。
首版仅允许本地模型，传入外部 model_id 返回 403。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from src.auth import CurrentUser, get_current_user
from src.database import get_db
from src.project_assistant.evidence import EvidenceSelectionError
from src.project_assistant.model_gate import LocalModelGateError
from src.project_assistant.qa_prompt import QuestionValidationError
from src.project_assistant.qa_service import (
    ModelInvocationError,
    ProjectQAError,
    ProjectQAService,
)
from src.project_assistant.qa_store import ProjectQaTurnLimitError, SqlProjectQAStore

router = APIRouter(prefix="/project-assistant", tags=["project-assistant"])


class CreateConversationRequest(BaseModel):
    project_id: str
    snapshot_id: str
    report_id: Optional[str] = None
    model_id: Optional[str] = None
    evidence: List[Dict[str, Any]] = Field(default_factory=list)


class AskRequest(BaseModel):
    question: str
    evidence_ids: Optional[List[str]] = None
    project_id: Optional[str] = None
    snapshot_id: Optional[str] = None


def get_project_qa_service(db: AsyncSession = Depends(get_db)) -> ProjectQAService:
    return ProjectQAService(store=SqlProjectQAStore(db))


def _to_http(exc: Exception) -> HTTPException:
    if isinstance(exc, EvidenceSelectionError):
        return HTTPException(
            status_code=400,
            detail={"code": "invalid_evidence", "message": str(exc)},
        )
    if isinstance(exc, QuestionValidationError):
        return HTTPException(
            status_code=400,
            detail={"code": "invalid_question", "message": str(exc)},
        )
    if isinstance(exc, ProjectQaTurnLimitError):
        return HTTPException(
            status_code=409,
            detail={"code": "turn_limit_exceeded", "message": str(exc)},
        )
    if isinstance(exc, ModelInvocationError):
        detail: Dict[str, Any] = {"code": exc.code, "message": str(exc)}
        if exc.trace_id:
            detail["trace_id"] = exc.trace_id
        return HTTPException(status_code=exc.status_code, detail=detail)
    if isinstance(exc, ProjectQAError):
        return HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": str(exc)},
        )
    if isinstance(exc, LocalModelGateError):
        return HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": str(exc)},
        )
    raise exc


@router.get("/models")
async def list_project_qa_models(
    current_user: CurrentUser = Depends(get_current_user),
    service: ProjectQAService = Depends(get_project_qa_service),
):
    """只返回本地聊天模型；模型不可用时返回 available=false 与原因。"""
    try:
        return service.list_models()
    except Exception as exc:  # noqa: BLE001
        raise _to_http(exc)


@router.post("/conversations", status_code=201)
async def create_project_qa_conversation(
    payload: CreateConversationRequest,
    current_user: CurrentUser = Depends(get_current_user),
    service: ProjectQAService = Depends(get_project_qa_service),
):
    try:
        return await service.create_conversation(
            user_id=current_user.user_id,
            project_id=payload.project_id,
            snapshot_id=payload.snapshot_id,
            report_id=payload.report_id,
            evidence=payload.evidence,
            model_id=payload.model_id,
        )
    except Exception as exc:  # noqa: BLE001
        raise _to_http(exc)


@router.post("/conversations/{conversation_id}/turns")
async def ask_project_qa_question(
    conversation_id: str,
    payload: AskRequest,
    current_user: CurrentUser = Depends(get_current_user),
    service: ProjectQAService = Depends(get_project_qa_service),
):
    try:
        return await service.ask(
            conversation_id=conversation_id,
            user_id=current_user.user_id,
            question=payload.question,
            evidence_ids_value=payload.evidence_ids,
            project_id=payload.project_id,
            snapshot_id=payload.snapshot_id,
        )
    except Exception as exc:  # noqa: BLE001
        raise _to_http(exc)


@router.get("/conversations/{conversation_id}")
async def get_project_qa_conversation(
    conversation_id: str,
    current_user: CurrentUser = Depends(get_current_user),
    service: ProjectQAService = Depends(get_project_qa_service),
):
    try:
        return await service.get_conversation(
            conversation_id, user_id=current_user.user_id
        )
    except Exception as exc:  # noqa: BLE001
        raise _to_http(exc)
