"""KB 单删性能优化单元测试（#19）。

验证单删知识库复用批量删除逻辑：
- 向量按 kb_id 一次删除（不再逐文档删除）
- MinIO 使用异步并发清理（不再同步阻塞）
- 数据库记录用批量 SQL delete（不再逐 ORM delete）
"""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import Select, Delete

from src.api.knowledge_base import delete_knowledge_base
from src.models import KnowledgeBase, Document
from src.models.wiki_page import WikiPage

USER_ID = "user-1"


class FakeResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value

    def scalars(self):
        return self

    def all(self):
        return self._value


class FakeVectorStore:
    def __init__(self, error=None):
        self.kb_ids_calls = []
        self.by_document_calls = []
        self._error = error

    async def delete_by_kb_ids(self, kb_ids):
        if self._error:
            raise self._error
        self.kb_ids_calls.append(kb_ids)

    async def delete_by_document_id(self, document_id):
        self.by_document_calls.append(document_id)


class FakeMinio:
    def __init__(self, error=None):
        self.async_calls = []
        self.sync_calls = []
        self._error = error

    async def delete_file_async(self, file_path):
        if self._error:
            raise self._error
        self.async_calls.append(file_path)

    def delete_file(self, file_path):
        self.sync_calls.append(file_path)


class FakeDB:
    """记录 execute 语句类型序列的假 AsyncSession。"""

    def __init__(self, kb, docs):
        self._kb = kb
        self._docs = docs
        self.stmt_types = []
        self.commit_calls = 0
        self.orm_delete_calls = []

    async def execute(self, stmt, *args, **kwargs):
        if isinstance(stmt, Select):
            entity = stmt.column_descriptions[0]["entity"]
            if entity is KnowledgeBase:
                self.stmt_types.append("select_kb")
                return FakeResult(self._kb)
            if entity is WikiPage:
                # P2：Wiki 级联清理查询（本测试场景无 Wiki 页 → 级联早退）
                self.stmt_types.append("select_wiki_pages")
                return FakeResult([])
            self.stmt_types.append("select_docs")
            return FakeResult(self._docs)
        if isinstance(stmt, Delete):
            table = stmt.table.name
            self.stmt_types.append(f"delete_{table}")
            return FakeResult(None)
        self.stmt_types.append("other")
        return FakeResult(None)

    async def delete(self, obj):
        self.orm_delete_calls.append(obj)

    async def commit(self):
        self.commit_calls += 1


@pytest.fixture
def kb():
    return SimpleNamespace(id=uuid.uuid4(), owner_id=USER_ID, is_default=False)


@pytest.fixture
def current_user():
    return SimpleNamespace(user_id=USER_ID, is_authenticated=True)


def make_docs():
    return [
        SimpleNamespace(id=uuid.uuid4(), file_path="minio://bucket/a.pdf"),
        SimpleNamespace(id=uuid.uuid4(), file_path="minio://bucket/b.pdf"),
        SimpleNamespace(id=uuid.uuid4(), file_path="local://legacy.txt"),
        SimpleNamespace(id=uuid.uuid4(), file_path=None),
    ]


async def run_delete(kb, current_user, vector_store, minio_service):
    db = FakeDB(kb, make_docs())
    result = await delete_knowledge_base(
        kb_id=str(kb.id), db=db, current_user=current_user
    )
    return db, result


@pytest.fixture
def cleanup_fakes(monkeypatch):
    """注入假的向量/MinIO/缓存依赖，返回 fake 实例容器供断言使用。"""
    holder = {"vector": None, "minio": None}

    vector_store = FakeVectorStore()
    minio_service = FakeMinio()
    holder["vector"] = vector_store
    holder["minio"] = minio_service

    async def fake_vector_get_instance():
        return vector_store

    async def fake_minio_get_instance():
        return minio_service

    async def fake_invalidate(user_id):
        pass

    monkeypatch.setattr(
        "src.api.knowledge_base.manage.VectorStoreManager.get_instance",
        fake_vector_get_instance,
    )
    monkeypatch.setattr(
        "src.services.minio_service.MinioService.get_instance",
        fake_minio_get_instance,
    )
    monkeypatch.setattr(
        "src.api.knowledge_base.manage.invalidate_kb_list_cache", fake_invalidate
    )
    return holder


