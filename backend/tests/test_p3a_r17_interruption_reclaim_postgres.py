"""R17 运行中断后租约回收的隔离 PostgreSQL 回归测试。

固化 ``.local/project-assistant/review-3a62e938/interruption.py`` 曾证明的行为：

1. 独立 Python 子进程中的生成 worker 在 provider ``cancel_check`` 探测后直接
   ``os._exit(23)``（模拟进程被 kill / 崩溃，**不提交**最终结果）；
2. 另一会话读到旧批次仍为 ``running`` 且 ``versions_summary`` 为空；
3. 真实等待超过 ``stale_running_sec=30`` 秒测试租约（**不修改任何时间字段**）后，
   新会话通过 ``get_batch`` 惰性回收：旧批次 ``failed`` /
   ``error_code=stale_batch_reclaimed`` / 零版本；
4. 用新的 ``client_request_id`` 重试得到 201 ``succeeded`` 两稿；旧批次保持
   ``failed`` 且始终无稿。

安全边界：

- 仅使用 ``tests/pg_isolation.py`` 创建的随机命名独占库（``p1_isolated_*``），
  未配置 ``P1_TEST_PG_ADMIN_URL`` 时整体 skip，绝不连接既有库 / 5433 /
  postgres-dev / 真实数据；
- 全部账号、笔记、快照、作品均为合成数据；provider 为
  ``SimulatedGenerationModel`` 子类 + mock 路由，无真实模型与网络外发；
- 父进程 engine 在 finally 中 dispose，临时库由 ``isolated_db`` 夹具删除；
  子进程以硬退出模拟崩溃，其连接随进程死亡由 PostgreSQL 回收。
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.models import PersonalWritingGenerationBatch, PersonalWritingVersion
from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_writing_service as writing_svc
from tests.pg_isolation import (
    ISOLATION_PREFIX,
    LOOPBACK_HOSTS,
    IsolationUnavailable,
    drop_isolated_database,
    resolve_isolated_database,
)
# 沿用 B2b-01 PG 测试的隔离库建表与合成初始数据夹具（_prepare / _setup）。
from tests.test_p3a_b2b01_postgres import _prepare, _setup

BACKEND_ROOT = Path(__file__).resolve().parents[1]
MODULE_NAME = "tests.test_p3a_r17_interruption_reclaim_postgres"

# 与复核脚本一致：30 秒测试租约；父进程真实等待 32 秒（留调度余量），
# 不回拨 started_at / updated_at，完全依赖真实时间流逝。
STALE_RUNNING_SEC = 30
REAL_WAIT_SEC = 32
WORKER_TIMEOUT_SEC = 90
WORKER_EXIT_CODE = 23


@pytest.fixture(autouse=True)
def _reset_globals():
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)
    yield
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)


@pytest.fixture()
def isolated_db():
    admin = os.getenv("P1_TEST_PG_ADMIN_URL", "")
    if not admin:
        pytest.skip("需要 P1_TEST_PG_ADMIN_URL 指向临时独占 PG17（pg_isolation 自动建/删 p1_isolated_* 库）")
    try:
        db = resolve_isolated_database({"P1_TEST_PG_ADMIN_URL": admin})
    except IsolationUnavailable as exc:
        pytest.skip(str(exc))
    try:
        yield db
    finally:
        if db.created:
            drop_isolated_database(db)


def _configure_generation() -> None:
    gen_config.configure(
        gen_config.GenerationSettings(
            enabled=True,
            routes=frozenset({"mock"}),
            default_route="mock",
            allow_mock=True,
            timeout_sec=30,
            stale_running_sec=STALE_RUNNING_SEC,
        )
    )


def _payload(snapshot_id: str, outline_id: str, outline_sha: str, request_id: str) -> dict:
    return {
        "client_request_id": request_id,
        "snapshot_id": snapshot_id,
        "outline_version_id": outline_id,
        "outline_sha256": outline_sha,
        "variants": ["original_voice", "literary_prose"],
        "model_route": "mock",
    }


class _ExitAfterCancelProbeProvider(gen_provider.SimulatedGenerationModel):
    """子进程专用：完成一次 cancel_check 短读之后直接硬退出，不提交任何结果。"""

    async def generate(self, *, request):
        assert not await request["cancel_check"]()
        print(
            "r17 worker: cancel probe completed, hard-exiting synthetic worker",
            flush=True,
        )
        os._exit(WORKER_EXIT_CODE)


class _RecoveredMockProvider(gen_provider.SimulatedGenerationModel):
    """重试专用：先做取消探测，随后走纯本地模拟稿生成。"""

    async def generate(self, *, request):
        assert not await request["cancel_check"]()
        return await super().generate(request=request)


def _validate_worker_url(db_url: str) -> None:
    parsed = make_url(db_url)
    assert (parsed.host or "").lower() in LOOPBACK_HOSTS, "worker 拒绝非回环数据库地址"
    assert (parsed.database or "").startswith(ISOLATION_PREFIX), (
        "worker 拒绝连接非 p1_isolated_* 隔离库"
    )


def _run_worker(argv: list[str]) -> None:
    user_id, writing_id, snapshot_id, outline_id, outline_sha = argv
    db_url = os.environ["R17_PROBE_URL"]
    _validate_worker_url(db_url)
    _configure_generation()
    gen_provider.set_test_provider(_ExitAfterCancelProbeProvider())

    engine = create_async_engine(db_url)
    session_maker = async_sessionmaker(engine, expire_on_commit=False)

    async def _main() -> None:
        async with session_maker() as db:
            # 批次 running 状态在 provider 调用前已独立事务提交；
            # os._exit 发生在最终写入/提交之前，模拟运行中断。
            await writing_svc.generate(
                db,
                user_id=user_id,
                writing_id=writing_id,
                payload=_payload(
                    snapshot_id, outline_id, outline_sha, "r17-interrupted-run"
                ),
            )

    asyncio.run(_main())


def _launch_interrupted_worker(
    async_url: str,
    *,
    user_id: str,
    writing_id: str,
    snapshot_id: str,
    outline_id: str,
    outline_sha: str,
) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["R17_PROBE_URL"] = async_url
    # 显式保证子进程可导入 backend 下的 src/tests（不依赖调用方 PYTHONPATH）。
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{BACKEND_ROOT}{os.pathsep}{existing_pythonpath}"
        if existing_pythonpath
        else str(BACKEND_ROOT)
    )
    cmd = [
        sys.executable,
        "-B",
        "-m",
        MODULE_NAME,
        "worker",
        user_id,
        writing_id,
        snapshot_id,
        outline_id,
        outline_sha,
    ]
    try:
        completed = subprocess.run(
            cmd,
            cwd=str(BACKEND_ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=WORKER_TIMEOUT_SEC,
        )
    except subprocess.TimeoutExpired as exc:
        # subprocess.run 超时会 kill 直接子进程并回收；显式再保险一次。
        try:
            exc.kill()
        except Exception:  # noqa: BLE001
            pass
        raise AssertionError(
            f"中断 worker 超过 {WORKER_TIMEOUT_SEC}s 未退出："
            f"stdout={exc.stdout!r} stderr={exc.stderr!r}"
        ) from exc
    assert completed.returncode == WORKER_EXIT_CODE, (
        f"worker 预期退出码 {WORKER_EXIT_CODE}，实际 {completed.returncode}\n"
        f"--- stdout ---\n{completed.stdout}\n--- stderr ---\n{completed.stderr}"
    )
    return completed


def test_r17_interrupted_worker_lease_reclaim_and_retry(isolated_db):
    async def _run() -> None:
        engine, session_maker = await _prepare(isolated_db)
        try:
            user_id, _other_id, snapshot_id, writing_id, outline = await _setup(
                session_maker, "r17reclaim"
            )
            _configure_generation()
            outline_id = outline["id"]
            outline_sha = outline["content_sha256"]

            # 1) 独立进程硬退出：批次 running 已提交，最终结果未提交。
            _launch_interrupted_worker(
                isolated_db.async_url,
                user_id=user_id,
                writing_id=writing_id,
                snapshot_id=snapshot_id,
                outline_id=outline_id,
                outline_sha=outline_sha,
            )

            async with session_maker() as db:
                old_batch = (
                    await db.execute(
                        select(PersonalWritingGenerationBatch)
                        .where(
                            PersonalWritingGenerationBatch.writing_id == writing_id
                        )
                        .order_by(PersonalWritingGenerationBatch.created_at.desc())
                        .limit(1)
                    )
                ).scalar_one()
                old_batch_id = old_batch.id
                assert old_batch.status == "running"

            # 2) 新会话立即读取：租约未过期，仍 running 且零版本摘要。
            async with session_maker() as db:
                first_read = await writing_svc.get_batch(
                    db,
                    user_id=user_id,
                    writing_id=writing_id,
                    batch_id=old_batch_id,
                )
            assert (
                first_read["batch"]["status"],
                first_read["batch"].get("error_code"),
                len(first_read["versions_summary"]),
            ) == ("running", None, 0)

            # 3) 真实等待超过 30s 测试租约；不修改 started_at/updated_at。
            print(
                f"r17: sleeping {REAL_WAIT_SEC}s real time for "
                f"{STALE_RUNNING_SEC}s lease (no timestamp mutation)",
                flush=True,
            )
            await asyncio.sleep(REAL_WAIT_SEC)

            async with session_maker() as db:
                reclaimed_read = await writing_svc.get_batch(
                    db,
                    user_id=user_id,
                    writing_id=writing_id,
                    batch_id=old_batch_id,
                )
            assert (
                reclaimed_read["batch"]["status"],
                reclaimed_read["batch"].get("error_code"),
                len(reclaimed_read["versions_summary"]),
            ) == ("failed", "stale_batch_reclaimed", 0)

            # 数据库直查：终态与零版本落库。
            async with session_maker() as db:
                old_row = (
                    await db.execute(
                        select(PersonalWritingGenerationBatch).where(
                            PersonalWritingGenerationBatch.id == old_batch_id
                        )
                    )
                ).scalar_one()
                assert old_row.status == "failed"
                assert old_row.error_code == "stale_batch_reclaimed"
                old_version_count = (
                    await db.execute(
                        select(func.count())
                        .select_from(PersonalWritingVersion)
                        .where(
                            PersonalWritingVersion.generation_batch_id
                            == old_batch_id
                        )
                    )
                ).scalar_one()
                assert old_version_count == 0

            # 4) 新 client_request_id 重试：201 succeeded 两稿。
            gen_provider.set_test_provider(_RecoveredMockProvider())
            retry_request_id = f"r17-retry-{uuid.uuid4().hex[:12]}"
            async with session_maker() as db:
                retry_result = await writing_svc.generate(
                    db,
                    user_id=user_id,
                    writing_id=writing_id,
                    payload=_payload(
                        snapshot_id, outline_id, outline_sha, retry_request_id
                    ),
                )
            assert retry_result.status_code == 201, retry_result.body
            new_batch_id = retry_result.body["batch"]["id"]
            assert new_batch_id != old_batch_id
            assert retry_result.body["batch"]["status"] == "succeeded"
            assert len(retry_result.body["versions_summary"]) == 2

            # 旧批次仍 failed 且无稿；新批次两稿均回指新批次。
            async with session_maker() as db:
                old_after = await writing_svc.get_batch(
                    db,
                    user_id=user_id,
                    writing_id=writing_id,
                    batch_id=old_batch_id,
                )
                assert (
                    old_after["batch"]["status"],
                    old_after["batch"].get("error_code"),
                    len(old_after["versions_summary"]),
                ) == ("failed", "stale_batch_reclaimed", 0)

                new_versions = (
                    await db.execute(
                        select(PersonalWritingVersion).where(
                            PersonalWritingVersion.generation_batch_id == new_batch_id
                        )
                    )
                ).scalars().all()
                assert len(new_versions) == 2
                assert all(v.generation_batch_id == new_batch_id for v in new_versions)
                old_versions = (
                    await db.execute(
                        select(PersonalWritingVersion).where(
                            PersonalWritingVersion.generation_batch_id == old_batch_id
                        )
                    )
                ).scalars().all()
                assert old_versions == []
        finally:
            await engine.dispose()

    asyncio.run(_run())


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "worker":
        _run_worker(sys.argv[2:])
    else:
        raise SystemExit(
            "用法：python -m tests.test_p3a_r17_interruption_reclaim_postgres worker "
            "<user_id> <writing_id> <snapshot_id> <outline_id> <outline_sha>"
        )
