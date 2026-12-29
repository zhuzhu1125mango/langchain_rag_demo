"""M3-04b 离线评分/复核纯函数（评分口径 v2，review-835f4dd P1）。

修正点：
- 引用按回答 `end_event.sources` 的**最终编号**（index → document_id + chunk_index）解析，
  再经同次 Trace 的 `kb_results`（或同文档版本、已核对的重建切片）回连正文；
  **禁止**按 `kb_results` 数组位置回退；缺失、重复、异文档、非知识库来源等一律返回未知。
- 目标切片按**切片正文**是否包含完整目标短语定位，而不是按来源行范围取第一个匹配项
  （行范围在长章节二次切分时是 section 级粗粒度范围，多个子切片共享同一范围）。
  多个切片都含目标短语时返回 ambiguous（未知），不猜测。
- 逐句/逐主张记录引用解析结果与目标短语支持，未知单独计数，不混入命中或未命中。

不修改任何原始证据/归档；输入字典视为只读。
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, List, Optional, Sequence

SCORING_VERSION = "m3-04b-scoring-v2"
SOURCE_RESOLUTION_VERSION = "final-sources-v1"
TARGET_RESOLUTION_VERSION = "chunk-content-v1"

CITATION_RE = re.compile(r"\[(\d+)\]")
SENTENCE_SPLIT_RE = re.compile(r"(?<=[。；;!?！？\n])")


def _text_sha(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def reconstruct_markdown_chunks(
    snapshot_text: str, chunk_size: int = 512, chunk_overlap: int = 64
) -> List[Dict[str, Any]]:
    """按后端 Markdown 结构化切片器离线重建切片（用于无向量库时的正文回连与核对）。"""
    from src.services.chunking import _split_markdown_structured

    docs = _split_markdown_structured(snapshot_text, chunk_size, chunk_overlap)
    chunks: List[Dict[str, Any]] = []
    for i, doc in enumerate(docs):
        meta = doc.metadata or {}
        chunks.append(
            {
                "chunk_index": i,
                "page_content": doc.page_content,
                "source_location": {
                    "line_start": meta.get("source_line_start"),
                    "line_end": meta.get("source_line_end"),
                    "precision": meta.get("source_line_precision"),
                },
                "line_range_coarse": bool(
                    isinstance(meta.get("source_line_start"), int)
                    and isinstance(meta.get("source_line_end"), int)
                    and meta.get("source_line_end") > meta.get("source_line_start")
                ),
            }
        )
    return chunks


def resolve_target_chunks(chunks: Sequence[Dict[str, Any]], target_phrase: str) -> Dict[str, Any]:
    """按切片正文定位目标：完整短语恰好出现于一个切片才算唯一命中。"""
    phrase = (target_phrase or "").strip()
    if not phrase:
        return {
            "phrase": target_phrase,
            "status": "not_found",
            "matches": [],
            "chunk_index": None,
            "line_ranges": [],
            "version": TARGET_RESOLUTION_VERSION,
        }
    matches = [
        int(c["chunk_index"])
        for c in chunks
        if isinstance(c.get("page_content"), str) and phrase in c["page_content"]
    ]
    by_index = {int(c["chunk_index"]): c for c in chunks}
    line_ranges = [
        {
            "chunk_index": idx,
            "line_start": (by_index.get(idx, {}).get("source_location") or {}).get("line_start"),
            "line_end": (by_index.get(idx, {}).get("source_location") or {}).get("line_end"),
            "precision": (by_index.get(idx, {}).get("source_location") or {}).get("precision"),
        }
        for idx in matches
    ]
    status = "unique" if len(matches) == 1 else ("ambiguous" if matches else "not_found")
    return {
        "phrase": phrase,
        "status": status,
        "matches": matches,
        "chunk_index": matches[0] if len(matches) == 1 else None,
        "line_ranges": line_ranges,
        "version": TARGET_RESOLUTION_VERSION,
    }


def parse_citation_indices(answer: str) -> List[int]:
    return sorted({int(m) for m in CITATION_RE.findall(answer or "")})


def resolve_final_sources(
    end_event: Any,
    document_id: str,
    kb_results: Sequence[Dict[str, Any]],
    chunks: Optional[Sequence[Dict[str, Any]]] = None,
    target_phrase: str = "",
) -> Dict[str, Any]:
    """解析最终编号来源映射：index -> (document_id, chunk_index) -> 正文。

    不使用检索数组位置作为回退；任何缺失/重复/歧义项保留 unknown。
    """
    errors: List[str] = []
    if not isinstance(end_event, dict) or not isinstance(end_event.get("sources"), list):
        return {
            "version": SOURCE_RESOLUTION_VERSION,
            "status": "missing_sources",
            "by_index": {},
            "errors": ["end_event.sources 缺失或不是数组"],
        }
    raw_sources = end_event["sources"]
    by_index: Dict[str, Dict[str, Any]] = {}
    seen_pairs: Dict[tuple, int] = {}
    seen_indices: Dict[int, int] = {}
    # 同一 (document_id, chunk_index) 可能出现多条记录：相同正文去重，冲突正文或冲突版本判歧义，
    # 绝不按最后一条覆盖（否则数组顺序互换会改变支持结论）。
    kb_variants: Dict[tuple, Dict[str, int]] = {}
    kb_versions: Dict[tuple, set] = {}
    for item in kb_results or []:
        meta = (item or {}).get("metadata") or {}
        try:
            key = (str(meta.get("document_id")), int(meta.get("chunk_index")))
        except (TypeError, ValueError):
            continue
        text_val = str(item.get("page_content") or "")
        bucket = kb_variants.setdefault(key, {})
        bucket[text_val] = bucket.get(text_val, 0) + 1
        ver = meta.get("document_version", meta.get("version"))
        if ver is not None and not isinstance(ver, bool):
            try:
                kb_versions.setdefault(key, set()).add(int(ver))
            except (TypeError, ValueError):
                pass
    kb_text: Dict[tuple, str] = {}
    kb_ambiguous_reason: Dict[tuple, str] = {}
    kb_variant_count: Dict[tuple, int] = {}
    for key, bucket in kb_variants.items():
        kb_variant_count[key] = len(bucket)
        if len(bucket) > 1:
            kb_ambiguous_reason[key] = "conflicting_chunk_texts"
        elif len(kb_versions.get(key, set())) > 1:
            kb_ambiguous_reason[key] = "conflicting_document_versions"
        else:
            kb_text[key] = sorted(bucket.keys())[0]
    recon_text: Dict[int, str] = {}
    if chunks:
        for c in chunks:
            try:
                recon_text[int(c["chunk_index"])] = str(c.get("page_content") or "")
            except (KeyError, TypeError, ValueError):
                continue

    for pos, src in enumerate(raw_sources):
        if not isinstance(src, dict):
            errors.append(f"sources[{pos}] 不是对象")
            continue
        idx_raw = src.get("index")
        if isinstance(idx_raw, bool) or not isinstance(idx_raw, int) or idx_raw < 1:
            errors.append(f"sources[{pos}] index 非正整数：{idx_raw!r}")
            continue
        idx = idx_raw
        if idx in seen_indices:
            errors.append(f"index {idx} 重复出现")
            existing = by_index.get(str(idx))
            if existing is not None:
                existing["status"] = "ambiguous"
                existing["reason"] = "duplicate_index"
                existing["contains_target_phrase"] = None
            continue
        seen_indices[idx] = pos
        doc_id = src.get("document_id")
        chunk_index_raw = src.get("chunk_index")
        source_type = src.get("source_type")
        entry: Dict[str, Any] = {
            "index": idx,
            "document_id": doc_id,
            "chunk_index": chunk_index_raw,
            "source_type": source_type,
            "status": "unresolved",
            "resolution": None,
            "chars": None,
            "text_sha256": None,
            "contains_target_phrase": None,
            "reason": None,
        }
        if source_type not in (None, "", "kb"):
            entry["reason"] = "non_kb_source"
            by_index[str(idx)] = entry
            continue
        if not isinstance(doc_id, str) or not doc_id:
            entry["reason"] = "missing_document_id"
            by_index[str(idx)] = entry
            continue
        try:
            chunk_index = int(chunk_index_raw)
        except (TypeError, ValueError):
            entry["reason"] = "missing_chunk_index"
            by_index[str(idx)] = entry
            continue
        entry["chunk_index"] = chunk_index
        pair = (doc_id, chunk_index)
        if pair in seen_pairs:
            entry["status"] = "ambiguous"
            entry["reason"] = f"duplicate_chunk_with_index_{seen_pairs[pair]}"
            by_index[str(idx)] = entry
            continue
        seen_pairs[pair] = idx
        if pair in kb_ambiguous_reason:
            entry["status"] = "ambiguous"
            entry["reason"] = kb_ambiguous_reason[pair]
            entry["text_variant_count"] = kb_variant_count.get(pair)
            by_index[str(idx)] = entry
            continue
        text: Optional[str] = None
        if pair in kb_text:
            text = kb_text[pair]
            entry["resolution"] = "trace_kb_results"
        elif chunks is not None and doc_id == document_id and chunk_index in recon_text:
            text = recon_text[chunk_index]
            entry["resolution"] = "reconstructed_snapshot_chunk"
        if text is None:
            entry["reason"] = "chunk_text_unavailable"
            by_index[str(idx)] = entry
            continue
        entry["status"] = "resolved"
        entry["chars"] = len(text)
        entry["text_sha256"] = _text_sha(text)
        entry["contains_target_phrase"] = bool(target_phrase) and target_phrase in text
        by_index[str(idx)] = entry

    if not by_index:
        status = "missing_sources"
    elif any(e["status"] == "ambiguous" for e in by_index.values()):
        status = "ambiguous_sources"
    elif any(e["status"] != "resolved" for e in by_index.values()):
        status = "partial_unresolved"
    else:
        status = "ok"
    return {
        "version": SOURCE_RESOLUTION_VERSION,
        "status": status,
        "by_index": by_index,
        "errors": errors,
    }


def split_cited_segments(answer: str) -> List[str]:
    segments: List[str] = []
    for raw in SENTENCE_SPLIT_RE.split(answer or ""):
        text = raw.strip()
        if text:
            segments.append(text)
    return segments


def resolve_citations(
    answer: str,
    end_event: Any,
    document_id: str,
    kb_results: Sequence[Dict[str, Any]],
    chunks: Optional[Sequence[Dict[str, Any]]] = None,
    target_phrase: str = "",
) -> Dict[str, Any]:
    """按最终编号解析回答引用，并给出逐句解析结果与目标短语支持。"""
    mapping = resolve_final_sources(end_event, document_id, kb_results, chunks, target_phrase)
    by_index = mapping["by_index"]
    citations = parse_citation_indices(answer)
    resolved_citations: List[Dict[str, Any]] = []
    unknown: List[Dict[str, Any]] = []
    for idx in citations:
        entry = by_index.get(str(idx))
        if entry is None:
            unknown.append({"index": idx, "reason": "index_not_in_final_sources"})
            resolved_citations.append({"index": idx, "status": "unmapped"})
            continue
        if entry["status"] != "resolved":
            unknown.append(
                {
                    "index": idx,
                    "reason": entry.get("reason") or entry["status"],
                }
            )
            resolved_citations.append(
                {
                    "index": idx,
                    "status": entry["status"],
                    "document_id": entry.get("document_id"),
                    "chunk_index": entry.get("chunk_index"),
                }
            )
            continue
        resolved_citations.append(
            {
                "index": idx,
                "status": "resolved",
                "document_id": entry["document_id"],
                "chunk_index": entry["chunk_index"],
                "resolution": entry["resolution"],
                "contains_target_phrase": entry["contains_target_phrase"],
            }
        )

    segments: List[Dict[str, Any]] = []
    if citations:
        for text in split_cited_segments(answer):
            seg_indices = sorted({int(m) for m in CITATION_RE.findall(text)})
            if not seg_indices:
                segments.append(
                    {"text": text, "citations": [], "resolved_chunk_indices": [], "target_phrase_supported": None}
                )
                continue
            seg_resolved = [by_index.get(str(i)) for i in seg_indices]
            seg_chunks = [
                e["chunk_index"] for e in seg_resolved if e and e["status"] == "resolved"
            ]
            seg_unknown = [
                i for i, e in zip(seg_indices, seg_resolved) if not e or e["status"] != "resolved"
            ]
            if any(e and e["status"] == "resolved" and e.get("contains_target_phrase") for e in seg_resolved):
                supported: Optional[bool] = True
            elif seg_unknown:
                supported = None
            else:
                supported = False
            segments.append(
                {
                    "text": text,
                    "citations": seg_indices,
                    "resolved_chunk_indices": seg_chunks,
                    "unknown_citations": seg_unknown,
                    "target_phrase_supported": supported,
                }
            )

    target_supported: Optional[bool]
    if not citations:
        target_supported = False
    elif any(c.get("contains_target_phrase") for c in resolved_citations if c.get("status") == "resolved"):
        target_supported = True
    elif unknown:
        target_supported = None
    else:
        target_supported = False

    if mapping["status"] in ("missing_sources",):
        overall = "missing_sources"
    elif unknown:
        overall = "partial_unknown"
    elif mapping["status"] != "ok":
        overall = mapping["status"]
    else:
        overall = "ok"
    return {
        "version": SOURCE_RESOLUTION_VERSION,
        "mapping_status": mapping["status"],
        "mapping_errors": mapping["errors"],
        "status": overall,
        "citations": citations,
        "resolved_citations": resolved_citations,
        "unknown_citations": unknown,
        "segments": segments,
        "has_citation": bool(citations),
        "target_phrase_supported": target_supported,
    }


def build_trace_row(
    raw_call: Dict[str, Any],
    trace: Dict[str, Any],
    chunks: Sequence[Dict[str, Any]],
    questions_spec: Dict[str, Dict[str, Any]],
    document_id: str,
    target_phrase: str,
) -> Dict[str, Any]:
    """把单次原始调用 + Trace 转成评分 v2 行（不含人工严格判定）。"""
    attempt = raw_call["attempts"][0]
    ask = attempt.get("ask") or {}
    answer = str(trace.get("final_answer") or "")
    question_id = raw_call["question_id"]
    target = resolve_target_chunks(chunks, target_phrase)
    kb_results = trace.get("kb_results") or []
    kb_order = [int((it.get("metadata") or {}).get("chunk_index")) for it in kb_results]
    ev = trace.get("retrieval_evidence") or {}
    stages = {s.get("name"): s for s in ev.get("stages") or []}
    fusion = stages.get("fusion") or {}
    fusion_detail = fusion.get("detail") or {}
    context_keys = list(((ev.get("context") or {}).get("candidate_keys")) or [])
    target_index = target["chunk_index"]
    target_key = f"{document_id}#{target_index}" if target_index is not None else None
    fusion_rank = None
    if target_key:
        for cand in fusion.get("candidates") or []:
            if cand.get("candidate_id") == target_key:
                fusion_rank = cand.get("rank")
                break
    citations = resolve_citations(
        answer, ask.get("end_event"), document_id, kb_results, chunks, target_phrase
    )
    mapping = resolve_final_sources(
        ask.get("end_event"), document_id, kb_results, chunks, target_phrase
    )
    final_order: List[int] = []
    for idx_key in sorted(mapping["by_index"], key=lambda k: int(k)):
        entry = mapping["by_index"][idx_key]
        if entry.get("status") == "resolved":
            final_order.append(int(entry["chunk_index"]))
    eval_raw = attempt.get("answer_eval") or {}
    return {
        "arm_top_k": raw_call.get("arm_top_k"),
        "question_id": question_id,
        "round": raw_call.get("round"),
        "trace_id": attempt.get("trace_id") or trace.get("id"),
        "status": raw_call.get("status"),
        "answer": answer,
        "answer_sha256": _text_sha(answer),
        "total_latency_ms": trace.get("total_latency_ms"),
        "top_k": kb_order,
        "final_source_order": final_order,
        "final_source_mapping": {
            k: {
                "document_id": v.get("document_id"),
                "chunk_index": v.get("chunk_index"),
                "status": v.get("status"),
                "resolution": v.get("resolution"),
                "contains_target_phrase": v.get("contains_target_phrase"),
            }
            for k, v in mapping["by_index"].items()
        },
        "kb_order_equals_source_order": kb_order == final_order,
        "target": {
            **target,
            "rank_in_fusion": fusion_rank,
            "in_top_k": bool(target_index is not None and target_index in kb_order),
            "in_context": bool(target_key and target_key in context_keys),
            "context_position": (
                context_keys.index(target_key) + 1 if target_key and target_key in context_keys else None
            ),
            "fusion_selection": fusion_detail.get("selection"),
        },
        "citations": citations,
        "original_rule": {
            "label": eval_raw.get("label"),
            "checks": eval_raw.get("checks") or {},
            "flags": eval_raw.get("flags") or [],
            "rule_version": eval_raw.get("rule_version"),
        },
        "scoring_version": SCORING_VERSION,
    }


def summarize_rows(rows: Sequence[Dict[str, Any]], arm: int) -> Dict[str, Any]:
    subset = [r for r in rows if r.get("arm_top_k") == arm]
    completed = [r for r in subset if r.get("status") == "completed"]
    latencies = [
        r["total_latency_ms"]
        for r in completed
        if isinstance(r.get("total_latency_ms"), (int, float))
    ]
    import statistics

    def count(pred) -> int:
        return sum(1 for r in completed if pred(r))

    return {
        "planned": len(subset),
        "completed": len(completed),
        "target_in_top_k": count(lambda r: bool(r["target"].get("in_top_k"))),
        "target_in_context": count(lambda r: bool(r["target"].get("in_context"))),
        "citation_has_citation": count(lambda r: bool(r["citations"].get("has_citation"))),
        "citation_mapping_ok": count(lambda r: r["citations"].get("status") == "ok"),
        "citation_support_true": count(lambda r: r["citations"].get("target_phrase_supported") is True),
        "citation_support_false": count(lambda r: r["citations"].get("target_phrase_supported") is False),
        "citation_support_unknown": count(lambda r: r["citations"].get("target_phrase_supported") is None),
        "original_rule_correct": count(lambda r: r["original_rule"].get("label") == "correct"),
        "strict_correct": count(lambda r: r.get("strict_eval", {}).get("label") == "correct"),
        "strict_partial": count(lambda r: r.get("strict_eval", {}).get("label") == "partial"),
        "strict_incorrect": count(lambda r: r.get("strict_eval", {}).get("label") == "incorrect"),
        "reordered_rounds": count(lambda r: not r.get("kb_order_equals_source_order")),
        "mean_latency_ms": round(statistics.mean(latencies), 2) if latencies else None,
    }
