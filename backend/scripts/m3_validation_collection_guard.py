"""Crash-safe collection journal and recovery reconciliation for M3 validation.

This module addresses the seq-46 incident (2026-12-29) and PR #136 review:

* an attempt identity is made durable **before** any model request is sent;
* a cross-process + cross-thread batch lock and exclusive-create journal prevent
  two senders for the same planned unit;
* the next unit can only start after every previous unit is a valid ``completed``
  record and no later unit exists (unknown/failed/gap states block sending);
* storage capacity is preflighted with explicit conservative defaults and
  separate checks for every configured write path;
* raw request/response/trace evidence is written atomically and validated by one
  shared validation path for both normal completion and interruption recovery;
* recovery never derives a resume position from ``partial.json`` length; it
  inspects the frozen plan, journal, evidence digests and a read-only server
  trace lookup.  Sent/ambiguous units are never automatically resent.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Sequence

JOURNAL_SCHEMA = "m3-independent-validation-attempt-journal-v1"
RAW_REQUEST_SCHEMA = "m3-independent-validation-raw-request-v1"
RAW_TRACE_SCHEMA = "m3-independent-validation-raw-trace-v1"
RECONCILIATION_SCHEMA = "m3-independent-validation-recovery-reconciliation-v1"

# Explicit conservative defaults.  Capacity protection must never default to 0.
DEFAULT_MIN_FREE_BYTES = 512 * 1024 * 1024
DEFAULT_RESERVED_RESPONSE_BYTES = 16 * 1024 * 1024

TERMINAL_STATUSES = ("completed", "failed", "guard_rejected")
NON_TERMINAL_STATUSES = ("requesting",)
BLOCKING_DISPOSITIONS = ("failed", "guard_rejected", "ambiguous", "blocked")


class CollectorGuardError(RuntimeError):
    """Base class for fail-closed collection guard errors."""


class CollectorGuardConfigError(CollectorGuardError):
    """Raised for missing/invalid capacity or lock configuration."""


class StoragePreflightError(CollectorGuardError):
    """Raised before a request when free space is below the reserved headroom."""

    def __init__(
        self,
        free_bytes: Optional[int],
        required_bytes: int,
        *,
        path: Optional[str] = None,
        reason: str = "insufficient_free_space",
    ):
        self.free_bytes = free_bytes
        self.required_bytes = int(required_bytes)
        self.path = path
        self.reason = reason
        super().__init__(
            f"storage preflight failed at {path or 'primary path'}: "
            f"free={free_bytes} required={self.required_bytes} ({reason})"
        )


class AlreadyAttemptedError(CollectorGuardError):
    """Raised when a sequence already has a durable journal record (no resend)."""


class AttemptOrderError(CollectorGuardError):
    """Raised when previous/future frozen-plan state forbids this send."""


class OrphanEvidenceError(CollectorGuardError):
    """Raised when evidence exists without a write-ahead attempt record."""


class JournalIdentityError(CollectorGuardError):
    """Raised when a journal record does not match the frozen plan identity."""


class EvidenceIntegrityError(CollectorGuardError):
    """Raised when evidence is missing, empty, mismatched or tampered with."""

    def __init__(self, code: str, detail: str = ""):
        self.code = code
        super().__init__(f"{code}: {detail}" if detail else code)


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

    @staticmethod
    def _json_payload(obj: Any) -> bytes:
        return (
            json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")

    def write_json_atomic(self, path: Path, obj: Any) -> None:
        """Write JSON with temp-file + fsync + atomic replace (for updates)."""
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = self._json_payload(obj)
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

    def write_json_exclusive(self, path: Path, obj: Any) -> None:
        """Create a new JSON file with O_EXCL; never overwrite an existing one."""
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = self._json_payload(obj)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        fd = os.open(path, flags, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            self._fsync_dir(path.parent)
        except BaseException:
            # Keep any partial exclusive file in place: a later attempt must
            # see the occupied path and stop rather than overwrite/resend.
            raise


_ROOT_THREAD_LOCKS: Dict[str, threading.RLock] = {}
_ROOT_THREAD_LOCKS_GUARD = threading.Lock()


def _thread_lock_for(root: Path) -> threading.RLock:
    key = os.path.normcase(os.path.abspath(str(root)))
    with _ROOT_THREAD_LOCKS_GUARD:
        lock = _ROOT_THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _ROOT_THREAD_LOCKS[key] = lock
        return lock


class _BatchLock:
    """Thread + OS file lock for a batch directory (inter-process exclusion)."""

    def __init__(self, root: Path, timeout: float):
        self.root = root
        self.timeout = float(timeout)
        self.lock_path = root / ".collector.lock"
        self._thread_lock: Optional[threading.RLock] = None
        self._handle = None

    def __enter__(self):
        self.root.mkdir(parents=True, exist_ok=True)
        self._thread_lock = _thread_lock_for(self.root)
        if not self._thread_lock.acquire(timeout=self.timeout):
            raise CollectorGuardError("timed out acquiring process-local batch lock")
        try:
            self._handle = open(self.lock_path, "a+b")
            self._handle.seek(0, os.SEEK_END)
            if self._handle.tell() == 0:
                self._handle.write(b"\0")
                self._handle.flush()
            deadline = time.monotonic() + self.timeout
            while True:
                try:
                    self._try_lock()
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise CollectorGuardError(
                            f"timed out acquiring inter-process batch lock: {self.lock_path}"
                        )
                    time.sleep(0.01)
            return self
        except BaseException:
            self._release_handle()
            if self._thread_lock is not None:
                self._thread_lock.release()
            raise

    def _try_lock(self) -> None:
        self._handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(self._handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(self) -> None:
        if self._handle is None:
            return
        try:
            self._handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass

    def _release_handle(self) -> None:
        if self._handle is not None:
            self._unlock()
            try:
                self._handle.close()
            except OSError:
                pass
            self._handle = None

    def __exit__(self, exc_type, exc, tb):
        self._release_handle()
        if self._thread_lock is not None:
            self._thread_lock.release()
            self._thread_lock = None
        return False


def _validate_capacity_value(name: str, value: Optional[int], default: int) -> int:
    if value is None:
        return int(default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise CollectorGuardConfigError(f"{name} must be a positive integer, got {value!r}")
    if value <= 0:
        raise CollectorGuardConfigError(f"{name} must be > 0, got {value!r}")
    return int(value)


def _has_non_empty_content(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, (Mapping, list, tuple, str, bytes)):
        return len(value) > 0
    return False


_TRACE_ID_FIELDS = ("id", "trace_id")
_ATTEMPT_ID_FIELDS = ("attempt_id", "attempt")
_SESSION_ID_FIELDS = ("session_id", "session")
_ANSWER_FIELDS = ("final_answer", "answer", "content", "text")


def _extract_trace_id(trace_payload: Any) -> str:
    if not isinstance(trace_payload, Mapping) or len(trace_payload) == 0:
        raise EvidenceIntegrityError("invalid_trace", "trace payload is missing or empty")
    ids: list[str] = []
    for key in _TRACE_ID_FIELDS:
        if key in trace_payload:
            value = trace_payload[key]
            if not isinstance(value, str) or not value.strip():
                raise EvidenceIntegrityError(
                    "trace_id_invalid", f"trace payload field {key!r} must be a non-empty string"
                )
            ids.append(value.strip())
    if "trace_ids" in trace_payload:
        trace_ids = trace_payload["trace_ids"]
        if not isinstance(trace_ids, list) or len(trace_ids) != 1:
            raise EvidenceIntegrityError(
                "trace_id_conflict", "trace payload trace_ids must contain exactly one id"
            )
        value = trace_ids[0]
        if not isinstance(value, str) or not value.strip():
            raise EvidenceIntegrityError(
                "trace_id_invalid", "trace payload trace_ids[0] must be a non-empty string"
            )
        ids.append(value.strip())
    if not ids:
        raise EvidenceIntegrityError("trace_id_missing", "trace payload has neither id nor trace_id")
    if len(set(ids)) > 1:
        raise EvidenceIntegrityError(
            "trace_id_conflict", f"trace payload trace identifier fields disagree: {ids!r}"
        )
    return ids[0]


def _collect_answer_values(payload: Any, *, source: str) -> list[str]:
    """Collect every explicit answer field; blank answers are invalid, not absent."""
    if isinstance(payload, str):
        if not payload.strip():
            raise EvidenceIntegrityError("empty_answer", f"{source} answer is empty")
        return [payload]
    if not isinstance(payload, Mapping):
        return []
    values: list[str] = []
    for key in _ANSWER_FIELDS:
        if key in payload:
            value = payload[key]
            if not isinstance(value, str) or not value.strip():
                raise EvidenceIntegrityError(
                    "empty_answer", f"{source} field {key!r} is an empty/invalid answer"
                )
            values.append(value)
    return values


def _collect_session_values(payload: Any, *, source: str) -> list[str]:
    if not isinstance(payload, Mapping):
        return []
    values: list[str] = []
    for key in _SESSION_ID_FIELDS:
        if key in payload:
            value = payload[key]
            if not isinstance(value, str) or not value.strip():
                raise EvidenceIntegrityError(
                    "session_id_invalid", f"{source} field {key!r} must be a non-empty string"
                )
            values.append(value.strip())
    return values


def _collect_attempt_values(payload: Any, *, source: str) -> list[str]:
    if not isinstance(payload, Mapping):
        return []
    values: list[str] = []
    for key in _ATTEMPT_ID_FIELDS:
        if key in payload:
            value = payload[key]
            if not isinstance(value, str) or not value.strip():
                raise EvidenceIntegrityError(
                    "attempt_id_invalid", f"{source} field {key!r} must be a non-empty string"
                )
            values.append(value.strip())
    return values


def _normalize_server_lookup(result: Any) -> Dict[str, Any]:
    if result is None:
        return {"status": "not_found", "trace_id": None}
    if not isinstance(result, Mapping):
        return {"status": "error", "trace_id": None, "reason": "non_mapping_lookup_result"}
    status = str(result.get("status", ""))
    if status != "found":
        if status in ("not_found", "error"):
            return {"status": status, "trace_id": None, "reason": result.get("reason")}
        return {"status": "error", "trace_id": None, "reason": "invalid_lookup_status"}

    sources: list[Mapping[str, Any]] = [result]
    matches = result.get("matches")
    if matches is not None:
        if not isinstance(matches, list) or len(matches) != 1 or not isinstance(matches[0], Mapping):
            return {"status": "invalid", "trace_id": None, "reason": "server_trace_match_not_unique"}
        sources.append(matches[0])

    trace_values: list[str] = []
    attempt_values: list[str] = []
    session_values: list[str] = []
    answer_values: list[str] = []
    try:
        for source_index, source in enumerate(sources):
            label = "server_trace_lookup" if source_index == 0 else "server_trace_match"
            for key in _TRACE_ID_FIELDS:
                if key in source:
                    value = source[key]
                    if not isinstance(value, str) or not value.strip():
                        return {
                            "status": "invalid",
                            "trace_id": None,
                            "reason": f"server_trace_{key}_empty",
                        }
                    trace_values.append(value.strip())
            if "trace_ids" in source:
                trace_ids = source["trace_ids"]
                if not isinstance(trace_ids, list) or len(trace_ids) != 1:
                    return {
                        "status": "invalid",
                        "trace_id": None,
                        "reason": "server_trace_match_not_unique",
                    }
                value = trace_ids[0]
                if not isinstance(value, str) or not value.strip():
                    return {
                        "status": "invalid",
                        "trace_id": None,
                        "reason": "server_trace_id_empty",
                    }
                trace_values.append(value.strip())
            attempt_values.extend(_collect_attempt_values(source, source=label))
            session_values.extend(_collect_session_values(source, source=label))
            answer_values.extend(_collect_answer_values(source, source=label))
    except EvidenceIntegrityError as exc:
        reason = (
            "server_attempt_id_invalid"
            if exc.code == "attempt_id_invalid"
            else "server_session_id_invalid"
            if exc.code == "session_id_invalid"
            else "server_answer_empty"
            if exc.code == "empty_answer"
            else exc.code
        )
        return {"status": "invalid", "trace_id": None, "reason": reason}

    if not trace_values:
        return {"status": "invalid", "trace_id": None, "reason": "server_trace_id_missing"}
    if len(set(trace_values)) > 1:
        return {"status": "invalid", "trace_id": None, "reason": "server_trace_id_conflict"}
    if len(set(attempt_values)) > 1:
        return {"status": "invalid", "trace_id": None, "reason": "server_attempt_id_conflict"}
    if len(set(session_values)) > 1:
        return {"status": "invalid", "trace_id": None, "reason": "server_session_id_conflict"}
    if len(set(answer_values)) > 1:
        return {"status": "invalid", "trace_id": None, "reason": "server_answer_conflict"}

    normalized: Dict[str, Any] = {
        "status": "found",
        "trace_id": trace_values[0],
        "trace_ids": sorted(set(trace_values)),
        "attempt_ids": sorted(set(attempt_values)),
        "session_ids": sorted(set(session_values)),
        "answers": sorted(set(answer_values)),
    }
    if attempt_values:
        normalized["attempt_id"] = attempt_values[0]
    if session_values:
        normalized["session_id"] = session_values[0]
    if answer_values:
        normalized["answer"] = answer_values[0]
    return normalized


class CollectorJournal:
    """Write-ahead journal for one frozen validation batch."""

    def __init__(
        self,
        root: Path,
        plan: Sequence[Mapping[str, Any]],
        *,
        min_free_bytes: Optional[int] = None,
        reserved_response_bytes: Optional[int] = None,
        storage_paths: Optional[Sequence[Path]] = None,
        store: Optional[FileStore] = None,
        free_bytes_fn: Optional[Callable[[Path], int]] = None,
        clock: Callable[[], str] = _utc_now,
        attempt_id_factory: Optional[Callable[[], str]] = None,
        lock_timeout_seconds: float = 60.0,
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
        self.min_free_bytes = _validate_capacity_value(
            "min_free_bytes", min_free_bytes, DEFAULT_MIN_FREE_BYTES
        )
        self.reserved_response_bytes = _validate_capacity_value(
            "reserved_response_bytes", reserved_response_bytes, DEFAULT_RESERVED_RESPONSE_BYTES
        )
        extra_paths: list[Path] = []
        if storage_paths is not None:
            extra_paths = [Path(p) for p in storage_paths]
            if not extra_paths:
                raise CollectorGuardConfigError("storage_paths must not be empty")
        # The journal/evidence root is always a write path; additional runtime
        # write paths (possibly on another filesystem) are checked separately.
        paths = [self.root]
        seen_paths = {os.path.normcase(os.path.abspath(str(self.root)))}
        for path in extra_paths:
            key = os.path.normcase(os.path.abspath(str(path)))
            if key not in seen_paths:
                seen_paths.add(key)
                paths.append(path)
        self.storage_paths = paths
        self.store = store or FileStore()
        self._free_bytes_fn = free_bytes_fn
        self._clock = clock
        self._attempt_id_factory = attempt_id_factory or (
            lambda: f"att-{secrets.token_hex(16)}"
        )
        if isinstance(lock_timeout_seconds, bool) or not isinstance(
            lock_timeout_seconds, (int, float)
        ) or lock_timeout_seconds <= 0:
            raise CollectorGuardConfigError("lock_timeout_seconds must be > 0")
        self.lock_timeout_seconds = float(lock_timeout_seconds)

    # ------------------------------------------------------------------ paths
    def journal_dir(self) -> Path:
        return self.root / "journal"

    def journal_path(self, sequence: int) -> Path:
        return self.journal_dir() / f"seq-{sequence:02d}.json"

    def request_path(self, sequence: int) -> Path:
        return self.root / "raw" / "requests" / f"seq-{sequence:02d}.json"

    def trace_path(self, sequence: int) -> Path:
        return self.root / "raw" / "traces" / f"seq-{sequence:02d}.json"

    @contextmanager
    def batch_lock(self):
        with _BatchLock(self.root, self.lock_timeout_seconds):
            yield

    # --------------------------------------------------------------- storage
    def _probe_free_bytes(self, path: Path) -> int:
        probe = Path(path)
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        try:
            if self._free_bytes_fn is not None:
                free = self._free_bytes_fn(probe)
            else:
                free = shutil.disk_usage(probe).free
        except Exception as exc:
            raise StoragePreflightError(
                None,
                self.required_free_bytes(),
                path=str(path),
                reason=f"free_space_unreadable:{type(exc).__name__}",
            ) from exc
        if isinstance(free, bool) or not isinstance(free, int) or free < 0:
            raise StoragePreflightError(
                None,
                self.required_free_bytes(),
                path=str(path),
                reason="free_space_invalid_value",
            )
        return free

    def free_bytes(self) -> int:
        values = [self._probe_free_bytes(path) for path in self.storage_paths]
        return min(values)

    def required_free_bytes(self) -> int:
        return self.min_free_bytes + self.reserved_response_bytes

    def check_storage_preflight(self) -> int:
        required = self.required_free_bytes()
        free_values: Dict[str, int] = {}
        for path in self.storage_paths:
            free = self._probe_free_bytes(path)
            free_values[str(path)] = free
            if free < required:
                raise StoragePreflightError(
                    free, required, path=str(path), reason="insufficient_free_space"
                )
        return min(free_values.values())

    # --------------------------------------------------------------- journal
    def read_attempt(self, sequence: int) -> Optional[Dict[str, Any]]:
        path = self.journal_path(sequence)
        if not self.store.exists(path):
            return None
        try:
            decoded = json.loads(self.store.read_bytes(path).decode("utf-8"))
        except Exception as exc:
            raise JournalIdentityError(
                f"sequence {sequence} journal is unreadable: {type(exc).__name__}"
            ) from exc
        if not isinstance(decoded, dict):
            raise JournalIdentityError(f"sequence {sequence} journal root is not an object")
        return decoded

    def _validate_record_header(
        self, sequence: int, record: Mapping[str, Any], *, require_attempt_id: bool = True
    ) -> None:
        if sequence not in self.by_sequence:
            raise JournalIdentityError(f"sequence {sequence} is not in the frozen plan")
        if record.get("schema") != JOURNAL_SCHEMA or record.get("sequence") != sequence:
            raise JournalIdentityError(f"sequence {sequence} journal header mismatch")
        if record.get("plan_identity_sha256") != plan_entry_sha256(self.by_sequence[sequence]):
            raise JournalIdentityError(f"sequence {sequence} frozen plan identity mismatch")
        if record.get("plan_entry") != self.by_sequence[sequence]:
            raise JournalIdentityError(f"sequence {sequence} journal plan_entry mismatch")
        attempt_id = record.get("attempt_id")
        if require_attempt_id and (not isinstance(attempt_id, str) or not attempt_id.strip()):
            raise JournalIdentityError(f"sequence {sequence} journal attempt_id missing")

    def _validate_evidence_bundle(
        self,
        sequence: int,
        record: Mapping[str, Any],
        *,
        expected_trace_id: Optional[str] = None,
        expected_attempt_ids: Optional[Sequence[str]] = None,
        expected_session_ids: Optional[Sequence[str]] = None,
        expected_answers: Optional[Sequence[str]] = None,
        require_digest: bool = False,
    ) -> Dict[str, Any]:
        """Single validation path shared by normal completion and recovery."""
        self._validate_record_header(sequence, record)
        entry = self.by_sequence[sequence]
        attempt_id = record.get("attempt_id")
        request_file = self.request_path(sequence)
        trace_file = self.trace_path(sequence)
        if not self.store.exists(request_file) or not self.store.exists(trace_file):
            raise EvidenceIntegrityError(
                "missing_evidence_files", f"sequence {sequence} request/trace file missing"
            )
        digests = record.get("evidence_sha256")
        if require_digest:
            if not isinstance(digests, Mapping):
                raise EvidenceIntegrityError(
                    "missing_evidence_digest", f"sequence {sequence} has no evidence_sha256"
                )
            for kind in ("request", "trace"):
                value = digests.get(kind)
                if not isinstance(value, str) or len(value) != 64:
                    raise EvidenceIntegrityError(
                        "missing_evidence_digest", f"sequence {sequence} missing {kind} digest"
                    )
        try:
            request_bytes = self.store.read_bytes(request_file)
            trace_bytes = self.store.read_bytes(trace_file)
        except Exception as exc:
            raise EvidenceIntegrityError(
                "evidence_unreadable", f"{type(exc).__name__}: {exc}"
            ) from exc
        if require_digest:
            if (
                sha256_bytes(request_bytes) != digests["request"]
                or sha256_bytes(trace_bytes) != digests["trace"]
            ):
                raise EvidenceIntegrityError(
                    "evidence_digest_mismatch", f"sequence {sequence} evidence digest mismatch"
                )
        try:
            request_doc = json.loads(request_bytes.decode("utf-8"))
            trace_doc = json.loads(trace_bytes.decode("utf-8"))
        except Exception as exc:
            raise EvidenceIntegrityError(
                "invalid_evidence_json", f"sequence {sequence} evidence JSON unreadable"
            ) from exc
        if not isinstance(request_doc, dict) or not isinstance(trace_doc, dict):
            raise EvidenceIntegrityError("invalid_evidence_json", "evidence root must be objects")
        for kind, doc, schema in (
            ("request", request_doc, RAW_REQUEST_SCHEMA),
            ("trace", trace_doc, RAW_TRACE_SCHEMA),
        ):
            if (
                doc.get("schema") != schema
                or doc.get("sequence") != sequence
                or doc.get("attempt_id") != attempt_id
                or doc.get("plan_entry") != entry
            ):
                raise EvidenceIntegrityError(
                    "evidence_identity_mismatch",
                    f"sequence {sequence} {kind} evidence identity mismatch",
                )
        request_payload = request_doc.get("request")
        if not _has_non_empty_content(request_payload):
            raise EvidenceIntegrityError("empty_request", f"sequence {sequence} request is empty")
        expected_request_sha = record.get("request_sha256")
        computed_request_sha = sha256_json(request_payload)
        if not isinstance(expected_request_sha, str) or computed_request_sha != expected_request_sha:
            raise EvidenceIntegrityError(
                "request_digest_mismatch", f"sequence {sequence} request does not match attempt identity"
            )
        if request_doc.get("request_sha256") != expected_request_sha:
            raise EvidenceIntegrityError(
                "request_digest_mismatch", f"sequence {sequence} raw request digest mismatch"
            )
        response_payload = trace_doc.get("response")
        if not _has_non_empty_content(response_payload):
            raise EvidenceIntegrityError(
                "empty_response", f"sequence {sequence} response is missing or empty"
            )
        computed_response_sha = sha256_json(response_payload)
        stored_response_sha = trace_doc.get("response_sha256")
        if not isinstance(stored_response_sha, str) or stored_response_sha != computed_response_sha:
            raise EvidenceIntegrityError(
                "response_digest_mismatch", f"sequence {sequence} response digest mismatch"
            )
        trace_payload = trace_doc.get("trace")
        local_trace_id = _extract_trace_id(trace_payload)
        stored_trace_id = trace_doc.get("trace_id")
        if stored_trace_id is not None and stored_trace_id != local_trace_id:
            raise EvidenceIntegrityError(
                "trace_id_conflict", f"sequence {sequence} stored trace_id conflicts with trace payload"
            )
        # Every trace identifier present in the response itself must agree.
        if isinstance(response_payload, Mapping):
            response_trace_values: list[str] = []
            if "trace_id" in response_payload:
                value = response_payload["trace_id"]
                if not isinstance(value, str) or not value.strip():
                    raise EvidenceIntegrityError(
                        "trace_id_missing", f"sequence {sequence} response trace_id is empty"
                    )
                response_trace_values.append(value.strip())
            if "trace_ids" in response_payload:
                trace_ids = response_payload["trace_ids"]
                if not isinstance(trace_ids, list) or len(trace_ids) != 1:
                    raise EvidenceIntegrityError(
                        "trace_id_conflict",
                        f"sequence {sequence} response trace_ids must contain one id",
                    )
                value = trace_ids[0]
                if not isinstance(value, str) or not value.strip():
                    raise EvidenceIntegrityError(
                        "trace_id_missing", f"sequence {sequence} response trace_ids[0] is empty"
                    )
                response_trace_values.append(value.strip())
            for value in response_trace_values:
                if value != local_trace_id:
                    raise EvidenceIntegrityError(
                        "trace_id_mismatch",
                        f"sequence {sequence} response trace id conflicts with trace payload id",
                    )

        # Nested attempt identifiers in response/trace payloads (if present) and
        # every identifier supplied by the server lookup must match the frozen
        # attempt identity.
        try:
            nested_attempt_ids = _collect_attempt_values(
                response_payload, source="response"
            ) + _collect_attempt_values(trace_payload, source="trace")
        except EvidenceIntegrityError as exc:
            raise EvidenceIntegrityError(
                "attempt_id_invalid", f"sequence {sequence} {str(exc)}"
            ) from exc
        all_attempt_ids = list(nested_attempt_ids)
        if expected_attempt_ids:
            for value in expected_attempt_ids:
                if not isinstance(value, str) or not value.strip():
                    raise EvidenceIntegrityError(
                        "attempt_id_invalid", "server attempt id must be a non-empty string"
                    )
                all_attempt_ids.append(value.strip())
        for value in all_attempt_ids:
            if value != attempt_id:
                raise EvidenceIntegrityError(
                    "attempt_id_mismatch",
                    f"sequence {sequence} attempt id {value!r} does not match journal {attempt_id!r}",
                )

        # Session identifiers: all locally present values and every server
        # value must agree.  A server-provided session id cannot be verified
        # against evidence that has no session identity at all.
        try:
            local_session_values = _collect_session_values(
                response_payload, source="response"
            ) + _collect_session_values(trace_payload, source="trace")
        except EvidenceIntegrityError as exc:
            raise EvidenceIntegrityError(
                "session_id_invalid", f"sequence {sequence} {str(exc)}"
            ) from exc
        if len(set(local_session_values)) > 1:
            raise EvidenceIntegrityError(
                "session_id_mismatch",
                f"sequence {sequence} response and trace session_id disagree",
            )
        expected_sessions = [
            value.strip()
            for value in (expected_session_ids or [])
            if isinstance(value, str) and value.strip()
        ]
        if expected_session_ids and len(expected_sessions) != len(list(expected_session_ids)):
            raise EvidenceIntegrityError(
                "session_id_invalid", "server session id must be a non-empty string"
            )
        if expected_sessions:
            if not local_session_values:
                raise EvidenceIntegrityError(
                    "session_id_missing",
                    f"sequence {sequence} has no local session_id matching server response",
                )
            if set(expected_sessions) != {local_session_values[0]}:
                raise EvidenceIntegrityError(
                    "session_id_mismatch",
                    f"sequence {sequence} local session_id {local_session_values[0]!r} != server {expected_sessions!r}",
                )

        # Answer content: every explicit answer field is checked.  Empty
        # strings are invalid, never treated as absent, and no evidence bundle
        # can be reviewable without at least one non-empty answer.
        try:
            answer_values = _collect_answer_values(
                response_payload, source="response"
            ) + _collect_answer_values(trace_payload, source="trace")
        except EvidenceIntegrityError as exc:
            raise EvidenceIntegrityError(
                "empty_answer", f"sequence {sequence} {str(exc)}"
            ) from exc
        expected_answer_values = list(expected_answers or [])
        for value in expected_answer_values:
            if not isinstance(value, str) or not value.strip():
                raise EvidenceIntegrityError(
                    "empty_answer", "server answer must be a non-empty string"
                )
            answer_values.append(value)
        if not answer_values:
            raise EvidenceIntegrityError(
                "answer_missing", f"sequence {sequence} evidence contains no valid answer"
            )
        if len(set(answer_values)) > 1:
            raise EvidenceIntegrityError(
                "response_trace_content_mismatch",
                f"sequence {sequence} response and trace answer text disagree",
            )

        if expected_trace_id is not None:
            if not isinstance(expected_trace_id, str) or not expected_trace_id.strip():
                raise EvidenceIntegrityError("server_trace_id_missing", "server trace id is empty")
            if local_trace_id != expected_trace_id.strip():
                raise EvidenceIntegrityError(
                    "trace_id_mismatch",
                    f"sequence {sequence} local trace id {local_trace_id!r} != server {expected_trace_id!r}",
                )
        return {
            "request_file": request_file,
            "trace_file": trace_file,
            "request_bytes": request_bytes,
            "trace_bytes": trace_bytes,
            "request_payload": request_payload,
            "response_payload": response_payload,
            "trace_payload": trace_payload,
            "trace_id": local_trace_id,
            "answer": answer_values[0],
            "session_ids": local_session_values,
        }

    def _assert_can_send(self, sequence: int) -> None:
        for prior_seq in range(1, sequence):
            prior = self.read_attempt(prior_seq)
            if prior is None:
                raise AttemptOrderError(f"prior sequence {prior_seq} has not been attempted")
            if prior.get("status") != "completed":
                raise AttemptOrderError(
                    f"prior sequence {prior_seq} status is {prior.get('status')!r}, not completed"
                )
            try:
                self._validate_evidence_bundle(prior_seq, prior, require_digest=True)
            except EvidenceIntegrityError as exc:
                raise AttemptOrderError(
                    f"prior sequence {prior_seq} is not a valid completed record: {exc}"
                ) from exc
        for later_seq in range(sequence + 1, len(self.plan) + 1):
            if (
                self.store.exists(self.journal_path(later_seq))
                or self.store.exists(self.request_path(later_seq))
                or self.store.exists(self.trace_path(later_seq))
            ):
                raise AttemptOrderError(
                    f"later sequence {later_seq} already has state; refusing out-of-order prepare"
                )

    def prepare_attempt(self, sequence: int, request_payload: Mapping[str, Any]) -> Dict[str, Any]:
        """Durably create the attempt identity BEFORE the caller sends a request.

        Enforces process/thread exclusivity, exclusive creation, previous-unit
        terminal state and frozen order.  Any failure propagates before send.
        """
        if sequence not in self.by_sequence:
            raise CollectorGuardError(f"sequence {sequence} is not in the frozen plan")
        with self.batch_lock():
            self.check_storage_preflight()
            if self.store.exists(self.journal_path(sequence)):
                raise AlreadyAttemptedError(f"sequence {sequence} already has an attempt journal")
            if self.store.exists(self.request_path(sequence)) or self.store.exists(
                self.trace_path(sequence)
            ):
                raise OrphanEvidenceError(
                    f"sequence {sequence} has raw evidence without an attempt journal"
                )
            self._assert_can_send(sequence)
            entry = self.by_sequence[sequence]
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
            try:
                self.store.write_json_exclusive(self.journal_path(sequence), record)
            except FileExistsError as exc:
                raise AlreadyAttemptedError(
                    f"sequence {sequence} attempt path was created concurrently"
                ) from exc
            return record

    def _load_requesting_attempt(self, sequence: int, attempt_id: str) -> Dict[str, Any]:
        record = self.read_attempt(sequence)
        if record is None:
            raise JournalIdentityError(f"sequence {sequence} has no attempt journal")
        self._validate_record_header(sequence, record)
        if record.get("attempt_id") != attempt_id:
            raise JournalIdentityError(f"sequence {sequence} attempt_id mismatch")
        if record.get("status") != "requesting":
            raise AlreadyAttemptedError(
                f"sequence {sequence} is already terminal: {record.get('status')}"
            )
        return record

    def _persist_evidence_nolock(
        self,
        sequence: int,
        attempt_id: str,
        request_payload: Mapping[str, Any],
        response_payload: Any,
        trace_payload: Any,
    ) -> Dict[str, str]:
        self._load_requesting_attempt(sequence, attempt_id)
        entry = self.by_sequence[sequence]
        recorded_at = self._clock()
        request_doc = {
            "schema": RAW_REQUEST_SCHEMA,
            "sequence": sequence,
            "attempt_id": attempt_id,
            "plan_entry": entry,
            "request": request_payload,
            "request_sha256": sha256_json(request_payload),
            "recorded_at": recorded_at,
        }
        try:
            trace_id = _extract_trace_id(trace_payload)
        except EvidenceIntegrityError:
            trace_id = None
        trace_doc = {
            "schema": RAW_TRACE_SCHEMA,
            "sequence": sequence,
            "attempt_id": attempt_id,
            "plan_entry": entry,
            "response": response_payload,
            "response_sha256": sha256_json(response_payload),
            "trace": trace_payload,
            "trace_id": trace_id,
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

    def persist_evidence(
        self,
        sequence: int,
        attempt_id: str,
        request_payload: Mapping[str, Any],
        response_payload: Any,
        trace_payload: Any,
    ) -> Dict[str, str]:
        """Atomically persist raw request and trace evidence (no content approval)."""
        with self.batch_lock():
            return self._persist_evidence_nolock(
                sequence, attempt_id, request_payload, response_payload, trace_payload
            )

    def complete_attempt(
        self,
        sequence: int,
        attempt_id: str,
        request_payload: Mapping[str, Any],
        response_payload: Any,
        trace_payload: Any,
    ) -> Dict[str, Any]:
        """Persist evidence, validate it with the shared validator, then commit."""
        with self.batch_lock():
            self._load_requesting_attempt(sequence, attempt_id)
            digests = self._persist_evidence_nolock(
                sequence, attempt_id, request_payload, response_payload, trace_payload
            )
            record = self._load_requesting_attempt(sequence, attempt_id)
            # Validate content before committing completed; missing/invalid
            # response, trace id or mismatched request must never complete.
            self._validate_evidence_bundle(sequence, record, require_digest=False)
            record.update(
                {
                    "status": "completed",
                    "completed_at": self._clock(),
                    "evidence_sha256": digests,
                }
            )
            # Re-run with digests to enforce the same invariant as recovery.
            self._validate_evidence_bundle(sequence, record, require_digest=True)
            self.store.write_json_atomic(self.journal_path(sequence), record)
            return record

    def _recovery_base(self, sequence: int, record: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
        entry = self.by_sequence[sequence]
        return {
            "sequence": sequence,
            "pair_id": entry["pair_id"],
            "question_id": entry["question_id"],
            "arm_top_k": entry["arm_top_k"],
            "round": entry["round"],
            "attempted": record is not None,
            "reviewable": False,
            "attempt_id": record.get("attempt_id") if isinstance(record, Mapping) else None,
            "trace_id": None,
            "server_trace_lookup": "not_queried",
        }

    def _recover_requesting_attempt(
        self,
        sequence: int,
        *,
        server_trace_lookup: Callable[[Mapping[str, Any], Mapping[str, Any]], Any],
        commit: bool,
    ) -> Dict[str, Any]:
        """Under the batch lock, reconcile/commit an interrupted requesting unit.

        With ``commit=True`` this re-reads the journal, re-queries the server,
        re-validates both original evidence files, and atomically commits the
        completed journal record (including fresh evidence digests).  Raw
        evidence is never modified.  A write failure leaves the journal in
        ``requesting`` state and never permits resumption.
        """
        with self.batch_lock():
            record = self.read_attempt(sequence)
            base = self._recovery_base(sequence, record)
            if sequence not in self.by_sequence:
                return {
                    **base,
                    "disposition": "blocked",
                    "reason": "sequence_not_in_frozen_plan",
                    "resend_allowed": False,
                }
            if record is None:
                return {
                    **base,
                    "disposition": "blocked",
                    "reason": "attempt_journal_missing_during_recovery",
                    "resend_allowed": False,
                }
            try:
                if not isinstance(record, dict):
                    raise JournalIdentityError("journal root is not an object")
                self._validate_record_header(sequence, record)
            except (JournalIdentityError, json.JSONDecodeError) as exc:
                return {
                    **base,
                    "disposition": "blocked",
                    "attempted": True,
                    "reason": "journal_identity_mismatch",
                    "detail": str(exc),
                    "resend_allowed": False,
                }
            attempt_id = record.get("attempt_id")
            base["attempt_id"] = attempt_id
            status = record.get("status")

            if status == "completed":
                try:
                    bundle = self._validate_evidence_bundle(sequence, record, require_digest=True)
                except EvidenceIntegrityError as exc:
                    return {
                        **base,
                        "disposition": "blocked",
                        "attempted": True,
                        "reviewable": False,
                        "reason": "completed_evidence_missing_or_digest_mismatch",
                        "detail": str(exc),
                        "evidence_error_code": exc.code,
                        "already_committed": True,
                        "recovery_committed": False,
                        "journal_status": "completed",
                        "resend_allowed": False,
                    }
                return {
                    **base,
                    "disposition": "completed",
                    "attempted": True,
                    "reviewable": True,
                    "trace_id": bundle["trace_id"],
                    "already_committed": True,
                    "recovery_committed": False,
                    "journal_status": "completed",
                    "server_trace_lookup": "not_queried",
                    "resend_allowed": False,
                }
            if status in ("failed", "guard_rejected"):
                return {
                    **base,
                    "disposition": status,
                    "attempted": True,
                    "reviewable": False,
                    "reason": record.get("reason"),
                    "already_committed": False,
                    "recovery_committed": False,
                    "journal_status": status,
                    "resend_allowed": False,
                }
            if status != "requesting":
                return {
                    **base,
                    "disposition": "blocked",
                    "attempted": True,
                    "reason": f"unknown_journal_status:{status}",
                    "journal_status": status,
                    "resend_allowed": False,
                }

            entry = self.by_sequence[sequence]
            try:
                lookup = _normalize_server_lookup(server_trace_lookup(entry, record))
            except Exception as exc:
                lookup = {"status": "error", "trace_id": None, "reason": type(exc).__name__}
            base["server_trace_lookup"] = lookup["status"]
            if lookup.get("trace_id"):
                base["trace_id"] = lookup["trace_id"]

            if lookup["status"] == "invalid":
                return {
                    **base,
                    "disposition": "blocked",
                    "attempted": True,
                    "reviewable": False,
                    "reason": lookup.get("reason") or "server_trace_match_invalid",
                    "resend_allowed": False,
                }
            if lookup["status"] == "not_found":
                return {
                    **base,
                    "disposition": "ambiguous",
                    "attempted": True,
                    "reviewable": False,
                    "reason": "send_state_uncertain_no_server_trace",
                    "resend_allowed": False,
                }
            if lookup["status"] == "error":
                return {
                    **base,
                    "disposition": "ambiguous",
                    "attempted": True,
                    "reviewable": False,
                    "reason": "server_trace_lookup_unavailable",
                    "resend_allowed": False,
                }
            # lookup status == found
            lookup_attempt_ids = lookup.get("attempt_ids") or (
                [lookup["attempt_id"]] if lookup.get("attempt_id") else []
            )
            bad_attempt_ids = [value for value in lookup_attempt_ids if value != attempt_id]
            if bad_attempt_ids:
                return {
                    **base,
                    "disposition": "failed",
                    "attempted": True,
                    "reviewable": False,
                    "reason": "server_trace_attempt_mismatch",
                    "detail": f"server attempt_id values {lookup_attempt_ids!r} != journal {attempt_id!r}",
                    "evidence_error_code": "attempt_id_mismatch",
                    "resend_allowed": False,
                }

            expected_trace_id = lookup["trace_id"]
            expected_attempt_ids = lookup_attempt_ids or None
            expected_session_ids = lookup.get("session_ids") or None
            expected_answers = lookup.get("answers") or None
            try:
                evidence_bundle = self._validate_evidence_bundle(
                    sequence,
                    record,
                    expected_trace_id=expected_trace_id,
                    expected_attempt_ids=expected_attempt_ids,
                    expected_session_ids=expected_session_ids,
                    expected_answers=expected_answers,
                    require_digest=False,
                )
            except EvidenceIntegrityError as exc:
                return {
                    **base,
                    "disposition": "failed",
                    "attempted": True,
                    "reviewable": False,
                    "reason": (
                        "response_received_evidence_persist_failed"
                        if exc.code == "missing_evidence_files"
                        else "response_received_evidence_invalid"
                    ),
                    "detail": str(exc),
                    "evidence_error_code": exc.code,
                    "already_committed": False,
                    "recovery_committed": False,
                    "journal_status": "requesting",
                    "resend_allowed": False,
                }

            if not commit:
                return {
                    **base,
                    "disposition": "pending_commit",
                    "attempted": True,
                    "reviewable": False,
                    "trace_id": evidence_bundle["trace_id"],
                    "reason": "recovery_commit_pending",
                    "recovery_commit_required": True,
                    "already_committed": False,
                    "recovery_committed": False,
                    "journal_status": "requesting",
                    "resend_allowed": False,
                }

            digests = {
                "request": sha256_bytes(evidence_bundle["request_bytes"]),
                "trace": sha256_bytes(evidence_bundle["trace_bytes"]),
            }
            completed_record = dict(record)
            completed_record.update(
                {
                    "status": "completed",
                    "completed_at": self._clock(),
                    "evidence_sha256": digests,
                    "recovered_after_interruption": True,
                }
            )
            # Re-run the exact same validation path with digests before writing.
            try:
                self._validate_evidence_bundle(
                    sequence,
                    completed_record,
                    expected_trace_id=expected_trace_id,
                    expected_attempt_ids=expected_attempt_ids,
                    expected_session_ids=expected_session_ids,
                    expected_answers=expected_answers,
                    require_digest=True,
                )
                # Guard against evidence being modified between validation and
                # the journal commit while we hold the batch lock.
                fresh_request = self.store.read_bytes(self.request_path(sequence))
                fresh_trace = self.store.read_bytes(self.trace_path(sequence))
                if (
                    sha256_bytes(fresh_request) != digests["request"]
                    or sha256_bytes(fresh_trace) != digests["trace"]
                ):
                    raise EvidenceIntegrityError(
                        "evidence_changed_during_commit",
                        f"sequence {sequence} evidence changed during recovery commit",
                    )
            except Exception as exc:
                code = getattr(exc, "code", "evidence_recheck_failed")
                return {
                    **base,
                    "disposition": "failed",
                    "attempted": True,
                    "reviewable": False,
                    "reason": "response_received_evidence_invalid",
                    "detail": str(exc),
                    "evidence_error_code": code,
                    "already_committed": False,
                    "recovery_committed": False,
                    "journal_status": "requesting",
                    "resend_allowed": False,
                }
            try:
                self.store.write_json_atomic(self.journal_path(sequence), completed_record)
            except Exception as exc:
                return {
                    **base,
                    "disposition": "failed",
                    "attempted": True,
                    "reviewable": False,
                    "reason": "recovery_commit_write_failed",
                    "detail": f"{type(exc).__name__}: {exc}",
                    "error_errno": getattr(exc, "errno", None),
                    "error_code": getattr(exc, "code", None),
                    "already_committed": False,
                    "recovery_committed": False,
                    "journal_status": "requesting",
                    "resend_allowed": False,
                }
            return {
                **base,
                "disposition": "completed",
                "attempted": True,
                "reviewable": True,
                "trace_id": evidence_bundle["trace_id"],
                "recovered_after_interruption": True,
                "recovery_committed": True,
                "already_committed": False,
                "journal_status": "completed",
                "evidence_sha256": digests,
                "resend_allowed": False,
            }

    def commit_recovered_attempt(
        self,
        sequence: int,
        *,
        server_trace_lookup: Callable[[Mapping[str, Any], Mapping[str, Any]], Any],
    ) -> Dict[str, Any]:
        """Explicit, idempotent recovery commit step for one interrupted unit.

        Safe to call repeatedly: an already-completed journal is re-validated
        (including evidence digests) and never rewritten.  A write failure or
        evidence change is returned as a non-reviewable failure and leaves the
        journal in its original state.
        """
        return self._recover_requesting_attempt(
            sequence, server_trace_lookup=server_trace_lookup, commit=True
        )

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
        with self.batch_lock():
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
    """Run one planned unit with fail-closed semantics and at most one send."""
    try:
        attempt = journal.prepare_attempt(sequence, request_payload)
    except StoragePreflightError as exc:
        return {
            "sequence": sequence,
            "status": "blocked_storage",
            "attempted": False,
            "reviewable": False,
            "reason": exc.reason,
            "free_bytes": exc.free_bytes,
            "required_bytes": exc.required_bytes,
            "storage_path": exc.path,
            "resend_allowed": False,
        }
    except (AlreadyAttemptedError, OrphanEvidenceError, JournalIdentityError, AttemptOrderError) as exc:
        return {
            "sequence": sequence,
            "status": "blocked_existing_state",
            "attempted": True,
            "reviewable": False,
            "reason": type(exc).__name__,
            "detail": str(exc),
            "resend_allowed": False,
        }
    except CollectorGuardError as exc:
        return {
            "sequence": sequence,
            "status": "blocked_guard",
            "attempted": False,
            "reviewable": False,
            "reason": type(exc).__name__,
            "detail": str(exc),
            "resend_allowed": False,
        }
    except OSError as exc:
        return {
            "sequence": sequence,
            "status": "blocked_storage",
            "attempted": False,
            "reviewable": False,
            "reason": "attempt_journal_persist_failed",
            "error_errno": exc.errno,
            "resend_allowed": False,
        }

    attempt_id = attempt["attempt_id"]
    try:
        response_payload = send_request_fn(request_payload)
    except Exception as exc:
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
        try:
            trace_id = _extract_trace_id(trace_payload)
        except EvidenceIntegrityError:
            trace_id = None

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
            "error_code": getattr(exc, "code", None),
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


def reconcile_recovery(
    root: Path,
    plan: Sequence[Mapping[str, Any]],
    *,
    server_trace_lookup: Callable[[Mapping[str, Any], Mapping[str, Any]], Any],
    store: Optional[FileStore] = None,
    commit_recovered: bool = True,
) -> Dict[str, Any]:
    """Reconcile from frozen plan + journal + evidence + server trace lookup.

    ``partial.json`` is not accepted as an input and its line count can never
    decide a resume position.  Normal completion and recovery both use
    ``_validate_evidence_bundle``; missing/mismatched evidence never becomes a
    completed record.

    By default a valid interrupted ``requesting`` unit is atomically committed
    to ``completed`` (with freshly computed raw-evidence digests) under the
    batch lock before ``resume_allowed`` can become true.  Set
    ``commit_recovered=False`` for a strictly read-only reconciliation; valid
    interrupted units then stay ``pending_commit`` and never permit resumption.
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
        try:
            record = journal.read_attempt(sequence)
        except JournalIdentityError as exc:
            if missing_seen:
                saw_attempt_gap = True
            dispositions.append(
                {
                    **base,
                    "disposition": "blocked",
                    "attempted": True,
                    "reason": "journal_identity_mismatch",
                    "detail": str(exc),
                }
            )
            continue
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
        attempt_id = record.get("attempt_id") if isinstance(record, dict) else None
        base["attempt_id"] = attempt_id
        try:
            if not isinstance(record, dict):
                raise JournalIdentityError("journal root is not an object")
            journal._validate_record_header(sequence, record)
            if not isinstance(attempt_id, str) or not attempt_id.strip():
                raise JournalIdentityError("attempt_id missing")
        except (JournalIdentityError, json.JSONDecodeError) as exc:
            dispositions.append(
                {
                    **base,
                    "disposition": "blocked",
                    "attempted": True,
                    "reason": "journal_identity_mismatch",
                    "detail": str(exc),
                }
            )
            continue

        status = record.get("status")
        if status == "completed":
            try:
                journal._validate_evidence_bundle(sequence, record, require_digest=True)
            except EvidenceIntegrityError as exc:
                dispositions.append(
                    {
                        **base,
                        "disposition": "blocked",
                        "attempted": True,
                        "reviewable": False,
                        "reason": "completed_evidence_missing_or_digest_mismatch",
                        "detail": str(exc),
                        "evidence_error_code": exc.code,
                    }
                )
            else:
                dispositions.append(
                    {
                        **base,
                        "disposition": "completed",
                        "attempted": True,
                        "reviewable": True,
                        "server_trace_lookup": "not_queried",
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
            outcome = journal._recover_requesting_attempt(
                sequence,
                server_trace_lookup=server_trace_lookup,
                commit=commit_recovered,
            )
            dispositions.append({**base, **outcome})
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
            item["disposition"] in ("failed", "guard_rejected", "ambiguous", "pending_commit")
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


def commit_recovery(
    root: Path,
    plan: Sequence[Mapping[str, Any]],
    *,
    server_trace_lookup: Callable[[Mapping[str, Any], Mapping[str, Any]], Any],
    store: Optional[FileStore] = None,
) -> Dict[str, Any]:
    """Explicit recovery-commit pass, equivalent to reconciliation with commit."""
    return reconcile_recovery(
        root,
        plan,
        server_trace_lookup=server_trace_lookup,
        store=store,
        commit_recovered=True,
    )