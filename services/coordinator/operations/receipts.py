"""Apply command receipts, including interrupted turns and takeover starts."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from node.core.domain.model import TaskPhase, TaskStateError, TaskStateMachine

from ..service.rules import (
    CONTROL_COMMAND_KINDS,
    EXPORT_WORKSPACE_KIND,
    INTERRUPTED_TURN_TASK_PHASES,
    IN_FLIGHT_TURN_COMMAND_KINDS,
    MAX_TAKEOVER_ERROR_CHARS,
    RETRY_OUTPUT_APPLY_KIND,
    STEER_RUN_KIND,
    TERMINAL_COMMAND_STATUSES,
)
from ..service.types import Conflict, Connection, NotFound, ReceiptResult, Unsupported
from ..service.values import _canonical_json, _parse_time, _task_from_row
from .outbox import OutboxWriter


def _takeover_error_text(reason: Any, default: str) -> str:
    if isinstance(reason, str) and reason.strip():
        text = reason.strip()
    else:
        text = default
    return text[:MAX_TAKEOVER_ERROR_CHARS]


def _finish_takeover_start_receipt(
    conn: Connection,
    *,
    command: Any,
    status: str,
    receipt: dict[str, Any],
    now_text: str,
) -> None:
    """Bound takeover bundle storage on a terminal START_RUN receipt.

    The archive bytes are cleared while the bundle row keeps digest/size
    metadata and the takeover keeps its state. A REJECTED start marks the
    takeover FAILED (the existing START_RUN REJECTED path blocks the task).
    """
    takeover_id = command["takeover_id"]
    if not takeover_id:
        return
    conn.execute(
        """
        UPDATE takeover_bundles
        SET archive = NULL, cleared_at = ?
        WHERE takeover_id = ? AND archive IS NOT NULL
        """,
        (now_text, takeover_id),
    )
    if status == "REJECTED":
        error = _takeover_error_text(
            receipt.get("reason"),
            "START_RUN receipt REJECTED",
        )
        conn.execute(
            """
            UPDATE takeover_requests
            SET state = 'FAILED', error = ?, updated_at = ?
            WHERE takeover_id = ?
            """,
            (error, now_text, takeover_id),
        )
    else:
        conn.execute(
            """
            UPDATE takeover_requests
            SET updated_at = ?
            WHERE takeover_id = ?
            """,
            (now_text, takeover_id),
        )


def submit_receipt(
    conn: Connection,
    *,
    write_outbox: OutboxWriter,
    command_id: str,
    run_id: str,
    epoch: int,
    receipt_seq: str,
    status: str,
    native_ref: str | None,
    observed_at: str | None,
    reason: str | None,
    now: datetime,
    now_text: str,
) -> ReceiptResult:
    command = conn.execute(
        "SELECT * FROM commands WHERE command_id = ?",
        (command_id,),
    ).fetchone()
    if command is None:
        raise NotFound("command not found")
    if command["run_id"] != run_id or command["epoch"] != epoch:
        raise Conflict("COMMAND_BINDING", "receipt does not match command run/epoch")
    if (
        status == "UNSUPPORTED"
        and command["kind"] not in CONTROL_COMMAND_KINDS
        and command["kind"] != EXPORT_WORKSPACE_KIND
        and command["kind"] != RETRY_OUTPUT_APPLY_KIND
        and not (
            command["kind"] == "START_RUN"
            and command["takeover_id"]
        )
    ):
        raise Unsupported(
            "UNSUPPORTED receipt is only valid for control commands"
        )
    task_row = conn.execute(
        "SELECT * FROM tasks WHERE task_id = ?",
        (command["task_id"],),
    ).fetchone()
    if task_row is None:
        raise NotFound("task not found")

    receipt = {
        "receiptSeq": receipt_seq,
        "status": status,
        "nativeRef": native_ref,
        "observedAt": observed_at,
        "reason": reason,
    }
    verification = command["kind"] in {"REVERIFY_CANDIDATE", "REWORK_CANDIDATE"}
    if command["status"] in TERMINAL_COMMAND_STATUSES:
        if verification and command["native_receipt_json"] != _canonical_json(receipt):
            raise Conflict("COMMAND_FINAL", "receipt facts changed after settlement")
        if command["status"] == status:
            return ReceiptResult(
                task_id=task_row["task_id"],
                command_id=command_id,
                task_phase=task_row["phase"],
                task_rev=str(task_row["rev"]),
                command_status=command["status"],
            )
        raise Conflict("COMMAND_FINAL", "command already reached a final status")

    if verification:
        active = conn.execute(
            """SELECT b.activation_ref,l.expires_at FROM acceptance_lease_bindings b
               JOIN leases l ON b.task_id=l.task_id AND b.run_id=l.run_id
               WHERE b.run_id=? AND l.epoch=? AND l.holder=?""",
            (run_id, epoch, command["claimed_by"]),
        ).fetchone()
        if (not active or active["activation_ref"] != command_id
                or (now >= _parse_time(active["expires_at"]) and status != "UNKNOWN"
                    and task_row["phase"] not in INTERRUPTED_TURN_TASK_PHASES)):
            raise Conflict("LEASE_INVALID", "receipt requires the original activation", status=412)
    if command["kind"] == STEER_RUN_KIND:
        # Soft active-turn steer receipts are record-only and terminal
        # for the steer command. They never change task phase/rev, run
        # state, leases, approvals or other control commands, and are
        # accepted in any phase (including after the turn ended, while
        # STOPPING, or after CANCELLED). A stale steer is rejected by
        # the node; the coordinator records that outcome verbatim.
        conn.execute(
            """
            UPDATE commands
            SET status = ?, native_receipt_json = ?, updated_at = ?
            WHERE command_id = ?
            """,
            (status, _canonical_json(receipt), now_text, command_id),
        )
        write_outbox(
            conn,
            "command",
            command_id,
            "CommandReceipt",
            {
                "taskId": task_row["task_id"],
                "commandId": command_id,
                "status": status,
                "receipt": receipt,
            },
            now,
        )
        return ReceiptResult(
            task_id=task_row["task_id"],
            command_id=command_id,
            task_phase=task_row["phase"],
            task_rev=str(task_row["rev"]),
            command_status=status,
        )

    if command["kind"] == RETRY_OUTPUT_APPLY_KIND:
        # Lease-less and record-only: the retry command reports the node's
        # outcome but never changes task phase, revision, run state,
        # approvals or the immutable mirror receipt.
        conn.execute(
            """
            UPDATE commands
            SET status = ?, native_receipt_json = ?, updated_at = ?
            WHERE command_id = ?
            """,
            (status, _canonical_json(receipt), now_text, command_id),
        )
        write_outbox(
            conn,
            "command",
            command_id,
            "CommandReceipt",
            {
                "taskId": task_row["task_id"],
                "commandId": command_id,
                "status": status,
                "receipt": receipt,
            },
            now,
        )
        return ReceiptResult(
            task_id=task_row["task_id"],
            command_id=command_id,
            task_phase=task_row["phase"],
            task_rev=str(task_row["rev"]),
            command_status=status,
        )

    if command["kind"] == EXPORT_WORKSPACE_KIND:
        conn.execute(
            """
            UPDATE commands
            SET status = ?, native_receipt_json = ?, updated_at = ?
            WHERE command_id = ?
            """,
            (status, _canonical_json(receipt), now_text, command_id),
        )
        write_outbox(
            conn,
            "command",
            command_id,
            "CommandReceipt",
            {
                "taskId": task_row["task_id"],
                "commandId": command_id,
                "status": status,
                "receipt": receipt,
            },
            now,
        )
        if status == "APPLIED" or not command["takeover_id"]:
            return ReceiptResult(
                task_id=task_row["task_id"],
                command_id=command_id,
                task_phase=task_row["phase"],
                task_rev=str(task_row["rev"]),
                command_status=status,
            )
        # Export failure is fail-closed: mark the takeover FAILED,
        # expire any START_RUN queued by an earlier upload, clear any
        # stored bundle, and block the task; no target run may start.
        takeover_id = command["takeover_id"]
        error = _takeover_error_text(
            reason,
            f"EXPORT_WORKSPACE receipt {status}",
        )
        conn.execute(
            """
            UPDATE takeover_requests
            SET state = 'FAILED', error = ?, updated_at = ?
            WHERE takeover_id = ?
            """,
            (error, now_text, takeover_id),
        )
        conn.execute(
            """
            UPDATE commands SET status = 'EXPIRED', updated_at = ?
            WHERE takeover_id = ? AND kind = 'START_RUN'
              AND status IN ('PENDING', 'DELIVERED', 'ACCEPTED')
            """,
            (now_text, takeover_id),
        )
        conn.execute(
            """
            UPDATE takeover_bundles
            SET archive = NULL, cleared_at = ?
            WHERE takeover_id = ? AND archive IS NOT NULL
            """,
            (now_text, takeover_id),
        )
        task = _task_from_row(task_row)
        if task.phase in TaskStateMachine.BLOCKABLE:
            old_rev = task_row["rev"]
            try:
                TaskStateMachine.block(task)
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
                },
                now,
            )
            return ReceiptResult(
                task_id=task.task_id,
                command_id=command_id,
                task_phase=task.phase.value,
                task_rev=str(task.rev),
                command_status=status,
            )
        return ReceiptResult(
            task_id=task_row["task_id"],
            command_id=command_id,
            task_phase=task_row["phase"],
            task_rev=str(task_row["rev"]),
            command_status=status,
        )

    rejected_before_write = (command["kind"] == "REWORK_CANDIDATE"
                             and command["consumed_at"] is None and status == "REJECTED")
    if command["consumed_at"] is None and (command["approval_id"] is not None or
                                           command["kind"] == "REWORK_CANDIDATE" and not rejected_before_write):
        raise Conflict(
            "COMMAND_NOT_CONSUMED",
            "approval-bound command must be consumed before execution",
        )

    task = _task_from_row(task_row)
    old_rev = task_row["rev"]
    interrupted_turn = (
        task_row["phase"] in INTERRUPTED_TURN_TASK_PHASES
        and command["kind"] in IN_FLIGHT_TURN_COMMAND_KINDS
    )

    def persist_task_transition() -> None:
        cursor = conn.execute(
            """
            UPDATE tasks SET phase = ?, rev = ?, updated_at = ?
            WHERE task_id = ? AND rev = ?
            """,
            (task.phase.value, task.rev, now_text, task.task_id, old_rev),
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
            },
            now,
        )

    if status == "APPLIED":
        if interrupted_turn:
            # A stop was requested while this turn was in flight (or
            # the stop receipt won the race and already cancelled the
            # task). Record the turn receipt and terminal command
            # status only: stay STOPPING/CANCELLED, keep the run state
            # and lease as-is, and never overwrite the control receipt
            # or mark the run ACTIVE.
            pass
        else:
            transitioned = False
            try:
                if command["kind"] == "START_RUN":
                    TaskStateMachine.transition(task, TaskPhase.RUNNING)
                    transitioned = True
                elif command["kind"] == "CORRECT":
                    TaskStateMachine.transition(task, TaskPhase.RUNNING)
                    transitioned = True
                elif command["kind"] in {"CANCEL_RUN", "REQUEST_STOP"}:
                    # Only a node-confirmed stop becomes CANCELLED. This
                    # path runs solely for an APPLIED receipt.
                    TaskStateMachine.confirm_cancelled(task)
                    transitioned = True
                elif command["kind"] in {"RETURN_FOR_REVISION", "REVERIFY_CANDIDATE", "REWORK_CANDIDATE"}:
                    transitioned = False
                elif command["kind"] == "REQUEST_REPLAN":
                    if task.phase is not TaskPhase.WAITING_DECISION:
                        raise Conflict(
                            "INVALID_TASK_STATE",
                            "REPLAN receipt requires WAITING_DECISION",
                        )
                    transitioned = False
                else:
                    raise Unsupported(
                        "receipt handling for this command kind is not implemented"
                    )
            except TaskStateError as error:
                raise Conflict("INVALID_TASK_STATE", str(error)) from error
            if transitioned:
                persist_task_transition()
            if command["kind"] in {"CANCEL_RUN", "REQUEST_STOP"}:
                conn.execute(
                    """
                    UPDATE runs SET state = 'CLOSED', updated_at = ?
                    WHERE run_id = ?
                    """,
                    (now_text, run_id),
                )
            elif command["kind"] == "REQUEST_REPLAN":
                # Replanning does not restart or stop the run; the task
                # stays in WAITING_DECISION for a new decision.
                pass
            else:
                conn.execute(
                    """
                    UPDATE runs SET state = 'ACTIVE', native_ref = COALESCE(?, native_ref),
                        updated_at = ? WHERE run_id = ?
                    """,
                    (native_ref, now_text, run_id),
                )
    elif status == "REJECTED":
        if interrupted_turn:
            # A rejected interrupted turn must not block a task that is
            # already STOPPING or CANCELLED.
            pass
        elif command["kind"] == "REVERIFY_CANDIDATE" or rejected_before_write:
            conn.execute(
                "UPDATE verification_actions SET state='VOID',updated_at=? WHERE command_id=? AND state='CLAIMED'",
                (now_text, command_id),
            )
        elif command["kind"] in IN_FLIGHT_TURN_COMMAND_KINDS:
            try:
                TaskStateMachine.block(task)
            except TaskStateError as error:
                raise Conflict("INVALID_TASK_STATE", str(error)) from error
            persist_task_transition()
        elif command["kind"] in CONTROL_COMMAND_KINDS:
            # An unconfirmed or rejected control stays in its current
            # phase: STOPPING is not CANCELLED and WAITING_DECISION is
            # not reopened until the node confirms a receipt.
            pass
        else:
            raise Unsupported(
                "receipt handling for this command kind is not implemented"
            )
    elif status == "UNSUPPORTED":
        # Explicit degraded receipt: the node has no native support
        # for this control. The command is recorded as UNSUPPORTED and
        # the task keeps STOPPING/WAITING_DECISION; cancellation or
        # replan is never claimed as applied.
        pass
    elif status == "UNKNOWN":
        # UNKNOWN receipts (including an interrupted turn during
        # STOPPING) are recorded without a task/run transition so an
        # unconfirmed turn never changes the stop state or lease.
        pass

    conn.execute(
        """
        UPDATE commands
        SET status = ?, native_receipt_json = ?, updated_at = ?
        WHERE command_id = ?
        """,
        (
            status,
            _canonical_json(receipt),
            now_text,
            command_id,
        ),
    )
    write_outbox(
        conn,
        "command",
        command_id,
        "CommandReceipt",
        {
            "taskId": task.task_id,
            "commandId": command_id,
            "status": status,
            "receipt": receipt,
        },
        now,
    )
    if command["kind"] == "REWORK_CANDIDATE" and status != "APPLIED":
        conn.execute("UPDATE verification_actions SET state=?,updated_at=? WHERE command_id=? AND state='CONSUMED'",
                     ("UNCERTAIN" if status == "UNKNOWN" else "VOID", now_text, command_id))
    if command["kind"] == "START_RUN" and command["takeover_id"]:
        _finish_takeover_start_receipt(
            conn,
            command=command,
            status=status,
            receipt=receipt,
            now_text=now_text,
        )
    return ReceiptResult(
        task_id=task.task_id,
        command_id=command_id,
        task_phase=task.phase.value,
        task_rev=str(task.rev),
        command_status=status,
    )
