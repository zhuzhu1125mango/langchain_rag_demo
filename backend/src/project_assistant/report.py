"""只读报告生成（M1-03）：同一报告对象导出 JSON 与 Markdown。

M1 只做静态结构/变更/范围报告，不执行检查修复、不调用模型或 Docker。
退出码约定：0 无已证实问题且无证据缺口；1 有已证实问题；2 输入/工具错误（CLI 处理）；
3 必要证据缺失。四者并存时按 2、1、3、0 优先级取最高（本函数处理 1/3/0）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

# 允许范围内但未能读取/解析的跳过原因视为“必要证据缺失”（退出码 3）
EVIDENCE_GAP_REASONS = {
    "unparsable_encoding",
    "unparsable_python",
    "too_large",
    "read_error",
    "stat_error",
    "path_error",
    "path_traversal",
    "invalid_path",
}


def make_run_id(snapshot_id: str, now: Optional[datetime] = None) -> str:
    stamp = (now or datetime.now().astimezone()).strftime("%Y%m%d-%H%M%S")
    suffix = snapshot_id.removeprefix("snap-")[:4] if snapshot_id else "noid"
    return f"run-{stamp}-{suffix}"


def _config_defaults(snapshot: Dict[str, Any]) -> List[Dict[str, Any]]:
    """从 M1 内存快照中的 config.py 提取目标配置默认值（供 T02 无模型查询）。"""
    contents = snapshot.get("contents") or {}
    source_text = contents.get("backend/src/config.py")
    if not source_text:
        return []
    try:
        from src.project_assistant.checks.config import (
            CONFIG_PATH,
            TARGET_KEYS,
            parse_config_definitions,
        )

        defs = parse_config_definitions(source_text, path=CONFIG_PATH)
    except Exception:  # noqa: BLE001 —— 索引附加信息失败不拖垮报告
        return []
    out = []
    for key in TARGET_KEYS:
        item = defs.get(key)
        if not item:
            continue
        out.append(
            {
                "key": key,
                "value": item["value"],
                "annotation": item["annotation"],
                "locator": item["locator"],
                "literal_error": item["literal_error"],
            }
        )
    return out


def build_report(
    snapshot: Dict[str, Any],
    index: Dict[str, Any],
    *,
    run_id: str,
    config_checks: Optional[Dict[str, Any]] = None,
    runtime_checks: Optional[Dict[str, Any]] = None,
    handoff_checks: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """合并快照、索引与证据缺口；不修改输入对象。"""
    skipped = list(snapshot.get("skipped") or [])
    evidence_gaps: List[Dict[str, Any]] = list(snapshot.get("evidence_gaps") or [])
    tool_errors: List[Dict[str, Any]] = list(snapshot.get("tool_errors") or [])
    issues: List[Dict[str, Any]] = []
    if config_checks:
        for issue in config_checks.get("issues") or []:
            issues.append(
                {
                    "id": issue.get("id"),
                    "source": "config_check",
                    "summary": issue.get("reason") or "配置核对未通过",
                    "key": issue.get("key"),
                }
            )
        for unknown in config_checks.get("unknowns") or []:
            # 显式请求配置核对时，必要证据不足（无快照/旧提交/元数据不全/模板缺失等）
            # 必须计入证据缺口并触发退出码 3，不能只留在子检查里让总报告报 0。
            evidence_gaps.append(
                {
                    "kind": "config_evidence_gap",
                    "path": f"config:{unknown.get('key')}",
                    "reason": unknown.get("reason") or "config_check_unknown",
                }
            )

    if runtime_checks:
        for issue in runtime_checks.get("issues") or []:
            issues.append(
                {
                    "id": issue.get("id"),
                    "source": "runtime_check",
                    "summary": issue.get("summary") or issue.get("reason") or "运行证据核对未通过",
                    "reason": issue.get("reason"),
                }
            )
        for unknown in runtime_checks.get("unknowns") or []:
            evidence_gaps.append(
                {
                    "kind": "runtime_evidence_gap",
                    "path": f"runtime:{unknown.get('id')}",
                    "reason": unknown.get("reason") or "runtime_check_unknown",
                }
            )

    if handoff_checks:
        for issue in handoff_checks.get("issues") or []:
            issues.append(
                {
                    "id": issue.get("id"),
                    "source": "handoff_check",
                    "summary": issue.get("summary") or issue.get("reason") or "交接记录核对未通过",
                    "reason": issue.get("reason"),
                }
            )
        for unknown in handoff_checks.get("unknowns") or []:
            evidence_gaps.append(
                {
                    "kind": "handoff_evidence_gap",
                    "path": f"handoff:{unknown.get('id')}",
                    "reason": unknown.get("reason") or "handoff_check_unknown",
                }
            )

    known_skip = {(item.get("path"), item.get("reason")) for item in skipped}
    for error in index.get("parse_errors") or []:
        key = (error["path"], "unparsable_python")
        if key not in known_skip:
            skipped.append(
                {
                    "path": error["path"],
                    "reason": "unparsable_python",
                    "stage": "index",
                    "line": error.get("line"),
                    "detail": error.get("error"),
                }
            )
            known_skip.add(key)
        evidence_gaps.append(
            {
                "kind": "file_unparsable",
                "path": error["path"],
                "reason": error.get("error") or "unparsable_python",
                "line": error.get("line"),
            }
        )

    for item in snapshot.get("skipped") or []:
        reason = item.get("reason")
        if reason in EVIDENCE_GAP_REASONS:
            evidence_gaps.append(
                {
                    "kind": "file_evidence_gap",
                    "path": item.get("path"),
                    "reason": reason,
                }
            )

    # 去重排序，保证输出稳定
    deduped_gaps: Dict[tuple, Dict[str, Any]] = {}
    for gap in evidence_gaps:
        key = (
            gap.get("kind"),
            gap.get("path"),
            gap.get("reason"),
            gap.get("line"),
        )
        deduped_gaps.setdefault(key, gap)
    gaps_sorted = sorted(
        deduped_gaps.values(),
        key=lambda g: (str(g.get("kind")), str(g.get("path") or ""), str(g.get("reason") or "")),
    )
    skipped.sort(key=lambda item: (str(item.get("path") or ""), str(item.get("reason") or "")))

    # 退出码优先级：2 工具错误 > 1 已证实问题 > 3 必要证据缺失 > 0
    if tool_errors:
        exit_code = 2
    elif issues:
        exit_code = 1
    elif gaps_sorted:
        exit_code = 3
    else:
        exit_code = 0
    status = (
        "tool_error"
        if tool_errors
        else ("issues" if issues else ("missing_evidence" if gaps_sorted else "ok"))
    )

    public_git = {
        "available": snapshot["git"].get("available"),
        "head": snapshot["git"].get("head"),
        "head_subject": snapshot["git"].get("head_subject"),
        "base": snapshot["git"].get("base"),
        "base_kind": snapshot["git"].get("base_kind"),
        "error": snapshot["git"].get("error"),
    }
    return {
        "schema_version": 1,
        "report_id": run_id,
        "project_id": snapshot["scope"]["root"],
        "run_id": run_id,
        "observed_at": snapshot.get("observed_at"),
        "snapshot_id": snapshot["snapshot_id"],
        "unstable": bool(snapshot.get("unstable")),
        "exit_code": exit_code,
        "status": status,
        "git": public_git,
        "workspace": snapshot["workspace"],
        "changes": snapshot["git"]["changes"],
        "scope": snapshot["scope"],
        "index": index,
        "config_defaults": _config_defaults(snapshot),
        "config_checks": config_checks,
        "runtime_checks": runtime_checks,
        "handoff_checks": handoff_checks,
        "skipped": skipped,
        "evidence_gaps": gaps_sorted,
        "tool_errors": tool_errors,
        "issues": issues,
        "online_checks": snapshot.get("online_checks") or [],
    }


def _safe_cell(value: Any) -> str:
    text = str(value if value is not None else "")
    return text.replace("\r", " ").replace("\n", " ").replace("`", "'")


def _change_lines(entries: List[Dict[str, Any]]) -> List[str]:
    if not entries:
        return ["- （无）"]
    lines = []
    for entry in entries:
        old = entry.get("old_path")
        path = entry.get("path")
        suffix = f"（原 {_safe_cell(old)}）" if old else ""
        lines.append(f"- `{entry.get('status', '?')}` `{_safe_cell(path)}`{suffix}")
    return lines


def render_markdown(report: Dict[str, Any]) -> str:
    """把报告对象渲染为可读 Markdown（只引用报告已有字段）。"""
    git = report["git"]
    scope = report["scope"]
    out: List[str] = []
    out.append("# 知澜 · 只读项目审计报告")
    out.append("")
    out.append(f"- 报告 ID：`{report['run_id']}`")
    out.append(f"- 快照 ID：`{report['snapshot_id']}`")
    out.append(f"- 项目：`{_safe_cell(report['project_id'])}`")
    out.append(f"- 扫描时间：{report.get('observed_at')}")
    out.append(f"- 退出码 / 状态：`{report['exit_code']}` / `{report['status']}`")
    if report.get("unstable"):
        out.append("- **注意：扫描过程中工作区发生变化，本报告快照不稳定，请重扫。**")
    out.append("")

    out.append("## 1. 版本与工作区")
    out.append("")
    out.append(f"- Git 可用：{git.get('available')}")
    out.append(f"- HEAD：`{git.get('head')}` {('— ' + _safe_cell(git.get('head_subject'))) if git.get('head_subject') else ''}")
    out.append(f"- 比较基准：`{git.get('base')}`（{git.get('base_kind')}）")
    out.append(
        "- 工作区：dirty={dirty}，暂存 {staged} 项，未暂存 {unstaged} 项，允许展示的未跟踪新增 {new} 项".format(
            dirty=report["workspace"].get("dirty"),
            staged=report["workspace"].get("staged_count"),
            unstaged=report["workspace"].get("unstaged_count"),
            new=report["workspace"].get("untracked_allowed_count"),
        )
    )
    if git.get("error"):
        out.append(f"- Git 错误：`{_safe_cell(git.get('error'))}`")
    out.append("")

    out.append("## 2. 变更分组")
    out.append("")
    out.append("### 2.1 已提交（比较基准..HEAD）")
    out.extend(_change_lines(report["changes"].get("committed") or []))
    out.append("")
    out.append("### 2.2 暂存")
    out.extend(_change_lines(report["changes"].get("staged") or []))
    out.append("")
    out.append("### 2.3 未暂存")
    out.extend(_change_lines(report["changes"].get("unstaged") or []))
    out.append("")
    out.append("### 2.4 允许展示的未跟踪新增（只列路径，不读内容）")
    new_files = scope.get("new_files") or []
    if new_files:
        for item in new_files:
            out.append(f"- `{_safe_cell(item.get('path'))}`（{item.get('kind')}，{item.get('size')} 字节）")
    else:
        out.append("- （无）")
    out.append("")

    out.append("## 3. 扫描范围与跳过")
    out.append("")
    out.append(f"- 纳入文件：{scope.get('file_count', 0)} 个；默认排除：{'、'.join(scope.get('excluded_by_default') or [])}")
    files = scope.get("files") or []
    if files:
        for item in files:
            line = f"- `{_safe_cell(item.get('path'))}`（{item.get('kind')}，{item.get('size')} 字节，{item.get('line_count')} 行）"
            if item.get("template_keys") is not None:
                line += f"；模板键：{', '.join(item['template_keys']) or '（无）'}"
            out.append(line)
    else:
        out.append("- （无纳入内容文件）")
    out.append("")
    out.append("### 3.1 跳过项")
    skipped = report.get("skipped") or []
    if skipped:
        for item in skipped:
            detail = f"（{item.get('detail')}）" if item.get("detail") else ""
            out.append(f"- `{_safe_cell(item.get('path'))}`：{item.get('reason')}{detail}")
    else:
        out.append("- （无）")
    out.append("")
    out.append("### 3.2 在线检查（M1 静态模式）")
    for item in report.get("online_checks") or []:
        out.append(f"- {item.get('name')}：{item.get('status')}（{item.get('reason')}）")
    out.append("")

    out.append("## 4. 结构索引")
    out.append("")
    out.append("### 4.1 Markdown 标题")
    md = report["index"].get("markdown") or []
    if md:
        for item in md:
            out.append(f"- `{_safe_cell(item['path'])}`")
            headings = item.get("headings") or []
            if not headings:
                out.append("  - （无标题）")
            for heading in headings:
                out.append(
                    f"  - L{heading['line']}–L{heading['end_line']} H{heading['level']} {_safe_cell(heading['title'])}"
                )
    else:
        out.append("- （无）")
    out.append("")
    config_defaults = report.get("config_defaults") or []
    if config_defaults:
        out.append("### 4.2 配置默认值（源码静态解析）")
        for item in config_defaults:
            out.append(
                f"- `{_safe_cell(item.get('key'))}` = `{_safe_cell(item.get('value'))}`（{_safe_cell(item.get('locator'))}）"
            )
        out.append("")

    checks = (report.get("config_checks") or {}).get("checks") or []
    if checks:
        cc = report["config_checks"]
        summary = cc.get("summary") or {}
        out.append("### 4.3 配置核对结果（M2-01 静态 + 脱敏快照）")
        out.append("")
        out.append(
            "- 汇总：ok={} issue={} unknown={} skipped={}；目标环境={}；当前 HEAD={}".format(
                summary.get("ok", 0),
                summary.get("issue", 0),
                summary.get("unknown", 0),
                summary.get("skipped", 0),
                _safe_cell(cc.get("expected_environment") or "（未指定）"),
                _safe_cell(cc.get("current_head") or "（未知）"),
            )
        )
        if cc.get("snapshot_provided"):
            out.append("- 脱敏配置快照：已提供")
        else:
            out.append("- 脱敏配置快照：未提供（当前生效值未知）")
        for check in checks:
            out.append(
                f"- `{_safe_cell(check.get('key'))}`：**{check.get('status')}** — {_safe_cell(check.get('summary'))}"
            )
            if check.get("reason"):
                out.append(f"  - 原因：{_safe_cell(check.get('reason'))}")
            if check.get("next"):
                out.append(f"  - 下一步：{_safe_cell(check.get('next'))}")
            snap = check.get("snapshot") or {}
            if snap.get("conflict"):
                out.append(
                    "  - 冲突：实际值待核实（声明 {} vs 运行快照 {}）".format(
                        _safe_cell(snap.get("declared_value")),
                        _safe_cell(snap.get("value")),
                    )
                )
        out.append("")

    out.append("### 4.4 Python 结构索引概览（完整定义与调用见 report.json）")
    py = report["index"].get("python") or []
    if py:
        for item in py:
            definitions = item.get("definitions") or []
            calls = item.get("calls") or []
            uncertain = item.get("uncertain_calls") or []
            out.append(
                f"- `{_safe_cell(item['path'])}`：定义 {len(definitions)}，直接调用 {len(calls)}，不确定 {len(uncertain)}"
            )
            for call in uncertain:
                out.append(
                    f"  - 不确定调用 L{call['line']}（{call['kind']}，caller `{_safe_cell(call['caller'])}`）：`{_safe_cell(call['expression'])}`"
                )
        parse_errors = report["index"].get("parse_errors") or []
        if parse_errors:
            out.append("")
            out.append("解析失败：")
            for err in parse_errors:
                out.append(
                    f"- `{_safe_cell(err['path'])}` L{err.get('line') or '?'}：{_safe_cell(err.get('error'))}"
                )
    else:
        out.append("- （无）")
    out.append("")

    runtime = report.get("runtime_checks")
    if runtime:
        runtime_list = runtime.get("checks") or []
        runtime_summary = runtime.get("summary") or {}
        out.append("### 4.5 运行证据核对（M2-02 静态 + 脱敏运行快照）")
        out.append("")
        out.append(
            "- 汇总：ok={} issue={} unknown={} skipped={}；当前 HEAD={}；目标环境={}".format(
                runtime_summary.get("ok", 0),
                runtime_summary.get("issue", 0),
                runtime_summary.get("unknown", 0),
                runtime_summary.get("skipped", 0),
                _safe_cell(runtime.get("current_head") or "（未知）"),
                _safe_cell(runtime.get("expected_environment") or "（未指定）"),
            )
        )
        out.append(
            "- 运行快照：{}；测试摘要：{}".format(
                "已提供" if runtime.get("runtime_snapshot_provided") else "未提供",
                "已提供" if runtime.get("test_summary_provided") else "未提供",
            )
        )
        rs_meta = runtime.get("runtime_snapshot") or {}
        ts_meta = runtime.get("test_summary") or {}
        if rs_meta.get("synthetic") or ts_meta.get("synthetic"):
            out.append("- 数据来源：合成夹具（仅用于离线回归，不代表当前运行）")
        if rs_meta:
            out.append(
                "- 运行快照元数据：`{}`，环境={}，采集时间={}，secrets_redacted={}".format(
                    _safe_cell(rs_meta.get("snapshot_id") or "（未知）"),
                    _safe_cell(rs_meta.get("environment") or "（未知）"),
                    _safe_cell(rs_meta.get("observed_at") or "（未知）"),
                    _safe_cell(rs_meta.get("secrets_redacted")),
                )
            )
        for check in runtime_list:
            out.append(
                f"- `{_safe_cell(check.get('id'))}`：**{check.get('status')}** — {_safe_cell(check.get('summary'))}"
            )
            if check.get("reason"):
                out.append(f"  - 原因：{_safe_cell(check.get('reason'))}")
            if check.get("next"):
                out.append(f"  - 下一步：{_safe_cell(check.get('next'))}")
            facts = check.get("facts") or {}
            if facts:
                fact_text = "，".join(
                    f"{_safe_cell(key)}={_safe_cell(value) if value is not None else 'unknown'}"
                    for key, value in facts.items()
                )
                out.append(f"  - 事实：{fact_text}")
            version = check.get("version") or {}
            if any(value is not None for value in version.values()):
                version_text = "，".join(
                    f"{_safe_cell(key)}={_safe_cell(value) if value is not None else 'unknown'}"
                    for key, value in version.items()
                )
                out.append(f"  - 版本：{version_text}")
            for record in check.get("records") or []:
                line = (
                    f"  - 测试记录 #{record.get('index')}：run_id={_safe_cell(record.get('run_id'))}，"
                    f"commit={_safe_cell(record.get('commit'))}，environment={_safe_cell(record.get('environment'))}，"
                    f"status={_safe_cell(record.get('status'))}，unit={_safe_cell(record.get('unit'))}，"
                    f"integration={_safe_cell(record.get('integration'))}"
                )
                if record.get("skip_reason"):
                    line += f"（跳过原因：{_safe_cell(record.get('skip_reason'))}）"
                out.append(line)
        out.append("")

    handoff = report.get("handoff_checks")
    if handoff:
        handoff_list = handoff.get("checks") or []
        handoff_summary = handoff.get("summary") or {}
        out.append("### 4.6 交接记录核对（M2-02a 静态 + 脱敏交接记录）")
        out.append("")
        out.append(
            "- 汇总：ok={} issue={} unknown={} skipped={}；记录数={}；当前 HEAD={}".format(
                handoff_summary.get("ok", 0),
                handoff_summary.get("issue", 0),
                handoff_summary.get("unknown", 0),
                handoff_summary.get("skipped", 0),
                handoff.get("record_count", 0),
                _safe_cell(handoff.get("current_head") or "（未知）"),
            )
        )
        if handoff.get("synthetic"):
            out.append("- 数据来源：合成夹具（仅用于离线回归，不代表真实交接结论）")
        if handoff.get("project"):
            out.append(f"- 项目：{_safe_cell(handoff.get('project'))}")

        def _record_line(prefix: str, record: Dict[str, Any]) -> str:
            return (
                f"  - {prefix} {_safe_cell(record.get('id'))}"
                f"（{_safe_cell(record.get('observed_at'))}，status={_safe_cell(record.get('status'))}）："
                f"{_safe_cell(record.get('statement'))}"
            )

        for check in handoff_list:
            label = check.get("topic") or "（全部）"
            out.append(
                f"- `{_safe_cell(check.get('id'))}`「{_safe_cell(label)}」：**{check.get('status')}** — {_safe_cell(check.get('summary'))}"
            )
            if check.get("reason"):
                out.append(f"  - 原因：{_safe_cell(check.get('reason'))}")
            if check.get("next"):
                out.append(f"  - 下一步：{_safe_cell(check.get('next'))}")
            facts = check.get("facts") or {}
            if facts:
                fact_text = "，".join(
                    f"{_safe_cell(key)}={_safe_cell(value) if value is not None else 'unknown'}"
                    for key, value in facts.items()
                )
                out.append(f"  - 事实：{fact_text}")
            version = check.get("version") or {}
            if any(value is not None for value in version.values()):
                version_text = "，".join(
                    f"{_safe_cell(key)}={_safe_cell(value) if value is not None else 'unknown'}"
                    for key, value in version.items()
                )
                out.append(f"  - 版本：{version_text}")
            if check.get("current"):
                out.append(_record_line("当前记录", check["current"]))
            for record in check.get("history") or []:
                out.append(_record_line("历史记录", record))
            for record in check.get("candidates") or []:
                out.append(_record_line("候选记录（未决）", record))
        out.append("")

    out.append("## 5. 证据缺口与已证实问题")
    out.append("")
    out.append("### 5.0 工具错误（优先级最高，退出码 2）")
    t_errors = report.get("tool_errors") or []
    if t_errors:
        for err in t_errors:
            out.append(
                f"- [{err.get('tool')}] `{_safe_cell(err.get('command'))}`：{_safe_cell(err.get('reason'))}"
            )
    else:
        out.append("- （无）")
    out.append("")
    out.append("### 5.1 证据缺口")
    gaps = report.get("evidence_gaps") or []
    if gaps:
        for gap in gaps:
            loc = f" `{_safe_cell(gap.get('path'))}`" if gap.get("path") else ""
            line = f"- [{gap.get('kind')}]{loc}：{_safe_cell(gap.get('reason'))}"
            if gap.get("line"):
                line += f"（L{gap.get('line')}）"
            out.append(line)
    else:
        out.append("- （无）")
    out.append("")
    out.append("### 5.2 已证实问题")
    issues = report.get("issues") or []
    if issues:
        for issue in issues:
            out.append(f"- {issue.get('id')}: {_safe_cell(issue.get('summary'))}")
    else:
        out.append("- （M1 静态审计未执行问题判定，无已证实问题）")
    out.append("")
    return "\n".join(out)
