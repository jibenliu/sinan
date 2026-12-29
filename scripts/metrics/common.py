"""Shared constants, UTC helpers and whitelist normalization for metrics_collect.

This module holds the constants, clock/time helpers, canonical JSON/digest,
bounded metric normalization and bounded error emission used by the sibling
``metrics_collect_*`` modules. Every historical module-level name is
re-exported from ``scripts/metrics_collect`` for backwards compatibility.
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
from datetime import datetime, timezone
from typing import Any, Mapping


SCHEMA_VERSION = "1"
COLLECT_SCHEMA = "agentconsistency-metrics-collect/v1"
RANGE_SCHEMA = "agentconsistency-metrics-range/v1"
RETENTION_SCHEMA = "agentconsistency-metrics-retention/v1"
ERROR_SCHEMA = "agentconsistency-metrics-error/v1"
TOOL = "scripts.metrics_collect"
USER_AGENT = "AgentConsistency-MetricsCollector/1.0"
TABLE = "metric_samples"

DEFAULT_BUCKET_SECONDS = 300
MAX_BUCKET_SECONDS = 86400
DEFAULT_INTERVAL_SECONDS = 300.0
MAX_INTERVAL_SECONDS = 86400.0
MAX_RANGE_SECONDS = 366 * 86400
MAX_EXPECTED_BUCKETS = 100000
MAX_MISSING_BUCKETS_LISTED = 200
MAX_WAIT_TREND_ROWS = 1000
MAX_RETENTION_DAYS = 36500
EXIT_OK = 0
EXIT_USAGE = 2
EXIT_ERROR = 3

_COUNT_FIXED_PATHS = (
    ("tasks", "total"),
    ("tasks", "makerCheckerRequired"),
    ("tasks", "last24h"),
    ("tasks", "last7d"),
    ("approvals", "total"),
    ("approvals", "pending"),
    ("approvals", "pendingMakerChecker"),
    ("approvals", "partiallyApproved"),
    ("approvals", "decisions", "total"),
    ("approvals", "decisions", "makerCheckerDecided"),
    ("queue", "length"),
    ("queue", "limit"),
    ("queue", "projectPendingApprovals"),
    ("nodes", "total"),
    ("nodes", "online"),
    ("nodes", "offline"),
    ("controls", "exports"),
    ("controls", "handoffs"),
    ("notifications", "total"),
    ("evidence", "contextManifests"),
    ("evidence", "evidenceBundles"),
    ("evidence", "handoffs"),
    ("audit", "outboxEvents"),
)
_COUNT_MAP_PATHS = (
    ("tasks", "byPhase"),
    ("approvals", "byState"),
    ("approvals", "byKind"),
    ("approvals", "decisions", "byKindChoice"),
    ("controls", "commands", "byKind"),
    ("controls", "commands", "byStatus"),
    ("controls", "steer"),
    ("controls", "takeovers", "byState"),
    ("notifications", "deliveriesByStatus"),
)


# ---------------------------------------------------------------------------
# Small helpers


def _clock_utc_now() -> datetime:
    """Default UTC clock implementation (seconds precision)."""
    return datetime.now(timezone.utc).replace(microsecond=0)


def _utc_now() -> datetime:
    """Patchable UTC clock (seconds precision) for tests.

    ``scripts.test_metrics_collect`` patches ``metrics_collect._utc_now``;
    resolving the facade at call time keeps that patch effective for the
    collection, range, retention and CLI code that lives in sibling modules.
    """
    facade = sys.modules.get("scripts.metrics_collect")
    implementation = (
        getattr(facade, "_utc_now", None) if facade is not None else None
    )
    if implementation is None or implementation is _utc_now:
        return _clock_utc_now()
    return implementation()


def _iso_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso_utc(value: str, *, label: str) -> datetime:
    text = (value or "").strip()
    if not text:
        raise ValueError(f"{label} must be a non-empty ISO-8601 date-time")
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def metrics_digest(metrics: Mapping[str, Any]) -> str:
    """Canonical digest over the whitelisted metrics only (no capturedAt)."""
    return "sha256:" + hashlib.sha256(
        _canonical_json(metrics).encode("utf-8")
    ).hexdigest()


def _count_map(value: Any) -> dict[str, int]:
    if not isinstance(value, dict):
        return {}
    result: dict[str, int] = {}
    for key, item in value.items():
        if (
            isinstance(key, str)
            and isinstance(item, int)
            and not isinstance(item, bool)
            and item >= 0
        ):
            result[key] = item
    return result


def _non_negative_int(value: Any, default: int = 0) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return default


def _number_or_none(value: Any) -> float | int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(value):
        return value
    return None


def _wait_stat(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {"avg": None, "median": None, "sampleCount": 0}
    return {
        "avg": _number_or_none(value.get("avg")),
        "median": _number_or_none(value.get("median")),
        "sampleCount": _non_negative_int(value.get("sampleCount")),
    }


def bucket_start_for(
    moment: datetime, bucket_seconds: int
) -> tuple[str, int]:
    """Return (ISO UTC bucket start, epoch seconds) aligned to UTC epoch."""
    epoch = int(moment.timestamp())
    aligned = (epoch // bucket_seconds) * bucket_seconds
    return (
        datetime.fromtimestamp(aligned, tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
        aligned,
    )


# ---------------------------------------------------------------------------
# Shared bounded error output


def _emit_error(
    message: str,
    *,
    code: str,
    json_output: bool,
    stdout: Any,
    stderr: Any,
) -> None:
    clean = " ".join(str(message).split())[:400]
    if json_output:
        stdout.write(
            json.dumps(
                {
                    "schema": ERROR_SCHEMA,
                    "error": {"code": code, "message": clean},
                },
                ensure_ascii=False,
                sort_keys=True,
            )
            + "\n"
        )
    else:
        stderr.write(f"metrics_collect: {clean}\n")
