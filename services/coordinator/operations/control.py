"""Hold and P4 stop, replan, cancel and steering commands."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from node.core.domain.model import TaskPhase, TaskStateError, TaskStateMachine

from ..service.rules import (
    CONTROL_COMMAND_KINDS,
    DEGRADED_CONTROL_STATUSES,
    IN_FLIGHT_CONTROL_STATUSES,
    MAX_STEER_INSTRUCTION_CHARS,
    RETRY_OUTPUT_APPLY_KIND,
    STEER_ALLOWED_PHASES,
    STEER_RUN_KIND,
)
from ..service.types import (
    Conflict,
    Connection,
    IdGenerator,
    KeyReused,
    NotFound,
    TaskAccess,
    Unsupported,
    ValidationError,
)
from ..service.values import _canonical_json, _digest, _task_from_row
from .outbox import OutboxWriter


def _normalize_steer_instruction(
    kind: str,
    instruction: Any,
) -> str | None:
    """Validate/normalize P4 ``instruction``.

    ``STEER_RUN`` requires a string that is non-empty after trimming outer
    whitespace, contains no NUL, and is at most 4000 characters. All other
    P4 kinds reject a non-empty instruction; omitted/null/empty/whitespace is
    treated as absent so existing P4 payloads are unchanged.
    """
    if kind != STEER_RUN_KIND:
        if instruction is None:
            return None
        if not isinstance(instruction, str):
            raise ValidationError("instruction must be a string")
        if instruction.strip():
            raise ValidationError("instruction is only valid for STEER_RUN")
        return None
    if instruction is None:
        raise ValidationError("instruction is required for STEER_RUN")
    if not isinstance(instruction, str):
        raise ValidationError("instruction must be a string")
    trimmed = instruction.strip()
    if not trimmed:
        raise ValidationError(
            "instruction must not be empty or whitespace-only"
        )
    if "\x00" in trimmed:
        raise ValidationError("instruction must not contain NUL characters")
    if len(trimmed) > MAX_STEER_INSTRUCTION_CHARS:
        raise ValidationError(
            f"instruction must be at most {MAX_STEER_INSTRUCTION_CHARS} characters"
        )
    return trimmed


def hold_task(
    conn: Connection,
    *,
    access: TaskAccess,
    write_outbox: OutboxWriter,
    task_id: str,
    expected_rev: int,
    reason: str | None,
    actor: str | None,
    node_id: str | None,
    idempotency_key: str | None,
    project_claims: frozenset[str] | None,
    now: datetime,
    now_text: str,
) -> dict[str, Any]:
    task_row = conn.execute(
        "SELECT * FROM tasks WHERE task_id = ?",
        (task_id,),
    ).fetchone()
    if task_row is None:
        raise NotFound("task not found")
    access._authorize_task_access(
        conn,
        task_row,
        actor,
        node_id,
        "hold_task",
        "task hold requires an authenticated subject",
        project_claims=project_claims,
    )
    if idempotency_key:
        request_digest = _digest(
            {
                "taskId": task_id,
                "expectedTaskRev": expected_rev,
                "reason": reason,
                "actor": actor,
                "nodeId": node_id,
            }
        )
        idem = conn.execute(
            """
            SELECT request_digest, response_json
            FROM idempotency_keys
            WHERE scope = 'P5:hold_task' AND idempotency_key = ?
            """,
            (idempotency_key,),
        ).fetchone()
        if idem is not None:
            if idem["request_digest"] != request_digest:
                raise KeyReused()
            return json.loads(idem["response_json"])
    if task_row["rev"] != expected_rev:
        raise Conflict("REV_CONFLICT", "task revision changed")
    task = _task_from_row(task_row)
    try:
        TaskStateMachine.transition(task, TaskPhase.HOLDING)
    except TaskStateError as error:
        raise Conflict("INVALID_TASK_STATE", str(error)) from error
    cursor = conn.execute(
        """
        UPDATE tasks SET phase = ?, rev = ?, updated_at = ?
        WHERE task_id = ? AND rev = ?
        """,
        (
            task.phase.value,
            task.rev,
            now_text,
            task.task_id,
            task_row["rev"],
        ),
    )
    if cursor.rowcount != 1:
        raise Conflict("REV_CONFLICT", "task revision changed")
    write_outbox(
        conn,
        "task",
        task.task_id,
        "TaskPhaseChanged",
        {
            "taskId": task.task_id,
            "fromPhase": task_row["phase"],
            "toPhase": task.phase.value,
            "rev": task.rev,
            "reason": reason,
        },
        now,
    )
    response = {
        "taskId": task.task_id,
        "phase": task.phase.value,
        "rev": str(task.rev),
    }
    if idempotency_key:
        conn.execute(
            """
            INSERT INTO idempotency_keys(
                scope, idempotency_key, request_digest, response_json,
                resource_id, created_at, updated_at
            ) VALUES ('P5:hold_task', ?, ?, ?, ?, ?, ?)
            """,
            (
                idempotency_key,
                request_digest,
                _canonical_json(response),
                task.task_id,
                now_text,
                now_text,
            ),
        )
    return response


@dataclass(frozen=True, kw_only=True, repr=False)
class RequestCommand:
    task_id: str
    expected_task_rev: int
    run_id: str
    epoch: int
    kind: str
    reason: str
    idempotency_key: str
    actor: str | None
    node_id: str | None
    instruction: str | None
    request_digest: str

    def apply(
        self,
        conn: Connection,
        *,
        access: TaskAccess,
        ids: IdGenerator,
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
        access._authorize_task_access(
            conn,
            task_row,
            self.actor,
            self.node_id,
            "request_command",
            "task command requires an authenticated subject",
            project_claims=project_claims,
        )
        idem = conn.execute(
            """
            SELECT request_digest, response_json
            FROM idempotency_keys
            WHERE scope = 'P4:request_command' AND idempotency_key = ?
            """,
            (self.idempotency_key,),
        ).fetchone()
        if idem is not None:
            if idem["request_digest"] != self.request_digest:
                raise KeyReused()
            return json.loads(idem["response_json"])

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

        if self.kind == RETRY_OUTPUT_APPLY_KIND:
            return self._queue_output_retry(
                conn,
                task_row=task_row,
                run=run,
                ids=ids,
                write_outbox=write_outbox,
                now=now,
                now_text=now_text,
            )

        task = _task_from_row(task_row)
        old_rev = task_row["rev"]
        if self.kind == STEER_RUN_KIND:
            if task.phase.value not in STEER_ALLOWED_PHASES:
                raise Conflict(
                    "INVALID_TASK_STATE",
                    "STEER_RUN requires PREPARING, CORRECTING or RUNNING "
                    f"(current phase {task.phase.value})",
                )
            in_flight_steer = conn.execute(
                """
                SELECT command_id, status FROM commands
                WHERE task_id = ? AND run_id = ? AND kind = 'STEER_RUN'
                  AND status IN ('PENDING', 'DELIVERED', 'ACCEPTED')
                ORDER BY rowid DESC
                LIMIT 1
                """,
                (self.task_id, self.run_id),
            ).fetchone()
            if in_flight_steer is not None:
                raise Conflict(
                    "STEER_IN_PROGRESS",
                    "steer command "
                    f"{in_flight_steer['command_id']} is already "
                    f"{in_flight_steer['status']}",
                )
            # Soft control: no TaskStateMachine mutation; phase, rev,
            # run state, lease and approvals all stay untouched.
            expected_phase = task_row["phase"]
        elif self.kind in {"REQUEST_STOP", "CANCEL_RUN"}:
            if task.phase is TaskPhase.STOPPING:
                # Recovery/retry path: a previous stop control either
                # never existed or ended in a non-confirming terminal
                # status. Queue a fresh control for the same run/epoch
                # without changing the task phase. Soft STEER_RUN commands
                # are ignored for in-flight/latest retry checks.
                control_rows = conn.execute(
                    """
                    SELECT * FROM commands
                    WHERE task_id = ?
                      AND kind IN ('REQUEST_STOP', 'CANCEL_RUN', 'REQUEST_REPLAN')
                    ORDER BY rowid DESC
                    """,
                    (self.task_id,),
                ).fetchall()
                in_flight = next(
                    (
                        row
                        for row in control_rows
                        if row["status"] in IN_FLIGHT_CONTROL_STATUSES
                    ),
                    None,
                )
                if in_flight is not None:
                    raise Conflict(
                        "CONTROL_IN_PROGRESS",
                        "control command "
                        f"{in_flight['command_id']} is already "
                        f"{in_flight['status']}",
                    )
                latest_control = (
                    control_rows[0] if control_rows else None
                )
                if (
                    latest_control is not None
                    and latest_control["status"]
                    not in DEGRADED_CONTROL_STATUSES
                ):
                    raise Conflict(
                        "CONTROL_NOT_RETRYABLE",
                        "latest control command "
                        f"{latest_control['command_id']} is "
                        f"{latest_control['status']} and cannot be "
                        "retried",
                    )
                # A new retry command is a task business change: the
                # phase stays STOPPING but the revision advances so
                # callers cannot accidentally reuse the previous rev.
                task.rev += 1
            else:
                try:
                    TaskStateMachine.request_stop(task)
                except TaskStateError as error:
                    raise Conflict(
                        "INVALID_TASK_STATE",
                        str(error),
                    ) from error
            expected_phase = TaskPhase.STOPPING.value
        else:
            # WAITING_DECISION -> WAITING_DECISION is the documented
            # replan transition; HOLDING -> WAITING_DECISION is accepted
            # so a held task can be replanned before an approval opens.
            try:
                TaskStateMachine.transition(
                    task,
                    TaskPhase.WAITING_DECISION,
                )
            except TaskStateError as error:
                raise Conflict("INVALID_TASK_STATE", str(error)) from error
            expected_phase = TaskPhase.WAITING_DECISION.value

        target_node = run["node_id"]
        if not target_node:
            raise Conflict("NO_NODE_TARGET", "task run has no execution node")
        start_command = conn.execute(
            """
            SELECT * FROM commands
            WHERE task_id = ? AND run_id = ? AND kind = 'START_RUN'
            ORDER BY rowid DESC
            LIMIT 1
            """,
            (self.task_id, self.run_id),
        ).fetchone()
        if start_command is None:
            start_command = conn.execute(
                """
                SELECT * FROM commands
                WHERE task_id = ? AND target_node_id = ?
                ORDER BY rowid DESC
                LIMIT 1
                """,
                (self.task_id, target_node),
            ).fetchone()

        command_id = ids.new_id("cmd")
        payload_digest = _digest(
            {
                "taskId": self.task_id,
                "runId": self.run_id,
                "epoch": self.epoch,
                "kind": self.kind,
                "reason": self.reason,
                **(
                    {"instruction": self.instruction}
                    if self.instruction is not None
                    else {}
                ),
            }
        )
        conn.execute(
            """
            INSERT INTO commands(
                command_id, task_id, run_id, epoch, kind, expected_phase,
                target_node_id, capability_ref, harness, mode, sop_ref,
                payload_digest, instruction, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)
            """,
            (
                command_id,
                self.task_id,
                self.run_id,
                self.epoch,
                self.kind,
                expected_phase,
                target_node,
                start_command["capability_ref"] if start_command else None,
                start_command["harness"] if start_command else None,
                start_command["mode"] if start_command else None,
                start_command["sop_ref"] if start_command else None,
                payload_digest,
                self.instruction,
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
                "kind": self.kind,
                "runId": self.run_id,
                "epoch": self.epoch,
                "targetNodeId": target_node,
                "reason": self.reason,
                **(
                    {"instruction": self.instruction}
                    if self.instruction is not None
                    else {}
                ),
            },
            now,
        )
        if self.kind == STEER_RUN_KIND:
            # Queue-only soft control: do not touch run state, pending
            # approvals or task phase/rev. Skip all control side effects.
            pass
        elif self.kind in {"REQUEST_STOP", "CANCEL_RUN"}:
            conn.execute(
                """
                UPDATE runs
                SET state = 'STOP_REQUESTED', updated_at = ?
                WHERE run_id = ?
                  AND state IN ('STARTING', 'ACTIVE', 'STOP_REQUESTED')
                """,
                (now_text, self.run_id),
            )
            write_outbox(
                conn,
                "run",
                self.run_id,
                "RunStopRequested",
                {
                    "runId": self.run_id,
                    "taskId": self.task_id,
                    "commandId": command_id,
                    "kind": self.kind,
                },
                now,
            )

        if self.kind != STEER_RUN_KIND:
            from ..acceptance.mode import current
            if current(conn, self.task_id):
                from ..acceptance.revisions import invalidate
                invalidate(conn, self.run_id, now_text, stopping=True)
            pending_approvals = conn.execute(
                """
                SELECT approval_id
                FROM approvals
                WHERE task_id = ? AND state = 'PENDING'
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
                        "reason": f"{self.kind}: {self.reason}",
                    },
                    now,
                )

            cursor = conn.execute(
                """
                UPDATE tasks
                SET phase = ?, rev = ?, updated_at = ?
                WHERE task_id = ? AND rev = ?
                """,
                (
                    task.phase.value,
                    task.rev,
                    now_text,
                    task.task_id,
                    old_rev,
                ),
            )
            if cursor.rowcount != 1:
                raise Conflict("REV_CONFLICT", "task revision changed")
            write_outbox(
                conn,
                "task",
                task.task_id,
                "TaskPhaseChanged",
                {
                    "taskId": task.task_id,
                    "fromPhase": task_row["phase"],
                    "toPhase": task.phase.value,
                    "rev": task.rev,
                    "reason": self.reason,
                },
                now,
            )

        response = {
            "taskId": task.task_id,
            "commandId": command_id,
            "kind": self.kind,
            "status": "PENDING",
            "phase": task.phase.value,
            "taskRev": str(task.rev),
            "commandUrl": f"/v1/commands/{command_id}",
        }
        conn.execute(
            """
            INSERT INTO idempotency_keys(
                scope, idempotency_key, request_digest, response_json,
                resource_id, created_at, updated_at
            ) VALUES ('P4:request_command', ?, ?, ?, ?, ?, ?)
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

    def _queue_output_retry(
        self,
        conn: Connection,
        *,
        task_row: Any,
        run: Any,
        ids: IdGenerator,
        write_outbox: OutboxWriter,
        now: datetime,
        now_text: str,
    ) -> dict[str, Any]:
        """Queue one lease-less retry without changing task state or approval.

        The output mirror receipt is immutable; only the node-reported
        source-apply state changes. A retry is allowed only after that state
        recorded a failure, and only one retry may be in flight.
        """
        if task_row["phase"] != "DONE":
            raise Conflict(
                "INVALID_TASK_STATE",
                "output apply retry requires a DONE task",
            )
        raw = task_row["output_apply_json"]
        current = json.loads(raw) if raw else None
        if (
            not isinstance(current, dict)
            or current.get("status") != "FAILED"
            or current.get("runId") != self.run_id
        ):
            raise Conflict(
                "OUTPUT_APPLY_NOT_RETRYABLE",
                "the current accepted run has no failed project apply to retry",
            )
        in_flight = conn.execute(
            """
            SELECT command_id, status FROM commands
            WHERE task_id = ? AND run_id = ? AND kind = ?
              AND status IN ('PENDING', 'DELIVERED', 'ACCEPTED')
            ORDER BY rowid DESC LIMIT 1
            """,
            (self.task_id, self.run_id, RETRY_OUTPUT_APPLY_KIND),
        ).fetchone()
        if in_flight is not None:
            raise Conflict(
                "OUTPUT_APPLY_IN_PROGRESS",
                f"output apply retry {in_flight['command_id']} is already "
                f"{in_flight['status']}",
            )
        target_node = run["node_id"]
        if not target_node:
            raise Conflict("NO_NODE_TARGET", "task run has no execution node")
        start_command = conn.execute(
            """
            SELECT * FROM commands
            WHERE task_id = ? AND run_id = ? AND kind = 'START_RUN'
            ORDER BY rowid DESC LIMIT 1
            """,
            (self.task_id, self.run_id),
        ).fetchone()
        command_id = ids.new_id("cmd")
        payload_digest = _digest(
            {
                "taskId": self.task_id,
                "runId": self.run_id,
                "epoch": self.epoch,
                "kind": self.kind,
                "reason": self.reason,
            }
        )
        conn.execute(
            """
            INSERT INTO commands(
                command_id, task_id, run_id, epoch, kind, expected_phase,
                target_node_id, capability_ref, harness, mode, sop_ref,
                payload_digest, instruction, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'DONE', ?, ?, ?, ?, ?, ?, NULL, 'PENDING', ?, ?)
            """,
            (
                command_id,
                self.task_id,
                self.run_id,
                self.epoch,
                self.kind,
                target_node,
                start_command["capability_ref"] if start_command else None,
                start_command["harness"] if start_command else None,
                start_command["mode"] if start_command else None,
                start_command["sop_ref"] if start_command else None,
                payload_digest,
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
                "kind": self.kind,
                "runId": self.run_id,
                "epoch": self.epoch,
                "targetNodeId": target_node,
                "reason": self.reason,
            },
            now,
        )
        response = {
            "taskId": self.task_id,
            "commandId": command_id,
            "kind": self.kind,
            "status": "PENDING",
            "phase": task_row["phase"],
            "taskRev": str(task_row["rev"]),
            "commandUrl": f"/v1/commands/{command_id}",
        }
        conn.execute(
            """
            INSERT INTO idempotency_keys(
                scope, idempotency_key, request_digest, response_json,
                resource_id, created_at, updated_at
            ) VALUES ('P4:request_command', ?, ?, ?, ?, ?, ?)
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


def prepare_request_command(
    *,
    task_id: str,
    expected_task_rev: int,
    run_id: str,
    epoch: int,
    kind: str,
    reason: str,
    idempotency_key: str,
    actor: str | None,
    node_id: str | None,
    instruction: str | None,
) -> RequestCommand:
    for name, value in {
        "taskId": task_id,
        "runId": run_id,
        "kind": kind,
        "reason": reason,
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
    if kind not in CONTROL_COMMAND_KINDS and kind != RETRY_OUTPUT_APPLY_KIND:
        raise Unsupported(
            "P4 supports only REQUEST_STOP, CANCEL_RUN, REQUEST_REPLAN, "
            "STEER_RUN and RETRY_OUTPUT_APPLY"
        )
    instruction = _normalize_steer_instruction(kind, instruction)

    request_payload = {
        "taskId": task_id,
        "expectedTaskRev": expected_task_rev,
        "runId": run_id,
        "epoch": epoch,
        "kind": kind,
        "reason": reason,
        "actor": actor,
        "nodeId": node_id,
    }
    if instruction is not None:
        request_payload["instruction"] = instruction
    request_digest = _digest(request_payload)
    return RequestCommand(
        task_id=task_id,
        expected_task_rev=expected_task_rev,
        run_id=run_id,
        epoch=epoch,
        kind=kind,
        reason=reason,
        idempotency_key=idempotency_key,
        actor=actor,
        node_id=node_id,
        instruction=instruction,
        request_digest=request_digest,
    )
