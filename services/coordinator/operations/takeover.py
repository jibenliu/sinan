"""Same-node and cross-node takeover on the live task and run revision."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from node.core.domain.model import TaskPhase

from ..service.rules import (
    EXPORT_WORKSPACE_KIND,
    MAX_TAKEOVER_REASON_CHARS,
    TAKEOVER_ACTIVE_TURN_PHASES,
    TAKEOVER_SAFE_PHASES,
)
from ..service.types import (
    Conflict,
    Connection,
    Forbidden,
    IdGenerator,
    KeyReused,
    NotFound,
    ServiceError,
    TaskAccess,
    ValidationError,
)
from ..service.values import _canonical_json, _digest, _node_is_online
from .outbox import OutboxWriter


def _normalize_takeover_reason(reason: Any) -> str:
    """Trim/validate the P6 takeover audit reason (1..1000 chars, no NUL)."""
    if not isinstance(reason, str):
        raise ValidationError("reason must be a string")
    if "\x00" in reason:
        raise ValidationError("reason must not contain NUL characters")
    trimmed = reason.strip()
    if not trimmed:
        raise ValidationError("reason must not be empty or whitespace-only")
    if len(trimmed) > MAX_TAKEOVER_REASON_CHARS:
        raise ValidationError(
            f"reason must be at most {MAX_TAKEOVER_REASON_CHARS} characters"
        )
    return trimmed


def _cross_node_takeover(
    conn: Connection,
    *,
    ids: IdGenerator,
    node_online_window_seconds: int,
    write_outbox: OutboxWriter,
    task_row: Any,
    run: Any,
    source_node: str,
    target_node_id: str,
    reason: str,
    request_digest: str,
    idempotency_key: str,
    now: datetime,
    now_text: str,
) -> dict[str, Any]:
    """Queue a cross-node takeover: close the old run, create an
    EXPORT_WORKSPACE command for the source node and defer the target
    START_RUN until the workspace bundle is uploaded."""
    task_id = task_row["task_id"]
    run_id = run["run_id"]
    target_row = conn.execute(
        "SELECT * FROM nodes WHERE node_id = ?",
        (target_node_id,),
    ).fetchone()
    if (
        target_row is None
        or target_row["project_id"] != task_row["project_id"]
    ):
        raise Conflict(
            "TARGET_NODE_UNAVAILABLE",
            "target node is unavailable for this project",
        )
    if not _node_is_online(
        target_row,
        now=now,
        window_seconds=node_online_window_seconds,
    ):
        raise Conflict(
            "TARGET_NODE_UNAVAILABLE",
            "target node is offline",
        )

    prior_start = conn.execute(
        """
        SELECT * FROM commands
        WHERE task_id = ? AND run_id = ? AND kind = 'START_RUN'
        ORDER BY rowid DESC
        LIMIT 1
        """,
        (task_id, run_id),
    ).fetchone()
    if prior_start is None:
        prior_start = conn.execute(
            """
            SELECT * FROM commands
            WHERE task_id = ? AND target_node_id = ?
            ORDER BY rowid DESC
            LIMIT 1
            """,
            (task_id, source_node),
        ).fetchone()

    # Close the old run and remove its lease.
    conn.execute(
        "UPDATE runs SET state = 'CLOSED', updated_at = ? WHERE run_id = ?",
        (now_text, run_id),
    )
    conn.execute(
        "DELETE FROM leases WHERE task_id = ?",
        (task_id,),
    )

    # Supersede pending approvals; A1/A2/A3 are no longer executable.
    pending_approvals = conn.execute(
        """
        SELECT approval_id FROM approvals
        WHERE task_id = ? AND state = 'PENDING'
        ORDER BY created_at ASC, rowid ASC
        """,
        (task_id,),
    ).fetchall()
    for approval in pending_approvals:
        cursor = conn.execute(
            """
            UPDATE approvals
            SET state = 'SUPERSEDED', approval_rev = approval_rev + 1,
                updated_at = ?
            WHERE approval_id = ? AND state = 'PENDING'
            """,
            (now_text, approval["approval_id"]),
        )
        if cursor.rowcount != 1:
            raise Conflict("REV_CONFLICT", "approval revision changed")
        write_outbox(
            conn,
            "approval",
            approval["approval_id"],
            "ApprovalSuperseded",
            {
                "approvalId": approval["approval_id"],
                "taskId": task_id,
                "reason": reason,
            },
            now,
        )

    # Expire all in-flight commands before queueing EXPORT_WORKSPACE.
    conn.execute(
        """
        UPDATE commands SET status = 'EXPIRED', updated_at = ?
        WHERE task_id = ? AND status IN ('PENDING', 'DELIVERED', 'ACCEPTED')
        """,
        (now_text, task_id),
    )

    takeover_id = ids.new_id("takeover")
    export_command_id = ids.new_id("cmd")
    export_digest = _digest(
        {
            "taskId": task_id,
            "takeoverId": takeover_id,
            "fromRunId": run_id,
            "fromEpoch": run["epoch"],
            "sourceNodeId": source_node,
            "targetNodeId": target_node_id,
            "reason": reason,
        }
    )
    conn.execute(
        """
        INSERT INTO commands(
            command_id, task_id, run_id, epoch, kind, expected_phase,
            target_node_id, capability_ref, harness, mode, sop_ref,
            payload_digest, instruction, takeover_from_run_id,
            takeover_id, status, created_at, updated_at
        ) VALUES (?, ?, ?, ?, 'EXPORT_WORKSPACE', ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, 'PENDING', ?, ?)
        """,
        (
            export_command_id,
            task_id,
            run_id,
            run["epoch"],
            TaskPhase.QUEUED.value,
            source_node,
            prior_start["capability_ref"] if prior_start else None,
            prior_start["harness"] if prior_start else None,
            prior_start["mode"] if prior_start else None,
            prior_start["sop_ref"] if prior_start else None,
            export_digest,
            takeover_id,
            now_text,
            now_text,
        ),
    )
    conn.execute(
        """
        INSERT INTO takeover_requests(
            takeover_id, task_id, from_run_id, from_epoch,
            from_goal_version, source_node_id, target_node_id, state,
            export_command_id, start_command_id, to_run_id,
            bundle_digest, bundle_size, error, reason, created_at,
            updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'EXPORT_PENDING', ?, NULL, NULL, NULL, NULL, NULL, ?, ?, ?)
        """,
        (
            takeover_id,
            task_id,
            run_id,
            run["epoch"],
            task_row["goal_version"],
            source_node,
            target_node_id,
            export_command_id,
            reason,
            now_text,
            now_text,
        ),
    )
    write_outbox(
        conn,
        "command",
        export_command_id,
        "CommandQueued",
        {
            "commandId": export_command_id,
            "taskId": task_id,
            "kind": EXPORT_WORKSPACE_KIND,
            "targetNodeId": source_node,
            "runId": run_id,
            "epoch": str(run["epoch"]),
            "takeoverId": takeover_id,
            "goalVersion": task_row["goal_version"],
        },
        now,
    )
    new_rev = int(task_row["rev"]) + 1
    write_outbox(
        conn,
        "task",
        task_id,
        "TaskTakeoverRequested",
        {
            "taskId": task_id,
            "takeoverId": takeover_id,
            "fromRunId": run_id,
            "fromEpoch": str(run["epoch"]),
            "sourceNodeId": source_node,
            "targetNodeId": target_node_id,
            "commandId": export_command_id,
            "exportCommandId": export_command_id,
            "goalVersion": task_row["goal_version"],
            "taskRev": new_rev,
            "reason": reason,
            "crossNode": True,
        },
        now,
    )
    cursor = conn.execute(
        """
        UPDATE tasks
        SET phase = ?, rev = ?, current_run_id = NULL,
            latest_takeover_id = ?, updated_at = ?
        WHERE task_id = ? AND rev = ?
        """,
        (
            TaskPhase.QUEUED.value,
            new_rev,
            takeover_id,
            now_text,
            task_id,
            task_row["rev"],
        ),
    )
    if cursor.rowcount != 1:
        raise Conflict("REV_CONFLICT", "task revision changed")
    write_outbox(
        conn,
        "task",
        task_id,
        "TaskPhaseChanged",
        {
            "taskId": task_id,
            "fromPhase": task_row["phase"],
            "toPhase": TaskPhase.QUEUED.value,
            "rev": new_rev,
        },
        now,
    )
    response = {
        "taskId": task_id,
        "fromRunId": run_id,
        "targetNodeId": target_node_id,
        "commandId": export_command_id,
        "phase": TaskPhase.QUEUED.value,
        "taskRev": str(new_rev),
        "goalVersion": task_row["goal_version"],
        "reason": reason,
        "takeoverId": takeover_id,
        "state": "EXPORT_PENDING",
    }
    conn.execute(
        """
        INSERT INTO idempotency_keys(
            scope, idempotency_key, request_digest, response_json,
            resource_id, created_at, updated_at
        ) VALUES ('P4:takeover_run', ?, ?, ?, ?, ?, ?)
        """,
        (
            idempotency_key,
            request_digest,
            _canonical_json(response),
            task_id,
            now_text,
            now_text,
        ),
    )
    return response


@dataclass(frozen=True, kw_only=True, repr=False)
class TakeoverRun:
    task_id: str
    expected_task_rev: int
    run_id: str
    epoch: int
    reason: str
    idempotency_key: str
    actor: str | None
    target_node_id: str | None
    request_digest: str

    def apply(
        self,
        conn: Connection,
        *,
        access: TaskAccess,
        ids: IdGenerator,
        node_online_window_seconds: int,
        write_outbox: OutboxWriter,
        project_claims: frozenset[str] | None,
        now: datetime,
        now_text: str,
    ) -> dict[str, Any]:
        task_row = conn.execute(
            "SELECT * FROM tasks WHERE task_id = ?",
            (self.task_id,),
        ).fetchone()
        if task_row is None:
            raise NotFound("task not found")

        # F25: task creator subject only; project claims must include the
        # task's project, while device-binding fallback still applies when
        # no trusted claims context is present.
        if project_claims is not None:
            if task_row["project_id"] not in project_claims:
                raise Forbidden(
                    "project is not included in the authenticated project claims"
                )
        elif access.enforce_device_scope:
            access._assert_project_access(
                conn,
                self.actor,
                task_row["project_id"],
                "takeover_run",
                project_claims=None,
            )
        if task_row["creator"] != self.actor:
            raise Forbidden(
                "run takeover requires the task creator subject"
            )

        idem = conn.execute(
            """
            SELECT request_digest, response_json
            FROM idempotency_keys
            WHERE scope = 'P4:takeover_run' AND idempotency_key = ?
            """,
            (self.idempotency_key,),
        ).fetchone()
        if idem is not None:
            if idem["request_digest"] != self.request_digest:
                raise KeyReused()
            return json.loads(idem["response_json"])

        from_phase = str(task_row["phase"])
        if from_phase in TAKEOVER_ACTIVE_TURN_PHASES:
            raise Conflict(
                "INVALID_TASK_STATE",
                f"active turn phase {from_phase}: cancel/stop before takeover",
            )
        if from_phase not in TAKEOVER_SAFE_PHASES:
            raise Conflict(
                "INVALID_TASK_STATE",
                "takeover requires HOLDING, WAITING_DECISION or "
                f"AWAITING_ACCEPTANCE (current phase {from_phase})",
            )
        if task_row["rev"] != self.expected_task_rev:
            raise Conflict("REV_CONFLICT", "task revision changed")
        current_run_id = task_row["current_run_id"]
        if not current_run_id:
            raise Conflict("NO_ACTIVE_RUN", "task has no current run")
        run = conn.execute(
            "SELECT * FROM runs WHERE run_id = ?",
            (self.run_id,),
        ).fetchone()
        if (
            run is None
            or run["task_id"] != self.task_id
            or self.run_id != current_run_id
        ):
            raise Conflict(
                "RUN_CONFLICT",
                "runId does not match the current run of the task",
            )
        if run["epoch"] != self.epoch:
            raise Conflict(
                "EPOCH_STALE",
                "epoch does not match the current run",
                status=412,
            )
        target_node = run["node_id"]
        if not isinstance(target_node, str) or not target_node:
            raise Conflict(
                "NO_NODE_TARGET",
                "task run has no execution node",
            )
        if self.target_node_id is not None and self.target_node_id != target_node:
            return _cross_node_takeover(
                conn,
                ids=ids,
                node_online_window_seconds=node_online_window_seconds,
                write_outbox=write_outbox,
                task_row=task_row,
                run=run,
                source_node=target_node,
                target_node_id=self.target_node_id,
                reason=self.reason,
                request_digest=self.request_digest,
                idempotency_key=self.idempotency_key,
                now=now,
                now_text=now_text,
            )

        prior_start = conn.execute(
            """
            SELECT * FROM commands
            WHERE task_id = ? AND run_id = ? AND kind = 'START_RUN'
            ORDER BY rowid DESC
            LIMIT 1
            """,
            (self.task_id, self.run_id),
        ).fetchone()
        if prior_start is None:
            prior_start = conn.execute(
                """
                SELECT * FROM commands
                WHERE task_id = ? AND target_node_id = ?
                ORDER BY rowid DESC
                LIMIT 1
                """,
                (self.task_id, target_node),
            ).fetchone()

        # Close the old run and remove its lease.
        conn.execute(
            """
            UPDATE runs SET state = 'CLOSED', updated_at = ?
            WHERE run_id = ?
            """,
            (now_text, self.run_id),
        )
        conn.execute(
            "DELETE FROM leases WHERE task_id = ?",
            (self.task_id,),
        )

        # Supersede any pending approvals before the new run can open new
        # ones; A1/A2/A3 decisions are no longer executable.
        pending_approvals = conn.execute(
            """
            SELECT approval_id FROM approvals
            WHERE task_id = ? AND state = 'PENDING'
            ORDER BY created_at ASC, rowid ASC
            """,
            (self.task_id,),
        ).fetchall()
        for approval in pending_approvals:
            cursor = conn.execute(
                """
                UPDATE approvals
                SET state = 'SUPERSEDED', approval_rev = approval_rev + 1,
                    updated_at = ?
                WHERE approval_id = ? AND state = 'PENDING'
                """,
                (now_text, approval["approval_id"]),
            )
            if cursor.rowcount != 1:
                raise Conflict(
                    "REV_CONFLICT", "approval revision changed"
                )
            write_outbox(
                conn,
                "approval",
                approval["approval_id"],
                "ApprovalSuperseded",
                {
                    "approvalId": approval["approval_id"],
                    "taskId": self.task_id,
                    "reason": self.reason,
                },
                now,
            )

        # Expire every in-flight command (steer/control/replan or any
        # unconfirmed turn command) before queueing the new START_RUN.
        conn.execute(
            """
            UPDATE commands SET status = 'EXPIRED', updated_at = ?
            WHERE task_id = ? AND status IN ('PENDING', 'DELIVERED', 'ACCEPTED')
            """,
            (now_text, self.task_id),
        )

        command_id = ids.new_id("cmd")
        payload_digest = _digest(
            {
                "taskId": self.task_id,
                "goalVersion": task_row["goal_version"],
                "takeoverFromRunId": self.run_id,
                "reason": self.reason,
            }
        )
        conn.execute(
            """
            INSERT INTO commands(
                command_id, task_id, run_id, epoch, kind, expected_phase,
                target_node_id, capability_ref, harness, mode, sop_ref,
                payload_digest, instruction, takeover_from_run_id, status,
                created_at, updated_at
            ) VALUES (?, ?, NULL, NULL, 'START_RUN', ?, ?, ?, ?, ?, ?, ?, NULL, ?, 'PENDING', ?, ?)
            """,
            (
                command_id,
                self.task_id,
                TaskPhase.QUEUED.value,
                target_node,
                prior_start["capability_ref"] if prior_start else None,
                prior_start["harness"] if prior_start else None,
                prior_start["mode"] if prior_start else None,
                prior_start["sop_ref"] if prior_start else None,
                payload_digest,
                self.run_id,
                now_text,
                now_text,
            ),
        )
        write_outbox(
            conn,
            "command",
            command_id,
            "CommandQueued",
            {
                "commandId": command_id,
                "taskId": self.task_id,
                "kind": "START_RUN",
                "targetNodeId": target_node,
                "goalVersion": task_row["goal_version"],
                "takeoverFromRunId": self.run_id,
            },
            now,
        )

        new_rev = int(task_row["rev"]) + 1
        write_outbox(
            conn,
            "task",
            self.task_id,
            "TaskTakeoverRequested",
            {
                "taskId": self.task_id,
                "fromRunId": self.run_id,
                "targetNodeId": target_node,
                "commandId": command_id,
                "goalVersion": task_row["goal_version"],
                "taskRev": new_rev,
                "reason": self.reason,
            },
            now,
        )
        cursor = conn.execute(
            """
            UPDATE tasks
            SET phase = ?, rev = ?, current_run_id = NULL,
                latest_takeover_id = NULL, updated_at = ?
            WHERE task_id = ? AND rev = ?
            """,
            (
                TaskPhase.QUEUED.value,
                new_rev,
                now_text,
                self.task_id,
                task_row["rev"],
            ),
        )
        if cursor.rowcount != 1:
            raise Conflict("REV_CONFLICT", "task revision changed")
        write_outbox(
            conn,
            "task",
            self.task_id,
            "TaskPhaseChanged",
            {
                "taskId": self.task_id,
                "fromPhase": from_phase,
                "toPhase": TaskPhase.QUEUED.value,
                "rev": new_rev,
            },
            now,
        )

        response = {
            "taskId": self.task_id,
            "fromRunId": self.run_id,
            "targetNodeId": target_node,
            "commandId": command_id,
            "phase": TaskPhase.QUEUED.value,
            "taskRev": str(new_rev),
            "goalVersion": task_row["goal_version"],
            "reason": self.reason,
        }
        conn.execute(
            """
            INSERT INTO idempotency_keys(
                scope, idempotency_key, request_digest, response_json,
                resource_id, created_at, updated_at
            ) VALUES ('P4:takeover_run', ?, ?, ?, ?, ?, ?)
            """,
            (
                self.idempotency_key,
                self.request_digest,
                _canonical_json(response),
                self.task_id,
                now_text,
                now_text,
            ),
        )
        return response


def prepare_takeover_run(
    *,
    task_id: str,
    expected_task_rev: int,
    run_id: str,
    epoch: int,
    reason: str,
    idempotency_key: str,
    actor: str | None,
    target_node_id: str | None,
) -> TakeoverRun:
    if not isinstance(actor, str) or not actor:
        raise ServiceError(
            "UNAUTHENTICATED",
            "run takeover requires an authenticated subject",
            status=401,
        )
    for name, value in {
        "taskId": task_id,
        "runId": run_id,
        "Idempotency-Key": idempotency_key,
    }.items():
        if not isinstance(value, str) or not value:
            raise ValidationError(f"{name} is required")
    if (
        isinstance(expected_task_rev, bool)
        or not isinstance(expected_task_rev, int)
        or expected_task_rev < 1
    ):
        raise ValidationError("expectedTaskRev must be a positive integer")
    if (
        isinstance(epoch, bool)
        or not isinstance(epoch, int)
        or epoch < 0
    ):
        raise ValidationError("epoch must be a non-negative integer")
    reason = _normalize_takeover_reason(reason)
    if target_node_id is not None:
        if (
            not isinstance(target_node_id, str)
            or not target_node_id.strip()
        ):
            raise ValidationError(
                "targetNodeId must be a non-empty string"
            )
        target_node_id = target_node_id.strip()

    request_payload = {
        "taskId": task_id,
        "expectedTaskRev": expected_task_rev,
        "runId": run_id,
        "epoch": epoch,
        "reason": reason,
        "actor": actor,
    }
    if target_node_id is not None:
        request_payload["targetNodeId"] = target_node_id
    request_digest = _digest(request_payload)
    return TakeoverRun(
        task_id=task_id,
        expected_task_rev=expected_task_rev,
        run_id=run_id,
        epoch=epoch,
        reason=reason,
        idempotency_key=idempotency_key,
        actor=actor,
        target_node_id=target_node_id,
        request_digest=request_digest,
    )
