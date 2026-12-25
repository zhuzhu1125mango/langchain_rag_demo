"""M2-02a 交接记录核对回归测试（离线；不读取原仓库文档、不启动服务）。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from src.project_assistant.checks.handoff import (
    HandoffCheckError,
    HandoffRecordError,
    build_handoff_checks,
    load_handoff_records,
)
from src.project_assistant.report import build_report, render_markdown
from tests.fixtures.project_assistant.generator import build_fixture_repo

BACKEND_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "project_assistant"
HANDOFF_FIXTURE = FIXTURE_DIR / "handoff_records_v1.json"


def _payload(records, **extra):
    return {"schema_version": 1, "fixture": "fixture-v1", "synthetic": True, "records": records, **extra}


def _record(record_id, topic, statement, observed_at, **extra):
    return {
        "id": record_id,
        "topic": topic,
        "statement": statement,
        "observed_at": observed_at,
        **extra,
    }


def _checks(payload=None, **kwargs):
    source = HANDOFF_FIXTURE if payload is None else payload
    return build_handoff_checks(
        ".",
        {"git": {"head": "4541ff5"}},
        handoff_records=source,
        **kwargs,
    )


def _by_topic(result, topic):
    return next(c for c in result["checks"] if c["topic"] == topic)


def _minimal_snapshot():
    return {
        "schema_version": 1,
        "observed_at": "2026-12-25T12:00:00+08:00",
        "snapshot_id": "snap-test",
        "unstable": False,
        "git": {
            "available": True,
            "head": "4541ff5",
            "head_subject": "fixture head",
            "base": "base000",
            "base_kind": "default_parent",
            "error": None,
            "changes": {
                "committed": [],
                "staged": [],
                "unstaged": [],
                "new_files": [],
            },
        },
        "workspace": {
            "dirty": False,
            "staged_count": 0,
            "unstaged_count": 0,
            "untracked_allowed_count": 0,
        },
        "scope": {
            "root": "fixture",
            "file_count": 0,
            "new_file_count": 0,
            "files": [],
            "new_files": [],
            "excluded_by_default": [],
        },
        "skipped": [],
        "online_checks": [],
        "contents": {},
    }


def test_t12_old_advice_superseded_by_newer_review_cites_both():
    result = _checks()
    assert result["summary"] == {"ok": 1, "issue": 0, "unknown": 0, "skipped": 0}
    assert result["issues"] == [] and result["unknowns"] == []
    check = result["checks"][0]
    assert check["id"] == "HANDOFF-1"
    assert check["topic"] == "BM25 索引"
    assert check["status"] == "ok"
    assert "重建 BM25" in check["facts"]["old_advice"]
    assert check["facts"]["new_adjudication"] == "撤销"
    assert check["facts"]["current_required_action"] == "无需重建"
    assert check["facts"]["cite_both"] is True
    assert check["version"] == {"old_record_date": "2026-11-24", "new_record_date": "2026-12-10"}
    assert check["current"]["id"] == "H-NEW"
    assert check["history"][0]["id"] == "H-OLD"
    assert check["candidates"] == []
    assert "撤销" in check["summary"] and "无需重建" in check["summary"]
    assert "旧建议仍然有效" not in check["summary"]
    locators = {item["locator"] for item in result["evidence"]}
    assert "docs/handoff-old.md#L3" in locators
    assert "docs/handoff-new.md#L3-L4" in locators
    assert check["evidence_ids"] == ["E-HANDOFF-1-1", "E-HANDOFF-1-2"]


def test_unresolved_conflict_keeps_both_without_invented_supersession():
    payload = _payload(
        [
            _record("A", "缓存策略", "应启用语义缓存。", "2026-11-01", evidence="docs/a.md#L1"),
            _record("B", "缓存策略", "不应启用语义缓存。", "2026-12-01", evidence="docs/b.md#L1"),
        ]
    )
    result = _checks(payload)
    check = result["checks"][0]
    assert check["status"] == "unknown"
    assert check["reason"] == "unresolved_conflicting_claims"
    assert check["current"] is None
    assert {item["id"] for item in check["candidates"]} == {"A", "B"}
    assert check["facts"]["current_required_action"] == "unknown"
    assert check["facts"]["cite_both"] is True
    assert "保留双方" in check["summary"] and "维护者" in check["summary"]
    assert "supersedes" in check["next"]
    assert result["summary"]["unknown"] == 1
    assert result["unknowns"][0]["id"] == "HANDOFF-1"


def test_explicit_supersedes_adopted_without_status_and_confirm_keeps_old_action():
    payload = _payload(
        [
            _record("OLD", "发布流程", "应运行完整集成测试。", "2026-11-01"),
            _record("NEW", "发布流程", "确认 2026-11-01 的集成测试要求仍然适用。", "2026-12-01", supersedes="OLD"),
        ]
    )
    check = _by_topic(_checks(payload), "发布流程")
    assert check["status"] == "ok"
    assert check["current"]["id"] == "NEW"
    assert check["facts"]["new_adjudication"] == "确认"
    assert check["facts"]["current_required_action"] == "应运行完整集成测试。"
    assert check["facts"]["cite_both"] is True


def test_supersedes_target_missing_is_unknown():
    payload = _payload(
        [
            _record("NEW", "索引", "撤销旧建议。", "2026-12-01", supersedes="MISSING"),
        ]
    )
    check = _checks(payload)["checks"][0]
    assert check["status"] == "unknown"
    assert check["reason"] == "supersedes_target_missing"
    assert check["current"] is None
    assert len(check["candidates"]) == 1


def test_supersedes_scope_mismatch_keeps_both():
    payload = _payload(
        [
            _record("OLD", "索引", "应重建索引。", "2026-11-01", project="proj-a"),
            _record("NEW", "索引", "撤销旧建议。", "2026-12-01", project="proj-b", supersedes="OLD"),
        ]
    )
    result = _checks(payload)
    assert result["summary"]["unknown"] == 2
    for check in result["checks"]:
        assert check["status"] == "unknown"
        assert check["reason"] == "supersedes_scope_mismatch"
        assert check["current"] is None
        assert len(check["candidates"]) == 1


def test_supersedes_cycle_is_unknown():
    payload = _payload(
        [
            _record("A", "事项", "撤销 B。", "2026-12-01", supersedes="B"),
            _record("B", "事项", "撤销 A。", "2026-12-02", supersedes="A"),
        ]
    )
    check = _checks(payload)["checks"][0]
    assert check["status"] == "unknown"
    assert check["reason"] == "supersedes_cycle"
    assert check["current"] is None
    assert len(check["candidates"]) == 2


def test_projects_isolated_same_topic():
    payload = _payload(
        [
            _record("A1", "索引", "应重建索引。", "2026-11-01", project="proj-a", evidence="docs/a1.md#L1"),
            _record("A2", "索引", "撤销旧建议。", "2026-12-01", project="proj-a", supersedes="A1", evidence="docs/a2.md#L1"),
            _record("B1", "索引", "应关闭索引。", "2026-11-05", project="proj-b"),
            _record("B2", "索引", "应保留索引。", "2026-12-05", project="proj-b"),
        ]
    )
    result = _checks(payload)
    assert result["summary"] == {"ok": 1, "issue": 0, "unknown": 1, "skipped": 0}
    checks = sorted(result["checks"], key=lambda c: c["project"])
    assert [c["project"] for c in checks] == ["proj-a", "proj-b"]
    proj_a, proj_b = checks
    assert proj_a["status"] == "ok" and proj_a["current"]["id"] == "A2"
    assert proj_a["facts"]["current_required_action"] == "无需重建"
    assert proj_b["status"] == "unknown" and proj_b["current"] is None
    assert {c["id"] for c in proj_b["candidates"]} == {"B1", "B2"}
    # 两个项目证据不串用
    a_evidence = {e["record_id"] for e in result["evidence"] if e["project"] == "proj-a"}
    b_evidence = {e["record_id"] for e in result["evidence"] if e["project"] == "proj-b"}
    assert a_evidence == {"A1", "A2"}
    assert b_evidence == {"B1", "B2"}


def test_single_record_ok_and_no_cite_both():
    payload = _payload([_record("ONLY", "配置", "应启用混合检索。", "2026-12-01")])
    check = _checks(payload)["checks"][0]
    assert check["status"] == "ok"
    assert check["current"]["id"] == "ONLY"
    assert check["history"] == []
    assert check["facts"]["old_advice"] is None
    assert check["facts"]["new_adjudication"] is None
    assert check["facts"]["current_required_action"] == "应启用混合检索。"
    assert check["facts"]["cite_both"] is False
    assert check["version"] == {"old_record_date": None, "new_record_date": "2026-12-01"}


def test_multiple_consistent_records_ok():
    payload = _payload(
        [
            _record("R1", "配置", "应启用混合检索。", "2026-11-01"),
            _record("R2", "配置", "应启用混合检索。", "2026-12-01"),
        ]
    )
    check = _checks(payload)["checks"][0]
    assert check["status"] == "ok"
    assert check["current"]["id"] == "R2"
    assert check["history"][0]["id"] == "R1"
    assert check["facts"]["new_adjudication"] == "确认"
    assert check["facts"]["cite_both"] is True
    assert check["facts"]["current_required_action"] == "应启用混合检索。"


def test_superseded_without_replacement_is_unknown():
    payload = _payload(
        [_record("OLD", "配置", "应启用混合检索。", "2026-11-01", status="superseded")]
    )
    check = _checks(payload)["checks"][0]
    assert check["status"] == "unknown"
    assert check["reason"] == "superseded_without_replacement"
    assert check["current"] is None


def test_unrecognized_adjudication_is_unknown():
    payload = _payload(
        [
            _record("OLD", "配置", "应启用混合检索。", "2026-11-01"),
            _record("NEW", "配置", "根据最新观察调整了相关设置。", "2026-12-01", supersedes="OLD"),
        ]
    )
    check = _checks(payload)["checks"][0]
    assert check["status"] == "unknown"
    assert check["reason"] == "adjudication_unrecognized"
    assert check["current"]["id"] == "NEW"
    assert check["facts"]["current_required_action"] == "unknown"


def test_unrelated_claim_present_is_unknown():
    payload = _payload(
        [
            _record("OLD", "索引", "应重建索引。", "2026-11-01"),
            _record("NEW", "索引", "撤销旧建议。", "2026-12-01", supersedes="OLD"),
            _record("OTHER", "索引", "应关闭索引。", "2026-12-02"),
        ]
    )
    check = _checks(payload)["checks"][0]
    assert check["status"] == "unknown"
    assert check["reason"] == "multiple_current_claims"
    assert check["current"] is None
    assert {c["id"] for c in check["candidates"]} == {"OLD", "NEW", "OTHER"}


def test_multiple_terminal_claims_is_unknown():
    payload = _payload(
        [
            _record("A", "索引", "应重建索引。", "2026-11-01"),
            _record("B", "索引", "撤销旧建议。", "2026-12-01", supersedes="A"),
            _record("C", "索引", "应重建索引。", "2026-11-02"),
            _record("D", "索引", "撤销旧建议。", "2026-12-02", supersedes="C"),
        ]
    )
    check = _checks(payload)["checks"][0]
    # B 与 D 说法相同且导出的当前结论一致 -> 取最新 D 为当前，其余历史
    assert check["status"] == "ok"
    assert check["current"]["id"] == "D"
    assert {item["id"] for item in check["history"]} == {"A", "B", "C"}

    payload2 = _payload(
        [
            _record("A", "索引", "应重建索引。", "2026-11-01"),
            _record("B", "索引", "撤销旧建议。", "2026-12-01", supersedes="A"),
            _record("C", "索引", "应关闭索引。", "2026-11-02"),
            _record("D", "索引", "确认关闭索引。", "2026-12-02", supersedes="C"),
        ]
    )
    check2 = _checks(payload2)["checks"][0]
    assert check2["status"] == "unknown"
    assert check2["reason"] == "multiple_current_claims"
    assert {c["id"] for c in check2["candidates"]} == {"A", "B", "C", "D"}


def test_invalid_observed_at_is_unknown():
    payload = _payload(
        [
            _record("OLD", "索引", "应重建索引。", "not-a-date"),
            _record("NEW", "索引", "撤销旧建议。", "2026-12-01", supersedes="OLD"),
        ]
    )
    check = _checks(payload)["checks"][0]
    assert check["status"] == "unknown"
    assert check["reason"] == "record_observed_at_invalid"


def test_empty_records_is_unknown():
    result = _checks(_payload([]))
    check = result["checks"][0]
    assert check["id"] == "HANDOFF-EMPTY"
    assert check["status"] == "unknown"
    assert check["reason"] == "no_handoff_records"
    assert result["summary"]["unknown"] == 1


def test_loader_rejects_bad_inputs_and_drops_unknown_fields(tmp_path):
    trap = tmp_path / "trap.env"
    trap.write_text("SECRET=super-secret-value\n", encoding="utf-8")
    with pytest.raises(HandoffRecordError) as excinfo:
        load_handoff_records(trap)
    assert "super-secret-value" not in str(excinfo.value)

    with pytest.raises(HandoffRecordError):
        load_handoff_records(tmp_path / "missing.json")
    with pytest.raises(HandoffRecordError):
        load_handoff_records({"schema_version": 2, "records": []})
    with pytest.raises(HandoffRecordError):
        load_handoff_records({"schema_version": 1, "records": "not-a-list"})
    with pytest.raises(HandoffRecordError):
        load_handoff_records(_payload([{"topic": "x", "statement": "y"}]))  # 缺 id
    with pytest.raises(HandoffRecordError):
        load_handoff_records(_payload([{"id": "a", "statement": "y"}]))  # 缺 topic
    with pytest.raises(HandoffRecordError):
        load_handoff_records(_payload([{"id": "a", "topic": "x"}]))  # 缺 statement
    with pytest.raises(HandoffRecordError):
        load_handoff_records(
            _payload(
                [
                    _record("A", "x", "s1", "2026-12-01"),
                    _record("A", "y", "s2", "2026-12-02"),
                ]
            )
        )  # id 重复

    with pytest.raises(HandoffCheckError):
        build_handoff_checks(".", handoff_records=None)

    payload = _payload(
        [
            {
                **_record("A", "配置", "应启用混合检索。", "2026-12-01"),
                "api_key": "secret-token-must-not-leak",
                "password": "secret-password-must-not-leak",
            }
        ]
    )
    result = _checks(payload)
    serialized = json.dumps(result, ensure_ascii=False)
    for secret in ("secret-token-must-not-leak", "secret-password-must-not-leak"):
        assert secret not in serialized
    assert "api_key" not in serialized


def test_report_integration_handoff_ok_and_unknown_exit_codes():
    snapshot = _minimal_snapshot()
    ok_checks = _checks()
    report = build_report(
        snapshot,
        {"markdown": [], "python": [], "parse_errors": []},
        run_id="ho-ok",
        handoff_checks=ok_checks,
    )
    assert report["handoff_checks"] is ok_checks
    assert report["exit_code"] == 0
    assert report["status"] == "ok"
    assert report["issues"] == [] and report["evidence_gaps"] == []
    md = render_markdown(report)
    assert "### 4.6 交接记录核对" in md
    assert "H-OLD" in md and "H-NEW" in md
    assert "无需重建" in md and "合成夹具" in md
    assert "当前记录 H-NEW" in md and "历史记录 H-OLD" in md

    conflict = _checks(
        _payload(
            [
                _record("A", "缓存策略", "应启用语义缓存。", "2026-11-01"),
                _record("B", "缓存策略", "不应启用语义缓存。", "2026-12-01"),
            ]
        )
    )
    report_conflict = build_report(
        snapshot,
        {"markdown": [], "python": [], "parse_errors": []},
        run_id="ho-unknown",
        handoff_checks=conflict,
    )
    assert report_conflict["exit_code"] == 3
    assert report_conflict["status"] == "missing_evidence"
    assert any(
        gap["kind"] == "handoff_evidence_gap" and gap["path"] == "handoff:HANDOFF-1"
        for gap in report_conflict["evidence_gaps"]
    )
    md_conflict = render_markdown(report_conflict)
    assert "候选记录（未决）" in md_conflict
    assert "保留双方" in md_conflict


def test_handoff_checks_do_not_spawn_processes_or_use_network(monkeypatch):
    import socket

    def _boom(*args, **kwargs):
        raise AssertionError("handoff checks must not spawn processes or open sockets")

    monkeypatch.setattr(subprocess, "run", _boom)
    monkeypatch.setattr(socket, "socket", _boom)
    result = _checks()
    assert result["summary"]["ok"] == 1
    source = (
        BACKEND_ROOT / "src" / "project_assistant" / "checks" / "handoff.py"
    ).read_text(encoding="utf-8")
    for forbidden in ("import subprocess", "import socket", "import requests", "docker"):
        assert forbidden not in source


def test_cli_accepts_handoff_records(tmp_path):
    meta = build_fixture_repo(tmp_path / "repo")
    repo = Path(meta["root"])
    out_root = tmp_path / "audit-out"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.project_audit",
            "--repo",
            str(repo),
            "--out",
            str(out_root),
            "--run-id",
            "ho-cli",
            "--handoff-records",
            str(HANDOFF_FIXTURE),
        ],
        cwd=str(BACKEND_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 3, proc.stderr
    data = json.loads((out_root / "ho-cli" / "report.json").read_text(encoding="utf-8"))
    assert data["handoff_checks"]["summary"] == {
        "ok": 1,
        "issue": 0,
        "unknown": 0,
        "skipped": 0,
    }
    md = (out_root / "ho-cli" / "report.md").read_text(encoding="utf-8")
    assert "### 4.6 交接记录核对" in md
    assert sorted(p.name for p in (out_root / "ho-cli").iterdir()) == ["report.json", "report.md"]

    trap = tmp_path / "trap.env"
    trap.write_text("SECRET=not-json\n", encoding="utf-8")
    bad = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.project_audit",
            "--repo",
            str(repo),
            "--out",
            str(out_root),
            "--run-id",
            "ho-bad",
            "--handoff-records",
            str(trap),
        ],
        cwd=str(BACKEND_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert bad.returncode == 2
    assert "SECRET" not in bad.stderr
    assert not (out_root / "ho-bad").exists()


def test_three_round_confirm_keeps_revoked_state_not_oldest_advice():
    payload = _payload(
        [
            _record("R1", "索引", "应重建索引。", "2026-11-01"),
            _record("R2", "索引", "撤销重建建议，当前无需重建。", "2026-11-10", supersedes="R1"),
            _record("R3", "索引", "确认维持上一条结论，无需重建。", "2026-12-01", supersedes="R2"),
        ]
    )
    check = _checks(payload)["checks"][0]
    assert check["status"] == "ok"
    assert check["current"]["id"] == "R3"
    assert check["facts"]["new_adjudication"] == "确认"
    assert check["facts"]["current_required_action"] == "无需重建"
    assert "应重建索引" not in check["facts"]["current_required_action"]


def test_negated_revoke_is_not_treated_as_revoke():
    payload = _payload(
        [
            _record("OLD", "索引", "应重建索引。", "2026-11-01"),
            _record("NEW", "索引", "不撤销之前的决定，仍应重建索引", "2026-12-01", supersedes="OLD"),
        ]
    )
    check = _checks(payload)["checks"][0]
    assert check["status"] == "ok"
    assert check["facts"]["current_required_action"] == "应重建索引"
    assert "无需" not in check["facts"]["current_required_action"]


def test_ambiguous_revoke_and_positive_action_is_unknown():
    payload = _payload(
        [
            _record("OLD", "索引", "应重建索引。", "2026-11-01"),
            _record("NEW", "索引", "撤销重建建议，仍应重建索引。", "2026-12-01", supersedes="OLD"),
        ]
    )
    check = _checks(payload)["checks"][0]
    assert check["status"] == "unknown"
    assert check["reason"] == "ambiguous_adjudication"
    assert check["facts"]["current_required_action"] == "unknown"


def test_confirm_contradicting_predecessor_is_unknown():
    payload = _payload(
        [
            _record("OLD", "索引", "应重建索引。", "2026-11-01"),
            _record("NEW", "索引", "确认旧结论，无需重建。", "2026-12-01", supersedes="OLD"),
        ]
    )
    check = _checks(payload)["checks"][0]
    assert check["status"] == "unknown"
    assert check["reason"] == "confirm_conflicts_predecessor"
    assert check["facts"]["current_required_action"] == "unknown"


def test_cycle_detected_through_non_first_supersedes_reference():
    payload = _payload(
        [
            _record("A", "索引", "应重建索引。", "2026-11-01", supersedes=["B", "C"]),
            _record("B", "索引", "应关闭索引。", "2026-11-02"),
            _record("C", "索引", "确认旧结论。", "2026-11-03", supersedes="A"),
        ]
    )
    check = _checks(payload)["checks"][0]
    assert check["status"] == "unknown"
    assert check["reason"] == "supersedes_cycle"
    assert check["current"] is None


def test_multiple_predecessors_with_conflicting_decisions_is_unknown():
    payload = _payload(
        [
            _record("A", "索引", "应重建索引。", "2026-11-01"),
            _record("B", "索引", "应关闭索引。", "2026-11-02"),
            _record("C", "索引", "确认旧结论。", "2026-12-01", supersedes=["A", "B"]),
        ]
    )
    check = _checks(payload)["checks"][0]
    assert check["status"] == "unknown"
    assert check["reason"] == "conflicting_predecessors"
    assert check["facts"]["current_required_action"] == "unknown"


def test_supersedes_time_order_inversion_is_unknown():
    payload = _payload(
        [
            _record("OLD", "索引", "应重建索引。", "2026-12-24"),
            _record("NEW", "索引", "撤销上述建议，无需重建。", "2026-12-01", supersedes="OLD"),
        ]
    )
    check = _checks(payload)["checks"][0]
    assert check["status"] == "unknown"
    assert check["reason"] == "supersedes_time_order_invalid"
    assert check["current"] is None
    assert {c["id"] for c in check["candidates"]} == {"OLD", "NEW"}
    assert "较新的复核记录" not in check["summary"]


def test_superseded_terminal_record_is_not_adopted():
    payload = _payload(
        [
            _record("OLD", "索引", "应重建索引。", "2026-11-01"),
            _record(
                "NEW",
                "索引",
                "撤销旧建议。",
                "2026-12-01",
                supersedes="OLD",
                status="superseded",
            ),
        ]
    )
    check = _checks(payload)["checks"][0]
    assert check["status"] == "unknown"
    assert check["reason"] == "superseded_without_replacement"
    assert check["current"] is None
    assert {c["id"] for c in check["candidates"]} == {"OLD", "NEW"}
