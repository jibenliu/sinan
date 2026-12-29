"""Task lifecycle, takeover and task-scoped read methods for TaskService.

Covers task creation/listing/detail, run handoff, task events, hold, goal
revision, same-node run takeover and workspace-bundle relay, plus the
SOP/evidence/context-manifest read projections.
"""

from __future__ import annotations

from datetime import timezone
from typing import Any

from ..acceptance.mode import require_legacy
from ..evidence_content import CONTENT_REF_PATTERN
from ..github_intake import PROVIDER as GITHUB_PROVIDER
from ..operations import control, creation, goals, relay, takeover
from ..queries import evidence, issues, sops, tasks
from .common import _insert_outbox
from .types import (
    Forbidden,
    IssueTaskResult,
    NotFound,
    Principal,
    ServiceError,
    TaskCreateResult,
    ValidationError,
)
from .values import _iso
from ..sops import TASK_ID_PATTERN as SOP_TASK_ID_PATTERN


class TaskLifecycleMixin:
    """TaskService mixin: task lifecycle, takeover and task-scoped reads."""

    def find_issue_task_response(
        self,
        *,
        provider: str = GITHUB_PROVIDER,
        repo: str,
        issue_number: int,
    ) -> dict[str, Any] | None:
        """Read-only lookup for duplicate-issue handling before label policy."""
        if not isinstance(issue_number, int) or isinstance(
            issue_number, bool
        ):
            return None
        with self.store.transaction() as conn:
            return issues.find_issue_task_response(
                conn,
                provider=provider,
                repo=repo,
                issue_number=issue_number,
            )

    def create_task(
        self,
        *,
        project_id: str,
        creator: str | None = None,
        client_task_id: str,
        goal: dict[str, Any],
        node_id: str,
        harness: str,
        mode: str,
        capability_ref: str,
        sop_ref: str,
        idempotency_key: str,
        principal: Principal | None = None,
        scenario_pack_id: Any = None,
        scenario_pack_version: Any = None,
        approval_policy: Any = None,
        issue_origin: dict[str, Any] | None = None,
        delivery_type: Any = None,
        workspace_mode: Any = None,
        development_session: Any = None,
        expected_session_version: Any = None,
    ) -> TaskCreateResult | IssueTaskResult:
        creator, project_claims = self._resolve_identity(creator, principal)
        operation = creation.prepare_create_task(
            scenario_pack_registry=self.scenario_pack_registry,
            project_id=project_id,
            creator=creator,
            client_task_id=client_task_id,
            goal=goal,
            node_id=node_id,
            harness=harness,
            mode=mode,
            capability_ref=capability_ref,
            sop_ref=sop_ref,
            idempotency_key=idempotency_key,
            scenario_pack_id=scenario_pack_id,
            scenario_pack_version=scenario_pack_version,
            approval_policy=approval_policy,
            issue_origin=issue_origin,
            delivery_type=delivery_type,
            workspace_mode=workspace_mode,
            development_session=development_session,
            expected_session_version=expected_session_version,
        )
        now = self.clock.now()
        now_text = _iso(now)
        with self.store.transaction() as conn:
            self.acceptance.check_legacy_creation(conn, creator, project_id, project_claims)
            return operation.apply(
                conn,
                access=self,
                ids=self.ids,
                sop_registry=self.sop_registry,
                write_outbox=_insert_outbox,
                project_claims=project_claims,
                now=now,
                now_text=now_text,
            )

    def list_tasks(
        self,
        *,
        project_id: str | None = None,
        creator: str | None = None,
        after_cursor: str | None = None,
        limit: int = 50,
        actor: str | None = None,
        principal: Principal | None = None,
    ) -> dict[str, Any]:
        actor, project_claims = self._resolve_identity(actor, principal)
        if limit < 1 or limit > 100:
            raise ValidationError("limit must be between 1 and 100")
        if after_cursor is None or after_cursor == "":
            cursor = 0
        else:
            try:
                cursor = int(after_cursor)
            except ValueError as error:
                raise ValidationError(
                    "afterCursor must be an integer"
                ) from error
        if cursor < 0:
            raise ValidationError("afterCursor must be non-negative")
        authorized_projects: frozenset[str] | None = None
        approver_projects: frozenset[str] = frozenset()
        has_approver_authority = False
        own_projects: frozenset[str] = frozenset()
        if self.enforce_device_scope:
            if not actor:
                raise ServiceError(
                    "UNAUTHENTICATED",
                    "task list requires an authenticated subject",
                    status=401,
                )
            with self.store.transaction() as conn:
                (
                    approver_projects,
                    has_approver_authority,
                    own_projects,
                ) = self._approver_project_sets(
                    conn,
                    actor,
                    principal,
                    project_claims,
                )
            if (
                creator
                and creator != actor
                and not has_approver_authority
            ):
                raise Forbidden("cannot list another subject's tasks")
            allowed_projects = frozenset(
                set(own_projects) | set(approver_projects)
            )
            if project_id and project_id not in allowed_projects:
                if (
                    project_claims is not None
                    and project_id not in project_claims
                ):
                    raise Forbidden(
                        "project is not included in the authenticated project claims"
                    )
                raise Forbidden(
                    "no active device binding grants access to this project"
                )
            authorized_projects = allowed_projects
        return tasks.list_tasks(
            self.store,
            project_id=project_id,
            creator=creator,
            limit=limit,
            actor=actor,
            authorized_projects=authorized_projects,
            approver_projects=approver_projects,
            has_approver_authority=has_approver_authority,
            cursor=cursor,
            clock=self.clock,
            enforce_device_scope=self.enforce_device_scope,
        )

    def get_task(
        self,
        task_id: str,
        *,
        actor: str | None = None,
        node_id: str | None = None,
        principal: Principal | None = None,
    ) -> dict[str, Any]:
        actor, project_claims = self._resolve_identity(actor, principal)
        if self.enforce_device_scope:
            with self.store.transaction() as conn:
                task_row = conn.execute(
                    "SELECT * FROM tasks WHERE task_id = ?",
                    (task_id,),
                ).fetchone()
                if task_row is not None:
                    self._authorize_task_read(
                        conn,
                        task_row,
                        actor,
                        node_id,
                        project_claims=project_claims,
                        principal=principal,
                        allow_approver=True,
                    )
        return tasks.get_task(
            self.store,
            task_id=task_id,
            clock=self.clock,
            scenario_pack_registry=self.scenario_pack_registry,
        )

    def get_run_handoff(
        self,
        run_id: str,
        *,
        actor: str | None = None,
        node_id: str | None = None,
        principal: Principal | None = None,
    ) -> dict[str, Any]:
        """Return the incoming handoff summary for a run (to_run_id == run)."""
        if not isinstance(run_id, str) or not run_id:
            raise ValidationError("runId is required")
        actor, project_claims = self._resolve_identity(actor, principal)
        with self.store.transaction() as conn:
            run = conn.execute(
                "SELECT * FROM runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if run is None:
                raise NotFound("run not found")
            task_row = conn.execute(
                "SELECT * FROM tasks WHERE task_id = ?",
                (run["task_id"],),
            ).fetchone()
            if task_row is None:
                raise NotFound("task not found")
            self._authorize_task_read(
                conn,
                task_row,
                actor,
                node_id,
                project_claims=project_claims,
                principal=principal,
            )
            return tasks.get_run_handoff(conn, run_id=run_id, task_row=task_row)

    def get_task_events(
        self,
        task_id: str,
        *,
        after_cursor: str | None = None,
        limit: int = 50,
        kind: str | None = None,
        actor: str | None = None,
        node_id: str | None = None,
        principal: Principal | None = None,
    ) -> dict[str, Any]:
        actor, project_claims = self._resolve_identity(actor, principal)
        if not task_id:
            raise ValidationError("taskId is required")
        if self.enforce_device_scope:
            with self.store.transaction() as conn:
                task_pre = conn.execute(
                    "SELECT * FROM tasks WHERE task_id = ?",
                    (task_id,),
                ).fetchone()
                if task_pre is not None:
                    self._authorize_task_read(
                        conn,
                        task_pre,
                        actor,
                        node_id,
                        project_claims=project_claims,
                        principal=principal,
                        allow_approver=True,
                    )
        return tasks.get_task_events(
            self.store,
            task_id=task_id,
            after_cursor=after_cursor,
            limit=limit,
            kind=kind,
        )

    def hold_task(
        self,
        task_id: str,
        *,
        expected_rev: int,
        reason: str | None = None,
        actor: str | None = None,
        node_id: str | None = None,
        idempotency_key: str | None = None,
        principal: Principal | None = None,
    ) -> dict[str, Any]:
        """Move a running task into HOLDING before an approval is opened."""
        actor, project_claims = self._resolve_identity(actor, principal)
        now = self.clock.now()
        now_text = _iso(now)
        with self.store.transaction() as conn:
            return control.hold_task(
                conn,
                access=self,
                write_outbox=_insert_outbox,
                task_id=task_id,
                expected_rev=expected_rev,
                reason=reason,
                actor=actor,
                node_id=node_id,
                idempotency_key=idempotency_key,
                project_claims=project_claims,
                now=now,
                now_text=now_text,
            )

    def revise_goal(
        self,
        task_id: str,
        *,
        expected_task_rev: int,
        parent_goal_version: str,
        goal: dict[str, Any],
        reason: str,
        actor: str | None = None,
        idempotency_key: str,
        principal: Principal | None = None,
    ) -> dict[str, Any]:
        actor, project_claims = self._resolve_identity(actor, principal)
        operation = goals.prepare_revise_goal(
            task_id=task_id,
            expected_task_rev=expected_task_rev,
            parent_goal_version=parent_goal_version,
            goal=goal,
            reason=reason,
            actor=actor,
            idempotency_key=idempotency_key,
        )
        now = self.clock.now()
        now_text = _iso(now)
        with self.store.transaction() as conn:
            require_legacy(conn, task_id=task_id)
            return operation.apply(
                conn,
                access=self,
                ids=self.ids,
                sop_registry=self.sop_registry,
                write_outbox=_insert_outbox,
                project_claims=project_claims,
                now=now,
                now_text=now_text,
            )

    def takeover_run(
        self,
        task_id: str,
        *,
        expected_task_rev: int,
        run_id: str,
        epoch: int,
        reason: str,
        idempotency_key: str,
        actor: str | None = None,
        principal: Principal | None = None,
        target_node_id: str | None = None,
    ) -> dict[str, Any]:
        """Explicit same-node run takeover in safe/idle phases (P6 / F25).

        Only the task creator subject may take over. The current run is
        closed, its lease removed, pending approvals superseded and in-flight
        commands expired; a new START_RUN targeted at the same node is queued
        with ``takeoverFromRunId`` so the node forks the prior run's workspace.
        Task phase becomes QUEUED with rev+1; goal version is unchanged.
        """
        actor, project_claims = self._resolve_identity(actor, principal)
        operation = takeover.prepare_takeover_run(
            task_id=task_id,
            expected_task_rev=expected_task_rev,
            run_id=run_id,
            epoch=epoch,
            reason=reason,
            idempotency_key=idempotency_key,
            actor=actor,
            target_node_id=target_node_id,
        )
        now = self.clock.now()
        now_text = _iso(now)
        with self.store.transaction() as conn:
            if target_node_id:
                require_legacy(conn, run_id=run_id, target=target_node_id)
            return operation.apply(
                conn,
                access=self,
                ids=self.ids,
                node_online_window_seconds=self.node_online_window_seconds,
                write_outbox=_insert_outbox,
                project_claims=project_claims,
                now=now,
                now_text=now_text,
            )

    def upload_takeover_bundle(
        self,
        takeover_id: str,
        *,
        format: str,
        digest: str,
        size: int,
        archive_base64: str,
        node_id: str,
    ) -> dict[str, Any]:
        """Accept a source-node workspace bundle and queue the target START_RUN."""
        operation = relay.prepare_upload_takeover_bundle(
            takeover_bundle_max_bytes=self.takeover_bundle_max_bytes,
            takeover_id=takeover_id,
            format=format,
            digest=digest,
            size=size,
            archive_base64=archive_base64,
            node_id=node_id,
        )
        now = self.clock.now()
        now_text = _iso(now)
        with self.store.transaction() as conn:
            return operation.apply(
                conn,
                ids=self.ids,
                write_outbox=_insert_outbox,
                now=now,
                now_text=now_text,
            )

    def download_takeover_bundle(
        self,
        takeover_id: str,
        *,
        node_id: str,
    ) -> dict[str, Any]:
        """Return the stored archive to the target node only."""
        for name, value in {
            "takeoverId": takeover_id,
            "nodeId": node_id,
        }.items():
            if not isinstance(value, str) or not value:
                raise ValidationError(f"{name} is required")
        with self.store.transaction() as conn:
            return relay.download_takeover_bundle(
                conn,
                takeover_id=takeover_id,
                node_id=node_id,
            )

    def get_task_sop(
        self,
        task_id: str,
        *,
        run_id: str | None = None,
        actor: str | None = None,
        node_id: str | None = None,
        principal: Principal | None = None,
    ) -> dict[str, Any]:
        """Q9 read-only SOP/Plan/Stage/Gate projection (Profile A)."""
        if not isinstance(task_id, str) or not task_id:
            raise ValidationError("taskId is required")
        if not SOP_TASK_ID_PATTERN.match(task_id):
            raise ValidationError("taskId is invalid")
        if run_id is not None and (
            not isinstance(run_id, str)
            or not SOP_TASK_ID_PATTERN.match(run_id)
        ):
            raise ValidationError("runId is invalid")
        actor, project_claims = self._resolve_identity(actor, principal)
        now = self.clock.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        now_iso = _iso(now)
        with self.store.transaction() as conn:
            task_row = conn.execute(
                "SELECT * FROM tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            if task_row is None:
                raise NotFound("task not found")
            if self.enforce_device_scope:
                self._authorize_task_read(
                    conn,
                    task_row,
                    actor,
                    node_id,
                    project_claims=project_claims,
                    principal=principal,
                    allow_approver=True,
                )
            return sops.get_task_sop(
                conn,
                task_id=task_id,
                run_id=run_id,
                sop_registry=self.sop_registry,
                now=now,
                now_iso=now_iso,
                task_row=task_row,
            )

    def list_evidence_bundles(
        self,
        task_id: str,
        *,
        run_id: str | None = None,
        limit: int = 10,
        actor: str | None = None,
        node_id: str | None = None,
        principal: Principal | None = None,
    ) -> dict[str, Any]:
        """Q10 read-only evidence-bundle projection (Stage 2)."""
        if not isinstance(task_id, str) or not task_id:
            raise ValidationError("taskId is required")
        if not SOP_TASK_ID_PATTERN.match(task_id):
            raise ValidationError("taskId is invalid")
        if run_id is not None and (
            not isinstance(run_id, str)
            or not SOP_TASK_ID_PATTERN.match(run_id)
        ):
            raise ValidationError("runId is invalid")
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or limit < 1
            or limit > 20
        ):
            raise ValidationError("limit must be between 1 and 20")
        actor, project_claims = self._resolve_identity(actor, principal)
        with self.store.transaction() as conn:
            task_row = conn.execute(
                "SELECT * FROM tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            if task_row is None:
                raise NotFound("task not found")
            if self.enforce_device_scope:
                self._authorize_task_read(
                    conn,
                    task_row,
                    actor,
                    node_id,
                    project_claims=project_claims,
                    principal=principal,
                    allow_approver=True,
                )
            return evidence.list_evidence_bundles(
                conn,
                task_id=task_id,
                run_id=run_id,
                limit=limit,
                task_row=task_row,
            )

    def read_evidence_content(
        self,
        task_id: str,
        content_ref: str,
        *,
        actor: str | None = None,
        node_id: str | None = None,
        principal: Principal | None = None,
    ) -> Any:
        """Q13 read-only full evidence content artifact (task-scoped)."""
        if not isinstance(task_id, str) or not task_id:
            raise ValidationError("taskId is required")
        if not SOP_TASK_ID_PATTERN.match(task_id):
            raise ValidationError("taskId is invalid")
        if not isinstance(content_ref, str) or not CONTENT_REF_PATTERN.fullmatch(
            content_ref
        ):
            raise ValidationError("contentRef is invalid")
        actor, project_claims = self._resolve_identity(actor, principal)
        with self.store.transaction() as conn:
            task_row = conn.execute(
                "SELECT * FROM tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            if task_row is None:
                raise NotFound("task not found")
            if self.enforce_device_scope:
                self._authorize_task_read(
                    conn,
                    task_row,
                    actor,
                    node_id,
                    project_claims=project_claims,
                    principal=principal,
                    allow_approver=True,
                )
            return evidence.read_evidence_content(
                conn,
                task_id=task_id,
                content_ref=content_ref,
            )

    def list_context_manifests(
        self,
        task_id: str,
        *,
        run_id: str | None = None,
        after_cursor: str | None = None,
        limit: int = 50,
        actor: str | None = None,
        node_id: str | None = None,
        principal: Principal | None = None,
    ) -> dict[str, Any]:
        """List a task's stored ContextManifests in insertion order.

        Uses the same user/creator/project-claim/device and assigned-node
        authorization as task/event reads. Cursors are opaque row positions;
        ``afterCursor`` resumes strictly after the previous page.
        """
        if not task_id:
            raise ValidationError("taskId is required")
        if run_id is not None and (
            not isinstance(run_id, str) or not run_id
        ):
            raise ValidationError("runId must be a non-empty string")
        if limit < 1 or limit > 100:
            raise ValidationError("limit must be between 1 and 100")
        if after_cursor is None or after_cursor == "":
            cursor = 0
        else:
            try:
                cursor = int(after_cursor)
            except ValueError as error:
                raise ValidationError(
                    "afterCursor must be an integer"
                ) from error
        if cursor < 0:
            raise ValidationError("afterCursor must be non-negative")
        actor, project_claims = self._resolve_identity(actor, principal)

        if self.enforce_device_scope:
            with self.store.transaction() as conn:
                task_pre = conn.execute(
                    "SELECT * FROM tasks WHERE task_id = ?",
                    (task_id,),
                ).fetchone()
                if task_pre is not None:
                    self._authorize_task_read(
                        conn,
                        task_pre,
                        actor,
                        node_id,
                        project_claims=project_claims,
                        principal=principal,
                        allow_approver=True,
                    )
        return evidence.list_context_manifests(
            self.store,
            task_id=task_id,
            run_id=run_id,
            limit=limit,
            cursor=cursor,
        )