async def run_delete(kb, current_user):
    db = FakeDB(kb, make_docs())
    result = await delete_knowledge_base(
        kb_id=str(kb.id), db=db, current_user=current_user
    )
    return db, result


class TestKbSingleDelete:

    @pytest.mark.asyncio
    async def test_uses_batch_vector_cleanup(self, kb, current_user, cleanup_fakes):
        """向量按 kb_id 一次删除，不再逐文档删除。"""
        db, result = await run_delete(kb, current_user)

        assert cleanup_fakes["vector"].kb_ids_calls == [[str(kb.id)]]
        assert cleanup_fakes["vector"].by_document_calls == []
        assert result == {"message": "知识库已删除"}

    @pytest.mark.asyncio
    async def test_uses_async_minio_cleanup(self, kb, current_user, cleanup_fakes):
        """MinIO 使用 delete_file_async 并发清理，仅处理 minio:// 路径。"""
        await run_delete(kb, current_user)

        fake_minio = cleanup_fakes["minio"]
        assert sorted(fake_minio.async_calls) == ["minio://bucket/a.pdf", "minio://bucket/b.pdf"]
        assert fake_minio.sync_calls == []

    @pytest.mark.asyncio
    async def test_db_uses_batch_sql_delete(self, kb, current_user, cleanup_fakes):
        """数据库记录使用批量 SQL delete（先 Document 后 KB），无逐 ORM delete。

        末尾的 select_wiki_pages 为 P2 级联清理查询（无 Wiki 页 → 早退，不影响主流程）。
        """
        db, _ = await run_delete(kb, current_user)

        assert db.stmt_types == [
            "select_kb",
            "select_docs",
            "delete_documents",
            "delete_knowledge_bases",
            "select_wiki_pages",
        ]
        assert db.orm_delete_calls == []
        assert db.commit_calls == 1

    @pytest.mark.asyncio
    async def test_vector_failure_not_blocking(self, kb, current_user, cleanup_fakes, monkeypatch):
        """向量清理失败不阻塞数据库记录删除。"""
        broken = FakeVectorStore(error=RuntimeError("milvus down"))
        monkeypatch.setattr(
            "src.api.knowledge_base.manage.VectorStoreManager.get_instance",
            _fake_get_instance(broken),
        )
        db, result = await run_delete(kb, current_user)

        assert result == {"message": "知识库已删除"}
        assert db.commit_calls == 1

    @pytest.mark.asyncio
    async def test_minio_failure_not_blocking(self, kb, current_user, cleanup_fakes, monkeypatch):
        """MinIO 清理失败不阻塞数据库记录删除。"""
        broken = FakeMinio(error=RuntimeError("minio down"))
        monkeypatch.setattr(
            "src.services.minio_service.MinioService.get_instance",
            _fake_get_instance(broken),
        )
        db, result = await run_delete(kb, current_user)

        assert result == {"message": "知识库已删除"}
        assert db.commit_calls == 1


def _fake_get_instance(instance):
    async def fake_get_instance():
        return instance
    return fake_get_instance


class _UnionMilvus:
    """只提供并集核对方法的 Milvus 桩（模拟新实现）。"""

    def __init__(self, residuals):
        self._residuals = list(residuals)
        self.count_calls = []

    async def count_by_kb_and_document_ids(self, kb_id, document_ids):
        self.count_calls.append((kb_id, list(document_ids)))
        return self._residuals.pop(0) if self._residuals else 0


class _UnionVectorStore:
    """支持 kb_id||document_id 并集删除的新版 VectorStoreManager 桩。"""

    def __init__(self, *, residual_after=None, fail_union=False):
        self.milvus_service = _UnionMilvus(residual_after or [0])
        self.fail_union = fail_union
        self.union_delete_calls = []
        self.doc_delete_calls = []
        self.legacy_kb_calls = []

    async def delete_by_kb_and_document_ids(self, kb_id, document_ids):
        self.union_delete_calls.append((kb_id, list(document_ids)))
        if self.fail_union:
            raise RuntimeError("milvus down")

    async def delete_by_document_ids(self, document_ids):
        self.doc_delete_calls.append(list(document_ids))

    async def delete_by_kb_ids(self, kb_ids):
        self.legacy_kb_calls.append(list(kb_ids))


