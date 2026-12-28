"""P1-01a 独占隔离 PostgreSQL 测试库夹具（review-835f4dd P0）。

原则：
- 绝不清空/删除传入数据库里已有的 schema、表或数据；测试只操作**自己创建的**
  随机命名独占数据库，并在结束时只销毁这一个数据库；
- 任何 DDL 之前先校验：URL 为 PostgreSQL、指向本机回环地址、数据库名带隔离前缀、
  同步与异步连接落在同一实例同一数据库、库注释中的随机 token 一致、库初始为空；
  任一不满足立即抛出 `IsolationError`，不做任何修改；
- 创建数据库需要 `CREATEDB` 权限；权限不足/连接不可用抛出 `IsolationUnavailable`，
  由调用方转为跳过（不视为测试失败，也不降级到已有库运行）。
"""

from __future__ import annotations

import asyncio
import os
import re
import uuid
from dataclasses import dataclass
from typing import Mapping, Optional

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.exc import DBAPIError, OperationalError, ProgrammingError
from sqlalchemy.ext.asyncio import create_async_engine

ISOLATION_PREFIX = "p1_isolated_"
MARKER_PREFIX = "p1-01a-isolated:"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
SYNC_DRIVER = "postgresql+psycopg2"
ASYNC_DRIVER = "postgresql+asyncpg"


class IsolationError(RuntimeError):
    """隔离条件不满足（配置/环境不安全），必须在任何 DDL 之前中止。"""


class IsolationUnavailable(RuntimeError):
    """当前环境没有可用的隔离创建能力（未配置或权限不足），调用方应跳过。"""


@dataclass(frozen=True)
class IsolatedDatabase:
    name: str
    token: str
    admin_url: str
    sync_url: str
    async_url: str
    created: bool


def _is_loopback(host: Optional[str]) -> bool:
    return (host or "").lower() in LOOPBACK_HOSTS


def _parse_postgres_url(raw: str, label: str) -> URL:
    if not raw or not isinstance(raw, str):
        raise IsolationError(f"{label} 为空")
    if raw.startswith("postgresql+asyncpg://") or raw.startswith("postgresql://") or raw.startswith("postgresql+psycopg2://"):
        pass
    else:
        raise IsolationError(f"{label} 必须是 PostgreSQL URL（拒绝误连其他数据库）")
    try:
        url = make_url(raw)
    except Exception as exc:  # noqa: BLE001 - SQLAlchemy 解析错误统一转成隔离错误
        raise IsolationError(f"{label} 不是合法数据库 URL：{exc}") from exc
    if not url.drivername.startswith("postgresql"):
        raise IsolationError(f"{label} 必须是 PostgreSQL URL（当前 driver={url.drivername}）")
    if not _is_loopback(url.host):
        raise IsolationError(f"{label} 必须指向本机回环地址（当前 host={url.host}）")
    if not url.database:
        raise IsolationError(f"{label} 缺少数据库名")
    return url


def _build_pair(admin: URL, name: str) -> tuple[str, str]:
    sync = admin.set(drivername=SYNC_DRIVER, database=name)
    async_ = admin.set(drivername=ASYNC_DRIVER, database=name)
    return sync.render_as_string(hide_password=False), async_.render_as_string(hide_password=False)


def validate_isolated_pair(
    sync_url: str,
    async_url: str,
    *,
    expected_name: Optional[str] = None,
    expected_token: Optional[str] = None,
) -> tuple[str, str]:
    """在任何连接/DDL 前校验同步/异步 URL 指向同一独占隔离库。返回 (dbname, token)。"""
    sync = _parse_postgres_url(sync_url, "P1_TEST_PG_SYNC_URL")
    async_ = _parse_postgres_url(async_url, "P1_TEST_PG_ASYNC_URL")
    if sync.drivername != SYNC_DRIVER:
        raise IsolationError(f"同步连接需使用 {SYNC_DRIVER}（当前 {sync.drivername}）")
    if async_.drivername != ASYNC_DRIVER:
        raise IsolationError(f"异步连接需使用 {ASYNC_DRIVER}（当前 {async_.drivername}）")
    for key in ("host", "port", "database", "username"):
        if getattr(sync, key) != getattr(async_, key):
            raise IsolationError(
                f"同步与异步连接不一致：{key} sync={getattr(sync, key)!r} async={getattr(async_, key)!r}（拒绝执行）"
            )
    dbname = sync.database or ""
    if not dbname.startswith(ISOLATION_PREFIX):
        raise IsolationError(
            f"数据库名必须带隔离前缀 {ISOLATION_PREFIX!r}（当前 {dbname!r}）；拒绝在非独占库上运行"
        )
    if expected_name is not None and dbname != expected_name:
        raise IsolationError(f"URL 数据库名 {dbname!r} 与夹具创建的 {expected_name!r} 不一致")
    if expected_token is not None:
        if not re.fullmatch(r"[0-9a-f]{16,64}", expected_token):
            raise IsolationError("隔离 token 非法")
    return dbname, expected_token or ""


