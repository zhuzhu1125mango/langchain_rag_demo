"""SEC-14 账号注销的缓存失效回归测试。

背景：`delete_user_account` 曾从 `src.services.cache_service` 导入
`invalidate_kb_list_cache`（该函数实际在 `src.api.knowledge_base`），
ImportError 又被 `except Exception: pass` 静默吞掉 —— 注销后知识库列表缓存
从未失效，前端会继续显示已删除的知识库。本测试锁定修复。

R17 补充：无文档/知识库向量资源时不得连接本地向量库（localhost:19530）；
有资源时保持原有删除尝试与 REPORTABLE 告警语义。
"""

import logging
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services import account_service


class _FakeResult:
    """模拟 SQLAlchemy Result：注销链路需要 scalars().all()、first() 与 rowcount。"""

    def __init__(self, rows=None, rowcount=0):
        self._rows = rows or []
        self.rowcount = rowcount

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)

    def first(self):
        # users 行锁存在性检查：默认模拟用户存在（返回非空哨兵）。
        return self._rows[0] if self._rows else object()


class _FakeDB:
    def __init__(self):
        self.commits = 0
        self.rollbacks = 0

    async def execute(self, stmt):
        # 查询（select）返回空集合；删除（delete）返回 rowcount=0
        return _FakeResult()

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1


@pytest.mark.asyncio
async def test_delete_user_account_invalidates_kb_list_cache(monkeypatch):
    """注销必须真正触发知识库列表缓存失效（空知识库时也应调用一次）。"""
    calls = []

    async def _record(user_id):
        calls.append(user_id)

    monkeypatch.setattr(
        "src.api.knowledge_base.invalidate_kb_list_cache", _record, raising=False
    )
    # 向量库 / MinIO 为外部依赖：置为可用的假单例，避免真实连接
    monkeypatch.setattr(
        "src.services.vector_store.VectorStoreManager.get_instance",
        AsyncMock(return_value=MagicMock()),
    )
    monkeypatch.setattr(
        "src.services.minio_service.MinioService.get_instance",
        AsyncMock(return_value=MagicMock()),
    )

    user_id = str(uuid.uuid4())
    summary = await account_service.delete_user_account(_FakeDB(), user_id)

    assert calls == [user_id], "注销后未失效知识库列表缓存"
    assert summary["users"] == 0  # 假 DB 无行可删，计数应为 0 而不是抛错


@pytest.mark.asyncio
async def test_kb_list_cache_failure_is_logged_not_raised(monkeypatch, caplog):
    """缓存失效失败不能阻断注销，但必须留下可恢复级记录（不再静默 pass）。"""
    import logging

    async def _boom(user_id):
        raise RuntimeError("cache down")

    monkeypatch.setattr(
        "src.api.knowledge_base.invalidate_kb_list_cache", _boom, raising=False
    )
    monkeypatch.setattr(
        "src.services.vector_store.VectorStoreManager.get_instance",
        AsyncMock(return_value=MagicMock()),
    )
    monkeypatch.setattr(
        "src.services.minio_service.MinioService.get_instance",
        AsyncMock(return_value=MagicMock()),
    )

    with caplog.at_level(logging.DEBUG, logger="rag_system"):
        await account_service.delete_user_account(_FakeDB(), str(uuid.uuid4()))

    hits = [r for r in caplog.records if "account.delete.invalidate_kb_list_cache" in r.getMessage()]
    assert hits, "注销时缓存失效失败未记录"
    assert hits[-1].levelno == logging.WARNING


class _ResourceFakeDB:
    """按 SELECT 目标表返回合成 docs/kbs/session_ids，其余查询返回空结果。"""

    def __init__(self, *, docs=None, kbs=None, session_ids=None):
        self.docs = list(docs or [])
        self.kbs = list(kbs or [])
        self.session_ids = list(session_ids or [])
        self.commits = 0
        self.rollbacks = 0

    async def execute(self, stmt):
        sql = str(stmt).lower()
        if sql.lstrip().startswith("select"):
            if "from documents" in sql:
                return _FakeResult(self.docs)
            if "from knowledge_bases" in sql:
                return _FakeResult(self.kbs)
            if "from sessions" in sql:
                return _FakeResult(self.session_ids)
        # 用户行锁检查 / 附件与在途上传查询 / 全部 delete 语句均走空结果。
        return _FakeResult()

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1


def _patch_external_dependencies(monkeypatch, *, vector_get_instance=None):
    vector_get_instance = vector_get_instance or AsyncMock(return_value=MagicMock())
    monkeypatch.setattr(
        "src.services.vector_store.VectorStoreManager.get_instance",
        vector_get_instance,
    )
    minio_get_instance = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr(
        "src.services.minio_service.MinioService.get_instance",
        minio_get_instance,
    )
    session_memory_cleanup = AsyncMock(return_value=0)
    monkeypatch.setattr(
        "src.services.agent_memory.delete_session_memories",
        session_memory_cleanup,
    )
    monkeypatch.setattr(
        "src.api.knowledge_base.invalidate_kb_list_cache",
        AsyncMock(),
    )
    monkeypatch.setattr(
        "src.services.semantic_cache_service.schedule_invalidation",
        MagicMock(),
    )
    return vector_get_instance, minio_get_instance, session_memory_cleanup


def _synthetic_doc():
    return SimpleNamespace(id=uuid.uuid4(), file_path=None)


