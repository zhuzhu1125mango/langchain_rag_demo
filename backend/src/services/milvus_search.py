"""Milvus 检索：dense / sparse / 混合与结果规整（CODE-1 拆分）。"""

import asyncio
import logging
import re
import time
from typing import Any, Dict, List, Optional, Sequence


from src.config import settings
from src.services.hybrid_search import _result_key
from src.services.milvus_common import (
    _ab_rerank_top_k,
)
from src.services.table_chunks import fold_same_table_rows

logger = logging.getLogger("milvus_service")


def _record_recall_stage(
    stage_key: str,
    results: Any,
    *,
    channel: str,
    latency_ms: Any = 0,
    limit: int,
    detail: Any = None,
):
    try:
        from src.project_assistant import retrieval_evidence as evidence

        rows = list(results or [])
        candidates = [
            evidence.candidate_from_item(
                item,
                rank=index,
                score_type=channel,
                score=item.get("score") if isinstance(item, dict) else None,
            )
            for index, item in enumerate(rows, start=1)
        ]
        stage_detail = {
            "limit": limit,
            "limit_reached": len(rows) >= limit,
            "channel": channel,
        }
        if isinstance(detail, dict):
            stage_detail.update(detail)
        evidence.record_stage(
            f"{channel}_recall",
            stage_key=stage_key,
            latency_ms=latency_ms,
            candidate_count=len(rows),
            candidates=candidates,
            detail=stage_detail,
        )
    except Exception:  # noqa: BLE001 —— 诊断采集失败不影响检索
        pass


def _record_fusion_stage(
    fused: Any,
    *,
    rerank_n: int = 0,
    rrf_top_k: Optional[int] = None,
    latency_ms: Any = 0,
    detail: Any = None,
):
    """记录融合阶段候选与截断语义。

    两种路径必须区分（M3-04a 纠偏）：
    - ``rrf_top_k is not None``：未启用重排（或未配置模型），直接按 RRF 取前 K；
      被截断候选标记 ``dropped_rrf_top_k`` / ``rrf_top_k_truncation``，不写 rerank_window；
    - 否则：后续将进入真实重排，融合只截到重排窗口（``rerank_n``），
      被截断候选标记 ``dropped_rerank_window`` / ``rerank_window_truncation``。
    """
    try:
        from src.project_assistant import retrieval_evidence as evidence

        rows = list(fused or [])
        candidates = []
        if rrf_top_k is not None:
            limit = max(int(rrf_top_k), 0)
            for index, item in enumerate(rows, start=1):
                in_top_k = index <= limit
                candidates.append(
                    evidence.candidate_from_item(
                        item,
                        rank=index,
                        score_type="rrf",
                        score=item.get("rrf_score") if isinstance(item, dict) else None,
                        disposition="in_rrf_top_k" if in_top_k else "dropped_rrf_top_k",
                        reason=None if in_top_k else "rrf_top_k_truncation",
                    )
                )
            stage_detail = {
                "selection": "rrf_top_k",
                "rrf_top_k": limit,
                "dropped_by_rrf_top_k": max(len(rows) - limit, 0),
                "rerank_applied": False,
                "rerank_window": None,
            }
        else:
            limit = max(int(rerank_n), 0)
            for index, item in enumerate(rows, start=1):
                in_window = index <= limit
                candidates.append(
                    evidence.candidate_from_item(
                        item,
                        rank=index,
                        score_type="rrf",
                        score=item.get("rrf_score") if isinstance(item, dict) else None,
                        disposition="in_rerank_window" if in_window else "dropped_rerank_window",
                        reason=None if in_window else "rerank_window_truncation",
                    )
                )
            stage_detail = {
                "selection": "rerank_window",
                "rerank_window": limit,
                "dropped_by_rerank_window": max(len(rows) - limit, 0),
                "rerank_applied": True,
            }
        if isinstance(detail, dict):
            stage_detail.update(detail)
        evidence.record_stage(
            "fusion",
            stage_key="fusion",
            latency_ms=latency_ms,
            candidate_count=len(rows),
            candidates=candidates,
            detail=stage_detail,
        )
    except Exception:  # noqa: BLE001
        pass


