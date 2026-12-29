"""Read-only landing plans for Git worktree development sessions.

Usage:
    python -m node.workspace.landing --store .agentconsistency/node.sqlite3
    python -m node.workspace.landing --store ... --session iter-1 --json
    python -m node.workspace.landing --store ... --session iter-1 --write-dir DIR

Landing is a manual step: review the session branch, push it, open a pull
request, merge it according to the repository's normal workflow, and clean up
afterwards. This module only inspects the node SQLite store (opened read-only)
and runs read-only Git commands (status, rev-parse, log, rev-list, diff,
merge-base, for-each-ref, symbolic-ref, remote). It never
pushes, opens PRs, merges, resets, checks out, commits, deletes branches,
removes worktrees, or writes to the store. Suggested commands are plain text
for a human operator and are never executed here.

This package is the public facade over cohesive implementation submodules
(``common``, ``git``, ``store``, ``plan``, ``actions``, ``recovery``,
``render`` and ``write``); ``python -m node.workspace.landing`` is served by
``__main__.py``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Sequence

# The implementation lives in cohesive submodules; re-export the original
# module surface here so all existing imports keep working unchanged.
from node.workspace.landing.actions import (
    _build_cleanup,
    _build_pr,
    _cleanup_notes,
    _cleanup_not_ready,
    _merge_options,
    _ready_steps,
    _remote_for_push,
)
from node.workspace.landing.common import (
    GIT_TIMEOUT_SECONDS,
    MAX_CHANGED_FILES,
    MAX_COMMITS,
    MAX_DIRTY_FILES,
    MAX_GIT_ERRORS,
    MAX_PR_BODY,
    MAX_PR_TITLE,
    MAX_RESCUE_BRANCHES,
    MAX_SESSIONS,
    MAX_SUBJECT,
    MAX_TASKS,
    MAX_TEXT,
    MAX_WARNINGS,
    PLAN_KIND,
    RESCUE_BRANCH_PREFIXES,
    SCHEMA_VERSION,
    TOOL_NAME,
    LandingError,
    _OID_RE,
    _REF_RE,
    _REASON_MESSAGES,
    _SESSION_RE,
    _absolute_path,
    _clean_text,
    _clip,
    _git_command,
    _is_oid,
    _is_safe_branch,
    _is_safe_rev,
    _is_session_id,
    _message,
    _overlaps,
    _q,
    _safe_filename,
    _step,
    _unique,
)
from node.workspace.landing.git import _GitReader
from node.workspace.landing.plan import _build_session_plan
from node.workspace.landing.recovery import (
    _NEEDS_SYNC_COVERED,
    _backup_patch_path,
    _blocked_steps,
    _needs_sync_steps,
    _reason_step,
    _recovery_meta,
)
from node.workspace.landing.render import (
    _fenced_block,
    _md_code,
    _render_review_status,
    _render_session_markdown,
    render_landing_markdown,
)
from node.workspace.landing.store import _connect_store, _load_store_rows
from node.workspace.landing.write import (
    _json_text,
    _protected_paths,
    _report_for_session,
    write_landing_plans,
)

# -- Public API and CLI ----------------------------------------------------


def landing_cli_hint(store: str | Path, session_id: str) -> str:
    """A short pointer to this CLI for session_status landing hints."""
    try:
        location = str(Path(store).expanduser().resolve())
    except OSError:
        location = str(store)
    return (
        f"Read-only landing plan: {TOOL_NAME} --store {_q(location)} "
        f"--session {session_id}"
    )


def read_landing_plan(
    store: str | Path, *, session_id: str | None = None
) -> dict[str, Any]:
    rows, tasks_by_session = _load_store_rows(store, session_id)
    total = len(rows)
    selected = rows[:MAX_SESSIONS]
    sessions = [
        _build_session_plan(row, tasks_by_session.get(row["session_id"], []))
        for row in selected
    ]
    return {
        "schemaVersion": SCHEMA_VERSION,
        "kind": PLAN_KIND,
        "tool": TOOL_NAME,
        "readOnly": True,
        "autoExecuted": False,
        "execution": {
            "automatic": False,
            "note": (
                "Read-only plan; suggested commands are manual guidance and are never "
                "executed by Sinan."
            ),
        },
        "operationsNotPerformed": [
            "store writes",
            "push",
            "pull request creation",
            "merge",
            "reset",
            "checkout",
            "commit",
            "branch deletion",
            "worktree removal",
        ],
        "limits": {
            "sessions": MAX_SESSIONS,
            "commitsPerSession": MAX_COMMITS,
            "changedFilesPerSession": MAX_CHANGED_FILES,
            "tasksPerSession": MAX_TASKS,
            "rescueBranchesPerSession": MAX_RESCUE_BRANCHES,
            "dirtyFilesPerSession": MAX_DIRTY_FILES,
        },
        "sessionsTotal": total,
        "sessionsTruncated": total > len(selected),
        "sessions": sessions,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=TOOL_NAME,
        description=(
            "Read-only landing plan for development sessions: readiness, commits, "
            "changed files, rescue guidance, suggested PR text and manual "
            "push/merge/cleanup steps. Never pushes, merges or deletes anything."
        ),
    )
    parser.add_argument(
        "--store",
        default=".agentconsistency/node.sqlite3",
        help="Node SQLite store path (opened read-only).",
    )
    parser.add_argument(
        "--session", default=None, help="Plan one development session id."
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON.")
    parser.add_argument(
        "--write-dir",
        default=None,
        metavar="DIR",
        help=(
            "Write landing-plan.md and landing.json for the selected sessions into "
            "DIR. Must not overlap the project repository, session worktrees or the "
            "node store."
        ),
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help=(
            "Replace existing landing plan files that have different content "
            "(requires --write-dir)."
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.overwrite and not args.write_dir:
            raise LandingError("--overwrite requires --write-dir")
        report = read_landing_plan(args.store, session_id=args.session)
        write_result: dict[str, list[str]] | None = None
        if args.write_dir is not None:
            write_result = write_landing_plans(
                report,
                args.write_dir,
                overwrite=args.overwrite,
                protected_paths=[args.store],
            )
    except LandingError as error:
        print(f"error: {error}")
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    if not report["sessions"]:
        print("No development sessions recorded.")
    else:
        print(render_landing_markdown(report), end="")
    if write_result:
        for path in write_result["written"]:
            print(f"Wrote landing plan: {path}")
        for path in write_result["unchanged"]:
            print(f"Unchanged landing plan: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
