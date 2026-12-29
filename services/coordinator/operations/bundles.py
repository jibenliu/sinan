"""Register E2 evidence and open the matching FINAL approval atomically."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from node.core.domain.requirement_plan import requirements_met
from node.core.domain.model import TaskPhase, TaskStateError, TaskStateMachine

from ..approval_policy import _task_maker_checker, _task_required_approvals
from ..evidence_content import bundle_content_object, record_bundle_contents
from ..queries.lookups import _expected_run_plan_ref
from ..service.rules import ACCEPTANCE_APPROVAL_TTL_SECONDS
from ..service.types import (
    Conflict,
    Connection,
    IdGenerator,
    KeyReused,
    NotFound,
    ValidationError,
)
from ..service.values import _canonical_json, _digest, _iso, _task_from_row
from .outbox import OutboxWriter
from .preview import _validate_workspace_preview


@dataclass(frozen=True, kw_only=True, repr=False)
class SubmitBundle:
    run_id: str
    workspace_rev: str
    goal_version: str
    plan_ref: str
    bundle_ref: str
    assertion_results: list[dict[str, Any]]
    artifact_ref: str
    idempotency_key: str
    workspace_preview: dict[str, Any] | None
    request_digest: str
    idempotency_scope: str = "E2:submit_bundle"
    final_binding: dict[str, Any] | None = None
    acceptance_eligible: bool | None = None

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
            WHERE scope = ? AND idempotency_key = ?
            """,
            (self.idempotency_scope, self.idempotency_key),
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
        if task_row["phase"] not in {
            TaskPhase.RUNNING.value,
            TaskPhase.VERIFYING.value,
        }:
            raise Conflict(
                "INVALID_TASK_STATE",
                "bundle submission requires RUNNING or VERIFYING",
            )
        if (self.goal_version != run["goal_version"] or self.goal_version != task_row["goal_version"]
                or self.run_id != task_row["current_run_id"]):
            raise Conflict(
                "GOAL_VERSION_CONFLICT",
                "bundle goalVersion does not match the run",
            )
        expected_plan_ref = _expected_run_plan_ref(
            conn,
            task_row,
            run,
        )
        if (
            expected_plan_ref is not None
            and self.plan_ref != expected_plan_ref
        ):
            raise Conflict(
                "PLAN_REF_MISMATCH",
                "bundle planRef does not match the run plan",
            )
        goal_row = conn.execute(
            """
            SELECT acceptance_refs_json, required_checks_json, requirement_plan_json FROM goal_versions
            WHERE task_id = ? AND version = ?
            """,
            (task_row["task_id"], run["goal_version"]),
        ).fetchone()
        required_assertions = (
            set(json.loads(goal_row["acceptance_refs_json"]))
            if goal_row is not None
            else set()
        )
        pinned = json.loads(goal_row["required_checks_json"] or "{}") if goal_row else {}
        independent = {check for ref in required_assertions for check in pinned.get(ref, [])}
        required_assertions = (required_assertions - pinned.keys()) | independent
        provided_assertions = {
            result["assertionId"] for result in self.assertion_results
            if result["assertionId"] not in independent or result["source"] == "INDEPENDENT_VERIFIER"
        }
        missing_assertions = sorted(
            required_assertions - provided_assertions
        )

        plan = json.loads(goal_row["requirement_plan_json"] or "null") if goal_row else None
        if (plan and not requirements_met(plan, self.assertion_results)
                and "CODEUNIT-TESTS" not in missing_assertions
                and all(result["status"] == "PASS" for result in self.assertion_results
                        if result["assertionId"] == "CODEUNIT-TESTS")):
            missing_assertions.append("CODEUNIT-TESTS")

        event_rows = conn.execute(
            """
            SELECT event_id, call_id, effect FROM run_events
            WHERE run_id = ?
            ORDER BY received_at ASC, seq ASC
            """,
            (self.run_id,),
        ).fetchall()
        command_rows = conn.execute(
            """
            SELECT command_id FROM commands
            WHERE run_id = ? AND status = 'UNKNOWN'
            ORDER BY command_id ASC
            """,
            (self.run_id,),
        ).fetchall()
        resolved_calls = {
            row["call_id"]
            for row in event_rows
            if row["call_id"]
            and row["effect"] in {"NONE_CONFIRMED", "CHANGED"}
        }
        unresolved: list[str] = []
        seen_calls: set[str] = set()
        for row in event_rows:
            if row["effect"] != "UNKNOWN":
                continue
            call_id = row["call_id"]
            if call_id:
                if call_id in resolved_calls or call_id in seen_calls:
                    continue
                unresolved.append(f"call:{call_id}")
                seen_calls.add(call_id)
            else:
                unresolved.append(f"event:{row['event_id']}")
        unresolved.extend(
            f"command:{row['command_id']}" for row in command_rows
        )
        eligible = (
            all(result["status"] == "PASS" for result in self.assertion_results)
            and not unresolved
            and not missing_assertions
            and self.acceptance_eligible is not False
        )
        bundle_id = ids.new_id("bundle")
        digest = _digest(
            {
                "runId": self.run_id,
                "workspaceRev": self.workspace_rev,
                "goalVersion": self.goal_version,
                "planRef": self.plan_ref,
                "bundleRef": self.bundle_ref,
                "assertionResults": self.assertion_results,
                "artifactRef": self.artifact_ref,
                "unresolvedEffects": unresolved,
                "missingAssertionIds": missing_assertions,
            }
        )
        conn.execute(
            """
            INSERT INTO evidence_bundles(
                bundle_id, run_id, task_id, workspace_rev, goal_version,
                plan_ref, bundle_ref, artifact_ref, assertion_results_json,
                unresolved_effects_json, missing_assertions_json,
                acceptance_eligible, digest, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                bundle_id,
                self.run_id,
                task_row["task_id"],
                self.workspace_rev,
                self.goal_version,
                self.plan_ref,
                self.bundle_ref,
                self.artifact_ref,
                _canonical_json(self.assertion_results),
                _canonical_json(unresolved),
                _canonical_json(missing_assertions),
                1 if eligible else 0,
                digest,
                now_text,
            ),
        )
        # Store the immutable, content-addressed artifacts alongside the
        # bundle row in the same transaction. Q10 keeps its bounded
        # projection; Q13 reads these artifacts through content references.
        record_bundle_contents(
            conn,
            bundle_id=bundle_id,
            task_id=task_row["task_id"],
            assertion_results=self.assertion_results,
            bundle_content=bundle_content_object(
                bundle_id=bundle_id,
                task_id=task_row["task_id"],
                run_id=self.run_id,
                goal_version=self.goal_version,
                plan_ref=self.plan_ref,
                workspace_rev=self.workspace_rev,
                bundle_ref=self.bundle_ref,
                artifact_ref=self.artifact_ref,
                acceptance_eligible=eligible,
                digest=digest,
                created_at=now_text,
                assertion_results=self.assertion_results,
                unresolved_effects=unresolved,
                missing_assertion_ids=missing_assertions,
            ),
            now_text=now_text,
        )
        task = _task_from_row(task_row)
        old_rev = task.rev
        transitioned = False
        try:
            if task.phase is TaskPhase.RUNNING:
                TaskStateMachine.transition(task, TaskPhase.VERIFYING)
                transitioned = True
            if eligible and task.phase is TaskPhase.VERIFYING:
                TaskStateMachine.transition(task, TaskPhase.AWAITING_ACCEPTANCE)
                transitioned = True
        except TaskStateError as error:
            raise Conflict("INVALID_TASK_STATE", str(error)) from error
        if transitioned:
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
        approval_id: str | None = None
        if eligible and task.phase is TaskPhase.AWAITING_ACCEPTANCE:
            verifier_version = self.assertion_results[0]["verifierVersion"]
            approval_expires = now + timedelta(
                seconds=ACCEPTANCE_APPROVAL_TTL_SECONDS
            )
            approval_expires_text = _iso(approval_expires)
            bound_facts = {
                "taskId": task.task_id,
                "runId": self.run_id,
                "artifactRef": self.artifact_ref,
                "bundleId": bundle_id,
                "workspaceRev": self.workspace_rev,
                "goalVersion": self.goal_version,
                "verifierVersion": verifier_version,
                "expiresAt": approval_expires_text,
            }
            if self.final_binding is not None:
                bound_facts.update(self.final_binding)
            if self.workspace_preview is not None:
                # Verbatim deep copy: FINAL boundFacts.preview equals the
                # validated E2 workspacePreview exactly (and is covered
                # by boundDigest).
                bound_facts["preview"] = json.loads(
                    _canonical_json(self.workspace_preview)
                )
            approval_id = ids.new_id("approval")
            choices = ["ACCEPT", "RETURN"]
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
                ) VALUES (?, ?, ?, 'FINAL', ?, ?, 1, 'PENDING', ?, ?, ?, ?, NULL, NULL, ?, ?, ?)
                """,
                (
                    approval_id,
                    task.task_id,
                    self.run_id,
                    bundle_id,
                    task.rev,
                    _digest(bound_facts),
                    _canonical_json(bound_facts),
                    _canonical_json(choices),
                    approval_expires_text,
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
                    "kind": "FINAL",
                    "bundleId": bundle_id,
                    "expiresAt": approval_expires_text,
                    "requiredApprovals": approval_required,
                },
                now,
            )
        response = {
            "bundleId": bundle_id,
            "acceptanceEligible": eligible,
            "unresolvedEffects": unresolved,
            "missingAssertionIds": missing_assertions,
        }
        if approval_id is not None:
            response["approvalId"] = approval_id
        write_outbox(
            conn,
            "bundle",
            bundle_id,
            "BundleSubmitted",
            {
                "taskId": task_row["task_id"],
                "bundleId": bundle_id,
                "runId": self.run_id,
                "acceptanceEligible": eligible,
                "unresolvedEffects": unresolved,
                "missingAssertionIds": missing_assertions,
                "approvalId": approval_id,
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
                self.request_digest,
                _canonical_json(response),
                bundle_id,
                now_text,
                now_text,
            ),
        )
        return response


