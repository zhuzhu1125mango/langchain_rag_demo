"""Fail-closed isolation guard for M3 independent validation experiments.

Validates a Docker inspect snapshot *before* an experiment may run, or when the
CLI collects a live read-only snapshot.  It checks:

* independent git worktree vs main repository identity (distinct, non-nested);
* container Compose project labels and running state;
* per-service dedicated data/bind mounts in the dedicated worktree;
* unique, project-labelled named volumes with metadata present;
* backend endpoints pointing at the isolated Compose services rather than a
  shared development/production service on the host or another project;
* an explicit whitelist for any extra bind/volume mounts;
* whether evidence is a live ``docker inspect`` snapshot or an offline fixture.
"""
from __future__ import annotations

import argparse
import inspect
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlparse

try:  # imported as scripts.m3_experiment_isolation_guard
    from .m3_validation_collection_guard import CollectorGuardError
except ImportError:  # direct script execution with backend/scripts on sys.path
    from m3_validation_collection_guard import CollectorGuardError


ISOLATION_REPORT_SCHEMA = "m3-isolation-validation-report-v1"


class IsolationError(CollectorGuardError):
    """Raised when isolation preconditions are not met."""


DATABASE_ROLES = ("postgres", "milvus", "minio", "etcd")
DATABASE_MOUNT_DESTINATIONS = {
    "postgres": "/var/lib/postgresql/data",
    "milvus": "/var/lib/milvus",
    "minio": "/minio_data",
    "etcd": "/etcd",
}
REQUIRED_CONTAINER_ROLES = ("backend", "postgres", "milvus", "minio", "etcd", "redis")
REQUIRED_VOLUME_LABEL = "com.docker.compose.project"
BACKEND_REQUIRED_DESTS = ("/app", "/app/data", "/app/logs")
DEFAULT_BACKEND_ENDPOINTS = {
    "POSTGRES_HOST": "postgres",
    "POSTGRES_PORT": "5432",
    "MILVUS_HOST": "milvus-standalone",
    "MILVUS_PORT": "19530",
    "MINIO_ENDPOINT": "minio:9000",
    "REDIS_HOST": "redis",
    "REDIS_PORT": "6379",
    "ETCD_ENDPOINTS": "http://etcd:2379",
}
ENDPOINT_SPECS = {
    "POSTGRES_HOST": ("postgres", "host", None),
    "POSTGRES_PORT": ("postgres", "port", "5432"),
    "MILVUS_HOST": ("milvus", "host", None),
    "MILVUS_PORT": ("milvus", "port", "19530"),
    "MINIO_ENDPOINT": ("minio", "endpoint", "9000"),
    "REDIS_HOST": ("redis", "host", None),
    "REDIS_PORT": ("redis", "port", "6379"),
    "ETCD_ENDPOINTS": ("etcd", "endpoint", "2379"),
}
DEFAULT_SERVICE_ALIASES = {
    "backend": ("backend",),
    "postgres": ("postgres",),
    "milvus": ("milvus-standalone",),
    "minio": ("minio",),
    "redis": ("redis",),
    "etcd": ("etcd",),
}
FORBIDDEN_BACKEND_HOST_TOKENS = (
    "host.docker.internal",
    "localhost",
    "127.0.0.1",
    "0.0.0.0",
    "::1",
    "rag-dev",
    "rag-prod",
    "-dev",
    "-prod",
)
FORBIDDEN_BACKEND_PORT_MARKERS = (":5433",)


def _norm_path(value: Any) -> str:
    if not isinstance(value, (str, os.PathLike)) or not str(value).strip():
        raise IsolationError("path value is missing or empty")
    return os.path.normcase(os.path.realpath(os.path.abspath(str(value))))


def _is_within(child: str, parent: str) -> bool:
    try:
        return os.path.commonpath([child, parent]) == parent
    except ValueError:
        return False


