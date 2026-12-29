"""Whitelist metrics builder and read-only Q8 overview fetch for metrics_collect.

``build_metrics`` turns a validated overview into the privacy-whitelisted
metrics object; ``fetch_overview`` GETs the pinned overview shape through
``scripts.pilot_check`` without following redirects or leaking credentials.
"""

from __future__ import annotations

from typing import Any, Mapping
from urllib.parse import quote

from scripts import pilot_check
from .common import (
    USER_AGENT,
    _count_map,
    _non_negative_int,
    _number_or_none,
    _wait_stat,
)


def build_metrics(data: Mapping[str, Any]) -> dict[str, Any]:
    """Build the privacy-whitelisted metrics object from validated overview.

    Deliberately omits: queue item previews / IDs, access role & capabilities,
    scenario usage names, raw goal/instruction/reason/boundFacts/evidence and
    any actor-level detail. Only numeric counts, aggregates and bounded maps
    of counts/waits are retained.
    """
    tasks = data["tasks"]
    approvals = data["approvals"]
    decisions = approvals["decisions"]
    waits = approvals["waitSeconds"]
    queue = data["queue"]
    nodes = data["nodes"]
    controls = data["controls"]
    commands = controls["commands"]
    steer = controls["steer"]
    takeovers = controls["takeovers"]
    notifications = data["notifications"]
    evidence = data["evidence"]
    audit = data["audit"]

    wait_by_kind = {
        str(kind): _wait_stat(stats)
        for kind, stats in sorted((waits.get("byKind") or {}).items())
    }
    return {
        "tasks": {
            "total": _non_negative_int(tasks.get("total")),
            "byPhase": _count_map(tasks.get("byPhase")),
            "makerCheckerRequired": _non_negative_int(
                tasks.get("makerCheckerRequired")
            ),
            "last24h": _non_negative_int(tasks.get("last24h")),
            "last7d": _non_negative_int(tasks.get("last7d")),
        },
        "approvals": {
            "total": _non_negative_int(approvals.get("total")),
            "byState": _count_map(approvals.get("byState")),
            "byKind": _count_map(approvals.get("byKind")),
            "pending": _non_negative_int(approvals.get("pending")),
            "pendingMakerChecker": _non_negative_int(
                approvals.get("pendingMakerChecker")
            ),
            "partiallyApproved": _non_negative_int(
                approvals.get("partiallyApproved")
            ),
            "oldestPendingAgeSeconds": _number_or_none(
                approvals.get("oldestPendingAgeSeconds")
            ),
            "avgPendingAgeSeconds": _number_or_none(
                approvals.get("avgPendingAgeSeconds")
            ),
            "decisions": {
                "total": _non_negative_int(decisions.get("total")),
                "byKindChoice": _count_map(decisions.get("byKindChoice")),
                "makerCheckerDecided": _non_negative_int(
                    decisions.get("makerCheckerDecided")
                ),
            },
            "waitSeconds": {
                "avg": _number_or_none(waits.get("avg")),
                "median": _number_or_none(waits.get("median")),
                "sampleCount": _non_negative_int(waits.get("sampleCount")),
                "byKind": wait_by_kind,
            },
        },
        "queue": {
            "length": len(queue) if isinstance(queue, list) else 0,
            "limit": _non_negative_int(data.get("queueLimit")),
            "truncated": bool(data.get("queueTruncated")),
            "projectPendingApprovals": _non_negative_int(
                data.get("projectPendingApprovals")
            ),
        },
        "nodes": {
            "total": _non_negative_int(nodes.get("total")),
            "online": _non_negative_int(nodes.get("online")),
            "offline": _non_negative_int(nodes.get("offline")),
            "truncated": bool(nodes.get("truncated")),
        },
        "controls": {
            "commands": {
                "byKind": _count_map(commands.get("byKind")),
                "byStatus": _count_map(commands.get("byStatus")),
            },
            "steer": {
                "total": _non_negative_int(steer.get("total")),
                "APPLIED": _non_negative_int(steer.get("APPLIED")),
                "REJECTED": _non_negative_int(steer.get("REJECTED")),
                "UNSUPPORTED": _non_negative_int(
                    steer.get("UNSUPPORTED")
                ),
                "UNKNOWN": _non_negative_int(steer.get("UNKNOWN")),
            },
            "takeovers": {
                "total": _non_negative_int(takeovers.get("total")),
                "byState": _count_map(takeovers.get("byState")),
                "failed": _non_negative_int(takeovers.get("failed")),
                "claimed": _non_negative_int(takeovers.get("claimed")),
            },
            "exports": _non_negative_int(controls.get("exports")),
            "handoffs": _non_negative_int(controls.get("handoffs")),
        },
        "notifications": {
            "total": _non_negative_int(notifications.get("total")),
            "deliveriesByStatus": _count_map(
                notifications.get("deliveriesByStatus")
            ),
        },
        "evidence": {
            "contextManifests": _non_negative_int(
                evidence.get("contextManifests")
            ),
            "evidenceBundles": _non_negative_int(
                evidence.get("evidenceBundles")
            ),
            "handoffs": _non_negative_int(evidence.get("handoffs")),
        },
        "audit": {
            "outboxEvents": _non_negative_int(audit.get("outboxEvents"))
        },
    }


# ---------------------------------------------------------------------------
# Overview fetch + shape validation


def fetch_overview(
    options: "pilot_check.Options",
) -> tuple[dict[str, Any] | None, str | None]:
    """GET + validate Q8 overview; return (data, error_message) without secrets."""
    path = (
        f"/v1/projects/{quote(options.project, safe='')}/overview"
    )
    headers = dict(options.identity_headers())
    headers["User-Agent"] = USER_AGENT
    response = pilot_check._http_get(
        options.coordinator, path, headers, options.timeout
    )
    if response.network_error:
        message = pilot_check._error_summary(response)
        return None, message
    if response.status != 200:
        message = pilot_check._error_summary(response)
        if response.status in (401, 403):
            message += (
                "; use the same identity modes as pilot_check "
                "(--actor/--projects/--roles, --dev --actor or --token)"
            )
        elif 300 <= (response.status or 0) < 400:
            message += "; redirects are not followed"
        return None, message
    if response.json_error:
        return None, f"HTTP 200 but {response.json_error}"
    errors, _summary = pilot_check.validate_overview_shape(
        response.json_body, options.project
    )
    if errors:
        preview = "; ".join(errors[:3])
        return None, f"overview schema mismatch: {preview}"
    if not isinstance(response.json_body, dict):
        return None, "overview response body must be a JSON object"
    data = response.json_body
    # Defensive: the pinned shape requires these numeric containers; reject
    # anything else before building a snapshot.
    if not isinstance(data.get("tasks"), dict) or not isinstance(
        data.get("approvals"), dict
    ):
        return None, "overview schema mismatch: missing metrics sections"
    return data, None
