"""Deterministic counterexamples for M3 collector reliability and isolation.

No network, Docker daemon, database, model, Redis or real evidence directory is
touched.  All tests use pytest tmp_path and injected senders/lookups.
"""
from __future__ import annotations

import errno
import copy
import inspect
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Dict, Mapping

import pytest

from scripts.m3_experiment_isolation_guard import (
    IsolationError,
    validate_isolation_snapshot,
    validate_live_isolation,
    validate_request_target_binding,
)
from scripts.m3_guarded_collection import (
    execute_guarded_attempt,
    execute_live_guarded_attempt,
)
from scripts.m3_validation_collection_guard import (
    AlreadyAttemptedError,
    CollectorGuardError,
    CollectorJournal,
    EvidenceIntegrityError,
    FileStore,
    JournalIdentityError,
    StoragePreflightError,
    commit_recovery,
    execute_single_attempt,
    load_execution_plan,
    plan_entry_sha256,
    reconcile_recovery,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PREREG = REPO_ROOT / "backend" / "tests" / "fixtures" / "m3_independent_validation_prereg_v1.json"


def _plan(n: int = 3) -> list[Dict[str, Any]]:
    return [
        {
            "sequence": i,
            "pair_id": f"r1-Q{i}",
            "question_id": f"Q{i}",
            "arm_top_k": 3 if i % 2 else 6,
            "round": 1,
        }
        for i in range(1, n + 1)
    ]


class FaultyStore(FileStore):
    """Inject deterministic ENOSPC on selected atomic writes."""

    def __init__(self, fail_predicate=None):
        self.fail_predicate = fail_predicate or (lambda _p: False)

    def write_json_atomic(self, path: Path, obj: Any) -> None:
        if self.fail_predicate(path):
            raise OSError(errno.ENOSPC, "No space left on device")
        super().write_json_atomic(path, obj)


def _journal(tmp_path: Path, plan=None, **kwargs) -> CollectorJournal:
    counter = {"n": 0}

    def attempt_id():
        counter["n"] += 1
        return f"att-test-{counter['n']:03d}"

    defaults = dict(
        free_bytes_fn=lambda _p: 10**12,
        clock=lambda: "2026-12-29T12:00:00+00:00",
        attempt_id_factory=attempt_id,
    )
    defaults.update(kwargs)
    return CollectorJournal(
        tmp_path / "batch",
        plan or _plan(),
        **defaults,
    )


def _run_ok(journal: CollectorJournal, seq: int, trace_id: str = "trace-1"):
    return execute_single_attempt(
        journal,
        seq,
        {"question_id": f"Q{seq}"},
        send_request_fn=lambda req: {"answer": "ok", "trace_id": trace_id},
        trace_fetch_fn=lambda resp: {"trace_id": resp["trace_id"], "answer": resp["answer"]},
    )


def test_frozen_prereg_still_has_exact_60_step_plan():
    plan = load_execution_plan(PREREG)
    assert len(plan) == 60
    assert [p["sequence"] for p in plan] == list(range(1, 61))
    assert plan[0] == {
        "sequence": 1,
        "pair_id": "r1-PP-1",
        "question_id": "PP-1",
        "arm_top_k": 3,
        "round": 1,
    }
    assert plan[-1]["round"] == 3 and plan[-1]["sequence"] == 60


def test_storage_preflight_blocks_before_any_send(tmp_path):
    calls = []
    journal = CollectorJournal(
        tmp_path / "batch",
        _plan(),
        min_free_bytes=1000,
        reserved_response_bytes=500,
        free_bytes_fn=lambda _p: 1499,
        attempt_id_factory=lambda: "att-1",
    )
    outcome = execute_single_attempt(
        journal,
        1,
        {"question_id": "Q1"},
        send_request_fn=lambda req: calls.append(req) or {"answer": "ok"},
        trace_fetch_fn=lambda resp: {"trace_id": "t1"},
    )
    assert outcome["status"] == "blocked_storage"
    assert outcome["attempted"] is False
    assert calls == []
    assert not journal.journal_path(1).exists()
    with pytest.raises(StoragePreflightError):
        journal.check_storage_preflight()


def test_attempt_identity_is_durable_before_send(tmp_path):
    journal = _journal(tmp_path)
    observed = {}

    def send(req):
        record = journal.read_attempt(1)
        observed["status"] = record["status"]
        observed["attempt_id"] = record["attempt_id"]
        observed["plan_sha"] = record["plan_identity_sha256"]
        return {"answer": "ok", "trace_id": "trace-1"}

    outcome = execute_single_attempt(
        journal,
        1,
        {"question_id": "Q1"},
        send_request_fn=send,
        trace_fetch_fn=lambda resp: {"trace_id": resp["trace_id"]},
    )
    assert outcome["status"] == "completed"
    assert observed["status"] == "requesting"
    assert observed["attempt_id"] == outcome["attempt_id"]
    assert observed["plan_sha"] == plan_entry_sha256(_plan()[0])
    assert journal.read_attempt(1)["status"] == "completed"


def test_disk_full_after_response_is_failed_non_reviewable_and_never_resent(tmp_path):
    plan = _plan(3)
    journal = _journal(tmp_path, plan, store=FaultyStore(lambda p: p.name == "seq-02.json" and "traces" in p.parts))
    assert _run_ok(journal, 1, "trace-1")["status"] == "completed"
    calls = {"n": 0}

    def send(_req):
        calls["n"] += 1
        return {"answer": "should be lost", "trace_id": "trace-46-like"}

    outcome = execute_single_attempt(
        journal,
        2,
        {"question_id": "Q2"},
        send_request_fn=send,
        trace_fetch_fn=lambda resp: {"trace_id": resp["trace_id"]},
    )
    assert calls["n"] == 1
    assert outcome["status"] == "failed"
    assert outcome["attempted"] is True
    assert outcome["reviewable"] is False
    assert outcome["reason"] == "response_evidence_persist_failed"
    assert outcome["resend_allowed"] is False
    assert journal.read_attempt(2)["status"] == "requesting"

    # A retry call cannot resend sequence 2.
    retry = execute_single_attempt(
        journal,
        2,
        {"question_id": "Q2"},
        send_request_fn=send,
        trace_fetch_fn=lambda resp: {"trace_id": resp["trace_id"]},
    )
    assert retry["status"] == "blocked_existing_state"
    assert calls["n"] == 1

    # partial.json length is deliberately corrupted to prove it is ignored.
    (journal.root / "partial.json").write_text(
        json.dumps({"units": [{"sequence": i} for i in range(99)]}), encoding="utf-8"
    )
    report = reconcile_recovery(
        journal.root,
        plan,
        server_trace_lookup=lambda entry, record: (
            {"status": "found", "trace_id": "trace-46-like"} if entry["sequence"] == 2 else None
        ),
    )
    assert report["planned_denominator"] == 3
    assert report["counts"] == {
        "planned_denominator": 3,
        "completed": 1,
        "failed": 1,
        "guard_rejected": 0,
        "not_run": 1,
        "ambiguous": 0,
        "blocked": 0,
    }
    assert report["partial_file_used"] is False
    assert report["resume_allowed"] is False
    assert report["next_sequence"] is None
    by_seq = {d["sequence"]: d for d in report["dispositions"]}
    assert by_seq[2]["disposition"] == "failed"
    assert by_seq[2]["reviewable"] is False
    assert by_seq[2]["trace_id"] == "trace-46-like"
    assert by_seq[2]["reason"] == "response_received_evidence_persist_failed"
    assert by_seq[3]["disposition"] == "not_run"


def test_process_interruption_after_evidence_before_checkpoint_recovers_without_resend(tmp_path):
    plan = _plan(2)
    journal = _journal(tmp_path, plan)
    attempt = journal.prepare_attempt(1, {"question_id": "Q1"})
    journal.persist_evidence(
        1,
        attempt["attempt_id"],
        {"question_id": "Q1"},
        {"answer": "persisted"},
        {"trace_id": "trace-persisted"},
    )
    assert journal.read_attempt(1)["status"] == "requesting"
    lookup_calls = []

    def lookup(entry, record):
        lookup_calls.append(entry["sequence"])
        return {"status": "found", "trace_id": "trace-persisted"}

    report = reconcile_recovery(journal.root, plan, server_trace_lookup=lookup)
    assert lookup_calls == [1]
    first = report["dispositions"][0]
    assert first["disposition"] == "completed"
    assert first["reviewable"] is True
    assert first.get("recovered_after_interruption") is True
    # Batch stops because seq2 is not_run after an unresolved/recovered ordering? It is tail not_run.
    assert report["counts"]["completed"] == 1 and report["counts"]["not_run"] == 1
    assert report["resume_allowed"] is True
    assert report["next_sequence"] == 2


def test_response_lost_is_ambiguous_and_never_auto_resent(tmp_path):
    plan = _plan(2)
    journal = _journal(tmp_path, plan)
    calls = {"n": 0}

    def send(_req):
        calls["n"] += 1
        raise TimeoutError("response lost")

    outcome = execute_single_attempt(
        journal,
        1,
        {"question_id": "Q1"},
        send_request_fn=send,
        trace_fetch_fn=lambda resp: {"trace_id": "unused"},
    )
    assert outcome["status"] == "ambiguous"
    assert outcome["resend_allowed"] is False
    assert journal.read_attempt(1)["status"] == "requesting"
    assert calls["n"] == 1
    report = reconcile_recovery(
        journal.root,
        plan,
        server_trace_lookup=lambda entry, record: {"status": "not_found", "trace_id": None},
    )
    assert report["counts"]["ambiguous"] == 1
    assert report["counts"]["not_run"] == 1
    assert report["resume_allowed"] is False
    assert report["next_sequence"] is None
    assert "send_state_uncertain_no_server_trace" in report["stop_reason"]
    assert calls["n"] == 1


def test_unresolved_lookup_error_blocks_resume(tmp_path):
    plan = _plan(1)
    journal = _journal(tmp_path, plan)
    journal.prepare_attempt(1, {"question_id": "Q1"})
    report = reconcile_recovery(
        journal.root,
        plan,
        server_trace_lookup=lambda entry, record: (_ for _ in ()).throw(RuntimeError("db down")),
    )
    assert report["dispositions"][0]["disposition"] == "ambiguous"
    assert report["dispositions"][0]["server_trace_lookup"] == "error"
    assert report["resume_allowed"] is False


def test_guard_rejected_is_checkpointed_not_omitted(tmp_path):
    plan = _plan(2)
    journal = _journal(tmp_path, plan)
    outcome = execute_single_attempt(
        journal,
        1,
        {"question_id": "Q1"},
        send_request_fn=lambda req: {"answer": "ok", "trace_id": "t1"},
        trace_fetch_fn=lambda resp: {"trace_id": "t1"},
        guard_fn=lambda resp, trace: (_ for _ in ()).throw(ValueError("instance mismatch")),
    )
    assert outcome["status"] == "guard_rejected"
    assert journal.read_attempt(1)["status"] == "guard_rejected"
    assert "instance mismatch" in journal.read_attempt(1)["reason"]
    report = reconcile_recovery(
        journal.root, plan, server_trace_lookup=lambda e, r: {"status": "not_found"}
    )
    assert report["counts"]["guard_rejected"] == 1
    assert report["counts"]["not_run"] == 1
    assert report["resume_allowed"] is False


def test_orphan_evidence_or_existing_attempt_never_resends(tmp_path):
    plan = _plan(1)
    journal = _journal(tmp_path, plan)
    journal.request_path(1).parent.mkdir(parents=True, exist_ok=True)
    journal.request_path(1).write_text("{}", encoding="utf-8")
    calls = {"n": 0}

    def send(_req):
        calls["n"] += 1
        return {"answer": "ok"}

    outcome = execute_single_attempt(
        journal,
        1,
        {"question_id": "Q1"},
        send_request_fn=send,
        trace_fetch_fn=lambda r: {"trace_id": "t1"},
    )
    assert outcome["status"] == "blocked_existing_state"
    assert calls["n"] == 0
    report = reconcile_recovery(
        journal.root, plan, server_trace_lookup=lambda e, r: {"status": "not_found"}
    )
    assert report["dispositions"][0]["disposition"] == "blocked"
    assert report["dispositions"][0]["reason"] == "orphan_evidence_without_attempt_journal"
    assert report["resume_allowed"] is False


def test_partial_write_temp_and_tampered_completed_evidence_are_not_completed(tmp_path, monkeypatch):
    plan = _plan(1)
    journal = _journal(tmp_path, plan)
    assert _run_ok(journal, 1)["status"] == "completed"
    # A stray temp file from a partial write must be ignored by reconciliation.
    (journal.request_path(1).parent / ".seq-01.json.abc.tmp").write_text("partial", encoding="utf-8")
    report = reconcile_recovery(
        journal.root, plan, server_trace_lookup=lambda e, r: {"status": "not_found"}
    )
    assert report["counts"]["completed"] == 1
    # Tamper with completed evidence: reconciliation must not call it completed.
    journal.trace_path(1).write_text("{}\n", encoding="utf-8")
    report2 = reconcile_recovery(
        journal.root, plan, server_trace_lookup=lambda e, r: {"status": "not_found"}
    )
    assert report2["dispositions"][0]["disposition"] == "blocked"
    assert report2["dispositions"][0]["reason"] == "completed_evidence_missing_or_digest_mismatch"


def test_journal_identity_mismatch_blocks(tmp_path):
    plan = _plan(1)
    journal = _journal(tmp_path, plan)
    record = journal.prepare_attempt(1, {"question_id": "Q1"})
    record["plan_identity_sha256"] = "0" * 64
    journal.store.write_json_atomic(journal.journal_path(1), record)
    report = reconcile_recovery(
        journal.root, plan, server_trace_lookup=lambda e, r: {"status": "found", "trace_id": "t"}
    )
    assert report["dispositions"][0]["disposition"] == "blocked"
    assert report["dispositions"][0]["reason"] == "journal_identity_mismatch"
    assert report["resume_allowed"] is False


def test_non_contiguous_attempts_block_resume(tmp_path):
    plan = _plan(3)
    journal = _journal(tmp_path, plan)
    assert _run_ok(journal, 1, "t1")["status"] == "completed"
    assert _run_ok(journal, 2, "t2")["status"] == "completed"
    # Simulate a legacy/non-contiguous state: seq-1 journal/evidence are gone
    # while a later unit exists.  Recovery must not use counts as resume position.
    journal.journal_path(1).unlink()
    journal.request_path(1).unlink()
    journal.trace_path(1).unlink()
    report = reconcile_recovery(
        journal.root, plan, server_trace_lookup=lambda e, r: {"status": "not_found"}
    )
    assert report["counts"]["completed"] == 1
    assert report["counts"]["not_run"] == 2
    assert report["resume_allowed"] is False
    assert report["stop_reason"] == "non_contiguous_attempt_order"


def test_fresh_batch_resume_starts_at_sequence_one_not_partial_length(tmp_path):
    plan = _plan(3)
    journal = _journal(tmp_path, plan)
    (journal.root).mkdir(parents=True)
    (journal.root / "partial.json").write_text('{"units":[1,2,3]}', encoding="utf-8")
    report = reconcile_recovery(
        journal.root, plan, server_trace_lookup=lambda e, r: {"status": "not_found"}
    )
    assert report["counts"]["not_run"] == 3
    assert report["resume_allowed"] is True
    assert report["next_sequence"] == 1


def test_incident_46_60_step_regression_counts_and_no_resume(tmp_path):
    plan = load_execution_plan(PREREG)
    journal = CollectorJournal(
        tmp_path / "batch-60",
        plan,
        free_bytes_fn=lambda _p: 10**12,
        clock=lambda: "2026-12-29T10:00:00+00:00",
        attempt_id_factory=lambda: f"att-{secrets_counter.pop()}",
    )
    secrets_counter = list(range(1, 100))
    seeds = [f"trace-{i:02d}" for i in range(1, 46)]
    for i in range(1, 46):
        outcome = _run_ok(journal, i, seeds[i - 1])
        assert outcome["status"] == "completed"
    # seq-46: journal durably written before send; response arrived; local
    # evidence write failed (ENOSPC).  Only the requesting journal survives.
    attempt46 = journal.prepare_attempt(46, {"question_id": plan[45]["question_id"]})
    assert attempt46["status"] == "requesting"
    assert not journal.request_path(46).exists()
    (journal.root / "raw" / "requests" / "seq-46.json.tmp").write_bytes(b"")

    lookups = []

    def lookup(entry, record):
        lookups.append(entry["sequence"])
        assert entry["sequence"] == 46
        assert record["status"] == "requesting"
        return {
            "status": "found",
            "trace_id": "dadc101b-e3a6-4f10-b8ba-04e2b2e1ec60",
        }

    report = reconcile_recovery(journal.root, plan, server_trace_lookup=lookup)
    assert lookups == [46]
    assert report["planned_denominator"] == 60
    assert report["counts"] == {
        "planned_denominator": 60,
        "completed": 45,
        "failed": 1,
        "guard_rejected": 0,
        "not_run": 14,
        "ambiguous": 0,
        "blocked": 0,
    }
    assert report["resume_allowed"] is False
    assert report["next_sequence"] is None
    assert report["official_metrics"] is False
    assert report["this_report_grants_collection"] is False
    failed = report["dispositions"][45]
    assert failed["sequence"] == 46
    assert failed["pair_id"] == "r3-CR-2"
    assert failed["arm_top_k"] == 3
    assert failed["disposition"] == "failed"
    assert failed["reviewable"] is False
    assert failed["trace_id"] == "dadc101b-e3a6-4f10-b8ba-04e2b2e1ec60"
    assert report["dispositions"][46]["disposition"] == "not_run"
    assert report["dispositions"][-1]["sequence"] == 60


# ---------------------------------------------------------------------------
# Isolation guard tests (pure docker inspect snapshot; no Docker daemon).
# ---------------------------------------------------------------------------

def _container_doc(
    name: str,
    *,
    mounts: list[dict[str, Any]],
    networks: list[str],
    env: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "Name": "/" + name,
        "Config": {"Env": env or []},
        "Mounts": mounts,
        "NetworkSettings": {"Networks": {n: {} for n in networks}},
    }


def _policy(tmp_path: Path) -> dict[str, Any]:
    worktree = tmp_path / "wt" / "m3-ind"
    main_repo = tmp_path / "main"
    project = "m3-ind-exp-abc"
    return {
        "batch_id": "m3-ind-exp-abc",
        "expected_project_name": project,
        "expected_network_name": f"{project}_default",
        "expected_instance_id": project,
        "worktree_root": str(worktree),
        "main_repo_root": str(main_repo),
        "volume_prefix": f"{project}_",
        "expected_containers": {
            "backend": f"backend-{project}",
            "postgres": f"postgres-{project}",
            "milvus": f"milvus-{project}",
            "minio": f"minio-{project}",
            "etcd": f"etcd-{project}",
            "redis": f"redis-{project}",
        },
        "expected_volumes": {
            "postgres": f"{project}_postgres_data",
            "milvus": f"{project}_milvus_data",
            "minio": f"{project}_minio_data",
            "etcd": f"{project}_etcd_data",
        },
        "redis_mount_mode": "tmpfs",
    }


def _valid_backend_endpoint_env() -> list[str]:
    return [
        "POSTGRES_HOST=postgres",
        "POSTGRES_PORT=5432",
        "MILVUS_HOST=milvus-standalone",
        "MILVUS_PORT=19530",
        "MINIO_ENDPOINT=minio:9000",
        "REDIS_HOST=redis",
        "REDIS_PORT=6379",
        "ETCD_ENDPOINTS=http://etcd:2379",
    ]


def _snapshot(
    tmp_path: Path, policy: Mapping[str, Any], *, include_endpoints: bool = False
) -> dict[str, Any]:
    wt = Path(policy["worktree_root"])
    project = policy["expected_containers"]
    names = policy["expected_containers"]
    network = policy["expected_network_name"]
    volumes = policy["expected_volumes"]
    backend_env = [f"APP_INSTANCE_ID={policy['expected_instance_id']}"]
    if include_endpoints:
        backend_env.extend(_valid_backend_endpoint_env())
    containers = [
        _container_doc(
            names["backend"],
            env=backend_env,
            networks=[network],
            mounts=[
                {"Type": "bind", "Source": str(wt / "backend"), "Destination": "/app"},
                {"Type": "bind", "Source": str(wt / "backend" / "data"), "Destination": "/app/data"},
                {"Type": "bind", "Source": str(wt / "backend" / "logs"), "Destination": "/app/logs"},
            ],
        ),
        _container_doc(
            names["postgres"],
            networks=[network],
            mounts=[{"Type": "volume", "Name": volumes["postgres"], "Destination": "/var/lib/postgresql/data"}],
        ),
        _container_doc(
            names["milvus"],
            networks=[network],
            mounts=[{"Type": "volume", "Name": volumes["milvus"], "Destination": "/var/lib/milvus"}],
        ),
        _container_doc(
            names["minio"],
            networks=[network],
            mounts=[{"Type": "volume", "Name": volumes["minio"], "Destination": "/minio_data"}],
        ),
        _container_doc(
            names["etcd"],
            networks=[network],
            mounts=[{"Type": "volume", "Name": volumes["etcd"], "Destination": "/etcd"}],
        ),
        _container_doc(
            names["redis"],
            networks=[network],
            mounts=[{"Type": "tmpfs", "Destination": "/data"}],
        ),
    ]
    for container in containers:
        container["Config"]["Labels"] = {
            "com.docker.compose.project": policy["expected_project_name"]
        }
        container["State"] = {"Running": True}
    volume_docs = [
        {"Name": name, "Labels": {"com.docker.compose.project": policy["expected_project_name"]}}
        for name in volumes.values()
    ]
    network_docs = [
        {
            "Name": network,
            "Labels": {"com.docker.compose.project": policy["expected_project_name"]},
        }
    ]
    return {"containers": containers, "volumes": volume_docs, "networks": network_docs}


def test_isolation_guard_accepts_dedicated_worktree_and_volumes(tmp_path):
    policy = _policy(tmp_path)
    report = validate_isolation_snapshot(
        _snapshot(tmp_path, policy, include_endpoints=True), policy
    )
    assert report["status"] == "pass"
    assert report["isolation_validated"] is True
    assert report["launched_or_deleted_anything"] is False
    assert report["is_live_pre_run_evidence"] is False
    assert report["live_git_worktree_verified"] is False
    assert report["live_snapshot_collected"] is False


def test_isolation_guard_rejects_main_repository_backend_mount(tmp_path):
    policy = _policy(tmp_path)
    snap = _snapshot(tmp_path, policy)
    snap["containers"][0]["Mounts"][0]["Source"] = str(Path(policy["main_repo_root"]) / "backend")
    with pytest.raises(IsolationError, match="main repository|dedicated worktree"):
        validate_isolation_snapshot(snap, policy)


def test_isolation_guard_rejects_shared_rag_dev_volumes(tmp_path):
    policy = _policy(tmp_path)
    snap = _snapshot(tmp_path, policy)
    snap["containers"][1]["Mounts"][0]["Name"] = "rag-dev_postgres_data_dev"
    with pytest.raises(IsolationError, match="rag-dev_postgres_data_dev"):
        validate_isolation_snapshot(snap, policy)


def test_isolation_guard_rejects_shared_network(tmp_path):
    policy = _policy(tmp_path)
    snap = _snapshot(tmp_path, policy)
    snap["containers"][1]["NetworkSettings"]["Networks"] = {"rag-dev_monitoring": {}}
    with pytest.raises(IsolationError, match="networks"):
        validate_isolation_snapshot(snap, policy)


def test_isolation_guard_rejects_redis_shared_volume_in_tmpfs_mode(tmp_path):
    policy = _policy(tmp_path)
    snap = _snapshot(tmp_path, policy)
    snap["containers"][-1]["Mounts"] = [
        {"Type": "volume", "Name": "rag-dev_redis_data_dev", "Destination": "/data"}
    ]
    with pytest.raises(IsolationError, match="redis"):
        validate_isolation_snapshot(snap, policy)


def test_isolation_guard_rejects_wrong_instance_and_volume_project_label(tmp_path):
    policy = _policy(tmp_path)
    snap = _snapshot(tmp_path, policy)
    snap["containers"][0]["Config"]["Env"] = ["APP_INSTANCE_ID=wrong-instance"]
    snap["volumes"][0]["Labels"]["com.docker.compose.project"] = "rag-dev"
    with pytest.raises(IsolationError) as excinfo:
        validate_isolation_snapshot(snap, policy)
    message = str(excinfo.value)
    assert "APP_INSTANCE_ID" in message and "Compose project label mismatch" in message


def test_isolation_guard_rejects_extra_main_repo_mount_on_backend(tmp_path):
    policy = _policy(tmp_path)
    snap = _snapshot(tmp_path, policy)
    snap["containers"][0]["Mounts"].append(
        {"Type": "bind", "Source": str(Path(policy["main_repo_root"]) / "backend" / "logs"), "Destination": "/extra"}
    )
    with pytest.raises(IsolationError, match="leaks main repository"):
        validate_isolation_snapshot(snap, policy)


def test_isolation_guard_redis_dedicated_volume_mode(tmp_path):
    policy = _policy(tmp_path)
    policy["redis_mount_mode"] = "volume"
    policy["expected_volumes"]["redis"] = f"{policy['expected_project_name']}_redis_data"
    snap = _snapshot(tmp_path, policy, include_endpoints=True)
    snap["containers"][-1]["Mounts"] = [
        {"Type": "volume", "Name": policy["expected_volumes"]["redis"], "Destination": "/data"}
    ]
    assert validate_isolation_snapshot(snap, policy)["status"] == "pass"


# ---------------------------------------------------------------------------
# Migrated PR #136 independent acceptance counterexamples
# ---------------------------------------------------------------------------

def test_single_sender_threads_cannot_both_send(tmp_path):
    """Two independent journals racing on one sequence must send at most once."""
    arrived = threading.Barrier(2)
    calls: list[int] = []

    class BarrierStore(FileStore):
        def write_json_atomic(self, path, obj):
            if obj.get("status") == "requesting":
                try:
                    arrived.wait(timeout=2)
                except threading.BrokenBarrierError:
                    pass
            return super().write_json_atomic(path, obj)

    def worker(_worker_id):
        journal = _journal(tmp_path, store=BarrierStore())
        result = execute_single_attempt(
            journal,
            1,
            {"question_id": "Q1"},
            send_request_fn=lambda _req: calls.append(1) or (_ for _ in ()).throw(TimeoutError()),
            trace_fetch_fn=lambda _resp: {"trace_id": "trace-1"},
        )
        assert result["status"] != "completed"

    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(worker, range(2)))
    assert len(calls) == 1


