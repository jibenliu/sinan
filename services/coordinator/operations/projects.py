"""Host-authenticated project registration and retirement operations."""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from ..queries.projects import PROJECT_ID_RE, projects_table_exists
from ..service.types import (
    Conflict,
    Connection,
    IdGenerator,
    NotFound,
    ServiceError,
    ValidationError,
)

HOST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
FINGERPRINT_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_NODE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_URL_CREDENTIALS_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://[^/]*@")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

_REGISTER_FIELDS = frozenset(
    {
        "projectId",
        "displayName",
        "kind",
        "sourceLabel",
        "sourceFingerprint",
        "hostId",
        "hostLabel",
        "gitRemoteIdentity",
        "profileSummary",
        "requireIdle",
    }
)
# Host-local directory paths must never reach the coordinator. Reject these
# fields explicitly so a future client cannot accidentally persist them.
_FORBIDDEN_PATH_FIELDS = frozenset(
    {
        "path",
        "sourcePath",
        "source_path",
        "absolutePath",
        "absolute_path",
        "directory",
        "root",
        "workspacePath",
        "workspace_path",
    }
)
_PROFILE_SUMMARY_FIELDS = frozenset(
    {
        "schemaVersion",
        "projectId",
        "allowedModes",
        "defaultMode",
        "deliveryProfiles",
        "hasSource",
        "hasBaseRef",
        "hasWorktreeRoot",
        "hasOutputDir",
        "outputSessionIndex",
        "applyToSource",
        "assertionPackCount",
        "hasAssertionMapping",
        "hasTestRunnerConfig",
    }
)
_WORKSPACE_MODES = frozenset({"auto", "isolated_copy", "git_worktree"})
_KINDS = frozenset({"git", "folder"})
_TERMINAL_TASK_PHASES = ("DONE", "CANCELLED", "FAILED")


def _bounded_text(
    payload: dict[str, Any],
    name: str,
    *,
    limit: int,
    required: bool = True,
) -> str | None:
    value = payload.get(name)
    if value is None:
        if required:
            raise ValidationError(f"{name} is required")
        return None
    if not isinstance(value, str):
        raise ValidationError(f"{name} must be a string")
    text = value.strip()
    if not text:
        raise ValidationError(f"{name} must not be empty")
    if len(text) > limit:
        raise ValidationError(f"{name} must be at most {limit} characters")
    if _CONTROL_RE.search(text):
        raise ValidationError(f"{name} must not contain control characters")
    return text


def _validate_project_id(value: Any) -> str:
    if not isinstance(value, str) or not PROJECT_ID_RE.fullmatch(value):
        raise ValidationError(
            "projectId must start with a letter and contain only letters, "
            "digits, '.', '_' or '-' (at most 64 characters)"
        )
    return value


def _validate_node_id(value: Any) -> str:
    if not isinstance(value, str) or not _NODE_ID_RE.fullmatch(value):
        raise ValidationError("nodeId is invalid")
    return value


