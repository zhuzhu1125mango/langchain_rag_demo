"""P1-5 回归：项目追问会话/轮次纳入账号导出与注销清理（隔离 SQLite 测试库）。"""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session

from src.database import Base
import src.models as _models  # noqa: F401 —— 注册全部表元数据
from src.models import ProjectQaConversation, ProjectQaTurn, RequestTrace, User
from src.services import account_service


@compiles(JSONB, "sqlite")
def _compile_jsonb_for_sqlite(type_, compiler, **kw):  # pragma: no cover - 方言适配
    return "JSON"


class _SyncSessionAsyncFacade:
    """把同步 SQLite Session 包装成 account_service 需要的异步接口。"""

    def __init__(self, session: Session):
        self._session = session

    async def execute(self, statement):
        return self._session.execute(statement)

    async def scalar(self, statement):
        return self._session.scalar(statement)

    async def commit(self):
        self._session.commit()

    async def rollback(self):
        self._session.rollback()

    async def refresh(self, instance):
        self._session.refresh(instance)


def _patch_external_cleanup(monkeypatch):
    monkeypatch.setattr(
        "src.services.vector_store.VectorStoreManager.get_instance",
        AsyncMock(return_value=MagicMock()),
    )
    monkeypatch.setattr(
        "src.services.minio_service.MinioService.get_instance",
        AsyncMock(return_value=MagicMock()),
    )
    monkeypatch.setattr(
        "src.services.agent_memory.delete_session_memories", AsyncMock()
    )
    monkeypatch.setattr(
        "src.api.knowledge_base.invalidate_kb_list_cache", AsyncMock()
    )


@pytest.fixture()
def isolated_db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = Session(engine)
    try:
        yield session, _SyncSessionAsyncFacade(session)
    finally:
        session.close()
        engine.dispose()


def _seed_two_users(session: Session):
    user_a = str(uuid.uuid4())
    user_b = str(uuid.uuid4())
    session.add_all(
        [
            User(id=uuid.UUID(user_a), username="alice", password_hash="x"),
            User(id=uuid.UUID(user_b), username="bob", password_hash="x"),
        ]
    )
    session.flush()
    session.add_all(
        [
            ProjectQaConversation(
                id="conv-a",
                user_id=user_a,
                project_id="proj-a",
                snapshot_id="snap-a",
                report_id="report-a",
                evidence=[{"id": "E-A1", "kind": "config", "key": "TOP_K", "value": 3}],
                model_id="local-chat",
            ),
            ProjectQaConversation(
                id="conv-b",
                user_id=user_b,
                project_id="proj-b",
                snapshot_id="snap-b",
                report_id="report-b",
                evidence=[{"id": "E-B1", "kind": "config", "key": "TOP_K", "value": 5}],
                model_id="local-chat",
            ),
            RequestTrace(user_id=user_a, question="alice 的问题", final_answer="alice 的回答"),
            RequestTrace(user_id=user_b, question="bob 的问题", final_answer="bob 的回答"),
            ProjectQaTurn(
                conversation_id="conv-a",
                sequence=1,
                question="alice 的追问",
                evidence_ids=["E-A1"],
                status="ok",
                answer="值为 3 [E-A1]。",
                accepted=True,
                action="answer_with_citations",
                cited_ids=["E-A1"],
                citations=[{"id": "E-A1", "locator": "a#L1"}],
            ),
            ProjectQaTurn(
                conversation_id="conv-b",
                sequence=1,
                question="bob 的追问",
                evidence_ids=["E-B1"],
                status="ok",
                answer="值为 5 [E-B1]。",
                accepted=True,
                action="answer_with_citations",
                cited_ids=["E-B1"],
                citations=[{"id": "E-B1", "locator": "b#L2"}],
            ),
        ]
    )
    session.commit()
    return user_a, user_b


def test_export_includes_project_qa_evidence_and_turns_only_for_owner(isolated_db):
    session, db = isolated_db
    user_a, user_b = _seed_two_users(session)

    exported_a = asyncio.run(account_service.export_user_data(db, user_a))
    assert len(exported_a["project_qa_conversations"]) == 1
    conv_a = exported_a["project_qa_conversations"][0]
    assert conv_a["id"] == "conv-a"
    assert conv_a["evidence"][0]["id"] == "E-A1"
    assert len(conv_a["turns"]) == 1
    assert conv_a["turns"][0]["question"] == "alice 的追问"
    assert conv_a["turns"][0]["answer"] == "值为 3 [E-A1]。"
    assert conv_a["turns"][0]["cited_ids"] == ["E-A1"]
    assert "conv-b" not in str(exported_a["project_qa_conversations"])
    assert "bob 的追问" not in str(exported_a["project_qa_conversations"])

    exported_b = asyncio.run(account_service.export_user_data(db, user_b))
    assert [conv["id"] for conv in exported_b["project_qa_conversations"]] == ["conv-b"]
    assert exported_b["project_qa_conversations"][0]["turns"][0]["answer"] == "值为 5 [E-B1]。"


def test_delete_account_removes_only_target_users_qa_data_traces_and_user(
    isolated_db, monkeypatch
):
    _patch_external_cleanup(monkeypatch)
    session, db = isolated_db
    user_a, user_b = _seed_two_users(session)

    summary = asyncio.run(account_service.delete_user_account(db, user_a))

    assert summary["project_qa_conversations"] == 1
    assert summary["project_qa_turns"] == 1
    assert summary["traces"] == 1
    assert summary["users"] == 1

    # 目标用户的数据全部清空
    assert session.scalars(select(User).where(User.id == uuid.UUID(user_a))).all() == []
    assert (
        session.scalars(select(RequestTrace).where(RequestTrace.user_id == user_a)).all() == []
    )
    assert (
        session.scalars(
            select(ProjectQaConversation).where(ProjectQaConversation.user_id == user_a)
        ).all()
        == []
    )
    assert session.scalars(select(ProjectQaTurn).where(ProjectQaTurn.conversation_id == "conv-a")).all() == []

    # 另一名用户的数据保持不变
    remaining_user = session.scalar(select(User).where(User.id == uuid.UUID(user_b)))
    assert remaining_user is not None and remaining_user.username == "bob"
    remaining_traces = session.scalars(
        select(RequestTrace).where(RequestTrace.user_id == user_b)
    ).all()
    assert [trace.question for trace in remaining_traces] == ["bob 的问题"]
    remaining_convs = session.scalars(
        select(ProjectQaConversation).where(ProjectQaConversation.user_id == user_b)
    ).all()
    assert [conv.id for conv in remaining_convs] == ["conv-b"]
    assert remaining_convs[0].evidence[0]["id"] == "E-B1"
    remaining_turns = session.scalars(
        select(ProjectQaTurn).where(ProjectQaTurn.conversation_id == "conv-b")
    ).all()
    assert len(remaining_turns) == 1
    assert remaining_turns[0].question == "bob 的追问"
    assert remaining_turns[0].answer == "值为 5 [E-B1]。"

    # 已注销用户无法再导出
    with pytest.raises(ValueError, match="用户不存在"):
        asyncio.run(account_service.export_user_data(db, user_a))
