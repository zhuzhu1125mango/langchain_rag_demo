"""V3 R7/R8/R9 PostgreSQL 隔离回归（仅临时独占库 p1_isolated_*）。

覆盖：
- R7 真实删除后 stale 保存 409（结构化 detail、不建版本），purge 后 recover-manual
  生成无来源新稿、可继续保存、同键重放、旧作封锁、B 账号 404；
- R8 触发器注入 pending_decision 写入失败：外层删除仍提交、笔记 deleted、
  写作 failed 可重试、错误字段无私人文本/SQL 参数；一篇故障不影响另一篇收敛；
  重启（新 session）后重试清零；
- R9 同文异篇：标题保存/重排后 paragraph_id -> source_note_id 稳定；
- 并发 delete vs save：行锁串行化，无 PendingRollbackError，最终读取脱敏。

未配置 P1_TEST_PG_ADMIN_URL 时 skip（CI 集成任务自动执行）。
"""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.models import User
from src.services import personal_memory_service as mem_svc
from src.services import personal_notes_service as notes_service
from src.services import personal_writing_service as writing_svc
from tests.test_p3a_writing_postgres import (
    _new_user_and_note,
    _note_payload,
    _prepare_schema_async,
    isolated_db,  # noqa: F401
)


async def _create_writing_for_note(SessionMaker, req: str, *, extra_manual: bool = False):
    user_id, snap_payload = await _new_user_and_note(SessionMaker, req)
    note_id = snap_payload["selection"]["include_note_ids"][0]
    async with SessionMaker() as db:
        snap = await mem_svc.create_snapshot(db, user_id=user_id, payload=snap_payload)
        sid = snap.body["snapshot"]["id"]
        created = await writing_svc.create_writing(
            db,
            user_id=user_id,
            payload={"client_request_id": f"{req}-create", "snapshot_id": sid},
        )
        assert created.status_code == 201, created.body
        wid = created.body["writing"]["id"]
        v1 = created.body["version"]
        paragraphs = [
            {k: p[k] for k in ("paragraph_id", "role", "text") if k in p}
            for p in v1["paragraphs"]
        ]
        if extra_manual:
            paragraphs.append(
                {
                    "paragraph_id": str(uuid.uuid4()),
                    "role": "paragraph",
                    "text": f"PG 恢复测试用户手写段落 {req}-MANUAL",
                }
            )
            saved = await writing_svc.save_version(
                db,
                user_id=user_id,
                writing_id=wid,
                payload={
                    "client_request_id": f"{req}-manual-v2",
                    "expected_version": 1,
                    "paragraphs": paragraphs,
                },
            )
            assert saved.status_code == 201, saved.body
            v1 = saved.body["version"]
    return user_id, note_id, wid, v1, paragraphs


def _pid_map(view: dict) -> dict:
    mapping: dict[str, str] = {}
    for link in view.get("source_links", []):
        pid = link.get("paragraph_id")
        nid = link.get("source_note_id")
        if pid and nid:
            mapping.setdefault(pid, nid)
    return mapping


# ---------------------------------------------------------------------------
# R7
# ---------------------------------------------------------------------------


