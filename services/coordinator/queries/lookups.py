"""Read helpers for existing task, plan and issue rows."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..service.types import Connection, NotFound


def _table_exists(conn: Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    ).fetchone()
    return row is not None


def _issue_tasks_table_exists(conn: Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' "
        "AND name = 'issue_tasks'"
    ).fetchone()
    return row is not None


def _load_plan_row(
    conn: Connection,
    task_id: str,
    goal_version: str,
) -> Any | None:
    if not _table_exists(conn, "plans"):
        return None
    return conn.execute(
        """
        SELECT * FROM plans
        WHERE task_id = ? AND goal_version = ?
        """,
        (task_id, str(goal_version)),
    ).fetchone()


def _expected_run_plan_ref(
    conn: Connection,
    task_row: Any,
    run: Any,
) -> str | None:
    if run is None:
        return None
    run_keys = run.keys()
    run_plan_ref = run["plan_ref"] if "plan_ref" in run_keys else None
    if isinstance(run_plan_ref, str) and run_plan_ref:
        return run_plan_ref
    plan_row = _load_plan_row(
        conn,
        task_row["task_id"],
        run["goal_version"],
    )
    if plan_row is not None:
        return plan_row["plan_ref"]
    return None


def _select_projection_run(
    conn: Connection,
    task_row: Any,
    run_id: str | None,
) -> Any | None:
    if run_id is not None:
        run = conn.execute(
            "SELECT * FROM runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        if run is None or run["task_id"] != task_row["task_id"]:
            raise NotFound("run not found")
        return run
    if task_row["current_run_id"]:
        run = conn.execute(
            "SELECT * FROM runs WHERE run_id = ?",
            (task_row["current_run_id"],),
        ).fetchone()
        if run is not None:
            return run
    return conn.execute(
        """
        SELECT * FROM runs
        WHERE task_id = ? AND goal_version = ?
        ORDER BY epoch DESC, rowid DESC
        LIMIT 1
        """,
        (task_row["task_id"], task_row["goal_version"]),
    ).fetchone()


@dataclass(frozen=True)
class TransactionReader:
    """Expose the existing transaction to projections that also use plain reads."""

    conn: Connection

    def query_one(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        return self.conn.execute(sql, params).fetchone()

    def query_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[Any]:
        return self.conn.execute(sql, params).fetchall()
