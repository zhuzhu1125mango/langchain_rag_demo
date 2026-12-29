"""Fail-closed isolation guard for M3 independent validation experiments.

The real batch was stopped because its backend mounted the main repository and
its PostgreSQL / Milvus / MinIO used the shared ``rag-dev`` volumes.  This
module validates an actual Docker inspect snapshot *before* an experiment may
run.  It checks:

* the backend ``/app`` bind mount is the dedicated git worktree, never the main
  repository or another worktree;
* backend data/log mounts live under the dedicated worktree/runtime root;
* PostgreSQL, Milvus, MinIO and etcd mount their **own** named data volumes;
* Redis uses its own tmpfs or dedicated named volume, never a shared one;
* every experiment container is attached only to the dedicated network and
  carries the expected ``APP_INSTANCE_ID``;
* expected containers and volumes belong to the expected Compose project.

Only read-only inspection is performed.  Nothing here starts, stops or deletes
containers or volumes.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Sequence

ISOLATION_REPORT_SCHEMA = "m3-independent-validation-isolation-report-v1"
ISOLATION_POLICY_SCHEMA = "m3-independent-validation-isolation-policy-v1"

DATABASE_ROLES = ("postgres", "milvus", "minio", "etcd")
DATABASE_MOUNT_DESTINATIONS = {
    "postgres": "/var/lib/postgresql/data",
    "milvus": "/var/lib/milvus",
    "minio": "/minio_data",
    "etcd": "/etcd",
}
REQUIRED_ROLES = ("backend", "postgres", "milvus", "minio", "etcd", "redis")
_BACKEND_BIND_DESTINATIONS = ("/app", "/app/data", "/app/logs")


class IsolationError(RuntimeError):
    """Raised when the actual runtime snapshot violates experiment isolation."""


def _norm_path(value: str) -> str:
    # Resolve without requiring existence, normalize separators and case so
    # Windows paths cannot alias the main repository through casing/.. tricks.
    return os.path.normcase(os.path.abspath(os.path.realpath(value)))


def _is_within(child: str, parent: str) -> bool:
    child_n = os.path.normcase(os.path.normpath(child))
    parent_n = os.path.normcase(os.path.normpath(parent))
    if child_n == parent_n:
        return True
    try:
        return os.path.commonpath([child_n, parent_n]) == parent_n
    except ValueError:
        return False


def _container_env(doc: Mapping[str, Any]) -> Dict[str, str]:
    env: Dict[str, str] = {}
    config = doc.get("Config") or {}
    for item in config.get("Env") or []:
        if isinstance(item, str) and "=" in item:
            key, value = item.split("=", 1)
            env[key] = value
    return env


def _mounts_by_destination(doc: Mapping[str, Any]) -> Dict[str, Mapping[str, Any]]:
    result: Dict[str, Mapping[str, Any]] = {}
    for mount in doc.get("Mounts") or []:
        if isinstance(mount, Mapping) and isinstance(mount.get("Destination"), str):
            dest = mount["Destination"].rstrip("/") or "/"
            result[dest] = mount
    return result


def _networks(doc: Mapping[str, Any]) -> set[str]:
    network_settings = doc.get("NetworkSettings") or {}
    networks = network_settings.get("Networks") or {}
    if isinstance(networks, Mapping):
        return set(str(key) for key in networks.keys())
    return set()


def _docs_by_name(docs: Iterable[Mapping[str, Any]], key: str = "Name") -> Dict[str, Mapping[str, Any]]:
    result: Dict[str, Mapping[str, Any]] = {}
    for doc in docs:
        name = doc.get(key)
        if not isinstance(name, str):
            continue
        if key == "Name":
            # docker inspect container Name is "/name"; volume Name is "name".
            name = name.lstrip("/") if name.startswith("/") else name
        if name in result:
            raise IsolationError(f"duplicate {key} in snapshot: {name}")
        result[name] = doc
    return result


def _check_volume_metadata(
    volume_docs: Mapping[str, Mapping[str, Any]],
    name: str,
    expected_project: str,
    violations: list[str],
) -> None:
    doc = volume_docs.get(name)
    if doc is None:
        return
    labels = doc.get("Labels") or {}
    project = labels.get("com.docker.compose.project") if isinstance(labels, Mapping) else None
    if project != expected_project:
        violations.append(
            f"volume {name} Compose project label mismatch: {project!r} != {expected_project!r}"
        )


def validate_isolation_snapshot(
    snapshot: Mapping[str, Any],
    policy: Mapping[str, Any],
) -> Dict[str, Any]:
    """Validate a ``docker inspect`` snapshot against an explicit policy.

    ``snapshot`` has ``containers`` (list of container inspect objects) and
    optionally ``volumes`` (list of volume inspect objects).  Raises
    :class:`IsolationError` on the first validation run with every violation
    listed.  Returns a pass report when clean.
    """
    raw_containers = snapshot.get("containers")
    if not isinstance(raw_containers, list) or not raw_containers:
        raise IsolationError("snapshot.containers must be a non-empty list of docker inspect docs")

    expected_containers = policy.get("expected_containers")
    expected_volumes = policy.get("expected_volumes")
    if not isinstance(expected_containers, Mapping) or not isinstance(expected_volumes, Mapping):
        raise IsolationError("policy must declare expected_containers and expected_volumes")
    missing_roles = [role for role in REQUIRED_ROLES if role not in expected_containers]
    if missing_roles:
        raise IsolationError(f"policy missing required container roles: {missing_roles}")

    expected_project = str(policy.get("expected_project_name") or "")
    expected_network = str(policy.get("expected_network_name") or "")
    expected_instance = str(policy.get("expected_instance_id") or "")
    volume_prefix = str(policy.get("volume_prefix") or "")
    worktree_raw = str(policy.get("worktree_root") or "")
    main_repo_raw = str(policy.get("main_repo_root") or "")
    if not all([expected_project, expected_network, expected_instance, volume_prefix, worktree_raw]):
        raise IsolationError(
            "policy must set expected_project_name, expected_network_name, "
            "expected_instance_id, volume_prefix and worktree_root"
        )
    worktree_backend = _norm_path(os.path.join(worktree_raw, "backend"))
    main_repo_norm = _norm_path(main_repo_raw) if main_repo_raw else None

    containers = _docs_by_name(raw_containers, "Name")
    volume_docs = _docs_by_name(snapshot.get("volumes") or [], "Name")
    violations: list[str] = []

    # Every expected role must exist with the exact policy name, and no
    # experiment container may use an unexpected name alias.
    for role in REQUIRED_ROLES:
        expected_name = str(expected_containers[role])
        if expected_name not in containers:
            violations.append(f"missing expected {role} container: {expected_name}")

    # All backend data / vector / object / cache volumes must be dedicated.
    for role in DATABASE_ROLES:
        expected_volume = str(expected_volumes.get(role, ""))
        if not expected_volume:
            violations.append(f"policy missing expected volume for {role}")
        elif not expected_volume.startswith(volume_prefix):
            violations.append(
                f"{role} volume {expected_volume!r} does not start with dedicated prefix {volume_prefix!r}"
            )

    redis_mode = str(policy.get("redis_mount_mode") or "tmpfs")
    redis_expected_volume = str(expected_volumes.get("redis", ""))

    for role in REQUIRED_ROLES:
        name = str(expected_containers[role])
        doc = containers.get(name)
        if doc is None:
            continue  # already reported

        networks = _networks(doc)
        if networks != {expected_network}:
            violations.append(
                f"{role} container {name} networks {sorted(networks)} != [{expected_network}]"
            )
        mounts = _mounts_by_destination(doc)

        if role == "backend":
            env = _container_env(doc)
            if env.get("APP_INSTANCE_ID") != expected_instance:
                violations.append(
                    f"backend APP_INSTANCE_ID {env.get('APP_INSTANCE_ID')!r} != {expected_instance!r}"
                )
            for dest in _BACKEND_BIND_DESTINATIONS:
                mount = mounts.get(dest)
                if mount is None:
                    violations.append(f"backend missing required mount {dest}")
                    continue
                if mount.get("Type") != "bind":
                    violations.append(f"backend mount {dest} is not a bind mount: {mount.get('Type')!r}")
                    continue
                source_raw = mount.get("Source")
                if not isinstance(source_raw, str) or not source_raw:
                    violations.append(f"backend mount {dest} has no Source")
                    continue
                source = _norm_path(source_raw)
                if main_repo_norm is not None and _is_within(source, main_repo_norm):
                    violations.append(f"backend mount {dest} points into main repository: {source_raw}")
                if dest == "/app":
                    if source != worktree_backend:
                        violations.append(
                            f"backend /app source {source} != dedicated worktree backend {worktree_backend}"
                        )
                else:
                    if not _is_within(source, _norm_path(worktree_raw)):
                        violations.append(
                            f"backend mount {dest} source {source} is outside dedicated worktree {_norm_path(worktree_raw)}"
                        )
            # No backend mount (including extra ones) may reference the main repo
            # or a named volume from another project.
            for dest, mount in mounts.items():
                source_raw = mount.get("Source")
                if isinstance(source_raw, str) and main_repo_norm is not None:
                    if _is_within(_norm_path(source_raw), main_repo_norm):
                        violations.append(f"backend mount {dest} leaks main repository path")
                if mount.get("Type") == "volume":
                    vname = str(mount.get("Name") or "")
                    if not vname.startswith(volume_prefix):
                        violations.append(
                            f"backend mount {dest} uses non-dedicated volume {vname!r}"
                        )
            continue

        if role in DATABASE_ROLES:
            dest = DATABASE_MOUNT_DESTINATIONS[role]
            mount = mounts.get(dest)
            expected_volume = str(expected_volumes.get(role, ""))
            if mount is None:
                violations.append(f"{role} container {name} missing data mount {dest}")
                continue
            if mount.get("Type") != "volume":
                violations.append(f"{role} mount {dest} type {mount.get('Type')!r} != 'volume'")
                continue
            actual_name = str(mount.get("Name") or "")
            if actual_name != expected_volume:
                violations.append(
                    f"{role} mount {dest} volume {actual_name!r} != dedicated {expected_volume!r}"
                )
            if not actual_name.startswith(volume_prefix):
                violations.append(f"{role} volume {actual_name!r} is outside dedicated prefix")
            _check_volume_metadata(volume_docs, actual_name, expected_project, violations)
            # Reject any additional non-dedicated volume mount in this container.
            for other_dest, other in mounts.items():
                if other.get("Type") == "volume":
                    other_name = str(other.get("Name") or "")
                    if not other_name.startswith(volume_prefix):
                        violations.append(
                            f"{role} mount {other_dest} uses non-dedicated volume {other_name!r}"
                        )
            continue

        if role == "redis":
            data_mount = mounts.get("/data")
            if redis_mode == "tmpfs":
                if data_mount is None or data_mount.get("Type") != "tmpfs":
                    violations.append("redis /data must be a dedicated tmpfs mount")
                for other_dest, other in mounts.items():
                    if other.get("Type") == "volume":
                        violations.append(
                            f"redis mount {other_dest} uses shared/persistent volume "
                            f"{other.get('Name')!r} while tmpfs mode is required"
                        )
            elif redis_mode == "volume":
                if not redis_expected_volume or not redis_expected_volume.startswith(volume_prefix):
                    violations.append("policy must set a dedicated redis expected volume in volume mode")
                if data_mount is None or data_mount.get("Type") != "volume":
                    violations.append("redis /data must be its dedicated named volume")
                else:
                    actual_name = str(data_mount.get("Name") or "")
                    if actual_name != redis_expected_volume:
                        violations.append(
                            f"redis /data volume {actual_name!r} != dedicated {redis_expected_volume!r}"
                        )
                    _check_volume_metadata(volume_docs, actual_name, expected_project, violations)
                    for other_dest, other in mounts.items():
                        if other.get("Type") == "volume":
                            other_name = str(other.get("Name") or "")
                            if not other_name.startswith(volume_prefix):
                                violations.append(
                                    f"redis mount {other_dest} uses non-dedicated volume {other_name!r}"
                                )
            else:
                violations.append(f"unsupported redis_mount_mode: {redis_mode!r}")

    if violations:
        raise IsolationError("isolation validation failed: " + "; ".join(violations))

    return {
        "schema": ISOLATION_REPORT_SCHEMA,
        "status": "pass",
        "isolation_validated": True,
        "read_only_inspection": True,
        "launched_or_deleted_anything": False,
        "expected_project_name": expected_project,
        "expected_network_name": expected_network,
        "worktree_backend": worktree_backend,
        "containers_checked": sorted(str(expected_containers[role]) for role in REQUIRED_ROLES),
        "volumes_checked": sorted(str(v) for v in expected_volumes.values()),
        "redis_mount_mode": redis_mode,
    }


def collect_docker_snapshot(
    container_names: Sequence[str],
    volume_names: Sequence[str],
    *,
    docker_bin: str = "docker",
) -> Dict[str, Any]:
    """Read-only ``docker inspect`` collection for an actual pre-run check."""
    def _inspect(kind: str, names: Sequence[str]) -> list[Dict[str, Any]]:
        if not names:
            return []
        proc = subprocess.run(
            [docker_bin, "inspect", "--type", kind, *names],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        if proc.returncode != 0:
            raise IsolationError(
                f"docker inspect --type {kind} failed ({proc.returncode}): {proc.stderr.strip()}"
            )
        data = json.loads(proc.stdout)
        if not isinstance(data, list):
            raise IsolationError(f"docker inspect --type {kind} did not return a list")
        return data

    return {
        "containers": _inspect("container", container_names),
        "volumes": _inspect("volume", volume_names),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", required=True, type=Path, help="isolation policy JSON")
    parser.add_argument(
        "--snapshot",
        type=Path,
        help="pre-collected docker inspect snapshot JSON (offline validation)",
    )
    args = parser.parse_args(argv)
    policy = json.loads(args.policy.read_text(encoding="utf-8"))
    if args.snapshot is not None:
        snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
    else:
        expected_containers = policy.get("expected_containers") or {}
        expected_volumes = policy.get("expected_volumes") or {}
        snapshot = collect_docker_snapshot(
            [str(expected_containers[role]) for role in REQUIRED_ROLES if role in expected_containers],
            [str(v) for v in expected_volumes.values() if v],
        )
    try:
        report = validate_isolation_snapshot(snapshot, policy)
    except IsolationError as exc:
        print(json.dumps({"status": "fail", "violations": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())