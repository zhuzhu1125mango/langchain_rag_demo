"""Joint fail-closed entry points joining isolation guard and collection journal.

Two entry points are deliberately separated:

* ``execute_guarded_attempt`` is an **offline simulation** entry.  It validates
  a supplied snapshot with the offline validator; caller labels can never make
  that snapshot count as live pre-run evidence.
* ``execute_live_guarded_attempt`` is the **live** entry.  It never accepts a
  snapshot or a mode string; it runs live git worktree verification, collects
  Docker inspect evidence itself, and binds the actual request target/instance
  to the isolation policy before the journal can send anything.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Mapping, Optional

try:  # imported as scripts.m3_guarded_collection (normal test/package mode)
    from .m3_experiment_isolation_guard import (
        IsolationError,
        validate_isolation_snapshot,
        validate_live_isolation,
        validate_request_payload_binding,
        validate_request_target_binding,
    )
    from .m3_validation_collection_guard import CollectorJournal, execute_single_attempt
except ImportError:  # direct execution with backend/scripts on sys.path
    from m3_experiment_isolation_guard import (
        IsolationError,
        validate_isolation_snapshot,
        validate_live_isolation,
        validate_request_payload_binding,
        validate_request_target_binding,
    )
    from m3_validation_collection_guard import CollectorJournal, execute_single_attempt


def _blocked_isolation(sequence: int, detail: str, *, live_entry: bool) -> Dict[str, Any]:
    return {
        "sequence": sequence,
        "status": "blocked_isolation",
        "attempted": False,
        "reviewable": False,
        "reason": "live_isolation_validation_failed" if live_entry else "isolation_validation_failed",
        "detail": detail,
        "resend_allowed": False,
        "isolation_status": "blocked",
        "isolation_validation_mode": "live_docker_inspect" if live_entry else "offline_snapshot",
        "isolation_is_live_pre_run_evidence": False,
        "isolation_live_git_worktree_verified": False,
        "isolation_live_snapshot_collected": False,
    }


def execute_guarded_attempt(
    journal: CollectorJournal,
    sequence: int,
    request_payload: Mapping[str, Any],
    *,
    isolation_snapshot: Mapping[str, Any],
    isolation_policy: Mapping[str, Any],
    send_request_fn: Callable[[Mapping[str, Any]], Any],
    trace_fetch_fn: Callable[[Any], Any],
    guard_fn: Optional[Callable[[Any, Any], None]] = None,
    isolation_validation_mode: str = "offline_snapshot",
) -> Dict[str, Any]:
    """Offline simulation entry: validate offline snapshot first.

    If validation fails (including any attempt to pass a live label), perform
    zero journal writes and zero sends.  A success here is always marked as
    offline fixture evidence, never as live pre-run evidence.
    """
    try:
        isolation_report = validate_isolation_snapshot(
            isolation_snapshot,
            isolation_policy,
            validation_mode=isolation_validation_mode,
        )
    except IsolationError as exc:
        return _blocked_isolation(sequence, str(exc), live_entry=False)
    result = execute_single_attempt(
        journal,
        sequence,
        request_payload,
        send_request_fn=send_request_fn,
        trace_fetch_fn=trace_fetch_fn,
        guard_fn=guard_fn,
    )
    result = dict(result)
    result["isolation_status"] = isolation_report["status"]
    result["isolation_validation_mode"] = isolation_report["validation_mode"]
    result["isolation_is_live_pre_run_evidence"] = False
    result["isolation_live_git_worktree_verified"] = False
    result["isolation_live_snapshot_collected"] = False
    return result


def execute_live_guarded_attempt(
    journal: CollectorJournal,
    sequence: int,
    request_payload: Mapping[str, Any],
    *,
    isolation_policy: Mapping[str, Any],
    request_target: Mapping[str, Any],
    send_request_fn: Callable[[Mapping[str, Any]], Any],
    trace_fetch_fn: Callable[[Any], Any],
    guard_fn: Optional[Callable[[Any, Any], None]] = None,
    docker_bin: str = "docker",
    git_bin: str = "git",
    snapshot_collector: Optional[Any] = None,
    git_verifier: Optional[Any] = None,
) -> Dict[str, Any]:
    """Live entry: collect isolation evidence and bind request target now.

    The caller cannot provide a snapshot or validation-mode string.  Git
    worktree verification, Docker inspect collection, snapshot validation and
    request target/instance binding all happen in this invocation before the
    journal is prepared or any request is sent.  Failure yields zero journal
    writes and zero sends.
    """
    try:
        isolation_report = validate_live_isolation(
            isolation_policy,
            snapshot_collector=snapshot_collector,
            git_verifier=git_verifier,
            docker_bin=docker_bin,
            git_bin=git_bin,
        )
        target_binding = validate_request_target_binding(isolation_policy, request_target)
        validate_request_payload_binding(request_payload, isolation_policy, target_binding)
    except Exception as exc:
        return _blocked_isolation(sequence, str(exc), live_entry=True)
    result = execute_single_attempt(
        journal,
        sequence,
        request_payload,
        send_request_fn=send_request_fn,
        trace_fetch_fn=trace_fetch_fn,
        guard_fn=guard_fn,
    )
    result = dict(result)
    result["isolation_status"] = isolation_report["status"]
    result["isolation_validation_mode"] = isolation_report["validation_mode"]
    result["isolation_is_live_pre_run_evidence"] = bool(
        isolation_report.get("is_live_pre_run_evidence") is True
        and isolation_report.get("live_git_worktree_verified") is True
        and isolation_report.get("live_snapshot_collected") is True
    )
    result["isolation_live_git_worktree_verified"] = True
    result["isolation_live_snapshot_collected"] = True
    result["request_target_binding"] = target_binding
    return result
