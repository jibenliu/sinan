"""Validate P2 and create a task, including issue intake and scenario defaults."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from node.core.domain.model import TaskPhase

from ..approval_policy import approval_policy_view, parse_task_approval_policy
from ..github_intake import (
    PROVIDER as GITHUB_PROVIDER,
    REPO_PATTERN as GITHUB_REPO_PATTERN,
    issue_url as github_issue_url,
    sanitize_delivery_id,
    sanitize_issue_author,
    sanitize_issue_title,
)
from ..queries.issues import _issue_duplicate_response
from ..queries.lookups import _issue_tasks_table_exists
from ..queries.nodes import _capability_supports_mode
from ..queries.projects import project_registration
from ..scenario_packs import ScenarioPackRegistry
from ..service.types import (
    Conflict,
    Connection,
    IdGenerator,
    IssueTaskResult,
    KeyReused,
    NotFound,
    ServiceError,
    TaskAccess,
    TaskAlreadyExists,
    TaskCreateResult,
    ValidationError,
)
from ..service.values import _canonical_json, _digest
from ..sops import SopRegistry
from . import sessions as session_operations
from .check_members import freeze_checks, validate_registered_checks
from .goals import _validate_goal
from .outbox import OutboxWriter
from .plans import _create_plan_for_goal
from ..workspace_policy import (
    effective_delivery_type,
    should_allocate_development_session,
    validate_task_workspace,
)

_SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_DELIVERY_TYPES = frozenset({"code", "analysis"})
_WORKSPACE_MODES = frozenset({"auto", "isolated_copy", "git_worktree"})


@dataclass(frozen=True)
class _SessionTaskCreateResult(TaskCreateResult):
    """TaskCreateResult that also echoes a development session when present.

    Legacy tasks without a session keep the exact historical response shape:
    ``developmentSession`` is only added when the task actually carries one.
    """

    development_session: str | None = None

    def to_wire(self) -> dict[str, str]:
        wire = super().to_wire()
        if self.development_session:
            wire["developmentSession"] = self.development_session
        return wire

    @classmethod
    def from_wire(cls, data: dict[str, Any]) -> "_SessionTaskCreateResult":
        base = TaskCreateResult.from_wire(data)
        session = data.get("developmentSession")
        return cls(
            task_id=base.task_id,
            goal_version=base.goal_version,
            task_rev=base.task_rev,
            phase=base.phase,
            command_id=base.command_id,
            development_session=session if isinstance(session, str) and session else None,
        )


def _optional_delivery_type(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or value not in _DELIVERY_TYPES:
        raise ValidationError("deliveryType must be 'code' or 'analysis'")
    return value


def _optional_workspace_mode(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or value not in _WORKSPACE_MODES:
        raise ValidationError(
            "workspaceMode must be 'auto', 'isolated_copy' or 'git_worktree'"
        )
    return value


def _optional_development_session(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not _SESSION_RE.fullmatch(value):
        raise ValidationError(
            "developmentSession must be a short identifier "
            "(letters, digits, '.', '_', '-')"
        )
    return value


def _normalize_issue_origin_input(value: Any) -> dict[str, Any]:
    """Validate the internal issue-origin record passed by the intake route."""
    if not isinstance(value, dict):
        raise ValidationError("issueOrigin must be an object")
    provider = value.get("provider")
    if provider != GITHUB_PROVIDER:
        raise ValidationError("issueOrigin.provider must be github")
    repo = value.get("repo")
    if not isinstance(repo, str) or not GITHUB_REPO_PATTERN.match(repo):
        raise ValidationError("issueOrigin.repo is invalid")
    issue_number = value.get("issueNumber")
    if (
        isinstance(issue_number, bool)
        or not isinstance(issue_number, int)
        or issue_number <= 0
    ):
        raise ValidationError("issueOrigin.issueNumber must be a positive integer")
    title = sanitize_issue_title(value.get("title") or "")
    author = sanitize_issue_author(value.get("author"))
    delivery_id = sanitize_delivery_id(value.get("deliveryId"))
    url = github_issue_url(repo, issue_number)
    return {
        "provider": GITHUB_PROVIDER,
        "repo": repo,
        "issueNumber": issue_number,
        "issueUrl": url,
        "title": title,
        "author": author,
        "deliveryId": delivery_id,
        "public": {
            "provider": GITHUB_PROVIDER,
            "repo": repo,
            "issueNumber": issue_number,
            "issueUrl": url,
            "title": title,
            "author": author,
        },
    }


@dataclass(frozen=True, kw_only=True, repr=False)
class CreateTask:
    project_id: str
    creator: str | None
    client_task_id: str
    goal: dict[str, Any]
    node_id: str
    harness: str
    mode: str
    capability_ref: str
    sop_ref: str
    idempotency_key: str
    issue_record: dict[str, Any] | None
    scenario_pack: dict[str, Any] | None
    resolved_pack_id: str | None
    resolved_pack_version: str | None
    effective_maker_checker: bool
    effective_required_approvals: int
    request_digest: str
    idempotency_scope: str = "P2:create_task"
    uses_contract: bool = False
    delivery_type: str | None = None
    workspace_mode: str | None = None
    development_session: str | None = None
    expected_session_version: dict[str, str] | None = None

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
    ) -> TaskCreateResult | IssueTaskResult:
        if self.issue_record is not None:
            if not _issue_tasks_table_exists(conn):
                raise ServiceError(
                    "ISSUE_STORAGE_MISSING",
                    "issue mapping storage is not initialized",
                    status=500,
                )
            existing_issue = conn.execute(
                """
                SELECT * FROM issue_tasks
                WHERE provider = ? AND repo = ? AND issue_number = ?
                """,
                (
                    self.issue_record["provider"],
                    self.issue_record["repo"],
                    self.issue_record["issueNumber"],
                ),
            ).fetchone()
            if existing_issue is not None:
                return IssueTaskResult(
                    duplicate=True,
                    response=_issue_duplicate_response(
                        conn,
                        existing_issue,
                    ),
                )
        access._assert_project_access(
            conn,
            self.creator,
            self.project_id,
            "create_task",
            project_claims=project_claims,
        )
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
            return _SessionTaskCreateResult.from_wire(
                json.loads(idem["response_json"])
            )

        existing = conn.execute(
            """
            SELECT task_id FROM tasks
            WHERE project_id = ? AND creator = ? AND client_task_id = ?
            """,
            (self.project_id, self.creator, self.client_task_id),
        ).fetchone()
        if existing is not None:
            raise TaskAlreadyExists(existing["task_id"])

        # A node identity is bound to exactly one project for its lifetime.
        # Creating a task must never re-home an existing node (and therefore
        # its workspace) under another project. Legacy rows with a NULL
        # project are bound on first use; once set, the binding is immutable.
        node_binding = conn.execute(
            "SELECT project_id, harness, device_version, capabilities_json FROM nodes WHERE node_id = ?",
            (self.node_id,),
        ).fetchone()
        if (
            node_binding is not None
            and node_binding["project_id"]
            and node_binding["project_id"] != self.project_id
        ):
            raise Conflict(
                "NODE_PROJECT_MISMATCH",
                f"node {self.node_id} is bound to another project and "
                "cannot execute tasks for this project",
            )
        registration = project_registration(conn, self.project_id)
        if registration is not None:
            if registration["removed_at"] is not None:
                raise Conflict(
                    "PROJECT_REMOVED",
                    "project has been removed and cannot accept new tasks",
                )
            if registration["worker_node_id"] != self.node_id:
                raise Conflict(
                    "NODE_PROJECT_MISMATCH",
                    f"project is bound to worker node "
                    f"{registration['worker_node_id']}, not {self.node_id}",
                )

        if node_binding and json.loads(node_binding["capabilities_json"] or "[]") == [{"type": "projectRefreshing"}]:
            raise Conflict("NODE_CHECKS_CHANGED", "wait for the refreshed project checks")

        # Preflight the workspace request against the node's advertised
        # capability so an impossible plan fails at creation, not START_RUN.
        # Nodes without the capability keep the historical behavior.
        workspace = validate_task_workspace(
            conn,
            project_id=self.project_id,
            node_id=self.node_id,
            delivery_type=effective_delivery_type(self.delivery_type, self.goal),
            workspace_mode=self.workspace_mode,
            development_session=self.development_session,
        )

        capabilities = []
        if node_binding is not None and node_binding["device_version"] is not None:
            if node_binding["harness"] and node_binding["harness"] != self.harness:
                raise Conflict("NODE_HARNESS_MISMATCH", "selected tool differs from the registered worker")
            capabilities = json.loads(node_binding["capabilities_json"])
            read_only = _capability_supports_mode(capabilities, "READ_ONLY") and not any(
                _capability_supports_mode(capabilities, mode) for mode in ("MANAGED_WRITE", "IMPLEMENT")
            )
            if read_only and (self.mode != "READ_ONLY" or self.goal["allow"]):
                raise Conflict("NODE_READ_ONLY", "this worker accepts only read-only tasks without write grants")
            validate_registered_checks(capabilities, self.goal, self.delivery_type)

        task_id = ids.new_id("task")
        goal_version = "1"
        command_id = ids.new_id("cmd")
        goal_digest = self.goal.get("digest") or _digest(self.goal)

        task_columns = {
            column["name"]
            for column in conn.execute("PRAGMA table_info(tasks)").fetchall()
        }
        execution_columns = {
            "delivery_type",
            "workspace_mode",
            "development_session",
        }
        has_execution_columns = execution_columns <= task_columns
        track_sessions = (
            has_execution_columns
            and session_operations.development_session_tables_exist(conn)
        )
        development_session: str | None = (
            self.development_session if has_execution_columns else None
        )
        if self.expected_session_version is not None:
            if not track_sessions or "expected_session_version_json" not in task_columns:
                raise Conflict("WORKSPACE_SESSION_UNAVAILABLE", "session version storage is missing")
            session_operations.require_version_support(workspace)
        if track_sessions:
            if self.development_session is not None:
                # Explicit sessions are registered on first use and validated
                # for project/node/state compatibility when continued.
                development_session = session_operations.prepare_session_for_task(
                    conn,
                    project_id=self.project_id,
                    node_id=self.node_id,
                    creator=self.creator,
                    session_id=self.development_session,
                    expected_version=self.expected_session_version,
                    now_text=now_text,
                )
            elif should_allocate_development_session(
                workspace,
                delivery_type=self.delivery_type,
                workspace_mode=self.workspace_mode,
                goal=self.goal,
            ):
                # Assign a stable server-side id so clients can see and
                # continue the session even when they did not name it.
                development_session = session_operations.allocate_session_id(
                    conn,
                    ids=ids,
                )
                session_operations.prepare_session_for_task(
                    conn,
                    project_id=self.project_id,
                    node_id=self.node_id,
                    creator=self.creator,
                    session_id=development_session,
                    now_text=now_text,
                )
        base_values = (
            task_id,
            self.project_id,
            self.creator,
            self.client_task_id,
            goal_version,
            TaskPhase.QUEUED.value,
            self.resolved_pack_id,
            self.resolved_pack_version,
            self.scenario_pack["name"] if self.scenario_pack else None,
            self.scenario_pack["riskLevel"] if self.scenario_pack else None,
            self.scenario_pack["templateDigest"] if self.scenario_pack else None,
            1 if self.effective_maker_checker else 0,
            1 if not self.effective_maker_checker else self.effective_required_approvals,
        )
        if has_execution_columns:
            conn.execute(
                """
                INSERT INTO tasks(
                    task_id, project_id, creator, client_task_id, goal_version,
                    phase, rev, current_run_id, scenario_pack_id,
                    scenario_pack_version, scenario_pack_name,
                    scenario_pack_risk_level, scenario_pack_template_digest,
                    maker_checker_required, required_approvals,
                    delivery_type, workspace_mode, development_session,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 1, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    *base_values,
                    self.delivery_type,
                    self.workspace_mode,
                    development_session,
                    now_text,
                    now_text,
                ),
            )
        else:
            # Compatibility for the pre-022 schema used by old-DB upgrade
            # fixtures; normal services always run after migrations.
            conn.execute(
                """
                INSERT INTO tasks(
                    task_id, project_id, creator, client_task_id, goal_version,
                    phase, rev, current_run_id, scenario_pack_id,
                    scenario_pack_version, scenario_pack_name,
                    scenario_pack_risk_level, scenario_pack_template_digest,
                    maker_checker_required, required_approvals,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 1, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (*base_values, now_text, now_text),
            )
        if self.expected_session_version is not None:
            conn.execute(
                "UPDATE tasks SET expected_session_version_json = ? WHERE task_id = ?",
                (_canonical_json(self.expected_session_version), task_id),
            )
        if track_sessions and development_session is not None:
            session_operations.link_task_to_session(
                conn,
                session_id=development_session,
                project_id=self.project_id,
                task_id=task_id,
                node_id=self.node_id,
                creator=self.creator,
                now_text=now_text,
            )
        conn.execute(
            """
            INSERT INTO goal_versions(
                task_id, version, parent_version, instruction_ref,
                allow_json, deny_json, acceptance_refs_json, source_refs_json,
                digest, created_at
            ) VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                task_id,
                goal_version,
                self.goal["instructionRef"],
                _canonical_json(self.goal["allow"]),
                _canonical_json(self.goal["deny"]),
                _canonical_json(self.goal["acceptanceRefs"]),
                _canonical_json(self.goal["sourceRefs"]),
                goal_digest,
                now_text,
            ),
        )
        if not self.uses_contract:
            freeze_checks(conn, task_id, goal_version, capabilities, self.goal)
        _create_plan_for_goal(
            conn,
            ids=ids,
            sop_registry=sop_registry,
            task_id=task_id,
            goal_version=goal_version,
            goal_digest=goal_digest,
            sop_ref=self.sop_ref,
            created_by=self.creator,
            now_text=now_text,
        )
        conn.execute(
            """
            INSERT INTO nodes(
                node_id, project_id, harness, capability_ref, capabilities_json,
                device_version, last_seen, last_cursor, created_at, updated_at
            ) VALUES (?, ?, ?, ?, '[]', NULL, '', NULL, ?, ?)
            ON CONFLICT(node_id) DO UPDATE SET project_id = excluded.project_id
            WHERE nodes.project_id IS NULL
            """,
            (
                self.node_id,
                self.project_id,
                self.harness,
                self.capability_ref,
                now_text,
                now_text,
            ),
        )
        conn.execute(
            """
            INSERT INTO commands(
                command_id, task_id, kind, expected_phase,
                target_node_id, capability_ref, harness, mode, sop_ref,
                payload_digest, status, created_at, updated_at
            ) VALUES (?, ?, 'START_RUN', ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)
            """,
            (
                command_id,
                task_id,
                TaskPhase.QUEUED.value,
                self.node_id,
                self.capability_ref,
                self.harness,
                self.mode,
                self.sop_ref,
                self.request_digest,
                now_text,
                now_text,
            ),
        )
        write_outbox(
            conn,
            "task",
            task_id,
            "TaskCreated",
            {
                "taskId": task_id,
                "goalVersion": goal_version,
                "commandId": command_id,
                "projectId": self.project_id,
                "creator": self.creator,
                "makerCheckerRequired": self.effective_maker_checker,
                "requiredApprovals": self.effective_required_approvals,
                "approvalPolicy": approval_policy_view(
                    self.effective_maker_checker,
                    self.effective_required_approvals,
                ),
                **(
                    {"issueOrigin": self.issue_record["public"]}
                    if self.issue_record is not None
                    else {}
                ),
                **(
                    {
                        "scenarioPackId": self.scenario_pack["id"],
                        "scenarioPackVersion": self.scenario_pack["version"],
                    }
                    if self.scenario_pack
                    else {}
                ),
            },
            now,
        )
        write_outbox(
            conn,
            "command",
            command_id,
            "CommandQueued",
            {
                "commandId": command_id,
                "taskId": task_id,
                "kind": "START_RUN",
                "targetNodeId": self.node_id,
            },
            now,
        )

        if self.issue_record is not None:
            conn.execute(
                """
                INSERT INTO issue_tasks(
                    provider, repo, issue_number, task_id, project_id,
                    scenario_pack_id, scenario_pack_version, issue_url,
                    issue_title, issue_author, delivery_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self.issue_record["provider"],
                    self.issue_record["repo"],
                    self.issue_record["issueNumber"],
                    task_id,
                    self.project_id,
                    self.resolved_pack_id,
                    self.resolved_pack_version,
                    self.issue_record["issueUrl"],
                    self.issue_record["title"],
                    self.issue_record["author"],
                    self.issue_record["deliveryId"],
                    now_text,
                ),
            )

        result = _SessionTaskCreateResult(
            task_id=task_id,
            goal_version=goal_version,
            task_rev="1",
            phase=TaskPhase.QUEUED.value,
            command_id=command_id,
            development_session=development_session,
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
                _canonical_json(result.to_wire()),
                task_id,
                now_text,
                now_text,
            ),
        )
        if self.issue_record is not None:
            return IssueTaskResult(
                duplicate=False,
                response={
                    "status": "created",
                    "taskId": task_id,
                    "commandId": command_id,
                    "provider": self.issue_record["provider"],
                    "repo": self.issue_record["repo"],
                    "issueNumber": self.issue_record["issueNumber"],
                    "issueUrl": self.issue_record["issueUrl"],
                    "creator": self.creator,
                    "projectId": self.project_id,
                    "nodeId": self.node_id,
                    **(
                        {"developmentSession": development_session}
                        if development_session
                        else {}
                    ),
                    "scenarioPack": (
                        {
                            "id": self.scenario_pack["id"],
                            "version": self.scenario_pack["version"],
                            "name": self.scenario_pack["name"],
                            "riskLevel": self.scenario_pack["riskLevel"],
                            "templateDigest": self.scenario_pack[
                                "templateDigest"
                            ],
                        }
                        if self.scenario_pack is not None
                        else None
                    ),
                    "approvalPolicy": approval_policy_view(
                        self.effective_maker_checker,
                        self.effective_required_approvals,
                    ),
                },
            )
        return result


def prepare_create_task(
    *,
    scenario_pack_registry: ScenarioPackRegistry,
    project_id: str,
    creator: str | None,
    client_task_id: str,
    goal: dict[str, Any],
    node_id: str,
    harness: str,
    mode: str,
    capability_ref: str,
    sop_ref: str,
    idempotency_key: str,
    scenario_pack_id: Any,
    scenario_pack_version: Any,
    approval_policy: Any,
    issue_origin: dict[str, Any] | None,
    delivery_type: Any = None,
    workspace_mode: Any = None,
    development_session: Any = None,
    expected_session_version: Any = None,
) -> CreateTask:
    for name, value in {
        "projectId": project_id,
        "creator": creator,
        "clientTaskId": client_task_id,
        "nodeId": node_id,
        "harness": harness,
        "mode": mode,
        "capabilityRef": capability_ref,
        "sopRef": sop_ref,
        "Idempotency-Key": idempotency_key,
    }.items():
        if not isinstance(value, str) or not value:
            raise ValidationError(f"{name} is required")
    _validate_goal(goal)
    normalized_delivery = _optional_delivery_type(delivery_type)
    normalized_workspace = _optional_workspace_mode(workspace_mode)
    normalized_session = _optional_development_session(development_session)
    if expected_session_version is not None:
        if normalized_session is None:
            raise ValidationError("expectedSessionVersion requires developmentSession")
        expected_session_version = session_operations.validate_version(expected_session_version)
    if (
        normalized_session is not None
        and effective_delivery_type(normalized_delivery, goal) == "analysis"
    ):
        raise ValidationError("developmentSession cannot be used for analysis delivery")
    if normalized_session is not None and normalized_workspace == "isolated_copy":
        raise ValidationError(
            "developmentSession cannot be combined with isolated_copy"
        )
    issue_record = (
        _normalize_issue_origin_input(issue_origin)
        if issue_origin is not None
        else None
    )
    explicit_policy = parse_task_approval_policy(approval_policy)
    explicit_maker_checker = (
        explicit_policy[0] if explicit_policy is not None else None
    )
    explicit_required_approvals = (
        explicit_policy[1] if explicit_policy is not None else None
    )

    scenario_pack = None
    resolved_pack_id: str | None = None
    resolved_pack_version: str | None = None
    effective_maker_checker = (
        explicit_maker_checker if explicit_maker_checker is not None else False
    )
    effective_required_approvals = (
        explicit_required_approvals
        if explicit_required_approvals is not None
        else 1
    )
    if scenario_pack_id is None:
        if scenario_pack_version is not None:
            raise ValidationError(
                "scenarioPackVersion requires scenarioPackId"
            )
    else:
        if (
            not isinstance(scenario_pack_id, str)
            or not scenario_pack_id.strip()
        ):
            raise ValidationError(
                "scenarioPackId must be a non-empty string"
            )
        if "\x00" in scenario_pack_id or len(scenario_pack_id) > 64:
            raise ValidationError(
                "scenarioPackId must be at most 64 characters without NUL"
            )
        if scenario_pack_version is not None:
            if (
                not isinstance(scenario_pack_version, str)
                or not scenario_pack_version.strip()
            ):
                raise ValidationError(
                    "scenarioPackVersion must be a non-empty string"
                )
            if (
                "\x00" in scenario_pack_version
                or len(scenario_pack_version) > 64
            ):
                raise ValidationError(
                    "scenarioPackVersion must be at most 64 characters without NUL"
                )
        pack = scenario_pack_registry.get(scenario_pack_id)
        if pack is None:
            raise NotFound(
                f"scenario pack not found: {scenario_pack_id}"
            )
        requested_version = (
            scenario_pack_version
            if scenario_pack_version is not None
            else pack["version"]
        )
        if requested_version != pack["version"]:
            raise Conflict(
                "SCENARIO_PACK_VERSION_MISMATCH",
                f"scenario pack {pack['id']} is at version "
                f"{pack['version']}, requested {requested_version}",
            )
        resolved_pack_id = pack["id"]
        resolved_pack_version = pack["version"]
        pack_maker_checker = bool(
            pack.get("approvalPolicy", {}).get("makerChecker", False)
        )
        pack_required_approvals = int(
            pack.get("approvalPolicy", {}).get("requiredApprovals", 1)
        )
        if explicit_policy is not None and (
            explicit_maker_checker != pack_maker_checker
            or explicit_required_approvals != pack_required_approvals
        ):
            raise Conflict(
                "APPROVAL_POLICY_CONFLICT",
                f"scenario pack {pack['id']} requires makerChecker="
                f"{str(pack_maker_checker).lower()}, requiredApprovals="
                f"{pack_required_approvals}; request supplied "
                f"makerChecker={str(explicit_maker_checker).lower()}, "
                f"requiredApprovals={explicit_required_approvals}",
            )
        effective_maker_checker = pack_maker_checker
        effective_required_approvals = pack_required_approvals
        scenario_pack = {
            "id": pack["id"],
            "version": pack["version"],
            "name": pack["name"],
            "riskLevel": pack["riskLevel"],
            "templateDigest": pack["templateDigest"],
        }

    digest_payload: dict[str, Any] = {
        "projectId": project_id,
        "creator": creator,
        "clientTaskId": client_task_id,
        "nodeId": node_id,
        "harness": harness,
        "mode": mode,
        "capabilityRef": capability_ref,
        "sopRef": sop_ref,
        "goal": goal,
    }
    if normalized_delivery is not None:
        digest_payload["deliveryType"] = normalized_delivery
    if normalized_workspace is not None:
        digest_payload["workspaceMode"] = normalized_workspace
    if normalized_session is not None:
        digest_payload["developmentSession"] = normalized_session
    if expected_session_version is not None:
        digest_payload["expectedSessionVersion"] = expected_session_version
    if scenario_pack is not None:
        digest_payload["scenarioPackId"] = resolved_pack_id
        digest_payload["scenarioPackVersion"] = resolved_pack_version
    digest_payload["approvalPolicy"] = approval_policy_view(
        effective_maker_checker,
        effective_required_approvals,
    )
    if issue_record is not None:
        digest_payload["issueOrigin"] = {
            "provider": issue_record["provider"],
            "repo": issue_record["repo"],
            "issueNumber": issue_record["issueNumber"],
            "issueUrl": issue_record["issueUrl"],
            "title": issue_record["title"],
            "author": issue_record["author"],
        }
    request_digest = _digest(digest_payload)
    return CreateTask(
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
        issue_record=issue_record,
        scenario_pack=scenario_pack,
        resolved_pack_id=resolved_pack_id,
        resolved_pack_version=resolved_pack_version,
        effective_maker_checker=effective_maker_checker,
        effective_required_approvals=effective_required_approvals,
        request_digest=request_digest,
        delivery_type=normalized_delivery,
        workspace_mode=normalized_workspace,
        development_session=normalized_session,
        expected_session_version=expected_session_version,
    )