def _synthetic_kb():
    return SimpleNamespace(id=uuid.uuid4())


@pytest.mark.asyncio
async def test_delete_account_without_docs_or_kbs_skips_vector_connection(monkeypatch, caplog):
    """R17 失败先行：空 docs/kbs 时不得获取 VectorStoreManager 连接，注销仍成功。"""
    get_instance, minio_get_instance, memory_cleanup = _patch_external_dependencies(monkeypatch)
    db = _ResourceFakeDB()  # docs/kbs/sessions 均为空

    with caplog.at_level(logging.ERROR, logger="rag_system"):
        summary = await account_service.delete_user_account(db, str(uuid.uuid4()))

    get_instance.assert_not_awaited()
    # 无向量资源时不得产生连接失败告警。
    connect_logs = [
        r for r in caplog.records if "account.delete.vectors.connect" in r.getMessage()
    ]
    assert connect_logs == []
    # 其余清理语义不变：MinIO 连接尝试、会话记忆清理入口、注销事务提交。
    minio_get_instance.assert_awaited_once()
    memory_cleanup.assert_awaited_once()
    assert db.commits == 1
    assert db.rollbacks == 0
    assert summary["users"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "with_docs,with_kbs",
    [(True, False), (False, True), (True, True)],
)
async def test_delete_account_with_vector_resources_still_deletes(
    monkeypatch, with_docs, with_kbs
):
    """有 doc/kb 时保持原逻辑：获取连接并按 ID 尝试删除对应向量。"""
    doc = _synthetic_doc() if with_docs else None
    kb = _synthetic_kb() if with_kbs else None
    vector_store = MagicMock()
    vector_store.delete_by_document_ids = AsyncMock()
    vector_store.delete_by_kb_ids = AsyncMock()
    get_instance = AsyncMock(return_value=vector_store)
    _patch_external_dependencies(monkeypatch, vector_get_instance=get_instance)

    db = _ResourceFakeDB(
        docs=[doc] if doc is not None else [],
        kbs=[kb] if kb is not None else [],
    )
    summary = await account_service.delete_user_account(db, str(uuid.uuid4()))

    get_instance.assert_awaited_once()
    if with_docs:
        vector_store.delete_by_document_ids.assert_awaited_once_with([str(doc.id)])
    else:
        vector_store.delete_by_document_ids.assert_not_awaited()
    if with_kbs:
        vector_store.delete_by_kb_ids.assert_awaited_once_with([str(kb.id)])
    else:
        vector_store.delete_by_kb_ids.assert_not_awaited()
    assert db.commits == 1
    assert summary["users"] == 0


@pytest.mark.asyncio
async def test_delete_account_vector_delete_failure_is_reported_but_commits(
    monkeypatch, caplog
):
    """doc/kb 向量删除失败保留 REPORTABLE 告警，且不阻断注销事务。"""
    doc = _synthetic_doc()
    kb = _synthetic_kb()
    vector_store = MagicMock()
    vector_store.delete_by_document_ids = AsyncMock(
        side_effect=RuntimeError("milvus document delete down")
    )
    vector_store.delete_by_kb_ids = AsyncMock(
        side_effect=RuntimeError("milvus kb delete down")
    )
    get_instance = AsyncMock(return_value=vector_store)
    _patch_external_dependencies(monkeypatch, vector_get_instance=get_instance)
    db = _ResourceFakeDB(docs=[doc], kbs=[kb])

    with caplog.at_level(logging.ERROR, logger="rag_system"):
        summary = await account_service.delete_user_account(db, str(uuid.uuid4()))

    assert db.commits == 1
    assert summary["users"] == 0
    messages = [r.getMessage() for r in caplog.records]
    doc_logs = [m for m in messages if "account.delete.vectors.document" in m]
    kb_logs = [m for m in messages if "account.delete.vectors.kb" in m]
    assert doc_logs and "severity=reportable" in doc_logs[0]
    assert kb_logs and "severity=reportable" in kb_logs[0]


@pytest.mark.asyncio
async def test_delete_account_vector_connect_failure_with_resources_reported(
    monkeypatch, caplog
):
    """有资源但向量库连接失败：保留 connect REPORTABLE 告警，后续 MinIO 与注销照常。"""
    doc = _synthetic_doc()
    kb = _synthetic_kb()
    get_instance = AsyncMock(
        side_effect=RuntimeError("localhost:19530 connection refused")
    )
    _, minio_get_instance, _ = _patch_external_dependencies(
        monkeypatch, vector_get_instance=get_instance
    )
    db = _ResourceFakeDB(docs=[doc], kbs=[kb])

    with caplog.at_level(logging.ERROR, logger="rag_system"):
        summary = await account_service.delete_user_account(db, str(uuid.uuid4()))

    get_instance.assert_awaited_once()
    connect_logs = [
        r.getMessage()
        for r in caplog.records
        if "account.delete.vectors.connect" in r.getMessage()
    ]
    assert len(connect_logs) == 1
    assert "severity=reportable" in connect_logs[0]
    assert "documents=1" in connect_logs[0]
    assert "knowledge_bases=1" in connect_logs[0]
    # 连接失败不阻断后续 MinIO 清理与注销事务。
    minio_get_instance.assert_awaited_once()
    assert db.commits == 1
    assert summary["users"] == 0
