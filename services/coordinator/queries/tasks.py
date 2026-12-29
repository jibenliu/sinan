"""Task lists, detail, handoff and event projections."""

from __future__ import annotations

from node.core.domain.requirement_plan import review_evidence

from ..acceptance.mode import projection as acceptance_projection

import json
from typing import Any

from ..approval_policy import (
    _task_maker_checker,
    _task_required_approvals,
    approval_policy_view,
)
from ..scenario_packs import ScenarioPackRegistry, scenario_pack_origin_from_row


def _execution_view(row: Any) -> dict[str, Any]:
    """Optional execution intent; omitted for legacy tasks and old DB rows."""
    result: dict[str, Any] = {}
    columns = row.keys()
    for column, wire in (
        ("delivery_type", "deliveryType"),
        ("workspace_mode", "workspaceMode"),
        ("development_session", "developmentSession"),
    ):
        if column in columns and row[column] is not None:
            result[wire] = row[column]
    if "expected_session_version_json" in columns and row["expected_session_version_json"] is not None:
        result["expectedSessionVersion"] = json.loads(row["expected_session_version_json"])
    return result
from ..service.types import Clock, Connection, NotFound, Reader, ValidationError
from ..service.values import _parse_time
from .approvals import _approval_view, _load_approval_decisions
from .issues import _load_issue_origins


def _instruction_preview(text: Any, max_chars: int = 200) -> str | None:
    """First line of a goal instruction, control-stripped and bounded."""
    if not isinstance(text, str) or not text:
        return None
    first_line = text.replace("\r\n", "\n").replace("\r", "\n").split("\n", 1)[0]
    cleaned = "".join(
        " " if ch in "\t" else ("" if (ord(ch) < 32 or 127 <= ord(ch) <= 159) else ch)
        for ch in first_line
    )
    collapsed = " ".join(cleaned.split()).strip()
    if not collapsed:
        return None
    return collapsed[:max_chars]


