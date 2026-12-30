"""P2a-02 候选事实 / 本人确认 / 纠正 / 撤回 / 时点查询 API。

统一挂在 ``/api/personal/memory`` 下，复用 ``require_personal_account``；
跨账号与不存在统一 404，不泄露存在性。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, Query
from fastapi.responses import JSONResponse

from src.auth import CurrentUser
from src.database import get_db
from src.services import personal_memory_confirm_service as service
from src.services.personal_identity import _http_error, require_personal_account

router = APIRouter(prefix="/personal/memory", tags=["personal-memory-confirmation"])


def _raise_http(exc: Exception) -> None:
    if isinstance(exc, service.PersonalMemoryError):
        raise _http_error(exc.status_code, exc.code, exc.message, exc.extra)
    raise exc


def _result_response(result: service.MemoryResult) -> JSONResponse:
    headers = {"Idempotent-Replay": "true"} if result.replay else None
    return JSONResponse(status_code=result.status_code, content=result.body, headers=headers)


# ---------------------------------------------------------------------------
# 候选事实
# ---------------------------------------------------------------------------


@router.post("/candidates")
async def create_candidate(
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await service.create_candidate(
            db, user_id=current_user.user_id, payload=payload or {}
        )
    except Exception as exc:  # noqa: BLE001 - 统一转换为项目错误响应
        _raise_http(exc)
    return _result_response(result)


@router.get("/candidates")
async def list_candidates(
    status: Optional[str] = Query(None),
    cursor: Optional[str] = Query(None),
    limit: int = Query(20),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        return await service.list_candidates(
            db,
            user_id=current_user.user_id,
            status=status,
            cursor=cursor,
            limit=limit,
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.post("/candidates/extract")
async def extract_candidates(
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    # B2b 模型生成未放行：固定 503，且服务层不产生任何候选/半成品。
    try:
        await service.extract_candidates(
            db, user_id=current_user.user_id, payload=payload or {}
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.get("/candidates/{candidate_id}")
async def get_candidate(
    candidate_id: str,
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        return await service.get_candidate(
            db, user_id=current_user.user_id, candidate_id=candidate_id
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.post("/candidates/{candidate_id}/confirm")
async def confirm_candidate(
    candidate_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await service.confirm_candidate(
            db,
            user_id=current_user.user_id,
            candidate_id=candidate_id,
            payload=payload or {},
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _result_response(result)


@router.post("/candidates/{candidate_id}/reject")
async def reject_candidate(
    candidate_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await service.reject_candidate(
            db,
            user_id=current_user.user_id,
            candidate_id=candidate_id,
            payload=payload or {},
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _result_response(result)


# ---------------------------------------------------------------------------
# 记忆条目
# ---------------------------------------------------------------------------


@router.get("/items")
async def list_items(
    status: Optional[str] = Query(None),
    as_of: Optional[str] = Query(None),
    cursor: Optional[str] = Query(None),
    limit: int = Query(20),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        return await service.list_items(
            db,
            user_id=current_user.user_id,
            status=status,
            as_of=as_of,
            cursor=cursor,
            limit=limit,
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.get("/items/{item_id}")
async def get_item(
    item_id: str,
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        return await service.get_item(db, user_id=current_user.user_id, item_id=item_id)
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.patch("/items/{item_id}")
async def patch_item(
    item_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await service.patch_item(
            db, user_id=current_user.user_id, item_id=item_id, payload=payload or {}
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _result_response(result)


@router.post("/items/{item_id}/withdraw")
async def withdraw_item(
    item_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await service.withdraw_item(
            db, user_id=current_user.user_id, item_id=item_id, payload=payload or {}
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _result_response(result)


@router.post("/items/{item_id}/pause")
async def pause_item(
    item_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await service.pause_item(
            db, user_id=current_user.user_id, item_id=item_id, payload=payload or {}
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _result_response(result)


@router.post("/items/{item_id}/resume")
async def resume_item(
    item_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await service.resume_item(
            db, user_id=current_user.user_id, item_id=item_id, payload=payload or {}
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _result_response(result)
