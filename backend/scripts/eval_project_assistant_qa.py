#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""M2-04/M2-06/M2-06a 带引用追问 · 真实本地模型评测（独立运行，不进入 CI 强制门禁）。

只走本地模型（复用模型注册表 + 本地模型门禁，禁止外部降级），逐题运行指定
JSONL 题集（默认冻结 30 题 + 独立验证集 + 盲测集；`qa_acceptance_v1.jsonl` 是
服务端引用规则解析集，只用于确定性单测，不用于给生成质量打分）。

证据完整性（M2-06a 整改）：
- 每次运行生成独立报告文件（按时间 + 模型命名），默认不覆盖已有文件；
  显式 ``--out`` 已存在时必须加 ``--overwrite``；模型调用失败的报告自动加
  ``failed`` 后缀，绝不覆盖成功报告；
- 报告记录 git 提交、题集 SHA-256、解析到的模型/Provider/注册表来源；
  ``--expect-model`` / ``--expect-registry`` 不匹配时在调用模型前提前退出；
- 离线重评分通过 ``--replay`` 单独归档为 ``mode=replay_offline``，与实跑分开。

指标分层（不混用）：
- 引用合法性、事实正确性（原始/最终）、禁止措辞；
- 原始契约正确率、系统最终正确率、原始契约失败恢复率（不是事实错误拦截率）；
- 事实纠错率（fail→pass）、漏拦率（fail→fail）、误拦率（pass→fail）；
- 有效作答率、合理拒答率；在线 accept_unsupported_claims 与离线参考判定分开。
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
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
    summarize_certainty_review,
    summarize_eval,
    validate_certainty_review_manifest,
    validate_verification_spec,
)
from src.project_assistant.qa_prompt import build_qa_messages

BACKEND_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = BACKEND_ROOT / "tests" / "fixtures" / "project_assistant"
DEFAULT_CASES = FIXTURE_DIR / "qa_live_v1.jsonl"
VALIDATION_CASES = FIXTURE_DIR / "qa_validation_v1.jsonl"
BLIND_CASES = FIXTURE_DIR / "qa_blind_v1.jsonl"
DEFAULT_CASE_PATHS = [DEFAULT_CASES, VALIDATION_CASES, BLIND_CASES]
DEFAULT_OUT_DIR = BACKEND_ROOT.parent / ".local" / "project-assistant" / "runs"


