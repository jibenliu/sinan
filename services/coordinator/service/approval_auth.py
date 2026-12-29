"""Approver subjects, roles and authorization helpers for TaskService.

Owns the ``AC_APPROVER_SUBJECTS`` allowlist parsing and the trusted-mode
authorization checks shared by task, project, development-session and
approval methods: device-scope project access, trusted project claims,
principal roles, approver grants and task read/access checks.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable
from typing import Any

from ..approval_policy import _task_maker_checker
from .rules import OVERVIEW_PROJECT_RE
from .types import (
    Forbidden,
    Principal,
    ServiceError,
    ValidationError,
)


APPROVER_SUBJECTS_ENV = "AC_APPROVER_SUBJECTS"
MAX_APPROVER_ENTRY_CHARS = 256
MAX_APPROVER_ENTRIES = 256
_APPROVER_PROJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_APPROVER_ENTRY_CHARS_RE = re.compile(r"^[A-Za-z0-9_.:@|+/=-]+$")


def parse_approver_subjects(
    value: str | Iterable[str] | None = None,
) -> frozenset[str]:
    """Parse the ``AC_APPROVER_SUBJECTS`` approver allowlist.

    Entries are comma-separated (or supplied as an iterable of strings) and
    are either a bare ``subject`` (approver for projects granted to that
    subject by trusted project claims or device bindings) or
    ``project:subject`` (approver for that project, implying project access).
    For example ``P9:alice@example.com,bob@example.com``.

    Subjects are matched as exact raw strings, so a bare subject containing a
    colon (e.g. ``actor:U7``) is supported as ``actor:U7``, and a
    project-scoped subject is ``P9:actor:U7``. Entries are validated at
    startup: non-empty, <=256 chars, no whitespace/control/NUL/wildcards,
    safe characters only, project prefix matching
    ``[A-Za-z0-9][A-Za-z0-9._-]{0,63}`` when ``project:subject`` form is used.
    Empty input yields an empty set. Invalid configuration raises
    ``ValueError``.
    """
    if value is None:
        raw = os.environ.get(APPROVER_SUBJECTS_ENV)
        if raw is None or not raw.strip():
            return frozenset()
        raw_values: Iterable[str] = raw.split(",")
    elif isinstance(value, str):
        if not value.strip():
            return frozenset()
        raw_values = value.split(",")
    else:
        raw_values = value
    entries: set[str] = set()
    for item in raw_values:
        if not isinstance(item, str):
            raise ValueError("approver subjects must be strings")
        entry = item.strip()
        if not entry:
            continue
        if len(entry) > MAX_APPROVER_ENTRY_CHARS:
            raise ValueError(
                "approver subject entries must be at most "
                f"{MAX_APPROVER_ENTRY_CHARS} characters"
            )
        if any(
            ord(char) < 32 or ord(char) == 127 or char.isspace()
            for char in entry
        ):
            raise ValueError(
                "approver subject entries must not contain whitespace or control characters"
            )
        if "*" in entry:
            raise ValueError("wildcards are not allowed in approver subjects")
        if not _APPROVER_ENTRY_CHARS_RE.match(entry):
            raise ValueError(
                "approver subject entries contain unsupported characters"
            )
        if ":" in entry:
            project_part, subject_part = entry.split(":", 1)
            if not project_part or not subject_part:
                raise ValueError(
                    "project-scoped approver entries must be project:subject"
                )
            if not _APPROVER_PROJECT_RE.match(project_part):
                raise ValueError(
                    "approver project prefix must be a safe project id"
                )
        entries.add(entry)
        if len(entries) > MAX_APPROVER_ENTRIES:
            raise ValueError(
                f"at most {MAX_APPROVER_ENTRIES} approver subjects are allowed"
            )
    return frozenset(entries)


class ApprovalAuthMixin:
    """TaskService mixin: approver subjects, roles and authorization."""

    def _authorize_development_session_project(
        self,
        project_id: Any,
        actor: str | None,
        project_claims: frozenset[str] | None,
        principal: Principal | None,
    ) -> None:
        """Project read authorization for development session projections.

        Mirrors the project overview access model: trusted project claims, an
        active device binding with ``read_task``, or an authorized approver
        project grant. Dev mode remains permissive for authenticated actors.
        """
        if not isinstance(project_id, str) or not project_id:
            raise ValidationError("projectId is required")
        if not OVERVIEW_PROJECT_RE.match(project_id):
            raise ValidationError("projectId is invalid")
        if not isinstance(actor, str) or not actor:
            raise ServiceError(
                "UNAUTHENTICATED",
                "development session read requires an authenticated subject",
                status=401,
            )
        if not self.enforce_device_scope:
            return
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
            if project_id not in own_projects and project_id not in approver_projects:
                raise Forbidden(
                    "project access is required for development sessions"
                )

    def _assert_project_access(
        self,
        conn: Any,
        actor: str,
        project_id: str,
        action: str,
        *,
        project_claims: frozenset[str] | None = None,
    ) -> None:
        if not self.enforce_device_scope:
            return
        if project_claims is not None:
            # Trusted OIDC project claims are authoritative for this request:
            # a listed project allows project-scoped actions without a device
            # binding, and an unlisted project is denied even if this subject
            # still has an old device binding. Device fallback only applies
            # when no trusted claims context was provided.
            if project_id not in project_claims:
                raise Forbidden(
                    "project is not included in the authenticated project claims"
                )
            return
        rows = conn.execute(
            """
            SELECT scope_json FROM devices
            WHERE owner = ? AND project_id = ? AND status = 'ACTIVE'
            """,
            (actor, project_id),
        ).fetchall()
        if not rows:
            raise Forbidden(
                "no active device binding grants access to this project"
            )
        for row in rows:
            try:
                scope = json.loads(row["scope_json"] or "{}")
            except json.JSONDecodeError:
                scope = {}
            if not isinstance(scope, dict):
                scope = {}
            scope_project = scope.get("projectId")
            if isinstance(scope_project, str) and scope_project != project_id:
                continue
            actions = scope.get("actions")
            if (
                isinstance(actions, list)
                and actions
                and action not in actions
            ):
                continue
            return
        raise Forbidden("device scope does not allow this action")

    def _authorized_device_projects(
        self,
        conn: Any,
        actor: str,
        action: str,
    ) -> frozenset[str]:
        rows = conn.execute(
            """
            SELECT project_id, scope_json FROM devices
            WHERE owner = ? AND status = 'ACTIVE'
            ORDER BY project_id
            """,
            (actor,),
        ).fetchall()
        allowed: set[str] = set()
        for row in rows:
            project_id = row["project_id"]
            try:
                scope = json.loads(row["scope_json"] or "{}")
            except json.JSONDecodeError:
                scope = {}
            if not isinstance(scope, dict):
                scope = {}
            scope_project = scope.get("projectId")
            if isinstance(scope_project, str) and scope_project != project_id:
                continue
            actions = scope.get("actions")
            if isinstance(actions, list) and actions and action not in actions:
                continue
            allowed.add(project_id)
        return frozenset(allowed)

    @staticmethod
    def _principal_roles(principal: Principal | None) -> frozenset[str] | None:
        if principal is None:
            return None
        roles = principal.roles
        if roles is None:
            return None
        if isinstance(roles, frozenset):
            return roles
        if isinstance(roles, (set, list, tuple)):
            if all(isinstance(item, str) for item in roles):
                return frozenset(roles)
        raise ValidationError("principal.roles must be a set of role strings")

    def _is_authorized_approver(
        self,
        conn: Any,
        actor: str,
        project_id: str,
        principal: Principal | None,
        project_claims: frozenset[str] | None,
        *,
        action: str = "approval",
    ) -> bool:
        """Return whether ``actor`` is an authorized approver for ``project_id``.

        Trusted mode only. Dev mode (``enforce_device_scope`` false) is handled
        by callers as a non-security local-testing exception.

        Authority sources (OR):
        - role ``<project>:approver`` (implies approver for that project);
        - env allowlist ``<project>:<actor>`` (implies approver for that
          project);
        - global role ``approver`` or bare env allowlist ``<actor>`` together
          with project access via trusted claims or an active device binding
          for ``action``.
        """
        if not self.enforce_device_scope:
            return True
        project_roles: set[str] = set()
        roles = self._principal_roles(principal)
        # An explicitly empty trusted roles context fails closed for approver
        # authority: the env allowlist is only a fallback when no roles header
        # was supplied (roles is None), not when a present header is empty.
        roles_empty_context = roles is not None and len(roles) == 0
        for role in roles or ():
            if role.endswith(":approver"):
                prefix = role[: -len(":approver")]
                if prefix:
                    project_roles.add(prefix)
        env_entries = (
            frozenset() if roles_empty_context else self.approver_subjects
        )
        if (
            project_id in project_roles
            or f"{project_id}:{actor}" in env_entries
        ):
            return True
        global_or_bare = (
            ("approver" in roles) if roles is not None else False
        ) or (actor in env_entries)
        if not global_or_bare:
            return False
        if project_claims is not None:
            return project_id in project_claims
        try:
            self._assert_project_access(
                conn,
                actor,
                project_id,
                action,
                project_claims=None,
            )
        except Forbidden:
            return False
        return True

    def _approver_project_sets(
        self,
        conn: Any,
        actor: str,
        principal: Principal | None,
        project_claims: frozenset[str] | None,
        *,
        action: str = "read_task",
    ) -> tuple[frozenset[str], bool, frozenset[str]]:
        """Compute approver project grants for list/queue authorization.

        Returns ``(approver_projects, has_authority, own_projects)`` where
        ``approver_projects`` includes projects where the actor is an
        authorized approver (project-specific roles/env entries plus, for a
        global role or bare env subject, projects accessible via claims/device
        for ``action``). ``has_authority`` is true when any role/env approver
        grant exists, even if it currently resolves to no project.
        """
        roles = self._principal_roles(principal)
        env_entries = (
            frozenset()
            if (roles is not None and len(roles) == 0)
            else self.approver_subjects
        )
        project_specific: set[str] = set()
        for role in roles or ():
            if role.endswith(":approver"):
                prefix = role[: -len(":approver")]
                if prefix:
                    project_specific.add(prefix)
        suffix = ":" + actor
        for entry in env_entries:
            if entry.endswith(suffix):
                prefix = entry[: -len(suffix)]
                if prefix and _APPROVER_PROJECT_RE.match(prefix):
                    project_specific.add(prefix)
        global_or_bare = (
            ("approver" in roles) if roles is not None else False
        ) or (actor in env_entries)
        if project_claims is not None:
            own_projects = frozenset(project_claims)
        else:
            own_projects = self._authorized_device_projects(
                conn,
                actor,
                action,
            )
        approver_projects = frozenset(project_specific) | (
            own_projects if global_or_bare else frozenset()
        )
        has_authority = bool(project_specific) or global_or_bare
        return approver_projects, has_authority, own_projects

    def _authorize_task_read(
        self,
        conn: Any,
        task_row: Any,
        actor: str | None,
        node_id: str | None,
        *,
        project_claims: frozenset[str] | None = None,
        principal: Principal | None = None,
        allow_approver: bool = False,
    ) -> None:
        self._authorize_task_access(
            conn,
            task_row,
            actor,
            node_id,
            "read_task",
            "task read requires an authenticated subject",
            project_claims=project_claims,
            principal=principal,
            allow_approver=allow_approver,
        )

    def _authorize_task_access(
        self,
        conn: Any,
        task_row: Any,
        actor: str | None,
        node_id: str | None,
        action: str,
        unauthenticated_message: str,
        *,
        project_claims: frozenset[str] | None = None,
        principal: Principal | None = None,
        allow_approver: bool = False,
    ) -> None:
        if not self.enforce_device_scope:
            return
        if node_id is not None:
            node = conn.execute(
                "SELECT node_id FROM nodes WHERE node_id = ?",
                (node_id,),
            ).fetchone()
            if node is None:
                raise Forbidden("unknown node identity")
            assignment = conn.execute(
                """
                SELECT command_id FROM commands
                WHERE task_id = ? AND target_node_id = ?
                LIMIT 1
                """,
                (task_row["task_id"], node_id),
            ).fetchone()
            if assignment is None:
                raise Forbidden("task is assigned to another node")
            return
        if not actor:
            raise ServiceError(
                "UNAUTHENTICATED",
                unauthenticated_message,
                status=401,
            )
        if actor != task_row["creator"]:
            if (
                allow_approver
                and action == "read_task"
                and _task_maker_checker(task_row)
                and self._is_authorized_approver(
                    conn,
                    actor,
                    task_row["project_id"],
                    principal,
                    project_claims,
                    action="read_task",
                )
            ):
                return
            self._assert_project_access(
                conn,
                actor,
                task_row["project_id"],
                action,
                project_claims=project_claims,
            )
            raise Forbidden("task is owned by another subject")
        self._assert_project_access(
            conn,
            actor,
            task_row["project_id"],
            action,
            project_claims=project_claims,
        )

    def _resolve_identity(
        self,
        actor: str | None,
        principal: Principal | None,
    ) -> tuple[str | None, frozenset[str] | None]:
        """Resolve the request actor string and trusted project claims.

        ``actor``-only callers keep the previous device-binding behavior.
        When a ``Principal`` is supplied it supplies the subject and optional
        project claims; a conflicting explicit actor is rejected.
        """
        if principal is None:
            return actor, None
        if not isinstance(principal, Principal):
            raise ValidationError("principal must be a Principal")
        if not isinstance(principal.subject, str) or not principal.subject:
            raise ValidationError("principal.subject is required")
        if actor is not None and actor != principal.subject:
            raise Forbidden("principal subject does not match actor")
        return principal.subject, principal.authorized_projects
