"""context_builder 单元测试。

覆盖去重、预算管理、Lost in the Middle 重排序、统一编号、多源融合等场景。
"""

import sys

import pytest
from langchain_core.documents import Document

from src.services.context_builder import ContextBuilder, estimate_token_count


class TestEstimateTokenCount:
    """token 估算测试。"""

    @pytest.fixture(autouse=True)
    def _force_fallback(self, monkeypatch):
        """屏蔽 tiktoken，固定测试字符启发式估算分支（tiktoken 是否安装因环境而异）。"""
        monkeypatch.setitem(sys.modules, "tiktoken", None)

    def test_chinese_text(self):
        """中文文本按字符估算。"""
        assert estimate_token_count("你好世界") == 4

    def test_english_text(self):
        """英文文本按词估算。"""
        assert estimate_token_count("hello world") == 2

    def test_mixed_text(self):
        """中英文混合估算。"""
        assert estimate_token_count("hello 世界") == 3


class TestContextBuilder:
    """上下文构建器核心测试。"""

    def test_empty_sources(self):
        """无来源时返回空。"""
        builder = ContextBuilder()
        context, sources = builder.build_context()
        assert context == ""
        assert sources == []

    def test_kb_docs_numbering(self):
        """知识库文档应被统一编号。"""
        docs = [
            Document(page_content="内容A", metadata={"filename": "a.txt", "score": 0.9}),
            Document(page_content="内容B", metadata={"filename": "b.txt", "score": 0.8}),
        ]
        builder = ContextBuilder()
        context, sources = builder.build_context(kb_docs=docs)

        assert "[1]" in context
        assert "[2]" in context
        assert len(sources) == 2
        assert sources[0]["source_index"] == 1
        assert sources[1]["source_index"] == 2

    def test_deduplication(self):
        """重复内容应被去重。"""
        docs = [
            Document(page_content="相同内容", metadata={"score": 0.9}),
            Document(page_content="相同内容", metadata={"score": 0.7}),
        ]
        builder = ContextBuilder()
        context, sources = builder.build_context(kb_docs=docs)

        assert len(sources) == 1
        # 保留分数更高的
        assert sources[0]["score"] == 0.9

    def test_budget_truncation(self):
        """超出预算时应截断低分片段。"""
        # 使用带空格的文本，确保 token 估算 > 1
        docs = [
            Document(page_content=" ".join(["word"] * 50), metadata={"score": 0.9}),
            Document(page_content=" ".join(["other"] * 50), metadata={"score": 0.1}),
        ]
        # 预算只够第一条（50 tokens + 10 开销）
        builder = ContextBuilder(token_budget=60, reserve_tokens=0)
        context, sources = builder.build_context(kb_docs=docs)

        assert len(sources) == 1
        assert "word" in sources[0]["content"]

    def test_lost_in_the_middle_reorder(self):
        """高相关片段应位于开头和结尾。"""
        docs = [
            Document(page_content=f"内容{i}", metadata={"score": float(score)})
            for i, score in enumerate([0.9, 0.8, 0.7, 0.6, 0.5])
        ]
        builder = ContextBuilder()
        context, sources = builder.build_context(kb_docs=docs)

        # 输入按分数降序 [0.9, 0.8, 0.7, 0.6, 0.5]
        # Lost in the Middle 后顺序应为 [0.9, 0.7, 0.5, 0.6, 0.8]
        scores = [s["score"] for s in sources]
        assert scores[0] == 0.9
        assert scores[-1] == 0.8
        assert scores[2] == 0.5

    def test_multi_source_build(self):
        """混合来源应统一编号。"""
        docs = [Document(page_content="KB内容", metadata={"score": 0.9})]
        web_sources = [{"title": "网页", "content": "Web内容", "url": "http://example.com", "score": 0.8}]
        builder = ContextBuilder()
        context, sources = builder.build_context(kb_docs=docs, web_sources=web_sources)

        assert len(sources) == 2
        assert sources[0]["source_type"] == "kb"
        assert sources[1]["source_type"] == "web"
        assert "[1]" in context and "[2]" in context

    def test_web_source_header(self):
        """网页来源应包含标题和 URL。"""
        web_sources = [{"title": "标题", "content": "内容", "url": "http://a.com", "score": 0.8}]
        builder = ContextBuilder()
        context, _ = builder.build_context(web_sources=web_sources)

        assert "标题" in context
        assert "http://a.com" in context

    def test_min_score_filter(self):
        """低于阈值的结果应被过滤。"""
        docs = [
            Document(page_content="高分", metadata={"score": 0.9}),
            Document(page_content="低分", metadata={"score": 0.1}),
        ]
        builder = ContextBuilder(min_relevance_score=0.5)
        _, sources = builder.build_context(kb_docs=docs)

        assert len(sources) == 1
        assert sources[0]["content"] == "高分"


