"""Node dependencies, heartbeat, command dispatch and coordinator receipts."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from node.core.application.context import ContextPolicy
from node.exploration import ProjectExplorer
from node.core.application.guard import ExecutionGuard
from node.core.application.preview import (
    WorkspacePreviewResult,
    build_workspace_preview,
)
from node.core.application.verifier import AssertionSpec, DeterministicVerifier
from node.core.ports.coordinator import CoordinatorPort
from node.core.ports.harness import HarnessPort, HarnessResult
from node.core.ports.workspace import (
    TAKEOVER_BUNDLE_MAX_BYTES,
    TAKEOVER_BUNDLE_MAX_FILES,
    TAKEOVER_BUNDLE_MAX_UNCOMPRESSED_BYTES,
    WorkspacePort,
)
from node.storage.sqlite.store import LocalNodeStore

from .acceptance import REVERIFY, REWORK, handle_reverification, record_ready_write
from .approval_commands import handle_approval_command
from .approval_requests import refresh_approval_binding, request_approval
from .rework import handle_rework
from .command_policy import (
    APPROVAL_CANCEL_IDLE_APPLIED_REASON,
    CONTROL_COMMAND_KINDS,
    EXPORT_WORKSPACE_KIND,
    NATIVE_CANCEL_APPLIED_REASON,
    NATIVE_CANCEL_REQUESTED_KEY,
    NATIVE_CANCEL_UNSUPPORTED_REASON,
    NATIVE_STEER_UNSUPPORTED_REASON,
    REPLAN_APPLIED_REASON,
    RETRY_OUTPUT_APPLY_KIND,
    STEER_CLOCK_TOLERANCE_SECONDS,
    STEER_INVALID_INSTRUCTION_REASON,
    STEER_NOT_DELIVERED_REASON,
    STEER_RUN_KIND,
    STEER_STATE_KEY_PREFIX,
    _iso,
    parse_steer_timestamp,
    steer_command_payload,
    steer_created_at_from_command,
    steer_created_at_is_stale,
    steer_instruction_from_command,
    steer_state_key,
)
from .context_audit import (
    _validate_context_manifest_audit_response,
    context_manifest_idempotency_key,
)
from .control_commands import (
    cancel_is_approval_bound,
    handle_control_command,
    handle_steer_run,
)
from .evidence_submission import submit_bundle, verify_and_submit_bundle
from .start_run import handle_start_run
from .workspace_takeover import handle_export_workspace


TAKEOVER_BUNDLE_MAX_BYTES_ENV = (
    "AC_TAKEOVER_BUNDLE_MAX_BYTES",
    "AC_TAKEOVER_MAX_BUNDLE_BYTES",
    "AC_WORKSPACE_BUNDLE_MAX_BYTES",
)
TAKEOVER_BUNDLE_MAX_FILES_ENV = ("AC_TAKEOVER_BUNDLE_MAX_FILES",)
TAKEOVER_BUNDLE_MAX_UNCOMPRESSED_BYTES_ENV = (
    "AC_TAKEOVER_BUNDLE_MAX_UNCOMPRESSED_BYTES",
)


def _is_stale_lease_error(error: Exception) -> bool:
    """Detect coordinator lease-renewal conflicts (deleted/superseded lease)."""

    return (
        getattr(error, "code", None) == "LEASE_INVALID"
        or getattr(error, "status", None) == 409
    )


def _resolve_positive_config(
    value: Any,
    *,
    env_names: tuple[str, ...],
    default: int,
    label: str,
) -> int:
    if value is not None:
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{label} must be a positive integer")
        return value
    for name in env_names:
        raw = os.environ.get(name)
        if raw is None or not raw.strip():
            continue
        try:
            parsed = int(raw.strip())
        except ValueError as error:
            raise ValueError(f"{name} must be a positive integer") from error
        if parsed < 1:
            raise ValueError(f"{name} must be a positive integer")
        return parsed
    return default


class NodeRuntime:
    """Phase-1 node receive, claim, workspace and execution loop.

    The runtime persists pulled commands before advancing its local cursor,
    renews its active lease, prepares an isolated workspace, consumes
    approval-bound commands, invokes the harness port, and sends normalized
    D4 receipts. Heartbeats optionally self-register the node's project,
    harness and capability so it appears in the P1 project directory before a
    task exists. P4 control commands (REQUEST_STOP/CANCEL_RUN/REQUEST_REPLAN)
    are claimed and answered directly with D4 receipts without an approval
    binding or A4 consumption.

    Managed write turns (START_RUN/CORRECT/RETURN_FOR_REVISION with a
    harness) assemble a deterministic P0-P3 ContextManifest and bounded
    prompt, then run inside an ExecutionGuard host-permission boundary with
    pre/post integrity checks. A blocked P0 budget, unsupported guard mode or
    detected protected-path change produces a ``REJECTED`` D4 receipt and
    never ``APPLIED``. Without a harness the runtime only claims START_RUN
    and deliberately does not invent a receipt.
    """

    def __init__(
        self,
        *,
        node_id: str,
        capability_ref: str,
        coordinator: CoordinatorPort,
        store: LocalNodeStore,
        device_version: str = "phase1-node",
        capabilities: list[dict[str, Any]] | None = None,
        workspace_manager: WorkspacePort | None = None,
        workspace_source: str | None = None,
        workspace_provider: Any | None = None,
        harness: HarnessPort | None = None,
        verifier: DeterministicVerifier | None = None,
        clock: Callable[[], datetime] | None = None,
        project_id: str | None = None,
        harness_name: str | None = None,
        plan_ref: str = "S1",
        assertion_specs: list[AssertionSpec] | None = None,
        project_explorer: ProjectExplorer | None = None,
        context_policy: ContextPolicy | None = None,
        execution_guard: ExecutionGuard | None = None,
        takeover_bundle_max_bytes: int | None = None,
        takeover_bundle_max_files: int | None = None,
        takeover_bundle_max_uncompressed_bytes: int | None = None,
    ) -> None:
        self.node_id = node_id
        self.capability_ref = capability_ref
        self.coordinator = coordinator
        self.store = store
        self.device_version = device_version
        self.capabilities = capabilities or []
        self.project_explorer = project_explorer
        self._acceptance_facts = None
        if project_explorer:
            summary = project_explorer.summary()
            if summary["projectId"] != project_id:
                raise ValueError("explorer must belong to the node project")
            self.capabilities = [*self.capabilities, {"type": "acceptanceV1", **summary}]
        self.workspace_manager = workspace_manager
        self.workspace_source = workspace_source
        self.workspace_provider = workspace_provider
        self.harness = harness
        self.project_id = project_id or None
        self.harness_name = harness_name or None
        self.plan_ref = plan_ref or "S1"
        self.assertion_specs = list(assertion_specs or [])
        self.context_policy = context_policy or ContextPolicy()
        self.execution_guard = (
            execution_guard
            if execution_guard is not None
            else (
                ExecutionGuard(workspace_manager)
                if workspace_manager is not None
                else None
            )
        )
        self.verifier = verifier or (
            DeterministicVerifier(workspace_manager)
            if workspace_manager is not None
            else None
        )
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.takeover_bundle_max_bytes = _resolve_positive_config(
            takeover_bundle_max_bytes,
            env_names=TAKEOVER_BUNDLE_MAX_BYTES_ENV,
            default=TAKEOVER_BUNDLE_MAX_BYTES,
            label="takeover_bundle_max_bytes",
        )
        self.takeover_bundle_max_files = _resolve_positive_config(
            takeover_bundle_max_files,
            env_names=TAKEOVER_BUNDLE_MAX_FILES_ENV,
            default=TAKEOVER_BUNDLE_MAX_FILES,
            label="takeover_bundle_max_files",
        )
        self.takeover_bundle_max_uncompressed_bytes = _resolve_positive_config(
            takeover_bundle_max_uncompressed_bytes,
            env_names=TAKEOVER_BUNDLE_MAX_UNCOMPRESSED_BYTES_ENV,
            default=TAKEOVER_BUNDLE_MAX_UNCOMPRESSED_BYTES,
            label="takeover_bundle_max_uncompressed_bytes",
        )

    def heartbeat(self) -> dict[str, Any]:
        current_lease = self.store.get_current_lease()
        try:
            heartbeat = self.coordinator.heartbeat(
                self.node_id,
                device_version=self.device_version,
                capabilities=self.capabilities,
                current_lease=current_lease,
                last_cursor=self.store.get_last_cursor(),
                project_id=self.project_id,
                harness=self.harness_name,
                capability_ref=self.capability_ref,
                **({"acceptance_facts": self._acceptance_facts} if self._acceptance_facts else {}),
            )
        except Exception as error:
            if not current_lease or not _is_stale_lease_error(error):
                raise
            # Takeover deletes the prior run's lease coordinator-side. A
            # heartbeat that still presents that local lease gets 409
            # LEASE_INVALID; clear the stale local copy and retry without it
            # so the queued takeover START_RUN can be claimed in this tick.
            if not self.store.set_current_lease_if_matches(current_lease, {}):
                raise
            self._record(
                "TakeoverLeaseCleared",
                {
                    "taskId": current_lease.get("taskId"),
                    "fromRunId": current_lease.get("runId"),
                    "previousRunId": current_lease.get("runId"),
                    "previousEpoch": current_lease.get("epoch"),
                    "reason": (
                        "coordinator rejected stale local lease during "
                        "heartbeat renewal (takeover or superseded run)"
                    ),
                    "error": str(error),
                },
                _iso(self.clock()),
            )
            heartbeat = self.coordinator.heartbeat(
                self.node_id,
                device_version=self.device_version,
                capabilities=self.capabilities,
                current_lease={},
                last_cursor=self.store.get_last_cursor(),
                project_id=self.project_id,
                harness=self.harness_name,
                capability_ref=self.capability_ref,
                **({"acceptance_facts": self._acceptance_facts} if self._acceptance_facts else {}),
            )
        renewal = heartbeat.get("leaseRenewal", {})
        if isinstance(renewal, dict) and renewal.get("renewed"):
            self.store.set_current_lease_if_matches(current_lease, renewal)
        self._acceptance_facts = None
        request = heartbeat.get("explorationRequest")
        if self.project_explorer and request:
            try:
                self._acceptance_facts = self.project_explorer.explore(request)
            except ValueError:
                # Untrusted or stale intents cannot interrupt lease renewal.
                pass
        return heartbeat

    def tick(self, *, wait_seconds: int = 0) -> dict[str, Any]:
        now = self.clock()
        now_text = _iso(now)
        last_cursor = self.store.get_last_cursor()
        self.heartbeat()
        page = self.coordinator.pull_commands(
            self.node_id,
            after_cursor=last_cursor,
            wait_seconds=wait_seconds,
        )
        inserted = self.store.persist_command_page(page, now=now_text)

        claimed: list[str] = []
        executed: list[str] = []
        pending = self.store.pending_commands()
        recovery = self.store.claimed_reverifications()
        if recovery:
            # Stop commands continue to preempt any resumed dispatch.
            pending = (
                [item for item in pending if item["kind"] in CONTROL_COMMAND_KINDS]
                + recovery
                + [item for item in pending if item["kind"] not in CONTROL_COMMAND_KINDS]
            )
        for command in pending:
            try:
                result = self._process_command(command, now_text)
            except Exception as error:
                self._record(
                    "CommandProcessingFailed",
                    {
                        "commandId": command["commandId"],
                        "error": str(error),
                    },
                    now_text,
                )
                break
            if result is None:
                continue
            if result.get("claimed"):
                claimed.append(result["claimed"])
            if result.get("executed"):
                executed.append(result["executed"])
            break

        return {
            "pulled": len(page.get("commands", [])),
            "inserted": inserted,
            "claimed": claimed,
            "executed": executed,
            "pending": len(self.store.pending_commands()),
            "nextCursor": self.store.get_last_cursor(),
            "lease": self.store.get_current_lease(),
        }

    def request_approval(
        self,
        *,
        expected_task_rev: int,
        goal_version: str,
        plan_ref: str,
        decision_ref: str,
        original_action_digest: str,
        replacement_plan_digest: str,
        expires_at: str,
        idempotency_key: str,
        choices: list[str] | None = None,
        kind: str = "CORRECTION",
    ) -> dict[str, Any]:
        return request_approval(
            self,
            expected_task_rev=expected_task_rev,
            goal_version=goal_version,
            plan_ref=plan_ref,
            decision_ref=decision_ref,
            original_action_digest=original_action_digest,
            replacement_plan_digest=replacement_plan_digest,
            expires_at=expires_at,
            idempotency_key=idempotency_key,
            choices=choices,
            kind=kind,
        )

    def refresh_approval_binding(self, approval_id: str) -> dict[str, Any]:
        return refresh_approval_binding(self, approval_id)

    def _build_approval_preview(
        self,
        *,
        task_id: str,
        run_id: str,
        workspace: Any,
        now_text: str,
    ) -> WorkspacePreviewResult | None:
        goal = None
        try:
            task = self.coordinator.get_task(task_id)
            if isinstance(task, Mapping):
                goal = task.get("goal")
        except Exception:
            goal = None
        return self._build_workspace_preview(
            task_id=task_id,
            run_id=run_id,
            workspace=workspace,
            goal=goal,
            now_text=now_text,
        )

    def _build_workspace_preview(
        self,
        *,
        task_id: str,
        run_id: str,
        workspace: Any,
        goal: Any,
        now_text: str,
    ) -> WorkspacePreviewResult | None:
        if self.workspace_manager is None:
            return None
        try:
            return build_workspace_preview(
                workspace=workspace,
                workspace_manager=self.workspace_manager,
                goal=goal if isinstance(goal, Mapping) else None,
                generated_at=now_text,
            )
        except Exception as error:
            self._record(
                "WorkspacePreviewFailed",
                {
                    "taskId": task_id,
                    "runId": run_id,
                    "error": str(error),
                },
                now_text,
            )
            return None

    def submit_bundle(
        self,
        *,
        plan_ref: str,
        bundle_ref: str,
        assertion_results: list[dict[str, Any]],
        artifact_ref: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        return submit_bundle(
            self,
            plan_ref=plan_ref,
            bundle_ref=bundle_ref,
            assertion_results=assertion_results,
            artifact_ref=artifact_ref,
            idempotency_key=idempotency_key,
        )

    def verify_and_submit_bundle(
        self,
        *,
        assertions: list[AssertionSpec] | list[dict[str, Any]],
        plan_ref: str,
        bundle_ref: str,
        artifact_ref: str,
        idempotency_key: str,
        counterfactual_mutation: Callable[[Any], None] | None = None,
        goal_materials: list[str] | None = None,
    ) -> dict[str, Any]:
        return verify_and_submit_bundle(
            self,
            assertions=assertions,
            plan_ref=plan_ref,
            bundle_ref=bundle_ref,
            artifact_ref=artifact_ref,
            idempotency_key=idempotency_key,
            counterfactual_mutation=counterfactual_mutation,
            goal_materials=goal_materials,
        )

    def _process_command(
        self,
        command: dict[str, Any],
        now_text: str,
    ) -> dict[str, Any] | None:
        kind = command.get("kind")
        if kind == "START_RUN":
            lease = self.store.get_current_lease()
            if lease:
                payload = command.get("payload")
                if not isinstance(payload, Mapping):
                    payload = {}
                takeover_from = payload.get("takeoverFromRunId")
                if takeover_from is None:
                    return None
                # A takeover START_RUN supersedes the prior run. The
                # coordinator already deleted that run's lease; clear the
                # matching local lease so this tick can claim the new run.
                # Never drop a local lease that belongs to a different run.
                if lease.get("runId") != takeover_from:
                    return None
                self.store.set_current_lease({})
                self._record(
                    "TakeoverLeaseCleared",
                    {
                        "commandId": command.get("commandId"),
                        "fromRunId": takeover_from,
                        "previousRunId": lease.get("runId"),
                        "previousEpoch": lease.get("epoch"),
                    },
                    now_text,
                )
            return handle_start_run(self, command, now_text)
        if kind == REWORK:
            return handle_rework(self, command, now_text)
        if kind == REVERIFY:
            return handle_reverification(self, command, now_text)
        if kind == EXPORT_WORKSPACE_KIND:
            return handle_export_workspace(self, command, now_text)
        if kind == RETRY_OUTPUT_APPLY_KIND:
            handler = getattr(self, "output_retry_handler", None)
            if callable(handler):
                return handler(command, now_text)
            return None
        if kind == STEER_RUN_KIND:
            return handle_steer_run(self, command, now_text)
        if kind in CONTROL_COMMAND_KINDS:
            # CANCEL_RUN also exists as an A3 approval-bound command (choice
            # CANCEL) that must still go through A4 consumption. D2 command
            # payloads do not carry approval_id, so use the local A1/A2
            # binding to distinguish the two cases.
            if kind == "CANCEL_RUN" and cancel_is_approval_bound(
                self,
                command,
                now_text,
            ):
                return handle_approval_command(self, command, now_text)
            return handle_control_command(self, command, now_text)
        return handle_approval_command(self, command, now_text)

    def _claim(
        self,
        command: dict[str, Any],
        now_text: str,
        *,
        event_type: str,
        update_lease: bool = True,
        expected_epoch: int | None = None,
    ) -> dict[str, Any] | None:
        try:
            claim = self.coordinator.claim_command(
                command["commandId"],
                node_id=self.node_id,
                capability_ref=self.capability_ref,
                expected_epoch=expected_epoch,
            )
        except Exception as error:
            self._record(
                "CommandClaimFailed",
                {
                    "commandId": command["commandId"],
                    "error": str(error),
                },
                now_text,
            )
            return None
        if not self.store.mark_claimed(
            command["commandId"],
            claim,
            now=now_text,
        ):
            return None
        lease = claim.get("lease")
        if update_lease and isinstance(lease, dict):
            self.store.set_current_lease(lease)
        self._record(
            event_type,
            {
                "commandId": command["commandId"],
                "taskId": claim.get("taskId"),
                "runId": claim.get("runId"),
                "epoch": claim.get("epoch"),
            },
            now_text,
        )
        return claim

    def _submit_receipt(
        self,
        command: dict[str, Any],
        claim: dict[str, Any],
        result: HarnessResult,
        now_text: str,
        *,
        confirmed: dict | None = None,
    ) -> dict[str, Any]:
        if result.status not in {"APPLIED", "REJECTED", "UNKNOWN"}:
            raise ValueError("harness status must be APPLIED, REJECTED or UNKNOWN")
        receipt = confirmed or self.coordinator.submit_receipt(
            command["commandId"],
            run_id=claim["runId"],
            epoch=int(claim["epoch"]),
            receipt_seq=f"{command['commandId']}:1",
            status=result.status,
            native_ref=result.native_ref,
            observed_at=result.observed_at,
            reason=result.reason,
        )
        # A rework claim remains recoverable until the local registration
        # marker has been recorded, even if the coordinator already has D4.
        rework = command["kind"] == REWORK
        if rework and (
            receipt.get("commandId") != command["commandId"] or receipt.get("commandStatus") != result.status
        ):
            raise ValueError("coordinator did not confirm the rework receipt")
        if not rework:
            self.store.mark_receipt(command["commandId"], receipt, now=now_text)
        self._record(
            "CommandExecuted",
            {
                "commandId": command["commandId"],
                "status": result.status,
                "nativeRef": result.native_ref,
            },
            now_text,
        )
        self._record(
            "ReceiptSubmitted",
            {
                "commandId": command["commandId"],
                "status": result.status,
                "receipt": receipt,
            },
            now_text,
        )
        reported = self._report_command_event(command, claim, now_text)
        if reported and result.status == "APPLIED":
            record_ready_write(self, command, claim)
        if rework and (reported or result.status != "APPLIED"):
            self.store.mark_receipt(command["commandId"], receipt, now=now_text)
        return receipt

    def _report_command_event(
        self,
        command: dict[str, Any],
        claim: dict[str, Any],
        now_text: str,
    ) -> bool:
        try:
            task = self.coordinator.get_task(claim["taskId"])
            stream_id = f"node-{self.node_id}-{claim['runId']}"
            if command["kind"] == REWORK:
                # Use one stable event for a recovered receipt. No holes in
                # the main run stream if the submission was interrupted.
                stream_id += f"-{command['commandId']}"
                seq = 0
                event_key = f"{stream_id}:{seq}"
            else:
                seq = self.store.next_event_seq(stream_id)
                event_key = f"{self.node_id}:{claim['runId']}:{seq}"
            event = {
                "schemaVersion": "1",
                "eventId": event_key,
                "kind": "CommandExecuted",
                "taskId": claim["taskId"],
                "runId": claim["runId"],
                "epoch": str(claim["epoch"]),
                "goalVersion": task["goalVersion"],
                "streamId": stream_id,
                "seq": str(seq),
                "payloadRef": f"local:command:{command['commandId']}",
                "observedAt": now_text,
            }
            self.coordinator.ingest_events(
                claim["runId"],
                epoch=str(claim["epoch"]),
                stream_id=stream_id,
                events=[event],
                idempotency_key=f"node:{event_key}",
            )
            self._record(
                "EventReported",
                {
                    "commandId": command["commandId"],
                    "streamId": stream_id,
                    "seq": str(seq),
                },
                now_text,
            )
            return True
        except Exception as error:
            self._record(
                "EventReportFailed",
                {
                    "commandId": command["commandId"],
                    "error": str(error),
                },
                now_text,
            )
            return False

    def _record(
        self,
        event_type: str,
        payload: dict[str, Any],
        now_text: str,
    ) -> None:
        self.store.record_event(event_type, payload, now=now_text)
