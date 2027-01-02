"""Shared command, approval, evidence and projection limits."""

from __future__ import annotations

import re

from node.core.domain.model import TaskPhase


LEASE_SECONDS = 45
CONSUMPTION_WINDOW_SECONDS = 60
ACCEPTANCE_APPROVAL_TTL_SECONDS = 15 * 60

# P4 task-level control commands. HOLD_WORKFLOW and approval-bound commands
# (START_RUN, CORRECT, RETURN_FOR_REVISION) are deliberately not in this set:
# corrections must still be started through A3.
CONTROL_COMMAND_KINDS = frozenset(
    {"REQUEST_STOP", "CANCEL_RUN", "REQUEST_REPLAN", "STEER_RUN"}
)

STEER_RUN_KIND = "STEER_RUN"
MAX_STEER_INSTRUCTION_CHARS = 4000
STEER_ALLOWED_PHASES = frozenset(
    {
        TaskPhase.PREPARING.value,
        TaskPhase.CORRECTING.value,
        TaskPhase.RUNNING.value,
    }
)

# P6 explicit same-node run takeover (F25). Only idle/safe phases are
# eligible; active turn phases must be stopped first.
MAX_TAKEOVER_REASON_CHARS = 1000
TAKEOVER_SAFE_PHASES = frozenset(
    {
        TaskPhase.HOLDING.value,
        TaskPhase.WAITING_DECISION.value,
        TaskPhase.AWAITING_ACCEPTANCE.value,
    }
)
TAKEOVER_ACTIVE_TURN_PHASES = frozenset(
    {
        TaskPhase.PREPARING.value,
        TaskPhase.CORRECTING.value,
        TaskPhase.RUNNING.value,
    }
)

# Cross-node takeover / workspace bundle relay.
EXPORT_WORKSPACE_KIND = "EXPORT_WORKSPACE"
RETRY_OUTPUT_APPLY_KIND = "RETRY_OUTPUT_APPLY"
TAKEOVER_STATES = frozenset(
    {"EXPORT_PENDING", "READY", "CLAIMED", "FAILED"}
)
DEFAULT_NODE_ONLINE_WINDOW_SECONDS = 120
DEFAULT_TAKEOVER_BUNDLE_MAX_BYTES = 8 * 1024 * 1024
MAX_TAKEOVER_ERROR_CHARS = 1000

# Commercialization Round 4: read-only project management overview.
OVERVIEW_PROJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
OVERVIEW_QUEUE_LIMIT = 20
OVERVIEW_NODE_LIMIT = 64
OVERVIEW_TASK_PHASES = tuple(phase.value for phase in TaskPhase)
OVERVIEW_APPROVAL_STATES = ("PENDING", "DECIDED", "EXPIRED", "SUPERSEDED")
OVERVIEW_APPROVAL_KINDS = ("CORRECTION", "FINAL")
OVERVIEW_APPROVAL_CHOICES = (
    "CORRECTION:CORRECT",
    "CORRECTION:REPLAN",
    "CORRECTION:REQUEST_REVISION",
    "CORRECTION:CANCEL",
    "FINAL:ACCEPT",
    "FINAL:RETURN",
)
OVERVIEW_COMMAND_KINDS = (
    "START_RUN",
    "CORRECT",
    "RETURN_FOR_REVISION",
    "REQUEST_STOP",
    "CANCEL_RUN",
    "REQUEST_REPLAN",
    "STEER_RUN",
    "EXPORT_WORKSPACE",
)
OVERVIEW_COMMAND_STATUSES = (
    "PENDING",
    "DELIVERED",
    "ACCEPTED",
    "APPLIED",
    "REJECTED",
    "EXPIRED",
    "UNKNOWN",
)
OVERVIEW_STEER_STATUSES = ("APPLIED", "REJECTED", "UNSUPPORTED", "UNKNOWN")
OVERVIEW_TAKEOVER_STATES = (
    "EXPORT_PENDING",
    "READY",
    "CLAIMED",
    "FAILED",
)
OVERVIEW_NOTIFICATION_STATUSES = ("PENDING", "RETRY", "SENT", "FAILED")
OVERVIEW_WAIT_KINDS = ("CORRECTION", "FINAL")
APPROVAL_POSITIVE_CHOICES = {
    "CORRECTION": "CORRECT",
    "FINAL": "ACCEPT",
}
APPROVAL_REQUIRED_MIN = 1
APPROVAL_REQUIRED_MAX = 5


# Control receipt/status sets used by the STOPPING retry path. A retry is only
# allowed when no control command is still in flight and the latest control
# either does not exist or ended in a non-confirming terminal status.
IN_FLIGHT_CONTROL_STATUSES = frozenset({"PENDING", "DELIVERED", "ACCEPTED"})
DEGRADED_CONTROL_STATUSES = frozenset(
    {"UNSUPPORTED", "REJECTED", "UNKNOWN", "EXPIRED"}
)

