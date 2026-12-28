"""认证与授权模块。

提供基于 API Key 和 JWT 的用户认证能力，以及对象级权限校验辅助函数。
API Key 适合自托管单实例；JWT（P1-1）支持多用户注册/登录与 owner_id 隔离。
"""

import asyncio
import datetime
import hashlib
import hmac
import logging
import time
from typing import Optional
import uuid

import bcrypt
import jwt as pyjwt
from fastapi import Depends, HTTPException, Security, status, WebSocket, WebSocketDisconnect
from fastapi.security import APIKeyHeader, HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy import select
from starlette.exceptions import WebSocketException
from pydantic import BaseModel

from src.config import settings
from src.utils.error_handling import ErrorSeverity, log_exception
from src.utils.log_context import bind_user

logger = logging.getLogger(__name__)

# WS 首帧鉴权等待时长：超时未发 auth 帧视为无效客户端
WS_AUTH_TIMEOUT_SECONDS = 10.0

# JWT 算法（HS256 对称签名，SECRET_KEY 即密钥）
JWT_ALGORITHM = "HS256"

# 用户级 API Key last_used_at 写库节流：距上次记录超过该秒数才 UPDATE，
# 防止每个认证请求都写库（泄露感知线索只需分钟级精度）
API_KEY_LAST_USED_THROTTLE_SECONDS = 60.0

# SEC-10：JWT 吊销名单。jti 同时写入进程内集合（保证本 worker 立即生效）与
# Redis（多 worker 一致）；Redis 不可用时降级为进程内名单，不阻断认证主链路。
_JWT_REVOKED_PREFIX = "rag:jwt:revoked:"
_revoked_jtis: dict[str, float] = {}
_revocation_redis = None
_revocation_retry_at = 0.0


def _get_revocation_redis():
    """懒加载同步 Redis 客户端（短超时，失败返回 None）。"""
    global _revocation_redis
    if _revocation_redis is not None:
        return _revocation_redis
    try:
        import redis as sync_redis

        password = getattr(settings.redis, "REDIS_PASSWORD", None)
        _revocation_redis = sync_redis.Redis(
            host=settings.redis.REDIS_HOST,
            port=settings.redis.REDIS_PORT,
            db=settings.redis.REDIS_DB,
            password=password or None,
            socket_connect_timeout=0.3,
            socket_timeout=0.3,
            decode_responses=True,
        )
    except Exception as exc:
        # 吊销名单是安全增强：Redis 不可用时降级为进程内名单（多副本下弱化为尽力吊销）
        log_exception(
            logger, exc,
            action="auth.jwt.revocation_redis_init",
            severity=ErrorSeverity.RECOVERABLE,
            message="JWT 吊销 Redis 客户端初始化失败，降级进程内名单",
        )
        _revocation_redis = None
    return _revocation_redis


def _revoke_jti(jti: Optional[str], exp: Optional[int]) -> None:
    """把 jti 加入吊销名单（本地 + Redis，TTL 到 token 过期）。"""
    if not jti:
        return
    now = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
    expires_at = int(exp or 0) or (now + 3600)
    if expires_at <= now:
        return
    _revoked_jtis[jti] = expires_at
    if len(_revoked_jtis) > 5000:
        _revoked_jtis.clear()
    client = _get_revocation_redis()
    if client is None:
        return
    try:
        client.set(f"{_JWT_REVOKED_PREFIX}{jti}", "1", ex=max(1, expires_at - now))
    except Exception as exc:
        log_exception(
            logger, exc,
            action="auth.jwt.revocation_write",
            severity=ErrorSeverity.RECOVERABLE,
            message="JWT 吊销写入 Redis 失败，仅本进程生效",
        )


