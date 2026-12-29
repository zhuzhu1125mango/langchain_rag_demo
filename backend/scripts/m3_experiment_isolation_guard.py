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
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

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
FORBIDDEN_BACKEND_HOST_PREFIXES = (
    "host.docker.internal",
    "localhost",
    "127.0.0.1",
    "0.0.0.0",
    "rag-dev",
)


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


def _endpoint_key_mode(key: str) -> Optional[str]:
    if key in ("POSTGRES_HOST", "MILVUS_HOST", "REDIS_HOST"):
        return "host"
    if key in ("POSTGRES_PORT", "MILVUS_PORT", "REDIS_PORT"):
        return "port"
    if key in ("MINIO_ENDPOINT", "ETCD_ENDPOINTS"):
        return "endpoint"
    return None


def _host_from_endpoint(value: str) -> Optional[str]:
    text = value.strip()
    if not text:
        return None
    if "://" in text:
        text = text.split("://", 1)[1]
    text = text.split("/", 1)[0]
    if "," in text:
        return None
    if text.startswith("["):
        return text[1 : text.find("]")] if "]" in text else None
    if ":" in text:
        return text.rsplit(":", 1)[0]
    return text


def _check_backend_endpoints(env: Mapping[str, str], policy: Mapping[str, Any]) -> list[str]:
    violations: list[str] = []
    overrides = policy.get("expected_backend_endpoints") or {}
    if not isinstance(overrides, Mapping):
        raise IsolationError("policy.expected_backend_endpoints must be an object")
    expected = dict(DEFAULT_BACKEND_ENDPOINTS)
    expected.update({str(k): str(v) for k, v in overrides.items()})
    for key, mode in ((k, _endpoint_key_mode(k)) for k in expected if _endpoint_key_mode(k)):
        if key not in env:
            continue
        actual = str(env.get(key, "")).strip()
        target = str(expected[key]).strip()
        if actual == target:
            continue
        lowered = actual.lower()
        forbidden = any(token in lowered for token in FORBIDDEN_BACKEND_HOST_PREFIXES)
        if mode == "host":
            violations.append(
                f"backend endpoint {key}={actual!r} does not point to isolated service {target!r}"
            )
        elif mode == "port":
            violations.append(
                f"backend endpoint {key}={actual!r} does not match isolated service port {target!r}"
            )
        else:
            host = _host_from_endpoint(actual)
            expected_host = _host_from_endpoint(target)
            if forbidden or host != expected_host or actual != target:
                violations.append(
                    f"backend endpoint {key}={actual!r} does not point to isolated service endpoint {target!r}"
                )
    # Explicit policy keys beyond the default monitored set still get checked.
    for key, value in env.items():
        if key in expected:
            continue
        upper = str(key).upper()
        if not any(
            token in upper
            for token in ("POSTGRES", "MILVUS", "MINIO", "REDIS", "ETCD")
        ):
            continue
        if any(word in upper for word in ("HOST", "PORT", "ENDPOINT", "URL", "URI", "ADDR", "ADDRESS", "DSN")):
            actual = str(value).strip()
            if any(tok in actual.lower() for tok in FORBIDDEN_BACKEND_HOST_PREFIXES):
                violations.append(
                    f"backend endpoint {key}={actual!r} references a shared/development service"
                )
    return violations


def validate_isolation_snapshot(
    snapshot: Mapping[str, Any],
    policy: Mapping[str, Any],
    *,
    validation_mode: str = "offline_snapshot",
) -> Dict[str, Any]:
    """Validate Docker inspect snapshot against isolation policy (fail closed)."""
    if validation_mode not in ("offline_snapshot", "live_docker_inspect"):
        raise IsolationError(f"unsupported validation_mode: {validation_mode!r}")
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
        "validation_mode": validation_mode,
        "is_live_pre_run_evidence": validation_mode == "live_docker_inspect",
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
    return {
        "worktree_toplevel": top,
        "main_toplevel": main_top,
        "git_dir": git_dir,
        "git_common_dir": common_dir,
    }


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
            mode = "offline_snapshot"
        else:
            expected_containers = _extract_expected_containers(policy)
            volumes_expected, _ = _extract_expected_volumes(policy)
            verify_git_worktree(policy["worktree_root"], policy["main_repo_root"], git_bin="git")
            snapshot = collect_docker_snapshot(
                list(expected_containers.values()),
                list(volumes_expected.values()),
                network_names=[policy["expected_network_name"]],
                docker_bin=args.docker_bin,
            )
            mode = "live_docker_inspect"
        report = validate_isolation_snapshot(snapshot, policy, validation_mode=mode)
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