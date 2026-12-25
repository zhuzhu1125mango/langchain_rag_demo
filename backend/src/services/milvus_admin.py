"""Milvus 管理操作：按文档/知识库删除、计数与重连（CODE-1 拆分）。"""

import logging
from typing import List

from pymilvus import AsyncMilvusClient
from pymilvus.exceptions import MilvusException

from src.config import settings

logger = logging.getLogger("milvus_service")


class AdminMixin:
    """删除、统计与连接维护，由 MilvusService 组合。"""

    async def delete_by_document_id(self, document_id):
        """按文档 ID 删除其所有切片。"""
        expr = f"document_id == '{self._safe_id(document_id)}'"
        await self.client.delete(
            collection_name=settings.milvus.MILVUS_COLLECTION_NAME,
            filter=expr
        )
        await self._throttled_flush()

    async def delete_by_document_ids(self, document_ids: List[str]):
        """按多个文档 ID 批量删除切片，最后统一 flush 一次。

        用于「一次要清掉多个文档的向量」的场景（会话记忆、批量注销等），
        避免逐条删除各自 flush 触发 Milvus 单集合 0.1 QPS 限流。

        注意：任一 ID 非法（非 UUID）会在拼接表达式时抛 ``ValueError``，
        整批都不会删——保持「要么全删要么不动」的语义，避免半批残留。
        """
        if not document_ids:
            return
        expr = "document_id in [" + ",".join(
            f"'{self._safe_id(document_id)}'" for document_id in document_ids
        ) + "]"
        await self.client.delete(
            collection_name=settings.milvus.MILVUS_COLLECTION_NAME,
            filter=expr
        )
        await self._throttled_flush()

    async def delete_by_kb_id(self, kb_id):
        """按知识库 ID 删除其下所有切片。"""
        expr = f"kb_id == '{self._safe_id(kb_id)}'"
        await self.client.delete(
            collection_name=settings.milvus.MILVUS_COLLECTION_NAME,
            filter=expr
        )
        await self._throttled_flush()

    async def delete_by_kb_ids(self, kb_ids: List[str]):
        """按多个知识库 ID 批量删除切片，并在最后统一 flush 一次。

        用于批量删除知识库场景，避免每个知识库单独 flush 触发
        Milvus 单集合 0.1 QPS 限流。
        """
        if not kb_ids:
            return
        expr = "kb_id in [" + ",".join(f"'{self._safe_id(kb_id)}'" for kb_id in kb_ids) + "]"
        await self.client.delete(
            collection_name=settings.milvus.MILVUS_COLLECTION_NAME,
            filter=expr
        )
        await self._throttled_flush()

    @classmethod
    def _kb_and_document_expr(
        cls,
        kb_ids: List[str],
        document_ids: List[str],
    ) -> str:
        """构造「按知识库或按文档」的并集表达式。

        为什么要并集：历史切片的 kb_id 字段可能为空串/旧值（schema 升级后回填
        遗漏），只按 kb_id 删除或核对会「成功但 0 影响」，这些向量随后仍可被
        检索命中且一旦 DB 记录删除就彻底无法追溯。按 document_id 独立覆盖，
        才能保证删除与残留核对没有盲区。
        """
        safe_kbs = [cls._safe_id(k) for k in kb_ids if k]
        safe_docs = [cls._safe_id(d) for d in document_ids if d]
        parts: List[str] = []
        if safe_kbs:
            parts.append("kb_id in [" + ",".join(f"'{k}'" for k in safe_kbs) + "]")
        if safe_docs:
            parts.append("document_id in [" + ",".join(f"'{d}'" for d in safe_docs) + "]")
        if not parts:
            # 空条件不能交给 Milvus（filter 为空串/None 可能被解释成全表）
            raise ValueError("没有可用的知识库 ID 或文档 ID")
        return " || ".join(parts)

    async def delete_by_kb_and_document_ids(
        self,
        kb_id: str,
        document_ids: List[str],
    ):
        """按 kb_id 与文档 ID 的并集删除单库切片（一次 flush）。"""
        expr = self._kb_and_document_expr([kb_id], list(document_ids or []))
        await self.client.delete(
            collection_name=settings.milvus.MILVUS_COLLECTION_NAME,
            filter=expr,
        )
        await self._throttled_flush()

    async def delete_by_kbs_and_document_ids(
        self,
        kb_ids: List[str],
        document_ids: List[str],
    ):
        """按多个 kb_id 与文档 ID 的并集批量删除切片（一次 flush）。"""
        expr = self._kb_and_document_expr(list(kb_ids or []), list(document_ids or []))
        await self.client.delete(
            collection_name=settings.milvus.MILVUS_COLLECTION_NAME,
            filter=expr,
        )
        await self._throttled_flush()

    async def get_document_chunks(self, document_id):
        """获取指定文档的所有切片内容。"""
        expr = f"document_id == '{self._safe_id(document_id)}'"
        results = await self.client.query(
            collection_name=settings.milvus.MILVUS_COLLECTION_NAME,
            filter=expr,
            output_fields=self._base_output_fields()
        )
        return results

    async def count(self):
        """返回集合中切片总数。"""
        results = await self.client.query(
            collection_name=settings.milvus.MILVUS_COLLECTION_NAME,
            filter="",
            output_fields=["count(*)"]
        )
        return results[0]["count(*)"]

    async def count_by_kb(self, kb_id):
        """返回指定知识库下的切片数量。"""
        expr = f"kb_id == '{self._safe_id(kb_id)}'"
        results = await self.client.query(
            collection_name=settings.milvus.MILVUS_COLLECTION_NAME,
            filter=expr,
            output_fields=["count(*)"]
        )
        return results[0]["count(*)"]

    async def _count_by_expr(self, expr: str) -> int:
        results = await self.client.query(
            collection_name=settings.milvus.MILVUS_COLLECTION_NAME,
            filter=expr,
            output_fields=["count(*)"],
        )
        return int(results[0]["count(*)"] or 0) if results else 0

    async def count_by_kb_and_document_ids(
        self,
        kb_id: str,
        document_ids: List[str],
    ) -> int:
        """统计某库与文档集合并集下的残留切片数（覆盖空 kb_id 历史数据）。"""
        expr = self._kb_and_document_expr([kb_id], list(document_ids or []))
        return await self._count_by_expr(expr)

    async def count_by_kbs_and_document_ids(
        self,
        kb_ids: List[str],
        document_ids: List[str],
    ) -> int:
        """批量统计多个库与文档集合并集下的残留切片数。"""
        expr = self._kb_and_document_expr(list(kb_ids or []), list(document_ids or []))
        return await self._count_by_expr(expr)

    async def count_by_document_ids(self, document_ids: List[str]) -> int:
        """只按文档 ID 集合统计切片数：并集计数失败时独立补验文档范围。"""
        safe_docs = [self._safe_id(d) for d in document_ids if d]
        if not safe_docs:
            return 0
        expr = "document_id in [" + ",".join(f"'{d}'" for d in safe_docs) + "]"
        return await self._count_by_expr(expr)

    @staticmethod
    def _is_rate_limit_error(exc: MilvusException) -> bool:
        """判断异常是否为 Milvus rate limit 错误。"""
        code = getattr(exc, "code", None)
        message = str(exc).lower()
        # code=8 为 Milvus 限流错误码；同时兜底匹配常见关键字
        return code == 8 or "rate limit" in message or "ratelimiter" in message

    async def drop_collection(self):
        """删除当前集合（慎用）。"""
        has_collection = await self.client.has_collection(settings.milvus.MILVUS_COLLECTION_NAME)
        if has_collection:
            await self.client.drop_collection(settings.milvus.MILVUS_COLLECTION_NAME)

    async def reconnect(self):
        """重新建立 Milvus 连接并确保集合就绪。"""
        self.client = AsyncMilvusClient(
            uri=f"http://{settings.milvus.MILVUS_HOST}:{settings.milvus.MILVUS_PORT}",
            db_name=settings.milvus.MILVUS_DATABASE
        )
        await self._ensure_collection()
