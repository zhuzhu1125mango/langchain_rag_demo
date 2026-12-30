"""C1a 附件排序与激活并发边界回归（隔离 SQLite + 假私有存储）。"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.models import PersonalNote, PersonalNoteAttachment
from src.services import personal_attachment_service as att_svc
from src.services import personal_notes_service as notes_svc
from tests import test_p1_04_image_attachments as im


@pytest.fixture()
def env():
    yield from im.env.__wrapped__()


def _upload(client, note_id: str, *, caption: str, request_id: str):
    response = im._upload(
        client,
        note_id,
        im._make_jpeg(30, 20),
        caption=caption,
        request_id=request_id,
    )
    assert response.status_code == 201, response.text
    return response.json()["attachment"]


def _rows(env):
    env["session"].expire_all()
    return {
        row.id: (row.caption, row.sort_order, row.metadata_version, row.status)
        for row in env["session"].scalars(select(PersonalNoteAttachment)).all()
    }


def test_c1a_01_patch_unchanged_caption_move_success_and_versions(env):
    client, _ = im._api(env)
    note_id = im._make_note(env)
    first = _upload(client, note_id, caption="图一", request_id="c1a-up-1")
    second = _upload(client, note_id, caption="图二", request_id="c1a-up-2")
    first_id, second_id = first["id"], second["id"]
    assert first["sort_order"] == 0 and first["metadata_version"] == 1
    assert second["sort_order"] == 1 and second["metadata_version"] == 1

    # 两图时 PATCH 第一张：caption 不变，仅 sort_order 0→1，必须成功而非 no_changes
    moved = client.patch(
        f"/api/personal/attachments/{first_id}",
        json={
            "client_request_id": "c1a-move-1",
            "expected_metadata_version": 1,
            "caption": "图一",
            "sort_order": 1,
        },
    )
    assert moved.status_code == 200, moved.text
    body = moved.json()["attachment"]
    assert body["id"] == first_id
    assert body["caption"] == "图一"
    assert body["sort_order"] == 1
    assert body["metadata_version"] == 2
    rows = _rows(env)
    assert rows[first_id][:3] == ("图一", 1, 2)
    assert rows[second_id][:3] == ("图二", 0, 2)
    listed = client.get(f"/api/personal/notes/{note_id}/attachments").json()["items"]
    assert [item["id"] for item in listed] == [second_id, first_id]

    # 纯移动（无 caption）第二张回到 0 也成功
    moved_back = client.patch(
        f"/api/personal/attachments/{second_id}",
        json={
            "client_request_id": "c1a-move-2",
            "expected_metadata_version": 2,
            "sort_order": 1,
        },
    )
    assert moved_back.status_code == 200, moved_back.text
    assert moved_back.json()["attachment"]["sort_order"] == 1
    assert moved_back.json()["attachment"]["metadata_version"] == 3
    rows = _rows(env)
    assert rows[first_id][:3] == ("图一", 0, 3)
    assert rows[second_id][:3] == ("图二", 1, 3)

    # 真正无变化 -> 400 no_changes，且不得部分改写
    before = _rows(env)
    for payload in (
        {"client_request_id": "c1a-nochange-1", "expected_metadata_version": 3, "caption": "图一", "sort_order": 0},
        {"client_request_id": "c1a-nochange-2", "expected_metadata_version": 3, "caption": "图一"},
        {"client_request_id": "c1a-nochange-3", "expected_metadata_version": 3, "sort_order": 0},
    ):
        unchanged = client.patch(f"/api/personal/attachments/{first_id}", json=payload)
        assert unchanged.status_code == 400, unchanged.text
        assert unchanged.json()["detail"]["code"] == "no_changes"
    assert _rows(env) == before

    # 非法 sort_order 不产生部分更新
    for bad in (-1, 2, True, "1"):
        invalid = client.patch(
            f"/api/personal/attachments/{first_id}",
            json={"client_request_id": f"c1a-bad-{bad}", "expected_metadata_version": 3, "sort_order": bad},
        )
        assert invalid.status_code == 400, invalid.text
        assert invalid.json()["detail"]["code"] == "invalid_sort_order"
    assert _rows(env) == before


def test_c1a_02_patch_commit_failure_rolls_back_no_partial_update(env):
    client, _ = im._api(env)
    note_id = im._make_note(env)
    first = _upload(client, note_id, caption="甲", request_id="c1a-fail-up-1")
    second = _upload(client, note_id, caption="乙", request_id="c1a-fail-up-2")
    before = _rows(env)

    db = env["db"]
    original_commit = db.commit

    async def failing_commit():
        raise RuntimeError("synthetic commit failure")

    db.commit = failing_commit
    try:
        with pytest.raises(RuntimeError):
            asyncio.run(
                att_svc.patch_attachment(
                    db,
                    user_id=env["user_a"],
                    attachment_id=first["id"],
                    payload={
                        "client_request_id": "c1a-fail-patch",
                        "expected_metadata_version": 1,
                        "caption": "不应落库",
                        "sort_order": 1,
                    },
                )
            )
    finally:
        db.commit = original_commit
        env["session"].rollback()
    assert _rows(env) == before
    assert before[first["id"]][:3] == ("甲", 0, 1)
    assert before[second["id"]][:3] == ("乙", 1, 1)


def test_c1a_03_reorder_validation_and_metadata_versions(env):
    client, _ = im._api(env)
    note_id = im._make_note(env)
    ids = [_upload(client, note_id, caption=f"图{index}", request_id=f"c1a-re-{index}")["id"] for index in range(3)]
    before = _rows(env)

    duplicate = client.post(
        f"/api/personal/notes/{note_id}/attachments/reorder",
        json={"client_request_id": "c1a-re-dup", "attachment_ids": [ids[0], ids[0]]},
    )
    assert duplicate.status_code == 400
    missing = client.post(
        f"/api/personal/notes/{note_id}/attachments/reorder",
        json={"client_request_id": "c1a-re-missing", "attachment_ids": [ids[0], ids[1]]},
    )
    assert missing.status_code == 400
    foreign = client.post(
        f"/api/personal/notes/{note_id}/attachments/reorder",
        json={"client_request_id": "c1a-re-foreign", "attachment_ids": [ids[2], ids[0], "missing"]},
    )
    assert foreign.status_code == 404
    assert _rows(env) == before

    response = client.post(
        f"/api/personal/notes/{note_id}/attachments/reorder",
        json={"client_request_id": "c1a-re-ok", "attachment_ids": [ids[2], ids[0], ids[1]]},
    )
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert [item["id"] for item in items] == [ids[2], ids[0], ids[1]]
    rows = _rows(env)
    assert [rows[item][1] for item in ids] == [1, 2, 0]
    assert all(rows[item][2] == 2 for item in ids)


def test_c1a_04_delete_after_last_recheck_before_commit_cannot_activate(env, monkeypatch):
    client, _ = im._api(env)
    note_id = im._make_note(env)
    env["storage"].objects.clear()
    db = env["db"]
    original_commit = db.commit
    commit_calls = {"count": 0}
    delete_result = {"status": None}

    async def hooked_commit():
        commit_calls["count"] += 1
        # 第 1 次提交是 uploading 占位；第 2 次是激活提交：在最后复核之后、提交之前抢先删除随笔
        if commit_calls["count"] == 2:
            with Session(env["session"].get_bind()) as second:
                sibling = im._AsyncFacade(second)
                deletion = await notes_svc.delete_note(
                    sibling,
                    user_id=env["user_a"],
                    note_id=note_id,
                    payload={"client_request_id": "c1a-race-delete", "permanent": True},
                )
                delete_result["status"] = deletion.status_code
        await original_commit()

    db.commit = hooked_commit
    try:
        with pytest.raises(att_svc.AttachmentError) as exc:
            asyncio.run(
                att_svc.upload_attachment(
                    db,
                    user_id=env["user_a"],
                    note_id=note_id,
                    raw=im._make_jpeg(),
                    caption="竞争上传",
                    client_request_id="c1a-race-upload",
                    storage=env["storage"],
                )
            )
        assert exc.value.status_code == 404
    finally:
        db.commit = original_commit
        env["session"].rollback()

    assert delete_result["status"] in (200, 202)
    # 不得复活为 active，且写出的原图/缩略图必须清理为零
    rows = env["session"].scalars(
        select(PersonalNoteAttachment).where(PersonalNoteAttachment.note_id == note_id)
    ).all()
    assert rows
    assert all(row.status in ("pending_cleanup", "deleted") for row in rows)
    assert all(row.status != "active" for row in rows)
    assert env["storage"].objects == {}
    note = env["session"].scalar(select(PersonalNote).where(PersonalNote.id == note_id))
    assert note is not None and note.delete_state in ("pending_cleanup", "deleted")
    # 内容接口立即不可读
    assert client.get(f"/api/personal/attachments/{rows[0].id}/content").status_code == 404


def test_c1a_05_upload_success_still_atomic_and_ordered(env):
    client, _ = im._api(env)
    note_id = im._make_note(env)
    first = client.post(
        f"/api/personal/notes/{note_id}/attachments",
        data={"client_request_id": "c1a-ok-1", "caption": "第一张"},
        files={"file": ("a.jpg", im._make_jpeg(), "image/jpeg")},
    )
    assert first.status_code == 201, first.text
    second = client.post(
        f"/api/personal/notes/{note_id}/attachments",
        data={"client_request_id": "c1a-ok-2", "caption": "第二张"},
        files={"file": ("b.jpg", im._make_jpeg(), "image/jpeg")},
    )
    assert second.status_code == 201, second.text
    assert first.json()["attachment"]["sort_order"] == 0
    assert second.json()["attachment"]["sort_order"] == 1
    assert second.json()["attachment"]["status"] == "active"
    assert len(env["storage"].objects) == 4
    listed = client.get(f"/api/personal/notes/{note_id}/attachments").json()["items"]
    assert [item["id"] for item in listed] == [
        first.json()["attachment"]["id"],
        second.json()["attachment"]["id"],
    ]