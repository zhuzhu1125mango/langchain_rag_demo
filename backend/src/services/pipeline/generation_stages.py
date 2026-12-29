"""生成阶段：答案生成（KB/直答）、token 用量记账（CODE-1 拆分自 stages）。"""

import logging
import hashlib
import time

from src.services.decision_pipeline import QAMode
from src.services.context_builder import estimate_token_count
from src.services.output_sanitizer import OutputSanitizer
from src.services.pipeline.question_rule_policy import (
    build_kb_answer_prompt_with_meta,
    build_kb_answer_template,
)
from src.services.pipeline.state import (
    KB_ANSWER_TEMPLATE,
    KB_MISS_TEMPLATE,
    LLM_DIRECT_TEMPLATE,
    _PipelineState,
)
from src.services.reasoning import (
    REASONING_STEP_ANSWER_GENERATE,
)
from src.utils.log_context import log_stage

# 导入 Prometheus 指标模块
try:
    from src.middleware.prometheus import record_kb_query
    PROMETHEUS_AVAILABLE = True
except ImportError:
    PROMETHEUS_AVAILABLE = False

logger = logging.getLogger("rag_system")

from src.utils.error_handling import log_exception

def _kb_source_to_doc(src: dict):
    """把 Agent 工具返回的 KB 来源还原为 Document，供 ContextBuilder 按 kb 类型编号。"""
    from langchain_core.documents import Document as LcDoc

    content = src.get("page_content") or src.get("content") or ""
    return LcDoc(
        page_content=content,
        metadata={
            "document_id": src.get("document_id", ""),
            "filename": src.get("filename") or src.get("source", "unknown"),
            "source": src.get("source", ""),
            "chunk_index": src.get("chunk_index", 0),
            "total_chunks": src.get("total_chunks", 1),
            "kb_id": src.get("kb_id", ""),
            "source_kind": src.get("source_kind") or "raw",
            "score": src.get("score", 0.0),
        },
    )

def _build_no_context_prompt(state) -> tuple[str, str]:
    """没有检索上下文时选择提示词，返回 (answer_type, prompt)。

    两种情况必须分开，因为对用户的含义完全不同：

    - **检索过知识库但没命中**（``kb_retrieval_attempted``）：用户以为自己在问
      这个知识库，模型若用自己的知识作答，答案看起来专业、实际没有出处。
      必须显式声明「知识库中没有找到」，这是可验证的拒答，而不是免责声明。
    - **压根没检索**（纯聊天/闲聊）：正常基于模型知识回答，无需声明。

    此前两者共用 ``LLM_DIRECT_TEMPLATE``，而那句模板开头写的是
    「本次联网搜索未能返回有效结果，请基于你已有的知识回答」——等于把
    「知识库里没有」翻译成「请你编一个」，问系统架构就会答成泛泛而谈。
    """
    if state.kb_retrieval_attempted:
        return "kb_miss", KB_MISS_TEMPLATE.format(
            history=state.history_context,
            question=state.resolved_question,
        )
    return "llm_direct", LLM_DIRECT_TEMPLATE.format(
        history=state.history_context,
        question=state.resolved_question,
    )


