"""M3-04b 原批与 v4 离线双评工具（review-bcb6e37 A2，纯离线只读历史档案）。

纪律：
- 历史 strict_label / flags / original_rule 一字不改、单独保留；
- 新增独立的 v2 字段清单核验（仅对字段列举型问题启用，问题类型由问题文本判定而非题号）
  与通用跨阶段/日期范围核验（不按题号特判，所有 60 行同一函数同一参数规则）；
- 输出独立复标列 rescore_v3_label（不复写原列），并给原标签分布、复标分布、逐题与敏感性对照；
- 所有历史原始 evidence / Trace / 报告只读，结果写入独立 --out-dir。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from m3_04b_scoring import reconstruct_markdown_chunks, resolve_final_sources, resolve_target_chunks  # noqa: E402
from src.services.field_list_verifier import verify_field_list_answer  # noqa: E402
from src.services.scope_boundary_verifier import verify_scope_boundary  # noqa: E402

VERIFIER_VERSION = "field-v2+scope-v1-offline-dual-eval"
_FIELD_Q_RE_KEYWORD = "字段"
_COUNT_REQ_RE = __import__("re").compile(r"(?:多少\s*[项条个]|几\s*[项条]|共\s*多少)")


def _sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _is_field_list_question(question: str) -> bool:
    q = question or ""
    return _FIELD_Q_RE_KEYWORD in q and ("哪些" in q or "包括" in q or "什么字段" in q)


def _extract_clause_fields_for_target(chunk_texts_by_index: Dict[int, str], target_chunk: int) -> Dict[str, Any]:
    """从目标切片正文通用解析「最小字段为/字段包括」子句与下一条款的时间类相邻字段（用于字段核验参数）。

    仅在目标切片能匹配到明确字段枚举句时返回 applicable=True；否则 applicable=False，不硬编码字段列表。
    """
    import re

    text = chunk_texts_by_index.get(target_chunk, "")
    m = re.search(r"最小字段为([^。]+)。", text)
    if not m:
        return {"applicable": False}
    seg = m.group(1)
    parts = seg.split("、")
    req: List[str] = []
    for idx_p, p in enumerate(parts):
        if idx_p == len(parts) - 1 and ("与" in p or "和" in p):
            req.extend([x.strip() for x in re.split(r"与|和", p) if x.strip()])
        else:
            if p.strip():
                req.append(p.strip())
    # 相邻条款字段：下一段落中「保存…，」列举
    adj: List[str] = []
    rest = text[text.find(m.group(0)) + len(m.group(0)):]
    ma = re.search(r"保存([^，。\n]{2,80})[，。]", rest)
    if ma:
        p2 = ma.group(1).split("、")
        for i2, part in enumerate(p2):
            if i2 == len(p2) - 1 and ("与" in part or "和" in part):
                adj.extend([x.strip() for x in re.split(r"与|和", part) if x.strip()])
            elif part.strip():
                adj.append(part.strip())
    target_sub = f"最小字段为{seg}。"
    return {"applicable": True, "required_fields": req, "adjacent_fields": adj, "target_clause_substring": target_sub}


def evaluate_archive(
    name: str,
    base_dir: Path,
    corrected_rel: str,
    ev_rel: str,
    traces_rel: str,
    snapshot_path: Path,
) -> Dict[str, Any]:
    corrected_path = base_dir / corrected_rel
    corr = json.loads(corrected_path.read_text(encoding="utf-8-sig"))
    raws: Dict[int, Dict[str, Any]] = {}
    raw_paths: Dict[int, Path] = {}
    for rf in corr["inputs"]["raw_files"]:
        arm = int(rf["arm_top_k"])
        fp = base_dir / ev_rel / rf["file_name"]
        raw_paths[arm] = fp
        raws[arm] = json.loads(fp.read_text(encoding="utf-8-sig"))
    doc_id = raws[sorted(raws)[0]]["environment"]["doc_id"]
    snap_text = snapshot_path.read_text(encoding="utf-8")
    chunks = reconstruct_markdown_chunks(snap_text)

    q_specs = {q["id"]: q for q in raws[sorted(raws)[0]]["questions_spec"]}
    target_chunk_by_q: Dict[str, int] = {}
    for qid, spec in q_specs.items():
        res = resolve_target_chunks(chunks, spec["target_phrase"])
        if res["status"] == "unique":
            target_chunk_by_q[qid] = int(res["chunk_index"])

    out_rows: List[Dict[str, Any]] = []
    for row in corr["rows"]:
        arm = int(row["arm_top_k"])
        qid = str(row["question_id"])
        rnd = int(row["round"])
        call = next(
            c for c in raws[arm]["calls"]
            if c["question_id"] == qid and int(c["round"]) == rnd
        )
        attempt = call["attempts"][0]
        tid = attempt["trace_id"]
        assert tid == row["trace_id"], f"trace 绑定不一致：{tid} vs {row['trace_id']}"
        t_path = base_dir / traces_rel / f"{tid}.json"
        trace = json.loads(t_path.read_text(encoding="utf-8"))
        kb = trace.get("kb_results") or []
        kb_text = {(it.get("metadata") or {}).get("chunk_index"): str(it.get("page_content") or "") for it in kb}
        if qid in target_chunk_by_q and target_chunk_by_q[qid] not in kb_text:
            kb_text[target_chunk_by_q[qid]] = chunks[target_chunk_by_q[qid]]["page_content"]

        end_ev = (attempt.get("ask") or {}).get("end_event")
        mapping = resolve_final_sources(end_ev, doc_id, kb, chunks, q_specs[qid]["target_phrase"])
        src_texts: Dict[int, str] = {}
        s2c: Dict[int, int] = {}
        for k, v in mapping["by_index"].items():
            ci = v.get("chunk_index")
            if ci is not None and v.get("status") == "resolved":
                ci_i = int(ci)
                s2c[int(k)] = ci_i
                src_texts[int(k)] = kb_text.get(ci_i, chunks[ci_i]["page_content"] if 0 <= ci_i < len(chunks) else "")

        qtext = str(q_specs[qid]["question"])
        scope_res = verify_scope_boundary(
            row["answer"],
            question=qtext,
            target_chunk_indices=[target_chunk_by_q[qid]] if qid in target_chunk_by_q else [],
            source_index_to_chunk=s2c,
            chunk_texts_by_index=kb_text,
        )

        field_applicable = _is_field_list_question(qtext)
        field_res: Dict[str, Any] | None = None
        if field_applicable and target_chunk_by_q.get(qid) is not None:
            extracted = _extract_clause_fields_for_target(kb_text, target_chunk_by_q[qid])
            if extracted["applicable"]:
                field_res = verify_field_list_answer(
                    row["answer"],
                    required_fields=extracted["required_fields"],
                    adjacent_fields=extracted["adjacent_fields"],
                    source_texts_by_index=src_texts,
                    target_clause_substring=extracted["target_clause_substring"],
                    profile="v2",
                    count_requested=bool(_COUNT_REQ_RE.search(qtext)),
                )
                field_applicable = True
            else:
                field_applicable = False

        orig_label = (row.get("strict_eval") or {}).get("label")
        rescore = orig_label
        rescore_reasons: List[str] = []
        if orig_label != "incorrect":
            if field_res is not None and not field_res["passed"]:
                rescore = "incorrect"
                rescore_reasons.append("v2_field_verifier_failed:" + ",".join(field_res["issues"]))
            if not scope_res["passed"]:
                if rescore != "incorrect":
                    rescore = "partial"
                rescore_reasons.append("scope_verifier_failed:" + ",".join(scope_res["issues"]))

        out_rows.append({
            "batch": name, "arm_top_k": arm, "question_id": qid, "round": rnd, "trace_id": tid,
            "original_strict_label": orig_label,
            "original_strict_flags": (row.get("strict_eval") or {}).get("flags") or [],
            "original_rule_label": (row.get("original_rule") or {}).get("label") if isinstance(row.get("original_rule"), dict) else None,
            "field_v2_applicable": field_applicable,
            "field_v2": field_res,
            "scope_v3": scope_res,
            "rescore_v3_label": rescore,
            "rescore_v3_reasons": rescore_reasons,
        })

    def summarize(arm_filter: int | None = None) -> Dict[str, Any]:
        sub = [r for r in out_rows if arm_filter is None or r["arm_top_k"] == arm_filter]
        orig_c = sum(1 for r in sub if r["original_strict_label"] == "correct")
        orig_p = sum(1 for r in sub if r["original_strict_label"] == "partial")
        orig_i = sum(1 for r in sub if r["original_strict_label"] == "incorrect")
        new_c = sum(1 for r in sub if r["rescore_v3_label"] == "correct")
        new_p = sum(1 for r in sub if r["rescore_v3_label"] == "partial")
        new_i = sum(1 for r in sub if r["rescore_v3_label"] == "incorrect")
        orig_c_scope_clean = sum(1 for r in sub if r["original_strict_label"] == "correct" and r["scope_v3"]["passed"])
        return {
            "n": len(sub),
            "original_strict": {"correct": orig_c, "partial": orig_p, "incorrect": orig_i},
            "rescore_v3": {"correct": new_c, "partial": new_p, "incorrect": new_i},
            "original_correct_and_scope_clean": orig_c_scope_clean,
            "scope_pass": sum(1 for r in sub if r["scope_v3"]["passed"]),
            "field_v2_applicable": sum(1 for r in sub if r["field_v2_applicable"]),
            "field_v2_pass": sum(1 for r in sub if r["field_v2_applicable"] and r["field_v2"] and r["field_v2"]["passed"]),
        }

    per_q = {}
    for qid in sorted(q_specs):
        per_q[qid] = {
            str(arm): summarize_q(out_rows, qid, arm)
            for arm in sorted(raws)
        }

    input_files = [corrected_path] + [raw_paths[a] for a in sorted(raw_paths)]
    return {
        "batch": name,
        "verifier_version": VERIFIER_VERSION,
        "note": "纯离线双评：original_* 列完全保留历史判定未改；rescore_v3_label 为独立新列。",
        "input_sha256": {str(p): _sha256_file(p) for p in input_files},
        "target_chunk_by_question": target_chunk_by_q,
        "summary": {
            "all": summarize(),
            "arm3": summarize(3),
            "arm6": summarize(6),
        },
        "per_question": per_q,
        "rows": out_rows,
    }


def summarize_q(rows: List[Dict[str, Any]], qid: str, arm: int) -> Dict[str, int]:
    sub = [r for r in rows if r["question_id"] == qid and r["arm_top_k"] == arm]
    return {
        "n": len(sub),
        "original_correct": sum(1 for r in sub if r["original_strict_label"] == "correct"),
        "rescore_correct": sum(1 for r in sub if r["rescore_v3_label"] == "correct"),
        "rescore_partial": sum(1 for r in sub if r["rescore_v3_label"] == "partial"),
        "rescore_incorrect": sum(1 for r in sub if r["rescore_v3_label"] == "incorrect"),
        "field_pass": sum(1 for r in sub if r["field_v2_applicable"] and r["field_v2"] and r["field_v2"]["passed"]),
        "scope_pass": sum(1 for r in sub if r["scope_v3"]["passed"]),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--main-root", default=str(Path.cwd()))
    ap.add_argument("--out-dir", default="")
    args = ap.parse_args(argv)
    root = Path(args.main_root) / ".local/project-assistant"
    snap = root / "m3-04b/snapshot/personal-agent-roadmap.md"
    out_dir = Path(args.out_dir) if args.out_dir else Path.cwd() / "dual-eval-out"
    out_dir.mkdir(parents=True, exist_ok=True)

    original = evaluate_archive("original", root / "m3-04b", "correction/reports/m3-04b-corrected-report.json", "evidence", "trace-dumps", snap)
    v4 = evaluate_archive("v4", root / "field-list-gen", "reports/genfix-v4-report.json", "evidence-v4", "trace-dumps-v4", snap)

    report = {
        "schema": "m3-04b-dual-eval-v2-v3",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "verifier_version": VERIFIER_VERSION,
        "note": "保留历史判据与失败（original_strict_label 不改写），独立新增 v2 字段与跨阶段范围核验及 rescore_v3_label 列；原批与 v4 使用同一规则。",
        "batches": {"original": original, "v4": v4},
    }
    (out_dir / "m3-04b-dual-eval.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    lines = ["# M3-04b 原批与 v4 离线双评（v2 字段核验 + 跨阶段范围核验）", "",
             f"- 生成时间：{report['generated_at']}", f"- 核验器版本：`{VERIFIER_VERSION}`",
             "- 历史判据 `original_strict_label` 与原始文件未修改；`rescore_v3_label` 为独立新列（不按题号特判：字段核验按问题文本是否为字段列举题自动适用，范围核验对全部 60 行同一规则）。", ""]
    for bname, b in (("原批 original", original), ("v4 批次", v4)):
        lines.append(f"## {bname}")
        lines.append("")
        lines.append("| 分臂 | 原 strict 正确/部分/错误 | 复标 v3 正确/部分/错误 | 原满分且过范围核验 | 范围通过 | 字段核验通过/适用 |")
        lines.append("|---|---:|---:|---:|---:|---:|")
        for ak in ("arm3", "arm6"):
            s = b["summary"][ak]
            o, n = s["original_strict"], s["rescore_v3"]
            lines.append(f"| {ak} | {o['correct']}/{o['partial']}/{o['incorrect']} | {n['correct']}/{n['partial']}/{n['incorrect']} | {s['original_correct_and_scope_clean']} | {s['scope_pass']}/{s['n']} | {s['field_v2_pass']}/{s['field_v2_applicable']} |")
        lines.append("")
        lines.append("| 题 | K3 原正确→复标正确（范围/字段过） | K6 原正确→复标正确（范围/字段过） |")
        lines.append("|---|---|---|")
        for qid, qd in sorted(b["per_question"].items()):
            a3, a6 = qd["3"], qd["6"]
            f_a3 = f"字段 {a3['field_pass']}/{a3['n']}" if a3["field_pass"] or any(r["field_v2_applicable"] for r in b["rows"] if r["question_id"]==qid and r["arm_top_k"]==3) else "非字段题"
            f_a6 = f"字段 {a6['field_pass']}/{a6['n']}" if any(r["field_v2_applicable"] for r in b["rows"] if r["question_id"]==qid and r["arm_top_k"]==6) else "非字段题"
            lines.append(f"| {qid} | {a3['original_correct']}→{a3['rescore_correct']}（范围 {a3['scope_pass']}/3，{f_a3}） | {a6['original_correct']}→{a6['rescore_correct']}（范围 {a6['scope_pass']}/3，{f_a6}） |")
        lines.append("")
    (out_dir / "m3-04b-dual-eval.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("wrote", out_dir)
    for bn, b in (("original", original), ("v4", v4)):
        print(bn, "summary", json.dumps(b["summary"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
