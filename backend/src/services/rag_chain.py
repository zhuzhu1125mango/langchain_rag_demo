"""RAG 问答链 - 检索增强生成核心模块（编排门面）。

本模块自 2026-09-23 架构还债起按职责拆分到 `src/services/pipeline/` 子包：
- pipeline/state.py      共享状态、提示词模板、请求级 ContextVar
- pipeline/retrieval.py  检索 / 决策 / 上下文增强（RetrievalMixin）
- pipeline/agent.py      Agent 与联网搜索（AgentMixin）
- pipeline/generation.py 流式续传 / 答案校验（GenerationMixin）
- pipeline/stages.py     管线阶段 1-9 与终态清理（PipelineStagesMixin）
- pipeline/insights.py   知识服务薄委托（InsightsMixin）

本文件保留：类构造与依赖装配（__init__/_async_init）、生命周期
（get_instance/close）与公开 API（run/arun_stream），并再导出历史
模块级符号保持既有导入路径兼容。
"""

import logging
from typing import Any, Dict, List, Optional


from src.config import settings
from src.utils.async_singleton import AsyncSingleton
from src.utils.error_handling import ErrorSeverity, log_exception
from .agent_orchestrator import AgentOrchestrator
from .answer_generator import AnswerGenerator
from .context_builder import ContextBuilder
from .context_enhancer import ContextEnhancer
from .decision_pipeline import DecisionPipeline
from .document_analyzer import DocumentAnalyzer
from .intent_router import IntentRouter
from .kb_comparator import KBComparator
from .kb_recommender import KBRecommender
from .kb_retrieval_service import KBRetrievalService
from .knowledge_graph_generator import KnowledgeGraphGenerator
from .model_manager import model_manager
from .numerical_validator import NumericalValidator
from .pipeline.agent import AgentMixin
from .pipeline.generation import GenerationMixin
from .pipeline.insights import InsightsMixin
from .pipeline.retrieval import RetrievalMixin
from .pipeline.stages import PipelineStagesMixin
from .pipeline.state import (  # 再导出：保持历史导入路径兼容
    KB_ANSWER_TEMPLATE,
    LLM_DIRECT_TEMPLATE,
    _PipelineState,
    _StageTimer,
    _background_store_tasks,
    _memory_doc_id,
    _request_decision,
    _request_retrieval_score,
    should_think,
)
from .question_processor import QuestionProcessor
from .query_rewriter import QueryRewriter
from .search_agent import SearchToolkit
from .strategy_manager import get_strategy_manager
from .tool_executor import ToolExecutor
from .vector_store import VectorStoreManager
from .web_search_service import WebSearchService

logger = logging.getLogger("rag_system")

class GenerationFailedError(RuntimeError):
    """非流式生成失败（重试耗尽）：必须作为失败终态传递，不能当成功回答。

    ``partial_answer`` 是失败前已经产出的半截内容，仅可作为失败记录保留
    （落库带 error 标记、不计入学习/评测成功率），调用方不得把它当完整答案。
    """

    def __init__(
        self,
        message: str,
        *,
        partial_answer: str = "",
        source_texts: Optional[List[str]] = None,
        source_metadata: Optional[List[Dict]] = None,
        answer_type: Optional[str] = None,
    ):
        super().__init__(message)
        self.partial_answer = partial_answer or ""
        self.source_texts = list(source_texts or [])
        self.source_metadata = list(source_metadata or [])
        self.answer_type = answer_type


__all__ = [
    "RAGChain",
    "GenerationFailedError",
    "should_think",
    "_PipelineState",
    "_StageTimer",
    "_memory_doc_id",
    "_request_decision",
    "_request_retrieval_score",
    "KB_ANSWER_TEMPLATE",
    "LLM_DIRECT_TEMPLATE",
]


