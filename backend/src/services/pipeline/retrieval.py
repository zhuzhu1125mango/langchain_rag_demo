"""检索、决策与上下文相关方法（自 rag_chain.py 拆出的 Mixin）。

包含：语义相关性评估、统一检索入口、知识库使用决策、策略状态读写、
上下文增强委托与来源信息提取。
"""

import asyncio
import logging
from typing import Any, Dict, List, Optional

from src.config import settings
from src.services.kb_retrieval_service import KBRetrievalService
from src.services.pipeline.state import _request_decision, _request_retrieval_score
from src.utils.error_handling import ErrorSeverity, log_exception

logger = logging.getLogger("rag_system")

# 「相关性无法度量」只需说明一次：模型缺失是部署期问题，不是请求级故障，
# 每个请求都刷一条会把日志冲掉。
_similarity_unavailable_logged = False
_rerank_probe_logged = False


def _log_similarity_unavailable(exc: Optional[BaseException] = None) -> None:
    """记录「语义相关性兜底不可用，门禁退化为放行」（进程内只记首次）。"""
    global _similarity_unavailable_logged
    if _similarity_unavailable_logged:
        return
    _similarity_unavailable_logged = True
    log_exception(
        logger,
        exc if exc is not None else ImportError("sentence-transformers 不可用"),
        action="pipeline.relevance.fallback",
        severity=ErrorSeverity.REPORTABLE,
        message="相关性无法度量，知识库检索结果一律放行（KB_RELEVANCE_SCORE_THRESHOLD 失效，仅记首次）",
        threshold=settings.processing.KB_RELEVANCE_SCORE_THRESHOLD,
    )


