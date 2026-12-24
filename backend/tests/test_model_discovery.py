"""模型发现与批量注册专项测试。

覆盖审计指出的四个风险：
- 批量注册必须是**单事务**：任一模型校验/写入失败不能留下半截记录；
- 并发注册必须**幂等**：DB 联合唯一约束 + IntegrityError 回滚重查，冲突项跳过；
- 能力推断不能只按宽泛子串（`embed` / `bge` / `rerank`）误判；
- 发现结果正确比对已注册 `(provider_id, model_name)`，单个 Provider 失败不影响其余。
"""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import IntegrityError

from src.models.model_registry import ModelDeployment
from src.services.model_config_service import (
    ModelConfigConflict,
    ModelConfigError,
    ModelConfigNotFound,
    _infer_discovered_capabilities,
    discover_models,
    register_discovered_models,
)


class _FakeDB:
    """最小 AsyncSession 桩：记录 commit/rollback 次数与事务内写入。"""

    def __init__(self, providers, existing_ids=None, commit_errors=None):
        self.providers = {p.id: p for p in providers}
        self._scalar_results = list(existing_ids or [])
        self._commit_errors = list(commit_errors or [])
        self.pending = []
        self.committed = []
        self.commits = 0
        self.rollbacks = 0

    async def get(self, model, pk):
        if model is not None and getattr(model, "__name__", "") == "ModelProvider":
            return self.providers.get(pk)
        return None

    async def scalar(self, stmt):
        return self._scalar_results.pop(0) if self._scalar_results else None

    def add(self, obj):
        self.pending.append(obj)

    async def commit(self):
        self.commits += 1
        if self._commit_errors:
            err = self._commit_errors.pop(0)
            if err is not None:
                raise err
        for obj in self.pending:
            if not getattr(obj, "id", None):
                obj.id = str(uuid.uuid4())
        self.committed.extend(self.pending)
        self.pending = []

    async def rollback(self):
        self.rollbacks += 1
        self.pending = []


def _provider(pid="p1", name="lm-studio"):
    return SimpleNamespace(id=pid, name=name, provider_type="openai_compatible")


def _integrity_error():
    return IntegrityError("INSERT INTO model_deployments", {}, Exception("duplicate key"))


class TestCapabilityInference:
    def test_chat_default(self):
        assert _infer_discovered_capabilities("qwen3.5-4b") == ["chat", "stream"]

    def test_embedding_models(self):
        for name in ("text-embedding-bge-m3", "bge-m3", "nomic-embed-text", "multilingual-e5-large"):
            assert _infer_discovered_capabilities(name) == ["embedding"], name

    def test_rerank_takes_priority_over_bge_embedding(self):
        for name in ("bge-reranker-v2-m3", "jina-reranker-v2", "qwen3-reranker-4b"):
            assert _infer_discovered_capabilities(name) == ["rerank"], name

    def test_embedded_chat_name_not_misclassified_as_embedding(self):
        # 宽泛子串 `"embed" in name` 会把普通聊天模型误判成 embedding
        assert _infer_discovered_capabilities("embedded-chat-7b") == ["chat", "stream"]


