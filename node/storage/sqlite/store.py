from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from node.core.ports.workspace import WorkspaceHandle


SCHEMA = """
CREATE TABLE IF NOT EXISTS node_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS node_code_rechecks (
    run_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    bundle_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    binding_json TEXT NOT NULL,
    state TEXT NOT NULL,
    queued_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_code_recheck_state ON node_code_rechecks(state);

CREATE TABLE IF NOT EXISTS node_output_receipts (
    run_id TEXT PRIMARY KEY,
    node_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt REAL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_output_due ON node_output_receipts(node_id, next_attempt);

CREATE TABLE IF NOT EXISTS node_source_apply_reports (
    run_id TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    node_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt REAL DEFAULT 0,
    PRIMARY KEY (run_id, attempt)
);
CREATE INDEX IF NOT EXISTS idx_source_apply_due
    ON node_source_apply_reports(node_id, next_attempt);

CREATE TABLE IF NOT EXISTS node_inbox (
    command_id TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    cursor TEXT NOT NULL,
    status TEXT NOT NULL,
    claim_json TEXT,
    receipt_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS node_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS node_workspaces (
    run_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    handle_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS node_baselines (
    run_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL UNIQUE,
    baseline_digest TEXT NOT NULL,
    layout_digest TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS node_candidates (
    candidate_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    generation INTEGER NOT NULL CHECK (generation > 0),
    contract_digest TEXT NOT NULL,
    baseline_digest TEXT NOT NULL,
    candidate_digest TEXT NOT NULL,
    handle_json TEXT NOT NULL,
    evidence_dir TEXT NOT NULL,
    sealed_at TEXT NOT NULL,
    UNIQUE (run_id, generation)
);
CREATE INDEX IF NOT EXISTS ix_node_candidate_content
    ON node_candidates(run_id, candidate_digest);

CREATE TABLE IF NOT EXISTS node_approvals (
    approval_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    bound_digest TEXT NOT NULL,
    workspace_rev TEXT NOT NULL,
    choices_json TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    state TEXT NOT NULL,
    decision_reason TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS node_event_streams (
    stream_key TEXT PRIMARY KEY,
    next_seq INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS node_threads (
    run_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS development_sessions (
    session_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    repo_root TEXT NOT NULL,
    branch TEXT NOT NULL,
    base_ref TEXT NOT NULL,
    base_commit TEXT NOT NULL,
    head_commit TEXT NOT NULL,
    review_worktree TEXT NOT NULL,
    state TEXT NOT NULL,
    active_run_id TEXT,
    active_task_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_sessions (
    run_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    task_worktree TEXT NOT NULL,
    base_commit TEXT NOT NULL,
    state TEXT NOT NULL,
    commit_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


CANDIDATE_LOOKUP = """
    SELECT c.*, b.layout_digest AS baseline_layout
    FROM node_candidates AS c
    JOIN node_baselines AS b USING (run_id, baseline_digest)
    WHERE c.candidate_id = ?
