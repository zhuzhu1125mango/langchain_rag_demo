"""Deterministic counterexamples for M3 collector reliability and isolation.

No network, Docker daemon, database, model, Redis or real evidence directory is
touched.  All tests use pytest tmp_path and injected senders/lookups.
"""
from __future__ import annotations

import errno
import json
from pathlib import Path
from typing import Any, Dict, Mapping

import pytest

from scripts.m3_experiment_isolation_guard import (
    IsolationError,
    validate_isolation_snapshot,
)
from scripts.m3_validation_collection_guard import (
    AlreadyAttemptedError,
    CollectorJournal,
    FileStore,
    StoragePreflightError,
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

    return CollectorJournal(
        tmp_path / "batch",
        plan or _plan(),
        free_bytes_fn=lambda _p: 10**12,
        clock=lambda: "2026-12-29T12:00:00+00:00",
        attempt_id_factory=attempt_id,
        **kwargs,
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
    assert _run_ok(journal, 2, "t2")["status"] == "completed"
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


def _snapshot(tmp_path: Path, policy: Mapping[str, Any]) -> dict[str, Any]:
    wt = Path(policy["worktree_root"])
    project = policy["expected_containers"]
    names = policy["expected_containers"]
    network = policy["expected_network_name"]
    volumes = policy["expected_volumes"]
    containers = [
        _container_doc(
            names["backend"],
            env=[f"APP_INSTANCE_ID={policy['expected_instance_id']}"],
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
    volume_docs = [
        {"Name": name, "Labels": {"com.docker.compose.project": policy["expected_project_name"]}}
        for name in volumes.values()
    ]
    return {"containers": containers, "volumes": volume_docs}


def test_isolation_guard_accepts_dedicated_worktree_and_volumes(tmp_path):
    policy = _policy(tmp_path)
    report = validate_isolation_snapshot(_snapshot(tmp_path, policy), policy)
    assert report["status"] == "pass"
    assert report["isolation_validated"] is True
    assert report["launched_or_deleted_anything"] is False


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
    snap = _snapshot(tmp_path, policy)
    snap["containers"][-1]["Mounts"] = [
        {"Type": "volume", "Name": policy["expected_volumes"]["redis"], "Destination": "/data"}
    ]
    assert validate_isolation_snapshot(snap, policy)["status"] == "pass"