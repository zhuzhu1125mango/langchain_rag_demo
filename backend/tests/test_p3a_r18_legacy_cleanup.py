"""R18 legacy 旧数据兼容回归（SQLite）。

固化 review-f48e4ec/addendum 第四节的旧数据路径：

- 旧版本把来源笔记标题写入自动草稿 ``content_json.title`` 与 heading；
- 整版采纳该草稿后，来源派生标题被写入 ``personal_writings.title`` 和人工 final；
- 永久删除唯一来源笔记后，作品详情/历史摘要/版本/批次/导出文件名与正文/整账号
  分区均不得继续命中来源标记；
- 清理失败时读路径先遮蔽，恢复后用新 session 重试并从 DB 字段核实。

全部数据均为合成数据，无真实用户或私人内容。
"""

from __future__ import annotations

import asyncio
import json

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.models.personal_memory import PersonalSourceLink
from src.models.personal_writing import (
    PersonalWriting,
    PersonalWritingGenerationBatch,
    PersonalWritingVersion,
)
from src.services import account_service
from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_notes_service as notes_svc
from src.services import personal_writing_service as writing_svc
from test_p3a_b2b01_generation_batches import _enable_settings, _gen_payload
from test_p3a_writing import (
    _client,
    _confirm,
    _create_writing,
    _note,
    _snapshot,
    env,  # noqa: F401
)

LEGACY_NOTE_TITLE = "R18_LEGACY_NOTE_94823"
LEGACY_NOTE_BODY = "R18_LEGACY_BODY_94824"
LEGACY_ORIG_TITLE = "R18_LEGACY_ORIG_WORK_94825"
LEGACY_AUTO_TITLE = f"素材：{LEGACY_NOTE_TITLE}"
LEGACY_OTHER_TITLE = "R18_LEGACY_OTHER_WORK_94826"


@pytest.fixture(autouse=True)
def _reset_globals():
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)
    yield
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)


def _setup_legacy(env, req_prefix: str, *, work_title: str = LEGACY_ORIG_TITLE):
    client, _ = _client(env, env["user_a"])
    nid = _note(
        env,
        env["user_a"],
        f"{req_prefix}-note",
        title=LEGACY_NOTE_TITLE,
        body=f"第一段包含 {LEGACY_NOTE_BODY} 的合成素材。\n\n第二段用于核对。",
    )
    snap = _snapshot(client, [nid], f"{req_prefix}-snap")
    created = _create_writing(
        client, snap["snapshot"]["id"], f"{req_prefix}-w", title=work_title
    )
    wid = created["writing"]["id"]
    outline = created["version"]
    conf = _confirm(client, wid, outline["version"], f"{req_prefix}-conf")
    assert conf.status_code == 201, conf.text
    return client, nid, snap, wid, outline


def _generate_and_inject_legacy(env, client, snap, outline, wid, req_id: str):
    _enable_settings()
    r = client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id=req_id),
    )
    assert r.status_code == 201, r.text
    body = r.json()
    batch_id = body["batch"]["id"]
    draft_num = body["versions_summary"][0]["version"]

    session = env["session"]
    for row in session.query(PersonalWritingVersion).filter_by(writing_id=wid):
        data = dict(row.content_json or {})
        data["paragraphs"] = [
            dict(p, text=LEGACY_AUTO_TITLE) if p.get("role") == "heading" else dict(p)
            for p in data.get("paragraphs", [])
        ]
        if row.kind == "draft":
            data["title"] = LEGACY_AUTO_TITLE
        row.content_json = data
        row.content_sha256 = writing_svc.content_sha256(
            data.get("title"), data.get("paragraphs", [])
        )
    session.commit()
    session.expire_all()

    draft = session.query(PersonalWritingVersion).filter_by(
        writing_id=wid, version=draft_num
    ).one()
    save = client.post(
        f"/api/personal/writings/{wid}/versions",
        json={
            "client_request_id": f"{req_id}-adopt",
            "expected_version": body["versions_summary"][-1]["version"],
            "title": LEGACY_AUTO_TITLE,
            "parent_version_id": draft.id,
            "paragraphs": [
                {k: p[k] for k in ("paragraph_id", "role", "text")}
                for p in draft.content_json["paragraphs"]
            ],
        },
    )
    assert save.status_code == 201, save.text
    final_num = save.json()["version"]["version"]
    return batch_id, draft_num, final_num


def _delete_note(env, nid, req_id: str):
    deleted = asyncio.run(
        notes_svc.delete_note(
            env["db"],
            user_id=env["user_a"],
            note_id=nid,
            payload={
                "client_request_id": req_id,
                "expected_version": 1,
                "permanent": True,
            },
        )
    )
    assert deleted.status_code == 200, deleted.text
    env["session"].expire_all()
    return deleted


def _account_blob(env, user_id=None):
    account = asyncio.run(
        account_service.export_user_data(env["db"], user_id or env["user_a"])
    )
    return json.dumps(account.get("personal_writings"), ensure_ascii=False, default=str)


