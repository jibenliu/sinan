"""Read-only project registry queries and binding checks."""

from __future__ import annotations

import json
import re
from typing import Any

from ..service.values import _node_is_online

PROJECT_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{0,63}$")


def projects_table_exists(conn: Any) -> bool:
    """Return whether migration 025 has been applied to this connection."""
    sql = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'projects'"
    if hasattr(conn, "query_one"):
        row = conn.query_one(sql)
    else:
        row = conn.execute(sql).fetchone()
    return row is not None


def active_project_for_worker(conn: Any, node_id: str) -> Any | None:
    """Return the active project row bound to ``node_id``, if any."""
    if not projects_table_exists(conn):
        return None
    return conn.execute(
        "SELECT * FROM projects WHERE worker_node_id = ? AND removed_at IS NULL",
        (node_id,),
    ).fetchone()


def active_project_binding(conn: Any, project_id: str) -> Any | None:
    """Return the active registration for ``project_id``, if any."""
    if not projects_table_exists(conn):
        return None
    return conn.execute(
        "SELECT * FROM projects WHERE project_id = ? AND removed_at IS NULL",
        (project_id,),
    ).fetchone()


def project_registration(conn: Any, project_id: str) -> Any | None:
    """Return the project registration row, including removed tombstones."""
    if not projects_table_exists(conn):
        return None
    return conn.execute(
        "SELECT * FROM projects WHERE project_id = ?",
        (project_id,),
    ).fetchone()


def directory_project_metadata(
    reader: Any,
    project_id: str,
) -> dict[str, Any] | None:
    """Bounded project registration metadata for the P1 node directory.

    Node Console uses this to distinguish a Host-managed project from a legacy
    single-project runner even when the Host worker is offline. Only identity
    and Host labels are exposed; local source paths never enter the response.
    """
    if not projects_table_exists(reader):
        return None
    sql = "SELECT * FROM projects WHERE project_id = ?"
    if hasattr(reader, "query_one"):
        row = reader.query_one(sql, (project_id,))
    else:
        row = reader.execute(sql, (project_id,)).fetchone()
    if row is None:
        return {
            "projectId": project_id,
            "registered": False,
            "removed": False,
            "kind": "unknown",
        }
    removed = row["removed_at"] is not None
    metadata: dict[str, Any] = {
        "projectId": project_id,
        "registered": not removed,
        "removed": removed,
        "kind": row["kind"],
    }
    if not removed:
        metadata["hostId"] = row["host_id"]
        metadata["hostLabel"] = row["host_label"]
        metadata["workerNodeId"] = row["worker_node_id"]
    return metadata


def _visible(project_id: str, allowed: frozenset[str] | None) -> bool:
    return allowed is None or project_id in allowed


def _online(node: Any, now: Any, window_seconds: int) -> bool:
    return _node_is_online(
        node,
        now=now,
        window_seconds=window_seconds,
    )


def _profile_summary(row: Any) -> dict[str, Any]:
    try:
        value = json.loads(row["profile_summary_json"] or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _project_view(
    row: Any,
    node_rows: list[Any],
    *,
    now: Any,
    node_online_window_seconds: int,
) -> dict[str, Any]:
    online = [
        node
        for node in node_rows
        if _online(node, now, node_online_window_seconds)
    ]
    worker_online = any(
        node["node_id"] == row["worker_node_id"] for node in online
    )
    return {
        "projectId": row["project_id"],
        "displayName": row["display_name"],
        "kind": row["kind"],
        "registered": True,
        "sourceLabel": row["source_label"],
        "hostId": row["host_id"],
        "hostLabel": row["host_label"],
        "workerNodeId": row["worker_node_id"],
        "workerOnline": worker_online,
        "gitRemoteIdentity": row["git_remote_identity"],
        "profileSummary": _profile_summary(row),
        "nodeCount": len(node_rows),
        "onlineNodeCount": len(online),
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _legacy_project_view(
    project_id: str,
    node_rows: list[Any],
    *,
    now: Any,
    node_online_window_seconds: int,
) -> dict[str, Any]:
    online = [
        node
        for node in node_rows
        if _online(node, now, node_online_window_seconds)
    ]
    return {
        "projectId": project_id,
        "displayName": project_id,
        "kind": "unknown",
        "registered": False,
        "sourceLabel": "",
        "hostId": "",
        "hostLabel": "",
        "workerNodeId": None,
        "workerOnline": None,
        "gitRemoteIdentity": None,
        "profileSummary": {},
        "nodeCount": len(node_rows),
        "onlineNodeCount": len(online),
        "createdAt": None,
        "updatedAt": None,
    }


def list_projects(
    reader: Any,
    *,
    allowed_projects: frozenset[str] | None,
    clock: Any,
    node_online_window_seconds: int,
) -> list[dict[str, Any]]:
    """List accessible registered projects plus legacy node projects.

    Legacy projects (nodes whose project has no registry row) stay visible so
    existing single-project deployments keep working. Removed registrations
    are tombstones and never fall back to the legacy view.
    """

    now = clock.now()
    node_rows = reader.query_all("SELECT * FROM nodes ORDER BY node_id")
    grouped: dict[str, list[Any]] = {}
    for node in node_rows:
        project_id = node["project_id"]
        if isinstance(project_id, str) and project_id:
            grouped.setdefault(project_id, []).append(node)
    registered_rows: list[Any] = []
    if projects_table_exists(reader):
        registered_rows = reader.query_all(
            "SELECT * FROM projects ORDER BY project_id"
        )
    views: list[dict[str, Any]] = []
    known_projects: set[str] = set()
    for row in registered_rows:
        project_id = row["project_id"]
        known_projects.add(project_id)
        if row["removed_at"] is not None:
            continue
        if not _visible(project_id, allowed_projects):
            continue
        views.append(
            _project_view(
                row,
                grouped.get(project_id, []),
                now=now,
                node_online_window_seconds=node_online_window_seconds,
            )
        )
    for project_id in sorted(grouped):
        if project_id in known_projects:
            continue
        if not _visible(project_id, allowed_projects):
            continue
        views.append(
            _legacy_project_view(
                project_id,
                grouped[project_id],
                now=now,
                node_online_window_seconds=node_online_window_seconds,
            )
        )
    views.sort(key=lambda item: item["projectId"])
    return views


def get_project(
    reader: Any,
    project_id: str,
    *,
    allowed_projects: frozenset[str] | None,
    clock: Any,
    node_online_window_seconds: int,
) -> dict[str, Any] | None:
    for view in list_projects(
        reader,
        allowed_projects=allowed_projects,
        clock=clock,
        node_online_window_seconds=node_online_window_seconds,
    ):
        if view["projectId"] == project_id:
            return view
    return None
