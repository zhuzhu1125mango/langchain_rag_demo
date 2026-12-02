"""重排结构信号与「分数接近时表格优先」的边界测试。

这些用例钉住三件事，任何一条放宽都会把策略从「接近时的次序微调」变成
「用先验改相关性」：

1. 结构分类只认「表头 + 一行」/「整表」，普通段落不能算表格；
2. 同一张表的多行共享 table_key（供折叠/trace），不同文档的同名表不共享；
3. ε 只作用于相邻分差 ≤ ε 的连续段，段外顺序完全不动；ε=0 必须逐位等于纯分数排序。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.services.hybrid_search import KBReranker  # noqa: E402
from src.services.table_chunks import (  # noqa: E402
    TABLE_BLOCK,
    TABLE_ROW,
    TEXT,
    annotate_table_structure,
    apply_table_tie_break,
    table_structure_of,
)

HEADER = "| 服务 | 开发栈端口 | 生产栈端口 | 说明 |"


def _row(name, doc="deployment.md", header=HEADER):
    return {
        "document_id": doc,
        "content": f"部署指南 > 附录：端口汇总\n{header}\n| {name} | 5433 | **5434** | 业务数据库 |",
    }


class TestTableStructureOf:
    def test_row_level_chunk(self):
        st = table_structure_of(_row("PostgreSQL")["content"])
        assert st["kind"] == TABLE_ROW
        assert st["table_header"] == HEADER

    def test_whole_table_chunk(self):
        text = f"## 端口\n{HEADER}\n| PostgreSQL | 5433 | 5434 | db |\n| Milvus | 19530 | 19531 | vec |"
        assert table_structure_of(text)["kind"] == TABLE_BLOCK

    def test_plain_paragraph_is_text(self):
        assert table_structure_of("端口全部错开，可同时运行。")["kind"] == TEXT

    def test_table_plus_paragraph_is_block_not_row(self):
        """表头 + 一行 + 说明段：不是行级块，但仍是表格类（整表）。"""
        text = f"heading\n{HEADER}\n| PostgreSQL | 5433 | 5434 | db |\n注意：两栈端口全部错开。"
        st = table_structure_of(text)
        assert st["kind"] == TABLE_BLOCK
        assert st["table_lines"] == 2

    def test_empty_is_safe(self):
        for value in ("", None):
            st = table_structure_of(value)
            assert st["kind"] == TEXT
            assert st["table_header"] is None


class TestAnnotate:
    def test_same_table_rows_share_table_key(self):
        items = [_row("PostgreSQL"), _row("Milvus")]
        annotate_table_structure(items)
        assert items[0]["structure_kind"] == TABLE_ROW
        assert items[0]["table_key"] == items[1]["table_key"]
        assert items[0]["table_key"].endswith(HEADER)

    def test_different_documents_do_not_share(self):
        items = [_row("PostgreSQL"), _row("PostgreSQL", doc="other.md")]
        annotate_table_structure(items)
        assert items[0]["table_key"] != items[1]["table_key"]

    def test_text_has_no_table_key(self):
        items = [{"document_id": "d1", "content": "普通段落"}]
        annotate_table_structure(items)
        assert items[0]["structure_kind"] == TEXT
        assert items[0]["table_key"] is None


class TestApplyTableTieBreak:
    def test_eps_zero_is_pure_score_order(self):
        items = [
            {"id": "text", "content": "普通段落", "rerank_score": 0.92},
            {"id": "row", "content": _row("PostgreSQL")["content"], "rerank_score": 0.91},
        ]
        annotate_table_structure(items)
        assert [x["id"] for x in apply_table_tie_break(items, eps=0.0)] == ["text", "row"]

    def test_table_wins_within_eps(self):
        items = [
            {"id": "text", "content": "**基础设施端口**：Redis/PostgreSQL 端口……", "rerank_score": 0.92},
            {"id": "row", "content": _row("PostgreSQL")["content"], "rerank_score": 0.91},
        ]
        annotate_table_structure(items)
        assert [x["id"] for x in apply_table_tie_break(items, eps=0.02)] == ["row", "text"]

    def test_score_difference_beyond_eps_is_untouched(self):
        items = [
            {"id": "text", "content": "普通段落", "rerank_score": 0.95},
            {"id": "row", "content": _row("PostgreSQL")["content"], "rerank_score": 0.90},
        ]
        annotate_table_structure(items)
        assert [x["id"] for x in apply_table_tie_break(items, eps=0.02)] == ["text", "row"]

    def test_group_boundary_is_respected(self):
        """0.99 与 0.92 差距 > ε，不能被卷进同一段；表格只在 0.92/0.90 内胜出。"""
        items = [
            {"id": "top", "content": "普通段落", "rerank_score": 0.99},
            {"id": "text", "content": "另一段正文", "rerank_score": 0.92},
            {"id": "row", "content": _row("PostgreSQL")["content"], "rerank_score": 0.90},
        ]
        annotate_table_structure(items)
        assert [x["id"] for x in apply_table_tie_break(items, eps=0.02)] == ["top", "row", "text"]

    def test_missing_structure_signal_is_treated_as_text(self):
        items = [
            {"id": "t1", "content": "a", "rerank_score": 0.9},
            {"id": "t2", "content": "b", "rerank_score": 0.89},
        ]
        assert [x["id"] for x in apply_table_tie_break(items, eps=0.05)] == ["t1", "t2"]

    def test_input_order_is_not_mutated(self):
        items = [
            {"id": "text", "content": "普通段落", "rerank_score": 0.92},
            {"id": "row", "content": _row("PostgreSQL")["content"], "rerank_score": 0.91},
        ]
        annotate_table_structure(items)
        snapshot = [x["id"] for x in items]
        apply_table_tie_break(items, eps=0.02)
        assert [x["id"] for x in items] == snapshot


class _FakeOllamaReranker:
    def __init__(self, scores_by_content):
        self._scores = scores_by_content

    async def predict(self, pairs):
        return [self._scores[doc] for _query, doc in pairs]


@pytest.mark.asyncio
async def test_kbreranker_prefers_table_on_near_tie(monkeypatch):
    """端到端：重排分接近时表格行排到文本块之前，且结构信号透传到结果。"""
    text = "**基础设施端口**：Redis/PostgreSQL/MinIO 均仅绑定 127.0.0.1……"
    row = _row("PostgreSQL")["content"]

    KBReranker._model_loaded = True
    KBReranker._model_failed = False
    KBReranker._ollama_reranker = _FakeOllamaReranker({text: 0.92, row: 0.91, "无关段落": 0.10})
    monkeypatch.setattr(
        "src.services.hybrid_search.KBReranker._registry_reranker",
        classmethod(lambda cls: None),
    )
    monkeypatch.setattr("src.config.settings.processing.KB_RERANK_TABLE_TIE_EPS", 0.02)
    monkeypatch.setattr("src.config.settings.processing.KB_RERANK_MIN_SCORE", 0.0)

    try:
        results = [
            {"document_id": "deployment.md", "content": text, "rrf_score": 0.03},
            {"document_id": "deployment.md", "content": row, "rrf_score": 0.02},
            {"document_id": "deployment.md", "content": "无关段落", "rrf_score": 0.01},
        ]
        ranked = await KBReranker(provider="ollama").rerank("端口分别是多少？", results, top_k=2)

        assert [r["content"] for r in ranked] == [row, text]
        assert ranked[0]["structure_kind"] == TABLE_ROW
        assert ranked[0]["table_key"]

        # ε=0 时必须回到纯分数顺序
        monkeypatch.setattr("src.config.settings.processing.KB_RERANK_TABLE_TIE_EPS", 0.0)
        results = [
            {"document_id": "deployment.md", "content": text, "rrf_score": 0.03},
            {"document_id": "deployment.md", "content": row, "rrf_score": 0.02},
        ]
        ranked = await KBReranker(provider="ollama").rerank("端口分别是多少？", results, top_k=2)
        assert [r["content"] for r in ranked] == [text, row]
    finally:
        KBReranker._model_loaded = False
        KBReranker._ollama_reranker = None
