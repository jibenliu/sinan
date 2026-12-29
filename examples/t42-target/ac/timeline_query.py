"""Read-only T42 execution timeline query projection.

The timeline is two ordered tracks over the existing 0.9 business data:

* ``execution``: events ordered by ``n`` (then stream, then stable row id);
* ``audit``: audit rows ordered by ``rev`` followed by the stable read-only
  row locator ``row_id``. Event ``n`` and audit ``rev`` are never compared.

The module reads only through ``ac.store.ReadOnlyStore``; it never imports
``ac.engine`` and never issues DML/DDL. Missing times stay ``None`` with
``timeBasis="unknown"``; the UI renders them as ``UNKNOWN`` instead of
inventing a timestamp.

Contract summary (02-Product §5):

* ``track`` in ``execution`` / ``audit``; ``filter`` in ``all`` / ``failed`` /
  ``approval``; ``limit`` defaults to 50 and is capped at 100.
* cursors are opaque, signed tokens bound to task, track, filter, limit,
  snapshot upper bound and last sort key; changing any of them invalidates the
  cursor. A fixed snapshot never reveals rows appended after it was opened;
  callers must refresh (drop the cursor) to see them.
* unknown task and unauthorized task are indistinguishable (same 404 body).
* data replaced under an open snapshot (or a snapshot the process no longer
  remembers) yields ``SNAPSHOT_EXPIRED``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from ac import store

TRACK_EXECUTION = "execution"
TRACK_AUDIT = "audit"
TRACKS = (TRACK_EXECUTION, TRACK_AUDIT)
FILTERS = ("all", "failed", "approval")
DEFAULT_LIMIT = 50
MAX_LIMIT = 100

UNKNOWN_LABEL = "UNKNOWN"
FILTER_UNAVAILABLE_NOTICE = "历史数据缺少此分类"

#: Legacy audit rows that count as real approval evidence. ``pause``,
#: ``resume`` and ``pin`` are manual operations, not approvals.
APPROVAL_ACTIONS = frozenset({"approve"})

STATE_OK = "OK"
STATE_EMPTY = "EMPTY"
STATE_FILTER_UNAVAILABLE = "FILTER_UNAVAILABLE"

CURSOR_PREFIX = "v1"


class TimelineError(Exception):
    """Deterministic query error mapped to an HTTP response by the app."""

    def __init__(self, code: str, status: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.message = message

    def to_dict(self) -> dict[str, Any]:
        return {"error": {"code": self.code, "message": self.message}}


@dataclass(frozen=True)
class _Snapshot:
    snapshot_id: str
    task_id: str
    track: str
    filter_name: str
    limit: int
    upper_row_id: int
    ordinal_upper_bound: int | None
    digest: str
    created_at: str


@dataclass(frozen=True)
class _CallAnalysis:
    associations: list[dict[str, Any]]
    by_event_id: dict[int, dict[str, Any]]
    orphan_result_count: int
    pending_call_count: int


def _utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def _valid_absolute_time(value: Any) -> str | None:
    """Return a trustworthy UTC timestamp string, or ``None``.

    Relative ``dt_ms`` or missing values must never be promoted to an
    absolute timestamp, so only a parseable timezone-aware ISO-8601 value is
    accepted here.
    """

    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return value


def _display_time(
    dt_ms: Any,
    occurred_at: Any,
) -> tuple[str | None, str]:
    absolute = _valid_absolute_time(occurred_at)
    if absolute is not None:
        return absolute, "absolute"
    if isinstance(dt_ms, int) and not isinstance(dt_ms, bool):
        return f"+{dt_ms}ms", "relative"
    return None, "unknown"


def _is_approval(row: dict[str, Any]) -> bool:
    if row.get("approval_ref"):
        return True
    return row.get("action") in APPROVAL_ACTIONS


def _event_sort_key(row: dict[str, Any]) -> tuple[int, str, int]:
    return (int(row["n"]), str(row["stream_id"]), int(row["id"]))


def _audit_sort_key(row: dict[str, Any]) -> tuple[int, int]:
    return (int(row["rev"]), int(row["row_id"]))


def _analyze_calls(events: list[dict[str, Any]]) -> _CallAnalysis:
    """Pair tool calls with results by reference, never by adjacency.

    * a tool event (``kind="tool"``) is a call keyed by ``n`` inside its
      stream; a result (``kind="result"``) refers to it through ``callRef``;
    * calls are paired in ordinal order with the first unused result in the
      same stream; duplicates or unknown references stay orphaned;
    * calls without a paired result stay ``pending``;
    * failures are recognised from the result's explicit outcome; source
      order or result proximity never upgrades a call to success.
    """

    tool_rows = [row for row in events if row.get("kind") == "tool"]
    result_rows = [row for row in events if row.get("kind") == "result"]

    results_by_key: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for row in result_rows:
        call_ref = row.get("call_ref")
        if call_ref is None:
            continue
        results_by_key.setdefault((row["stream_id"], int(call_ref)), []).append(row)
    for candidates in results_by_key.values():
        candidates.sort(key=_event_sort_key)

    used_result_ids: set[int] = set()
    attached: dict[int, tuple[dict[str, Any], str]] = {}
    for tool in tool_rows:
        candidates = results_by_key.get((tool["stream_id"], int(tool["n"])), [])
        result = next(
            (row for row in candidates if int(row["id"]) not in used_result_ids),
            None,
        )
        if result is None:
            continue
        used_result_ids.add(int(result["id"]))
        status = "failed" if result.get("outcome") == "failed" else "returned"
        attached[int(tool["id"])] = (result, status)

    associations: list[dict[str, Any]] = []
    by_event_id: dict[int, dict[str, Any]] = {}
    pending = 0
    for tool in tool_rows:
        tool_id = int(tool["id"])
        pair = attached.get(tool_id)
        if pair is None:
            pending += 1
            by_event_id[tool_id] = {
                "role": "call",
                "callRef": int(tool["n"]),
                "resultRef": None,
                "status": "pending",
            }
            continue
        result, status = pair
        associations.append(
            {
                "callRef": int(tool["n"]),
                "resultRef": int(result["n"]),
                "status": status,
            }
        )
        by_event_id[tool_id] = {
            "role": "call",
            "callRef": int(tool["n"]),
            "resultRef": int(result["n"]),
            "status": status,
        }
        by_event_id[int(result["id"])] = {
            "role": "result",
            "callRef": int(tool["n"]),
            "attached": True,
            "status": status,
        }

    for row in result_rows:
        row_id = int(row["id"])
        if row_id in used_result_ids:
            continue
        call_ref = row.get("call_ref")
        by_event_id[row_id] = {
            "role": "result",
            "callRef": int(call_ref) if call_ref is not None else None,
            "attached": False,
            "status": "orphan",
        }

    orphan_count = len(result_rows) - len(used_result_ids)
    return _CallAnalysis(
        associations=associations,
        by_event_id=by_event_id,
        orphan_result_count=orphan_count,
        pending_call_count=pending,
    )


def _execution_item(
    task_id: str,
    row: dict[str, Any],
    association: dict[str, Any] | None,
) -> dict[str, Any]:
    display_time, time_basis = _display_time(row.get("dt_ms"), row.get("occurred_at"))
    return {
        "eventKey": f"{task_id}:{row['stream_id']}:{row['n']}",
        "track": TRACK_EXECUTION,
        "ordinal": int(row["n"]),
        "kind": row["kind"],
        "displayTime": display_time,
        "timeBasis": time_basis,
        "summary": row["summary"],
        "outcome": row.get("outcome"),
        "callRef": row.get("call_ref"),
        "evidenceRef": row.get("evidence_ref"),
        "streamId": row["stream_id"],
        "tool": row.get("tool"),
        "turnRef": row.get("turn_ref"),
        "association": association,
        "rowLocator": int(row["id"]),
    }


def _audit_item(task_id: str, row: dict[str, Any]) -> dict[str, Any]:
    stamp = _valid_absolute_time(row.get("stamp"))
    is_approval = _is_approval(row)
    return {
        "eventKey": f"{task_id}:audit:{row['row_id']}",
        "track": TRACK_AUDIT,
        "ordinal": int(row["rev"]),
        "kind": "approval" if is_approval else "audit",
        "displayTime": stamp,
        "timeBasis": "absolute" if stamp is not None else "unknown",
        "summary": row.get("detail") or row["action"],
        "outcome": None,
        "callRef": None,
        "evidenceRef": row.get("approval_ref"),
        "action": row["action"],
        "actor": row.get("actor"),
        "isApproval": is_approval,
        "approval": (
            {
                "approvalRef": row.get("approval_ref"),
                "kind": row.get("approval_kind"),
                "action": row["action"],
            }
            if is_approval
            else None
        ),
        "rowLocator": int(row["row_id"]),
    }


def _validate_limit(limit: Any) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise TimelineError(
            "INVALID_ARGUMENT",
            400,
            f"limit must be an integer between 1 and {MAX_LIMIT}",
        )
    if limit < 1 or limit > MAX_LIMIT:
        raise TimelineError(
            "INVALID_ARGUMENT",
            400,
            f"limit must be an integer between 1 and {MAX_LIMIT}",
        )
    return limit


class TimelineService:
    """Read-only timeline query service.

    A service instance owns the cursor signing key and the in-process snapshot
    registry. Restarting the process (or replacing data under an open
    snapshot) expires outstanding cursors with ``SNAPSHOT_EXPIRED``, which
    prompts a refresh.
    """

    def __init__(
        self,
        db_path: str,
        *,
        cursor_secret: bytes | None = None,
        max_snapshots: int = 256,
    ) -> None:
        self.db_path = str(db_path)
        self._cursor_secret = cursor_secret or secrets.token_bytes(32)
        self._max_snapshots = max(1, int(max_snapshots))
        self._snapshots: "OrderedDict[str, _Snapshot]" = OrderedDict()
        self._snapshot_seq = 0
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Cursor helpers
    # ------------------------------------------------------------------

    def _encode_cursor(self, payload: dict[str, Any]) -> str:
        body = _b64encode(
            json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
        )
        signature = hmac.new(
            self._cursor_secret,
            body.encode("ascii"),
            hashlib.sha256,
        ).digest()
        return f"{CURSOR_PREFIX}.{body}.{_b64encode(signature)}"

    def _decode_cursor(self, token: str) -> dict[str, Any]:
        invalid = TimelineError("INVALID_CURSOR", 400, "cursor is not valid")
        if not isinstance(token, str) or token.count(".") != 2:
            raise invalid
        prefix, body, signature_text = token.split(".")
        if prefix != CURSOR_PREFIX or not body or not signature_text:
            raise invalid
        try:
            provided = _b64decode(signature_text)
            expected = hmac.new(
                self._cursor_secret,
                body.encode("ascii"),
                hashlib.sha256,
            ).digest()
            if not hmac.compare_digest(provided, expected):
                raise invalid
            payload = json.loads(_b64decode(body).decode("utf-8"))
        except TimelineError:
            raise
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            raise invalid from None
        if not isinstance(payload, dict):
            raise invalid
        if not isinstance(payload.get("taskId"), str):
            raise invalid
        if payload.get("track") not in TRACKS:
            raise invalid
        if payload.get("filter") not in FILTERS:
            raise invalid
        if isinstance(payload.get("limit"), bool) or not isinstance(
            payload.get("limit"), int
        ):
            raise invalid
        if not isinstance(payload.get("snapshotId"), str):
            raise invalid
        last_key = payload.get("lastKey")
        if not isinstance(last_key, dict):
            raise invalid
        try:
            if payload["track"] == TRACK_EXECUTION:
                if (
                    isinstance(last_key.get("n"), bool)
                    or not isinstance(last_key.get("n"), int)
                    or not isinstance(last_key.get("streamId"), str)
                    or isinstance(last_key.get("rowId"), bool)
                    or not isinstance(last_key.get("rowId"), int)
                ):
                    raise invalid
            else:
                if (
                    isinstance(last_key.get("rev"), bool)
                    or not isinstance(last_key.get("rev"), int)
                    or isinstance(last_key.get("rowId"), bool)
                    or not isinstance(last_key.get("rowId"), int)
                ):
                    raise invalid
        except TimelineError:
            raise
        return payload

    # ------------------------------------------------------------------
    # Snapshot registry
    # ------------------------------------------------------------------

    def _register_snapshot(
        self,
        *,
        task_id: str,
        track: str,
        filter_name: str,
        limit: int,
        rows: list[dict[str, Any]],
    ) -> _Snapshot:
        if track == TRACK_EXECUTION:
            upper_row_id = max((int(row["id"]) for row in rows), default=0)
            ordinal_upper: int | None = (
                max((int(row["n"]) for row in rows), default=None)
                if rows
                else None
            )
        else:
            upper_row_id = max((int(row["row_id"]) for row in rows), default=0)
            ordinal_upper = (
                max((int(row["rev"]) for row in rows), default=None)
                if rows
                else None
            )
        snapshot_rows = [
            row
            for row in rows
            if (
                int(row["id"] if track == TRACK_EXECUTION else row["row_id"])
                <= upper_row_id
            )
        ]
        digest = store.digest(snapshot_rows)
        with self._lock:
            self._snapshot_seq += 1
            snapshot_id = f"{task_id}:{track}:{self._snapshot_seq}"
            snapshot = _Snapshot(
                snapshot_id=snapshot_id,
                task_id=task_id,
                track=track,
                filter_name=filter_name,
                limit=limit,
                upper_row_id=upper_row_id,
                ordinal_upper_bound=ordinal_upper,
                digest=digest,
                created_at=_utc_now(),
            )
            self._snapshots[snapshot_id] = snapshot
            while len(self._snapshots) > self._max_snapshots:
                self._snapshots.popitem(last=False)
        return snapshot

    def _resolve_snapshot(
        self,
        payload: dict[str, Any],
        *,
        task_id: str,
        track: str,
        filter_name: str,
        limit: int,
    ) -> _Snapshot:
        if (
            payload["taskId"] != task_id
            or payload["track"] != track
            or payload["filter"] != filter_name
            or payload["limit"] != limit
        ):
            raise TimelineError(
                "INVALID_CURSOR",
                400,
                "cursor does not match this task, track, filter or limit",
            )
        with self._lock:
            snapshot = self._snapshots.get(payload["snapshotId"])
            if snapshot is not None:
                self._snapshots.move_to_end(payload["snapshotId"])
        if snapshot is None:
            raise TimelineError(
                "SNAPSHOT_EXPIRED",
                410,
                "snapshot is no longer available; refresh the timeline",
            )
        if (
            snapshot.task_id != task_id
            or snapshot.track != track
            or snapshot.filter_name != filter_name
            or snapshot.limit != limit
        ):
            raise TimelineError(
                "INVALID_CURSOR",
                400,
                "cursor does not match this task, track, filter or limit",
            )
        return snapshot

    # ------------------------------------------------------------------
    # Row loading
    # ------------------------------------------------------------------

    @staticmethod
    def _load_rows(
        reader: store.ReadOnlyStore,
        *,
        task_id: str,
        track: str,
        upper_row_id: int | None = None,
    ) -> list[dict[str, Any]]:
        try:
            if track == TRACK_EXECUTION:
                return reader.list_events(task_id, upper_row_id=upper_row_id)
            return reader.list_audit_rows(task_id, upper_row_id=upper_row_id)
        except sqlite3.Error as error:
            raise TimelineError(
                "SNAPSHOT_EXPIRED",
                410,
                "datastore changed while reading the timeline snapshot",
            ) from error

    # ------------------------------------------------------------------
    # Filtering / projection
    # ------------------------------------------------------------------

    @staticmethod
    def _select_rows(
        *,
        task_empty: bool,
        track: str,
        filter_name: str,
        rows: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], str, bool, str | None]:
        if task_empty:
            return [], STATE_EMPTY, True, None
        if filter_name == "all":
            selected = list(rows)
            state = STATE_OK if selected else STATE_EMPTY
            return selected, state, True, None
        if filter_name == "approval":
            if track != TRACK_AUDIT:
                return [], STATE_FILTER_UNAVAILABLE, False, FILTER_UNAVAILABLE_NOTICE
            approvals = [row for row in rows if _is_approval(row)]
            if not approvals:
                return (
                    [],
                    STATE_FILTER_UNAVAILABLE,
                    False,
                    FILTER_UNAVAILABLE_NOTICE,
                )
            return approvals, STATE_OK, True, None
        # filter_name == "failed"
        if track != TRACK_EXECUTION:
            return [], STATE_FILTER_UNAVAILABLE, False, FILTER_UNAVAILABLE_NOTICE
        result_rows = [row for row in rows if row.get("kind") == "result"]
        if result_rows and any(row.get("outcome") is None for row in result_rows):
            # Legacy result rows without an outcome cannot be classified; do
            # not silently present them as "no failures".
            return [], STATE_FILTER_UNAVAILABLE, False, FILTER_UNAVAILABLE_NOTICE
        selected = [row for row in rows if row.get("outcome") == "failed"]
        state = STATE_OK if selected else STATE_EMPTY
        return selected, state, True, None

    def _build_items(
        self,
        *,
        task_id: str,
        track: str,
        page_rows: list[dict[str, Any]],
        analysis: _CallAnalysis | None,
    ) -> list[dict[str, Any]]:
        if track == TRACK_EXECUTION:
            return [
                _execution_item(
                    task_id,
                    row,
                    analysis.by_event_id.get(int(row["id"]))
                    if analysis is not None
                    else None,
                )
                for row in page_rows
            ]
        return [_audit_item(task_id, row) for row in page_rows]

    # ------------------------------------------------------------------
    # Public query
    # ------------------------------------------------------------------

    def query(
        self,
        task_id: str,
        *,
        viewer: str | None,
        track: str = TRACK_EXECUTION,
        filter_name: str = "all",
        limit: int = DEFAULT_LIMIT,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(task_id, str) or not task_id.strip():
            raise TimelineError("INVALID_ARGUMENT", 400, "taskId is required")
        if track not in TRACKS:
            raise TimelineError(
                "INVALID_ARGUMENT",
                400,
                "track must be 'execution' or 'audit'",
            )
        if filter_name not in FILTERS:
            raise TimelineError(
                "INVALID_ARGUMENT",
                400,
                "filter must be 'all', 'failed' or 'approval'",
            )
        limit = _validate_limit(limit)
        viewer_name = viewer if isinstance(viewer, str) else ""

        with store.ReadOnlyStore(self.db_path) as reader:
            try:
                task = reader.get_task(task_id)
                task_counts = reader.task_counts(task_id)
            except sqlite3.Error as error:
                raise TimelineError(
                    "DATASTORE_UNAVAILABLE",
                    503,
                    "datastore is unavailable",
                ) from error

            # Unknown task and unauthorized task are deliberately identical.
            if task is None or task.get("owner") != viewer_name:
                raise TimelineError(
                    "TASK_NOT_FOUND",
                    404,
                    "task not found or not visible",
                )

            cursor_payload: dict[str, Any] | None = None
            if cursor is not None and cursor != "":
                cursor_payload = self._decode_cursor(cursor)

            if cursor_payload is None:
                all_rows = self._load_rows(reader, task_id=task_id, track=track)
                snapshot = self._register_snapshot(
                    task_id=task_id,
                    track=track,
                    filter_name=filter_name,
                    limit=limit,
                    rows=all_rows,
                )
                rows = all_rows
                last_key: dict[str, Any] | None = None
                # A fresh snapshot includes every row present when it opened.
                has_newer_data = False
            else:
                snapshot = self._resolve_snapshot(
                    cursor_payload,
                    task_id=task_id,
                    track=track,
                    filter_name=filter_name,
                    limit=limit,
                )
                rows = self._load_rows(
                    reader,
                    task_id=task_id,
                    track=track,
                    upper_row_id=snapshot.upper_row_id,
                )
                if store.digest(rows) != snapshot.digest:
                    raise TimelineError(
                        "SNAPSHOT_EXPIRED",
                        410,
                        "snapshot data changed; refresh the timeline",
                    )
                last_key = cursor_payload["lastKey"]
                try:
                    max_row_id = reader.max_row_id(task_id, track)
                except sqlite3.Error as error:
                    raise TimelineError(
                        "SNAPSHOT_EXPIRED",
                        410,
                        "datastore changed while reading the timeline snapshot",
                    ) from error
                has_newer_data = max_row_id > snapshot.upper_row_id

            task_empty = task_counts["events"] == 0 and task_counts["audit"] == 0
            selected, state, filter_available, notice = self._select_rows(
                task_empty=task_empty,
                track=track,
                filter_name=filter_name,
                rows=rows,
            )

            remaining = selected
            if last_key is not None:
                if track == TRACK_EXECUTION:
                    last_execution_key = (
                        int(last_key["n"]),
                        str(last_key["streamId"]),
                        int(last_key["rowId"]),
                    )
                    remaining = [
                        row
                        for row in selected
                        if _event_sort_key(row) > last_execution_key
                    ]
                else:
                    last_audit_key = (
                        int(last_key["rev"]),
                        int(last_key["rowId"]),
                    )
                    remaining = [
                        row
                        for row in selected
                        if _audit_sort_key(row) > last_audit_key
                    ]

            page_rows = remaining[:limit]
            has_more = len(remaining) > limit

            analysis: _CallAnalysis | None = None
            if track == TRACK_EXECUTION:
                analysis = _analyze_calls(rows)

            items = self._build_items(
                task_id=task_id,
                track=track,
                page_rows=page_rows,
                analysis=analysis,
            )

            next_cursor: str | None = None
            if has_more and page_rows:
                last_row = page_rows[-1]
                if track == TRACK_EXECUTION:
                    next_last_key = {
                        "n": int(last_row["n"]),
                        "streamId": last_row["stream_id"],
                        "rowId": int(last_row["id"]),
                    }
                else:
                    next_last_key = {
                        "rev": int(last_row["rev"]),
                        "rowId": int(last_row["row_id"]),
                    }
                next_cursor = self._encode_cursor(
                    {
                        "taskId": task_id,
                        "track": track,
                        "filter": filter_name,
                        "limit": limit,
                        "snapshotId": snapshot.snapshot_id,
                        "lastKey": next_last_key,
                    }
                )

            if track == TRACK_EXECUTION and analysis is not None:
                call_associations = analysis.associations
                orphan_result_count: int | None = analysis.orphan_result_count
                pending_call_count: int | None = analysis.pending_call_count
            else:
                call_associations = []
                orphan_result_count = None
                pending_call_count = None

            return {
                "taskId": task_id,
                "track": track,
                "filter": filter_name,
                "limit": limit,
                "items": items,
                "page": {
                    "count": len(items),
                    "hasMore": has_more,
                    "nextCursor": next_cursor,
                },
                "snapshot": {
                    "id": snapshot.snapshot_id,
                    "upperBound": snapshot.upper_row_id,
                    "ordinalUpperBound": snapshot.ordinal_upper_bound,
                    "createdAt": snapshot.created_at,
                    "hasNewerData": has_newer_data,
                },
                "state": state,
                "filterAvailable": filter_available,
                "notice": notice,
                "hasNewerData": has_newer_data,
                "callAssociations": call_associations,
                "orphanResultCount": orphan_result_count,
                "pendingCallCount": pending_call_count,
            }

    def snapshot_count(self) -> int:
        with self._lock:
            return len(self._snapshots)


def query_timeline(
    db_path: str,
    task_id: str,
    *,
    viewer: str | None,
    track: str = TRACK_EXECUTION,
    filter_name: str = "all",
    limit: int = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> dict[str, Any]:
    """Convenience one-shot query (fresh snapshot and cursor key)."""

    return TimelineService(db_path).query(
        task_id,
        viewer=viewer,
        track=track,
        filter_name=filter_name,
        limit=limit,
        cursor=cursor,
    )
