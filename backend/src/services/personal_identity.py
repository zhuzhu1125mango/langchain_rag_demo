"""个人空间/私人数据入口的统一身份门槛（P1 隐私整改）。

个人随笔独立接口与整账号导出共用同一判定：仅接受独立、有效个人账号的 JWT。
开发匿名默认用户、全局共享 API Key、用户个人 API Key、管理员应急 Key 与已注销账号一律拒绝。
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, Optional

from fastapi import Depends, HTTPException
from sqlalchemy import select

from src.auth import CurrentUser, get_current_user
from src.database import get_db
from src.models import User

_IDENTITY_BLOCKED_IDS = {"default", "api_key_user", "admin_key"}


def _http_error(
    status_code: int, code: str, message: str, extra: Optional[Dict[str, Any]] = None
) -> HTTPException:
    detail: Dict[str, Any] = {"code": code, "message": message}
    if extra:
        detail.update(extra)
    return HTTPException(status_code=status_code, detail=detail)


async def require_personal_account(
    current_user: CurrentUser = Depends(get_current_user),
    db: Any = Depends(get_db),
) -> CurrentUser:
    """私人数据入口身份门槛：独立、有效的个人账号（仅 JWT）。"""
    if not current_user.is_authenticated:
        raise _http_error(401, "authentication_required", "请先登录个人账号")
    if (
        current_user.auth_method != "jwt"
        or current_user.user_id in _IDENTITY_BLOCKED_IDS
    ):
        raise _http_error(
            403,
            "personal_identity_required",
            "个人数据接口需要独立个人账号登录；匿名身份、共享 API Key 与用户 API Key 不可访问",
        )
    try:
        uid = uuid.UUID(current_user.user_id)
    except (ValueError, TypeError, AttributeError):
        raise _http_error(403, "personal_identity_required", "个人数据接口需要独立个人账号登录")
    user = await db.scalar(select(User).where(User.id == uid))
    if user is None:
        raise _http_error(403, "personal_identity_required", "个人账号不存在或已注销")
    return current_user
