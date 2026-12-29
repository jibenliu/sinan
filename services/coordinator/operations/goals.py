"""Validate goals and apply P3 revisions, run closure and replacement commands."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from node.core.domain.model import TaskPhase, TaskStateError, TaskStateMachine

from ..service.types import (
    Conflict,
    Connection,
    Forbidden,
    IdGenerator,
    KeyReused,
    NotFound,
    TaskAccess,
    ValidationError,
)
from ..service.values import _canonical_json, _digest, _task_from_row
from ..sops import SopRegistry
from .check_members import freeze_checks, validate_registered_checks
from .outbox import OutboxWriter
from .plans import _create_plan_for_goal


def _validate_goal(goal: dict[str, Any]) -> None:
    if not isinstance(goal, dict):
        raise ValidationError("goal must be an object")
    for key in ("instructionRef", "allow", "deny", "acceptanceRefs", "sourceRefs"):
        if key not in goal:
            raise ValidationError(f"goal.{key} is required")
    if not isinstance(goal["allow"], list) or not isinstance(goal["deny"], list):
        raise ValidationError("goal.allow and goal.deny must be arrays")
    if not isinstance(goal["acceptanceRefs"], list) or not goal["acceptanceRefs"]:
        raise ValidationError("goal.acceptanceRefs must not be empty")
    if not isinstance(goal["sourceRefs"], list) or not goal["sourceRefs"]:
        raise ValidationError("goal.sourceRefs must not be empty")


@dataclass(frozen=True, kw_only=True, repr=False)
class ReviseGoal:
    task_id: str
    expected_task_rev: int
    parent_goal_version: str
    goal: dict[str, Any]
    reason: str
    actor: str | None
    idempotency_key: str
    request_digest: str

    def apply(
        self,
        conn: Connection,
        *,
        access: TaskAccess,
        ids: IdGenerator,
        sop_registry: SopRegistry,
        write_outbox: OutboxWriter,
        project_claims: frozenset[str] | None,
        now: datetime,
        now_text: str,
        contract_revision: bool = False,
    ) -> dict[str, Any]:
        if access.enforce_device_scope:
            task_pre = conn.execute(
                "SELECT project_id FROM tasks WHERE task_id = ?",
                (self.task_id,),
            ).fetchone()
            if task_pre is not None:
                access._assert_project_access(
                    conn,
                    self.actor,
                    task_pre["project_id"],
                    "revise_goal",
                    project_claims=project_claims,
                )
        idem = conn.execute(
            """
            SELECT request_digest, response_json
            FROM idempotency_keys
            WHERE scope = 'P3:revise_goal' AND idempotency_key = ?
            """,
            (self.idempotency_key,),
        ).fetchone()
        if idem is not None:
            if idem["request_digest"] != self.request_digest:
                raise KeyReused()
            return json.loads(idem["response_json"])

        task_row = conn.execute(
            "SELECT * FROM tasks WHERE task_id = ?",
            (self.task_id,),
        ).fetchone()
        if task_row is None:
            raise NotFound("task not found")
        if task_row["rev"] != self.expected_task_rev:
            raise Conflict("REV_CONFLICT", "task revision changed")
        if task_row["creator"] != self.actor:
            raise Forbidden("the managed Harness session belongs to another subject")
        if task_row["goal_version"] != self.parent_goal_version:
            raise Conflict(
                "GOAL_VERSION_CONFLICT",
                "parent goal version is not the current version",
            )

        task = _task_from_row(task_row)
        phases = {TaskPhase.HOLDING, TaskPhase.WAITING_DECISION}
        if contract_revision:
            phases.update((TaskPhase.VERIFYING, TaskPhase.AWAITING_ACCEPTANCE))
        if task.phase not in phases:
            raise Conflict(
                "INVALID_TASK_STATE",
                "goal revision requires a settled task",
            )

        old_rev = task.rev
        old_run_id = task.current_run_id
        old_run = None
        if old_run_id is not None:
            old_run = conn.execute(
                "SELECT * FROM runs WHERE run_id = ?",
                (old_run_id,),
            ).fetchone()
            if old_run is None:
                raise Conflict("RUN_NOT_FOUND", "current run is missing")
            conn.execute(
                "UPDATE runs SET state = 'CLOSED', updated_at = ? WHERE run_id = ?",
                (now_text, old_run_id),
            )
            write_outbox(
                conn,
                "run",
                old_run_id,
                "RunClosed",
                {"runId": old_run_id, "taskId": self.task_id, "reason": self.reason},
                now,
            )

        conn.execute(
            "UPDATE leases SET expires_at = ?, updated_at = ? WHERE task_id = ?",
            (now_text, now_text, self.task_id),
        )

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
                raise Conflict("REV_CONFLICT", "approval revision changed")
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

        conn.execute(
            """
            UPDATE commands SET status = 'EXPIRED', updated_at = ?
            WHERE task_id = ? AND status IN ('PENDING', 'DELIVERED', 'ACCEPTED')
            """,
            (now_text, self.task_id),
        )

        try:
            new_version = str(int(task.goal_version) + 1)
        except ValueError as error:
            raise Conflict(
                "GOAL_VERSION_FORMAT",
                "current goal version is not numeric",
            ) from error
        goal_digest = _digest(self.goal)
        conn.execute(
            """
            INSERT INTO goal_versions(
                task_id, version, parent_version, instruction_ref,
                allow_json, deny_json, acceptance_refs_json, source_refs_json,
                digest, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                self.task_id,
                new_version,
                task.goal_version,
                self.goal["instructionRef"],
                _canonical_json(self.goal["allow"]),
                _canonical_json(self.goal["deny"]),
                _canonical_json(self.goal["acceptanceRefs"]),
                _canonical_json(self.goal["sourceRefs"]),
                goal_digest,
                now_text,
            ),
        )

        target_command = conn.execute(
            """
            SELECT * FROM commands
            WHERE task_id = ? AND kind = 'START_RUN'
            ORDER BY created_at DESC, rowid DESC
            LIMIT 1
            """,
            (self.task_id,),
        ).fetchone()
        target_node = old_run["node_id"] if old_run is not None else None
        if target_node is None and target_command is not None:
            target_node = target_command["target_node_id"]
        if not target_node:
            raise Conflict("NO_NODE_TARGET", "goal revision has no execution node")

        if not contract_revision:
            worker = conn.execute("SELECT capabilities_json FROM nodes WHERE node_id=?", (target_node,)).fetchone()
            capabilities = json.loads(worker["capabilities_json"] or "[]") if worker else []
            validate_registered_checks(capabilities, self.goal, task_row["delivery_type"])
            freeze_checks(conn, self.task_id, new_version, capabilities, self.goal,
                          parent=self.parent_goal_version)

        effective_sop_ref: str | None = None
        goal_sop_ref = self.goal.get("sopRef")
        if isinstance(goal_sop_ref, str) and goal_sop_ref.strip():
            effective_sop_ref = goal_sop_ref.strip()
        elif (
            target_command is not None
            and isinstance(target_command["sop_ref"], str)
            and target_command["sop_ref"]
        ):
            effective_sop_ref = target_command["sop_ref"]
        _create_plan_for_goal(
            conn,
            ids=ids,
            sop_registry=sop_registry,
            task_id=self.task_id,
            goal_version=new_version,
            goal_digest=goal_digest,
            sop_ref=effective_sop_ref,
            created_by=self.actor,
            now_text=now_text,
        )

        command_id = ids.new_id("cmd")
        conn.execute(
            """
            INSERT INTO commands(
                command_id, task_id, kind, expected_phase, target_node_id,
                capability_ref, harness, mode, sop_ref, payload_digest,
                status, created_at, updated_at
            ) VALUES (?, ?, 'START_RUN', ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)
            """,
            (
                command_id,
                self.task_id,
                TaskPhase.QUEUED.value,
                target_node,
                target_command["capability_ref"] if target_command else None,
                target_command["harness"] if target_command else None,
                target_command["mode"] if target_command else None,
                effective_sop_ref,
                _digest(
                    {
                        "taskId": self.task_id,
                        "goalVersion": new_version,
                        "goal": self.goal,
                        "reason": self.reason,
                    }
                ),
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
                "goalVersion": new_version,
            },
            now,
        )

        try:
            TaskStateMachine.transition(task, TaskPhase.QUEUED)
        except TaskStateError as error:
            raise Conflict("INVALID_TASK_STATE", str(error)) from error
        task.goal_version = new_version
        task.current_run_id = None
        cursor = conn.execute(
            """
            UPDATE tasks
            SET goal_version = ?, phase = ?, rev = ?, current_run_id = NULL,
                updated_at = ?
            WHERE task_id = ? AND rev = ?
            """,
            (
                task.goal_version,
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
        write_outbox(
            conn,
            "task",
            task.task_id,
            "TaskGoalRevised",
            {
                "taskId": task.task_id,
                "fromGoalVersion": task_row["goal_version"],
                "toGoalVersion": new_version,
                "reason": self.reason,
                "rev": task.rev,
            },
            now,
        )

        response = {
            "taskId": task.task_id,
            "goalVersion": new_version,
            "previousGoalVersion": task_row["goal_version"],
            "phase": task.phase.value,
            "taskRev": str(task.rev),
            "commandId": command_id,
        }
        conn.execute(
            """
            INSERT INTO idempotency_keys(
                scope, idempotency_key, request_digest, response_json,
                resource_id, created_at, updated_at
            ) VALUES ('P3:revise_goal', ?, ?, ?, ?, ?, ?)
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


def prepare_revise_goal(
    *,
    task_id: str,
    expected_task_rev: int,
    parent_goal_version: str,
    goal: dict[str, Any],
    reason: str,
    actor: str | None,
    idempotency_key: str,
) -> ReviseGoal:
    for name, value in {
        "taskId": task_id,
        "parentGoalVersion": parent_goal_version,
        "reason": reason,
        "actor": actor,
        "Idempotency-Key": idempotency_key,
    }.items():
        if not isinstance(value, str) or not value:
            raise ValidationError(f"{name} is required")
    _validate_goal(goal)

    request_digest = _digest(
        {
            "taskId": task_id,
            "expectedTaskRev": expected_task_rev,
            "parentGoalVersion": parent_goal_version,
            "goal": goal,
            "reason": reason,
            "actor": actor,
        }
    )
    return ReviseGoal(
        task_id=task_id,
        expected_task_rev=expected_task_rev,
        parent_goal_version=parent_goal_version,
        goal=goal,
        reason=reason,
        actor=actor,
        idempotency_key=idempotency_key,
        request_digest=request_digest,
    )
