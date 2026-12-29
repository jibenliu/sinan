"""Read-only projections for coordinator development sessions."""

from __future__ import annotations

from typing import Any

from ..service.types import NotFound, Reader

SESSION_STATES = ("ACTIVE", "NEEDS_SYNC", "CLOSED")
SESSION_TASK_INITIAL_STATE = "PENDING"
TERMINAL_TASK_PHASES = ("DONE", "CANCELLED", "FAILED")
DEFAULT_LIST_LIMIT = 50
MAX_LIST_LIMIT = 100
MAX_SESSION_TASKS = 100

_TERMINAL_PHASES_SQL = ", ".join(f"'{phase}'" for phase in TERMINAL_TASK_PHASES)
_LIVE_ACTIVE_TASK_SQL = f"""
    (
        SELECT link.task_id
        FROM development_session_tasks AS link
        JOIN tasks AS task ON task.task_id = link.task_id
        WHERE link.session_id = ds.session_id
          AND task.phase NOT IN ({_TERMINAL_PHASES_SQL})
        ORDER BY link.rowid ASC
        LIMIT 1
    ) AS live_active_task_id
"""


class _ConnectionReader:
    """Adapt a sqlite3-style connection to the Reader protocol."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def query_one(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        return self._conn.execute(sql, params).fetchone()

    def query_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[Any]:
        return self._conn.execute(sql, params).fetchall()


def connection_reader(conn: Any) -> Reader:
    return _ConnectionReader(conn)


def _session_view(
    row: Any,
) -> dict[str, Any]:
    keys = row.keys()
    active_task_id = (
        row["live_active_task_id"]
        if "live_active_task_id" in keys
        else row["active_task_id"]
    )
    return {
        "sessionId": row["session_id"],
        "projectId": row["project_id"],
        "nodeId": row["node_id"],
        "branch": row["branch"],
        "state": row["state"],
        "baseRef": row["base_ref"],
        "baseCommit": row["base_commit"],
        "headCommit": row["head_commit"],
        "activeTaskId": active_task_id,
        "creator": row["creator"],
        "taskCount": int(row["task_count"] or 0),
        "latestTaskId": row["last_task_id"],
        "latestTaskState": row["last_task_state"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _task_link_view(link: Any, task_row: Any | None) -> dict[str, Any]:
    return {
        "taskId": link["task_id"],
        "nodeId": link["node_id"],
        "runId": link["run_id"],
        "state": link["state"],
        "phase": task_row["phase"] if task_row is not None else None,
        "branch": link["branch"],
        "baseRef": link["base_ref"],
        "baseCommit": link["base_commit"],
        "headCommit": link["head_commit"],
        "creator": link["creator"],
        "createdAt": link["created_at"],
        "updatedAt": link["updated_at"],
    }


def _task_phases(reader: Reader, task_ids: list[str]) -> dict[str, Any]:
    if not task_ids:
        return {}
    placeholders = ", ".join("?" for _ in task_ids)
    rows = reader.query_all(
        f"""
        SELECT task_id, phase, current_run_id
        FROM tasks
        WHERE task_id IN ({placeholders})
        """,
        tuple(task_ids),
    )
    return {row["task_id"]: row for row in rows}


def list_sessions(
    reader: Reader,
    *,
    project_id: str,
    node_id: str | None = None,
    state: str | None = None,
    limit: int = DEFAULT_LIST_LIMIT,
) -> dict[str, Any]:
    query = (
        "SELECT ds.rowid AS session_rowid, ds.*, "
        f"{_LIVE_ACTIVE_TASK_SQL} "
        "FROM development_sessions AS ds "
        "WHERE ds.project_id = ?"
    )
    parameters: list[Any] = [project_id]
    if node_id is not None:
        query += " AND ds.node_id = ?"
        parameters.append(node_id)
    if state is not None:
        query += " AND ds.state = ?"
        parameters.append(state)
    query += " ORDER BY ds.updated_at DESC, ds.rowid DESC LIMIT ?"
    parameters.append(limit + 1)
    rows = reader.query_all(query, tuple(parameters))
    has_more = len(rows) > limit
    rows = rows[:limit]
    items = [_session_view(row) for row in rows]
    return {"items": items, "hasMore": has_more, "limit": limit}


def get_session_detail(
    reader: Reader,
    *,
    project_id: str,
    session_id: str,
) -> dict[str, Any]:
    row = reader.query_one(
        f"""
        SELECT ds.*, {_LIVE_ACTIVE_TASK_SQL}
        FROM development_sessions AS ds
        WHERE ds.session_id = ? AND ds.project_id = ?
        """,
        (session_id, project_id),
    )
    if row is None:
        raise NotFound("development session not found")
    links = reader.query_all(
        """
        SELECT rowid AS link_rowid, * FROM development_session_tasks
        WHERE session_id = ?
        ORDER BY created_at DESC, rowid DESC
        LIMIT ?
        """,
        (session_id, MAX_SESSION_TASKS + 1),
    )
    tasks_truncated = len(links) > MAX_SESSION_TASKS
    links = links[:MAX_SESSION_TASKS]
    task_rows = _task_phases(reader, [link["task_id"] for link in links])
    view = _session_view(row)
    view["tasks"] = [
        _task_link_view(link, task_rows.get(link["task_id"]))
        for link in links
    ]
    view["tasksTruncated"] = tasks_truncated
    return view