class TestKbUnionVectorCleanup:
    """删除与残留核对必须覆盖「kb_id 为空串」的历史切片：按库 ∪ 文档并集。"""

    async def _run(self, monkeypatch, cleanup_fakes, store):
        async def fake_get_instance():
            return store

        monkeypatch.setattr(
            "src.api.knowledge_base.manage.VectorStoreManager.get_instance",
            fake_get_instance,
        )
        kb = SimpleNamespace(id=uuid.uuid4(), owner_id=USER_ID, is_default=False)
        user = SimpleNamespace(user_id=USER_ID, is_authenticated=True)
        db = FakeDB(kb, make_docs())
        await delete_knowledge_base(kb_id=str(kb.id), db=db, current_user=user)
        expected_doc_ids = [str(d.id) for d in db._docs]
        return kb, expected_doc_ids

    @pytest.mark.asyncio
    async def test_single_delete_uses_union_of_kb_and_documents(self, monkeypatch, cleanup_fakes):
        store = _UnionVectorStore(residual_after=[0])
        kb, doc_ids = await self._run(monkeypatch, cleanup_fakes, store)

        assert store.union_delete_calls == [(str(kb.id), doc_ids)]
        assert store.legacy_kb_calls == []
        # 成功删除后也要按并集核对残留（只按 kb_id 会漏空 kb_id 旧数据）
        assert store.milvus_service.count_calls == [(str(kb.id), doc_ids)]
        assert store.doc_delete_calls == []

    @pytest.mark.asyncio
    async def test_single_delete_retries_by_documents_on_residual(self, monkeypatch, cleanup_fakes):
        store = _UnionVectorStore(residual_after=[2, 0])
        kb, doc_ids = await self._run(monkeypatch, cleanup_fakes, store)

        assert store.union_delete_calls == [(str(kb.id), doc_ids)]
        assert store.doc_delete_calls == [doc_ids]
        assert len(store.milvus_service.count_calls) == 2
        assert store.milvus_service.count_calls[1] == (str(kb.id), doc_ids)

    @pytest.mark.asyncio
    async def test_single_delete_union_failure_falls_back_to_documents(
        self, monkeypatch, cleanup_fakes
    ):
        store = _UnionVectorStore(fail_union=True, residual_after=[0])
        kb, doc_ids = await self._run(monkeypatch, cleanup_fakes, store)

        assert store.union_delete_calls == [(str(kb.id), doc_ids)]
        assert store.doc_delete_calls == [doc_ids]

    @pytest.mark.asyncio
    async def test_batch_residual_count_uses_union_method(self, monkeypatch, cleanup_fakes):
        from src.api.knowledge_base.manage import _count_kbs_residual

        milvus = SimpleNamespace()
        calls = []

        async def count_by_kbs_and_document_ids(kb_ids, doc_ids):
            calls.append((list(kb_ids), list(doc_ids)))
            return 3

        milvus.count_by_kbs_and_document_ids = count_by_kbs_and_document_ids
        store = SimpleNamespace(milvus_service=milvus)

        residual = await _count_kbs_residual(store, ["k1", "k2"], ["d1", "d2"])

        assert residual == 3
        assert calls == [(["k1", "k2"], ["d1", "d2"])]


