"""Node liveness and capability projections."""

from __future__ import annotations

import json
from typing import Any

from node.core.domain.requirement_plan import valid_checks

from ..service.types import Clock, Reader, ValidationError
from ..service.values import _node_is_online
from ..workspace_policy import workspace_capability
from .projects import projects_table_exists


def _capability_supports_mode(
    capabilities: list[Any],
    required_mode: str,
) -> bool:
    for capability in capabilities:
        if not isinstance(capability, dict):
            continue
        if capability.get("mode") == required_mode:
            return True
        modes = capability.get("modes")
        if isinstance(modes, list) and required_mode in modes:
            return True
    return False


def _acceptance_catalog(capabilities: list[Any]) -> list[dict[str, Any]]:
    """Read the optional acceptance catalog advertised by a node heartbeat.

    Preserve the kind-to-path binding without exposing assertion values.
    Execution and verification still use the registered assertion pack.
    """
    for capability in capabilities:
        if not isinstance(capability, dict):
            continue
        if capability.get("type") != "acceptanceCatalog":
            continue
        checks = capability.get("checks")
        if not isinstance(checks, list):
            return []
        out: list[dict[str, Any]] = []
        for item in checks[:32]:
            if not isinstance(item, dict):
                continue
            acceptance_id = item.get("acceptanceId")
            if not isinstance(acceptance_id, str) or not acceptance_id.strip():
                continue
            summary = item.get("summary")
            if not isinstance(summary, str):
                summary = ""
            count = item.get("assertionCount")
            entry: dict[str, Any] = {
                "acceptanceId": acceptance_id.strip()[:64],
                "summary": summary.strip()[:240],
            }
            if isinstance(count, int) and count >= 0:
                entry["assertionCount"] = min(count, 1000)
            paths = item.get("paths")
            if isinstance(paths, list):
                clean_paths = [
                    path.strip()[:240]
                    for path in paths[:16]
                    if isinstance(path, str) and path.strip()
                ]
                if clean_paths:
                    entry["paths"] = clean_paths
            targets = item.get("targets")
            if isinstance(targets, list) and 0 < len(targets) == count <= 32:
                clean = []
                for target in targets:
                    if not isinstance(target, dict):
                        break
                    kind, paths = target.get("kind"), target.get("paths")
                    if not isinstance(kind, str) or not kind or len(kind) > 64:
                        break
                    if not isinstance(paths, list) or len(paths) > 16 or any(
                        not isinstance(path, str) or not 0 < len(path) <= 240 for path in paths
                    ):
                        break
                    clean.append({"kind": kind, "paths": paths})
                if len(clean) == len(targets):
                    entry["targets"] = clean
            checks_info = item.get("requirementChecks")
            if acceptance_id == "CODEUNIT" and count == 3 and valid_checks(checks_info):
                entry["requirementChecks"] = checks_info
            out.append(entry)
        return out
    return []


def _available_actions(capabilities: list[Any]) -> list[str]:
    actions: list[str] = []
    for capability in capabilities:
        action: Any = None
        if isinstance(capability, str):
            action = capability
        elif isinstance(capability, dict):
            for key in ("action", "name", "id"):
                if isinstance(capability.get(key), str):
                    action = capability[key]
                    break
        if isinstance(action, str) and action and action not in actions:
            actions.append(action)
    return actions


def list_nodes(
    reader: Reader,
    *,
    project_id: str,
    harness: str | None,
    required_mode: str | None,
    clock: Clock,
    node_online_window_seconds: int,
) -> list[dict[str, Any]]:
    if not project_id:
        raise ValidationError("projectId is required")
    rows = reader.query_all(
        "SELECT * FROM nodes WHERE project_id = ? ORDER BY node_id",
        (project_id,),
    )
    now = clock.now()
    has_project_registry = projects_table_exists(reader)
    nodes = []
    for row in rows:
        # A task can reserve a node identity before the device has ever
        # contacted us. Such rows have no valid lastSeen timestamp yet.
        if not row["last_seen"]:
            continue
        if harness and row["harness"] != harness:
            continue
        capabilities = json.loads(row["capabilities_json"] or "[]")
        if required_mode and not _capability_supports_mode(
            capabilities,
            required_mode,
        ):
            continue
        node_view = {
            "nodeId": row["node_id"],
            "capabilityRef": row["capability_ref"] or "",
            "lastSeen": row["last_seen"],
            "online": _node_is_online(
                row,
                now=now,
                window_seconds=node_online_window_seconds,
            ),
            "availableActions": _available_actions(capabilities),
            "environment": {
                "harness": row["harness"],
                "deviceVersion": row["device_version"],
            },
        }
        acceptance_checks = _acceptance_catalog(capabilities)
        if acceptance_checks:
            # Optional additive field: node-registered assertion packs are
            # shown to the simple-mode UI as human-readable check cards.
            node_view["acceptanceChecks"] = acceptance_checks
        workspace = workspace_capability(capabilities)
        if workspace is not None:
            # Optional additive field: advertised workspace providers and Git
            # facts used for task-creation preflight and display.
            node_view["workspace"] = workspace
        if has_project_registry and row["project_id"]:
            registration = reader.query_one(
                """
                SELECT host_id, host_label, source_label, kind
                FROM projects
                WHERE project_id = ? AND worker_node_id = ?
                  AND removed_at IS NULL
                """,
                (row["project_id"], row["node_id"]),
            )
            if registration is not None:
                # Registered Host binding: lets the UI show which machine and
                # local project label the selected worker serves (no path).
                node_view["host"] = {
                    "hostId": registration["host_id"],
                    "hostLabel": registration["host_label"],
                    "sourceLabel": registration["source_label"],
                    "kind": registration["kind"],
                }
        nodes.append(node_view)
    return nodes
