"""只读仓库快照（M1-01）。

边界（与 roadmap §3 一致）：
- 只通过 Git 元数据与显式白名单文件读取；不导入目标项目、不执行脚本/测试、不联网。
- 默认排除真实环境文件、凭据、备份、日志、数据/卷、依赖、报告输出目录；
- 拒绝绝对路径、``..`` 越界、符号链接与目录联接；
- 新增未跟踪文件只列过滤后的路径与 stat 元数据，不读内容；
- 两次扫描同一工作区结果一致（除扫描时间），仅工作区变化会改变快照标识；
- 扫描过程中源文件变化则标记 ``unstable`` 并要求重扫。

本模块故意不包含任何“修复/执行”能力。
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import subprocess
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Tuple

SCHEMA_VERSION = 1
MAX_FILE_BYTES = 1_000_000

EXCLUDED_DIR_REASONS = {
    "node_modules": "excluded_dependency",
    "bower_components": "excluded_dependency",
    ".venv": "excluded_dependency",
    "venv": "excluded_dependency",
    "env": "excluded_dependency",
    "__pycache__": "excluded_dependency",
    "backups": "excluded_backup",
    "backup": "excluded_backup",
    "logs": "excluded_log",
    "log": "excluded_log",
    ".local": "excluded_output",
    "reports": "excluded_output",
    "secrets": "excluded_secrets_dir",
    ".secrets": "excluded_secrets_dir",
    "private": "excluded_secrets_dir",
    "data": "excluded_data",
    "volumes": "excluded_data",
    ".workbuddy": "excluded_tool_metadata",
    ".git": "excluded_git_metadata",
    ".hg": "excluded_git_metadata",
    ".svn": "excluded_git_metadata",
    ".pytest_cache": "excluded_cache",
    ".mypy_cache": "excluded_cache",
    ".ruff_cache": "excluded_cache",
    ".tox": "excluded_cache",
    ".nox": "excluded_cache",
    "dist": "excluded_build",
    "build": "excluded_build",
    "coverage": "excluded_build",
    "htmlcov": "excluded_build",
    ".next": "excluded_build",
    ".nuxt": "excluded_cache",
    ".idea": "excluded_editor",
    ".vscode": "excluded_editor",
}

EXCLUDED_FILE_PATTERNS = (
    ("golden_answers*.json", "excluded_eval_answers"),
    (".DS_Store", "excluded_system_file"),
    ("Thumbs.db", "excluded_system_file"),
    ("*.log", "excluded_log"),
    ("*.bak", "excluded_backup"),
    ("*.bak.*", "excluded_backup"),
    ("*.orig", "excluded_backup"),
    ("*.swp", "excluded_editor"),
    ("*.tmp", "excluded_temp"),
    ("*.pem", "excluded_credential"),
    ("*.key", "excluded_credential"),
    ("*.p12", "excluded_credential"),
    ("*.pfx", "excluded_credential"),
    ("id_rsa*", "excluded_credential"),
    ("id_ed25519*", "excluded_credential"),
    (".netrc", "excluded_credential"),
    (".npmrc", "excluded_credential"),
    (".pypirc", "excluded_credential"),
    (".htpasswd", "excluded_credential"),
    ("*.kdbx", "excluded_credential"),
    ("*.dump", "excluded_backup"),
    ("*.sql.gz", "excluded_backup"),
    ("*.sqlite", "excluded_data"),
    ("*.sqlite3", "excluded_data"),
    ("*.db", "excluded_data"),
)

EXT_KIND = {
    ".py": "python",
    ".md": "markdown",
    ".markdown": "markdown",
    ".ts": "source",
    ".tsx": "source",
    ".js": "source",
    ".jsx": "source",
    ".mjs": "source",
    ".cjs": "source",
    ".vue": "source",
    ".json": "config",
    ".yml": "config",
    ".yaml": "config",
    ".toml": "config",
    ".ini": "config",
    ".cfg": "config",
    ".txt": "text",
    ".sh": "script",
    ".ps1": "script",
    ".bat": "script",
    ".cmd": "script",
}

TEMPLATE_SUFFIXES = ("example", "sample", "template")


class SnapshotError(Exception):
    """输入或工具错误（对应退出码 2）。"""


def _is_env_template(name: str) -> bool:
    if name in {".env.example", ".env.sample", ".env.template"}:
        return True
    if name.startswith(".env."):
        return name.rsplit(".", 1)[-1] in TEMPLATE_SUFFIXES
    return False


def _is_sensitive_env(name: str) -> bool:
    if name == ".env":
        return True
    return name.startswith(".env.") and not _is_env_template(name)


def classify_path(rel_path: str) -> Tuple[Optional[str], Optional[str]]:
    """返回 ``(kind, excluded_reason)``；kind 非空表示允许纳入静态内容范围。"""
    if not rel_path or rel_path.startswith("/") or "\\" in rel_path:
        return None, "invalid_path"
    posix = PurePosixPath(rel_path)
    parts = posix.parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        return None, "path_traversal"
    if ":" in parts[0]:  # Windows 盘符/ADS 形式
        return None, "invalid_path"
    for part in parts[:-1]:
        if part in EXCLUDED_DIR_REASONS:
            return None, EXCLUDED_DIR_REASONS[part]
    name = parts[-1]
    if _is_env_template(name):
        return "env_template", None
    if _is_sensitive_env(name):
        return None, "excluded_sensitive_file"
    for pattern, reason in EXCLUDED_FILE_PATTERNS:
        if fnmatch.fnmatch(name.lower(), pattern.lower()):
            return None, reason
    suffix = Path(name).suffix.lower()
    kind = EXT_KIND.get(suffix)
    if kind is None:
        return None, "unsupported_type"
    return kind, None


def _git(root: Path, *args: str) -> Tuple[int, str, str]:
    env = os.environ.copy()
    # 只读审计：禁止可选锁刷新（避免 git status 改写 .git/index）、交互提示与外部 diff 驱动
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.pop("GIT_EXTERNAL_DIFF", None)
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(root), *args],
            capture_output=True,
            timeout=20,
            env=env,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, "", f"{type(exc).__name__}: {exc}"
    return (
        proc.returncode,
        proc.stdout.decode("utf-8", errors="replace"),
        proc.stderr.decode("utf-8", errors="replace"),
    )


def _git_ok(root: Path, *args: str) -> Tuple[Optional[str], Optional[str]]:
    code, out, err = _git(root, *args)
    if code != 0:
        return None, (err or out).strip()[:300] or f"git exit {code}"
    return out.strip(), None


def _parse_name_status(output: str) -> List[Dict[str, str]]:
    """兼容旧测试的制表符解析（不用于实际 Git 调用，中文路径会被 quotePath 转义）。"""
    entries: List[Dict[str, str]] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        status = parts[0].strip()
        if len(parts) >= 3 and status[:1] in {"R", "C"}:
            entries.append(
                {"status": status[:1], "old_path": parts[1], "path": parts[2]}
            )
        elif len(parts) >= 2:
            entries.append({"status": status[:1], "path": parts[1]})
    return entries


def _parse_name_status_z(output: str) -> List[Dict[str, str]]:
    """解析 ``git diff --name-status -z``：状态 NUL 路径 NUL（重命名再跟新路径）。"""
    tokens = [token for token in output.split("\x00")]
    entries: List[Dict[str, str]] = []
    i = 0
    while i < len(tokens):
        raw_status = tokens[i]
        i += 1
        if not raw_status:
            continue
        status = raw_status.strip()
        if status[:1] in {"R", "C"}:
            if i + 1 >= len(tokens):
                break
            old_path, new_path = tokens[i], tokens[i + 1]
            i += 2
            entries.append(
                {"status": status[:1], "old_path": old_path, "path": new_path}
            )
        else:
            if i >= len(tokens):
                break
            entries.append({"status": status[:1], "path": tokens[i]})
            i += 1
    return entries


def _safe_target(root: Path, rel_path: str) -> Tuple[Optional[Path], Optional[str]]:
    """校验路径在 root 内、无符号链接/目录联接，返回（路径，拒绝原因）。"""
    if not rel_path or rel_path.startswith("/") or "\\" in rel_path:
        return None, "invalid_path"
    rel = PurePosixPath(rel_path)
    if any(part in {"", ".", ".."} for part in rel.parts) or ":" in rel.parts[0]:
        return None, "path_traversal"
    cur = root
    for part in rel.parts:
        cur = cur / part
        try:
            if cur.is_symlink():
                return None, "symlink"
            is_junction = getattr(os.path, "isjunction", None)
            if is_junction is not None and is_junction(cur):
                return None, "junction"
        except OSError:
            return None, "path_error"
    try:
        resolved_root = root.resolve()
        resolved = cur.resolve(strict=False)
        if not resolved.is_relative_to(resolved_root):
            return None, "path_traversal"
    except OSError:
        return None, "path_error"
    return cur, None


def _template_keys(text: str) -> List[str]:
    keys = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = re.match(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", stripped)
        if match:
            keys.add(match.group(1))
    return sorted(keys)


_SAFE_TEMPLATE_VALUE = re.compile(r"^(?:true|false|-?\d+(?:\.\d+)?)$", re.IGNORECASE)


# 只有明确批准的目标配置名才允许把（非敏感）值写入扫描结果；
# 其余键一律只保留键名，避免「任何数字/布尔都顺手落盘」扩大暴露面。
TEMPLATE_VALUE_ALLOWED_KEYS = frozenset(
    {
        "TOP_K",
        "KB_HYBRID_RERANK_TOP_K",
        "KB_SECTION_EXPAND_ENABLED",
        "KB_MULTI_QUERY_ENABLED",
    }
)


def _template_entries(text: str) -> Dict[str, Dict[str, Any]]:
    """模板只提取键名；仅白名单配置键保留布尔/数值，其余值全部省略不落盘。"""
    entries: Dict[str, Dict[str, Any]] = {}
    active_re = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")
    comment_re = re.compile(r"^\s*#\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")
    for lineno, line in enumerate(text.splitlines(), start=1):
        active = True
        match = active_re.match(line)
        if not match:
            match = comment_re.match(line)
            active = False
        if not match:
            continue
        key = match.group(1)
        rest = match.group(2).strip()
        value_text = rest.split("#", 1)[0].strip() if "#" in rest else rest
        safe_value = (
            value_text
            if key in TEMPLATE_VALUE_ALLOWED_KEYS and _SAFE_TEMPLATE_VALUE.match(value_text)
            else None
        )
        entry = {
            "line": lineno,
            "active": active,
            "value_text": safe_value,
            "value_redacted": bool(safe_value is None and value_text),
        }
        if key not in entries or (active and not entries[key]["active"]):
            entries[key] = entry
    return entries


def _git_changes(root: Path, args: List[str]) -> Tuple[Optional[List[Dict[str, str]]], Optional[str]]:
    """运行 git diff；失败返回 (None, 错误文案)，不伪装成「没有变更」。"""
    full_args = [*args, "-z"] if "-z" not in args else list(args)
    code, out, err = _git(root, *full_args)
    if code != 0:
        return None, (err or out).strip()[:300] or f"git exit {code}"
    return _parse_name_status_z(out), None


def _filter_changes(
    entries: List[Dict[str, str]], skipped: List[Dict[str, Any]]
) -> List[Dict[str, str]]:
    kept: List[Dict[str, str]] = []
    for entry in entries:
        kind, reason = classify_path(entry["path"])
        if kind is None:
            skipped.append({"path": entry["path"], "reason": reason or "excluded", "stage": "changes"})
            continue
        kept.append(entry)
    return kept


def build_snapshot(
    repo_root: str | Path,
    *,
    base: Optional[str] = None,
    include_new_content: bool = False,
) -> Dict[str, Any]:
    """构建只读快照（返回可 JSON 序列化字典，含内部 ``contents`` 映射供索引使用）。

    ``contents`` 只包含内存中的允许文件文本；写入 JSON 前由 :func:`public_snapshot` 剥离。
    """
    root = Path(repo_root).expanduser()
    if not root.exists() or not root.is_dir():
        raise SnapshotError(f"仓库目录不存在或不是目录: {root}")
    root = root.resolve()
    if not (root / ".git").exists():
        top_code, top_out, _ = _git(root, "rev-parse", "--show-toplevel")
        if top_code == 0 and top_out.strip():
            try:
                git_available = Path(top_out.strip()).resolve() == root
            except OSError:
                git_available = False
        else:
            git_available = False
    else:
        git_available = True

    observed_at = datetime.now().astimezone().isoformat(timespec="seconds")
    skipped: List[Dict[str, Any]] = []
    skipped_index: Dict[Tuple[str, str], Dict[str, Any]] = {}
    tool_errors: List[Dict[str, str]] = []

    def add_tool_error(tool: str, command: str, reason: str) -> None:
        tool_errors.append(
            {"tool": tool, "command": command, "reason": (reason or "unknown")[:300]}
        )

    def add_skipped(path: str, reason: str, stage: str, detail: Any = None) -> None:
        key = (path, reason)
        if key not in skipped_index:
            item: Dict[str, Any] = {"path": path, "reason": reason, "stage": stage}
            if detail is not None:
                item["detail"] = str(detail)[:300]
            skipped_index[key] = item

    files: List[Dict[str, Any]] = []
    contents: Dict[str, str] = {}
    new_files: List[Dict[str, Any]] = []
    git_info: Dict[str, Any] = {
        "available": git_available,
        "head": None,
        "head_subject": None,
        "base": None,
        "base_kind": None,
        "error": None,
    }
    changes: Dict[str, Any] = {
        "committed": [],
        "staged": [],
        "unstaged": [],
        "new_files": [],
    }
    workspace: Dict[str, Any] = {
        "dirty": False,
        "staged_count": 0,
        "unstaged_count": 0,
        "untracked_allowed_count": 0,
    }
    evidence_gaps: List[Dict[str, str]] = []
    unstable = False

    initial_status: Optional[str] = None
    head_files: List[str] = []
    untracked_raw: List[str] = []

    if git_available:
        code, out, err = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
        if code != 0:
            git_info["error"] = (err or out).strip()[:300]
            add_tool_error("git", "status --porcelain=v1 -z", git_info["error"] or "git status failed")
            git_available = False
            git_info["available"] = False
        else:
            initial_status = out
            workspace["dirty"] = bool(out.strip("\x00"))

        head, head_err = _git_ok(root, "rev-parse", "--verify", "HEAD^{commit}")
        if head_err is not None or not head:
            git_info["base_kind"] = "no_commits"
            evidence_gaps.append(
                {"kind": "git_no_commits", "reason": head_err or "HEAD 不存在（空仓库）"}
            )
        else:
            git_info["head"] = head
            subject, _ = _git_ok(root, "log", "-1", "--format=%s", head)
            git_info["head_subject"] = subject

            if base is not None:
                base_sha, base_err = _git_ok(root, "rev-parse", "--verify", f"{base}^{{commit}}")
                if base_err is not None or not base_sha:
                    raise SnapshotError(f"--base 不是有效提交: {base} ({base_err})")
                git_info["base"] = base_sha
                git_info["base_kind"] = "explicit"
            else:
                parent, parent_err = _git_ok(root, "rev-parse", "--verify", "HEAD~1^{commit}")
                if parent_err is not None or not parent:
                    git_info["base_kind"] = "none_first_commit"
                else:
                    git_info["base"] = parent
                    git_info["base_kind"] = "default_parent"

            if git_info["base"]:
                committed, err = _git_changes(
                    root,
                    ["diff", "--no-ext-diff", "--name-status", "--find-renames", git_info["base"], head],
                )
                if err is not None or committed is None:
                    add_tool_error("git", "diff base..HEAD", err or "git diff failed")
                else:
                    changes["committed"] = _filter_changes(committed, skipped)
            staged_entries, err = _git_changes(
                root, ["diff", "--no-ext-diff", "--cached", "--name-status", "--find-renames"]
            )
            if err is not None or staged_entries is None:
                add_tool_error("git", "diff --cached", err or "git diff failed")
            else:
                changes["staged"] = _filter_changes(staged_entries, skipped)
            unstaged_entries, err = _git_changes(
                root, ["diff", "--no-ext-diff", "--name-status", "--find-renames"]
            )
            if err is not None or unstaged_entries is None:
                add_tool_error("git", "diff", err or "git diff failed")
            else:
                changes["unstaged"] = _filter_changes(unstaged_entries, skipped)

        ls_code, ls_out, ls_err = _git(root, "ls-files", "-z", "--cached")
        if ls_code != 0:
            add_tool_error("git", "ls-files --cached", (ls_err or ls_out).strip() or "git ls-files failed")
        elif ls_out:
            head_files = sorted({p for p in ls_out.split("\x00") if p})
        un_code, un_out, un_err = _git(
            root, "ls-files", "-z", "--others", "--exclude-standard"
        )
        if un_code != 0:
            add_tool_error("git", "ls-files --others", (un_err or un_out).strip() or "git ls-files failed")
        elif un_out:
            untracked_raw = sorted({p for p in un_out.split("\x00") if p})
    else:
        evidence_gaps.append(
            {"kind": "git_unavailable", "reason": "目标目录不是 Git 仓库或缺少 git 工具"}
        )

    # 处理已跟踪/已暂存文件（工作区内容）
    for rel in head_files:
        target, bad = _safe_target(root, rel)
        if bad is not None or target is None:
            add_skipped(rel, bad or "path_error", "scope")
            continue
        kind, reason = classify_path(rel)
        if kind is None:
            add_skipped(rel, reason or "excluded", "scope")
            continue
        if not target.exists() or not target.is_file():
            add_skipped(rel, "missing_in_worktree", "scope")
            continue
        try:
            st_before = target.stat()
        except OSError as exc:
            add_skipped(rel, "stat_error", "scope", detail=exc)
            continue
        if st_before.st_size > MAX_FILE_BYTES:
            add_skipped(rel, "too_large", "scope")
            continue
        try:
            raw = target.read_bytes()
        except OSError as exc:
            add_skipped(rel, "read_error", "scope", detail=exc)
            continue
        try:
            st_after = target.stat()
        except OSError:
            st_after = st_before
        if (st_after.st_size, st_after.st_mtime_ns) != (st_before.st_size, st_before.st_mtime_ns):
            unstable = True
        if len(raw) > MAX_FILE_BYTES:
            add_skipped(rel, "too_large", "scope")
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            add_skipped(rel, "unparsable_encoding", "scope")
            continue
        sha256 = hashlib.sha256(raw).hexdigest()
        entry: Dict[str, Any] = {
            "path": rel,
            "kind": kind,
            "size": len(raw),
            "sha256": sha256,
            "line_count": len(text.splitlines()),
        }
        if kind == "env_template":
            # 模板只提取键名与非敏感布尔/数值配置；其余值不落盘
            entry["template_keys"] = _template_keys(text)
            entry["template_entries"] = _template_entries(text)
            entry["values_redacted"] = True
        else:
            contents[rel] = text
        files.append(entry)

    # 无 Git 时降级：按文件系统显式允许范围列出文本，仍标注缺失原因（退出码 3）
    if not git_available:
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = sorted(
                d
                for d in dirnames
                if d not in EXCLUDED_DIR_REASONS
                and not (Path(dirpath) / d).is_symlink()
            )
            for filename in sorted(filenames):
                rel = (Path(dirpath) / filename).relative_to(root).as_posix()
                target, bad = _safe_target(root, rel)
                if bad is not None or target is None:
                    add_skipped(rel, bad or "path_error", "scope")
                    continue
                kind, reason = classify_path(rel)
                if kind is None:
                    add_skipped(rel, reason or "excluded", "scope")
                    continue
                try:
                    size = target.stat().st_size
                except OSError:
                    continue
                if size > MAX_FILE_BYTES:
                    add_skipped(rel, "too_large", "scope")
                    continue
                try:
                    raw = target.read_bytes()
                    text = raw.decode("utf-8")
                except (OSError, UnicodeDecodeError):
                    add_skipped(rel, "unparsable_encoding", "scope")
                    continue
                entry = {
                    "path": rel,
                    "kind": kind,
                    "size": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "line_count": len(text.splitlines()),
                }
                if kind == "env_template":
                    entry["template_keys"] = _template_keys(text)
                    entry["template_entries"] = _template_entries(text)
                    entry["values_redacted"] = True
                else:
                    contents[rel] = text
                files.append(entry)

    # 未跟踪新增：先校验路径/链接，再分类；允许项只记录路径与 stat，默认不读内容
    for rel in untracked_raw:
        target, bad = _safe_target(root, rel)
        if bad is not None or target is None:
            add_skipped(rel, bad or "path_error", "untracked")
            continue
        kind, reason = classify_path(rel)
        if kind is None:
            add_skipped(rel, reason or "excluded", "untracked")
            continue
        if not target.exists() or not target.is_file():
            add_skipped(rel, "missing_in_worktree", "untracked")
            continue
        try:
            st = target.stat()
        except OSError:
            add_skipped(rel, "stat_error", "untracked")
            continue
        if st.st_size > MAX_FILE_BYTES:
            add_skipped(rel, "too_large", "untracked")
            continue
        new_entry: Dict[str, Any] = {
            "path": rel,
            "kind": kind,
            "size": st.st_size,
            "mtime_ns": st.st_mtime_ns,
            "content_included": False,
        }
        if include_new_content and kind != "env_template":
            # 显式要求时才读新增内容；仍不执行、不导入
            try:
                raw = target.read_bytes()
                text = raw.decode("utf-8")
                contents[rel] = text
                new_entry["content_included"] = True
                new_entry["sha256"] = hashlib.sha256(raw).hexdigest()
            except (OSError, UnicodeDecodeError):
                add_skipped(rel, "unparsable_encoding", "untracked")
                continue
        new_files.append(new_entry)
        changes["new_files"].append(rel)

    workspace["staged_count"] = len(changes["staged"])
    workspace["unstaged_count"] = len(changes["unstaged"])
    workspace["untracked_allowed_count"] = len(new_files)
    if not git_available:
        workspace["dirty"] = bool(files)

    files.sort(key=lambda item: item["path"])
    new_files.sort(key=lambda item: item["path"])
    skipped_list = sorted(skipped_index.values(), key=lambda item: (item["path"], item["reason"]))

    if git_available:
        code, after_out, after_err = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
        if code != 0:
            add_tool_error("git", "status (post-scan)", (after_err or after_out).strip() or "git status failed")
        elif after_out != initial_status:
            unstable = True

    if unstable:
        evidence_gaps.append(
            {"kind": "unstable_snapshot", "reason": "扫描过程中工作区发生变化，当前快照不可信，请重扫"}
        )

    stable_payload = {
        "schema_version": SCHEMA_VERSION,
        "git": {
            "head": git_info["head"],
            "base": git_info["base"],
            "base_kind": git_info["base_kind"],
        },
        "workspace": {
            "dirty": workspace["dirty"],
            "staged": changes["staged"],
            "unstaged": changes["unstaged"],
            "new_files": [
                {k: item[k] for k in ("path", "kind", "size", "mtime_ns")}
                for item in new_files
            ],
        },
        "files": files,
        "skipped": skipped_list,
    }
    digest = hashlib.sha256(
        json.dumps(stable_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    snapshot_id = f"snap-{digest[:16]}"

    return {
        "schema_version": SCHEMA_VERSION,
        "snapshot_id": snapshot_id,
        "observed_at": observed_at,
        "unstable": unstable,
        "git": {
            **git_info,
            "changes": changes,
        },
        "workspace": workspace,
        "scope": {
            "root": root.name,
            "file_count": len(files),
            "new_file_count": len(new_files),
            "files": files,
            "new_files": new_files,
            "excluded_by_default": [
                "环境文件/凭据",
                "备份/日志/数据卷",
                "依赖/构建缓存",
                "报告输出目录(.local 等)",
                "符号链接/目录联接/越界路径",
            ],
        },
        "skipped": skipped_list,
        "tool_errors": tool_errors,
        "evidence_gaps": evidence_gaps,
        "online_checks": [
            {"name": "model", "status": "skipped", "reason": "M1 静态审计不调用模型"},
            {"name": "docker", "status": "skipped", "reason": "M1 静态审计不读取运行容器"},
        ],
        "contents": contents,
    }


def public_snapshot(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """返回不含内部 ``contents`` 的 JSON 可序列化快照。"""
    return {key: value for key, value in snapshot.items() if key != "contents"}


def workspace_fingerprint(repo_root: str | Path) -> str:
    """轻量工作区指纹（Git 状态）；供 CLI/测试检查扫描未修改工作区。"""
    root = Path(repo_root).expanduser().resolve()
    code, out, _ = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    payload = out if code == 0 else ""
    return hashlib.sha256(payload.encode("utf-8", errors="replace")).hexdigest()
