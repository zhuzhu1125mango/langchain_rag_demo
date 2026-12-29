"""构建 A3 五题复跑批次更正报告（保留原 rule 评分、人工 strict 复标与自动范围核验列）。

两阶段使用：
1. prepare：抓取并守卫核验 Trace 转储、生成自动评分草稿（不产出人工 strict 标签）：
   python backend/scripts/build_m3_04b_rerun_report.py prepare \
     --raw-k3 <arm3.json> --raw-k6 <arm6.json> --state-file <state.json> \
     --snapshot <snapshot.md> --traces-dir <dir> --base-url http://127.0.0.1:8011 \
     --out-dir <batch_dir>

2. finalize：合并人工严格复标（manual-judgments JSON 含 schema/criteria/rounds，键形如 "3:Q3:1"）：
   python backend/scripts/build_m3_04b_rerun_report.py finalize \
     --raw-k3 <arm3.json> --raw-k6 <arm6.json> --state-file <state.json> \
     --snapshot <snapshot.md> --traces-dir <dir> \
     --manual-judgments <manual.json> --out-dir <batch_dir>

原始 evidence、原批次与 v4 报告全程只读；finalize 默认拒绝覆盖已有报告文件。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Mapping, Sequence

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "backend"), str(REPO / "backend/scripts"), str(REPO / "backend/src")]

from m3_04b_scoring import (  # noqa: E402
    build_trace_row,
    reconstruct_markdown_chunks,
    summarize_rows,
)
from experiment_cache_guard import inspect_trace_cache_and_instance  # noqa: E402
from convert_m3_04b_to_comparison import CORRECTED_REPORT_SCHEMA  # noqa: E402
from src.services.scope_boundary_verifier import verify_scope_boundary  # noqa: E402

VALID_LABELS = ("correct", "partial", "incorrect")


def canonical_trace_sha(trace: Mapping[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(trace, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate_manual_judgments(doc: Mapping[str, Any], expected_keys: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    rounds = doc.get("rounds")
    if not isinstance(rounds, dict):
        raise ValueError("manual-judgments 缺少 rounds 对象")
    missing = [k for k in expected_keys if k not in rounds]
    extra = sorted(set(rounds.keys()) - set(expected_keys))
    if missing or extra:
        raise ValueError(f"人工判定键与计划样本单元不一致：missing={missing} extra={extra}")
    out: Dict[str, Dict[str, Any]] = {}
    for k in expected_keys:
        j = rounds[k] or {}
        label = j.get("strict_label")
        if label not in VALID_LABELS:
            raise ValueError(f"{k} strict_label 非法: {label!r}")
        rationale = str(j.get("rationale") or "").strip()
        if not rationale:
            raise ValueError(f"{k} 缺少人工判定 rationale")
        out[k] = {
            "label": label,
            "flags": list(j.get("flags") or []),
            "rationale": rationale,
            "claim_notes": list(j.get("claim_notes") or []),
        }
    return out


def _load_and_verify_arms(
    raw_k3: Path, raw_k6: Path, snapshot: Path
) -> tuple[Dict[int, Path], Dict[int, Dict[str, Any]], str]:
    snap_sha = _sha_bytes(snapshot.read_bytes())
    raws: Dict[int, Dict[str, Any]] = {}
    paths = {3: raw_k3, 6: raw_k6}
    for arm, p in paths.items():
        raw = json.loads(p.read_text(encoding="utf-8-sig"))
        if int(raw.get("arm_top_k")) != arm:
            raise ValueError(f"{p.name} arm_top_k={raw.get('arm_top_k')} 与期望 {arm} 不符")
        if raw.get("calls_completed") != 15 or len(raw.get("calls") or []) != 15 or int(raw.get("rounds_planned") or 0) != 3:
            raise ValueError(f"{p.name} 非完整 3 轮 15 次样本（completed={raw.get('calls_completed')}）")
        if raw.get("aborted_by_guard"):
            raise ValueError(f"{p.name} 被守卫中止，不作为有效批次")
        if (raw.get("environment") or {}).get("snapshot_sha256") != snap_sha:
            raise ValueError(f"{p.name} 快照哈希与传入 snapshot 不符")
        raws[arm] = raw
    if raws[3]["questions_spec"] != raws[6]["questions_spec"]:
        raise ValueError("两臂 questions_spec 不一致")
    e3, e6 = raws[3]["environment"], raws[6]["environment"]
    for key in ("doc_id", "kb_id", "model_registry_sha256", "embedding_dimension", "snapshot_sha256"):
        if e3.get(key) != e6.get(key):
            raise ValueError(f"两臂固定环境项 {key} 不一致")
    return paths, raws, snap_sha


def _scope_precheck(row: Dict[str, Any], trace: Dict[str, Any], qtext: str) -> Dict[str, Any]:
    mapping = row["final_source_mapping"]
    s2c = {
        int(k): int(v["chunk_index"])
        for k, v in mapping.items()
        if v.get("status") == "resolved" and v.get("chunk_index") is not None
    }
    kb_text = {
        int((it.get("metadata") or {}).get("chunk_index")): str(it.get("page_content") or "")
        for it in (trace.get("kb_results") or [])
    }
    tidx = row["target"].get("chunk_index")
    res = verify_scope_boundary(
        row["answer"],
        question=qtext,
        target_chunk_indices=[int(tidx)] if tidx is not None else [],
        source_index_to_chunk=s2c,
        chunk_texts_by_index=kb_text,
    )
    return {
        "passed": res["passed"],
        "issues": res.get("issues") or [],
        "date_issues_count": len(res.get("date_issues") or []),
        "foreign_labels": res.get("foreign_stage_labels") or [],
    }


def assemble_corrected_report(
    items: Sequence[Dict[str, Any]],
    paths: Dict[int, Path],
    snapshot: Path,
    judgments: Mapping[str, Dict[str, Any]],
    manual_doc: Mapping[str, Any],
) -> Dict[str, Any]:
    chunks = reconstruct_markdown_chunks(snapshot.read_text(encoding="utf-8"))
    snap_sha = _sha_bytes(snapshot.read_bytes())
    trace_canon: Dict[str, str] = {}
    rows: list[Dict[str, Any]] = []
    for item in items:
        trace = item["trace"]
        tid = item["trace_id"]
        trace_canon[tid] = canonical_trace_sha(trace)
        qid = item["call"]["question_id"]
        qtext = item["specs"][qid]["question"]
        row = build_trace_row(item["call"], trace, chunks, item["specs"], item["doc_id"], item["specs"][qid]["target_phrase"])
        row["original_evaluation"] = row.get("original_rule")
        row["scope_v3_precheck"] = _scope_precheck(row, trace, qtext)
        key = f"{int(row['arm_top_k'])}:{row['question_id']}:{int(row['round'])}"
        row["strict_eval"] = judgments[key]
        rows.append(row)

    summary = {
        "scoring_version": "m3-04b-scoring-v2 + strict-manual-review(A3) + scope-v3 precheck",
        "manual_strict_review": {
            "schema": manual_doc.get("schema"),
            "criteria": manual_doc.get("criteria"),
            "reviewer": manual_doc.get("reviewer"),
        },
        "per_arm": {str(arm): summarize_rows(rows, arm) for arm in (3, 6)},
    }
    raw_files = [
        {"file_name": paths[arm].name, "sha256": _sha_bytes(paths[arm].read_bytes()), "arm_top_k": arm}
        for arm in (3, 6)
    ]
    doc_ids = {item["doc_id"] for item in items}
    if len(doc_ids) != 1:
        raise ValueError(f"批次内 doc_id 不唯一: {doc_ids}")
    return {
        "schema": CORRECTED_REPORT_SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "inputs": {
            "snapshot_sha256": snap_sha,
            "chunk_count": len(chunks),
            "doc_id": next(iter(doc_ids)),
            "raw_files": raw_files,
            "trace_dumps_canonical_sha256": trace_canon,
        },
        "summary": summary,
        "rows": rows,
    }


def _fetch_traces(
    raws: Dict[int, Dict[str, Any]], traces_dir: Path, base_url: str, state_file: Path
) -> Dict[str, Dict[str, Any]]:
    import requests

    state = json.loads(state_file.read_text(encoding="utf-8"))
    expected_instance = str(raws[3]["environment"].get("expected_instance_id") or "")
    if not expected_instance:
        raise ValueError("raw evidence 缺少 environment.expected_instance_id")

    s = requests.Session()
    s.trust_env = False
    login = s.post(
        f"{base_url.rstrip('/')}/api/auth/login",
        json={"username": state["username"], "password": state["password"]},
        timeout=30,
    )
    login.raise_for_status()
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    traces_dir.mkdir(parents=True, exist_ok=True)
    traces: Dict[str, Dict[str, Any]] = {}
    for arm in (3, 6):
        arm_expected = str(raws[arm]["environment"].get("expected_instance_id") or "")
        if arm_expected != expected_instance:
            raise ValueError("两臂 expected_instance_id 不一致")
        for call in raws[arm]["calls"]:
            tid = call["attempts"][0]["trace_id"]
            tp = traces_dir / f"{tid}.json"
            if tp.exists():
                t = json.loads(tp.read_text(encoding="utf-8"))
            else:
                r = s.get(f"{base_url.rstrip('/')}/api/traces/{tid}", headers=headers, timeout=60)
                r.raise_for_status()
                t = r.json()
                tp.write_text(json.dumps(t, ensure_ascii=False, indent=2), encoding="utf-8")
            reasons = inspect_trace_cache_and_instance(t, expected_instance)
            if reasons:
                raise RuntimeError(f"Trace {tid} 未通过 A0 缓存/实例守卫：{reasons}")
            traces[tid] = t
    return traces


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("prepare", "finalize"):
        sp = sub.add_parser(name)
        sp.add_argument("--raw-k3", required=True)
        sp.add_argument("--raw-k6", required=True)
        sp.add_argument("--state-file", required=True)
        sp.add_argument("--snapshot", required=True)
        sp.add_argument("--traces-dir", required=True)
        sp.add_argument("--out-dir", required=True)
        if name == "prepare":
            sp.add_argument("--base-url", required=True)
        else:
            sp.add_argument("--manual-judgments", required=True)
    args = ap.parse_args(argv)

    paths, raws, _ = _load_and_verify_arms(Path(args.raw_k3), Path(args.raw_k6), Path(args.snapshot))
    traces_dir = Path(args.traces_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    specs = {q["id"]: q for q in raws[3]["questions_spec"]}

    if args.cmd == "prepare":
        traces = _fetch_traces(raws, traces_dir, args.base_url, Path(args.state_file))
        chunks = reconstruct_markdown_chunks(Path(args.snapshot).read_text(encoding="utf-8"))
        doc_id = raws[3]["environment"]["doc_id"]
        draft_rows = []
        for arm in (3, 6):
            for call in raws[arm]["calls"]:
                tid = call["attempts"][0]["trace_id"]
                r = build_trace_row(call, traces[tid], chunks, specs, doc_id, specs[call["question_id"]]["target_phrase"])
                pre = _scope_precheck(r, traces[tid], specs[call["question_id"]]["question"])
                draft_rows.append({
                    "key": f"{arm}:{call['question_id']}:{call['round']}",
                    "trace_id": tid,
                    "answer": r["answer"],
                    "original_rule_label": r["original_rule"]["label"],
                    "target": r["target"],
                    "citations": {
                        "status": r["citations"].get("status"),
                        "target_phrase_supported": r["citations"].get("target_phrase_supported"),
                        "resolved_chunk_indices": [
                            x.get("chunk_index") for x in (r["citations"].get("resolved_citations") or [])
                        ],
                    },
                    "scope_v3_precheck": pre,
                })
        draft_path = out_dir / "automated-draft.json"
        if draft_path.exists():
            raise SystemExit(f"默认拒绝覆盖草稿：{draft_path}")
        draft_path.write_text(json.dumps(draft_rows, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"prepare ok: traces={len(traces)} draft_rows={len(draft_rows)} -> {draft_path}")
        return 0

    items_auto: list[Dict[str, Any]] = []
    for arm in (3, 6):
        for call in raws[arm]["calls"]:
            tid = call["attempts"][0]["trace_id"]
            t = json.loads((traces_dir / f"{tid}.json").read_text(encoding="utf-8"))
            items_auto.append({
                "call": call, "trace": t, "trace_id": tid, "specs": specs, "doc_id": raws[arm]["environment"]["doc_id"],
            })

    planned_keys = [
        f"{int(it['call']['arm_top_k'])}:{it['call']['question_id']}:{int(it['call']['round'])}" for it in items_auto
    ]
    manual_doc = json.loads(Path(args.manual_judgments).read_text(encoding="utf-8-sig"))
    judgments = validate_manual_judgments(manual_doc, planned_keys)
    report = assemble_corrected_report(items_auto, paths, Path(args.snapshot), judgments, manual_doc)

    rep_dir = out_dir / "reports"
    rep_dir.mkdir(parents=True, exist_ok=True)
    out_json = rep_dir / "m3-04b-rerun-report.json"
    if out_json.exists():
        raise SystemExit(f"默认拒绝覆盖已有报告：{out_json}")
    tmp = out_json.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out_json)
    print(f"finalize ok -> {out_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
