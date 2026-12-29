"""Command kinds, delivery states and stable local keys shared with the runner."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Mapping


CONTROL_COMMAND_KINDS = frozenset(
    {"REQUEST_STOP", "CANCEL_RUN", "REQUEST_REPLAN"}
)
EXPORT_WORKSPACE_KIND = "EXPORT_WORKSPACE"
RETRY_OUTPUT_APPLY_KIND = "RETRY_OUTPUT_APPLY"
STEER_RUN_KIND = "STEER_RUN"
STEER_STATE_KEY_PREFIX = "steer_state:"
STEER_CLOCK_TOLERANCE_SECONDS = 2.0
NATIVE_STEER_UNSUPPORTED_REASON = "native turn steering is not supported"
STEER_NOT_DELIVERED_REASON = (
    "stale: steer was not delivered to an active turn"
)
STEER_INVALID_INSTRUCTION_REASON = (
    "stale: steer instruction is missing or invalid"
)
NATIVE_CANCEL_UNSUPPORTED_REASON = "native turn cancellation is not supported"
NATIVE_CANCEL_APPLIED_REASON = (
    "native turn cancellation applied; lease released"
)
APPROVAL_CANCEL_IDLE_APPLIED_REASON = (
    "native idle stop confirmed; no active turn; "
    "native turn cancellation applied; lease released"
)
NATIVE_CANCEL_REQUESTED_KEY = "native_cancel_requested"
REPLAN_APPLIED_REASON = (
    "replan acknowledged; no active turn; old plan lease released; "
    "awaiting revised goal"
)


def steer_state_key(command_id: str) -> str:
    return f"{STEER_STATE_KEY_PREFIX}{command_id}"


def parse_steer_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def steer_created_at_is_stale(
    created_at: Any,
    active_started_at: Any,
    *,
    tolerance_seconds: float = STEER_CLOCK_TOLERANCE_SECONDS,
) -> tuple[bool, str | None]:
    """Return whether ``createdAt`` predates the active turn beyond tolerance.

    Malformed or missing timestamps fail closed as stale. The default 2s
    tolerance absorbs coordinator/node clock skew and second-precision
    truncation; callers assume clocks are synchronized within that tolerance.
    """

    created = parse_steer_timestamp(created_at)
    if created is None:
        return True, "stale: steer createdAt is missing or invalid"
    started = parse_steer_timestamp(active_started_at)
    if started is None:
        return True, "stale: active turn startedAt is missing or invalid"
    tolerance = max(0.0, float(tolerance_seconds))
    if created < started - timedelta(seconds=tolerance):
        return True, (
            f"stale: steer createdAt {created_at} precedes active turn start "
            f"{active_started_at} beyond the {tolerance:g}s clock tolerance"
        )
    return False, None


def _stale_reason(reason: str | None) -> str:
    text = reason or STEER_NOT_DELIVERED_REASON
    return text if "stale" in text.lower() else f"stale: {text}"


def steer_command_payload(command: Mapping[str, Any]) -> Mapping[str, Any]:
    payload = command.get("payload")
    if isinstance(payload, Mapping):
        return payload
    return command


def steer_instruction_from_command(command: Mapping[str, Any]) -> str | None:
    payload = steer_command_payload(command)
    value = payload.get("instruction", command.get("instruction"))
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or "\x00" in text or len(text) > 4000:
        return None
    return text


def steer_created_at_from_command(command: Mapping[str, Any]) -> str | None:
    payload = steer_command_payload(command)
    value = payload.get("createdAt", command.get("createdAt"))
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _iso(value: datetime) -> str:
    value = value.astimezone(timezone.utc)
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def _approval_consumed_key(approval_id: str) -> str:
    return f"approval_consumed:{approval_id}"


def _approval_snapshot_key(approval_id: str) -> str:
    return f"approval_snapshot:{approval_id}"


def _preview_cache_key(scope: str, idempotency_key: str) -> str:
    return f"preview_cache:{scope}:{idempotency_key}"
