"""P1-01 个人随笔表迁移静态校验（离线；真实 PostgreSQL 迁移回退另见交接验证）。"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any, List

from src.database import Base
from src.models import (
    PersonalNote,
    PersonalNoteIdempotency,
    PersonalNoteRevision,
    PersonalTag,
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = (
    BACKEND_ROOT
    / "alembic"
    / "versions"
    / "a9b8c7d6e5f4_add_personal_notes.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location(
        "personal_notes_migration", MIGRATION_PATH
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_orm_tables_columns_constraints_and_indexes():
    assert {
        "personal_notes",
        "personal_note_revisions",
        "personal_tags",
        "personal_note_idempotency",
    } <= set(Base.metadata.tables)

    assert PersonalNote.__tablename__ == "personal_notes"
    note_cols = set(PersonalNote.__table__.columns.keys())
    assert {
        "id",
        "user_id",
        "space_key",
        "current_revision",
        "current_event_time",
        "current_timezone",
        "created_at",
        "updated_at",
        "deleted_at",
        "purged_at",
        "delete_state",
        "cleanup_attempts",
        "cleanup_last_attempt_at",
        "cleanup_last_error",
        "create_request_id",
    } <= note_cols
    note_constraints = {c.name for c in PersonalNote.__table__.constraints}
    assert "ck_personal_notes_space_personal" in note_constraints
    assert "ck_personal_notes_delete_state" in note_constraints
    note_indexes = {idx.name for idx in PersonalNote.__table__.indexes}
    assert "ix_personal_notes_user_id" in note_indexes
    assert "ix_personal_notes_user_state_time" in note_indexes
    assert "ix_personal_notes_user_space" in note_indexes

    rev_cols = set(PersonalNoteRevision.__table__.columns.keys())
    assert {
        "id",
        "note_id",
        "user_id",
        "version",
        "parent_version",
        "title",
        "body",
        "event_time",
        "timezone",
        "tags",
        "source",
        "client_request_id",
        "created_at",
    } <= rev_cols
    rev_constraints = {c.name for c in PersonalNoteRevision.__table__.constraints}
    assert "uq_personal_note_revisions_note_version" in rev_constraints
    rev_fks = list(PersonalNoteRevision.__table__.foreign_keys)
    assert len(rev_fks) == 1
    assert rev_fks[0].target_fullname == "personal_notes.id"
    assert rev_fks[0].ondelete == "CASCADE"

    tag_cols = set(PersonalTag.__table__.columns.keys())
    assert {
        "id",
        "user_id",
        "tag_normalized",
        "note_id",
        "revision_version",
        "created_at",
    } <= tag_cols
    tag_constraints = {c.name for c in PersonalTag.__table__.constraints}
    assert "uq_personal_tags_user_tag_note" in tag_constraints
    tag_fks = list(PersonalTag.__table__.foreign_keys)
    assert len(tag_fks) == 1 and tag_fks[0].target_fullname == "personal_notes.id"

    idem_cols = set(PersonalNoteIdempotency.__table__.columns.keys())
    assert {
        "id",
        "user_id",
        "client_request_id",
        "operation",
        "target_id",
        "request_digest",
        "status_code",
        "note_id",
        "revision_version",
        "error_code",
        "created_at",
    } <= idem_cols
    assert "response_body" not in idem_cols
    idem_constraints = {c.name for c in PersonalNoteIdempotency.__table__.constraints}
    assert "uq_personal_note_idempotency_user_request" in idem_constraints
    idem_indexes = {idx.name for idx in PersonalNoteIdempotency.__table__.indexes}
    assert "ix_personal_note_idempotency_user" in idem_indexes


def test_migration_revision_chain_and_upgrade_downgrade_calls(monkeypatch):
    module = _load_migration()
    assert module.revision == "a9b8c7d6e5f4"
    assert module.down_revision == "f3a4b5c6d7e8"

    calls: List[Any] = []

    class FakeOp:
        @staticmethod
        def create_table(name, *columns, **kwargs):
            calls.append(("create_table", name, kwargs))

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
    assert table_names == [
        "personal_notes",
        "personal_note_revisions",
        "personal_tags",
        "personal_note_idempotency",
    ]
    index_names = [call[1] for call in calls if call[0] == "create_index"]
    assert "ix_personal_notes_user_state_time" in index_names
    assert "ix_personal_note_revisions_user_note" in index_names
    assert "ix_personal_tags_user_tag" in index_names
    assert "ix_personal_note_idempotency_user" in index_names

    calls.clear()
    module.downgrade()
    dropped = [call[1] for call in calls if call[0] == "drop_table"]
    assert dropped == [
        "personal_note_idempotency",
        "personal_tags",
        "personal_note_revisions",
        "personal_notes",
    ]
    dropped_indexes = [call[1] for call in calls if call[0] == "drop_index"]
    assert "ix_personal_notes_user_state_time" in dropped_indexes
    assert "ix_personal_note_revisions_user_note" in dropped_indexes
    assert "ix_personal_tags_user_tag" in dropped_indexes
    assert "ix_personal_note_idempotency_user" in dropped_indexes
