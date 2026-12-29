"""Project, node, development-session and device methods for TaskService.

Covers project listing/binding and overview projections, the P1 node
directory and heartbeat self-registration, development session reads/reports
and device pairing/revocation.
"""

from __future__ import annotations

from datetime import timezone
from typing import Any

from ..operations import (
    devices,
    output_apply,
    output_receipts,
    projects as project_operations,
    sessions as development_session_ops,
)
from ..queries import (
    nodes,
    overview,
    projects as project_queries,
    sessions as development_session_queries,
)
from .common import _insert_outbox
from .rules import OVERVIEW_PROJECT_RE
from .types import (
    Forbidden,
    NotFound,
    Principal,
    ServiceError,
    ValidationError,
)
from .values import _iso


class ProjectsMixin:
    """TaskService mixin: projects, nodes, development sessions and devices."""

    def list_nodes(
        self,
        project_id: str,
        *,
        harness: str | None = None,
        required_mode: str | None = None,
    ) -> list[dict[str, Any]]:
        result = nodes.list_nodes(
            self.store,
            project_id=project_id,
            harness=harness,
            required_mode=required_mode,
            clock=self.clock,
            node_online_window_seconds=self.node_online_window_seconds,
        )
        self.acceptance.describe_nodes(project_id, result)
        return result

    def project_directory_metadata(
        self,
        project_id: str,
    ) -> dict[str, Any] | None:
        """Optional project registration metadata for the P1 node directory."""
        return project_queries.directory_project_metadata(self.store, project_id)

    def register_project(
        self,
        node_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Register or reconcile a Host project binding (node protocol)."""
        now = self.clock.now()
        now_text = _iso(now)
        with self.store.transaction() as conn:
            outcome = project_operations.register_project(
                conn,
                node_id=node_id,
                payload=payload,
                ids=self.ids,
                now_text=now_text,
            )
        project = project_queries.get_project(
            self.store,
            outcome["project_id"],
            allowed_projects=None,
            clock=self.clock,
            node_online_window_seconds=self.node_online_window_seconds,
        )
        return {
            "created": outcome["created"],
            "project": project,
        }

    def remove_project(
        self,
        node_id: str,
        project_id: str,
    ) -> dict[str, Any]:
        """Retire a Host project binding after it has no active tasks."""
        now_text = _iso(self.clock.now())
        with self.store.transaction() as conn:
            return project_operations.remove_project(
                conn,
                node_id=node_id,
                project_id=project_id,
                now_text=now_text,
            )

    def _allowed_project_set(
        self,
        principal: Principal | None,
        *,
        actor: str | None = None,
    ) -> tuple[frozenset[str] | None, str | None]:
        actor, project_claims = self._resolve_identity(actor, principal)
        if not self.enforce_device_scope:
            return None, actor
        if not actor:
            raise ServiceError(
                "UNAUTHENTICATED",
                "project listing requires an authenticated subject",
                status=401,
            )
        with self.store.transaction() as conn:
            approver_projects, _has_authority, own_projects = (
                self._approver_project_sets(
                    conn,
                    actor,
                    principal,
                    project_claims,
                    action="read_task",
                )
            )
        return approver_projects | own_projects, actor

    def list_projects(
        self,
        *,
        principal: Principal | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        """List projects visible to the caller (claims/device/approver scoped)."""
        allowed, _ = self._allowed_project_set(principal, actor=actor)
        return {
            "projects": project_queries.list_projects(
                self.store,
                allowed_projects=allowed,
                clock=self.clock,
                node_online_window_seconds=self.node_online_window_seconds,
            )
        }

    def get_project(
        self,
        project_id: str,
        *,
        principal: Principal | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(project_id, str) or not project_id or len(project_id) > 128:
            raise ValidationError("projectId is invalid")
        allowed, _ = self._allowed_project_set(principal, actor=actor)
        project = project_queries.get_project(
            self.store,
            project_id,
            allowed_projects=allowed,
            clock=self.clock,
            node_online_window_seconds=self.node_online_window_seconds,
        )
        if project is None:
            raise NotFound("project not found")
        return project

    def project_overview(
        self,
        project_id: str,
        *,
        actor: str | None = None,
        principal: Principal | None = None,
    ) -> dict[str, Any]:
        """Read-only project management overview and pilot metrics.

        Returns aggregate counts, approval wait metrics, the caller's
        actionable pending-approval queue (oldest first, limit 20), node
        liveness and evidence/audit counts for one project.  It performs only
        SELECTs: no task/approval/command/notification/audit rows are created
        or modified.  Authorized projects with no data return zeros (no 404).
        Only whitelisted IDs, phases, kinds, states and timestamps are read;
        goal instructions, boundFacts/preview, reviewer reasons, prompts,
        tokens and notification target/error details are never selected or
        returned.
        """
        actor, project_claims = self._resolve_identity(actor, principal)
        if not isinstance(project_id, str) or not project_id:
            raise ValidationError("projectId is required")
        if not OVERVIEW_PROJECT_RE.match(project_id):
            raise ValidationError("projectId is invalid")
        if not isinstance(actor, str) or not actor:
            raise ServiceError(
                "UNAUTHENTICATED",
                "project overview requires an authenticated subject",
                status=401,
            )
        now = self.clock.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        with self.store.transaction() as conn:
            can_approve_maker_checker = self._is_authorized_approver(
                conn,
                actor,
                project_id,
                principal,
                project_claims,
                action="approval",
            )
            if self.enforce_device_scope:
                approver_projects, _, own_projects = (
                    self._approver_project_sets(
                        conn,
                        actor,
                        principal,
                        project_claims,
                        action="read_task",
                    )
                )
                if (
                    project_id not in own_projects
                    and project_id not in approver_projects
                ):
                    raise Forbidden(
                        "project access is required for the project overview"
                    )
            roles = self._principal_roles(principal)
            role_name = f"{project_id}:approver"
            project_scoped_role = (
                role_name
                if roles is not None and role_name in roles
                else None
            )
            return overview.build_project_overview(
                conn,
                project_id,
                node_online_window_seconds=self.node_online_window_seconds,
                actor=actor,
                can_approve_maker_checker=can_approve_maker_checker,
                project_scoped_role=project_scoped_role,
                now=now,
            )

    def list_development_sessions(
        self,
        project_id: str,
        *,
        node_id: str | None = None,
        state: str | None = None,
        limit: int = 50,
        actor: str | None = None,
        principal: Principal | None = None,
    ) -> dict[str, Any]:
        """Bounded project-scoped development session list (read-only)."""
        actor, project_claims = self._resolve_identity(actor, principal)
        self._authorize_development_session_project(
            project_id,
            actor,
            project_claims,
            principal,
        )
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or limit < 1
            or limit > development_session_queries.MAX_LIST_LIMIT
        ):
            raise ValidationError("limit must be between 1 and 100")
        if node_id == "":
            node_id = None
        if node_id is not None:
            if not isinstance(node_id, str) or len(node_id) > 128:
                raise ValidationError("nodeId must be a bounded string")
        if state == "":
            state = None
        if state is not None and state not in development_session_queries.SESSION_STATES:
            raise ValidationError("state must be ACTIVE, NEEDS_SYNC or CLOSED")
        return development_session_queries.list_sessions(
            self.store,
            project_id=project_id,
            node_id=node_id,
            state=state,
            limit=limit,
        )

    def get_development_session(
        self,
        project_id: str,
        session_id: str,
        *,
        actor: str | None = None,
        principal: Principal | None = None,
    ) -> dict[str, Any]:
        """Project-scoped development session detail with associated tasks."""
        actor, project_claims = self._resolve_identity(actor, principal)
        self._authorize_development_session_project(
            project_id,
            actor,
            project_claims,
            principal,
        )
        if not isinstance(session_id, str) or not session_id:
            raise ValidationError("sessionId is required")
        return development_session_queries.get_session_detail(
            self.store,
            project_id=project_id,
            session_id=session_id,
        )

    def record_output_receipt(
        self, node_id: str, run_id: str, payload: dict[str, Any],
    ) -> dict[str, Any]:
        with self.store.transaction() as conn:
            return output_receipts.record(
                conn, node_id=node_id, run_id=run_id, payload=payload,
                now_text=_iso(self.clock.now()),
            )

    def record_output_apply(
        self, node_id: str, run_id: str, payload: dict[str, Any],
    ) -> dict[str, Any]:
        with self.store.transaction() as conn:
            return output_apply.record(
                conn, node_id=node_id, run_id=run_id, payload=payload,
                now_text=_iso(self.clock.now()),
            )

    def report_development_session(
        self,
        node_id: str,
        *,
        session_id: str,
        task_id: str,
        run_id: str,
        branch: str,
        state: str,
        base_ref: str | None = None,
        base_commit: str | None = None,
        head_commit: str | None = None,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Apply a node-reported development session state (idempotent)."""
        operation = development_session_ops.prepare_report_development_session(
            node_id=node_id,
            session_id=session_id,
            task_id=task_id,
            run_id=run_id,
            branch=branch,
            state=state,
            base_ref=base_ref,
            base_commit=base_commit,
            head_commit=head_commit,
            idempotency_key=idempotency_key,
        )
        now = self.clock.now()
        now_text = _iso(now)
        with self.store.transaction() as conn:
            return operation.apply(conn, now_text=now_text)

    def heartbeat(
        self,
        node_id: str,
        *,
        device_version: str,
        capabilities: list[dict[str, Any]],
        current_lease: dict[str, Any],
        last_cursor: str,
        project_id: str | None = None,
        harness: str | None = None,
        capability_ref: str | None = None,
        acceptance_facts: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Refresh node liveness and optionally self-register node metadata.

        ``projectId``, ``harness`` and ``capabilityRef`` are optional so older
        node callers keep working. When supplied they are upserted onto the
        node row, which lets a fresh node appear in the P1 project directory
        before any task references it. Fields that are omitted preserve the
        existing row values.
        """
        if not node_id:
            raise ValidationError("nodeId is required")
        if not isinstance(device_version, str) or not device_version:
            raise ValidationError("deviceVersion is required")
        if not isinstance(capabilities, list):
            raise ValidationError("capabilities must be an array")
        if not isinstance(current_lease, dict):
            raise ValidationError("currentLease must be an object")
        if not isinstance(last_cursor, str):
            raise ValidationError("lastCursor must be a string")
        for name, value in {
            "projectId": project_id,
            "harness": harness,
            "capabilityRef": capability_ref,
        }.items():
            if value is not None and (not isinstance(value, str) or not value):
                raise ValidationError(f"{name} must be a non-empty string")

        now = self.clock.now()
        now_text = _iso(now)
        with self.store.transaction() as conn:
            reply = devices.heartbeat(
                conn,
                node_id=node_id,
                device_version=device_version,
                capabilities=capabilities,
                current_lease=current_lease,
                last_cursor=last_cursor,
                project_id=project_id,
                harness=harness,
                capability_ref=capability_ref,
                now=now,
                now_text=now_text,
            )
            return self.acceptance.heartbeat(conn, node_id, project_id, acceptance_facts, reply, now)

    def create_pairing(
        self,
        *,
        project_id: str,
        desktop_identity: str,
        expires_in: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        operation = devices.prepare_create_pairing(
            project_id=project_id,
            desktop_identity=desktop_identity,
            expires_in=expires_in,
            idempotency_key=idempotency_key,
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

    def confirm_pairing(
        self,
        pairing_id: str,
        *,
        ticket: str,
        mobile_identity: str,
        confirmation: dict[str, Any],
        idempotency_key: str,
        authenticated_subject: str | None = None,
    ) -> dict[str, Any]:
        operation = devices.prepare_confirm_pairing(
            enforce_pairing_identity=self.enforce_pairing_identity,
            pairing_id=pairing_id,
            ticket=ticket,
            mobile_identity=mobile_identity,
            confirmation=confirmation,
            idempotency_key=idempotency_key,
            authenticated_subject=authenticated_subject,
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

    def revoke_device(
        self,
        device_id: str,
        *,
        expected_device_rev: str,
        reason: str,
        actor: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        operation = devices.prepare_revoke_device(
            device_id=device_id,
            expected_device_rev=expected_device_rev,
            reason=reason,
            actor=actor,
            idempotency_key=idempotency_key,
        )
        now = self.clock.now()
        now_text = _iso(now)
        with self.store.transaction() as conn:
            return operation.apply(
                conn,
                write_outbox=_insert_outbox,
                now=now,
                now_text=now_text,
            )
