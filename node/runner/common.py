"""Shared constants and helpers for the split node runner modules."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

logger = logging.getLogger("agentconsistency.node")

CANCEL_CONTROL_KINDS = frozenset({"REQUEST_STOP", "CANCEL_RUN"})
STEER_STATE_DELIVERED = "DELIVERED"
STEER_STATE_STALE = "STALE"
STEER_STATE_UNSUPPORTED = "UNSUPPORTED"
STEER_STATE_ERROR = "ERROR"


def _iso(value: datetime) -> str:
    value = value.astimezone(timezone.utc)
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")