def test_single_sender_across_processes_cannot_both_send(tmp_path):
    """Cross-process OS file lock + exclusive journal create: one send only."""
    root = tmp_path / "concurrent-process-batch"
    marker = tmp_path / "send-calls.log"
    script = tmp_path / "race_worker.py"
    script.write_text(
        """
import os, sys, time
from pathlib import Path
sys.path.insert(0, os.environ["M3_BACKEND"])
from scripts.m3_validation_collection_guard import CollectorJournal, execute_single_attempt
root = Path(sys.argv[1]); marker = Path(sys.argv[2]); worker = sys.argv[3]
plan = [
    {"sequence": 1, "pair_id": "r1-Q1", "question_id": "Q1", "arm_top_k": 3, "round": 1},
    {"sequence": 2, "pair_id": "r1-Q2", "question_id": "Q2", "arm_top_k": 6, "round": 1},
]
journal = CollectorJournal(
    root, plan, min_free_bytes=1024, reserved_response_bytes=1024,
    free_bytes_fn=lambda _p: 10**9, lock_timeout_seconds=20,
)
def send(_req):
    with marker.open("a", encoding="utf-8") as handle:
        handle.write(worker + "\\n")
        handle.flush()
    time.sleep(0.4)
    raise TimeoutError("lost response")
outcome = execute_single_attempt(
    journal, 1, {"question_id": "Q1"}, send_request_fn=send,
    trace_fetch_fn=lambda _r: {"trace_id": "t1"},
)
print(outcome["status"])
""".strip(),
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["M3_BACKEND"] = str(REPO_ROOT / "backend")
    env["PYTHONPATH"] = str(REPO_ROOT / "backend")
    procs = [
        subprocess.Popen(
            [sys.executable, str(script), str(root), str(marker), f"proc-{i}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        for i in range(2)
    ]
    outputs = []
    for proc in procs:
        stdout, stderr = proc.communicate(timeout=30)
        assert proc.returncode == 0, stderr
        outputs.append(stdout.strip())
    lines = marker.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert any(status in ("ambiguous", "blocked_existing_state") for status in outputs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"min_free_bytes": 0},
        {"min_free_bytes": -1},
        {"min_free_bytes": True},
        {"min_free_bytes": "1GiB"},
        {"reserved_response_bytes": 0},
        {"reserved_response_bytes": -5},
        {"storage_paths": []},
    ],
)
def test_invalid_capacity_configuration_is_rejected(tmp_path, kwargs):
    with pytest.raises((CollectorGuardError, ValueError)):
        CollectorJournal(
            tmp_path,
            _plan(),
            free_bytes_fn=lambda _p: 10**9,
            **kwargs,
        )


@pytest.mark.parametrize("free_value", [None, True, -1, "lots"])
def test_unreadable_or_invalid_free_space_blocks_with_zero_sends(tmp_path, free_value):
    calls = []
    journal = _journal(tmp_path, free_bytes_fn=lambda _p: free_value)
    outcome = execute_single_attempt(
        journal,
        1,
        {"question_id": "Q1"},
        send_request_fn=lambda req: calls.append(req),
        trace_fetch_fn=lambda resp: {"trace_id": "t1"},
    )
    assert outcome["status"] == "blocked_storage"
    assert outcome["attempted"] is False
    assert calls == []
    assert not journal.journal_path(1).exists()


def test_free_space_probe_exception_blocks_with_zero_sends(tmp_path):
    calls = []
    journal = _journal(
        tmp_path,
        free_bytes_fn=lambda _p: (_ for _ in ()).throw(OSError("disk stats unavailable")),
    )
    outcome = execute_single_attempt(
        journal,
        1,
        {"question_id": "Q1"},
        send_request_fn=lambda req: calls.append(req),
        trace_fetch_fn=lambda resp: {"trace_id": "t1"},
    )
    assert outcome["status"] == "blocked_storage"
    assert calls == []


def test_default_capacity_limits_are_nonzero_and_block_zero_free(tmp_path):
    calls = []
    default_journal = CollectorJournal(tmp_path, _plan(2), free_bytes_fn=lambda _p: 0)
    assert default_journal.min_free_bytes > 0
    assert default_journal.reserved_response_bytes > 0
    outcome = execute_single_attempt(
        default_journal,
        1,
        {"question_id": "Q1"},
        send_request_fn=lambda req: calls.append(req),
        trace_fetch_fn=lambda resp: {"trace_id": "t1"},
    )
    assert outcome["status"] == "blocked_storage"
    assert calls == []


def test_each_configured_storage_path_is_preflighted_separately(tmp_path):
    calls = []
    host_path = tmp_path / "evidence-host"
    runtime_path = tmp_path / "runtime-writes"
    host_path.mkdir()
    runtime_path.mkdir()
    journal = CollectorJournal(
        tmp_path / "batch",
        _plan(),
        min_free_bytes=1000,
        reserved_response_bytes=500,
        storage_paths=[host_path, runtime_path],
        free_bytes_fn=lambda p: 1499 if Path(p) == runtime_path else 10**9,
        attempt_id_factory=lambda: "att-1",
    )
    outcome = execute_single_attempt(
        journal,
        1,
        {"question_id": "Q1"},
        send_request_fn=lambda req: calls.append(req),
        trace_fetch_fn=lambda resp: {"trace_id": "t1"},
    )
    assert outcome["status"] == "blocked_storage"
    assert outcome["storage_path"] == str(runtime_path)
    assert outcome["free_bytes"] == 1499
    assert outcome["required_bytes"] == 1500
    assert calls == []
    assert not journal.journal_path(1).exists()


def test_journal_checkpoint_write_failure_after_evidence_is_non_reviewable(tmp_path):
    plan = _plan(1)
    store = FaultyStore(lambda p: p.name == "seq-01.json" and "journal" in p.parts)
    journal = _journal(tmp_path, plan, store=store)
    outcome = _run_ok(journal, 1, "trace-checkpoint")
    assert outcome["status"] == "failed"
    assert outcome["attempted"] is True
    assert outcome["reviewable"] is False
    assert outcome["resend_allowed"] is False
    assert journal.read_attempt(1)["status"] == "requesting"


@pytest.mark.parametrize(
    "case",
    [
        "valid_native_id",
        "wrong_native_id",
        "server_id_missing",
        "server_id_conflict",
        "empty_trace",
        "no_response",
        "wrong_request",
        "conflicting_trace",
        "no_digests",
        "missing_raw_trace",
    ],
)
def test_recovery_requires_complete_consistent_evidence(tmp_path, case):
    plan = _plan(2)
    journal = _journal(tmp_path, plan)
    attempt = journal.prepare_attempt(1, {"question_id": "Q1"})
    response: Any = {"answer": "ok"}
    trace: Any = {"id": "t1", "final_answer": "ok"}
    payload = {"question_id": "Q1"}
    lookup: Dict[str, Any] = {"status": "found", "trace_id": "t1"}
    if case == "wrong_native_id":
        trace["id"] = "t2"
    elif case == "server_id_missing":
        lookup = {"status": "found"}
    elif case == "server_id_conflict":
        lookup = {"status": "found", "id": "t1", "trace_id": "t2"}
    elif case == "empty_trace":
        trace = None
    elif case == "no_response":
        response = None
    elif case == "wrong_request":
        payload = {"question_id": "Q2"}
    elif case == "conflicting_trace":
        trace = {"id": "t1", "trace_id": "different-trace", "final_answer": "ok"}
    if case == "no_digests":
        journal.store.write_json_atomic(
            journal.journal_path(1), dict(attempt, status="completed")
        )
    elif case == "missing_raw_trace":
        journal.persist_evidence(1, attempt["attempt_id"], payload, response, trace)
        journal.journal_path(1).write_text(
            json.dumps(
                dict(
                    attempt,
                    status="completed",
                    evidence_sha256={
                        "request": "0" * 64,
                        "trace": "0" * 64,
                    },
                )
            ),
            encoding="utf-8",
        )
    else:
        try:
            journal.persist_evidence(1, attempt["attempt_id"], payload, response, trace)
        except CollectorGuardError:
            assert case != "valid_native_id"
    result = reconcile_recovery(
        journal.root, plan, server_trace_lookup=lambda *_args: lookup
    )
    valid = case == "valid_native_id"
    assert result["dispositions"][0]["reviewable"] is valid
    assert result["resume_allowed"] is valid
    if valid:
        assert result["dispositions"][0]["disposition"] == "completed"
        assert result["dispositions"][0]["recovered_after_interruption"] is True
    else:
        assert result["dispositions"][0]["disposition"] in ("failed", "blocked")


@pytest.mark.parametrize("state", ["gap", "ambiguous"])
def test_next_sequence_blocked_after_gap_or_ambiguous(tmp_path, state):
    journal = _journal(tmp_path, _plan(2))
    calls: list[Any] = []
    if state == "ambiguous":
        first = execute_single_attempt(
            journal,
            1,
            {"question_id": "Q1"},
            send_request_fn=lambda _req: (_ for _ in ()).throw(TimeoutError()),
            trace_fetch_fn=lambda _resp: {"trace_id": "t1"},
        )
        assert first["status"] == "ambiguous"
    second = execute_single_attempt(
        journal,
        2,
        {"question_id": "Q2"},
        send_request_fn=lambda req: calls.append(req),
        trace_fetch_fn=lambda _resp: {"trace_id": "t2"},
    )
    assert second["status"] == "blocked_existing_state"
    assert calls == []
    assert not journal.journal_path(2).exists()


def test_late_caller_cannot_overwrite_terminal_state_or_evidence(tmp_path):
    journal = _journal(tmp_path, _plan(1))
    assert _run_ok(journal, 1, "trace-final")["status"] == "completed"
    before = {
        "journal": journal.journal_path(1).read_bytes(),
        "request": journal.request_path(1).read_bytes(),
        "trace": journal.trace_path(1).read_bytes(),
    }
    late_id = journal.read_attempt(1)["attempt_id"]
    retry = execute_single_attempt(
        journal,
        1,
        {"question_id": "Q1"},
        send_request_fn=lambda _req: (_ for _ in ()).throw(AssertionError("must not send")),
        trace_fetch_fn=lambda _resp: {"id": "trace-late"},
    )
    assert retry["status"] == "blocked_existing_state"
    with pytest.raises(JournalIdentityError):
        journal.persist_evidence(
            1,
            "att-late-other",
            {"question_id": "Q1"},
            {"answer": "late"},
            {"id": "trace-late"},
        )
    with pytest.raises(AlreadyAttemptedError):
        journal.complete_attempt(
            1,
            late_id,
            {"question_id": "Q1"},
            {"answer": "late"},
            {"id": "trace-late"},
        )
    assert journal.journal_path(1).read_bytes() == before["journal"]
    assert journal.request_path(1).read_bytes() == before["request"]
    assert journal.trace_path(1).read_bytes() == before["trace"]


@pytest.mark.parametrize("case", ["content_mismatch", "server_attempt_mismatch"])
def test_recovery_rejects_content_or_server_attempt_conflict(tmp_path, case):
    journal = _journal(tmp_path, _plan(2))
    attempt = journal.prepare_attempt(1, {"question_id": "Q1"})
    response = {"answer": "ok"}
    trace = {"id": "t1", "final_answer": "ok" if case == "content_mismatch" else "ok"}
    if case == "content_mismatch":
        response = {"answer": "different"}
    journal.persist_evidence(1, attempt["attempt_id"], {"question_id": "Q1"}, response, trace)
    lookup = {"status": "found", "trace_id": "t1"}
    if case == "server_attempt_mismatch":
        lookup["attempt_id"] = "att-other"
    result = reconcile_recovery(
        journal.root, _plan(2), server_trace_lookup=lambda *_args: lookup
    )
    assert result["dispositions"][0]["reviewable"] is False
    assert result["resume_allowed"] is False
    assert result["dispositions"][0]["disposition"] in ("failed", "blocked")


def test_prepare_rejects_out_of_order_future_state(tmp_path):
    journal = _journal(tmp_path, _plan(3))
    assert _run_ok(journal, 1, "t1")["status"] == "completed"
    assert _run_ok(journal, 2, "t2")["status"] == "completed"
    # Recreating seq-1 must never overwrite/resend an existing completed unit.
    with pytest.raises(AlreadyAttemptedError):
        journal.prepare_attempt(1, {"question_id": "Q1"})


@pytest.mark.parametrize(
    "case",
    [
        "missing_metadata",
        "wrong_project",
        "unexpected_bind",
        "duplicate_volume",
        "no_main_root",
        "stopped",
    ],
)
def test_isolation_requires_explicit_evidence(tmp_path, case):
    policy = _policy(tmp_path)
    if case == "duplicate_volume":
        policy["expected_volumes"]["etcd"] = policy["expected_volumes"]["milvus"]
    if case == "no_main_root":
        policy["worktree_root"] = policy.pop("main_repo_root")
    doc = _snapshot(tmp_path, policy)
    pg = doc["containers"][1]
    if case == "missing_metadata":
        doc.pop("volumes")
    elif case == "wrong_project":
        pg["Config"]["Labels"]["com.docker.compose.project"] = "rag-dev"
    elif case == "unexpected_bind":
        pg["Mounts"].append(
            {
                "Type": "bind",
                "Source": str(tmp_path / "main" / "dev-data"),
                "Destination": "/shared",
            }
        )
    elif case == "duplicate_volume":
        doc["volumes"] = list({v["Name"]: v for v in doc["volumes"]}.values())
    elif case == "stopped":
        pg["State"]["Running"] = False
    with pytest.raises(IsolationError):
        validate_isolation_snapshot(doc, policy)


def test_isolation_extra_mount_whitelist_is_explicit_and_strict(tmp_path):
    policy = _policy(tmp_path)
    wt = Path(policy["worktree_root"])
    policy["allowed_extra_mounts"] = {
        "backend": [
            {
                "Type": "bind",
                "Source": str(wt / "backend" / "cache"),
                "Destination": "/cache",
            }
        ]
    }
    snap = _snapshot(tmp_path, policy, include_endpoints=True)
    snap["containers"][0]["Mounts"].append(
        {
            "Type": "bind",
            "Source": str(wt / "backend" / "cache"),
            "Destination": "/cache",
        }
    )
    assert validate_isolation_snapshot(snap, policy)["status"] == "pass"
    snap["containers"][0]["Mounts"][-1]["Destination"] = "/cache-other"
    with pytest.raises(IsolationError, match="unexpected extra mount"):
        validate_isolation_snapshot(snap, policy)


def test_isolation_report_distinguishes_offline_and_live_sources(tmp_path):
    policy = _policy(tmp_path)
    snap = _snapshot(tmp_path, policy, include_endpoints=True)
    offline = validate_isolation_snapshot(snap, policy)
    assert offline["status"] == "pass"
    assert offline["validation_mode"] == "offline_snapshot"
    assert offline["is_live_pre_run_evidence"] is False
    # A caller-supplied label cannot promote an offline snapshot to live proof.
    with pytest.raises(IsolationError):
        validate_isolation_snapshot(snap, policy, validation_mode="live_docker_inspect")
    with pytest.raises(IsolationError):
        validate_isolation_snapshot(snap, policy, validation_mode="pretend-live")


def test_isolation_backend_endpoint_must_target_isolated_services(tmp_path):
    policy = _policy(tmp_path)
    snap = _snapshot(tmp_path, policy, include_endpoints=True)
    snap["containers"][0]["Config"]["Env"] = [
        item
        for item in snap["containers"][0]["Config"]["Env"]
        if not item.startswith(("POSTGRES_HOST=", "POSTGRES_PORT="))
    ] + ["POSTGRES_HOST=host.docker.internal", "POSTGRES_PORT=5433"]
    with pytest.raises(IsolationError, match="POSTGRES_HOST|POSTGRES_PORT"):
        validate_isolation_snapshot(snap, policy)


def test_isolation_network_metadata_project_and_presence_required(tmp_path):
    policy = _policy(tmp_path)
    snap = _snapshot(tmp_path, policy)
    snap["networks"][0]["Labels"]["com.docker.compose.project"] = "rag-dev"
    with pytest.raises(IsolationError, match="network .* Compose project label mismatch"):
        validate_isolation_snapshot(snap, policy)
    snap2 = _snapshot(tmp_path, policy)
    snap2.pop("networks")
    with pytest.raises(IsolationError, match="missing network metadata"):
        validate_isolation_snapshot(snap2, policy)


def test_joint_isolation_and_collector_guard_offline_simulation(tmp_path):
    policy = _policy(tmp_path)
    good_snapshot = _snapshot(tmp_path, policy, include_endpoints=True)
    bad_snapshot = copy.deepcopy(good_snapshot)
    bad_snapshot["containers"][0]["Mounts"][0]["Source"] = str(
        Path(policy["main_repo_root"]) / "backend"
    )
    journal = _journal(tmp_path, _plan(2))
    calls: list[Any] = []

    def send(_req):
        calls.append(1)
        return {"answer": "ok", "trace_id": "trace-joint"}

    blocked = execute_guarded_attempt(
        journal,
        1,
        {"question_id": "Q1"},
        isolation_snapshot=bad_snapshot,
        isolation_policy=policy,
        send_request_fn=send,
        trace_fetch_fn=lambda _r: {"id": "trace-joint", "final_answer": "ok"},
    )
    assert blocked["status"] == "blocked_isolation"
    assert blocked["attempted"] is False
    assert calls == []
    assert not journal.journal_path(1).exists()

    completed = execute_guarded_attempt(
        journal,
        1,
        {"question_id": "Q1"},
        isolation_snapshot=good_snapshot,
        isolation_policy=policy,
        send_request_fn=send,
        trace_fetch_fn=lambda _r: {"id": "trace-joint", "final_answer": "ok"},
    )
    assert completed["status"] == "completed"
    assert completed["isolation_status"] == "pass"
    assert completed["isolation_validation_mode"] == "offline_snapshot"
    assert completed["isolation_is_live_pre_run_evidence"] is False
    assert completed["isolation_live_git_worktree_verified"] is False
    assert completed["isolation_live_snapshot_collected"] is False
    assert len(calls) == 1

    # Joint run: after an ambiguous send, isolation-still-valid must not resend.
    def lost(_req):
        calls.append(1)
        raise TimeoutError("response lost")

    ambiguous = execute_guarded_attempt(
        journal,
        2,
        {"question_id": "Q2"},
        isolation_snapshot=good_snapshot,
        isolation_policy=policy,
        send_request_fn=lost,
        trace_fetch_fn=lambda _r: {"trace_id": "trace-lost"},
    )
    assert ambiguous["status"] == "ambiguous"
    assert len(calls) == 2
    retry = execute_guarded_attempt(
        journal,
        2,
        {"question_id": "Q2"},
        isolation_snapshot=good_snapshot,
        isolation_policy=policy,
        send_request_fn=send,
        trace_fetch_fn=lambda _r: {"id": "trace-joint", "final_answer": "ok"},
    )
    assert retry["status"] == "blocked_existing_state"
    assert len(calls) == 2
    report = reconcile_recovery(
        journal.root,
        _plan(2),
        server_trace_lookup=lambda *_args: {"status": "not_found"},
    )
    assert report["counts"]["completed"] == 1
    assert report["counts"]["ambiguous"] == 1
    assert report["resume_allowed"] is False
    assert report["planned_denominator"] == 2


# ---------------------------------------------------------------------------
# Third-round PR #136 remediation regression suite (R1 / R2 / R3)
# ---------------------------------------------------------------------------

def _persist_interrupted_unit(
    journal: CollectorJournal,
    *,
    answer: str = "ok",
    session_id: str = "s1",
    trace_id: str = "t1",
):
    payload = {"question_id": "Q1"}
    attempt = journal.prepare_attempt(1, payload)
    journal.persist_evidence(
        1,
        attempt["attempt_id"],
        payload,
        {"answer": answer, "session_id": session_id},
        {"id": trace_id, "final_answer": answer, "session_id": session_id},
    )
    return attempt, payload


def _lookup_for(attempt: Mapping[str, Any], trace_id: str = "t1"):
    return {
        "status": "found",
        "trace_id": trace_id,
        "attempt_id": attempt["attempt_id"],
    }


def test_r1_recovery_commit_persists_checkpoint_and_next_unit_runs_once_after_restarts(tmp_path):
    plan = _plan(2)
    journal = _journal(tmp_path, plan)
    attempt, _ = _persist_interrupted_unit(journal)
    request_before = journal.request_path(1).read_bytes()
    trace_before = journal.trace_path(1).read_bytes()
    assert journal.read_attempt(1)["status"] == "requesting"

    report = reconcile_recovery(
        journal.root, plan, server_trace_lookup=lambda *_: _lookup_for(attempt)
    )
    first = report["dispositions"][0]
    assert first["disposition"] == "completed"
    assert first["reviewable"] is True
    assert first["recovered_after_interruption"] is True
    assert first["recovery_committed"] is True
    assert report["resume_allowed"] is True
    assert report["next_sequence"] == 2

    persisted = journal.read_attempt(1)
    assert persisted["status"] == "completed"
    assert persisted["recovered_after_interruption"] is True
    assert set(persisted["evidence_sha256"]) == {"request", "trace"}
    # Recovery commits journal state only; original evidence bytes are intact.
    assert journal.request_path(1).read_bytes() == request_before
    assert journal.trace_path(1).read_bytes() == trace_before

    # Recreate the process (fresh journal object) and run the next unit once.
    after_restart = _journal(tmp_path, plan)
    sends: list[str] = []

    def send(req):
        sends.append(req["question_id"])
        return {"answer": "ok", "trace_id": "t2"}

    outcome = execute_single_attempt(
        after_restart,
        2,
        {"question_id": "Q2"},
        send_request_fn=send,
        trace_fetch_fn=lambda _r: {"id": "t2", "final_answer": "ok"},
    )
    assert outcome["status"] == "completed", outcome
    assert sends == ["Q2"]
    assert after_restart.read_attempt(2)["status"] == "completed"

    # Another restart must not resend seq-2 and reports all units complete.
    restarted_again = _journal(tmp_path, plan)
    retry = execute_single_attempt(
        restarted_again,
        2,
        {"question_id": "Q2"},
        send_request_fn=send,
        trace_fetch_fn=lambda _r: {"id": "t2", "final_answer": "ok"},
    )
    assert retry["status"] == "blocked_existing_state"
    assert sends == ["Q2"]
    final_report = reconcile_recovery(
        journal.root, plan, server_trace_lookup=lambda *_: (_ for _ in ()).throw(AssertionError("no lookup"))
    )
    assert final_report["counts"]["completed"] == 2
    assert final_report["resume_allowed"] is False
    assert final_report["stop_reason"] == "all_planned_units_completed"


def test_r1_read_only_reconcile_is_pending_commit_and_never_allows_resume(tmp_path):
    plan = _plan(2)
    journal = _journal(tmp_path, plan)
    attempt, _ = _persist_interrupted_unit(journal)
    request_before = journal.request_path(1).read_bytes()
    trace_before = journal.trace_path(1).read_bytes()

    report = reconcile_recovery(
        journal.root,
        plan,
        server_trace_lookup=lambda *_: _lookup_for(attempt),
        commit_recovered=False,
    )
    first = report["dispositions"][0]
    assert first["disposition"] == "pending_commit"
    assert first["reviewable"] is False
    assert first["recovery_commit_required"] is True
    assert report["resume_allowed"] is False
    assert report["next_sequence"] is None
    assert journal.read_attempt(1)["status"] == "requesting"
    assert journal.request_path(1).read_bytes() == request_before
    assert journal.trace_path(1).read_bytes() == trace_before

    # The next unit cannot send while the checkpoint is pending.
    sends: list[str] = []
    blocked = execute_single_attempt(
        journal,
        2,
        {"question_id": "Q2"},
        send_request_fn=lambda req: sends.append(req["question_id"]),
        trace_fetch_fn=lambda _r: {"id": "t2", "final_answer": "ok"},
    )
    assert blocked["status"] == "blocked_existing_state"
    assert sends == []
    assert not journal.journal_path(2).exists()

    committed = journal.commit_recovered_attempt(
        1, server_trace_lookup=lambda *_: _lookup_for(attempt)
    )
    assert committed["disposition"] == "completed"
    assert committed["reviewable"] is True
    assert committed["recovery_committed"] is True
    assert journal.read_attempt(1)["status"] == "completed"
    assert journal.request_path(1).read_bytes() == request_before
    assert journal.trace_path(1).read_bytes() == trace_before

    outcome = execute_single_attempt(
        _journal(tmp_path, plan),
        2,
        {"question_id": "Q2"},
        send_request_fn=lambda req: (sends.append(req["question_id"]) or {"answer": "ok", "trace_id": "t2"}),
        trace_fetch_fn=lambda _r: {"id": "t2", "final_answer": "ok"},
    )
    assert outcome["status"] == "completed"
    assert sends == ["Q2"]


def test_r1_recovery_commit_is_idempotent_and_rechecks_completed_digests(tmp_path):
    plan = _plan(2)
    journal = _journal(tmp_path, plan)
    attempt, _ = _persist_interrupted_unit(journal)
    first = journal.commit_recovered_attempt(
        1, server_trace_lookup=lambda *_: _lookup_for(attempt)
    )
    assert first["disposition"] == "completed"
    assert first["already_committed"] is False
    journal_bytes = journal.journal_path(1).read_bytes()
    request_bytes = journal.request_path(1).read_bytes()
    trace_bytes = journal.trace_path(1).read_bytes()

    def must_not_lookup(*_args):
        raise AssertionError("completed recovery commit must not re-query server trace")

    second = journal.commit_recovered_attempt(1, server_trace_lookup=must_not_lookup)
    assert second["disposition"] == "completed"
    assert second["already_committed"] is True
    assert second["reviewable"] is True
    assert journal.journal_path(1).read_bytes() == journal_bytes
    assert journal.request_path(1).read_bytes() == request_bytes
    assert journal.trace_path(1).read_bytes() == trace_bytes

    report = reconcile_recovery(journal.root, plan, server_trace_lookup=must_not_lookup)
    assert report["dispositions"][0]["disposition"] == "completed"
    assert report["dispositions"][0]["reviewable"] is True
    assert journal.journal_path(1).read_bytes() == journal_bytes
    # Tampering with raw evidence after commit makes idempotent check fail closed.
    journal.trace_path(1).write_text('{"tampered":true}\n', encoding="utf-8")
    third = journal.commit_recovered_attempt(1, server_trace_lookup=must_not_lookup)
    assert third["disposition"] == "blocked"
    assert third["reviewable"] is False
    assert third["already_committed"] is True
    assert third["reason"] == "completed_evidence_missing_or_digest_mismatch"


def test_r1_recovery_commit_revalidates_evidence_changed_after_read_only_check(tmp_path):
    plan = _plan(2)
    journal = _journal(tmp_path, plan)
    attempt, _ = _persist_interrupted_unit(journal)
    pending = reconcile_recovery(
        journal.root,
        plan,
        server_trace_lookup=lambda *_: _lookup_for(attempt),
        commit_recovered=False,
    )
    assert pending["resume_allowed"] is False
    journal_bytes = journal.journal_path(1).read_bytes()
    trace_doc = json.loads(journal.trace_path(1).read_text(encoding="utf-8"))
    trace_doc["trace"]["final_answer"] = "tampered-after-check"
    journal.trace_path(1).write_text(json.dumps(trace_doc), encoding="utf-8")
    tampered_bytes = journal.trace_path(1).read_bytes()

    rejected = journal.commit_recovered_attempt(
        1, server_trace_lookup=lambda *_: _lookup_for(attempt)
    )
    assert rejected["disposition"] == "failed"
    assert rejected["reviewable"] is False
    assert rejected["reason"] == "response_received_evidence_invalid"
    assert rejected["evidence_error_code"] == "response_trace_content_mismatch"
    assert journal.journal_path(1).read_bytes() == journal_bytes
    assert journal.trace_path(1).read_bytes() == tampered_bytes
    assert journal.read_attempt(1)["status"] == "requesting"
    report = reconcile_recovery(
        journal.root, plan, server_trace_lookup=lambda *_: _lookup_for(attempt)
    )
    assert report["dispositions"][0]["reviewable"] is False
    assert report["resume_allowed"] is False
    assert report["next_sequence"] is None
    sends = []
    blocked = execute_single_attempt(
        journal,
        2,
        {"question_id": "Q2"},
        send_request_fn=lambda req: sends.append(req),
        trace_fetch_fn=lambda _r: {"id": "t2", "final_answer": "ok"},
    )
    assert blocked["status"] == "blocked_existing_state"
    assert sends == []


def test_r1_recovery_commit_write_failure_keeps_requesting_and_blocks_resume(tmp_path):
    plan = _plan(2)
    journal = _journal(tmp_path, plan)
    attempt, _ = _persist_interrupted_unit(journal)
    journal_before = journal.journal_path(1).read_bytes()
    faulty = FaultyStore(lambda p: p.name == "seq-01.json" and "journal" in p.parts)
    report = commit_recovery(
        journal.root,
        plan,
        server_trace_lookup=lambda *_: _lookup_for(attempt),
        store=faulty,
    )
    first = report["dispositions"][0]
    assert first["disposition"] == "failed"
    assert first["reviewable"] is False
    assert first["reason"] == "recovery_commit_write_failed"
    assert report["resume_allowed"] is False
    assert report["next_sequence"] is None
    assert journal.journal_path(1).read_bytes() == journal_before
    assert journal.read_attempt(1)["status"] == "requesting"
    sends = []
    blocked = execute_single_attempt(
        _journal(tmp_path, plan),
        2,
        {"question_id": "Q2"},
        send_request_fn=lambda req: sends.append(req),
        trace_fetch_fn=lambda _r: {"id": "t2", "final_answer": "ok"},
    )
    assert blocked["status"] == "blocked_existing_state"
    assert sends == []

    # Retry with healthy storage succeeds idempotently from the original state.
    retry = commit_recovery(
        journal.root, plan, server_trace_lookup=lambda *_: _lookup_for(attempt)
    )
    assert retry["dispositions"][0]["disposition"] == "completed"
    assert retry["resume_allowed"] is True
    assert journal.read_attempt(1)["status"] == "completed"


def test_r1_concurrent_recovery_commits_are_serialized_and_idempotent(tmp_path):
    plan = _plan(2)
    journal = _journal(tmp_path, plan)
    attempt, _ = _persist_interrupted_unit(journal)
    barrier = threading.Barrier(2)
    results: list[dict[str, Any]] = []
    lock = threading.Lock()
    lookup_calls = {"n": 0}

    def lookup(*_args):
        lookup_calls["n"] += 1
        return _lookup_for(attempt)

    def worker():
        local = _journal(tmp_path, plan)
        barrier.wait(timeout=5)
        result = local.commit_recovered_attempt(1, server_trace_lookup=lookup)
        with lock:
            results.append(result)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
    assert len(results) == 2
    assert all(item["disposition"] == "completed" and item["reviewable"] for item in results)
    assert sorted(item["recovery_committed"] for item in results) == [False, True]
    assert lookup_calls["n"] == 1
    assert journal.read_attempt(1)["status"] == "completed"


@pytest.mark.parametrize(
    "case",
    [
        "trace_ids_conflict",
        "mixed_matches",
        "top_attempt_mismatch",
        "local_session_conflict",
        "blank_answer",
        "missing_answer",
        "server_answer_conflict",
        "server_session_conflict",
        "server_session_unknown_locally",
    ],
)
def test_r2_recovery_rejects_identity_session_and_answer_inconsistencies(tmp_path, case):
    plan = _plan(2)
    journal = _journal(tmp_path, plan)
    payload = {"question_id": "Q1"}
    attempt = journal.prepare_attempt(1, payload)
    response: Dict[str, Any] = {"answer": "ok", "session_id": "s1"}
    trace: Dict[str, Any] = {"id": "t1", "final_answer": "ok", "session_id": "s1"}
    lookup: Dict[str, Any] = {
        "status": "found",
        "trace_id": "t1",
        "attempt_id": attempt["attempt_id"],
    }
    if case == "trace_ids_conflict":
        lookup["trace_ids"] = ["t2"]
    elif case == "mixed_matches":
        lookup.update(trace_id="t2", matches=[{"id": "t1"}])
    elif case == "top_attempt_mismatch":
        lookup.update(attempt_id="att-other", matches=[{"id": "t1"}])
    elif case == "local_session_conflict":
        trace["session_id"] = "s2"
    elif case == "blank_answer":
        response["answer"] = ""
        trace["final_answer"] = ""
    elif case == "missing_answer":
        response.pop("answer")
        trace.pop("final_answer")
    elif case == "server_answer_conflict":
        lookup["answer"] = "different"
    elif case == "server_session_conflict":
        lookup["session_id"] = "s2"
    elif case == "server_session_unknown_locally":
        response.pop("session_id")
        trace.pop("session_id")
        lookup["session_id"] = "s1"
    journal.persist_evidence(1, attempt["attempt_id"], payload, response, trace)
    journal_bytes = journal.journal_path(1).read_bytes()
    request_bytes = journal.request_path(1).read_bytes()
    trace_bytes = journal.trace_path(1).read_bytes()
    result = reconcile_recovery(
        journal.root, plan, server_trace_lookup=lambda *_: lookup
    )
    first = result["dispositions"][0]
    assert first["disposition"] in ("failed", "blocked"), (case, first)
    assert first["reviewable"] is False, (case, first)
    assert result["resume_allowed"] is False, (case, result)
    assert result["next_sequence"] is None, (case, result)
    assert journal.read_attempt(1)["status"] == "requesting"
    assert journal.journal_path(1).read_bytes() == journal_bytes
    assert journal.request_path(1).read_bytes() == request_bytes
    assert journal.trace_path(1).read_bytes() == trace_bytes


@pytest.mark.parametrize(
    "case", ["blank_answer", "session_conflict", "answer_conflict", "attempt_conflict"]
)
def test_r2_normal_completion_uses_same_strict_validation(tmp_path, case):
    plan = _plan(2)
    journal = _journal(tmp_path, plan)
    payload = {"question_id": "Q1"}
    attempt = journal.prepare_attempt(1, payload)
    response: Dict[str, Any] = {"answer": "ok", "session_id": "s1"}
    trace: Dict[str, Any] = {"id": "t1", "final_answer": "ok", "session_id": "s1"}
    if case == "blank_answer":
        response["answer"] = "   "
        trace["final_answer"] = "   "
    elif case == "session_conflict":
        trace["session_id"] = "s2"
    elif case == "answer_conflict":
        trace["final_answer"] = "other"
    elif case == "attempt_conflict":
        trace["attempt_id"] = "att-other"
    with pytest.raises(EvidenceIntegrityError):
        journal.complete_attempt(1, attempt["attempt_id"], payload, response, trace)
    assert journal.read_attempt(1)["status"] == "requesting"
    report = reconcile_recovery(
        journal.root,
        plan,
        server_trace_lookup=lambda *_: _lookup_for(attempt),
    )
    assert report["dispositions"][0]["reviewable"] is False
    assert report["resume_allowed"] is False


def test_r2_valid_native_id_and_aligned_server_session_answer_recover(tmp_path):
    plan = _plan(2)
    journal = _journal(tmp_path, plan)
    payload = {"question_id": "Q1"}
    attempt = journal.prepare_attempt(1, payload)
    journal.persist_evidence(
        1,
        attempt["attempt_id"],
        payload,
        {"answer": "ok", "session_id": "s1"},
        {"id": "t-native", "final_answer": "ok", "session_id": "s1"},
    )
    lookup = {
        "status": "found",
        "id": "t-native",
        "attempt_id": attempt["attempt_id"],
        "session_id": "s1",
        "answer": "ok",
        "matches": [{"id": "t-native", "attempt_id": attempt["attempt_id"]}],
    }
    report = reconcile_recovery(journal.root, plan, server_trace_lookup=lambda *_: lookup)
    first = report["dispositions"][0]
    assert first["disposition"] == "completed"
    assert first["reviewable"] is True
    assert first["recovered_after_interruption"] is True
    assert report["resume_allowed"] is True
    assert report["next_sequence"] == 2


def test_r3_required_backend_endpoints_cannot_be_missing_or_policy_overridden(tmp_path):
    policy = _policy(tmp_path)
    snap = _snapshot(tmp_path, policy, include_endpoints=True)
    assert validate_isolation_snapshot(snap, policy)["status"] == "pass"

    missing = copy.deepcopy(snap)
    missing["containers"][0]["Config"]["Env"] = [
        item for item in missing["containers"][0]["Config"]["Env"] if not item.startswith("POSTGRES_HOST=")
    ]
    with pytest.raises(IsolationError, match="POSTGRES_HOST"):
        validate_isolation_snapshot(missing, policy)

    no_endpoints = _snapshot(tmp_path, policy)
    with pytest.raises(IsolationError, match="required backend endpoint"):
        validate_isolation_snapshot(no_endpoints, policy)

    shared = copy.deepcopy(snap)
    env = [
        item
        for item in shared["containers"][0]["Config"]["Env"]
        if not item.startswith(("POSTGRES_HOST=", "POSTGRES_PORT="))
    ] + ["POSTGRES_HOST=host.docker.internal", "POSTGRES_PORT=5433"]
    shared["containers"][0]["Config"]["Env"] = env
    with pytest.raises(IsolationError, match="POSTGRES_HOST|POSTGRES_PORT"):
        validate_isolation_snapshot(shared, policy)

    # Even if the policy itself is overridden to the shared target, reject it.
    policy["expected_backend_endpoints"] = {
        "POSTGRES_HOST": "host.docker.internal",
        "POSTGRES_PORT": "5433",
        "MILVUS_HOST": "milvus-standalone",
        "MILVUS_PORT": "19530",
        "MINIO_ENDPOINT": "minio:9000",
        "REDIS_HOST": "redis",
        "REDIS_PORT": "6379",
        "ETCD_ENDPOINTS": "http://etcd:2379",
    }
    with pytest.raises(IsolationError, match="does not map|canonical|host.docker.internal|5433"):
        validate_isolation_snapshot(shared, policy)

    dev_named = copy.deepcopy(snap)
    dev_named["containers"][0]["Config"]["Env"] = [
        item for item in dev_named["containers"][0]["Config"]["Env"] if not item.startswith("POSTGRES_HOST=")
    ] + ["POSTGRES_HOST=rag-dev-postgres"]
    with pytest.raises(IsolationError, match="POSTGRES_HOST"):
        validate_isolation_snapshot(dev_named, _policy(tmp_path))


def test_r3_compose_service_alias_mapping_is_verified(tmp_path):
    policy = _policy(tmp_path)
    project_containers = policy["expected_containers"]
    # A custom dedicated alias is accepted only when explicitly mapped to the
    # expected isolated container for that role.
    policy["compose_service_aliases"] = {"db-dedicated": project_containers["postgres"]}
    policy["expected_backend_endpoints"] = {"POSTGRES_HOST": "db-dedicated"}
    snap = _snapshot(tmp_path, policy, include_endpoints=True)
    snap["containers"][0]["Config"]["Env"] = [
        item for item in snap["containers"][0]["Config"]["Env"] if not item.startswith("POSTGRES_HOST=")
    ] + ["POSTGRES_HOST=db-dedicated"]
    assert validate_isolation_snapshot(snap, policy)["status"] == "pass"

    # Unmapped custom alias must fail.
    other_policy = _policy(tmp_path)
    other_policy["expected_backend_endpoints"] = {"POSTGRES_HOST": "db-dedicated"}
    other_snap = _snapshot(tmp_path, other_policy, include_endpoints=True)
    other_snap["containers"][0]["Config"]["Env"] = [
        item for item in other_snap["containers"][0]["Config"]["Env"] if not item.startswith("POSTGRES_HOST=")
    ] + ["POSTGRES_HOST=db-dedicated"]
    with pytest.raises(IsolationError, match="POSTGRES_HOST|does not map"):
        validate_isolation_snapshot(other_snap, other_policy)

    # Alias mapped to the wrong role container must fail.
    wrong_policy = _policy(tmp_path)
    wrong_policy["compose_service_aliases"] = {"db-dedicated": project_containers["milvus"]}
    wrong_policy["expected_backend_endpoints"] = {"POSTGRES_HOST": "db-dedicated"}
    with pytest.raises(IsolationError, match="Compose|POSTGRES_HOST|does not map|alias"):
        validate_isolation_snapshot(other_snap, wrong_policy)


def _live_fakes(tmp_path, policy, good_snapshot):
    calls = {"git": 0, "collector": 0, "collector_args": None}

    def git_verifier(worktree_root, main_repo_root, git_bin="git"):
        calls["git"] += 1
        return {
            "worktree_toplevel": worktree_root,
            "main_toplevel": main_repo_root,
            "git_dir": str(Path(main_repo_root) / ".git" / "worktrees" / "incident"),
            "git_common_dir": str(Path(main_repo_root) / ".git"),
        }

    def snapshot_collector(container_names, volume_names, *, network_names=None, docker_bin="docker"):
        calls["collector"] += 1
        calls["collector_args"] = (list(container_names), list(volume_names), list(network_names or []))
        return copy.deepcopy(good_snapshot)

    return git_verifier, snapshot_collector, calls


def test_r3_live_entry_collects_git_docker_and_binds_request_target(tmp_path):
    policy = _policy(tmp_path)
    good_snapshot = _snapshot(tmp_path, policy, include_endpoints=True)
    git_verifier, collector, calls = _live_fakes(tmp_path, policy, good_snapshot)
    report = validate_live_isolation(
        policy, git_verifier=git_verifier, snapshot_collector=collector
    )
    assert report["status"] == "pass"
    assert report["validation_mode"] == "live_docker_inspect"
    assert report["is_live_pre_run_evidence"] is True
    assert report["live_git_worktree_verified"] is True
    assert report["live_snapshot_collected"] is True
    assert calls["git"] == 1 and calls["collector"] == 1

    # The live entry does not accept a caller-supplied snapshot or mode.
    live_params = set(inspect.signature(execute_live_guarded_attempt).parameters)
    assert not ({"isolation_snapshot", "isolation_validation_mode", "validation_mode"} & live_params)
    live_validate_params = set(inspect.signature(validate_live_isolation).parameters)
    assert not ({"snapshot", "validation_mode"} & live_validate_params)

    journal = _journal(tmp_path, _plan(2))
    sends: list[str] = []

    def send(req):
        sends.append(req["question_id"])
        return {"answer": "ok", "trace_id": "t1"}

    target = {
        "instance_id": policy["expected_instance_id"],
        "project_name": policy["expected_project_name"],
        "endpoint": f"http://{policy['expected_containers']['backend']}:8000",
    }
    outcome = execute_live_guarded_attempt(
        journal,
        1,
        {"question_id": "Q1"},
        isolation_policy=policy,
        request_target=target,
        send_request_fn=send,
        trace_fetch_fn=lambda _r: {"id": "t1", "final_answer": "ok"},
        git_verifier=git_verifier,
        snapshot_collector=collector,
    )
    assert outcome["status"] == "completed", outcome
    assert outcome["reviewable"] is True
    assert outcome["isolation_status"] == "pass"
    assert outcome["isolation_validation_mode"] == "live_docker_inspect"
    assert outcome["isolation_is_live_pre_run_evidence"] is True
    assert outcome["isolation_live_git_worktree_verified"] is True
    assert outcome["isolation_live_snapshot_collected"] is True
    assert outcome["request_target_binding"]["instance_id"] == policy["expected_instance_id"]
    assert calls["git"] == 2 and calls["collector"] == 2
    assert calls["collector_args"] == (
        list(policy["expected_containers"].values()),
        list(policy["expected_volumes"].values()),
        [policy["expected_network_name"]],
    )
    assert sends == ["Q1"]
    assert journal.read_attempt(1)["status"] == "completed"


@pytest.mark.parametrize(
    "case",
    [
        "git_fail",
        "collector_fail",
        "invalid_snapshot",
        "missing_endpoints",
        "wrong_instance",
        "shared_request_target",
        "payload_instance_mismatch",
        "payload_endpoint_mismatch",
    ],
)
def test_r3_live_entry_fails_closed_with_zero_journal_and_zero_sends(tmp_path, case):
    policy = _policy(tmp_path)
    good_snapshot = _snapshot(tmp_path, policy, include_endpoints=True)
    git_verifier, collector, calls = _live_fakes(tmp_path, policy, good_snapshot)

    if case == "git_fail":
        def git_verifier(*_args, **_kwargs):
            calls["git"] += 1
            raise IsolationError("not a linked worktree")
    elif case == "collector_fail":
        def collector(*_args, **_kwargs):
            calls["collector"] += 1
            raise IsolationError("docker inspect failed")
    elif case == "invalid_snapshot":
        bad = copy.deepcopy(good_snapshot)
        bad["containers"][0]["Mounts"][0]["Source"] = str(Path(policy["main_repo_root"]) / "backend")
        def collector(*_args, **_kwargs):
            calls["collector"] += 1
            return bad
    elif case == "missing_endpoints":
        no_endpoints = _snapshot(tmp_path, policy)
        def collector(*_args, **_kwargs):
            calls["collector"] += 1
            return no_endpoints

    journal = _journal(tmp_path, _plan(2))
    sends: list[Any] = []
    payload: Dict[str, Any] = {"question_id": "Q1"}
    target: Dict[str, Any] = {
        "instance_id": policy["expected_instance_id"],
        "endpoint": f"http://{policy['expected_containers']['backend']}:8000",
    }
    if case == "wrong_instance":
        target["instance_id"] = "wrong-instance"
    elif case == "shared_request_target":
        target["endpoint"] = "http://host.docker.internal:8000"
    elif case == "payload_instance_mismatch":
        payload["instance_id"] = "wrong-instance"
    elif case == "payload_endpoint_mismatch":
        payload["endpoint"] = "http://host.docker.internal:8000"

    outcome = execute_live_guarded_attempt(
        journal,
        1,
        payload,
        isolation_policy=policy,
        request_target=target,
        send_request_fn=lambda req: sends.append(req),
        trace_fetch_fn=lambda _r: {"id": "t1", "final_answer": "ok"},
        git_verifier=git_verifier,
        snapshot_collector=collector,
    )
    assert outcome["status"] == "blocked_isolation", (case, outcome)
    assert outcome["attempted"] is False
    assert outcome["reviewable"] is False
    assert outcome["isolation_is_live_pre_run_evidence"] is False
    assert sends == []
    assert not journal.journal_path(1).exists()
    assert not journal.request_path(1).exists()
    assert not journal.trace_path(1).exists()
    assert not list(journal.journal_dir().glob("*")) if journal.journal_dir().exists() else True


def test_r3_offline_entry_cannot_be_relabeled_live_and_zero_side_effects(tmp_path):
    policy = _policy(tmp_path)
    snap = _snapshot(tmp_path, policy, include_endpoints=True)
    journal = _journal(tmp_path, _plan(2))
    sends: list[Any] = []
    outcome = execute_guarded_attempt(
        journal,
        1,
        {"question_id": "Q1"},
        isolation_snapshot=snap,
        isolation_policy=policy,
        send_request_fn=lambda req: sends.append(req),
        trace_fetch_fn=lambda _r: {"id": "t1", "final_answer": "ok"},
        isolation_validation_mode="live_docker_inspect",
    )
    assert outcome["status"] == "blocked_isolation"
    assert outcome["attempted"] is False
    assert outcome["reviewable"] is False
    assert outcome["isolation_validation_mode"] == "offline_snapshot"
    assert outcome["isolation_is_live_pre_run_evidence"] is False
    assert sends == []
    assert not journal.journal_path(1).exists()