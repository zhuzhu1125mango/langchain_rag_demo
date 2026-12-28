"""M3-04b 评分口径 v2 回归测试（review-835f4dd 评测纠偏）。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from m3_04b_scoring import (  # noqa: E402
    build_trace_row,
    parse_citation_indices,
    reconstruct_markdown_chunks,
    resolve_citations,
    resolve_final_sources,
    resolve_target_chunks,
    summarize_rows,
)



def _snapshot_like() -> str:
    pad = "填充内容" * 40
    lines = (
        ["# 标题", "", "## 第一节", ""]
        + [f"- 第{i}项：{pad}。" for i in range(1, 6)]
        + ["- 目标项：这一行包含目标短语 A，仅出现在后面的子切片。", ""]
        + ["## 第二节", "", "另一段正文。"]
    )
    return "\n".join(lines)


def _kb(chunk: int, text: str, doc: str = "doc-1") -> dict:
    return {"metadata": {"document_id": doc, "chunk_index": chunk}, "page_content": text}


def test_target_by_content_when_subchunks_share_section_line_range():
    chunks = reconstruct_markdown_chunks(_snapshot_like(), chunk_size=512, chunk_overlap=0)
    assert len(chunks) >= 3
    # 长章节二次切分：切片 0/1 共享同一 section 级行范围，目标短语只在切片 1
    r0, r1 = chunks[0]["source_location"], chunks[1]["source_location"]
    assert (r0["line_start"], r0["line_end"]) == (r1["line_start"], r1["line_end"])
    assert "目标短语 A" not in chunks[0]["page_content"]
    resolved = resolve_target_chunks(chunks, "目标短语 A")
    assert resolved["status"] == "unique"
    assert resolved["chunk_index"] == 1
    assert chunks[1]["page_content"].count("目标短语 A") == 1
    # 按共享行范围取首个会命中切片 0（错），按正文定位得到切片 1
    old_hits = [
        c["chunk_index"]
        for c in chunks
        if r1["line_start"] <= c["source_location"]["line_start"] <= r1["line_end"]
        and c["source_location"]["line_end"] == r1["line_end"]
    ]
    assert old_hits[0] == 0 and resolved["chunk_index"] != old_hits[0]


def test_target_ambiguous_or_missing_is_unknown():
    chunks = [
        {"chunk_index": 0, "page_content": "含目标短语 X 的片段", "source_location": {}},
        {"chunk_index": 1, "page_content": "另一片也含目标短语 X", "source_location": {}},
        {"chunk_index": 2, "page_content": "无关", "source_location": {}},
    ]
    assert resolve_target_chunks(chunks, "目标短语 X")["status"] == "ambiguous"
    assert resolve_target_chunks(chunks, "目标短语 X")["chunk_index"] is None
    missing = resolve_target_chunks(chunks, "不存在的短语")
    assert missing["status"] == "not_found" and missing["chunk_index"] is None


def test_citations_use_final_source_index_not_kb_array_position():
    kb_results = [
        _kb(10, "数组第 1 位的正文：无关阶段说明"),
        _kb(20, "数组第 2 位：包含目标短语 M 的正确切片"),
        _kb(30, "数组第 3 位：另一段落"),
    ]
    end_event = {
        "sources": [
            {"index": 1, "document_id": "doc-1", "chunk_index": 20, "source_type": "kb"},
            {"index": 2, "document_id": "doc-1", "chunk_index": 30, "source_type": "kb"},
            {"index": 3, "document_id": "doc-1", "chunk_index": 10, "source_type": "kb"},
        ]
    }
    res = resolve_citations("[1]", end_event, "doc-1", kb_results, None, "目标短语 M")
    # 按检索数组位置回退会把 [1] 解释为数组第 1 位 chunk 10（不含目标短语）→ 错
    assert res["resolved_citations"][0]["chunk_index"] == 20
    assert res["target_phrase_supported"] is True
    assert res["status"] == "ok"
    mapping = resolve_final_sources(end_event, "doc-1", kb_results, None, "目标短语 M")
    assert mapping["status"] == "ok"
    assert mapping["by_index"]["1"]["contains_target_phrase"] is True
    assert mapping["by_index"]["3"]["contains_target_phrase"] is False


def test_same_chunk_index_different_document_and_unknown_citations():
    kb_results = [
        _kb(5, "目标短语 Z 在 A 文档", doc="doc-A"),
        _kb(5, "B 文档的同号切片，不含目标", doc="doc-B"),
    ]
    end_event = {"sources": [{"index": 1, "document_id": "doc-B", "chunk_index": 5, "source_type": "kb"}]}
    res = resolve_citations("[1][2]", end_event, "doc-A", kb_results, None, "目标短语 Z")
    first = res["resolved_citations"][0]
    assert first["status"] == "resolved" and first["document_id"] == "doc-B"
    assert first["contains_target_phrase"] is False
    assert res["unknown_citations"] == [{"index": 2, "reason": "index_not_in_final_sources"}]
    assert res["target_phrase_supported"] is None  # 有未知引用，不能判 false
    assert res["status"] == "partial_unknown"


def test_missing_or_duplicate_or_invalid_sources_are_unknown():
    kb_results = [_kb(1, "目标短语 Q")]
    missing = resolve_citations("[1]", None, "doc-1", kb_results, None, "目标短语 Q")
    assert missing["mapping_status"] == "missing_sources"
    assert missing["target_phrase_supported"] is None
    dup = resolve_citations(
        "[1]",
        {
            "sources": [
                {"index": 1, "document_id": "doc-1", "chunk_index": 1, "source_type": "kb"},
                {"index": 1, "document_id": "doc-1", "chunk_index": 1, "source_type": "kb"},
            ]
        },
        "doc-1",
        kb_results,
        None,
        "目标短语 Q",
    )
    assert dup["mapping_status"] == "ambiguous_sources"
    assert dup["target_phrase_supported"] is None
    bad_index = resolve_final_sources(
        {"sources": [{"index": True, "document_id": "doc-1", "chunk_index": 1}]}, "doc-1", kb_results, None, ""
    )
    assert bad_index["by_index"] == {}
    assert resolve_citations("无引用回答", {"sources": []}, "doc-1", kb_results, None, "Q")[
        "target_phrase_supported"
    ] is False
    assert parse_citation_indices("[3] [1] [3]") == [1, 3]


def test_build_trace_row_and_summary_with_reconstructed_chunks():
    chunks = reconstruct_markdown_chunks(_snapshot_like(), chunk_size=512, chunk_overlap=0)
    target_idx = resolve_target_chunks(chunks, "目标短语 A")["chunk_index"]
    kb_results = [_kb(target_idx, chunks[target_idx]["page_content"]), _kb(0, "无关")]
    trace = {
        "id": "trace-1",
        "final_answer": "结论见 [2]。",
        "total_latency_ms": 1234,
        "kb_results": kb_results,
        "retrieval_evidence": {
            "stages": [
                {
                    "name": "fusion",
                    "detail": {"selection": "rrf_top_k"},
                    "candidates": [
                        {"candidate_id": f"doc-1#{target_idx}", "rank": 2},
                    ],
                }
            ],
            "context": {"candidate_keys": ["doc-1#0"]},
        },
    }
    raw_call = {
        "arm_top_k": 3,
        "question_id": "Q1",
        "round": 1,
        "status": "completed",
        "attempts": [
            {
                "trace_id": "trace-1",
                "ask": {
                    "end_event": {
                        "sources": [
                            {"index": 1, "document_id": "doc-1", "chunk_index": 0, "source_type": "kb"},
                            {"index": 2, "document_id": "doc-1", "chunk_index": target_idx, "source_type": "kb"},
                        ]
                    }
                },
                "answer_eval": {"label": "correct", "rule_version": 1},
            }
        ],
    }
    row = build_trace_row(raw_call, trace, chunks, {}, "doc-1", "目标短语 A")
    assert row["target"]["chunk_index"] == target_idx
    assert row["target"]["rank_in_fusion"] == 2
    assert row["target"]["in_top_k"] is True
    assert row["target"]["in_context"] is False
    assert row["citations"]["target_phrase_supported"] is True
    assert row["kb_order_equals_source_order"] is False
    row["strict_eval"] = {"label": "correct"}
    summary = summarize_rows([row], 3)
    assert summary["target_in_top_k"] == 1
    assert summary["strict_correct"] == 1
    assert summary["reordered_rounds"] == 1