def _admin_engine(admin_url: str) -> Engine:
    url = _parse_postgres_url(admin_url, "P1_TEST_PG_ADMIN_URL")
    return create_engine(url.set(drivername=SYNC_DRIVER), isolation_level="AUTOCOMMIT", pool_pre_ping=True)


def _is_permission_error(exc: BaseException) -> bool:
    orig = getattr(exc, "orig", None)
    code = getattr(orig, "pgcode", None)
    message = str(exc).lower()
    return code == "42501" or "permission denied" in message or "must be superuser" in message


def create_isolated_database(admin_url: str) -> IsolatedDatabase:
    """创建随机命名的独占空库并写入隔离注释；失败时只清理自己已创建的资源。"""
    admin = _parse_postgres_url(admin_url, "P1_TEST_PG_ADMIN_URL")
    token = uuid.uuid4().hex
    name = f"{ISOLATION_PREFIX}{token[:16]}"
    sync_url, async_url = _build_pair(admin, name)
    engine: Optional[Engine] = None
    created = False
    try:
        engine = _admin_engine(admin_url)
        try:
            conn_ctx = engine.connect()
            conn = conn_ctx.__enter__()
        except (OperationalError, DBAPIError) as exc:
            raise IsolationUnavailable(f"无法连接隔离 PostgreSQL 管理库：{exc}") from exc
        try:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name}
            ).scalar_one_or_none()
            if exists:
                raise IsolationError(f"随机隔离库名冲突：{name}（未执行任何 DDL）")
            try:
                conn.execute(text(f'CREATE DATABASE "{name}"'))
            except (ProgrammingError, OperationalError, DBAPIError) as exc:
                if _is_permission_error(exc):
                    raise IsolationUnavailable(
                        f"当前测试账号无权创建独占隔离数据库（需要 CREATEDB）：{exc}"
                    ) from exc
                raise IsolationUnavailable(f"无法创建独占隔离数据库：{exc}") from exc
            created = True
            marker = f"{MARKER_PREFIX}{token}"
            conn.execute(text(f"COMMENT ON DATABASE \"{name}\" IS '{marker}'"))
        finally:
            conn_ctx.__exit__(None, None, None)
        db = IsolatedDatabase(
            name=name, token=token, admin_url=admin_url, sync_url=sync_url, async_url=async_url, created=True
        )
        verify_live_pair(db, require_empty=True)
        return db
    except Exception:
        if created and engine is not None:
            _drop_quietly(engine, name, token)
        raise
    finally:
        if engine is not None:
            engine.dispose()


def _drop_quietly(engine: Engine, name: str, token: str) -> None:
    try:
        with engine.connect() as conn:
            desc = conn.execute(
                text("SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = :n"),
                {"n": name},
            ).scalar_one_or_none()
            if desc != f"{MARKER_PREFIX}{token}":
                return
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    except Exception:  # noqa: BLE001 - 清理失败不掩盖原始错误
        pass


def drop_isolated_database(db: IsolatedDatabase) -> None:
    """只销毁夹具自己创建的数据库；不触碰任何其他库。"""
    if not db.created or not db.name.startswith(ISOLATION_PREFIX):
        return
    engine = _admin_engine(db.admin_url)
    try:
        with engine.connect() as conn:
            desc = conn.execute(
                text("SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = :n"),
                {"n": db.name},
            ).scalar_one_or_none()
            if desc != f"{MARKER_PREFIX}{db.token}":
                raise IsolationError(
                    f"隔离库 {db.name} 的标记不匹配，拒绝删除（实际标记 {desc!r}）"
                )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db.name}" WITH (FORCE)'))
    finally:
        engine.dispose()


