"""M3-04a 脱敏离线反例回放：对已归档的五题证据重新运行确定性诊断。

只读取本地归档 JSON（不修改原件、不重跑检索/模型），输出脱敏报告：
仅包含状态码、阶段原因、回答长度/哈希前缀与有效性码，不包含回答正文或目标事实原文。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from src.project_assistant.answer_quality import assess_final_answer  # noqa: E402
from src.project_assistant.diagnostics import diagnose_retrieval_failure  # noqa: E402


def _summary(diagnosis: Dict[str, Any]) -> Dict[str, Any]:
    detail = diagnosis.get("detail") if isinstance(diagnosis.get("detail"), dict) else {}
    out = {
        "conclusion": diagnosis.get("conclusion"),
        "first_missing": diagnosis.get("first_missing"),
        "reason": diagnosis.get("reason"),
        "evidence_status": diagnosis.get("evidence_status"),
        "target_rank": detail.get("target_rank"),
        "rrf_top_k": detail.get("rrf_top_k"),
        "rerank_window": detail.get("rerank_window"),
        "selection": detail.get("selection"),
        "legacy_evidence_reinterpreted": detail.get("legacy_evidence_reinterpreted", False),
        "answer_validity_status": (detail.get("answer_validity") or {}).get("status")
        if isinstance(detail.get("answer_validity"), dict)
        else None,
        "answer_validity_issues": (detail.get("answer_validity") or {}).get("issues")
        if isinstance(detail.get("answer_validity"), dict)
        else None,
    }
    return out


def replay(evidence: Dict[str, Any]) -> Dict[str, Any]:
    document = evidence.get("document") or {}
    doc_id = document.get("id")
    provenance = document.get("provenance") or {}
    questions_out = []
    for q in evidence.get("questions") or []:
        trace = q.get("trace_detail") or {}
        answer = trace.get("final_answer") or q.get("answer") or ""
        validity = assess_final_answer(answer)
        before_diag = ((q.get("diagnosis") or {}).get("body") or {}).get("diagnosis") or {}
        chunk_index = q.get("target_chunk_index")
        annotation: Dict[str, Any] = {
            "document_id": doc_id,
            "chunk_index": chunk_index,
            "fact": q.get("target_fact"),
            "answer_text": answer,
            "ingestion": provenance,
        }
        retrieval_evidence = trace.get("retrieval_evidence") or {}
        answer_ref = retrieval_evidence.get("answer_ref") if isinstance(retrieval_evidence, dict) else None
        if isinstance(answer_ref, dict) and isinstance(answer_ref.get("completed"), bool):
            annotation["answer_completed"] = answer_ref["completed"]
        if isinstance(answer_ref, dict) and isinstance(answer_ref.get("finish_reason"), str):
            annotation["answer_finish_reason"] = answer_ref["finish_reason"]
        retrieval_list = retrieval_evidence.get("retrievals") if isinstance(retrieval_evidence, dict) else None
        if isinstance(retrieval_list, list) and len(retrieval_list) == 1 and isinstance(retrieval_list[0], dict):
            rid = retrieval_list[0].get("retrieval_id")
            if isinstance(rid, str) and rid:
                annotation["retrieval_id"] = rid
        after = diagnose_retrieval_failure(retrieval_evidence, annotation)
        before = _summary(before_diag)
        after_summary = _summary(after)
        questions_out.append(
            {
                "id": q.get("id"),
                "target_chunk_index": chunk_index,
                "answer_chars": len(answer),
                "answer_sha256_prefix": hashlib.sha256(answer.encode("utf-8")).hexdigest()[:16],
                "answer_validity": validity,
                "before": before,
                "after": after_summary,
                "changed": before != after_summary,
            }
        )
    return {
        "schema": "m3-04a-offline-validity-replay-v1",
        "replayed_at": datetime.now(timezone.utc).isoformat(),
        "source_evidence": {
            "filename": "m3-04a evidence (redacted report excludes raw answers)",
            "collected_at": evidence.get("collected_at"),
            "question_count": len(questions_out),
        },
        "note": "脱敏：不包含回答正文或目标事实原文；仅保留状态、原因、长度与哈希前缀。",
        "questions": questions_out,
        "summary": {
            "before": {
                "rerank_window_truncation": sum(
                    1 for item in questions_out if item["before"].get("reason") == "rerank_window_truncation"
                ),
                "fact_missing_in_answer_sufficient": sum(
                    1
                    for item in questions_out
                    if item["before"].get("reason") == "fact_missing_in_answer"
                    and item["before"].get("evidence_status") == "sufficient"
                ),
            },
            "after": {
                "rrf_top_k_truncation": sum(
                    1 for item in questions_out if item["after"].get("reason") == "rrf_top_k_truncation"
                ),
                "answer_invalid": sum(
                    1 for item in questions_out if item["after"].get("reason") == "answer_invalid"
                ),
                "fact_missing_in_answer_sufficient": sum(
                    1
                    for item in questions_out
                    if item["after"].get("reason") == "fact_missing_in_answer"
                    and item["after"].get("evidence_status") == "sufficient"
                ),
            },
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", required=True, help="m3-04a evidence JSON path")
    parser.add_argument("--out", required=True, help="redacted replay report JSON path")
    args = parser.parse_args(argv)
    evidence = json.loads(Path(args.evidence).read_text(encoding="utf-8"))
    report = replay(evidence)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"out": str(out_path), "summary": report["summary"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
