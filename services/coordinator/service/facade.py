"""Internal assembly module for the ``services.coordinator.service`` facade.

This module holds the heavy part of the historical ``service.py`` module:
imports of acceptance/operations/queries, the split service mixins and the
:class:`TaskService` definition. The package ``__init__`` imports the
dependency-light leaf modules eagerly and loads this module lazily on first
attribute access, so internal modules can import ``service.types``,
``service.values`` or ``service.rules`` without triggering an import cycle.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable
from dataclasses import replace
from datetime import timezone
from typing import Any

from node.core.domain.model import Task, TaskPhase, TaskStateError, TaskStateMachine

from ..acceptance.mode import require_legacy
from ..acceptance.service import AcceptanceService
from ..approval_policy import (
    _task_maker_checker,
    approval_policy_view,
    parse_task_approval_policy,
)
from ..github_intake import PROVIDER as GITHUB_PROVIDER
from ..goal_compiler import (
    CompileValidationError,
    compile_goal as compile_goal_candidate,
)
from ..operations import (
    bundles,
    consumption,
    control,
    creation,
    decisions,
    devices,
    events as run_events,
    goals,
    leases,
    manifests,
    opening,
    projects as project_operations,
    receipts,
    relay,
    sessions as development_session_ops,
    takeover,
)
from ..operations.outbox import _insert_outbox
from ..queries import (
    approvals,
    commands,
    evidence,
    issues,
    nodes,
    overview,
    projects as project_queries,
    sessions as development_session_queries,
    sops,
    tasks,
)
from ..evidence_content import CONTENT_REF_PATTERN
from ..scenario_packs import (
    ScenarioPackRegistry,
    load_registry_from_env,
    load_scenario_packs,
)
from .rules import (
    ACCEPTANCE_APPROVAL_TTL_SECONDS,
    APPROVAL_POSITIVE_CHOICES,
    APPROVAL_REQUIRED_MAX,
    APPROVAL_REQUIRED_MIN,
    CONSUMPTION_WINDOW_SECONDS,
    CONTEXT_MANIFEST_ALLOWED_FIELDS,
    CONTEXT_MANIFEST_INCLUDED_KINDS,
    CONTEXT_MANIFEST_OMISSION_REASONS,
    CONTEXT_MANIFEST_REQUIRED_FIELDS,
    CONTROL_COMMAND_KINDS,
    DEFAULT_NODE_ONLINE_WINDOW_SECONDS,
    DEFAULT_TAKEOVER_BUNDLE_MAX_BYTES,
    DEGRADED_CONTROL_STATUSES,
    EXPORT_WORKSPACE_KIND,
    INTERRUPTED_TURN_TASK_PHASES,
    IN_FLIGHT_CONTROL_STATUSES,
    IN_FLIGHT_TURN_COMMAND_KINDS,
    LEASE_SECONDS,
    MAX_HANDOFF_APPROVALS,
    MAX_HANDOFF_INSTRUCTION_REF_CHARS,
    MAX_HANDOFF_MANIFEST_DIGESTS,
    MAX_HANDOFF_MISSING_ASSERTIONS,
    MAX_HANDOFF_REF_CHARS,
    MAX_HANDOFF_UNRESOLVED_EFFECTS,
    MAX_RUN_HANDOFF_SUMMARY_BYTES,
    MAX_STEER_INSTRUCTION_CHARS,
    MAX_TAKEOVER_ERROR_CHARS,
    MAX_TAKEOVER_REASON_CHARS,
    MAX_WORKSPACE_PREVIEW_BASELINE_CHARS,
    MAX_WORKSPACE_PREVIEW_BYTES,
    MAX_WORKSPACE_PREVIEW_FILES,
    MAX_WORKSPACE_PREVIEW_PATH_CHARS,
    MAX_WORKSPACE_PREVIEW_REDACTION_CHARS,
    MAX_WORKSPACE_PREVIEW_REDACTION_ITEMS,
    OVERVIEW_APPROVAL_CHOICES,
    OVERVIEW_APPROVAL_KINDS,
    OVERVIEW_APPROVAL_STATES,
    OVERVIEW_COMMAND_KINDS,
    OVERVIEW_COMMAND_STATUSES,
    OVERVIEW_NODE_LIMIT,
    OVERVIEW_NOTIFICATION_STATUSES,
    OVERVIEW_PROJECT_RE,
    OVERVIEW_QUEUE_LIMIT,
    OVERVIEW_STEER_STATUSES,
    OVERVIEW_TAKEOVER_STATES,
    OVERVIEW_TASK_PHASES,
    OVERVIEW_WAIT_KINDS,
    PREVIEW_DIGEST_PATTERN,
    RECEIPT_STATUSES,
    REQUIRED_CORRECTION_BOUND_FACTS,
    REQUIRED_FINAL_BOUND_FACTS,
    STEER_ALLOWED_PHASES,
    STEER_RUN_KIND,
    TAKEOVER_ACTIVE_TURN_PHASES,
    TAKEOVER_SAFE_PHASES,
    TAKEOVER_STATES,
    TERMINAL_COMMAND_STATUSES,
    WORKSPACE_PREVIEW_ALLOWED_FIELDS,
    WORKSPACE_PREVIEW_FILE_ALLOWED_FIELDS,
    WORKSPACE_PREVIEW_FILE_REQUIRED_FIELDS,
    WORKSPACE_PREVIEW_FILE_STATUSES,
    WORKSPACE_PREVIEW_REQUIRED_FIELDS,
    WORKSPACE_PREVIEW_SCHEMA_VERSION,
)
from .types import (
    ClaimResult,
    Clock,
    Conflict,
    Expired,
    Forbidden,
    IdGenerator,
    IssueTaskResult,
    KeyReused,
    NotFound,
    Principal,
    ReceiptResult,
    SequenceIdGenerator,
    ServiceError,
    SystemClock,
    TaskAlreadyExists,
    TaskCreateResult,
    Unsupported,
    UuidIdGenerator,
    ValidationError,
)
from .values import _digest, _iso
from ..sops import (
    TASK_ID_PATTERN as SOP_TASK_ID_PATTERN,
    SopRegistry,
    SopValidationError,
    load_builtin_sops,
    seed_builtin_sops,
)

# Split implementation mixins and moved helpers. The package facade re-exports
# these names lazily from this module, keeping the historical
# ``services.coordinator.service`` namespace intact (approver parsing, env
# helpers and TaskService's private helpers).
from .approval_auth import (
    _APPROVER_ENTRY_CHARS_RE,
    _APPROVER_PROJECT_RE,
    APPROVER_SUBJECTS_ENV,
    MAX_APPROVER_ENTRY_CHARS,
    MAX_APPROVER_ENTRIES,
    ApprovalAuthMixin,
    parse_approver_subjects,
)
from .commands import CommandMixin
from .common import _env_positive_int
from .platform import PlatformMixin
from .projects import ProjectsMixin
from .tasks import TaskLifecycleMixin


class TaskService(
    ApprovalAuthMixin,
    CommandMixin,
    TaskLifecycleMixin,
    ProjectsMixin,
    PlatformMixin,
):
    """Task/command service facade over the split service mixins."""

    def __init__(
        self,
        store: Any,
        *,
        clock: Clock | None = None,
        ids: IdGenerator | None = None,
        enforce_device_scope: bool = False,
        enforce_pairing_identity: bool = False,
        node_online_window_seconds: int | None = None,
        takeover_bundle_max_bytes: int | None = None,
        scenario_pack_registry: ScenarioPackRegistry | None = None,
        scenario_packs_dir: str | os.PathLike[str] | None = None,
        approver_subjects: str | Iterable[str] | None = None,
        acceptance_projects: dict[str, Any] | None = None,
    ) -> None:
        if node_online_window_seconds is None:
            node_online_window_seconds = _env_positive_int(
                (
                    "AC_NODE_ONLINE_WINDOW_SECONDS",
                    "AC_NODE_ONLINE_SECONDS",
                    "AC_TAKEOVER_TARGET_ONLINE_SECONDS",
                ),
                DEFAULT_NODE_ONLINE_WINDOW_SECONDS,
            )
        if takeover_bundle_max_bytes is None:
            takeover_bundle_max_bytes = _env_positive_int(
                (
                    "AC_TAKEOVER_BUNDLE_MAX_BYTES",
                    "AC_TAKEOVER_MAX_BUNDLE_BYTES",
                    "AC_WORKSPACE_BUNDLE_MAX_BYTES",
                ),
                DEFAULT_TAKEOVER_BUNDLE_MAX_BYTES,
            )
        if (
            isinstance(node_online_window_seconds, bool)
            or not isinstance(node_online_window_seconds, int)
            or node_online_window_seconds <= 0
        ):
            raise ValueError("node_online_window_seconds must be a positive integer")
        if (
            isinstance(takeover_bundle_max_bytes, bool)
            or not isinstance(takeover_bundle_max_bytes, int)
            or takeover_bundle_max_bytes <= 0
        ):
            raise ValueError("takeover_bundle_max_bytes must be a positive integer")
        self.store = store
        self.clock = clock or SystemClock()
        self.ids = ids or UuidIdGenerator()
        self.enforce_device_scope = enforce_device_scope
        self.enforce_pairing_identity = enforce_pairing_identity
        self.node_online_window_seconds = node_online_window_seconds
        self.takeover_bundle_max_bytes = takeover_bundle_max_bytes
        if scenario_pack_registry is not None:
            self.scenario_pack_registry = scenario_pack_registry
        elif scenario_packs_dir is not None:
            self.scenario_pack_registry = load_scenario_packs(
                scenario_packs_dir
            )
        else:
            self.scenario_pack_registry = load_registry_from_env()
        self.approver_subjects = parse_approver_subjects(approver_subjects)
        try:
            self.sop_registry: SopRegistry = load_builtin_sops()
        except SopValidationError as error:
            raise ValueError(
                f"invalid built-in SOP definitions: {error}"
            ) from error
        # Seed built-in immutable SOP versions at startup when migration 019
        # is present (old DBs read without 019 stay safe/empty).
        if self.store.query_all(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'sop_versions'"
        ):
            try:
                with self.store.transaction() as conn:
                    seed_builtin_sops(
                        conn,
                        self.sop_registry,
                        now_text=_iso(self.clock.now()),
                    )
            except SopValidationError as error:
                raise RuntimeError(
                    f"SOP seed failed closed: {error}"
                ) from error
        self.acceptance = AcceptanceService(self, acceptance_projects or {})


# Preserve the historical module path for the public class. TaskService used to
# be defined directly in the flat ``services.coordinator.service`` module; the
# package facade keeps that identity for repr/introspection/pickling parity.
TaskService.__module__ = "services.coordinator.service"
