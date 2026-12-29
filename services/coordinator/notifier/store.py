"""SQLite outbox polling, delivery rows, attempts and worker loops.

Extracted from :mod:`services.coordinator.notifier`. Reads the coordinator
outbox, writes only notification delivery/cursor tables (migration 016),
and records SENT/RETRY/FAILED state. HTTP failures are recorded as delivery
state and never raised out of the worker pass.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from .common import (
    APPROVAL_EVENTS,
    CURSOR_KEY,
    DELIVERY_BATCH_SIZE,
    LOGGER_NAME,
    MAX_ERROR_CHARS,
    MAX_EVENT_BATCH_SIZE,
    SCHEMA_VERSION,
    NotificationDatabaseError,
    _as_int,
    _clean,
    _iso,
    _normalize_dt,
    _now_utc,
    _parse_iso,
)
from .config import NotifierConfig
from .render import build_payload
from .transport import SendResult, _send_payload


def _connect_run(config: NotifierConfig) -> sqlite3.Connection:
    path = Path(config.db_path)
    if not path.is_file():
        raise NotificationDatabaseError("coordinator database not found")
    try:
        conn = sqlite3.connect(
            config.db_path,
            timeout=5.0,
            isolation_level=None,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        required = {
            "notification_deliveries",
            "notification_state",
            "outbox",
        }
        if not required.issubset(tables):
            conn.close()
            raise NotificationDatabaseError(
                "notification tables are not initialized; apply migration "
                "016 and start the coordinator first"
            )
        return conn
    except NotificationDatabaseError:
        raise
    except sqlite3.Error as error:
        raise NotificationDatabaseError(
            "coordinator database is not readable"
        ) from error


def _delivery_id(outbox_id: int, target_key: str) -> str:
    digest = hashlib.sha256(
        f"{outbox_id}:{target_key}".encode("utf-8")
    ).hexdigest()
    return "ntf-" + digest[:24]


def _logger(logger: logging.Logger | None = None) -> logging.Logger:
    return logger or logging.getLogger(LOGGER_NAME)


def _poll_and_enqueue(
    conn: sqlite3.Connection,
    config: NotifierConfig,
    *,
    now_iso: str,
    logger: logging.Logger,
) -> tuple[int, int]:
    """Initialize cursor on first run, enqueue matching outbox events.

    Cursor initialization, outbox scanning and delivery inserts happen in one
    immediate SQLite transaction; the cursor is advanced only after the
    matching delivery rows are inserted.  Non-matching events are scanned
    past so they cannot stall the cursor.
    """
    assert config.target_key is not None
    target_key = config.target_key
    conn.execute("BEGIN IMMEDIATE")
    try:
        state = conn.execute(
            "SELECT value FROM notification_state WHERE key = ?",
            (CURSOR_KEY,),
        ).fetchone()
        if state is None:
            if config.backfill:
                cursor = 0
            else:
                max_row = conn.execute(
                    "SELECT COALESCE(MAX(outbox_id), 0) AS max_id FROM outbox"
                ).fetchone()
                cursor = int(max_row["max_id"] or 0)
            conn.execute(
                "INSERT INTO notification_state(key, value, updated_at) "
                "VALUES (?, ?, ?)",
                (CURSOR_KEY, str(cursor), now_iso),
            )
            logger.info(
                "notification cursor initialized at outbox_id=%d "
                "(backfill=%s)",
                cursor,
                str(config.backfill).lower(),
            )
        else:
            try:
                cursor = int(state["value"])
            except (TypeError, ValueError) as error:
                raise NotificationDatabaseError(
                    "notification cursor state is invalid"
                ) from error

        rows = conn.execute(
            """
            SELECT outbox_id, aggregate_type, aggregate_id, event_type,
                   payload_json, task_id, created_at
            FROM outbox
            WHERE outbox_id > ?
            ORDER BY outbox_id ASC
            LIMIT ?
            """,
            (cursor, MAX_EVENT_BATCH_SIZE),
        ).fetchall()
        enqueued = 0
        last_scanned = cursor
        for row in rows:
            outbox_id = int(row["outbox_id"])
            last_scanned = outbox_id
            event_type = row["event_type"]
            if event_type not in config.events:
                continue
            if event_type not in APPROVAL_EVENTS:
                continue
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, json.JSONDecodeError):
                logger.warning(
                    "skipping outbox_id=%d: invalid event payload",
                    outbox_id,
                )
                continue
            if not isinstance(payload, dict):
                logger.warning(
                    "skipping outbox_id=%d: invalid event payload",
                    outbox_id,
                )
                continue
            approval_id = payload.get("approvalId")
            if not isinstance(approval_id, str) or not approval_id:
                if row["aggregate_type"] == "approval":
                    candidate = row["aggregate_id"]
                    if isinstance(candidate, str) and candidate:
                        approval_id = candidate
            if not isinstance(approval_id, str) or not approval_id:
                logger.warning(
                    "skipping outbox_id=%d: approval id missing",
                    outbox_id,
                )
                continue
            task_id = row["task_id"] or payload.get("taskId")
            if not isinstance(task_id, str) or not task_id:
                task_id = None
            delivery_id = _delivery_id(outbox_id, target_key)
            cursor_insert = conn.execute(
                """
                INSERT OR IGNORE INTO notification_deliveries(
                    delivery_id, outbox_id, event_type, task_id, approval_id,
                    target_key, status, attempts, next_attempt_at,
                    last_status, last_error, created_at, updated_at, sent_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'PENDING', 0, ?, NULL, NULL, ?, ?, NULL)
                """,
                (
                    delivery_id,
                    outbox_id,
                    event_type,
                    task_id,
                    approval_id,
                    target_key,
                    now_iso,
                    now_iso,
                    now_iso,
                ),
            )
            if cursor_insert.rowcount:
                enqueued += 1
        if rows and last_scanned > cursor:
            conn.execute(
                "UPDATE notification_state SET value = ?, updated_at = ? "
                "WHERE key = ?",
                (str(last_scanned), now_iso, CURSOR_KEY),
            )
            cursor = last_scanned
        conn.execute("COMMIT")
        return cursor, enqueued
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise


def _due_rows(
    conn: sqlite3.Connection,
    now_dt: datetime,
) -> list[sqlite3.Row]:
    rows = conn.execute(
        """
        SELECT * FROM notification_deliveries
        WHERE status IN ('PENDING', 'RETRY')
        ORDER BY COALESCE(next_attempt_at, created_at) ASC, rowid ASC
        """
    ).fetchall()
    due: list[sqlite3.Row] = []
    for row in rows:
        raw_next = row["next_attempt_at"]
        next_at = _parse_iso(raw_next) if raw_next else None
        if next_at is None or next_at <= now_dt:
            due.append(row)
        if len(due) >= DELIVERY_BATCH_SIZE:
            break
    return due


def _prepare_delivery(
    conn: sqlite3.Connection,
    config: NotifierConfig,
    row: sqlite3.Row,
) -> tuple[dict[str, Any] | None, str | None]:
    """Load whitelisted enrichment and render the payload.

    Returns ``(payload, error)``.  Only explicitly whitelisted columns/
    fields are read; goal instructions, boundFacts, reasons, evidence,
    prompts and reviewer free text are never selected or copied.
    """
    outbox = conn.execute(
        """
        SELECT outbox_id, aggregate_type, aggregate_id, event_type,
               payload_json, task_id, created_at
        FROM outbox WHERE outbox_id = ?
        """,
        (row["outbox_id"],),
    ).fetchone()
    if outbox is None:
        return None, "event missing"
    try:
        event_payload = json.loads(outbox["payload_json"])
    except (TypeError, json.JSONDecodeError):
        return None, "invalid event payload"
    if not isinstance(event_payload, dict):
        return None, "invalid event payload"

    event = row["event_type"]
    approval_id = row["approval_id"] or event_payload.get("approvalId")
    if not isinstance(approval_id, str) or not approval_id:
        if outbox["aggregate_type"] == "approval":
            candidate = outbox["aggregate_id"]
            if isinstance(candidate, str) and candidate:
                approval_id = candidate
    task_id = row["task_id"] or outbox["task_id"] or event_payload.get("taskId")
    if not isinstance(task_id, str) or not task_id:
        task_id = None

    approval = None
    if isinstance(approval_id, str) and approval_id:
        approval_columns = {
            column["name"]
            for column in conn.execute(
                "PRAGMA table_info(approvals)"
            ).fetchall()
        }
        required_select = (
            "required_approvals"
            if "required_approvals" in approval_columns
            else "1 AS required_approvals"
        )
        approval = conn.execute(
            f"""
            SELECT approval_id, task_id, kind, state, expires_at,
                   actor, choice, {required_select}
            FROM approvals WHERE approval_id = ?
            """,
            (approval_id,),
        ).fetchone()
        if approval is not None and not task_id:
            task_id = approval["task_id"]
    task = None
    if isinstance(task_id, str) and task_id:
        task = conn.execute(
            """
            SELECT task_id, project_id, creator, phase, goal_version
            FROM tasks WHERE task_id = ?
            """,
            (task_id,),
        ).fetchone()

    kind = None
    approval_state = None
    expires_at = event_payload.get("expiresAt")
    choice = None
    actor = None
    decision_rows: list[sqlite3.Row] = []
    if isinstance(approval_id, str) and approval_id:
        decision_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'approval_decisions'"
        ).fetchone()
        if decision_table is not None:
            decision_rows = conn.execute(
                """
                SELECT decision_id, actor, choice, created_at
                FROM approval_decisions
                WHERE approval_id = ?
                ORDER BY decision_seq ASC
                """,
                (approval_id,),
            ).fetchall()
    if approval is not None:
        kind = approval["kind"]
        approval_state = approval["state"]
        expires_at = approval["expires_at"] or expires_at
    if kind is None:
        kind = event_payload.get("kind")
    if event in {"ApprovalDecided", "ApprovalDecisionRecorded"}:
        choice = event_payload.get("choice")
        actor = event_payload.get("actor")
        if (
            event == "ApprovalDecided"
            and choice is None
            and approval is not None
        ):
            choice = approval["choice"]
        if (
            event == "ApprovalDecided"
            and actor is None
            and approval is not None
        ):
            actor = approval["actor"]
    if event not in {"ApprovalDecided", "ApprovalDecisionRecorded"}:
        choice = None
        actor = None

    required_approvals = _as_int(
        approval["required_approvals"] if approval is not None else None,
        1,
    )
    if required_approvals is None or required_approvals < 1:
        required_approvals = 1
    payload_required = _as_int(event_payload.get("requiredApprovals"))
    if approval is None and payload_required is not None and payload_required >= 1:
        required_approvals = payload_required
    decision_count = len(decision_rows)
    payload_count = _as_int(event_payload.get("decisionCount"))
    if event in {"ApprovalDecided", "ApprovalDecisionRecorded"}:
        if payload_count is not None and payload_count >= 0:
            decision_count = payload_count
        elif (
            event == "ApprovalDecided"
            and decision_count == 0
            and approval is not None
            and approval["state"] == "DECIDED"
        ):
            decision_count = 1
    payload_remaining = _as_int(event_payload.get("approvalsRemaining"))
    if event == "ApprovalOpened":
        approvals_remaining = max(0, required_approvals - decision_count)
    elif event == "ApprovalDecisionRecorded":
        approvals_remaining = (
            payload_remaining
            if payload_remaining is not None and payload_remaining >= 0
            else max(0, required_approvals - decision_count)
        )
    else:
        approvals_remaining = 0
    decision_id = event_payload.get("decisionId")
    if not isinstance(decision_id, str) or not decision_id:
        decision_id = None

    payload = build_payload(
        config,
        event=event,
        delivery_id=row["delivery_id"],
        outbox_id=int(row["outbox_id"]),
        occurred_at=outbox["created_at"],
        task_id=task_id,
        approval_id=approval_id,
        project_id=task["project_id"] if task is not None else None,
        creator=task["creator"] if task is not None else None,
        phase=task["phase"] if task is not None else None,
        goal_version=task["goal_version"] if task is not None else None,
        kind=kind,
        choice=choice,
        actor=actor,
        expires_at=expires_at,
        approval_state=approval_state,
        required_approvals=required_approvals,
        decision_count=decision_count,
        approvals_remaining=approvals_remaining,
        decision_id=decision_id,
    )
    return payload, None


def _record_attempt(
    conn: sqlite3.Connection,
    config: NotifierConfig,
    row: sqlite3.Row,
    *,
    attempt_number: int,
    result: SendResult,
    now_dt: datetime,
    logger: logging.Logger,
) -> str:
    now_iso = _iso(now_dt)
    delivery_id = row["delivery_id"]
    event_type = row["event_type"]
    if result.ok:
        status = "SENT"
        next_attempt_at = None
        last_error = None
        sent_at: str | None = now_iso
    else:
        last_error = _clean(result.error or "delivery failed", MAX_ERROR_CHARS)
        sent_at = None
        if attempt_number >= config.max_attempts:
            status = "FAILED"
            next_attempt_at = None
        else:
            status = "RETRY"
            exponent = min(max(attempt_number - 1, 0), 20)
            delay = config.backoff_seconds * (2 ** exponent)
            next_attempt_at = _iso(now_dt + timedelta(seconds=delay))
    conn.execute(
        """
        UPDATE notification_deliveries
        SET status = ?, attempts = ?, next_attempt_at = ?,
            last_status = ?, last_error = ?, updated_at = ?, sent_at = ?
        WHERE delivery_id = ?
        """,
        (
            status,
            attempt_number,
            next_attempt_at,
            result.status_code,
            last_error,
            now_iso,
            sent_at,
            delivery_id,
        ),
    )
    if status == "SENT":
        logger.info(
            "notification delivered delivery_id=%s event=%s attempt=%d/%d "
            "status=SENT http_status=%s",
            delivery_id,
            event_type,
            attempt_number,
            config.max_attempts,
            result.status_code,
        )
    elif status == "RETRY":
        logger.warning(
            "notification retry delivery_id=%s event=%s attempt=%d/%d "
            "status=RETRY error=%s",
            delivery_id,
            event_type,
            attempt_number,
            config.max_attempts,
            last_error,
        )
    else:
        logger.warning(
            "notification failed delivery_id=%s event=%s attempt=%d/%d "
            "status=FAILED error=%s",
            delivery_id,
            event_type,
            attempt_number,
            config.max_attempts,
            last_error,
        )
    return status


def run_once(
    config: NotifierConfig,
    *,
    now: datetime | None = None,
    opener: urllib.request.OpenerDirector | None = None,
    logger: logging.Logger | None = None,
) -> dict[str, Any]:
    """Run one poll + delivery pass and return a bounded summary.

    HTTP failures are recorded as RETRY/FAILED delivery state and do not
    raise.  Missing/immature DB or malformed cursor state raises
    :class:`NotificationDatabaseError`.
    """
    log = _logger(logger)
    summary: dict[str, Any] = {
        "enabled": config.enabled,
        "enqueued": 0,
        "attempted": 0,
        "sent": 0,
        "retry": 0,
        "failed": 0,
        "cursor": None,
    }
    if not config.enabled:
        log.info("notifier disabled: AC_NOTIFY_WEBHOOK_URL is not configured")
        return summary
    conn = _connect_run(config)
    try:
        pass_now = _normalize_dt(now) if now is not None else _now_utc()
        cursor, enqueued = _poll_and_enqueue(
            conn,
            config,
            now_iso=_iso(pass_now),
            logger=log,
        )
        summary["enqueued"] = enqueued
        summary["cursor"] = cursor
        if enqueued:
            log.info(
                "enqueued %d notification delivery(ies); cursor=%d",
                enqueued,
                cursor,
            )
        due = _due_rows(conn, pass_now)
        counts = {"SENT": 0, "RETRY": 0, "FAILED": 0}
        for row in due:
            attempt_number = int(row["attempts"]) + 1
            update_now = pass_now if now is not None else _now_utc()
            payload, prep_error = _prepare_delivery(conn, config, row)
            if prep_error is not None or payload is None:
                result = SendResult(
                    ok=False,
                    status_code=None,
                    error=prep_error or "delivery preparation failed",
                )
            else:
                try:
                    result = _send_payload(
                        config,
                        payload,
                        event=row["event_type"],
                        delivery_id=row["delivery_id"],
                        opener=opener,
                    )
                except Exception:
                    result = SendResult(
                        ok=False,
                        status_code=None,
                        error="delivery failed",
                    )
            status = _record_attempt(
                conn,
                config,
                row,
                attempt_number=attempt_number,
                result=result,
                now_dt=update_now,
                logger=log,
            )
            counts[status] = counts.get(status, 0) + 1
            summary["attempted"] += 1
        summary["sent"] = counts["SENT"]
        summary["retry"] = counts["RETRY"]
        summary["failed"] = counts["FAILED"]
        return summary
    finally:
        conn.close()


def run_loop(
    config: NotifierConfig,
    *,
    stop_event: threading.Event | None = None,
    max_cycles: int | None = None,
    now_fn: Callable[[], datetime] | None = None,
    opener: urllib.request.OpenerDirector | None = None,
    logger: logging.Logger | None = None,
) -> int:
    """Continuously poll/deliver until stopped (SIGINT/SIGTERM in CLI)."""
    log = _logger(logger)
    if not config.enabled:
        log.info("notifier disabled: AC_NOTIFY_WEBHOOK_URL is not configured")
        return 0
    event = stop_event or threading.Event()
    cycles = 0
    while not event.is_set():
        cycle_now = now_fn() if now_fn is not None else None
        try:
            run_once(
                config,
                now=cycle_now,
                opener=opener,
                logger=log,
            )
        except NotificationDatabaseError as error:
            log.error("notifier database error: %s", error)
        except Exception:
            log.error("notifier cycle failed; will retry on next poll")
        cycles += 1
        if max_cycles is not None and cycles >= max_cycles:
            break
        if event.wait(config.poll_seconds):
            break
    return 0


def status_report(
    config: NotifierConfig,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read-only delivery counts and cursor (never URL/secret/target keys)."""
    deliveries = {
        "total": 0,
        "pending": 0,
        "retry": 0,
        "sent": 0,
        "failed": 0,
        "due": 0,
    }
    report: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "enabled": config.enabled,
        "dbReady": False,
        "cursor": None,
        "deliveries": deliveries,
    }
    path = Path(config.db_path)
    if not path.is_file():
        return report
    now_dt = _normalize_dt(now) if now is not None else _now_utc()
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(config.db_path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        if not {"notification_deliveries", "notification_state"}.issubset(
            tables
        ):
            return report
        report["dbReady"] = True
        for row in conn.execute(
            "SELECT status, COUNT(*) AS count FROM notification_deliveries "
            "GROUP BY status"
        ).fetchall():
            status_name = str(row["status"]).lower()
            if status_name in deliveries:
                deliveries[status_name] = int(row["count"])
        deliveries["total"] = sum(
            deliveries[key]
            for key in ("pending", "retry", "sent", "failed")
        )
        state = conn.execute(
            "SELECT value FROM notification_state WHERE key = ?",
            (CURSOR_KEY,),
        ).fetchone()
        if state is not None:
            try:
                report["cursor"] = int(state["value"])
            except (TypeError, ValueError):
                report["cursor"] = None
        pending_rows = conn.execute(
            """
            SELECT next_attempt_at FROM notification_deliveries
            WHERE status IN ('PENDING', 'RETRY')
            """
        ).fetchall()
        due = 0
        for row in pending_rows:
            raw_next = row["next_attempt_at"]
            next_at = _parse_iso(raw_next) if raw_next else None
            if next_at is None or next_at <= now_dt:
                due += 1
        deliveries["due"] = due
        return report
    except sqlite3.Error:
        return report
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
