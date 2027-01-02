"""Validated, bounded node reports for applying an accepted result to its project.

The output mirror receipt remains write-once. This mutable state is separate so
a local conflict can be inspected and retried after the accepted copy has
already been preserved in the worker output directory.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

from ..service.types import Conflict, Connection, Forbidden, NotFound, ValidationError
from ..service.values import _canonical_json

MAX_CONFLICT_PATHS = 20
MAX_CONFLICT_PATH_CHARS = 200
_REASONS = {
    "APPLIED": {"APPLIED"},
    "SKIPPED": {"NO_CHANGES"},
    "FAILED": {"APPLY_CONFLICT", "APPLY_FAILED"},
}
_FIELDS = {
    "taskId",
    "projectId",
    "status",
    "reasonCode",
    "attempt",
    "conflictCount",
    "conflictPaths",
}


def _safe_path(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > MAX_CONFLICT_PATH_CHARS
        or value != value.strip()
        or value.startswith("/")
        or "\\" in value
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
    ):
        raise ValidationError("invalid conflict path")
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValidationError("invalid conflict path")
    return value


def _validate(payload: dict[str, Any]) -> None:
    if set(payload) != _FIELDS:
        raise ValidationError("unexpected or missing output apply fields")
    for key in ("taskId", "projectId"):
        value = payload.get(key)
        if not isinstance(value, str) or not value or len(value) > 200:
            raise ValidationError(f"invalid {key}")
    status, reason = payload.get("status"), payload.get("reasonCode")
    if not isinstance(status, str) or not isinstance(reason, str):
        raise ValidationError("invalid output apply status")
    if reason not in _REASONS.get(status, ()):
        raise ValidationError("invalid output apply status or reason")
    attempt = payload.get("attempt")
    if type(attempt) is not int or not 0 <= attempt <= 10_000:
        raise ValidationError("invalid output apply attempt")
    count = payload.get("conflictCount")
    if type(count) is not int or not 0 <= count <= 1_000_000:
        raise ValidationError("invalid conflict count")
    raw = payload.get("conflictPaths")
    if not isinstance(raw, list) or len(raw) > MAX_CONFLICT_PATHS:
        raise ValidationError("invalid conflict paths")
    paths = [_safe_path(item) for item in raw]
    if len(set(paths)) != len(paths):
        raise ValidationError("duplicate conflict path")
    if reason == "APPLY_CONFLICT":
        if count < 1 or not paths or len(paths) > count:
            raise ValidationError("a conflict must report bounded paths")
    elif count != 0 or paths:
        raise ValidationError("conflict fields are only valid for a conflict")


def _payload_matches(saved: Mapping[str, Any], expected: Mapping[str, Any]) -> bool:
    return all(saved.get(key) == value for key, value in expected.items())


def record(
    conn: Connection,
    *,
    node_id: str,
    run_id: str,
    payload: dict[str, Any],
    now_text: str,
) -> dict[str, Any]:
    _validate(payload)
    row = conn.execute(
        """SELECT t.*, r.node_id AS owner, r.state AS run_state
           FROM tasks t JOIN runs r ON t.task_id = r.task_id
           WHERE t.task_id = ? AND r.run_id = ? AND t.project_id = ?""",
        (payload["taskId"], run_id, payload["projectId"]),
    ).fetchone()
    if row is None:
        raise NotFound("output apply task or run not found")
    if node_id != row["owner"]:
        raise Forbidden("only the run owner can report its project apply")
    if row["phase"] != "DONE" or row["current_run_id"] != run_id or row["run_state"] != "CLOSED":
        raise Conflict("OUTPUT_NOT_ACCEPTED", "apply report requires the current accepted run")
    if "output_apply_json" not in row.keys():
        raise Conflict("OUTPUT_UNAVAILABLE", "output apply reports require migration 030")
    if not row["output_receipt_json"]:
        raise Conflict("OUTPUT_NOT_ACCEPTED", "apply report requires an output mirror receipt")
    receipt = json.loads(row["output_receipt_json"])
    if receipt.get("status") != "EXPORTED" or receipt.get("runId") != run_id:
        raise Conflict("OUTPUT_NOT_ACCEPTED", "apply report requires an exported mirror")

    result = {
        **payload,
        "runId": run_id,
        "nodeId": node_id,
    }
    raw_saved = row["output_apply_json"]
    saved = json.loads(raw_saved) if raw_saved else None
    if isinstance(saved, dict):
        if saved.get("attempt") == payload["attempt"]:
            if not _payload_matches(saved, result):
                raise Conflict("OUTPUT_APPLY_CONFLICT", "this attempt already reported different facts")
            return saved
        if payload["attempt"] < int(saved.get("attempt", 0)):
            # A delayed report must never roll the projection back. Returning
            # the newer projection lets the sender confirm it is superseded.
            return saved
        if saved.get("status") != "FAILED" or payload["attempt"] != int(saved["attempt"]) + 1:
            raise Conflict("OUTPUT_APPLY_ATTEMPT", "apply reports must advance one failed attempt")
    elif payload["attempt"] != 0:
        raise Conflict("OUTPUT_APPLY_ATTEMPT", "the first apply report must use attempt 0")

    result["recordedAt"] = now_text
    updated = conn.execute(
        """UPDATE tasks SET output_apply_json = ?
           WHERE task_id = ? AND current_run_id = ? AND phase = 'DONE'
             AND output_apply_json IS ?""",
        (_canonical_json(result), row["task_id"], run_id, raw_saved),
    ).rowcount
    if updated != 1:
        raise Conflict("OUTPUT_APPLY_CONFLICT", "output apply state changed concurrently")
    return result