def _assert_no_marker_in_http(env, client, wid, batch_id, nums):
    root = client.get(f"/api/personal/writings/{wid}")
    assert root.status_code == 200, root.text
    assert LEGACY_NOTE_TITLE not in root.text
    assert LEGACY_AUTO_TITLE not in root.text
    summary_titles = [v.get("title") for v in root.json()["versions_summary"]]
    assert all(LEGACY_NOTE_TITLE not in (t or "") for t in summary_titles)

    for num in nums:
        detail = client.get(f"/api/personal/writings/{wid}/versions/{num}")
        assert detail.status_code == 200, detail.text
        assert LEGACY_NOTE_TITLE not in detail.text
        assert LEGACY_AUTO_TITLE not in detail.text

        md = client.get(
            f"/api/personal/writings/{wid}/export?format=markdown&version={num}"
        )
        assert md.status_code == 200
        assert LEGACY_NOTE_TITLE not in md.text
        assert LEGACY_AUTO_TITLE not in md.text
        assert LEGACY_NOTE_TITLE not in md.headers.get("content-disposition", "")

        js = client.get(
            f"/api/personal/writings/{wid}/export?format=json&version={num}"
        )
        assert js.status_code == 200
        assert LEGACY_NOTE_TITLE not in js.text
        assert LEGACY_AUTO_TITLE not in js.text
        assert LEGACY_NOTE_TITLE not in js.headers.get("content-disposition", "")

    poll = client.get(f"/api/personal/writings/{wid}/generation-batches/{batch_id}")
    assert poll.status_code == 200
    assert LEGACY_NOTE_TITLE not in poll.text
    assert LEGACY_AUTO_TITLE not in poll.text

    assert LEGACY_NOTE_TITLE not in _account_blob(env)
    assert LEGACY_AUTO_TITLE not in _account_blob(env)


def test_r18_legacy_whole_adoption_cleaned_all_outputs_and_db(env):
    client, nid, snap, wid, outline = _setup_legacy(env, "r18leg")
    batch_id, draft_num, final_num = _generate_and_inject_legacy(
        env, client, snap, outline, wid, "r18leg-gen"
    )

    # 删除前确认旧数据确实把派生标题写进作品表与 final。
    pre = env["session"].query(PersonalWriting).filter_by(id=wid).one()
    assert pre.title == LEGACY_AUTO_TITLE

    _delete_note(env, nid, "r18leg-del")
    root = client.get(f"/api/personal/writings/{wid}")
    assert root.status_code == 200, root.text
    assert root.json()["writing"]["derived_cleanup_status"] == "cleaned"

    nums = sorted({1, draft_num, final_num})
    _assert_no_marker_in_http(env, client, wid, batch_id, nums)

    env["session"].expire_all()
    writing = env["session"].query(PersonalWriting).filter_by(id=wid).one()
    assert writing.derived_cleanup_status == "cleaned"
    assert writing.title == LEGACY_ORIG_TITLE
    assert LEGACY_NOTE_TITLE not in (writing.title or "")
    assert (writing.derived_cleanup_detail or {}).get("verified") is True

    versions = env["session"].query(PersonalWritingVersion).filter_by(writing_id=wid).all()
    assert len(versions) >= 3
    for version in versions:
        raw = json.dumps(version.content_json, ensure_ascii=False, default=str)
        assert LEGACY_NOTE_TITLE not in raw
        assert LEGACY_AUTO_TITLE not in raw
        if version.kind in {"draft", "final"}:
            assert version.content_json["title"] == LEGACY_ORIG_TITLE

    batch = env["session"].query(PersonalWritingGenerationBatch).filter_by(
        id=batch_id
    ).one()
    assert LEGACY_NOTE_TITLE not in json.dumps(batch.progress or {}, ensure_ascii=False)
    assert LEGACY_NOTE_TITLE not in (batch.error_message or "")

    links = env["session"].execute(
        select(PersonalSourceLink).where(
            PersonalSourceLink.target_type == "writing_version",
            PersonalSourceLink.target_id.in_([v.id for v in versions]),
        )
    ).scalars().all()
    assert links == []

    # 跨账号不可读，B 账号导出不含该作品。
    other_client, _ = _client(env, env["user_b"])
    assert other_client.get(f"/api/personal/writings/{wid}").status_code == 404
    assert LEGACY_NOTE_TITLE not in _account_blob(env, env["user_b"])