def test_pg_r7_gate_recover_manual_and_isolation(isolated_db):
    async def _run():
        engine = await _prepare_schema_async(isolated_db)
        SM = async_sessionmaker(engine, expire_on_commit=False)
        try:
            user_id, note_id, wid, latest, paragraphs = await _create_writing_for_note(
                SM, "v3pg-r7", extra_manual=True
            )
            marker = "PG 合成素材正文段落"

            async with SM() as db:
                deleted = await notes_service.delete_note(
                    db,
                    user_id=user_id,
                    note_id=note_id,
                    payload={
                        "client_request_id": "v3pg-r7-del",
                        "permanent": True,
                        "expected_version": 1,
                    },
                )
                assert deleted.status_code == 200, deleted.body

            # 新会话：迟到保存被 409 门禁拦截，不建版本。
            async with SM() as db:
                before = (
                    await db.execute(
                        text(
                            "SELECT count(*) FROM personal_writing_versions WHERE writing_id=:w"
                        ),
                        {"w": wid},
                    )
                ).scalar_one()
                with pytest.raises(writing_svc.PersonalWritingError) as exc:
                    await writing_svc.save_version(
                        db,
                        user_id=user_id,
                        writing_id=wid,
                        payload={
                            "client_request_id": "v3pg-r7-stale",
                            "expected_version": int(latest["version"]),
                            "parent_version_id": latest["id"],
                            "paragraphs": paragraphs,
                        },
                    )
                assert exc.value.status_code == 409
                assert exc.value.code == "source_invalidated"
                detail = exc.value.extra or {}
                assert detail["recovery_required"] is True
                assert detail["available_actions"]
                assert detail["snapshot_valid"] is False
                after = (
                    await db.execute(
                        text(
                            "SELECT count(*) FROM personal_writing_versions WHERE writing_id=:w"
                        ),
                        {"w": wid},
                    )
                ).scalar_one()
                assert before == after

            # 显式 purge 后才能走安全恢复。
            async with SM() as db:
                decision = await writing_svc.decide_derived_cleanup(
                    db,
                    user_id=user_id,
                    writing_id=wid,
                    payload={
                        "client_request_id": "v3pg-r7-purge",
                        "decision": "purge_auto",
                    },
                )
                assert decision.status_code == 200, decision.body

            async with SM() as db:
                recovered = await writing_svc.recover_manual_from_writing(
                    db,
                    user_id=user_id,
                    writing_id=wid,
                    payload={
                        "client_request_id": "v3pg-r7-recover",
                        "confirm": True,
                    },
                )
                assert recovered.status_code == 201, recovered.body
                new_wid = recovered.body["writing"]["id"]
                recovery = recovered.body["recovery"]
                assert recovery["source_writing_id"] == wid
                assert recovery["kept_paragraphs"] >= 1
                assert recovery["excluded_auto_paragraphs"] >= 1

                # 新稿无来源链接、无旧 marker，且可继续保存。
                view = await writing_svc.get_version(
                    db, user_id=user_id, writing_id=new_wid, version=1
                )
                assert view["source_links"] == []
                exported, _, _ = await writing_svc.export_writing(
                    db, user_id=user_id, writing_id=new_wid, fmt="json"
                )
                assert marker not in exported
                save_more = await writing_svc.save_version(
                    db,
                    user_id=user_id,
                    writing_id=new_wid,
                    payload={
                        "client_request_id": "v3pg-r7-new-save",
                        "expected_version": 1,
                        "paragraphs": [
                            {"role": "paragraph", "text": "恢复稿后续自由编辑内容。"}
                        ],
                    },
                )
                assert save_more.status_code == 201, save_more.body

                # 旧作仍被封锁。
                with pytest.raises(writing_svc.PersonalWritingError) as old_exc:
                    await writing_svc.save_version(
                        db,
                        user_id=user_id,
                        writing_id=wid,
                        payload={
                            "client_request_id": "v3pg-r7-old-write",
                            "expected_version": int(latest["version"]),
                            "paragraphs": paragraphs,
                        },
                    )
                assert old_exc.value.status_code == 409

                # 同键重放返回同一新作品（200 replay）。
                replay = await writing_svc.recover_manual_from_writing(
                    db,
                    user_id=user_id,
                    writing_id=wid,
                    payload={
                        "client_request_id": "v3pg-r7-recover",
                        "confirm": True,
                    },
                )
                assert replay.status_code == 200
                assert replay.body["writing"]["id"] == new_wid

            # B 账号隔离。
            other_id = str(uuid.uuid4())
            async with SM() as db:
                db.add(User(id=uuid.UUID(other_id), username="v3pg-r7-b", password_hash="x"))
                await db.commit()
                with pytest.raises(writing_svc.PersonalWritingError) as exc:
                    await writing_svc.get_writing_detail(
                        db, user_id=other_id, writing_id=new_wid
                    )
                assert exc.value.status_code == 404
        finally:
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# R8
# ---------------------------------------------------------------------------


