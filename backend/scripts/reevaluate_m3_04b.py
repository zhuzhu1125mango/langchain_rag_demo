"""M3-04b 离线复核与更正报告（评分口径 v2）。

用法（仓库根目录，PG/模型均不需要）：
  python backend/scripts/reevaluate_m3_04b.py \
    --snapshot .local/project-assistant/m3-04b/snapshot/personal-agent-roadmap.md \
    --raw evidence/m3-04b-topk3-baseline-....json evidence/m3-04b-topk6-treatment-....json \
    --traces-dir .local/project-assistant/m3-04b/trace-dumps \
    --judgments manual-judgments-v2.json \
    --out-dir .local/project-assistant/m3-04b/correction/reports \
    --name m3-04b-corrected-report

只读原始证据/归档；输出新文件，不覆盖原始报告。引用按 `end_event.sources` 最终编号解析，
目标切片按正文包含完整目标短语定位；缺失/多义一律记 unknown，不按检索数组位置回退。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))

from m3_04b_scoring import (  # noqa: E402
    SCORING_VERSION,
    SOURCE_RESOLUTION_VERSION,
    TARGET_RESOLUTION_VERSION,
    build_trace_row,
    reconstruct_markdown_chunks,
    summarize_rows,
)

REPORT_SCHEMA = "m3-04b-corrected-report-v2"
JUDGMENTS_SCHEMA = "m3-04b-manual-strict-review-v2"
QUESTION_IDS = ["Q1", "Q2", "Q3", "Q4", "Q5"]
STRICT_LABELS = {"correct", "partial", "incorrect"}


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _round_key(arm: Any, qid: Any, rnd: Any) -> str:
    return f"{arm}:{qid}:{rnd}"


def _original_summary(raw_doc: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """从原始证据 attempt.analysis 中读取 v1 口径结果（只读）。"""
    out: Dict[str, Dict[str, Any]] = {}
    for call in raw_doc.get("calls") or []:
        attempts = [a for a in call.get("attempts") or [] if a.get("analysis")]
        if not attempts:
            continue
        a = attempts[-1]
        an = a["analysis"]
        tg = an.get("target") or {}
        ct = an.get("citations") or {}
        key = _round_key(raw_doc.get("arm_top_k"), call.get("question_id"), call.get("round"))
        out[key] = {
            "trace_id": a.get("trace_id"),
            "target_chunks": tg.get("target_chunks"),
            "target_in_top_k": tg.get("recalled_in_top_k"),
            "target_in_context": tg.get("in_context"),
            "target_context_position": tg.get("context_position"),
            "target_fusion_rank": tg.get("fusion_rank"),
            "citations": ct.get("citations"),
            "citation_target_supporting": ct.get("target_supporting_citations"),
            "citation_target_supported": bool(ct.get("target_supporting_citations")),
            "answer_eval_label": (a.get("answer_eval") or {}).get("label"),
        }
    return out


def build_report(
    snapshot_text: str,
    snapshot_sha256: str,
    raw_docs: Sequence[Dict[str, Any]],
    raw_meta: Sequence[Dict[str, Any]],
    traces: Dict[str, Dict[str, Any]],
    judgments: Dict[str, Any],
) -> Dict[str, Any]:
    chunks = reconstruct_markdown_chunks(snapshot_text, 512, 64)
    by_index = {c["chunk_index"]: c for c in chunks}
    first = raw_docs[0]
    questions_spec = {q["id"]: q for q in first.get("questions_spec") or []}
    document_id = (first.get("environment") or {}).get("doc_id")
    rows: List[Dict[str, Any]] = []
    original_by_key: Dict[str, Dict[str, Any]] = {}
    for doc in raw_docs:
        env = doc.get("environment") or {}
        if env.get("snapshot_sha256") != snapshot_sha256:
            raise ValueError(
                f"snapshot sha mismatch: evidence={env.get('snapshot_sha256')} snapshot={snapshot_sha256}"
            )
        if env.get("doc_id") != document_id:
            raise ValueError("两份证据的 doc_id 不一致")
        if doc.get("questions_spec") != first.get("questions_spec"):
            raise ValueError("两份证据的 questions_spec 不一致")
        original_by_key.update(_original_summary(doc))
        for call in doc.get("calls") or []:
            attempts = [a for a in call.get("attempts") or [] if a.get("outcome") == "completed"]
            if not attempts:
                continue
            attempt = attempts[-1]
            trace_id = attempt.get("trace_id")
            trace = traces.get(trace_id)
            if trace is None:
                raise ValueError(f"缺少 Trace 转储：{trace_id}")
            qid = call.get("question_id")
            spec = questions_spec.get(qid) or {}
            row = build_trace_row(
                {
                    "arm_top_k": doc.get("arm_top_k"),
                    "question_id": qid,
                    "round": call.get("round"),
                    "status": call.get("status"),
                    "attempts": [attempt],
                },
                trace,
                chunks,
                questions_spec,
                document_id,
                spec.get("target_phrase", ""),
            )
            rows.append(row)

    # 合并人工严格复核
    rounds = judgments.get("rounds") or {}
    for row in rows:
        key = _round_key(row["arm_top_k"], row["question_id"], row["round"])
        manual = rounds.get(key) or rounds.get(row["trace_id"])
        if manual is None:
            row["strict_eval"] = {
                "label": None,
                "flags": ["missing_manual_review"],
                "rationale": "",
                "reviewer": None,
            }
        else:
            label = manual.get("strict_label")
            if label not in STRICT_LABELS:
                raise ValueError(f"非法 strict_label：{label!r} @ {key}")
            row["strict_eval"] = {
                "label": label,
                "flags": list(manual.get("flags") or []),
                "rationale": manual.get("rationale") or "",
                "claim_notes": manual.get("claim_notes") or [],
            }
        row["original_evaluation"] = original_by_key.get(key) or {}

    rows.sort(key=lambda r: (int(r["arm_top_k"]), QUESTION_IDS.index(r["question_id"]), int(r["round"])))
    arms = sorted({int(r["arm_top_k"]) for r in rows})
    summary: Dict[str, Any] = {
        "scoring_version": SCORING_VERSION,
        "source_resolution_version": SOURCE_RESOLUTION_VERSION,
        "target_resolution_version": TARGET_RESOLUTION_VERSION,
        "per_arm": {str(a): summarize_rows(rows, a) for a in arms},
        "per_question": {},
        "comparison": {},
        "corrections": [],
        "latency": {},
    }
    for qid in QUESTION_IDS:
        q: Dict[str, Any] = {}
        for arm in arms:
            sub = [r for r in rows if r["arm_top_k"] == arm and r["question_id"] == qid]
            if not sub:
                continue
            q[str(arm)] = {
                "completed": len([r for r in sub if r.get("status") == "completed"]),
                "target_in_top_k": sum(1 for r in sub if r["target"].get("in_top_k")),
                "target_in_context": sum(1 for r in sub if r["target"].get("in_context")),
                "citation_support_true": sum(
                    1 for r in sub if r["citations"].get("target_phrase_supported") is True
                ),
                "strict_correct": sum(1 for r in sub if (r.get("strict_eval") or {}).get("label") == "correct"),
                "strict_partial": sum(1 for r in sub if (r.get("strict_eval") or {}).get("label") == "partial"),
                "strict_incorrect": sum(1 for r in sub if (r.get("strict_eval") or {}).get("label") == "incorrect"),
                "original_rule_correct": sum(
                    1 for r in sub if r["original_rule"].get("label") == "correct"
                ),
            }
        summary["per_question"][qid] = q

    if len(arms) == 2:
        low, high = str(arms[0]), str(arms[1])
        for key in (
            "target_in_top_k",
            "target_in_context",
            "citation_has_citation",
            "citation_support_true",
            "citation_support_unknown",
            "original_rule_correct",
            "strict_correct",
            "strict_partial",
            "strict_incorrect",
        ):
            a, b = summary["per_arm"][low][key], summary["per_arm"][high][key]
            summary["comparison"][key] = {"baseline": a, "variant": b, "delta": b - a}
        summary["latency"] = {
            "baseline_mean_ms": summary["per_arm"][low]["mean_latency_ms"],
            "variant_mean_ms": summary["per_arm"][high]["mean_latency_ms"],
        }

    # 与 v1 原始口径逐条比对，列出全部更正
    for row in rows:
        orig = row.get("original_evaluation") or {}
        changes: List[str] = []
        orig_target = orig.get("target_chunks") or []
        if orig_target != ([row["target"]["chunk_index"]] if row["target"]["chunk_index"] is not None else []):
            changes.append(
                f"target_chunks: {orig_target} -> {row['target']['matches']} ({row['target']['status']})"
            )
        if bool(orig.get("target_in_top_k")) != bool(row["target"].get("in_top_k")):
            changes.append(f"target_in_top_k: {orig.get('target_in_top_k')} -> {row['target'].get('in_top_k')}")
        if bool(orig.get("target_in_context")) != bool(row["target"].get("in_context")):
            changes.append(f"target_in_context: {orig.get('target_in_context')} -> {row['target'].get('in_context')}")
        if bool(orig.get("citation_target_supported")) != (row["citations"].get("target_phrase_supported") is True):
            changes.append(
                f"citation_target_supported: {orig.get('citation_target_supported')} -> "
                f"{row['citations'].get('target_phrase_supported')}"
            )
        if orig.get("answer_eval_label") != (row.get("strict_eval") or {}).get("label"):
            changes.append(
                f"strict_answer_label: {orig.get('answer_eval_label')} -> {(row.get('strict_eval') or {}).get('label')}"
            )
        if changes:
            summary["corrections"].append(
                {
                    "trace_id": row["trace_id"],
                    "arm_top_k": row["arm_top_k"],
                    "question_id": row["question_id"],
                    "round": row["round"],
                    "changes": changes,
                }
            )
        row["corrections_from_v1"] = changes

    trace_meta = {
        tid: _sha_bytes(json.dumps(traces[tid], ensure_ascii=False, sort_keys=True).encode("utf-8"))
        for tid in sorted(traces)
    }
    return {
        "schema": REPORT_SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "inputs": {
            "snapshot_sha256": snapshot_sha256,
            "chunk_count": len(chunks),
            "raw_files": list(raw_meta),
            "trace_dumps_canonical_sha256": trace_meta,
            "judgments_schema": judgments.get("schema"),
            "judgments_reviewed_at": judgments.get("reviewed_at"),
            "judgments_criteria": judgments.get("criteria"),
        },
        "summary": summary,
        "rows": rows,
    }


def render_markdown(report: Dict[str, Any]) -> str:
    s = report["summary"]
    inputs = report["inputs"]
    lines: List[str] = []
    lines.append("# M3-04b 评测更正报告（评分口径 v2）")
    lines.append("")
    lines.append(f"- 生成时间（UTC）：{report['generated_at']}")
    lines.append(f"- 评分版本：`{s['scoring_version']}`（引用 `{s['source_resolution_version']}`，目标 `{s['target_resolution_version']}`）")
    lines.append(f"- 固定快照 SHA-256：`{inputs['snapshot_sha256']}`（重建切片 {inputs['chunk_count']} 片）")
    lines.append("- 原始报告、原始 evidence 与 Trace 转储只读保留，本报告为追加更正，不覆盖原档。")
    lines.append("")
    lines.append("## 口径更正")
    lines.append("")
    lines.append("1. **引用按最终编号来源解析**：`[n]` → 回答 `end_event.sources` 中 `index=n` 的 `(document_id, chunk_index)` → 同次 Trace `kb_results` 或同版本重建切片正文；禁止按 `kb_results` 数组位置回退；缺失/重复/异文档/空映射返回未知。")
    lines.append("2. **目标切片按正文定位**：以完整目标短语在切片正文中的唯一出现定位目标；长章节二次切分产生的子切片共享 section 级行范围，行范围不再用于取首个匹配。")
    lines.append("3. **回答严格复核**：`original_rule` 保留采集时规则标签；`strict_label` 按正文证据复核（核心事实、数量/字段一致性、范围归属、引用支持），区分 `correct / partial / incorrect`。")
    lines.append("")
    lines.append("## 分臂汇总")
    lines.append("")
    arms = sorted(s["per_arm"].keys(), key=int)
    lines.append("| 指标 | " + " | ".join(f"TOP_K={a}" for a in arms) + " |")
    lines.append("|---|" + "---|" * len(arms))
    metrics = [
        ("完成/计划", lambda a: f"{s['per_arm'][a]['completed']}/{s['per_arm'][a]['planned']}"),
        ("目标切片召回（Top-K 内）", lambda a: s["per_arm"][a]["target_in_top_k"]),
        ("目标切片上下文入围", lambda a: s["per_arm"][a]["target_in_context"]),
        ("引用编号映射完整", lambda a: s["per_arm"][a]["citation_mapping_ok"]),
        ("至少一处引用支持目标短语（真）", lambda a: s["per_arm"][a]["citation_support_true"]),
        ("引用支持未知", lambda a: s["per_arm"][a]["citation_support_unknown"]),
        ("原规则核心正确", lambda a: s["per_arm"][a]["original_rule_correct"]),
        ("严格复核正确", lambda a: s["per_arm"][a]["strict_correct"]),
        ("严格复核部分", lambda a: s["per_arm"][a]["strict_partial"]),
        ("严格复核错误", lambda a: s["per_arm"][a]["strict_incorrect"]),
        ("检索顺序≠最终编号顺序轮数", lambda a: s["per_arm"][a]["reordered_rounds"]),
        ("平均耗时 ms", lambda a: s["per_arm"][a]["mean_latency_ms"]),
    ]
    for label, fn in metrics:
        lines.append(f"| {label} | " + " | ".join(str(fn(a)) for a in arms) + " |")
    lines.append("")
    lines.append("## 分题对比")
    lines.append("")
    lines.append("| 题 | 目标 Top-K 3/6 | 目标上下文 3/6 | 引用支持目标 3/6 | 严格正确 3/6 | 原规则正确 3/6 |")
    lines.append("|---|---|---|---|---|---|")
    for qid in QUESTION_IDS:
        q = s["per_question"].get(qid) or {}
        a, b = q.get(arms[0], {}), q.get(arms[-1], {})
        lines.append(
            f"| {qid} | {a.get('target_in_top_k')}/{b.get('target_in_top_k')} | "
            f"{a.get('target_in_context')}/{b.get('target_in_context')} | "
            f"{a.get('citation_support_true')}/{b.get('citation_support_true')} | "
            f"{a.get('strict_correct')}/{b.get('strict_correct')} | "
            f"{a.get('original_rule_correct')}/{b.get('original_rule_correct')} |"
        )
    lines.append("")
    lines.append("## 与原报告的差异（逐条）")
    lines.append("")
    if s["corrections"]:
        for c in s["corrections"]:
            lines.append(
                f"- `arm={c['arm_top_k']} {c['question_id']} r{c['round']}` (`{c['trace_id']}`)："
                + "；".join(c["changes"])
            )
    else:
        lines.append("- 无差异。")
    lines.append("")
    lines.append("## 逐轮评分明细")
    lines.append("")
    lines.append("| 臂 | 题 | 轮 | 目标切片 | 名次 | TopK | 上下文 | 最终编号映射 | 引用支持目标 | 引用(编号→切片) | 原规则 | 严格复核 | flags |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in report["rows"]:
        t = r["target"]
        c = r["citations"]
        cites = ",".join(
            f"[{x['index']}]→{x.get('chunk_index') if x.get('status') == 'resolved' else x.get('status')}"
            for x in c["resolved_citations"]
        )
        lines.append(
            f"| {r['arm_top_k']} | {r['question_id']} | {r['round']} | {t['matches']} ({t['status']}) | "
            f"{t.get('rank_in_fusion')} | {t.get('in_top_k')} | {t.get('in_context')} | "
            f"{c['mapping_status']} | {c['target_phrase_supported']} | {cites or '-'} | "
            f"{r['original_rule']['label']} | {(r.get('strict_eval') or {}).get('label')} | "
            f"{','.join((r.get('strict_eval') or {}).get('flags') or [])} |"
        )
    lines.append("")
    lines.append("## 逐轮人工严格复核理由")
    lines.append("")
    for r in report["rows"]:
        se = r.get("strict_eval") or {}
        lines.append(
            f"### arm={r['arm_top_k']} {r['question_id']} r{r['round']} "
            f"({se.get('label')}, flags={se.get('flags')})"
        )
        lines.append("")
        lines.append(se.get("rationale") or "（未填写）")
        lines.append("")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", required=True)
    parser.add_argument("--raw", nargs="+", required=True)
    parser.add_argument("--traces-dir", required=True)
    parser.add_argument("--judgments", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--name", default="m3-04b-corrected-report")
    args = parser.parse_args(argv)

    snapshot_path = Path(args.snapshot)
    snapshot_bytes = snapshot_path.read_bytes()
    snapshot_sha = _sha_bytes(snapshot_bytes)
    snapshot_text = snapshot_bytes.decode("utf-8")
    raw_docs: List[Dict[str, Any]] = []
    raw_meta: List[Dict[str, Any]] = []
    for raw in args.raw:
        p = Path(raw)
        data = _load_json(p)
        raw_docs.append(data)
        raw_meta.append({"file_name": p.name, "sha256": _sha_bytes(p.read_bytes()), "arm_top_k": data.get("arm_top_k")})
    traces_dir = Path(args.traces_dir)
    needed: set[str] = set()
    for doc in raw_docs:
        for call in doc.get("calls") or []:
            for a in call.get("attempts") or []:
                if a.get("trace_id"):
                    needed.add(a["trace_id"])
    traces: Dict[str, Dict[str, Any]] = {}
    for tid in sorted(needed):
        tp = traces_dir / f"{tid}.json"
        if not tp.exists():
            raise SystemExit(f"missing trace dump: {tp}")
        traces[tid] = _load_json(tp)
    judgments_path = Path(args.judgments)
    judgments = _load_json(judgments_path)
    if judgments.get("schema") != JUDGMENTS_SCHEMA:
        raise SystemExit(f"unexpected judgments schema: {judgments.get('schema')!r}")
    report = build_report(snapshot_text, snapshot_sha, raw_docs, raw_meta, traces, judgments)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"{args.name}.json"
    md_path = out_dir / f"{args.name}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    print("report:", json_path)
    print("report:", md_path)
    print("rows:", len(report["rows"]), "corrections:", len(report["summary"]["corrections"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