class GenerationStagesMixin:
    """阶段 9 答案生成，由 PipelineStagesMixin 组合。"""

    @log_stage("generation")
    async def _stage_generate(self, state: _PipelineState):
        """阶段 9：构建最终上下文（ContextBuilder）并流式生成回答。"""
        # Agent 来源是 kb_search + web_search 的混合体，需按 source_type 分流：
        # 统一塞进 web_sources 会把 KB 片段标成 web（context 编号、引用元数据、
        # A/B 的 kb_hit/mrr/recall 全部随之失真）。
        kb_docs_for_context = list(state.docs)
        web_sources_for_context = []
        for src in state.web_sources_for_citation or []:
            if src.get("source_type") == "kb":
                kb_docs_for_context.append(_kb_source_to_doc(src))
            else:
                web_sources_for_context.append(src)
        if state.search_context and not web_sources_for_context:
            # Agent 等场景可能只返回格式化上下文字符串，构造一条合成来源
            web_sources_for_context.append({
                "title": "联网搜索结果",
                "content": state.search_context,
                "url": "",
                "source": "web_search",
            })

        final_context, numbered_sources = self.context_builder.build_context(
            question=state.resolved_question,
            kb_docs=kb_docs_for_context,
            web_sources=web_sources_for_context,
        )
        # 用 ContextBuilder 返回的统一编号来源替换旧的 source_texts/source_metadata
        if numbered_sources:
            state.source_texts = [s["content"] for s in numbered_sources]
            state.source_metadata = numbered_sources

        if final_context:
            # SEC-5：所有检索/网页内容按不可信资料包裹，避免文档内指令被模型执行。
            from src.services.guardrails import (
                contains_injection_signals,
                injection_signal_reason,
                wrap_untrusted_context,
            )

            signal = injection_signal_reason(final_context)
            if signal:
                state.trace.add_stage(
                    "guardrail_context",
                    "suspected",
                    latency_ms=0,
                    detail={"rule": signal},
                )
            safe_context = wrap_untrusted_context(final_context, "retrieved")
            if contains_injection_signals(final_context):
                logger.warning("检索上下文含疑似注入信号，已按不可信资料隔离并记录 trace")
            if PROMETHEUS_AVAILABLE:
                if state.search_context and state.docs:
                    record_kb_query("hybrid_search")
                elif state.search_context:
                    record_kb_query("web_search")
                else:
                    record_kb_query("knowledge_base")

            answer_type = "web_search" if state.search_context else "knowledge_base"
            if state.is_agent_mode:
                answer_type = "function_calling" if state.decision.mode == QAMode.FUNCTION_CALLING else "agent_search"
            elif state.search_context and state.docs:
                answer_type = "hybrid_search"
            state.answer_type = answer_type

            prompt, question_rule_profile, effective_template = build_kb_answer_prompt_with_meta(
                state.resolved_question,
                history=state.history_context,
                context=safe_context,
            )
            effective_template_sha256 = hashlib.sha256(effective_template.encode("utf-8")).hexdigest()
            answer_generate_start = time.time()
            yield ("reasoning", self._reasoning_payload(
                REASONING_STEP_ANSWER_GENERATE,
                "running",
                "生成回答",
                content="正在生成回答...",
            ))
            async for chunk, source_texts, source_metadata, at in self._stream_with_retry(
                prompt, state.source_texts, state.source_metadata, answer_type, state=state, think=state.think
            ):
                if at == "thinking":
                    yield ("thinking", chunk)
                    continue
                if at == "error":
                    state.generation_failed = True
                    yield ("error", chunk or "模型调用失败")
                    continue
                cleaned_chunk, polluted = OutputSanitizer.sanitize(chunk, strip_edges=False)
                if polluted:
                    state.trace.set_pollution_detected(True)
                if cleaned_chunk:
                    state.final_answer += cleaned_chunk
                    yield ("chunk", cleaned_chunk, source_texts, source_metadata, at)
            self._record_token_usage(state, prompt)
            _record_runtime_observation(
                state,
                prompt,
                question_rule_profile=question_rule_profile,
                effective_prompt_template_sha256=effective_template_sha256,
            )
            answer_generate_duration = int((time.time() - answer_generate_start) * 1000)
            yield ("reasoning", self._reasoning_payload(
                REASONING_STEP_ANSWER_GENERATE,
                "done",
                "生成回答",
                content="回答生成完成",
                duration_ms=answer_generate_duration,
            ))
            # 含 web 来源时做事实校验：追加警告后缀（引用补全仅非流式在生成前做）
            if state.web_sources_for_citation and self.answer_verifier is not None:
                if state.verify_holder is not None:
                    # B2-3 流式路径：校验是一次完整 LLM 调用，内联 await 会阻塞
                    # ("final", ...) 事件。此处仅收集输入交给 API 层，在 end 事件后
                    # 后台校验并补发警告 + 落库（见 api/chat.py）。
                    try:
                        state.verify_holder["answer"] = state.final_answer
                        state.verify_holder["citation_sources"] = self._build_citation_sources(
                            state.web_sources_for_citation
                        )
                        state.verify_holder["cross_source_data"] = state.cross_source_data
                    except Exception as exc:
                        log_exception(
                            logger,
                            exc,
                            action="pipeline.verify.build_input",
                            message="构建答案校验输入失败，跳过校验",
                        )
                else:
                    # 非流式路径：无流式 spinner 阻塞问题，仍内联校验并写 trace
                    try:
                        citation_sources = self._build_citation_sources(state.web_sources_for_citation)
                        suffix, verification_result = await self._verify_answer_suffix(
                            state.final_answer, citation_sources, state.cross_source_data
                        )
                        if suffix:
                            state.final_answer += suffix
                            yield ("chunk", suffix, state.source_texts, state.source_metadata, answer_type)
                        if verification_result is not None:
                            state.trace.data["verification"] = {
                                "confidence": verification_result.confidence,
                                "is_consistent": verification_result.is_consistent,
                                "warnings": verification_result.warnings,
                            }
                    except Exception as exc:
                        log_exception(
                            logger,
                            exc,
                            action="pipeline.verify.stream",
                            message="流式答案校验失败，跳过警告追加",
                        )
        else:
            if PROMETHEUS_AVAILABLE:
                record_kb_query("llm_direct")

            state.answer_type, prompt = _build_no_context_prompt(state)
            answer_generate_start = time.time()
            yield ("reasoning", self._reasoning_payload(
                REASONING_STEP_ANSWER_GENERATE,
                "running",
                "生成回答",
                content="正在生成回答...",
            ))
            async for chunk, source_texts, source_metadata, at in self._stream_with_retry(
                prompt, [], [], "llm_direct", state=state, think=state.think
            ):
                if at == "thinking":
                    yield ("thinking", chunk)
                    continue
                if at == "error":
                    state.generation_failed = True
                    yield ("error", chunk or "模型调用失败")
                    continue
                cleaned_chunk, polluted = OutputSanitizer.sanitize(chunk, strip_edges=False)
                if polluted:
                    state.trace.set_pollution_detected(True)
                if cleaned_chunk:
                    state.final_answer += cleaned_chunk
                    yield ("chunk", cleaned_chunk, source_texts, source_metadata, at)
            self._record_token_usage(state, prompt)
            answer_generate_duration = int((time.time() - answer_generate_start) * 1000)
            yield ("reasoning", self._reasoning_payload(
                REASONING_STEP_ANSWER_GENERATE,
                "done",
                "生成回答",
                content="回答生成完成",
                duration_ms=answer_generate_duration,
            ))

    def _record_token_usage(self, state: _PipelineState, prompt: str):
        """把 token 用量写入 trace：优先 LLM 元数据，缺失时字符估算兜底（P1-2）。"""
        if state.token_usage_recorded:
            return
        state.token_usage_recorded = True
        meta = state.llm_token_meta or {}
        prompt_tokens = meta.get("prompt_tokens")
        completion_tokens = meta.get("completion_tokens")
        if prompt_tokens or completion_tokens:
            state.trace.set_token_usage(prompt_tokens, completion_tokens, estimated=False)
        else:
            state.trace.set_token_usage(
                estimate_token_count(prompt),
                estimate_token_count(state.final_answer),
                estimated=True,
            )