def _record_rerank_stage(
    candidates_in: Any,
    reranked: Any,
    *,
    latency_ms: Any = 0,
    branch: str,
    fallback: bool,
    k: int,
    rerank_pairs: int,
    detail: Any = None,
):
    try:
        from src.project_assistant import retrieval_evidence as evidence

        selected_list = list(reranked or [])
        selected_keys = {
            evidence.canonical_chunk_key(item) for item in selected_list
        }
        min_score = settings.processing.KB_RERANK_MIN_SCORE
        try:
            threshold = float(min_score) if min_score is not None else 0.0
        except (TypeError, ValueError):
            threshold = 0.0
        out = []
        for index, item in enumerate(list(candidates_in or []), start=1):
            key = evidence.canonical_chunk_key(item)
            selected = key in selected_keys
            rerank_score = item.get("rerank_score") if isinstance(item, dict) else None
            if fallback:
                score = item.get("rrf_score", item.get("score"))
            else:
                score = rerank_score if rerank_score is not None else item.get("score")
            if selected:
                disposition = "selected"
                reason = None
            elif not fallback and rerank_score is not None and float(rerank_score) < threshold:
                disposition = "below_min_score"
                reason = "below_min_score"
            else:
                disposition = "outside_top_k"
                reason = "rerank_fallback_top_k" if fallback else "outside_top_k"
            out.append(
                evidence.candidate_from_item(
                    item,
                    rank=index,
                    score_type="rrf" if fallback else "rerank",
                    score=score,
                    disposition=disposition,
                    reason=reason,
                )
            )
        stage_detail = {
            "branch": branch,
            "rerank_window": len(list(candidates_in or [])),
            "rerank_pairs": rerank_pairs,
            "selected": len(selected_list),
            "final_k": k,
            "min_score": threshold,
        }
        if isinstance(detail, dict):
            stage_detail.update(detail)
        evidence.record_stage(
            "rerank",
            stage_key="rerank",
            status="fallback" if fallback else "done",
            latency_ms=latency_ms,
            reason="rerank_fallback" if fallback else None,
            candidate_count=len(list(candidates_in or [])),
            candidates=out,
            detail=stage_detail,
        )
    except Exception:  # noqa: BLE001
        pass


def _record_rerank_skipped(selected: Any, *, k: int, detail: Any = None):
    try:
        from src.project_assistant import retrieval_evidence as evidence

        rows = list(selected or [])
        candidates = [
            evidence.candidate_from_item(
                item,
                rank=index,
                score_type="rrf",
                score=item.get("rrf_score") if isinstance(item, dict) else None,
                disposition="selected",
            )
            for index, item in enumerate(rows, start=1)
        ]
        stage_detail = {
            "branch": "rrf_no_rerank",
            "selection": "rrf_top_k",
            "rrf_top_k": k,
            "rerank_applied": False,
            "rerank_pairs": 0,
            "selected": len(rows),
            "final_k": k,
        }
        if isinstance(detail, dict):
            stage_detail.update(detail)
        evidence.record_stage(
            "rerank",
            stage_key="rerank",
            status="skipped",
            reason="rerank_disabled",
            candidate_count=len(rows),
            candidates=candidates,
            detail=stage_detail,
        )
    except Exception:  # noqa: BLE001
        pass

from src.utils.error_handling import ErrorSeverity, log_exception

# 「查询词全部不在词表内」只报一次：它是部署期状态（词表是在什么语料上拟合的），
# 不是请求级故障；每条请求刷一遍只会把日志冲掉。
_sparse_empty_logged = False


def _log_sparse_empty(bm25_ef) -> None:
    """查询编码结果为空：稀疏通道对本条查询无效。

    这曾经是**完全静默**的：全零向量转换后是 `[{}]`，而 `[{}]` 在 Python 里是 truthy，
    能通过 `if not query_sparse` 的检查，于是空行被发给 Milvus（或拿到空结果），
    混合检索悄悄退化为 dense 单通道——没有任何日志说明「sparse 这一路没参与」。
    2026-11-09 实测：持久化词表是在 5 条演练文本上拟合的（59 词），
    真实语料里的词对它全部不可见，稀疏索引里存的向量也几乎是空的。
    """
    global _sparse_empty_logged
    if _sparse_empty_logged:
        return
    _sparse_empty_logged = True
    log_exception(
        logger,
        RuntimeError("BM25 query vector is empty"),
        action="milvus.search.sparse_empty",
        severity=ErrorSeverity.REPORTABLE,
        message="查询词全部不在 BM25 词表内，稀疏通道被跳过（混合检索退化为 dense 单通道）",
        vocab_size=_vocab_size(bm25_ef),
        # corpus_size 是判断「词表是不是在小语料上拟合的」的关键证据：
        # 5 条演练文本 vs 532 条真实切片，光看 vocab_size 看不出来。
        corpus_size=getattr(bm25_ef, "corpus_size", 0),
    )


