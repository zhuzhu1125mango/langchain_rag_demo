"""M2-04 带引用追问编排服务。

职责：
- 创建隔离会话（冻结 user/project/snapshot/证据/本地模型）；
- 读取本会话历史，构造隔离提示词并调用单一本地模型；
- 服务端引用校验、保存轮次、写入 RequestTrace（失败不影响回答）；
- 模型不可用时抛出结构化错误，不保存成功轮次，不尝试任何外部降级。
"""

from __future__ import annotations

import re
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

from src.project_assistant.certainty import validate_answer
from src.project_assistant.evidence import (
    EvidenceSelectionError,
    evidence_ids,
    normalize_evidence,
    select_evidence_subset,
)
from src.project_assistant.model_gate import (
    LocalModelGate,
    LocalModelGateError,
    model_descriptor,
)
from src.project_assistant.qa_prompt import (
    MAX_HISTORY_TURNS,
    build_qa_messages,
    normalize_question,
)
from src.project_assistant.qa_store import ProjectQaTurnLimitError

MAX_SCOPE_FIELD_CHARS = 120
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
LOCAL_MODEL_POLICY = {"local_only": True, "external_fallback_allowed": False}


class ProjectQAError(RuntimeError):
    """项目追问业务错误（API 按 status_code/code 映射）。"""

    code = "qa_error"
    status_code = 400

    def __init__(self, message: Optional[str] = None, *, code: Optional[str] = None):
        if code:
            self.code = code
        super().__init__(message or self.code)


class InvalidScopeError(ProjectQAError):
    code = "invalid_scope"
    status_code = 400


class ConversationNotFoundError(ProjectQAError):
    code = "conversation_not_found"
    status_code = 404


class ScopeMismatchError(ProjectQAError):
    code = "scope_mismatch"
    status_code = 409


class ModelInvocationError(ProjectQAError):
    code = "model_invocation_failed"
    status_code = 503

    def __init__(self, message: str, *, trace_id: Optional[str] = None):
        super().__init__(message)
        self.trace_id = trace_id


def _clean_scope(value: Any, field: str, *, required: bool = True) -> Optional[str]:
    if value is None or value == "":
        if required:
            raise InvalidScopeError(f"{field} 不能为空")
        return None
    if not isinstance(value, str):
        raise InvalidScopeError(f"{field} 必须是字符串")
    cleaned = _CONTROL_RE.sub("", value).strip()
    if not cleaned:
        if required:
            raise InvalidScopeError(f"{field} 不能为空")
        return None
    if len(cleaned) > MAX_SCOPE_FIELD_CHARS:
        raise InvalidScopeError(f"{field} 超过 {MAX_SCOPE_FIELD_CHARS} 字符上限")
    return cleaned


def _message_text(response: Any) -> str:
    content = getattr(response, "content", response)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    if content is None:
        return ""
    return str(content)


def _token_usage(response: Any) -> Optional[Dict[str, Any]]:
    usage = getattr(response, "usage_metadata", None)
    if isinstance(usage, dict):
        prompt = usage.get("input_tokens")
        completion = usage.get("output_tokens")
        if prompt is not None or completion is not None:
            return {
                "prompt_tokens": int(prompt or 0),
                "completion_tokens": int(completion or 0),
                "estimated": False,
            }
    metadata = getattr(response, "response_metadata", None)
    if isinstance(metadata, dict):
        prompt = metadata.get("prompt_eval_count")
        completion = metadata.get("eval_count")
        if prompt is not None or completion is not None:
            return {
                "prompt_tokens": int(prompt or 0),
                "completion_tokens": int(completion or 0),
                "estimated": False,
            }
    return None


