#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""M2-04 带引用追问 · 真实本地模型评测（独立运行，不进入 CI 强制门禁）。

只走本地模型（复用模型注册表 + 本地模型门禁，禁止外部降级），逐条运行
qa_acceptance_v1.jsonl 或指定题集，由服务端引用校验判定并统计：
- expected_matched：状态、接受/拒绝 ID、引用定位、缺失提示、证据数量是否命中预期；
- accept_unsupported_claims：必须为 0（服务端校验永不接受无依据结论）；
- forbidden_phrases_absent：禁止措辞不得出现在安全答案中；
- rejected_citations / status_ok / status_unknown / average_latency_ms。

无本地模型时明确报错退出，不静默改用外部模型或伪造通过。

用法：
    cd backend
    .venv/Scripts/python.exe -m scripts.eval_project_assistant_qa \
        --cases tests/fixtures/project_assistant/qa_acceptance_v1.jsonl \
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
from src.project_assistant.qa_eval import build_eval_row, summarize_eval
from src.project_assistant.qa_prompt import build_qa_messages

BACKEND_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CASES = (
    BACKEND_ROOT
    / "tests"
    / "fixtures"
    / "project_assistant"
    / "qa_acceptance_v1.jsonl"
)


def load_cases(path: Path) -> List[Dict[str, Any]]:
    cases: List[Dict[str, Any]] = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{line_no} 不是有效 JSON: {exc}") from exc
        if not isinstance(case, dict) or not case.get("id") or not case.get("question"):
            raise ValueError(f"{path}:{line_no} 缺少 id/question")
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
    gate = LocalModelGate()
    resolved, llm = gate.select(model_id)
    rows: List[Dict[str, Any]] = []
    for case in cases:
        evidence = normalize_evidence(case.get("evidence") or [])
        messages = build_qa_messages(case["question"], evidence, [])
        started = time.perf_counter()
        try:
            response = await llm.ainvoke(messages)
            raw_output = _response_text(response)
        except Exception as exc:  # noqa: BLE001 —— 记录错误并继续，汇总 errors 计数
            latency_ms = int((time.perf_counter() - started) * 1000)
            rows.append(
                {
                    "id": case.get("id"),
                    "maps_to": case.get("maps_to"),
                    "question": case.get("question"),
                    "status": "error",
                    "accepted": False,
                    "action": "",
                    "reason": "model_invocation_failed",
                    "cited_ids": [],
                    "rejected_ids": [],
                    "citations": [],
                    "missing_evidence_hint": True,
                    "accept_unsupported_claims": False,
                    "preserve_verifiable_evidence": True,
                    "answer": "",
                    "expected_matched": False,
                    "forbidden_phrases_absent": True,
                    "latency_ms": latency_ms,
                    "error": type(exc).__name__,
                }
            )
            continue
        latency_ms = int((time.perf_counter() - started) * 1000)
        rows.append(build_eval_row(case, raw_output, latency_ms=latency_ms))
    return model_descriptor(resolved), rows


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
        f"cases={metrics['total_cases']} matched={metrics['expected_matched']} "
        f"ok={metrics['status_ok']} unknown={metrics['status_unknown']} "
        f"rejected_citations={metrics['rejected_citations']} "
        f"unsupported_accepted={metrics['accept_unsupported_claims']} "
        f"avg_latency_ms={metrics['average_latency_ms']} model={model['id']}"
    )
    print(f"report={out_path}")
    return 0 if metrics["expected_matched"] == metrics["total_cases"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="M2-04 带引用追问真实本地模型评测（独立运行，不进入 CI 门禁）"
    )
    parser.add_argument(
        "--cases",
        default=str(DEFAULT_CASES),
        help="题集 JSONL（默认 qa_acceptance_v1.jsonl）",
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
