"""Read-only inspection of development sessions and their review worktrees.

Usage:
    python -m node.workspace.session_status --store .agentconsistency/node.sqlite3
    python -m node.workspace.session_status --store ... --session iter-1 --json

The CLI only reads the node SQLite store and runs read-only Git inspection
commands. It never commits, merges, deletes, prunes or pushes anything.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
from pathlib import Path
from typing import Any, Mapping, Sequence

from node.workspace.landing import landing_cli_hint


class SessionStatusError(ValueError):
    """The storage or session request cannot be read."""


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C"
    return env


def _review_git(review: str) -> dict[str, Any]:
    path = Path(review)
    if not path.is_dir():
        return {"exists": False, "clean": False, "inSync": False, "head": None, "branch": None}
    try:
        status = subprocess.run(
            ["git", "-C", str(path), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=30,
            env=_git_env(),
            check=False,
        )
        head = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=30,
            env=_git_env(),
            check=False,
        )
        branch = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=30,
            env=_git_env(),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {"exists": True, "clean": False, "inSync": False, "head": None, "branch": None}
    return {
        "exists": True,
        "clean": status.returncode == 0 and not status.stdout.strip(),
        "head": head.stdout.strip() if head.returncode == 0 else None,
        "branch": branch.stdout.strip() if branch.returncode == 0 else None,
    }


def _connect(store: str | Path) -> sqlite3.Connection:
    path = Path(store).expanduser().resolve()
    if not path.is_file():
        raise SessionStatusError(f"node store does not exist: {path}")
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error as error:
        raise SessionStatusError(f"cannot open node store: {error}") from error
    conn.row_factory = sqlite3.Row
    return conn


def read_sessions(
    store: str | Path,
    *,
    session_id: str | None = None,
) -> list[dict[str, Any]]:
    conn = _connect(store)
    try:
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "development_sessions" not in tables:
            return []
        if session_id is None:
            rows = conn.execute(
                "SELECT * FROM development_sessions ORDER BY updated_at DESC"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM development_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchall()
        if session_id is not None and not rows:
            raise SessionStatusError(f"development session not found: {session_id}")
        tasks_by_session: dict[str, list[dict[str, Any]]] = {}
        if "task_sessions" in tables:
            for row in conn.execute(
                "SELECT * FROM task_sessions ORDER BY created_at ASC"
            ).fetchall():
                tasks_by_session.setdefault(row["session_id"], []).append(dict(row))
    except sqlite3.Error as error:
        raise SessionStatusError(f"cannot read node store: {error}") from error
    finally:
        conn.close()
    sessions: list[dict[str, Any]] = []
    for row in rows:
        session = dict(row)
        review = _review_git(session["review_worktree"])
        in_sync = bool(review.get("clean") and review.get("head") == session["head_commit"])
        review["inSync"] = in_sync
        hints: list[str] = []
        if session["state"] == "NEEDS_SYNC":
            hints.append(
                "Session needs sync: inspect the review worktree and any rescue branch "
                "recorded on task sessions; reconcile manually."
            )
        elif in_sync:
            hints.append(
                "Review the session branch/worktree, then push/PR/merge to the base "
                "branch manually; Sinan does not auto-merge or clean up."
            )
        else:
            hints.append(
                "Review worktree is dirty or out of sync; commit/stash or reconcile "
                "manually before starting the next task."
            )
        if session.get("active_task_id"):
            hints.append("A task is active in this session; wait for DONE/CANCELLED.")
        hints.append(landing_cli_hint(store, session["session_id"]))
        tasks = tasks_by_session.get(session["session_id"], [])
        sessions.append(
            {
                "sessionId": session["session_id"],
                "projectId": session["project_id"],
                "repoRoot": session["repo_root"],
                "branch": session["branch"],
                "baseRef": session["base_ref"],
                "baseCommit": session["base_commit"],
                "headCommit": session["head_commit"],
                "state": session["state"],
                "activeTaskId": session.get("active_task_id"),
                "activeRunId": session.get("active_run_id"),
                "reviewWorktree": session["review_worktree"],
                "review": review,
                "tasks": tasks,
                "landingHints": hints,
                "createdAt": session.get("created_at"),
                "updatedAt": session.get("updated_at"),
            }
        )
    return sessions


def _format_session(item: Mapping[str, Any]) -> str:
    review = item["review"]
    lines = [
        f"session {item['sessionId']} [{item['state']}]",
        f"  project:         {item['projectId']} ({item['repoRoot']})",
        f"  branch:          {item['branch']}",
        f"  base:            {item['baseRef']} {str(item['baseCommit'])[:12]}",
        f"  head:            {str(item['headCommit'])[:12]}",
        f"  review worktree: {item['reviewWorktree']}",
        (
            "  review status:   "
            + (
                "clean, in sync" if review.get("inSync")
                else f"needs attention (branch={review.get('branch')}, clean={review.get('clean')})"
            )
        ),
    ]
    if item.get("activeTaskId"):
        lines.append(f"  active task:     {item['activeTaskId']}")
    if item["tasks"]:
        lines.append("  tasks:")
        for task in item["tasks"]:
            commit = str(task.get("commit_id") or "")[:12] or "-"
            lines.append(
                f"    - {task['task_id']} [{task['state']}] commit={commit} run={task['run_id']}"
            )
    for hint in item["landingHints"]:
        lines.append(f"  landing:         {hint}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m node.workspace.session_status",
        description="Read-only status and landing hints for development sessions.",
    )
    parser.add_argument(
        "--store",
        default=".agentconsistency/node.sqlite3",
        help="Node SQLite store path (opened read-only).",
    )
    parser.add_argument("--session", default=None, help="Inspect one session id.")
    parser.add_argument("--json", action="store_true", help="Emit JSON.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        sessions = read_sessions(args.store, session_id=args.session)
    except SessionStatusError as error:
        print(f"error: {error}")
        return 1
    if args.json:
        print(json.dumps({"sessions": sessions}, ensure_ascii=False, indent=2, sort_keys=True))
    elif not sessions:
        print("No development sessions recorded.")
    else:
        print("\n\n".join(_format_session(item) for item in sessions))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