def _require_nonempty_str(mapping: Mapping[str, Any], key: str, context: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise IsolationError(f"{context}: required field {key!r} is missing or empty")
    return value.strip()


def _extract_expected_containers(policy: Mapping[str, Any]) -> Dict[str, str]:
    containers = policy.get("expected_containers")
    if not isinstance(containers, Mapping):
        raise IsolationError("policy.expected_containers is missing or not an object")
    result: Dict[str, str] = {}
    for role in REQUIRED_CONTAINER_ROLES:
        result[role] = _require_nonempty_str(containers, role, "policy.expected_containers")
    if len(set(result.values())) != len(result):
        raise IsolationError("policy.expected_containers contains duplicate container names")
    return result


def _extract_expected_volumes(policy: Mapping[str, Any]) -> Tuple[Dict[str, str], bool]:
    raw = policy.get("expected_volumes")
    if not isinstance(raw, Mapping):
        raise IsolationError("policy.expected_volumes is missing or not an object")
    prefix = _require_nonempty_str(policy, "volume_prefix", "policy")
    redis_mode = str(
        policy.get("redis_mount_mode", policy.get("redis_storage_mode", "tmpfs"))
    ).strip().lower()
    if redis_mode not in ("tmpfs", "volume"):
        raise IsolationError(f"policy.redis_mount_mode must be tmpfs or volume, got {redis_mode!r}")
    expected: Dict[str, str] = {}
    roles = list(DATABASE_ROLES) + (["redis"] if redis_mode == "volume" else [])
    for role in roles:
        name = _require_nonempty_str(raw, role, "policy.expected_volumes")
        if not name.startswith(prefix):
            raise IsolationError(
                f"policy.expected_volumes[{role}]={name!r} does not start with volume_prefix {prefix!r}"
            )
        expected[role] = name
    if len(set(expected.values())) != len(expected):
        raise IsolationError(
            "policy.expected_volumes must map each role to a unique volume; duplicate detected"
        )
    return expected, redis_mode == "volume"


def _docker_path(candidate: str) -> str:
    return os.path.normcase(os.path.abspath(candidate))


def _mount_destination(mount: Mapping[str, Any]) -> Optional[str]:
    dest = mount.get("Destination")
    if not isinstance(dest, str) or not dest.strip():
        return None
    return dest.rstrip("/") or "/"


def _mount_source(mount: Mapping[str, Any]) -> Optional[str]:
    source = mount.get("Source")
    if isinstance(source, str) and source.strip():
        return source
    name = mount.get("Name")
    if isinstance(name, str) and name.strip():
        return name
    return None


def _mount_matches_allowlist(mount: Mapping[str, Any], allowed: Mapping[str, Any]) -> bool:
    kind = str(mount.get("Type", ""))
    if str(allowed.get("Type", "")) != kind:
        return False
    if _mount_destination(mount) != str(allowed.get("Destination", "")).rstrip("/"):
        return False
    if kind == "bind":
        src = mount.get("Source")
        exp = allowed.get("Source")
        if not isinstance(src, str) or not isinstance(exp, str):
            return False
        return _docker_path(src) == _docker_path(exp)
    if kind == "volume":
        return mount.get("Name") == allowed.get("Name")
    if kind == "tmpfs":
        return True
    return False


def _check_policy_extra_mounts(policy: Mapping[str, Any], roles: Tuple[str, ...]) -> Dict[str, list[Dict[str, Any]]]:
    raw = policy.get("allowed_extra_mounts") or {}
    if not isinstance(raw, Mapping):
        raise IsolationError("policy.allowed_extra_mounts must be an object")
    result: Dict[str, list[Dict[str, Any]]] = {}
    for role, entries in raw.items():
        if role not in roles:
            raise IsolationError(f"policy.allowed_extra_mounts has unknown role {role!r}")
        if not isinstance(entries, list):
            raise IsolationError(f"policy.allowed_extra_mounts[{role}] must be a list")
        checked: list[Dict[str, Any]] = []
        for entry in entries:
            if not isinstance(entry, Mapping):
                raise IsolationError(f"allowed_extra_mounts[{role}] entries must be objects")
            if not isinstance(entry.get("Destination"), str) or not entry["Destination"].strip():
                raise IsolationError(f"allowed_extra_mounts[{role}] entry missing Destination")
            checked.append(dict(entry))
        result[str(role)] = checked
    return result


def _extract_env(doc: Mapping[str, Any]) -> Dict[str, str]:
    config = doc.get("Config")
    if not isinstance(config, Mapping):
        return {}
    env = config.get("Env")
    if env is None:
        return {}
    if isinstance(env, list):
        result: Dict[str, str] = {}
        for item in env:
            if isinstance(item, str) and "=" in item:
                key, value = item.split("=", 1)
                result[key] = value
        return result
    if isinstance(env, Mapping):
        return {str(k): "" if v is None else str(v) for k, v in env.items()}
    return {}


def _is_forbidden_host_token(host: str) -> bool:
    lowered = host.strip().lower()
    return any(token in lowered for token in FORBIDDEN_BACKEND_HOST_TOKENS)


def _allowed_service_hosts(policy: Mapping[str, Any], role: str) -> set[str]:
    """Resolve and verify permitted Compose service aliases for one role."""
    containers = _extract_expected_containers(policy)
    expected_container = containers[role]
    allowed = {alias.lower() for alias in DEFAULT_SERVICE_ALIASES.get(role, ())}
    allowed.add(expected_container.lower())
    raw_aliases = policy.get("compose_service_aliases") or {}
    if not isinstance(raw_aliases, Mapping):
        raise IsolationError("policy.compose_service_aliases must be an object")
    for alias, target in raw_aliases.items():
        if not isinstance(alias, str) or not alias.strip():
            raise IsolationError("policy.compose_service_aliases contains an empty alias")
        if not isinstance(target, str) or not target.strip():
            raise IsolationError("policy.compose_service_aliases contains an empty target")
        alias_norm = alias.strip().lower()
        target_norm = target.strip()
        if _is_forbidden_host_token(alias_norm):
            raise IsolationError(
                f"policy.compose_service_aliases cannot map forbidden/shared host {alias!r}"
            )
        if target_norm not in containers.values():
            raise IsolationError(
                f"policy.compose_service_aliases[{alias!r}]={target!r} is not an expected isolated container"
            )
        default_aliases = {item.lower() for item in DEFAULT_SERVICE_ALIASES.get(role, ())}
        if alias_norm in default_aliases and target_norm != expected_container:
            raise IsolationError(
                f"Compose alias {alias!r} does not map to expected isolated {role} container {expected_container!r}"
            )
        if target_norm == expected_container:
            allowed.add(alias_norm)
    return allowed


def _parse_endpoint_host_port(value: str) -> Tuple[Optional[str], Optional[int]]:
    raw = value.strip()
    if not raw:
        return None, None
    candidate = raw if "://" in raw else f"//{raw}"
    try:
        parsed = urlparse(candidate)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return None, None
    if parsed.scheme not in ("", "http", "https"):
        return None, None
    if parsed.path not in ("", "/"):
        return None, None
    if not host or port is None:
        return None, None
    return host.lower(), int(port)


def _validate_single_endpoint(key: str, value: str, policy: Mapping[str, Any]) -> Optional[str]:
    role, mode, canonical_port = ENDPOINT_SPECS[key]
    text = value.strip()
    if not text:
        return f"backend endpoint {key} is empty"
    allowed_hosts = _allowed_service_hosts(policy, role)
    if mode == "host":
        if "://" in text or "/" in text or "[" in text or "]" in text:
            return f"backend endpoint {key}={text!r} must be a bare Compose service hostname"
        host = text.lower()
        if _is_forbidden_host_token(host) or host not in allowed_hosts:
            return (
                f"backend endpoint {key}={text!r} does not map to isolated Compose "
                f"service {role} (allowed hosts={sorted(allowed_hosts)!r})"
            )
        return None
    if mode == "port":
        if text != canonical_port:
            return (
                f"backend endpoint {key}={text!r} is not the isolated canonical "
                f"{role} service port {canonical_port!r}"
            )
        return None
    # endpoint form (MINIO_ENDPOINT / ETCD_ENDPOINTS)
    if key == "MINIO_ENDPOINT" and "," in text:
        return f"backend endpoint {key}={text!r} must contain exactly one endpoint"
    parts = [part.strip() for part in text.split(",")]
    if not parts or any(not part for part in parts):
        return f"backend endpoint {key}={text!r} contains an empty endpoint"
    for part in parts:
        host, port = _parse_endpoint_host_port(part)
        if host is None or port is None:
            return f"backend endpoint {key}={part!r} is not a valid host:port endpoint"
        if _is_forbidden_host_token(host) or host not in allowed_hosts:
            return (
                f"backend endpoint {key}={part!r} host {host!r} does not map to isolated "
                f"Compose service {role}"
            )
        if str(port) != canonical_port:
            return (
                f"backend endpoint {key}={part!r} port {port} is not the isolated "
                f"canonical {role} service port {canonical_port!r}"
            )
    return None


def _check_backend_endpoints(env: Mapping[str, str], policy: Mapping[str, Any]) -> list[str]:
    """Require every service endpoint and reject shared/overridden targets."""
    violations: list[str] = []
    overrides = policy.get("expected_backend_endpoints") or {}
    if not isinstance(overrides, Mapping):
        raise IsolationError("policy.expected_backend_endpoints must be an object")
    for key in overrides:
        if str(key) not in DEFAULT_BACKEND_ENDPOINTS:
            raise IsolationError(
                f"policy.expected_backend_endpoints has unsupported key {key!r}"
            )
    for key, default in DEFAULT_BACKEND_ENDPOINTS.items():
        actual_raw = env.get(key)
        if not isinstance(actual_raw, str) or not actual_raw.strip():
            violations.append(f"missing or invalid required backend endpoint {key}")
            continue
        actual = actual_raw.strip()
        expected_raw = overrides.get(key, default)
        if not isinstance(expected_raw, str) or not expected_raw.strip():
            violations.append(f"invalid policy expected_backend_endpoints[{key!r}]")
            continue
        expected = expected_raw.strip()
        actual_violation = _validate_single_endpoint(key, actual, policy)
        if actual_violation:
            violations.append(actual_violation)
        expected_violation = _validate_single_endpoint(key, expected, policy)
        if expected_violation:
            violations.append(f"policy target: {expected_violation}")
        if actual != expected:
            violations.append(
                f"backend endpoint {key}={actual!r} does not match isolated target {expected!r}"
            )
    # Explicit policy keys beyond the default monitored set still get checked
    # for references to shared/dev/prod targets or the shared host port.
    for key, value in env.items():
        if key in DEFAULT_BACKEND_ENDPOINTS:
            continue
        upper = str(key).upper()
        if not any(
            token in upper
            for token in ("POSTGRES", "MILVUS", "MINIO", "REDIS", "ETCD")
        ):
            continue
        if any(
            word in upper
            for word in ("HOST", "PORT", "ENDPOINT", "URL", "URI", "ADDR", "ADDRESS", "DSN")
        ):
            actual = str(value).strip().lower()
            if any(token in actual for token in FORBIDDEN_BACKEND_HOST_TOKENS) or any(
                marker in actual for marker in FORBIDDEN_BACKEND_PORT_MARKERS
            ):
                violations.append(
                    f"backend endpoint {key}={value!r} references a shared/development service"
                )
    return violations


def _validate_snapshot_impl(
    snapshot: Mapping[str, Any],
    policy: Mapping[str, Any],
    *,
    live_evidence: bool,
) -> Dict[str, Any]:
    """Validate Docker inspect snapshot against isolation policy (fail closed)."""
    if not isinstance(snapshot, Mapping):
        raise IsolationError("isolation snapshot must be an object")
    if not isinstance(policy, Mapping):
        raise IsolationError("isolation policy must be an object")

    project = _require_nonempty_str(policy, "expected_project_name", "policy")
    network = _require_nonempty_str(policy, "expected_network_name", "policy")
    instance_id = _require_nonempty_str(policy, "expected_instance_id", "policy")
    volume_prefix = _require_nonempty_str(policy, "volume_prefix", "policy")
    worktree_root = _norm_path(_require_nonempty_str(policy, "worktree_root", "policy"))
    main_repo_root = _norm_path(_require_nonempty_str(policy, "main_repo_root", "policy"))
    if worktree_root == main_repo_root:
        raise IsolationError("worktree_root must differ from main_repo_root")
    if _is_within(worktree_root, main_repo_root) or _is_within(main_repo_root, worktree_root):
        raise IsolationError(
            "worktree_root must be an independent worktree outside the main repository tree"
        )
    containers_expected = _extract_expected_containers(policy)
    volumes_expected, redis_is_volume = _extract_expected_volumes(policy)
    allowed_extras = _check_policy_extra_mounts(policy, REQUIRED_CONTAINER_ROLES)

    violations: list[str] = []

    # --- volume metadata is mandatory: missing metadata must not be skipped.
    raw_volumes = snapshot.get("volumes")
    volume_docs: Dict[str, Mapping[str, Any]] = {}
    if not isinstance(raw_volumes, list) or len(raw_volumes) == 0:
        violations.append("snapshot is missing named-volume metadata (volumes list absent/empty)")
    else:
        for vdoc in raw_volumes:
            if not isinstance(vdoc, Mapping):
                violations.append("named-volume metadata entry is not an object")
                continue
            vname = vdoc.get("Name")
            if not isinstance(vname, str) or not vname.strip():
                violations.append("named-volume metadata entry is missing Name")
                continue
            if vname in volume_docs:
                violations.append(f"duplicate volume metadata entry for {vname}")
            volume_docs[vname] = vdoc
    for role, expected_name in volumes_expected.items():
        vdoc = volume_docs.get(expected_name)
        if vdoc is None:
            violations.append(
                f"{role} expected named volume {expected_name} has no metadata entry in snapshot"
            )
            continue
        labels = vdoc.get("Labels")
        if not isinstance(labels, Mapping) or labels.get(REQUIRED_VOLUME_LABEL) != project:
            actual = labels.get(REQUIRED_VOLUME_LABEL) if isinstance(labels, Mapping) else None
            violations.append(
                f"{role} volume {expected_name} Compose project label mismatch: "
                f"expected {project!r}, got {actual!r}"
            )

    # --- network metadata: verify Compose project ownership, not only names.
    raw_networks = snapshot.get("networks")
    network_docs: Dict[str, Mapping[str, Any]] = {}
    if not isinstance(raw_networks, list) or len(raw_networks) == 0:
        violations.append("snapshot is missing network metadata (networks list absent/empty)")
    else:
        for ndoc in raw_networks:
            if not isinstance(ndoc, Mapping):
                violations.append("network metadata entry is not an object")
                continue
            nname = ndoc.get("Name")
            if not isinstance(nname, str) or not nname.strip():
                violations.append("network metadata entry is missing Name")
                continue
            if nname in network_docs:
                violations.append(f"duplicate network metadata entry for {nname}")
            network_docs[nname] = ndoc
        expected_network_doc = network_docs.get(network)
        if expected_network_doc is None:
            violations.append(f"expected isolated network {network!r} has no metadata entry in snapshot")
        else:
            nlabels = expected_network_doc.get("Labels")
            if not isinstance(nlabels, Mapping) or nlabels.get(REQUIRED_VOLUME_LABEL) != project:
                actual = nlabels.get(REQUIRED_VOLUME_LABEL) if isinstance(nlabels, Mapping) else None
                violations.append(
                    f"network {network} Compose project label mismatch: "
                    f"expected {project!r}, got {actual!r}"
                )

    # --- containers present and unique by name.
    raw_containers = snapshot.get("containers")
    if not isinstance(raw_containers, list) or len(raw_containers) == 0:
        raise IsolationError("isolation snapshot is missing container metadata")
    by_name: Dict[str, Mapping[str, Any]] = {}
    for doc in raw_containers:
        if not isinstance(doc, Mapping):
            violations.append("container entry is not an object")
            continue
        name = doc.get("Name")
        if not isinstance(name, str) or not name.strip():
            violations.append("container entry is missing Name")
            continue
        clean_name = name.lstrip("/")
        if clean_name in by_name:
            violations.append(f"duplicate container entry for {clean_name}")
        by_name[clean_name] = doc

    actual_volumes_seen: Dict[str, str] = {}
    for role in REQUIRED_CONTAINER_ROLES:
        expected_name = containers_expected[role]
        doc = by_name.get(expected_name)
        if doc is None:
            violations.append(f"missing isolated {role} container {expected_name}")
            continue

        config = doc.get("Config")
        labels = config.get("Labels") if isinstance(config, Mapping) else None
        if not isinstance(labels, Mapping) or labels.get(REQUIRED_VOLUME_LABEL) != project:
            actual = labels.get(REQUIRED_VOLUME_LABEL) if isinstance(labels, Mapping) else None
            violations.append(
                f"{role} container {expected_name} Compose project label mismatch: "
                f"expected {project!r}, got {actual!r}"
            )
        state = doc.get("State")
        if not isinstance(state, Mapping) or state.get("Running") is not True:
            violations.append(f"{role} container {expected_name} is not running (State.Running != true)")

        networks = doc.get("NetworkSettings", {}).get("Networks") if isinstance(doc.get("NetworkSettings"), Mapping) else None
        if not isinstance(networks, Mapping):
            networks = {}
        if set(networks.keys()) != {network}:
            violations.append(
                f"{role} container {expected_name} networks {sorted(networks)} != expected [{network}]"
            )

        mounts = doc.get("Mounts")
        if not isinstance(mounts, list):
            violations.append(f"{role} container {expected_name} is missing Mounts list")
            mounts = []
        mount_by_dest: Dict[str, Mapping[str, Any]] = {}
        for mount in mounts:
            if not isinstance(mount, Mapping):
                violations.append(f"{role} container {expected_name} has non-object mount entry")
                continue
            dest = _mount_destination(mount)
            if dest is None:
                violations.append(f"{role} container {expected_name} mount missing Destination")
                continue
            if dest in mount_by_dest:
                violations.append(f"{role} container {expected_name} has duplicate mount destination {dest}")
            mount_by_dest[dest] = mount

        if role == "backend":
            required = set(BACKEND_REQUIRED_DESTS)
            env = _extract_env(doc)
            if env.get("APP_INSTANCE_ID") != instance_id:
                violations.append(
                    f"backend APP_INSTANCE_ID={env.get('APP_INSTANCE_ID')!r} != expected {instance_id!r}"
                )
            violations.extend(_check_backend_endpoints(env, policy))

            for dest in BACKEND_REQUIRED_DESTS:
                mount = mount_by_dest.get(dest)
                if mount is None:
                    violations.append(f"backend missing required bind mount {dest}")
                    continue
                if mount.get("Type") != "bind":
                    violations.append(f"backend mount {dest} must be a bind mount to the dedicated worktree")
                    continue
                source = mount.get("Source")
                if not isinstance(source, str) or not source.strip():
                    violations.append(f"backend mount {dest} has no bind Source")
                    continue
                source_norm = _norm_path(source)
                if source_norm == main_repo_root or _is_within(source_norm, main_repo_root):
                    violations.append(
                        f"backend mount {dest} leaks main repository path {source}"
                    )
                    continue
                if dest == "/app":
                    expected_path = _norm_path(os.path.join(worktree_root, "backend"))
                    if source_norm != expected_path:
                        violations.append(
                            f"backend /app mount {source!r} is not the dedicated worktree backend {expected_path!r}"
                        )
                else:
                    if not _is_within(source_norm, worktree_root) or source_norm == worktree_root:
                        violations.append(
                            f"backend mount {dest} source {source!r} is not under the dedicated worktree"
                        )
        elif role in DATABASE_ROLES:
            dest = DATABASE_MOUNT_DESTINATIONS[role]
            mount = mount_by_dest.get(dest)
            expected_volume = volumes_expected[role]
            if mount is None:
                violations.append(f"{role} missing required named-volume mount {dest}")
            elif mount.get("Type") != "volume":
                violations.append(
                    f"{role} mount {dest} must be the dedicated named volume, got Type={mount.get('Type')!r}"
                )
            else:
                actual_volume = mount.get("Name")
                if actual_volume != expected_volume:
                    violations.append(
                        f"{role} uses shared/incorrect volume {actual_volume!r}; expected {expected_volume!r}"
                    )
                if isinstance(actual_volume, str):
                    if not actual_volume.startswith(volume_prefix):
                        violations.append(
                            f"{role} volume {actual_volume!r} is outside dedicated prefix {volume_prefix!r}"
                        )
                    if actual_volume in actual_volumes_seen.values():
                        violations.append(
                            f"{role} volume {actual_volume!r} is reused by another service"
                        )
                    actual_volumes_seen[role] = actual_volume
                    if actual_volumes_seen[role] and actual_volume not in volume_docs:
                        violations.append(
                            f"{role} volume {actual_volume!r} is missing volume metadata"
                        )
        else:  # redis
            mount = mount_by_dest.get("/data")
            if mount is None:
                violations.append("redis missing required /data mount")
            elif redis_is_volume:
                expected_volume = volumes_expected["redis"]
                if mount.get("Type") != "volume":
                    violations.append(
                        f"redis /data must use dedicated named volume {expected_volume}, got Type={mount.get('Type')!r}"
                    )
                else:
                    actual_volume = mount.get("Name")
                    if actual_volume != expected_volume:
                        violations.append(
                            f"redis uses shared/incorrect volume {actual_volume!r}; expected {expected_volume!r}"
                        )
                    if isinstance(actual_volume, str):
                        if actual_volume in actual_volumes_seen.values():
                            violations.append(
                                f"redis volume {actual_volume!r} is reused by another service"
                            )
                        actual_volumes_seen["redis"] = actual_volume
                        if actual_volume not in volume_docs:
                            violations.append(f"redis volume {actual_volume!r} is missing volume metadata")
            else:
                if mount.get("Type") != "tmpfs":
                    violations.append(
                        f"redis /data must use tmpfs in this policy, got Type={mount.get('Type')!r}"
                    )

        # Extra mounts: every non-required destination must match the explicit
        # policy whitelist; default is deny-all.
        required_dests = set()
        if role == "backend":
            required_dests = set(BACKEND_REQUIRED_DESTS)
        elif role in DATABASE_ROLES:
            required_dests = {DATABASE_MOUNT_DESTINATIONS[role]}
        else:
            required_dests = {"/data"}
        allow = allowed_extras.get(role, [])
        for dest, mount in mount_by_dest.items():
            if dest in required_dests:
                continue
            source = _mount_source(mount)
            if mount.get("Type") == "bind" and isinstance(mount.get("Source"), str):
                src_norm = _norm_path(mount["Source"])
                if src_norm == main_repo_root or _is_within(src_norm, main_repo_root):
                    violations.append(
                        f"{role} mount {dest} leaks main repository path {mount['Source']}"
                    )
            if not any(_mount_matches_allowlist(mount, entry) for entry in allow):
                violations.append(
                    f"{role} has unexpected extra mount {dest} (source/name={source!r}) not in allowlist"
                )

    if violations:
        raise IsolationError("; ".join(violations))

    return {
        "schema": ISOLATION_REPORT_SCHEMA,
        "status": "pass",
        "isolation_validated": True,
        "launched_or_deleted_anything": False,
        "validation_mode": "live_docker_inspect" if live_evidence else "offline_snapshot",
        "is_live_pre_run_evidence": bool(live_evidence),
        "live_git_worktree_verified": bool(live_evidence),
        "live_snapshot_collected": bool(live_evidence),
        "expected_project_name": project,
        "expected_network_name": network,
        "instance_id": instance_id,
        "worktree_root": worktree_root,
        "main_repo_root": main_repo_root,
        "worktree_backend": _norm_path(os.path.join(worktree_root, "backend")),
        "containers_checked": sorted(containers_expected.values()),
        "volumes_checked": sorted(volumes_expected.values()),
        "expected_containers": containers_expected,
        "expected_volumes": volumes_expected,
        "redis_mount_mode": "volume" if redis_is_volume else "tmpfs",
        "read_only_inspection": True,
    }


def validate_isolation_snapshot(
    snapshot: Mapping[str, Any],
    policy: Mapping[str, Any],
    *,
    validation_mode: str = "offline_snapshot",
) -> Dict[str, Any]:
    """Validate an *offline* snapshot; caller labels can never upgrade it.

    Live pre-run evidence must be obtained by ``validate_live_isolation`` (or
    the live guarded collection entry point), which itself runs git and
    Docker inspection in the same invocation.
    """
    if validation_mode != "offline_snapshot":
        raise IsolationError(
            "offline snapshot cannot be relabeled as live pre-run evidence; "
            "use the live isolation verification entry point"
        )
    report = _validate_snapshot_impl(snapshot, policy, live_evidence=False)
    report["live_git_worktree_verified"] = False
    report["live_snapshot_collected"] = False
    return report


def collect_docker_snapshot(
    container_names: Sequence[str],
    volume_names: Sequence[str],
    *,
    network_names: Optional[Sequence[str]] = None,
    docker_bin: str = "docker",
) -> Dict[str, Any]:
    """Read-only ``docker inspect`` collection; never starts/stops/prunes."""
    def inspect_one(kind: str, name: str) -> Dict[str, Any]:
        completed = subprocess.run(
            [docker_bin, "inspect", "--type", kind, name],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if completed.returncode != 0:
            raise IsolationError(f"docker inspect --type {kind} failed for {name}: {completed.stderr.strip()}")
        parsed = json.loads(completed.stdout)
        if not isinstance(parsed, list) or len(parsed) != 1:
            raise IsolationError(f"unexpected docker inspect payload for {kind} {name}")
        return parsed[0]

    return {
        "containers": [inspect_one("container", name) for name in container_names],
        "volumes": [inspect_one("volume", name) for name in volume_names],
        "networks": [inspect_one("network", name) for name in (network_names or [])],
    }


def verify_git_worktree(
    worktree_root: str, main_repo_root: str, git_bin: str = "git"
) -> Dict[str, str]:
    """Verify live paths are an actual linked git worktree of the main repo."""
    worktree_norm = _norm_path(worktree_root)
    main_norm = _norm_path(main_repo_root)
    if worktree_norm == main_norm or _is_within(worktree_norm, main_norm) or _is_within(main_norm, worktree_norm):
        raise IsolationError("worktree_root must be independent from main_repo_root")

    def git(cwd: str, *args: str) -> str:
        completed = subprocess.run(
            [git_bin, "-C", cwd, *args], capture_output=True, text=True, check=False
        )
        if completed.returncode != 0:
            raise IsolationError(
                f"git {' '.join(args)} failed at {cwd}: {completed.stderr.strip()}"
            )
        return completed.stdout.strip()

    top = _norm_path(git(worktree_root, "rev-parse", "--show-toplevel"))
    main_top = _norm_path(git(main_repo_root, "rev-parse", "--show-toplevel"))
    if top != worktree_norm:
        raise IsolationError(f"worktree_root {worktree_root!r} toplevel is {top!r}")
    if main_top != main_norm:
        raise IsolationError(f"main_repo_root {main_repo_root!r} toplevel is {main_top!r}")
    git_dir = _norm_path(os.path.join(worktree_norm, git(worktree_root, "rev-parse", "--git-dir")))
    common_dir = _norm_path(
        os.path.join(worktree_norm, git(worktree_root, "rev-parse", "--git-common-dir"))
    )
    if git_dir == common_dir:
        raise IsolationError("worktree_root is not a linked worktree (git-dir == git-common-dir)")
    expected_common_dir = _norm_path(os.path.join(main_norm, ".git"))
    if common_dir != expected_common_dir:
        raise IsolationError(
            f"worktree git common dir {common_dir!r} is not the main repository {expected_common_dir!r}"
        )
    return {
        "worktree_toplevel": top,
        "main_toplevel": main_top,
        "git_dir": git_dir,
        "git_common_dir": common_dir,
    }


def _validate_git_report_consistency(
    git_report: Mapping[str, Any], worktree_root: Any, main_repo_root: Any
) -> None:
    worktree_norm = _norm_path(worktree_root)
    main_norm = _norm_path(main_repo_root)
    expected_keys = ("worktree_toplevel", "main_toplevel", "git_dir", "git_common_dir")
    if not any(key in git_report for key in expected_keys):
        return
    missing = [key for key in expected_keys if key not in git_report]
    if missing:
        raise IsolationError(f"live git report missing fields {missing!r}")
    try:
        wt_top = _norm_path(git_report["worktree_toplevel"])
        main_top = _norm_path(git_report["main_toplevel"])
        git_dir = _norm_path(git_report["git_dir"])
        common_dir = _norm_path(git_report["git_common_dir"])
    except IsolationError as exc:
        raise IsolationError(f"invalid live git report: {exc}") from exc
    if wt_top != worktree_norm:
        raise IsolationError(
            f"live git toplevel {wt_top!r} != policy worktree_root {worktree_norm!r}"
        )
    if main_top != main_norm:
        raise IsolationError(
            f"live main git toplevel {main_top!r} != policy main_repo_root {main_norm!r}"
        )
    if git_dir == common_dir:
        raise IsolationError("live worktree is not a linked worktree (git-dir == git-common-dir)")
    expected_common = _norm_path(os.path.join(main_norm, ".git"))
    if common_dir != expected_common:
        raise IsolationError(
            f"live worktree shares {common_dir!r}, not main repository git dir {expected_common!r}"
        )


def _call_with_supported_kwargs(
    fn: Any, args: Sequence[Any], kwargs: Dict[str, Any]
) -> Any:
    """Invoke a collector/verifier seam, passing only supported keyword args."""
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(*args, **kwargs)
    parameters = signature.parameters
    accepts_var_kw = any(
        param.kind == inspect.Parameter.VAR_KEYWORD for param in parameters.values()
    )
    supported: Dict[str, Any] = {}
    for key, value in kwargs.items():
        param = parameters.get(key)
        if accepts_var_kw:
            supported[key] = value
        elif param is not None and param.kind != inspect.Parameter.POSITIONAL_ONLY:
            supported[key] = value
    return fn(*args, **supported)


def validate_live_isolation(
    policy: Mapping[str, Any],
    *,
    snapshot_collector: Optional[Any] = None,
    git_verifier: Optional[Any] = None,
    docker_bin: str = "docker",
    git_bin: str = "git",
) -> Dict[str, Any]:
    """Collect and validate live isolation evidence in one invocation.

    This function never accepts a caller-supplied snapshot or validation_mode.
    It runs live git worktree verification and Docker inspect collection itself
    before validating the freshly collected snapshot.  ``snapshot_collector``
    and ``git_verifier`` exist only as injectable test seams for offline unit
    tests; production callers use the defaults.
    """
    if not isinstance(policy, Mapping):
        raise IsolationError("isolation policy must be an object")
    collector = snapshot_collector if snapshot_collector is not None else collect_docker_snapshot
    verifier = git_verifier if git_verifier is not None else verify_git_worktree
    if not callable(collector) or not callable(verifier):
        raise IsolationError("live isolation verifier/collector must be callable")
    expected_containers = _extract_expected_containers(policy)
    volumes_expected, _ = _extract_expected_volumes(policy)
    network = _require_nonempty_str(policy, "expected_network_name", "policy")
    worktree_root = _require_nonempty_str(policy, "worktree_root", "policy")
    main_repo_root = _require_nonempty_str(policy, "main_repo_root", "policy")
    try:
        git_report = _call_with_supported_kwargs(
            verifier,
            [worktree_root, main_repo_root],
            {"git_bin": git_bin},
        )
    except IsolationError:
        raise
    except Exception as exc:
        raise IsolationError(f"live git verification failed: {type(exc).__name__}: {exc}") from exc
    if git_report is True:
        git_report = {"status": "verified"}
    if not isinstance(git_report, Mapping) or not git_report:
        raise IsolationError("live git verification returned no verification report")
    _validate_git_report_consistency(git_report, worktree_root, main_repo_root)
    try:
        snapshot = _call_with_supported_kwargs(
            collector,
            [list(expected_containers.values()), list(volumes_expected.values())],
            {"network_names": [network], "docker_bin": docker_bin},
        )
    except IsolationError:
        raise
    except Exception as exc:
        raise IsolationError(
            f"live docker snapshot collection failed: {type(exc).__name__}: {exc}"
        ) from exc
    if not isinstance(snapshot, Mapping):
        raise IsolationError("live docker snapshot collector returned no snapshot")
    report = _validate_snapshot_impl(snapshot, policy, live_evidence=True)
    report["live_git_report"] = dict(git_report)
    return report


def validate_request_target_binding(
    policy: Mapping[str, Any], request_target: Any
) -> Dict[str, Any]:
    """Bind the live request target and instance to the isolation policy."""
    if not isinstance(policy, Mapping):
        raise IsolationError("isolation policy must be an object")
    if not isinstance(request_target, Mapping):
        raise IsolationError("request_target must be an object")
    project = _require_nonempty_str(policy, "expected_project_name", "policy")
    instance_id = _require_nonempty_str(policy, "expected_instance_id", "policy")
    containers = _extract_expected_containers(policy)
    target_instance = request_target.get("instance_id")
    if target_instance != instance_id:
        raise IsolationError(
            f"request target instance_id={target_instance!r} != isolated instance {instance_id!r}"
        )
    if "project_name" in request_target and request_target.get("project_name") != project:
        raise IsolationError(
            f"request target project_name={request_target.get('project_name')!r} != {project!r}"
        )
    if "container" in request_target and request_target.get("container") != containers["backend"]:
        raise IsolationError(
            f"request target container={request_target.get('container')!r} != isolated backend {containers['backend']!r}"
        )
    endpoint = None
    for key in ("endpoint", "base_url", "url", "request_url"):
        value = request_target.get(key)
        if isinstance(value, str) and value.strip():
            endpoint = value.strip()
            break
    if endpoint is None:
        target_host = request_target.get("host")
        target_port = request_target.get("port")
        if isinstance(target_host, str) and target_host.strip() and target_port is not None:
            scheme = str(request_target.get("scheme", "http")).strip().lower()
            endpoint = f"{scheme}://{target_host.strip()}:{target_port}"
    if endpoint is None:
        raise IsolationError("request_target must specify the actual endpoint/base_url/url")
    parsed = urlparse(endpoint)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise IsolationError(f"request target endpoint {endpoint!r} is not a valid http(s) URL")
    host = parsed.hostname.lower()
    allowed_hosts = _allowed_service_hosts(policy, "backend")
    if _is_forbidden_host_token(host) or host not in allowed_hosts:
        raise IsolationError(
            f"request target host {host!r} does not map to isolated backend "
            f"{containers['backend']!r} / allowed aliases"
        )
    if parsed.port in (5432, 5433, 19530, 6379, 2379, 9000):
        raise IsolationError(
            f"request target port {parsed.port} points at a database/storage service, not backend"
        )
    expected_endpoint = policy.get("expected_request_endpoint")
    if expected_endpoint is not None:
        if not isinstance(expected_endpoint, str) or not expected_endpoint.strip():
            raise IsolationError("policy.expected_request_endpoint is empty/invalid")
        expected_parsed = urlparse(expected_endpoint.strip())
        if (
            expected_parsed.scheme != parsed.scheme
            or (expected_parsed.hostname or "").lower() != host
            or expected_parsed.port != parsed.port
            or (expected_parsed.path.rstrip("/") != parsed.path.rstrip("/"))
        ):
            raise IsolationError(
                f"request target endpoint {endpoint!r} != policy expected_request_endpoint {expected_endpoint!r}"
            )
    return {
        "instance_id": instance_id,
        "project_name": project,
        "endpoint": endpoint,
        "host": host,
        "port": parsed.port,
        "backend_container": containers["backend"],
    }


def validate_request_payload_binding(
    request_payload: Any, policy: Mapping[str, Any], target_binding: Mapping[str, Any]
) -> None:
    """If a request payload repeats target/instance fields, they must agree."""
    if not isinstance(request_payload, Mapping):
        return
    if "instance_id" in request_payload and request_payload.get("instance_id") != target_binding.get("instance_id"):
        raise IsolationError(
            f"request payload instance_id={request_payload.get('instance_id')!r} != verified {target_binding.get('instance_id')!r}"
        )
    if "project_name" in request_payload and request_payload.get("project_name") != target_binding.get("project_name"):
        raise IsolationError("request payload project_name disagrees with verified isolation project")
    endpoint = target_binding.get("endpoint")
    for key in ("endpoint", "base_url", "url", "request_url"):
        if key in request_payload:
            candidate = request_payload.get(key)
            if not isinstance(candidate, str) or candidate.strip() != endpoint:
                raise IsolationError(
                    f"request payload {key}={candidate!r} disagrees with verified request target {endpoint!r}"
                )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Fail-closed M3 experiment isolation check")
    parser.add_argument("--policy", required=True)
    parser.add_argument("--snapshot", help="offline Docker inspect JSON snapshot")
    parser.add_argument("--docker-bin", default="docker")
    args = parser.parse_args(argv)
    try:
        policy = json.loads(Path(args.policy).read_text(encoding="utf-8-sig"))
        if args.snapshot:
            snapshot = json.loads(Path(args.snapshot).read_text(encoding="utf-8-sig"))
            report = validate_isolation_snapshot(snapshot, policy)
        else:
            report = validate_live_isolation(policy, docker_bin=args.docker_bin)
    except (IsolationError, OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(
            json.dumps(
                {"status": "fail", "violations": str(exc), "error": str(exc)},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())