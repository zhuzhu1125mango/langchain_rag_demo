"""知识库检索阶段：混合检索、rerank 与来源归并（CODE-1 拆分自 stages）。"""

import logging
import time
from typing import List, Optional

from src.config import settings
from src.services.decision_pipeline import QAMode
from src.services.pipeline.state import (
    _PipelineState,
    _request_retrieval_score,
    _request_retrieval_timings,
)
from src.services.reasoning import (
    REASONING_STEP_KB_RETRIEVE,
)
from src.utils.log_context import log_stage

logger = logging.getLogger("rag_system")

from src.utils.error_handling import ErrorSeverity, log_exception


def summarize_gate_suppression(docs, threshold: float) -> dict:
    """把「门禁清空上下文」整理成可核对的事实：分数多高、差阈值多少、丢掉的是哪块。

    为什么单独抽出来：这段判定此前是**静默**的 —— 检索到了片段、分数没够，
    直接把 `state.docs` 清空，用户看到「知识库里没有找到相关内容」，
    运维侧没有任何痕迹。2026-11-10 的离线评估（`scripts/eval_relevance_gate.py`）
    显示这种误判真实存在：24 题里 2 道「能答」的题被拒，只拦下 1 道真该拒的。
    要判断该不该动阈值，先得能量出「生产上到底拒了多少、拒的是什么」，
    所以这里必须把那一块的分数与开头文本落进日志。
    """
    scores = [float(getattr(d, "metadata", {}).get("rerank_score", 0.0) or 0.0) for d in docs]
    max_score = max(scores) if scores else 0.0
    first = docs[0] if docs else None
    return {
        "threshold": threshold,
        "chunks": len(docs),
        "max_score": round(max_score, 4),
        "avg_score": round(sum(scores) / len(scores), 4) if scores else 0.0,
        "gap_to_threshold": round(threshold - max_score, 4),
        "top1_preview": ((getattr(first, "page_content", "") or "")[:80].replace("\n", " ")
                         if first is not None else ""),
    }


def log_gate_suppression(docs, threshold: float) -> dict:
    """记录一次「门禁清空上下文」，返回落进日志的字段（便于单测断言）。

    单独成一个函数而不是内联：这条日志是判断「阈值该不该动」的唯一生产证据，
    必须能被测试直接调用到，而不是只测一个拼好的 dict。
    """
    payload = summarize_gate_suppression(docs, threshold)
    log_exception(
        logger,
        RuntimeError("KB relevance gate suppressed all retrieved chunks"),
        action="pipeline.kb.relevance_gate_suppressed",
        severity=ErrorSeverity.REPORTABLE,
        message="检索到片段但均低于相关性阈值，已清空上下文并按「未找到」回答",
        # 这是设计内的业务事件，不是捕获到的异常：不要打一行假的堆栈
        include_traceback=False,
        **payload,
    )
    return payload


def _doc_score_type(doc, default: str = "rerank") -> str:
    meta = getattr(doc, "metadata", {}) or {}
    source = meta.get("score_source")
    if source:
        return str(source)
    if meta.get("rerank_fallback"):
        return "rrf"
    return default


def _query_previews(queries, fallback) -> List[str]:
    out: List[str] = []
    for item in [*(queries or []), fallback]:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if not text or text in out:
            continue
        out.append(text[:200])
        if len(out) >= 8:
            break
    return out


