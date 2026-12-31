"""P3a 文章与提纲持久化 API（/api/personal/writings...）。

- 统一 require_personal_account；跨账号/不存在/已清理统一 404；
- 写操作带 client_request_id 幂等键；版本冲突 409；
- 本轮不调用模型：generate 在预检通过后返回 503 model_unavailable 并保留批次账本。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, Query
from fastapi.responses import JSONResponse, Response

from src.auth import CurrentUser
from src.database import get_db
from src.services import personal_writing_service as service
from src.services.personal_identity import _http_error, require_personal_account

router = APIRouter(prefix="/personal", tags=["personal-writings"])


def _raise_http(exc: Exception) -> None:
    if isinstance(exc, service.PersonalWritingError):
        raise _http_error(exc.status_code, exc.code, exc.message, exc.extra)
    raise exc


def _result(result: service.WritingResult) -> JSONResponse:
    headers = {"Idempotent-Replay": "true"} if result.replay else None
    return JSONResponse(status_code=result.status_code, content=result.body, headers=headers)


@router.post("/writings")
async def create_writing(
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await service.create_writing(
            db, user_id=current_user.user_id, payload=payload or {}
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _result(result)


@router.get("/writings")
async def list_writings(
    cursor: Optional[str] = Query(None),
    limit: int = Query(20, ge=1, le=100),
    status: Optional[str] = Query(None),
    q: Optional[str] = Query(None, max_length=100, description="标题搜索"),
    sort: str = Query("updated_desc", description="updated_desc|created_desc|title_asc"),
    has_final: Optional[bool] = Query(None, description="是否存在定稿版本"),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        return await service.list_writings(
            db,
            user_id=current_user.user_id,
            cursor=cursor,
            limit=limit,
            status=status,
            q=q,
            sort=sort,
            has_final=has_final,
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.get("/writings/{writing_id}")
async def get_writing(
    writing_id: str,
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        return await service.get_writing_detail(
            db, user_id=current_user.user_id, writing_id=writing_id
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.get("/writings/{writing_id}/versions/{version}")
async def get_writing_version(
    writing_id: str,
    version: int,
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        return await service.get_version(
            db, user_id=current_user.user_id, writing_id=writing_id, version=version
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.post("/writings/{writing_id}/outline")
async def save_writing_outline(
    writing_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await service.save_outline(
            db, user_id=current_user.user_id, writing_id=writing_id, payload=payload or {}
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _result(result)


@router.post("/writings/{writing_id}/outline/{version}/confirm")
async def confirm_writing_outline(
    writing_id: str,
    version: int,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await service.confirm_outline(
            db,
            user_id=current_user.user_id,
            writing_id=writing_id,
            version=version,
            payload=payload or {},
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _result(result)


@router.post("/writings/{writing_id}/versions")
async def save_writing_version(
    writing_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await service.save_version(
            db, user_id=current_user.user_id, writing_id=writing_id, payload=payload or {}
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _result(result)


@router.get("/writings/{writing_id}/source-map")
async def get_writing_source_map(
    writing_id: str,
    version: Optional[int] = Query(None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        return await service.get_source_map(
            db, user_id=current_user.user_id, writing_id=writing_id, version=version
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.get("/writings/{writing_id}/export")
async def export_writing(
    writing_id: str,
    format: str = Query("markdown"),
    version: Optional[int] = Query(None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        content, media_type, filename = await service.export_writing(
            db,
            user_id=current_user.user_id,
            writing_id=writing_id,
            fmt=format,
            version=version,
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/writings/{writing_id}/derived-cleanup")
async def decide_derived_cleanup(
    writing_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await service.decide_derived_cleanup(
            db,
            user_id=current_user.user_id,
            writing_id=writing_id,
            payload=payload or {},
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _result(result)


@router.get("/writings/{writing_id}/derived-cleanup/preview")
async def preview_derived_cleanup(
    writing_id: str,
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        return await service.preview_derived_cleanup(
            db, user_id=current_user.user_id, writing_id=writing_id
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.post("/writings/{writing_id}/derived-cleanup/retry")
async def retry_derived_cleanup(
    writing_id: str,
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await service.retry_derived_cleanup(
            db, user_id=current_user.user_id, writing_id=writing_id
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _result(result)


@router.post("/writings/{writing_id}/derived-cleanup/recover-manual")
async def recover_manual_from_writing(
    writing_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    """R7：显式确认后从脱敏底稿抽取手写段，创建不绑定来源的独立新手稿。"""
    try:
        result = await service.recover_manual_from_writing(
            db,
            user_id=current_user.user_id,
            writing_id=writing_id,
            payload=payload or {},
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _result(result)


@router.post("/writings/{writing_id}/generate")
async def generate_writing(
    writing_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await service.generate(
            db, user_id=current_user.user_id, writing_id=writing_id, payload=payload or {}
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _result(result)


@router.get("/writings/{writing_id}/generate/{batch_id}")
async def get_generation_batch(
    writing_id: str,
    batch_id: str,
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        return await service.get_batch(
            db, user_id=current_user.user_id, writing_id=writing_id, batch_id=batch_id
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.get("/writings/{writing_id}/generation-batches")
async def list_generation_batches(
    writing_id: str,
    limit: int = Query(20, ge=1, le=100),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        return await service.list_batches(
            db,
            user_id=current_user.user_id,
            writing_id=writing_id,
            limit=limit,
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.get("/writings/{writing_id}/generation-batches/{batch_id}")
async def get_generation_batch_canonical(
    writing_id: str,
    batch_id: str,
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        return await service.get_batch(
            db, user_id=current_user.user_id, writing_id=writing_id, batch_id=batch_id
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.post("/writings/{writing_id}/generation-batches/{batch_id}/cancel")
async def cancel_generation_batch(
    writing_id: str,
    batch_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await service.cancel_batch(
            db,
            user_id=current_user.user_id,
            writing_id=writing_id,
            batch_id=batch_id,
            payload=payload or {},
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _result(result)