def _is_jti_revoked(jti: Optional[str]) -> bool:
    global _revocation_retry_at
    if not jti:
        return False
    now = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
    expires_at = _revoked_jtis.get(jti)
    if expires_at and expires_at > now:
        return True
    if time.monotonic() < _revocation_retry_at:
        return False
    client = _get_revocation_redis()
    if client is None:
        return False
    try:
        return bool(client.exists(f"{_JWT_REVOKED_PREFIX}{jti}"))
    except Exception as exc:
        # Redis 故障时 30s 内不再重试，避免每个请求都阻塞到超时。
        # 注意这是"吊销检查不可用 → 按未吊销放行"的 fail-open 分支，必须留痕。
        _revocation_retry_at = time.monotonic() + 30
        log_exception(
            logger, exc,
            action="auth.jwt.revocation_check",
            severity=ErrorSeverity.RECOVERABLE,
            message="JWT 吊销状态查询失败，30s 内跳过吊销检查（fail-open）",
        )
        return False

# 认证方式声明
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
admin_key_header = APIKeyHeader(name="X-Admin-Key", auto_error=False)
jwt_bearer = HTTPBearer(auto_error=False)


class CurrentUser(BaseModel):
    """当前认证用户信息。"""

    user_id: str
    is_authenticated: bool
    # 认证来源：jwt / user_api_key / global_api_key / anonymous / admin_key
    # 个人随笔等私密空间据此区分「独立有效个人账号」与匿名/共享密钥。
    auth_method: str = "jwt"


# 单实例默认用户
_DEFAULT_USER = CurrentUser(user_id="default", is_authenticated=True, auth_method="anonymous")


def _verify_api_key(api_key: Optional[str]) -> bool:
    """校验 API Key 是否匹配配置（常量时间比较，防止时序攻击）。"""
    configured_key = getattr(settings, "API_KEY", None) or getattr(settings.security, "API_KEY", None)
    if not configured_key:
        return False
    return hmac.compare_digest((api_key or "").encode(), configured_key.encode())


def _user_api_keys_enabled() -> bool:
    """读取用户级 API Key 开关（E.6；请求时求值，便于测试覆盖）。"""
    return bool(
        getattr(settings, "USER_API_KEYS_ENABLED", None)
        or getattr(settings.security, "USER_API_KEYS_ENABLED", False)
    )


async def _resolve_api_key(api_key: str) -> Optional[CurrentUser]:
    """解析用户级 API Key（E.6）。

    在全局 API_KEY 未命中后调用：按 SHA-256 哈希查 user_api_keys，
    命中有效（未吊销/未过期）Key 则返回绑定用户——user_id 即资源
    owner_id，require_owner / KB 归属校验等隔离链路与 JWT 完全一致。

    - 开关关闭时直接返回 None（零查询开销）；
    - 使用一次性短会话，不占用请求级 DB 会话（P1-9/P1-10 教训）；
    - last_used_at 按 API_KEY_LAST_USED_THROTTLE_SECONDS 节流更新，
      写库失败 best-effort 不影响认证结果。

    Args:
        api_key: X-API-Key 头的明文内容。

    Returns:
        CurrentUser: 命中有效 Key 时返回绑定用户；否则 None。
    """
    if not _user_api_keys_enabled():
        return None
    from src.database import async_session_maker
    from src.models import UserApiKey

    key_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
    now = datetime.datetime.now(datetime.timezone.utc)
    async with async_session_maker() as db:
        try:
            key_row = await db.scalar(select(UserApiKey).where(UserApiKey.key_hash == key_hash))
        except Exception as e:  # noqa: BLE001 —— 认证链 DB 故障按未命中处理，不向调用方扩散
            # fail-closed：查不到有效 Key 即按未认证处理（不泄露 DB 故障给调用方）
            log_exception(
                logger, e,
                action="auth.api_key.lookup",
                severity=ErrorSeverity.RECOVERABLE,
                message="用户级 API Key 查询失败，按未命中处理（返回 401）",
            )
            return None
        if key_row is None or not key_row.is_valid(now):
            return None
        # last_used_at 节流更新；SQLite 测试库读回 naive datetime，统一按 UTC 补时区再相减
        last_used = key_row.last_used_at
        if last_used is not None and last_used.tzinfo is None:
            last_used = last_used.replace(tzinfo=datetime.timezone.utc)
        if last_used is None or (now - last_used).total_seconds() > API_KEY_LAST_USED_THROTTLE_SECONDS:
            key_row.last_used_at = now
            try:
                await db.commit()
            except Exception as e:  # noqa: BLE001
                await db.rollback()
                log_exception(
                    logger, e,
                    action="auth.api_key.touch_last_used",
                    severity=ErrorSeverity.RECOVERABLE,
                    message="API Key last_used_at 更新失败，已忽略（下次请求再试）",
                )
        return CurrentUser(user_id=str(key_row.user_id), is_authenticated=True, auth_method="user_api_key")