class KbStageMixin:
    """阶段 8 知识库检索，由 PipelineStagesMixin 组合。"""

    def _init_retrieval_evidence(self, state: _PipelineState):
        existing = getattr(state, "retrieval_evidence_collector", None)
        if existing is not None:
            return existing
        if state.trace is None:
            return None
        try:
            from src.project_assistant.retrieval_evidence import (
                RetrievalEvidenceCollector,
                snapshot_retrieval_config,
            )

            collector = RetrievalEvidenceCollector(
                trace_id=state.trace.trace_id,
                config=snapshot_retrieval_config(),
            )
            state.retrieval_evidence_collector = collector
            return collector
        except Exception as exc:  # noqa: BLE001 —— 观测初始化失败不影响检索
            logger.debug("初始化检索证据收集器失败: %s", exc)
            return None

    @staticmethod
    def _start_pipeline_span(collector, state: _PipelineState):
        if collector is None:
            return None
        try:
            return collector.begin_retrieval(
                "pipeline_kb",
                query=state.resolved_question or state.question,
                kb_scope={
                    "kb_ids": [str(k) for k in (state.kb_ids or [])][:50],
                    "kb_count": len(state.kb_ids or []),
                    "has_user_scope": bool(state.user_id),
                },
                permission_check="pipeline_preauthorized",
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("创建管线检索 span 失败: %s", exc)
            return None

    def _record_context_stage(
        self,
        target,
        docs,
        *,
        status: str,
        reason: Optional[str] = None,
        before_count: Optional[int] = None,
    ) -> None:
        if target is None:
            return
        try:
            from src.project_assistant.retrieval_evidence import candidate_from_item

            candidates = []
            for index, doc in enumerate(docs or [], start=1):
                meta = getattr(doc, "metadata", {}) or {}
                candidates.append(
                    candidate_from_item(
                        doc,
                        rank=index,
                        score_type=_doc_score_type(doc),
                        score=meta.get("score", meta.get("rerank_score", 0.0)),
                        disposition="in_context",
                    )
                )
            if status == "included":
                target.record_context("included", candidates=candidates, count=len(candidates))
                stage_status = "done"
            elif status == "gated_out":
                target.record_context("gated_out", candidates=[], count=0, reason=reason)
                stage_status = "suppressed"
            else:
                target.record_context(status, candidates=[], count=0, reason=reason)
                stage_status = "skipped"
            target.record_stage(
                "context",
                status=stage_status,
                reason=reason,
                candidate_count=len(candidates),
                candidates=candidates,
                detail={
                    "context_status": status,
                    "count": len(candidates),
                    "before_count": before_count,
                },
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("记录检索上下文阶段失败: %s", exc)

    @log_stage("kb_retrieval")
    async def _stage_kb_retrieval(self, state: _PipelineState):
        """阶段 8：知识库检索与相关性评估。"""
        if not (state.use_kb and state.decision and state.decision.mode in (
            QAMode.PURE_KB, QAMode.HYBRID_INTELLIGENT, QAMode.HYBRID_SEARCH,
            QAMode.FUNCTION_CALLING, QAMode.AGENT_SEARCH
        )):
            return

        yield ("reasoning", self._reasoning_payload(
            REASONING_STEP_KB_RETRIEVE,
            "running",
            "知识库检索",
            content="正在检索知识库...",
        ))
        kb_search_start = time.time()
        collector = self._init_retrieval_evidence(state)
        span = self._start_pipeline_span(collector, state)
        target = span or collector
        span_status = "done"
        span_reason: Optional[str] = None
        # P2-2：多查询改写（开关开启时），改写失败自动回退单查询。
        # 用 rewrite_for_kb：只拆子问题，不套联网搜索的「评测 / 教程」规则（见该方法注释）。
        queries = None
        if settings.processing.KB_MULTI_QUERY_ENABLED:
            state.multi_query_attempted = True
            try:
                rewritten = await self.query_rewriter.rewrite_for_kb(state.resolved_question)
                if rewritten and len(rewritten) > 1:
                    queries = rewritten
            except Exception as exc:
                state.multi_query_rewrite_error = type(exc).__name__
                # 改写失败即回退单查询；瞬时故障只记 warning，编程错误会升级为 error
                log_exception(
                    logger,
                    exc,
                    action="pipeline.kb.multi_query",
                    message="KB 多查询改写失败，回退单查询",
                )
        state.rewritten_queries = list(queries) if queries else [state.resolved_question]
        if target is not None:
            try:
                query_stage_status = "fallback" if state.multi_query_rewrite_error else "done"
                query_reason = (
                    "rewrite_failed"
                    if state.multi_query_rewrite_error
                    else (None if settings.processing.KB_MULTI_QUERY_ENABLED else "multi_query_disabled")
                )
                target.record_stage(
                    "query_parse",
                    status=query_stage_status,
                    reason=query_reason,
                    detail={
                        "question_chars": len(state.question or ""),
                        "resolved_question_chars": len(state.resolved_question or ""),
                        "rewritten_queries": _query_previews(queries, state.resolved_question[:200]),
                        "multi_query_attempted": bool(state.multi_query_attempted),
                        "multi_query_rewrite_error": state.multi_query_rewrite_error,
                        "query_count": len(queries) if queries else 1,
                    },
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("记录 query_parse 阶段失败: %s", exc)

        from src.project_assistant import retrieval_evidence as evidence

        evidence_token = evidence.bind_collector(collector) if collector is not None else None
        span_token = evidence.bind_span(span) if span is not None else None
        try:
            state.docs = await self._retrieve_documents(
                state.resolved_question, state.kb_ids,
                query_embedding=state.semantic_cache_embedding,
                queries=queries,
            )
        except Exception as exc:
            span_status = "error"
            span_reason = "retrieval_failed"
            if span is not None:
                span.finish(
                    status="error",
                    reason="retrieval_failed",
                    error_type=type(exc).__name__,
                )
            raise
        finally:
            if span_token is not None:
                evidence.reset_span(span_token)
            if evidence_token is not None:
                evidence.reset_collector(evidence_token)

        sources_used = set()
        rerank_fallback_used = False
        for _doc in state.docs or []:
            _meta = getattr(_doc, "metadata", {}) or {}
            _source = _meta.get("score_source")
            if not _source:
                if _meta.get("rerank_fallback"):
                    _source = "rrf"
                elif _meta.get("dense_score") and not _meta.get("rerank_score"):
                    _source = "dense"
                else:
                    _source = "rerank"
            sources_used.add(str(_source))
            rerank_fallback_used = rerank_fallback_used or bool(_meta.get("rerank_fallback"))
        state.retrieval_score_sources = sorted(sources_used)
        state.retrieval_rerank_fallback = rerank_fallback_used
        timings = _request_retrieval_timings.get() or {}
        branch = timings.get("rerank_branch")
        if not branch:
            if "dense" in sources_used:
                branch = "dense_fallback"
            elif rerank_fallback_used:
                branch = "rrf_fallback"
            elif "rrf" in sources_used:
                branch = "rrf_no_rerank"
            else:
                branch = None
        state.retrieval_rerank_branch = branch
        pairs = timings.get("rerank_pairs", timings.get("rerank_candidates"))
        state.retrieval_rerank_candidates = int(pairs) if isinstance(pairs, (int, float)) else None

        # 标记「本次确实检索过」：即使下面判为不相关、docs 被清空，
        # 生成阶段也要据此说「知识库里没有」，而不是切到纯聊天模式去编答案。
        state.kb_retrieval_attempted = True

        # C11：检索结果必须落 trace，且**必须在相关性判定之前**记录。
        # 判定为「不相关」时下面会把 state.docs 清空，若在清空后才写，
        # 恰好丢掉最需要复盘的那批题：看 trace 只见空结果，分不清
        # 「没检索到」和「检索到但被判定不相关」——两者的修法完全不同。
        # 只记候选与分数，不改变主链路行为；可观测性失败不能拖垮问答。
        if state.trace is not None:
            try:
                state.trace.set_kb_results(state.docs)
            except Exception as exc:  # noqa: BLE001 - best-effort
                log_exception(
                    logger,
                    exc,
                    action="pipeline.kb.trace_kb_results",
                    message="检索结果写入 trace 失败（不影响问答）",
                )

        kb_search_duration = int((time.time() - kb_search_start) * 1000)
        if state.docs and len(state.docs) > 0:
            _retrieval_score, has_relevant = await self._calculate_relevance(state.resolved_question, state.docs)
            _request_retrieval_score.set(_retrieval_score)
            if target is not None:
                try:
                    from src.project_assistant.retrieval_evidence import candidate_from_item

                    gate_candidates = []
                    scores = []
                    for index, doc in enumerate(state.docs, start=1):
                        meta = getattr(doc, "metadata", {}) or {}
                        score = float(meta.get("rerank_score", 0.0) or 0.0)
                        scores.append(score)
                        gate_candidates.append(
                            candidate_from_item(
                                doc,
                                rank=index,
                                score_type=_doc_score_type(doc),
                                score=score,
                                disposition="in_context" if has_relevant else "gated_out",
                                reason=None if has_relevant else "relevance_gate_suppressed",
                            )
                        )
                    target.record_stage(
                        "relevance_gate",
                        status="done" if has_relevant else "suppressed",
                        reason=None if has_relevant else "relevance_gate_suppressed",
                        candidate_count=len(state.docs),
                        candidates=gate_candidates,
                        detail={
                            "threshold": settings.processing.KB_RELEVANCE_SCORE_THRESHOLD,
                            "avg_score": round(float(_retrieval_score or 0.0), 4),
                            "max_score": round(max(scores) if scores else 0.0, 4),
                            "has_relevant": bool(has_relevant),
                            "chunk_count": len(state.docs),
                        },
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("记录 relevance_gate 阶段失败: %s", exc)

            if has_relevant:
                # P3 交叉链接检索扩展（rerank 后、context 组装前追加，开关控制）
                if settings.wiki_compile.WIKI_LINK_EXPANSION:
                    from src.services.wiki_link_expansion import expand_wiki_links

                    state.docs = await expand_wiki_links(state.docs)
                doc_texts, doc_metadata = self._extract_source_info(state.docs)
                state.source_texts.extend(doc_texts)
                state.source_metadata.extend(doc_metadata)
                if target is not None:
                    self._record_context_stage(target, state.docs, status="included")
                retrieve_metadata = {"sources_count": len(doc_metadata)}
                if queries:
                    retrieve_metadata["multi_query_count"] = len(queries)
                yield ("reasoning", self._reasoning_payload(
                    REASONING_STEP_KB_RETRIEVE,
                    "done",
                    "知识库检索",
                    content=f"知识库检索完成，命中 {len(doc_metadata)} 个片段",
                    duration_ms=kb_search_duration,
                    metadata=retrieve_metadata,
                ))
            else:
                # 判定「不相关」= 把已经检索到的片段全部丢掉。用户会看到
                # 「知识库里没有找到相关内容」，但库里可能真有答案 —— 区别只在
                # 重排给了个低分。这条日志是唯一能事后核对的证据：
                # 没有它，「拒了多少、拒掉的是不是本该能答」永远无法回答。
                before_count = len(state.docs)
                log_gate_suppression(
                    state.docs, settings.processing.KB_RELEVANCE_SCORE_THRESHOLD
                )
                state.docs = []
                if target is not None:
                    self._record_context_stage(
                        target,
                        [],
                        status="gated_out",
                        reason="relevance_gate_suppressed",
                        before_count=before_count,
                    )
                    span_status = "suppressed"
                    span_reason = "relevance_gate_suppressed"
                yield ("reasoning", self._reasoning_payload(
                    REASONING_STEP_KB_RETRIEVE,
                    "done",
                    "知识库检索",
                    content="知识库检索完成，未找到高度相关内容",
                    duration_ms=kb_search_duration,
                    metadata={"sources_count": 0},
                ))
        else:
            if target is not None:
                try:
                    target.record_stage(
                        "relevance_gate",
                        status="skipped",
                        reason="no_candidates",
                        detail={
                            "threshold": settings.processing.KB_RELEVANCE_SCORE_THRESHOLD,
                            "has_relevant": False,
                            "chunk_count": 0,
                        },
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("记录空 relevance_gate 失败: %s", exc)
                self._record_context_stage(
                    target, [], status="empty", reason="no_retrieval_results"
                )
            yield ("reasoning", self._reasoning_payload(
                REASONING_STEP_KB_RETRIEVE,
                "done",
                "知识库检索",
                content="知识库检索完成，未找到相关内容",
                duration_ms=kb_search_duration,
                metadata={"sources_count": 0},
            ))
        if target is not None:
            try:
                target.record_chunk_identity()
            except Exception as exc:  # noqa: BLE001
                logger.debug("记录 chunk_identity 失败: %s", exc)
        if span is not None:
            span.finish(status=span_status, reason=span_reason)
