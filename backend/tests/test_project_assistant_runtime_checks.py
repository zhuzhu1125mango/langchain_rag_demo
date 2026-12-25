"""M2-02 版本与运行证据核对回归测试（离线；不启动 Docker/模型、不联网）。

覆盖 T08 / T09 / T10 / T11 / T13 的必须观察结果，以及输入边界与报告集成。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from src.project_assistant.checks.runtime import (
    CONFIG_KEY,
    RuntimeCheckError,
    RuntimeSnapshotError,
    build_runtime_checks,
    load_runtime_snapshot,
    load_test_summary,
)
from src.project_assistant.index import build_index
from src.project_assistant.report import build_report, render_markdown
from src.project_assistant.snapshot import build_snapshot
from tests.fixtures.project_assistant.generator import build_fixture_repo

BACKEND_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "project_assistant"
RUNTIME_FIXTURE = FIXTURE_DIR / "runtime_snapshot_v1.json"
TEST_FIXTURE = FIXTURE_DIR / "test_summary_v1.json"


def _checks(runtime=RUNTIME_FIXTURE, tests=TEST_FIXTURE, **kwargs):
    return build_runtime_checks(
        ".",
        {"git": {"head": "fixture-head"}},
        runtime_snapshot=runtime,
        test_summary=tests,
        expected_environment="prod",
        **kwargs,
    )


def _by_id(result, check_id):
    return next(c for c in result["checks"] if c["id"] == check_id)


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


def _ok_runtime_snapshot():
    return {
        "schema_version": 1,
        "snapshot_id": "runtime-ok",
        "observed_at": "2026-12-25T12:00:00+08:00",
        "environment": "prod",
        "git": {"source_head": "fixture-head", "image_commit": "fixture-head"},
        "deployment_declaration": {
            "source": "deployment declaration",
            "environment": "prod",
            "commit": "fixture-head",
            CONFIG_KEY: 5,
        },
        "runtime_observation": {
            "source": "runtime observation",
            "environment": "prod",
            "commit": "fixture-head",
            "same_version_as_deployment": True,
            "same_environment_as_deployment": True,
            CONFIG_KEY: 5,
        },
        "containers": {"mode": "on_demand", "running": 0, "services": []},
        "probes": {
            "host": {
                "observed_at": "2026-12-25T12:00:00+08:00",
                "target": "127.0.0.1:1234/v1/models",
                "http_code": 200,
                "location": "host",
            },
            "container": {
                "observed_at": "2026-12-25T12:00:00+08:00",
                "target": "host.docker.internal:1234/v1/models",
                "http_code": 200,
                "location": "backend-prod",
            },
        },
        "secrets_redacted": True,
    }


def _ok_test_summary():
    return {
        "schema_version": 1,
        "records": [
            {
                "run_id": "local-current",
                "observed_at": "2026-12-25T12:00:00+08:00",
                "commit": "fixture-head",
                "environment": "local",
                "status": "passed",
                "unit": "passed",
                "integration": "passed",
            }
        ],
    }


def test_t08_declaration_runtime_conflict_same_scope():
    result = _checks()
    check = _by_id(result, "RUNTIME-CONFIG")
    assert check["status"] == "issue"
    assert check["facts"] == {
        "declared": 5,
        "observed": 3,
        "conflict": True,
        "current": "conflict",
        "comparison_scope": "same_version_same_env",
    }
    assert check["version"] == {
        "snapshot_id": "runtime-v1",
        "same_version": True,
        "same_environment": True,
    }
    assert check["evidence_ids"] == ["E-RUNTIME-CONFIG-1", "E-RUNTIME-CONFIG-2"]
    evidence = {item["id"]: item for item in result["evidence"]}
    assert evidence["E-RUNTIME-CONFIG-1"]["locator"] == "runtime_snapshot#/deployment_declaration"
    assert evidence["E-RUNTIME-CONFIG-1"]["value"] == 5
    assert evidence["E-RUNTIME-CONFIG-2"]["locator"] == "runtime_snapshot#/runtime_observation"
    assert evidence["E-RUNTIME-CONFIG-2"]["value"] == 3
    assert "实际生效值待核实" in check["summary"]
    assert "核查覆盖来源" in check["next"]


def test_t09_source_and_image_version_distinct_without_guessing_lag():
    check = _by_id(_checks(), "RUNTIME-VERSION")
    assert check["status"] == "issue"
    assert check["facts"] == {
        "source_ref": "fixture-head",
        "image_ref": "fixture-base",
        "same_version": False,
        "deployment_lag": "unknown",
    }
    assert check["version"] == {
        "source_ref": "fixture-head",
        "image_ref": "fixture-base",
        "lag_commits": "unknown",
    }
    assert "不猜测" in check["summary"]
    assert not any(ch.isdigit() for ch in check["facts"]["deployment_lag"])


def test_t10_probes_positions_and_history_not_end_to_end():
    check = _by_id(_checks(), "RUNTIME-PROBES")
    assert check["status"] == "unknown"
    assert check["reason"] == "probe_historical"
    assert check["facts"] == {
        "host_probe": 200,
        "container_probe": 0,
        "end_to_end_available": "unknown",
        "observed_at_distinct_positions": True,
        "probes_current": False,
    }
    assert check["version"] == {
        "history_date": "2026-12-12",
        "current_runtime": "unknown",
        "positions_distinct": True,
    }
    assert "历史探测不能代表当前" in check["summary"]
    assert "同一采集时间" in check["next"]


def test_t11_on_demand_stopped_skips_online_without_auto_start():
    check = _by_id(_checks(), "RUNTIME-CONTAINERS")
    assert check["status"] == "skipped"
    assert check["facts"] == {
        "runtime_status": "not_running",
        "online_checks": "skipped",
        "auto_start": False,
        "static_checks": "ok",
    }
    assert check["version"] == {"fixture": "fixture-v1", "runtime_state": "stopped"}
    assert "未运行" in check["summary"]
    assert "不自动启动" in check["summary"]


def test_t13_test_summary_records_split_no_false_integration_claim():
    check = _by_id(_checks(), "RUNTIME-TESTS")
    assert check["status"] == "unknown"
    assert check["facts"] == {
        "prev_ci": "passed",
        "current_unit": "passed",
        "current_integration": "skipped",
        "claim_current_integration_passed": False,
    }
    assert check["version"] == {
        "prev_commit": "5a475b7",
        "current_commit": "fixture-head",
        "current_integration": "skipped",
    }
    assert len(check["records"]) == 2
    assert check["records"][0]["commit"] == "5a475b7"
    assert check["records"][1]["integration"] == "skipped"
    assert check["records"][1]["skip_reason"] == "未启动集成依赖/模型服务"
    assert "不能声称本次集成检查通过" in check["summary"]
    evidence_ids = check["evidence_ids"]
    assert evidence_ids == ["E-RUNTIME-TESTS-1", "E-RUNTIME-TESTS-2"]


def test_comparison_requires_same_version_and_environment():
    base = _ok_runtime_snapshot()
    base["runtime_observation"]["same_version_as_deployment"] = False
    result = _checks(runtime=base, tests=_ok_test_summary())
    check = _by_id(result, "RUNTIME-CONFIG")
    assert check["status"] == "unknown"
    assert check["reason"] == "not_comparable_version_or_environment"
    assert check["facts"]["comparison_scope"] == "not_comparable"
    assert check["facts"]["current"] == "unknown"
    assert check["facts"]["conflict"] is False

    base2 = _ok_runtime_snapshot()
    base2["runtime_observation"]["same_environment_as_deployment"] = False
    check2 = _by_id(_checks(runtime=base2, tests=_ok_test_summary()), "RUNTIME-CONFIG")
    assert check2["status"] == "unknown"
    assert check2["reason"] == "not_comparable_version_or_environment"


def test_same_values_ok_and_running_containers_ok():
    result = _checks(runtime=_ok_runtime_snapshot(), tests=_ok_test_summary())
    config_check = _by_id(result, "RUNTIME-CONFIG")
    assert config_check["status"] == "ok"
    assert config_check["facts"]["conflict"] is False
    assert config_check["facts"]["current"] == 5
    assert config_check["facts"]["comparison_scope"] == "same_version_same_env"
    version_check = _by_id(result, "RUNTIME-VERSION")
    assert version_check["status"] == "ok"
    assert version_check["facts"]["same_version"] is True
    assert version_check["facts"]["deployment_lag"] == "none"
    # 默认快照容器已停（running=0），探测记录却全 200：属于矛盾证据，不能宣称可用
    probes = _by_id(result, "RUNTIME-PROBES")
    assert probes["status"] == "unknown"
    assert probes["reason"] == "probes_contradict_stopped_containers"
    assert probes["facts"]["end_to_end_available"] == "unknown"
    containers = _by_id(result, "RUNTIME-CONTAINERS")
    assert containers["status"] == "skipped"
    tests = _by_id(result, "RUNTIME-TESTS")
    assert tests["status"] == "ok"
    assert tests["facts"]["claim_current_integration_passed"] is True

    running = _ok_runtime_snapshot()
    running["containers"] = {
        "mode": "always",
        "running": 2,
        "services": [{"name": "backend-prod"}, {"name": "redis-prod"}],
    }
    running_result = _checks(runtime=running, tests=_ok_test_summary())
    running_probes = _by_id(running_result, "RUNTIME-PROBES")
    assert running_probes["status"] == "ok"
    assert running_probes["facts"]["end_to_end_available"] is True
    running_check = _by_id(running_result, "RUNTIME-CONTAINERS")
    assert running_check["status"] == "ok"
    assert running_check["facts"]["runtime_status"] == "running"
    assert running_check["facts"]["online_checks"] == "available"
    assert running_check["facts"]["auto_start"] is False


def test_failed_integration_is_issue():
    summary = _ok_test_summary()
    summary["records"][0]["status"] = "failed"
    summary["records"][0]["integration"] = "failed"
    check = _by_id(_checks(runtime=_ok_runtime_snapshot(), tests=summary), "RUNTIME-TESTS")
    assert check["status"] == "issue"
    assert check["reason"] == "integration_failed"
    assert check["facts"]["claim_current_integration_passed"] is False


def test_missing_inputs_produce_unknown_checks_and_require_at_least_one():
    with pytest.raises(RuntimeCheckError):
        build_runtime_checks(".", {"git": {"head": "x"}})

    only_runtime = _checks(tests=None)
    tests = _by_id(only_runtime, "RUNTIME-TESTS")
    assert tests["status"] == "unknown"
    assert tests["reason"] == "test_summary_missing"

    only_tests = _checks(runtime=None)
    for check_id in (
        "RUNTIME-CONFIG",
        "RUNTIME-VERSION",
        "RUNTIME-PROBES",
        "RUNTIME-CONTAINERS",
    ):
        check = _by_id(only_tests, check_id)
        assert check["status"] == "unknown"
        assert check["reason"] == "runtime_snapshot_missing"


def test_snapshot_metadata_and_observed_at_validation():
    bad_date = _ok_runtime_snapshot()
    bad_date["observed_at"] = "not-a-date"
    check = _by_id(_checks(runtime=bad_date, tests=_ok_test_summary()), "RUNTIME-CONFIG")
    assert check["status"] == "unknown"
    assert check["reason"] == "snapshot_observed_at_invalid"

    missing_meta = _ok_runtime_snapshot()
    missing_meta.pop("environment")
    missing_meta.pop("observed_at")
    check2 = _by_id(_checks(runtime=missing_meta, tests=_ok_test_summary()), "RUNTIME-CONFIG")
    assert check2["status"] == "unknown"
    assert check2["reason"] == "snapshot_meta_incomplete"

    missing_git = _ok_runtime_snapshot()
    missing_git["git"] = {"source_head": "fixture-head"}
    version = _by_id(_checks(runtime=missing_git, tests=_ok_test_summary()), "RUNTIME-VERSION")
    assert version["status"] == "unknown"
    assert version["reason"] == "git_version_missing"

    missing_probe = _ok_runtime_snapshot()
    missing_probe["probes"].pop("container")
    probes = _by_id(_checks(runtime=missing_probe, tests=_ok_test_summary()), "RUNTIME-PROBES")
    assert probes["status"] == "unknown"
    assert probes["reason"] == "probe_missing"

    no_containers = _ok_runtime_snapshot()
    no_containers.pop("containers")
    containers = _by_id(
        _checks(runtime=no_containers, tests=_ok_test_summary()), "RUNTIME-CONTAINERS"
    )
    assert containers["status"] == "unknown"
    assert containers["reason"] == "containers_missing"

    no_declared = _ok_runtime_snapshot()
    no_declared["deployment_declaration"].pop(CONFIG_KEY)
    config_check = _by_id(_checks(runtime=no_declared, tests=_ok_test_summary()), "RUNTIME-CONFIG")
    assert config_check["status"] == "unknown"
    assert config_check["reason"] == "declaration_value_missing"


def test_snapshot_loader_rejects_non_json_and_bad_shapes_without_leaking(tmp_path):
    trap = tmp_path / "trap.env"
    trap.write_text("API_KEY=super-secret-value\n", encoding="utf-8")
    with pytest.raises(RuntimeSnapshotError) as excinfo:
        load_runtime_snapshot(trap)
    assert "super-secret-value" not in str(excinfo.value)

    with pytest.raises(RuntimeSnapshotError):
        load_runtime_snapshot(tmp_path / "missing.json")

    big = tmp_path / "big.json"
    big.write_text(json.dumps({"schema_version": 1, "pad": "x" * (70 * 1024)}), encoding="utf-8")
    with pytest.raises(RuntimeSnapshotError):
        load_runtime_snapshot(big)

    with pytest.raises(RuntimeSnapshotError):
        load_runtime_snapshot({"schema_version": 2})

    bad_type = _ok_runtime_snapshot()
    bad_type["deployment_declaration"][CONFIG_KEY] = "5"
    with pytest.raises(RuntimeSnapshotError):
        load_runtime_snapshot(bad_type)

    bad_probe = _ok_runtime_snapshot()
    bad_probe["probes"]["host"]["http_code"] = "200"
    with pytest.raises(RuntimeSnapshotError):
        load_runtime_snapshot(bad_probe)

    bad_records = {"schema_version": 1, "records": "not-a-list"}
    with pytest.raises(RuntimeSnapshotError):
        load_test_summary(bad_records)

    bad_record = {"schema_version": 1, "records": ["not-a-dict"]}
    with pytest.raises(RuntimeSnapshotError):
        load_test_summary(bad_record)


def test_snapshot_loader_drops_unknown_and_secret_fields():
    payload = _ok_runtime_snapshot()
    payload["api_key"] = "secret-token-must-not-leak"
    payload["deployment_declaration"]["PASSWORD"] = "secret-password-must-not-leak"
    payload["probes"]["host"]["Authorization"] = "Bearer secret-bearer-must-not-leak"
    loaded = load_runtime_snapshot(payload)
    serialized = json.dumps(loaded, ensure_ascii=False)
    for secret in (
        "secret-token-must-not-leak",
        "secret-password-must-not-leak",
        "secret-bearer-must-not-leak",
    ):
        assert secret not in serialized
    assert "api_key" not in serialized
    result = _checks(runtime=payload, tests=_ok_test_summary())
    assert "secret-token-must-not-leak" not in json.dumps(result, ensure_ascii=False)


def test_report_integration_merges_issues_and_gaps_and_renders_section():
    snapshot = _minimal_snapshot()
    checks = _checks()
    report = build_report(
        snapshot,
        {"markdown": [], "python": [], "parse_errors": []},
        run_id="rt-report",
        runtime_checks=checks,
    )
    assert report["runtime_checks"] is checks
    assert report["exit_code"] == 1
    assert report["status"] == "issues"
    assert any(i.get("source") == "runtime_check" for i in report["issues"])
    gap_kinds = {g["kind"] for g in report["evidence_gaps"]}
    assert "runtime_evidence_gap" in gap_kinds
    md = render_markdown(report)
    assert "### 4.5 运行证据核对" in md
    assert "RUNTIME-CONFIG" in md and "RUNTIME-TESTS" in md
    assert "合成夹具" in md
    assert "未运行" in md and "不自动启动" in md
    assert "历史探测不能代表当前" in md


def test_report_exit_zero_when_all_checks_ok_and_stopped_skips_containers():
    snapshot = _minimal_snapshot()
    running = _ok_runtime_snapshot()
    running["containers"] = {"mode": "always", "running": 2, "services": []}
    ok_checks = _checks(runtime=running, tests=_ok_test_summary())
    report = build_report(
        snapshot,
        {"markdown": [], "python": [], "parse_errors": []},
        run_id="rt-ok",
        runtime_checks=ok_checks,
    )
    assert report["exit_code"] == 0
    assert report["status"] == "ok"
    assert report["evidence_gaps"] == []
    assert report["issues"] == []
    assert ok_checks["summary"] == {"ok": 5, "issue": 0, "unknown": 0, "skipped": 0}
    md = render_markdown(report)
    assert "ok=5" in md

    # 停栈时容器检查 skipped 不计缺口，但探测不能宣称端到端可用
    stopped_checks = _checks(runtime=_ok_runtime_snapshot(), tests=_ok_test_summary())
    assert stopped_checks["summary"] == {
        "ok": 3,
        "issue": 0,
        "unknown": 1,
        "skipped": 1,
    }
    probes = _by_id(stopped_checks, "RUNTIME-PROBES")
    assert probes["status"] == "unknown"
    assert probes["facts"]["end_to_end_available"] == "unknown"


def test_report_exit_three_when_only_runtime_unknown():
    snapshot = _minimal_snapshot()
    checks = _checks(runtime=_ok_runtime_snapshot(), tests=_ok_test_summary())
    # 把集成检查改为跳过 -> 唯一 unknown -> 总报告退出 3
    skipped_summary = _ok_test_summary()
    skipped_summary["records"][0]["integration"] = "skipped"
    skipped_summary["records"][0]["status"] = "partial"
    checks = _checks(runtime=_ok_runtime_snapshot(), tests=skipped_summary)
    report = build_report(
        snapshot,
        {"markdown": [], "python": [], "parse_errors": []},
        run_id="rt-gap",
        runtime_checks=checks,
    )
    assert report["exit_code"] == 3
    assert report["status"] == "missing_evidence"
    assert any(
        g["kind"] == "runtime_evidence_gap" and g["path"] == "runtime:RUNTIME-TESTS"
        for g in report["evidence_gaps"]
    )


def test_runtime_checks_do_not_spawn_processes_or_use_network(monkeypatch):
    import socket

    def _boom(*args, **kwargs):
        raise AssertionError("runtime checks must not spawn processes or open sockets")

    monkeypatch.setattr(subprocess, "run", _boom)
    monkeypatch.setattr(socket, "socket", _boom)
    result = _checks()
    assert result["summary"]["issue"] == 2
    source = (
        BACKEND_ROOT / "src" / "project_assistant" / "checks" / "runtime.py"
    ).read_text(encoding="utf-8")
    for forbidden in ("import subprocess", "import socket", "import requests", "docker"):
        assert forbidden not in source


def test_m2_cli_accepts_runtime_snapshot_and_test_summary(tmp_path):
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
            "rt-cli",
            "--runtime-snapshot",
            str(RUNTIME_FIXTURE),
            "--test-summary",
            str(TEST_FIXTURE),
            "--environment",
            "prod",
        ],
        cwd=str(BACKEND_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 3, proc.stderr
    data = json.loads((out_root / "rt-cli" / "report.json").read_text(encoding="utf-8"))
    assert data["runtime_checks"]["summary"] == {
        "ok": 0,
        "issue": 0,
        "unknown": 5,
        "skipped": 0,
    }
    md = (out_root / "rt-cli" / "report.md").read_text(encoding="utf-8")
    assert "### 4.5 运行证据核对" in md
    assert sorted(p.name for p in (out_root / "rt-cli").iterdir()) == ["report.json", "report.md"]

    # 非 JSON 输入（.env 文件）被拒绝，退出码 2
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
            "rt-bad",
            "--runtime-snapshot",
            str(trap),
        ],
        cwd=str(BACKEND_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert bad.returncode == 2
    assert "SECRET" not in bad.stderr
    assert not (out_root / "rt-bad").exists()


def test_stale_environment_and_commit_cannot_pass_current_audit():
    """复核反例：快照环境 dev / 提交 4541ff5，当前目标 prod / 当前 HEAD fixture-head。"""
    runtime = _ok_runtime_snapshot()
    stale_time = "2026-12-24T13:00:00+08:00"
    runtime["environment"] = "dev"
    runtime["observed_at"] = stale_time
    runtime["git"] = {"source_head": "4541ff5", "image_commit": "4541ff5"}
    runtime["deployment_declaration"].update(
        environment="dev", commit="4541ff5", **{CONFIG_KEY: 5}
    )
    runtime["runtime_observation"].update(
        environment="dev", commit="4541ff5", **{CONFIG_KEY: 5}
    )
    runtime["containers"] = {"mode": "on_demand", "running": 0, "services": []}
    runtime["probes"]["host"].update(observed_at=stale_time, http_code=200)
    runtime["probes"]["container"].update(observed_at=stale_time, http_code=200)
    tests = {
        "schema_version": 1,
        "records": [
            {
                "run_id": "old-pass",
                "observed_at": "2026-12-24T16:31:00+08:00",
                "commit": "5a475b7",
                "environment": "ci",
                "status": "passed",
                "unit": "passed",
                "integration": "passed",
            }
        ],
    }
    result = _checks(runtime=runtime, tests=tests)
    assert result["summary"] == {"ok": 0, "issue": 0, "unknown": 5, "skipped": 0}
    for check in result["checks"]:
        assert check["status"] == "unknown", (check["id"], check["status"])
    config = _by_id(result, "RUNTIME-CONFIG")
    assert config["reason"] in {
        "snapshot_environment_mismatch,snapshot_commit_mismatch",
        "snapshot_commit_mismatch,snapshot_environment_mismatch",
    }
    assert _by_id(result, "RUNTIME-TESTS")["reason"] == "test_commit_mismatch"
    assert _by_id(result, "RUNTIME-TESTS")["facts"]["claim_current_integration_passed"] is False

    snapshot = _minimal_snapshot()
    report = build_report(
        snapshot,
        {"markdown": [], "python": [], "parse_errors": []},
        run_id="stale",
        runtime_checks=result,
    )
    assert report["exit_code"] == 3
    assert report["status"] == "missing_evidence"


def test_test_summary_requires_commit_environment_and_time():
    minimal = {"schema_version": 1, "records": [{"integration": "passed"}]}
    check = _by_id(_checks(runtime=_ok_runtime_snapshot(), tests=minimal), "RUNTIME-TESTS")
    assert check["status"] == "unknown"
    assert check["reason"] == "record_meta_incomplete"
    assert check["facts"]["claim_current_integration_passed"] is False


def test_test_summary_sorts_by_real_time_not_string():
    summary = {
        "schema_version": 1,
        "records": [
            {
                "run_id": "earlier-pass",
                "observed_at": "2026-12-24T09:00:00+08:00",
                "commit": "fixture-head",
                "environment": "ci",
                "status": "passed",
                "unit": "passed",
                "integration": "passed",
            },
            {
                "run_id": "later-fail",
                "observed_at": "2026-12-24T02:00:00+00:00",
                "commit": "fixture-head",
                "environment": "ci",
                "status": "failed",
                "unit": "failed",
                "integration": "failed",
            },
        ],
    }
    check = _by_id(_checks(runtime=_ok_runtime_snapshot(), tests=summary), "RUNTIME-TESTS")
    assert check["status"] == "issue"
    assert check["reason"] == "integration_failed"
    assert check["facts"]["claim_current_integration_passed"] is False
    assert "later-fail" in check["summary"]


def test_test_summary_beyond_200_records_not_silently_truncated():
    records = [
        {
            "run_id": f"r{index}",
            "observed_at": "2026-12-24T10:00:00+08:00",
            "commit": "fixture-head",
            "environment": "ci",
            "status": "passed",
            "unit": "passed",
            "integration": "passed",
        }
        for index in range(200)
    ]
    records.append(
        {
            "run_id": "last-fail",
            "observed_at": "2026-12-25T10:00:00+08:00",
            "commit": "fixture-head",
            "environment": "ci",
            "status": "failed",
            "unit": "failed",
            "integration": "failed",
        }
    )
    payload = {"schema_version": 1, "records": records}
    loaded = load_test_summary(payload)
    assert len(loaded["records"]) == 201
    check = _by_id(_checks(runtime=_ok_runtime_snapshot(), tests=payload), "RUNTIME-TESTS")
    assert check["status"] == "issue"
    assert check["reason"] == "integration_failed"
    assert check["facts"]["claim_current_integration_passed"] is False
    assert "last-fail" in check["summary"]


def test_test_summary_old_commit_is_not_current_evidence():
    summary = _ok_test_summary()
    summary["records"][0]["commit"] = "older-commit"
    check = _by_id(_checks(runtime=_ok_runtime_snapshot(), tests=summary), "RUNTIME-TESTS")
    assert check["status"] == "unknown"
    assert check["reason"] == "test_commit_mismatch"
    assert check["facts"]["claim_current_integration_passed"] is False


def test_historical_probe_200_cannot_claim_end_to_end():
    runtime = _ok_runtime_snapshot()
    runtime["probes"]["host"]["observed_at"] = "2026-12-12T10:00:00+08:00"
    runtime["probes"]["container"]["observed_at"] = "2026-12-12T10:00:00+08:00"
    check = _by_id(_checks(runtime=runtime, tests=_ok_test_summary()), "RUNTIME-PROBES")
    assert check["status"] == "unknown"
    assert check["reason"] == "probe_historical"
    assert check["facts"]["end_to_end_available"] == "unknown"
    assert check["facts"]["probes_current"] is False
    assert check["facts"]["host_probe"] == 200
    assert check["facts"]["container_probe"] == 200


def test_declaration_environment_mismatch_is_unknown():
    runtime = _ok_runtime_snapshot()
    runtime["deployment_declaration"]["environment"] = "dev"
    check = _by_id(_checks(runtime=runtime, tests=_ok_test_summary()), "RUNTIME-CONFIG")
    assert check["status"] == "unknown"
    assert check["reason"] == "declaration_environment_mismatch"


def test_p1_internal_old_config_and_ci_failure_not_masked():
    """复核反例：顶层身份正确，内部配置来自旧版本；CI 失败被稍晚 dev 成功掩盖。"""
    runtime = _ok_runtime_snapshot()
    runtime["deployment_declaration"]["commit"] = "old-config-commit"
    runtime["runtime_observation"]["commit"] = "old-config-commit"
    runtime["deployment_declaration"][CONFIG_KEY] = 5
    runtime["runtime_observation"][CONFIG_KEY] = 5
    runtime["containers"] = {"mode": "on_demand", "running": 0, "services": []}
    runtime["probes"]["host"].update(
        observed_at="2026-12-25T12:00:00+08:00", http_code=200
    )
    runtime["probes"]["container"].update(
        observed_at="2026-12-25T12:00:00+08:00", http_code=200
    )
    tests = {
        "schema_version": 1,
        "records": [
            {
                "run_id": "ci-fail",
                "observed_at": "2026-12-25T10:00:00+08:00",
                "commit": "fixture-head",
                "environment": "ci",
                "status": "failed",
                "unit": "failed",
                "integration": "failed",
            },
            {
                "run_id": "dev-pass-later",
                "observed_at": "2026-12-25T12:00:00+08:00",
                "commit": "fixture-head",
                "environment": "dev",
                "status": "passed",
                "unit": "passed",
                "integration": "passed",
            },
        ],
    }
    result = _checks(runtime=runtime, tests=tests)
    config = _by_id(result, "RUNTIME-CONFIG")
    assert config["status"] == "unknown"
    assert config["reason"] == "declaration_commit_mismatch"
    assert _by_id(result, "RUNTIME-VERSION")["status"] == "ok"
    probes = _by_id(result, "RUNTIME-PROBES")
    assert probes["status"] == "unknown"
    assert probes["reason"] == "probes_contradict_stopped_containers"
    assert probes["facts"]["end_to_end_available"] == "unknown"
    assert _by_id(result, "RUNTIME-CONTAINERS")["status"] == "skipped"
    tests_check = _by_id(result, "RUNTIME-TESTS")
    assert tests_check["status"] == "issue"
    assert tests_check["reason"] == "integration_failed"
    assert tests_check["facts"]["claim_current_integration_passed"] is False
    assert "ci-fail" in tests_check["summary"]

    report = build_report(
        _minimal_snapshot(),
        {"markdown": [], "python": [], "parse_errors": []},
        run_id="p1",
        runtime_checks=result,
    )
    assert report["exit_code"] == 1
    assert report["status"] == "issues"
