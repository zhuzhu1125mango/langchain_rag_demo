"""M2-04 项目追问会话/轮次表迁移静态校验（离线，不连接数据库）。"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any, Dict, List

import pytest

from src.models import ProjectQaConversation, ProjectQaTurn
from src.database import Base

BACKEND_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = (
    BACKEND_ROOT
    / "alembic"
    / "versions"
    / "d1f2a3b4c5e6_add_project_qa_tables.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location(
        "project_qa_migration", MIGRATION_PATH
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_orm_tables_registered_with_expected_columns_and_constraints():
    assert ProjectQaConversation.__tablename__ == "project_qa_conversations"
    assert ProjectQaTurn.__tablename__ == "project_qa_turns"
    assert "project_qa_conversations" in Base.metadata.tables
    assert "project_qa_turns" in Base.metadata.tables

    conv_cols = set(ProjectQaConversation.__table__.columns.keys())
    assert {
        "id",
        "user_id",
        "project_id",
        "snapshot_id",
        "report_id",
        "evidence",
        "model_id",
        "created_at",
        "updated_at",
    } <= conv_cols

    turn_cols = set(ProjectQaTurn.__table__.columns.keys())
    assert {
        "id",
        "conversation_id",
        "sequence",
        "question",
        "evidence_ids",
        "status",
        "answer",
        "accepted",
        "action",
        "cited_ids",
        "rejected_ids",
        "citations",
        "missing_evidence_hint",
        "model_id",
        "trace_id",
        "reason",
        "created_at",
    } <= turn_cols

    turn_table = ProjectQaTurn.__table__
    unique_names = {c.name for c in turn_table.constraints}
    assert "uq_project_qa_turns_conversation_sequence" in unique_names
    fks = list(turn_table.foreign_keys)
    assert len(fks) == 1
    assert fks[0].target_fullname == "project_qa_conversations.id"
    assert fks[0].ondelete == "CASCADE"

    conv_indexes = {idx.name for idx in ProjectQaConversation.__table__.indexes}
    assert "ix_project_qa_conversations_scope" in conv_indexes
    turn_indexes = {idx.name for idx in turn_table.indexes}
    assert "ix_project_qa_turns_conversation_id" in turn_indexes


def test_migration_revision_chain_and_upgrade_downgrade_calls(monkeypatch):
    module = _load_migration()
    assert module.revision == "d1f2a3b4c5e6"
    assert module.down_revision == "c9d0e1f2a3b4"

    calls: List[Any] = []

    class FakeOp:
        @staticmethod
        def create_table(name, *columns, **kwargs):
            calls.append(("create_table", name, [getattr(c, "name", None) for c in columns], kwargs))

        @staticmethod
        def create_index(name, table, columns, **kwargs):
            calls.append(("create_index", name, table, columns))

        @staticmethod
        def drop_index(name, table_name=None, **kwargs):
            calls.append(("drop_index", name, table_name))

        @staticmethod
        def drop_table(name):
            calls.append(("drop_table", name))

    monkeypatch.setattr(module, "op", FakeOp)
    module.upgrade()
    table_names = [call[1] for call in calls if call[0] == "create_table"]
    assert table_names == ["project_qa_conversations", "project_qa_turns"]
    index_names = [call[1] for call in calls if call[0] == "create_index"]
    assert "ix_project_qa_conversations_scope" in index_names
    assert "ix_project_qa_conversations_user_id" in index_names
    assert "ix_project_qa_turns_conversation_id" in index_names

    calls.clear()
    module.downgrade()
    dropped = [call[1] for call in calls if call[0] == "drop_table"]
    assert dropped == ["project_qa_turns", "project_qa_conversations"]
    dropped_indexes = [call[1] for call in calls if call[0] == "drop_index"]
    assert "ix_project_qa_turns_conversation_id" in dropped_indexes
    assert "ix_project_qa_conversations_scope" in dropped_indexes


def test_migration_head_is_new_revision():
    versions = BACKEND_ROOT / "alembic" / "versions"
    revisions: Dict[str, str] = {}
    for path in versions.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        rev = None
        down = None
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("revision:") or stripped.startswith("revision ="):
                rev = stripped.split("=", 1)[1].strip().strip('"\'')
            if stripped.startswith("down_revision"):
                down = stripped.split("=", 1)[1].strip().strip('"\'')
        if rev:
            revisions[rev] = down or ""
    children = {down for down in revisions.values() if down}
    heads = [rev for rev in revisions if rev not in children]
    # 迁移串联：AC-01b（a1b2c3d4e5f6）→ P2a-02 A2 记忆确认（a8e0519d48ef）→
    # B2a/P3a 写作持久化（b2a1c2d3e4f5）→ round2 整改（b2a2c3d4e5f6）→
    # B2b-01 生成批次生命周期（b3b01c2d3e4f，当前唯一 head）。
    assert heads == ["b3b01c2d3e4f"]
    assert revisions["a1b2c3d4e5f6"] == "e4f5a6b7c8d9"
    assert revisions["a8e0519d48ef"] == "a1b2c3d4e5f6"
    assert revisions["b2a1c2d3e4f5"] == "a8e0519d48ef"
    assert revisions["b2a2c3d4e5f6"] == "b2a1c2d3e4f5"
    assert revisions["b3b01c2d3e4f"] == "b2a2c3d4e5f6"
    assert revisions["e4f5a6b7c8d9"] == "d3e4f5a6b7c8"
    assert revisions["d3e4f5a6b7c8"] == "c2d3e4f5a6b7"
    assert revisions["c2d3e4f5a6b7"] == "b1c2d3e4f5a6"
    assert revisions["a9b8c7d6e5f4"] == "f3a4b5c6d7e8"
    assert revisions["f3a4b5c6d7e8"] == "e2f3a4b5c6d7"
    assert revisions["e2f3a4b5c6d7"] == "d1f2a3b4c5e6"
    assert revisions["d1f2a3b4c5e6"] == "c9d0e1f2a3b4"
