"""Register development sessions and apply node-reported session state."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from ..queries.sessions import (
    SESSION_TASK_INITIAL_STATE,
    TERMINAL_TASK_PHASES,
    connection_reader,
    get_session_detail,
)
from ..service.types import (
    Conflict,
    Connection,
    IdGenerator,
    KeyReused,
    NotFound,
    ServiceError,
    ValidationError,
)
from ..service.values import _canonical_json, _digest
from ..workspace_policy import node_workspace_capability

_SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
REPORT_SCOPE = "DS1:report_development_session"
REPORT_STATES = frozenset(
    {
        "ACCEPTED",
        "ACCEPTED_NO_COMMIT",
        "NEEDS_SYNC",
        "ABANDONED",
        "PREPARED",
        "ACTIVE",
    }
)
_SESSION_NODE_MISMATCH_MESSAGE = (
    "cross-node continuation is not implemented; use the node that owns "
    "the session"
)
_MAX_ID_CHARS = 200
_MAX_BRANCH_CHARS = 256
_MAX_REF_CHARS = 256
_MAX_IDEMPOTENCY_KEY_CHARS = 256


def _has_control(value: str) -> bool:
    return any(ord(char) < 32 or ord(char) == 127 for char in value)


def _require_text(name: str, value: Any, max_chars: int) -> str:
    if not isinstance(value, str) or not value:
        raise ValidationError(f"{name} is required")
    if len(value) > max_chars or _has_control(value):
        raise ValidationError(
            f"{name} must be at most {max_chars} characters without control characters"
        )
    return value


def _optional_ref(name: str, value: Any) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) > _MAX_REF_CHARS or _has_control(value):
        raise ValidationError(
            f"{name} must be a bounded string without control characters"
        )
    return value


def development_session_tables_exist(conn: Any) -> bool:
    rows = conn.execute(
        """
        SELECT name FROM sqlite_master
        WHERE type = 'table' AND name IN (
            'development_sessions', 'development_session_tasks'
        )
        """
    ).fetchall()
    return {row["name"] for row in rows} == {
        "development_sessions",
        "development_session_tasks",
    }


def default_branch(session_id: str) -> str:
    return f"sinan/{session_id}"


def validate_version(value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or value.keys() != {"latestTaskId", "baseCommit", "headCommit"}:
        raise ValidationError("expectedSessionVersion requires latestTaskId, baseCommit and headCommit")
    task_id = _require_text("latestTaskId", value["latestTaskId"], _MAX_ID_CHARS)
    for key in ("baseCommit", "headCommit"):
        if not isinstance(value[key], str) or not re.fullmatch(
            r"[0-9a-f]{40}(?:[0-9a-f]{24})?", value[key]
        ):
            raise ValidationError(f"expectedSessionVersion.{key} must be a full Git commit id")
    return {
        "latestTaskId": task_id,
        "baseCommit": value["baseCommit"],
        "headCommit": value["headCommit"],
    }


def _version_conflict() -> Conflict:
    return Conflict(
        "DEVELOPMENT_SESSION_VERSION_MISMATCH",
        "the selected version is missing, incomplete or changed, select it again or start separately",
    )


def _matches_version(row: Any, node_id: str, expected: dict[str, str]) -> bool:
    return (
        row is not None
        and row["node_id"] == node_id
        and row["state"] == "ACTIVE"
        and row["branch"] == default_branch(row["session_id"])
        and row["last_task_id"] == expected["latestTaskId"]
        and row["last_task_state"] in ("ACCEPTED", "ACCEPTED_NO_COMMIT")
        and row["base_commit"] == expected["baseCommit"]
        and row["head_commit"] == expected["headCommit"]
    )


def require_version_support(workspace: dict[str, Any] | None) -> None:
    if not workspace or not workspace.get("supportsSessionVersion"):
        raise Conflict(
            "WORKSPACE_SESSION_UNAVAILABLE",
            "cannot verify the selected Git version on this worker, start a separate task",
        )


def verify_version_claim(conn: Connection, task: Any, node_id: str) -> None:
    """A worker may have changed its workspace policy since creation."""
    workspace = node_workspace_capability(
        conn, project_id=task["project_id"], node_id=node_id,
    )
    require_version_support(workspace)
    session_id = task["development_session"]
    row = conn.execute(
        "SELECT * FROM development_sessions WHERE session_id = ? AND project_id = ?",
        (session_id, task["project_id"]),
    ).fetchone()
    expected = json.loads(task["expected_session_version_json"])
    if (
        not _matches_version(row, node_id, expected)
        or _active_task_id(conn, session_id) != task["task_id"]
    ):
        raise _version_conflict()


def _check_session_version(
    conn: Connection,
    row: Any,
    node_id: str,
    expected: dict[str, str],
) -> None:
    """Check live task phases and the last linked task inside the create transaction."""
    session_id = row["session_id"]
    if _active_task_id(conn, session_id):
        raise Conflict(
            "DEVELOPMENT_SESSION_BUSY",
            "a task is using this branch, wait and reselect its version or start separately",
        )
    latest = conn.execute(
        """
        SELECT link.task_id, link.state, link.head_commit, task.phase
        FROM development_session_tasks AS link
        JOIN tasks AS task ON task.task_id = link.task_id
        WHERE link.session_id = ? ORDER BY link.rowid DESC LIMIT 1
        """,
        (session_id,),
    ).fetchone()
    if (
        not _matches_version(row, node_id, expected)
        or latest is None
        or latest["phase"] != "DONE"
        or latest["state"] != row["last_task_state"]
        or latest["task_id"] != row["last_task_id"]
        or latest["head_commit"] != row["head_commit"]
    ):
        raise _version_conflict()


def prepare_session_for_task(
    conn: Connection,
    *,
    project_id: str,
    node_id: str,
    creator: str,
    session_id: str,
    now_text: str,
    expected_version: dict[str, str] | None = None,
) -> str:
    """Validate an explicit session or register a new active one.

    The caller owns the transaction; rejected requests must not silently
    create a second session with the same id in another project or node.
    """
    row = conn.execute(
        "SELECT * FROM development_sessions WHERE session_id = ?",
        (session_id,),
    ).fetchone()
    if row is not None:
        if row["project_id"] != project_id:
            raise Conflict(
                "DEVELOPMENT_SESSION_PROJECT_MISMATCH",
                f"development session {session_id} belongs to another project",
            )
        if row["node_id"] and row["node_id"] != node_id:
            raise Conflict(
                "DEVELOPMENT_SESSION_NODE_MISMATCH",
                f"development session {session_id} is bound to node "
                f"{row['node_id']}; {_SESSION_NODE_MISMATCH_MESSAGE}",
            )
        if row["state"] == "NEEDS_SYNC":
            raise Conflict(
                "DEVELOPMENT_SESSION_NEEDS_SYNC",
                f"development session {session_id} needs manual sync before it "
                "can continue",
            )
        if row["state"] == "CLOSED":
            raise Conflict(
                "DEVELOPMENT_SESSION_CLOSED",
                f"development session {session_id} is closed",
            )
        if expected_version is not None:
            _check_session_version(conn, row, node_id, expected_version)
        return session_id
    if expected_version is not None:
        raise _version_conflict()
    conn.execute(
        """
        INSERT INTO development_sessions(
            session_id, project_id, branch, state, base_ref, base_commit,
            head_commit, node_id, active_task_id, creator, task_count,
            created_at, updated_at
        ) VALUES (?, ?, ?, 'ACTIVE', NULL, NULL, NULL, ?, NULL, ?, 0, ?, ?)
        """,
        (
            session_id,
            project_id,
            default_branch(session_id),
            node_id,
            creator,
            now_text,
            now_text,
        ),
    )
    return session_id


def allocate_session_id(
    conn: Connection,
    *,
    ids: IdGenerator,
    attempts: int = 8,
) -> str:
    """Allocate a stable, valid, unused ``sess-*`` identifier."""
    for _ in range(attempts):
        raw = ids.new_id("sess")
        if not isinstance(raw, str) or not raw:
            raise ServiceError(
                "SESSION_ID_INVALID",
                "generated development session id is not a valid identifier",
                status=500,
            )
        # Production id generators return long random ids; keep the stable,
        # bounded ``sess-<12hex>`` shape (deterministic test generators such
        # as ``sess-1`` remain valid as-is).
        suffix = raw[len("sess-"):] if raw.startswith("sess-") else raw
        candidate = f"sess-{suffix[:12]}"
        if not isinstance(candidate, str) or not _SESSION_RE.fullmatch(candidate):
            raise ServiceError(
                "SESSION_ID_INVALID",
                "generated development session id is not a valid identifier",
                status=500,
            )
        exists = conn.execute(
            "SELECT 1 FROM development_sessions WHERE session_id = ?",
            (candidate,),
        ).fetchone()
        if exists is None:
            return candidate
    raise ServiceError(
        "SESSION_ID_EXHAUSTED",
        "could not allocate a unique development session id",
        status=500,
    )


def _active_task_id(conn: Connection, session_id: str) -> str | None:
    placeholders = ", ".join("?" for _ in TERMINAL_TASK_PHASES)
    row = conn.execute(
        f"""
        SELECT link.task_id
        FROM development_session_tasks AS link
        JOIN tasks AS task ON task.task_id = link.task_id
        WHERE link.session_id = ?
          AND task.phase NOT IN ({placeholders})
        ORDER BY link.rowid ASC
        LIMIT 1
        """,
        (session_id, *TERMINAL_TASK_PHASES),
    ).fetchone()
    return str(row["task_id"]) if row is not None else None


def link_task_to_session(
    conn: Connection,
    *,
    session_id: str,
    project_id: str,
    task_id: str,
    node_id: str,
    creator: str | None,
    now_text: str,
) -> None:
    """Associate a freshly inserted task and refresh session counters."""
    conn.execute(
        """
        INSERT INTO development_session_tasks(
            session_id, task_id, project_id, node_id, run_id, branch, state,
            base_ref, base_commit, head_commit, creator, created_at, updated_at
        ) VALUES (?, ?, ?, ?, NULL, ?, ?, NULL, NULL, NULL, ?, ?, ?)
        """,
        (
            session_id,
            task_id,
            project_id,
            node_id,
            default_branch(session_id),
            SESSION_TASK_INITIAL_STATE,
            creator,
            now_text,
            now_text,
        ),
    )
    conn.execute(
        """
        UPDATE development_sessions
        SET task_count = (
                SELECT COUNT(*) FROM development_session_tasks
                WHERE session_id = ?
            ),
            active_task_id = ?,
            updated_at = ?
        WHERE session_id = ?
        """,
        (
            session_id,
            _active_task_id(conn, session_id),
            now_text,
            session_id,
        ),
    )


def _next_session_state(current: str, reported: str) -> str:
    # NEEDS_SYNC/CLOSED are sticky until an operator reconciles the session
    # outside the coordinator; a later task report must not silently reopen it.
    if current in ("NEEDS_SYNC", "CLOSED"):
        return current
    if reported == "NEEDS_SYNC":
        return "NEEDS_SYNC"
    return "ACTIVE"


@dataclass(frozen=True, kw_only=True, repr=False)
class ReportDevelopmentSession:
    node_id: str
    session_id: str
    task_id: str
    run_id: str
    branch: str
    state: str
    base_ref: str | None
    base_commit: str | None
    head_commit: str | None
    idempotency_key: str
    request_digest: str

    def apply(
        self,
        conn: Connection,
        *,
        now_text: str,
    ) -> dict[str, Any]:
        idem = conn.execute(
            """
            SELECT request_digest, response_json
            FROM idempotency_keys
            WHERE scope = ? AND idempotency_key = ?
            """,
            (REPORT_SCOPE, self.idempotency_key),
        ).fetchone()
        if idem is not None:
            if idem["request_digest"] != self.request_digest:
                raise KeyReused()
            return json.loads(idem["response_json"])

        session = conn.execute(
            "SELECT * FROM development_sessions WHERE session_id = ?",
            (self.session_id,),
        ).fetchone()
        if session is None:
            raise NotFound("development session not found")
        task = conn.execute(
            "SELECT * FROM tasks WHERE task_id = ?",
            (self.task_id,),
        ).fetchone()
        if task is None:
            raise NotFound("task not found")
        if task["project_id"] != session["project_id"]:
            raise Conflict(
                "DEVELOPMENT_SESSION_PROJECT_MISMATCH",
                f"task {self.task_id} and development session "
                f"{self.session_id} belong to different projects",
            )
        if session["node_id"] and session["node_id"] != self.node_id:
            raise Conflict(
                "DEVELOPMENT_SESSION_NODE_MISMATCH",
                f"development session {self.session_id} is bound to node "
                f"{session['node_id']}; {_SESSION_NODE_MISMATCH_MESSAGE}",
            )
        run = conn.execute(
            "SELECT task_id, node_id FROM runs WHERE run_id = ?",
            (self.run_id,),
        ).fetchone()
        if run is not None:
            if run["task_id"] != self.task_id:
                raise ValidationError("runId does not match taskId")
            if run["node_id"] != self.node_id:
                raise ServiceError(
                    "NODE_FORBIDDEN",
                    "run is assigned to another node",
                    status=403,
                )
        else:
            assignment = conn.execute(
                """
                SELECT 1 FROM commands
                WHERE task_id = ? AND target_node_id = ?
                LIMIT 1
                """,
                (self.task_id, self.node_id),
            ).fetchone()
            if assignment is None:
                raise ServiceError(
                    "NODE_FORBIDDEN",
                    "node is not assigned to this task",
                    status=403,
                )
        linked = conn.execute(
            """
            SELECT 1 FROM development_session_tasks
            WHERE session_id = ? AND task_id = ?
            """,
            (self.session_id, self.task_id),
        ).fetchone()
        if linked is None:
            task_columns = task.keys()
            task_session = (
                task["development_session"]
                if "development_session" in task_columns
                else None
            )
            if task_session not in (None, self.session_id):
                raise Conflict(
                    "DEVELOPMENT_SESSION_MISMATCH",
                    f"task {self.task_id} belongs to development session "
                    f"{task_session}",
                )
        conn.execute(
            """
            INSERT INTO development_session_tasks(
                session_id, task_id, project_id, node_id, run_id, branch,
                state, base_ref, base_commit, head_commit, creator,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_id, task_id) DO UPDATE SET
                node_id = COALESCE(excluded.node_id, development_session_tasks.node_id),
                run_id = COALESCE(excluded.run_id, development_session_tasks.run_id),
                branch = COALESCE(excluded.branch, development_session_tasks.branch),
                state = excluded.state,
                base_ref = COALESCE(excluded.base_ref, development_session_tasks.base_ref),
                base_commit = COALESCE(excluded.base_commit, development_session_tasks.base_commit),
                head_commit = COALESCE(excluded.head_commit, development_session_tasks.head_commit),
                updated_at = excluded.updated_at
            """,
            (
                self.session_id,
                self.task_id,
                task["project_id"],
                self.node_id,
                self.run_id,
                self.branch,
                self.state,
                self.base_ref,
                self.base_commit,
                self.head_commit,
                task["creator"],
                now_text,
                now_text,
            ),
        )
        task_count = conn.execute(
            """
            SELECT COUNT(*) AS n FROM development_session_tasks
            WHERE session_id = ?
            """,
            (self.session_id,),
        ).fetchone()["n"]
        active_task_id = _active_task_id(conn, self.session_id)
        session_state = _next_session_state(session["state"], self.state)
        conn.execute(
            """
            UPDATE development_sessions
            SET state = ?,
                branch = COALESCE(?, branch),
                base_ref = COALESCE(base_ref, ?),
                base_commit = COALESCE(base_commit, ?),
                head_commit = COALESCE(?, head_commit),
                node_id = COALESCE(node_id, ?),
                active_task_id = ?,
                last_task_id = ?,
                last_task_state = ?,
                task_count = ?,
                updated_at = ?
            WHERE session_id = ?
            """,
            (
                session_state,
                self.branch,
                self.base_ref,
                self.base_commit,
                self.head_commit,
                self.node_id,
                active_task_id,
                self.task_id,
                self.state,
                task_count,
                now_text,
                self.session_id,
            ),
        )
        response = get_session_detail(
            connection_reader(conn),
            project_id=session["project_id"],
            session_id=self.session_id,
        )
        conn.execute(
            """
            INSERT INTO idempotency_keys(
                scope, idempotency_key, request_digest, response_json,
                resource_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                REPORT_SCOPE,
                self.idempotency_key,
                self.request_digest,
                _canonical_json(response),
                self.session_id,
                now_text,
                now_text,
            ),
        )
        return response


