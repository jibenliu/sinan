"""Session landing plan assembly.

Probes the project repository and review worktree with read-only Git commands
and combines the results into one session's readiness, plan sections and manual
step list.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping

from node.workspace.landing.actions import (
    _build_cleanup,
    _build_pr,
    _cleanup_not_ready,
    _merge_options,
    _ready_steps,
)
from node.workspace.landing.common import (
    MAX_CHANGED_FILES,
    MAX_COMMITS,
    MAX_DIRTY_FILES,
    MAX_GIT_ERRORS,
    MAX_RESCUE_BRANCHES,
    MAX_TASKS,
    MAX_TEXT,
    MAX_WARNINGS,
    RESCUE_BRANCH_PREFIXES,
    _absolute_path,
    _clip,
    _is_oid,
    _is_safe_branch,
    _is_safe_rev,
    _is_session_id,
    _message,
    _overlaps,
    _step,
    _unique,
)
from node.workspace.landing.git import _GitReader
from node.workspace.landing.recovery import (
    _blocked_steps,
    _needs_sync_steps,
    _recovery_meta,
)

# -- Plan building ---------------------------------------------------------


def _build_session_plan(
    session: Mapping[str, Any], task_rows: list[dict[str, Any]]
) -> dict[str, Any]:
    session_id = str(session.get("session_id") or "")
    project_id = session.get("project_id")
    state = str(session.get("state") or "UNKNOWN")
    branch = str(session.get("branch") or "")
    base_ref = str(session.get("base_ref") or "")
    base_commit = str(session.get("base_commit") or "")
    head_commit = str(session.get("head_commit") or "")
    repo_raw = session.get("repo_root")
    review_raw = session.get("review_worktree")
    active_task_id = session.get("active_task_id")
    active_run_id = session.get("active_run_id")

    warnings: list[str] = []
    git_errors: list[str] = []
    blockers: list[str] = []

    ordered_tasks = sorted(
        task_rows,
        key=lambda row: (str(row.get("created_at") or ""), str(row.get("run_id") or "")),
    )
    task_states = [str(row.get("state") or "") for row in ordered_tasks]
    task_needs_sync = any(value == "NEEDS_SYNC" for value in task_states)
    session_needs_sync = state == "NEEDS_SYNC"
    needs_sync = session_needs_sync or task_needs_sync
    active = bool(
        active_task_id
        or active_run_id
        or any(value == "PREPARED" for value in task_states)
    )
    if active:
        blockers.append("active_task")
    if state != "ACTIVE" and not session_needs_sync:
        blockers.append("session_not_active")

    # -- Repository probe --------------------------------------------------
    repo_path: Path | None = None
    repo_reader: _GitReader | None = None
    repo_common: Path | None = None
    raw_repo = _absolute_path(repo_raw)
    if raw_repo is None:
        blockers.append("repo_path_unsafe")
        git_errors.append("repoRoot is not an absolute path")
    elif raw_repo.is_symlink():
        blockers.append("repo_path_unsafe")
        git_errors.append("repoRoot is a symlink")
    else:
        try:
            resolved_repo = raw_repo.resolve()
        except OSError:
            resolved_repo = raw_repo
        if not resolved_repo.is_dir():
            blockers.append("repo_unavailable")
            git_errors.append(f"project repository is missing: {resolved_repo}")
        else:
            reader = _GitReader(resolved_repo)
            top = reader.toplevel()
            if top is None:
                blockers.append("repo_not_git")
                git_errors.append("project source is not a Git repository")
            else:
                try:
                    top_resolved = Path(top).resolve()
                except OSError:
                    top_resolved = Path(top)
                if top_resolved != resolved_repo:
                    blockers.append("repo_not_git")
                    git_errors.append(
                        "project source is not the Git repository root"
                    )
                else:
                    repo_path = resolved_repo
                    repo_reader = reader
                    repo_common = reader.common_dir()

    # -- Git facts ---------------------------------------------------------
    branch_safe = _is_safe_branch(branch)
    base_ref_safe = _is_safe_rev(base_ref)
    head_ok = False
    base_ok = False
    branch_tip: str | None = None
    base_current: str | None = None
    base_branch: str | None = None
    base_moved = False
    already_merged = False
    commits: list[dict[str, str]] = []
    commits_total = 0
    commits_truncated = False
    changed_files: list[dict[str, str]] = []
    changed_files_total = 0
    changed_files_truncated = False

    if repo_reader is not None:
        if branch_safe:
            branch_tip = repo_reader.branch_tip(branch)
            if branch_tip is None:
                blockers.append("branch_missing")
            else:
                if branch_tip != head_commit:
                    blockers.append("session_branch_moved")
        else:
            blockers.append("branch_name_unsafe")

        if base_ref_safe:
            base_current = repo_reader.resolve_commit(base_ref)
            if base_current is None:
                warnings.append(
                    f"Base ref {_clip(base_ref, 80)} could not be resolved; "
                    "verify the PR base and merge state manually."
                )
        else:
            blockers.append("base_ref_unsafe")

        if _is_oid(head_commit):
            head_ok = repo_reader.resolve_commit(head_commit) == head_commit
            if not head_ok:
                blockers.append("head_commit_unavailable")
                git_errors.append(
                    f"recorded head commit is not available: {head_commit[:12]}"
                )
        else:
            blockers.append("invalid_head_commit")

        if _is_oid(base_commit):
            base_ok = repo_reader.resolve_commit(base_commit) == base_commit
            if not base_ok:
                blockers.append("base_commit_unavailable")
                git_errors.append(
                    f"recorded base commit is not available: {base_commit[:12]}"
                )
        else:
            blockers.append("invalid_base_commit")

        if base_ok and head_ok:
            commit_result = repo_reader.commits_ahead(
                base_commit, head_commit, MAX_COMMITS
            )
            if commit_result is None:
                blockers.append("git_inspection_failed")
                git_errors.append("cannot list commits ahead of base")
            else:
                commits_total, commits = commit_result
                commits_truncated = commits_total > len(commits)
            files_result = repo_reader.changed_files(
                base_commit, head_commit, MAX_CHANGED_FILES
            )
            if files_result is None:
                blockers.append("git_inspection_failed")
                git_errors.append("cannot list changed files")
            else:
                changed_files_total, changed_files = files_result
                changed_files_truncated = changed_files_total > len(changed_files)
            if commits_total > 0 and base_current is not None:
                merged = repo_reader.is_ancestor(head_commit, base_current)
                already_merged = merged is True

        if base_current is not None and base_current != base_commit:
            base_moved = True

        if base_ref_safe:
            if base_ref == "HEAD":
                base_branch = repo_reader.head_branch()
            elif base_ref.startswith("refs/heads/"):
                candidate = base_ref[len("refs/heads/") :]
                base_branch = candidate if _is_safe_branch(candidate) else None
            elif base_ref.startswith("refs/"):
                base_branch = None
            else:
                base_branch = base_ref if _is_safe_branch(base_ref) else None
    else:
        if not branch_safe:
            blockers.append("branch_name_unsafe")
        if not base_ref_safe:
            blockers.append("base_ref_unsafe")

    # -- Rescue branches and task records ---------------------------------
    task_by_id: dict[str, Mapping[str, Any]] = {}
    for row in ordered_tasks:
        task_id = str(row.get("task_id") or "")
        if task_id:
            task_by_id[task_id] = row

    rescue_entries: list[dict[str, Any]] = []
    rescue_total = 0
    rescue_by_task: dict[str, str] = {}
    if repo_reader is not None:
        raw_refs: list[tuple[str, str]] = []
        seen_ref_names: set[str] = set()

        def _add_rescue_ref(name: str, commit: str) -> None:
            if name and name != branch and name not in seen_ref_names and _is_oid(commit):
                seen_ref_names.add(name)
                raw_refs.append((name, commit))

        # Provider convention: refs under refs/heads/sinan-rescue/<session>/
        # (legacy: refs/heads/sinan/<session>/).
        if _is_session_id(session_id):
            prefix_refs = repo_reader.rescue_refs(session_id)
            if prefix_refs is None:
                git_errors.append("cannot list rescue branches for this session")
            else:
                for name, commit in prefix_refs:
                    _add_rescue_ref(name, commit)
        # Convention-independent fallback: any local branch pointing at a
        # recorded task commit that is not the session head, when its name is
        # tied to this session or task. This keeps rescue detection working if
        # the provider's rescue-branch naming differs from the documented one.
        for row in ordered_tasks:
            commit_raw = row.get("commit_id")
            task_commit = str(commit_raw) if commit_raw not in (None, "") else None
            if not task_commit or not _is_oid(task_commit) or task_commit == head_commit:
                continue
            task_id = str(row.get("task_id") or "")
            pointed = repo_reader.refs_pointing_at(task_commit)
            if pointed is None:
                git_errors.append(
                    f"cannot list branches pointing at task commit {task_commit[:12]}"
                )
                continue
            for name, ref_commit in pointed:
                if not name or name.startswith("refs/") or name == branch:
                    continue
                tied = (session_id and session_id in name) or (
                    task_id and task_id in name
                )
                if tied:
                    _add_rescue_ref(name, ref_commit)
        rescue_total = len(raw_refs)
        task_ids_longest_first = sorted(task_by_id, key=len, reverse=True)
        for name, commit in raw_refs[:MAX_RESCUE_BRANCHES]:
            matched: str | None = None
            for task_id in task_ids_longest_first:
                for namespace in RESCUE_BRANCH_PREFIXES:
                    exact = f"{namespace}/{session_id}/{task_id}"
                    suffixed = re.compile(
                        rf"^{re.escape(namespace)}/{re.escape(session_id)}/"
                        rf"{re.escape(task_id)}-[0-9a-f]{{6}}$"
                    )
                    if name == exact or suffixed.fullmatch(name):
                        matched = task_id
                        break
                if matched is not None:
                    break
            if matched is None:
                candidates = [
                    task_id
                    for task_id, row in task_by_id.items()
                    if str(row.get("commit_id") or "") == commit
                ]
                if not candidates:
                    candidates = [
                        task_id
                        for task_id in task_ids_longest_first
                        if task_id and task_id in name
                    ]
                if candidates:
                    candidates.sort(
                        key=lambda task_id: (
                            0
                            if str(task_by_id[task_id].get("state")) == "NEEDS_SYNC"
                            else 1,
                            -len(task_id),
                        )
                    )
                    matched = candidates[0]
            entry = {
                "branch": name,
                "taskId": matched,
                "taskState": str(task_by_id[matched].get("state"))
                if matched and task_by_id[matched].get("state") is not None
                else None,
                "commit": commit,
                "shortCommit": commit[:7],
                "subject": repo_reader.commit_subject(commit),
                "inSessionBranch": repo_reader.is_ancestor(commit, head_commit)
                if head_ok
                else None,
            }
            rescue_entries.append(entry)
            if matched and matched not in rescue_by_task:
                rescue_by_task[matched] = name
        if rescue_total > len(rescue_entries):
            warnings.append(
                f"Rescue branch list truncated to {len(rescue_entries)} of {rescue_total}."
            )

    task_entries: list[dict[str, Any]] = []
    for row in ordered_tasks[:MAX_TASKS]:
        task_id = str(row.get("task_id") or "")
        commit_raw = row.get("commit_id")
        commit = str(commit_raw) if commit_raw not in (None, "") else None
        in_session_head: bool | None = None
        if repo_reader is not None and head_ok and commit and _is_oid(commit):
            in_session_head = repo_reader.is_ancestor(commit, head_commit)
        task_entries.append(
            {
                "taskId": task_id,
                "runId": row.get("run_id"),
                "state": row.get("state"),
                "commit": commit,
                "commitShort": commit[:7] if commit else None,
                "baseCommit": row.get("base_commit"),
                "taskWorktree": row.get("task_worktree"),
                "rescueBranch": rescue_by_task.get(task_id),
                "inSessionHead": in_session_head,
            }
        )

    # -- Review worktree ---------------------------------------------------
    review: dict[str, Any] = {
        "path": None,
        "safe": False,
        "exists": False,
        "clean": False,
        "branch": None,
        "head": None,
        "branchMatches": False,
        "headMatches": False,
        "inSync": False,
        "dirtyFiles": [],
        "dirtyFilesTruncated": False,
        "issue": None,
    }
    review_path: Path | None = None
    review_available = False
    raw_review = _absolute_path(review_raw)
    review_display: str | None = None
    if raw_review is None:
        blockers.append("review_worktree_unsafe")
        review["issue"] = "review worktree path is not absolute"
        review_display = str(review_raw) if review_raw else None
    elif raw_review.is_symlink():
        blockers.append("review_worktree_unsafe")
        review["issue"] = "review worktree path is a symlink"
        review_display = str(raw_review)
        review["path"] = review_display
    else:
        try:
            resolved_review = raw_review.resolve()
        except OSError:
            resolved_review = raw_review
        review_path = resolved_review
        review_display = str(resolved_review)
        review["path"] = review_display
        if resolved_review == Path(resolved_review.anchor) or (
            repo_path is not None and _overlaps(resolved_review, repo_path)
        ):
            blockers.append("review_worktree_unsafe")
            review["issue"] = (
                "review worktree path overlaps the project repository or filesystem root"
            )
        else:
            review["safe"] = True
            if not resolved_review.is_dir():
                blockers.append("review_worktree_missing")
                review["issue"] = "review worktree is missing"
            else:
                review_reader = _GitReader(resolved_review)
                top = review_reader.toplevel()
                try:
                    top_ok = top is not None and Path(top).resolve() == resolved_review
                except OSError:
                    top_ok = False
                review_common = review_reader.common_dir() if top_ok else None
                if not top_ok:
                    review["safe"] = False
                    blockers.append("review_worktree_unsafe")
                    review["issue"] = "review worktree is not a Git worktree root"
                elif repo_common is not None and review_common != repo_common:
                    review["safe"] = False
                    blockers.append("review_worktree_unsafe")
                    review["issue"] = (
                        "review worktree does not belong to the session repository"
                    )
                elif repo_common is not None and review_common is None:
                    review["safe"] = False
                    blockers.append("review_worktree_unsafe")
                    review["issue"] = (
                        "review worktree Git directory could not be inspected"
                    )
                else:
                    review_available = True
                    review["exists"] = True
                    status_lines = review_reader.status_lines()
                    if status_lines is None:
                        blockers.append("review_inspection_failed")
                        review["issue"] = "cannot inspect review worktree status"
                        git_errors.append("cannot inspect review worktree status")
                    else:
                        review["clean"] = not status_lines
                        review["dirtyFiles"] = [
                            _clip(line, MAX_TEXT)
                            for line in status_lines[:MAX_DIRTY_FILES]
                        ]
                        review["dirtyFilesTruncated"] = (
                            len(status_lines) > MAX_DIRTY_FILES
                        )
                    review_branch = review_reader.abbrev_branch()
                    review_head = review_reader.head_commit()
                    review["branch"] = review_branch
                    review["head"] = review_head
                    review["branchMatches"] = review_branch == branch
                    review["headMatches"] = review_head == head_commit
                    if review_branch is None:
                        blockers.append("review_inspection_failed")
                    elif review_branch != branch:
                        blockers.append("review_worktree_branch_mismatch")
                    if review_head is None:
                        blockers.append("review_inspection_failed")
                    elif review_head != head_commit:
                        blockers.append("review_out_of_sync")
                    if status_lines is not None and status_lines:
                        blockers.append("review_worktree_dirty")
                    review["inSync"] = bool(
                        review["safe"]
                        and review["exists"]
                        and review["clean"]
                        and review["branchMatches"]
                        and review["headMatches"]
                    )
                    if not review["clean"] and review["dirtyFiles"]:
                        suffix = "+" if review["dirtyFilesTruncated"] else ""
                        review["issue"] = (
                            "review worktree has uncommitted changes "
                            f"({len(review['dirtyFiles'])}{suffix} paths)"
                        )
                    elif review["clean"] and not review["branchMatches"]:
                        review["issue"] = (
                            f"review worktree is on {review_branch or 'detached HEAD'} "
                            f"instead of {branch}"
                        )
                    elif review["clean"] and not review["headMatches"]:
                        review["issue"] = (
                            f"review worktree HEAD {str(review_head)[:12]} differs from "
                            f"recorded head {head_commit[:12]}"
                        )

    # -- Warnings ----------------------------------------------------------
    if base_moved and not already_merged:
        warnings.append(
            f"Base ref {_clip(base_ref, 80)} has moved from {base_commit[:12]} to "
            f"{str(base_current)[:12]} since the session started; resolve conflicts "
            "and re-run required checks as your workflow requires."
        )
    if already_merged:
        warnings.append(
            "The session head is already contained in the base ref; push/PR/merge are "
            "likely unnecessary - verify before cleanup."
        )
    if rescue_entries and not needs_sync:
        warnings.append(
            "Rescue branch(es) from earlier reconciliation are still present; inspect "
            "them manually and keep them until you confirm their commits are merged."
        )
    if not review_available and review["issue"]:
        warnings.append(f"Review worktree not usable for landing: {review['issue']}.")

    # -- Readiness ---------------------------------------------------------
    blockers = _unique(blockers)
    if needs_sync:
        readiness = "needs_sync"
        reason_codes: list[str] = []
        if session_needs_sync:
            reason_codes.append("session_needs_sync")
        if task_needs_sync:
            reason_codes.append("task_needs_sync")
        if rescue_entries:
            reason_codes.append("rescue_branch_present")
        reason_codes.extend(blockers)
        reason_codes = _unique(reason_codes)
        reason = (
            "Session is marked NEEDS_SYNC; accepted work is preserved on a rescue "
            "branch or the review worktree is dirty. Reconcile manually without "
            "discarding local changes before landing."
        )
    elif blockers:
        readiness = "blocked"
        reason_codes = blockers
        reason = "Landing is blocked: " + "; ".join(
            _message(code) for code in reason_codes
        ) + "."
    elif commits_total == 0:
        readiness = "empty"
        reason_codes = ["no_commits_ahead"]
        reason = "No commits ahead of base; there is nothing to push, review or merge."
    else:
        readiness = "ready"
        reason_codes = ["commits_ahead"] + (
            ["already_merged"] if already_merged else []
        )
        if already_merged:
            reason = (
                "Review worktree is clean and in sync; the "
                f"{commits_total} commit(s) ahead of the recorded base are already "
                "contained in the base ref. Verify and clean up only."
            )
        else:
            reason = (
                "Review worktree is clean and in sync; "
                f"{commits_total} commit(s) ahead of base are ready for manual landing."
            )

    rescue_pending = any(entry.get("inSessionBranch") is False for entry in rescue_entries)
    task_pending = any(
        task.get("commit") and task.get("inSessionHead") is False
        for task in task_entries
    )
    requires_landing = (
        commits_total > 0 or rescue_pending or task_pending
    ) and not already_merged

    plan: dict[str, Any] = {
        "sessionId": session_id,
        "projectId": project_id,
        "repoRoot": str(repo_path) if repo_path is not None else repo_raw,
        "state": state,
        "activeTaskId": active_task_id,
        "activeRunId": active_run_id,
        "readiness": readiness,
        "reasons": reason_codes,
        "reason": reason,
        "requiresLanding": requires_landing,
        "alreadyMerged": already_merged,
        "branch": branch,
        "baseRef": base_ref,
        "baseBranch": base_branch,
        "baseCommit": base_commit,
        "baseCurrentCommit": base_current,
        "baseMoved": base_moved,
        "headCommit": head_commit,
        "branchTip": branch_tip,
        "commits": commits,
        "commitsTotal": commits_total,
        "commitsTruncated": commits_truncated,
        "changedFiles": changed_files,
        "changedFilesTotal": changed_files_total,
        "changedFilesTruncated": changed_files_truncated,
        "tasks": task_entries,
        "tasksTotal": len(ordered_tasks),
        "tasksTruncated": len(ordered_tasks) > len(task_entries),
        "rescueBranches": rescue_entries,
        "rescueBranchesTotal": rescue_total,
        "rescueBranchesTruncated": rescue_total > len(rescue_entries),
        "reviewWorktree": review_display,
        "review": review,
        "warnings": warnings[:MAX_WARNINGS],
        "gitErrors": git_errors[:MAX_GIT_ERRORS],
        "createdAt": session.get("created_at"),
        "updatedAt": session.get("updated_at"),
    }

    ctx: dict[str, Any] = {
        "session_id": session_id,
        "state": state,
        "branch": branch,
        "branch_safe": branch_safe,
        "base_ref": base_ref,
        "base_ref_safe": base_ref_safe,
        "base_commit": base_commit,
        "base_ok": base_ok,
        "head_commit": head_commit,
        "head_ok": head_ok,
        "base_current": base_current,
        "base_branch": base_branch,
        "branch_tip": branch_tip,
        "repo_path": repo_path,
        "repo_reader": repo_reader,
        "review_path": review_path,
        "review_available": review_available,
        "review_safe": bool(review["safe"]),
        "review_exists": bool(review["exists"]),
        "active_task_id": active_task_id,
        "active_run_id": active_run_id,
        "rescue_entries": rescue_entries,
    }

    if readiness == "ready":
        pr = _build_pr(plan) if not already_merged else None
        merge_options = _merge_options() if not already_merged else []
        steps = _ready_steps(plan, ctx, pr is not None)
        cleanup = _build_cleanup(plan, ctx, ready=True)
        recovery = None
    elif readiness == "empty":
        pr = None
        merge_options = []
        steps = [
            _step(
                "no-landing",
                "No landing needed",
                "This session has no commits ahead of its base commit "
                f"({base_commit[:12]}). There is nothing to push, review or merge. "
                "Keep the session for future tasks or leave it as is; no branch or "
                "worktree cleanup is required.",
                [],
            )
        ]
        cleanup = {
            "required": False,
            "requiresConfirmation": True,
            "autoExecuted": False,
            "commands": [],
            "notes": ["No cleanup is required for an empty session."],
        }
        recovery = None
    elif readiness == "needs_sync":
        pr = None
        merge_options = []
        steps = _needs_sync_steps(plan, ctx)
        cleanup = _cleanup_not_ready(plan)
        recovery = _recovery_meta(plan, ctx)
    else:
        pr = None
        merge_options = []
        steps = _blocked_steps(plan, ctx)
        cleanup = _cleanup_not_ready(plan)
        recovery = _recovery_meta(plan, ctx)

    plan["pr"] = pr
    plan["mergeOptions"] = merge_options
    plan["steps"] = steps
    plan["cleanup"] = cleanup
    plan["recovery"] = recovery
    return plan
