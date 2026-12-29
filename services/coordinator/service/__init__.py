"""Coordinator task/command service facade.

TaskService resolves identities and owns the transaction for each request.
Read projections use queries/. Write handlers in operations/ receive the
active connection, access checks and outbox writer from this facade.

The implementation is split by responsibility across submodules of this
package:

- ``service.approval_auth``: approver subjects, roles and authorization;
- ``service.tasks``: task lifecycle, takeover and task-scoped reads;
- ``service.commands``: commands, receipts and approval decisions;
- ``service.projects``: projects, nodes, development sessions and devices;
- ``service.platform``: scenario packs, SOPs, goal compile and node ingest;
- ``service.common``: environment parsing and outbox forwarding;
- ``service.rules``, ``service.types`` and ``service.values``: constants,
  result/exception types and pure value helpers shared with queries/,
  operations/ and acceptance/.

The leaf modules are imported eagerly so internal modules can import
``services.coordinator.service.types``/``values``/``rules`` without pulling in
the heavy facade. ``TaskService`` and the historical result, exception,
constant, policy and helper names are assembled in ``service.facade`` and
exposed from this package either eagerly (leaf names) or lazily on first
access, preserving the historical ``services.coordinator.service`` import
surface (including ``TaskService.__module__``).
"""

from __future__ import annotations

import importlib

from node.core.domain.model import Task, TaskPhase, TaskStateError, TaskStateMachine

from .common import _env_positive_int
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


def _load_facade():
    """Import the heavy assembly module once, on first facade access."""
    return importlib.import_module(".facade", __name__)


def __getattr__(name: str):
    """Resolve heavy historical names from ``service.facade`` on demand."""
    facade = _load_facade()
    try:
        value = getattr(facade, name)
    except AttributeError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """Include lazily exposed facade names in module introspection."""
    names = set(globals())
    try:
        names.update(vars(_load_facade()))
    except Exception:  # pragma: no cover - defensive during partial imports
        pass
    return sorted(name for name in names if not name.startswith("__"))
