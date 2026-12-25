"""模型部署联合唯一约束迁移的重复数据预检（不自动删记录）。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "c9d0e1f2a3b4_add_model_deployment_unique.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("mig_c9d0", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _setup_db():
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TABLE model_deployments ("
                "id TEXT PRIMARY KEY, provider_id TEXT, model_name TEXT)"
            )
        )
        conn.execute(
            sa.text(
                "CREATE TABLE model_routes ("
                "task TEXT, primary_model_id TEXT, fallback_model_ids JSON)"
            )
        )
    return engine


def test_preflight_lists_duplicates_and_route_references_without_deleting():
    mod = _load_migration()
    engine = _setup_db()
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO model_deployments VALUES "
                "('d1','p1','m1'),('d2','p1','m1'),('d3','p1','m2')"
            )
        )
        conn.execute(
            sa.text("INSERT INTO model_routes VALUES (:task, :primary, :fallback)"),
            [
                {"task": "answer", "primary": "d1", "fallback": json.dumps(["d2", "d3"])},
                {"task": "fast", "primary": "d3", "fallback": json.dumps([])},
            ],
        )
    with engine.connect() as conn:
        preflight = mod.preflight_duplicate_deployments(conn)
        before = conn.execute(sa.text("SELECT COUNT(*) FROM model_deployments")).scalar_one()

    assert preflight["duplicates"] == [{"provider_id": "p1", "model_name": "m1", "count": 2}]
    assert sorted(row[0] for row in preflight["duplicate_rows"]) == ["d1", "d2"]
    assert preflight["route_references"] == [
        {
            "task": "answer",
            "references": [
                {"role": "primary", "model_id": "d1"},
                {"role": "fallback", "model_id": "d2"},
            ],
        }
    ]
    assert any("model_name=m1" in issue for issue in preflight["issues"])
    assert any("route answer" in issue for issue in preflight["issues"])
    assert before == 3  # 只读预检，不删任何记录


def test_preflight_clean_db_has_no_issues():
    mod = _load_migration()
    engine = _setup_db()
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO model_deployments VALUES ('d1','p1','m1'),('d2','p1','m2'),('d3','p2','m1')"
            )
        )
        conn.execute(
            sa.text("INSERT INTO model_routes VALUES ('answer','d1',:f)"),
            {"f": json.dumps(["d2"])},
        )
    with engine.connect() as conn:
        preflight = mod.preflight_duplicate_deployments(conn)
    assert preflight == {
        "duplicates": [],
        "duplicate_rows": [],
        "route_references": [],
        "issues": [],
    }


def test_upgrade_aborts_before_ddl_when_duplicates_exist(monkeypatch):
    mod = _load_migration()
    engine = _setup_db()
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO model_deployments VALUES ('d1','p1','m1'),('d2','p1','m1')"))
    created = []
    conn = engine.connect()
    monkeypatch.setattr(
        mod,
        "op",
        SimpleNamespace(
            get_bind=lambda: conn,
            create_unique_constraint=lambda *a, **kw: created.append((a, kw)),
        ),
    )
    with pytest.raises(RuntimeError, match="未删除任何数据") as exc:
        mod.upgrade()
    assert "model_name=m1" in str(exc.value)
    assert created == []

    # 无重复时允许 DDL
    with engine.begin() as c2:
        c2.execute(sa.text("DELETE FROM model_deployments WHERE id='d2'"))
    mod.upgrade()
    assert created and created[0][0][0] == "uq_model_deployments_provider_model"