def _vocab_size(bm25_ef) -> int:
    """词表规模（去重词数）。

    pymilvus 的 BM25EmbeddingFunction 把词表存成 `idf` 字典，**没有** `idf_word`
    属性；照 `idf_word` 取会永远得到 0，日志里的 vocab_size 就是假的
    （2026-11-09 实测确认）。`idf_word` 仅作为历史/替身对象的兜底。
    """
    idf = getattr(bm25_ef, "idf", None)
    if isinstance(idf, dict):
        return len(idf)
    idf_word = getattr(bm25_ef, "idf_word", None)
    return len(idf_word) if idf_word else 0


def _apply_per_query_quota(
    fused: List[Dict],
    channel_results: Dict[str, List[Dict]],
    n_queries: int,
    quota: int,
) -> tuple:
    """给每条子查询留保底名额：把它召回的块提到候选集前部。

    为什么需要：多查询走跨查询 RRF 融合后**统一**截断到 `rerank_n`，原问题那条
    （q0）的高分块会把子查询召回的块整体挤出去——子查询白跑了。8 道复合题的实测
    现象就是「一张表答完」的题退步（端口 0.75→0.58、版本 0.42→0.25）。

    这里不改变任何块的内容，也不重排候选集内部次序，只把「每条子查询名次最好的
    那批块」提前到前部，让它们进得了 rerank 窗口；重排本身仍以原问题为准。

    返回 ``(重排后的 fused, 实际保底条数)``。条数交给调用方去**扩窗口**——
    保底若要抢占原候选的名额，就会把原本能过相关性门禁的块挤掉（2026-11-27 实测：
    8 题里 6 题答案变成「未找到」），所以保底必须占额外名额。

    Args:
        fused: RRF 融合结果（已按 rrf_score 降序，通常已折叠过同表行）。
        channel_results: 通道名 → 结果列表，形如 ``{"q1_dense": [...], "q1_sparse": [...]}``。
        n_queries: 查询总数（含 q0 原问题）。
        quota: 每条子查询保留的块数；<=0 或只有一条查询时原样返回。

    Returns:
        (fused, 保底条数)：保底块在前（维持各自 rrf 序），其余按原序跟随。
    """
    if quota <= 0 or n_queries <= 1 or not fused:
        return fused, 0

    fused_keys = {_result_key(r) for r in fused}
    # q0 自己召回过的块不需要保底：它们本来就在融合结果的前部竞争，
    # 真正会被挤掉的是「只有子查询看见」的那些块。
    q0_keys = {
        _result_key(r)
        for channel in ("q0_dense", "q0_sparse")
        for r in (channel_results.get(channel) or [])
    }
    reserved: List[str] = []
    seen: set = set()
    # 跳过 q0：它就是 rerank 的语义基准，本来不会缺名额
    for i in range(1, n_queries):
        picked = 0
        # 同一查询内 dense 优先、sparse 兜底：sparse 词表常 underfitted，
        # 但 dense 全空时它仍是唯一线索
        for channel in (f"q{i}_dense", f"q{i}_sparse"):
            for result in channel_results.get(channel) or []:
                key = _result_key(result)
                if key not in fused_keys or key in seen or key in q0_keys:
                    continue
                seen.add(key)
                reserved.append(key)
                picked += 1
                if picked >= quota:
                    break
            if picked >= quota:
                break

    if not reserved:
        return fused, 0
    reserved_set = set(reserved)
    head = [r for r in fused if _result_key(r) in reserved_set]
    tail = [r for r in fused if _result_key(r) not in reserved_set]
    return head + tail, len(head)


