"""Crash-safe collection attempt journal and recovery reconciliation for M3 validation.

This module addresses the seq-46 incident (2026-12-29):

* an attempt identity is made durable **before** any model request is sent;
* storage capacity is checked before an attempt is opened;
* post-response evidence is written atomically and fsynced before an attempt can
  be marked completed;
* recovery never derives a resume position from ``partial.json`` length.  It
  inspects the frozen 60-step plan, the write-ahead instance journal, the raw
  evidence files and, for every unresolved attempt, a read-only server trace
  lookup.  A sent/uncertain unit is never automatically resent.

The module is intentionally offline and dependency-free.  It does not talk to
PostgreSQL, Docker or HTTP services; callers inject the request sender, trace
fetcher and server trace lookup.  This makes all failure modes deterministic in
unit tests without touching the real experiment environment.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Mapping, Optional, Sequence

JOURNAL_SCHEMA = "m3-independent-validation-attempt-journal-v1"
RAW_REQUEST_SCHEMA = "m3-independent-validation-raw-request-v1"
RAW_TRACE_SCHEMA = "m3-independent-validation-raw-trace-v1"
RECONCILIATION_SCHEMA = "m3-independent-validation-recovery-reconciliation-v1"

TERMINAL_STATUSES = ("completed", "failed", "guard_rejected")
NON_TERMINAL_STATUSES = ("requesting",)
BLOCKING_DISPOSITIONS = ("failed", "guard_rejected", "ambiguous", "blocked")


class CollectorGuardError(RuntimeError):
    """Base class for fail-closed collection guard errors."""


class StoragePreflightError(CollectorGuardError):
    """Raised before a request when free space is below the reserved headroom."""

    def __init__(self, free_bytes: int, required_bytes: int):
        self.free_bytes = int(free_bytes)
        self.required_bytes = int(required_bytes)
        super().__init__(
            f"storage preflight failed: free={self.free_bytes} < required={self.required_bytes}"
        )


class AlreadyAttemptedError(CollectorGuardError):
    """Raised when a sequence already has a durable journal record (no resend)."""


class OrphanEvidenceError(CollectorGuardError):
    """Raised when evidence exists without a write-ahead attempt record."""


class JournalIdentityError(CollectorGuardError):
    """Raised when a journal record does not match the frozen plan identity."""


class EvidenceIntegrityError(CollectorGuardError):
    """Raised when persisted evidence is missing, malformed or tampered with."""


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_json(value: Any) -> str:
    return sha256_bytes(canonical_json_bytes(value))


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_plan_entry(entry: Mapping[str, Any]) -> Dict[str, Any]:
    """Return the immutable identity fields of one frozen execution-order step."""
    return {
        "sequence": int(entry["sequence"]),
        "pair_id": str(entry["pair_id"]),
        "question_id": str(entry["question_id"]),
        "arm_top_k": int(entry["arm_top_k"]),
        "round": int(entry["round"]),
    }


def plan_entry_sha256(entry: Mapping[str, Any]) -> str:
    return sha256_json(normalize_plan_entry(entry))


def load_execution_plan(prereg_path: Path) -> list[Dict[str, Any]]:
    """Load ``design.execution_order`` verbatim and require a contiguous 1..N plan."""
    doc = json.loads(Path(prereg_path).read_text(encoding="utf-8-sig"))
    raw_plan = doc["design"]["execution_order"]
    plan = [normalize_plan_entry(item) for item in raw_plan]
    sequences = [item["sequence"] for item in plan]
    if sequences != list(range(1, len(plan) + 1)):
        raise CollectorGuardError("frozen execution_order is not contiguous starting at 1")
    identities = [(item["pair_id"], item["arm_top_k"]) for item in plan]
    if len(set(identities)) != len(identities):
        raise CollectorGuardError("frozen execution_order contains duplicate pair/arm identity")
    return plan


class FileStore:
    """Small filesystem shim with deterministic fault-injection points for tests."""

    def exists(self, path: Path) -> bool:
        return path.exists()

    def read_bytes(self, path: Path) -> bytes:
        return path.read_bytes()

    def list_names(self, directory: Path) -> list[str]:
        if not directory.exists():
            return []
        return sorted(p.name for p in directory.iterdir())

    def _fsync_dir(self, directory: Path) -> None:
        # Directory fsync is supported on POSIX; Windows does not allow opening a
        # directory this way, so it is best-effort there.
        try:
            fd = os.open(directory, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(fd)
        except OSError:
            pass
        finally:
            os.close(fd)

    def write_json_atomic(self, path: Path, obj: Any) -> None:
        """Write JSON with temp-file + fsync + atomic replace (no partial rename)."""
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = (
            json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
        )
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
            self._fsync_dir(path.parent)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise


class CollectorJournal:
    """Write-ahead journal for one frozen validation batch."""

    def __init__(
        self,
        root: Path,
        plan: Sequence[Mapping[str, Any]],
        *,
        min_free_bytes: int = 0,
        reserved_response_bytes: int = 0,
        store: Optional[FileStore] = None,
        free_bytes_fn: Optional[Callable[[Path], int]] = None,
        clock: Callable[[], str] = _utc_now,
        attempt_id_factory: Optional[Callable[[], str]] = None,
    ):
        self.root = Path(root)
        self.plan = [normalize_plan_entry(item) for item in plan]
        self.by_sequence = {item["sequence"]: item for item in self.plan}
        if len(self.by_sequence) != len(self.plan):
            raise CollectorGuardError("plan contains duplicate sequence numbers")
        if self.by_sequence and sorted(self.by_sequence) != list(
            range(1, len(self.plan) + 1)
        ):
            raise CollectorGuardError("plan must be contiguous from 1")
        self.min_free_bytes = int(min_free_bytes)
        self.reserved_response_bytes = int(reserved_response_bytes)
        self.store = store or FileStore()
        self._free_bytes_fn = free_bytes_fn
        self._clock = clock
        self._attempt_id_factory = attempt_id_factory or (
            lambda: f"att-{secrets.token_hex(16)}"
        )

    # ------------------------------------------------------------------ paths
    def journal_dir(self) -> Path:
        return self.root / "journal"

    def journal_path(self, sequence: int) -> Path:
        return self.journal_dir() / f"seq-{sequence:02d}.json"

    def request_path(self, sequence: int) -> Path:
        return self.root / "raw" / "requests" / f"seq-{sequence:02d}.json"

    def trace_path(self, sequence: int) -> Path:
        return self.root / "raw" / "traces" / f"seq-{sequence:02d}.json"

    # --------------------------------------------------------------- storage
    def free_bytes(self) -> int:
        if self._free_bytes_fn is not None:
            probe = self.root if self.root.exists() else self.root.parent
            # Walk up to an existing parent so preflight still works before the
            # evidence directory has been created.
            while not probe.exists() and probe.parent != probe:
                probe = probe.parent
            return int(self._free_bytes_fn(probe))
        probe = self.root
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        return int(shutil.disk_usage(probe).free)

    def required_free_bytes(self) -> int:
        return self.min_free_bytes + self.reserved_response_bytes

    def check_storage_preflight(self) -> int:
        free = self.free_bytes()
        required = self.required_free_bytes()
        if free < required:
            raise StoragePreflightError(free, required)
        return free

    # --------------------------------------------------------------- journal
    def read_attempt(self, sequence: int) -> Optional[Dict[str, Any]]:
        path = self.journal_path(sequence)
        if not self.store.exists(path):
            return None
        return json.loads(self.store.read_bytes(path).decode("utf-8"))

    def prepare_attempt(self, sequence: int, request_payload: Mapping[str, Any]) -> Dict[str, Any]:
        """Persist a durable attempt identity BEFORE the caller sends a request.

        Any failure here (including ENOSPC) propagates, so the caller must not
        send the request.  A sequence with an existing journal record or orphan
        raw evidence can never be attempted again.
        """
        if sequence not in self.by_sequence:
            raise CollectorGuardError(f"sequence {sequence} is not in the frozen plan")
        entry = self.by_sequence[sequence]
        self.check_storage_preflight()
        if self.store.exists(self.journal_path(sequence)):
            raise AlreadyAttemptedError(f"sequence {sequence} already has an attempt journal")
        if self.store.exists(self.request_path(sequence)) or self.store.exists(
            self.trace_path(sequence)
        ):
            raise OrphanEvidenceError(
                f"sequence {sequence} has raw evidence without an attempt journal"
            )
        record = {
            "schema": JOURNAL_SCHEMA,
            "status": "requesting",
            "sequence": sequence,
            "plan_entry": entry,
            "plan_identity_sha256": plan_entry_sha256(entry),
            "attempt_id": self._attempt_id_factory(),
            "request_sha256": sha256_json(request_payload),
            "prepared_at": self._clock(),
        }
        self.store.write_json_atomic(self.journal_path(sequence), record)
        return record

    def _load_requesting_attempt(self, sequence: int, attempt_id: str) -> Dict[str, Any]:
        record = self.read_attempt(sequence)
        if record is None:
            raise JournalIdentityError(f"sequence {sequence} has no attempt journal")
        if record.get("schema") != JOURNAL_SCHEMA or record.get("sequence") != sequence:
            raise JournalIdentityError(f"sequence {sequence} journal header mismatch")
        if record.get("attempt_id") != attempt_id:
            raise JournalIdentityError(f"sequence {sequence} attempt_id mismatch")
        if record.get("plan_identity_sha256") != plan_entry_sha256(self.by_sequence[sequence]):
            raise JournalIdentityError(f"sequence {sequence} frozen plan identity mismatch")
        if record.get("status") != "requesting":
            raise AlreadyAttemptedError(
                f"sequence {sequence} is already terminal: {record.get('status')}"
            )
        return record

    def persist_evidence(
        self,
        sequence: int,
        attempt_id: str,
        request_payload: Mapping[str, Any],
        response_payload: Any,
        trace_payload: Any,
    ) -> Dict[str, str]:
        """Atomically persist raw request and trace evidence.

        The caller must have already received the response.  If this raises
        (for example ENOSPC), the durable journal remains ``requesting``; the
        caller must stop and must never resend this sequence.
        """
        self._load_requesting_attempt(sequence, attempt_id)
        entry = self.by_sequence[sequence]
        recorded_at = self._clock()
        request_doc = {
            "schema": RAW_REQUEST_SCHEMA,
            "sequence": sequence,
            "attempt_id": attempt_id,
            "plan_entry": entry,
            "request": request_payload,
            "recorded_at": recorded_at,
        }
        trace_doc = {
            "schema": RAW_TRACE_SCHEMA,
            "sequence": sequence,
            "attempt_id": attempt_id,
            "plan_entry": entry,
            "response": response_payload,
            "trace": trace_payload,
            "recorded_at": recorded_at,
        }
        request_file = self.request_path(sequence)
        trace_file = self.trace_path(sequence)
        self.store.write_json_atomic(request_file, request_doc)
        self.store.write_json_atomic(trace_file, trace_doc)
        return {
            "request": sha256_bytes(self.store.read_bytes(request_file)),
            "trace": sha256_bytes(self.store.read_bytes(trace_file)),
        }

    def complete_attempt(
        self,
        sequence: int,
        attempt_id: str,
        request_payload: Mapping[str, Any],
        response_payload: Any,
        trace_payload: Any,
    ) -> Dict[str, Any]:
        """Persist evidence, then atomically commit the completed journal entry."""
        self._load_requesting_attempt(sequence, attempt_id)
        digests = self.persist_evidence(
            sequence, attempt_id, request_payload, response_payload, trace_payload
        )
        record = self._load_requesting_attempt(sequence, attempt_id)
        record.update(
            {
                "status": "completed",
                "completed_at": self._clock(),
                "evidence_sha256": digests,
            }
        )
        self.store.write_json_atomic(self.journal_path(sequence), record)
        return record

    def mark_terminal(
        self,
        sequence: int,
        attempt_id: str,
        status: str,
        *,
        reason: Optional[str] = None,
        extra: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        if status not in ("failed", "guard_rejected"):
            raise CollectorGuardError(f"unsupported terminal status: {status}")
        record = self._load_requesting_attempt(sequence, attempt_id)
        record.update(
            {
                "status": status,
                "finished_at": self._clock(),
                "reason": reason,
            }
        )
        if extra:
            record["extra"] = dict(extra)
        self.store.write_json_atomic(self.journal_path(sequence), record)
        return record


def execute_single_attempt(
    journal: CollectorJournal,
    sequence: int,
    request_payload: Mapping[str, Any],
    *,
    send_request_fn: Callable[[Mapping[str, Any]], Any],
    trace_fetch_fn: Callable[[Any], Any],
    guard_fn: Optional[Callable[[Any, Any], None]] = None,
) -> Dict[str, Any]:
    """Run one planned unit with fail-closed semantics and at most one send.

    Failure classes:
    * storage preflight / journal write failure -> ``blocked_storage``, no send;
    * already-attempted / orphan evidence -> stopped before any send;
    * transport exception (including lost response) -> ``ambiguous``, journal
      remains ``requesting`` and recovery must consult server traces;
    * guard rejection -> durably checkpointed as ``guard_rejected``;
    * response received but evidence/journal write fails (ENOSPC) -> ``failed``
      and non-reviewable; the pre-send journal still proves the attempt;
    * success -> durable ``completed`` record.
    """
    try:
        attempt = journal.prepare_attempt(sequence, request_payload)
    except StoragePreflightError as exc:
        return {
            "sequence": sequence,
            "status": "blocked_storage",
            "attempted": False,
            "reviewable": False,
            "reason": "storage_preflight_failed",
            "free_bytes": exc.free_bytes,
            "required_bytes": exc.required_bytes,
        }
    except (AlreadyAttemptedError, OrphanEvidenceError, JournalIdentityError) as exc:
        return {
            "sequence": sequence,
            "status": "blocked_existing_state",
            "attempted": True,
            "reviewable": False,
            "reason": type(exc).__name__,
            "detail": str(exc),
        }
    except OSError as exc:
        # Journal itself could not be persisted; nothing was sent.
        return {
            "sequence": sequence,
            "status": "blocked_storage",
            "attempted": False,
            "reviewable": False,
            "reason": "attempt_journal_persist_failed",
            "error_errno": exc.errno,
        }

    attempt_id = attempt["attempt_id"]
    try:
        response_payload = send_request_fn(request_payload)
    except Exception as exc:  # network timeout / reset / response lost
        return {
            "sequence": sequence,
            "status": "ambiguous",
            "attempted": True,
            "reviewable": False,
            "reason": "response_not_received",
            "attempt_id": attempt_id,
            "detail": type(exc).__name__,
            "resend_allowed": False,
        }

    try:
        trace_payload = trace_fetch_fn(response_payload)
    except Exception as exc:
        return {
            "sequence": sequence,
            "status": "ambiguous",
            "attempted": True,
            "reviewable": False,
            "reason": "trace_fetch_failed_after_response",
            "attempt_id": attempt_id,
            "detail": type(exc).__name__,
            "resend_allowed": False,
        }

    trace_id = None
    if isinstance(trace_payload, Mapping):
        trace_id = trace_payload.get("trace_id")

    if guard_fn is not None:
        try:
            guard_fn(response_payload, trace_payload)
        except Exception as exc:
            try:
                journal.mark_terminal(
                    sequence,
                    attempt_id,
                    "guard_rejected",
                    reason=f"{type(exc).__name__}: {exc}",
                )
            except Exception as checkpoint_exc:
                return {
                    "sequence": sequence,
                    "status": "failed",
                    "attempted": True,
                    "reviewable": False,
                    "reason": "guard_rejected_checkpoint_failed",
                    "attempt_id": attempt_id,
                    "trace_id": trace_id,
                    "error_errno": getattr(checkpoint_exc, "errno", None),
                    "resend_allowed": False,
                }
            return {
                "sequence": sequence,
                "status": "guard_rejected",
                "attempted": True,
                "reviewable": False,
                "reason": "guard_rejected",
                "attempt_id": attempt_id,
                "trace_id": trace_id,
                "resend_allowed": False,
            }

    try:
        record = journal.complete_attempt(
            sequence,
            attempt_id,
            request_payload,
            response_payload,
            trace_payload,
        )
    except Exception as exc:
        return {
            "sequence": sequence,
            "status": "failed",
            "attempted": True,
            "reviewable": False,
            "reason": "response_evidence_persist_failed",
            "attempt_id": attempt_id,
            "trace_id": trace_id,
            "error_errno": getattr(exc, "errno", None),
            "resend_allowed": False,
        }
    return {
        "sequence": sequence,
        "status": "completed",
        "attempted": True,
        "reviewable": True,
        "attempt_id": attempt_id,
        "trace_id": trace_id,
        "journal_status": record["status"],
    }


def _normalize_server_lookup(result: Any) -> Dict[str, Any]:
    if result is None:
        return {"status": "not_found", "trace_id": None}
    if not isinstance(result, Mapping):
        return {"status": "error", "trace_id": None, "detail": "non-mapping lookup result"}
    status = str(result.get("status", ""))
    if status not in ("found", "not_found", "error"):
        return {"status": "error", "trace_id": None, "detail": "invalid lookup status"}
    return {"status": status, "trace_id": result.get("trace_id")}


def _read_json_file(store: FileStore, path: Path) -> Optional[Dict[str, Any]]:
    if not store.exists(path):
        return None
    try:
        value = json.loads(store.read_bytes(path).decode("utf-8"))
    except Exception:
        return None
    return value if isinstance(value, dict) else None


def _evidence_status(
    journal: CollectorJournal,
    sequence: int,
    attempt_id: str,
    *,
    expected_trace_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Inspect raw evidence files for a requesting attempt (read-only)."""
    request_doc = _read_json_file(journal.store, journal.request_path(sequence))
    trace_doc = _read_json_file(journal.store, journal.trace_path(sequence))
    request_ok = (
        isinstance(request_doc, dict)
        and request_doc.get("schema") == RAW_REQUEST_SCHEMA
        and request_doc.get("attempt_id") == attempt_id
        and request_doc.get("sequence") == sequence
    )
    trace_ok = (
        isinstance(trace_doc, dict)
        and trace_doc.get("schema") == RAW_TRACE_SCHEMA
        and trace_doc.get("attempt_id") == attempt_id
        and trace_doc.get("sequence") == sequence
    )
    evidence_trace_id = None
    if trace_ok:
        trace_obj = trace_doc.get("trace")
        if isinstance(trace_obj, dict):
            evidence_trace_id = trace_obj.get("trace_id")
    if expected_trace_id is not None and evidence_trace_id is not None:
        trace_ok = trace_ok and evidence_trace_id == expected_trace_id
    return {
        "request_exists": journal.store.exists(journal.request_path(sequence)),
        "trace_exists": journal.store.exists(journal.trace_path(sequence)),
        "request_ok": request_ok,
        "trace_ok": trace_ok,
        "evidence_trace_id": evidence_trace_id,
    }


