"""子查询感知重排（候选按子查询打分取 max）的边界测试。

背景：端口题在原始长问句下，端口表行只有 0.031、启动强校验段落 0.9165；
同一表行在子查询「Milvus 端口」下是 0.981。取 max 是把这类候选捞回来的唯一方式，
但它是「多花 N 倍打分」的开关，失败回退/关闭行为必须与单查询逐位一致。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.services import hybrid_search  # noqa: E402
from src.services.hybrid_search import KBReranker, rerank_results_multi  # noqa: E402
from src.services.table_chunks import TABLE_ROW  # noqa: E402

HEADER = "| 服务 | 开发栈端口 | 生产栈端口 | 说明 |"
TEXT = "**基础设施端口**：Redis/PostgreSQL/MinIO 均仅绑定 127.0.0.1……"
ROW = f"部署指南 > 附录：端口汇总\n{HEADER}\n| Milvus | 19530 | **19531** | 向量数据库 gRPC |"
Q0 = "开发环境和生产环境的 PostgreSQL、Milvus、Redis 端口分别是多少？"
SUBS = ["PostgreSQL 端口", "Milvus 端口", "Redis 端口"]


class _FakeOllamaReranker:
    """按 (query, document) 返回预设分数的重排器替身。"""

    def __init__(self, table):
        self._table = table
        self.calls = []

    async def predict(self, pairs):
        self.calls.append([q for q, _d in pairs])
        return [self._table.get((q, d), 0.0) for q, d in pairs]


class _PartialFailReranker:
    """指定查询整批返回 None，模拟打分失败。"""

    def __init__(self, bad_query):
        self._bad = bad_query

    async def predict(self, pairs):
        if pairs and pairs[0][0] == self._bad:
            return [None for _ in pairs]
        return [0.9 for _ in pairs]


def _set_loaded(fake):
    KBReranker._model_loaded = True
    KBReranker._model_failed = False
    KBReranker._ollama_reranker = fake


def _reset():
    KBReranker._model_loaded = False
    KBReranker._model_failed = False
    KBReranker._ollama_reranker = None


@pytest.mark.asyncio
async def test_max_over_subqueries_promotes_table_row(monkeypatch):
    """长问句下文本 0.92 压过表行 0.03；子查询 max 后表行 0.98 反超。"""
    table = {
        (Q0, TEXT): 0.92,
        (Q0, ROW): 0.03,
        ("PostgreSQL 端口", TEXT): 0.60,
        ("PostgreSQL 端口", ROW): 0.97,
        ("Milvus 端口", TEXT): 0.65,
        ("Milvus 端口", ROW): 0.98,
        ("Redis 端口", TEXT): 0.55,
        ("Redis 端口", ROW): 0.72,
    }
    fake = _FakeOllamaReranker(table)
    _set_loaded(fake)
    monkeypatch.setattr(hybrid_search.KBReranker, "_registry_reranker", classmethod(lambda cls: None))
    monkeypatch.setattr("src.config.settings.processing.KB_RERANK_TABLE_TIE_EPS", 0.0)
    monkeypatch.setattr("src.config.settings.processing.KB_RERANK_MIN_SCORE", 0.0)

    try:
        results = [
            {"document_id": "deployment.md", "content": TEXT, "rrf_score": 0.03},
            {"document_id": "deployment.md", "content": ROW, "rrf_score": 0.02},
        ]
        ranked = await KBReranker(provider="ollama").rerank(
            Q0, results, top_k=2, score_queries=[Q0, *SUBS]
        )

        assert [r["content"] for r in ranked] == [ROW, TEXT]
        assert ranked[0]["rerank_score"] == pytest.approx(0.98)
        assert ranked[1]["rerank_score"] == pytest.approx(0.92)
        assert ranked[0]["structure_kind"] == TABLE_ROW
    finally:
        _reset()


@pytest.mark.asyncio
async def test_without_score_queries_uses_original_question(monkeypatch):
    """不传 score_queries 时必须逐位等于旧的单查询行为（默认关闭即走这条）。"""
    table = {(Q0, TEXT): 0.92, (Q0, ROW): 0.03}
    _set_loaded(_FakeOllamaReranker(table))
    monkeypatch.setattr(hybrid_search.KBReranker, "_registry_reranker", classmethod(lambda cls: None))
    monkeypatch.setattr("src.config.settings.processing.KB_RERANK_TABLE_TIE_EPS", 0.0)

    try:
        results = [
            {"document_id": "deployment.md", "content": TEXT, "rrf_score": 0.03},
            {"document_id": "deployment.md", "content": ROW, "rrf_score": 0.02},
        ]
        ranked = await KBReranker(provider="ollama").rerank(Q0, results, top_k=2)
        assert [r["content"] for r in ranked] == [TEXT, ROW]
        assert ranked[0]["rerank_score"] == pytest.approx(0.92)
    finally:
        _reset()


@pytest.mark.asyncio
async def test_single_query_list_is_equivalent(monkeypatch):
    """score_queries 只有一条时，结果与不传完全一致。"""
    table = {(Q0, TEXT): 0.92, (Q0, ROW): 0.03}
    _set_loaded(_FakeOllamaReranker(table))
    monkeypatch.setattr(hybrid_search.KBReranker, "_registry_reranker", classmethod(lambda cls: None))
    monkeypatch.setattr("src.config.settings.processing.KB_RERANK_TABLE_TIE_EPS", 0.0)

    try:
        results = [
            {"document_id": "deployment.md", "content": TEXT, "rrf_score": 0.03},
            {"document_id": "deployment.md", "content": ROW, "rrf_score": 0.02},
        ]
        ranked = await KBReranker(provider="ollama").rerank(
            Q0, results, top_k=2, score_queries=[Q0]
        )
        assert [r["content"] for r in ranked] == [TEXT, ROW]
    finally:
        _reset()


@pytest.mark.asyncio
async def test_one_subquery_failure_falls_back_to_rrf(monkeypatch):
    """任一批打分失败 → 整批回退 RRF，不能把 max-of-None 当低分。"""
    _set_loaded(_PartialFailReranker("Milvus 端口"))
    monkeypatch.setattr(hybrid_search.KBReranker, "_registry_reranker", classmethod(lambda cls: None))

    try:
        results = [
            {"document_id": "d1", "content": TEXT, "rrf_score": 0.01},
            {"document_id": "d2", "content": ROW, "rrf_score": 0.02},
        ]
        ranked = await KBReranker(provider="ollama").rerank(
            Q0, results, top_k=2, score_queries=[Q0, "Milvus 端口"]
        )
        assert [r["document_id"] for r in ranked] == ["d2", "d1"]
        assert all(r.get("rerank_fallback") for r in ranked)
    finally:
        _reset()


@pytest.mark.asyncio
async def test_helper_passes_all_queries(monkeypatch):
    """rerank_results_multi 把全部查询交给 reranker（首元素为语义基准）。"""
    recorded = {}

    class _Recorder:
        async def rerank(self, query, results, top_k=5, score_queries=None):
            recorded["query"] = query
            recorded["queries"] = list(score_queries or [])
            return results

    async def _fake_get_instance(cls=None):
        return _Recorder()

    monkeypatch.setattr(KBReranker, "get_instance", classmethod(_fake_get_instance))

    await rerank_results_multi(["原问题", "子查询"], [{"content": "x"}], top_k=1)
    assert recorded == {"query": "原问题", "queries": ["原问题", "子查询"]}
