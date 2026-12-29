"""Shared constants, safety helpers, step factory and readiness reasons.

This module is intentionally dependency-free (standard library only) so that
every other landing module can import it without creating import cycles.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Any, Sequence

# -- Constants and safety primitives ---------------------------------------


SCHEMA_VERSION = "1"
PLAN_KIND = "sinan-landing-plan"
TOOL_NAME = "python -m node.workspace.landing"

MAX_SESSIONS = 100
MAX_COMMITS = 20
MAX_CHANGED_FILES = 50
MAX_TASKS = 50
MAX_RESCUE_BRANCHES = 20
MAX_DIRTY_FILES = 20
MAX_SUBJECT = 120
MAX_PR_TITLE = 100
MAX_PR_BODY = 4000
MAX_TEXT = 300
MAX_WARNINGS = 20
MAX_GIT_ERRORS = 10
GIT_TIMEOUT_SECONDS = 30
# Current provider namespace first; the legacy prefix is kept for compatibility
# and for repositories that already contain rescue branches under it.
RESCUE_BRANCH_PREFIXES = ("sinan-rescue", "sinan")

_SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@-]{0,199}$")
_OID_RE = re.compile(r"^[0-9a-f]{7,64}$")


class LandingError(ValueError):
    """The store, session or write request cannot be handled safely."""


# -- Small helpers ---------------------------------------------------------


def _clean_text(value: Any, *, limit: int | None = None) -> str:
    text = "" if value is None else str(value)
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if limit is not None and len(text) > limit:
        text = text[: max(0, limit - 3)].rstrip() + "..."
    return text


def _clip(value: Any, limit: int = MAX_TEXT) -> str:
    return _clean_text(value, limit=limit)


def _unique(values: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def _is_session_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_SESSION_RE.fullmatch(value))


def _is_safe_branch(value: Any) -> bool:
    if not isinstance(value, str) or not value or value.startswith("-"):
        return False
    if ".." in value or "@{" in value or value.endswith("/") or value.endswith(".lock"):
        return False
    if "//" in value or value.endswith(".") or "/." in value:
        return False
    return bool(_REF_RE.fullmatch(value))


def _is_safe_rev(value: Any) -> bool:
    return _is_safe_branch(value)


def _is_oid(value: Any) -> bool:
    return isinstance(value, str) and bool(_OID_RE.fullmatch(value))


def _overlaps(left: Path, right: Path) -> bool:
    return left == right or left.is_relative_to(right) or right.is_relative_to(left)


def _absolute_path(value: Any) -> Path | None:
    if not isinstance(value, str) or not value.strip():
        return None
    path = Path(value)
    if not path.is_absolute():
        return None
    return path


def _safe_filename(value: Any) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", str(value or "")).strip("._")
    return (cleaned or "session")[:64]


def _q(value: Any) -> str:
    return shlex.quote(str(value))


def _git_command(path: Path | None, *args: str) -> str | None:
    if path is None:
        return None
    parts = ["git", "-C", shlex.quote(str(path))]
    parts.extend(shlex.quote(str(arg)) for arg in args)
    return " ".join(parts)


# -- Plan step helper ------------------------------------------------------


def _step(
    step_id: str,
    title: str,
    description: str,
    commands: Sequence[str | None] = (),
    *,
    requires_confirmation: bool = False,
) -> dict[str, Any]:
    return {
        "id": step_id,
        "title": title,
        "description": description,
        "commands": [command for command in commands if command],
        "requiresConfirmation": bool(requires_confirmation),
        "autoExecuted": False,
    }


# -- Readiness reasons -----------------------------------------------------


_REASON_MESSAGES: dict[str, str] = {
    "active_task": "a task is still active in this session (wait for DONE or CANCELLED)",
    "session_not_active": "the recorded session state is not ACTIVE",
    "session_needs_sync": "the recorded session state is NEEDS_SYNC",
    "task_needs_sync": "a recorded task session is NEEDS_SYNC",
    "rescue_branch_present": "accepted commits are preserved on a rescue branch",
    "repo_path_unsafe": "the repository path is unsafe",
    "repo_unavailable": "the project repository is missing",
    "repo_not_git": "the project source is not a Git repository root",
    "branch_name_unsafe": "the recorded session branch name is unsafe",
    "branch_missing": "the session branch is missing from the repository",
    "session_branch_moved": "the session branch tip differs from the recorded session head",
    "base_ref_unsafe": "the recorded base ref is unsafe",
    "invalid_head_commit": "the recorded head commit is not a valid Git object id",
    "invalid_base_commit": "the recorded base commit is not a valid Git object id",
    "head_commit_unavailable": "the recorded head commit is missing from the repository",
    "base_commit_unavailable": "the recorded base commit is missing from the repository",
    "git_inspection_failed": "a read-only Git inspection command failed",
    "review_worktree_unsafe": "the review worktree path is unsafe or does not belong to the session repository",
    "review_worktree_missing": "the review worktree is missing",
    "review_worktree_branch_mismatch": "the review worktree is not on the session branch",
    "review_worktree_dirty": "the review worktree has uncommitted changes",
    "review_out_of_sync": "the review worktree HEAD differs from the recorded session head",
    "review_inspection_failed": "the review worktree could not be inspected",
    "no_commits_ahead": "no commits ahead of base",
    "commits_ahead": "commits ahead of base are ready for manual landing",
    "already_merged": "the session head is already contained in the base ref",
}


def _message(code: str) -> str:
    return _REASON_MESSAGES.get(code, code)