"""


class LocalNodeStore:
    """Phase-1 local node state: cursor, inbox, active lease and event log."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        self._conn = sqlite3.connect(
            str(path),
            isolation_level=None,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._conn.executescript(SCHEMA)
            # Stage 7B additive local-store migration: older node DBs lack
            # decision_reason; keep the binding decisionReason locally only
            # (never evidence/events/logs).
            approval_columns = {
                row["name"]
                for row in self._conn.execute(
                    "PRAGMA table_info(node_approvals)"
                ).fetchall()
            }
            if "decision_reason" not in approval_columns:
                self._conn.execute(
                    "ALTER TABLE node_approvals ADD COLUMN decision_reason TEXT"
                )

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except Exception:
                self._conn.rollback()
                raise
            else:
                self._conn.commit()

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM node_meta WHERE key = ?",
                (key,),
            ).fetchone()
            return row["value"] if row is not None else default

    def set_meta(self, key: str, value: str) -> None:
        with self.transaction() as conn:
            self._set_meta(conn, key, value)

    @staticmethod
    def _set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute(
            """
            INSERT INTO node_meta(key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )

    def offer_code_recheck(self, task, bundle_id: str, binding: dict[str, Any]) -> None:
        with self.transaction() as conn:
            conn.execute(
                """INSERT INTO node_code_rechecks VALUES (?, ?, ?, ?, ?, ?, 'ready', NULL)
                   ON CONFLICT(run_id) DO UPDATE SET bundle_id=excluded.bundle_id,
                        binding_json=excluded.binding_json, state='ready', queued_at=NULL
                   WHERE node_code_rechecks.bundle_id != excluded.bundle_id""",
                (task["currentRunId"], task["taskId"], bundle_id, task["projectId"],
                 task["currentRunNodeId"], json.dumps(binding)),
            )

    @staticmethod
    def queue_code_recheck(path: Path, project: str, node: str, task: str, run: str, bundle: str) -> bool:
        # The Host may signal an existing worker, never create a store or
        # restore a lease itself. A second click cannot replay the same check.
        conn = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=2)
        try:
            with conn:
                return conn.execute(
                    """UPDATE node_code_rechecks SET state='queued', queued_at=strftime('%s','now')
                       WHERE project_id=? AND node_id=? AND task_id=? AND run_id=? AND bundle_id=?
                       AND state='ready'""", (project, node, task, run, bundle),
                ).rowcount == 1
        finally:
            conn.close()

    def take_code_recheck(self) -> dict[str, Any] | None:
        with self._lock:
            if not self._conn.execute("SELECT 1 FROM node_code_rechecks WHERE state='queued' LIMIT 1").fetchone():
                return None
        with self.transaction() as conn:
            if self.get_current_lease():
                return None
            row = conn.execute(
                "SELECT * FROM node_code_rechecks WHERE state='queued' ORDER BY queued_at, rowid LIMIT 1"
            ).fetchone()
            if not row:
                return None
            conn.execute("UPDATE node_code_rechecks SET state='taken' WHERE run_id=?", (row["run_id"],))
            return dict(row)

    def get_last_cursor(self) -> str:
        with self._lock:
            return self.get_meta("last_cursor", "0") or "0"

    def get_current_lease(self) -> dict[str, Any]:
        with self._lock:
            raw = self.get_meta("current_lease")
            return json.loads(raw) if raw else {}

    def set_current_lease(self, lease: dict[str, Any]) -> None:
        self.set_meta("current_lease", json.dumps(lease, sort_keys=True))

    def set_current_lease_if_matches(
        self, expected: dict[str, Any], lease: dict[str, Any],
        *, output_receipt: tuple[str, dict[str, Any]] | None = None,
        source_apply_report: tuple[str, str, int, dict[str, Any]] | None = None,
    ) -> bool:
        """A delayed heartbeat must not revive or replace a new activation."""
        with self.transaction() as conn:
            current = self.get_current_lease()
            fields = ("taskId", "runId", "epoch", "activationRef")
            if any(current.get(key) != expected.get(key) for key in fields):
                return False
            if current.get("activationRef") and lease and any(
                current.get(key) != lease.get(key) for key in fields
            ):
                return False
            if output_receipt is not None:
                node_id, payload = output_receipt
                if lease or payload["taskId"] != current["taskId"]:
                    raise ValueError("receipt requires the completed lease")
                conn.execute(
                    """INSERT INTO node_output_receipts(run_id, node_id, payload_json)
                       VALUES (?, ?, ?)""",
                    (current["runId"], node_id, json.dumps(payload, sort_keys=True)),
                )
            if source_apply_report is not None:
                node_id, run_id, attempt, payload = source_apply_report
                if lease or payload["taskId"] != current["taskId"]:
                    raise ValueError("source apply report requires the completed lease")
                conn.execute(
                    """INSERT INTO node_source_apply_reports(
                           run_id, attempt, node_id, payload_json
                       ) VALUES (?, ?, ?, ?)""",
                    (
                        run_id,
                        attempt,
                        node_id,
                        json.dumps(payload, sort_keys=True),
                    ),
                )
            self._set_meta(conn, "current_lease", json.dumps(lease, sort_keys=True))
            return True

    def claim_output_receipt(self, node_id: str, now: float) -> dict[str, Any] | None:
        """Reserve one due report. After a crash always read back before sending."""
        with self.transaction() as conn:
            row = conn.execute(
                """SELECT * FROM node_output_receipts
                   WHERE node_id = ? AND next_attempt <= ?
                   ORDER BY next_attempt, rowid LIMIT 1""", (node_id, now),
            ).fetchone()
            if row is None:
                return None
            delay = min(300, 10 * 2 ** min(5, row["attempts"]))
            conn.execute(
                """UPDATE node_output_receipts SET attempts = attempts + 1, next_attempt = ?
                   WHERE run_id = ?""", (now + delay, row["run_id"]),
            )
            return dict(row)

    def finish_output_receipt(self, row: dict[str, Any], *, acknowledged: bool) -> None:
        with self.transaction() as conn:
            # Permanent rejections and exhausted reports remain inspectable locally.
            change = ("DELETE FROM node_output_receipts" if acknowledged else
                      "UPDATE node_output_receipts SET next_attempt = NULL")
            conn.execute(
                change + " WHERE run_id = ? AND node_id = ? AND attempts = ?",
                (row["run_id"], row["node_id"], row["attempts"] + 1),
            )

    def queue_source_apply_report(
        self,
        node_id: str,
        run_id: str,
        attempt: int,
        payload: dict[str, Any],
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """INSERT OR IGNORE INTO node_source_apply_reports(
                       run_id, attempt, node_id, payload_json
                   ) VALUES (?, ?, ?, ?)""",
                (
                    run_id,
                    attempt,
                    node_id,
                    json.dumps(payload, sort_keys=True),
                ),
            )

    def claim_source_apply_report(
        self, node_id: str, now: float,
    ) -> dict[str, Any] | None:
        with self.transaction() as conn:
            row = conn.execute(
                """SELECT * FROM node_source_apply_reports
                   WHERE node_id = ? AND next_attempt <= ?
                   ORDER BY next_attempt, rowid LIMIT 1""",
                (node_id, now),
            ).fetchone()
            if row is None:
                return None
            delay = min(300, 10 * 2 ** min(5, row["attempts"]))
            conn.execute(
                """UPDATE node_source_apply_reports
                   SET attempts = attempts + 1, next_attempt = ?
                   WHERE run_id = ? AND attempt = ?""",
                (now + delay, row["run_id"], row["attempt"]),
            )
            return dict(row)

    def finish_source_apply_report(
        self, row: dict[str, Any], *, acknowledged: bool,
    ) -> None:
        with self.transaction() as conn:
            change = (
                "DELETE FROM node_source_apply_reports"
                if acknowledged
                else "UPDATE node_source_apply_reports SET next_attempt = NULL"
            )
            conn.execute(
                change + " WHERE run_id = ? AND attempt = ? AND node_id = ? AND attempts = ?",
                (
                    row["run_id"],
                    row["attempt"],
                    row["node_id"],
                    row["attempts"] + 1,
                ),
            )

    def persist_command_page(
        self,
        page: dict[str, Any],
        *,
        now: str,
    ) -> int:
        """Persist the page before advancing the durable inbox cursor."""
        commands = page.get("commands")
        next_cursor = page.get("nextCursor")
        if not isinstance(commands, list) or not isinstance(next_cursor, str):
            raise ValueError("command page requires commands[] and nextCursor")
        inserted = 0
        with self.transaction() as conn:
            for command in commands:
                command_id = command.get("commandId")
                if not isinstance(command_id, str) or not command_id:
                    raise ValueError("command requires commandId")
                cursor = conn.execute(
                    """
                    INSERT OR IGNORE INTO node_inbox(
                        command_id, payload_json, cursor, status,
                        claim_json, receipt_json, created_at, updated_at
                    ) VALUES (?, ?, ?, 'PENDING', NULL, NULL, ?, ?)
                    """,
                    (
                        command_id,
                        json.dumps(command, sort_keys=True),
                        next_cursor,
                        now,
                        now,
                    ),
                )
                inserted += cursor.rowcount
            self._set_meta(conn, "last_cursor", next_cursor)
        return inserted

    def pending_commands(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM node_inbox
                WHERE status = 'PENDING'
                ORDER BY rowid ASC
                """
            ).fetchall()
            result = []
            for row in rows:
                payload = json.loads(row["payload_json"])
                result.append(
                    {
                        "commandId": row["command_id"],
                        "kind": payload.get("kind"),
                        "payload": payload,
                        "cursor": row["cursor"],
                    }
                )
            return result

    def claimed_reverifications(self) -> list[dict[str, Any]]:
        """Read verification D3 claims needing dispatch, rework reconciliation or D4."""
        with self._lock:
            rows = self._conn.execute(
                """SELECT command_id, payload_json, claim_json FROM node_inbox
                   WHERE status = 'CLAIMED' ORDER BY rowid"""
            ).fetchall()
        result = []
        for row in rows:
            payload = json.loads(row["payload_json"])
            if payload.get("kind") in {"REVERIFY_CANDIDATE", "REWORK_CANDIDATE"}:
                result.append({
                    "commandId": row["command_id"],
                    "kind": payload["kind"],
                    "payload": payload,
                    "claim": json.loads(row["claim_json"]),
                })
        return result

    def reserve_rework(self, command_id: str) -> bool:
        """Only one process may start a consumed write, even if A4 was replayed."""
        with self.transaction() as conn:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO node_meta(key, value) VALUES (?, 'null')",
                (f"acceptance:rework:{command_id}",),
            )
            return cursor.rowcount == 1

    def mark_claimed(
        self,
        command_id: str,
        claim: dict[str, Any],
        *,
        now: str,
    ) -> bool:
        with self.transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE node_inbox
                SET status = 'CLAIMED', claim_json = ?, updated_at = ?
                WHERE command_id = ? AND status = 'PENDING'
                """,
                (
                    json.dumps(claim, sort_keys=True),
                    now,
                    command_id,
                ),
            )
            return cursor.rowcount == 1

    def mark_receipt(
        self,
        command_id: str,
        receipt: dict[str, Any],
        *,
        now: str,
    ) -> bool:
        with self.transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE node_inbox
                SET status = 'RECEIPTED', receipt_json = ?, updated_at = ?
                WHERE command_id = ?
                """,
                (
                    json.dumps(receipt, sort_keys=True),
                    now,
                    command_id,
                ),
            )
            return cursor.rowcount == 1

    def record_event(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        now: str,
    ) -> int:
        with self.transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO node_events(event_type, payload_json, created_at)
                VALUES (?, ?, ?)
                """,
                (event_type, json.dumps(payload, sort_keys=True), now),
            )
            return int(cursor.lastrowid)

    def save_workspace(
        self,
        task_id: str,
        run_id: str,
        handle: WorkspaceHandle,
        *,
        now: str,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO node_workspaces(
                    run_id, task_id, handle_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    task_id = excluded.task_id,
                    handle_json = excluded.handle_json,
                    updated_at = excluded.updated_at
                """,
                (
                    run_id,
                    task_id,
                    json.dumps(handle.to_dict(), sort_keys=True),
                    now,
                    now,
                ),
            )

    def get_workspace(self, run_id: str) -> WorkspaceHandle | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM node_workspaces WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if row is None:
                return None
            return WorkspaceHandle(**json.loads(row["handle_json"]))

    def save_development_session(
        self,
        session: dict[str, Any],
        *,
        now: str,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO development_sessions(
                    session_id, project_id, repo_root, branch, base_ref,
                    base_commit, head_commit, review_worktree, state,
                    active_run_id, active_task_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    project_id = excluded.project_id,
                    repo_root = excluded.repo_root,
                    branch = excluded.branch,
                    base_ref = excluded.base_ref,
                    base_commit = excluded.base_commit,
                    head_commit = excluded.head_commit,
                    review_worktree = excluded.review_worktree,
                    state = excluded.state,
                    active_run_id = excluded.active_run_id,
                    active_task_id = excluded.active_task_id,
                    updated_at = excluded.updated_at
                """,
                (
                    session["session_id"],
                    session["project_id"],
                    session["repo_root"],
                    session["branch"],
                    session["base_ref"],
                    session["base_commit"],
                    session["head_commit"],
                    session["review_worktree"],
                    session["state"],
                    session.get("active_run_id"),
                    session.get("active_task_id"),
                    session.get("created_at", now),
                    now,
                ),
            )

    def get_development_session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM development_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            return dict(row) if row is not None else None

    def list_development_sessions(
        self,
        project_id: str | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            if project_id is None:
                rows = self._conn.execute(
                    "SELECT * FROM development_sessions ORDER BY updated_at DESC"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM development_sessions
                    WHERE project_id = ? ORDER BY updated_at DESC
                    """,
                    (project_id,),
                ).fetchall()
            return [dict(row) for row in rows]

    def save_task_session(
        self,
        *,
        run_id: str,
        task_id: str,
        session_id: str,
        task_worktree: str,
        base_commit: str,
        state: str,
        now: str,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO task_sessions(
                    run_id, task_id, session_id, task_worktree, base_commit,
                    state, commit_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    task_id = excluded.task_id,
                    session_id = excluded.session_id,
                    task_worktree = excluded.task_worktree,
                    base_commit = excluded.base_commit,
                    state = excluded.state,
                    updated_at = excluded.updated_at
                """,
                (
                    run_id,
                    task_id,
                    session_id,
                    task_worktree,
                    base_commit,
                    state,
                    now,
                    now,
                ),
            )

    def get_task_session(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM task_sessions WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            return dict(row) if row is not None else None

    def latest_session_task(self, session_id: str) -> dict[str, Any] | None:
        """Last task prepared for this branch, including no-commit outcomes."""
        with self._lock:
            row = self._conn.execute(
                "SELECT task_id, state FROM task_sessions "
                "WHERE session_id = ? ORDER BY rowid DESC LIMIT 1",
                (session_id,),
            ).fetchone()
            return dict(row) if row is not None else None

    def finish_task_session(
        self,
        run_id: str,
        *,
        state: str,
        commit_id: str | None,
        now: str,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                UPDATE task_sessions
                SET state = ?, commit_id = ?, updated_at = ?
                WHERE run_id = ?
                """,
                (state, commit_id, now, run_id),
            )

    def get_baseline(self, run_id: str) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(
                "SELECT * FROM node_baselines WHERE run_id = ?", (run_id,)
            ).fetchone()

    def record_baseline(
        self, run_id: str, workspace_id: str, baseline_digest: str, layout_digest: str
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """INSERT INTO node_baselines(
                       run_id, workspace_id, baseline_digest, layout_digest
                   ) VALUES (?, ?, ?, ?) ON CONFLICT(run_id) DO NOTHING""",
                (run_id, workspace_id, baseline_digest, layout_digest),
            )
            row = self.get_baseline(run_id)
            if (row["workspace_id"], row["baseline_digest"], row["layout_digest"]) != (
                workspace_id, baseline_digest, layout_digest
            ):
                raise ValueError("run already has a different baseline")

    def get_candidate(self, candidate_id: str) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(
                CANDIDATE_LOOKUP, (candidate_id,),
            ).fetchone()

    def record_candidate(
        self,
        *,
        candidate_id: str,
        run_id: str,
        contract_digest: str,
        baseline_digest: str,
        candidate_digest: str,
        handle_json: str,
        evidence_dir: str,
        sealed_at: str,
    ) -> None:
        """Allocate the next generation after the two snapshots have been published."""
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO node_candidates(
                    candidate_id, run_id, generation, contract_digest,
                    baseline_digest, candidate_digest, handle_json,
                    evidence_dir, sealed_at
                )
                SELECT ?, ?, COALESCE(MAX(generation), 0) + 1, ?, ?, ?, ?, ?, ?
                FROM node_candidates WHERE run_id = ?
                ON CONFLICT(candidate_id) DO NOTHING
                """,
                (
                    candidate_id, run_id, contract_digest, baseline_digest,
                    candidate_digest, handle_json, evidence_dir, sealed_at, run_id,
                ),
            )

    def save_approval_binding(
        self,
        binding: dict[str, Any],
        *,
        now: str,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO node_approvals(
                    approval_id, task_id, run_id, bound_digest, workspace_rev,
                    choices_json, expires_at, state, decision_reason,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(approval_id) DO UPDATE SET
                    bound_digest = excluded.bound_digest,
                    workspace_rev = excluded.workspace_rev,
                    choices_json = excluded.choices_json,
                    expires_at = excluded.expires_at,
                    state = excluded.state,
                    decision_reason = excluded.decision_reason,
                    updated_at = excluded.updated_at
                """,
                (
                    binding["approvalId"],
                    binding["taskId"],
                    binding["runId"],
                    binding["boundDigest"],
                    binding["workspaceRev"],
                    json.dumps(binding["choices"], sort_keys=True),
                    binding["expiresAt"],
                    binding["state"],
                    binding.get("decisionReason"),
                    now,
                    now,
                ),
            )

    def get_approval_binding(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM node_approvals
                WHERE run_id = ?
                ORDER BY created_at DESC, rowid DESC
                LIMIT 1
                """,
                (run_id,),
            ).fetchone()
            if row is None:
                return None
            return {
                "approvalId": row["approval_id"],
                "taskId": row["task_id"],
                "runId": row["run_id"],
                "boundDigest": row["bound_digest"],
                "workspaceRev": row["workspace_rev"],
                "choices": json.loads(row["choices_json"]),
                "expiresAt": row["expires_at"],
                "state": row["state"],
                "decisionReason": row["decision_reason"],
            }

    def next_event_seq(self, stream_key: str) -> int:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO node_event_streams(stream_key, next_seq)
                VALUES (?, 0)
                ON CONFLICT(stream_key) DO NOTHING
                """,
                (stream_key,),
            )
            row = conn.execute(
                "SELECT next_seq FROM node_event_streams WHERE stream_key = ?",
                (stream_key,),
            ).fetchone()
            seq = int(row["next_seq"])
            conn.execute(
                "UPDATE node_event_streams SET next_seq = ? WHERE stream_key = ?",
                (seq + 1, stream_key),
            )
            return seq

    def save_thread(
        self,
        run_id: str,
        thread_id: str,
        *,
        now: str,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO node_threads(run_id, thread_id, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    thread_id = excluded.thread_id,
                    updated_at = excluded.updated_at
                """,
                (run_id, thread_id, now, now),
            )

    def get_thread(self, run_id: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT thread_id FROM node_threads WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            return row["thread_id"] if row is not None else None

    def events(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM node_events ORDER BY seq ASC"
            ).fetchall()
            return [
                {
                    "seq": row["seq"],
                    "eventType": row["event_type"],
                    "payload": json.loads(row["payload_json"]),
                    "createdAt": row["created_at"],
                }
                for row in rows
            ]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