class RetrievalMixin:
    """检索 / 决策 / 上下文增强方法集（由 RAGChain 组装）。"""

    def _init_similarity_model(self):
        """初始化语义相似度模型（延迟加载）"""
        if self.sentence_transformer is None:
            try:
                from sentence_transformers import SentenceTransformer, util
                # D 显存防抖：显式绑定 CPU，避免与 qwen3:4b 争抢有限显存
                self.sentence_transformer = SentenceTransformer('all-MiniLM-L6-v2', device="cpu")
                self.similarity_util = util
            except Exception as exc:
                # 依赖缺失或权重损坏都归为「度量能力不可用」：相关性门禁退化为放行，
                # 不能让一次模型加载失败把整轮检索打成 500。
                self.sentence_transformer = None
                _log_similarity_unavailable(exc)

    async def _calculate_relevance(self, question, docs):
        """
        计算检索文档与问题的相关性

        C 优化：检索阶段已用 CrossEncoder 打好 rerank_score（本身就是相关性分数），
        优先复用，避免重复加载 all-MiniLM-L6-v2 并对 N 个文档逐条串行 encode
        （每次检索省 0.3~0.8s + 一个模型）。reranker 未加载时 rerank_score 退化为
        RRF 排序分、不可作相关性依据，此时才回退到语义相似度兜底。

        Args:
            question: 用户问题
            docs: 检索到的文档列表

        Returns:
            tuple: (avg_score, has_relevant)
                - avg_score: 平均相关度分数
                - has_relevant: 是否有相关文档
        """
        if not docs or len(docs) == 0:
            return 0.0, False

        # 邻块 / 整节回填进来的块不参与门禁：它们的分数是**沿用父块的**，不是自己被打出来的。
        # 让它们参与平均分等于用「复制过的分数」重新投票——回填越多，平均分越向父块靠，
        # 阈值判定会被这次改动悄悄改掉。门禁只看原始入选的块，与回填前逐位一致。
        gate_docs = [
            d
            for d in docs
            if not getattr(d, "metadata", {}).get("neighbor_expand")
            and not getattr(d, "metadata", {}).get("section_expand")
        ] or docs

        def _uses_real_rerank(doc) -> bool:
            meta = getattr(doc, "metadata", {}) or {}
            if meta.get("rerank_fallback"):
                return False
            if meta.get("score_source") in ("dense", "rrf"):
                return False
            return True

        # 优先复用 reranker 真实相关性分数（接上 KB_RELEVANCE_SCORE_THRESHOLD）。
        # 但「模型已加载」不等于「这批分数是真的」：
        # - 整批打分失败时 hybrid_search 回退 RRF 并标 rerank_fallback，此时
        #   rerank_score≈0.016；
        # - hybrid 失败或关闭后走 dense 降级，metadata.score_source="dense"，
        #   rerank_score 只是缺省 0.0（不是相关性 0 分）。
        # 两种都拿 rerank_score 跟阈值比会把所有候选判成不相关、清空上下文，
        # 用户看到「知识库里没有相关内容」，而库里明明有。（2026-11-08 演练实测）
        if self._rerank_score_available() and not any(
            not _uses_real_rerank(doc) for doc in gate_docs
        ):
            threshold = settings.processing.KB_RELEVANCE_SCORE_THRESHOLD
            scores = [
                float(getattr(doc, "metadata", {}).get("rerank_score", 0.0) or 0.0)
                for doc in gate_docs
            ]
            if scores:
                avg_score = sum(scores) / len(scores)
                has_relevant = any(s >= threshold for s in scores) or avg_score >= threshold
                return avg_score, has_relevant

        # 兜底：reranker 不可用时用轻量语义相似度模型批量 encode（一次调用替代 N+1 次串行）
        self._init_similarity_model()

        if self.sentence_transformer is None:
            # 测不出来时对「是否相关」只能 fail-open（不丢知识库结果），但分数不能编：
            # 原先返回常量 0.6，看起来像测过且刚好过阈值，实际是假数据，
            # 会把「检索相关度」指标、评测与 badcase 复盘一起带偏。
            _log_similarity_unavailable()
            return 0.0, True

        texts = [
            question,
            *[
                doc.page_content if hasattr(doc, "page_content") else str(doc)
                for doc in gate_docs
            ],
        ]
        embeddings = await asyncio.to_thread(self.sentence_transformer.encode, texts)
        question_embedding = embeddings[0]
        doc_embeddings = embeddings[1:]
        total_score = 0.0
        relevant_count = 0

        for doc_embedding in doc_embeddings:
            score = float(self.similarity_util.cos_sim(question_embedding, doc_embedding))
            total_score += score
            if score >= self.similarity_threshold:
                relevant_count += 1

        avg_score = total_score / len(docs)
        has_relevant = relevant_count > 0 or avg_score >= self.similarity_threshold

        return avg_score, has_relevant

    @staticmethod
    def _rerank_score_available() -> bool:
        """KB reranker 是否已加载（此时 rerank_score 才是真实相关性分数）。

        未加载时 hybrid_search 会令 rerank_score=rrf_score（数量级 ~1/61），
        不可作相关性依据，须走语义相似度兜底。
        """
        global _rerank_probe_logged
        try:
            from src.services.hybrid_search import KBReranker

            return KBReranker.model_loaded()
        except Exception as exc:
            # 探测失败会静默改走语义兜底：相关性判定口径在无人察觉时换了一套
            if not _rerank_probe_logged:
                _rerank_probe_logged = True
                log_exception(
                    logger,
                    exc,
                    action="pipeline.relevance.rerank_probe",
                    severity=ErrorSeverity.RECOVERABLE,
                    message="rerank 就绪探测失败，改用语义相似度判定相关性（仅记首次）",
                )
            return False

    def get_last_retrieval_score(self):
        """
        获取上一次检索的相关性分数

        Returns:
            float: 相关性分数（请求级隔离，未经过检索时为 0.0）
        """
        return _request_retrieval_score.get()

    def _get_retriever(self):
        """
        获取或创建检索器（延迟初始化）

        当前 VectorStoreManager 使用 MilvusService 直接搜索，不再提供 LangChain retriever，
        因此始终返回 None。文档检索由 _retrieve_documents 直接调用 search 完成。

        Returns:
            None
        """
        return None

    def _has_vector_store(self):
        """
        检查向量库是否存在

        Returns:
            bool: True表示向量库存在并可用
        """
        return self.vector_store is not None and self.vector_store.milvus_service is not None

    async def _should_use_knowledge_base(self, question, history=None, kb_ids=None, use_web_search=False, search_mode="simple"):
        """
        判断是否需要使用知识库（使用决策管道）

        保持向后兼容的方法，使用决策管道进行判断

        Args:
            question: 用户问题
            history: 历史对话列表
            kb_ids: 选中的知识库ID列表（可选）
            use_web_search: 是否使用联网搜索（可选）
            search_mode: 搜索模式（可选）：simple/function_calling/agent

        Returns:
            bool: True表示需要使用知识库，False表示直接回答
        """
        if not self._has_vector_store():
            return False

        return await self._make_decision(question, kb_ids, history, use_web_search=use_web_search, search_mode=search_mode)

    def get_last_strategy_confidences(self):
        """
        获取上一次策略判断的各策略置信度（保持向后兼容）

        Returns:
            Dict[str, float]: 各策略置信度字典（请求级隔离，本请求未决策时为空）
        """
        decision = _request_decision.get()
        if decision:
            return decision.strategy_results
        return {}

    async def _make_decision(self, question, kb_ids=None, history=None, force_mode=None, use_web_search=False, search_mode="simple"):
        """
        使用决策管道判断是否需要使用知识库

        Args:
            question: 用户问题
            kb_ids: 选中的知识库ID列表
            history: 历史对话列表
            force_mode: 强制问答模式
            use_web_search: 是否使用联网搜索
            search_mode: 搜索模式（可选）：simple/function_calling/agent

        Returns:
            bool: True表示需要使用知识库，False表示直接回答
        """
        decision = await self.decision_pipeline.decide(
            question, kb_ids, history, force_mode, use_web_search, search_mode
        )
        # 写入请求级 ContextVar：并发请求各自可见自己的决策结果
        _request_decision.set(decision)
        return decision.should_use_kb

    def get_last_decision(self):
        """
        获取上一次的完整决策结果（请求级隔离）

        注意：set 与 get 必须在同一 asyncio Task 内；跨 Task 读取将得到 None。

        Returns:
            DecisionResult or None: 决策结果
        """
        return _request_decision.get()

    def get_last_reasoning(self) -> List[Dict[str, Any]]:
        """
        获取上一次问答链路的 reasoning 步骤列表。

        Returns:
            List[Dict[str, Any]]: reasoning 步骤字典列表
        """
        return self.last_reasoning

    def get_strategy_status(self):
        """
        获取策略管理器状态

        Returns:
            Dict[str, Dict[str, float]]: 策略状态字典
        """
        return self.strategy_manager.get_strategy_status()

    def set_strategy_weight(self, strategy_name, weight):
        """
        设置策略权重

        Args:
            strategy_name: 策略名称
            weight: 权重值（0.0-1.0）
        """
        self.strategy_manager.set_weight(strategy_name, weight)

    def set_decision_threshold(self, threshold):
        """
        设置决策阈值

        Args:
            threshold: 阈值（0.0-1.0）
        """
        self.strategy_manager.set_threshold(threshold)

    async def _retrieve_documents(self, question, kb_ids=None, document_ids=None, query_embedding=None, queries=None):
        """
        根据问题检索相关文档（委托给统一检索服务 KBRetrievalService）。

        阶段一升级：优先使用混合检索（dense + BM25 + RRF + rerank），
        未启用或失败时回退到纯 dense 检索。
        P2-2：queries 提供多个改写查询且混合检索开启时，走多查询并行检索
        （跨查询 RRF 融合，rerank 仍用原始问题）。

        Args:
            question: 用户问题
            kb_ids: 指定的知识库ID列表（可选）
            document_ids: 指定的文档ID列表（可选）
            query_embedding: 预计算的 query 向量（来自语义缓存查找），传入时跳过重复计算
            queries: 改写后的多查询列表（可选，首元素必须为 question）

        Returns:
            list: 检索到的Document对象列表
        """
        if self.kb_retrieval_service is None:
            self.kb_retrieval_service = KBRetrievalService(self.vector_store)
        # 保留原 _has_vector_store 防护：空壳实例（Milvus 未初始化）直接返回空
        if not self._has_vector_store():
            return []
        return await self.kb_retrieval_service.retrieve(
            question,
            kb_ids=kb_ids,
            document_ids=document_ids,
            query_embedding=query_embedding,
            queries=queries,
        )

    async def _update_conversation_summary(self, history: list, session_id: str = "") -> str:
        """
        更新对话摘要，用于长对话的上下文管理

        委托给 ContextEnhancer 处理。

        Args:
            history: 历史对话列表
            session_id: 会话ID（摘要按会话隔离）

        Returns:
            str: 更新后的对话摘要
        """
        return await self.context_enhancer._update_conversation_summary(history, session_id)

    async def enhance_context(self, question: str, history: list, session_id: str = "") -> dict:
        """
        增强上下文处理，包括指代消解和上下文优化

        委托给 ContextEnhancer 处理。

        Args:
            question: 当前问题
            history: 历史对话列表
            session_id: 会话ID（摘要按会话隔离）

        Returns:
            dict: 包含增强后的问题和上下文信息
        """
        return await self.context_enhancer.enhance_context(question, history, session_id)

    def _extract_source_info(self, docs):
        """
        从检索到的文档中提取来源信息（支持答案溯源）

        Args:
            docs: Document对象列表

        Returns:
            tuple: (source_texts, source_metadata)
                - source_texts: 来源文档文本列表
                - source_metadata: 来源元信息列表，包含filename、chunk_index、document_id等
        """
        source_texts = []
        source_metadata = []

        for doc in docs:
            source_texts.append(doc.page_content)

            metadata = doc.metadata if hasattr(doc, 'metadata') else {}
            source_metadata.append({
                'document_id': metadata.get('document_id', ''),
                'filename': metadata.get('filename', 'unknown'),
                'source': metadata.get('source', ''),
                'chunk_index': metadata.get('chunk_index', 0),
                'total_chunks': metadata.get('total_chunks', 1),
                'source_kind': metadata.get('source_kind', 'raw'),
                'page_content': doc.page_content[:200] + '...' if len(doc.page_content) > 200 else doc.page_content
            })

        return source_texts, source_metadata
