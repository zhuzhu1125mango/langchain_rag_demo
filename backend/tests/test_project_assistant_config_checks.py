"""M2-01 配置核对回归测试（离线；不读真实 .env.prod、不启动服务）。"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from src.project_assistant.checks.config import (
    CONFIG_PATH,
    TARGET_KEYS,
    ConfigCheckError,
    ConfigSnapshotError,
    build_config_checks,
    load_config_snapshot,
    parse_config_definitions,
    parse_env_template,
    scan_docs,
)
from src.project_assistant.snapshot import build_snapshot
from tests.fixtures.project_assistant.generator import FIXED_GIT_ENV

CONFIG_TEXT = """class Settings:
    TOP_K: int = 3
    KB_HYBRID_RERANK_TOP_K: int = 5
    KB_SECTION_EXPAND_ENABLED: bool = False
    KB_MULTI_QUERY_ENABLED: bool = False
"""

TEMPLATE_TEXT = """# 示例模板（仅为合成夹具）
TOP_K=3  # 检索数量
KB_HYBRID_RERANK_TOP_K=5
# KB_SECTION_EXPAND_ENABLED=false
KB_MULTI_QUERY_ENABLED=false
SECRET_TOKEN=template-secret-must-not-leak
"""

GUIDE_TEXT = """# 配置指南

| 参数 | 说明 | 默认值 | 范围 |
|---|---|---|---|
| `TOP_K` | 检索数 | 3 | 1-20 |
| `SEARCH_RERANK_TOP_K` | 相邻键名（不应被 TOP_K 误匹配） | 5 | - |
| `KB_HYBRID_RERANK_TOP_K` | 重排窗口 | 5 | - |
"""

DEPLOY_TEXT = """# 部署说明

`KB_SECTION_EXPAND_ENABLED` 默认关闭（false）。
多查询开关：`KB_MULTI_QUERY_ENABLED=false`，默认关闭。
"""

TRAP_ENV = """TOP_K=9
SENTINEL_SECRET=should-never-be-read-by-m2-01
"""


def _git(repo: Path, *args: str) -> None:
    env = os.environ.copy()
    env.update(FIXED_GIT_ENV)
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        env=env,
    )


def _make_repo(tmp_path: Path, overrides: dict | None = None):
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "config", "user.name", "Fixture Author")
    _git(repo, "config", "user.email", "fixture@example.invalid")
    files = {
        CONFIG_PATH: CONFIG_TEXT,
        ".env.example": TEMPLATE_TEXT,
        "docs/guide/configuration.md": GUIDE_TEXT,
        "docs/guide/deployment.md": DEPLOY_TEXT,
    }
    if overrides:
        files.update(overrides)
    tracked = []
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode("utf-8"))
        tracked.append(rel)
    # 真实环境文件陷阱：未跟踪、默认排除；只用于证明核对不会读它
    (repo / ".env.prod").write_text(TRAP_ENV, encoding="utf-8")
    _git(repo, "add", "--", *sorted(tracked))
    _git(repo, "commit", "-q", "-m", "fixture: config check repo")
    return repo, build_snapshot(repo)


def _by_key(result: dict) -> dict:
    return {check["key"]: check for check in result["checks"]}


def test_parse_config_definitions_literals_and_errors():
    defs = parse_config_definitions(CONFIG_TEXT)
    assert set(defs) == set(TARGET_KEYS)
    assert defs["TOP_K"]["value"] == 3
    assert defs["TOP_K"]["locator"] == f"{CONFIG_PATH}#L2"
    assert defs["KB_HYBRID_RERANK_TOP_K"]["value"] == 5
    assert defs["KB_HYBRID_RERANK_TOP_K"]["locator"] == f"{CONFIG_PATH}#L3"
    assert defs["KB_SECTION_EXPAND_ENABLED"]["value"] is False
    assert defs["KB_MULTI_QUERY_ENABLED"]["value"] is False

    bad = parse_config_definitions(
        """class Settings:
    TOP_K: int = int(os.getenv("TOP_K", "3"))
    KB_SECTION_EXPAND_ENABLED: bool = "false"
    A = TOP_K