class SearchMixin:
    """向量检索与过滤表达式构造，由 MilvusService 组合。"""

    async def search(self, query, k=3, document_ids=None, kb_ids=None):
        """基于向量相似度检索相关切片（兼容旧接口，等价于 search_dense）。

        Args:
            query: 用户查询文本。
            k: 返回结果数量上限。
            document_ids: 可选，限定只在这些文档中检索。
            kb_ids: 可选，限定只在这些知识库中检索。

        Returns:
            list[dict]: 包含 content/document_id/kb_id/source/score 等字段的结果列表。
        """
        return await self.search_dense(query, k=k, document_ids=document_ids, kb_ids=kb_ids)

    async def search_dense(self, query, k=3, document_ids=None, kb_ids=None, query_embedding=None, source_kind=None, exclude_source_kinds=None):
        """Dense 向量检索通道。

        Args:
            query_embedding: 预计算的 query 向量，传入时跳过 aembed_query 避免重复计算。
        """
        if query_embedding is None:
            query_embedding = await self._get_embeddings().aembed_query(query)

        search_params = {
            "metric_type": "IP",
            "params": {"ef": settings.milvus.MILVUS_EF}
        }
        filter_expr = self._build_filter_expr(document_ids, kb_ids, source_kind=source_kind, exclude_source_kinds=exclude_source_kinds)

        results = await self.client.search(
            collection_name=settings.milvus.MILVUS_COLLECTION_NAME,
            data=[query_embedding],
            anns_field="embedding",
            search_params=search_params,
            limit=k,
            filter=filter_expr,
            output_fields=self._base_output_fields()
        )
        return self._parse_search_results(results)

    async def search_sparse(self, query, k=3, document_ids=None, kb_ids=None, source_kind=None, exclude_source_kinds=None):
        """Sparse BM25 关键词检索通道。

        若 BM25 未启用或初始化失败，返回空列表并记录日志。
        """
        if not self._sparse_enabled or not self.bm25_ef:
            logger.debug("BM25 sparse 检索未启用或未初始化，返回空结果")
            return []

        try:
            query_sparse = await asyncio.to_thread(self.bm25_ef.encode_queries, [query])
            query_sparse = self._convert_sparse_embeddings(query_sparse)
            # 空字典 = 这篇查询一个词都不在词表里。必须显式判空：
            # `[{}]` 是 truthy，光靠 `if not query_sparse` 拦不住。
            if not query_sparse or not query_sparse[0]:
                _log_sparse_empty(self.bm25_ef)
                return []
        except Exception as e:
            log_exception(
                logger, e, action="milvus.search.bm25_encode",
                message="BM25 查询编码失败，混合检索降级为纯向量",
            )
            return []

        search_params = {
            "metric_type": "IP",
            "params": {"drop_ratio_search": 0.2}
        }
        filter_expr = self._build_filter_expr(document_ids, kb_ids, source_kind=source_kind, exclude_source_kinds=exclude_source_kinds)

        try:
            results = await self.client.search(
                collection_name=settings.milvus.MILVUS_COLLECTION_NAME,
                data=query_sparse,
                anns_field="sparse_embedding",
                search_params=search_params,
                limit=k,
                filter=filter_expr,
                output_fields=self._base_output_fields()
            )
            return self._parse_search_results(results)
        except Exception as e:
            log_exception(
                logger, e, action="milvus.search.sparse",
                message="Sparse 检索失败，返回空结果",
            )
            return []

    async def fetch_chunks_by_positions(self, positions: Sequence[tuple]) -> List[Dict[str, Any]]:
        """按 `(document_id, chunk_index)` 精确补查切片（邻块回填专用）。

        为什么不走检索：邻块要的是**位置**，不是相似度。用向量或 BM25 去召回「同一个
        文档的上一块」，命中率取决于措辞是否相似，而邻块很可能在讲别的事
        （章节过渡句、相邻主题的表格行）——那正好是召回不回来的那类。

        Args:
            positions: `(document_id, chunk_index)` 列表，调用方已去重。

        Returns:
            命中的切片列表（字段同检索结果，另含 `id`）；任一位置不存在则跳过。
        """
        if not positions:
            return []
        docs = sorted({str(doc) for doc, _ in positions})
        indexes = sorted({int(idx) for _, idx in positions})
        # UUID 白名单校验后再拼表达式（Milvus filter 无参数化，同 _build_filter_expr 的理由）
        doc_expr = ",".join(f'"{self._safe_id(d)}"' for d in docs)
        idx_expr = ",".join(str(i) for i in indexes)
        # 两个 in 是笛卡尔积，可能多取到「同文档的其它块」，Python 侧再按位置过滤
        expr = f"document_id in [{doc_expr}] && chunk_index in [{idx_expr}]"
        try:
            rows = await self.client.query(
                collection_name=settings.milvus.MILVUS_COLLECTION_NAME,
                filter=expr,
                output_fields=["id", *self._base_output_fields()],
            )
        except Exception as e:  # noqa: BLE001 —— 回填失败只降级为「不补」，不能拖垮检索
            log_exception(
                logger, e, action="milvus.search.fetch_neighbors",
                message="邻块补查失败，本次不回填（检索结果仍可用）",
                positions=len(positions),
            )
            return []
        wanted = {(str(doc), int(idx)) for doc, idx in positions}
        out = []
        for row in rows or []:
            key = (str(row.get("document_id")), int(row.get("chunk_index", -1)))
            if key in wanted:
                out.append({**row, "score": 0.0})
        return out

    async def fetch_chunks_by_heading_prefix(self, prefixes: Sequence[tuple]) -> List[Dict[str, Any]]:
        """按 `(document_id, heading 前缀)` 取同一小节的其余切片（整节回填专用）。

        为什么不用检索：整节回填要的是**文档结构**，不是相似度。实测（2026-11-24）
        `4.2 恢复后必做` 在候选池里、却被重排压到第 12 名（0.064），任何 top_k
        都救不回来——它字面上不含「数据库/备份/恢复」这些词。按 heading 取数，
        等于直接问文档「这一节还有哪几块」。

        Args:
            prefixes: `(document_id, heading 前缀)` 列表，调用方已去重并截断。
                前缀形如 `"部署 > 4. 恢复"`，本方法在末尾补 `" > "` 做子级匹配。

        Returns:
            命中的切片（字段同检索结果，另含 `id`）。没有子级时返回空列表。
        """
        if not prefixes:
            return []
        out: List[Dict[str, Any]] = []
        seen: set = set()
        for doc, prefix in prefixes:
            child_prefix = f"{prefix} > "
            # LIKE 的 `%` / `_` 是通配符，heading 里可能出现（如 EMBEDDING_DIMENSION）：
            # 只做引号转义，真值判定交给下面的 Python 前缀校验（宁可多查、不可错判）
            literal = str(prefix).replace("\\", "\\\\").replace('"', '\\"')
            expr = (
                f'document_id == "{self._safe_id(doc)}" '
                f'&& heading_path like "{literal} > %"'
            )
            try:
                rows = await self.client.query(
                    collection_name=settings.milvus.MILVUS_COLLECTION_NAME,
                    filter=expr,
                    output_fields=["id", *self._base_output_fields()],
                )
            except Exception as e:  # noqa: BLE001 —— 回填失败只降级为「不补」，不能拖垮检索
                log_exception(
                    logger, e, action="milvus.search.fetch_section",
                    message="整节补查失败，本次不回填（检索结果仍可用）",
                    document_id=str(doc)[:8],
                    prefix_len=len(prefix),
                )
                continue
            for row in rows or []:
                heading = str(row.get("heading_path") or "")
                if not heading.startswith(child_prefix):
                    continue  # LIKE 通配符放宽导致的越界命中，丢掉
                key = (str(row.get("document_id")), int(row.get("chunk_index", -1)))
                if key in seen:
                    continue
                seen.add(key)
                out.append({**row, "score": 0.0})
        return out

    async def search_hybrid(self, query, k=3, document_ids=None, kb_ids=None, query_embedding=None, source_kind=None, exclude_source_kinds=None):
        """混合检索入口：dense + sparse，返回经 RRF 融合与 Cross-Encoder 重排序后的结果。
        Args:
            query: 用户查询文本。
            k: 最终返回结果数量上限。
            document_ids: 可选，限定只在这些文档中检索。
            kb_ids: 可选，限定只在这些知识库中检索。
            query_embedding: 预计算的 query 向量，传入时跳过 aembed_query 避免重复计算。
            source_kind: 可选，限定切片来源类型（如 "wiki" 只检索编译页）。
            exclude_source_kinds: 可选，排除的切片来源类型集合（如 synthesis 页不混入主检索）。

        Returns:
            list[dict]: 包含额外字段 `dense_score` / `sparse_score` / `rrf_score` / `rerank_score` 的结果列表。
        """
        from src.services.hybrid_search import reciprocal_rank_fusion, rerank_results

        # kb_retrieval 细分计时：写入请求级 ContextVar，由管线 kb_retrieval 阶段消费
        # 写入 trace stage detail（函数内 import 防循环依赖，同 hybrid_search 惯例）
        from src.services.pipeline.state import _request_retrieval_timings

        top_k = max(k, settings.processing.KB_HYBRID_SEARCH_TOP_K)
        timings: Dict[str, Any] = {}

        async def _timed(coro, key: str):
            t0 = time.perf_counter()
            try:
                return await coro
            finally:
                timings[key] = int((time.perf_counter() - t0) * 1000)

        try:
            # embed 单独计时：未预计算时在此先算再传给 search_dense（语义等价），
            # 已预计算（语义缓存复用）时 embed_ms=0
            if query_embedding is None:
                t0 = time.perf_counter()
                query_embedding = await self.embeddings.aembed_query(query)
                timings["embed_ms"] = int((time.perf_counter() - t0) * 1000)
            else:
                timings["embed_ms"] = 0

            # B2：dense/sparse 检索彼此独立，并行执行减少 IO 串行等待
            dense_results, sparse_results = await asyncio.gather(
                _timed(
                    self.search_dense(query, k=top_k, document_ids=document_ids, kb_ids=kb_ids, query_embedding=query_embedding, source_kind=source_kind, exclude_source_kinds=exclude_source_kinds),
                    "dense_ms",
                ),
                _timed(
                    self.search_sparse(query, k=top_k, document_ids=document_ids, kb_ids=kb_ids, source_kind=source_kind, exclude_source_kinds=exclude_source_kinds),
                    "sparse_ms",
                ),
            )
            _record_recall_stage(
                "dense",
                dense_results,
                channel="dense",
                latency_ms=timings.get("dense_ms", 0),
                limit=top_k,
            )
            _record_recall_stage(
                "sparse",
                sparse_results,
                channel="sparse",
                latency_ms=timings.get("sparse_ms", 0),
                limit=top_k,
            )

            t0 = time.perf_counter()
            fused = reciprocal_rank_fusion(
                {"dense": dense_results, "sparse": sparse_results},
                k=settings.processing.KB_RRF_K,
            )
            timings["rrf_ms"] = int((time.perf_counter() - t0) * 1000)

            # 融合后折叠同表行级块：同一 (文档, 表头) 只留第一个候选。
            # 必须在这里做（RRF 之后、截断之前）——线上 rerank_n = max(k, 3) 等于最终块数，
            # 重排只能排序不能换人，所以「谁进这 3 个名额」由 RRF 顺序决定。
            # 详见 src/services/table_chunks.py 的实测数据与边界说明。
            fused_before_fold = len(fused)
            fold_removed = 0
            if settings.processing.KB_TABLE_FOLD_ENABLED:
                before = len(fused)
                fused = fold_same_table_rows(fused)
                fold_removed = before - len(fused)
                timings["table_fold_removed"] = fold_removed

            # C1：rerank 关闭或未配置模型时，直接按 RRF 分数截断，不加载/调用 reranker
            if (
                not settings.processing.KB_RERANK_ENABLED
                or not settings.processing.KB_RERANK_MODEL
            ):
                # 未启用重排：实际路径是「RRF 分数排序取前 k」，不是重排窗口截断。
                # 证据必须如实标记为 RRF Top K，否则诊断会把第 k+1 名误报为 rerank_window_truncation。
                ranked = sorted(fused, key=lambda x: x.get("rrf_score", 0.0), reverse=True)
                _record_fusion_stage(
                    ranked,
                    rrf_top_k=k,
                    latency_ms=timings.get("rrf_ms", 0),
                    detail={
                        "rrf_k": settings.processing.KB_RRF_K,
                        "pre_fold_count": fused_before_fold,
                        "fold_removed": fold_removed,
                    },
                )
                timings["rerank_skipped"] = True
                timings["rerank_branch"] = "rrf_no_rerank"
                timings["rerank_pairs"] = 0
                selected = ranked[:k]
                _record_rerank_skipped(selected, k=k)
                return [
                    dict(
                        r,
                        rerank_score=r.get("rrf_score", 0.0),
                        rerank_fallback=True,
                        score_source="rrf",
                    )
                    for r in selected
                ]

            # C1：RRF 融合后先截断到 rerank 候选数再送打分，避免对全部融合候选逐条调用重排序
            rerank_n = max(k, _ab_rerank_top_k())
            _record_fusion_stage(
                fused,
                rerank_n=rerank_n,
                latency_ms=timings.get("rrf_ms", 0),
                detail={
                    "rrf_k": settings.processing.KB_RRF_K,
                    "pre_fold_count": fused_before_fold,
                    "fold_removed": fold_removed,
                },
            )
            candidates = fused[:rerank_n]
            timings["rerank_pairs"] = len(candidates)
            timings["rerank_branch"] = "single"
            reranked = await _timed(rerank_results(query, candidates, top_k=k), "rerank_ms")
            rerank_fallback = any(r.get("rerank_fallback") for r in reranked)
            if rerank_fallback:
                timings["rerank_branch"] = "rrf_fallback"
            _record_rerank_stage(
                candidates,
                reranked,
                latency_ms=timings.get("rerank_ms", 0),
                branch=timings["rerank_branch"],
                fallback=rerank_fallback,
                k=k,
                rerank_pairs=len(candidates),
            )
            return reranked
        finally:
            # 异常路径也落已累计部分，便于归因检索慢在哪一步
            _request_retrieval_timings.set(timings)

    async def search_hybrid_multi(self, queries, k=3, document_ids=None, kb_ids=None, query_embedding=None, source_kind=None, exclude_source_kinds=None):
        """多查询并行混合检索（P2-2）：N query × (dense+sparse) → 跨查询 RRF → 单次 rerank。

        与 search_hybrid 的区别：接收改写后的多查询列表并行召回，
        同一 chunk 命中多个查询通道时 rrf_score 累加（多查询共识加分）；
        rerank 语义基准固定用 queries[0]（原始/消解后问题），rerank 调用次数不变。

        Args:
            queries: 查询列表，第一个元素必须为原始（或消解后）问题。
            k: 最终返回结果数量上限。
            document_ids: 可选，限定只在这些文档中检索。
            kb_ids: 可选，限定只在这些知识库中检索。
            query_embedding: queries[0] 的预计算向量（来自语义缓存查找），传入时跳过重复计算。

        Returns:
            list[dict]: 字段同 search_hybrid。
        """
        from src.services.hybrid_search import (
            reciprocal_rank_fusion,
            rerank_results,
            rerank_results_multi,
        )
        from src.services.pipeline.state import _request_retrieval_timings

        timings_multi: Dict[str, Any] = {}

        def _record_multi(**fields: Any) -> None:
            timings_multi.update(fields)
            _request_retrieval_timings.set(timings_multi)

        queries = [q for q in queries if q and q.strip()]
        if not queries:
            return []
        top_k = max(k, settings.processing.KB_MULTI_QUERY_CHANNEL_TOP_K)

        # N × (dense + sparse) 并行召回；dense 通道失败不阻塞其他查询
        tasks = []
        for i, q in enumerate(queries):
            emb = query_embedding if i == 0 else None
            tasks.append(self.search_dense(q, k=top_k, document_ids=document_ids, kb_ids=kb_ids, query_embedding=emb, source_kind=source_kind, exclude_source_kinds=exclude_source_kinds))
            tasks.append(self.search_sparse(q, k=top_k, document_ids=document_ids, kb_ids=kb_ids, source_kind=source_kind, exclude_source_kinds=exclude_source_kinds))
        channel_outputs = await asyncio.gather(*tasks, return_exceptions=True)

        # 单通道失败降级：可用通道照常融合（sparse 通道内部已自行兜底为空列表）
        channel_results = {}
        for i in range(len(queries)):
            dense_res, sparse_res = channel_outputs[i * 2], channel_outputs[i * 2 + 1]
            if isinstance(dense_res, Exception):
                logger.warning(f"多查询 dense 通道失败（query {i}），降级跳过: {dense_res}")
                dense_res = []
            channel_results[f"q{i}_dense"] = dense_res
            channel_results[f"q{i}_sparse"] = sparse_res
            _record_recall_stage(
                f"q{i}_dense",
                dense_res,
                channel="dense",
                limit=top_k,
                detail={"query_index": i},
            )
            _record_recall_stage(
                f"q{i}_sparse",
                sparse_res,
                channel="sparse",
                limit=top_k,
                detail={"query_index": i},
            )

        fused = reciprocal_rank_fusion(channel_results, k=settings.processing.KB_RRF_K)
        fused_before_fold = len(fused)
        fold_removed = 0

        # 折叠同样插在截断之前（理由见 search_hybrid）：多查询路径若只截断不折叠，
        # 同一张表的多行照样占满窗口，两条路径的行为会不一致。
        if settings.processing.KB_TABLE_FOLD_ENABLED:
            fused_before = len(fused)
            fused = fold_same_table_rows(fused)
            fold_removed = fused_before - len(fused)

        # 子查询保底配额：融合后统一截断会把子查询召回的块整体挤掉（见函数说明）。
        # 折叠之后再做，避免保底的块正好是被折叠掉的那行。
        quota = settings.processing.KB_MULTI_QUERY_PER_QUERY_QUOTA
        reserved = 0
        if quota > 0:
            fused, reserved = _apply_per_query_quota(fused, channel_results, len(queries), quota)
        fusion_detail = {
            "rrf_k": settings.processing.KB_RRF_K,
            "pre_fold_count": fused_before_fold,
            "fold_removed": fold_removed,
            "quota_reserved": reserved,
            "query_count": len(queries),
            "channel_counts": {name: len(rows) for name, rows in channel_results.items()},
        }

        # rerank 关闭或未配置模型时，直接按 RRF 分数截断（与单查询路径语义一致：
        # 多查询路径同样标记为 RRF Top K，而不是重排窗口）。
        if (
            not settings.processing.KB_RERANK_ENABLED
            or not settings.processing.KB_RERANK_MODEL
        ):
            ranked = sorted(fused, key=lambda x: x.get("rrf_score", 0.0), reverse=True)
            _record_fusion_stage(
                ranked,
                rrf_top_k=k,
                latency_ms=0,
                detail=fusion_detail,
            )
            _record_multi(
                rerank_skipped=True,
                rerank_branch="rrf_no_rerank",
                rerank_pairs=0,
                rerank_queries=len(queries),
            )
            selected = ranked[:k]
            _record_rerank_skipped(selected, k=k, detail={"rerank_queries": len(queries)})
            return [
                dict(
                    r,
                    rerank_score=r.get("rrf_score", 0.0),
                    rerank_fallback=True,
                    score_source="rrf",
                )
                for r in selected
            ]

        # 保底占**额外**名额：不扩窗口就等于拿原候选去换，会把本来能过相关性门禁
        # 的块挤出去（2026-11-27 实测 8 题里 6 题答成「未找到」）。
        rerank_n = max(k, _ab_rerank_top_k()) + reserved
        _record_fusion_stage(
            fused,
            rerank_n=rerank_n,
            latency_ms=0,
            detail=fusion_detail,
        )
        candidates = fused[:rerank_n]
        # 子查询感知重排（默认关闭）：长复合问句会让表格行/短事实块掉到 0.0x，
        # 而它们的子查询分是 0.9x。取各查询分的 max 才能把这类候选捞回；
        # 单查询路径不受影响。见 config.KB_MULTI_QUERY_RERANK_MAX_SUBQUERY。
        branch = (
            "multi_max_subquery"
            if settings.processing.KB_MULTI_QUERY_RERANK_MAX_SUBQUERY and len(queries) > 1
            else "single"
        )
        if branch == "multi_max_subquery":
            reranked = await rerank_results_multi(queries, candidates, top_k=k)
        else:
            reranked = await rerank_results(queries[0], candidates, top_k=k)
        rerank_fallback = any(r.get("rerank_fallback") for r in reranked)
        if rerank_fallback:
            branch = "rrf_fallback"
        _record_multi(
            rerank_branch=branch,
            rerank_pairs=len(candidates),
            rerank_queries=len(queries),
            rerank_candidates=len(candidates),
        )
        _record_rerank_stage(
            candidates,
            reranked,
            latency_ms=0,
            branch=branch,
            fallback=rerank_fallback,
            k=k,
            rerank_pairs=len(candidates),
            detail={"rerank_queries": len(queries)},
        )
        return reranked

    # 过滤表达式仅接受 UUID 格式的 ID（防御表达式注入的兜底校验）
    _UUID_RE = re.compile(
        r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
    )

    @classmethod
    def _safe_id(cls, value: Any) -> str:
        """校验 ID 为 UUID 后返回其字符串形式，非法输入直接拒绝。

        Milvus filter 表达式无参数化机制，ID 一律先经此白名单校验再拼接，
        防止构造恶意字符串篡改过滤语义。

        Raises:
            ValueError: ID 不符合 UUID 格式。
        """
        v = str(value)
        if not cls._UUID_RE.match(v):
            raise ValueError(f"非法 ID，已拒绝进入过滤表达式: {v[:64]}")
        return v

    @classmethod
    def _build_filter_expr(cls, document_ids=None, kb_ids=None, source_kind=None, exclude_source_kinds=None):
        """根据 document_ids、kb_ids 与 source_kind 构建 Milvus filter 表达式。

        source_kind / exclude_source_kinds 仅允许字母/数字/下划线（≤16 字符，
        与 schema 一致），防止拼接注入篡改过滤语义。
        """
        conditions = []
        if kb_ids and len(kb_ids) > 0:
            conditions.append(f"kb_id in [{','.join([f'\"{cls._safe_id(kb)}\"' for kb in kb_ids])}]")
        if document_ids and len(document_ids) > 0:
            conditions.append(f"document_id in [{','.join([f'\"{cls._safe_id(doc_id)}\"' for doc_id in document_ids])}]")
        if source_kind:
            sk = str(source_kind)
            if len(sk) > 16 or not all(c.isalnum() or c == "_" for c in sk):
                raise ValueError(f"非法 source_kind，已拒绝进入过滤表达式: {sk[:32]}")
            conditions.append(f'source_kind == "{sk}"')
        if exclude_source_kinds:
            kinds = []
            for sk in exclude_source_kinds:
                sk = str(sk)
                if len(sk) > 16 or not all(c.isalnum() or c == "_" for c in sk):
                    raise ValueError(f"非法 exclude_source_kind，已拒绝进入过滤表达式: {sk[:32]}")
                kinds.append(f'"{sk}"')
            conditions.append(f"source_kind not in [{','.join(kinds)}]")
        return " && ".join(conditions) if conditions else None

    @staticmethod
    def _parse_search_results(results):
        """统一解析 Milvus search 返回结果。"""
        docs = []
        if not results or not results[0]:
            return docs
        for hit in results[0]:
            doc = {
                "id": hit["id"],
                "kb_id": hit["entity"].get("kb_id"),
                "document_id": hit["entity"].get("document_id"),
                "content": hit["entity"].get("content"),
                "source": hit["entity"].get("source"),
                "heading_path": hit["entity"].get("heading_path", ""),
                "chunk_index": hit["entity"].get("chunk_index"),
                "source_kind": hit["entity"].get("source_kind", "raw"),
                "score": hit["distance"]
            }
            docs.append(doc)
        return docs
