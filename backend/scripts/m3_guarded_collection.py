"""Joint fail-closed entry point joining isolation guard and collection journal.

This module exists so collection cannot send before the isolation snapshot has
been validated, and so the integration is exercised by offline tests rather
than only testing each guard in isolation.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Mapping, Optional

try:  # imported as scripts.m3_guarded_collection (normal test/package mode)
    from .m3_experiment_isolation_guard import IsolationError, validate_isolation_snapshot
    from .m3_validation_collection_guard import CollectorJournal, execute_single_attempt
except ImportError:  # direct execution with backend/scripts on sys.path
    from m3_experiment_isolation_guard import IsolationError, validate_isolation_snapshot
    from m3_validation_collection_guard import CollectorJournal, execute_single_attempt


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
    """Validate isolation first; if it fails, perform zero journal writes/sends."""
    try:
        isolation_report = validate_isolation_snapshot(
            isolation_snapshot,
            isolation_policy,
            validation_mode=isolation_validation_mode,
        )
    except IsolationError as exc:
        return {
            "sequence": sequence,
            "status": "blocked_isolation",
            "attempted": False,
            "reviewable": False,
            "reason": "isolation_validation_failed",
            "detail": str(exc),
            "resend_allowed": False,
        }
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
    return result