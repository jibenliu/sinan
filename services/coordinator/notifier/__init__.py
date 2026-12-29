"""Outbound approval notification worker (Commercialization Round 3).

This module is intentionally a *one-way* webhook notifier for coordinator
approval events.  It reads the coordinator outbox, writes only its own
notification delivery/cursor tables (migration 016), and POSTs bounded
approval cards to one configured webhook target.  It has no inbound command
handling, does not mutate tasks/approvals/goals, and never grants or changes
permissions or approval decisions.

Run with::

    python -m services.coordinator.notifier --once
    python -m services.coordinator.notifier --loop
    python -m services.coordinator.notifier --status

Configuration is read from environment variables; see README and
``load_config``.  The webhook URL and signing secret are treated as secrets:
they are never logged or stored.  Only a sha256 target key is persisted.

This package is the compatibility facade and CLI entry point; the
implementation lives in the cohesive submodules of this package:
constants/errors/time-text helpers (``notifier.common``), environment and
URL configuration (``notifier.config``), deep links, event rendering and
payloads (``notifier.render``), HTTP signing/redirect/loopback transport
(``notifier.transport``), outbox polling, delivery state and worker loops
(``notifier.store``), and argparse/logging/main (``notifier.cli``).  Every
historical module-level name remains importable from here, and
``python -m services.coordinator.notifier`` is served by ``__main__``.

Webhook requests carry the wire headers ``X-AgentConsistency-Signature``,
``X-AgentConsistency-Event`` and ``X-AgentConsistency-Delivery``; the
signature is ``sha256=<hex>`` HMAC-SHA256 over the exact request body.
"""

from __future__ import annotations

# Retained verbatim so wildcard imports and attribute access keep exposing
# every historical module-level name after the split.
import argparse
import hashlib
import hmac
import http.client
import json
import logging
import math
import os
import signal
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from .common import (
    ALLOWED_EVENTS,
    APPROVAL_EVENTS,
    CURSOR_KEY,
    DEFAULT_BACKOFF_SECONDS,
    DEFAULT_DB_PATH,
    DEFAULT_EVENTS,
    DEFAULT_FORMAT,
    DEFAULT_MAX_ATTEMPTS,
    DEFAULT_POLL_SECONDS,
    DEFAULT_TIMEOUT_SECONDS,
    DELIVERY_BATCH_SIZE,
    DELIVERY_HEADER,
    EVENT_HEADER,
    FORMATS,
    LEASE_FREE_DELIVERY_STATUSES,
    LOGGER_NAME,
    MAX_ERROR_CHARS,
    MAX_EVENT_BATCH_SIZE,
    MAX_FIELD_CHARS,
    MAX_MAX_ATTEMPTS,
    MAX_PUBLIC_URL_CHARS,
    MAX_RESPONSE_READ,
    MAX_SECRET_CHARS,
    MAX_TEXT_CHARS,
    MAX_WEBHOOK_URL_CHARS,
    SCHEMA_VERSION,
    SIGNATURE_HEADER,
    TOOL,
    USER_AGENT,
    NotificationConfigError,
    NotificationDatabaseError,
    _as_int,
    _bounded_text,
    _clean,
    _escape_markdown,
    _iso,
    _normalize_dt,
    _now_utc,
    _parse_iso,
    _safe_kind,
)
from .config import (
    NotifierConfig,
    _optional,
    _parse_bool,
    _parse_float_env,
    _raw_env,
    _validate_http_url,
    load_config,
)
from .render import (
    _event_title,
    _plain_lines,
    _plain_text,
    _render_event,
    build_deep_link,
    build_payload,
)
from .transport import (
    SendResult,
    _NoRedirectHandler,
    _build_opener,
    _is_loopback_url,
    _send_direct_loopback,
    _send_payload,
    _sign_body,
)
from .store import (
    _connect_run,
    _delivery_id,
    _due_rows,
    _logger,
    _poll_and_enqueue,
    _prepare_delivery,
    _record_attempt,
    run_loop,
    run_once,
    status_report,
)
from .cli import (
    _build_parser,
    _configure_logging,
    main,
)

__all__ = [
    "ALLOWED_EVENTS",
    "DEFAULT_EVENTS",
    "DEFAULT_FORMAT",
    "FORMATS",
    "NotifierConfig",
    "NotificationConfigError",
    "NotificationDatabaseError",
    "SCHEMA_VERSION",
    "SendResult",
    "build_deep_link",
    "build_payload",
    "load_config",
    "main",
    "run_loop",
    "run_once",
    "status_report",
]