def _control_command_view(row: Any) -> dict[str, Any]:
    """Web-readable projection of the latest control command on a task.

    Includes P4 REQUEST_STOP/CANCEL_RUN/REQUEST_REPLAN/STEER_RUN and the
    approval-bound A3 CANCEL_RUN/REQUEST_REPLAN. STEER_RUN is a soft
    active-turn steer; stop/cancel/replan share the STOPPING/CANCELLED path.
    """
    return {
        "commandId": row["command_id"],
        "kind": row["kind"],
        "status": row["status"],
        "runId": row["run_id"],
        "epoch": None if row["epoch"] is None else str(row["epoch"]),
        "expectedPhase": row["expected_phase"],
        "instruction": row["instruction"],
        "targetNodeId": row["target_node_id"],
        "claimedBy": row["claimed_by"],
        "nativeReceipt": (
            json.loads(row["native_receipt_json"])
            if row["native_receipt_json"]
            else None
        ),
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _takeover_view(row: Any) -> dict[str, Any]:
    return {
        "takeoverId": row["takeover_id"],
        "taskId": row["task_id"],
        "state": row["state"],
        "fromRunId": row["from_run_id"],
        "fromEpoch": str(row["from_epoch"]),
        "fromGoalVersion": row["from_goal_version"],
        "sourceNodeId": row["source_node_id"],
        "targetNodeId": row["target_node_id"],
        "exportCommandId": row["export_command_id"],
        "startCommandId": row["start_command_id"],
        "toRunId": row["to_run_id"],
        "bundleDigest": row["bundle_digest"],
        "bundleSize": row["bundle_size"],
        "error": row["error"],
        "reason": row["reason"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _project_outbox_event(
    task_row: Any,
    outbox_row: Any,
) -> dict[str, Any]:
    payload = json.loads(outbox_row["payload_json"])
    run_id = (
        payload.get("runId")
        or task_row["current_run_id"]
        or f"task:{task_row['task_id']}"
    )
    event: dict[str, Any] = {
        "schemaVersion": "1",
        "eventId": f"outbox:{outbox_row['outbox_id']}",
        "kind": outbox_row["event_type"],
        "taskId": task_row["task_id"],
        "runId": str(run_id),
        "goalVersion": task_row["goal_version"],
        "streamId": f"task:{task_row['task_id']}",
        "seq": str(outbox_row["outbox_id"]),
        "payloadRef": f"outbox:{outbox_row['outbox_id']}",
        "observedAt": outbox_row["created_at"],
        "receivedAt": outbox_row["created_at"],
    }
    epoch = payload.get("epoch")
    if isinstance(epoch, int):
        event["epoch"] = str(epoch)
    elif isinstance(epoch, str) and epoch:
        event["epoch"] = epoch
    return event


def list_tasks(
    reader: Reader,
    *,
    project_id: str | None,
    creator: str | None,
    limit: int,
    actor: str | None,
    authorized_projects: frozenset[str] | None,
    approver_projects: frozenset[str],
    has_approver_authority: bool,
    cursor: int,
    clock: Clock,
    enforce_device_scope: bool,
) -> dict[str, Any]:
    query = "SELECT rowid AS task_rowid, * FROM tasks WHERE 1 = 1"
    parameters: list[Any] = []
    if project_id:
        query += " AND project_id = ?"
        parameters.append(project_id)
    elif authorized_projects is not None:
        if not authorized_projects:
            return {
                "items": [],
                "nextCursor": str(cursor),
                "hasMore": False,
            }
        placeholders = ", ".join("?" for _ in authorized_projects)
        query += f" AND project_id IN ({placeholders})"
        parameters.extend(sorted(authorized_projects))
    if enforce_device_scope and authorized_projects is not None:
        if not has_approver_authority:
            # Existing own-tasks-only semantics for non-approvers.
            query += " AND creator = ?"
            parameters.append(actor)
        elif creator:
            query += " AND creator = ?"
            parameters.append(creator)
            if creator != actor:
                # Another creator's tasks are visible only when they are
                # maker-checker tasks in an approver project.
                if not approver_projects:
                    return {
                        "items": [],
                        "nextCursor": str(cursor),
                        "hasMore": False,
                    }
                placeholders = ", ".join(
                    "?" for _ in approver_projects
                )
                query += (
                    " AND maker_checker_required = 1"
                    f" AND project_id IN ({placeholders})"
                )
                parameters.extend(sorted(approver_projects))
        else:
            # Own tasks plus maker-checker tasks in approver projects.
            if approver_projects:
                placeholders = ", ".join(
                    "?" for _ in approver_projects
                )
                query += (
                    " AND (creator = ? OR"
                    " (maker_checker_required = 1"
                    f" AND project_id IN ({placeholders})))"
                )
                parameters.append(actor)
                parameters.extend(sorted(approver_projects))
            else:
                query += " AND creator = ?"
                parameters.append(actor)
    elif creator:
        query += " AND creator = ?"
        parameters.append(creator)
    if cursor:
        query += " AND rowid < ?"
        parameters.append(cursor)
    query += " ORDER BY rowid DESC LIMIT ?"
    parameters.append(limit + 1)
    rows = reader.query_all(query, tuple(parameters))
    has_more = len(rows) > limit
    rows = rows[:limit]
    issue_origins = _load_issue_origins(
        reader,
        [row["task_id"] for row in rows],
    )
    task_ids = [row["task_id"] for row in rows]
    instruction_by_key: dict[tuple[str, str], Any] = {}
    pending_counts: dict[str, int] = {task_id: 0 for task_id in task_ids}
    if task_ids:
        placeholders = ", ".join("?" for _ in task_ids)
        goal_rows = reader.query_all(
            f"""
            SELECT task_id, version, instruction_ref
            FROM goal_versions
            WHERE task_id IN ({placeholders})
            """,
            tuple(task_ids),
        )
        for goal_row in goal_rows:
            instruction_by_key[
                (goal_row["task_id"], str(goal_row["version"]))
            ] = goal_row["instruction_ref"]
        if reader.query_all(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'approvals'"
        ):
            approval_rows = reader.query_all(
                f"""
                SELECT task_id, expires_at
                FROM approvals
                WHERE state = 'PENDING' AND task_id IN ({placeholders})
                """,
                tuple(task_ids),
            )
            now = clock.now()
            for approval_row in approval_rows:
                try:
                    expires = _parse_time(approval_row["expires_at"])
                except (TypeError, ValueError):
                    effective = True
                else:
                    effective = expires > now
                if effective:
                    pending_counts[approval_row["task_id"]] = (
                        pending_counts.get(approval_row["task_id"], 0)
                        + 1
                    )
    items = [
        {
            "taskId": row["task_id"],
            "projectId": row["project_id"],
            "creator": row["creator"],
            "clientTaskId": row["client_task_id"],
            "goalVersion": row["goal_version"],
            "phase": row["phase"],
            "rev": str(row["rev"]),
            "currentRunId": row["current_run_id"],
            "scenarioPackId": (
                row["scenario_pack_id"]
                if "scenario_pack_id" in row.keys()
                else None
            ),
            "scenarioPackVersion": (
                row["scenario_pack_version"]
                if "scenario_pack_version" in row.keys()
                else None
            ),
            "makerCheckerRequired": _task_maker_checker(row),
            "requiredApprovals": _task_required_approvals(row),
            "issueOrigin": issue_origins.get(row["task_id"]),
            "instructionPreview": _instruction_preview(
                instruction_by_key.get(
                    (row["task_id"], str(row["goal_version"]))
                )
            ),
            "pendingApprovalCount": pending_counts.get(row["task_id"], 0),
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
            **_execution_view(row),
        }
        for row in rows
    ]
    next_cursor = str(rows[-1]["task_rowid"]) if rows else str(cursor)
    return {
        "items": items,
        "nextCursor": next_cursor,
        "hasMore": has_more,
    }


def get_task(
    reader: Reader,
    *,
    task_id: str,
    clock: Clock,
    scenario_pack_registry: ScenarioPackRegistry,
) -> dict[str, Any]:
    row = reader.query_one(
        "SELECT * FROM tasks WHERE task_id = ?",
        (task_id,),
    )
    if row is None:
        raise NotFound("task not found")
    goal_row = reader.query_one(
        "SELECT * FROM goal_versions WHERE task_id = ? AND version = ?",
        (task_id, row["goal_version"]),
    )
    goal = None
    review = {}
    if goal_row is not None:
        if "requirement_plan_json" in goal_row.keys() and goal_row["requirement_plan_json"]:
            review = json.loads(goal_row["requirement_plan_json"])
            if row["current_run_id"]:
                latest = reader.query_one(
                    "SELECT assertion_results_json FROM evidence_bundles "
                    "WHERE task_id=? AND run_id=? AND goal_version=? ORDER BY rowid DESC LIMIT 1",
                    (task_id, row["current_run_id"], row["goal_version"]),
                )
                if latest:
                    proof = review_evidence(review, json.loads(latest["assertion_results_json"]))
                    review["results"] = proof or {k: ["UNKNOWN"] * review["exampleCount"]
                                                  for k in ("baseline", "candidate")}
        goal = {
            "instructionRef": goal_row["instruction_ref"],
            "allow": json.loads(goal_row["allow_json"]),
            "deny": json.loads(goal_row["deny_json"]),
            "acceptanceRefs": json.loads(goal_row["acceptance_refs_json"]),
            "sourceRefs": json.loads(goal_row["source_refs_json"]),
            "digest": goal_row["digest"],
        }
    now = clock.now()
    approval_rows = reader.query_all(
        """
        SELECT * FROM approvals
        WHERE task_id = ?
        ORDER BY created_at DESC, rowid DESC
        """,
        (task_id,),
    )
    approval_decisions = _load_approval_decisions(
        reader,
        [approval_row["approval_id"] for approval_row in approval_rows],
    )
    current_run_epoch: str | None = None
    current_run_node_id: str | None = None
    if row["current_run_id"]:
        run_row = reader.query_one(
            "SELECT epoch, node_id FROM runs WHERE run_id = ?",
            (row["current_run_id"],),
        )
        if run_row is not None:
            current_run_epoch = str(run_row["epoch"])
            current_run_node_id = run_row["node_id"]
    control_row = reader.query_one(
        """
        SELECT rowid AS control_rowid, * FROM commands
        WHERE task_id = ?
          -- Includes STEER_RUN so Q1 can show an active steer command.
          AND kind IN (
              'REQUEST_STOP', 'CANCEL_RUN', 'REQUEST_REPLAN', 'STEER_RUN'
          )
        ORDER BY rowid DESC
        LIMIT 1
        """,
        (task_id,),
    )
    output_apply_retry_row = reader.query_one(
        """
        SELECT rowid AS control_rowid, * FROM commands
        WHERE task_id = ? AND kind = 'RETRY_OUTPUT_APPLY'
        ORDER BY rowid DESC
        LIMIT 1
        """,
        (task_id,),
    )
    latest_handoff = None
    if row["current_run_id"]:
        handoff_row = reader.query_one(
            """
            SELECT summary_json FROM run_handoffs
            WHERE task_id = ? AND to_run_id = ?
            ORDER BY rowid DESC
            LIMIT 1
            """,
            (task_id, row["current_run_id"]),
        )
        if handoff_row is not None:
            latest_handoff = json.loads(handoff_row["summary_json"])
    latest_takeover_id = (
        row["latest_takeover_id"]
        if "latest_takeover_id" in row.keys()
        else None
    )
    takeover_row = None
    if isinstance(latest_takeover_id, str) and latest_takeover_id:
        takeover_row = reader.query_one(
            "SELECT * FROM takeover_requests WHERE takeover_id = ?",
            (latest_takeover_id,),
        )
    latest_takeover = (
        _takeover_view(takeover_row)
        if takeover_row is not None
        else None
    )
    scenario_pack = scenario_pack_origin_from_row(
        row,
        registry=scenario_pack_registry,
    )
    issue_origin = _load_issue_origins(
        reader,
        [row["task_id"]],
    ).get(row["task_id"])
    return {
        **acceptance_projection(reader, row),
        **({"outputReceipt": json.loads(row["output_receipt_json"])}
           if row["phase"] == "DONE" and "output_receipt_json" in row.keys()
           and row["output_receipt_json"] else {}),
        **({"outputApply": json.loads(row["output_apply_json"])}
           if row["phase"] == "DONE" and "output_apply_json" in row.keys()
           and row["output_apply_json"] else {}),
        "taskId": row["task_id"],
        "projectId": row["project_id"],
        "creator": row["creator"],
        "clientTaskId": row["client_task_id"],
        "goalVersion": row["goal_version"],
        "phase": row["phase"],
        "rev": str(row["rev"]),
        "currentRunId": row["current_run_id"],
        "currentRunEpoch": current_run_epoch,
        "currentRunNodeId": current_run_node_id,
        **_execution_view(row),
        "latestControlCommand": (
            _control_command_view(control_row)
            if control_row is not None
            else None
        ),
        "latestOutputApplyRetry": (
            _control_command_view(output_apply_retry_row)
            if output_apply_retry_row is not None
            else None
        ),
        "latestHandoff": latest_handoff,
        "latestTakeover": latest_takeover,
        "scenarioPack": scenario_pack,
        "issueOrigin": issue_origin,
        "approvalPolicy": approval_policy_view(
            _task_maker_checker(row),
            _task_required_approvals(row),
        ),
        "goal": goal,
        **({"requirementReview": review} if review else {}),
        "approvals": [
            _approval_view(
                approval_row,
                row,
                now,
                decisions=approval_decisions.get(
                    approval_row["approval_id"],
                    [],
                ),
            )
            for approval_row in approval_rows
        ],
    }


def get_run_handoff(conn: Connection, *, run_id: str, task_row: Any) -> dict[str, Any]:
    handoff_row = conn.execute(
        """
        SELECT summary_json FROM run_handoffs
        WHERE task_id = ? AND to_run_id = ?
        ORDER BY rowid DESC
        LIMIT 1
        """,
        (task_row["task_id"], run_id),
    ).fetchone()
    if handoff_row is None:
        raise NotFound("no handoff recorded for run")
    return json.loads(handoff_row["summary_json"])


def get_task_events(
    reader: Reader,
    *,
    task_id: str,
    after_cursor: str | None,
    limit: int,
    kind: str | None,
) -> dict[str, Any]:
    task_row = reader.query_one(
        "SELECT * FROM tasks WHERE task_id = ?",
        (task_id,),
    )
    if task_row is None:
        raise NotFound("task not found")
    if after_cursor is None or after_cursor == "":
        cursor = 0
    else:
        try:
            cursor = int(after_cursor)
        except ValueError as error:
            raise ValidationError("afterCursor must be an integer") from error
    if cursor < 0:
        raise ValidationError("afterCursor must be non-negative")
    if limit < 1 or limit > 100:
        raise ValidationError("limit must be between 1 and 100")
    if kind is not None and not isinstance(kind, str):
        raise ValidationError("kind must be a string")
    query = """
        SELECT * FROM outbox
        WHERE task_id = ? AND outbox_id > ?
    """
    parameters: list[Any] = [task_id, cursor]
    if kind:
        query += " AND event_type = ?"
        parameters.append(kind)
    query += " ORDER BY outbox_id ASC LIMIT ?"
    parameters.append(limit + 1)
    rows = reader.query_all(query, tuple(parameters))
    has_more = len(rows) > limit
    rows = rows[:limit]
    items = [_project_outbox_event(task_row, row) for row in rows]
    next_cursor = str(rows[-1]["outbox_id"]) if rows else str(cursor)
    return {
        "items": items,
        "nextCursor": next_cursor,
        "hasMore": has_more,
        "gaps": [],
    }
