"""Read-only audit export for the coordinator SQLite database.

Run as::

    python -m services.coordinator.audit_export --db coordinator.sqlite3 \
        --out audit-bundle.json --format json

The exporter opens the database with SQLite's read-only URI mode, executes
only SELECT queries inside one read transaction, and never initializes,
migrates or mutates the database. It never reads coordinator token
configuration. The optional signed push reads only ``AC_AUDIT_PUSH_URL`` /
``AC_AUDIT_PUSH_SECRET`` (or explicit CLI flags) and never logs/echoes them.
Prompt bodies are not stored by the phase-1 coordinator; prompt handling is
therefore explicit metadata only.

This package is the compatibility facade and CLI entry point; the
implementation lives in the cohesive submodules of this package:
constants/errors/time/SQLite helpers (``audit_export.common``), row views and
loading (``audit_export.views``), bundle assembly/digests
(``audit_export.bundle``), JSON/JSONL encoding and loading
(``audit_export.codec``), signed push/retry/DLQ/state (``audit_export.push``)
and argparse/tooling/main (``audit_export.cli``). Every historical
module-level name remains importable from here, and
``python -m services.coordinator.audit_export`` is served by ``__main__``.
"""

from __future__ import annotations

# Retained verbatim so wildcard imports and attribute access keep exposing
# every historical module-level name after the split.
import argparse
import hashlib
import hmac
import http.client
import json
import math
import os
import socket
import sqlite3
import ssl
import sys
import tempfile
import time
from collections.abc import Mapping as MappingABC
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import urlsplit

from ..approval_reason import normalize_approval_reason
from ..approval_annotations import annotation_view_entries, stored_annotations
from ..scenario_packs import scenario_pack_origin_from_row

from .common import (
    CONTROL_COMMAND_KINDS,
    DEFAULT_PUSH_MAX_ATTEMPTS,
    DEFAULT_PUSH_OVERLAP_SECONDS,
    DEFAULT_PUSH_RETRY_BASE_MS,
    DEFAULT_PUSH_RETRY_MAX_MS,
    DEFAULT_PUSH_TIMEOUT,
    MAX_PUSH_MAX_ATTEMPTS,
    MAX_PUSH_OVERLAP_SECONDS,
    MAX_PUSH_RETRY_WINDOW_MS,
    MAX_PUSH_TIMEOUT,
    MAX_RETRY_AFTER_SECONDS,
    MIN_PUSH_TIMEOUT,
    PUSH_DLQ_SCHEMA,
    PUSH_EVENT,
    PUSH_FAILURE_EXIT,
    PUSH_MAX_RESPONSE_BYTES,
    PUSH_SECRET_ENV,
    PUSH_STATE_SCHEMA,
    PUSH_SUMMARY_SCHEMA,
    PUSH_URL_ENV,
    PUSH_USER_AGENT,
    REQUIRED_TABLES,
    SCHEMA,
    SECTION_ORDER,
    SECTION_TIMESTAMP_FIELDS,
    TERMINAL_TASK_PHASES,
    TOOL,
    TOOL_VERSION,
    AuditPushError,
    AuditPushSettings,
    AuditToolError,
    _checked_db_path,
    _matches_window,
    _natural_version_key,
    _normalize_task_ids,
    _parse_db_timestamp,
    _safe_json,
    _timestamp_matches,
    canonical_json,
    check_required_tables,
    format_datetime,
    normalize_datetime,
    normalize_time_window,
    open_readonly_connection,
    sha256_digest,
)
from .views import (
    _approval_view,
    _command_view,
    _context_manifest_view,
    _evidence_bundle_view,
    _goal_view,
    _group_rows_by_task,
    _handoff_view,
    _issue_origin_view,
    _latest_control_command,
    _lease_view,
    _load_audit_approval_decisions,
    _load_audit_rows,
    _native_receipt,
    _resolve_outbox_task_id,
    _run_event_view,
    _run_view,
    _takeover_audit_view,
    _task_event_view,
    _task_projection,
)
from .bundle import (
    _build_task_bundle,
    _bundle_counts,
    compute_bundle_digest,
    export_audit_bundle,
    verify_bundle_digest,
)
from .codec import (
    _parse_export_text,
    _same_path,
    _write_text,
    encode_bundle,
    load_export_file,
)
from .push import (
    AuditPushPolicy,
    _acquire_push_state_lock,
    _atomic_write_private,
    _attempt_record,
    _deterministic_jitter,
    _empty_push_state,
    _load_dlq,
    _load_push_state,
    _mark_dlq_delivered,
    _parse_retry_after,
    _push_summary,
    _push_target,
    _read_json_object,
    _release_push_state_lock,
    _resolve_push_policy,
    _retry_delay_seconds,
    _sleep,
    _sleep_for_retry,
    _write_private_json,
    _write_push_state,
    _write_push_summary,
    build_push_headers,
    deliver_audit_payload,
    push_audit_payload,
    push_export_text,
    push_target_hash,
    resolve_push_settings,
    validate_push_url,
)
from .cli import (
    _run_replay_cli,
    _run_tooling_export_cli,
    _validate_push_tooling_args,
    build_parser,
    main,
)
