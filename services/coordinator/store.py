"""SQLite storage adapter for the phase-1 coordinator.

The service layer uses SQL transactions through this adapter. The same
transaction boundaries and unique constraints are intended to survive the
later Rust/PostgreSQL rewrite.

Concurrency model:

- ``:memory:`` databases keep one shared connection guarded by an RLock (all
  test/temporary stores).
- File databases use WAL mode with **one connection per thread** (including
  the constructor thread), guarded by a write lock around ``BEGIN IMMEDIATE``
  transactions. Reads use the calling thread's connection without a global
  lock, so parallel HTTP reads do not share cursors or block each other.
  Every thread-local connection is tracked and closed by ``close()`` or when
  its owning thread exits.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


class _ThreadConnection:
    """Thread-local connection holder that releases its connection on exit."""

    __slots__ = ("_store", "conn")

    def __init__(self, store: "SqliteStore", conn: sqlite3.Connection):
        self._store = store
        self.conn = conn

    def __del__(self) -> None:
        store = getattr(self, "_store", None)
        conn = getattr(self, "conn", None)
        if store is not None and conn is not None:
            try:
                store._release_connection(conn)
            except Exception:
                pass


class SqliteStore:
    def __init__(self, path: str | Path = ":memory:", *, initialize: bool = True):
        self.path = str(path)
        self._shared_connection = self.path == ":memory:"
        self._lock = threading.RLock()
        self._local = threading.local()
        self._tracked: dict[int, sqlite3.Connection] = {}
        self._closed = False
        self._main_conn = self._open_connection()
        self._track(self._main_conn)
        if not self._shared_connection:
            self._local.holder = _ThreadConnection(self, self._main_conn)
            try:
                self._main_conn.execute("PRAGMA journal_mode = WAL")
            except sqlite3.Error:
                # WAL may be unavailable on unusual filesystems; reads/writes
                # still serialize safely through the write lock and
                # busy_timeout.
                pass
        if initialize:
            self.initialize()

    def _open_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self.path,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _track(self, conn: sqlite3.Connection) -> None:
        with self._lock:
            self._tracked[id(conn)] = conn

    def _release_connection(self, conn: sqlite3.Connection) -> None:
        with self._lock:
            self._tracked.pop(id(conn), None)
        try:
            conn.close()
        except sqlite3.Error:
            pass

    @property
    def conn(self) -> sqlite3.Connection:
        """Return this thread's connection (shared for ``:memory:``)."""
        if self._closed:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        if self._shared_connection:
            return self._main_conn
        holder = getattr(self._local, "holder", None)
        if holder is None:
            conn = self._open_connection()
            self._track(conn)
            holder = _ThreadConnection(self, conn)
            self._local.holder = holder
        return holder.conn

    def initialize(self) -> None:
        with self._lock:
            conn = self.conn
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at TEXT NOT NULL
                )
                """
            )
            migrations_dir = Path(__file__).with_name("migrations")
            for migration in sorted(migrations_dir.glob("*.sql")):
                version = int(migration.name.split("_", 1)[0])
                applied = conn.execute(
                    "SELECT 1 FROM schema_migrations WHERE version = ?",
                    (version,),
                ).fetchone()
                if applied:
                    continue
                conn.executescript(migration.read_text())
                conn.execute(
                    "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                    (version, _now_text()),
                )

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        if self._shared_connection:
            with self._lock:
                conn = self.conn
                conn.execute("BEGIN IMMEDIATE")
                try:
                    yield conn
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
                else:
                    conn.execute("COMMIT")
            return
        with self._lock:
            conn = self.conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except Exception:
                conn.execute("ROLLBACK")
                raise
            else:
                conn.execute("COMMIT")

    def query_one(
        self,
        sql: str,
        params: tuple[object, ...] = (),
    ) -> sqlite3.Row | None:
        if self._shared_connection:
            with self._lock:
                return self.conn.execute(sql, params).fetchone()
        return self.conn.execute(sql, params).fetchone()

    def query_all(
        self,
        sql: str,
        params: tuple[object, ...] = (),
    ) -> list[sqlite3.Row]:
        if self._shared_connection:
            with self._lock:
                return self.conn.execute(sql, params).fetchall()
        return self.conn.execute(sql, params).fetchall()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            pending = list(self._tracked.values())
            self._tracked.clear()
            holder = getattr(self._local, "holder", None)
            if holder is not None:
                try:
                    holder.conn = None  # type: ignore[assignment]
                except Exception:
                    pass
                try:
                    self._local.holder = None
                except Exception:
                    pass
        for conn in pending:
            try:
                conn.close()
            except sqlite3.Error:
                pass

    def __enter__(self) -> "SqliteStore":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def _now_text() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