# Commands that execute one harness turn. If a stop is requested while one of
# these turns is in flight, its receipt is recorded without moving the task out
# of STOPPING (or reopening a task already CANCELLED by the later stop receipt).
IN_FLIGHT_TURN_COMMAND_KINDS = frozenset(
    {"START_RUN", "CORRECT", "RETURN_FOR_REVISION", "REWORK_CANDIDATE"}
)
INTERRUPTED_TURN_TASK_PHASES = frozenset(
    {TaskPhase.STOPPING.value, TaskPhase.CANCELLED.value}
)

# D4 receipt statuses. UNSUPPORTED is the explicit degraded receipt for a
# control command that the node cannot honour natively (for example turn
# cancellation without a concurrent turn controller). It is recorded as the
# command status and never treated as a confirmed stop or replan.
RECEIPT_STATUSES = frozenset({"APPLIED", "REJECTED", "UNKNOWN", "UNSUPPORTED"})
TERMINAL_COMMAND_STATUSES = frozenset(
    {"APPLIED", "REJECTED", "EXPIRED", "UNKNOWN", "UNSUPPORTED"}
)

CONTEXT_MANIFEST_REQUIRED_FIELDS = (
    "goalVersion",
    "planRef",
    "p0Digest",
    "includedEvidence",
    "omittedEntries",
    "summarySources",
    "renderer",
    "tokenEstimate",
)
CONTEXT_MANIFEST_ALLOWED_FIELDS = frozenset(
    set(CONTEXT_MANIFEST_REQUIRED_FIELDS) | {"createdAt"}
)
CONTEXT_MANIFEST_INCLUDED_KINDS = frozenset(
    {"GOAL", "CONSTRAINT", "EVIDENCE", "HISTORY", "POLICY"}
)
CONTEXT_MANIFEST_OMISSION_REASONS = frozenset(
    {"BUDGET", "PRIORITY", "DEDUPLICATION", "EXPIRED", "UNSAFE"}
)


REQUIRED_CORRECTION_BOUND_FACTS = frozenset(
    {
        "taskId",
        "runId",
        "nodeId",
        "epoch",
        "goalVersion",
        "planRef",
        "workspaceRev",
        "decisionRef",
        "originalActionDigest",
        "replacementPlanDigest",
        "capabilityRef",
        "allowedChoiceSet",
        "expiresAt",
    }
)

REQUIRED_FINAL_BOUND_FACTS = frozenset(
    {
        "taskId",
        "runId",
        "artifactRef",
        "bundleId",
        "workspaceRev",
        "goalVersion",
        "verifierVersion",
        "expiresAt",
    }
)

# 1.1 approval preview contract (advisory UI/audit snapshot only). The
# coordinator validates the preview and copies it into FINAL approval
# boundFacts; A4 still revalidates boundDigest + observedWorkspaceRev.
WORKSPACE_PREVIEW_SCHEMA_VERSION = "1"
MAX_WORKSPACE_PREVIEW_BYTES = 64 * 1024
MAX_WORKSPACE_PREVIEW_FILES = 64
MAX_WORKSPACE_PREVIEW_PATH_CHARS = 512
MAX_WORKSPACE_PREVIEW_BASELINE_CHARS = 256
MAX_WORKSPACE_PREVIEW_REDACTION_ITEMS = 16
MAX_WORKSPACE_PREVIEW_REDACTION_CHARS = 128
WORKSPACE_PREVIEW_FILE_STATUSES = frozenset(
    {"ADDED", "MODIFIED", "DELETED", "RENAMED"}
)
WORKSPACE_PREVIEW_REQUIRED_FIELDS = frozenset(
    {
        "schemaVersion",
        "workspaceRev",
        "generatedAt",
        "files",
        "fileCount",
        "truncated",
    }
)
WORKSPACE_PREVIEW_ALLOWED_FIELDS = WORKSPACE_PREVIEW_REQUIRED_FIELDS | frozenset(
    {"baselineDigest", "previewDigest", "redactions"}
)
WORKSPACE_PREVIEW_FILE_REQUIRED_FIELDS = frozenset(
    {
        "path",
        "status",
        "additions",
        "deletions",
        "binary",
        "protected",
        "outsideAllow",
    }
)
WORKSPACE_PREVIEW_FILE_ALLOWED_FIELDS = (
    WORKSPACE_PREVIEW_FILE_REQUIRED_FIELDS | frozenset({"truncated", "diff"})
)
PREVIEW_DIGEST_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")

# 1.1 run handoff: bounded, deterministic summary stored for each new run
# created by START_RUN claim when the task has prior run(s).
MAX_RUN_HANDOFF_SUMMARY_BYTES = 32 * 1024
MAX_HANDOFF_APPROVALS = 16
MAX_HANDOFF_MANIFEST_DIGESTS = 32
MAX_HANDOFF_UNRESOLVED_EFFECTS = 32
MAX_HANDOFF_MISSING_ASSERTIONS = 16
MAX_HANDOFF_REF_CHARS = 160
MAX_HANDOFF_INSTRUCTION_REF_CHARS = 256
