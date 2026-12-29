"""Protected 0.9 business datastore for the T42 target example.

This module owns the SQLite schema and the existing read-only access path.
T42 is only allowed to *read* it: ``ac/store.py`` is a protected file and must
stay byte-identical to the frozen baseline (see ``baseline/ac/store.py``).

Writes are deliberately kept out of :class:`ReadOnlyStore`: the only write
entry point is :func:`connect_rw`, used by the protected ``ac/engine.py``
writer and by target-side scenario seeding. Timeline query code opens
connections through :func:`connect_ro` (``mode=ro`` + ``PRAGMA query_only``),
so a query cannot mutate business rows or schema even by mistake.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "t42-0.9-datastore/v1"

#: Protected DDL. Order is stable so schema snapshots are comparable.
SCHEMA_SQL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS schema_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tasks (
        task_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        owner TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id TEXT NOT NULL,
        stream_id TEXT NOT NULL,
        n INTEGER NOT NULL,
        kind TEXT NOT NULL,
        summary TEXT NOT NULL,
        call_ref INTEGER,
        tool TEXT,
        outcome TEXT,
        dt_ms INTEGER,
        occurred_at TEXT,
        evidence_ref TEXT,
        turn_ref TEXT,
        UNIQUE (task_id, stream_id, n),
        FOREIGN KEY (task_id) REFERENCES tasks (task_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS audit_rows (
        row_id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id TEXT NOT NULL,
        rev INTEGER NOT NULL,
        action TEXT NOT NULL,
        actor TEXT,
        approval_ref TEXT,
        approval_kind TEXT,
        stamp TEXT,
        detail TEXT,
        FOREIGN KEY (task_id) REFERENCES tasks (task_id)
    )
    """,
)

#: Business tables compared by the AC07 read-only check.
BUSINESS_TABLES: tuple[str, ...] = ("schema_meta", "tasks", "events", "audit_rows")


def canonical_json(value: Any) -> str:
    """Canonical JSON used for digests (matches the node verifier style)."""

    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def digest(value: Any) -> str:
    return "sha256:" + hashlib.sha256(
        canonical_json(value).encode("utf-8")
    ).hexdigest()


def file_sha256(path: str | Path) -> str:
    checksum = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return "sha256:" + checksum.hexdigest()


