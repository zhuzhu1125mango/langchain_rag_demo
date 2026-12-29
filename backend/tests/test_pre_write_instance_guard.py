"""A0a：--bootstrap 与 _collect 在产生任何业务写入前统一核验实验实例与缓存关闭。"""

import argparse
import sys

import pytest

from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import run_m3_04b as collector  # noqa: E402
from experiment_cache_guard import assert_experiment_backend  # noqa: F401,E402


class _FakeResp:
    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self._body = body if body is not None else {}

    def json(self):
        return self._body


BAD_HEALTH_BODIES = [
    {"status": "healthy", "app_instance_id": "other-instance", "semantic_cache_enabled": False},
    {"status": "healthy", "semantic_cache_enabled": False},  # 缺 app_instance_id
    {"status": "healthy", "app_instance_id": "exp-inst-1", "semantic_cache_enabled": True},
    {"status": "healthy", "app_instance_id": "exp-inst-1"},  # 缺 semantic_cache_enabled
]


@pytest.mark.parametrize("bad_body", BAD_HEALTH_BODIES)
def test_bootstrap_bad_health_zero_business_writes(monkeypatch, tmp_path, bad_body):
    state_file = tmp_path / "state.json"
    monkeypatch.setattr(collector, "STATE_FILE", state_file)
    monkeypatch.setattr(collector, "BASE", "http://127.0.0.1:18011")

    real_session_get = lambda self, url, **kw: _FakeResp(200, bad_body)  # noqa: E731
    monkeypatch.setattr(collector.requests.Session, "get", real_session_get)

    writes = []
    monkeypatch.setattr(collector.requests, "post", lambda *a, **k: writes.append(("post", a, k)) or pytest.fail("禁止业务写入"))
    monkeypatch.setattr(collector.requests, "delete", lambda *a, **k: writes.append(("delete", a, k)) or pytest.fail("禁止删除"))
    monkeypatch.setattr(collector, "_register_or_login", lambda: pytest.fail("禁止进入注册/登录"))

    with pytest.raises(SystemExit):
        collector._bootstrap(expected_instance_id="exp-inst-1")
    assert writes == []
    assert not state_file.exists()


def test_bootstrap_missing_instance_id_zero_writes(monkeypatch, tmp_path):
    state_file = tmp_path / "state.json"
    monkeypatch.setattr(collector, "STATE_FILE", state_file)
    monkeypatch.setattr(collector, "assert_experiment_backend", lambda *a, **k: pytest.fail("空实例号不应发起 health 请求"))
    monkeypatch.setattr(collector.requests, "post", lambda *a, **k: pytest.fail("禁止业务写入"))
    for empty in ("", "   ", None):
        with pytest.raises(SystemExit):
            collector._bootstrap(expected_instance_id=empty)  # type: ignore[arg-type]
    assert not state_file.exists()


def test_cli_bootstrap_and_collect_require_instance_id_before_any_write(monkeypatch, tmp_path):
    state_file = tmp_path / "state.json"
    monkeypatch.setattr(collector, "STATE_FILE", state_file)
    monkeypatch.setattr(collector, "ROOT", tmp_path)
    monkeypatch.setattr(collector.requests, "post", lambda *a, **k: pytest.fail("禁止业务写入"))
    monkeypatch.setattr(collector.requests, "delete", lambda *a, **k: pytest.fail("禁止删除"))

    monkeypatch.setattr(sys, "argv", ["run_m3_04b.py", "--bootstrap", "--base-url", "http://127.0.0.1:18011"])
    with pytest.raises(SystemExit):
        collector.main()

    # --bootstrap 搭配错误实例 health 时同样零写入
    monkeypatch.setattr(
        collector.requests.Session, "get",
        lambda self, url, **kw: _FakeResp(200, {"app_instance_id": "other", "semantic_cache_enabled": False}),
    )
    monkeypatch.setattr(sys, "argv", [
        "run_m3_04b.py", "--bootstrap", "--base-url", "http://127.0.0.1:18011",
        "--expected-instance-id", "exp-inst-1", "--root", str(tmp_path),
    ])
    with pytest.raises(SystemExit):
        collector.main()
    assert not state_file.exists()


def test_collect_preflight_failure_creates_no_out_dir_and_no_login(monkeypatch, tmp_path):
    out_dir = tmp_path / "not-created"
    monkeypatch.setattr(collector, "BASE", "http://127.0.0.1:18011")
    monkeypatch.setattr(
        collector.requests.Session, "get",
        lambda self, url, **kw: _FakeResp(200, {"app_instance_id": "exp-inst-1", "semantic_cache_enabled": True}),
    )
    monkeypatch.setattr(collector.requests, "post", lambda *a, **k: pytest.fail("禁止登录或提问"))
    args = argparse.Namespace(
        arm=3, rounds=1, only="", tag="a0a", out_dir=str(out_dir), expected_instance_id="exp-inst-1",
    )
    with pytest.raises(SystemExit):
        collector._collect(args)
    assert not out_dir.exists()


def test_bootstrap_guard_pass_then_proceeds_and_records_preflight(monkeypatch, tmp_path):
    snap = tmp_path / "snapshot" / "personal-agent-roadmap.md"
    snap.parent.mkdir(parents=True)
    snap.write_text("# 快照\n正文\n", encoding="utf-8")
    monkeypatch.setattr(collector, "SNAPSHOT", snap)
    monkeypatch.setattr(collector, "ROOT", tmp_path)
    monkeypatch.setattr(collector, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(collector, "_snapshot_sha", lambda: collector.SNAPSHOT_SHA_EXPECTED)
    monkeypatch.setattr(collector, "assert_experiment_backend", lambda *a, **k: {"app_instance_id": "exp-inst-1", "semantic_cache_enabled": False, "cache_policy": "backend_cache_disabled_no_redis_flush"})
    monkeypatch.setattr(collector, "_register_or_login", lambda: {"access_token": "tok", "user_id": "u1"})
    monkeypatch.setattr(collector, "_create_kb", lambda token: {"id": "kb-1"})
    monkeypatch.setattr(collector, "_find_document", lambda token, kb_id: None)
    monkeypatch.setattr(collector, "_wait_document", lambda token, doc_id, timeout_s=300: {"id": doc_id, "status": "completed"})
    monkeypatch.setattr(collector, "_provenance", lambda token, doc_id: {"document_version": 1, "chunks": []})
    monkeypatch.setattr(collector, "_find_target_chunks", lambda prov, phrase, chunks=None: [0])

    class _UploadResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"id": "doc-new"}

    posted = []
    monkeypatch.setattr(collector.requests, "post", lambda url, **kw: posted.append(url) or _UploadResp())
    rc = collector._bootstrap(expected_instance_id="exp-inst-1")
    assert rc == 0
    assert len(posted) == 1  # 只有文档上传 POST
    saved = __import__("json").loads(collector.STATE_FILE.read_text(encoding="utf-8"))
    assert saved["expected_instance_id"] == "exp-inst-1"
    assert saved["experiment_preflight"]["app_instance_id"] == "exp-inst-1"