def reconcile_recovery(
    root: Path,
    plan: Sequence[Mapping[str, Any]],
    *,
    server_trace_lookup: Callable[[Mapping[str, Any], Mapping[str, Any]], Any],
    store: Optional[FileStore] = None,
) -> Dict[str, Any]:
    """Reconcile a batch state from journal + evidence + server trace lookup.

    ``partial.json`` is deliberately not an input and its line count can never
    decide a resume position.  The lookup callback must be read-only and should
    only return trace identifiers; it is never used to reconstruct raw SSE data.
    """
    journal = CollectorJournal(root, plan, store=store)
    dispositions: list[Dict[str, Any]] = []
    saw_attempt_gap = False
    missing_seen = False

    for entry in journal.plan:
        sequence = entry["sequence"]
        base = {
            "sequence": sequence,
            "pair_id": entry["pair_id"],
            "question_id": entry["question_id"],
            "arm_top_k": entry["arm_top_k"],
            "round": entry["round"],
            "attempted": False,
            "reviewable": False,
            "attempt_id": None,
            "trace_id": None,
            "server_trace_lookup": "not_queried",
        }
        record = journal.read_attempt(sequence)
        if record is None:
            orphan = journal.store.exists(journal.request_path(sequence)) or journal.store.exists(
                journal.trace_path(sequence)
            )
            if orphan:
                if missing_seen:
                    saw_attempt_gap = True
                dispositions.append(
                    {
                        **base,
                        "disposition": "blocked",
                        "attempted": True,
                        "reason": "orphan_evidence_without_attempt_journal",
                    }
                )
            else:
                missing_seen = True
                dispositions.append({**base, "disposition": "not_run", "reason": "no_attempt_record"})
            continue

        if missing_seen:
            saw_attempt_gap = True
        attempt_id = record.get("attempt_id")
        base["attempt_id"] = attempt_id
        if (
            record.get("schema") != JOURNAL_SCHEMA
            or record.get("sequence") != sequence
            or record.get("plan_identity_sha256") != plan_entry_sha256(entry)
            or not isinstance(attempt_id, str)
            or record.get("plan_entry") != entry
        ):
            dispositions.append(
                {
                    **base,
                    "disposition": "blocked",
                    "attempted": True,
                    "reason": "journal_identity_mismatch",
                }
            )
            continue

        status = record.get("status")
        if status == "completed":
            digests = record.get("evidence_sha256") or {}
            try:
                request_hash = sha256_bytes(journal.store.read_bytes(journal.request_path(sequence)))
                trace_hash = sha256_bytes(journal.store.read_bytes(journal.trace_path(sequence)))
            except OSError:
                request_hash = trace_hash = None
            if request_hash == digests.get("request") and trace_hash == digests.get("trace"):
                dispositions.append(
                    {
                        **base,
                        "disposition": "completed",
                        "attempted": True,
                        "reviewable": True,
                        "server_trace_lookup": "not_queried",
                    }
                )
            else:
                dispositions.append(
                    {
                        **base,
                        "disposition": "blocked",
                        "attempted": True,
                        "reason": "completed_evidence_missing_or_digest_mismatch",
                    }
                )
        elif status in ("failed", "guard_rejected"):
            dispositions.append(
                {
                    **base,
                    "disposition": status,
                    "attempted": True,
                    "reviewable": False,
                    "reason": record.get("reason"),
                }
            )
        elif status == "requesting":
            try:
                lookup = _normalize_server_lookup(server_trace_lookup(entry, record))
            except Exception as exc:
                lookup = {"status": "error", "trace_id": None, "detail": type(exc).__name__}
            base["server_trace_lookup"] = lookup["status"]
            if lookup.get("trace_id"):
                base["trace_id"] = lookup["trace_id"]
            evidence = _evidence_status(
                journal,
                sequence,
                attempt_id,
                expected_trace_id=lookup.get("trace_id"),
            )
            if lookup["status"] == "found":
                if evidence["request_ok"] and evidence["trace_ok"]:
                    # Both raw files survived a crash before journal commit.
                    dispositions.append(
                        {
                            **base,
                            "disposition": "completed",
                            "attempted": True,
                            "reviewable": True,
                            "recovered_after_interruption": True,
                        }
                    )
                else:
                    dispositions.append(
                        {
                            **base,
                            "disposition": "failed",
                            "attempted": True,
                            "reviewable": False,
                            "reason": "response_received_evidence_persist_failed",
                            "trace_id": lookup.get("trace_id") or evidence.get("evidence_trace_id"),
                        }
                    )
            elif lookup["status"] == "not_found":
                dispositions.append(
                    {
                        **base,
                        "disposition": "ambiguous",
                        "attempted": True,
                        "reviewable": False,
                        "reason": "send_state_uncertain_no_server_trace",
                    }
                )
            else:
                dispositions.append(
                    {
                        **base,
                        "disposition": "ambiguous",
                        "attempted": True,
                        "reviewable": False,
                        "reason": "server_trace_lookup_unavailable",
                    }
                )
        else:
            dispositions.append(
                {
                    **base,
                    "disposition": "blocked",
                    "attempted": True,
                    "reason": f"unknown_journal_status:{status}",
                }
            )

    counts = {
        "planned_denominator": len(plan),
        "completed": 0,
        "failed": 0,
        "guard_rejected": 0,
        "not_run": 0,
        "ambiguous": 0,
        "blocked": 0,
    }
    for item in dispositions:
        counts[item["disposition"]] = counts.get(item["disposition"], 0) + 1

    blocking = [
        item
        for item in dispositions
        if (
            item["disposition"] in ("failed", "guard_rejected", "ambiguous")
            or item["disposition"].startswith("blocked")
        )
    ]
    if blocking:
        first = blocking[0]
        resume_allowed = False
        next_sequence = None
        stop_reason = f"sequence_{first['sequence']}_{first['disposition']}:{first.get('reason') or ''}"
    elif saw_attempt_gap:
        resume_allowed = False
        next_sequence = None
        stop_reason = "non_contiguous_attempt_order"
    else:
        first_not_run = next(
            (item["sequence"] for item in dispositions if item["disposition"] == "not_run"),
            None,
        )
        if first_not_run is None:
            resume_allowed = False
            next_sequence = None
            stop_reason = "all_planned_units_completed"
        else:
            resume_allowed = True
            next_sequence = first_not_run
            stop_reason = None

    return {
        "schema": RECONCILIATION_SCHEMA,
        "planned_denominator": len(plan),
        "counts": counts,
        "resume_allowed": resume_allowed,
        "next_sequence": next_sequence,
        "stop_reason": stop_reason,
        "this_report_grants_collection": False,
        "official_metrics": False,
        "partial_file_used": False,
        "dispositions": dispositions,
    }