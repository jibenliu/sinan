"""Claim runs and their leases, including replay and workspace export."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from node.core.domain.model import TaskPhase, TaskStateError, TaskStateMachine

from ..queries.lookups import _load_plan_row
from ..queries.projects import active_project_binding
from ..service.rules import (
    CONTROL_COMMAND_KINDS,
    EXPORT_WORKSPACE_KIND,
    LEASE_SECONDS,
    RETRY_OUTPUT_APPLY_KIND,
)
from ..service.types import (
    ClaimResult,
    Clock,
    Conflict,
    Connection,
    IdGenerator,
    NotFound,
)
from ..service.values import _iso, _parse_time, _task_from_row
from .handoffs import _create_run_handoff
from .outbox import OutboxWriter
from .sessions import verify_version_claim


def _existing_claim(conn: Connection, command: Any, *, clock: Clock) -> ClaimResult:
    if command["kind"] in {EXPORT_WORKSPACE_KIND, RETRY_OUTPUT_APPLY_KIND}:
        if command["run_id"] is None or command["epoch"] is None:
            raise Conflict("COMMAND_STATE", "lease-less command has no run")
        claimed_at = command["claimed_at"]
        expires_at = (
            _parse_time(claimed_at)
            if isinstance(claimed_at, str) and claimed_at
            else clock.now()
        )
        return ClaimResult(
            task_id=command["task_id"],
            command_id=command["command_id"],
            run_id=command["run_id"],
            epoch=command["epoch"],
            holder=command["claimed_by"],
            expires_at=expires_at,
            lease_less=True,
        )
    lease = conn.execute(
        "SELECT * FROM leases WHERE task_id = ?",
        (command["task_id"],),
    ).fetchone()
    if command["run_id"] is None or command["epoch"] is None:
        raise Conflict("COMMAND_STATE", "claimed command has no lease")
    lease_usable = (
        lease is not None
        and lease["holder"] == command["claimed_by"]
        and lease["epoch"] == command["epoch"]
        and _parse_time(lease["expires_at"]) > clock.now()
    )
    if not lease_usable and command["kind"] in CONTROL_COMMAND_KINDS:
        task_row = conn.execute(
            "SELECT phase FROM tasks WHERE task_id = ?",
            (command["task_id"],),
        ).fetchone()
        if task_row is not None and str(task_row["phase"]) == "STOPPING":
            return ClaimResult(
                task_id=command["task_id"],
                command_id=command["command_id"],
                run_id=command["run_id"],
                epoch=command["epoch"],
                holder=command["claimed_by"],
                expires_at=clock.now(),
                lease_less=True,
            )
    if lease is None:
        raise Conflict("COMMAND_STATE", "claimed command has no lease")
    return ClaimResult(
        task_id=command["task_id"],
        command_id=command["command_id"],
        run_id=command["run_id"],
        epoch=command["epoch"],
        holder=lease["holder"],
        expires_at=_parse_time(lease["expires_at"]),
    )


def _claim_export_workspace(
    conn: Connection,
    command: Any,
    *,
    clock: Clock,
    node_id: str,
    expected_epoch: int | None,
) -> ClaimResult:
    if command["run_id"] is None or command["epoch"] is None:
        raise Conflict("COMMAND_STATE", "export command has no run")
    if expected_epoch is not None and expected_epoch != command["epoch"]:
        raise Conflict("EPOCH_STALE", "epoch does not match", status=412)
    if not command["takeover_id"]:
        raise Conflict(
            "COMMAND_STATE",
            "export command has no takeover binding",
        )
    takeover_row = conn.execute(
        "SELECT * FROM takeover_requests WHERE takeover_id = ?",
        (command["takeover_id"],),
    ).fetchone()
    if (
        takeover_row is None
        or takeover_row["state"] != "EXPORT_PENDING"
        or takeover_row["export_command_id"] != command["command_id"]
        or takeover_row["source_node_id"] != node_id
    ):
        raise Conflict(
            "TAKEOVER_STATE",
            "takeover is not awaiting workspace export",
            status=409,
        )
    now = clock.now()
    now_text = _iso(now)
    cursor = conn.execute(
        """
        UPDATE commands
        SET status = 'ACCEPTED', claimed_by = ?, claimed_at = ?, updated_at = ?
        WHERE command_id = ? AND status IN ('PENDING', 'DELIVERED')
        """,
        (node_id, now_text, now_text, command["command_id"]),
    )
    if cursor.rowcount != 1:
        raise Conflict(
            "COMMAND_STATE",
            "export command is no longer claimable",
        )
    # EXPORT_WORKSPACE is claimed without a lease: the old run is already
    # CLOSED and its lease was removed by the takeover transaction.
    return ClaimResult(
        task_id=command["task_id"],
        command_id=command["command_id"],
        run_id=command["run_id"],
        epoch=command["epoch"],
        holder=node_id,
        expires_at=now,
        lease_less=True,
    )


def _claim_retry_output(
    conn: Connection,
    command: Any,
    *,
    clock: Clock,
    node_id: str,
    expected_epoch: int | None,
) -> ClaimResult:
    """Claim a DONE-task source-apply retry without reviving the old lease."""
    if command["run_id"] is None or command["epoch"] is None:
        raise Conflict("COMMAND_STATE", "retry command has no run")
    if expected_epoch is not None and expected_epoch != command["epoch"]:
        raise Conflict("EPOCH_STALE", "epoch does not match", status=412)
    task_row = conn.execute(
        "SELECT phase, current_run_id FROM tasks WHERE task_id = ?",
        (command["task_id"],),
    ).fetchone()
    if (
        task_row is None
        or task_row["phase"] != "DONE"
        or task_row["current_run_id"] != command["run_id"]
    ):
        raise Conflict(
            "COMMAND_STATE",
            "output apply retry no longer matches the accepted task run",
        )
    now = clock.now()
    now_text = _iso(now)
    cursor = conn.execute(
        """
        UPDATE commands
        SET status = 'ACCEPTED', claimed_by = ?, claimed_at = ?, updated_at = ?
        WHERE command_id = ? AND status IN ('PENDING', 'DELIVERED')
        """,
        (node_id, now_text, now_text, command["command_id"]),
    )
    if cursor.rowcount != 1:
        raise Conflict(
            "COMMAND_STATE",
            "output apply retry is no longer claimable",
        )
    return ClaimResult(
        task_id=command["task_id"],
        command_id=command["command_id"],
        run_id=command["run_id"],
        epoch=command["epoch"],
        holder=node_id,
        expires_at=now,
        lease_less=True,
    )


def _claim_existing_run(
    conn: Connection,
    command: Any,
    *,
    clock: Clock,
    node_id: str,
    expected_epoch: int | None,
) -> ClaimResult:
    if command["run_id"] is None or command["epoch"] is None:
        raise Conflict("COMMAND_STATE", "non-start command has no run")
    if expected_epoch is not None and expected_epoch != command["epoch"]:
        raise Conflict("EPOCH_STALE", "epoch does not match", status=412)
    now = clock.now()
    lease = conn.execute(
        "SELECT * FROM leases WHERE task_id = ?",
        (command["task_id"],),
    ).fetchone()
    lease_usable = (
        lease is not None
        and lease["holder"] == node_id
        and lease["epoch"] == command["epoch"]
        and _parse_time(lease["expires_at"]) > now
    )
    if not lease_usable:
        # P4 stop/cancel for a parked STOPPING task must remain manually
        # actionable after its lease expired (e.g. ineligible evidence
        # released the lease). There is no active turn/lease to protect,
        # so the target node may claim the control command lease-less and
        # return the ordinary D4 receipt; never let it stay PENDING
        # forever just because the lease is gone.
        lease_less_ok = False
        if command["kind"] in CONTROL_COMMAND_KINDS:
            if lease is None or (
                lease["holder"] == node_id
                and lease["epoch"] == command["epoch"]
                and _parse_time(lease["expires_at"]) <= now
            ):
                task_row = conn.execute(
                    "SELECT phase FROM tasks WHERE task_id = ?",
                    (command["task_id"],),
                ).fetchone()
                lease_less_ok = bool(
                    task_row is not None
                    and str(task_row["phase"]) == "STOPPING"
                )
        if not lease_less_ok:
            if lease is None or lease["holder"] != node_id or lease["epoch"] != command["epoch"]:
                raise Conflict("LEASE_INVALID", "lease is not held by this node")
            raise Conflict("LEASE_EXPIRED", "lease has expired", status=410)
    cursor = conn.execute(
        """
        UPDATE commands
        SET status = 'ACCEPTED', claimed_by = ?, claimed_at = ?, updated_at = ?
        WHERE command_id = ? AND status IN ('PENDING', 'DELIVERED')
        """,
        (
            node_id,
            _iso(now),
            _iso(now),
            command["command_id"],
        ),
    )
    if not lease_usable:
        return ClaimResult(
            task_id=command["task_id"],
            command_id=command["command_id"],
            run_id=command["run_id"],
            epoch=command["epoch"],
            holder=node_id,
            expires_at=now,
            lease_less=True,
        )
    return ClaimResult(
        task_id=command["task_id"],
        command_id=command["command_id"],
        run_id=command["run_id"],
        epoch=command["epoch"],
        holder=lease["holder"],
        expires_at=_parse_time(lease["expires_at"]),
    )


def claim_command(
    conn: Connection,
    *,
    clock: Clock,
    ids: IdGenerator,
    write_outbox: OutboxWriter,
    command_id: str,
    node_id: str,
    capability_ref: str,
    expected_epoch: int | None,
    now: datetime,
    now_text: str,
) -> ClaimResult:
    command = conn.execute(
        "SELECT * FROM commands WHERE command_id = ?",
        (command_id,),
    ).fetchone()
    if command is None:
        raise NotFound("command not found")
    if command["target_node_id"] and command["target_node_id"] != node_id:
        raise Conflict("WRONG_NODE", "command is targeted at another node")
    if command["capability_ref"] and command["capability_ref"] != capability_ref:
        raise Conflict("CAPABILITY_STALE", "capability snapshot does not match", status=412)
    if command["status"] in {"REJECTED", "EXPIRED", "UNKNOWN", "UNSUPPORTED"}:
        raise Conflict("COMMAND_FINAL", "command cannot be claimed in a terminal or unknown state")

    # Never let a worker claim a command whose task belongs to another
    # project. The node row records the immutable project binding; a
    # registered project additionally accepts claims only from its own worker.
    task_binding = conn.execute(
        "SELECT project_id FROM tasks WHERE task_id = ?",
        (command["task_id"],),
    ).fetchone()
    node_binding = conn.execute(
        "SELECT project_id FROM nodes WHERE node_id = ?",
        (node_id,),
    ).fetchone()
    if task_binding is not None:
        if (
            node_binding is None
            or not node_binding["project_id"]
            or node_binding["project_id"] != task_binding["project_id"]
        ):
            raise Conflict(
                "NODE_PROJECT_MISMATCH",
                "node is not bound to the task's project",
            )
        registration = active_project_binding(conn, task_binding["project_id"])
        if registration is not None and registration["worker_node_id"] != node_id:
            raise Conflict(
                "NODE_PROJECT_MISMATCH",
                "project is bound to another worker node",
            )

    if command["claimed_by"] is not None:
        if command["claimed_by"] != node_id:
            raise Conflict("COMMAND_CLAIMED", "command was already claimed by another node")
        return _existing_claim(conn, command, clock=clock)

    if command["kind"] == EXPORT_WORKSPACE_KIND:
        return _claim_export_workspace(
            conn,
            command,
            clock=clock,
            node_id=node_id,
            expected_epoch=expected_epoch,
        )
    if command["kind"] == RETRY_OUTPUT_APPLY_KIND:
        return _claim_retry_output(
            conn,
            command,
            clock=clock,
            node_id=node_id,
            expected_epoch=expected_epoch,
        )
    if command["kind"] in {"REVERIFY_CANDIDATE", "REWORK_CANDIDATE"}:
        from ..acceptance.actions import prepare_claim
        prepare_claim(conn, command, node_id, expected_epoch, now)
    if command["kind"] != "START_RUN":
        return _claim_existing_run(
            conn,
            command,
            clock=clock,
            node_id=node_id,
            expected_epoch=expected_epoch,
        )

    if expected_epoch is not None and command["epoch"] is not None:
        if expected_epoch != command["epoch"]:
            raise Conflict("EPOCH_STALE", "epoch does not match", status=412)

    task_row = conn.execute(
        "SELECT * FROM tasks WHERE task_id = ?",
        (command["task_id"],),
    ).fetchone()
    if task_row is None:
        raise NotFound("task not found")
    # A user-requested takeover uses its own workspace handoff protocol.
    if (
        "expected_session_version_json" in task_row.keys()
        and task_row["expected_session_version_json"] is not None
        and not command["takeover_id"]
        and not command["takeover_from_run_id"]
    ):
        verify_version_claim(conn, task_row, node_id)
    if command["takeover_id"]:
        takeover_row = conn.execute(
            "SELECT * FROM takeover_requests WHERE takeover_id = ?",
            (command["takeover_id"],),
        ).fetchone()
        if (
            takeover_row is None
            or takeover_row["state"] != "READY"
            or takeover_row["start_command_id"] != command_id
        ):
            raise Conflict(
                "TAKEOVER_STATE",
                "takeover is not ready for target claim",
                status=409,
            )
    task = _task_from_row(task_row)
    try:
        TaskStateMachine.transition(task, TaskPhase.PREPARING)
    except TaskStateError as error:
        raise Conflict("INVALID_TASK_STATE", str(error)) from error

    run_id = ids.new_id("run")
    epoch = int(
        conn.execute(
            "SELECT COALESCE(MAX(epoch), 0) + 1 AS next_epoch FROM runs WHERE task_id = ?",
            (task.task_id,),
        ).fetchone()["next_epoch"]
    )
    prior_run = conn.execute(
        """
        SELECT * FROM runs
        WHERE task_id = ?
        ORDER BY epoch DESC, rowid DESC
        LIMIT 1
        """,
        (task.task_id,),
    ).fetchone()
    expires_at = now + timedelta(seconds=LEASE_SECONDS)
    expires_text = _iso(expires_at)
    task.current_run_id = run_id
    cursor = conn.execute(
        """
        UPDATE tasks
        SET phase = ?, rev = ?, current_run_id = ?, updated_at = ?
        WHERE task_id = ? AND rev = ?
        """,
        (
            task.phase.value,
            task.rev,
            run_id,
            now_text,
            task.task_id,
            task_row["rev"],
        ),
    )
    if cursor.rowcount != 1:
        raise Conflict("REV_CONFLICT", "task revision changed")
    plan_row = _load_plan_row(
        conn,
        task.task_id,
        task.goal_version,
    )
    run_plan_ref = (
        plan_row["plan_ref"] if plan_row is not None else None
    )
    conn.execute(
        """
        INSERT INTO runs(
            run_id, task_id, goal_version, plan_ref, node_id, epoch,
            native_ref, state, base_ref, candidate_ref, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, NULL, 'STARTING', NULL, NULL, ?, ?)
        """,
        (
            run_id,
            task.task_id,
            task.goal_version,
            run_plan_ref,
            node_id,
            epoch,
            now_text,
            now_text,
        ),
    )
    if prior_run is not None:
        _create_run_handoff(
            conn,
            ids=ids,
            task_id=task.task_id,
            prior_run=prior_run,
            to_run_id=run_id,
            to_epoch=epoch,
            to_goal_version=task.goal_version,
            now_text=now_text,
        )
    conn.execute(
        """
        INSERT INTO leases(
            task_id, run_id, epoch, holder, expires_at, last_ack,
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?)
        ON CONFLICT(task_id) DO UPDATE SET
            run_id = excluded.run_id,
            epoch = excluded.epoch,
            holder = excluded.holder,
            expires_at = excluded.expires_at,
            last_ack = NULL,
            updated_at = excluded.updated_at
        """,
        (
            task.task_id,
            run_id,
            epoch,
            node_id,
            expires_text,
            now_text,
            now_text,
        ),
    )
    conn.execute(
        """
        UPDATE commands
        SET run_id = ?, epoch = ?, status = 'ACCEPTED',
            claimed_by = ?, claimed_at = ?, updated_at = ?
        WHERE command_id = ?
        """,
        (run_id, epoch, node_id, now_text, now_text, command_id),
    )
    # A legacy worker may claim before sending its first heartbeat. The claim
    # proves presence. A user's creation request does not. Never refresh an
    # advertised worker or extend liveness on an idempotent claim replay.
    conn.execute(
        "UPDATE nodes SET last_seen = ?, updated_at = ? "
        "WHERE node_id = ? AND device_version IS NULL",
        (now_text, now_text, node_id),
    )
    if command["takeover_id"]:
        takeover_cursor = conn.execute(
            """
            UPDATE takeover_requests
            SET state = 'CLAIMED', to_run_id = ?, updated_at = ?
            WHERE takeover_id = ? AND state = 'READY'
            """,
            (run_id, now_text, command["takeover_id"]),
        )
        if takeover_cursor.rowcount != 1:
            raise Conflict(
                "TAKEOVER_STATE",
                "takeover state changed before claim",
                status=409,
            )
    write_outbox(
        conn,
        "command",
        command_id,
        "CommandAccepted",
        {
            "commandId": command_id,
            "taskId": task.task_id,
            "runId": run_id,
            "epoch": epoch,
            "nodeId": node_id,
        },
        now,
    )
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
    return ClaimResult(
        task_id=task.task_id,
        command_id=command_id,
        run_id=run_id,
        epoch=epoch,
        holder=node_id,
        expires_at=expires_at,
    )