def _get_secret_key() -> str:
    """获取 JWT 签名密钥（未配置返回空串）。"""
    return getattr(settings, "SECRET_KEY", "") or getattr(settings.security, "SECRET_KEY", "")


def hash_password(plain_password: str) -> str:
    """bcrypt 哈希明文密码。"""
    return bcrypt.hashpw(plain_password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain_password: str, password_hash: str) -> bool:
    """校验明文密码与 bcrypt 哈希是否匹配。"""
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), password_hash.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def create_access_token(user_id: str, orig_iat: Optional[datetime.datetime] = None) -> str:
    """为指定用户签发 JWT access token。

    Args:
        user_id: 用户 ID（即资源 owner_id）。
        orig_iat: 刷新链首签时间（None = 新登录，取当前时间）。
            /auth/refresh 换发时透传，保证滑动窗口（ACCESS_TOKEN_REFRESH_MAX_AGE_DAYS）
            从首次登录起算而非从每次刷新起算。

    Returns:
        编码后的 JWT 字符串。

    Raises:
        ValueError: SECRET_KEY 未配置时抛出。
    """
    secret = _get_secret_key()
    if not secret:
        raise ValueError("SECRET_KEY 未配置，无法签发 JWT")
    now = datetime.datetime.now(datetime.timezone.utc)
    expire_minutes = getattr(settings, "ACCESS_TOKEN_EXPIRE_MINUTES", None) or getattr(
        settings.security, "ACCESS_TOKEN_EXPIRE_MINUTES", 60
    )
    # NumericDate（epoch 秒）：pyjwt 2.13 起不再自动序列化 datetime
    payload = {
        "sub": user_id,
        "iat": int(now.timestamp()),
        "exp": int((now + datetime.timedelta(minutes=expire_minutes)).timestamp()),
        "orig_iat": int((orig_iat or now).timestamp()),
        "jti": uuid.uuid4().hex,
    }
    return pyjwt.encode(payload, secret, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> Optional[dict]:
    """解码并校验 JWT（签名 + 有效期），返回 payload；无效返回 None。"""
    secret = _get_secret_key()
    if not secret:
        return None
    try:
        return pyjwt.decode(token, secret, algorithms=[JWT_ALGORITHM])
    except pyjwt.PyJWTError:
        return None


def refresh_access_token(token: str) -> Optional[str]:
    """滑动窗口刷新：凭签名有效的 token 换发新 token。

    规则：
    - 仅校验签名（options 关闭 verify_exp）：允许原 token 已过有效期——
      前端 401 触发续期时手里的正是过期 token，若此处仍校验 exp 则续期
      永远无法救回过期会话；
    - 滑动窗口硬上限：首签时间取 orig_iat（旧 token 无该字段时回退 iat，
      向后兼容），距今超过 ACCESS_TOKEN_REFRESH_MAX_AGE_DAYS 天即拒绝，
      因此被盗 token 最长存活受该窗口约束而非无限续期；
    - ACCESS_TOKEN_REFRESH_MAX_AGE_DAYS=0 时刷新整体禁用。

    Returns:
        新签发的 JWT（orig_iat 保留）；不可刷新时返回 None。
    """
    secret = _get_secret_key()
    if not secret:
        return None
    try:
        payload = pyjwt.decode(
            token, secret, algorithms=[JWT_ALGORITHM], options={"verify_exp": False}
        )
    except pyjwt.PyJWTError:
        return None
    sub = payload.get("sub")
    if not sub:
        return None
    if _is_jti_revoked(payload.get("jti")):
        return None
    max_age_days = getattr(settings, "ACCESS_TOKEN_REFRESH_MAX_AGE_DAYS", None) or getattr(
        settings.security, "ACCESS_TOKEN_REFRESH_MAX_AGE_DAYS", 7
    )
    if max_age_days <= 0:
        return None
    orig_iat = payload.get("orig_iat") or payload.get("iat")
    if orig_iat is None:
        return None
    try:
        orig_dt = datetime.datetime.fromtimestamp(int(orig_iat), tz=datetime.timezone.utc)
    except (ValueError, OSError, OverflowError):
        return None
    now = datetime.datetime.now(datetime.timezone.utc)
    if now - orig_dt > datetime.timedelta(days=max_age_days):
        return None
    # SEC-10：refresh 轮换——旧 token 立即失效，避免同一 token 无限续期
    _revoke_jti(payload.get("jti"), payload.get("exp"))
    return create_access_token(str(sub), orig_iat=orig_dt)


def logout_token(token: str) -> bool:
    """吊销 access token（登出/改密后调用）；无效或已过期 token 静默成功。"""
    secret = _get_secret_key()
    if not secret:
        return False
    try:
        payload = pyjwt.decode(
            token, secret, algorithms=[JWT_ALGORITHM], options={"verify_exp": False}
        )
    except pyjwt.PyJWTError:
        return False
    _revoke_jti(payload.get("jti"), payload.get("exp"))
    return True


def _extract_user_from_jwt(credentials: HTTPAuthorizationCredentials) -> Optional[CurrentUser]:
    """从 JWT token 中提取用户信息。

    校验签名与有效期；不查库（无会话表，删号后 token 自然过期失效）。

    Returns:
        CurrentUser: 校验通过时返回；无效/过期/SECRET_KEY 未配置时返回 None。
    """
    secret = _get_secret_key()
    if not secret:
        return None
    try:
        payload = pyjwt.decode(credentials.credentials, secret, algorithms=[JWT_ALGORITHM])
    except pyjwt.PyJWTError:
        return None
    sub = payload.get("sub")
    if not sub:
        return None
    if _is_jti_revoked(payload.get("jti")):
        return None
    return CurrentUser(user_id=str(sub), is_authenticated=True, auth_method="jwt")


def verify_jwt_token(token: str) -> Optional[CurrentUser]:
    """校验裸 token 字符串（WebSocket 首帧鉴权用）。"""
    secret = _get_secret_key()
    if not secret:
        return None
    try:
        payload = pyjwt.decode(token, secret, algorithms=[JWT_ALGORITHM])
    except pyjwt.PyJWTError:
        return None
    sub = payload.get("sub")
    if not sub:
        return None
    if _is_jti_revoked(payload.get("jti")):
        return None
    return CurrentUser(user_id=str(sub), is_authenticated=True, auth_method="jwt")


def validate_uuid_user_id(user_id: str) -> bool:
    """校验 user_id 是否为合法 UUID（JWT 用户应来自 users 表主键）。"""
    try:
        uuid.UUID(user_id)
        return True
    except (ValueError, AttributeError):
        return False


def _bind_auth_user(user: CurrentUser) -> CurrentUser:
    """OPS-3：认证成功后把 user_id 写入日志上下文（贯穿后续服务层日志）。"""
    bind_user(user.user_id)
    return user


async def _resolve_current_user(
    api_key: Optional[str],
    jwt_credentials: Optional[HTTPAuthorizationCredentials],
) -> Optional[CurrentUser]:
    """凭据解析（不抛异常）：通过返回用户，缺失/无效返回 None。

    单独拆出的原因见 ``require_admin``：管理接口的应急通道必须在**没有**
    登录态时也能用，若直接依赖 ``get_current_user``，401 会在进入
    ``require_admin`` 函数体之前就抛出，X-Admin-Key 永远不会被检查——
    救援通道变成了「只有没被锁的人才能用」。
    """
    configured_key = getattr(settings, "API_KEY", None) or getattr(settings.security, "API_KEY", None)

    if api_key and _verify_api_key(api_key):
        return _bind_auth_user(
            CurrentUser(user_id="api_key_user", is_authenticated=True, auth_method="global_api_key")
        )

    # 用户级 API Key（E.6）：全局 Key 未命中时按哈希解析绑定用户。
    # 仅在携带 X-API-Key 头且开关开启时才产生一次 DB 查询，JWT 主路径零开销。
    if api_key:
        user = await _resolve_api_key(api_key)
        if user:
            return _bind_auth_user(user)

    if jwt_credentials:
        user = _extract_user_from_jwt(jwt_credentials)
        if user:
            return _bind_auth_user(user)

    # 未配置 API_KEY 且非生产环境：开发模式允许匿名访问。
    # 按 IS_PRODUCTION（APP_ENV）判定而非 IN_DOCKER：非 Docker 裸跑的
    # 生产部署（APP_ENV=prod）同样拒绝匿名，堵住绕过 Docker 判定的缺口。
    # 注意置于 JWT 校验之后，避免已登录 JWT 用户被并入默认用户。
    if not configured_key and not settings.IS_PRODUCTION:
        return _DEFAULT_USER

    return None


async def get_current_user(
    api_key: Optional[str] = Security(api_key_header),
    jwt_credentials: Optional[HTTPAuthorizationCredentials] = Security(jwt_bearer),
) -> CurrentUser:
    """获取当前认证用户。

    校验顺序：
    1. X-API-Key 头；
    2. Authorization: Bearer <JWT>（有效则返回对应用户）；
    3. 未配置 API_KEY 且非生产环境时，返回默认用户（开发模式匿名放行）。

    生产环境（含非 Docker 裸跑 APP_ENV=prod）必须配置 API_KEY，
    否则除有效 JWT 外拒绝所有请求。

    Args:
        api_key: API Key 头内容。
        jwt_credentials: JWT Bearer 凭证。

    Returns:
        CurrentUser: 当前用户信息。

    Raises:
        HTTPException: 认证失败时抛出 401。
    """
    user = await _resolve_current_user(api_key, jwt_credentials)
    if user is not None:
        return user
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="无效的认证凭据",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def _optional_current_user(
    api_key: Optional[str] = Security(api_key_header),
    jwt_credentials: Optional[HTTPAuthorizationCredentials] = Security(jwt_bearer),
) -> Optional[CurrentUser]:
    """同 ``get_current_user``，但无凭据时返回 None 而不是 401（仅供 require_admin）。"""
    return await _resolve_current_user(api_key, jwt_credentials)


async def get_current_user_for_ws(websocket: WebSocket) -> CurrentUser:
    """WebSocket 首帧鉴权。

    浏览器 WebSocket 无法携带自定义请求头，而 query parameter 传密钥会进入
    反向代理访问日志与浏览器历史。改为连接建立后由客户端首帧发送
    ``{"type": "auth", "api_key": "..."}`` 完成认证，认证通过前不推送任何业务数据。

    流程：
    1. accept 接受连接（握手阶段不校验，凭据不落 URL）；
    2. 开发模式（未配置 API_KEY 且非生产环境）直接放行；
    3. 等待首帧 auth（超时 ``WS_AUTH_TIMEOUT_SECONDS`` 秒）；
    4. 校验通过发送 ``{"type": "auth_ok"}``，失败以 1008 关闭连接。

    Args:
        websocket: FastAPI WebSocket 对象。

    Returns:
        CurrentUser: 当前认证用户信息。

    Raises:
        WebSocketException: 认证失败/超时时抛出（连接已以 1008 关闭），
            用于终止端点协程。
    """
    await websocket.accept()

    configured_key = getattr(settings, "API_KEY", None) or getattr(settings.security, "API_KEY", None)

    # 未配置 API_KEY 且非生产环境：开发模式允许匿名访问（判定口径同 get_current_user）
    if not configured_key and not settings.IS_PRODUCTION:
        await websocket.send_json({"type": "auth_ok"})
        return _DEFAULT_USER

    try:
        first_frame = await asyncio.wait_for(
            websocket.receive_json(), timeout=WS_AUTH_TIMEOUT_SECONDS
        )
    except (asyncio.TimeoutError, TimeoutError):
        await websocket.close(code=1008, reason="认证超时")
        raise WebSocketException(code=1008, reason="认证超时")
    except WebSocketDisconnect:
        # 客户端在鉴权前断开，无需再发 close 帧
        raise WebSocketException(code=1008, reason="连接已断开")
    except (ValueError, RuntimeError):
        # 非 JSON 帧（receive_json 抛 JSONDecodeError/ValueError）或二进制帧
        # （starlette 抛 RuntimeError）；断开/超时已由上方分支单独捕获
        await websocket.close(code=1008, reason="无效的认证帧")
        raise WebSocketException(code=1008, reason="无效的认证帧")

    api_key = first_frame.get("api_key") if isinstance(first_frame, dict) else None
    if api_key and _verify_api_key(api_key):
        await websocket.send_json({"type": "auth_ok"})
        return _bind_auth_user(
            CurrentUser(user_id="api_key_user", is_authenticated=True, auth_method="global_api_key")
        )

    # 用户级 API Key（E.6）：全局 Key 未命中时按哈希解析绑定用户
    if api_key:
        user = await _resolve_api_key(api_key)
        if user:
            await websocket.send_json({"type": "auth_ok"})
            return _bind_auth_user(user)

    # JWT 用户：首帧 {"type": "auth", "token": "<access_token>"}
    token = first_frame.get("token") if isinstance(first_frame, dict) else None
    if token:
        user = verify_jwt_token(token)
        if user:
            await websocket.send_json({"type": "auth_ok"})
            return _bind_auth_user(user)

    await websocket.close(code=1008, reason="无效的认证凭据")
    raise WebSocketException(code=1008, reason="无效的认证凭据")


def require_owner(owner_id: str, current_user: CurrentUser) -> None:
    """校验当前用户是否为资源所有者（per-user 隔离）。

    规则：
    - 资源 owner_id 与当前用户 ID 必须一致（含 api_key_user，创建资源时
      owner_id 一律记录为当前用户 ID，因此单租户 API Key 形态天然自洽）；
    - owner_id 为空的遗留数据：开发模式兼容放行；生产（Docker）拒绝访问，
      需用 scripts/migrate_owner_id.py 补齐后访问；
    - 开发模式默认用户（default）在非 Docker 环境放行所有资源。

    Args:
        owner_id: 资源所有者 ID。
        current_user: 当前认证用户。

    Raises:
        HTTPException: 无权限时抛出 403。
    """
    if not current_user.is_authenticated:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="请先登录")
    if not owner_id:
        # 遗留数据（owner_id 为空）：开发模式兼容放行；生产环境收紧拒绝，
        # 避免无主资源被任意已登录用户访问，须先迁移补齐归属。
        if settings.IN_DOCKER:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="该资源缺少所有者信息，请迁移补齐后访问")
        return
    if owner_id != current_user.user_id:
        # 开发模式默认用户可访问所有资源（向后兼容）
        if current_user.user_id == "default" and not settings.IN_DOCKER:
            return
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权访问该资源")


