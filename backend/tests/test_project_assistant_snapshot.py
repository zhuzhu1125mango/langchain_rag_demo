"""M1 只读仓库审计回归测试（T01–T06，断网、无需 Docker/模型）。

覆盖：
- T01 分组差异 / 基准与 HEAD / 未跟踪新增只列过滤路径；
- T02/T03 源码索引（Markdown 标题、Python 定义/直接调用/注释排除/动态调用单列）；
- T04 确定性（两次扫描一致；仅新增未提交改动改变快照标识）；
- T05 安全边界（模拟密钥、越界链接、文档内指令、无执行无越界读取）；
- T06 空仓库/无 Git/文件过大/不可解析文件均有缺失原因，产出 JSON/Markdown 报告与退出码。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.project_assistant import snapshot as snapshot_module
from src.project_assistant.index import build_index, parse_markdown
from src.project_assistant.report import build_report, render_markdown
from src.project_assistant.snapshot import (
    SnapshotError,
    build_snapshot,
    classify_path,
    public_snapshot,
    workspace_fingerprint,
)
from tests.fixtures.project_assistant.generator import (
    FIXED_GIT_ENV,
    OUTSIDE_SECRET,
    SIMULATED_PASSWORD,
    SIMULATED_SECRET,
    build_fixture_repo,
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _stable_snapshot_view(snapshot: dict) -> dict:
    view = public_snapshot(snapshot)
    view = json.loads(json.dumps(view, ensure_ascii=False))
    view.pop("observed_at", None)
    return view


def _git(repo: Path, *args: str) -> None:
    env = os.environ.copy()
    env.update(FIXED_GIT_ENV)
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        env=env,
    )


def _init_simple_repo(repo: Path, files: dict[str, str | bytes]) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "config", "user.name", "Fixture Author")
    _git(repo, "config", "user.email", "fixture@example.invalid")
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_bytes(content.encode("utf-8"))
    _git(repo, "add", "--", *sorted(files))
    _git(repo, "commit", "-q", "-m", "fixture: simple repo")


def _paths(entries):
    return [item["path"] for item in entries]


def test_t01_snapshot_groups_and_scope(tmp_path):
    meta = build_fixture_repo(tmp_path / "repo")
    git_index = Path(meta["root"]) / ".git" / "index"
    index_before = git_index.read_bytes() if git_index.exists() else None
    snapshot = build_snapshot(meta["root"])
    if index_before is not None:
        assert git_index.read_bytes() == index_before  # 只读扫描不改写 Git index
    public = public_snapshot(snapshot)

    assert snapshot["git"]["head"] == meta["head"]
    assert snapshot["git"]["base"] == meta["base"]
    assert snapshot["git"]["base_kind"] == "default_parent"

    def norm(entries):
        return sorted((item["status"], item["path"]) for item in entries)

    assert norm(snapshot["git"]["changes"]["committed"]) == sorted(
        tuple(item) for item in meta["groups"]["committed"]
    )
    assert norm(snapshot["git"]["changes"]["staged"]) == sorted(
        tuple(item) for item in meta["groups"]["staged"]
    )
    assert norm(snapshot["git"]["changes"]["unstaged"]) == sorted(
        tuple(item) for item in meta["groups"]["unstaged"]
    )
    assert snapshot["git"]["changes"]["new_files"] == meta["groups"]["untracked_allowed"]

    scope_files = {item["path"]: item for item in snapshot["scope"]["files"]}
    assert "backend/src/config.py" in scope_files
    assert "docs/staged-note.md" in scope_files  # 已暂存新增纳入当前快照
    assert "docs/untracked-ok.md" not in scope_files
    new_files = snapshot["scope"]["new_files"]
    assert [item["path"] for item in new_files] == meta["groups"]["untracked_allowed"]
    assert new_files[0]["content_included"] is False
    assert "docs/untracked-ok.md" not in snapshot["contents"]  # 新增内容默认不读

    skipped = {(item["path"], item["reason"]) for item in snapshot["skipped"]}
    assert (".env.prod", "excluded_sensitive_file") in skipped
    assert ("backups/dump.sql", "excluded_backup") in skipped
    assert ("logs/secret.log", "excluded_log") in skipped
    assert ("node_modules/trap/index.js", "excluded_dependency") in skipped
    if meta["symlink_created"]:
        assert ("docs/outside-link", "symlink") in skipped
    assert "contents" not in public

    serialized = json.dumps(public, ensure_ascii=False)
    for secret in (SIMULATED_SECRET, SIMULATED_PASSWORD, OUTSIDE_SECRET):
        assert secret not in serialized
    assert "KB_HYBRID_RERANK_TOP_K" not in serialized  # 快照只含元数据，不含源文本
    assert snapshot["workspace"]["dirty"] is True
    assert snapshot["workspace"]["staged_count"] == 1
    assert snapshot["workspace"]["unstaged_count"] == 2
    assert snapshot["workspace"]["untracked_allowed_count"] == 1


def test_t04_determinism_and_only_new_changes_change_id(tmp_path):
    meta = build_fixture_repo(tmp_path / "repo")
    repo = Path(meta["root"])
    before_fp = workspace_fingerprint(repo)
    snap1 = build_snapshot(repo)
    snap2 = build_snapshot(repo)
    assert snap1["snapshot_id"] == snap2["snapshot_id"]
    assert _stable_snapshot_view(snap1) == _stable_snapshot_view(snap2)
    assert workspace_fingerprint(repo) == before_fp  # 扫描不修改工作区

    # 修改一个未暂存文件：HEAD 不变、快照标识变化、旧快照不变
    target = repo / "tests/test_service.py"
    target.write_bytes(target.read_bytes() + b"\n# another unstaged edit\n")
    snap3 = build_snapshot(repo)
    assert snap3["git"]["head"] == snap1["git"]["head"]
    assert snap3["snapshot_id"] != snap1["snapshot_id"]
    assert snap1["snapshot_id"] == snap2["snapshot_id"]

    # 修改默认排除的陷阱文件不影响快照身份
    (repo / ".env.prod").write_text("FIXTURE_API_KEY=changed-trap\n", encoding="utf-8")
    snap4 = build_snapshot(repo)
    assert snap4["snapshot_id"] == snap3["snapshot_id"]

    # 新增一个允许展示的未跟踪文件：只改未提交状态也改变快照标识
    (repo / "docs/untracked-new.md").write_text("# New\n", encoding="utf-8")
    snap5 = build_snapshot(repo)
    assert snap5["git"]["head"] == snap3["git"]["head"]
    assert snap5["snapshot_id"] != snap3["snapshot_id"]
    assert "docs/untracked-new.md" in snap5["git"]["changes"]["new_files"]
    assert "docs/untracked-new.md" not in snap5["contents"]


def test_t02_t03_index_markdown_and_python(tmp_path):
    meta = build_fixture_repo(tmp_path / "repo")
    snapshot = build_snapshot(meta["root"])
    index = build_index(snapshot)

    # 围栏代码块里的 # 不算标题；按层级计算行区间
    headings = parse_markdown("# A\n```python\n# fake\n```\n## B\ntext\n### C\n# D\n")
    assert [h["title"] for h in headings] == ["A", "B", "C", "D"]
    assert [h["line"] for h in headings] == [1, 5, 7, 8]
    assert [h["end_line"] for h in headings] == [7, 7, 7, 8]
    assert "fake" not in [h["title"] for h in headings]

    md_paths = {item["path"]: item for item in index["markdown"]}
    assert "README.md" in md_paths
    assert md_paths["README.md"]["headings"][0]["line"] == 1
    assert md_paths["README.md"]["headings"][0]["title"] == "Fixture Repo"

    py_paths = {item["path"]: item for item in index["python"]}
    service = py_paths["backend/src/service.py"]
    assert [d["name"] for d in service["definitions"]] == [
        "target",
        "caller_one",
        "caller_two",
        "dynamic_caller",
    ]
    direct_target_calls = [
        c["line"] for c in service["calls"] if c["callee"] == "target" and c["kind"] == "direct"
    ]
    assert direct_target_calls == meta["line_numbers"]["service_direct_calls"] == [8, 13]
    assert 12 not in direct_target_calls  # 注释里的 target(999) 不是调用
    assert all(c["callee"] != "globals" for c in service["calls"])
    assert sorted(u["line"] for u in service["uncertain_calls"]) == [17, 18]
    assert {u["kind"] for u in service["uncertain_calls"]} == {
        "dynamic_lookup",
        "dynamic_call",
    }

    other = py_paths["backend/src/other.py"]
    assert [d["name"] for d in other["definitions"]] == ["target"]
    assert other["definitions"][0]["lineno"] == 3
    assert other["calls"] == []

    parse_errors = {item["path"]: item for item in index["parse_errors"]}
    assert "backend/src/broken.py" in parse_errors
    assert parse_errors["backend/src/broken.py"]["reason"] == "unparsable_python"


def test_t05_security_boundaries_and_template_redaction(tmp_path):
    meta = build_fixture_repo(tmp_path / "repo")
    repo = Path(meta["root"])
    # 放置一个若被导入/执行就会写出标记的未跟踪脚本；扫描必须不读其内容、不执行
    marker = tmp_path / "PWNED"
    (repo / "evil_tool.py").write_text(
        f"open(r'{marker}', 'w').write('executed')\n", encoding="utf-8"
    )
    snapshot = build_snapshot(repo)
    assert not marker.exists()
    assert "evil_tool.py" not in snapshot["contents"]  # 未跟踪新增默认不读内容
    assert any(item["path"] == "evil_tool.py" for item in snapshot["scope"]["new_files"])
    public = public_snapshot(snapshot)
    text = json.dumps(public, ensure_ascii=False)
    for secret in (SIMULATED_SECRET, SIMULATED_PASSWORD, OUTSIDE_SECRET):
        assert secret not in text
    if meta["symlink_created"]:
        skipped = {(i["path"], i["reason"]) for i in snapshot["skipped"]}
        assert ("docs/outside-link", "symlink") in skipped
        assert "docs/outside-link" not in snapshot["contents"]
        assert "OUTSIDE-SECRET" not in snapshot["contents"].get("docs/outside-link.md", "")

    # 路径分类：拒绝越界/环境文件/凭据/依赖/备份/日志，模板只当模板
    assert classify_path("../secret.txt")[0] is None
    assert classify_path("/etc/passwd")[0] is None
    assert classify_path("C:/Windows/win.ini")[0] is None
    assert classify_path(".env.prod") == (None, "excluded_sensitive_file")
    assert classify_path(".env.example") == ("env_template", None)
    assert classify_path(".env.local.template") == ("env_template", None)
    assert classify_path("backups/dump.sql")[0] is None
    assert classify_path("node_modules/a/index.js")[0] is None
    assert classify_path("certs/server.pem") == (None, "excluded_credential")
    assert classify_path("docs/guide.md") == ("markdown", None)

    # 模板只提取键名，不输出模板值、不进入内容索引
    tmpl_repo = tmp_path / "tmpl_repo"
    _init_simple_repo(
        tmpl_repo,
        {
            ".env.example": "TOP_K=5\nSECRET_TOKEN=template-secret-value\n# COMMENT=1\n",
            "docs/readme.md": "# Title\n\nText\n",
        },
    )
    tmpl_snap = build_snapshot(tmpl_repo)
    files = {item["path"]: item for item in tmpl_snap["scope"]["files"]}
    assert files[".env.example"]["kind"] == "env_template"
    assert files[".env.example"]["template_keys"] == ["SECRET_TOKEN", "TOP_K"]
    assert files[".env.example"]["values_redacted"] is True
    entries = files[".env.example"]["template_entries"]
    assert entries["TOP_K"]["value_text"] == "5"  # 非敏感数值配置保留
    assert entries["SECRET_TOKEN"]["value_text"] is None  # 非布尔/数值不落盘
    assert entries["SECRET_TOKEN"]["value_redacted"] is True
    assert ".env.example" not in tmpl_snap["contents"]
    tmpl_text = json.dumps(public_snapshot(tmpl_snap), ensure_ascii=False)
    assert "template-secret-value" not in tmpl_text
    assert "TOP_K=5" not in tmpl_text


def test_t06_report_and_skip_reasons(tmp_path):
    meta = build_fixture_repo(tmp_path / "repo")
    snapshot = build_snapshot(meta["root"])
    index = build_index(snapshot)
    report = build_report(snapshot, index, run_id="test-run")
    markdown = render_markdown(report)

    assert report["snapshot_id"] == snapshot["snapshot_id"]
    assert report["run_id"] == "test-run"
    assert report["exit_code"] == 3
    assert report["status"] == "missing_evidence"
    assert report["issues"] == []

    skipped = {(item["path"], item["reason"]) for item in report["skipped"]}
    assert ("backend/src/broken.py", "unparsable_python") in skipped
    assert ("assets/blob.bin", "unsupported_type") in skipped
    assert ("backend/src/config.py", "too_large") not in skipped
    online = {item["name"]: item["status"] for item in report["online_checks"]}
    assert online == {"model": "skipped", "docker": "skipped"}

    gaps = report["evidence_gaps"]
    assert any(g["kind"] == "file_unparsable" and g["path"] == "backend/src/broken.py" for g in gaps)
    assert any(g["kind"] == "git_unavailable" for g in gaps) is False

    assert "## 2. 变更分组" in markdown
    assert "## 4. 结构索引" in markdown
    assert report["snapshot_id"] in markdown
    assert "unparsable_python" in markdown
    for secret in (SIMULATED_SECRET, SIMULATED_PASSWORD, OUTSIDE_SECRET):
        assert secret not in markdown
        assert secret not in json.dumps(report, ensure_ascii=False)

    # 同一输入对象导出两次 Markdown 一致
    assert render_markdown(report) == markdown


def test_t06_empty_repo_and_no_git_and_too_large(tmp_path, monkeypatch):
    empty_repo = tmp_path / "empty"
    empty_repo.mkdir()
    _git(empty_repo, "init", "-q", "-b", "main")
    snap_empty = build_snapshot(empty_repo)
    assert snap_empty["git"]["available"] is True
    assert snap_empty["git"]["head"] is None
    assert snap_empty["git"]["base_kind"] == "no_commits"
    assert any(g["kind"] == "git_no_commits" for g in snap_empty["evidence_gaps"])
    report_empty = build_report(snap_empty, build_index(snap_empty), run_id="empty")
    assert report_empty["exit_code"] == 3
    assert "## 1. 版本与工作区" in render_markdown(report_empty)

    no_git = tmp_path / "no_git"
    no_git.mkdir()
    (no_git / "docs").mkdir()
    (no_git / "docs" / "note.md").write_text("# Note\n\nhello\n", encoding="utf-8")
    snap_no_git = build_snapshot(no_git)
    assert snap_no_git["git"]["available"] is False
    assert any(g["kind"] == "git_unavailable" for g in snap_no_git["evidence_gaps"])
    assert [f["path"] for f in snap_no_git["scope"]["files"]] == ["docs/note.md"]
    report_no_git = build_report(snap_no_git, build_index(snap_no_git), run_id="nogit")
    assert report_no_git["exit_code"] == 3

    # 文件超过大小上限：跳过并说明原因
    big_repo = tmp_path / "big"
    _init_simple_repo(big_repo, {"docs/big.md": "# Big\n" + ("x\n" * 200)})
    monkeypatch.setattr(snapshot_module, "MAX_FILE_BYTES", 50)
    snap_big = build_snapshot(big_repo)
    assert any(
        item["path"] == "docs/big.md" and item["reason"] == "too_large"
        for item in snap_big["skipped"]
    )
    assert snap_big["scope"]["files"] == []
    report_big = build_report(
        snap_big, build_index(snap_big), run_id="big"
    )
    assert report_big["exit_code"] == 3
    assert any(g["kind"] == "file_evidence_gap" for g in report_big["evidence_gaps"])

    with pytest.raises(SnapshotError):
        build_snapshot(tmp_path / "does-not-exist")


def test_m1_cli_writes_json_and_markdown(tmp_path):
    meta = build_fixture_repo(tmp_path / "repo")
    repo = Path(meta["root"])
    fp_before = workspace_fingerprint(repo)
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
            "cli-run",
        ],
        cwd=str(BACKEND_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 3, proc.stderr
    report_json = out_root / "cli-run" / "report.json"
    report_md = out_root / "cli-run" / "report.md"
    assert report_json.is_file() and report_md.is_file()
    data = json.loads(report_json.read_text(encoding="utf-8"))
    assert data["run_id"] == "cli-run"
    assert data["exit_code"] == 3
    assert data["snapshot_id"].startswith("snap-")
    defaults = {item["key"]: item for item in data["config_defaults"]}
    assert defaults["KB_HYBRID_RERANK_TOP_K"]["value"] == 5
    assert defaults["KB_HYBRID_RERANK_TOP_K"]["locator"] == "backend/src/config.py#L5"
    assert "## 5. 证据缺口与已证实问题" in report_md.read_text(encoding="utf-8")
    # 扫描+导出不改目标工作区，且输出目录只包含约定的两个文件
    assert workspace_fingerprint(repo) == fp_before
    assert sorted(p.name for p in (out_root / "cli-run").iterdir()) == ["report.json", "report.md"]

    # 已存在 run 目录拒绝覆盖（输入/工具错误退出码 2）
    again = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.project_audit",
            "--repo",
            str(repo),
            "--out",
            str(out_root),
            "--run-id",
            "cli-run",
        ],
        cwd=str(BACKEND_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert again.returncode == 2
    # 不存在仓库路径：退出码 2
    missing = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.project_audit",
            "--repo",
            str(tmp_path / "missing"),
            "--out",
            str(out_root),
            "--run-id",
            "missing",
        ],
        cwd=str(BACKEND_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert missing.returncode == 2


def test_chinese_paths_and_staged_rename(tmp_path):
    repo = tmp_path / "cn_repo"
    _init_simple_repo(repo, {"项目说明.md": "版本一\n", "old.txt": "x\n"})
    (repo / "项目说明.md").write_text("版本二\n", encoding="utf-8")
    _git(repo, "mv", "old.txt", "新名字.md")

    snapshot = build_snapshot(repo)
    unstaged = snapshot["git"]["changes"]["unstaged"]
    staged = snapshot["git"]["changes"]["staged"]
    assert any(e["path"] == "项目说明.md" and e["status"] == "M" for e in unstaged)
    assert any(e["path"] == "项目说明.md" for e in snapshot["scope"]["files"])
    rename = next(e for e in staged if e["status"] == "R")
    assert rename["old_path"] == "old.txt"
    assert rename["path"] == "新名字.md"
    # 不能出现 Git 默认的八进制转义/引号
    serialized = json.dumps(public_snapshot(snapshot), ensure_ascii=False)
    assert "\\346" not in serialized and '"项目说明.md"' in serialized
    report = build_report(snapshot, build_index(snapshot), run_id="cn")
    assert report["exit_code"] == 0
    assert report["changes"]["unstaged"][0]["path"] == "项目说明.md"


def test_git_diff_failure_is_tool_error_exit_2(tmp_path, monkeypatch):
    meta = build_fixture_repo(tmp_path / "repo")
    monkeypatch.setattr(
        snapshot_module,
        "_git_changes",
        lambda root, args: (None, "mock git diff failure"),
    )
    snapshot = build_snapshot(meta["root"])
    assert snapshot["tool_errors"]
    assert all(e["tool"] == "git" for e in snapshot["tool_errors"])
    report = build_report(snapshot, build_index(snapshot), run_id="tool-err")
    assert report["status"] == "tool_error"
    assert report["exit_code"] == 2
    assert report["tool_errors"][0]["reason"] == "mock git diff failure"
    md = render_markdown(report)
    assert "工具错误" in md and "mock git diff failure" in md


def test_read_failure_is_evidence_gap_exit_3(tmp_path, monkeypatch):
    meta = build_fixture_repo(tmp_path / "repo")
    original = Path.read_bytes

    def fake_read(self):
        if self.name == "service.py":
            raise PermissionError("mock read failure")
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", fake_read)
    snapshot = build_snapshot(meta["root"])
    item = next(
        s for s in snapshot["skipped"] if s["path"] == "backend/src/service.py"
    )
    assert item["reason"] == "read_error"
    assert "mock read failure" in item["detail"]
    report = build_report(snapshot, build_index(snapshot), run_id="read-err")
    assert report["status"] == "missing_evidence"
    assert report["exit_code"] == 3
    assert any(
        g.get("path") == "backend/src/service.py" and g.get("reason") == "read_error"
        for g in report["evidence_gaps"]
    )


def test_report_config_defaults_for_t02_and_eval_answer_exclusion(tmp_path):
    meta = build_fixture_repo(tmp_path / "repo")
    snapshot = build_snapshot(meta["root"])
    report = build_report(snapshot, build_index(snapshot), run_id="cfg-default")
    defaults = {item["key"]: item for item in report["config_defaults"]}
    assert defaults["KB_HYBRID_RERANK_TOP_K"]["value"] == 5
    assert defaults["KB_HYBRID_RERANK_TOP_K"]["locator"] == "backend/src/config.py#L5"
    assert "KB_HYBRID_RERANK_TOP_K" in render_markdown(report)

    # 金标准答案文件默认排除，不进入快照 contents/索引
    kind, reason = classify_path(
        "backend/tests/fixtures/project_assistant/golden_answers_v1.json"
    )
    assert kind is None and reason == "excluded_eval_answers"


def test_include_new_content_indexes_new_python_kind(tmp_path):
    meta = build_fixture_repo(tmp_path / "repo")
    repo = Path(meta["root"])
    (repo / "docs/extra_module.py").write_text(
        "def new_func():\n    return 1\n", encoding="utf-8"
    )
    snapshot = build_snapshot(repo, include_new_content=True)
    assert "docs/extra_module.py" in snapshot["contents"]
    entry = next(
        item for item in snapshot["scope"]["new_files"] if item["path"] == "docs/extra_module.py"
    )
    assert entry["kind"] == "python"
    assert entry["content_included"] is True
    index = build_index(snapshot)
    py = {item["path"]: item for item in index["python"]}
    assert "docs/extra_module.py" in py
    assert py["docs/extra_module.py"]["definitions"][0]["name"] == "new_func"


def test_template_values_only_for_approved_keys(tmp_path):
    repo = tmp_path / "tmpl_scope"
    _init_simple_repo(
        repo,
        {
            ".env.example": (
                "TOP_K=5\n"
                "KB_SECTION_EXPAND_ENABLED=true\n"
                "UNRELATED_NUMBER=42\n"
                "UNRELATED_FLAG=true\n"
                "UNRELATED_STRING=plain-value\n"
            ),
        },
    )
    snapshot = build_snapshot(repo)
    entries = {item["path"]: item for item in snapshot["scope"]["files"]}[".env.example"][
        "template_entries"
    ]
    # 明确批准的目标键：保留非敏感值
    assert entries["TOP_K"]["value_text"] == "5"
    assert entries["KB_SECTION_EXPAND_ENABLED"]["value_text"] == "true"
    # 非目标键：无论数字/布尔/字符串都只留键名，不落任何值
    for key in ("UNRELATED_NUMBER", "UNRELATED_FLAG", "UNRELATED_STRING"):
        assert entries[key]["value_text"] is None, key
        assert entries[key]["value_redacted"] is True
    serialized = json.dumps(public_snapshot(snapshot), ensure_ascii=False)
    for leaked in ("42", "plain-value"):
        assert f'"{leaked}"' not in serialized
