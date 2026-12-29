"""Issue origins and duplicate task responses, including legacy database handling."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ..approval_policy import (
    _task_maker_checker,
    _task_required_approvals,
    approval_policy_view,
)
from ..github_intake import PROVIDER as GITHUB_PROVIDER
from ..service.types import Connection, Reader
from .lookups import _issue_tasks_table_exists


def _issue_origin_public_row(row: Any) -> dict[str, Any]:
    return {
        "provider": str(row["provider"] or GITHUB_PROVIDER),
        "repo": str(row["repo"]),
        "issueNumber": int(row["issue_number"]),
        "issueUrl": str(row["issue_url"]),
        "title": str(row["issue_title"] or ""),
        "author": str(row["issue_author"] or "unknown"),
    }


def _load_issue_origins(
    store: Reader,
    task_ids: Iterable[str],
) -> dict[str, dict[str, Any]]:
    """Load public issueOrigin views per task; old-DB safe (no table -> {})."""
    ids = [task_id for task_id in task_ids]
    if not ids:
        return {}
    if not store.query_all(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' "
        "AND name = 'issue_tasks'"
    ):
        return {}
    placeholders = ", ".join("?" for _ in ids)
    rows = store.query_all(
        f"""
        SELECT provider, repo, issue_number, task_id, issue_url,
               issue_title, issue_author
        FROM issue_tasks
        WHERE task_id IN ({placeholders})
        """,
        tuple(ids),
    )
    return {
        row["task_id"]: _issue_origin_public_row(row)
        for row in rows
    }


def _issue_duplicate_response(
    conn: Connection,
    issue_row: Any,
) -> dict[str, Any]:
    """Build the 200 duplicate response for an already-linked issue."""
    repo = str(issue_row["repo"])
    issue_number = int(issue_row["issue_number"])
    issue_url = str(issue_row["issue_url"])
    task_row = conn.execute(
        "SELECT * FROM tasks WHERE task_id = ?",
        (issue_row["task_id"],),
    ).fetchone()
    command_row = conn.execute(
        """
        SELECT command_id, target_node_id FROM commands
        WHERE task_id = ? AND kind = 'START_RUN'
        ORDER BY rowid ASC LIMIT 1
        """,
        (issue_row["task_id"],),
    ).fetchone()
    scenario_pack = None
    approval_policy = approval_policy_view(True, 1)
    creator = f"github:{repo}#{issue_number}"
    project_id = str(issue_row["project_id"])
    node_id = None
    if task_row is not None:
        creator = task_row["creator"]
        project_id = task_row["project_id"]
        if "scenario_pack_id" in task_row.keys() and task_row[
            "scenario_pack_id"
        ]:
            scenario_pack = {
                "id": task_row["scenario_pack_id"],
                "version": task_row["scenario_pack_version"],
                "name": task_row["scenario_pack_name"],
                "riskLevel": task_row["scenario_pack_risk_level"],
                "templateDigest": task_row[
                    "scenario_pack_template_digest"
                ],
            }
        approval_policy = approval_policy_view(
            _task_maker_checker(task_row),
            _task_required_approvals(task_row),
        )
    if command_row is not None:
        node_id = command_row["target_node_id"]
    return {
        "status": "duplicate",
        "taskId": issue_row["task_id"],
        "commandId": (
            command_row["command_id"]
            if command_row is not None
            else None
        ),
        "provider": str(issue_row["provider"] or GITHUB_PROVIDER),
        "repo": repo,
        "issueNumber": issue_number,
        "issueUrl": issue_url,
        "creator": creator,
        "projectId": project_id,
        "nodeId": node_id,
        "scenarioPack": scenario_pack,
        "approvalPolicy": approval_policy,
    }


def find_issue_task_response(
    conn: Connection,
    *,
    provider: str,
    repo: str,
    issue_number: int,
) -> dict[str, Any] | None:
    if not _issue_tasks_table_exists(conn):
        return None
    row = conn.execute(
        """
        SELECT * FROM issue_tasks
        WHERE provider = ? AND repo = ? AND issue_number = ?
        """,
        (provider, repo, issue_number),
    ).fetchone()
    if row is None:
        return None
    return _issue_duplicate_response(conn, row)