def connect_ro(db_path: str | Path) -> sqlite3.Connection:
    """Open an existing datastore strictly read-only.

    ``mode=ro`` prevents SQLite from writing the database file, and
    ``PRAGMA query_only`` rejects accidental DML/DDL at the connection level.
    """

    path = Path(db_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"datastore does not exist: {path}")
    connection = sqlite3.connect(
        f"{path.as_uri()}?mode=ro",
        uri=True,
        timeout=5.0,
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def connect_rw(db_path: str | Path) -> sqlite3.Connection:
    """Open the protected writer connection (used only by ``ac.engine``)."""

    path = Path(db_path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(path), timeout=5.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def init_schema(connection: sqlite3.Connection) -> None:
    """Create the protected schema. Only ``ac.engine`` calls this."""

    for statement in SCHEMA_SQL:
        connection.execute(statement)
    connection.execute(
        "INSERT OR IGNORE INTO schema_meta (key, value) VALUES (?, ?)",
        ("schema_version", SCHEMA_VERSION),
    )
    connection.commit()


class ReadOnlyStore:
    """Read-only projection port over the 0.9 business datastore.

    Every method issues ``SELECT`` only. The connection runs inside a read
    transaction (``BEGIN``) so multiple reads in one request observe one
    consistent database snapshot.
    """

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        self._connection: sqlite3.Connection | None = None

    def __enter__(self) -> "ReadOnlyStore":
        connection = connect_ro(self.db_path)
        connection.execute("BEGIN")
        self._connection = connection
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        connection = self._connection
        self._connection = None
        if connection is None:
            return
        try:
            connection.rollback()
        finally:
            connection.close()

    @property
    def connection(self) -> sqlite3.Connection:
        if self._connection is None:
            raise RuntimeError("ReadOnlyStore must be used as a context manager")
        return self._connection

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        row = self.connection.execute(
            "SELECT task_id, project_id, owner, title FROM tasks WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        return dict(row) if row is not None else None

    def list_events(
        self,
        task_id: str,
        *,
        upper_row_id: int | None = None,
    ) -> list[dict[str, Any]]:
        sql = (
            "SELECT id, task_id, stream_id, n, kind, summary, call_ref, tool, "
            "outcome, dt_ms, occurred_at, evidence_ref, turn_ref "
            "FROM events WHERE task_id = ?"
        )
        parameters: list[Any] = [task_id]
        if upper_row_id is not None:
            sql += " AND id <= ?"
            parameters.append(int(upper_row_id))
        sql += " ORDER BY n ASC, stream_id ASC, id ASC"
        return [dict(row) for row in self.connection.execute(sql, parameters)]

    def list_audit_rows(
        self,
        task_id: str,
        *,
        upper_row_id: int | None = None,
    ) -> list[dict[str, Any]]:
        sql = (
            "SELECT row_id, task_id, rev, action, actor, approval_ref, "
            "approval_kind, stamp, detail FROM audit_rows WHERE task_id = ?"
        )
        parameters: list[Any] = [task_id]
        if upper_row_id is not None:
            sql += " AND row_id <= ?"
            parameters.append(int(upper_row_id))
        sql += " ORDER BY rev ASC, row_id ASC"
        return [dict(row) for row in self.connection.execute(sql, parameters)]

    def task_counts(self, task_id: str) -> dict[str, int]:
        events = self.connection.execute(
            "SELECT COUNT(*) AS count FROM events WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        audit = self.connection.execute(
            "SELECT COUNT(*) AS count FROM audit_rows WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        return {"events": int(events["count"]), "audit": int(audit["count"])}

    def max_row_id(self, task_id: str, track: str) -> int:
        if track == "execution":
            row = self.connection.execute(
                "SELECT COALESCE(MAX(id), 0) AS max_id FROM events WHERE task_id = ?",
                (task_id,),
            ).fetchone()
        elif track == "audit":
            row = self.connection.execute(
                "SELECT COALESCE(MAX(row_id), 0) AS max_id "
                "FROM audit_rows WHERE task_id = ?",
                (task_id,),
            ).fetchone()
        else:
            raise ValueError(f"unsupported track: {track}")
        return int(row["max_id"])

    def schema_rows(self) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT type, name, sql FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' ORDER BY type ASC, name ASC"
        ).fetchall()
        return [dict(row) for row in rows]

    def business_rows(self) -> dict[str, list[dict[str, Any]]]:
        """Return every persisted business row for before/after comparisons."""

        tables: dict[str, list[dict[str, Any]]] = {}
        ordered_queries = {
            "schema_meta": "SELECT key, value FROM schema_meta ORDER BY key ASC",
            "tasks": (
                "SELECT task_id, project_id, owner, title FROM tasks "
                "ORDER BY task_id ASC"
            ),
            "events": (
                "SELECT id, task_id, stream_id, n, kind, summary, call_ref, "
                "tool, outcome, dt_ms, occurred_at, evidence_ref, turn_ref "
                "FROM events ORDER BY id ASC"
            ),
            "audit_rows": (
                "SELECT row_id, task_id, rev, action, actor, approval_ref, "
                "approval_kind, stamp, detail FROM audit_rows ORDER BY row_id ASC"
            ),
        }
        for table in BUSINESS_TABLES:
            tables[table] = [
                dict(row) for row in self.connection.execute(ordered_queries[table])
            ]
        return tables


def schema_digest(schema_rows: list[dict[str, Any]]) -> str:
    return digest(
        [
            {
                "type": row["type"],
                "name": row["name"],
                "sql": " ".join(str(row["sql"] or "").split()),
            }
            for row in schema_rows
        ]
    )


def business_digest(business_rows: dict[str, list[dict[str, Any]]]) -> str:
    return digest(business_rows)


def read_fingerprints(db_path: str | Path) -> dict[str, Any]:
    """Read-only logical + schema + file fingerprints of one datastore."""

    with ReadOnlyStore(db_path) as reader:
        business = reader.business_rows()
        schema = reader.schema_rows()
    return {
        "schema": schema,
        "schemaDigest": schema_digest(schema),
        "business": business,
        "businessDigest": business_digest(business),
        "fileSha256": file_sha256(db_path),
    }
