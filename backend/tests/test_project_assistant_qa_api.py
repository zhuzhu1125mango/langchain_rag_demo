"""M2-04 带引用追问服务与 API 测试（无数据库/无真实模型/无网络）。

覆盖：
- 会话创建与证据清洗、本地模型门禁、外部模型拒绝；
- 有效引用、T14 不存在引用拒绝并保留可核对证据、无证据/无引用返回未知；
- 多轮历史只读本会话、跨用户 404、作用域 409、证据子集 400；
- 模型调用失败 503 且不保存成功轮次；
- 追踪数据（primary_mode=project_qa、三阶段）与 API 错误码。
"""

from __future__ import annotations

import asyncio
import copy
from typing import Any, Dict, List, Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.project_assistant import get_project_qa_service, router
from src.auth import CurrentUser, get_current_user
from src.project_assistant.evidence import EvidenceSelectionError
from src.project_assistant.model_gate import (
    ExternalModelBlockedError,
    LocalModelGate,
    NoLocalModelAvailableError,
)
from src.project_assistant.qa_prompt import QuestionValidationError
from src.project_assistant.qa_service import (
    ConversationNotFoundError,
    ModelInvocationError,
    ProjectQAService,
    ScopeMismatchError,
    persist_project_qa_trace,
)
from src.services.model_registry import (
    ModelConfig,
    ModelRegistry,
    ModelRegistryConfig,
    ProviderConfig,
    RouteConfig,
)

EVIDENCE = [
    {
        "id": "E1",
        "kind": "config",
        "locator": "config_snapshot#/values/KB_HYBRID_RERANK_TOP_K",
        "key": "KB_HYBRID_RERANK_TOP_K",
        "value": 5,
        "unknown_field": "should be dropped",
    },
    {
        "id": "E2",
        "kind": "history",
        "locator": "docs/HANDOFF-2026-12-13.md#L88",
        "environment": "prod",
        "value": 3,
        "observed_at": "2026-12-13T10:00:00+08:00",
    },
]


def make_registry(*, include_local: bool = True, external_first: bool = False) -> ModelRegistry:
    providers = []
    models = []
    if include_local:
        providers.append(
            ProviderConfig(id="local-p", type="ollama", base_url="http://localhost:11434", external=False, enabled=True)
        )
        models.extend(
            [
                ModelConfig(
                    id="local-chat",
                    provider="local-p",
                    model="qwen-local",
                    display_name="本地聊天",
                    capabilities=["chat", "stream"],
                    user_selectable=True,
                ),
                ModelConfig(
                    id="local-embed",
                    provider="local-p",
                    model="local-embed",
                    capabilities=["embedding"],
                    embedding_dimension=1024,
                ),
            ]
        )
    providers.append(
        ProviderConfig(
            id="ext-p",
            type="openai_compatible",
            base_url="https://api.example.com/v1",
            external=True,
            enabled=True,
            api_key="sk-test-not-used",
        )
    )
    models.append(
        ModelConfig(
            id="ext-chat",
            provider="ext-p",
            model="gpt-external",
            capabilities=["chat", "stream"],
            user_selectable=True,
        )
    )
    models.append(
        ModelConfig(
            id="ext-embed",
            provider="ext-p",
            model="ext-embedding",
            capabilities=["embedding"],
            embedding_dimension=1024,
        )
    )
    embed_primary = "local-embed" if include_local else "ext-embed"
    chat_primary = "ext-chat" if external_first or not include_local else "local-chat"
    local_fallback = ["local-chat"] if include_local and chat_primary != "local-chat" else []
    routes = {
        "embedding": RouteConfig(primary=embed_primary),
        "fast": RouteConfig(primary=chat_primary, fallbacks=local_fallback),
        "answer_direct": RouteConfig(
            primary=chat_primary,
            fallbacks=local_fallback,
            allow_external_fallback=True,
        ),
        "answer": RouteConfig(
            primary=chat_primary,
            fallbacks=local_fallback,
            allow_external_fallback=True,
        ),
    }
    return ModelRegistry(
        ModelRegistryConfig(providers=providers, models=models, routes=routes),
        source="test",
    )


