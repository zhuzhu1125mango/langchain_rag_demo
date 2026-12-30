"""R1/R2 PostgreSQL 隔离验证（仅临时独占库 p1_isolated_*，不连试用库）。

覆盖：
- R1 漏传/显式 parent_version_id 两组：恢复旧稿后 provenance 正确，删笔记后
  新会话导出（JSON/MD/指定版本）无唯一标记；B 账号 404；
- R2 真实 PG 触发器注入 content_json 更新失败：外层删除提交、笔记 deleted、
  快照失效、写作 failed（错误字段无 SQL/正文），删触发器后新会话重试清零。
"""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.models import User
from src.services import personal_notes_service as notes_service
from src.services import personal_writing_service as writing_svc
from tests.test_p3a_writing_postgres import (
    _new_user_and_note,
    _prepare_schema_async,
    isolated_db,  # noqa: F401  # 复用独占库夹具
)


async def _create_restored_writing(SessionMaker, req: str, *, explicit_parent: bool):
    user_id, snap_payload = await _new_user_and_note(SessionMaker, req)
    note_id = snap_payload["selection"]["include_note_ids"][0]
    async with SessionMaker() as db:
        from src.services import personal_memory_service as mem_svc

        snap = await mem_svc.create_snapshot(db, user_id=user_id, payload=snap_payload)
        sid = snap.body["snapshot"]["id"]
        created = await writing_svc.create_writing(
            db,
            user_id=user_id,
            payload={"client_request_id": f"{req}-create", "snapshot_id": sid},
        )
        assert created.status_code == 201
        wid = created.body["writing"]["id"]
        v1 = created.body["version"]
        paragraphs = [
            {k: p[k] for k in ("paragraph_id", "role", "text") if k in p}
            for p in v1["paragraphs"]
        ]
        marker_index = next(
            i for i, p in enumerate(paragraphs) if "PG 合成素材正文段落" in p.get("text", "")
        )
        edited = [dict(p) for p in paragraphs]
        edited[marker_index]["text"] = "PG edited synthetic rewrite"
        v2 = await writing_svc.save_outline(
            db,
            user_id=user_id,
            writing_id=wid,
            payload={
                "client_request_id": f"{req}-outline",
                "expected_version": 1,
                "paragraphs": edited,
            },
        )
        assert v2.status_code == 201
        v2_id = v2.body["version"]["id"]
        restore_payload = {
            "client_request_id": f"{req}-restore",
            "expected_version": 2,
            "paragraphs": paragraphs,
            "title": "PG 恢复稿",
        }
        if explicit_parent:
            restore_payload["parent_version_id"] = v1["id"]
        v3 = await writing_svc.save_version(
            db, user_id=user_id, writing_id=wid, payload=restore_payload
        )
        assert v3.status_code == 201, v3.body
        v3_body = v3.body["version"]
        assert v3_body["paragraphs"][marker_index]["provenance"] == "auto_excerpt"
        if explicit_parent:
            assert v3_body["parent_version_id"] == v1["id"]
        else:
            assert v3_body["parent_version_id"] == v2_id
    return user_id, note_id, wid, marker_index


def test_pg_r1_missing_and_explicit_parent_redaction(isolated_db):
    async def _run():
        engine = await _prepare_schema_async(isolated_db)
        SessionMaker = async_sessionmaker(engine, expire_on_commit=False)
        try:
            for case, explicit in (("missing", False), ("correct", True)):
                user_id, note_id, wid, marker_index = await _create_restored_writing(
                    SessionMaker, f"r1-{case}", explicit_parent=explicit
                )
                async with SessionMaker() as db:
                    deleted = await notes_service.delete_note(
                        db,
                        user_id=user_id,
                        note_id=note_id,
                        payload={
                            "client_request_id": f"del-{case}",
                            "permanent": True,
                            "expected_version": 1,
                        },
                    )
                    assert deleted.status_code == 200, deleted.body

                # 新会话读回 + 导出。
                async with SessionMaker() as db:
                    state = (
                        await db.execute(
                            text(
                                "SELECT delete_state FROM personal_notes WHERE id=:id"
                            ),
                            {"id": note_id},
                        )
                    ).scalar_one()
                    assert state == "deleted"
                    status = (
                        await db.execute(
                            text(
                                "SELECT derived_cleanup_status FROM personal_writings WHERE id=:w"
                            ),
                            {"w": wid},
                        )
                    ).scalar_one()
                    assert status in {"pending_decision", "cleaned"}

                    exported, _, _ = await writing_svc.export_writing(
                        db, user_id=user_id, writing_id=wid, fmt="json"
                    )
                    assert "PG 合成素材正文段落" not in exported
                    for version in (1, 2, 3):
                        md, _, _ = await writing_svc.export_writing(
                            db, user_id=user_id, writing_id=wid, fmt="markdown", version=version
                        )
                        assert "PG 合成素材正文段落" not in md

                    # B 账号隔离。
                    other_id = str(uuid.uuid4())
                    db.add(User(id=uuid.UUID(other_id), username=f"r1b-{case}", password_hash="x"))
                    await db.commit()
                    with pytest.raises(writing_svc.PersonalWritingError) as exc:
                        await writing_svc.get_writing_detail(
                            db, user_id=other_id, writing_id=wid
                        )
                    assert exc.value.status_code == 404
        finally:
            await engine.dispose()

    asyncio.run(_run())