async def _is_admin_user(current_user: CurrentUser) -> bool:
    """查询当前登录用户是否为管理员（P0-2）。

    每次调用一次短会话查询，而不是把 ``is_admin`` 写进 JWT：
    写进 token 意味着「降权」要等 token 过期才生效，而 JWT 吊销名单只覆盖
    登出场景。管理员接口调用频率低（配置页/模型管理），一次索引查询的代价
    远小于「用已撤销的管理员令牌继续改配置」的后果。

    DB 故障时**按拒绝处理**（fail-closed）：这是授权判断，放行比报错更危险。

    `user_id` 不是 UUID 的身份（开发默认用户 ``default``、全局 API Key 的
    ``api_key_user``）一律不是管理员——它们没有对应的用户记录。
    """
    if not current_user.is_authenticated:
        return False
    try:
        uid = uuid.UUID(current_user.user_id)
    except (ValueError, AttributeError, TypeError):
        return False

    from src.database import async_session_maker
    from src.models import User

    try:
        async with async_session_maker() as db:
            flag = await db.scalar(select(User.is_admin).where(User.id == uid))
        return bool(flag)
    except Exception as exc:  # noqa: BLE001 —— 授权路径需覆盖所有异常
        log_exception(
            logger,
            exc,
            action="auth.admin_lookup",
            severity=ErrorSeverity.REPORTABLE,
            message="管理员身份查询失败，按无权限处理",
            user_id=current_user.user_id,
        )
        return False