def _sanitize_profile_summary(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValidationError("profileSummary must be an object")
    unknown = sorted(set(raw) - _PROFILE_SUMMARY_FIELDS)
    if unknown:
        raise ValidationError(
            "unknown profileSummary field(s): " + ", ".join(unknown)
        )
    result: dict[str, Any] = {}
    for key, value in raw.items():
        if key == "allowedModes":
            if (
                isinstance(value, list)
                and len(value) <= 32
                and value
                and len(set(value)) == len(value)
                and all(isinstance(item, str) and item in _WORKSPACE_MODES for item in value)
            ):
                result[key] = list(value)
            else:
                raise ValidationError("profileSummary.allowedModes is invalid")
            continue
        if key == "deliveryProfiles":
            if (
                isinstance(value, list)
                and len(value) <= 32
                and all(isinstance(item, str) and 0 < len(item) <= 64 for item in value)
            ):
                result[key] = list(value)
            else:
                raise ValidationError("profileSummary.deliveryProfiles is invalid")
            continue
        if isinstance(value, bool):
            result[key] = value
            continue
        if isinstance(value, int) and not isinstance(value, bool):
            if 0 <= value <= 10000:
                result[key] = value
            continue
        if isinstance(value, str) and len(value) <= 64 and not _CONTROL_RE.search(value):
            if key == "allowedModes":
                continue
            result[key] = value
    if len(json.dumps(result, sort_keys=True, separators=(",", ":"))) > 4096:
        raise ValidationError("profileSummary is too large")
    return result


def _parse_registration(
    payload: dict[str, Any],
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValidationError("request body must be an object")
    forbidden = sorted(set(payload) & _FORBIDDEN_PATH_FIELDS)
    if forbidden:
        raise ValidationError(
            "host-local paths must not be sent to the coordinator: "
            + ", ".join(forbidden)
        )
    unknown = sorted(set(payload) - _REGISTER_FIELDS)
    if unknown:
        raise ValidationError(
            "unknown project registration field(s): " + ", ".join(unknown)
        )
    project_id = payload.get("projectId")
    if project_id is not None:
        if not isinstance(project_id, str):
            raise ValidationError("projectId must be a string or null")
        project_id = _validate_project_id(project_id.strip())
    display_name = _bounded_text(payload, "displayName", limit=80)
    kind = payload.get("kind")
    if kind not in _KINDS:
        raise ValidationError("kind must be git or folder")
    source_label = _bounded_text(payload, "sourceLabel", limit=80)
    assert source_label is not None and display_name is not None
    if (
        source_label in {".", ".."}
        or "/" in source_label
        or "\\" in source_label
    ):
        raise ValidationError("sourceLabel must be a leaf directory label")
    fingerprint = _bounded_text(payload, "sourceFingerprint", limit=100)
    if fingerprint is None or not FINGERPRINT_RE.fullmatch(fingerprint):
        raise ValidationError(
            "sourceFingerprint must be 'sha256:' followed by 64 lowercase hex"
        )
    host_id = _bounded_text(payload, "hostId", limit=64)
    if host_id is None or not HOST_ID_RE.fullmatch(host_id):
        raise ValidationError("hostId is invalid")
    host_label = _bounded_text(payload, "hostLabel", limit=64)
    remote = _bounded_text(
        payload,
        "gitRemoteIdentity",
        limit=240,
        required=False,
    )
    if remote is not None and _URL_CREDENTIALS_RE.match(remote):
        raise ValidationError("gitRemoteIdentity must not contain credentials")
    profile_summary = _sanitize_profile_summary(payload.get("profileSummary"))
    return {
        "project_id": project_id,
        "display_name": display_name,
        "kind": kind,
        "source_label": source_label,
        "source_fingerprint": fingerprint,
        "host_id": host_id,
        "host_label": host_label,
        "git_remote_identity": remote,
        "profile_summary": profile_summary,
    }


def _assert_node_not_bound_elsewhere(
    conn: Connection,
    *,
    node_id: str,
    project_id: str,
) -> None:
    node_row = conn.execute(
        "SELECT project_id FROM nodes WHERE node_id = ?",
        (node_id,),
    ).fetchone()
    if (
        node_row is not None
        and node_row["project_id"]
        and node_row["project_id"] != project_id
    ):
        raise Conflict(
            "NODE_PROJECT_MISMATCH",
            f"node {node_id} is bound to another project",
        )
    other = conn.execute(
        """
        SELECT project_id FROM projects
        WHERE worker_node_id = ? AND removed_at IS NULL AND project_id != ?
        """,
        (node_id, project_id),
    ).fetchone()
    if other is not None:
        raise Conflict(
            "NODE_ALREADY_BOUND",
            f"node {node_id} is already the worker for project "
            f"{other['project_id']}",
        )


def _next_project_id(conn: Connection, ids: IdGenerator) -> str:
    for _ in range(8):
        candidate = ids.new_id("prj")
        try:
            candidate = _validate_project_id(candidate)
        except ValidationError:
            candidate = f"prj-{candidate}"[:64]
        if conn.execute(
            "SELECT 1 FROM projects WHERE project_id = ?",
            (candidate,),
        ).fetchone() is None:
            return candidate
    raise ServiceError(
        "PROJECT_ID_EXHAUSTED",
        "could not allocate a unique project id",
        status=500,
    )


def _assert_idle(conn: Connection, project_id: str) -> None:
    placeholders = ", ".join("?" for _ in _TERMINAL_TASK_PHASES)
    active = conn.execute(
        f"""
        SELECT COUNT(*) AS n FROM tasks
        WHERE project_id = ? AND phase NOT IN ({placeholders})
        """,
        (project_id, *_TERMINAL_TASK_PHASES),
    ).fetchone()
    if active is not None and active["n"] > 0:
        raise Conflict(
            "PROJECT_HAS_ACTIVE_TASKS",
            "project has active tasks; finish or cancel them before changing this project",
        )


def register_project(
    conn: Connection,
    *,
    node_id: str,
    payload: dict[str, Any],
    ids: IdGenerator,
    now_text: str,
) -> dict[str, Any]:
    if not projects_table_exists(conn):
        raise ServiceError(
            "PROJECT_STORAGE_MISSING",
            "project registry storage is not initialized",
            status=500,
        )
    node_id = _validate_node_id(node_id)
    parsed = _parse_registration(payload)
    refresh = "requireIdle" in payload
    if refresh and (payload["requireIdle"] is not True or not parsed["project_id"]):
        raise ValidationError("requireIdle requires true and an existing projectId")
    project_id = parsed["project_id"] or _next_project_id(conn, ids)
    existing = conn.execute(
        "SELECT * FROM projects WHERE project_id = ?",
        (project_id,),
    ).fetchone()
    if refresh and existing is None:
        raise NotFound("project not found")
    if existing is not None:
        if existing["removed_at"] is not None:
            raise Conflict(
                "PROJECT_REMOVED",
                "projectId is retired and cannot be reused",
            )
        if (
            existing["host_id"] != parsed["host_id"]
            or existing["worker_node_id"] != node_id
        ):
            raise Conflict(
                "PROJECT_ALREADY_BOUND",
                "project is already registered to another host or worker",
            )
        if (
            existing["source_fingerprint"] != parsed["source_fingerprint"]
            or existing["kind"] != parsed["kind"]
        ):
            raise Conflict(
                "PROJECT_SOURCE_CONFLICT",
                "project is already bound to a different local directory",
            )
        _assert_node_not_bound_elsewhere(
            conn,
            node_id=node_id,
            project_id=project_id,
        )
        if refresh:
            _assert_idle(conn, project_id)
            # Retire the old catalog in this same transaction. Even a request
            # with no preview receipt must wait for the new worker heartbeat.
            conn.execute(
                """
                INSERT INTO nodes(node_id, project_id, harness, capability_ref, capabilities_json,
                                  device_version, last_seen, last_cursor, created_at, updated_at)
                VALUES (?, ?, '', '', ?, NULL, '', NULL, ?, ?)
                ON CONFLICT(node_id) DO UPDATE SET
                    project_id=excluded.project_id, capabilities_json=excluded.capabilities_json,
                    last_seen='', updated_at=excluded.updated_at
                """,
                (node_id, project_id, json.dumps([{"type": "projectRefreshing"}]), now_text, now_text),
            )
        conn.execute(
            """
            UPDATE projects
            SET display_name = ?, source_label = ?, host_label = ?,
                git_remote_identity = ?, profile_summary_json = ?,
                updated_at = ?
            WHERE project_id = ?
            """,
            (
                parsed["display_name"],
                parsed["source_label"],
                parsed["host_label"],
                parsed["git_remote_identity"],
                json.dumps(
                    parsed["profile_summary"],
                    sort_keys=True,
                    separators=(",", ":"),
                ),
                now_text,
                project_id,
            ),
        )
        return {"project_id": project_id, "created": False}
    _assert_node_not_bound_elsewhere(
        conn,
        node_id=node_id,
        project_id=project_id,
    )
    conn.execute(
        """
        INSERT INTO projects(
            project_id, display_name, kind, source_label,
            source_fingerprint, host_id, host_label, worker_node_id,
            git_remote_identity, profile_summary_json,
            created_at, updated_at, removed_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
        """,
        (
            project_id,
            parsed["display_name"],
            parsed["kind"],
            parsed["source_label"],
            parsed["source_fingerprint"],
            parsed["host_id"],
            parsed["host_label"],
            node_id,
            parsed["git_remote_identity"],
            json.dumps(
                parsed["profile_summary"],
                sort_keys=True,
                separators=(",", ":"),
            ),
            now_text,
            now_text,
        ),
    )
    return {"project_id": project_id, "created": True}


def remove_project(
    conn: Connection,
    *,
    node_id: str,
    project_id: str,
    now_text: str,
) -> dict[str, Any]:
    if not projects_table_exists(conn):
        raise ServiceError(
            "PROJECT_STORAGE_MISSING",
            "project registry storage is not initialized",
            status=500,
        )
    node_id = _validate_node_id(node_id)
    project_id = _validate_project_id(project_id)
    row = conn.execute(
        "SELECT * FROM projects WHERE project_id = ?",
        (project_id,),
    ).fetchone()
    if row is None:
        raise NotFound("project not found")
    if row["worker_node_id"] != node_id:
        raise Conflict(
            "PROJECT_BINDING_MISMATCH",
            "project is not bound to this worker node",
        )
    if row["removed_at"] is not None:
        return {"projectId": project_id, "removed": True, "alreadyRemoved": True}
    _assert_idle(conn, project_id)
    conn.execute(
        """
        UPDATE projects
        SET removed_at = ?, updated_at = ?
        WHERE project_id = ? AND removed_at IS NULL
        """,
        (now_text, now_text, project_id),
    )
    return {"projectId": project_id, "removed": True, "alreadyRemoved": False}