class TestResidualVerificationTriState:
    """核验失败必须是 unknown（None），不能当作「已核对为零」。"""

    @pytest.mark.asyncio
    async def test_count_returns_none_when_union_and_kb_count_both_fail(self):
        from src.api.knowledge_base.manage import _count_kb_residual, _count_kbs_residual

        calls = []

        class _BothFailMilvus:
            async def count_by_kb_and_document_ids(self, kb_id, doc_ids):
                calls.append("union")
                raise RuntimeError("union count down")

            async def count_by_kb(self, kb_id):
                calls.append("kb")
                raise RuntimeError("kb count down")

        store = SimpleNamespace(milvus_service=_BothFailMilvus())
        assert await _count_kb_residual(store, "kb1", ["d1"]) is None
        assert calls == ["union", "kb"]
        # 批量回退：逐库核对 kb 范围，首个库失败即判未核实
        assert await _count_kbs_residual(store, ["kb1", "kb2"], ["d1"]) is None
        assert calls == ["union", "kb", "kb"]

    @pytest.mark.asyncio
    async def test_count_returns_none_when_no_count_methods(self):
        from src.api.knowledge_base.manage import _count_kb_residual

        assert await _count_kb_residual(SimpleNamespace(milvus_service=SimpleNamespace()), "kb1") is None

    @pytest.mark.asyncio
    async def test_single_delete_unverified_is_logged_not_claimed_zero(self, monkeypatch, cleanup_fakes):
        import src.api.knowledge_base.manage as manage_mod
        from src.api.knowledge_base.manage import _count_kb_residual

        class _CountFailMilvus(_UnionMilvus):
            async def count_by_kb_and_document_ids(self, kb_id, doc_ids):
                raise RuntimeError("count api down")

        class _Store(_UnionVectorStore):
            def __init__(self):
                super().__init__(residual_after=[0])
                self.milvus_service = _CountFailMilvus([0])

        store = _Store()
        logs = []
        monkeypatch.setattr(
            manage_mod,
            "log_exception",
            lambda logger, exc, **kw: logs.append(kw),
        )
        # 需验证 log_exception 捕获：管理模块内直接调用 log_exception 变量，patch 生效
        async def fake_get_instance():
            return store

        monkeypatch.setattr(
            "src.api.knowledge_base.manage.VectorStoreManager.get_instance",
            fake_get_instance,
        )
        kb = SimpleNamespace(id=uuid.uuid4(), owner_id=USER_ID, is_default=False)
        user = SimpleNamespace(user_id=USER_ID, is_authenticated=True)
        db = FakeDB(kb, make_docs())
        await delete_knowledge_base(kb_id=str(kb.id), db=db, current_user=user)

        assert await _count_kb_residual(store, str(kb.id), ["d1"]) is None
        assert any(l.get("action") == "knowledge_base.delete.vectors_unverified" for l in logs)
        assert not any(l.get("action") == "knowledge_base.delete.vectors_residual" for l in logs)
        assert any("不能视为" in (l.get("message") or "") or "不能确认" in (l.get("message") or "") for l in logs)


class TestResidualVerificationDualScope:
    """并集失败后必须库+文档两范围都核实；缺一侧即未核实。"""

    @pytest.mark.asyncio
    async def test_union_fail_kb_zero_but_document_has_residual(self):
        from src.api.knowledge_base.manage import _count_kb_residual

        calls = []

        class _Milvus:
            async def count_by_kb_and_document_ids(self, kb_id, doc_ids):
                calls.append("union")
                raise RuntimeError("union down")

            async def count_by_kb(self, kb_id):
                calls.append("kb")
                return 0  # 只查库会漏掉空 kb_id 历史切片

            async def count_by_document_ids(self, doc_ids):
                calls.append(("docs", list(doc_ids)))
                return 2

        residual = await _count_kb_residual(
            SimpleNamespace(milvus_service=_Milvus()), "kb1", ["d1"]
        )
        assert residual == 2
        assert calls == ["union", "kb", ("docs", ["d1"])]

    @pytest.mark.asyncio
    async def test_union_fail_missing_document_count_is_unverified(self, monkeypatch):
        import src.api.knowledge_base.manage as manage_mod
        from src.api.knowledge_base.manage import _count_kb_residual

        class _Milvus:
            async def count_by_kb_and_document_ids(self, kb_id, doc_ids):
                raise RuntimeError("union down")

            async def count_by_kb(self, kb_id):
                return 0

        logs = []
        monkeypatch.setattr(manage_mod, "log_exception", lambda logger, exc, **kw: logs.append(kw))
        assert await _count_kb_residual(
            SimpleNamespace(milvus_service=_Milvus()), "kb1", ["d1"]
        ) is None
        assert any(l.get("action") == "knowledge_base.delete.vectors_unverified" for l in logs)

    @pytest.mark.asyncio
    async def test_batch_fallback_counts_documents_once_not_per_kb(self):
        from src.api.knowledge_base.manage import _count_kbs_residual

        doc_calls = []

        class _Milvus:
            async def count_by_kb(self, kb_id):
                return 0

            async def count_by_document_ids(self, doc_ids):
                doc_calls.append(list(doc_ids))
                return 1

        residual = await _count_kbs_residual(
            SimpleNamespace(milvus_service=_Milvus()), ["k1", "k2"], ["d1", "d2"]
        )
        assert residual == 1
        assert doc_calls == [["d1", "d2"]], "同一文档不能在多个库循环里重复累计"
