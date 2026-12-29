"""Open an approval against the exact task, run and goal revision."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from node.core.domain.model import TaskPhase, TaskStateError, TaskStateMachine

from ..approval_policy import _task_maker_checker, _task_required_approvals
from ..queries.approvals import _approval_view
from ..queries.lookups import _expected_run_plan_ref
from ..service.rules import REQUIRED_CORRECTION_BOUND_FACTS, REQUIRED_FINAL_BOUND_FACTS
from ..service.types import (
    Conflict,
    Connection,
    IdGenerator,
    KeyReused,
    NotFound,
    Unsupported,
    ValidationError,
)
from ..service.values import _canonical_json, _digest, _iso, _parse_time, _task_from_row
from .outbox import OutboxWriter
from .preview import _validate_workspace_preview


@dataclass(frozen=True, kw_only=True, repr=False)
class OpenApproval:
    run_id: str
    kind: str
    decision_ref: str
    expected_task_rev: int
    bound_facts: dict[str, Any]
    choices: list[str]
    idempotency_key: str
    request_digest: str
    expires: datetime

    def apply(
        self,
        conn: Connection,
        *,
        ids: IdGenerator,
        write_outbox: OutboxWriter,
        now: datetime,
        now_text: str,
    ) -> dict[str, Any]:
        idem = conn.execute(
            """
            SELECT request_digest, response_json
            FROM idempotency_keys
            WHERE scope = 'A1:open_approval' AND idempotency_key = ?
            """,
            (self.idempotency_key,),
        ).fetchone()
        if idem is not None:
            if idem["request_digest"] != self.request_digest:
                raise KeyReused()
            return json.loads(idem["response_json"])

        run = conn.execute(
            "SELECT * FROM runs WHERE run_id = ?",
            (self.run_id,),
        ).fetchone()
        if run is None:
            raise NotFound("run not found")
        task_row = conn.execute(
            "SELECT * FROM tasks WHERE task_id = ?",
            (run["task_id"],),
        ).fetchone()
        if task_row is None:
            raise NotFound("task not found")
        if task_row["current_run_id"] != self.run_id:
            raise Conflict("RUN_NOT_CURRENT", "run is not the current run of the task")
        if self.bound_facts.get("taskId") != task_row["task_id"]:
            raise ValidationError("boundFacts.taskId does not match the run")
        if self.bound_facts.get("runId") != self.run_id:
            raise ValidationError("boundFacts.runId does not match the run")
        expected_plan_ref = _expected_run_plan_ref(
            conn,
            task_row,
            run,
        )
        if (
            expected_plan_ref is not None
            and "planRef" in self.bound_facts
            and self.bound_facts.get("planRef") != expected_plan_ref
        ):
            raise Conflict(
                "PLAN_REF_MISMATCH",
                "boundFacts.planRef does not match the run plan",
            )
        if task_row["rev"] != self.expected_task_rev:
            raise Conflict("REV_CONFLICT", "task revision changed")

        task = _task_from_row(task_row)
        old_rev = task_row["rev"]
        if self.kind == "CORRECTION":
            try:
                TaskStateMachine.transition(
                    task,
                    TaskPhase.WAITING_DECISION,
                    expected_rev=self.expected_task_rev,
                )
            except TaskStateError as error:
                raise Conflict("INVALID_TASK_STATE", str(error)) from error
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
        elif task.phase is not TaskPhase.AWAITING_ACCEPTANCE:
            raise Conflict(
                "INVALID_TASK_STATE",
                "FINAL approval requires AWAITING_ACCEPTANCE",
            )

        approval_id = ids.new_id("approval")
        bound_digest = _digest(self.bound_facts)
        approval_required = (
            _task_required_approvals(task_row)
            if _task_maker_checker(task_row)
            else 1
        )
        conn.execute(
            """
            INSERT INTO approvals(
                approval_id, task_id, run_id, kind, decision_ref,
                task_rev, approval_rev, state, bound_digest,
                bound_facts_json, choices_json, expires_at,
                actor, choice, required_approvals, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 1, 'PENDING', ?, ?, ?, ?, NULL, NULL, ?, ?, ?)
            """,
            (
                approval_id,
                task.task_id,
                self.run_id,
                self.kind,
                self.decision_ref,
                task.rev,
                bound_digest,
                _canonical_json(self.bound_facts),
                _canonical_json(self.choices),
                _iso(self.expires),
                approval_required,
                now_text,
                now_text,
            ),
        )
        write_outbox(
            conn,
            "approval",
            approval_id,
            "ApprovalOpened",
            {
                "approvalId": approval_id,
                "taskId": task.task_id,
                "runId": self.run_id,
                "kind": self.kind,
                "expiresAt": _iso(self.expires),
                "requiredApprovals": approval_required,
            },
            now,
        )
        approval_row = conn.execute(
            "SELECT * FROM approvals WHERE approval_id = ?",
            (approval_id,),
        ).fetchone()
        task_row_after = conn.execute(
            "SELECT * FROM tasks WHERE task_id = ?",
            (task.task_id,),
        ).fetchone()
        view = _approval_view(
            approval_row,
            task_row_after,
            now,
            decisions=[],
        )
        conn.execute(
            """
            INSERT INTO idempotency_keys(
                scope, idempotency_key, request_digest, response_json,
                resource_id, created_at, updated_at
            ) VALUES ('A1:open_approval', ?, ?, ?, ?, ?, ?)
            """,
            (
                self.idempotency_key,
                self.request_digest,
                _canonical_json(view),
                approval_id,
                now_text,
                now_text,
            ),
        )
        return view


def prepare_open_approval(
    *,
    run_id: str,
    kind: str,
    decision_ref: str,
    expected_task_rev: int,
    bound_facts: dict[str, Any],
    choices: list[str],
    expires_at: str,
    idempotency_key: str,
) -> OpenApproval:
    for name, value in {
        "runId": run_id,
        "decisionRef": decision_ref,
        "expiresAt": expires_at,
        "Idempotency-Key": idempotency_key,
    }.items():
        if not isinstance(value, str) or not value:
            raise ValidationError(f"{name} is required")
    if kind not in {"CORRECTION", "FINAL"}:
        raise Unsupported("approval kind must be CORRECTION or FINAL")
    if not isinstance(bound_facts, dict):
        raise ValidationError("boundFacts must be an object")
    if (
        not isinstance(choices, list)
        or not choices
        or not all(isinstance(choice, str) and choice for choice in choices)
    ):
        raise ValidationError("choices must be a non-empty string array")
    try:
        expires = _parse_time(expires_at)
    except ValueError as error:
        raise ValidationError("expiresAt must be an ISO date-time") from error
    try:
        bound_expires = _parse_time(str(bound_facts.get("expiresAt", "")))
    except ValueError as error:
        raise ValidationError("boundFacts.expiresAt must be an ISO date-time") from error
    if bound_expires != expires:
        raise ValidationError("boundFacts.expiresAt must match expiresAt")
    required = (
        REQUIRED_CORRECTION_BOUND_FACTS
        if kind == "CORRECTION"
        else REQUIRED_FINAL_BOUND_FACTS
    )
    missing = sorted(required - set(bound_facts))
    if missing:
        raise ValidationError("boundFacts missing: " + ", ".join(missing))
    preview = bound_facts.get("preview")
    if "preview" in bound_facts and preview is not None:
        _validate_workspace_preview(
            preview,
            expected_workspace_rev=bound_facts.get("workspaceRev"),
            require_digest=False,
            label="boundFacts.preview",
        )

    request_digest = _digest(
        {
            "runId": run_id,
            "kind": kind,
            "decisionRef": decision_ref,
            "expectedTaskRev": expected_task_rev,
            "boundFacts": bound_facts,
            "choices": choices,
            "expiresAt": _iso(expires),
        }
    )
    return OpenApproval(
        run_id=run_id,
        kind=kind,
        decision_ref=decision_ref,
        expected_task_rev=expected_task_rev,
        bound_facts=bound_facts,
        choices=choices,
        idempotency_key=idempotency_key,
        request_digest=request_digest,
        expires=expires,
    )
