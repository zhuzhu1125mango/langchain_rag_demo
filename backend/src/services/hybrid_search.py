"""混合检索辅助模块。

提供多路检索结果的 RRF（Reciprocal Rank Fusion）融合与 Cross-Encoder 重排序能力。
本模块设计为与 MilvusService、WebSearchService 解耦，可被知识库检索与联网搜索共同复用。
"""

import asyncio
import logging
from typing import Dict, List, Optional

from src.config import settings
from src.services.table_chunks import annotate_table_structure, apply_table_tie_break
from src.utils.error_handling import ErrorSeverity, log_exception

logger = logging.getLogger("hybrid_search")


def _result_key(result: Dict) -> str:
    """生成结果去重键：同一文档同一 chunk 视为同一条结果。"""
    doc_id = result.get("document_id") or result.get("id") or ""
    chunk_idx = result.get("chunk_index", 0)
    return f"{doc_id}::{chunk_idx}"


def reciprocal_rank_fusion(
    channel_results: Dict[str, List[Dict]],
    k: int = 60,
) -> List[Dict]:
    """对多路检索结果做 Reciprocal Rank Fusion。

    每路结果按排名赋予分数：score = 1 / (k + rank)，rank 从 1 开始。
    同一 chunk 在多个通道中出现时，分数累加；保留原始通道分数用于后续分析。

    Args:
        channel_results: 通道名称到结果列表的映射，例如
            {"dense": [...], "sparse": [...]}；多查询场景（P2-2）下通道名
            带查询序号前缀（如 "q1_dense" / "q2_sparse"），按后缀识别类型。
        k: RRF 平滑因子，默认 60。

    Returns:
        按 rrf_score 降序的结果列表，每个结果额外包含：
        - rrf_score: 融合后的总分
        - dense_score: dense 通道原始分数（如有）
        - sparse_score: sparse 通道原始分数（如有）
    """
    fused = {}

    for channel_name, results in channel_results.items():
        for rank, result in enumerate(results, start=1):
            key = _result_key(result)
            if key not in fused:
                fused[key] = {
                    **result,
                    "rrf_score": 0.0,
                    "dense_score": 0.0,
                    "sparse_score": 0.0,
                }
            rrf_score = 1.0 / (k + rank)
            fused[key]["rrf_score"] += rrf_score
            if channel_name.endswith("_dense") or channel_name == "dense":
                fused[key]["dense_score"] = result.get("score", 0.0)
            elif channel_name.endswith("_sparse") or channel_name == "sparse":
                fused[key]["sparse_score"] = result.get("score", 0.0)

    ranked = sorted(fused.values(), key=lambda x: x["rrf_score"], reverse=True)
    return ranked


