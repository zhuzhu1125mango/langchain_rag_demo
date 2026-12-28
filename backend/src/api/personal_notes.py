"""P1-01 个人随笔 API。

- 独立有效个人账号身份：仅接受 JWT 个人账号；开发匿名 default、全局共享 API Key
  的 api_key_user、用户独立 API Key（首版）与管理员应急 Key 一律拒绝；
- 所有读写按服务端当前 user_id + space_key='personal' 隔离，跨用户/不存在/已彻底
  删除统一 404；
- 静态 /export 先于动态 /{note_id} 注册；
- 所有写操作（POST/PATCH/DELETE）必须带 client_request_id。
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select

from src.auth import CurrentUser, get_current_user
from src.database import get_db
from src.models import User
from src.services import personal_notes_service as service

router = APIRouter(prefix="/personal/notes", tags=["personal-notes"])

_IDENTITY_BLOCKED_IDS = {"default", "api_key_user", "admin_key"}


def _http_error(status_code: int, code: str, message: str, extra: Optional[Dict[str, Any]] = None) -> HTTPException:
    detail: Dict[str, Any] = {"code": code, "message": message}
    if extra:
        detail.update(extra)
    return HTTPException(status_code=status_code, detail=detail)


async def require_personal_account(
    current_user: CurrentUser = Depends(get_current_user),
    db: Any = Depends(get_db),
) -> CurrentUser:
    """个人随笔身份门槛：独立、有效的个人账号（仅 JWT）。"""
    if not current_user.is_authenticated:
        raise _http_error(401, "authentication_required", "请先登录个人账号")
    if (
        current_user.auth_method != "jwt"
        or current_user.user_id in _IDENTITY_BLOCKED_IDS
    ):
        raise _http_error(
            403,
            "personal_identity_required",
            "个人随笔需要独立个人账号登录；匿名身份、共享 API Key 与用户 API Key 首版不可访问",
        )
    try:
        uid = uuid.UUID(current_user.user_id)
    except (ValueError, TypeError, AttributeError):
        raise _http_error(403, "personal_identity_required", "个人随笔需要独立个人账号登录")
    try:
        user = await db.scalar(select(User).where(User.id == uid))
    except Exception:
        raise
    if user is None:
        raise _http_error(403, "personal_identity_required", "个人账号不存在或已注销")
    return current_user


def _raise_http(exc: Exception) -> None:
    if isinstance(exc, service.PersonalNotesError):
        raise _http_error(exc.status_code, exc.code, exc.message, exc.extra)
    raise exc


def _json_result(result: service.PersonalResult) -> JSONResponse:
    headers = {"Idempotent-Replay": "true"} if result.replay else None
    return JSONResponse(status_code=result.status_code, content=result.body, headers=headers)


@router.get("/export")
async def export_personal_notes(
    format: str = Query("json"),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        payload = await service.export_notes(db, user_id=current_user.user_id, fmt=format)
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    if format == "markdown":
        return Response(content=payload, media_type="text/markdown; charset=utf-8", status_code=200)
    return JSONResponse(status_code=200, content=payload)


@router.post("")
async def create_personal_note(
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await service.create_note(
            db, user_id=current_user.user_id, payload=payload or {}
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _json_result(result)


@router.get("")
async def list_personal_notes(
    cursor: Optional[str] = Query(None),
    limit: int = Query(service.DEFAULT_LIMIT),
    from_value: Optional[str] = Query(None, alias="from"),
    to_value: Optional[str] = Query(None, alias="to"),
    tz: Optional[str] = Query(None),
    tag: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    include_deleted: bool = Query(False),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        return await service.list_notes(
            db,
            user_id=current_user.user_id,
            cursor=cursor,
            limit=limit,
            from_value=from_value,
            to_value=to_value,
            tz=tz,
            tag=tag,
            q=q,
            include_deleted=include_deleted,
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.patch("/{note_id}")
async def update_personal_note(
    note_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await service.update_note(
            db,
            user_id=current_user.user_id,
            note_id=note_id,
            payload=payload or {},
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _json_result(result)


@router.delete("/{note_id}")
async def delete_personal_note(
    note_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await service.delete_note(
            db,
            user_id=current_user.user_id,
            note_id=note_id,
            payload=payload or {},
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _json_result(result)


@router.get("/{note_id}/revisions/{version}")
async def get_personal_note_revision(
    note_id: str,
    version: int,
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        return await service.get_note_revision(
            db,
            user_id=current_user.user_id,
            note_id=note_id,
            version=version,
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.get("/{note_id}")
async def get_personal_note_detail(
    note_id: str,
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        return await service.get_note_detail(
            db, user_id=current_user.user_id, note_id=note_id
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