def test_pg_r8_savepoint_failure_isolated_and_retry(isolated_db):
    async def _run():
        engine = await _prepare_schema_async(isolated_db)
        SM = async_sessionmaker(engine, expire_on_commit=False)
        try:
            # 同一用户两篇作品、两个来源。
            user_id = str(uuid.uuid4())
            async with SM() as db:
                db.add(User(id=uuid.UUID(user_id), username="v3pg-r8", password_hash="x"))
                await db.commit()

            note_ids: list[str] = []
            wids: list[str] = []
            for idx, tag in enumerate(("fault", "ok")):
                async with SM() as db:
                    created_note = await notes_service.create_note(
                        db,
                        user_id=user_id,
                        payload=_note_payload(
                            f"v3pg-r8-{tag}-note",
                            f"R8 {tag} 笔记",
                            f"R8 合成素材正文 {tag} 唯一标记 V3R8-{tag.upper()}-91。",
                        ),
                    )
                    note_id = created_note.body["note"]["id"]
                    note_ids.append(note_id)
                    selection = await notes_service._build_material_selection(
                        db, user_id=user_id, payload={"include_note_ids": [note_id]}
                    )
                    snap_payload = {
                        "client_request_id": f"v3pg-r8-{tag}-snap",
                        "purpose": "writing",
                        "selection_mode": "include_ids",
                        "selection": {"include_note_ids": [note_id]},
                        "expected_selection_sha256": selection["selection_sha256"],
                    }
                    snap = await mem_svc.create_snapshot(
                        db, user_id=user_id, payload=snap_payload
                    )
                    created = await writing_svc.create_writing(
                        db,
                        user_id=user_id,
                        payload={
                            "client_request_id": f"v3pg-r8-{tag}-create",
                            "snapshot_id": snap.body["snapshot"]["id"],
                        },
                    )
                    assert created.status_code == 201, created.body
                    wid = created.body["writing"]["id"]
                    wids.append(wid)
                    if tag == "fault":
                        # 含真实手写内容才会进入 pending_decision 分支，
                        # 触发器精确让该状态写入失败。
                        v1 = created.body["version"]
                        paragraphs = [
                            {
                                k: p[k]
                                for k in ("paragraph_id", "role", "text")
                                if k in p
                            }
                            for p in v1["paragraphs"]
                        ]
                        paragraphs.append(
                            {
                                "paragraph_id": str(uuid.uuid4()),
                                "role": "paragraph",
                                "text": "R8 故障篇用户手写段落 V3R8-MANUAL-77",
                            }
                        )
                        manual_save = await writing_svc.save_version(
                            db,
                            user_id=user_id,
                            writing_id=wid,
                            payload={
                                "client_request_id": "v3pg-r8-fault-manual",
                                "expected_version": 1,
                                "paragraphs": paragraphs,
                            },
                        )
                        assert manual_save.status_code == 201, manual_save.body

            fault_wid, ok_wid = wids
            fault_nid, ok_nid = note_ids

            # 仅对故障作品注入：pending_decision 状态写入失败。
            async with SM() as db:
                # fault_wid 为测试内生成的 UUID，可安全内联进 DDL 函数体。
                await db.execute(
                    text(
                        f"""
                        CREATE FUNCTION p1_v3r8_fail() RETURNS trigger
                        LANGUAGE plpgsql AS $$
                        BEGIN
                          IF NEW.derived_cleanup_status = 'pending_decision'
                             AND NEW.id::text = '{fault_wid}' THEN
                            RAISE EXCEPTION 'synthetic v3 cleanup failure';
                          END IF;
                          RETURN NEW;
                        END;
                        $$
                        """
                    )
                )
                await db.execute(
                    text(
                        """
                        CREATE TRIGGER p1_v3r8_fail BEFORE UPDATE OF derived_cleanup_status
                        ON personal_writings
                        FOR EACH ROW EXECUTE FUNCTION p1_v3r8_fail()
                        """
                    )
                )
                await db.commit()

                # 一次删除两个来源（分别调用，模拟来源删除收敛）。
                for tag, nid in (("fault", fault_nid), ("ok", ok_nid)):
                    deleted = await notes_service.delete_note(
                        db,
                        user_id=user_id,
                        note_id=nid,
                        payload={
                            "client_request_id": f"v3pg-r8-del-{tag}",
                            "permanent": True,
                            "expected_version": 1,
                        },
                    )
                    assert deleted.status_code == 200, deleted.body
                    if tag == "fault":
                        # 笔记已删（purged 指笔记本体），但派生清理未完成必须显式标注。
                        assert (
                            deleted.body["derived_cleanup"][
                                "all_derived_cleanup_complete"
                            ]
                            is False
                        )
                        assert deleted.body.get("derived_cleanup_warning")

            # 新 session（模拟重启）核对持久状态。
            async with SM() as db:
                for nid in note_ids:
                    state = (
                        await db.execute(
                            text("SELECT delete_state FROM personal_notes WHERE id=:id"),
                            {"id": nid},
                        )
                    ).scalar_one()
                    assert state == "deleted"

                fault_status, attempts, last_error, detail = (
                    await db.execute(
                        text(
                            "SELECT derived_cleanup_status, derived_cleanup_attempts, "
                            "derived_cleanup_last_error, derived_cleanup_detail "
                            "FROM personal_writings WHERE id=:w"
                        ),
                        {"w": fault_wid},
                    )
                ).one()
                assert fault_status == "failed"
                assert attempts >= 1
                assert last_error == "derived_cleanup_write_failed"
                if isinstance(detail, str):
                    detail = json.loads(detail)
                safe_error = detail["last_error"]
                assert safe_error["error_type"]
                assert safe_error["code"]
                raw = json.dumps(detail, ensure_ascii=False)
                assert "synthetic v3 cleanup failure" not in raw
                assert "V3R8-FAULT-91" not in raw
                # 故障作品读取立即脱敏。
                exported, _, _ = await writing_svc.export_writing(
                    db, user_id=user_id, writing_id=fault_wid, fmt="json"
                )
                assert "V3R8-FAULT-91" not in exported

                ok_status = (
                    await db.execute(
                        text(
                            "SELECT derived_cleanup_status FROM personal_writings WHERE id=:w"
                        ),
                        {"w": ok_wid},
                    )
                ).scalar_one()
                assert ok_status != "failed"
                ok_export, _, _ = await writing_svc.export_writing(
                    db, user_id=user_id, writing_id=ok_wid, fmt="json"
                )
                assert "V3R8-OK-91" not in ok_export

                # 故障消除后新 session 重试清零。
                await db.execute(
                    text("DROP TRIGGER p1_v3r8_fail ON personal_writings")
                )
                await db.execute(text("DROP FUNCTION p1_v3r8_fail()"))
                await db.commit()

            async with SM() as db:
                retry = await writing_svc.retry_derived_cleanup(
                    db, user_id=user_id, writing_id=fault_wid
                )
                assert retry.status_code == 200, retry.body
                retried_status = (
                    await db.execute(
                        text(
                            "SELECT derived_cleanup_status FROM personal_writings WHERE id=:w"
                        ),
                        {"w": fault_wid},
                    )
                ).scalar_one()
                # 故障消除后重试不再 failed；因含手写段，进入待决定，再显式 purge 清零。
                assert retried_status == "pending_decision"

                decision = await writing_svc.decide_derived_cleanup(
                    db,
                    user_id=user_id,
                    writing_id=fault_wid,
                    payload={
                        "client_request_id": "v3pg-r8-fault-purge",
                        "decision": "purge_auto",
                    },
                )
                assert decision.status_code == 200, decision.body
                final_status = (
                    await db.execute(
                        text(
                            "SELECT derived_cleanup_status FROM personal_writings WHERE id=:w"
                        ),
                        {"w": fault_wid},
                    )
                ).scalar_one()
                assert final_status == "cleaned"
                exported, _, _ = await writing_svc.export_writing(
                    db, user_id=user_id, writing_id=fault_wid, fmt="json"
                )
                assert "V3R8-FAULT-91" not in exported
                assert "V3R8-MANUAL-77" in exported
        finally:
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# R9
# ---------------------------------------------------------------------------


