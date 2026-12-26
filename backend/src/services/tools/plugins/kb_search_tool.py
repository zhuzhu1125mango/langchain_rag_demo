"""知识库检索工具插件（Agent 工具）。

供 Agent 循环调用，与 RAG 管线共用 KBRetrievalService 同一检索口径，
确保"工具检索"与"管线检索"行为一致，不出现两套检索结果。

M3-01c：每次工具调用在现有 retrieval_evidence 体系下拥有独立的检索 span
（path=agent_kb_search / call_id / round），记录检索计划、召回、重排、
上下文与权限校验结果；关闭采集时全部 no-op，不改变返回结果或检索策略。
"""

import logging
from typing import Any

from src.services.tools.tool_manager import BaseTool, ToolResult
from src.utils.error_handling import log_exception

logger = logging.getLogger("rag_system")


class KBSearchTool(BaseTool):
    """知识库语义检索工具，供 Agent 在循环中按需检索本地知识库。"""

    name = "kb_search"
    # 声明接受编排层注入的 _owner_id（服务端注入，模型不可见），
    # 用于工具侧对象级授权（kb 归属校验，fail-closed）。
    supports_owner_scope = True

    description = (
        "在用户已选择的知识库中进行语义检索（混合 dense+BM25+rerank）。"
        "当问题涉及用户上传的文档、知识库中的专业知识时使用。"
        "返回最相关的文档片段（含来源元数据）。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "检索查询文本，应为完整的问题或关键词",
            },
        },
        "required": ["query"],
    }

    def __init__(self, kb_retrieval_service=None, kb_ids=None):
        """
        Args:
            kb_retrieval_service: KBRetrievalService 实例（共用管线检索口径）；
                                  缺省时懒加载。
            kb_ids: 默认检索的知识库 ID 列表（通常为会话当前已选 KB）。
        """
        self._kb_retrieval_service = kb_retrieval_service
        self._kb_ids = kb_ids

    async def _ensure_service(self):
        if self._kb_retrieval_service is None:
            from src.services.kb_retrieval_service import KBRetrievalService
            self._kb_retrieval_service = KBRetrievalService()
        return self._kb_retrieval_service

    async def execute(self, **kwargs) -> ToolResult:
        # _owner_id / _evidence_context 由编排层服务端注入（非模型参数）；
        # 前者用于工具侧归属校验，后者仅用于请求级检索证据的调用身份。
        evidence_context = kwargs.pop("_evidence_context", None)
        if not isinstance(evidence_context, dict):
            evidence_context = {}
        owner_id = kwargs.pop("_owner_id", None)
        query = kwargs.get("query", "")
        kb_ids = kwargs.get("kb_ids") or self._kb_ids

        from src.project_assistant import retrieval_evidence as evidence

        path = str(evidence_context.get("path") or "agent_kb_search")
        scope = {
            "kb_ids": [str(k) for k in (kb_ids or [])][:50],
            "kb_count": len(kb_ids or []),
            "owner_scoped": bool(owner_id),
        }
        with evidence.retrieval_span(
            path,
            query=query,
            call_id=evidence_context.get("call_id"),
            round=evidence_context.get("round"),
            tool_name="kb_search",
            kb_scope=scope,
            permission_check="pending",
        ) as span:
            if not query:
                if span is not None:
                    span.finish("skipped", reason="empty_query")
                return ToolResult(
                    tool_name=self.name,
                    input_arguments=kwargs,
                    success=False,
                    error="检索查询为空",
                )

            if not kb_ids:
                if span is not None:
                    span.finish("skipped", reason="no_kb_scope")
                return ToolResult(
                    tool_name=self.name,
                    input_arguments=kwargs,
                    output="当前未选择知识库，无法检索。请先选择知识库后再提问。",
                )

            # 工具侧对象级授权：kb_ids 必须全部属于当前用户（fail-closed）。
            # 编排层已剥离模型显式传入的 kb_ids，此处为纵深防御，
            # 即使白名单被绕过也无法检索他人知识库。
            if owner_id:
                from src.utils.validators import kb_ids_owned

                if not await kb_ids_owned(list(kb_ids), owner_id):
                    logger.warning(f"kb_search 拒绝越权检索: owner={owner_id}, kb_ids={kb_ids}")
                    if span is not None:
                        span.update(permission_check="failed")
                        span.finish("denied", reason="kb_access_denied")
                    return ToolResult(
                        tool_name=self.name,
                        input_arguments=kwargs,
                        success=False,
                        error="无权访问所选知识库，已拒绝检索。",
                    )
                if span is not None:
                    span.update(permission_check="passed")
            elif span is not None:
                span.update(permission_check="not_enforced_no_owner")

            try:
                service = await self._ensure_service()
                docs = await service.retrieve(query, kb_ids=kb_ids)
                if not docs:
                    if span is not None:
                        try:
                            from src.project_assistant.retrieval_evidence import candidate_from_item

                            span.record_context(
                                "empty",
                                candidates=[],
                                count=0,
                                reason="no_retrieval_results",
                            )
                            span.record_stage(
                                "context",
                                status="skipped",
                                reason="no_retrieval_results",
                                candidate_count=0,
                                detail={"path": path, "count": 0},
                            )
                            span.record_chunk_identity()
                        except Exception as exc:  # noqa: BLE001
                            logger.debug("记录 kb_search 空结果上下文失败: %s", exc)
                        span.finish("empty", reason="no_retrieval_results")
                    return ToolResult(
                        tool_name=self.name,
                        input_arguments=kwargs,
                        output="未检索到相关文档。",
                    )

                lines = []
                sources = []
                for i, doc in enumerate(docs, 1):
                    meta = doc.metadata or {}
                    content = doc.page_content[:500] if hasattr(doc, "page_content") else str(doc)[:500]
                    lines.append(
                        f"[{i}] 来源: {meta.get('source', '未知')}\n"
                        f"标题路径: {meta.get('heading_path', '')}\n"
                        f"类型: {meta.get('source_kind', 'raw')}\n"
                        f"内容: {content}"
                    )
                    sources.append({
                        "url": "",
                        "source": meta.get("source", ""),
                        "title": meta.get("heading_path", ""),
                        "page_content": content,
                        "document_id": meta.get("document_id", ""),
                        "filename": meta.get("source", ""),
                        "chunk_index": meta.get("chunk_index", 0),
                        "total_chunks": 1,
                        "source_type": "kb",
                        "source_kind": meta.get("source_kind", "raw"),
                        "score": meta.get("score", 0.0),
                    })

                if span is not None:
                    try:
                        from src.project_assistant.retrieval_evidence import candidate_from_item

                        candidates = []
                        for i, doc in enumerate(docs, 1):
                            meta = doc.metadata or {}
                            score_type = str(
                                meta.get("score_source")
                                or ("rrf" if meta.get("rerank_fallback") else "rerank")
                            )
                            candidates.append(
                                candidate_from_item(
                                    doc,
                                    rank=i,
                                    score_type=score_type,
                                    score=meta.get("score", meta.get("rerank_score", 0.0)),
                                    disposition="in_context",
                                )
                            )
                        span.record_context(
                            "included", candidates=candidates, count=len(candidates)
                        )
                        span.record_stage(
                            "context",
                            candidate_count=len(candidates),
                            candidates=candidates,
                            detail={
                                "path": path,
                                "count": len(candidates),
                                "returned_sources": len(sources),
                            },
                        )
                        span.record_chunk_identity()
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("记录 kb_search 上下文失败: %s", exc)
                    span.finish("done")

                return ToolResult(
                    tool_name=self.name,
                    input_arguments=kwargs,
                    output="\n\n".join(lines),
                    sources=sources,
                )
            except Exception as e:
                # 检索服务故障（Milvus/嵌入不可用）与「确实没有相关文档」在 Agent 侧
                # 都表现为「拿不到资料」，但前者要修、后者是正常结论，必须能分开。
                if span is not None:
                    span.finish(
                        "error", reason="retrieval_failed", error_type=type(e).__name__
                    )
                log_exception(
                    logger, e,
                    action="tools.kb_search.execute",
                    message="知识库检索工具执行失败，错误回传给模型",
                    kb_count=len(kb_ids),
                )
                return ToolResult(
                    tool_name=self.name,
                    input_arguments=kwargs,
                    success=False,
                    error=f"知识库检索失败: {e}",
                )
