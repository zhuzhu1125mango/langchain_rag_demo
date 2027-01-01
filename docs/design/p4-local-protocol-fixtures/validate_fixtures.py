#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P4 合成素材验收集离线校验（只读本地文件，不发起任何网络请求）。

校验内容：
1. manifest.json 可解析，列出的夹具文件全部存在，且目录内夹具均已登记；
2. 全部 .json 可解析、.yaml/.yml 在 PyYAML 可用时可解析；结构化夹具带 synthetic:true；
3. 安全扫描：夹具中出现的 http(s) URL 主机仅允许 loopback 与 RFC 2606 .invalid 保留域名；
   不允许高置信度密钥形态（合成占位值显式放行）；邮箱仅允许 .invalid；
4. manifest 验收项字段完整且引用的夹具存在；
5. 同级两份 P4 设计文档中的相对 Markdown 链接目标存在（锚点跳过）。

用法：
    python validate_fixtures.py
退出码：0 全部通过；1 存在错误；2 环境缺少解析 YAML 所需依赖。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent
DESIGN_DIR = ROOT.parent
REPO_ROOT = DESIGN_DIR.parent.parent

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
ALLOWED_SUFFIXES = (".invalid",)
SYNTHETIC_MARKERS = ("SYNTHETIC", "PLACEHOLDER", "REDACTED", "EXAMPLE")

URL_RE = re.compile(r"https?://[^\s\"'`<>）)\\]+", re.IGNORECASE)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"Bearer\s+([A-Za-z0-9._-]{12,})"),
]
MARKDOWN_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")

STRUCTURED_SUFFIXES = {".json", ".yaml", ".yml"}
SKIP_FILES = {"validate_fixtures.py", "manifest.json", "scenarios.yaml"}


def _host_allowed(host: str) -> bool:
    host = (host or "").lower().strip("[]")
    if host in LOOPBACK_HOSTS:
        return True
    return any(host.endswith(suffix) for suffix in ALLOWED_SUFFIXES)


def _secret_allowed(matched: str) -> bool:
    upper = matched.upper()
    return any(marker in upper for marker in SYNTHETIC_MARKERS)


def _scan_text(path: Path, errors: list[str]) -> None:
    text = path.read_text(encoding="utf-8")

    for raw_url in URL_RE.findall(text):
        url = raw_url.rstrip(".,;:!?)")
        try:
            host = urlsplit(url).hostname or ""
        except ValueError:
            errors.append(f"{path.relative_to(ROOT)}: URL 无法解析: {url!r}")
            continue
        if not _host_allowed(host):
            errors.append(
                f"{path.relative_to(ROOT)}: 非允许主机的 URL（仅 loopback/.invalid）: {url}"
            )

    for email in EMAIL_RE.findall(text):
        domain = email.rsplit("@", 1)[-1].lower()
        if not domain.endswith(".invalid"):
            errors.append(f"{path.relative_to(ROOT)}: 非保留域名邮箱: {email}")

    for pattern in SECRET_PATTERNS:
        for match in pattern.finditer(text):
            token = match.group(1) if match.groups() else match.group(0)
            if not _secret_allowed(token):
                errors.append(
                    f"{path.relative_to(ROOT)}: 疑似真实密钥形态（请改用合成占位值）: "
                    f"{match.group(0)[:12]}..."
                )


def _load_yaml():
    try:
        import yaml  # type: ignore
    except ImportError:
        return None
    return yaml.safe_load


def _check_markdown_links(errors: list[str]) -> list[str]:
    checked: list[str] = []
    for md_path in sorted(DESIGN_DIR.glob("p4-local-*.md")):
        text = md_path.read_text(encoding="utf-8")
        for target in MARKDOWN_LINK_RE.findall(text):
            target = target.strip()
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            path_part = target.split("#", 1)[0]
            if not path_part:
                continue
            resolved = (md_path.parent / unquote(path_part)).resolve()
            checked.append(f"{md_path.name} -> {path_part}")
            if not resolved.exists():
                errors.append(
                    f"{md_path.relative_to(DESIGN_DIR)}: 相对链接目标不存在: {target}"
                )
    return checked


