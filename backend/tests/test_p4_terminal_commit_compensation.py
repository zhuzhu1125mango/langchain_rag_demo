"""P4 终态提交异常统一补偿回归（SQLite/离线合成数据）。

复核反例来源：`.local/project-assistant/review-4ba3499f/commit_probe.py`。
覆盖：
1. 提交实际成功但确认丢失（succeeded）：返回 201 保留两稿；同键重放 200 不新建批次；
2. 拒答/校验失败/取消/失效终态提交失败：统一收敛 failed/model_persist_failed、零稿、
   返回受控 502；保留既有终态与执行权围栏；
3. 注入异常标记只含合成值：caplog 不得出现原始异常文本，只含固定错误码/阶段/批次 ID；
4. 补偿短事务也因数据库持续不可用而失败：请求返回受控 502，活动批次由
   reclaim_stale_batches 在租约超时后惰性收敛（恢复机制）。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict

import pytest

from src.models.personal_writing import (
    PersonalWritingGenerationBatch,
    PersonalWritingVersion,
)
from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_writing_service as writing_svc
from src.services.personal_local_model_adapter import LocalModelAdapter
from test_p3a_b2b01_generation_batches import _gen_payload, _setup_writing
from test_p3a_local_model_adapter_offline import FakeLocalTransport, _local_settings
from test_p3a_writing import env  # noqa: F401  # pytest fixture

MARKER = "SYNTH_TEST_DB_EXCEPTION_MARKER"


@pytest.fixture(autouse=True)
def _reset_generation_globals():
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)
    yield
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)


def _draft_count(env) -> int:
    return (
        env["session"]
        .query(PersonalWritingVersion)
        .filter_by(kind="draft")
        .count()
    )


def _arm_terminal_commit_fault(
    env,
    monkeypatch,
    predicate: Callable[[Dict[str, Any]], bool],
    *,
    after_commit: bool = False,
    failures: int = 1,
) -> Dict[str, int]:
    """在指定的终态 persist commit 注入一次/多次异常（含提交后确认丢失）。"""
    facade = env["db"]
    real_commit = facade.commit
    real_persist = writing_svc._persist_batch_terminal
    state = {"remaining": int(failures), "armed": 0, "injected": 0}

    async def wrapped_persist(db, batch_id, **kwargs):
        if state["remaining"] > 0 and predicate(kwargs):
            state["armed"] = 1
        return await real_persist(db, batch_id, **kwargs)

    async def flaky_commit():
        if state["armed"] and state["remaining"] > 0:
            state["remaining"] -= 1
            if state["remaining"] == 0:
                state["armed"] = 0
            state["injected"] += 1
            if after_commit:
                await real_commit()
            raise RuntimeError(MARKER)
        await real_commit()

    monkeypatch.setattr(writing_svc, "_persist_batch_terminal", wrapped_persist)
    monkeypatch.setattr(facade, "commit", flaky_commit)
    return state


def test_after_commit_confirmation_loss_returns_201_and_replay_no_duplicate(
    env, monkeypatch, caplog
):
    _local_settings()
    gen_provider.set_test_provider(LocalModelAdapter(transport=FakeLocalTransport()))
    client, _, snap, _, wid, outline = _setup_writing(
        env, req_prefix="p4-after-commit"
    )
    payload = _gen_payload(
        snap, outline, req_id="p4-after-commit-1", route="local"
    )
    state = _arm_terminal_commit_fault(
        env,
        monkeypatch,
        lambda kw: kw.get("status") == "succeeded",
        after_commit=True,
    )

    with caplog.at_level(logging.DEBUG, logger="rag_system"):
        response = client.post(f"/api/personal/writings/{wid}/generate", json=payload)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["batch"]["status"] == "succeeded"
    assert len(body["versions_summary"]) == 2
    assert state["injected"] == 1
    assert _draft_count(env) == 2
    assert env["session"].query(PersonalWritingGenerationBatch).count() == 1
    assert MARKER not in caplog.text
    assert "writing.generation_terminal_commit_failed" in caplog.text
    assert "code=model_persist_failed" in caplog.text

    batch_id = body["batch"]["id"]
    # 同键重放：返回既有成功批次 replay 体，不创建第二批、不新增草稿。
    replay = client.post(f"/api/personal/writings/{wid}/generate", json=payload)
    assert replay.status_code == 200, replay.text
    assert replay.json()["replay"] is True
    assert replay.json()["batch"]["id"] == batch_id
    assert replay.json()["batch"]["status"] == "succeeded"
    assert len(replay.json()["versions_summary"]) == 2
    assert env["session"].query(PersonalWritingGenerationBatch).count() == 1
    assert _draft_count(env) == 2


def test_refusal_commit_failure_converges_failed_zero_drafts(env, monkeypatch, caplog):
    _local_settings()

    async def refused_transport(payload):
        return {"status": "refused", "variants": {}, "error_code": "SYNTH_FREE_TEXT"}

    gen_provider.set_test_provider(LocalModelAdapter(transport=refused_transport))
    client, _, snap, _, wid, outline = _setup_writing(
        env, req_prefix="p4-refusal-commit"
    )
    payload = _gen_payload(
        snap, outline, req_id="p4-refusal-commit-1", route="local"
    )
    _arm_terminal_commit_fault(
        env,
        monkeypatch,
        lambda kw: kw.get("status") == "failed"
        and kw.get("error_code") == "model_refused",
    )

    with caplog.at_level(logging.DEBUG, logger="rag_system"):
        response = client.post(f"/api/personal/writings/{wid}/generate", json=payload)

    assert response.status_code == 502, response.text
    assert response.json()["detail"]["code"] == "model_persist_failed"
    assert response.json()["detail"]["batch"]["status"] == "failed"
    assert _draft_count(env) == 0
    row = env["session"].query(PersonalWritingGenerationBatch).one()
    assert row.status == "failed"
    assert row.error_code == "model_persist_failed"
    assert MARKER not in caplog.text
    assert "stage=terminal_commit" in caplog.text


def test_validation_commit_failure_converges_failed_zero_drafts(
    env, monkeypatch, caplog
):
    _local_settings()
    transport = FakeLocalTransport(
        faults_by_variant={"original_voice": ["malformed_schema"]}
    )
    gen_provider.set_test_provider(LocalModelAdapter(transport=transport))
    client, _, snap, _, wid, outline = _setup_writing(
        env, req_prefix="p4-validation-commit"
    )
    payload = _gen_payload(
        snap, outline, req_id="p4-validation-commit-1", route="local"
    )
    _arm_terminal_commit_fault(
        env,
        monkeypatch,
        lambda kw: kw.get("status") == "failed"
        and kw.get("error_code") == "output_schema_invalid",
    )

    with caplog.at_level(logging.DEBUG, logger="rag_system"):
        response = client.post(f"/api/personal/writings/{wid}/generate", json=payload)

    assert response.status_code == 502, response.text
    assert response.json()["detail"]["code"] == "model_persist_failed"
    assert _draft_count(env) == 0
    row = env["session"].query(PersonalWritingGenerationBatch).one()
    assert row.status == "failed"
    assert row.error_code == "model_persist_failed"
    assert MARKER not in caplog.text


class _CancelAwareTransport:
    def __init__(self):
        self.started = asyncio.Event()

    async def __call__(self, payload):
        self.started.set()
        cancel_check = payload["cancel_check"]
        while not await cancel_check():
            await asyncio.sleep(0.01)
        raise gen_provider.ProviderError("cancelled_by_user", "cancelled")


def test_cancel_commit_failure_converges_failed_zero_drafts(env, monkeypatch, caplog):
    _local_settings(timeout_sec=30)
    transport = _CancelAwareTransport()
    gen_provider.set_test_provider(
        LocalModelAdapter(transport=transport, timeout_sec=30)
    )
    client, _, snap, _, wid, outline = _setup_writing(
        env, req_prefix="p4-cancel-commit"
    )
    payload = _gen_payload(snap, outline, req_id="p4-cancel-commit-1", route="local")
    _arm_terminal_commit_fault(
        env,
        monkeypatch,
        lambda kw: kw.get("status") == "cancelled",
    )

    async def _run():
        with caplog.at_level(logging.DEBUG, logger="rag_system"):
            task = asyncio.create_task(
                writing_svc.generate(
                    env["db"],
                    user_id=env["user_a"],
                    writing_id=wid,
                    payload=payload,
                )
            )
            await transport.started.wait()
            batch = None
            for _ in range(100):
                batch = (
                    env["session"]
                    .query(PersonalWritingGenerationBatch)
                    .filter_by(writing_id=wid)
                    .first()
                )
                if batch is not None and batch.status == "running":
                    break
                await asyncio.sleep(0.02)
            assert batch is not None and batch.status == "running"
            cancel_result = await writing_svc.cancel_batch(
                env["db"],
                user_id=env["user_a"],
                writing_id=wid,
                batch_id=batch.id,
                payload={"client_request_id": "p4-cancel-commit-key"},
            )
            assert cancel_result.status_code == 200
            with pytest.raises(writing_svc.PersonalWritingError) as exc_info:
                await task
            return exc_info.value, batch.id

    error, batch_id = asyncio.run(_run())
    assert error.status_code == 502
    assert error.code == "model_persist_failed"
    assert _draft_count(env) == 0
    env["session"].rollback()
    row = env["session"].get(PersonalWritingGenerationBatch, batch_id)
    assert row.status == "failed"
    assert row.error_code == "model_persist_failed"
    assert MARKER not in caplog.text


def test_invalidated_commit_failure_converges_failed_zero_drafts(
    env, monkeypatch, caplog
):
    _local_settings()

    class _DelayedProvider(gen_provider.GenerationModelProvider):
        def __init__(self):
            self.started = asyncio.Event()
            self.gate = asyncio.Event()

        async def generate(self, *, request):
            self.started.set()
            await self.gate.wait()
            return gen_provider.ProviderResult(
                status="ok",
                variants={"original_voice": {}, "literary_prose": {}},
            )

    provider = _DelayedProvider()
    gen_provider.set_test_provider(provider)
    client, nid, snap, _, wid, outline = _setup_writing(
        env, req_prefix="p4-invalidated-commit"
    )
    payload = _gen_payload(
        snap, outline, req_id="p4-invalidated-commit-1", route="local"
    )
    _arm_terminal_commit_fault(
        env,
        monkeypatch,
        lambda kw: kw.get("status") == "invalidated"
        and kw.get("error_code") == "source_invalidated",
    )

    async def _run():
        with caplog.at_level(logging.DEBUG, logger="rag_system"):
            task = asyncio.create_task(
                writing_svc.generate(
                    env["db"],
                    user_id=env["user_a"],
                    writing_id=wid,
                    payload=payload,
                )
            )
            await provider.started.wait()
            from src.services import personal_notes_service as notes_service

            await notes_service.delete_note(
                env["db"],
                user_id=env["user_a"],
                note_id=nid,
                payload={
                    "client_request_id": "p4-invalidated-delete",
                    "expected_version": 1,
                    "permanent": False,
                },
            )
            provider.gate.set()
            with pytest.raises(writing_svc.PersonalWritingError) as exc_info:
                await task
            return exc_info.value

    error = asyncio.run(_run())
    assert error.status_code == 502
    assert error.code == "model_persist_failed"
    assert _draft_count(env) == 0
    env["session"].rollback()
    row = env["session"].query(PersonalWritingGenerationBatch).one()
    assert row.status == "failed"
    assert row.error_code == "model_persist_failed"
    assert MARKER not in caplog.text


def test_compensation_persistent_failure_recovered_by_stale_reclaim(
    env, monkeypatch, caplog
):
    _local_settings()
    gen_provider.set_test_provider(LocalModelAdapter(transport=FakeLocalTransport()))
    client, _, snap, _, wid, outline = _setup_writing(
        env, req_prefix="p4-persist-down"
    )
    payload = _gen_payload(snap, outline, req_id="p4-persist-down-1", route="local")
    facade = env["db"]
    real_commit = facade.commit
    _arm_terminal_commit_fault(
        env,
        monkeypatch,
        lambda kw: kw.get("status") == "succeeded",
        failures=2,  # 终态 commit + 补偿短事务 commit 均失败（模拟数据库持续不可用）
    )

    with caplog.at_level(logging.DEBUG, logger="rag_system"):
        response = client.post(f"/api/personal/writings/{wid}/generate", json=payload)

    assert response.status_code == 502, response.text
    assert response.json()["detail"]["code"] == "model_persist_failed"
    row = env["session"].query(PersonalWritingGenerationBatch).one()
    assert row.status == "running"  # 补偿短事务也失败时仍活动，由恢复机制收敛
    batch_id = row.id
    assert MARKER not in caplog.text
    assert "writing.terminal_compensation_failed" in caplog.text
    assert "stage=converge" in caplog.text

    # 模拟数据库恢复且租约已过期：新请求读取/回收时惰性收敛，不依赖原进程。
    monkeypatch.setattr(facade, "commit", real_commit)
    old = datetime.now(timezone.utc) - timedelta(seconds=1000)
    row = env["session"].get(PersonalWritingGenerationBatch, batch_id)
    row.started_at = old
    row.created_at = old
    env["session"].commit()

    changed = asyncio.run(
        writing_svc.reclaim_stale_batches(env["db"], writing_id=wid)
    )
    assert changed == 1
    env["session"].rollback()
    recovered = env["session"].get(PersonalWritingGenerationBatch, batch_id)
    assert recovered.status == "failed"
    assert recovered.error_code == "stale_batch_reclaimed"
    assert _draft_count(env) == 0
