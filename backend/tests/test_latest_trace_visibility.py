"""采集器 _latest_trace 仅对 Trace 查询做可见性轮询、绝不重发模型请求的单测。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_m3_04b  # noqa: E402


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def test_latest_trace_waits_for_persisted_trace_without_reasking_model(monkeypatch):
    calls = []

    def fake_get(url, headers=None, params=None, timeout=None):
        calls.append((url, params))
        if len(calls) < 3:
            return _Resp({"items": []})
        return _Resp({"items": [{"id": "t-1", "question": "测试问题"}]})

    monkeypatch.setattr(run_m3_04b.requests, "get", fake_get)
    monkeypatch.setattr("time.sleep", lambda s: None)
    got = run_m3_04b._latest_trace("tok", "sess-1", "测试问题", visibility_timeout_s=5.0)
    assert got == {"id": "t-1", "question": "测试问题"}
    assert len(calls) == 3
    # 所有请求都只访问 /api/traces/ 查询接口（GET），没有任何 /api/chat 调用
    assert all(u.endswith("/api/traces/") for u, _ in calls)
    assert all(p.get("session_id") == "sess-1" for _, p in calls)


def test_latest_trace_timeout_returns_none_and_stops():
    monkeypatch_calls = []

    def fake_get(*args, **kwargs):
        monkeypatch_calls.append(1)
        return _Resp({"items": []})

    orig_get = run_m3_04b.requests.get
    run_m3_04b.requests.get = fake_get
    try:
        got = run_m3_04b._latest_trace("tok", "sess-2", "不存在的问题", visibility_timeout_s=0.0)
    finally:
        run_m3_04b.requests.get = orig_get
    assert got is None
    assert len(monkeypatch_calls) == 1