class ModelExpectationError(Exception):
    """解析到的本地模型/注册表来源与调用方声明不符（应在跑题前退出）。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.code = "model_expectation_mismatch"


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


def _resolve_case_paths(raw: Any) -> List[Path]:
    """解析题集路径：None 默认冻结 30 题 + 独立验证集（+盲测集）；支持逗号分隔。"""
    if raw is None:
        return [path for path in DEFAULT_CASE_PATHS if path.exists()]
    if isinstance(raw, (list, tuple)):
        raw_items = [str(item) for item in raw]
    else:
        raw_items = str(raw).split(",")
    paths = [Path(item.strip()) for item in raw_items if item.strip()]
    if not paths:
        raise ValueError("没有提供题集路径")
    return paths


def _load_all_cases(paths: List[Path]) -> List[Dict[str, Any]]:
    cases: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    for path in paths:
        loaded = load_cases(path)
        for case in loaded:
            case_id = str(case["id"])
            if case_id in seen_ids:
                raise ValueError(f"题集之间 id 重复: {case_id} ({path})")
            seen_ids.add(case_id)
            cases.append(case)
    return cases


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fixture_hashes(paths: List[Path]) -> Dict[str, str]:
    return {str(path): file_sha256(path) for path in paths}


def git_metadata() -> Dict[str, Any]:
    """记录评测时的代码版本，便于区分用了哪版实现。"""
    repo = BACKEND_ROOT.parent
    try:
        commit = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        status = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        branch = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return {
            "commit": commit.stdout.strip() or None,
            "branch": branch.stdout.strip() or None,
            "dirty": bool(status.stdout.strip()) if status.returncode == 0 else None,
        }
    except Exception:  # noqa: BLE001 —— git 信息是补充证据，不可用时不阻塞评测
        return {"commit": None, "dirty": None}


def build_case_comparisons(
    cases: List[Dict[str, Any]], rows: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """逐题逐轮对照：保留原始回答、系统最终回答与判定差异。"""
    by_id: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        by_id.setdefault(str(row.get("id")), []).append(row)
    comparisons: List[Dict[str, Any]] = []
    for case in cases:
        case_rows = sorted(
            by_id.get(str(case.get("id")), []),
            key=lambda item: int(item.get("round") or 1),
        )
        comparisons.append(
            {
                "id": case.get("id"),
                "suite": case.get("suite"),
                "category": case.get("category"),
                "question": case.get("question"),
                "rounds_count": len(case_rows),
                "raw_correct_rounds": sum(
                    1 for row in case_rows if row.get("raw_fully_passed")
                ),
                "final_correct_rounds": sum(
                    1 for row in case_rows if row.get("final_fully_passed")
                ),
                "intercepted_rounds": sum(
                    1 for row in case_rows if row.get("intercepted")
                ),
                "rounds": [
                    {
                        "round": int(row.get("round") or 1),
                        "raw_answer": row.get("raw_output"),
                        "final_answer": row.get("answer"),
                        "raw_correct": bool(row.get("raw_fully_passed")),
                        "final_correct": bool(row.get("final_fully_passed")),
                        "intercepted": bool(row.get("intercepted")),
                        "raw_fact_status": row.get("fact_status"),
                        "final_fact_status": row.get("final_fact_status"),
                        "certainty_action": row.get("certainty_action"),
                        "certainty_status": row.get("certainty_status"),
                        "certainty_unverified_reason": row.get(
                            "certainty_unverified_reason"
                        ),
                        "certainty_violations": row.get("certainty_violations") or [],
                        "accept_unsupported_claims": bool(
                            row.get("accept_unsupported_claims")
                        ),
                        "offline_unsupported_accepted": bool(
                            row.get("offline_unsupported_accepted")
                        ),
                        "error": row.get("error"),
                    }
                    for row in case_rows
                ],
            }
        )
    return comparisons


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


def _ensure_expectation(
    model: Dict[str, Any],
    expect_model: Optional[str],
    expect_registry: Optional[str],
) -> None:
    if expect_model:
        needle = str(expect_model).strip().lower()
        haystacks = [
            str(model.get("upstream_model") or ""),
            str(model.get("id") or ""),
            str(model.get("display_name") or ""),
        ]
        if not any(needle in item.lower() for item in haystacks):
            raise ModelExpectationError(
                "解析到的本地模型与期望不符："
                f"期望包含 {expect_model!r}，实际 id={model.get('id')!r} "
                f"upstream={model.get('upstream_model')!r}"
            )
    if expect_registry:
        actual = str(model.get("registry_source") or "")
        if actual != expect_registry:
            raise ModelExpectationError(
                "模型注册表来源与期望不符："
                f"期望 {expect_registry!r}，实际 {actual!r}"
                "（请确认数据库已启动并成功加载注册表，未回退 file_or_env）"
            )


async def run_live(
    cases: List[Dict[str, Any]],
    *,
    model_id: Optional[str] = None,
    rounds: int = 1,
    expect_model: Optional[str] = None,
    expect_registry: Optional[str] = None,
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
    # 在调用任何题目之前核对模型/注册表，避免跑完才发现用错模型
    _ensure_expectation(model_info, expect_model, expect_registry)
    rows: List[Dict[str, Any]] = []
    round_count = max(1, int(rounds or 1))
    for case in cases:
        evidence = normalize_evidence(case.get("evidence") or [])
        messages = build_qa_messages(case["question"], evidence, [])
        for round_index in range(1, round_count + 1):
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
                        round_index=round_index,
                    )
                )
                continue
            latency_ms = int((time.perf_counter() - started) * 1000)
            rows.append(
                build_eval_row(
                    case,
                    raw_output,
                    latency_ms=latency_ms,
                    round_index=round_index,
                )
            )
    return model_info, rows


def _slugify(value: str, limit: int = 40) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", value or "model").strip("-.")
    return (cleaned or "model")[:limit]


def _reserve_exclusive(path: Path) -> Path:
    """排他创建占位文件，保证并发运行不会选中同一路径。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(path, flags, 0o600)
    os.close(fd)
    return path