def _record_runtime_observation(
    state: "_PipelineState",
    prompt: str,
    *,
    question_rule_profile: str | None = None,
    effective_prompt_template_sha256: str | None = None,
) -> None:
    """把后端实际观测到的模型、基础/生效模板哈希、规则画像、缓存开关与实例标识写入 Trace.stages。

    A1a（review-40f2312）：
    - `question_rule_profile` 直接取实际生成时返回的 profile（不重新分类）；
    - `effective_prompt_template_sha256` 为替换规则后、填入问题与检索上下文之前的模板原文 SHA-256；
    - `prompt_template_sha256` 保留基础 KB_ANSWER_TEMPLATE 常量哈希，兼容外层常量一致性核对。
    """
    import os

    from src.config import settings

    try:
        if question_rule_profile is None or effective_prompt_template_sha256 is None:
            template, inferred_profile = build_kb_answer_template(state.resolved_question)
            if question_rule_profile is None:
                question_rule_profile = inferred_profile
            if effective_prompt_template_sha256 is None:
                effective_prompt_template_sha256 = hashlib.sha256(template.encode("utf-8")).hexdigest()
        state.trace.add_stage(
            "runtime_observed",
            "done",
            latency_ms=0,
            detail={
                "resolved_model_id": state.resolved_model_id or None,
                "prompt_template_sha256": hashlib.sha256(KB_ANSWER_TEMPLATE.encode("utf-8")).hexdigest(),
                "effective_prompt_template_sha256": effective_prompt_template_sha256,
                "question_rule_profile": question_rule_profile,
                "semantic_cache_enabled": bool(settings.semantic_cache.SEMANTIC_CACHE_ENABLED),
                "app_instance_id": os.environ.get("APP_INSTANCE_ID") or None,
            },
        )
    except Exception:  # noqa: BLE001 —— 观测记录失败不影响正常回答
        logger.debug("记录 runtime_observed 阶段失败", exc_info=True)
