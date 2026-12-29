"""Pinned overview shape validation and non-blocking warnings for pilot_check."""

from __future__ import annotations

from typing import Any

from .config import SCHEMA_VERSION


MAX_QUEUE_PREVIEW = 3

OVERVIEW_TOP_LEVEL = (
    "schemaVersion",
    "projectId",
    "generatedAt",
    "access",
    "tasks",
    "approvals",
    "queue",
    "queueLimit",
    "queueTruncated",
    "projectPendingApprovals",
    "nodes",
    "controls",
    "notifications",
    "evidence",
    "audit",
)
OVERVIEW_SECTIONS = (
    "access",
    "tasks",
    "approvals",
    "nodes",
    "controls",
    "notifications",
    "evidence",
    "audit",
)


def _expect_int(value: Any, path: str, errors: list[str]) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        errors.append(f"{path} must be an integer")


def _expect_number_or_null(value: Any, path: str, errors: list[str]) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        errors.append(f"{path} must be a number or null")


def _expect_dict(value: Any, path: str, errors: list[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        errors.append(f"{path} must be an object")
        return {}
    return value


def _expect_list(value: Any, path: str, errors: list[str]) -> list[Any]:
    if not isinstance(value, list):
        errors.append(f"{path} must be an array")
        return []
    return value


def validate_overview_shape(data: Any, project: str) -> tuple[list[str], dict[str, Any]]:
    """Validate the pinned task-103 overview shape; return (errors, summary)."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["response body must be a JSON object"], {}
    for key in OVERVIEW_TOP_LEVEL:
        if key not in data:
            errors.append(f"missing top-level key {key!r}")
    if data.get("schemaVersion") != SCHEMA_VERSION:
        errors.append(f"schemaVersion must be {SCHEMA_VERSION!r}")
    if data.get("projectId") != project:
        errors.append(f"projectId must be {project!r}")
    if not isinstance(data.get("generatedAt"), str) or not data.get("generatedAt"):
        errors.append("generatedAt must be a non-empty string")
    for key in OVERVIEW_SECTIONS:
        if key in data and not isinstance(data[key], dict):
            errors.append(f"{key} must be an object")
    if errors:
        return errors, {}

    access = data["access"]
    if "canApproveMakerChecker" not in access or not isinstance(
        access.get("canApproveMakerChecker"), bool
    ):
        errors.append("access.canApproveMakerChecker must be a boolean")
    if "projectScopedRole" not in access or not (
        access.get("projectScopedRole") is None
        or isinstance(access.get("projectScopedRole"), str)
    ):
        errors.append("access.projectScopedRole must be a string or null")

    tasks = data["tasks"]
    for key in (
        "total",
        "byPhase",
        "makerCheckerRequired",
        "last24h",
        "last7d",
        "scenarioUsage",
    ):
        if key not in tasks:
            errors.append(f"missing tasks.{key}")
    _expect_int(tasks.get("total"), "tasks.total", errors)
    _expect_dict(tasks.get("byPhase"), "tasks.byPhase", errors)
    _expect_int(tasks.get("makerCheckerRequired"), "tasks.makerCheckerRequired", errors)
    _expect_int(tasks.get("last24h"), "tasks.last24h", errors)
    _expect_int(tasks.get("last7d"), "tasks.last7d", errors)
    _expect_list(tasks.get("scenarioUsage"), "tasks.scenarioUsage", errors)

    approvals = data["approvals"]
    for key in (
        "total",
        "byState",
        "byKind",
        "pending",
        "pendingMakerChecker",
        "oldestPendingAgeSeconds",
        "avgPendingAgeSeconds",
        "decisions",
        "waitSeconds",
    ):
        if key not in approvals:
            errors.append(f"missing approvals.{key}")
    _expect_int(approvals.get("total"), "approvals.total", errors)
    _expect_dict(approvals.get("byState"), "approvals.byState", errors)
    _expect_dict(approvals.get("byKind"), "approvals.byKind", errors)
    _expect_int(approvals.get("pending"), "approvals.pending", errors)
    _expect_int(
        approvals.get("pendingMakerChecker"), "approvals.pendingMakerChecker", errors
    )
    _expect_number_or_null(
        approvals.get("oldestPendingAgeSeconds"),
        "approvals.oldestPendingAgeSeconds",
        errors,
    )
    _expect_number_or_null(
        approvals.get("avgPendingAgeSeconds"),
        "approvals.avgPendingAgeSeconds",
        errors,
    )
    decisions = _expect_dict(approvals.get("decisions"), "approvals.decisions", errors)
    if decisions:
        for key in ("total", "byKindChoice", "makerCheckerDecided"):
            if key not in decisions:
                errors.append(f"missing approvals.decisions.{key}")
        _expect_int(decisions.get("total"), "approvals.decisions.total", errors)
        _expect_dict(
            decisions.get("byKindChoice"), "approvals.decisions.byKindChoice", errors
        )
        _expect_int(
            decisions.get("makerCheckerDecided"),
            "approvals.decisions.makerCheckerDecided",
            errors,
        )
    waits = _expect_dict(approvals.get("waitSeconds"), "approvals.waitSeconds", errors)
    if waits:
        for key in ("avg", "median", "sampleCount", "byKind"):
            if key not in waits:
                errors.append(f"missing approvals.waitSeconds.{key}")
        _expect_number_or_null(waits.get("avg"), "approvals.waitSeconds.avg", errors)
        _expect_number_or_null(
            waits.get("median"), "approvals.waitSeconds.median", errors
        )
        _expect_int(waits.get("sampleCount"), "approvals.waitSeconds.sampleCount", errors)
        _expect_dict(waits.get("byKind"), "approvals.waitSeconds.byKind", errors)

    queue = _expect_list(data.get("queue"), "queue", errors)
    _expect_int(data.get("queueLimit"), "queueLimit", errors)
    if not isinstance(data.get("queueTruncated"), bool):
        errors.append("queueTruncated must be a boolean")
    _expect_int(data.get("projectPendingApprovals"), "projectPendingApprovals", errors)
    queue_limit = data.get("queueLimit")
    if (
        isinstance(queue_limit, int)
        and not isinstance(queue_limit, bool)
        and len(queue) > queue_limit
    ):
        errors.append("queue length exceeds queueLimit")
    for index, item in enumerate(queue[:3]):
        if not isinstance(item, dict):
            errors.append(f"queue[{index}] must be an object")

    nodes = data["nodes"]
    for key in ("total", "online", "offline", "items", "truncated"):
        if key not in nodes:
            errors.append(f"missing nodes.{key}")
    _expect_int(nodes.get("total"), "nodes.total", errors)
    _expect_int(nodes.get("online"), "nodes.online", errors)
    _expect_int(nodes.get("offline"), "nodes.offline", errors)
    _expect_list(nodes.get("items"), "nodes.items", errors)
    if not isinstance(nodes.get("truncated"), bool):
        errors.append("nodes.truncated must be a boolean")

    controls = data["controls"]
    commands = _expect_dict(controls.get("commands"), "controls.commands", errors)
    if commands:
        for key in ("byKind", "byStatus"):
            if key not in commands:
                errors.append(f"missing controls.commands.{key}")
        _expect_dict(commands.get("byKind"), "controls.commands.byKind", errors)
        _expect_dict(commands.get("byStatus"), "controls.commands.byStatus", errors)
    steer = _expect_dict(controls.get("steer"), "controls.steer", errors)
    if steer:
        for key in ("total", "APPLIED", "REJECTED", "UNSUPPORTED", "UNKNOWN"):
            if key not in steer:
                errors.append(f"missing controls.steer.{key}")
            _expect_int(steer.get(key), f"controls.steer.{key}", errors)
    takeovers = _expect_dict(controls.get("takeovers"), "controls.takeovers", errors)
    if takeovers:
        for key in ("total", "byState", "failed", "claimed"):
            if key not in takeovers:
                errors.append(f"missing controls.takeovers.{key}")
        _expect_int(takeovers.get("total"), "controls.takeovers.total", errors)
        _expect_dict(takeovers.get("byState"), "controls.takeovers.byState", errors)
        _expect_int(takeovers.get("failed"), "controls.takeovers.failed", errors)
        _expect_int(takeovers.get("claimed"), "controls.takeovers.claimed", errors)
    for key in ("exports", "handoffs"):
        if key not in controls:
            errors.append(f"missing controls.{key}")
        _expect_int(controls.get(key), f"controls.{key}", errors)

    notifications = data["notifications"]
    for key in ("total", "deliveriesByStatus"):
        if key not in notifications:
            errors.append(f"missing notifications.{key}")
    _expect_int(notifications.get("total"), "notifications.total", errors)
    deliveries = _expect_dict(
        notifications.get("deliveriesByStatus"),
        "notifications.deliveriesByStatus",
        errors,
    )
    if deliveries:
        for key in ("PENDING", "RETRY", "SENT", "FAILED"):
            if key not in deliveries:
                errors.append(f"missing notifications.deliveriesByStatus.{key}")
            _expect_int(
                deliveries.get(key),
                f"notifications.deliveriesByStatus.{key}",
                errors,
            )

    evidence = data["evidence"]
    for key in ("contextManifests", "evidenceBundles", "handoffs"):
        if key not in evidence:
            errors.append(f"missing evidence.{key}")
        _expect_int(evidence.get(key), f"evidence.{key}", errors)

    audit = data["audit"]
    if "outboxEvents" not in audit:
        errors.append("missing audit.outboxEvents")
    _expect_int(audit.get("outboxEvents"), "audit.outboxEvents", errors)

    if errors:
        return errors, {}
    summary = {
        "generatedAt": data["generatedAt"],
        "tasks": {
            "total": tasks["total"],
            "byPhase": tasks["byPhase"],
            "makerCheckerRequired": tasks["makerCheckerRequired"],
            "last24h": tasks["last24h"],
            "last7d": tasks["last7d"],
            "scenarioUsage": tasks["scenarioUsage"],
        },
        "approvals": {
            "total": approvals["total"],
            "pending": approvals["pending"],
            "pendingMakerChecker": approvals["pendingMakerChecker"],
            "oldestPendingAgeSeconds": approvals["oldestPendingAgeSeconds"],
            "avgPendingAgeSeconds": approvals["avgPendingAgeSeconds"],
            "waitSeconds": approvals["waitSeconds"],
            "decisions": decisions,
        },
        "queue": {
            "length": len(queue),
            "limit": data["queueLimit"],
            "truncated": data["queueTruncated"],
            "projectPendingApprovals": data["projectPendingApprovals"],
            "preview": [
                {
                    "approvalId": item.get("approvalId"),
                    "taskId": item.get("taskId"),
                    "kind": item.get("kind"),
                    "state": item.get("state"),
                    "makerCheckerRequired": item.get("makerCheckerRequired"),
                    "ageSeconds": item.get("ageSeconds"),
                    "remainingSeconds": item.get("remainingSeconds"),
                    "expiresAt": item.get("expiresAt"),
                }
                for item in queue[:MAX_QUEUE_PREVIEW]
                if isinstance(item, dict)
            ],
        },
        "nodes": {
            "total": nodes["total"],
            "online": nodes["online"],
            "offline": nodes["offline"],
            "truncated": nodes["truncated"],
        },
        "controls": {
            "commands": commands,
            "steer": steer,
            "takeovers": takeovers,
            "exports": controls["exports"],
            "handoffs": controls["handoffs"],
        },
        "notifications": {
            "total": notifications["total"],
            "deliveriesByStatus": deliveries,
        },
        "evidence": {
            "contextManifests": evidence["contextManifests"],
            "evidenceBundles": evidence["evidenceBundles"],
            "handoffs": evidence["handoffs"],
        },
        "audit": {"outboxEvents": audit["outboxEvents"]},
        "access": {
            "canApproveMakerChecker": access["canApproveMakerChecker"],
            "projectScopedRole": access["projectScopedRole"],
        },
    }
    return [], summary


def _overview_warnings(summary: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    tasks = summary["tasks"]
    approvals = summary["approvals"]
    queue = summary["queue"]
    nodes = summary["nodes"]
    notifications = summary["notifications"]
    if tasks["total"] == 0:
        warnings.append("no tasks in project yet (zero baseline)")
    if approvals["pending"] == 0:
        warnings.append("no pending approvals at snapshot")
    if queue["projectPendingApprovals"] > queue["length"]:
        warnings.append(
            f"project has {queue['projectPendingApprovals']} pending approval(s) "
            f"but {queue['length']} are actionable in this actor's queue "
            "(queue filtered by access/actionability; verify approver/project access)"
        )
    if queue["truncated"]:
        warnings.append(
            f"actionable queue truncated at limit {queue['limit']}"
        )
    if nodes["offline"] > 0:
        warnings.append(f"{nodes['offline']} node(s) offline at snapshot")
    if notifications["total"] == 0:
        warnings.append(
            "no notification deliveries recorded (optional notifier may be disabled or no approval events yet)"
        )
    failed = int(notifications["deliveriesByStatus"].get("FAILED", 0))
    if failed > 0:
        warnings.append(f"{failed} notification delivery(ies) in FAILED state")
    return warnings
