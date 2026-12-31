"""B2b-01 生成批次核心回归（隔离 SQLite，纯离线合成数据，无真实模型调用）。

覆盖：
- 默认关闭 → 503 + failed 批次且模型调用为 0；启用但显式空白名单 → 400 预检不建批次；
- 启用 mock 路由：pending→running→succeeded，两变体各一版不可变 draft，共同成功；
- 同键重放 200 replay、异摘要 409、跨作品/提纲 scope 409、同作品活跃批次 409；
- 取消键与提交键分离、同取消键重放、异键终态 409、执行中取消不落版本；
- 模型执行期间来源失效 → invalidated + 409，无版本；
- timeout/refused/partial 故障整批失败不落任何版本；
- 崩溃批次惰性回收 stale_batch_reclaimed；列表/详情/跨账号 404；
- 批次审计字段只含安全字段，不存正文/提示词。
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import pytest
from sqlalchemy import select

from src.models.personal_writing import (
    PersonalWriting,
    PersonalWritingGenerationBatch,
    PersonalWritingVersion,
)
from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_writing_service as service
from test_p3a_writing import (
    _client,
    _confirm,
    _create_writing,
    _note,
    _snapshot,
    env,
)


@pytest.fixture(autouse=True)
def _reset_generation_globals():
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)
    yield
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)


def _enable_settings(**overrides) -> gen_config.GenerationSettings:
    params = dict(
        enabled=True,
        routes=frozenset({"mock"}),
        default_route="mock",
        allow_mock=True,
        timeout_sec=30,
        stale_running_sec=300,
    )
    params.update(overrides)
    cfg = gen_config.GenerationSettings(**params)
    gen_config.configure(cfg)
    return cfg


def _setup_writing(env, *, req_prefix: str = "b2b", confirm: bool = True):
    client, _ = _client(env, env["user_a"])
    nid = _note(
        env,
        env["user_a"],
        f"{req_prefix}-note",
        title="生成素材标题",
        body="合成素材第一段，用于离线生成。\n\n合成素材第二段。",
    )
    snap = _snapshot(client, [nid], f"{req_prefix}-snap")
    created = _create_writing(client, snap["snapshot"]["id"], f"{req_prefix}-w")
    wid = created["writing"]["id"]
    outline = created["version"]
    if confirm:
        conf = _confirm(client, wid, outline["version"], f"{req_prefix}-conf")
        assert conf.status_code == 201, conf.text
    return client, nid, snap, created, wid, outline


def _gen_payload(snap, outline, *, req_id: str = "gen-1", variants=None, route="mock"):
    return {
        "client_request_id": req_id,
        "snapshot_id": snap["snapshot"]["id"],
        "outline_version_id": outline["id"],
        "outline_sha256": outline["content_sha256"],
        "variants": variants or ["original_voice", "literary_prose"],
        "model_route": route,
    }


def _insert_batch(env, wid, outline, snap, *, status="pending", request_id="batch-x",
                  cancel_request_id=None, started_at=None):
    now = datetime.now(timezone.utc)
    row = PersonalWritingGenerationBatch(
        id=str(uuid.uuid4()),
        user_id=env["user_a"],
        writing_id=wid,
        client_request_id=request_id,
        request_digest="digest-" + request_id,
        snapshot_id=snap["snapshot"]["id"],
        snapshot_sha256=snap["snapshot"]["snapshot_sha256"],
        outline_version_id=outline["id"],
        outline_sha256=outline["content_sha256"],
        variants=["original_voice", "literary_prose"],
        model_route_id="mock",
        status=status,
        cancel_request_id=cancel_request_id,
        cancel_requested_at=now if cancel_request_id else None,
        started_at=started_at or (now if status == "running" else None),
        created_at=now,
        updated_at=now,
    )
    env["session"].add(row)
    env["session"].commit()
    return row


# ---------------------------------------------------------------------------
# 1. 默认关闭 / 显式空白名单
# ---------------------------------------------------------------------------


def test_default_disabled_keeps_503_and_no_model_call(env, monkeypatch):
    gen_config.configure(
        gen_config.GenerationSettings(
            enabled=False, routes=frozenset(), default_route="default", allow_mock=False
        )
    )
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="off")

    calls = {"n": 0}

    class SpyProvider(gen_provider.GenerationModelProvider):
        async def generate(self, *, request):
            calls["n"] += 1
            raise AssertionError("must not call model when disabled")

    gen_provider.set_test_provider(SpyProvider())
    r = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="off-1", route="default"),
    )
    assert r.status_code == 503, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "model_unavailable"
    assert detail["batch"]["status"] == "failed"
    assert calls["n"] == 0
    assert env["session"].query(PersonalWritingVersion).filter_by(kind="draft").count() == 0


def test_explicit_empty_allowlist_does_not_fall_back(env):
    # 关键反例（修正契约落库边界①）：enabled=true 但显式空集合，
    # 预检 400 external_provider_not_allowed：不建批次行、不调模型、不回退默认。
    _enable_settings(routes=frozenset())
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="empty")

    calls = {"n": 0}

    class SpyProvider(gen_provider.GenerationModelProvider):
        async def generate(self, *, request):
            calls["n"] += 1
            raise AssertionError("empty allowlist must not invoke provider")

    gen_provider.set_test_provider(SpyProvider())
    r = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="empty-1", route="default"),
    )
    assert r.status_code == 400, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "external_provider_not_allowed"
    assert detail["allowed_routes"] == []
    assert calls["n"] == 0
    assert env["session"].query(PersonalWritingGenerationBatch).count() == 0


def test_routes_tristate_unset_uses_builtin_default(env, monkeypatch):
    # 未配置环境变量（None）→ 内置受信默认；显式空串/[] → 空集合硬拒绝。
    monkeypatch.delenv("PERSONAL_WRITING_MODEL_ROUTES", raising=False)
    unset = gen_config.load_settings({})
    assert unset.routes is None
    assert "default" in unset.effective_routes

    blank = gen_config.load_settings({"PERSONAL_WRITING_MODEL_ROUTES": ""})
    assert blank.routes == frozenset()
    assert blank.effective_routes == frozenset()

    empty_json = gen_config.load_settings({"PERSONAL_WRITING_MODEL_ROUTES": "[]"})
    assert empty_json.routes == frozenset()


def test_keep_independent_without_snapshot_rejected_before_batch(env):
    # 保留独立稿（无绑定快照）不得走生成：409 source_invalidated，不建批次。
    _enable_settings()
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="ki")
    row = env["session"].query(PersonalWriting).get(wid)
    row.preservation_decision = "keep_independent"
    row.source_snapshot_id = None
    env["session"].commit()

    r = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="ki-1"),
    )
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "source_invalidated"
    assert detail["reason"] == "keep_independent_without_snapshot"
    assert "available_actions" in detail
    assert env["session"].query(PersonalWritingGenerationBatch).count() == 0


def test_rate_limit_429_pre_batch(env):
    _enable_settings(rate_limit_per_min=1, daily_batch_limit=0)
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="rate")

    first = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="rate-1"),
    )
    assert first.status_code == 201, first.text
    second = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="rate-2"),
    )
    assert second.status_code == 429, second.text
    detail = second.json()["detail"]
    assert detail["code"] == "generation_rate_limited"
    assert detail["retry_after_seconds"] == 60
    assert env["session"].query(PersonalWritingGenerationBatch).count() == 1


# ---------------------------------------------------------------------------
# 2. 启用 mock：成功双版本 + 查询/列表
# ---------------------------------------------------------------------------


def test_enabled_mock_success_creates_two_immutable_drafts(env):
    _enable_settings()
    client, _, snap, created, wid, outline = _setup_writing(env, req_prefix="ok")

    r = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="ok-1"),
    )
    assert r.status_code == 201, r.text
    body = r.json()
    batch = body["batch"]
    assert batch["status"] == "succeeded"
    assert batch["status_alias"] == "completed"
    assert batch["cancelable"] is False
    assert batch["attempt_count"] == 1
    assert batch["token_usage"]["total_tokens"] == 46
    assert len(body["versions_summary"]) == 2
    variants = {v["variant"]: v for v in body["versions_summary"]}
    assert set(variants) == {"original_voice", "literary_prose"}
    for summary in body["versions_summary"]:
        assert summary["kind"] == "draft"
        assert summary["generation_batch_id"] == batch["id"]
        assert summary["parent_version_id"] == outline["id"]
        assert summary["paragraph_count"] >= 1
        assert summary["content_sha256"]

    # 批次详情（新规范化路径 + 旧 GET 别名）
    got = client.get(f"/api/personal/writings/{wid}/generation-batches/{batch['id']}")
    assert got.status_code == 200, got.text
    assert got.json()["batch"]["id"] == batch["id"]
    legacy = client.get(f"/api/personal/writings/{wid}/generate/{batch['id']}")
    assert legacy.status_code == 200

    # 列表
    listing = client.get(f"/api/personal/writings/{wid}/generation-batches")
    assert listing.status_code == 200
    assert listing.json()["count"] == 1
    assert listing.json()["items"][0]["batch"]["id"] == batch["id"]

    # 草稿版本可经版本详情读取，且为不可变 draft
    for summary in body["versions_summary"]:
        vr = client.get(f"/api/personal/writings/{wid}/versions/{summary['version']}")
        assert vr.status_code == 200, vr.text
        vbody = vr.json()["version"]
        assert vbody["kind"] == "draft"
        assert vbody["generation_batch_id"] == batch["id"]
        assert vbody["paragraphs"]

    # 审计字段不含正文/提示词
    raw = env["session"].query(PersonalWritingGenerationBatch).one()
    assert raw.error_message is None
    assert not hasattr(raw, "prompt")
    assert not hasattr(raw, "response_text")


def test_same_key_replay_returns_200_without_duplicate_versions(env):
    _enable_settings()
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="rep")
    payload = _gen_payload(snap, outline, req_id="rep-1")

    r1 = client.post(f"/api/personal/writings/{wid}/generate", json=payload)
    assert r1.status_code == 201, r1.text
    batch_id = r1.json()["batch"]["id"]
    versions_before = env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, kind="draft"
    ).count()
    assert versions_before == 2

    r2 = client.post(f"/api/personal/writings/{wid}/generate", json=payload)
    assert r2.status_code == 200, r2.text
    assert r2.headers.get("Idempotent-Replay") == "true"
    assert r2.json()["replay"] is True
    assert r2.json()["batch"]["id"] == batch_id
    assert env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, kind="draft"
    ).count() == 2
    assert env["session"].query(PersonalWritingGenerationBatch).count() == 1


def test_digest_conflict_and_scope_conflict(env):
    _enable_settings()
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="idem")
    payload = _gen_payload(snap, outline, req_id="idem-1")
    assert client.post(f"/api/personal/writings/{wid}/generate", json=payload).status_code == 201

    changed = dict(payload, variants=["original_voice"])
    r = client.post(f"/api/personal/writings/{wid}/generate", json=changed)
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "idempotency_conflict"

    # 跨作品复用同键：scope conflict
    client2, _, snap2, _, wid2, outline2 = _setup_writing(env, req_prefix="idem2")
    r2 = client2.post(
        f"/api/personal/writings/{wid2}/generate",
        json=_gen_payload(snap2, outline2, req_id="idem-1"),
    )
    assert r2.status_code == 409
    assert r2.json()["detail"]["code"] == "idempotency_scope_conflict"


def test_active_batch_conflict_409(env):
    _enable_settings()
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="active")
    row = _insert_batch(env, wid, outline, snap, status="running", request_id="active-x")
    r = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id="active-new"),
    )
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["code"] == "generation_in_progress"
    assert detail["batch_id"] == row.id


# ---------------------------------------------------------------------------
# 3. 取消
# ---------------------------------------------------------------------------


def test_cancel_idempotency_keys_and_terminal_conflict(env):
    _enable_settings()
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="cancel")
    row = _insert_batch(env, wid, outline, snap, status="pending", request_id="cancel-x")

    r1 = client.post(
        f"/api/personal/writings/{wid}/generation-batches/{row.id}/cancel",
        json={"client_request_id": "cancel-key-1", "reason": "user"},
    )
    assert r1.status_code == 200, r1.text
    # pending 无 worker：取消直接收敛为 cancelled 终态。
    assert r1.json()["batch"]["status"] == "cancelled"
    assert r1.json()["batch"]["cancelable"] is False
    assert r1.json()["batch"]["cancel_request_id"] == "cancel-key-1"

    # 同取消键重放
    r2 = client.post(
        f"/api/personal/writings/{wid}/generation-batches/{row.id}/cancel",
        json={"client_request_id": "cancel-key-1"},
    )
    assert r2.status_code == 200
    assert r2.headers.get("Idempotent-Replay") == "true"

    # 终态后异键取消 -> 409
    r3 = client.post(
        f"/api/personal/writings/{wid}/generation-batches/{row.id}/cancel",
        json={"client_request_id": "cancel-key-2"},
    )
    assert r3.status_code == 409
    assert r3.json()["detail"]["code"] == "batch_not_cancelable"
    # 同键仍可重放
    r5 = client.post(
        f"/api/personal/writings/{wid}/generation-batches/{row.id}/cancel",
        json={"client_request_id": "cancel-key-1"},
    )
    assert r5.status_code == 200


def test_cancel_during_model_call_produces_no_versions(env):
    _enable_settings()
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="cdur")
    payload = _gen_payload(snap, outline, req_id="cdur-1")

    class _CancelAware(gen_provider.GenerationModelProvider):
        def __init__(self):
            self.started = asyncio.Event()

        async def generate(self, *, request):
            self.started.set()
            while not await request["cancel_check"]():
                await asyncio.sleep(0.02)
            raise gen_provider.ProviderError("cancelled_by_user", "cancelled")

    provider = _CancelAware()
    gen_provider.set_test_provider(provider)

    async def _run():
        task = asyncio.create_task(
            service.generate(
                env["db"], user_id=env["user_a"], writing_id=wid, payload=payload
            )
        )
        await provider.started.wait()
        # 等待批次进入 running
        for _ in range(50):
            rows = await env["db"].execute(
                __import__("sqlalchemy").select(PersonalWritingGenerationBatch).where(
                    PersonalWritingGenerationBatch.writing_id == wid
                )
            )
            batch = rows.scalars().first()
            if batch and batch.status == "running":
                break
            await asyncio.sleep(0.02)
        assert batch is not None and batch.status == "running"
        cancel_result = await service.cancel_batch(
            env["db"],
            user_id=env["user_a"],
            writing_id=wid,
            batch_id=batch.id,
            payload={"client_request_id": "cdur-cancel"},
        )
        assert cancel_result.status_code == 200
        with pytest.raises(service.PersonalWritingError) as exc_info:
            await task
        return batch.id, exc_info.value

    batch_id, exc = asyncio.run(_run())
    assert exc.status_code == 409
    assert exc.code == "batch_cancelled"
    assert exc.extra["batch"]["status"] == "cancelled"
    assert exc.extra["versions_summary"] == []
    assert env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, kind="draft"
    ).count() == 0
    row = env["session"].query(PersonalWritingGenerationBatch).get(batch_id)
    assert row.status == "cancelled"
    assert row.cancelled_at is not None


def test_cancel_after_provider_rollback_never_lazy_loads_expired_writing(env, monkeypatch):
    """R21/PG 回归：provider 期间取消探测 rollback 会过期 ORM 实例。

    旧实现在加锁复核前访问 `writing.id`，真实异步会话会在 sync 属性访问处抛
    MissingGreenlet 形成 500；修复后在模型调用前固化 writing_id，并改用行锁内
    重读的 locked_writing 传递复核上下文。
    """
    _enable_settings()
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="rerollback")
    payload = _gen_payload(snap, outline, req_id="rerollback-1")
    track = {"expired": False}

    original_rollback = env["db"].rollback

    async def _rollback():
        track["expired"] = True
        await original_rollback()

    monkeypatch.setattr(env["db"], "rollback", _rollback)

    class _ExpiringWritingProxy:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            if name == "id" and track["expired"]:
                raise AssertionError("expired writing.id was lazily loaded after rollback")
            return getattr(self._inner, name)

    original_load_writing = service._load_writing
    wrapped = {"done": False}

    async def _load_writing_spy(db, **kwargs):
        loaded = await original_load_writing(db, **kwargs)
        if (
            not wrapped["done"]
            and kwargs.get("writing_id") == wid
            and kwargs.get("lock")
        ):
            wrapped["done"] = True
            return _ExpiringWritingProxy(loaded)
        return loaded

    monkeypatch.setattr(service, "_load_writing", _load_writing_spy)

    class _CancelAware(gen_provider.GenerationModelProvider):
        def __init__(self):
            self.started = asyncio.Event()

        async def generate(self, *, request):
            self.started.set()
            while not await request["cancel_check"]():
                await asyncio.sleep(0.02)
            raise gen_provider.ProviderError("cancelled_by_user", "cancelled")

    provider = _CancelAware()
    gen_provider.set_test_provider(provider)

    async def _run():
        task = asyncio.create_task(
            service.generate(
                env["db"], user_id=env["user_a"], writing_id=wid, payload=payload
            )
        )
        await provider.started.wait()
        for _ in range(50):
            row = (
                await env["db"].execute(
                    select(PersonalWritingGenerationBatch).where(
                        PersonalWritingGenerationBatch.writing_id == wid
                    )
                )
            ).scalars().first()
            if row and row.status == "running":
                break
            await asyncio.sleep(0.02)
        assert row is not None and row.status == "running"
        cancel_result = await service.cancel_batch(
            env["db"],
            user_id=env["user_a"],
            writing_id=wid,
            batch_id=row.id,
            payload={"client_request_id": "rerollback-cancel"},
        )
        assert cancel_result.status_code == 200
        with pytest.raises(service.PersonalWritingError) as exc_info:
            await task
        return exc_info.value

    exc = asyncio.run(_run())
    assert track["expired"] is True
    assert exc.status_code == 409
    assert exc.code == "batch_cancelled"
    assert exc.extra["batch"]["status"] == "cancelled"
    assert exc.extra["versions_summary"] == []
    assert env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, kind="draft"
    ).count() == 0


# ---------------------------------------------------------------------------
# 4. 执行期间来源失效
# ---------------------------------------------------------------------------


def test_source_invalidated_during_model_call_marks_invalidated(env):
    _enable_settings()
    client, nid, snap, _, wid, outline = _setup_writing(env, req_prefix="inv")
    payload = _gen_payload(snap, outline, req_id="inv-1")

    gate = asyncio.Event()

    class _Delayed(gen_provider.GenerationModelProvider):
        def __init__(self):
            self.started = asyncio.Event()

        async def generate(self, *, request):
            self.started.set()
            await gate.wait()
            return gen_provider.ProviderResult(
                status="ok",
                variants={
                    "original_voice": {"title": "t", "paragraphs": [{"text": "a"}]},
                    "literary_prose": {"title": "t", "paragraphs": [{"text": "b"}]},
                },
                token_usage={"total_tokens": 1},
            )

    provider = _Delayed()
    gen_provider.set_test_provider(provider)

    async def _run():
        task = asyncio.create_task(
            service.generate(
                env["db"], user_id=env["user_a"], writing_id=wid, payload=payload
            )
        )
        await provider.started.wait()
        # 模型调用期间删除来源笔记，触发快照失效与 R7 门禁。
        await __import__(
            "src.services.personal_notes_service", fromlist=["delete_note"]
        ).delete_note(
            env["db"],
            user_id=env["user_a"],
            note_id=nid,
            payload={"client_request_id": "inv-delete", "expected_version": 1, "permanent": False},
        )
        gate.set()
        with pytest.raises(service.PersonalWritingError) as exc:
            await task
        return exc.value

    exc = asyncio.run(_run())
    assert exc.status_code == 409
    assert exc.code == "source_invalidated"
    assert env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, kind="draft"
    ).count() == 0
    row = env["session"].query(PersonalWritingGenerationBatch).one()
    assert row.status == "invalidated"
    assert row.error_code == "source_invalidated"


# ---------------------------------------------------------------------------
# 5. 故障 / 拒答 / 部分输出整批失败
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "fault,expected_http,expected_code",
    [
        ("timeout", 504, "model_timeout"),
        ("invalid_json", 409, "model_invalid_response"),
        ("refused", 409, "model_refused"),
        ("partial", 409, "output_partial"),
    ],
)
def test_provider_failures_create_no_versions(env, fault, expected_http, expected_code):
    _enable_settings()
    gen_provider.set_test_provider(gen_provider.SimulatedGenerationModel(fault=fault))
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix=f"f-{fault}")
    r = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id=f"f-{fault}-1"),
    )
    assert r.status_code == expected_http, r.text
    assert r.json()["detail"]["code"] == expected_code
    assert env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, kind="draft"
    ).count() == 0
    batch = env["session"].query(PersonalWritingGenerationBatch).one()
    assert batch.status == "failed"
    assert batch.error_code == expected_code


# ---------------------------------------------------------------------------
# 6. 重启回收 / 跨账号隔离
# ---------------------------------------------------------------------------


def test_stale_running_batch_reclaimed_on_read(env):
    _enable_settings(stale_running_sec=300)
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="stale")
    old = datetime.now(timezone.utc) - timedelta(hours=1)
    row = _insert_batch(
        env, wid, outline, snap, status="running", request_id="stale-x", started_at=old
    )
    r = client.get(f"/api/personal/writings/{wid}/generation-batches/{row.id}")
    assert r.status_code == 200, r.text
    assert r.json()["batch"]["status"] == "failed"
    assert r.json()["batch"]["error_code"] == "stale_batch_reclaimed"


class _R13LateGateProvider(gen_provider.SimulatedGenerationModel):
    """在模型调用中挂起，允许测试用另一会话/同会话模拟租约回收。"""

    def __init__(self, outcome: str = "success"):
        super().__init__()
        self.outcome = outcome
        self.started = asyncio.Event()
        self.gate = asyncio.Event()

    async def generate(self, *, request):
        self.started.set()
        await self.gate.wait()
        if self.outcome == "error":
            raise gen_provider.ProviderError(
                "provider_timeout", "late provider failure", http_status=504
            )
        return await super().generate(request=request)


async def _wait_running_batch(db, writing_id: str) -> PersonalWritingGenerationBatch:
    batch = None
    for _ in range(100):
        rows = await db.execute(
            select(PersonalWritingGenerationBatch).where(
                PersonalWritingGenerationBatch.writing_id == writing_id
            )
        )
        batch = rows.scalars().first()
        if batch is not None and batch.status == "running":
            return batch
        await asyncio.sleep(0.01)
    raise AssertionError("generation batch did not reach running")


async def _reclaim_running_batch_for_r13(env, batch_id: str) -> None:
    old = datetime.now(timezone.utc) - timedelta(minutes=20)
    row = env["session"].query(PersonalWritingGenerationBatch).get(batch_id)
    row.started_at = old
    row.updated_at = old
    env["session"].commit()
    changed = await service.reclaim_stale_batches(
        env["db"], writing_id=row.writing_id
    )
    assert changed == 1


def test_r13_reclaimed_batch_late_success_is_fenced_and_zero_drafts(env):
    _enable_settings()
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="r13-ok")
    payload = _gen_payload(snap, outline, req_id="r13-ok-1")
    provider = _R13LateGateProvider("success")
    gen_provider.set_test_provider(provider)

    async def _run():
        task = asyncio.create_task(
            service.generate(
                env["db"], user_id=env["user_a"], writing_id=wid, payload=payload
            )
        )
        await provider.started.wait()
        running = await _wait_running_batch(env["db"], wid)
        batch_id = running.id
        await _reclaim_running_batch_for_r13(env, batch_id)
        provider.gate.set()
        with pytest.raises(service.PersonalWritingError) as exc_info:
            await task
        return batch_id, exc_info.value

    batch_id, exc = asyncio.run(_run())
    assert exc.status_code == 409
    assert exc.code == "batch_terminal_conflict"
    assert exc.extra["batch"]["id"] == batch_id
    assert exc.extra["batch"]["status"] == "failed"
    assert exc.extra["batch"]["error_code"] == "stale_batch_reclaimed"
    assert exc.extra["versions_summary"] == []

    env["session"].expire_all()
    row = env["session"].query(PersonalWritingGenerationBatch).get(batch_id)
    assert row.status == "failed"
    assert row.error_code == "stale_batch_reclaimed"
    assert env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, kind="draft"
    ).count() == 0


def test_r13_reclaimed_batch_late_error_keeps_stale_terminal(env):
    _enable_settings()
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="r13-err")
    payload = _gen_payload(snap, outline, req_id="r13-err-1")
    provider = _R13LateGateProvider("error")
    gen_provider.set_test_provider(provider)

    async def _run():
        task = asyncio.create_task(
            service.generate(
                env["db"], user_id=env["user_a"], writing_id=wid, payload=payload
            )
        )
        await provider.started.wait()
        running = await _wait_running_batch(env["db"], wid)
        batch_id = running.id
        await _reclaim_running_batch_for_r13(env, batch_id)
        provider.gate.set()
        with pytest.raises(service.PersonalWritingError) as exc_info:
            await task
        return batch_id, exc_info.value

    batch_id, exc = asyncio.run(_run())
    assert exc.status_code == 409
    assert exc.code == "batch_terminal_conflict"
    assert exc.extra["batch"]["status"] == "failed"
    assert exc.extra["batch"]["error_code"] == "stale_batch_reclaimed"
    env["session"].expire_all()
    row = env["session"].query(PersonalWritingGenerationBatch).get(batch_id)
    assert row.status == "failed"
    assert row.error_code == "stale_batch_reclaimed"
    assert env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, kind="draft"
    ).count() == 0


def test_r13_retry_new_batch_after_reclaim_does_not_mutate_old_batch(env):
    _enable_settings()
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="r13-retry")
    first_payload = _gen_payload(snap, outline, req_id="r13-retry-1")
    provider = _R13LateGateProvider("success")
    gen_provider.set_test_provider(provider)

    async def _run():
        task = asyncio.create_task(
            service.generate(
                env["db"], user_id=env["user_a"], writing_id=wid, payload=first_payload
            )
        )
        await provider.started.wait()
        running = await _wait_running_batch(env["db"], wid)
        old_batch_id = running.id
        await _reclaim_running_batch_for_r13(env, old_batch_id)
        provider.gate.set()
        with pytest.raises(service.PersonalWritingError):
            await task

        second_payload = _gen_payload(snap, outline, req_id="r13-retry-2")
        result = await service.generate(
            env["db"], user_id=env["user_a"], writing_id=wid, payload=second_payload
        )
        return old_batch_id, result

    old_batch_id, result = asyncio.run(_run())
    assert result.status_code == 201, result.body
    new_batch_id = result.body["batch"]["id"]
    assert new_batch_id != old_batch_id
    assert result.body["batch"]["status"] == "succeeded"
    assert len(result.body["versions_summary"]) == 2

    env["session"].expire_all()
    old = env["session"].query(PersonalWritingGenerationBatch).get(old_batch_id)
    new = env["session"].query(PersonalWritingGenerationBatch).get(new_batch_id)
    assert old.status == "failed"
    assert old.error_code == "stale_batch_reclaimed"
    assert new.status == "succeeded"
    assert env["session"].query(PersonalWritingVersion).filter_by(
        generation_batch_id=old_batch_id
    ).count() == 0
    assert env["session"].query(PersonalWritingVersion).filter_by(
        generation_batch_id=new_batch_id
    ).count() == 2


def test_r13_cancel_intent_before_reclaim_converges_consistently(env):
    _enable_settings()
    client, _, snap, _, wid, outline = _setup_writing(env, req_prefix="r13-cancel")
    row = _insert_batch(
        env,
        wid,
        outline,
        snap,
        status="running",
        request_id="r13-cancel-x",
        started_at=datetime.now(timezone.utc) - timedelta(minutes=20),
    )

    cancel_result = client.post(
        f"/api/personal/writings/{wid}/generation-batches/{row.id}/cancel",
        json={"client_request_id": "r13-cancel-key"},
    )
    assert cancel_result.status_code == 200, cancel_result.text

    changed = asyncio.run(
        service.reclaim_stale_batches(env["db"], writing_id=wid)
    )
    assert changed == 1

    env["session"].expire_all()
    final = env["session"].query(PersonalWritingGenerationBatch).get(row.id)
    assert final.status == "cancelled"
    assert final.error_code == "cancelled_by_user"
    assert final.cancel_request_id == "r13-cancel-key"
    assert env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, kind="draft"
    ).count() == 0


def test_cross_account_batch_404(env):
    _enable_settings()
    client_a, _, snap, _, wid, outline = _setup_writing(env, req_prefix="iso")
    row = _insert_batch(env, wid, outline, snap, status="pending", request_id="iso-x")
    client_b, _ = _client(env, env["user_b"])
    assert client_b.get(
        f"/api/personal/writings/{wid}/generation-batches/{row.id}"
    ).status_code == 404
    assert client_b.get(
        f"/api/personal/writings/{wid}/generation-batches"
    ).status_code == 404
    assert client_b.post(
        f"/api/personal/writings/{wid}/generation-batches/{row.id}/cancel",
        json={"client_request_id": "x"},
    ).status_code == 404