def prepare_report_development_session(
    *,
    node_id: Any,
    session_id: Any,
    task_id: Any,
    run_id: Any,
    branch: Any,
    state: Any,
    base_ref: Any = None,
    base_commit: Any = None,
    head_commit: Any = None,
    idempotency_key: Any,
) -> ReportDevelopmentSession:
    normalized_node = _require_text("nodeId", node_id, 128)
    normalized_session = _require_text("sessionId", session_id, 64)
    if not _SESSION_RE.fullmatch(normalized_session):
        raise ValidationError(
            "sessionId must be a short identifier "
            "(letters, digits, '.', '_', '-')"
        )
    normalized_task = _require_text("taskId", task_id, _MAX_ID_CHARS)
    normalized_run = _require_text("runId", run_id, _MAX_ID_CHARS)
    normalized_branch = _require_text("branch", branch, _MAX_BRANCH_CHARS)
    if not isinstance(state, str) or state not in REPORT_STATES:
        raise ValidationError(
            "state must be one of " + ", ".join(sorted(REPORT_STATES))
        )
    normalized_base_ref = _optional_ref("baseRef", base_ref)
    normalized_base_commit = _optional_ref("baseCommit", base_commit)
    normalized_head_commit = _optional_ref("headCommit", head_commit)
    normalized_key = _require_text(
        "Idempotency-Key", idempotency_key, _MAX_IDEMPOTENCY_KEY_CHARS
    )
    request_digest = _digest(
        {
            "nodeId": normalized_node,
            "sessionId": normalized_session,
            "taskId": normalized_task,
            "runId": normalized_run,
            "branch": normalized_branch,
            "state": state,
            "baseRef": normalized_base_ref,
            "baseCommit": normalized_base_commit,
            "headCommit": normalized_head_commit,
        }
    )
    return ReportDevelopmentSession(
        node_id=normalized_node,
        session_id=normalized_session,
        task_id=normalized_task,
        run_id=normalized_run,
        branch=normalized_branch,
        state=state,
        base_ref=normalized_base_ref,
        base_commit=normalized_base_commit,
        head_commit=normalized_head_commit,
        idempotency_key=normalized_key,
        request_digest=request_digest,
    )