def assert_database_empty(engine: Engine, db: IsolatedDatabase) -> None:
    """确认是独占空库：当前库名、隔离注释、无任何用户关系/schema；否则在 DDL 前抛错。"""
    with engine.connect() as conn:
        current = conn.execute(text("SELECT current_database()")).scalar_one()
        if current != db.name:
            raise IsolationError(f"实际连接库 {current!r} 不是夹具创建的隔离库 {db.name!r}")
        desc = conn.execute(
            text("SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = current_database()")
        ).scalar_one_or_none()
        if db.created and desc != f"{MARKER_PREFIX}{db.token}":
            raise IsolationError(f"隔离库注释标记不匹配（实际 {desc!r}），拒绝执行 DDL")
        relations = int(
            conn.execute(
                text(
                    "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'"
                )
            ).scalar_one()
        )
        user_schemas = int(
            conn.execute(
                text(
                    "SELECT count(*) FROM pg_namespace "
                    "WHERE nspname !~ '^pg_' AND nspname NOT IN ('information_schema', 'public')"
                )
            ).scalar_one()
        )
    if relations or user_schemas:
        raise IsolationError(
            f"隔离库 {db.name} 初始不为空（relations={relations}, user_schemas={user_schemas}）；拒绝执行任何 DDL"
        )


def verify_live_pair(db: IsolatedDatabase, *, require_empty: bool = False) -> None:
    """分别用同步与异步驱动连接，确认同库、同标记，可选确认初始为空。"""
    validate_isolated_pair(
        db.sync_url, db.async_url, expected_name=db.name, expected_token=db.token or None
    )

    async def _async_probe() -> tuple[str, Optional[str]]:
        engine = create_async_engine(db.async_url, pool_pre_ping=False)
        try:
            async with engine.connect() as conn:
                current = (await conn.execute(text("SELECT current_database()"))).scalar_one()
                desc = (
                    await conn.execute(
                        text(
                            "SELECT shobj_description(oid, 'pg_database') "
                            "FROM pg_database WHERE datname = current_database()"
                        )
                    )
                ).scalar_one_or_none()
            return str(current), desc
        finally:
            await engine.dispose()

    async_name, async_desc = asyncio.run(_async_probe())
    sync_engine = create_engine(db.sync_url, pool_pre_ping=False)
    try:
        with sync_engine.connect() as conn:
            sync_name = conn.execute(text("SELECT current_database()")).scalar_one()
            sync_desc = conn.execute(
                text(
                    "SELECT shobj_description(oid, 'pg_database') "
                    "FROM pg_database WHERE datname = current_database()"
                )
            ).scalar_one_or_none()
        if sync_name != db.name or async_name != db.name:
            raise IsolationError(
                f"同步/异步连接未落在同一隔离库：sync={sync_name!r}, async={async_name!r}, expected={db.name!r}"
            )
        if db.created:
            expected = f"{MARKER_PREFIX}{db.token}"
            if sync_desc != expected or async_desc != expected:
                raise IsolationError("同步/异步连接的隔离库注释标记不一致，拒绝执行 DDL")
        if require_empty:
            assert_database_empty(sync_engine, db)
    finally:
        sync_engine.dispose()


def resolve_isolated_database(env: Optional[Mapping[str, str]] = None) -> IsolatedDatabase:
    """由夹具创建独占随机库；未配置管理库或权限不足时抛出 `IsolationUnavailable`（调用方跳过）。"""
    env = os.environ if env is None else env
    admin_url = env.get("P1_TEST_PG_ADMIN_URL", "")
    if not admin_url:
        raise IsolationUnavailable(
            "需要 P1_TEST_PG_ADMIN_URL（指向本机一次性 PostgreSQL 的管理库，夹具将创建并销毁独占随机库）"
        )
    return create_isolated_database(admin_url)