def prepare_submit_bundle(
    *,
    run_id: str,
    workspace_rev: str,
    goal_version: str,
    plan_ref: str,
    bundle_ref: str,
    assertion_results: list[dict[str, Any]],
    artifact_ref: str,
    idempotency_key: str,
    workspace_preview: dict[str, Any] | None,
) -> SubmitBundle:
    for name, value in {
        "runId": run_id,
        "workspaceRev": workspace_rev,
        "goalVersion": goal_version,
        "planRef": plan_ref,
        "bundleRef": bundle_ref,
        "artifactRef": artifact_ref,
        "Idempotency-Key": idempotency_key,
    }.items():
        if not isinstance(value, str) or not value:
            raise ValidationError(f"{name} is required")
    if not isinstance(assertion_results, list) or not assertion_results:
        raise ValidationError("assertionResults must be a non-empty array")
    required_assertion_fields = {
        "assertionId",
        "inputsDigest",
        "expected",
        "actual",
        "status",
        "source",
        "evidenceRef",
        "verifierVersion",
    }
    seen_ids = set()
    for result in assertion_results:
        if not isinstance(result, dict):
            raise ValidationError("each assertion result must be an object")
        missing = required_assertion_fields - set(result)
        if missing:
            raise ValidationError(
                "assertion missing: " + ", ".join(sorted(missing))
            )
        if result["status"] not in {"PASS", "FAIL", "UNKNOWN"}:
            raise ValidationError("assertion status must be PASS, FAIL or UNKNOWN")
        if result["source"] not in {
            "CLIENT_SELF_REPORT",
            "WORKSPACE_OBSERVATION",
            "INDEPENDENT_VERIFIER",
        }:
            raise ValidationError("assertion source is invalid")
        for key in ("assertionId", "inputsDigest", "evidenceRef", "verifierVersion"):
            if not isinstance(result[key], str) or not result[key]:
                raise ValidationError(f"{key} must be a non-empty string")

        if result["assertionId"] in seen_ids:
            raise ValidationError("assertionId must be unique within a bundle")
        seen_ids.add(result["assertionId"])

    if workspace_preview is not None:
        _validate_workspace_preview(
            workspace_preview,
            expected_workspace_rev=workspace_rev,
            require_digest=True,
            label="workspacePreview",
        )

    idempotency_payload = {
        "runId": run_id,
        "workspaceRev": workspace_rev,
        "goalVersion": goal_version,
        "planRef": plan_ref,
        "bundleRef": bundle_ref,
        "assertionResults": assertion_results,
        "artifactRef": artifact_ref,
    }
    if workspace_preview is not None:
        idempotency_payload["workspacePreview"] = workspace_preview
    request_digest = _digest(idempotency_payload)
    return SubmitBundle(
        run_id=run_id,
        workspace_rev=workspace_rev,
        goal_version=goal_version,
        plan_ref=plan_ref,
        bundle_ref=bundle_ref,
        assertion_results=assertion_results,
        artifact_ref=artifact_ref,
        idempotency_key=idempotency_key,
        workspace_preview=workspace_preview,
        request_digest=request_digest,
    )
