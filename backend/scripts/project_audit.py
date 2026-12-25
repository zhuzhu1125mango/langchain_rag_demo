#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""M1 只读项目审计命令行入口。

用法（仓库根目录或 backend/ 下均可）::

    cd backend
    python -m scripts.project_audit --repo .. --out ../.local/project-assistant
    python -m scripts.project_audit --repo .. --out ../.local/project-assistant \\
        --config-snapshot <脱敏配置快照.json> --runtime-snapshot <脱敏运行快照.json> \\
        --test-summary <脱敏测试摘要.json> --handoff-records <脱敏交接记录.json>

只写 ``<out>/<run_id>/report.json`` 与 ``report.md``；不导入/执行目标项目，
不启动 Docker/模型，不访问网络。

退出码：0 检查完成且无已证实问题；1 有已证实问题；2 输入或工具错误；
3 必要证据缺失（多个并存按 2、1、3、0 优先级）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from src.project_assistant.checks.config import ConfigCheckError, build_config_checks
from src.project_assistant.checks.handoff import HandoffCheckError, build_handoff_checks
from src.project_assistant.checks.runtime import (
    RuntimeCheckError,
    build_runtime_checks,
)
from src.project_assistant.index import build_index
from src.project_assistant.report import build_report, make_run_id, render_markdown
from src.project_assistant.snapshot import SnapshotError, build_snapshot


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="知澜只读项目审计（M1）")
    parser.add_argument("--repo", default="..", help="待扫描项目根目录（默认 ..）")
    parser.add_argument(
        "--out",
        default="../.local/project-assistant",
        help="独立输出目录（默认 ../.local/project-assistant）",
    )
    parser.add_argument("--base", default=None, help="比较基准提交（缺省为 HEAD~1）")
    parser.add_argument("--run-id", default=None, help="显式指定运行目录名（测试用）")
    parser.add_argument(
        "--config-snapshot",
        default=None,
        help="可选：维护者提供的脱敏配置快照 JSON（M2-01 配置核对）",
    )
    parser.add_argument(
        "--environment",
        default="prod",
        help="目标环境（默认 prod；用于校验脱敏配置快照的 environment）",
    )
    parser.add_argument(
        "--runtime-snapshot",
        default=None,
        help="可选：维护者提供的脱敏运行快照 JSON（M2-02 版本与运行证据）",
    )
    parser.add_argument(
        "--test-summary",
        default=None,
        help="可选：维护者提供的脱敏测试摘要 JSON（M2-02 测试通过/跳过分列）",
    )
    parser.add_argument(
        "--handoff-records",
        default=None,
        help="可选：维护者提供的脱敏交接记录 JSON（M2-02a 历史结论/复核/撤销核对）",
    )
    return parser


def _write_files(out_dir: Path, report: dict, markdown: str) -> None:
    out_dir.mkdir(parents=True, exist_ok=False)
    (out_dir / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (out_dir / "report.md").write_text(markdown, encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        snapshot = build_snapshot(args.repo, base=args.base)
        index = build_index(snapshot)
        run_id = args.run_id or make_run_id(snapshot["snapshot_id"])
        config_checks = None
        if args.config_snapshot is not None:
            config_checks = build_config_checks(
                args.repo,
                snapshot,
                config_snapshot=args.config_snapshot,
                expected_environment=args.environment,
            )
        runtime_checks = None
        if args.runtime_snapshot is not None or args.test_summary is not None:
            runtime_checks = build_runtime_checks(
                args.repo,
                snapshot,
                runtime_snapshot=args.runtime_snapshot,
                test_summary=args.test_summary,
                expected_environment=args.environment,
            )
        handoff_checks = None
        if args.handoff_records is not None:
            handoff_checks = build_handoff_checks(
                args.repo,
                snapshot,
                handoff_records=args.handoff_records,
                expected_environment=args.environment,
            )
        report = build_report(
            snapshot,
            index,
            run_id=run_id,
            config_checks=config_checks,
            runtime_checks=runtime_checks,
            handoff_checks=handoff_checks,
        )
        markdown = render_markdown(report)
        out_root = Path(args.out).expanduser().resolve()
        target = out_root / run_id
        if target.exists():
            print(f"错误：输出目录已存在，拒绝覆盖: {target}", file=sys.stderr)
            return 2
        _write_files(target, report, markdown)
        # build_report 只含公开字段，不把内部临时 contents 写入 report.json
    except (SnapshotError, ConfigCheckError, RuntimeCheckError, HandoffCheckError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"错误：写入或读取失败: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # 工具错误按 2 返回，不把堆栈/敏感路径抛给用户
        print(f"错误：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(
        f"报告已生成: {target} (snapshot_id={snapshot['snapshot_id']}, exit_code={report['exit_code']})"
    )
    return int(report["exit_code"])


if __name__ == "__main__":
    sys.exit(main())
