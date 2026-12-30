"""P2a-01 个人记忆来源账本 API。"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, Query
from fastapi.responses import JSONResponse

from src.auth import CurrentUser
from src.database import get_db
from src.services import personal_memory_service as service
from src.services.personal_identity import _http_error, require_personal_account

router = APIRouter(prefix="/personal", tags=["personal-memory"])


def _raise_http(exc: Exception) -> None:
    if isinstance(exc, service.PersonalMemoryError):
        raise _http_error(exc.status_code, exc.code, exc.message, exc.extra)
    raise exc


@router.post("/materials/snapshots")
async def create_material_snapshot(
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await service.create_snapshot(
            db, user_id=current_user.user_id, payload=payload or {}
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    headers = {"Idempotent-Replay": "true"} if result.replay else None
    return JSONResponse(status_code=result.status_code, content=result.body, headers=headers)


@router.get("/materials/snapshots/{snapshot_id}")
async def get_material_snapshot(
    snapshot_id: str,
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await service.get_snapshot(
            db, user_id=current_user.user_id, snapshot_id=snapshot_id
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return JSONResponse(status_code=result.status_code, content=result.body)


@router.get("/materials/snapshots/{snapshot_id}/items")
async def list_material_snapshot_items(
    snapshot_id: str,
    cursor: Optional[str] = Query(None),
    limit: int = Query(20),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        return await service.get_snapshot_items(
            db,
            user_id=current_user.user_id,
            snapshot_id=snapshot_id,
            cursor=cursor,
            limit=limit,
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.post("/sources/resolve")
async def resolve_personal_sources(
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        return await service.resolve_sources(
            db, user_id=current_user.user_id, payload=payload or {}
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.post("/sources/locate-paragraph")
async def locate_personal_paragraphs(
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        return await service.locate_paragraphs(
            db, user_id=current_user.user_id, payload=payload or {}
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)