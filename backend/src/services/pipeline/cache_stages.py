"""语义缓存阶段：命中回放与写入（CODE-1 拆分自 stages）。"""

import asyncio
import logging

from src.config import settings
from src.services.decision_pipeline import QAMode
from src.services.pipeline.state import (
    _PipelineState,
    _background_store_tasks,
)
from src.services.reasoning import (
    REASONING_STEP_CACHE_HIT,
)
from src.services.semantic_cache_service import SemanticCacheService
from src.utils.log_context import log_stage

logger = logging.getLogger("rag_system")

class CacheStagesMixin:
    """语义缓存查找/回放/写入，由 PipelineStagesMixin 组合。"""

    def _capture_semantic_cache_identity(self, state: _PipelineState) -> None:
        """请求开始记录配置身份与生效参数快照；缓存键与写入判定均以它为准。"""
        try:
            from src.services.model_manager import model_manager

            state.semantic_cache_config_identity = model_manager.registry_generation
            state.semantic_cache_params = SemanticCacheService.collect_cache_params()
        except Exception as exc:  # noqa: BLE001 —— 捕获失败则本次缓存 fail-closed
            logger.warning("记录请求配置身份失败，本次跳过缓存: %s", exc)
            state.semantic_cache_config_identity = ""
            state.semantic_cache_params = None

    def _semantic_cache_model_key(self, state: _PipelineState, *, actual: bool = False) -> str:
        """计算本次请求的缓存模型/配置隔离键。

        - lookup 侧（actual=False）：按请求预期使用的模型算（用户选模优先，否则
          按 think 选择 answer_direct / answer 路由主模型），保证只有同一模型、
          同一配置代次产出的答案才能命中；
        - store 侧（actual=True）：按生成结束时记录的实际模型算。若运行期发生
          fallback，实际键与预期键不同，调用方会跳过写入（下次预期主模型也
          不会误命中 fallback 答案）。

        任一环节解析失败返回空串：调用方据此跳过缓存（fail-closed），宁可少一次
        命中，也不让不同模型/配置共享答案。``registry_generation`` 只取注册表
        代次；配置变更后旧条目自然失效。
        """
        try:
            from src.services.model_manager import model_manager

            if state.semantic_cache_config_identity is None:
                generation = model_manager.registry_generation
            else:
                generation = state.semantic_cache_config_identity
                if not generation:
                    return ""
            if actual:
                model_id = state.resolved_model_id or ""
                if not model_id:
                    return ""
            else:
                model_id = ""
                if state.model_id:
                    selected = model_manager.resolve_user_model(state.model_id)
                    if selected is None:
                        # 用户所选模型不可用（停用/删除/不可选）：后续会走默认路由
                        # 兜底并标记 model_fallback，这里不查缓存，避免把默认模型
                        # 的缓存答案当作用户所选模型的结果回放。
                        return ""
                    model_id = selected.model.id
                else:
                    task = "answer_direct" if state.think is False else "answer"
                    route_model = model_manager.resolve_route_model(task)
                    model_id = route_model.model.id if route_model is not None else ""
                if not model_id:
                    return ""
            params = (
                state.semantic_cache_params
                if state.semantic_cache_params is not None
                else SemanticCacheService.collect_cache_params()
            )
            return SemanticCacheService.build_model_key(
                model_id, registry_generation=generation, params=params
            )
        except Exception as exc:  # noqa: BLE001 —— 缓存隔离键算不出即跳过缓存
            logger.warning("语义缓存模型隔离键计算失败，本次跳过缓存: %s", exc)
            return ""

    @log_stage("semantic_cache")
    async def _stage_semantic_cache_lookup(self, state: _PipelineState):
        """阶段 5.5：语义缓存查找（P1-3）。命中时回放缓存答案并短路后续流程。

        仅当 KB 决策判定走纯知识库问答路径（PURE_KB / HYBRID_INTELLIGENT）、
        未开启联网搜索、deep_thinking=off 且非时效性问题时尝试查找。
        Redis/Embedding 异常由服务内部 fail-open，返回 miss 继续正常流程。
        """
        if not settings.semantic_cache.SEMANTIC_CACHE_ENABLED:
            return
        decision = state.decision
        if decision is None or decision.mode not in (QAMode.PURE_KB, QAMode.HYBRID_INTELLIGENT):
            return
        if not state.kb_ids or state.use_web_search or state.deep_thinking == "on":
            return
        if state.intent_decision is not None and state.intent_decision.needs_realtime:
            return

        model_key = self._semantic_cache_model_key(state)
        if not model_key:
            return

        service = SemanticCacheService()
        hit, embedding = await service.lookup(
            user_id=state.user_id or "anonymous",
            kb_ids=state.kb_ids,
            question=state.resolved_question,
            model_key=model_key,
        )
        # 未命中：缓存 embedding 供 finalize 后写入复用，避免二次计算
        state.semantic_cache_embedding = embedding
        if hit is None:
            return

        # 命中也可能是脏的：失效是 best-effort（Redis 抖动/关机丢任务/索引缺失
        # 导致按库失效漏 scope）。来源已删/已下架就丢弃条目、当未命中走正常链路，
        # 绝不能让用户看到引用已删文档的答案。
        if not await service.validate_hit(
            hit, state.user_id or "anonymous", state.kb_ids, model_key=model_key
        ):
            state.trace.add_stage("semantic_cache_stale", "dropped", latency_ms=0)
            return

        async for ev in self._replay_cache_hit(state, hit):
            yield ev

    async def _replay_cache_hit(self, state: _PipelineState, hit):
        """回放缓存命中：发出 reasoning + 分片答案事件并置 finished（前端零改动）。

        供精确匹配（阶段 1.5 前置）与语义匹配（阶段 5.5）两处共用。
        """
        state.semantic_cache_hit = True
        state.trace.data["semantic_cache_hit"] = {
            "score": round(hit.score, 4),
            "match_type": hit.match_type,
            "cached_question": hit.question,
        }
        if hit.match_type == "exact":
            content = "命中相同问题缓存（完全匹配），直接返回缓存答案"
        else:
            content = f"命中相似问题缓存（相似度 {hit.score:.2f}），直接返回缓存答案"
        yield ("reasoning", self._reasoning_payload(
            REASONING_STEP_CACHE_HIT,
            "done",
            "缓存命中",
            content=content,
            metadata={"score": round(hit.score, 4), "match_type": hit.match_type},
        ))

        # 回放缓存答案与来源（事件结构与正常流式一致，前端零改动）
        state.source_texts = list(hit.source_texts)
        state.source_metadata = list(hit.source_metadata)
        state.answer_type = "knowledge_base"
        chunk_chars = max(1, settings.semantic_cache.SEMANTIC_CACHE_REPLAY_CHUNK_CHARS)
        answer = hit.answer or ""
        for i in range(0, len(answer), chunk_chars):
            part = answer[i:i + chunk_chars]
            state.final_answer += part
            yield ("chunk", part, state.source_texts, state.source_metadata, "knowledge_base")
        # 缓存回放的正文是此前完整成功答案的副本：与正常生成完成同等对待，
        # 否则回答有效性会被误判为 generation_incomplete，且缓存回放无法继续写缓存。
        state.generation_completed = True
        state.finished = True

    def _maybe_store_semantic_cache(self, state: _PipelineState):
        """finalize 时按条件把纯知识库**完整成功**答案异步写入语义缓存（不阻塞响应）。"""
        if state.semantic_cache_hit or not settings.semantic_cache.SEMANTIC_CACHE_ENABLED:
            return
        if state.answer_type != "knowledge_base" or not state.final_answer:
            return
        # 只有生成完整成功才写：错误文本、取消/断连留下的半截答案、
        # 重试耗尽路径都绝不能进缓存（否则后续同问题会回放错误/残缺答案）。
        if not state.generation_completed or state.generation_failed:
            return
        if state.model_fallback:
            return
        if state.web_sources_for_citation or state.search_context:
            return
        if state.decision is None or state.decision.mode not in (QAMode.PURE_KB, QAMode.HYBRID_INTELLIGENT):
            return
        if not state.kb_ids or not state.docs or state.deep_thinking == "on":
            return
        if state.intent_decision is not None and state.intent_decision.needs_realtime:
            return

        # 请求开始后配置发生切换（模型/路由/检索参数）：本次答案横跨两份配置，
        # 不能写进任何一版的缓存键，否则新配置会回放旧配置生成的答案。
        if state.semantic_cache_config_identity is not None:
            try:
                from src.services.model_manager import model_manager

                if model_manager.registry_generation != state.semantic_cache_config_identity:
                    return
            except Exception:  # noqa: BLE001 —— 无法确认配置未变则 fail-closed
                return
        # 请求开始后检索参数（TOP_K / 重排候选数 / A-B 覆盖等）发生变化：
        # 本次答案横跨两套参数，不能写入任何一版的缓存键。
        if state.semantic_cache_params is not None:
            try:
                live_params = SemanticCacheService.collect_cache_params()
            except Exception:  # noqa: BLE001 —— 无法确认参数未变则 fail-closed
                return
            if live_params != state.semantic_cache_params:
                return

        # 实际服务模型必须与预期模型一致：运行期发生 fallback 时跳过写入，
        # 避免把 fallback 模型的答案挂在主模型键下被后续请求误用。
        actual_key = self._semantic_cache_model_key(state, actual=True)
        expected_key = self._semantic_cache_model_key(state)
        if not actual_key or not expected_key or actual_key != expected_key:
            return

        service = SemanticCacheService()
        task = asyncio.create_task(service.store(
            user_id=state.user_id or "anonymous",
            kb_ids=state.kb_ids,
            question=state.resolved_question,
            answer=state.final_answer,
            source_texts=state.source_texts,
            source_metadata=state.source_metadata,
            embedding=state.semantic_cache_embedding,
            model_key=actual_key,
        ))
        # 防止任务被垃圾回收（fire-and-forget）
        _background_store_tasks.add(task)
        task.add_done_callback(_background_store_tasks.discard)
