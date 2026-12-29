"""P1-01 个人随笔 API。

- 独立有效个人账号身份：仅接受 JWT 个人账号；开发匿名 default、全局共享 API Key
  的 api_key_user、用户独立 API Key（首版）与管理员应急 Key 一律拒绝；
- 所有读写按服务端当前 user_id + space_key='personal' 隔离，跨用户/不存在/已彻底
  删除统一 404；
- 静态 /export 先于动态 /{note_id} 注册；
- 所有写操作（POST/PATCH/DELETE）必须带 client_request_id。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import JSONResponse, Response

from src.auth import CurrentUser
from src.database import get_db
from src.services import personal_notes_service as service
from src.services.personal_identity import _http_error, require_personal_account

router = APIRouter(prefix="/personal/notes", tags=["personal-notes"])

def _raise_http(exc: Exception) -> None:
    if isinstance(exc, service.PersonalNotesError):
        raise _http_error(exc.status_code, exc.code, exc.message, exc.extra)
    raise exc


def _json_result(result: service.PersonalResult) -> JSONResponse:
    headers = {"Idempotent-Replay": "true"} if result.replay else None
    return JSONResponse(status_code=result.status_code, content=result.body, headers=headers)


def _download_headers(filename: str) -> Dict[str, str]:
    return {"Content-Disposition": f'attachment; filename="{filename}"'}


@router.get("/export")
async def export_personal_notes(
    format: str = Query("json"),
    scope: Optional[str] = Query(None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    """整库导出（含全部历史修订）。显式拒绝 scope=selection，引导走选集专用接口。"""
    if scope is not None and scope != "library":
        if scope == "selection":
            _raise_http(service.PersonalNotesError(
                400, "use_material_export_endpoint", "选集导出请使用 POST /personal/notes/material-export"
            ))
        _raise_http(service.PersonalNotesError(400, "invalid_scope", "scope 仅支持 library"))
    try:
        payload = await service.export_notes(db, user_id=current_user.user_id, fmt=format)
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    if format == "markdown":
        return Response(
            content=payload, media_type="text/markdown; charset=utf-8", status_code=200,
            headers=_download_headers(f"personal-notes-library-{stamp}.md"),
        )
    return JSONResponse(
        status_code=200, content=payload,
        headers=_download_headers(f"personal-notes-library-{stamp}.json"),
    )


@router.post("/material-preview")
async def preview_personal_note_materials(
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    """选集素材清单预览：与选集导出同一选择引擎、同一份 items 与 selection_sha256。"""
    try:
        return await service.preview_material_selection(
            db, user_id=current_user.user_id, payload=payload or {}
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.post("/material-export")
async def export_personal_note_materials(
    payload: Optional[Dict[str, Any]] = Body(default=None),
    format: Optional[str] = Query(None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    """仅导出选中素材（当前修订正文），export_scope 固定为 selection。"""
    body = dict(payload or {}) if isinstance(payload, dict) else (payload or {})
    if isinstance(body, dict):
        body_fmt = body.pop("format", None)
    else:
        body_fmt = None
    fmt = format or body_fmt or "json"
    try:
        result = await service.export_material_selection(
            db, user_id=current_user.user_id, payload=body, fmt=fmt
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    if fmt == "markdown":
        return Response(
            content=result, media_type="text/markdown; charset=utf-8", status_code=200,
            headers=_download_headers(f"personal-notes-selection-{stamp}.md"),
        )
    return JSONResponse(
        status_code=200, content=result,
        headers=_download_headers(f"personal-notes-selection-{stamp}.json"),
    )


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
