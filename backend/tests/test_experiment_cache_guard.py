"""A0 采集器缓存/实例隔离守卫测试（不触碰任何共享 Redis，不调用真实模型）。

真实一次性 Redis 哨兵保留测试默认跳过，仅在显式设置
`A0_TEST_DISPOSABLE_REDIS=1` 的本机验收环境启动自建临时 Redis 容器执行。
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import run_m3_04b as collector  # noqa: E402
from experiment_cache_guard import (  # noqa: E402
    ExperimentGuardError,
    assert_experiment_backend,
    inspect_trace_cache_and_instance,
)

SCRIPT_TEXT = (Path(__file__).resolve().parents[1] / "scripts" / "run_m3_04b.py").read_text(encoding="utf-8")


class _FakeResp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"http {self.status_code}")


class _FakeSession:
    def __init__(self, resp=None, exc=None):
        self._resp = resp
        self._exc = exc
        self.trust_env = False
        self.calls = []

    def get(self, url, timeout=10.0):
        self.calls.append((url, timeout))
        if self._exc is not None:
            raise self._exc
        return self._resp


def _valid_health():
    return {"status": "healthy", "semantic_cache_enabled": False, "app_instance_id": "exp-inst-001"}


def _valid_trace(instance="exp-inst-001"):
    return {
        "id": "trace-1",
        "final_answer": "答案",
        "stages": [
            {"name": "exact_cache", "status": "done"},
            {"name": "kb_retrieval", "status": "done"},
            {"name": "generate", "status": "done"},
            {
                "name": "runtime_observed",
                "status": "done",
                "detail": {
                    "resolved_model_id": "qwen35-4b",
                    "semantic_cache_enabled": False,
                    "app_instance_id": instance,
                },
            },
        ],
        "retrieval_evidence": {
            "config": {"TOP_K": 3, "SEMANTIC_CACHE_ENABLED": False},
            "retrievals": [{"retrieval_id": "r1", "path": "pipeline_kb", "status": "done"}],
        },
    }


def test_collector_source_has_no_flushdb_or_redis_cli():
    assert "FLUSHDB" not in SCRIPT_TEXT
    assert "redis-cli" not in SCRIPT_TEXT
    assert "flush_dev_redis" not in SCRIPT_TEXT
    assert not hasattr(collector, "flush_dev_redis")


@pytest.mark.parametrize(
    "health,expected_code",
    [
        (_valid_health(), None),
        ({"status": "healthy", "semantic_cache_enabled": False, "app_instance_id": "other"}, "instance_mismatch"),
        ({"status": "healthy", "semantic_cache_enabled": False}, "instance_mismatch"),
        ({"status": "healthy", "semantic_cache_enabled": True, "app_instance_id": "exp-inst-001"}, "semantic_cache_not_disabled"),
        ({"status": "healthy", "app_instance_id": "exp-inst-001"}, "semantic_cache_not_disabled"),
    ],
)
def test_preflight_guard_accepts_only_matching_cache_disabled_instance(health, expected_code):
    session = _FakeSession(resp=_FakeResp(200, health))
    if expected_code is None:
        info = assert_experiment_backend(session, "http://127.0.0.1:18000", "exp-inst-001")
        assert info["semantic_cache_enabled"] is False
        assert info["cache_policy"] == "backend_cache_disabled_no_redis_flush"
    else:
        with pytest.raises(ExperimentGuardError) as ei:
            assert_experiment_backend(session, "http://127.0.0.1:18000", "exp-inst-001")
        assert ei.value.code == expected_code


def test_preflight_guard_rejects_http_error_timeout_and_empty_expected_id():
    with pytest.raises(ExperimentGuardError) as ei:
        assert_experiment_backend(_FakeSession(resp=_FakeResp(503, {})), "http://x", "exp-inst-001")
    assert ei.value.code == "health_http_error"
    with pytest.raises(ExperimentGuardError) as ei:
        assert_experiment_backend(_FakeSession(exc=TimeoutError("timeout")), "http://x", "exp-inst-001")
    assert ei.value.code == "health_unreachable"
    with pytest.raises(ExperimentGuardError) as ei:
        assert_experiment_backend(_FakeSession(resp=_FakeResp(200, _valid_health())), "http://x", "")
    assert ei.value.code == "expected_instance_id_missing"


@pytest.mark.parametrize(
    "mutate,expected_reason",
    [
        (lambda t: t.update(semantic_cache_hit={"score": 0.99}), "semantic_cache_hit_reported"),
        (lambda t: t["retrieval_evidence"]["config"].update(SEMANTIC_CACHE_ENABLED=True), "retrieval_config_cache_not_false"),
        (lambda t: t["retrieval_evidence"]["config"].pop("SEMANTIC_CACHE_ENABLED"), "retrieval_config_cache_not_false"),
        (lambda t: t["stages"][-1]["detail"].update(semantic_cache_enabled=True), "runtime_observed_cache_not_false"),
        (lambda t: t["stages"][-1]["detail"].update(app_instance_id="wrong-instance"), "runtime_observed_instance_mismatch"),
        (lambda t: t.update(stages=[s for s in t["stages"] if s["name"] != "runtime_observed"]), "runtime_observed_missing"),
        (lambda t: t.update(stages=[s for s in t["stages"] if s["name"] != "generate"]), "pipeline_not_executed_short_circuit"),
    ],
)
def test_trace_guard_rejects_cache_hits_disabled_flag_and_instance_mismatch(mutate, expected_reason):
    t = _valid_trace()
    mutate(t)
    reasons = inspect_trace_cache_and_instance(t, "exp-inst-001")
    assert expected_reason in reasons


def test_trace_guard_accepts_clean_trace():
    assert inspect_trace_cache_and_instance(_valid_trace(), "exp-inst-001") == []


def _patch_collector_io(monkeypatch, tmp_path, trace):
    snap = tmp_path / "snapshot.md"
    snap.write_text("# 测试\n正文\n", encoding="utf-8")
    state_file = tmp_path / "state.json"
    state_file.write_text(
        json.dumps({"kb_id": "kb1", "doc_id": "doc1", "snapshot_sha256": "x", "username": "u", "password": "p", "snapshot_path": str(snap), "snapshot_source": "unit-test"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(collector, "STATE_FILE", state_file)
    monkeypatch.setattr(collector, "SNAPSHOT", snap)
    monkeypatch.setattr(collector, "_snapshot_sha", lambda: "x")
    monkeypatch.setattr(collector, "BASE", "http://127.0.0.1:19999")
    monkeypatch.setattr(collector, "_provenance", lambda token, doc_id: {"document_version": 1, "chunks": [{"chunk_index": 0}]})
    monkeypatch.setattr(collector, "reconstruct_markdown_chunks", lambda text: [{"page_content": "正文"}])
    monkeypatch.setattr(collector, "_find_target_chunks", lambda prov, phrase, chunks: [0])
    monkeypatch.setattr(collector.requests, "post", lambda *a, **k: _FakeResp(200, {"access_token": "tok"}))
    monkeypatch.setattr(collector, "_ask", lambda *a, **k: {"session_id": "s1", "answer": "答案", "end_event": {"sources": []}})
    monkeypatch.setattr(collector, "_latest_trace", lambda *a, **k: {"id": "trace-1"})
    monkeypatch.setattr(collector, "_trace_detail", lambda token, tid: trace)
    monkeypatch.setattr(collector, "_analyze_trace", lambda *a, **k: pytest.fail("不应进入分析：样本必须已被守卫拦截"))


def test_collect_rejects_trace_cache_hit_as_invalid_and_aborts(monkeypatch, tmp_path):
    trace = _valid_trace()
    trace["semantic_cache_hit"] = {"score": 0.95}
    _patch_collector_io(monkeypatch, tmp_path, trace)
    monkeypatch.setattr(collector, "assert_experiment_backend", lambda *a, **k: {"semantic_cache_enabled": False, "cache_policy": "backend_cache_disabled_no_redis_flush"})
    args = argparse.Namespace(
        arm=3, rounds=1, only="Q1", tag="guard-test", out_dir=str(tmp_path),
        backend_commit="test", frontend_commit="test", expected_instance_id="exp-inst-001",
    )
    rc = collector._collect(args)
    assert rc == 2
    files = list(tmp_path.glob("m3-04b-topk3-guard-test-*.json"))
    assert len(files) == 1
    saved = json.loads(files[0].read_text(encoding="utf-8"))
    assert saved["calls_completed"] == 0
    assert saved["aborted_by_guard"] is True
    assert saved["calls"][0]["status"] == "guard_rejected"
    assert "semantic_cache_hit_reported" in str(saved["calls"][0]["error"])


def test_collect_preflight_mismatch_makes_zero_model_calls(monkeypatch, tmp_path):
    called = []
    monkeypatch.setattr(collector, "_ask", lambda *a, **k: called.append(1))

    def _fail_preflight(*a, **k):
        raise ExperimentGuardError("instance_mismatch", "wrong backend")

    monkeypatch.setattr(collector, "assert_experiment_backend", _fail_preflight)
    args = argparse.Namespace(arm=3, rounds=1, only="", tag="", out_dir=str(tmp_path), expected_instance_id="exp-inst-001")
    with pytest.raises(SystemExit):
        collector._collect(args)
    assert called == []


@pytest.mark.skipif(
    __import__("os").environ.get("A0_TEST_DISPOSABLE_REDIS") != "1" or not shutil.which("docker"),
    reason="需显式 A0_TEST_DISPOSABLE_REDIS=1 才启动一次性 Redis 验证哨兵键保留",
)
def test_disposable_redis_sentinel_keys_survive_guard_flow():
    name = f"a0-redis-guard-{uuid.uuid4().hex[:8]}"
    image = __import__("os").environ.get("A0_TEST_REDIS_IMAGE", "redis:7.2-alpine")
    subprocess.run(
        ["docker", "run", "-d", "--name", name, "--tmpfs", "/data", "-p", "127.0.0.1::6379", image],
        check=True, capture_output=True, text=True, timeout=60,
    )
    try:
        # 等待就绪
        for _ in range(30):
            ping = subprocess.run(["docker", "exec", name, "redis-cli", "PING"], capture_output=True, text=True)
            if ping.stdout.strip() == "PONG":
                break
            __import__("time").sleep(0.5)
        else:
            pytest.fail("一次性 Redis 未就绪")

        def rcli(*args):
            return subprocess.run(["docker", "exec", name, "redis-cli", *args], check=True, capture_output=True, text=True).stdout.strip()

        rcli("SET", "sentinel:unrelated-task", "keep-123")
        rcli("HSET", "rag:semcache:sentinel-scope", "fieldA", "cached-payload")
        dbsize_before = rcli("DBSIZE")

        # 正常守卫流程（含缓存命中样本被拒绝场景）：全程不连接该 Redis
        assert inspect_trace_cache_and_instance(_valid_trace(), "exp-inst-001") == []
        bad = _valid_trace()
        bad["semantic_cache_hit"] = {"score": 1.0}
        assert inspect_trace_cache_and_instance(bad, "exp-inst-001") != []

        assert rcli("DBSIZE") == dbsize_before
        assert rcli("GET", "sentinel:unrelated-task") == "keep-123"
        assert rcli("HGET", "rag:semcache:sentinel-scope", "fieldA") == "cached-payload"
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=30)