def test_pg_r9_same_text_links_follow_paragraph_identity(isolated_db):
    async def _run():
        engine = await _prepare_schema_async(isolated_db)
        SM = async_sessionmaker(engine, expire_on_commit=False)
        try:
            user_id = str(uuid.uuid4())
            shared = "PG 同文异篇稳定身份句 V3R9-PG-66"
            async with SM() as db:
                db.add(User(id=uuid.UUID(user_id), username="v3pg-r9", password_hash="x"))
                await db.commit()
                note_a = await notes_service.create_note(
                    db,
                    user_id=user_id,
                    payload=_note_payload(
                        "v3pg-r9-a-note", "A 篇", f"A 篇独有开头。\n\n{shared}。"
                    ),
                )
                note_b = await notes_service.create_note(
                    db,
                    user_id=user_id,
                    payload=_note_payload(
                        "v3pg-r9-b-note", "B 篇", f"B 篇独有开头。\n\n{shared}。"
                    ),
                )
                nid_a = note_a.body["note"]["id"]
                nid_b = note_b.body["note"]["id"]
                selection = await notes_service._build_material_selection(
                    db, user_id=user_id, payload={"include_note_ids": [nid_a, nid_b]}
                )
                snap_payload = {
                    "client_request_id": "v3pg-r9-snap",
                    "purpose": "writing",
                    "selection_mode": "include_ids",
                    "selection": {"include_note_ids": [nid_a, nid_b]},
                    "expected_selection_sha256": selection["selection_sha256"],
                }
                snap = await mem_svc.create_snapshot(db, user_id=user_id, payload=snap_payload)
                created = await writing_svc.create_writing(
                    db,
                    user_id=user_id,
                    payload={
                        "client_request_id": "v3pg-r9-create",
                        "snapshot_id": snap.body["snapshot"]["id"],
                    },
                )
                wid = created.body["writing"]["id"]

            async with SM() as db:
                v1 = await writing_svc.get_version(
                    db, user_id=user_id, writing_id=wid, version=1
                )
                mapping_v1 = _pid_map(v1)
                assert nid_a in mapping_v1.values() and nid_b in mapping_v1.values()

                save = await writing_svc.save_version(
                    db,
                    user_id=user_id,
                    writing_id=wid,
                    payload={
                        "client_request_id": "v3pg-r9-title",
                        "expected_version": 1,
                        "parent_version_id": v1["version"]["id"],
                        "title": "仅改标题",
                        "paragraphs": [
                            {
                                "paragraph_id": p["paragraph_id"],
                                "role": p["role"],
                                "text": p["text"],
                            }
                            for p in v1["paragraphs"]
                        ],
                    },
                )
                assert save.status_code == 201, save.body
                v2 = await writing_svc.get_version(
                    db, user_id=user_id, writing_id=wid, version=2
                )
                assert _pid_map(v2) == mapping_v1

                reordered = list(reversed(v2["paragraphs"]))
                reorder = await writing_svc.save_outline(
                    db,
                    user_id=user_id,
                    writing_id=wid,
                    payload={
                        "client_request_id": "v3pg-r9-reorder",
                        "expected_version": 2,
                        "parent_version_id": v2["version"]["id"],
                        "paragraphs": [
                            {
                                "paragraph_id": p["paragraph_id"],
                                "role": p["role"],
                                "text": p["text"],
                            }
                            for p in reordered
                        ],
                    },
                )
                assert reorder.status_code == 201, reorder.body
                v3 = await writing_svc.get_version(
                    db, user_id=user_id, writing_id=wid, version=3
                )
                assert _pid_map(v3) == mapping_v1
                assert all("lineage_status" in link for link in v3["source_links"])
        finally:
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 并发 delete vs save
# ---------------------------------------------------------------------------