class TestRegisterDiscoveredModels:
    async def test_creates_all_models_in_single_transaction(self):
        db = _FakeDB([_provider()], existing_ids=[None, None])

        result = await register_discovered_models(
            db,
            [
                {"provider_id": "p1", "model_name": "qwen3.5-4b"},
                {"provider_id": "p1", "model_name": "text-embedding-bge-m3"},
            ],
        )

        assert result["created_count"] == 2
        assert result["skipped"] == []
        assert db.commits == 1, "多条模型必须同一事务一次提交"
        assert db.rollbacks == 0
        by_name = {m["model_name"]: m for m in result["created"]}
        assert by_name["qwen3.5-4b"]["capabilities"] == ["chat", "stream"]
        assert by_name["text-embedding-bge-m3"]["capabilities"] == ["embedding"]
        assert all(m["user_selectable"] is False for m in result["created"])
        assert all(m["enabled"] is True for m in result["created"])

    async def test_existing_models_are_skipped_without_overwrite(self):
        db = _FakeDB([_provider()], existing_ids=["existing-id", None])

        result = await register_discovered_models(
            db,
            [
                {"provider_id": "p1", "model_name": "already"},
                {"provider_id": "p1", "model_name": "new-one"},
            ],
        )

        assert result["created_count"] == 1
        assert result["skipped"] == ["already"]
        assert [m["model_name"] for m in result["created"]] == ["new-one"]
        assert db.commits == 1

    async def test_all_existing_skips_without_commit(self):
        db = _FakeDB([_provider()], existing_ids=["id-1"])

        result = await register_discovered_models(
            db, [{"provider_id": "p1", "model_name": "already"}]
        )

        assert result == {"created": [], "created_count": 0, "skipped": ["already"]}
        assert db.commits == 0

    async def test_missing_provider_fails_before_any_write(self):
        db = _FakeDB([])

        with pytest.raises(ModelConfigNotFound):
            await register_discovered_models(
                db,
                [
                    {"provider_id": "p1", "model_name": "ok"},
                    {"provider_id": "missing", "model_name": "bad"},
                ],
            )

        assert db.pending == []
        assert db.commits == 0, "校验失败整体不落库（不能前几条已提交）"

    async def test_blank_fields_rejected(self):
        db = _FakeDB([_provider()])
        with pytest.raises(ModelConfigError):
            await register_discovered_models(db, [{"provider_id": "p1", "model_name": "  "}])
        assert db.commits == 0

    async def test_duplicate_input_deduped(self):
        db = _FakeDB([_provider()], existing_ids=[None])

        result = await register_discovered_models(
            db,
            [
                {"provider_id": "p1", "model_name": "dup"},
                {"provider_id": "p1", "model_name": "dup"},
            ],
        )

        assert result["created_count"] == 1
        assert db.commits == 1

    async def test_concurrent_insert_conflict_rolls_back_then_skips_winner(self):
        """并发双写：首次 commit 撞唯一约束 → 回滚重查 → 对方写入项计入 skipped。"""
        db = _FakeDB(
            [_provider()],
            existing_ids=[None, None, "winner-id", None],
            commit_errors=[_integrity_error(), None],
        )

        result = await register_discovered_models(
            db,
            [
                {"provider_id": "p1", "model_name": "raced"},
                {"provider_id": "p1", "model_name": "fresh"},
            ],
        )

        assert db.rollbacks == 1, "IntegrityError 必须先整体回滚"
        assert db.commits == 2
        assert result["skipped"] == ["raced"]
        assert [m["model_name"] for m in result["created"]] == ["fresh"]

    async def test_persistent_conflict_raises_conflict_with_full_rollback(self):
        db = _FakeDB(
            [_provider()],
            existing_ids=[None, None],
            commit_errors=[_integrity_error(), _integrity_error()],
        )

        with pytest.raises(ModelConfigConflict):
            await register_discovered_models(
                db, [{"provider_id": "p1", "model_name": "stuck"}]
            )

        assert db.rollbacks == 2
        assert db.committed == []

    def test_model_table_has_provider_model_unique_constraint(self):
        constraints = {
            c.name: c for c in ModelDeployment.__table__.constraints if c.name
        }
        uq = constraints.get("uq_model_deployments_provider_model")
        assert uq is not None
        assert {col.name for col in uq.columns} == {"provider_id", "model_name"}


class _Result:
    def __init__(self, items):
        self._items = items

    def scalars(self):
        return self

    def all(self):
        return self._items


class _DiscoverDB:
    def __init__(self, providers, deployments):
        self._groups = [[_Result(providers), _Result(deployments)]]

    async def execute(self, stmt):
        return self._groups[0].pop(0)


class TestDiscoverModels:
    async def test_compares_registered_pairs_and_isolates_failed_provider(self, monkeypatch):
        p1 = _provider("p1", "lm-studio")
        p2 = _provider("p2", "ollama")
        deployments = [
            SimpleNamespace(provider_id="p1", model_name="qwen3.5-4b"),
        ]
        db = _DiscoverDB([p1, p2], deployments)

        async def fake_test_provider(provider, timeout=12.0):
            if provider.id == "p1":
                return {"ok": True, "models": ["qwen3.5-4b", "qwen3.5-9b", "qwen3.5-9b"]}
            return {"ok": False, "models": [], "error": "connection refused"}

        monkeypatch.setattr(
            "src.services.model_config_service.test_provider", fake_test_provider
        )
        monkeypatch.setattr(
            "src.services.model_config_service._provider_config", lambda provider, **kw: provider
        )

        report = await discover_models(db)

        assert [u["model_name"] for u in report["unregistered"]] == ["qwen3.5-9b"]
        assert report["unregistered"][0]["provider_id"] == "p1"
        p1_row, p2_row = report["providers"]
        assert p1_row["ok"] is True
        assert p1_row["models"] == ["qwen3.5-4b", "qwen3.5-9b"]  # 去重排序
        assert p1_row["unregistered"] == ["qwen3.5-9b"]
        assert p2_row["ok"] is False
        assert p2_row["error"] == "connection refused"
