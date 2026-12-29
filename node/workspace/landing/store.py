"""Read-only loading of development-session and task rows from the node store."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import quote

from node.workspace.landing.common import LandingError

# -- Node store (read-only) ------------------------------------------------


def _connect_store(store: str | Path) -> sqlite3.Connection:
    try:
        path = Path(store).expanduser().resolve()
    except OSError as error:
        raise LandingError(f"cannot resolve node store path: {error}") from error
    if not path.is_file():
        raise LandingError(f"node store does not exist: {path}")
    uri = f"file:{quote(str(path), safe='/')}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    except sqlite3.Error as error:
        raise LandingError(f"cannot open node store read-only: {error}") from error
    conn.row_factory = sqlite3.Row
    return conn


def _load_store_rows(
    store: str | Path, session_id: str | None
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    conn = _connect_store(store)
    try:
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "development_sessions" not in tables:
            if session_id is not None:
                raise LandingError(f"development session not found: {session_id}")
            return [], {}
        if session_id is None:
            rows = conn.execute(
                "SELECT * FROM development_sessions ORDER BY updated_at DESC, session_id ASC"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM development_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchall()
        if session_id is not None and not rows:
            raise LandingError(f"development session not found: {session_id}")
        tasks_by_session: dict[str, list[dict[str, Any]]] = {}
        if "task_sessions" in tables:
            for row in conn.execute(
                "SELECT * FROM task_sessions ORDER BY created_at ASC, run_id ASC"
            ).fetchall():
                tasks_by_session.setdefault(row["session_id"], []).append(dict(row))
    except sqlite3.Error as error:
        raise LandingError(f"cannot read node store: {error}") from error
    finally:
        conn.close()
    return [dict(row) for row in rows], tasks_by_session