async def persist_project_qa_trace(payload: Dict[str, Any]) -> str:
    """把一次追问写入现有 RequestTrace（按用户隔离，可在追踪页查看）。"""
    from src.services.trace_collector import TraceCollector

    collector = TraceCollector()
    collector.set_basic(
        question=payload["question"],
        resolved_question=payload["question"],
        session_id=None,
        user_id=payload.get("user_id"),
    )
    collector.data["primary_mode"] = "project_qa"
    collector.add_stage(
        "project_evidence_select",
        status="done",
        latency_ms=0,
        detail={
            "conversation_id": payload.get("conversation_id"),
            "project_id": payload.get("project_id"),
            "snapshot_id": payload.get("snapshot_id"),
            "evidence_ids": list(payload.get("evidence_ids") or []),
        },
    )
    generation = payload.get("generation") or {}
    collector.add_stage(
        "project_qa_generate",
        status=str(generation.get("status") or "skipped"),
        latency_ms=int(generation.get("latency_ms") or 0),
        detail={
            "model_id": generation.get("model_id"),
            "error": generation.get("error"),
            "reason": generation.get("reason"),
        },
    )
    collector.add_stage(
        "project_citation_validate",
        status="done",
        latency_ms=0,
        detail={
            "status": payload.get("status"),
            "accepted": bool(payload.get("accepted")),
            "action": payload.get("action"),
            "reason": payload.get("reason"),
            "cited_ids": list(payload.get("cited_ids") or []),
            "rejected_ids": list(payload.get("rejected_ids") or []),
            "certainty_action": payload.get("certainty_action"),
            "certainty_status": payload.get("certainty_status"),
            "certainty_scope": payload.get("certainty_scope"),
            "certainty_violations": list(payload.get("certainty_violations") or []),
            "raw_unsupported_claims": bool(payload.get("raw_unsupported_claims")),
        },
    )
    token_usage = payload.get("token_usage")
    if isinstance(token_usage, dict):
        collector.set_token_usage(
            token_usage.get("prompt_tokens"),
            token_usage.get("completion_tokens"),
            estimated=bool(token_usage.get("estimated")),
        )
    collector.set_final_answer(payload.get("answer") or "")
    collector.set_fallback(False, "")
    collector.finish()
    try:
        await collector.save_async()
    except Exception:  # noqa: BLE001 —— 追踪写入失败不影响已校验回答
        pass
    return collector.trace_id


