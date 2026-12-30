"""P1-04 个人随笔图片附件 API。"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, File, Form, Query, UploadFile
from fastapi.responses import JSONResponse, Response

from src.auth import CurrentUser
from src.database import get_db
from src.services.personal_attachment_service import (
    MAX_IMAGE_BYTES,
    AttachmentError,
    AttachmentResult,
    cleanup_attachment,
    delete_attachment,
    get_attachment_content,
    get_attachment_storage,
    list_attachments,
    patch_attachment,
    reorder_attachments,
    upload_attachment,
)
from src.services.personal_identity import _http_error, require_personal_account

router = APIRouter(prefix="/personal", tags=["personal-attachments"])


def _raise_http(exc: Exception) -> None:
    if isinstance(exc, AttachmentError):
        raise _http_error(exc.status_code, exc.code, exc.message, exc.extra)
    raise exc


def _json_result(result: AttachmentResult) -> JSONResponse:
    headers = {"Idempotent-Replay": "true"} if result.replay else None
    return JSONResponse(status_code=result.status_code, content=result.body, headers=headers)


@router.post("/notes/{note_id}/attachments")
async def upload_personal_attachment(
    note_id: str,
    file: UploadFile = File(...),
    caption: Optional[str] = Form(None),
    client_request_id: str = Form(...),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
    storage: Any = Depends(get_attachment_storage),
):
    try:
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = await file.read(256 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_IMAGE_BYTES:
                raise AttachmentError(413, "file_too_large", "图片不能超过 10 MiB")
            chunks.append(chunk)
        raw = b"".join(chunks)
        result = await upload_attachment(
            db,
            user_id=current_user.user_id,
            note_id=note_id,
            raw=raw,
            caption=caption,
            client_request_id=client_request_id,
            storage=storage,
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _json_result(result)


@router.get("/notes/{note_id}/attachments")
async def list_personal_attachments(
    note_id: str,
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        return await list_attachments(db, user_id=current_user.user_id, note_id=note_id)
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)


@router.post("/notes/{note_id}/attachments/reorder")
async def reorder_personal_attachments(
    note_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await reorder_attachments(
            db, user_id=current_user.user_id, note_id=note_id, payload=payload or {}
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _json_result(result)


@router.patch("/attachments/{attachment_id}")
async def patch_personal_attachment(
    attachment_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await patch_attachment(
            db, user_id=current_user.user_id, attachment_id=attachment_id, payload=payload or {}
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _json_result(result)


@router.get("/attachments/{attachment_id}/content")
async def get_personal_attachment_content(
    attachment_id: str,
    variant: str = Query("original"),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
    storage: Any = Depends(get_attachment_storage),
):
    try:
        data, mime = await get_attachment_content(
            db,
            user_id=current_user.user_id,
            attachment_id=attachment_id,
            variant=variant,
            storage=storage,
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return Response(
        content=data,
        media_type=mime,
        status_code=200,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f'inline; filename="attachment-{attachment_id}"',
        },
    )


@router.delete("/attachments/{attachment_id}")
async def delete_personal_attachment(
    attachment_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
):
    try:
        result = await delete_attachment(
            db, user_id=current_user.user_id, attachment_id=attachment_id, payload=payload or {}
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _json_result(result)


@router.post("/attachments/{attachment_id}/cleanup/retry")
async def retry_attachment_cleanup(
    attachment_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_user: CurrentUser = Depends(require_personal_account),
    db: Any = Depends(get_db),
    storage: Any = Depends(get_attachment_storage),
):
    data = payload or {}
    try:
        request_id = data.get("client_request_id") if isinstance(data, dict) else None
        if not isinstance(request_id, str) or not request_id.strip():
            raise AttachmentError(400, "invalid_request", "client_request_id 必填")
        result = await cleanup_attachment(
            db,
            user_id=current_user.user_id,
            attachment_id=attachment_id,
            storage=storage,
        )
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
    return _json_result(result)