class RAGChain(
    AsyncSingleton["RAGChain"],
    RetrievalMixin,
    AgentMixin,
    GenerationMixin,
    PipelineStagesMixin,
    InsightsMixin,
):
    """RAG 问答链类，结合知识库与 LLM 进行智能问答。"""

    def __init__(self, vector_store=None, strategy_manager=None):
        """初始化 RAG 问答链。

        Args:
            vector_store: VectorStoreManager 实例。
            strategy_manager: 策略管理器实例（可选）。
        """
        self.llm = None
        # 深度思考关闭时的非思考专用模型（_async_init 中按配置创建）
        self.llm_direct = None
        self.vector_store = vector_store
        self.retriever = None
        self.strategy_manager = strategy_manager
        self.decision_pipeline = None
        self.similarity_threshold = 0.4
        self.sentence_transformer = None
        self.last_reasoning: List[Dict[str, Any]] = []
        self.web_search_service = None
        self.search_toolkit = None
        self.function_calling_handler = None
        self.react_agent = None
        # P2：有界 Agent 循环编排器（_async_init 中创建）
        self.agent_orchestrator = None
        # 阶段二新增：意图路由、工具执行、答案生成
        self.intent_router = None
        self.tool_executor = None
        self.answer_generator = None
        # P0-f：引用补全器与答案校验器（链路整合后处理）
        self.citation_backfiller = None
        self.answer_verifier = None
        # 上下文增强、问题处理、知识库对比等能力委托给独立服务
        self.context_enhancer = None
        self.question_processor = None
        self.kb_comparator = None
        self.document_analyzer = None
        # 统一知识库检索服务（管线与 Agent 工具共用同一检索口径，P1-1）
        self.kb_retrieval_service = None
        self.kb_recommender = None
        self.knowledge_graph_generator = None

    async def _async_init(self):
        """异步初始化 RAG 问答链。

        依赖的 vector_store 和 strategy_manager 通过 __init__ 传入，
        首次调用时完成一次性初始化。
        """
        if self.vector_store is None:
            self.vector_store = await VectorStoreManager.get_instance()
        # LEARN W-A：默认取进程内唯一单例，使学习侧与在线决策共用同一实例
        self.strategy_manager = self.strategy_manager or await get_strategy_manager()
        self.decision_pipeline = DecisionPipeline(self.strategy_manager)
        # 统一检索服务（注入同一 vector_store 实例，保证口径一致）
        self.kb_retrieval_service = KBRetrievalService(self.vector_store)

        # P1：回答/直答模型由 Provider/Model/Route registry 决定，业务层不再
        # 直接构造 ChatOllama。think=None 表示不强制绑定 reasoning，由模型默认行为；
        # 直答 route 使用独立模型，避免关闭深度思考时仍落到思考模型。
        # 采样温度：默认 0.1（见 KB_ANSWER_TEMPERATURE 的说明与实测数据）。
        # 置 None 才跟随模型默认（langchain_ollama 为 0.8），那会让同一问题的
        # 答案条目数每次不同，生成侧改动也无法判定。
        self.llm = await model_manager.get_chat_llm(
            "answer", streaming=True, think=None,
            temperature=settings.processing.KB_ANSWER_TEMPERATURE,
        )
        self.llm_direct = await model_manager.get_chat_llm(
            "answer_direct", streaming=True, think=False,
            temperature=settings.processing.KB_ANSWER_TEMPERATURE,
        )

        # 辅助任务统一走 fast 模型并关闭思考（B3/C2），避免占用主模型与空烧思考链
        fast_llm = await model_manager.get_chat_llm("fast", think=False)
        # Agent/搜索决策需要 tools 能力，单独走 agent_decision 路由，避免 fast
        # 路由模型不支持 tools 时 bind_tools 失败。
        agent_llm = await model_manager.get_chat_llm("agent_decision", think=False)

        # 初始化联网搜索服务（注入 Agent 模型和缓存）
        cache_service = None
        try:
            from src.services.cache_service import CacheService
            cache_service = await CacheService.get_instance()
        except Exception as e:
            # 缓存是可选依赖（本地/降级环境常无 Redis），失败即"无缓存搜索"
            log_exception(
                logger, e,
                action="rag_chain.init.cache_service",
                severity=ErrorSeverity.RECOVERABLE,
                message="缓存服务初始化失败，联网搜索将不使用缓存",
            )
        self.web_search_service = WebSearchService(llm=agent_llm, cache_service=cache_service)

        # 初始化 Phase 3 Agent（按需延迟创建 handler，但先创建 toolkit）
        self.search_toolkit = SearchToolkit(self.web_search_service)

        # 初始化阶段二组件
        self.intent_router = IntentRouter()
        # 统一注册表：tool_first 路径可执行全部插件（此前 toolkit 局部注册表
        # 缺天气/金价/汇率等工具，意图路由建议后会静默"未注册"失败）
        from .tools.tool_manager import get_tool_manager
        self.tool_executor = ToolExecutor(get_tool_manager())
        self.answer_generator = AnswerGenerator(
            self.llm,
            numerical_validator=NumericalValidator(),
            llm_direct=self.llm_direct,
        )
        self.context_builder = ContextBuilder()

        # P2：有界 Agent 循环编排器（AGENT_ORCHESTRATOR_ENABLED 灰度开关控制生效）
        try:
            from .tools.tool_manager import get_tool_manager
            self.agent_orchestrator = AgentOrchestrator(
                llm=agent_llm,
                tool_manager=get_tool_manager(),
                answer_generator=self.answer_generator,
                metadata_converter=self._web_sources_to_metadata,
            )
        except Exception as e:
            # 编排器初始化失败会让 Agent 走不回旧路径可观测性更低的分支，需上报
            log_exception(
                logger, e,
                action="rag_chain.init.agent_orchestrator",
                message="AgentOrchestrator 初始化失败，回退旧 Agent 路径",
            )
            self.agent_orchestrator = None

        # P0-f：初始化引用补全器与答案校验器（复用 Milvus 服务的 embeddings）
        embeddings = None
        try:
            if self._has_vector_store() and self.vector_store.milvus_service is not None:
                embeddings = self.vector_store.milvus_service.embeddings
        except Exception as e:
            log_exception(
                logger, e,
                action="rag_chain.init.embeddings_probe",
                severity=ErrorSeverity.RECOVERABLE,
                message="获取 embeddings 失败，引用补全降级为仅校验模式",
            )
        self.citation_backfiller = None
        self.answer_verifier = None
        try:
            from .citation_backfiller import CitationBackfiller
            from .output_sanitizer import AnswerVerifier
            self.citation_backfiller = CitationBackfiller(embeddings=embeddings)
            # fast llm（think=False）：web 答案校验是结构化小任务，且在 API 层后台执行——
            # 若注入 4B 主模型，每次校验都会拉起 4B 驱逐 3B 直答模型（同 ContextEnhancer 换载拉锯根因）
            self.answer_verifier = AnswerVerifier(embeddings=embeddings, llm=fast_llm)
        except Exception as e:
            log_exception(
                logger, e,
                action="rag_chain.init.postprocessors",
                severity=ErrorSeverity.RECOVERABLE,
                message="引用补全器/答案校验器初始化失败，将跳过后处理",
            )

        # 初始化各独立服务（按职责拆分）
        # debug-multiround-generate-slow 最小修复：ContextEnhancer 改用 fast llm。
        # 原注入 self.llm（4B 思考主模型）——多轮会话每轮后台摘要/指代消解都调用 4B，
        # 触发 Ollama 驱逐 3B 直答模型并加载 4B（3.9GiB 挤爆 4GB 显存），下一问再换回，
        # 4B⇄3B 拉锯导致 generate 41~75s（server.log evicting + qwen3:4b 加载时序实证）。
        # fast_llm 已绑定 think=False，摘要/指代消解等结构化小任务无需思考模型。
        self.context_enhancer = ContextEnhancer(fast_llm)
        # 推荐问题/问题重写/分类同为结构化小任务，必须走 fast 模型：
        # 注入 4B 主模型会让每次输入防抖都拉起 4B、驱逐 3B 直答模型，
        # 与主回答在 Ollama 队列中串行排队（实测单次推荐 90~245s）。
        self.question_processor = QuestionProcessor(fast_llm)
        # P2-2：KB 多查询改写器（LLM 懒加载，规则路径零模型成本）
        self.query_rewriter = QueryRewriter()
        self.kb_comparator = KBComparator(self.llm, self)
        self.document_analyzer = DocumentAnalyzer(self.llm, self)
        self.kb_recommender = KBRecommender(self)
        self.knowledge_graph_generator = KnowledgeGraphGenerator(self.llm, self)
        # P1：记录建模时的 registry 代次；请求入口发现文件变更时刷新模型引用。
        self._model_generation = model_manager.client_generation

    async def _refresh_models_if_needed(self) -> None:
        """Registry 文件热加载后，刷新 RAGChain 持有的模型引用。"""
        generation = model_manager.client_generation
        # 手工构造的测试链（未走 _async_init）没有代次快照：记录后跳过，
        # 不覆盖测试注入的 fake model。
        if not hasattr(self, "_model_generation"):
            self._model_generation = generation
            return
        if generation == self._model_generation:
            return
        logger.info("检测到模型注册表变化，刷新 RAGChain 模型引用: %s -> %s", self._model_generation, generation)
        self.llm = await model_manager.get_chat_llm(
            "answer", streaming=True, think=None,
            temperature=settings.processing.KB_ANSWER_TEMPERATURE,
        )
        self.llm_direct = await model_manager.get_chat_llm(
            "answer_direct", streaming=True, think=False,
            temperature=settings.processing.KB_ANSWER_TEMPERATURE,
        )
        if self.answer_generator is not None:
            self.answer_generator.llm = self.llm
            self.answer_generator.llm_direct = self.llm_direct
        fast_llm = await model_manager.get_chat_llm("fast", think=False)
        agent_llm = await model_manager.get_chat_llm("agent_decision", think=False)
        if self.context_enhancer is not None:
            self.context_enhancer.llm = fast_llm
        if self.answer_verifier is not None:
            self.answer_verifier.llm = fast_llm
        if self.question_processor is not None:
            self.question_processor.llm = fast_llm
        if self.web_search_service is not None:
            self.web_search_service.llm = agent_llm
        if self.agent_orchestrator is not None:
            self.agent_orchestrator.llm = agent_llm
        for component in (self.kb_comparator, self.document_analyzer, self.knowledge_graph_generator):
            if component is not None and hasattr(component, "llm"):
                component.llm = self.llm
        self._model_generation = generation

    @classmethod
    async def get_instance(cls, vector_store=None, strategy_manager=None) -> "RAGChain":
        """单例获取入口。

        参数仅在首次创建实例时生效，后续调用会忽略参数并返回已有实例。
        """
        return await super().get_instance(vector_store, strategy_manager)

    async def arun_stream(self, question, kb_ids=None, history=None, force_mode=None, use_web_search=False, search_mode="simple", user_id=None, session_id=None, deep_thinking="off", verify_holder=None, model_id=None, model_holder=None):
        """
        流式运行RAG问答。

        转发统一管线 _pipeline 的事件并保持 4 元组公开 API 不变：
        - ("reasoning", payload) → (payload, [], [], "reasoning")
        - ("chunk", text, sources, meta, type) → 原样转发
        - ("final", state) → 仅供 run() 消费，不对外产出

        verify_holder: B2-3 事实校验输入容器（可选）。传入非 None dict 时，管线
        不再内联执行校验，而是把校验输入写入该 dict，由调用方（API 层）在 end
        事件后后台校验，避免阻塞流完成信号。

        Yields:
            tuple: (chunk_content, source_texts, source_metadata, answer_type)
                - chunk_content: 回答片段或 reasoning JSON 负载
                - source_texts: 来源文档文本列表
                - source_metadata: 来源元信息列表（包含filename、chunk_index等）
                - answer_type: 回答类型（"knowledge_base"、"llm_direct"、"web_search"、"hybrid_search"、"function_calling"、"agent_search"、"reasoning"或"thinking"）
        """
        await self._refresh_models_if_needed()
        try:
            async for ev in self._pipeline(
                question, kb_ids=kb_ids, history=history,
                use_web_search=use_web_search, search_mode=search_mode,
                user_id=user_id, session_id=session_id,
                deep_thinking=deep_thinking, verify_holder=verify_holder,
                model_id=model_id, model_holder=model_holder,
            ):
                kind = ev[0]
                if kind == "chunk":
                    yield ev[1], ev[2], ev[3], ev[4]
                elif kind == "reasoning":
                    yield ev[1], [], [], "reasoning"
                elif kind == "thinking":
                    yield ev[1], [], [], "thinking"
                elif kind == "approval_required":
                    # AM-2 HITL：审批请求原样转发给 API 层（SSE approval_required 事件）
                    yield ev[1], [], [], "approval_required"
                elif kind == "error":
                    # 生成重试耗尽：原始错误文案交 API 层转成 error 事件，绝不作为回答正文
                    yield ev[1], [], [], "error"
        except GeneratorExit:
            # P2-5：客户端中途断连（异步生成器被 aclose 关闭）触发，正常完成不触发；
            # 计次供 "SSE 流式中断率" 告警，需先让管线 finally 完成 _finalize_side_effects
            from src.middleware.prometheus import record_sse_interrupted
            try:
                record_sse_interrupted()
            except Exception:
                # 指标计数失败绝不能影响断连语义（还得继续 raise 出去）
                pass
            raise

    async def run(self, question, kb_ids=None, history=None, force_mode=None, use_web_search=False, search_mode="simple", user_id=None, session_id=None, deep_thinking="off", model_id=None, runtime_holder=None):
        """
        非流式运行RAG问答。

        复用 _pipeline 单一实现：累积全部答案 chunk 返回完整结果，
        reasoning 过程事件在此路径被忽略。流式/非流式因此共享同一套
        阶段逻辑、提示词模板与续传式重试。

        Args:
            question: 用户问题
            kb_ids: 指定的知识库ID列表（可选）
            history: 历史消息列表（可选），每个消息包含role和content
            force_mode: 强制问答模式（可选，保留签名兼容）
            use_web_search: 是否使用联网搜索（可选）
            search_mode: 搜索模式（可选）：simple/function_calling/agent
            user_id: 当前用户ID（可选），写入 Trace 归属
            session_id: 会话ID（可选），写入 Trace 归属
            deep_thinking: 深度思考开关（on/off，可选，默认 off）

        Returns:
            tuple: (answer, sources, source_metadata, answer_type)
                - answer: 完整回答文本
                - sources: 来源文档文本列表
                - source_metadata: 来源元信息列表（包含filename、chunk_index等）
                - answer_type: 回答类型（"knowledge_base"、"llm_direct"、"web_search"、"hybrid_search"、"function_calling"或"agent_search"）
        """
        chunks: List[str] = []
        source_texts: List[str] = []
        source_metadata: List[Dict] = []
        answer_type = "llm_direct"
        state: Optional[_PipelineState] = None

        failure_message: Optional[str] = None
        await self._refresh_models_if_needed()
        async for ev in self._pipeline(
            question, kb_ids=kb_ids, history=history,
            use_web_search=use_web_search, search_mode=search_mode,
            user_id=user_id, session_id=session_id,
            deep_thinking=deep_thinking, model_id=model_id,
        ):
            kind = ev[0]
            if kind == "chunk":
                text, st, sm, at = ev[1], ev[2], ev[3], ev[4]
                if text:
                    chunks.append(text)
                source_texts, source_metadata, answer_type = st, sm, at
            elif kind == "error":
                # 生成重试耗尽：错误文案绝不能当回答正文；已产出的片段只作失败记录
                failure_message = str(ev[1] or "模型调用失败")
            elif kind == "final":
                state = ev[1]

        answer = "".join(chunks)

        # 非流式增强：引用补全（校验/回填内联 [n]/[?] 标注）。
        # 事实校验警告后缀已由管线在生成结束后统一追加，此处不再重复。
        if state is not None and state.web_sources_for_citation and self.citation_backfiller is not None:
            try:
                citation_sources = self._build_citation_sources(state.web_sources_for_citation)
                answer = await self.citation_backfiller.backfill(answer, citation_sources)
            except Exception as e:
                log_exception(
                    logger, e,
                    action="rag_chain.citation_backfill",
                    severity=ErrorSeverity.RECOVERABLE,
                    message="引用补全失败，保留原始答案",
                )

        generation_failed = bool(
            failure_message or (state is not None and state.generation_failed)
        )
        if runtime_holder is not None:
            p = settings.processing
            runtime_holder.update(
                {
                    "generation_failed": generation_failed,
                    "generation_error": failure_message if generation_failed else None,
                    "top_k": int(p.TOP_K),
                    "rewritten_queries": (
                        list(state.rewritten_queries)
                        if state is not None and state.rewritten_queries is not None
                        else ([] if state is not None and state.semantic_cache_hit else [question])
                    ),
                    "multi_query_enabled": bool(p.KB_MULTI_QUERY_ENABLED),
                    "multi_query_attempted": bool(state.multi_query_attempted) if state is not None else False,
                    "multi_query_rewrite_error": (
                        state.multi_query_rewrite_error if state is not None else None
                    ),
                    "rerank_enabled": bool(p.KB_RERANK_ENABLED),
                    "rerank_top_k": p.KB_HYBRID_RERANK_TOP_K,
                    "multi_query_rerank_max_subquery": bool(
                        getattr(p, "KB_MULTI_QUERY_RERANK_MAX_SUBQUERY", False)
                    ),
                    "score_sources": (
                        list(state.retrieval_score_sources) if state is not None else []
                    ),
                    "rerank_fallback": (
                        bool(state.retrieval_rerank_fallback) if state is not None else False
                    ),
                    "rerank_branch": (
                        state.retrieval_rerank_branch if state is not None else None
                    ),
                    "rerank_candidates": (
                        state.retrieval_rerank_candidates if state is not None else None
                    ),
                    "multi_query_effective": (
                        bool(
                            state.rewritten_queries is not None
                            and len(state.rewritten_queries) > 1
                        )
                        if state is not None
                        else False
                    ),
                    "semantic_cache_hit": bool(state.semantic_cache_hit) if state is not None else False,
                    "section_expand_enabled": bool(p.KB_SECTION_EXPAND_ENABLED),
                    "section_expand_skip_score": p.KB_SECTION_EXPAND_SKIP_SCORE,
                    "section_expand_title_gap": p.KB_SECTION_EXPAND_TITLE_GAP,
                    "section_expand_min_section_score": p.KB_SECTION_EXPAND_MIN_SECTION_SCORE,
                }
            )

        if generation_failed:
            raise GenerationFailedError(
                failure_message or "模型调用失败",
                partial_answer=answer,
                source_texts=source_texts,
                source_metadata=source_metadata,
                answer_type=answer_type,
            )

        return answer, source_texts, source_metadata, answer_type

    async def close(self):
        """
        清理资源
        """
        if hasattr(self.strategy_manager, 'cleanup_all'):
            await self.strategy_manager.cleanup_all()