class KBReranker:
    """基于 Cross-Encoder 或 Ollama 的知识库结果重排序器。

    模型加载失败或不可用时，按输入顺序（RRF 分数）直接截断返回，不阻塞主流程。
    """

    _instance = None
    _lock = asyncio.Lock()
    _model = None
    _ollama_reranker = None
    _model_loaded = False
    _model_failed = False
    _resolved_generation: Optional[str] = None
    # 连续打分失败次数：单次抖动与「模型/配置坏了」要分开对待。
    # 只记 warning 的话，后者会长期沉底，用户只感觉到「结果排序变差了」。
    _consecutive_failures = 0

    def __init__(self, model_name: Optional[str] = None, provider: Optional[str] = None):
        self.model_name = model_name or settings.processing.KB_RERANK_MODEL
        self.provider = (provider or settings.processing.KB_RERANK_PROVIDER).lower()

    @classmethod
    def _registry_reranker(cls):
        """P3：优先读取 registry 的可选 rerank 路由（当前仅支持 Ollama 托管）。"""
        try:
            from src.services.model_manager import model_manager

            resolved = model_manager.get_reranker_model()
            if resolved is not None and resolved.provider.type == "ollama":
                return resolved.model.model
        except Exception as exc:
            # 解决失败会让 rerank 悄悄退回 env 配置或关闭，需可见
            log_exception(
                logger, exc,
                action="hybrid_search.resolve_registry_reranker",
                severity=ErrorSeverity.RECOVERABLE,
                message="registry rerank 路由解析失败，回退 env 配置",
            )
            return None
        return None

    @classmethod
    def _enabled(cls) -> bool:
        """rerank 是否可用（C1：开关关闭或未配置模型时不加载模型）。"""
        if cls._registry_reranker():
            return True
        return bool(settings.processing.KB_RERANK_ENABLED and settings.processing.KB_RERANK_MODEL)

    @classmethod
    def model_loaded(cls) -> bool:
        """模型是否已成功加载（C8：此时 rerank_score 才是真实相关性分数，
        可用于阈值过滤；未加载时 rerank_score 为 RRF 排序分，不可作相关性依据）。"""
        return cls._model_loaded

    @classmethod
    async def get_instance(cls) -> "KBReranker":
        """获取重排序器单例，避免重复加载模型；registry 变更时重建。"""
        try:
            from src.services.model_manager import model_manager

            generation = model_manager.registry_generation
        except Exception:
            # 探测 registry 版本失败只影响单例是否重建，按"未知版本"继续用现有实例
            generation = ""
        if cls._resolved_generation is not None and generation != cls._resolved_generation:
            cls._instance = None
            cls._model = None
            cls._ollama_reranker = None
            cls._model_loaded = False
            cls._model_failed = False
        cls._resolved_generation = generation
        if cls._instance is None:
            registry_model = cls._registry_reranker()
            if registry_model:
                cls._instance = cls(registry_model, "ollama")
            else:
                cls._instance = cls()
        if not cls._enabled():
            # rerank 关闭：不加载模型，rerank() 走 RRF 截断路径
            return cls._instance
        if not cls._model_loaded and not cls._model_failed:
            await cls._instance._load_model()
        return cls._instance

    async def _load_model(self):
        """异步加载重排序模型。"""
        async with KBReranker._lock:
            if KBReranker._model_loaded or KBReranker._model_failed:
                return
            if self.provider == "ollama":
                try:
                    from src.services.ollama_reranker import OllamaReranker

                    logger.info(f"正在加载 Ollama 知识库重排序模型: {self.model_name}")
                    KBReranker._ollama_reranker = OllamaReranker(self.model_name)
                    KBReranker._model_loaded = True
                    logger.info("Ollama 知识库重排序模型加载完成")
                except Exception as e:
                    log_exception(
                        logger, e,
                        action="hybrid_search.load_ollama_reranker",
                        severity=ErrorSeverity.RECOVERABLE,
                        message="Ollama 知识库重排序模型加载失败，按 RRF 分数直接截断",
                        model=self.model_name,
                    )
                    KBReranker._model_failed = True
                    KBReranker._ollama_reranker = None
                return
            try:
                from sentence_transformers import CrossEncoder

                logger.info(f"正在加载知识库重排序模型: {self.model_name}")
                # D 显存防抖：显式绑定 CPU，避免 CrossEncoder 抢占 qwen3:4b 的
                # 有限显存（与 embedding num_gpu=0 共同消除模型换入换出）
                # kb_retrieval 优化：KB_RERANK_MAX_LENGTH 配置化打分输入截断，
                # 未配置时保持模型默认（512）行为不变
                ce_kwargs: Dict = {"device": "cpu"}
                if settings.processing.KB_RERANK_MAX_LENGTH:
                    ce_kwargs["max_length"] = settings.processing.KB_RERANK_MAX_LENGTH
                KBReranker._model = await asyncio.to_thread(CrossEncoder, self.model_name, **ce_kwargs)
                KBReranker._model_loaded = True
                logger.info("知识库重排序模型加载完成")
            except Exception as e:
                log_exception(
                    logger, e,
                    action="hybrid_search.load_cross_encoder",
                    severity=ErrorSeverity.RECOVERABLE,
                    message="知识库重排序模型加载失败，按 RRF 分数直接截断",
                    model=self.model_name,
                )
                KBReranker._model_failed = True
                KBReranker._model = None

    async def rerank(
        self,
        query: str,
        results: List[Dict],
        top_k: int = 5,
        score_queries: Optional[List[str]] = None,
    ) -> List[Dict]:
        """对候选结果重排序。

        Args:
            query: 原始查询文本（未提供 ``score_queries`` 时作为唯一打分基准）。
            results: 候选结果列表，每个元素至少包含 content / score / rrf_score。
            top_k: 返回结果数量上限。
            score_queries: 可选的多条打分查询。提供时每个候选分别与每条查询打分，
                **取最大值**作为 rerank_score（复合问句的「任一子问题相关即相关」）。
                用于多查询检索：长复合问句下表格行会被打到 0.03，而其子查询能到 0.98；
                取 max 可把这类候选捞回，代价是打分 pair 数 × 查询数。
                ``query`` 仍用于日志/语义基准，不参与打分（除非它也在列表里）。

        Returns:
            重排序后的结果列表，每个结果额外包含 `rerank_score`。
            若模型不可用，返回按 rrf_score 排序的前 top_k 个结果，rerank_score 等于 rrf_score。
        """
        if not results:
            return []

        # 结构信号在打分前就挂上：同一张表的多行共享 table_key，行级块/整表块标为
        # table_row / table_block。走 RRF 回退时也保留，便于 trace 区分「排序差」
        # 和「表格块根本没进池」——两者的修法完全不同。
        annotate_table_structure(results)

        if not KBReranker._model_loaded:
            sorted_results = sorted(results, key=lambda x: x.get("rrf_score", 0.0), reverse=True)
            return [
                dict(
                    r,
                    rerank_score=r.get("rrf_score", 0.0),
                    rerank_fallback=True,
                    score_source="rrf",
                )
                for r in sorted_results[:top_k]
            ]

        try:
            # 去重保序：同一子查询重复出现只浪费算力；空查询直接忽略。
            score_queries = list(dict.fromkeys(q for q in (score_queries or []) if q and q.strip()))
            if not score_queries:
                score_queries = [query]

            # 每个候选取「与各查询打分的最大值」：复合问句是若干子问题的集合，
            # 命中任一子问题就该算相关。逐查询串行打分（而非把 N×M 个 pair 一次性并发），
            # 避免 Ollama 侧几十条请求同时打进来。
            best_scores: List[Optional[float]] = [None] * len(results)
            for qi, score_query in enumerate(score_queries, start=1):
                pairs = [[score_query, r.get("content", "")] for r in results]
                if self.provider == "ollama" and KBReranker._ollama_reranker is not None:
                    scores = await KBReranker._ollama_reranker.predict(pairs)
                else:
                    scores = await asyncio.to_thread(KBReranker._model.predict, pairs)

                # 打分失败的条目为 None：不能当作 0 分参与过滤，否则整批被
                # KB_RERANK_MIN_SCORE 滤空，表现成「知识库没有相关内容」。
                # 部分失败即整批回退 RRF，避免 0~1 重排分与 RRF 分混排造成次序错乱。
                failed = sum(1 for score in scores if score is None)
                if failed:
                    raise RuntimeError(
                        f"重排打分失败 {failed}/{len(scores)} 条"
                        f"（查询 {qi}/{len(score_queries)}），整批回退 RRF 排序"
                    )
                for idx, score in enumerate(scores):
                    value = float(score)
                    if best_scores[idx] is None or value > best_scores[idx]:
                        best_scores[idx] = value

            for result, score in zip(results, best_scores):
                result["rerank_score"] = float(score if score is not None else 0.0)
            KBReranker._consecutive_failures = 0

            min_score = settings.processing.KB_RERANK_MIN_SCORE
            # 分数接近时表格类块优先：只在相邻分差 ≤ ε 的连续段内交换次序，
            # 不做「表格统一加分」（结构不是相关性证据）。ε=0 退化为纯分数排序。
            # 详见 config.KB_RERANK_TABLE_TIE_EPS 的实测数据与边界。
            ranked = apply_table_tie_break(
                [r for r in results if r["rerank_score"] >= min_score],
                score_key="rerank_score",
                eps=settings.processing.KB_RERANK_TABLE_TIE_EPS,
            )
            return ranked[:top_k]
        except Exception as e:
            # 分级刻意分两档：
            # - 单次失败 → recoverable：降级到 RRF 仍在工作，一次抖动不值得报警；
            # - 连续 ≥3 次 → reportable：这不是抖动，是模型名错/服务没起，
            #   再往上涨是「排序悄悄变差」——用户看不到错误，只能靠日志报出来。
            KBReranker._consecutive_failures += 1
            severity = (
                ErrorSeverity.REPORTABLE
                if KBReranker._consecutive_failures >= 3
                else ErrorSeverity.RECOVERABLE
            )
            log_exception(
                logger, e,
                action="hybrid_search.rerank",
                severity=severity,
                message="知识库重排序失败，降级为 RRF 截断",
                candidates=len(results),
                score_queries=len(score_queries),
                consecutive_failures=KBReranker._consecutive_failures,
            )
            sorted_results = sorted(results, key=lambda x: x.get("rrf_score", 0.0), reverse=True)
            # 必须打标：这批结果的 rerank_score 其实是 RRF 分（数量级 1/61≈0.016），
            # 不是 0~1 的相关性分。下游的相关性门禁只看 rerank_score，会把它们
            # 全部判成不相关并清空上下文 —— 用户看到的正是「知识库里没有相关内容」。
            # 2026-11-08 故障演练（reranker 指向不存在的模型）实测到这条链路。
            return [
                dict(
                    r,
                    rerank_score=r.get("rrf_score", 0.0),
                    rerank_fallback=True,
                    score_source="rrf",
                )
                for r in sorted_results[:top_k]
            ]


async def rerank_results(query: str, results: List[Dict], top_k: int = 5) -> List[Dict]:
    """便捷函数：获取重排序器实例并执行重排序。"""
    reranker = await KBReranker.get_instance()
    return await reranker.rerank(query, results, top_k=top_k)


async def rerank_results_multi(queries: List[str], results: List[Dict], top_k: int = 5) -> List[Dict]:
    """多查询重排序：每个候选与每条查询打分取最大值（见 ``KBReranker.rerank``）。

    只在多查询检索路径使用，由 ``KB_MULTI_QUERY_RERANK_MAX_SUBQUERY`` 控制。
    首元素约定为原始问题，用于重排序器的语义基准与日志；打分覆盖全部查询。
    """
    queries = [q for q in (queries or []) if q and q.strip()]
    if not queries:
        return []
    reranker = await KBReranker.get_instance()
    return await reranker.rerank(queries[0], results, top_k=top_k, score_queries=queries)
