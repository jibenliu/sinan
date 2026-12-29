"""A write-once local mirror receipt for the accepted run, independent of approval."""

from __future__ import annotations

import json
import re
from typing import Any

from ..acceptance.mode import projection
from ..queries.sessions import connection_reader
from ..service.types import Conflict, Connection, Forbidden, NotFound, ValidationError
from ..service.values import _canonical_json

_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_REASONS = {
    "EXPORTED": {"EXPORTED"},
    "SKIPPED": {"NO_CHANGES", "NOT_CONFIGURED", "WORKSPACE_MISSING", "QUARANTINED"},
    "FAILED": {
        "PERMISSION_DENIED",
        "SNAPSHOT_MISMATCH",
        "OUTPUT_INVALID",
        "EXPORT_FAILED",
        "APPLY_CONFLICT",
        "APPLY_FAILED",
    },
}
_BASIC = {"taskId", "projectId", "status", "reasonCode"}
_SNAPSHOT = {"manifestDigest", "baselineDigest", "fileCount", "deletedCount"}


def _validate(payload: dict[str, Any]) -> None:
    for key in _BASIC:
        value = payload.get(key)
        if not isinstance(value, str) or not value or len(value) > 200:
            raise ValidationError(f"invalid {key}")
    status, reason = payload["status"], payload["reasonCode"]
    if reason not in _REASONS.get(status, ()):
        raise ValidationError("invalid output status or reason")
    required = _BASIC
    if reason in ("EXPORTED", "NO_CHANGES"):
        required = required | _SNAPSHOT
        if status == "EXPORTED":
            required = required | {"markerDigest"}
        for key in required & {"manifestDigest", "baselineDigest", "markerDigest"}:
            if not isinstance(payload.get(key), str) or not _DIGEST.fullmatch(payload[key]):
                raise ValidationError(f"invalid {key}")
        for key in ("fileCount", "deletedCount"):
            if type(payload.get(key)) is not int or not 0 <= payload[key] <= 1_000_000:
                raise ValidationError(f"invalid {key}")
        if payload["fileCount"] > 2048 or bool(payload["fileCount"] + payload["deletedCount"]) != (status == "EXPORTED"):
            raise ValidationError("output counts do not match the result")
        if (payload["manifestDigest"] == payload["baselineDigest"]) != (reason == "NO_CHANGES"):
            raise ValidationError("output fingerprints do not match the result")
    if "appliedToSource" in payload:
        if payload["appliedToSource"] is not True or status != "EXPORTED":
            raise ValidationError("appliedToSource is only valid for an exported result")
        required = required | {"appliedToSource"}
    if set(payload) != required:
        raise ValidationError("unexpected or missing output receipt fields")


def record(
    conn: Connection, *, node_id: str, run_id: str, payload: dict[str, Any], now_text: str,
) -> dict[str, Any]:
    _validate(payload)
    row = conn.execute(
        """SELECT t.*, r.node_id AS owner, r.state AS run_state
           FROM tasks t JOIN runs r ON t.task_id = r.task_id
           WHERE t.task_id = ? AND r.run_id = ? AND t.project_id = ?""",
        (payload["taskId"], run_id, payload["projectId"]),
    ).fetchone()
    if row is None:
        raise NotFound("output task or run not found")
    if node_id != row["owner"]:
        raise Forbidden("only the run owner can report its local output")
    if row["phase"] != "DONE" or row["current_run_id"] != run_id or row["run_state"] != "CLOSED":
        raise Conflict("OUTPUT_NOT_ACCEPTED", "output requires the current accepted run")
    if "output_receipt_json" not in row.keys():
        raise Conflict("OUTPUT_UNAVAILABLE", "output receipts require migration 027")

    result = {**payload, "nodeId": node_id, "runId": run_id}
    if payload["status"] == "EXPORTED":
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", row["task_id"]):
            raise ValidationError("invalid output directory identifier")
        result["directoryName"] = row["task_id"]

    # No update of phase, revision, decisions, verification or delivery pointers.
    if row["output_receipt_json"] is not None:
        saved = json.loads(row["output_receipt_json"])
        if saved != {**result, "recordedAt": saved["recordedAt"]}:
            raise Conflict("OUTPUT_RECEIPT_CONFLICT", "the run already has a different receipt")
        return saved

    approval = conn.execute(
        """SELECT bound_facts_json FROM approvals WHERE task_id = ? AND run_id = ?
           AND kind = 'FINAL' AND state = 'DECIDED' AND choice = 'ACCEPT'
           ORDER BY rowid DESC LIMIT 1""", (row["task_id"], run_id),
    ).fetchone()
    if not approval:
        raise Conflict("OUTPUT_NOT_ACCEPTED", "final acceptance not found")
    facts = json.loads(approval["bound_facts_json"])
    if "manifestDigest" in payload:
        if "attemptId" in facts:
            # The independent vote binds the report. Its baseline lives on
            # the verified attempt, not in the final approval itself.
            accepted = projection(connection_reader(conn), row).get("acceptedCandidate")
            if not accepted:
                raise Conflict("OUTPUT_CANDIDATE_MISMATCH", "accepted verification missing")
            facts = accepted
        for key, field in (("candidateDigest", "manifestDigest"), ("baselineDigest", "baselineDigest")):
            if key in facts and facts[key] != payload[field]:
                raise Conflict("OUTPUT_CANDIDATE_MISMATCH", "output differs from accepted candidate")
    result["recordedAt"] = now_text
    count = conn.execute(
        """UPDATE tasks SET output_receipt_json = ? WHERE task_id = ?
           AND current_run_id = ? AND phase = 'DONE' AND output_receipt_json IS NULL""",
        (_canonical_json(result), row["task_id"], run_id),
    ).rowcount
    if count != 1:
        raise Conflict("OUTPUT_RECEIPT_CONFLICT", "output receipt could not be recorded")
    return result