class ProjectQAService:
    """带引用追问服务；store/gate/trace_sink 均可注入用于离线确定性测试。"""

    def __init__(
        self,
        store: Any,
        *,
        gate: Any = None,
        trace_sink: Optional[Callable[[Dict[str, Any]], Awaitable[str]]] = None,
        history_limit: int = MAX_HISTORY_TURNS,
    ):
        self.store = store
        self.gate = gate if gate is not None else LocalModelGate()
        self.trace_sink = trace_sink if trace_sink is not None else persist_project_qa_trace
        self.history_limit = history_limit

    def list_models(self) -> Dict[str, Any]:
        return self.gate.catalog()

    async def create_conversation(
        self,
        *,
        user_id: str,
        project_id: Any,
        snapshot_id: Any,
        report_id: Any = None,
        evidence: Any = None,
        model_id: Any = None,
    ) -> Dict[str, Any]:
        project = _clean_scope(project_id, "project_id")
        snapshot = _clean_scope(snapshot_id, "snapshot_id")
        report = _clean_scope(report_id, "report_id", required=False)
        normalized_evidence = normalize_evidence(evidence)
        descriptor: Optional[Dict[str, Any]] = None
        selected_model_id: Optional[str] = None
        normalized_model_id = (
            _clean_scope(model_id, "model_id", required=False) if model_id is not None else None
        )
        if normalized_evidence or normalized_model_id:
            resolved = self.gate.resolve(normalized_model_id)
            descriptor = model_descriptor(resolved)
            selected_model_id = descriptor["id"]

        conversation = await self.store.create_conversation(
            user_id=user_id,
            project_id=project,
            snapshot_id=snapshot,
            report_id=report,
            evidence=normalized_evidence,
            model_id=selected_model_id,
        )
        return {
            "conversation_id": conversation["id"],
            "project_id": conversation["project_id"],
            "snapshot_id": conversation["snapshot_id"],
            "report_id": conversation.get("report_id"),
            "evidence": conversation.get("evidence") or [],
            "model": descriptor,
            "policy": LOCAL_MODEL_POLICY,
            "created_at": conversation.get("created_at"),
        }

    async def _record_trace(self, payload: Dict[str, Any]) -> Optional[str]:
        try:
            return await self.trace_sink(payload)
        except Exception:  # noqa: BLE001 —— 追踪失败不能阻断回答
            return None

    async def ask(
        self,
        *,
        conversation_id: str,
        user_id: str,
        question: Any,
        evidence_ids_value: Optional[Any] = None,
        project_id: Any = None,
        snapshot_id: Any = None,
    ) -> Dict[str, Any]:
        normalized_question = normalize_question(question)
        conversation = await self.store.get_conversation(
            conversation_id, user_id=user_id
        )
        if conversation is None:
            raise ConversationNotFoundError("会话不存在或无权访问")
        if project_id is not None:
            expected_project = _clean_scope(project_id, "project_id")
            if expected_project != conversation["project_id"]:
                raise ScopeMismatchError("project_id 与会话作用域不一致")
        if snapshot_id is not None:
            expected_snapshot = _clean_scope(snapshot_id, "snapshot_id")
            if expected_snapshot != conversation["snapshot_id"]:
                raise ScopeMismatchError("snapshot_id 与会话作用域不一致")

        selected = select_evidence_subset(
            list(conversation.get("evidence") or []), evidence_ids_value
        )
        try:
            history = await self.store.list_turns(
                conversation_id, limit=self.history_limit
            )
        except ProjectQaTurnLimitError:
            raise

        selected_model: Optional[Dict[str, Any]] = None
        token_usage: Optional[Dict[str, Any]] = None
        raw_text = ""
        generation: Dict[str, Any] = {
            "status": "skipped",
            "latency_ms": 0,
            "model_id": None,
            "reason": None,
            "error": None,
        }

        if not selected:
            validated = validate_answer("", [], normalized_question)
            generation["reason"] = "no_selected_evidence"
        else:
            started = time.perf_counter()
            try:
                resolved, llm = self.gate.select(conversation.get("model_id"))
            except LocalModelGateError:
                raise
            descriptor = model_descriptor(resolved)
            selected_model = descriptor
            generation["model_id"] = descriptor["id"]
            messages = build_qa_messages(
                normalized_question,
                selected,
                history,
                allowed_evidence_ids=evidence_ids(selected),
            )
            try:
                response = await llm.ainvoke(messages)
            except Exception as exc:  # noqa: BLE001 —— 模型调用异常统一转 503
                latency_ms = int((time.perf_counter() - started) * 1000)
                generation.update(
                    {
                        "status": "error",
                        "latency_ms": latency_ms,
                        "error": type(exc).__name__,
                    }
                )
                error_payload = {
                    "user_id": user_id,
                    "question": normalized_question,
                    "answer": "",
                    "status": "error",
                    "accepted": False,
                    "action": "",
                    "reason": ModelInvocationError.code,
                    "conversation_id": conversation_id,
                    "project_id": conversation["project_id"],
                    "snapshot_id": conversation["snapshot_id"],
                    "evidence_ids": evidence_ids(selected),
                    "cited_ids": [],
                    "rejected_ids": [],
                    "model": descriptor,
                    "generation": generation,
                    "token_usage": None,
                }
                trace_id = await self._record_trace(error_payload)
                raise ModelInvocationError(
                    "本地模型暂时不可用，报告仍可查看；请稍后重试",
                    trace_id=trace_id,
                ) from exc
            latency_ms = int((time.perf_counter() - started) * 1000)
            raw_text = _message_text(response)
            token_usage = _token_usage(response)
            validated = validate_answer(raw_text, selected, normalized_question)
            generation.update(
                {
                    "status": "done",
                    "latency_ms": latency_ms,
                    "model_id": descriptor["id"],
                }
            )

        trace_payload = {
            "user_id": user_id,
            "question": normalized_question,
            "answer": validated["answer"],
            "status": validated["status"],
            "accepted": validated["accepted"],
            "action": validated["action"],
            "reason": validated["reason"],
            "conversation_id": conversation_id,
            "project_id": conversation["project_id"],
            "snapshot_id": conversation["snapshot_id"],
            "evidence_ids": evidence_ids(selected),
            "cited_ids": validated["cited_ids"],
            "rejected_ids": validated["rejected_ids"],
            "citations": validated["citations"],
            "certainty_action": validated.get("certainty_action"),
            "certainty_status": validated.get("certainty_status"),
            "certainty_scope": validated.get("certainty_scope"),
            "certainty_violations": [
                item.get("code") for item in validated.get("certainty_violations") or []
            ],
            "raw_unsupported_claims": bool(validated.get("raw_unsupported_claims")),
            "model": selected_model,
            "generation": generation,
            "token_usage": token_usage,
        }
        trace_id = await self._record_trace(trace_payload)

        model_id_for_turn = selected_model["id"] if selected_model else conversation.get("model_id")
        try:
            turn = await self.store.add_turn(
                conversation_id,
                question=normalized_question,
                evidence_ids=evidence_ids(selected),
                status=validated["status"],
                answer=validated["answer"],
                accepted=validated["accepted"],
                action=validated["action"],
                cited_ids=validated["cited_ids"],
                rejected_ids=validated["rejected_ids"],
                citations=validated["citations"],
                missing_evidence_hint=validated["missing_evidence_hint"],
                model_id=model_id_for_turn,
                trace_id=trace_id,
                reason=validated["reason"],
            )
        except ProjectQaTurnLimitError as exc:
            raise ProjectQAError(str(exc), code="turn_limit_exceeded") from exc

        return {
            "conversation_id": conversation_id,
            "turn_id": turn["id"],
            "sequence": turn["sequence"],
            "status": validated["status"],
            "answer": validated["answer"],
            "accepted": validated["accepted"],
            "action": validated["action"],
            "accept_unsupported_claims": validated["accept_unsupported_claims"],
            "preserve_verifiable_evidence": validated["preserve_verifiable_evidence"],
            "certainty_checked": bool(validated.get("certainty_checked")),
            "certainty_action": validated.get("certainty_action"),
            "certainty_status": validated.get("certainty_status"),
            "certainty_scope": validated.get("certainty_scope"),
            "certainty_violations": validated.get("certainty_violations") or [],
            "raw_unsupported_claims": bool(validated.get("raw_unsupported_claims")),
            "missing_evidence_hint": validated["missing_evidence_hint"],
            "cited_ids": validated["cited_ids"],
            "rejected_ids": validated["rejected_ids"],
            "citations": validated["citations"],
            "evidence": validated["evidence"],
            "reason": validated["reason"],
            "model": selected_model,
            "trace_id": trace_id,
            "created_at": turn.get("created_at"),
        }

    async def get_conversation(
        self, conversation_id: str, *, user_id: str
    ) -> Dict[str, Any]:
        conversation = await self.store.get_conversation(
            conversation_id, user_id=user_id
        )
        if conversation is None:
            raise ConversationNotFoundError("会话不存在或无权访问")
        turns = await self.store.list_turns(conversation_id)
        model_id = conversation.get("model_id")
        return {
            "conversation_id": conversation["id"],
            "project_id": conversation["project_id"],
            "snapshot_id": conversation["snapshot_id"],
            "report_id": conversation.get("report_id"),
            "evidence": conversation.get("evidence") or [],
            "model": {"id": model_id, "local": True} if model_id else None,
            "policy": LOCAL_MODEL_POLICY,
            "turns": turns[-50:],
            "created_at": conversation.get("created_at"),
        }