def test_pg_r7_concurrent_delete_and_save_serialized(isolated_db):
    async def _run():
        engine = await _prepare_schema_async(isolated_db)
        SM = async_sessionmaker(engine, expire_on_commit=False)
        try:
            user_id, note_id, wid, latest, paragraphs = await _create_writing_for_note(
                SM, "v3pg-conc"
            )

            async def _delete():
                async with SM() as db:
                    return await notes_service.delete_note(
                        db,
                        user_id=user_id,
                        note_id=note_id,
                        payload={
                            "client_request_id": "v3pg-conc-del",
                            "permanent": True,
                            "expected_version": 1,
                        },
                    )

            async def _save():
                async with SM() as db:
                    try:
                        return await writing_svc.save_version(
                            db,
                            user_id=user_id,
                            writing_id=wid,
                            payload={
                                "client_request_id": "v3pg-conc-save",
                                "expected_version": int(latest["version"]),
                                "parent_version_id": latest["id"],
                                "paragraphs": paragraphs,
                            },
                        )
                    except writing_svc.PersonalWritingError as exc:
                        return exc

            delete_result, save_result = await asyncio.gather(_delete(), _save())
            assert delete_result.status_code == 200, delete_result.body
            if isinstance(save_result, writing_svc.PersonalWritingError):
                assert save_result.status_code == 409
            else:
                assert save_result.status_code in (201, 409)

            async with SM() as db:
                state = (
                    await db.execute(
                        text("SELECT delete_state FROM personal_notes WHERE id=:id"),
                        {"id": note_id},
                    )
                ).scalar_one()
                assert state == "deleted"
                exported, _, _ = await writing_svc.export_writing(
                    db, user_id=user_id, writing_id=wid, fmt="json"
                )
                assert "PG 合成素材正文段落" not in exported
        finally:
            await engine.dispose()

    asyncio.run(_run())