async def require_admin(
    current_user: Optional[CurrentUser] = Depends(_optional_current_user),
    x_admin_key: Optional[str] = Security(admin_key_header),
) -> CurrentUser:
    """管理操作鉴权（全局配置修改、指标重置等）。

    三条通道，按优先级：

    1. **登录用户且 ``users.is_admin``**（主通道）——权限挂在「人」上，
       审计能记到具体账号；
    2. **``X-Admin-Key`` 全局密钥**（应急引导）——仅用于首次部署、
       ``create_admin`` 不可用、或管理员账号被锁死时的救援通道；
    3. **开发模式且未配置 ``ADMIN_KEY``**（保持原有便利）——生产一律 403。

    第 2 条不再是唯一入口：这正是此前的缺口——审计里没有「谁」，
    且拿到一把 Key 就是全体管理员。

    注：这里依赖的是 ``_optional_current_user`` 而非 ``get_current_user``。
    后者在没有凭据时直接抛 401，应急通道就永远进不来（P0-2 部署实测：
    带正确 X-Admin-Key 仍返回 401）——救援通道不能要求「你先能登录」。
    """
    if current_user is not None and await _is_admin_user(current_user):
        return current_user

    admin_key = getattr(settings.security, "ADMIN_KEY", None)
    if admin_key:
        if x_admin_key and hmac.compare_digest(x_admin_key.encode(), admin_key.encode()):
            # 应急通道可被任何持有 Key 的调用方使用，必须留痕（无登录态时记 -）
            logger.warning(
                "管理接口经由全局 ADMIN_KEY 访问（非用户身份）: user_id=%s",
                current_user.user_id if current_user is not None else "-",
            )
            return (
                current_user
                if current_user is not None
                else CurrentUser(user_id="admin_key", is_authenticated=True, auth_method="admin_key")
            )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="需要管理员账号或有效的 X-Admin-Key",
        )
    if settings.IS_PRODUCTION:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="生产环境执行管理操作需管理员账号（scripts/create_admin.py）或配置 ADMIN_KEY",
        )
    if current_user is None:
        # 开发模式未配置任何 Key：保持「匿名可用」，与 get_current_user 的开发放行一致
        return _DEFAULT_USER
    return current_user