""",
        path="config.py",
    )
    assert bad["TOP_K"]["value"] is None
    assert bad["TOP_K"]["literal_error"] == "non_literal_default"
    assert bad["KB_SECTION_EXPAND_ENABLED"]["literal_error"] == "default_type_mismatch"


def test_parse_env_template_only_targets_and_comment_rules():
    entries = parse_env_template(TEMPLATE_TEXT)
    assert set(entries) == set(TARGET_KEYS)
    assert entries["TOP_K"]["value_text"] == "3"
    assert entries["TOP_K"]["active"] is True
    assert entries["TOP_K"]["locator"] == ".env.example#L2"
    assert entries["KB_SECTION_EXPAND_ENABLED"]["active"] is False
    assert entries["KB_SECTION_EXPAND_ENABLED"]["value_text"] == "false"
    assert entries["KB_MULTI_QUERY_ENABLED"]["value_text"] == "false"
    assert "SECRET_TOKEN" not in entries
    assert "template-secret" not in json.dumps(entries, ensure_ascii=False)

    # 同一键先注释后生效：以生效行（active）为准
    entries2 = parse_env_template("# TOP_K=9\nTOP_K=3\n")
    assert entries2["TOP_K"]["value_text"] == "3"
    assert entries2["TOP_K"]["active"] is True


def test_scan_docs_mentions_and_guide_defaults():
    contents = {"docs/guide/configuration.md": GUIDE_TEXT, "docs/guide/deployment.md": DEPLOY_TEXT}
    docs = scan_docs(contents)
    assert docs["TOP_K"]["present"] is True
    assert docs["TOP_K"]["guide_default"]["value"] == 3
    assert docs["KB_HYBRID_RERANK_TOP_K"]["guide_default"]["value"] == 5
    assert docs["KB_SECTION_EXPAND_ENABLED"]["present"] is True
    assert docs["KB_SECTION_EXPAND_ENABLED"]["guide_default"] is None
    assert docs["KB_MULTI_QUERY_ENABLED"]["present"] is True
    assert docs["KB_MULTI_QUERY_ENABLED"]["mention_count"] == 1


def test_build_checks_without_snapshot_marks_unknown_and_does_not_read_env_prod(tmp_path):
    repo, snapshot = _make_repo(tmp_path)
    result = build_config_checks(repo, snapshot)
    by_key = _by_key(result)
    assert result["summary"] == {"ok": 0, "issue": 0, "unknown": 4, "skipped": 0}
    for key in TARGET_KEYS:
        check = by_key[key]
        assert check["status"] == "unknown"
        assert check["static_status"] == "ok"
        assert check["effective_status"] == "unknown"
        assert "config_snapshot_missing" in check["reason"]
        assert check["definition"]["value"] == (
            3 if key == "TOP_K" else 5 if key == "KB_HYBRID_RERANK_TOP_K" else False
        )
        assert check["template"]["locator"].startswith(".env.example#")
        assert check["docs"]["present"] is True
        assert check["snapshot"]["provided"] is False
        assert check["evidence_ids"]
        assert "导入" in check["next"]

    # 模板行内注释已剥离、未读取 .env.prod 的覆盖值与哨兵
    assert by_key["TOP_K"]["template"]["value"] == 3
    serialized = json.dumps(result, ensure_ascii=False)
    assert "should-never-be-read-by-m2-01" not in serialized
    assert "template-secret-must-not-leak" not in serialized
    assert by_key["TOP_K"]["definition"]["value"] != 9
    # 证据只含目标键与定位
    source_ev = [e for e in result["evidence"] if e["kind"] == "source"]
    assert len(source_ev) == 4
    assert all(e["locator"].startswith(f"{CONFIG_PATH}#L") for e in source_ev)
    assert all(e["key"] in TARGET_KEYS for e in result["evidence"])


def _current_config(loaded, snapshot, **overrides):
    cfg = {
        "schema_version": 1,
        "environment": "prod",
        "commit": snapshot["git"]["head"],
        "observed_at": "2026-12-25T12:00:00+08:00",
        "source": "maintainer-provided prod snapshot",
        "values": dict(loaded["values"]),
    }
    cfg.update(overrides)
    return cfg


def test_build_checks_with_current_snapshot_ok_and_override(tmp_path):
    repo, snapshot = _make_repo(tmp_path)
    fixture = Path(__file__).resolve().parent / "fixtures/project_assistant/config_snapshot_v1.json"
    loaded = load_config_snapshot(fixture)
    assert loaded["schema_version"] == 1
    assert loaded["environment"] == "prod"
    assert loaded["values"]["KB_HYBRID_RERANK_TOP_K"] == 3
    cfg = _current_config(loaded, snapshot)

    result = build_config_checks(repo, snapshot, config_snapshot=cfg)
    by_key = _by_key(result)
    assert result["summary"] == {"ok": 4, "issue": 0, "unknown": 0, "skipped": 0}
    assert result["template_binding"]["stale"] is False
    assert len(result["template_binding"]["sha256"]) == 64
    for key in TARGET_KEYS:
        check = by_key[key]
        assert check["status"] == "ok"
        assert check["effective_status"] == "ok"
        assert check["snapshot"]["provided"] is True
        assert check["snapshot"]["environment"] == "prod"
        assert check["snapshot"]["value"] == loaded["values"][key]
        assert check["snapshot"]["matches_current"] is True
        assert any(e["kind"] == "snapshot" for e in result["evidence"] if e["key"] == key)
    rerank = by_key["KB_HYBRID_RERANK_TOP_K"]
    assert rerank["snapshot"]["matches_default"] is False
    assert rerank["snapshot"]["override"] is True
    assert "覆盖源码默认" in rerank["summary"]
    top_k = by_key["TOP_K"]
    assert top_k["snapshot"]["matches_default"] is True
    assert top_k["snapshot"]["override"] is False

    # 旧提交的夹具快照：保留历史值但当前生效值必须 unknown
    historical = build_config_checks(repo, snapshot, config_snapshot=fixture)
    for check in historical["checks"]:
        assert check["status"] == "unknown"
        assert "snapshot_commit_mismatch" in check["reason"]
        assert check["snapshot"].get("historical") is True
        assert check["snapshot"].get("value") is not None
    assert "仅历史" in historical["checks"][0]["summary"]

    # dict 形式同样可用；额外字段（模拟误贴凭据）被丢弃且不进入输出
    dict_result = build_config_checks(
        repo,
        snapshot,
        config_snapshot={**cfg, "values": {**cfg["values"], "EXTRA_SECRET": "do-not-leak-extra"}},
    )
    assert dict_result["summary"]["ok"] == 4
    serialized = json.dumps(dict_result, ensure_ascii=False)
    assert "do-not-leak-extra" not in serialized
    assert "EXTRA_SECRET" not in serialized


def test_snapshot_loader_rejects_env_file_and_invalid_schema(tmp_path):
    env_prod = tmp_path / ".env.prod"
    env_prod.write_text("TOP_K=9\n", encoding="utf-8")
    with pytest.raises(ConfigSnapshotError):
        load_config_snapshot(env_prod)
    with pytest.raises(ConfigSnapshotError):
        load_config_snapshot({"schema_version": 1, "values": {"TOP_K": "3"}})
    with pytest.raises(ConfigSnapshotError):
        load_config_snapshot({"schema_version": 2, "values": {"TOP_K": 3}})
    with pytest.raises(ConfigSnapshotError):
        load_config_snapshot({"schema_version": 1, "values": []})

    repo, snapshot = _make_repo(tmp_path)
    with pytest.raises(ConfigCheckError):
        build_config_checks(repo, snapshot, template_path=".env.prod")


def test_template_missing_or_mismatch_and_doc_conflict_are_issued(tmp_path):
    overrides = {
        ".env.example": TEMPLATE_TEXT.replace(
            "KB_HYBRID_RERANK_TOP_K=5", "KB_HYBRID_RERANK_TOP_K=9"
        ).replace("KB_MULTI_QUERY_ENABLED=false\n", ""),
        "docs/guide/configuration.md": GUIDE_TEXT.replace(
            "| `TOP_K` | 检索数 | 3 | 1-20 |", "| `TOP_K` | 检索数 | 9 | 1-20 |"
        ),
    }
    repo, snapshot = _make_repo(tmp_path, overrides=overrides)
    result = build_config_checks(repo, snapshot)
    by_key = _by_key(result)
    rerank = by_key["KB_HYBRID_RERANK_TOP_K"]
    assert rerank["status"] == "issue"
    assert "template_default_mismatch" in rerank["reason"]
    assert by_key["KB_MULTI_QUERY_ENABLED"]["status"] == "issue"
    assert "template_missing_key" in by_key["KB_MULTI_QUERY_ENABLED"]["reason"]
    top_k = by_key["TOP_K"]
    assert top_k["status"] == "issue"
    assert "doc_default_mismatch" in top_k["reason"]
    assert top_k["docs"]["guide_default_conflict"] is True
    assert top_k["docs"]["guide_default"]["value"] == 9
    assert result["issues"]
    assert result["summary"]["issue"] >= 3


def test_missing_snapshot_key_and_missing_docs_are_unknown(tmp_path):
    repo, snapshot = _make_repo(tmp_path)
    partial = {
        "schema_version": 1,
        "environment": "prod",
        "commit": snapshot["git"]["head"],
        "observed_at": "2026-12-25T12:00:00+08:00",
        "source": "maintainer-provided prod snapshot",
        "values": {"TOP_K": 3, "KB_HYBRID_RERANK_TOP_K": 5},
    }
    result = build_config_checks(repo, snapshot, config_snapshot=partial)
    by_key = _by_key(result)
    assert by_key["TOP_K"]["status"] == "ok"
    assert by_key["KB_HYBRID_RERANK_TOP_K"]["status"] == "ok"
    for key in ("KB_SECTION_EXPAND_ENABLED", "KB_MULTI_QUERY_ENABLED"):
        assert by_key[key]["status"] == "unknown"
        assert "snapshot_key_missing" in by_key[key]["reason"]
        assert "补充该键" in by_key[key]["next"]
    assert result["summary"] == {"ok": 2, "issue": 0, "unknown": 2, "skipped": 0}

    # 文档完全未提及的目标键：静态状态 unknown
    repo2, snap2 = _make_repo(
        tmp_path / "no_docs",
        overrides={
            "docs/guide/configuration.md": "# 配置指南\n\n仅记录 TOP_K。\n",
            "docs/guide/deployment.md": "# 部署\n\n无配置说明。\n",
        },
    )
    partial2 = {**partial, "commit": snap2["git"]["head"]}
    result2 = build_config_checks(repo2, snap2, config_snapshot=partial2)
    by_key2 = _by_key(result2)
    assert "doc_mention_missing" in by_key2["KB_SECTION_EXPAND_ENABLED"]["reason"]
    assert by_key2["KB_SECTION_EXPAND_ENABLED"]["static_status"] == "unknown"
    assert by_key2["KB_SECTION_EXPAND_ENABLED"]["status"] == "unknown"
    assert "KB_SECTION_EXPAND_ENABLED" not in json.dumps(result2["issues"], ensure_ascii=False)


def test_template_change_on_disk_does_not_mix_post_scan_data(tmp_path):
    repo, snapshot = _make_repo(tmp_path)
    fixture = Path(__file__).resolve().parent / "fixtures/project_assistant/config_snapshot_v1.json"
    loaded = load_config_snapshot(fixture)
    cfg = _current_config(loaded, snapshot)

    # 扫描后修改磁盘模板：复用旧快照只能提示重扫，不能把磁盘新值当扫描结果
    (repo / ".env.example").write_text(
        TEMPLATE_TEXT.replace("TOP_K=3", "TOP_K=9"), encoding="utf-8"
    )
    stale = build_config_checks(repo, snapshot, config_snapshot=cfg)
    by_key = _by_key(stale)
    assert stale["template_binding"]["stale"] is True
    assert stale["template_binding"]["disk_matches_snapshot"] is False
    top_k = by_key["TOP_K"]
    assert top_k["status"] == "unknown"
    assert "template_changed_since_scan" in top_k["reason"]
    assert "template_default_mismatch" not in (top_k["reason"] or "")
    assert top_k["template"]["value"] == 3  # 来自扫描快照，不是磁盘新值 9
    assert "重新扫描" in top_k["next"]

    # 重新扫描后按新快照核对：此时模板 9 与源码 3 的差异才应作为 issue
    fresh = build_snapshot(repo)
    fresh_cfg = {**cfg, "commit": fresh["git"]["head"]}
    result = build_config_checks(repo, fresh, config_snapshot=fresh_cfg)
    fresh_top = _by_key(result)["TOP_K"]
    assert fresh_top["status"] == "issue"
    assert "template_default_mismatch" in fresh_top["reason"]
    assert fresh_top["template"]["value"] == 9


def test_snapshot_metadata_and_version_binding(tmp_path):
    repo, snapshot = _make_repo(tmp_path)
    fixture = Path(__file__).resolve().parent / "fixtures/project_assistant/config_snapshot_v1.json"
    loaded = load_config_snapshot(fixture)
    cfg = _current_config(loaded, snapshot)

    missing_meta = {
        "schema_version": 1,
        "values": {**cfg["values"]},
    }
    result = build_config_checks(repo, snapshot, config_snapshot=missing_meta)
    for check in result["checks"]:
        assert check["status"] == "unknown"
        assert "snapshot_meta_incomplete" in check["reason"]
        assert check["snapshot"]["meta_missing"] == ["environment", "commit", "observed_at"]
        assert check["snapshot"]["value"] is not None  # 仍展示来源值，但标历史

    wrong_env = build_config_checks(
        repo,
        snapshot,
        config_snapshot={**cfg, "environment": "dev"},
        expected_environment="prod",
    )
    for check in wrong_env["checks"]:
        assert check["status"] == "unknown"
        assert "snapshot_environment_mismatch" in check["reason"]
        assert check["snapshot"]["historical"] is True

    matching_env = build_config_checks(
        repo, snapshot, config_snapshot=cfg, expected_environment="prod"
    )
    assert matching_env["summary"]["ok"] == 4


def test_declared_values_conflict_with_observed_snapshot(tmp_path):
    repo, snapshot = _make_repo(tmp_path)
    fixture = Path(__file__).resolve().parent / "fixtures/project_assistant/config_snapshot_v1.json"
    loaded = load_config_snapshot(fixture)
    cfg = _current_config(
        loaded,
        snapshot,
        declared_values={"TOP_K": 3, "KB_HYBRID_RERANK_TOP_K": 5},
    )
    result = build_config_checks(repo, snapshot, config_snapshot=cfg)
    by_key = _by_key(result)
    rerank = by_key["KB_HYBRID_RERANK_TOP_K"]
    assert rerank["status"] == "issue"
    assert "declared_vs_observed_conflict" in rerank["reason"]
    assert rerank["snapshot"]["value"] == 3
    assert rerank["snapshot"]["declared_value"] == 5
    assert rerank["snapshot"]["declared_matches_observed"] is False
    assert rerank["snapshot"]["conflict"] is True
    assert rerank["snapshot"]["actual_value_pending"] is True
    assert "冲突" in rerank["summary"] and "实际值待核实" in rerank["summary"]
    assert "核查覆盖来源" in rerank["next"]
    assert result["summary"]["issue"] == 1 and result["summary"]["ok"] == 3
    # 声明与观测一致的键保持 ok
    assert by_key["TOP_K"]["status"] == "ok"
    assert by_key["TOP_K"]["snapshot"]["declared_matches_observed"] is True


def test_observed_at_invalid_and_synthetic_source_are_unknown(tmp_path):
    repo, snapshot = _make_repo(tmp_path)
    fixture = Path(__file__).resolve().parent / "fixtures/project_assistant/config_snapshot_v1.json"
    loaded = load_config_snapshot(fixture)
    cfg = _current_config(loaded, snapshot)

    bad_date = build_config_checks(
        repo, snapshot, config_snapshot={**cfg, "observed_at": "not-a-date"}
    )
    for check in bad_date["checks"]:
        assert check["status"] == "unknown"
        assert "snapshot_observed_at_invalid" in check["reason"]
        assert check["snapshot"]["historical"] is True
        assert bad_date["summary"] == {"ok": 0, "issue": 0, "unknown": 4, "skipped": 0}

    synthetic = build_config_checks(
        repo,
        snapshot,
        config_snapshot={**cfg, "source": "synthetic current snapshot (local verification)"},
    )
    for check in synthetic["checks"]:
        assert check["status"] == "unknown"
        assert "snapshot_source_synthetic" in check["reason"]
        assert check["snapshot"]["source_kind"] == "synthetic"
        assert "合成" in check["next"]


def _report_for(tmp_path, cfg):
    from src.project_assistant.index import build_index
    from src.project_assistant.report import build_report, render_markdown

    repo, snapshot = _make_repo(tmp_path)
    index = build_index(snapshot)
    checks = build_config_checks(repo, snapshot, config_snapshot=cfg, expected_environment="prod")
    report = build_report(snapshot, index, run_id="cfg-report", config_checks=checks)
    return checks, report, render_markdown(report)


def test_report_exit_code_reflects_config_unknown_and_issue(tmp_path):
    fixture = Path(__file__).resolve().parent / "fixtures/project_assistant/config_snapshot_v1.json"
    loaded = load_config_snapshot(fixture)
    # 1) 未提供快照 -> 4 unknown -> 总报告退出 3 且 Markdown 展示配置核对
    repo, snapshot = _make_repo(tmp_path / "a")
    from src.project_assistant.index import build_index
    from src.project_assistant.report import build_report, render_markdown

    checks = build_config_checks(repo, snapshot)
    report = build_report(snapshot, build_index(snapshot), run_id="r", config_checks=checks)
    assert report["exit_code"] == 3
    assert report["status"] == "missing_evidence"
    assert any(g["kind"] == "config_evidence_gap" for g in report["evidence_gaps"])
    md = render_markdown(report)
    assert "### 4.3 配置核对结果" in md
    assert "unknown" in md and "当前生效值未知" in md

    # 2) 旧提交样本 -> unknown -> 退出 3
    cfg = _current_config(loaded, snapshot)
    checks_old, report_old, md_old = _report_for(tmp_path / "b", fixture)
    assert all(c["status"] == "unknown" for c in checks_old["checks"])
    assert report_old["exit_code"] == 3
    assert "unknown" in md_old

    # 3) 声明与观测冲突 -> issue -> 退出 1
    cfg_conflict = {**cfg, "declared_values": {"TOP_K": 5}}
    repo2, snapshot2 = _make_repo(tmp_path / "c")
    from src.project_assistant.checks.config import build_config_checks as bcc

    checks_c = bcc(
        repo2,
        snapshot2,
        config_snapshot={**cfg_conflict, "commit": snapshot2["git"]["head"]},
        expected_environment="prod",
    )
    assert checks_c["summary"]["issue"] == 1
    report_c = build_report(
        snapshot2, build_index(snapshot2), run_id="rc", config_checks=checks_c
    )
    assert report_c["exit_code"] == 1
    assert report_c["status"] == "issues"
    assert any(
        i.get("source") == "config_check" and "declared_vs_observed_conflict" in (i.get("summary") or "")
        for i in report_c["issues"]
    )
    assert "实际值待核实" in render_markdown(report_c)

    # 4) 匹配当前版本/环境 -> ok -> 退出 0
    checks_ok, report_ok, md_ok = _report_for(tmp_path / "d", cfg)
    assert report_ok["exit_code"] == 0
    assert report_ok["status"] == "ok"
    assert "ok=4" in md_ok


def test_source_containing_latest_is_not_marked_synthetic():
    loaded = load_config_snapshot(
        {
            "schema_version": 1,
            "environment": "prod",
            "commit": "abc",
            "observed_at": "2026-12-25T12:00:00+08:00",
            "source": "latest maintainer snapshot from host",
            "values": {"TOP_K": 3},
        }
    )
    assert loaded["source_kind"] == "declared"
