#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""M2-04 带引用追问 · 真实本地模型评测（独立运行，不进入 CI 强制门禁）。

只走本地模型（复用模型注册表 + 本地模型门禁，禁止外部降级），逐题运行指定
JSONL 题集（默认真实问答集 `qa_live_v1.jsonl`；`qa_acceptance_v1.jsonl` 是
服务端引用规则解析集，只用于确定性单测，不用于给生成质量打分）。

分开统计且分别影响退出码：
- 引用合法性：服务端校验是否接受/拒绝预期、是否存在非法引用、是否接受无依据结论；
- 事实正确性：按题目标注的 required_facts / forbidden_claims / requires_refusal
  检查模型原始输出；没有核验标注的题目标为 unverified，不算通过；
- 禁止措辞：展示答案与原始输出命中禁止结论的数量必须为 0；
- 模型来源：与 Web 启动流程一致，先尝试从数据库加载模型注册表再交给本地门禁，
  报告记录实际模型 ID / Provider / 上游模型名，不能只写一个泛化标签。

用法：
    cd backend
    .venv/Scripts/python.exe -m scripts.eval_project_assistant_qa \
        --cases tests/fixtures/project_assistant/qa_live_v1.jsonl \
        --out ../.local/project-assistant/m2-04-live-eval.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.project_assistant.evidence import normalize_evidence
from src.project_assistant.model_gate import (
    LocalModelGate,
    LocalModelGateError,
    model_descriptor,
)
from src.project_assistant.qa_eval import (
    build_error_row,
    build_eval_row,
    summarize_eval,
    validate_verification_spec,
)
from src.project_assistant.qa_prompt import build_qa_messages

BACKEND_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = BACKEND_ROOT / "tests" / "fixtures" / "project_assistant"
DEFAULT_CASES = FIXTURE_DIR / "qa_live_v1.jsonl"


async def load_registry_like_web() -> bool:
    """与 Web 启动流程一致：优先从数据库加载模型注册表，失败回退文件/env。"""
    from src.services.model_manager import model_manager

    return bool(await model_manager.load_from_db())


def load_cases(path: Path) -> List[Dict[str, Any]]:
    cases: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{line_no} 不是有效 JSON: {exc}") from exc
        if not isinstance(case, dict) or not case.get("id") or not case.get("question"):
            raise ValueError(f"{path}:{line_no} 缺少 id/question")
        case_id = str(case["id"])
        if case_id in seen_ids:
            raise ValueError(f"{path}:{line_no} 题目 id 重复: {case_id}")
        seen_ids.add(case_id)
        try:
            validate_verification_spec(case.get("verification"))
        except ValueError as exc:
            raise ValueError(f"{path}:{line_no} verification 标注非法: {exc}") from exc
        cases.append(case)
    if not cases:
        raise ValueError(f"{path} 没有可用题目")
    return cases


def _response_text(response: Any) -> str:
    content = getattr(response, "content", response)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "".join(parts)
    return "" if content is None else str(content)


async def run_live(
    cases: List[Dict[str, Any]], *, model_id: Optional[str] = None
) -> tuple[Dict[str, Any], List[Dict[str, Any]]]:
    db_loaded = await load_registry_like_web()
    gate = LocalModelGate()
    resolved, llm = gate.select(model_id)
    model_info = {
        **model_descriptor(resolved),
        "provider_id": resolved.provider.id,
        "provider_type": resolved.provider.type,
        "upstream_model": resolved.model.model,
        "registry_source": "database" if db_loaded else "file_or_env",
    }
    rows: List[Dict[str, Any]] = []
    for case in cases:
        evidence = normalize_evidence(case.get("evidence") or [])
        messages = build_qa_messages(case["question"], evidence, [])
        started = time.perf_counter()
        try:
            response = await llm.ainvoke(messages)
            raw_output = _response_text(response)
        except Exception as exc:  # noqa: BLE001 —— 记录错误并继续，errors 计数
            latency_ms = int((time.perf_counter() - started) * 1000)
            rows.append(
                build_error_row(
                    case,
                    latency_ms=latency_ms,
                    error=type(exc).__name__,
                )
            )
            continue
        latency_ms = int((time.perf_counter() - started) * 1000)
        rows.append(build_eval_row(case, raw_output, latency_ms=latency_ms))
    return model_info, rows


async def main_async(args: argparse.Namespace) -> int:
    try:
        cases = load_cases(Path(args.cases))
    except (OSError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    if args.limit and args.limit > 0:
        cases = cases[: args.limit]

    try:
        model, rows = await run_live(cases, model_id=args.model_id)
    except LocalModelGateError as exc:
        print(f"错误：本地模型不可用（{exc.code}）：{exc}", file=sys.stderr)
        return 2

    metrics = summarize_eval(rows)
    payload = {
        "schema_version": 1,
        "mode": "live_local_model",
        "ci_gate": False,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "cases_path": str(Path(args.cases)),
        "model": model,
        "policy": {"local_only": True, "external_fallback_allowed": False},
        "metrics": metrics,
        "rows": rows,
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"cases={metrics['total_cases']} parser={metrics['expected_matched']}/{metrics['parser_cases']} "
        f"fact_pass={metrics['fact_passed']}/{metrics['fact_checked']} "
        f"fact_fail={metrics['fact_failed']} unverified={metrics['fact_unverified']} "
        f"forbidden_violations={metrics['forbidden_phrase_violations']} "
        f"invalid_citations={metrics['invalid_citation_cases']} "
        f"fully_passed={metrics['fully_passed']}/{metrics['total_cases']} "
        f"overall_pass={metrics['overall_pass']} "
        f"avg_latency_ms={metrics['average_latency_ms']} model={model['id']} "
        f"provider={model.get('provider_id')} upstream={model.get('upstream_model')} "
        f"registry={model.get('registry_source')}"
    )
    print(f"report={out_path}")
    return 0 if metrics["overall_pass"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="M2-04 带引用追问真实本地模型评测（独立运行，不进入 CI 门禁）"
    )
    parser.add_argument(
        "--cases",
        default=str(DEFAULT_CASES),
        help="题集 JSONL（默认真实问答集 qa_live_v1.jsonl）",
    )
    parser.add_argument(
        "--out",
        default="../.local/project-assistant/m2-04-live-eval.json",
        help="输出 JSON 报告路径",
    )
    parser.add_argument("--model-id", default=None, help="显式选择本地模型 id（可选）")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 题（0=全部）")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