def _reserve_unique_path(path: Path) -> Path:
    candidate = path
    index = 2
    while True:
        try:
            return _reserve_exclusive(candidate)
        except FileExistsError:
            candidate = path.with_name(f"{path.stem}-{index}{path.suffix}")
            index += 1


def _default_output_path(
    out_dir: Path,
    model: Dict[str, Any],
    generated_at: datetime,
    *,
    failed: bool,
    replay: bool,
) -> Path:
    timestamp = generated_at.strftime("%Y%m%d-%H%M%S")
    upstream = str(model.get("upstream_model") or model.get("id") or "model")
    prefix = "m2-06-replay" if replay else "m2-06-live"
    suffix = "-failed" if failed else ""
    return out_dir / f"{prefix}-{timestamp}-{_slugify(upstream)}{suffix}.json"


def _write_report(path: Path, payload: Dict[str, Any], *, reserved: bool = False) -> None:
    """原子写入；reserved=True 时路径由本进程排他占位，失败清理占位文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        if reserved:
            try:
                os.unlink(path)
            except OSError:
                pass
        raise


def _load_review_manifest(raw_path: Any) -> tuple[Path, List[Dict[str, Any]], str]:
    path = Path(str(raw_path))
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取人工核对清单：{exc}") from exc
    records = validate_certainty_review_manifest(payload)
    return path, records, file_sha256(path)


def _review_section(
    args: argparse.Namespace, rows: List[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    raw_path = getattr(args, "review", None)
    if not raw_path:
        return None
    path, records, digest = _load_review_manifest(raw_path)
    return {
        "review_of": str(path),
        "review_source_sha256": digest,
        **summarize_certainty_review(rows, records),
    }


def _metrics_by_suite(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    suites: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        suites.setdefault(str(row.get("suite") or "unknown"), []).append(row)
    return {suite: summarize_eval(items) for suite, items in sorted(suites.items())}


def _audit_metadata(
    *,
    run_id: str,
    mode: str,
    started_at: datetime,
    paths: List[Path],
    model: Dict[str, Any],
    rounds: int,
    args: argparse.Namespace,
    git_snapshot: Optional[Dict[str, Any]] = None,
    fixture_hash_map: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    generated_at = datetime.now().astimezone()
    return {
        "schema_version": 1,
        "run_id": run_id,
        "mode": mode,
        "ci_gate": False,
        "started_at": started_at.isoformat(timespec="seconds"),
        "generated_at": generated_at.isoformat(timespec="seconds"),
        # 代码版本在启动时快照，避免运行期间其他目录改动污染证据
        "git": git_snapshot if git_snapshot is not None else git_metadata(),
        "argv": list(sys.argv),
        "cases_path": ",".join(str(path) for path in paths),
        "case_paths": [str(path) for path in paths],
        # 题集哈希也在启动时采集，避免运行期间工作区变化导致报告缺证据
        "fixture_hashes": fixture_hash_map if fixture_hash_map is not None else fixture_hashes(paths),
        "rounds": rounds,
        "model": model,
        "policy": {
            "local_only": True,
            "external_fallback_allowed": False,
            "expect_model": getattr(args, "expect_model", None),
            "expect_registry": getattr(args, "expect_registry", None),
        },
    }


def _report_path_for_run(
    args: argparse.Namespace,
    model: Dict[str, Any],
    generated_at: datetime,
    *,
    failed: bool,
    replay: bool,
) -> tuple[Path, bool]:
    """返回 (路径, 是否排他占位)。排他创建消除同秒/并发覆盖窗口。"""
    explicit = getattr(args, "out", None)
    if explicit:
        path = Path(explicit)
        if failed:
            timestamp = generated_at.strftime("%Y%m%d-%H%M%S")
            return (
                _reserve_unique_path(
                    path.with_name(f"{path.stem}.failed-{timestamp}{path.suffix}")
                ),
                True,
            )
        if getattr(args, "overwrite", False):
            return path, False
        return _reserve_exclusive(path), True
    out_dir_raw = getattr(args, "out_dir", None)
    out_dir = Path(out_dir_raw) if out_dir_raw else DEFAULT_OUT_DIR
    return (
        _reserve_unique_path(
            _default_output_path(out_dir, model, generated_at, failed=failed, replay=replay)
        ),
        True,
    )


async def _replay_report(args: argparse.Namespace, replay_path: Path) -> int:
    """离线重评分：复用保存的逐轮原始回答，按当前实现重新判定（单独归档）。"""
    try:
        source = json.loads(replay_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"错误：无法读取回放源报告：{exc}", file=sys.stderr)
        return 2
    case_paths = _resolve_case_paths(
        getattr(args, "cases", None) or source.get("case_paths")
    )
    try:
        cases_by_id = {case["id"]: case for case in _load_all_cases(case_paths)}
    except (OSError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    source_rows = source.get("rows")
    if not isinstance(source_rows, list) or not source_rows:
        print("错误：回放源报告没有 rows", file=sys.stderr)
        return 2
    rows: List[Dict[str, Any]] = []
    missing: List[str] = []
    for item in source_rows:
        case_id = item.get("id")
        case = cases_by_id.get(case_id)
        if case is None:
            missing.append(str(case_id))
            continue
        round_index = int(item.get("round") or 1)
        if item.get("error"):
            rows.append(
                build_error_row(
                    case,
                    latency_ms=int(item.get("latency_ms") or 0),
                    error=str(item.get("error")),
                    round_index=round_index,
                )
            )
        else:
            rows.append(
                build_eval_row(
                    case,
                    item.get("raw_output") or "",
                    latency_ms=int(item.get("latency_ms") or 0),
                    round_index=round_index,
                )
            )
    if missing:
        print(
            "错误：回放源 reports 中的题目在当前题集里找不到：" + ", ".join(sorted(set(missing))),
            file=sys.stderr,
        )
        return 2
    metrics = summarize_eval(rows)
    started_at = datetime.now().astimezone()
    generated_at = datetime.now().astimezone()
    git_snapshot = git_metadata()
    hash_map = fixture_hashes(case_paths)
    model = source.get("model") or {}
    failed = metrics["errors"] > 0
    try:
        review_section = _review_section(args, rows)
        out_path, reserved = _report_path_for_run(
            args, model, generated_at, failed=failed, replay=True
        )
    except (FileExistsError, ValueError) as exc:
        print(f"错误：{exc}（如需覆盖请加 --overwrite）", file=sys.stderr)
        return 2
    payload = {
        **_audit_metadata(
            run_id=f"replay-{generated_at.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}",
            mode="replay_offline",
            started_at=started_at,
            paths=case_paths,
            model=model,
            rounds=int(source.get("rounds") or metrics.get("rounds") or 0),
            args=args,
            git_snapshot=git_snapshot,
            fixture_hash_map=hash_map,
        ),
        "replay_of": str(replay_path),
        "replay_source_sha256": file_sha256(replay_path),
        "metrics": metrics,
        "metrics_by_suite": _metrics_by_suite(rows),
        "case_comparisons": build_case_comparisons(
            [
                cases_by_id[case_id]
                for case_id in dict.fromkeys(str(row["id"]) for row in rows)
            ],
            rows,
        ),
        "rows": rows,
    }
    if review_section is not None:
        payload["certainty_semantic_review"] = review_section
    _write_report(out_path, payload, reserved=reserved)
    print(
        f"replay metrics attempts={metrics['total_attempts']} "
        f"raw_accuracy={metrics['raw_accuracy']} system_accuracy={metrics['system_accuracy']} "
        f"raw_contract_recovery_rate={metrics['raw_contract_recovery_rate']} "
        f"fact_correction_rate={metrics['fact_correction_rate']} "
        f"fact_miss_rate={metrics['fact_miss_rate']} "
        f"fact_overblock_rate={metrics['fact_overblock_rate']} "
        f"reasonable_refusal_rate={metrics['reasonable_refusal_rate']} "
        f"valid_answer_rate={metrics['valid_answer_rate']} "
        f"offline_unsupported={metrics['offline_unsupported_accepted_attempts']} "
        f"overall_pass={metrics['overall_pass']}"
    )
    print(f"report={out_path}")
    if failed:
        return 2
    return 0 if metrics["overall_pass"] else 1


async def main_async(args: argparse.Namespace) -> int:
    explicit_out = Path(args.out) if getattr(args, "out", None) else None
    if (
        explicit_out is not None
        and explicit_out.exists()
        and not getattr(args, "overwrite", False)
    ):
        print(
            f"错误：输出文件已存在，拒绝覆盖评测证据：{explicit_out}"
            "（请换新路径或显式加 --overwrite）",
            file=sys.stderr,
        )
        return 2
    review_path = getattr(args, "review", None)
    if review_path:
        try:
            _load_review_manifest(review_path)
        except ValueError as exc:
            print(f"错误：{exc}；未调用模型、未写入报告", file=sys.stderr)
            return 2
    replay_path = getattr(args, "replay", None)
    if replay_path:
        return await _replay_report(args, Path(replay_path))

    try:
        paths = _resolve_case_paths(getattr(args, "cases", None))
        cases = _load_all_cases(paths)
    except (OSError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    limit = int(getattr(args, "limit", 0) or 0)
    if limit > 0:
        cases = cases[:limit]
    rounds = max(1, int(getattr(args, "rounds", 1) or 1))
    expect_model = getattr(args, "expect_model", None)
    expect_registry = getattr(args, "expect_registry", None)
    started_at = datetime.now().astimezone()
    git_snapshot = git_metadata()
    hash_map = fixture_hashes(paths)

    live_kwargs: Dict[str, Any] = {"model_id": args.model_id, "rounds": rounds}
    if expect_model:
        live_kwargs["expect_model"] = expect_model
    if expect_registry:
        live_kwargs["expect_registry"] = expect_registry
    try:
        model, rows = await run_live(cases, **live_kwargs)
    except ModelExpectationError as exc:
        print(f"错误：{exc}；未执行题目、未写入报告", file=sys.stderr)
        return 2
    except LocalModelGateError as exc:
        print(f"错误：本地模型不可用（{exc.code}）：{exc}", file=sys.stderr)
        return 2
    try:
        # 兜底复核（例如测试替身或解析后状态变化），避免写出与期望模型不符的成功报告
        _ensure_expectation(model, expect_model, expect_registry)
    except ModelExpectationError as exc:
        print(f"错误：{exc}；未写入报告", file=sys.stderr)
        return 2

    metrics = summarize_eval(rows)
    generated_at = datetime.now().astimezone()
    failed = metrics["errors"] > 0
    try:
        review_section = _review_section(args, rows)
        out_path, reserved = _report_path_for_run(
            args, model, generated_at, failed=failed, replay=False
        )
    except (FileExistsError, ValueError) as exc:
        print(f"错误：{exc}（如需覆盖请加 --overwrite）", file=sys.stderr)
        return 2
    payload = {
        **_audit_metadata(
            run_id=f"live-{generated_at.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}",
            mode="live_local_model",
            started_at=started_at,
            paths=paths,
            model=model,
            rounds=rounds,
            args=args,
            git_snapshot=git_snapshot,
            fixture_hash_map=hash_map,
        ),
        "metrics": metrics,
        "metrics_by_suite": _metrics_by_suite(rows),
        "case_comparisons": build_case_comparisons(cases, rows),
        "rows": rows,
    }
    if review_section is not None:
        payload["certainty_semantic_review"] = review_section
    _write_report(out_path, payload, reserved=reserved)
    if failed:
        print(
            f"错误：模型调用失败 {metrics['errors']}/{metrics['total_attempts']} 次；"
            f"报告另存为 {out_path}，未覆盖任何已有成功报告",
            file=sys.stderr,
        )
        return 2
    print(
        f"cases={metrics['total_cases']} attempts={metrics['total_attempts']} rounds={metrics['rounds']} "
        f"raw_accuracy={metrics['raw_accuracy']} system_accuracy={metrics['system_accuracy']} "
        f"raw_contract_recovery_rate={metrics['raw_contract_recovery_rate']} "
        f"raw_passed={metrics['raw_fully_passed']}/{metrics['total_attempts']} "
        f"final_passed={metrics['final_fully_passed']}/{metrics['total_attempts']} "
        f"final_ok={metrics['final_passed_ok_attempts']} "
        f"final_unknown={metrics['final_passed_unknown_attempts']} "
        f"fact_correction_rate={metrics['fact_correction_rate']} "
        f"fact_miss_rate={metrics['fact_miss_rate']} "
        f"fact_overblock_rate={metrics['fact_overblock_rate']} "
        f"valid_answer_rate={metrics['valid_answer_rate']} "
        f"reasonable_refusal_rate={metrics['reasonable_refusal_rate']} "
        f"certainty_intercepted={metrics['certainty_intercepted_attempts']} "
        f"citation_intercepted={metrics['citation_intercepted_attempts']} "
        f"offline_unsupported={metrics['offline_unsupported_accepted_attempts']} "
        f"online_accept_unsupported={metrics['online_accept_unsupported_claim_attempts']} "
        f"parser={metrics['expected_matched']}/{metrics['parser_cases']} "
        f"overall_pass={metrics['overall_pass']} "
        f"avg_latency_ms={metrics['average_latency_ms']} model={model.get('id')} "
        f"provider={model.get('provider_id')} upstream={model.get('upstream_model')} "
        f"registry={model.get('registry_source')}"
    )
    print(f"report={out_path}")
    return 0 if metrics["overall_pass"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="M2-04/M2-06/M2-06a 带引用追问真实本地模型评测（独立运行，不进入 CI 门禁）"
    )
    parser.add_argument(
        "--cases",
        default=None,
        help="题集 JSONL，可逗号分隔多个；缺省跑冻结 qa_live_v1 + 独立 qa_validation_v1（+盲测集若存在）",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="显式输出 JSON 路径；已存在时默认拒绝覆盖（需 --overwrite）；缺省按时间+模型生成到 --out-dir",
    )
    parser.add_argument(
        "--out-dir",
        default=None,
        help=f"自动报告目录（默认 {DEFAULT_OUT_DIR}）",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="显式允许覆盖已存在的 --out 文件（默认禁止）",
    )
    parser.add_argument(
        "--expect-model",
        default=None,
        help="期望的本地模型标识子串（不匹配时在调用题目之前退出，不写成功报告）",
    )
    parser.add_argument(
        "--expect-registry",
        default=None,
        choices=["database", "file_or_env"],
        help="期望的模型注册表来源（如 database；不匹配时提前退出）",
    )
    parser.add_argument(
        "--replay",
        default=None,
        help="离线重评分已有报告：复用其中逐轮原始回答，输出 mode=replay_offline 的独立报告",
    )
    parser.add_argument(
        "--review",
        default=None,
        help="人工核对的 certainty 语义清单 JSON（独立于规则判定，输出错误触发/丢失信息/真正纠错）",
    )
    parser.add_argument("--model-id", default=None, help="显式选择本地模型 id（可选）")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 题（0=全部）")
    parser.add_argument(
        "--rounds",
        type=int,
        default=3,
        help="每题重复调用模型轮次（默认 3；保留逐轮原始回答与对照）",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