def test_r18_legacy_cleanup_failure_masks_then_retry_new_session_verifies(env, monkeypatch):
    client, nid, snap, wid, outline = _setup_legacy(env, "r18legretry")
    batch_id, draft_num, final_num = _generate_and_inject_legacy(
        env, client, snap, outline, wid, "r18legretry-gen"
    )

    calls = {"n": 0}
    original_verify = writing_svc._verify_purge_clean

    async def _flaky_verify(db, versions, batches, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return ["writing:title_source_residual"]
        return await original_verify(db, versions, batches, **kwargs)

    monkeypatch.setattr(writing_svc, "_verify_purge_clean", _flaky_verify)
    _delete_note(env, nid, "r18legretry-del")

    writing = env["session"].query(PersonalWriting).filter_by(id=wid).one()
    assert writing.derived_cleanup_status == "failed"
    assert writing.derived_cleanup_last_error

    # 失败状态下读路径仍遮蔽作品表标题、摘要、版本、批次、导出与账号分区。
    _assert_no_marker_in_http(
        env, client, wid, batch_id, sorted({1, draft_num, final_num})
    )

    monkeypatch.setattr(writing_svc, "_verify_purge_clean", original_verify)
    env["session"].expire_all()
    fresh_session = Session(env["engine"])
    try:
        fresh_client, _ = _client(env, env["user_a"], session=fresh_session)
        root = fresh_client.get(f"/api/personal/writings/{wid}")
        assert root.status_code == 200
        assert root.json()["writing"]["derived_cleanup_status"] == "cleaned"
        _assert_no_marker_in_http(
            env, fresh_client, wid, batch_id, sorted({1, draft_num, final_num})
        )
    finally:
        fresh_session.close()

    env["session"].expire_all()
    writing = env["session"].query(PersonalWriting).filter_by(id=wid).one()
    assert writing.derived_cleanup_status == "cleaned"
    assert writing.title == LEGACY_ORIG_TITLE
    for version in env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid
    ):
        assert LEGACY_NOTE_TITLE not in json.dumps(
            version.content_json, ensure_ascii=False, default=str
        )


def test_r18_legacy_independent_rename_not_treated_as_source_title(env):
    client, nid, snap, wid, outline = _setup_legacy(
        env, "r18legrename", work_title=LEGACY_OTHER_TITLE
    )
    _batch_id, draft_num, final_num = _generate_and_inject_legacy(
        env, client, snap, outline, wid, "r18legrename-gen"
    )

    final_row = env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, version=final_num
    ).one()
    user_title = "R18_USER_INDEPENDENT_RENAME_7788"
    renamed = client.post(
        f"/api/personal/writings/{wid}/versions",
        json={
            "client_request_id": "r18legrename-save",
            "expected_version": final_num,
            "title": user_title,
            "parent_version_id": final_row.id,
            "paragraphs": [
                {k: p[k] for k in ("paragraph_id", "role", "text")}
                for p in final_row.content_json["paragraphs"]
            ],
        },
    )
    assert renamed.status_code == 201, renamed.text
    rename_num = renamed.json()["version"]["version"]

    _delete_note(env, nid, "r18legrename-del")
    root = client.get(f"/api/personal/writings/{wid}")
    assert root.status_code == 200, root.text
    # 主动改名不命中来源谱系，作品表标题必须保留；正文仍按失效来源读遮蔽。
    assert root.json()["writing"]["title"] == user_title
    assert user_title in root.text
    assert LEGACY_NOTE_TITLE not in root.text

    env["session"].expire_all()
    writing = env["session"].query(PersonalWriting).filter_by(id=wid).one()
    assert writing.title == user_title
    assert writing.derived_cleanup_status in {"pending_decision", "cleaned", "failed"}

    detail = client.get(f"/api/personal/writings/{wid}/versions/{rename_num}")
    assert detail.status_code == 200
    assert LEGACY_NOTE_TITLE not in detail.text
    assert user_title in detail.text


def test_r18_legacy_explicit_keep_independent_preserves_user_title(env):
    client, nid, snap, wid, outline = _setup_legacy(
        env, "r18legkeep", work_title=LEGACY_OTHER_TITLE
    )
    _batch_id, _draft_num, final_num = _generate_and_inject_legacy(
        env, client, snap, outline, wid, "r18legkeep-gen"
    )

    writing = env["session"].query(PersonalWriting).filter_by(id=wid).one()
    writing.title = "R18_KEEP_INDEPENDENT_TITLE_7789"
    writing.preservation_decision = "keep_independent"
    writing.derived_cleanup_status = "preserved"
    env["session"].commit()

    _delete_note(env, nid, "r18legkeep-del")
    root = client.get(f"/api/personal/writings/{wid}")
    assert root.status_code == 200
    assert root.json()["writing"]["preservation_decision"] == "keep_independent"
    assert root.json()["writing"]["title"] == "R18_KEEP_INDEPENDENT_TITLE_7789"

    # 显式保留是用户决策：读出口保留独立标题；来源正文是否保留由既有保留警示规则负责。
    assert "R18_KEEP_INDEPENDENT_TITLE_7789" in root.text
    md = client.get(
        f"/api/personal/writings/{wid}/export?format=markdown&version={final_num}"
    )
    assert md.status_code == 200
    assert "R18_KEEP_INDEPENDENT_TITLE_7789" in md.text
