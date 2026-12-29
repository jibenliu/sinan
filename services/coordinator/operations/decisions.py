"""Apply approval decisions, including quorum votes and resulting commands."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from node.core.domain.model import TaskPhase, TaskStateMachine

from ..approval_annotations import (
    InvalidApprovalAnnotation,
    canonical_annotation_json,
    normalize_approval_annotations,
    validate_annotation_preview_bindings,
    validate_annotation_preview_membership,
)
from ..approval_policy import (
    _approval_bound_preview,
    _approval_bound_preview_digest,
    _approval_decisions_table_exists,
    _approval_required_approvals,
    _task_maker_checker,
)
from ..approval_reason import InvalidApprovalReason, normalize_approval_reason
from ..service.rules import APPROVAL_POSITIVE_CHOICES
from ..service.types import (
    Conflict,
    Connection,
    Expired,
    Forbidden,
    IdGenerator,
    KeyReused,
    NotFound,
    Principal,
    ServiceError,
    TaskAccess,
    Unsupported,
    ValidationError,
)
from ..service.values import _canonical_json, _digest, _parse_time, _task_from_row
from .outbox import OutboxWriter


@dataclass(frozen=True, kw_only=True, repr=False)
class DecideApproval:
    approval_id: str
    choice: str
    expected_task_rev: int
    expected_approval_rev: int
    bound_digest: str
    actor: str | None
    reason: str | None
    idempotency_key: str
    normalized_annotations: list[dict[str, Any]]
    annotations_json: str
    idempotency_scope: str = "A3:decision"
    confirmed_digest: str | None = None

    def apply(
        self,
        conn: Connection,
        *,
        access: TaskAccess,
        ids: IdGenerator,
        write_outbox: OutboxWriter,
        project_claims: frozenset[str] | None,
        principal: Principal | None,
        now: datetime,
        now_text: str,
    ) -> dict[str, Any]:
        approval = conn.execute(
            "SELECT * FROM approvals WHERE approval_id = ?",
            (self.approval_id,),
        ).fetchone()
        if approval is None:
            raise NotFound("approval not found")
        task_row = conn.execute(
            "SELECT * FROM tasks WHERE task_id = ?",
            (approval["task_id"],),
        ).fetchone()
        if task_row is None:
            raise NotFound("task not found")
        maker_checker = _task_maker_checker(task_row)
        if maker_checker:
            if self.actor == task_row["creator"]:
                raise ServiceError(
                    "SELF_APPROVAL_FORBIDDEN",
                    "maker-checker requires a different approver; task "
                    "creator cannot decide",
                    status=403,
                )
            if (
                access.enforce_device_scope
                and not access._is_authorized_approver(
                    conn,
                    self.actor,
                    task_row["project_id"],
                    principal,
                    project_claims,
                    action="approval",
                )
            ):
                raise ServiceError(
                    "APPROVER_NOT_AUTHORIZED",
                    "actor is not an authorized approver for this project",
                    status=403,
                )
        elif access.enforce_device_scope:
            access._assert_project_access(
                conn,
                self.actor,
                task_row["project_id"],
                "approval",
                project_claims=project_claims,
            )

        # Stage 18A: validate preview anchor membership (and the Stage 15
        # previewDigest binding) BEFORE the A3 request digest is computed
        # or any write happens. Preview absent keeps Stage 15 format-only
        # validation. Anchor failures -> 422 with no decision/idempotency
        # row and no task/approval change.
        if self.normalized_annotations:
            try:
                validate_annotation_preview_bindings(
                    self.normalized_annotations,
                    _approval_bound_preview_digest(approval),
                )
                preview_present, bound_preview = _approval_bound_preview(
                    approval
                )
                if preview_present:
                    validate_annotation_preview_membership(
                        self.normalized_annotations,
                        bound_preview,
                    )
            except InvalidApprovalAnnotation as error:
                raise ServiceError(
                    "VALIDATION_ERROR",
                    str(error),
                    status=422,
                ) from error

        digest_payload: dict[str, Any] = {
            "approvalId": self.approval_id,
            "choice": self.choice,
            "expectedTaskRev": self.expected_task_rev,
            "expectedApprovalRev": self.expected_approval_rev,
            "boundDigest": self.bound_digest,
            "reason": self.reason,
            "actor": self.actor,
        }
        # Preserve the pre-5B digest byte-for-byte when there are no
        # annotations (omitted/null/[] are equivalent). Non-empty
        # normalized annotations participate in the digest.
        if self.normalized_annotations:
            digest_payload["annotations"] = self.normalized_annotations
        request_digest = self.confirmed_digest or _digest(digest_payload)

        idem = conn.execute(
            """
            SELECT request_digest, response_json
            FROM idempotency_keys
            WHERE scope = ? AND idempotency_key = ?
            """,
            (self.idempotency_scope, self.idempotency_key),
        ).fetchone()
        if idem is not None:
            if idem["request_digest"] != request_digest:
                raise KeyReused()
            return json.loads(idem["response_json"])

        if approval["state"] != "PENDING":
            raise Conflict("APPROVAL_FINAL", "approval is no longer pending")
        if now >= _parse_time(approval["expires_at"]):
            raise Expired("approval has expired")
        if approval["task_rev"] != task_row["rev"]:
            raise Conflict("APPROVAL_STALE", "task revision changed since approval opened")
        if self.expected_approval_rev != approval["approval_rev"]:
            raise Conflict("REV_CONFLICT", "approval revision changed")
        if self.expected_task_rev != task_row["rev"]:
            raise Conflict("REV_CONFLICT", "task revision changed")
        if self.bound_digest != approval["bound_digest"]:
            raise ServiceError(
                "BOUND_DIGEST_MISMATCH",
                "boundDigest does not match the opened approval",
                status=412,
            )
        if not maker_checker and self.actor != task_row["creator"]:
            raise Forbidden("the managed Harness session belongs to another subject")
        choices = json.loads(approval["choices_json"])
        if self.choice not in choices:
            raise ValidationError("choice is not in the approval choices")
        has_decision_table = _approval_decisions_table_exists(conn)
        existing_decisions = (
            conn.execute(
                """
                SELECT decision_id, actor, choice, decision_seq
                FROM approval_decisions
                WHERE approval_id = ?
                ORDER BY decision_seq ASC
                """,
                (self.approval_id,),
            ).fetchall()
            if has_decision_table
            else []
        )
        if any(
            row["actor"] == self.actor for row in existing_decisions
        ):
            raise Conflict(
                "APPROVAL_ALREADY_DECIDED",
                "actor has already recorded a decision for this approval",
            )
        required_approvals = (
            _approval_required_approvals(approval)
            if maker_checker
            else 1
        )
        positive_choice = APPROVAL_POSITIVE_CHOICES.get(
            str(approval["kind"])
        )
        is_positive = self.choice == positive_choice
        existing_decision_count = len(existing_decisions)
        decision_seq = int(approval["approval_rev"])
        decision_id = f"{self.approval_id}:decision:{decision_seq}"
        is_partial = (
            is_positive
            and existing_decision_count + 1 < required_approvals
        )
        if is_partial:
            if not has_decision_table:
                raise Conflict(
                    "APPROVAL_DECISION_STORAGE_MISSING",
                    "approval decision storage is not initialized",
                )
            conn.execute(
                """
                INSERT INTO approval_decisions(
                    decision_id, approval_id, task_id, decision_seq,
                    actor, choice, reason, annotations_json, task_rev,
                    approval_rev, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    decision_id,
                    self.approval_id,
                    task_row["task_id"],
                    decision_seq,
                    self.actor,
                    self.choice,
                    self.reason,
                    self.annotations_json,
                    task_row["rev"],
                    approval["approval_rev"],
                    now_text,
                ),
            )
            cursor = conn.execute(
                """
                UPDATE approvals
                SET approval_rev = approval_rev + 1, updated_at = ?
                WHERE approval_id = ? AND state = 'PENDING'
                  AND approval_rev = ?
                """,
                (now_text, self.approval_id, approval["approval_rev"]),
            )
            if cursor.rowcount != 1:
                raise Conflict("REV_CONFLICT", "approval revision changed")
            decision_count = existing_decision_count + 1
            approvals_remaining = max(
                0, required_approvals - decision_count
            )
            response = {
                "decisionId": decision_id,
                "approvalId": self.approval_id,
                "taskId": task_row["task_id"],
                "choice": self.choice,
                "taskRev": str(task_row["rev"]),
                "taskPhase": str(task_row["phase"]),
                "approvalRev": str(int(approval["approval_rev"]) + 1),
                "approvalState": "PENDING",
                "requiredApprovals": required_approvals,
                "decisionCount": decision_count,
                "approvalsRemaining": approvals_remaining,
            }
            write_outbox(
                conn,
                "approval",
                self.approval_id,
                "ApprovalDecisionRecorded",
                {
                    "decisionId": decision_id,
                    "approvalId": self.approval_id,
                    "taskId": task_row["task_id"],
                    "choice": self.choice,
                    "actor": self.actor,
                    "taskRev": task_row["rev"],
                    "approvalRev": int(approval["approval_rev"]) + 1,
                    "requiredApprovals": required_approvals,
                    "decisionCount": decision_count,
                    "approvalsRemaining": approvals_remaining,
                    "reason": self.reason,
                },
                now,
            )
            conn.execute(
                """
                INSERT INTO idempotency_keys(
                    scope, idempotency_key, request_digest,
                    response_json, resource_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self.idempotency_scope,
                    self.idempotency_key,
                    request_digest,
                    _canonical_json(response),
                    self.approval_id,
                    now_text,
                    now_text,
                ),
            )
            return response

        task = _task_from_row(task_row)
        old_rev = task_row["rev"]
        transitioned = False
        command_kind: str | None = None
        command_phase: str | None = None
        if approval["kind"] == "CORRECTION":
            if self.choice == "CORRECT":
                TaskStateMachine.transition(task, TaskPhase.CORRECTING)
                transitioned = True
                command_kind = "CORRECT"
                command_phase = TaskPhase.CORRECTING.value
            elif self.choice == "REPLAN":
                TaskStateMachine.transition(task, TaskPhase.WAITING_DECISION)
                transitioned = True
                command_kind = "REQUEST_REPLAN"
                command_phase = TaskPhase.WAITING_DECISION.value
            elif self.choice == "REQUEST_REVISION":
                transitioned = False
            elif self.choice == "CANCEL":
                TaskStateMachine.request_stop(task)
                transitioned = True
                command_kind = "CANCEL_RUN"
                command_phase = TaskPhase.STOPPING.value
            else:
                raise Unsupported("unsupported correction choice")
        elif approval["kind"] == "FINAL":
            if self.choice == "ACCEPT":
                TaskStateMachine.transition(task, TaskPhase.DONE)
                transitioned = True
            elif self.choice == "RETURN":
                TaskStateMachine.transition(task, TaskPhase.RUNNING)
                transitioned = True
                command_kind = "RETURN_FOR_REVISION"
                command_phase = TaskPhase.RUNNING.value
            else:
                raise Unsupported("unsupported final acceptance choice")
        else:
            raise Unsupported("unknown approval kind")

        if transitioned:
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

        if approval["kind"] == "FINAL" and self.choice == "ACCEPT":
            conn.execute(
                """
                UPDATE runs SET state = 'CLOSED', updated_at = ?
                WHERE run_id = ?
                """,
                (now_text, approval["run_id"]),
            )
            conn.execute(
                """
                UPDATE leases SET expires_at = ?, updated_at = ?
                WHERE task_id = ?
                """,
                (now_text, now_text, task.task_id),
            )
            write_outbox(
                conn,
                "run",
                approval["run_id"],
                "RunClosed",
                {
                    "runId": approval["run_id"],
                    "taskId": task.task_id,
                    "reason": "final acceptance",
                },
                now,
            )

        command_id: str | None = None
        if command_kind is not None:
            run = conn.execute(
                "SELECT * FROM runs WHERE run_id = ?",
                (approval["run_id"],),
            ).fetchone()
            if run is None:
                raise Conflict("RUN_NOT_FOUND", "approval run is missing")
            bound_facts = json.loads(approval["bound_facts_json"])
            capability_ref = bound_facts.get("capabilityRef")
            command_id = ids.new_id("cmd")
            # A3 REPLAN queues a P4-style control command: the node
            # acknowledges it and releases its lease, then a P3 goal
            # revision creates the next run. It must stay unbound from
            # the approval so it is never A4-consumed. A3 CANCEL_RUN
            # remains approval-bound and A4-consumed like CORRECT.
            command_is_control = command_kind == "REQUEST_REPLAN"
            command_approval_id = None if command_is_control else self.approval_id
            if command_is_control:
                payload_digest = _digest(
                    {
                        "taskId": task.task_id,
                        "runId": approval["run_id"],
                        "epoch": run["epoch"],
                        "kind": command_kind,
                        "reason": self.reason,
                        "approvalId": self.approval_id,
                        "choice": self.choice,
                        "boundDigest": approval["bound_digest"],
                    }
                )
            else:
                payload_digest = _digest(
                    {
                        "approvalId": self.approval_id,
                        "choice": self.choice,
                        "boundDigest": approval["bound_digest"],
                    }
                )
            conn.execute(
                """
                INSERT INTO commands(
                    command_id, task_id, run_id, epoch, kind, expected_phase,
                    target_node_id, capability_ref, payload_digest, approval_id,
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)
                """,
                (
                    command_id,
                    task.task_id,
                    approval["run_id"],
                    run["epoch"],
                    command_kind,
                    command_phase,
                    run["node_id"],
                    capability_ref if isinstance(capability_ref, str) else None,
                    payload_digest,
                    command_approval_id,
                    now_text,
                    now_text,
                ),
            )
            command_event = {
                "commandId": command_id,
                "taskId": task.task_id,
                "kind": command_kind,
                "targetNodeId": run["node_id"],
            }
            if command_is_control:
                command_event.update(
                    {
                        "runId": approval["run_id"],
                        "epoch": run["epoch"],
                        "reason": self.reason,
                    }
                )
            write_outbox(
                conn,
                "command",
                command_id,
                "CommandQueued",
                command_event,
                now,
            )

        if not has_decision_table:
            raise Conflict(
                "APPROVAL_DECISION_STORAGE_MISSING",
                "approval decision storage is not initialized",
            )
        conn.execute(
            """
            INSERT INTO approval_decisions(
                decision_id, approval_id, task_id, decision_seq,
                actor, choice, reason, annotations_json, task_rev,
                approval_rev, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                decision_id,
                self.approval_id,
                task_row["task_id"],
                decision_seq,
                self.actor,
                self.choice,
                self.reason,
                self.annotations_json,
                task_row["rev"],
                approval["approval_rev"],
                now_text,
            ),
        )
        decision_count = existing_decision_count + 1
        cursor = conn.execute(
            """
            UPDATE approvals
            SET state = 'DECIDED', approval_rev = approval_rev + 1,
                actor = ?, choice = ?, updated_at = ?
            WHERE approval_id = ? AND state = 'PENDING' AND approval_rev = ?
            """,
            (
                self.actor,
                self.choice,
                now_text,
                self.approval_id,
                approval["approval_rev"],
            ),
        )
        if cursor.rowcount != 1:
            raise Conflict("REV_CONFLICT", "approval revision changed")

        response = {
            "decisionId": decision_id,
            "approvalId": self.approval_id,
            "taskId": task.task_id,
            "choice": self.choice,
            "taskRev": str(task.rev),
            "taskPhase": task.phase.value,
            "approvalRev": str(approval["approval_rev"] + 1),
            "approvalState": "DECIDED",
            "requiredApprovals": required_approvals,
            "decisionCount": decision_count,
            "approvalsRemaining": 0,
        }
        if command_id is not None:
            response["commandId"] = command_id
        write_outbox(
            conn,
            "approval",
            self.approval_id,
            "ApprovalDecided",
            {
                "decisionId": decision_id,
                "approvalId": self.approval_id,
                "taskId": task.task_id,
                "choice": self.choice,
                "actor": self.actor,
                "reason": self.reason,
                "taskRev": task.rev,
                "commandId": command_id,
                "requiredApprovals": required_approvals,
                "decisionCount": decision_count,
                "approvalsRemaining": 0,
            },
            now,
        )
        conn.execute(
            """
            INSERT INTO idempotency_keys(
                scope, idempotency_key, request_digest, response_json,
                resource_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                self.idempotency_scope,
                self.idempotency_key,
                request_digest,
                _canonical_json(response),
                self.approval_id,
                now_text,
                now_text,
            ),
        )
        return response


def prepare_decide_approval(
    *,
    approval_id: str,
    choice: str,
    expected_task_rev: int,
    expected_approval_rev: int,
    bound_digest: str,
    actor: str | None,
    reason: str | None,
    annotations: Any,
    idempotency_key: str,
) -> DecideApproval:
    for name, value in {
        "approvalId": approval_id,
        "choice": choice,
        "boundDigest": bound_digest,
        "actor": actor,
        "Idempotency-Key": idempotency_key,
    }.items():
        if not isinstance(value, str) or not value:
            raise ValidationError(f"{name} is required")
    try:
        reason = normalize_approval_reason(reason, strict=True)
    except InvalidApprovalReason as error:
        raise ServiceError(
            "VALIDATION_ERROR",
            str(error),
            status=422,
        ) from error
    try:
        normalized_annotations = normalize_approval_annotations(
            annotations
        )
    except InvalidApprovalAnnotation as error:
        raise ServiceError(
            "VALIDATION_ERROR",
            str(error),
            status=422,
        ) from error

    annotations_json = canonical_annotation_json(normalized_annotations)
    return DecideApproval(
        approval_id=approval_id,
        choice=choice,
        expected_task_rev=expected_task_rev,
        expected_approval_rev=expected_approval_rev,
        bound_digest=bound_digest,
        actor=actor,
        reason=reason,
        idempotency_key=idempotency_key,
        normalized_annotations=normalized_annotations,
        annotations_json=annotations_json,
    )
