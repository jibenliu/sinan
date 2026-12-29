"""Task reconciliation and acceptance side effects for the node runner."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from node.acceptance_mapping import parent_id, select_mapped_assertions
from node.adapters.sync.http import CoordinatorHttpError
from node.core.application.acceptance import MODE, register_write, resume_active
from node.output_export import export_accepted_outputs
from node.runner.acceptance import goal_material_refs
from node.runner.common import _iso, logger


class RunnerReconcileMixin:
    """Reconcile tasks and perform approval, verification and finalization work."""

    def _reconcile(self) -> list[str]:
        lease = self.store.get_current_lease()
        if not lease:
            return []
        task = self.coordinator.get_task(lease["taskId"])
        task_project = task.get("projectId") if isinstance(task, dict) else None
        if (
            getattr(self, "project_id", None)
            and isinstance(task_project, str)
            and task_project
            and task_project != self.project_id
        ):
            logger.error(
                "task %s belongs to project %s but this worker is bound to %s; "
                "releasing lease",
                lease["taskId"],
                task_project,
                self.project_id,
            )
            self.runtime._record(
                "TaskProjectMismatch",
                {
                    "taskId": lease["taskId"],
                    "runId": lease.get("runId"),
                    "expectedProjectId": self.project_id,
                    "actualProjectId": task_project,
                },
                _iso(self.clock()),
            )
            self.store.set_current_lease_if_matches(lease, {})
            return ["project-mismatch"]
        phase = task.get("phase")
        actions: list[str] = []
        if phase in {"DONE", "CANCELLED"}:
            if getattr(self, "workspace_provider", None) is not None:
                actions.extend(self._finalize_workspace(task, lease, phase))
            if phase == "DONE" and getattr(self, "output_dir", None) is not None:
                actions.extend(self._export_outputs(task, lease))
            self.store.set_current_lease_if_matches(lease, {})
            actions.append("lease-cleared")
            return actions
        if phase == "STOPPING":
            # P4 stop/cancel commands are answered by D4 receipts. A degraded
            # receipt leaves the task in STOPPING; the runner must not open
            # approvals, verify or otherwise drive a stopping task.
            return actions
        contract = task.get("acceptanceMode") == MODE
        if not contract and (
            task.get("acceptanceMode") or task.get("contractDigest") or lease.get("activationRef")
        ):
            logger.error("missing or unsupported acceptance mode for task %s", lease["taskId"])
            return actions
        if phase == "VERIFYING":
            if contract:
                active = task.get("activeAttempt") or {}
                if active.get("state") == "ACTIVE":
                    if active.get("activationRef") and active["activationRef"] != lease.get("activationRef"):
                        if self.store.set_current_lease_if_matches(lease, {}):
                            actions.append("lease-cleared")
                        return actions
                    try:
                        if resume_active(self.runtime, task, lease, active):
                            actions.append("verification-resumed")
                    except Exception:
                        logger.exception("verification dispatch recovery failed for %s", lease["runId"])
                    return actions
                if any(
                    item["claim"].get("runId") == lease["runId"]
                    and item["claim"]["lease"].get("activationRef") == lease.get("activationRef")
                    for item in self.store.claimed_reverifications()
                ):
                    return actions
            # Evidence submission that is not acceptance-eligible leaves the
            # task parked in VERIFYING with no pending approval to wait for.
            # Keeping the node's single local lease forever blocked every
            # queued START_RUN behind it (observed: an AC01-FAIL bundle on
            # task-c522... blocked task-c082...).  Release the local lease so
            # other queued tasks can proceed; the non-eligible task remains
            # VERIFYING and the operator can explicitly cancel/retry it.
            self.store.set_current_lease_if_matches(lease, {})
            actions.append("lease-cleared-verifying")
            logger.warning(
                "task %s is VERIFYING (evidence not accepted); released the "
                "local lease so queued tasks can proceed",
                lease["taskId"],
            )
            return actions
        approvals = task.get("approvals") or []
        run_approvals = [
            approval
            for approval in approvals
            if approval.get("runId") == lease.get("runId")
        ]
        if phase == "RUNNING":
            decided_correct = any(
                approval.get("kind") == "CORRECTION"
                and approval.get("state") == "DECIDED"
                and approval.get("choice") == "CORRECT"
                for approval in run_approvals
            )
            if decided_correct and contract:
                try:
                    if register_write(self.runtime, task, lease, run_approvals):
                        actions.append("verification-dispatched")
                except Exception:
                    logger.exception("acceptance registration failed for %s", lease["runId"])
            elif decided_correct:
                self._verify(task)
                actions.append("verified")
            elif not run_approvals:
                self._hold_and_open_approval(task)
                actions.append("approval-opened")
        elif phase == "HOLDING" and not run_approvals:
            self._open_approval(task, int(task["rev"]))
            actions.append("approval-opened")
        elif phase == "WAITING_DECISION":
            revision_action = self._handoff_revision_lease(
                lease,
                task,
                run_approvals,
            )
            if revision_action is not None:
                actions.append(revision_action)
        elif phase == "QUEUED":
            # Race safety: P3 may create the next run before the runner has
            # observed the A3 REQUEST_REVISION decision, and a takeover
            # supersedes the old run's lease without a new decision. The old
            # local lease would otherwise make the runtime skip the queued
            # START_RUN.
            if task.get("currentRunId") != lease.get("runId"):
                revision_approval = next(
                    (
                        approval
                        for approval in approvals
                        if approval.get("runId") == lease.get("runId")
                        and approval.get("kind") == "CORRECTION"
                        and approval.get("state") == "DECIDED"
                        and approval.get("choice") == "REQUEST_REVISION"
                    ),
                    None,
                )
                if revision_approval is not None:
                    reason = (
                        "stale local lease cleared while task is QUEUED for a "
                        "revised-goal run"
                    )
                else:
                    reason = (
                        "stale local lease cleared while task is QUEUED for a "
                        "new run (takeover or revision)"
                    )
                self._release_revision_lease(
                    lease,
                    task,
                    approval_id=(
                        str(revision_approval.get("approvalId") or "")
                        if revision_approval is not None
                        else None
                    ),
                    reason=reason,
                )
                actions.append("lease-cleared")
        return actions

    def _export_outputs(
        self,
        task: dict[str, Any],
        lease: dict[str, Any],
    ) -> list[str]:
        workspace = self.store.get_workspace(lease["runId"])
        if workspace is None:
            logger.warning(
                "accepted output export skipped for task %s: workspace missing",
                lease.get("taskId"),
            )
            return ["output-export-skipped"]
        try:
            summary = export_accepted_outputs(
                workspace_manager=self.workspace_manager,
                workspace=workspace,
                output_dir=self.output_dir,
                task=task,
                run_id=lease["runId"],
                session_index=self.output_session_index,
            )
        except Exception:
            logger.exception(
                "accepted output export failed for task %s",
                lease.get("taskId"),
            )
            return ["output-export-failed"]
        if summary.get("exported"):
            logger.info(
                "exported accepted output for task %s to %s",
                lease.get("taskId"),
                summary.get("directory"),
            )
            return ["output-exported"]
        logger.info(
            "accepted output export skipped for task %s: %s",
            lease.get("taskId"),
            summary.get("reasonCode"),
        )
        return ["output-export-skipped"]

    def _finalize_workspace(
        self,
        task: dict[str, Any],
        lease: dict[str, Any],
        phase: str,
    ) -> list[str]:
        assert self.workspace_provider is not None
        try:
            summary = self.workspace_provider.finalize_task(
                task=task,
                run_id=lease["runId"],
                phase=phase,
                now_text=_iso(self.clock()),
            )
        except Exception:
            logger.exception(
                "workspace finalization failed for task %s",
                lease.get("taskId"),
            )
            return ["workspace-finalize-failed"]
        state = summary.get("state")
        if state == "NO_SESSION":
            return []
        logger.info(
            "workspace finalized for task %s: state=%s session=%s branch=%s",
            lease.get("taskId"),
            state,
            summary.get("sessionId"),
            summary.get("branch"),
        )
        try:
            self._report_development_session(task, lease, summary)
        except Exception:
            # Reporting is advisory and must never change the task result.
            logger.exception(
                "development session report failed for task %s",
                lease.get("taskId"),
            )
        return [f"session-{str(state).lower()}"]

    def _report_development_session(
        self,
        task: dict[str, Any],
        lease: dict[str, Any],
        summary: dict[str, Any],
    ) -> None:
        """Best-effort coordinator report after a session finalizes.

        The node store remains authoritative for the worktree/branch; the
        coordinator only records shared metadata. Transport or validation
        failures are logged and ignored so the task outcome is unaffected.
        """
        session_id = summary.get("sessionId")
        branch = summary.get("branch")
        state = summary.get("state")
        task_id = task.get("taskId") or lease.get("taskId")
        run_id = lease.get("runId")
        if not all(
            isinstance(value, str) and value
            for value in (session_id, branch, state, task_id, run_id)
        ):
            return
        report = getattr(self.coordinator, "report_development_session", None)
        if not callable(report):
            return
        local_session: dict[str, Any] | None = None
        task_session: dict[str, Any] | None = None
        try:
            getter = getattr(self.store, "get_development_session", None)
            if callable(getter):
                local_session = getter(session_id)
            task_getter = getattr(self.store, "get_task_session", None)
            if callable(task_getter):
                task_session = task_getter(run_id)
        except Exception:
            logger.debug(
                "could not read local session summary for report",
                exc_info=True,
            )
        base_commit = summary.get("baseCommit")
        if base_commit is None and task_session is not None:
            base_commit = task_session.get("base_commit")
        if base_commit is None and local_session is not None:
            base_commit = local_session.get("base_commit")
        head_commit = summary.get("headCommit")
        if head_commit is None and local_session is not None:
            head_commit = local_session.get("head_commit")
        base_ref = (
            local_session.get("base_ref")
            if local_session is not None
            else None
        )
        try:
            report(
                self.node_id,
                session_id=session_id,
                task_id=task_id,
                run_id=run_id,
                branch=branch,
                state=state,
                base_ref=base_ref,
                base_commit=base_commit,
                head_commit=head_commit,
            )
        except CoordinatorHttpError as error:
            if error.status == 404:
                # Expected for old tasks whose session was never registered at
                # the coordinator (e.g. pre-migration-023 tasks).
                logger.warning(
                    "development session %s is not registered at the "
                    "coordinator; report for task %s skipped",
                    session_id,
                    task_id,
                )
            else:
                logger.exception(
                    "development session report failed for task %s session %s",
                    task_id,
                    session_id,
                )

    def _handoff_revision_lease(
        self,
        lease: dict[str, Any],
        task: dict[str, Any],
        run_approvals: list[dict[str, Any]],
    ) -> str | None:
        """Release the old lease when A3 REQUEST_REVISION awaits P3.

        A3 REQUEST_REVISION intentionally creates no command or draft, so the
        runner must hand the lease back locally and wait for P3 to create the
        next run. REPLAN is excluded (it has a queued control command to
        process), as are normal pending approvals and runs with queued
        commands.
        """

        revision_approvals = [
            approval
            for approval in run_approvals
            if approval.get("kind") == "CORRECTION"
            and approval.get("state") == "DECIDED"
            and approval.get("choice") == "REQUEST_REVISION"
        ]
        if not revision_approvals:
            return None
        if any(
            approval.get("state") == "PENDING"
            for approval in run_approvals
        ):
            return None
        if self.store.pending_commands():
            return None
        approval_id = str(
            revision_approvals[-1].get("approvalId") or ""
        )
        self._release_revision_lease(
            lease,
            task,
            approval_id=approval_id or None,
            reason="A3 REQUEST_REVISION decided; awaiting P3 goal revision",
        )
        return "lease-cleared"

    def _release_revision_lease(
        self,
        lease: dict[str, Any],
        task: dict[str, Any],
        *,
        approval_id: str | None,
        reason: str,
    ) -> None:
        self.store.set_current_lease({})
        task_id = task.get("taskId") or lease.get("taskId")
        now_text = _iso(self.clock())
        self.store.record_event(
            "RevisionLeaseReleased",
            {
                "taskId": task_id,
                "runId": lease.get("runId"),
                "epoch": lease.get("epoch"),
                "approvalId": approval_id,
                "reason": reason,
            },
            now=now_text,
        )
        logger.info(
            "released local lease for task %s (run %s): %s",
            task_id,
            lease.get("runId"),
            reason,
        )

    def _hold_and_open_approval(self, task: dict[str, Any]) -> None:
        task_id = task["taskId"]
        held = self.coordinator.hold_task(
            task_id,
            expected_task_rev=int(task["rev"]),
            reason="phase-1 policy hold before correction approval",
            idempotency_key=(
                f"runner:{self.node_id}:{task_id}:hold:{task['rev']}"
            ),
        )
        self._open_approval(task, int(held["rev"]))

    def _open_approval(self, task: dict[str, Any], task_rev: int) -> None:
        task_id = task["taskId"]
        expires = self.clock() + timedelta(
            seconds=self.approval_ttl_seconds
        )
        approval = self.runtime.request_approval(
            expected_task_rev=task_rev,
            goal_version=str(task["goalVersion"]),
            plan_ref=self.plan_ref,
            decision_ref=self.decision_ref,
            original_action_digest=self.original_action_digest,
            replacement_plan_digest=self.replacement_plan_digest,
            expires_at=_iso(expires),
            idempotency_key=(
                f"runner:{self.node_id}:{task_id}:approval:{task_rev}"
            ),
        )
        logger.info(
            "opened correction approval %s for %s",
            approval["approvalId"],
            task_id,
        )

    def _verify(self, task: dict[str, Any]) -> None:
        goal = task.get("goal") or {}
        required = set(goal.get("acceptanceRefs") or [])
        goal_materials = goal_material_refs(goal)
        if any(parent_id(spec) for spec in self.assertion_specs):
            specs = select_mapped_assertions(self.assertion_specs, goal.get("acceptanceRefs") or [])
        else:
            specs = [
                spec for spec in self.assertion_specs
                if not required or spec.assertion_id.split("-", 1)[0] in required
            ]
        if not specs:
            logger.warning(
                "no assertion specs match task %s acceptance refs %s",
                task["taskId"],
                sorted(required),
            )
            return
        result = self.runtime.verify_and_submit_bundle(
            assertions=specs,
            plan_ref=self.plan_ref,
            bundle_ref="B1",
            artifact_ref=f"artifact:{task['taskId']}",
            idempotency_key=(
                f"runner:{self.node_id}:{task['taskId']}:bundle:"
                f"{task['rev']}"
            ),
            goal_materials=goal_materials,
        )
        bundle = result.get("bundle") or {}
        logger.info(
            "verified task %s allPass=%s eligible=%s approval=%s",
            task["taskId"],
            result["report"].get("allPass"),
            bundle.get("acceptanceEligible"),
            bundle.get("approvalId"),
        )
