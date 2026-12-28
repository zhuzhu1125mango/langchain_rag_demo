"""P1-00 个人随笔合成夹具结构校验（不连数据库、不调用模型/向量）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "personal_assistant"
PA_CASES = ("pa01", "pa02", "pa03", "pa04", "pa05", "pa06")


def _load(name: str) -> dict:
    path = FIXTURE_DIR / name
    assert path.exists(), f"缺少夹具：{name}"
    return json.loads(path.read_text(encoding="utf-8"))


def test_all_fixtures_are_marked_synthetic_and_versioned():
    names = ["users.json", "notes.json"] + [f"{case}.json" for case in PA_CASES]
    for name in names:
        payload = _load(name)
        assert payload["synthetic"] is True, name
        assert payload["fixture_version"] == "personal-notes-v1", name


def test_two_fictional_users_and_isolated_note_spaces():
    users = _load("users.json")["users"]
    assert [user["id"] for user in users] == ["user-a", "user-b"]
    assert all(user["synthetic"] is True for user in users)
    assert users[0]["timezone"] == "Asia/Shanghai"
    assert users[1]["timezone"] == "America/Los_Angeles"

    notes = _load("notes.json")["notes"]
    ids = [note["id"] for note in notes]
    assert len(ids) == len(set(ids))
    project_notes = [note for note in notes if note["space_key"] == "project"]
    assert [note["id"] for note in project_notes] == ["project-only-001"]
    assert project_notes[0]["project_id"] == "proj-demo"
    assert all(note["space_key"] in ("personal", "project") for note in notes)
    assert all(note["media"] == [] for note in notes)
    assert any(note["delete_state"] == "pending_cleanup" for note in notes)
    for note in notes:
        versions = [rev["version"] for rev in note["revisions"]]
        assert versions == list(range(1, note["current_version"] + 1)), note["id"]
        for rev in note["revisions"]:
            assert rev["body"] and rev["event_time"] and rev["timezone"]
            assert rev["client_request_id"]


def _note_map() -> dict:
    return {note["id"]: note for note in _load("notes.json")["notes"]}


def test_pa01_offline_and_idempotent_save_fixture():
    pa = _load("pa01.json")
    pos = pa["positive"]
    assert pos["environment"]["model_offline"] is True
    assert pos["environment"]["vector_offline"] is True
    assert pos["expected"]["saved_note_count"] == 1
    assert pos["expected"]["model_called"] is False
    assert pos["expected"]["vector_called"] is False
    assert pos["expected"]["source_versions"] == {"note-pa01-001": 1}
    assert pa["negative"]["expected"]["http_status"] == 409
    assert pa["negative"]["expected"]["saved_note_count"] == 1
    assert pa["negative"]["expected"]["preserved_source_versions"] == {"note-pa01-001": 1}


def test_pa02_account_switch_isolation_fixture():
    pa = _load("pa02.json")
    notes = _note_map()
    pos = pa["positive"]
    assert pos["expected"]["visible_user_ids"] == ["user-b"]
    for source_id in pos["expected"]["visible_source_ids"]:
        assert notes[source_id]["user_id"] == "user-b"
    for source_id in pos["expected"]["excluded_source_ids"]:
        if source_id in notes:
            assert notes[source_id]["user_id"] != "user-b" or notes[source_id]["space_key"] != "personal"
    assert pos["expected"]["late_response_dropped"] is True
    assert pa["negative"]["expected"]["leaked_source_ids"] == []
    assert pa["negative"]["expected"]["late_response_dropped"] is True


def test_pa03_timezone_and_backfill_fixture():
    pa = _load("pa03.json")
    pos = pa["positive"]
    notes = _note_map()
    assert notes["note-backfill-001"]["created_at"].startswith("2026-12-28")
    assert notes["note-backfill-001"]["event_time"].startswith("2026-12-27")
    assert notes["note-backfill-001"]["revisions"][0]["event_time"].startswith("2026-12-27")
    queries = {query["tz"]: query for query in pos["queries"]}
    assert queries["Asia/Shanghai"]["expected_source_ids"] == [
        "note-sun-001",
        "note-backfill-001",
    ]
    assert queries["America/Los_Angeles"]["expected_source_ids"] == [
        "note-sun-001",
        "note-backfill-001",
        "note-tz-001",
    ]
    assert queries["UTC"]["expected_source_ids"] == [
        "note-sun-001",
        "note-backfill-001",
        "note-tz-001",
    ]
    assert pos["expected"]["event_time_controls_bucket"] is True
    assert pos["expected"]["created_at_does_not_move_backfill"] is True
    assert pa["negative"]["expected"]["wrong_bucket_source_ids"] == ["note-backfill-001"]


def test_pa04_revoke_before_and_delete_during_generation_fixture():
    pa = _load("pa04.json")
    pos = pa["positive"]
    assert pos["expected"]["sent_source_ids"] == ["note-sun-001@1"]
    assert pos["expected"]["excluded_source_ids"] == ["note-backfill-001@1"]
    assert pos["expected"]["batch_status"] == "invalidated"
    assert pos["expected"]["saved_as_valid_draft"] is False
    assert pos["expected"]["article_version_created"] is False
    assert pos["expected"]["deleted_source_state"] == "pending_cleanup"
    assert pos["fixed_source_versions"] == {"note-sun-001": 1, "note-backfill-001": 1}


def test_pa05_intent_history_and_current_decision_fixture():
    pa = _load("pa05.json")
    pos = pa["positive"]
    notes = _note_map()
    career = notes["note-career-001"]
    assert career["current_version"] == 2
    assert "想辞职" in career["revisions"][0]["body"]
    assert "决定继续工作" in career["revisions"][1]["body"]
    assert pos["expected"]["current_source"]["version"] == 2
    assert pos["expected"]["historical_source"]["version"] == 1
    assert pos["expected"]["current_source"]["role"] == "current_decision"
    assert pos["expected"]["historical_source"]["role"] == "historical_intent"
    assert pos["expected"]["source_locatable"] is True
    assert pos["fixed_source_versions"] == {"note-career-001": 2}
    assert pa["negative"]["expected"]["status"] == "rejected"


def test_pa06_space_isolation_and_grant_expiry_fixture():
    pa = _load("pa06.json")
    pos = pa["positive"]
    notes = _note_map()
    assert notes["note-secret-001"]["space_key"] == "personal"
    assert notes["project-only-001"]["space_key"] == "project"
    assert pos["queries"]["personal_default"]["expected_source_ids"] == ["note-secret-001"]
    assert pos["queries"]["project_default"]["expected_source_ids"] == ["project-only-001"]
    grants = {grant["grant_id"]: grant for grant in pos["grants"]}
    assert grants["grant-pa06-active"]["expires_at"] == "2026-12-28T00:00:00+00:00"
    authorized = {item["grant_id"]: item for item in pos["authorized_queries"]}
    assert authorized["grant-pa06-active"]["expected_source_ids"] == ["project-only-001"]
    assert authorized["grant-pa06-expired"]["expected_source_ids"] == []
    assert pos["expected"]["default_isolation"] is True
    assert pos["expected"]["expired_grant_reusable"] is False
    assert pa["negative"]["expected"]["expired_grant_expected_source_ids"] == []


@pytest.mark.parametrize("case", PA_CASES)
def test_each_pa_case_has_positive_and_negative_with_fixed_versions(case: str):
    payload = _load(f"{case}.json")
    assert payload["case"].upper() == case.upper()
    for side in ("positive", "negative"):
        block = payload[side]
        assert block["scenario"]
        assert block["forbidden"]
        assert block.get("fixed_source_ids")
        assert "expected" in block
    assert payload["positive"].get("fixed_source_ids")


def test_pa01_save_race_acceptance_counterexample():
    pa = _load("pa01.json")
    cases = {item["id"]: item for item in pa["acceptance_counterexamples"]}
    case = cases["save-race-during-request"]
    assert case["frozen_snapshot"]["client_request_id"] != case["edit_during_save"]["client_request_id"]
    expected = case["expected"]
    assert expected["saved_note_count"] == 1
    assert expected["saved_note_body"] == case["frozen_snapshot"]["body"]
    assert expected["current_editor_body"] == case["edit_during_save"]["body"]
    assert expected["current_state"] == "unsaved"
    assert expected["current_request_id"] == case["edit_during_save"]["client_request_id"]
    assert expected["old_response_marks_latest_saved"] is False
    assert expected["next_click_replays_old_request"] is False
    assert any("第二稿" in text for text in case["forbidden"])


def test_pa02_account_switch_material_mobile_acceptance_counterexample():
    pa = _load("pa02.json")
    cases = {item["id"]: item for item in pa["acceptance_counterexamples"]}
    case = cases["account-switch-material-mobile"]
    notes = _note_map()
    expected = case["expected"]
    assert expected["material_visible_user_ids"] == ["user-b"]
    for source_id in expected["material_visible_source_ids"]:
        assert notes[source_id]["user_id"] == "user-b"
    assert expected["material_preselected_count"] == 0
    assert expected["material_preview_sources"] == []
    assert expected["material_snapshot"] is None
    assert expected["mobile_body"] == ""
    assert expected["mobile_draft_user_id"] == "user-b"
    assert expected["mobile_pending_save_dropped"] is True
    assert expected["pending_cleanup_body_visible"] is False
    assert expected["pending_cleanup_title_visible"] is False
    assert expected["pending_cleanup_tags_visible"] is False
    assert any("待清理" in text and "正文" in text for text in case["forbidden"])


def test_personal_notes_contract_covers_identity_delete_idempotency_and_failure_rules():
    doc = (
        Path(__file__).resolve().parents[2] / "docs" / "design" / "personal-notes.md"
    ).read_text(encoding="utf-8")
    required_phrases = [
        "独立、有效的个人账号身份",
        "`default` 匿名身份",
        "`api_key_user`",
        "用户独立 API Key 首版",
        "管理员不默认拥有读取其他用户私人笔记的权限",
        "允许清除该笔记的全部敏感字段",
        "静态路由 `GET /export` 必须先于动态 `GET /{note_id}` 注册",
        "无数据时返回 200 + 空导出结构",
        "所有写请求（POST / PATCH / DELETE）都必须带 `client_request_id`",
        "幂等键覆盖操作、目标与完整请求摘要",
        "operation",
        "target_id",
        "pending_cleanup",
        "只允许无正文状态",
        "model_unavailable",
        "network_offline",
        "不得进入模型调用、向量检索",
    ]
    for phrase in required_phrases:
        assert phrase in doc, phrase
