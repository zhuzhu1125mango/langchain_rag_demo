"""P2a-02 第三轮整改正式测试（review-d7f83f2）。

覆盖：
- P0-2 账号注销同事务清理记忆域五表 + 记忆来源关系、两账号隔离、失败回滚、
  注销后迟到写拒绝、整账号导出记忆栏目与撤回边界、PG 行锁并发；
- P1-1 快照成员资格与顶层/每条 link 身份一致；user_stated 显式手写路径；
- P1-4 暂停/恢复/撤回状态转换历史与 as_of 重建，历史视图不授生成资格；
- 性能：list_items 先 SQL 分页，limit=1 的 SELECT 数不随记忆总数线性增长。

全部使用合成数据与内存 SQLite（PG 并发用例除外，无隔离库则 skip）。
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import datetime, timezone
from typing import Dict

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from src.models import (
    PersonalMemoryCandidate,
    PersonalMemoryItem,
    PersonalMemoryItemVersion,
    PersonalMemoryStatusTransition,
    User,
)
from src.services import account_service
from src.services import personal_memory_confirm_service as mem
from tests import test_ac01_account_cleanup as ac
from tests import test_p2a_02_memory_confirmation as t
from tests.pg_isolation import (
    IsolationUnavailable,
    drop_isolated_database,
    resolve_isolated_database,
)

# 复用 A2 主测试模块的内存 SQLite 夹具（pytest 按模块级名字发现）。
env = t.env


# ---------------------------------------------------------------------------
# P0-2 账号注销与导出联动
# ---------------------------------------------------------------------------


def _seed_rich_memory(env: dict, client: TestClient, uid: str, marker: str, req_prefix: str):
    """构造：候选→确认→纠正→暂停→撤回，外加一个被拒绝候选与失效快照来源。"""
    body = f"合成注销正文 {marker}。"
    nid = t._note(env, uid, f"{req_prefix}-note", body)
    cand = t._create_candidate(
        client, t._candidate_payload(f"{req_prefix}-cand", nid, body, statement=marker)
    ).json()["candidate"]
    item_id = t._confirm(client, cand["id"], f"{req_prefix}-conf").json()["item"]["id"]
    # 纠正产生 v2
    patched = client.patch(
        f"/api/personal/memory/items/{item_id}",
        json={
            "client_request_id": f"{req_prefix}-patch",
            "expected_version": 1,
            "statement": f"纠正后 {marker}",
        },
    )
    assert patched.status_code == 200, patched.text
    # 暂停后撤回（撤回允许从 paused 发起）
    assert client.post(
        f"/api/personal/memory/items/{item_id}/pause",
        json={"client_request_id": f"{req_prefix}-pause", "expected_version": 2},
    ).status_code == 200
    assert client.post(
        f"/api/personal/memory/items/{item_id}/withdraw",
        json={"client_request_id": f"{req_prefix}-wd", "expected_version": 2},
    ).status_code == 200
    # 被拒绝候选
    rejected = t._create_candidate(
        client,
        t._candidate_payload(
            f"{req_prefix}-rej", nid, body, statement=f"待拒绝 {marker}"
        ),
    )
    assert rejected.status_code == 201
    assert client.post(
        f"/api/personal/memory/candidates/{rejected.json()['candidate']['id']}/reject",
        json={"client_request_id": f"{req_prefix}-reject"},
    ).status_code == 200
    # 失效快照（A1b 权威标记）+ 引用该快照的候选
    sid = ac._snapshot(client, f"{req_prefix}-snap", {"include_note_ids": [nid]})
    from src.models import PersonalMaterialSnapshot

    row = env["session"].get(PersonalMaterialSnapshot, sid)
    row.invalidated_at = datetime.now(timezone.utc)
    row.invalid_reason = "source_deleted"
    env["session"].commit()
    snap_link = t._first_link(body, nid, snapshot_id=sid)
    snap_cand = t._create_candidate(
        client,
        t._candidate_payload(
            f"{req_prefix}-snapcand",
            nid,
            body,
            links=[snap_link],
            source_snapshot_id=sid,
            statement=f"快照候选 {marker}",
        ),
    )
    # 失效快照候选必须被拒（409），不产生新候选；主记录已足够覆盖五表。
    assert snap_cand.status_code == 409
    return nid, item_id


def _counts(session: Session, uid: str) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for table in (
        "personal_memory_candidates",
        "personal_memory_items",
        "personal_memory_item_versions",
        "personal_memory_idempotency",
        "personal_memory_status_transitions",
    ):
        out[table] = session.execute(
            text(f"SELECT count(*) FROM {table} WHERE user_id=:uid"), {"uid": uid}
        ).scalar()
    out["memory_source_links"] = session.execute(
        text(
            "SELECT count(*) FROM personal_source_links WHERE user_id=:uid "
            "AND target_type IN ('memory_candidate','memory_item_version')"
        ),
        {"uid": uid},
    ).scalar()
    return out


def test_account_deletion_clears_memory_domain_and_keeps_other_user(env, monkeypatch):
    client_a, _ = t._client(env, env["user_a"])
    client_b, _ = t._client(env, env["user_b"])
    marker_a = "SYNTHETIC-REMOVE-A-1007"
    marker_b = "EXCLUDED-B-2008"

    nid_a, item_a = _seed_rich_memory(env, client_a, env["user_a"], marker_a, "a")
    nid_b, item_b = _seed_rich_memory(env, client_b, env["user_b"], marker_b, "b")

    # 注销前：A 五表与来源关系均有记录，B 同样有数据
    before_a = _counts(env["session"], env["user_a"])
    before_b = _counts(env["session"], env["user_b"])
    assert all(v > 0 for k, v in before_a.items() if k != "memory_source_links"), before_a
    assert before_a["memory_source_links"] > 0
    assert all(v > 0 for v in before_b.values())

    # 导出包含记忆栏目、撤回边界与 A 的标记；撤回内容仅审计导出
    export = asyncio.run(account_service.export_user_data(env["db"], env["user_a"]))
    section = export["personal_memory_confirmation"]
    assert section["candidates"] and section["items"] and section["versions"]
    assert section["status_transitions"]
    assert "withdrawal_boundary" in section and "不得" in section["withdrawal_boundary"]
    export_text = json.dumps(export, ensure_ascii=False, default=str)
    assert marker_a in export_text
    assert marker_b not in export_text

    # 真实 delete_user_account（外部存储/向量全部打桩，DB 走真实事务）
    env["storage"] = ac.FakeStorage()
    ac._patch_external(monkeypatch, env)
    summary = asyncio.run(account_service.delete_user_account(env["db"], env["user_a"]))
    assert summary["users"] == 1
    assert summary["personal_memory_candidates"] >= 2
    assert summary["personal_memory_items"] >= 1
    assert summary["personal_memory_item_versions"] >= 2
    assert summary["personal_memory_status_transitions"] >= 2

    # 同会话直查：A 五类记录 + 记忆来源关系清零
    after_a = _counts(env["session"], env["user_a"])
    assert after_a == {k: 0 for k in after_a}, after_a
    marker_rows = env["session"].execute(
        text(
            "SELECT count(*) FROM personal_memory_item_versions WHERE statement LIKE :m"
        ),
        {"m": f"%{marker_a}%"},
    ).scalar()
    assert marker_rows == 0

    # B 完全不变
    assert _counts(env["session"], env["user_b"]) == before_b
    b_marker = env["session"].execute(
        text(
            "SELECT count(*) FROM personal_memory_item_versions WHERE statement LIKE :m"
        ),
        {"m": f"%{marker_b}%"},
    ).scalar()
    assert b_marker >= 1

    # 新会话查询同样为零（提交已持久化）
    fresh = Session(bind=env["session"].bind)
    try:
        assert _counts(fresh, env["user_a"]) == {k: 0 for k in after_a}
        assert fresh.get(User, uuid.UUID(env["user_a"])) is None
        assert fresh.get(User, uuid.UUID(env["user_b"])) is not None
    finally:
        fresh.close()

    # 注销完成后迟到的 confirm/PATCH/withdraw 不得重新写入（账号锁存在性校验）
    late_confirm = client_a.post(
        f"/api/personal/memory/candidates/{uuid.uuid4()}/confirm",
        json={"client_request_id": "late-conf", "expected_status": "candidate"},
    )
    # 依赖层（账号状态校验）或服务层账号锁均可能先返回 403/404，关键是不得写入。
    assert late_confirm.status_code in (403, 404)
    late_patch = client_a.patch(
        f"/api/personal/memory/items/{item_a}",
        json={"client_request_id": "late-patch", "expected_version": 1, "statement": "x"},
    )
    assert late_patch.status_code in (403, 404)
    late_wd = client_a.post(
        f"/api/personal/memory/items/{item_a}/withdraw",
        json={"client_request_id": "late-wd", "expected_version": 2},
    )
    assert late_wd.status_code in (403, 404)
    assert _counts(env["session"], env["user_a"]) == {k: 0 for k in after_a}


def test_account_deletion_failure_rolls_back_and_retry_succeeds(env, monkeypatch):
    client, _ = t._client(env, env["user_a"])
    body = "回滚测试合成正文 ROLLBACK-MARKER-3003。"
    nid = t._note(env, env["user_a"], "rb-note", body)
    cand = t._create_candidate(
        client, t._candidate_payload("rb-cand", nid, body, statement="回滚候选")
    ).json()["candidate"]
    t._confirm(client, cand["id"], "rb-conf")
    before = _counts(env["session"], env["user_a"])
    assert before["personal_memory_items"] == 1

    env["storage"] = ac.FakeStorage()
    ac._patch_external(monkeypatch, env)

    # 在删除 items 时注入失败：事务必须回滚，不留半清理
    original_execute = env["db"].execute

    async def boom_execute(statement, *args, **kwargs):
        sql = str(statement)
        if sql.lstrip().upper().startswith("DELETE") and "personal_memory_items" in sql:
            raise RuntimeError("synthetic cleanup failure")
        return await original_execute(statement, *args, **kwargs)

    monkeypatch.setattr(env["db"], "execute", boom_execute)
    with pytest.raises(RuntimeError, match="synthetic cleanup failure"):
        asyncio.run(account_service.delete_user_account(env["db"], env["user_a"]))
    # 仅恢复 execute（保留外部存储打桩），随后可重试
    env["db"].execute = original_execute

    # 回滚后数据仍在、用户仍在，可重试
    assert _counts(env["session"], env["user_a"]) == before
    assert env["session"].get(User, uuid.UUID(env["user_a"])) is not None

    summary = asyncio.run(account_service.delete_user_account(env["db"], env["user_a"]))
    assert summary["users"] == 1
    assert all(v == 0 for v in _counts(env["session"], env["user_a"]).values())


# ---------------------------------------------------------------------------
# P1-1 快照成员资格
# ---------------------------------------------------------------------------


def test_snapshot_membership_rejects_paragraph_outside_snapshot(env):
    client, _ = t._client(env, env["user_a"])
    note_a_body = "快照 A 仅包含的有效段落 ALPHA-A。"
    note_b_body = "快照 A 未选择的 B 笔记段落 BETA-B。"
    nid_a = t._note(env, env["user_a"], "ms-a", note_a_body)
    nid_b = t._note(env, env["user_a"], "ms-b", note_b_body)

    sid = ac._snapshot(client, "ms-snap", {"include_note_ids": [nid_a]})

    # 复现审查反例：快照 A（仅 A 笔记）+ B 笔记有效段落 + A 的 snapshot_id
    outside_link = t._first_link(note_b_body, nid_b, snapshot_id=sid)
    resp = t._create_candidate(
        client,
        t._candidate_payload(
            "ms-outside",
            nid_b,
            note_b_body,
            links=[outside_link],
            source_snapshot_id=sid,
            statement="越权快照候选",
        ),
    )
    assert resp.status_code in (400, 409), resp.text
    assert resp.json()["detail"]["code"] in {
        "snapshot_membership_denied",
        "snapshot_identity_mismatch",
        "source_invalidated",
    }
    assert env["session"].query(PersonalMemoryCandidate).count() == 0

    # 顶层 snapshot_id 与 link 身份不一致（link 不带快照）必须 400
    mismatch_link = t._first_link(note_a_body, nid_a)
    mismatch = t._create_candidate(
        client,
        t._candidate_payload(
            "ms-mismatch",
            nid_a,
            note_a_body,
            links=[mismatch_link],
            source_snapshot_id=sid,
        ),
    )
    assert mismatch.status_code == 400
    assert mismatch.json()["detail"]["code"] == "snapshot_identity_mismatch"

    # 合法子范围（段落内部区间）+ 同一快照身份：允许创建
    from src.services.personal_memory_service import split_paragraphs

    para = split_paragraphs(note_a_body)[0]
    sub_start, sub_end = para["char_start"] + 1, para["char_end"] - 1
    sub_excerpt = note_a_body[sub_start:sub_end]
    sub_link = {
        "note_id": nid_a,
        "note_version": 1,
        "char_start": sub_start,
        "char_end": sub_end,
        "quote_hash": mem.quote_hash(sub_excerpt),
        "snapshot_id": sid,
    }
    ok = t._create_candidate(
        client,
        t._candidate_payload(
            "ms-subrange",
            nid_a,
            note_a_body,
            links=[sub_link],
            source_snapshot_id=sid,
            statement="合法子范围候选",
        ),
    )
    assert ok.status_code == 201, ok.text


def test_user_stated_handwritten_path_is_explicit_and_not_evidence(env):
    # 无原文证据的用户手写记忆只能走显式 user_stated 路径，不允许伪造 source_links。
    now = datetime.now(timezone.utc)
    item = PersonalMemoryItem(
        id=str(uuid.uuid4()),
        user_id=env["user_a"],
        space_key="personal",
        current_version=1,
        kind="fact",
        status="active",
        confirmed_at=now,
    )
    version = PersonalMemoryItemVersion(
        id=str(uuid.uuid4()),
        item_id=item.id,
        user_id=env["user_a"],
        version=1,
        statement="用户手写、无原文证据的记忆",
        confirmation_source="user_stated",
        created_at=now,
    )
    env["session"].add_all([item, version])
    env["session"].commit()
    ready = asyncio.run(mem.list_generation_ready_items(env["db"], user_id=env["user_a"]))
    assert [x["item_id"] for x in ready] == [item.id]
    assert ready[0]["source"] == "user_stated"
    # 候选创建仍强制来源，不能借 user_stated 冒充证据
    client, _ = t._client(env, env["user_a"])
    resp = t._create_candidate(
        client,
        t._candidate_payload("fake-stated", str(uuid.uuid4()), "x", links=[]),
    )
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# P1-4 暂停历史状态纠正
# ---------------------------------------------------------------------------


def test_pause_as_of_same_moment_and_resume_lookback(env):
    client, _ = t._client(env, env["user_a"])
    body = "暂停历史时点正文 PAUSE-HISTORY-4004。"
    nid = t._note(env, env["user_a"], "ph-note", body)
    cand = t._create_candidate(client, t._candidate_payload("ph-cand", nid, body)).json()["candidate"]
    item_id = t._confirm(client, cand["id"], "ph-conf").json()["item"]["id"]

    pause = client.post(
        f"/api/personal/memory/items/{item_id}/pause",
        json={"client_request_id": "ph-pause", "expected_version": 1},
    )
    assert pause.status_code == 200
    pause_moment = datetime.now(timezone.utc)

    # 同一时点 as_of：paused 且历史视图不授生成资格
    paused_view = client.get(
        "/api/personal/memory/items",
        params={"as_of": pause_moment.isoformat(), "status": "paused"},
    )
    assert paused_view.status_code == 200, paused_view.text
    rows = [x for x in paused_view.json()["items"] if x["id"] == item_id]
    assert len(rows) == 1
    assert rows[0]["status"] == "paused"
    assert rows[0]["generation_eligible"] is False
    assert "historical_view_not_generation_authorization" in rows[0]["eligibility_reasons"]

    # 默认 active 历史查询在该时点看不到它
    active_view = client.get(
        "/api/personal/memory/items", params={"as_of": pause_moment.isoformat()}
    )
    assert all(x["id"] != item_id for x in active_view.json()["items"])

    # 恢复后回看暂停期间，仍为 paused/不可用
    resume = client.post(
        f"/api/personal/memory/items/{item_id}/resume",
        json={"client_request_id": "ph-resume", "expected_version": 1},
    )
    assert resume.status_code == 200
    lookback = client.get(
        "/api/personal/memory/items",
        params={"as_of": pause_moment.isoformat(), "status": "paused"},
    )
    lb_rows = [x for x in lookback.json()["items"] if x["id"] == item_id]
    assert len(lb_rows) == 1 and lb_rows[0]["status"] == "paused"
    assert lb_rows[0]["generation_eligible"] is False

    # 恢复后的历史 active 视图同样不得授予当前生成资格
    after_resume = datetime.now(timezone.utc)
    active_hist = client.get(
        "/api/personal/memory/items",
        params={"as_of": after_resume.isoformat(), "status": "active"},
    )
    ah_rows = [x for x in active_hist.json()["items"] if x["id"] == item_id]
    assert len(ah_rows) == 1 and ah_rows[0]["status"] == "active"
    assert ah_rows[0]["generation_eligible"] is False

    # 撤回历史同理
    wd = client.post(
        f"/api/personal/memory/items/{item_id}/withdraw",
        json={"client_request_id": "ph-wd", "expected_version": 1},
    )
    assert wd.status_code == 200
    wd_moment = datetime.now(timezone.utc)
    wd_view = client.get(
        "/api/personal/memory/items",
        params={"as_of": wd_moment.isoformat(), "status": "withdrawn"},
    )
    wd_rows = [x for x in wd_view.json()["items"] if x["id"] == item_id]
    assert len(wd_rows) == 1 and wd_rows[0]["status"] == "withdrawn"
    assert wd_rows[0]["generation_eligible"] is False

    # 转换历史表有 pause/resume/withdraw 三条
    transitions = env["session"].execute(
        select(PersonalMemoryStatusTransition).where(
            PersonalMemoryStatusTransition.item_id == item_id
        )
    ).scalars().all()
    assert [r.action for r in transitions] == ["pause", "resume", "withdraw"]


# ---------------------------------------------------------------------------
# 性能：limit=1 SQL 计数不随总数线性增长
# ---------------------------------------------------------------------------


def test_list_items_sql_count_constant_with_page_size(env):
    client, _ = t._client(env, env["user_a"])
    body = "性能计数合成正文 PERF-5005。"
    nid = t._note(env, env["user_a"], "perf-note", body)
    engine = env["session"].get_bind()
    counts: Dict[int, int] = {}

    for i in range(1, 41):
        created = t._create_candidate(
            client, t._candidate_payload(f"perf-c{i}", nid, body, statement=f"性能候选 {i}")
        )
        assert created.status_code == 201
        confirmed = t._confirm(client, created.json()["candidate"]["id"], f"perf-conf{i}")
        assert confirmed.status_code == 201

        if i in (1, 10, 40):
            sql: list[str] = []

            def record(conn, cursor, statement, *args):
                if statement.lstrip().upper().startswith("SELECT"):
                    sql.append(statement)

            event.listen(engine, "before_cursor_execute", record)
            try:
                result = asyncio.run(
                    mem.list_items(env["db"], user_id=env["user_a"], limit=1)
                )
            finally:
                event.remove(engine, "before_cursor_execute", record)
            assert len(result["items"]) == 1
            counts[i] = len(sql)

    # 基线（修复前）：1/10/40 条分别 5/41/161；修复后应与总数无关，常数级。
    assert counts[1] <= 12, counts
    assert counts[10] <= 12, counts
    assert counts[40] <= 12, counts
    assert counts[1] == counts[40], counts


# ---------------------------------------------------------------------------
# P0-2 并发：PG 行锁——注销事务持锁时迟到确认阻塞，提交后收到 404
# ---------------------------------------------------------------------------


def _pg_admin_env() -> dict:
    admin = os.getenv("P1_TEST_PG_ADMIN_URL", "")
    if admin:
        return {"P1_TEST_PG_ADMIN_URL": admin}
    user = os.getenv("POSTGRES_USER")
    password = os.getenv("POSTGRES_PASSWORD")
    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    dbname = os.getenv("POSTGRES_DB", "postgres")
    if not (user and password and host and port and dbname):
        return {}
    from sqlalchemy.engine import URL

    url = URL.create(
        "postgresql+psycopg2",
        username=user,
        password=password,
        host=host,
        port=int(port),
        database=dbname,
    )
    return {"P1_TEST_PG_ADMIN_URL": url.render_as_string(hide_password=False)}


@pytest.fixture()
def isolated_pg():
    env_vars = _pg_admin_env()
    if not env_vars.get("P1_TEST_PG_ADMIN_URL"):
        pytest.skip("需要 P1_TEST_PG_ADMIN_URL 或 POSTGRES_* 隔离库配置")
    try:
        db = resolve_isolated_database(env_vars)
    except IsolationUnavailable as exc:
        pytest.skip(str(exc))
    try:
        yield db
    finally:
        if db.created:
            drop_isolated_database(db)


def test_delete_lock_blocks_late_confirm_then_404(isolated_pg):
    async def _run():
        from sqlalchemy import delete as sa_delete

        from src.database import Base

        sync_engine = create_engine(isolated_pg.sync_url)
        try:
            Base.metadata.create_all(sync_engine)
        finally:
            sync_engine.dispose()

        engine = create_async_engine(isolated_pg.async_url, pool_pre_ping=True)
        maker = async_sessionmaker(engine, expire_on_commit=False)
        uid = str(uuid.uuid4())
        try:
            async with maker() as db:
                db.add(User(id=uuid.UUID(uid), username="lock-a", password_hash="x"))
                await db.commit()

            # 模拟注销事务：先对 users 行加 FOR UPDATE 锁且不提交
            async with maker() as delete_db:
                await delete_db.execute(
                    select(User.id).where(User.id == uuid.UUID(uid)).with_for_update()
                )
                # 迟到的确认写操作在另一会话尝试同一把锁
                async with maker() as confirm_db:
                    task = asyncio.create_task(mem._lock_active_user(confirm_db, uid))
                    await asyncio.sleep(0.7)
                    assert not task.done(), "迟到写应被注销行锁阻塞"

                    # 注销提交（删除用户）
                    await delete_db.execute(
                        sa_delete(User).where(User.id == uuid.UUID(uid))
                    )
                    await delete_db.commit()

                    with pytest.raises(mem.PersonalMemoryError) as exc:
                        await asyncio.wait_for(task, timeout=5)
                    assert exc.value.status_code == 404
        finally:
            await engine.dispose()

    asyncio.run(_run())