def main() -> int:
    errors: list[str] = []
    warnings: list[str] = []

    manifest_path = ROOT / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[FAIL] manifest.json 无法解析: {exc}")
        return 1

    if manifest.get("synthetic") is not True:
        errors.append("manifest.json 必须标记 synthetic: true")

    listed: dict[str, dict] = {}
    for item in manifest.get("files", []):
        fid = item.get("id")
        rel = item.get("path")
        if not fid or not rel:
            errors.append(f"manifest.files 条目缺少 id/path: {item!r}")
            continue
        if fid in listed:
            errors.append(f"manifest 文件 id 重复: {fid}")
        listed[fid] = item
        if not (ROOT / rel).is_file():
            errors.append(f"manifest 列出的夹具不存在: {rel}")

    # 目录内实际夹具与清单双向核对。
    actual_files = {
        p.relative_to(ROOT).as_posix()
        for p in ROOT.rglob("*")
        if p.is_file() and p.name not in SKIP_FILES
    }
    listed_paths = {item.get("path") for item in manifest.get("files", [])}
    for rel in sorted(actual_files - listed_paths):
        errors.append(f"夹具文件未在 manifest.files 登记: {rel}")
    for rel in sorted(listed_paths - actual_files):
        errors.append(f"manifest 登记了不存在的文件: {rel}")

    yaml_loader = _load_yaml()
    yaml_files = [p for p in ROOT.rglob("*") if p.is_file() and p.suffix in {".yaml", ".yml"}]
    if yaml_files and yaml_loader is None:
        print("[FAIL] 存在 YAML 夹具但当前 Python 缺少 PyYAML；请用含 PyYAML 的解释器运行，"
              "或 pip install pyyaml 后重试。")
        return 2

    parsed_count = 0
    for path in sorted(p for p in ROOT.rglob("*") if p.is_file()):
        rel = path.relative_to(ROOT).as_posix()
        if path.suffix == ".json":
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                errors.append(f"{rel}: JSON 解析失败: {exc}")
                continue
            parsed_count += 1
            if isinstance(data, dict) and data.get("synthetic") is not True:
                errors.append(f"{rel}: 结构化夹具必须包含 \"synthetic\": true")
        elif path.suffix in {".yaml", ".yml"}:
            try:
                data = yaml_loader(path.read_text(encoding="utf-8"))
            except Exception as exc:  # noqa: BLE001 - 校验脚本需汇总全部解析错误
                errors.append(f"{rel}: YAML 解析失败: {exc}")
                continue
            parsed_count += 1
            if isinstance(data, dict) and data.get("synthetic") is not True:
                errors.append(f"{rel}: 结构化夹具必须包含 synthetic: true")
        elif path.suffix == ".txt":
            if "synthetic" not in path.read_text(encoding="utf-8").lower():
                errors.append(f"{rel}: 原始响应夹具缺少 synthetic 标记")

        if path.suffix in {".json", ".yaml", ".yml", ".txt", ".md"}:
            _scan_text(path, errors)

    # 验收项完整性与引用。
    checks = manifest.get("acceptance_checks", [])
    if len(checks) < 10:
        errors.append(f"acceptance_checks 数量过少（{len(checks)}），至少覆盖任务要求项")
    check_ids: set[str] = set()
    valid_fixture_ids = set(listed) | {"ALL"}
    for check in checks:
        cid = check.get("id")
        if not cid:
            errors.append(f"验收项缺少 id: {check!r}")
            continue
        if cid in check_ids:
            errors.append(f"验收项 id 重复: {cid}")
        check_ids.add(cid)
        for field in ("title", "expectation", "status"):
            if not check.get(field):
                errors.append(f"{cid}: 缺少字段 {field}")
        refs = check.get("fixture_ids", [])
        if not refs:
            errors.append(f"{cid}: 缺少 fixture_ids")
        for ref in refs:
            if ref not in valid_fixture_ids:
                errors.append(f"{cid}: 引用了不存在的夹具 id: {ref}")

    md_links = _check_markdown_links(errors)

    print(f"[scan] 夹具目录: {ROOT}")
    print(f"[scan] 登记夹具: {len(listed)}；实际文件: {len(actual_files)}；"
          f"解析结构化文件: {parsed_count}；验收项: {len(checks)}；Markdown 链接: {len(md_links)}")
    if warnings:
        for warn in warnings:
            print(f"[WARN] {warn}")
    if errors:
        for err in errors:
            print(f"[FAIL] {err}")
        print(f"\n结果: {len(errors)} 个错误")
        return 1

    print("[OK] 全部夹具可解析、已登记，URL 仅 loopback/.invalid，无高置信密钥形态；"
          "验收项引用完整；文档相对链接存在。脚本未发起任何网络请求。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
