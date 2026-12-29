"""Shared constants, errors and time/text helpers for the outbound notifier.

Extracted from :mod:`services.coordinator.notifier` so that configuration,
payload rendering, HTTP transport, the outbox worker and the CLI share one
definition of the wire headers, event names, bounds and error types. Every
name is re-exported by the facade module for backwards compatibility.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


SCHEMA_VERSION = "1"
TOOL = "services.coordinator.notifier"
USER_AGENT = "AgentConsistency-Notifier/1.0"
SIGNATURE_HEADER = "X-AgentConsistency-Signature"
EVENT_HEADER = "X-AgentConsistency-Event"
DELIVERY_HEADER = "X-AgentConsistency-Delivery"

FORMATS: tuple[str, ...] = ("generic", "slack", "teams", "feishu", "dingtalk")
DEFAULT_FORMAT = "generic"
ALLOWED_EVENTS: tuple[str, ...] = (
    "ApprovalOpened",
    "ApprovalDecided",
    "ApprovalDecisionRecorded",
    "ApprovalSuperseded",
)
DEFAULT_EVENTS: tuple[str, ...] = ("ApprovalOpened", "ApprovalDecided")
APPROVAL_EVENTS = frozenset(ALLOWED_EVENTS)

DEFAULT_TIMEOUT_SECONDS = 5.0
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_BACKOFF_SECONDS = 5.0
DEFAULT_POLL_SECONDS = 10.0
DEFAULT_DB_PATH = "coordinator.sqlite3"
CURSOR_KEY = "cursor"
DELIVERY_BATCH_SIZE = 100
MAX_EVENT_BATCH_SIZE = 100
MAX_FIELD_CHARS = 128
MAX_TEXT_CHARS = 2000
MAX_ERROR_CHARS = 200
MAX_RESPONSE_READ = 2048
MAX_WEBHOOK_URL_CHARS = 8192
MAX_SECRET_CHARS = 8192
MAX_PUBLIC_URL_CHARS = 2048
MAX_MAX_ATTEMPTS = 1000
LEASE_FREE_DELIVERY_STATUSES = ("PENDING", "RETRY")
LOGGER_NAME = "agentconsistency.notifier"


class NotificationConfigError(ValueError):
    """Invalid notifier configuration (never includes the URL or secret)."""


class NotificationDatabaseError(RuntimeError):
    """The coordinator DB is missing or migration 016 is not applied."""


# ---------------------------------------------------------------------------
# Time and text helpers


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _normalize_dt(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return _normalize_dt(value).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return _normalize_dt(parsed)


def _clean(value: Any, limit: int = MAX_FIELD_CHARS) -> str:
    """Bound and flatten a dynamic value (removes control characters)."""
    if value is None:
        return ""
    text = str(value)
    chars: list[str] = []
    for char in text:
        if ord(char) < 32 or ord(char) == 127:
            chars.append(" ")
        else:
            chars.append(char)
    cleaned = " ".join("".join(chars).split())
    return cleaned[:limit]


def _safe_kind(value: Any) -> str:
    cleaned = _clean(value, 32).upper()
    sanitized = "".join(
        char for char in cleaned if char.isalnum() or char in "_-"
    )
    return sanitized[:32] or "UNKNOWN"


def _escape_markdown(value: str) -> str:
    """Prevent dynamic free text from injecting Slack/Teams/DingTalk markup."""
    escaped = (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    for char in ("\\", "*", "_", "`", "[", "]", "(", ")", "~", "|", "#"):
        escaped = escaped.replace(char, "\\" + char)
    return escaped


def _bounded_text(value: str) -> str:
    return value[:MAX_TEXT_CHARS]


def _as_int(value: Any, default: int | None = None) -> int | None:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return default
    return default