def test_pg_r2_failure_savepoint_commit_and_retry(isolated_db):
    async def _run():
        engine = await _prepare_schema_async(isolated_db)
        SessionMaker = async_sessionmaker(engine, expire_on_commit=False)
        try:
            user_id, snap_payload = await _new_user_and_note(SessionMaker, "r2pg")
            note_id = snap_payload["selection"]["include_note_ids"][0]
            async with SessionMaker() as db:
                from src.services import personal_memory_service as mem_svc

                snap = await mem_svc.create_snapshot(db, user_id=user_id, payload=snap_payload)
                sid = snap.body["snapshot"]["id"]
                created = await writing_svc.create_writing(
                    db,
                    user_id=user_id,
                    payload={"client_request_id": "r2pg-create", "snapshot_id": sid},
                )
                wid = created.body["writing"]["id"]

                await db.execute(
                    text(
                        """
                        CREATE FUNCTION p1_r1r2_fail() RETURNS trigger
                        LANGUAGE plpgsql AS $$
                        BEGIN RAISE EXCEPTION 'synthetic cleanup failure'; END;
                        $$
                        """
                    )
                )
                await db.execute(
                    text(
                        """
                        CREATE TRIGGER p1_r1r2_fail BEFORE UPDATE OF content_json
                        ON personal_writing_versions
                        FOR EACH ROW EXECUTE FUNCTION p1_r1r2_fail()
                        """
                    )
                )
                await db.commit()

                deleted = await notes_service.delete_note(
                    db,
                    user_id=user_id,
                    note_id=note_id,
                    payload={
                        "client_request_id": "r2pg-del",
                        "permanent": True,
                        "expected_version": 1,
                    },
                )
                assert deleted.status_code == 200
                assert deleted.body["derived_cleanup"]["all_derived_cleanup_complete"] is False

            # 全新 session/engine 连接模拟重启。
            async with SessionMaker() as db:
                note_state = (
                    await db.execute(
                        text("SELECT delete_state, current_revision FROM personal_notes WHERE id=:id"),
                        {"id": note_id},
                    )
                ).one()
                assert note_state == ("deleted", 0)
                status, attempts, last_error, detail = (
                    await db.execute(
                        text(
                            "SELECT derived_cleanup_status, derived_cleanup_attempts, "
                            "derived_cleanup_last_error, derived_cleanup_detail "
                            "FROM personal_writings WHERE id=:w"
                        ),
                        {"w": wid},
                    )
                ).one()
                assert status == "failed"
                assert attempts >= 1
                assert last_error == "derived_cleanup_write_failed"
                if isinstance(detail, str):
                    detail = json.loads(detail)
                assert detail["last_error"]["error_type"]
                assert "synthetic cleanup failure" not in json.dumps(detail, ensure_ascii=False)

                exported, _, _ = await writing_svc.export_writing(
                    db, user_id=user_id, writing_id=wid, fmt="json"
                )
                assert "PG 合成素材正文段落" not in exported

                # 故障消除后重试清零。
                await db.execute(text("DROP TRIGGER p1_r1r2_fail ON personal_writing_versions"))
                await db.execute(text("DROP FUNCTION p1_r1r2_fail()"))
                await db.commit()
                retry = await writing_svc.retry_derived_cleanup(
                    db, user_id=user_id, writing_id=wid
                )
                assert retry.status_code == 200
                assert retry.body["writing"]["derived_cleanup_status"] == "cleaned"

                final_status = (
                    await db.execute(
                        text("SELECT derived_cleanup_status FROM personal_writings WHERE id=:w"),
                        {"w": wid},
                    )
                ).scalar_one()
                assert final_status == "cleaned"
        finally:
            await engine.dispose()

    asyncio.run(_run())