class TestTiktokenOfflineSafety:
    """tiktoken 离线安全：缓存缺失不得触发下载，失败一次后不再重复尝试。"""

    def _reset(self, monkeypatch):
        from src.services import context_builder as cb

        monkeypatch.setattr(cb, "_TIKTOKEN_ENCODING", None)
        monkeypatch.setattr(cb, "_TIKTOKEN_UNAVAILABLE", False)
        return cb

    def test_cache_missing_skips_tiktoken_without_network_call(self, monkeypatch):
        from types import SimpleNamespace

        cb = self._reset(monkeypatch)
        calls = []

        def get_encoding(name):
            calls.append(name)
            raise AssertionError("缓存缺失时不得调用 get_encoding（会触发网络下载）")

        monkeypatch.setitem(
            sys.modules, "tiktoken", SimpleNamespace(get_encoding=get_encoding)
        )
        monkeypatch.setattr(cb, "_tiktoken_cache_ready", lambda: False)

        assert estimate_token_count("hello 世界") == 3
        assert calls == []
        assert cb._TIKTOKEN_UNAVAILABLE is True

    def test_cache_present_loads_once_and_reuses_encoding(self, monkeypatch):
        from types import SimpleNamespace

        cb = self._reset(monkeypatch)
        calls = []

        class _Encoding:
            def encode(self, text):
                return [1] * (len(text) + 1)

        def get_encoding(name):
            calls.append(name)
            return _Encoding()

        monkeypatch.setitem(
            sys.modules, "tiktoken", SimpleNamespace(get_encoding=get_encoding)
        )
        monkeypatch.setattr(cb, "_tiktoken_cache_ready", lambda: True)

        assert estimate_token_count("abc") == 4
        assert estimate_token_count("de") == 3
        assert calls == ["cl100k_base"], "encoding 加载一次后应缓存复用"

    def test_load_failure_disables_retry(self, monkeypatch):
        from types import SimpleNamespace

        cb = self._reset(monkeypatch)
        calls = []

        def get_encoding(name):
            calls.append(name)
            raise RuntimeError("corrupt cache")

        monkeypatch.setitem(
            sys.modules, "tiktoken", SimpleNamespace(get_encoding=get_encoding)
        )
        monkeypatch.setattr(cb, "_tiktoken_cache_ready", lambda: True)

        assert estimate_token_count("hello world") == 2
        assert estimate_token_count("hello world") == 2
        assert calls == ["cl100k_base"], "加载失败后应记住不可用，不得每次重试"
        assert cb._TIKTOKEN_UNAVAILABLE is True


class TestTiktokenCorruptCacheOffline:
    """本地词表缺失/截断/不可读时不得触发网络下载尝试。"""

    def test_cache_missing_truncated_or_unreadable_stays_offline(self, monkeypatch, tmp_path):
        import hashlib
        import os
        import tempfile
        from types import SimpleNamespace

        from src.services import context_builder as cb

        key = hashlib.sha1(cb._CL100K_BLOB.encode()).hexdigest()
        calls = []

        def get_encoding(name):
            calls.append(name)
            raise AssertionError("损坏/缺失词表不得调用 get_encoding（会尝试联网下载）")

        monkeypatch.setitem(
            sys.modules, "tiktoken", SimpleNamespace(get_encoding=get_encoding)
        )

        # 1) 缺文件
        cache_dir = tmp_path / "cache_missing"
        cache_dir.mkdir()
        monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(cache_dir))
        monkeypatch.setattr(cb, "_TIKTOKEN_ENCODING", None)
        monkeypatch.setattr(cb, "_TIKTOKEN_UNAVAILABLE", False)
        assert cb._tiktoken_cache_ready() is False
        assert estimate_token_count("hello 世界") == 3
        assert calls == []

        # 2) 截断词表（文件存在但内容不完整）
        cache_dir2 = tmp_path / "cache_truncated"
        cache_dir2.mkdir()
        (cache_dir2 / key).write_text("IQ== 0\nIg== 1\n", encoding="utf-8")
        monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(cache_dir2))
        monkeypatch.setattr(cb, "_TIKTOKEN_ENCODING", None)
        monkeypatch.setattr(cb, "_TIKTOKEN_UNAVAILABLE", False)
        assert cb._tiktoken_cache_ready() is False
        assert estimate_token_count("hello 世界") == 3
        assert calls == []

        # 3) 不可读/路径是目录
        cache_dir3 = tmp_path / "cache_unreadable"
        (cache_dir3 / key).mkdir(parents=True)
        monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(cache_dir3))
        monkeypatch.setattr(cb, "_TIKTOKEN_ENCODING", None)
        monkeypatch.setattr(cb, "_TIKTOKEN_UNAVAILABLE", False)
        assert cb._tiktoken_cache_ready() is False
        assert estimate_token_count("hello 世界") == 3
        assert calls == []

        # 4) 真实有效缓存（如本机存在）应仍可作为正向对照
        real_cache = os.path.join(tempfile.gettempdir(), "data-gym-cache")
        real_file = os.path.join(real_cache, key)
        if os.path.isfile(real_file):
            monkeypatch.delenv("TIKTOKEN_CACHE_DIR", raising=False)
            monkeypatch.setattr(cb, "_TIKTOKEN_ENCODING", None)
            monkeypatch.setattr(cb, "_TIKTOKEN_UNAVAILABLE", False)
            assert cb._tiktoken_cache_ready() is True