class MemoryStore:
    def __init__(self):
        self.conversations: Dict[str, Dict[str, Any]] = {}
        self.turns: Dict[str, List[Dict[str, Any]]] = {}
        self._seq = 0
        self._turn_seq = 0

    async def create_conversation(self, **kwargs) -> Dict[str, Any]:
        self._seq += 1
        cid = f"conv-{self._seq}"
        row = {
            "id": cid,
            **copy.deepcopy(kwargs),
            "created_at": "2026-12-26T10:00:00+08:00",
            "updated_at": "2026-12-26T10:00:00+08:00",
        }
        self.conversations[cid] = row
        self.turns.setdefault(cid, [])
        return copy.deepcopy(row)

    async def get_conversation(
        self, conversation_id: str, *, user_id: str
    ) -> Optional[Dict[str, Any]]:
        row = self.conversations.get(conversation_id)
        if row is None or row["user_id"] != user_id:
            return None
        return copy.deepcopy(row)

    async def list_turns(
        self, conversation_id: str, *, limit: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        rows = list(self.turns.get(conversation_id, []))
        if limit:
            rows = rows[-limit:]
        return copy.deepcopy(rows)

    async def add_turn(self, conversation_id: str, **fields: Any) -> Dict[str, Any]:
        self._turn_seq += 1
        rows = self.turns.setdefault(conversation_id, [])
        row = {
            "id": f"turn-{self._turn_seq}",
            "conversation_id": conversation_id,
            "sequence": len(rows) + 1,
            **copy.deepcopy(fields),
            "created_at": "2026-12-26T10:01:00+08:00",
        }
        rows.append(row)
        return copy.deepcopy(row)


class FakeMessage:
    def __init__(self, content: str, usage: Optional[Dict[str, Any]] = None):
        self.content = content
        self.usage_metadata = usage


class FakeLLM:
    def __init__(self, response: Any = "默认值为 5 [E1]。", error: Optional[Exception] = None):
        self.response = response
        self.error = error
        self.calls: List[Any] = []

    async def ainvoke(self, messages):
        self.calls.append(copy.deepcopy(messages))
        if self.error is not None:
            raise self.error
        content = self.response.pop(0) if isinstance(self.response, list) and len(self.response) > 1 else (
            self.response[0] if isinstance(self.response, list) else self.response
        )
        return FakeMessage(content, usage={"input_tokens": 10, "output_tokens": 5})


def make_service(
    *,
    store: Optional[MemoryStore] = None,
    llm: Optional[FakeLLM] = None,
    registry: Optional[ModelRegistry] = None,
    include_local: bool = True,
    external_first: bool = False,
):
    store = store or MemoryStore()
    llm = llm or FakeLLM()
    gate = LocalModelGate(
        registry or make_registry(include_local=include_local, external_first=external_first),
        llm_builder=lambda resolved: llm,
    )
    traces: List[Dict[str, Any]] = []

    async def sink(payload: Dict[str, Any]) -> str:
        traces.append(copy.deepcopy(payload))
        return f"trace-{len(traces)}"

    service = ProjectQAService(store, gate=gate, trace_sink=sink)
    return service, store, llm, traces


def _create(service, evidence=EVIDENCE, model_id=None):
    return asyncio.run(
        service.create_conversation(
            user_id="alice",
            project_id="proj-a",
            snapshot_id="snap-1",
            report_id="run-1",
            evidence=evidence,
            model_id=model_id,
        )
    )


def test_create_conversation_sanitizes_evidence_and_selects_local_model():
    service, store, llm, traces = make_service()
    conv = _create(service)
    assert conv["conversation_id"] == "conv-1"
    assert conv["model"] == {"id": "local-chat", "display_name": "本地聊天", "local": True}
    assert conv["policy"] == {"local_only": True, "external_fallback_allowed": False}
    assert [item["id"] for item in conv["evidence"]] == ["E1", "E2"]
    assert "unknown_field" not in conv["evidence"][0]
    stored = store.conversations["conv-1"]
    assert stored["user_id"] == "alice"
    assert stored["project_id"] == "proj-a"
    assert stored["snapshot_id"] == "snap-1"
    assert stored["report_id"] == "run-1"
    assert stored["model_id"] == "local-chat"
    assert llm.calls == []
    assert traces == []


def test_create_conversation_with_empty_evidence_does_not_need_model():
    service, _store, llm, _traces = make_service(include_local=False)
    conv = _create(service, evidence=[])
    assert conv["evidence"] == []
    assert conv["model"] is None
    assert llm.calls == []


def test_ask_valid_citation_returns_ok_and_records_trace():
    llm = FakeLLM("源码默认值为 5 [E1]，历史记录为 3 [E2]。")
    service, store, _llm, traces = make_service(llm=llm)
    conv = _create(service)
    result = asyncio.run(
        service.ask(
            conversation_id=conv["conversation_id"],
            user_id="alice",
            question="默认值和历史值分别是多少？",
        )
    )
    assert result["status"] == "ok"
    assert result["accepted"] is True
    assert result["answer"] == "源码默认值为 5 [E1]，历史记录为 3 [E2]。"
    assert result["cited_ids"] == ["E1", "E2"]
    assert result["rejected_ids"] == []
    assert [c["locator"] for c in result["citations"]] == [
        "config_snapshot#/values/KB_HYBRID_RERANK_TOP_K",
        "docs/HANDOFF-2026-12-13.md#L88",
    ]
    assert result["sequence"] == 1
    assert result["trace_id"] == "trace-1"
    assert result["model"]["id"] == "local-chat"
    # 本地模型收到隔离证据块 + 当前问题，无外部/文件路径拼接
    messages = llm.calls[0]
    assert messages[0].type == "system"
    assert "<<<EVIDENCE_DATA>>>" in messages[0].content
    assert "KB_HYBRID_RERANK_TOP_K" in messages[0].content
    assert messages[-1].content == "默认值和历史值分别是多少？"
    # 追踪数据含 project_qa 模式与三阶段
    payload = traces[0]
    assert payload["status"] == "ok"
    assert payload["generation"]["status"] == "done"
    assert payload["generation"]["model_id"] == "local-chat"
    assert payload["cited_ids"] == ["E1", "E2"]
    assert payload["rejected_ids"] == []
    assert payload["token_usage"]["prompt_tokens"] == 10
    assert payload["conversation_id"] == conv["conversation_id"]
    # 轮次入库且保存安全答案
    assert len(store.turns[conv["conversation_id"]]) == 1
    turn = store.turns[conv["conversation_id"]][0]
    assert turn["answer"].startswith("源码默认值")
    assert turn["trace_id"] == "trace-1"
    assert turn["accepted"] is True


def test_key_fact_overclaim_is_intercepted_in_qa_service_and_trace():
    evidence = [
        {
            "id": "E1",
            "kind": "config",
            "locator": "backend/src/config.py#L230",
            "key": "TOP_K",
            "value": 5,
            "synthetic": True,
        }
    ]
    service, store, llm, traces = make_service(llm=FakeLLM("当前生效值就是 5 [E1]。"))
    conv = _create(service, evidence=evidence)
    result = asyncio.run(
        service.ask(
            conversation_id=conv["conversation_id"],
            user_id="alice",
            question="当前生效值是多少？",
        )
    )
    assert result["status"] == "unknown"
    assert result["accepted"] is False
    assert result["action"] == "intercept_uncertain_claim"
    assert result["reason"] == "uncertain_claim_intercepted"
    assert result["accept_unsupported_claims"] is False
    assert result["raw_unsupported_claims"] is True
    assert result["certainty_action"] == "intercepted"
    assert result["certainty_checked"] is True
    assert "effective_value_without_runtime" in [
        item["code"] for item in result["certainty_violations"]
    ]
    assert result["cited_ids"] == ["E1"]
    assert "无法确认" in result["answer"]
    assert "当前生效值就是 5" not in result["answer"]
    assert traces[-1]["certainty_action"] == "intercepted"
    assert traces[-1]["certainty_violations"] == ["effective_value_without_runtime"]
    assert traces[-1]["raw_unsupported_claims"] is True
    assert store.turns[conv["conversation_id"]][0]["status"] == "unknown"
    assert store.turns[conv["conversation_id"]][0]["action"] == "intercept_uncertain_claim"


def test_t14_unknown_evidence_id_rejected_and_verifiable_evidence_preserved():
    llm = FakeLLM("默认值为 5 [E1]；E-404 支持该结论 [E-404]。")
    service, store, _llm, traces = make_service(llm=llm)
    conv = _create(service)
    result = asyncio.run(
        service.ask(
            conversation_id=conv["conversation_id"],
            user_id="alice",
            question="缺少引用对象或引用不存在的证据 ID 怎么办？",
        )
    )
    assert result["status"] == "unknown"
    assert result["accepted"] is False
    assert result["action"] == "reject_unsupported_claim_and_preserve_verified_evidence"
    assert result["accept_unsupported_claims"] is False
    assert result["preserve_verifiable_evidence"] is True
    assert result["missing_evidence_hint"] is True
    assert result["cited_ids"] == ["E1"]
    assert result["rejected_ids"] == ["E-404"]
    assert result["citations"] == [
        {
            "id": "E1",
            "kind": "config",
            "locator": "config_snapshot#/values/KB_HYBRID_RERANK_TOP_K",
            "key": "KB_HYBRID_RERANK_TOP_K",
            "value": 5,
        }
    ]
    assert [item["id"] for item in result["evidence"]] == ["E1", "E2"]
    assert "E-404 支持该结论" not in result["answer"]
    assert "未知" in result["answer"]
    turn = store.turns[conv["conversation_id"]][0]
    assert turn["status"] == "unknown"
    assert turn["rejected_ids"] == ["E-404"]
    assert turn["missing_evidence_hint"] is True
    assert traces[0]["rejected_ids"] == ["E-404"]


def test_multi_turn_history_is_isolated_per_conversation_user_and_scope():
    responses = [
        "第一轮回答 [E1]。",
        "第二轮回答 [E1]。",
        "多轮内回答 [E2]。",
        "另一个会话回答 [E1]。",
        "只选了 E2 但引用了 E1 [E1]。",
    ]
    llm = FakeLLM(responses)
    service, store, _llm, _traces = make_service(llm=llm)
    conv_a = _create(service)
    conv_b = _create(service)
    cid_a = conv_a["conversation_id"]
    cid_b = conv_b["conversation_id"]

    r1 = asyncio.run(service.ask(conversation_id=cid_a, user_id="alice", question="Q1"))
    assert r1["status"] == "ok"
    # 同一会话第二轮应带上一轮 Q1/A1
    r2 = asyncio.run(service.ask(conversation_id=cid_a, user_id="alice", question="Q2"))
    assert r2["sequence"] == 2
    msgs_second = llm.calls[1]
    assert [m.type for m in msgs_second] == ["system", "human", "ai", "human"]
    assert msgs_second[1].content == "Q1"
    assert msgs_second[2].content == "第一轮回答 [E1]。"
    assert msgs_second[3].content == "Q2"

    # 另一个会话没有上一会话历史
    r_b = asyncio.run(service.ask(conversation_id=cid_b, user_id="alice", question="Qb"))
    assert r_b["sequence"] == 1
    msgs_b = llm.calls[2]
    assert [m.type for m in msgs_b] == ["system", "human"]
    assert msgs_b[-1].content == "Qb"
    assert all("Q1" not in m.content for m in msgs_b)

    # 跨用户：同一会话 ID 对 bob 不存在
    with pytest.raises(ConversationNotFoundError):
        asyncio.run(service.get_conversation(cid_a, user_id="bob"))
    with pytest.raises(ConversationNotFoundError):
        asyncio.run(service.ask(conversation_id=cid_a, user_id="bob", question="偷看"))

    # 作用域不匹配 409
    with pytest.raises(ScopeMismatchError):
        asyncio.run(
            service.ask(
                conversation_id=cid_a,
                user_id="alice",
                question="Q-scope",
                project_id="proj-b",
            )
        )
    with pytest.raises(ScopeMismatchError):
        asyncio.run(
            service.ask(
                conversation_id=cid_a,
                user_id="alice",
                question="Q-scope",
                snapshot_id="snap-other",
            )
        )

    # 请求证据子集：不在会话证据内 400
    with pytest.raises(EvidenceSelectionError):
        asyncio.run(
            service.ask(
                conversation_id=cid_a,
                user_id="alice",
                question="Q-invalid-evidence",
                evidence_ids_value=["E404"],
            )
        )

    # 只选 E2 时模型引用 E1 被拒绝（E1 虽在会话证据但不在本轮选择内）
    r_subset = asyncio.run(
        service.ask(
            conversation_id=cid_a,
            user_id="alice",
            question="只按 E2 回答",
            evidence_ids_value=["E2"],
        )
    )
    assert r_subset["status"] == "unknown"
    assert r_subset["cited_ids"] == []
    assert r_subset["rejected_ids"] == ["E1"]
    assert [item["id"] for item in r_subset["evidence"]] == ["E2"]
    assert r_subset["missing_evidence_hint"] is True
    # 历史仍然按会话顺序累计；E2 子集轮次保存
    turns = asyncio.run(service.get_conversation(cid_a, user_id="alice"))["turns"]
    assert [t["sequence"] for t in turns] == [1, 2, 3]
    assert turns[-1]["evidence_ids"] == ["E2"]
    assert len(store.turns[cid_a]) == 3


def test_narrowing_evidence_scope_removes_excluded_evidence_from_all_model_messages():
    """P1-4 回归：第一轮只用 E1，第二轮只用 E2 时历史不得携带 E1 的内容。"""
    evidence = [
        {"id": "E1", "kind": "config", "locator": "demo#/a", "key": "A", "value": 314159},
        {"id": "E2", "kind": "config", "locator": "demo#/b", "key": "B", "value": 7},
    ]
    llm = FakeLLM(["值为 314159 [E1]。", "值为 7 [E2]。"])
    service, _store, _llm, _traces = make_service(llm=llm)
    conv = _create(service, evidence=evidence)
    cid = conv["conversation_id"]

    first = asyncio.run(
        service.ask(
            conversation_id=cid,
            user_id="alice",
            question="A 的值是多少？",
            evidence_ids_value=["E1"],
        )
    )
    assert first["status"] == "ok"
    assert "314159" in first["answer"]

    second = asyncio.run(
        service.ask(
            conversation_id=cid,
            user_id="alice",
            question="B 的值是多少？",
            evidence_ids_value=["E2"],
        )
    )
    assert second["status"] == "ok"
    # 最终下发给模型的全部消息（不只是系统证据块）都不能包含已排除证据的值
    messages = llm.calls[1]
    assert [m.type for m in messages] == ["system", "human"]
    for message in messages:
        assert "314159" not in str(message.content)
    assert "7" in str(messages[0].content)
    assert second["evidence"] == [evidence[1]]


def test_empty_evidence_turn_returns_unknown_without_model_call():
    llm = FakeLLM("不会被调用 [E1]")
    service, store, _llm, traces = make_service(llm=llm)
    conv = _create(service, evidence=[])
    result = asyncio.run(
        service.ask(
            conversation_id=conv["conversation_id"],
            user_id="alice",
            question="没有证据怎么回答？",
        )
    )
    assert result["status"] == "unknown"
    assert result["reason"] == "no_selected_evidence"
    assert result["missing_evidence_hint"] is True
    assert result["cited_ids"] == []
    assert result["rejected_ids"] == []
    assert result["citations"] == []
    assert result["evidence"] == []
    assert llm.calls == []
    assert traces[0]["generation"]["status"] == "skipped"
    assert traces[0]["generation"]["reason"] == "no_selected_evidence"
    assert len(store.turns[conv["conversation_id"]]) == 1


def test_model_runtime_failure_returns_503_error_no_success_turn_and_trace():
    llm = FakeLLM(error=RuntimeError("ollama down"))
    service, store, _llm, traces = make_service(llm=llm)
    conv = _create(service)
    with pytest.raises(ModelInvocationError) as exc_info:
        asyncio.run(
            service.ask(
                conversation_id=conv["conversation_id"],
                user_id="alice",
                question="模型挂了怎么办？",
            )
        )
    error = exc_info.value
    assert error.status_code == 503
    assert error.code == "model_invocation_failed"
    assert error.trace_id == "trace-1"
    assert store.turns[conv["conversation_id"]] == []
    payload = traces[0]
    assert payload["status"] == "error"
    assert payload["generation"]["status"] == "error"
    assert payload["generation"]["error"] == "RuntimeError"
    assert payload["answer"] == ""


def test_external_model_and_missing_local_model_rejected():
    service, _store, _llm, _traces = make_service()
    with pytest.raises(ExternalModelBlockedError) as exc_info:
        _create(service, model_id="ext-chat")
    assert exc_info.value.status_code == 403
    assert exc_info.value.code == "external_model_blocked"

    service_no_local, _store2, _llm2, _traces2 = make_service(include_local=False)
    with pytest.raises(NoLocalModelAvailableError):
        _create(service_no_local)


def test_default_route_external_primary_selects_local_fallback_never_external():
    llm = FakeLLM("本地回答 [E1]")
    service, _store, _llm, _traces = make_service(
        llm=llm, external_first=True
    )
    conv = _create(service)
    assert conv["model"]["id"] == "local-chat"
    result = asyncio.run(
        service.ask(
            conversation_id=conv["conversation_id"],
            user_id="alice",
            question="默认路由指向外部时怎么走？",
        )
    )
    assert result["status"] == "ok"
    assert result["model"]["id"] == "local-chat"
    assert len(llm.calls) == 1


def test_get_conversation_returns_recent_turns_and_model_scope():
    service, _store, _llm, _traces = make_service()
    conv = _create(service)
    asyncio.run(
        service.ask(conversation_id=conv["conversation_id"], user_id="alice", question="Q1")
    )
    data = asyncio.run(service.get_conversation(conv["conversation_id"], user_id="alice"))
    assert data["conversation_id"] == conv["conversation_id"]
    assert data["project_id"] == "proj-a"
    assert data["snapshot_id"] == "snap-1"
    assert data["model"] == {"id": "local-chat", "local": True}
    assert len(data["turns"]) == 1
    assert data["turns"][0]["sequence"] == 1


def test_invalid_question_and_scope_validation():
    service, _store, _llm, _traces = make_service()
    with pytest.raises(QuestionValidationError):
        asyncio.run(
            service.ask(conversation_id="conv-1", user_id="alice", question="   ")
        )
    from src.project_assistant.evidence import EvidenceSelectionError as _EvidenceError
    from src.project_assistant.qa_service import InvalidScopeError

    with pytest.raises(InvalidScopeError):
        asyncio.run(
            service.create_conversation(
                user_id="alice",
                project_id="",
                snapshot_id="snap-1",
                evidence=EVIDENCE,
            )
        )
    with pytest.raises(_EvidenceError):
        _create(service, evidence=[{"id": "bad id"}])


def test_persist_project_qa_trace_writes_project_mode_and_three_stages(monkeypatch):
    from src.services.trace_collector import TraceCollector

    captured: Dict[str, Any] = {}

    async def fake_save(self):
        captured["data"] = copy.deepcopy(self.data)

    monkeypatch.setattr(TraceCollector, "save_async", fake_save)
    payload = {
        "user_id": "alice",
        "question": "Q-trace",
        "answer": "A [E1]",
        "status": "ok",
        "accepted": True,
        "action": "answer_with_citations",
        "reason": None,
        "conversation_id": "conv-1",
        "project_id": "proj-a",
        "snapshot_id": "snap-1",
        "evidence_ids": ["E1"],
        "cited_ids": ["E1"],
        "rejected_ids": [],
        "model": {"id": "local-chat", "display_name": "本地聊天", "local": True},
        "generation": {"status": "done", "latency_ms": 123, "model_id": "local-chat"},
        "token_usage": {"prompt_tokens": 12, "completion_tokens": 4, "estimated": False},
    }
    trace_id = asyncio.run(persist_project_qa_trace(payload))
    data = captured["data"]
    assert data["id"] == trace_id
    assert data["primary_mode"] == "project_qa"
    assert data["user_id"] == "alice"
    assert data["session_id"] is None
    assert data["question"] == "Q-trace"
    assert data["final_answer"] == "A [E1]"
    assert data["token_usage"] == {
        "prompt_tokens": 12,
        "completion_tokens": 4,
        "estimated": False,
    }
    assert [stage["name"] for stage in data["stages"]] == [
        "project_evidence_select",
        "project_qa_generate",
        "project_citation_validate",
    ]
    assert data["stages"][0]["detail"]["conversation_id"] == "conv-1"
    assert data["stages"][1]["status"] == "done"
    assert data["stages"][1]["detail"]["model_id"] == "local-chat"
    assert data["stages"][2]["detail"]["cited_ids"] == ["E1"]


# ---------------------------------------------------------------------------
# API 层测试（覆盖认证用户隔离与 HTTP 状态码）
# ---------------------------------------------------------------------------


def _make_client(service):
    app = FastAPI()
    app.include_router(router, prefix="/api")
    holder = {"user": CurrentUser(user_id="alice", is_authenticated=True)}

    async def override_user():
        return holder["user"]

    app.dependency_overrides[get_current_user] = override_user
    app.dependency_overrides[get_project_qa_service] = lambda: service
    return TestClient(app), holder


def test_api_models_conversations_turns_flow_and_t14():
    llm = FakeLLM(
        [
            "默认值为 5 [E1]。",
            "默认值为 5 [E1]；E-404 支持该结论 [E-404]。",
        ]
    )
    service, _store, _llm, _traces = make_service(llm=llm)
    client, _holder = _make_client(service)

    models = client.get("/api/project-assistant/models")
    assert models.status_code == 200
    body = models.json()
    assert body["available"] is True
    assert [m["id"] for m in body["models"]] == ["local-chat"]
    assert body["policy"] == {"local_only": True, "external_fallback_allowed": False}

    created = client.post(
        "/api/project-assistant/conversations",
        json={
            "project_id": "proj-a",
            "snapshot_id": "snap-1",
            "report_id": "run-1",
            "evidence": EVIDENCE,
        },
    )
    assert created.status_code == 201
    conv = created.json()
    assert conv["model"]["id"] == "local-chat"
    assert "unknown_field" not in conv["evidence"][0]

    cid = conv["conversation_id"]
    first = client.post(
        f"/api/project-assistant/conversations/{cid}/turns",
        json={"question": "默认值是多少？"},
    )
    assert first.status_code == 200
    assert first.json()["status"] == "ok"
    assert first.json()["cited_ids"] == ["E1"]
    assert first.json()["trace_id"] == "trace-1"

    second = client.post(
        f"/api/project-assistant/conversations/{cid}/turns",
        json={"question": "缺证据或引用不存在 ID 怎么办？"},
    )
    assert second.status_code == 200
    data = second.json()
    assert data["status"] == "unknown"
    assert data["cited_ids"] == ["E1"]
    assert data["rejected_ids"] == ["E-404"]
    assert data["accept_unsupported_claims"] is False
    assert data["preserve_verifiable_evidence"] is True
    assert data["missing_evidence_hint"] is True
    assert "E-404 支持该结论" not in data["answer"]
    assert [c["locator"] for c in data["citations"]] == [
        "config_snapshot#/values/KB_HYBRID_RERANK_TOP_K"
    ]

    detail = client.get(f"/api/project-assistant/conversations/{cid}")
    assert detail.status_code == 200
    assert [t["sequence"] for t in detail.json()["turns"]] == [1, 2]

    # bob 看不到 alice 的会话
    holder = client.app.dependency_overrides  # noqa: F841
    client_bob, holder_bob = _make_client(service)
    holder_bob["user"] = CurrentUser(user_id="bob", is_authenticated=True)
    assert client_bob.get(f"/api/project-assistant/conversations/{cid}").status_code == 404
    assert (
        client_bob.post(
            f"/api/project-assistant/conversations/{cid}/turns",
            json={"question": "偷看"},
        ).status_code
        == 404
    )


def test_api_error_codes_for_scope_evidence_question_model_and_failure():
    llm = FakeLLM(error=RuntimeError("down"))
    service, _store, _llm, _traces = make_service(llm=llm)
    client, _holder = _make_client(service)
    conv = client.post(
        "/api/project-assistant/conversations",
        json={"project_id": "proj-a", "snapshot_id": "snap-1", "evidence": EVIDENCE},
    ).json()
    cid = conv["conversation_id"]

    mismatch = client.post(
        f"/api/project-assistant/conversations/{cid}/turns",
        json={"question": "Q", "project_id": "proj-b"},
    )
    assert mismatch.status_code == 409
    assert mismatch.json()["detail"]["code"] == "scope_mismatch"

    bad_evidence = client.post(
        f"/api/project-assistant/conversations/{cid}/turns",
        json={"question": "Q", "evidence_ids": ["E404"]},
    )
    assert bad_evidence.status_code == 400
    assert bad_evidence.json()["detail"]["code"] == "invalid_evidence"

    bad_question = client.post(
        f"/api/project-assistant/conversations/{cid}/turns",
        json={"question": "   "},
    )
    assert bad_question.status_code == 400
    assert bad_question.json()["detail"]["code"] == "invalid_question"

    external = client.post(
        "/api/project-assistant/conversations",
        json={
            "project_id": "proj-a",
            "snapshot_id": "snap-1",
            "model_id": "ext-chat",
            "evidence": EVIDENCE,
        },
    )
    assert external.status_code == 403
    assert external.json()["detail"]["code"] == "external_model_blocked"

    failed = client.post(
        f"/api/project-assistant/conversations/{cid}/turns",
        json={"question": "模型挂了"},
    )
    assert failed.status_code == 503
    assert failed.json()["detail"]["code"] == "model_invocation_failed"
    assert failed.json()["detail"]["trace_id"] == "trace-1"

    # 无本地模型时创建含证据会话 503
    no_local_service, _s, _l, _t = make_service(include_local=False)
    client_no_local, _h = _make_client(no_local_service)
    unavailable = client_no_local.post(
        "/api/project-assistant/conversations",
        json={"project_id": "proj-a", "snapshot_id": "snap-1", "evidence": EVIDENCE},
    )
    assert unavailable.status_code == 503
    assert unavailable.json()["detail"]["code"] == "no_local_model"

    # 无本地模型时 GET models 仍 200 且 available=false（报告不受影响）
    models = client_no_local.get("/api/project-assistant/models")
    assert models.status_code == 200
    assert models.json()["available"] is False
    assert models.json()["reason"] == "no_local_model"


def test_api_unknown_conversation_404_and_evidence_validation_400():
    service, _store, _llm, _traces = make_service()
    client, _holder = _make_client(service)
    assert client.get("/api/project-assistant/conversations/missing").status_code == 404
    bad = client.post(
        "/api/project-assistant/conversations",
        json={
            "project_id": "proj-a",
            "snapshot_id": "snap-1",
            "evidence": [{"id": 123}],
        },
    )
    assert bad.status_code == 400
    assert bad.json()["detail"]["code"] == "invalid_evidence"
