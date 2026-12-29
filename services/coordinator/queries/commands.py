"""Read-only command lookups and cursor polling."""

from __future__ import annotations

import json
import time
from typing import Any

from ..service.types import NotFound, Reader, ValidationError


def _verification_fields(reader, row):
    if row["kind"] not in {"REVERIFY_CANDIDATE", "REWORK_CANDIDATE"}:
        return {}
    action = reader.query_one(
        "SELECT grant_json FROM verification_actions WHERE command_id=?", (row["command_id"],)
    )
    if not action:
        raise NotFound("missing verification action")
    grant = json.loads(action["grant_json"])
    fields = {key: grant[key] for key in ("taskId", "attemptId", "actionId", "baselineDigest",
                                         "candidateDigest", "contractDigest", "artifactRef", "workspaceRev")}
    if row["kind"] == "REWORK_CANDIDATE":
        fields.update(feedback=grant["failures"], grantDigest=row["payload_digest"],
                      deadline=grant["deadline"], remainingBudget=grant["remainingBudget"])
    return fields


def get_command(reader: Reader, *, command_id: str) -> dict[str, Any]:
    row = reader.query_one(
        "SELECT * FROM commands WHERE command_id = ?",
        (command_id,),
    )
    if row is None:
        raise NotFound("command not found")
    return {
        **_verification_fields(reader, row),
        **({"consumedAt": row["consumed_at"], "consumptionId": row["consumption_id"],
            "validUntil": row["consumption_valid_until"]} if row["kind"] == "REWORK_CANDIDATE" else {}),
        "commandId": row["command_id"],
        "taskId": row["task_id"],
        "runId": row["run_id"],
        "epoch": None if row["epoch"] is None else str(row["epoch"]),
        "kind": row["kind"],
        "status": row["status"],
        "expectedPhase": row["expected_phase"],
        "instruction": row["instruction"],
        "takeoverFromRunId": row["takeover_from_run_id"],
        "takeoverId": row["takeover_id"],
        "targetNodeId": row["target_node_id"],
        "claimedBy": row["claimed_by"],
        "nativeReceipt": (
            json.loads(row["native_receipt_json"])
            if row["native_receipt_json"]
            else None
        ),
        "createdAt": row["created_at"],
    }


def pull_commands(
    reader: Reader,
    *,
    node_id: str,
    after_cursor: str,
    wait_seconds: int,
) -> dict[str, Any]:
    if not node_id:
        raise ValidationError("nodeId is required")
    if not isinstance(after_cursor, str) or not after_cursor:
        raise ValidationError("afterCursor must be a string")
    if wait_seconds < 0 or wait_seconds > 20:
        raise ValidationError("waitSeconds must be between 0 and 20")
    try:
        cursor = int(after_cursor)
    except ValueError as error:
        raise ValidationError("afterCursor must be an integer") from error
    if cursor < 0:
        raise ValidationError("afterCursor must be non-negative")

    deadline = time.monotonic() + wait_seconds
    while True:
        # Project-scoped pull: only commands whose task belongs to the
        # node's immutable project binding are visible. This is defense in
        # depth on top of claim-time validation; a mis-bound node must never
        # even receive another project's command.
        rows = reader.query_all(
            """
            SELECT c.rowid AS seq, c.* FROM commands c
            JOIN tasks t ON t.task_id = c.task_id
            JOIN nodes n ON n.node_id = c.target_node_id
            WHERE c.target_node_id = ? AND c.status = 'PENDING' AND c.rowid > ?
              AND n.project_id = t.project_id
            ORDER BY c.rowid ASC
            LIMIT 100
            """,
            (node_id, cursor),
        )
        if rows or wait_seconds <= 0 or time.monotonic() >= deadline:
            break
        time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
    commands = []
    for row in rows:
        commands.append(
            {
                **_verification_fields(reader, row),
                "commandId": row["command_id"],
                "kind": row["kind"],
                "status": row["status"],
                "runId": row["run_id"],
                "epoch": None if row["epoch"] is None else str(row["epoch"]),
                "expectedPhase": row["expected_phase"],
                "instruction": row["instruction"],
                "createdAt": row["created_at"],
                "takeoverFromRunId": row["takeover_from_run_id"],
                "takeoverId": row["takeover_id"],
                "payloadDigest": row["payload_digest"],
                "consumption": (
                    {
                        "consumptionId": row["consumption_id"],
                        "consumedAt": row["consumed_at"],
                        "validUntil": row["consumption_valid_until"],
                    }
                    if row["consumption_id"]
                    else None
                ),
                "nativeReceipt": (
                    json.loads(row["native_receipt_json"])
                    if row["native_receipt_json"]
                    else None
                ),
            }
        )
    next_cursor = str(rows[-1]["seq"]) if rows else str(cursor)
    return {"commands": commands, "nextCursor": next_cursor}
