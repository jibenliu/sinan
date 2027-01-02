"""Git worktree backed development sessions.

A DevelopmentSession owns one branch (``sinan/<session_id>``) and a sibling
review worktree. Each task runs in its own detached worktree created from the
session's current accepted head; accepting the task commits the candidate and
fast-forwards the session branch/review worktree. The project's main worktree
is never read for baseline content and never modified.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any, Mapping

from node.core.ports.workspace import WorkspaceHandle
from node.workspace.local import LocalWorkspaceManager, _now

_GIT_TIMEOUT = 300
_SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class SessionError(ValueError):
    """A development session or its Git worktree cannot be prepared safely."""


# Rescue branches cannot live under ``sinan/<session>/`` because Git refs cannot
# be both a branch (the session branch) and a directory prefix at the same time.
RESCUE_BRANCH_PREFIX = "sinan-rescue"


def _git_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C"
    if extra:
        env.update(extra)
    return env


def _git(
    path: Path,
    args: list[str],
    *,
    check: bool = True,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    command = [
        "git",
        "-C",
        str(path),
        "-c",
        "core.hooksPath=/dev/null",
        *args,
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT,
            env=_git_env(env),
            check=False,
        )
    except FileNotFoundError as error:
        raise SessionError("git executable is required for worktree sessions") from error
    except subprocess.TimeoutExpired as error:
        raise SessionError(f"git command timed out: {' '.join(args[:2])}") from error
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[:400]
        raise SessionError(
            f"git {' '.join(args[:2])} failed: {detail or 'unknown error'}"
        )
    return result


def _validate_session_id(value: Any) -> str:
    if not isinstance(value, str) or not _SESSION_RE.fullmatch(value):
        raise SessionError(
            "developmentSession must be a short identifier (letters, digits, '.', '_', '-')"
        )
    return value


def _reject_tracked_symlinks(repo_root: Path) -> None:
    result = _git(repo_root, ["ls-files", "-s"], check=False)
    if result.returncode != 0:
        raise SessionError("cannot inspect repository files for symlinks")
    if any(line.startswith("120000 ") for line in result.stdout.splitlines()):
        raise SessionError(
            "worktree sessions do not support tracked symlinks in the project"
        )


def _reject_symlinks(work: Path, exclude_names: tuple[str, ...] = ()) -> None:
    excluded = set(exclude_names) | {".git"}
    for directory, dirnames, filenames in os.walk(work, followlinks=False):
        dirnames[:] = [name for name in dirnames if name not in excluded]
        filenames[:] = [name for name in filenames if name not in excluded]
        for name in dirnames + filenames:
            path = Path(directory) / name
            if path.is_symlink():
                raise SessionError(f"worktree contains a symlink: {path}")


def _unstage_excluded(work: Path, exclude_names: tuple[str, ...]) -> None:
    """Keep configured generated/dependency names out of session commits."""
    if not exclude_names:
        return
    excluded = set(exclude_names) | {".git"}
    staged = _git(work, ["diff", "--cached", "--name-only", "-z"])
    paths = [
        path
        for path in staged.stdout.split("\0")
        if path and any(part in excluded for part in path.split("/"))
    ]
    if paths:
        _git(
            work,
            ["reset", "-q", "HEAD", "--", *paths],
            env={"GIT_LITERAL_PATHSPECS": "1"},
        )


class GitWorktreeProvider:
    """Create/advance development sessions backed by Git worktrees."""

    def __init__(
        self,
        *,
        store: Any,
        workspace_manager: LocalWorkspaceManager,
        project_id: str,
        repo_root: str | os.PathLike[str],
        workspace_root: str | os.PathLike[str],
        worktree_root: str | os.PathLike[str] | None = None,
        base_ref: str = "HEAD",
    ) -> None:
        self.store = store
        self.workspace_manager = workspace_manager
        self.project_id = project_id
        self.repo_root = Path(repo_root).expanduser().resolve()
        self.workspace_root = Path(workspace_root).expanduser().resolve()
        if Path(workspace_manager.root).expanduser().resolve() != self.workspace_root:
            raise SessionError(
                "workspace manager root must match the provider workspace root"
            )
        if not self.repo_root.is_dir():
            raise SessionError("git worktree project root must be an existing directory")
        top = _git(self.repo_root, ["rev-parse", "--show-toplevel"], check=False)
        if top.returncode != 0:
            raise SessionError("project source is not a Git repository")
        if Path(top.stdout.strip()).resolve() != self.repo_root:
            raise SessionError(
                "git worktree sessions require the project source to be the Git repository root"
            )
        if (
            self.workspace_root == self.repo_root
            or self.workspace_root.is_relative_to(self.repo_root)
            or self.repo_root.is_relative_to(self.workspace_root)
        ):
            raise SessionError(
                "workspace root must be outside the project repository for worktree sessions"
            )
        self.worktree_root = (
            Path(worktree_root).expanduser().resolve()
            if worktree_root is not None
            else self.repo_root.parent / f"{self.repo_root.name}.worktrees"
        )
        for label, protected in (
            ("project repository", self.repo_root),
            ("workspace root", self.workspace_root),
        ):
            if (
                self.worktree_root == protected
                or self.worktree_root.is_relative_to(protected)
                or protected.is_relative_to(self.worktree_root)
            ):
                raise SessionError(
                    f"worktree root must not overlap the {label}: {self.worktree_root}"
                )
        if self.worktree_root == Path(self.worktree_root.anchor):
            raise SessionError("worktree root must not be the filesystem root")
        if not isinstance(base_ref, str) or not base_ref.strip():
            raise SessionError("baseRef must not be empty")
        self.base_ref = base_ref.strip()
        self.repo_root.mkdir(parents=True, exist_ok=True)

    # -- Git helpers -----------------------------------------------------
    def _resolve_commit(self, ref: str) -> str:
        result = _git(self.repo_root, ["rev-parse", "--verify", f"{ref}^{{commit}}"])
        return result.stdout.strip()

    def _branch_exists(self, branch: str) -> bool:
        return (
            _git(
                self.repo_root,
                ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
                check=False,
            ).returncode
            == 0
        )

    def _create_session(
        self,
        session_id: str,
        *,
        base_ref: str,
        now_text: str,
    ) -> dict[str, Any]:
        session_id = _validate_session_id(session_id)
        branch = f"sinan/{session_id}"
        if self._branch_exists(branch):
            raise SessionError(
                f"branch {branch} already exists without a matching development session"
            )
        _reject_tracked_symlinks(self.repo_root)
        base_commit = self._resolve_commit(base_ref)
        review = self.worktree_root / session_id / "review"
        if review.exists() or review.is_symlink():
            raise SessionError(f"review worktree already exists: {review}")
        review.parent.mkdir(parents=True, exist_ok=True)
        result = _git(
            self.repo_root,
            [
                "worktree",
                "add",
                "-b",
                branch,
                str(review),
                base_commit,
            ],
            check=False,
        )
        if result.returncode != 0:
            shutil.rmtree(review.parent, ignore_errors=True)
            detail = (result.stderr or result.stdout or "").strip()[:400]
            raise SessionError(f"cannot create review worktree: {detail}")
        session = {
            "session_id": session_id,
            "project_id": self.project_id,
            "repo_root": str(self.repo_root),
            "branch": branch,
            "base_ref": base_ref,
            "base_commit": base_commit,
            "head_commit": base_commit,
            "review_worktree": str(review),
            "state": "ACTIVE",
            "active_run_id": None,
            "active_task_id": None,
            "created_at": now_text,
            "updated_at": now_text,
        }
        self.store.save_development_session(session, now=now_text)
        return session

    def _review_state(self, session: Mapping[str, Any]) -> tuple[bool, str]:
        review = Path(str(session["review_worktree"]))
        if not review.is_dir():
            return False, "review worktree is missing"
        branch = _git(review, ["rev-parse", "--abbrev-ref", "HEAD"], check=False)
        if branch.returncode != 0 or branch.stdout.strip() != session["branch"]:
            return False, "review worktree is not on the session branch"
        status = _git(review, ["status", "--porcelain"], check=False)
        if status.returncode != 0 or status.stdout.strip():
            return False, "review worktree has uncommitted changes"
        head = _git(review, ["rev-parse", "HEAD"], check=False)
        if head.returncode != 0 or head.stdout.strip() != session["head_commit"]:
            return False, "review worktree is out of sync with the session head"
        return True, ""

    def _session_for_task(
        self,
        *,
        session_id: str,
        base_ref: str,
        now_text: str,
        expected_version: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        session = self.store.get_development_session(session_id)
        if session is None:
            if expected_version is not None:
                raise SessionError("selected development session is missing locally, reselect or start separately")
            return self._create_session(
                session_id,
                base_ref=base_ref,
                now_text=now_text,
            )
        if session["project_id"] != self.project_id:
            raise SessionError("development session belongs to another project")
        if Path(session["repo_root"]).resolve() != self.repo_root:
            raise SessionError("development session belongs to another repository")
        if session.get("state") != "ACTIVE":
            raise SessionError(
                f"development session {session_id} is not active ({session.get('state')})"
            )
        if session.get("active_run_id"):
            raise SessionError(
                f"development session {session_id} already has an active task"
            )
        if expected_version is not None:
            latest = self.store.latest_session_task(session_id)
            if (
                latest is None
                or latest["state"] not in ("ACCEPTED", "ACCEPTED_NO_COMMIT")
                or latest["task_id"] != expected_version.get("latestTaskId")
                or session["base_commit"] != expected_version.get("baseCommit")
                or session["head_commit"] != expected_version.get("headCommit")
            ):
                raise SessionError("local development session version changed, reselect or start separately")
        ready, reason = self._review_state(session)
        if not ready:
            raise SessionError(
                f"development session {session_id} cannot start a task: {reason}"
            )
        return session

    # -- Public API ------------------------------------------------------
    def prepare_task(
        self,
        *,
        task: Mapping[str, Any],
        task_id: str,
        run_id: str,
        session_id: str,
        branch: str,
        base_ref: str,
        now_text: str,
    ) -> WorkspaceHandle:
        if not _TASK_ID_RE.fullmatch(task_id):
            raise SessionError("task id is invalid for a worktree workspace")
        if not isinstance(run_id, str) or not run_id:
            raise SessionError("run id is required for a worktree workspace")
        expected = task.get("expectedSessionVersion")
        if "expectedSessionVersion" in task and (
            not isinstance(expected, Mapping) or task.get("developmentSession") != session_id
        ):
            raise SessionError("invalid selected development session version")
        session = self._session_for_task(
            expected_version=expected,
            session_id=session_id,
            base_ref=base_ref,
            now_text=now_text,
        )
        if session["branch"] != branch:
            raise SessionError("session branch does not match the execution plan")
        # Joining an existing session always uses the session's current head;
        # base_ref only applies when creating a new session.
        base_commit = session["head_commit"]
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        workspace_id = f"ws-{uuid.uuid4().hex}"
        workspace_dir = self.workspace_root / workspace_id
        workspace_dir.mkdir(parents=True, exist_ok=False)
        work = workspace_dir / "work"
        baseline_source = workspace_dir / "baseline_source"
        try:
            result = _git(
                self.repo_root,
                ["worktree", "add", "--detach", str(work), base_commit],
                check=False,
            )
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or "").strip()[:400]
                raise SessionError(f"cannot create task worktree: {detail}")
            exclude_names = tuple(sorted(self.workspace_manager.default_exclude))
            _reject_symlinks(work, exclude_names)
            excluded = set(exclude_names) | {".git"}

            def ignore_excluded(_directory: str, names: list[str]) -> set[str]:
                return {name for name in names if name in excluded}

            shutil.copytree(
                work,
                baseline_source,
                ignore=ignore_excluded,
                symlinks=False,
                dirs_exist_ok=False,
            )
            handle = LocalWorkspaceManager.register_prepared_workspace(
                workspace_dir,
                work=work,
                baseline_source=baseline_source,
                base_ref=base_commit,
                now_text=now_text,
                extra_meta={
                    "provider": "git_worktree",
                    "exclude": list(exclude_names),
                    "projectId": self.project_id,
                    "sessionId": session_id,
                    "taskId": task_id,
                    "branch": session["branch"],
                    "repoRoot": str(self.repo_root),
                },
            )
        except Exception:
            _git(self.repo_root, ["worktree", "remove", "--force", str(work)], check=False)
            shutil.rmtree(workspace_dir, ignore_errors=True)
            raise
        session.update(
            active_run_id=run_id,
            active_task_id=task_id,
            updated_at=now_text,
        )
        self.store.save_development_session(session, now=now_text)
        self.store.save_task_session(
            run_id=run_id,
            task_id=task_id,
            session_id=session_id,
            task_worktree=str(work),
            base_commit=base_commit,
            state="PREPARED",
            now=now_text,
        )
        return handle

    def finalize_task(
        self,
        *,
        task: Mapping[str, Any],
        run_id: str,
        phase: str,
        now_text: str,
    ) -> dict[str, Any]:
        task_session = self.store.get_task_session(run_id)
        if task_session is None:
            return {"state": "NO_SESSION", "sessionId": None, "branch": None}
        session = self.store.get_development_session(task_session["session_id"])
        if session is None:
            raise SessionError("development session record is missing")
        session_id = session["session_id"]
        if phase == "CANCELLED":
            self._clear_active(session, run_id, state="ACTIVE", now_text=now_text)
            self.store.finish_task_session(
                run_id, state="ABANDONED", commit_id=None, now=now_text
            )
            return {
                "state": "ABANDONED",
                "sessionId": session_id,
                "branch": session["branch"],
                "baseCommit": task_session.get("base_commit"),
                "reviewWorktree": session["review_worktree"],
                "taskWorktree": task_session["task_worktree"],
            }
        if phase != "DONE":
            raise SessionError("only DONE/CANCELLED tasks can finalize a session")
        if task_session["state"] in {"ACCEPTED", "ACCEPTED_NO_COMMIT", "NEEDS_SYNC"}:
            return {
                "state": task_session["state"],
                "sessionId": session_id,
                "branch": session["branch"],
                "baseCommit": task_session.get("base_commit"),
                "commit": task_session.get("commit_id"),
                "headCommit": session["head_commit"],
                "reviewWorktree": session["review_worktree"],
                "taskWorktree": task_session["task_worktree"],
            }
        if session.get("state") != "ACTIVE":
            raise SessionError(
                f"development session {session_id} is not active ({session.get('state')})"
            )
        work = Path(task_session["task_worktree"])
        if not work.is_dir():
            raise SessionError("task worktree is missing")
        status = _git(work, ["status", "--porcelain"], check=False)
        if status.returncode != 0:
            raise SessionError("cannot inspect task worktree status")
        commit_id: str | None = None
        if status.stdout.strip():
            _git(work, ["add", "-A"])
            _unstage_excluded(
                work, tuple(sorted(self.workspace_manager.default_exclude))
            )
            staged = _git(work, ["diff", "--cached", "--quiet"], check=False)
            if staged.returncode == 1:
                commit = _git(
                    work,
                    ["commit", "-m", f"sinan: accept {task_id(task)}"],
                    check=False,
                    env={
                        "GIT_AUTHOR_NAME": "Sinan",
                        "GIT_AUTHOR_EMAIL": "sinan@local",
                        "GIT_COMMITTER_NAME": "Sinan",
                        "GIT_COMMITTER_EMAIL": "sinan@local",
                    },
                )
                if commit.returncode != 0:
                    detail = (commit.stderr or commit.stdout or "").strip()[:300]
                    raise SessionError(f"cannot commit accepted task: {detail}")
                commit_id = _git(work, ["rev-parse", "HEAD"]).stdout.strip()
        ready, _reason = self._review_state(session)
        if commit_id is not None and ready:
            merge = _git(
                Path(session["review_worktree"]),
                ["merge", "--ff-only", commit_id],
                check=False,
            )
            if merge.returncode == 0:
                session["head_commit"] = commit_id
                state = "ACCEPTED"
            else:
                rescue = self._rescue_branch(session, task_session, commit_id)
                session["state"] = "NEEDS_SYNC"
                state = "NEEDS_SYNC"
                self._clear_active(session, run_id, state="NEEDS_SYNC", now_text=now_text)
                self.store.finish_task_session(
                    run_id, state=state, commit_id=commit_id, now=now_text
                )
                return {
                    "state": state,
                    "sessionId": session_id,
                    "branch": session["branch"],
                    "baseCommit": task_session.get("base_commit"),
                    "commit": commit_id,
                    "rescueBranch": rescue,
                    "headCommit": session["head_commit"],
                    "reviewWorktree": session["review_worktree"],
                    "taskWorktree": task_session["task_worktree"],
                }
        elif commit_id is not None:
            rescue = self._rescue_branch(session, task_session, commit_id)
            session["state"] = "NEEDS_SYNC"
            self._clear_active(session, run_id, state="NEEDS_SYNC", now_text=now_text)
            self.store.finish_task_session(
                run_id, state="NEEDS_SYNC", commit_id=commit_id, now=now_text
            )
            return {
                "state": "NEEDS_SYNC",
                "sessionId": session_id,
                "branch": session["branch"],
                "baseCommit": task_session.get("base_commit"),
                "commit": commit_id,
                "rescueBranch": rescue,
                "headCommit": session["head_commit"],
                "reviewWorktree": session["review_worktree"],
                "taskWorktree": task_session["task_worktree"],
            }
        else:
            if ready:
                state = "ACCEPTED_NO_COMMIT"
                session["state"] = "ACTIVE"
                self._clear_active(session, run_id, state="ACTIVE", now_text=now_text)
            else:
                state = "NEEDS_SYNC"
                session["state"] = "NEEDS_SYNC"
                self._clear_active(session, run_id, state="NEEDS_SYNC", now_text=now_text)
            self.store.finish_task_session(
                run_id, state=state, commit_id=None, now=now_text
            )
            return {
                "state": state,
                "sessionId": session_id,
                "branch": session["branch"],
                "baseCommit": task_session.get("base_commit"),
                "commit": None,
                "headCommit": session["head_commit"],
                "reviewWorktree": session["review_worktree"],
                "taskWorktree": task_session["task_worktree"],
            }
        self._clear_active(session, run_id, state="ACTIVE", now_text=now_text)
        self.store.finish_task_session(
            run_id, state=state, commit_id=commit_id, now=now_text
        )
        return {
            "state": state,
            "sessionId": session_id,
            "branch": session["branch"],
            "baseCommit": task_session.get("base_commit"),
            "commit": commit_id,
            "headCommit": session["head_commit"],
            "reviewWorktree": session["review_worktree"],
            "taskWorktree": task_session["task_worktree"],
        }

    def _clear_active(
        self,
        session: dict[str, Any],
        run_id: str,
        *,
        state: str,
        now_text: str,
    ) -> None:
        if session.get("active_run_id") in (None, run_id):
            session["active_run_id"] = None
            session["active_task_id"] = None
        session["state"] = state
        session["updated_at"] = now_text
        self.store.save_development_session(session, now=now_text)

    def _rescue_branch(
        self,
        session: Mapping[str, Any],
        task_session: Mapping[str, Any],
        commit_id: str,
    ) -> str:
        branch = (
            f"{RESCUE_BRANCH_PREFIX}/{session['session_id']}/"
            f"{task_session['task_id']}"
        )
        if self._branch_exists(branch):
            branch = f"{branch}-{uuid.uuid4().hex[:6]}"
        _git(self.repo_root, ["branch", branch, commit_id])
        return branch


def task_id(task: Mapping[str, Any]) -> str:
    value = task.get("taskId")
    return value if isinstance(value, str) and value else "task"


# Convenience alias used by callers that need a timestamp without clock injection.
def now_text() -> str:
    return _now()
