"""Blocked and NEEDS_SYNC recovery guidance for landing plans."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping

from node.workspace.landing.common import (
    _git_command,
    _is_oid,
    _is_safe_branch,
    _message,
    _q,
    _safe_filename,
    _step,
)

# -- Blocked and NEEDS_SYNC recovery plans ---------------------------------


def _blocked_steps(plan: Mapping[str, Any], ctx: Mapping[str, Any]) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    seen: set[str] = set()
    for code in plan["reasons"]:
        if code in seen:
            continue
        seen.add(code)
        step = _reason_step(code, plan, ctx)
        if step is not None:
            steps.append(step)
    if not steps:
        steps.append(
            _step(
                "blocked-generic",
                "Resolve the landing blockers",
                "Resolve the listed blockers manually, then re-run the landing plan.",
                [],
            )
        )
    return steps


_NEEDS_SYNC_COVERED = {
    "session_needs_sync",
    "task_needs_sync",
    "rescue_branch_present",
    "review_worktree_dirty",
    "review_out_of_sync",
    "review_worktree_branch_mismatch",
}


def _backup_patch_path(ctx: Mapping[str, Any]) -> Path:
    filename = f"{_safe_filename(ctx['session_id'])}-review-backup.patch"
    review_path: Path | None = ctx["review_path"]
    if review_path is not None:
        return review_path.parent / filename
    repo_path: Path | None = ctx["repo_path"]
    if repo_path is not None:
        return repo_path.parent / filename
    return Path(filename)


def _needs_sync_steps(
    plan: Mapping[str, Any], ctx: Mapping[str, Any]
) -> list[dict[str, Any]]:
    repo_path: Path | None = ctx["repo_path"]
    review_path: Path | None = ctx["review_path"]
    review_available = bool(ctx["review_available"])
    branch = str(plan["branch"])
    branch_safe = bool(ctx["branch_safe"])
    rescue_entries = list(plan["rescueBranches"])
    safe_rescues = [
        entry for entry in rescue_entries if _is_safe_branch(str(entry["branch"]))
    ]
    pending_task_commits: list[str] = []
    for task in plan["tasks"]:
        commit = task.get("commit")
        if (
            commit
            and _is_oid(commit)
            and task.get("inSessionHead") is False
            and commit not in pending_task_commits
        ):
            pending_task_commits.append(commit)
    covered_commits = {
        str(entry.get("commit")) for entry in safe_rescues if entry.get("commit")
    }
    restore_commits = pending_task_commits or sorted(covered_commits)
    review = plan["review"]
    dirty = bool(review["safe"] and review["exists"] and not review["clean"])
    backup_path = _backup_patch_path(ctx)
    steps: list[dict[str, Any]] = []

    # 1. Inspect.
    inspect_commands: list[str | None] = []
    if review_available:
        inspect_commands.append(_git_command(review_path, "status", "--short"))
        inspect_commands.append(_git_command(review_path, "diff"))
    if repo_path is not None:
        inspect_commands.append(_git_command(repo_path, "worktree", "list"))
        for entry in safe_rescues:
            inspect_commands.append(
                _git_command(
                    repo_path, "log", "--oneline", "--decorate", "-5", str(entry["branch"])
                )
            )
            inspect_commands.append(
                _git_command(repo_path, "show", "--stat", str(entry["branch"]))
            )
        if not safe_rescues:
            for commit in pending_task_commits:
                inspect_commands.append(
                    _git_command(repo_path, "show", "--stat", commit)
                )
                inspect_commands.append(
                    _git_command(repo_path, "branch", "--contains", commit)
                )
    inspect_description = (
        "The session is NEEDS_SYNC because the review worktree was dirty or out of "
        "sync when a task was accepted. The accepted commit was preserved on a "
        "rescue branch and is not in the session branch yet. Inspect everything "
        "before changing any Git state; do not delete the rescue branch or the "
        "review worktree."
    )
    if not safe_rescues and pending_task_commits:
        inspect_description = (
            "The session is NEEDS_SYNC and no rescue branch was found, but accepted "
            "task commit(s) are recorded outside the session branch. Inspect the "
            "review worktree and those commits before changing any Git state; do not "
            "delete the review worktree or task worktrees."
        )
    steps.append(
        _step(
            "needs-sync-inspect",
            "Inspect the review worktree and rescue branch(es)",
            inspect_description,
            inspect_commands,
        )
    )

    # 2. Back up local changes.
    backup_commands: list[str | None] = []
    if review_available:
        backup_commands.append(_git_command(review_path, "status", "--short"))
        if dirty:
            backup_commands.append(
                (_git_command(review_path, "diff", "--binary") or "")
                + " > "
                + _q(backup_path)
            )
            backup_commands.append(
                _git_command(
                    review_path,
                    "stash",
                    "push",
                    "--include-untracked",
                    "-m",
                    f"sinan-backup-{_safe_filename(ctx['session_id'])}",
                )
            )
    if dirty:
        backup_description = (
            "Preserve the uncommitted review changes before reconciling. Option A: "
            "export a patch of tracked changes to a file and copy any untracked files "
            "separately. Option B: stash tracked and untracked changes with "
            "`--include-untracked`; recover them later with `git stash pop`. Both keep "
            "the changes recoverable. You can also commit them on a separate backup "
            "branch. Do not discard them with destructive reset or clean commands; "
            "this plan never runs them."
        )
    else:
        backup_description = (
            "No uncommitted changes are currently detected in the review worktree. "
            "Confirm its status before continuing; if local changes appear, preserve "
            "them as a patch or stash before reconciling."
        )
    steps.append(
        _step(
            "needs-sync-backup",
            "Back up any uncommitted review changes",
            backup_description,
            backup_commands,
            requires_confirmation=dirty,
        )
    )

    # 3. Reconcile rescue branches into the review worktree.
    reconcile_commands: list[str | None] = []
    if review_available:
        for entry in safe_rescues:
            reconcile_commands.append(
                _git_command(review_path, "merge", str(entry["branch"]))
            )
        if not safe_rescues:
            for commit in restore_commits:
                reconcile_commands.append(
                    _git_command(review_path, "cherry-pick", commit)
                )
        reconcile_commands.append(_git_command(review_path, "status", "--short"))
    if safe_rescues:
        reconcile_description = (
            "Merge each rescue branch into the review worktree (or cherry-pick its "
            "accepted commit), resolve any conflicts, and commit the result. Keep the "
            "rescue branches until their commits are safely in the session branch. If "
            "the review worktree is missing or unsafe, repair it manually first; do "
            "not force-update branches or discard commits."
        )
    elif restore_commits:
        reconcile_description = (
            "No rescue branch was found for this session. Recover the accepted work "
            "from the recorded task commit(s): after backing up local changes, "
            "cherry-pick each commit onto the review worktree (in task order) or "
            "restore the missing branch first, resolve any conflicts, and commit. Do "
            "not force-update branches or discard commits."
        )
    else:
        reconcile_description = (
            "No rescue branch was found for this session. Inspect the review worktree "
            "and recorded task commits and reconcile them manually. Do not discard "
            "local changes or force-update branches."
        )
    steps.append(
        _step(
            "needs-sync-reconcile",
            "Merge the rescue work into the review worktree",
            reconcile_description,
            reconcile_commands,
            requires_confirmation=bool(reconcile_commands),
        )
    )

    # 4. Verify and reconcile the recorded state.
    verify_commands: list[str | None] = []
    if review_available:
        verify_commands.append(_git_command(review_path, "status", "--short"))
        verify_commands.append(
            _git_command(review_path, "log", "--oneline", "--decorate", "-5")
        )
        verify_commits: list[str] = []
        for entry in safe_rescues:
            commit = str(entry.get("commit") or "")
            if _is_oid(commit) and commit not in verify_commits:
                verify_commits.append(commit)
        for commit in pending_task_commits:
            if commit not in verify_commits:
                verify_commits.append(commit)
        for commit in verify_commits:
            verify_commands.append(
                _git_command(
                    review_path,
                    "merge-base",
                    "--is-ancestor",
                    commit,
                    "HEAD",
                )
            )
    elif repo_path is not None and branch_safe:
        verify_commands.append(_git_command(repo_path, "branch", "--list", branch))
    steps.append(
        _step(
            "needs-sync-verify",
            "Verify the reconciled review worktree",
            "Confirm the review worktree is clean, on the session branch, and contains "
            "the accepted commits. Sinan does not clear NEEDS_SYNC or edit the node "
            "store: an operator must reconcile the recorded session state and head "
            "through the normal local maintenance process before the session can "
            "accept new tasks or land. Re-run the landing plan afterwards; it stays "
            "NEEDS_SYNC until the recorded state is reconciled.",
            verify_commands,
        )
    )

    for code in plan["reasons"]:
        if code in _NEEDS_SYNC_COVERED:
            continue
        step = _reason_step(code, plan, ctx)
        if step is not None:
            steps.append(step)
    return steps


def _recovery_meta(
    plan: Mapping[str, Any], ctx: Mapping[str, Any]
) -> dict[str, Any]:
    review = plan["review"]
    if plan["readiness"] == "needs_sync":
        summary = (
            "Reconcile the review worktree and rescue branches by hand without "
            "discarding local changes, then reconcile the recorded session state and "
            "re-run the landing plan."
        )
    else:
        summary = (
            "Resolve each blocker with the manual steps above; do not discard local "
            "changes or force-update branches, then re-run the landing plan."
        )
    return {
        "summary": summary,
        "rescueBranches": [entry["branch"] for entry in plan["rescueBranches"]],
        "dirtyReview": {
            "clean": review["clean"],
            "files": review["dirtyFiles"],
            "truncated": review["dirtyFilesTruncated"],
        },
        "doNotRun": [
            "Do not discard uncommitted changes with destructive reset or clean commands.",
            "Do not force-push or force-delete branches; keep rescue branches until their commits are merged and verified.",
            "Do not remove the review worktree while it is dirty or while rescue commits are unmerged.",
        ],
    }


def _reason_step(
    code: str, plan: Mapping[str, Any], ctx: Mapping[str, Any]
) -> dict[str, Any] | None:
    repo_path: Path | None = ctx["repo_path"]
    review_path: Path | None = ctx["review_path"]
    review_available = bool(ctx["review_available"])
    branch = str(plan["branch"])
    branch_safe = bool(ctx["branch_safe"])
    head_commit = str(plan["headCommit"])
    head_ok = bool(ctx["head_ok"])
    base_commit = str(plan["baseCommit"])
    base_ok = bool(ctx["base_ok"])
    base_ref = str(plan["baseRef"])
    base_ref_safe = bool(ctx["base_ref_safe"])
    review_clean = bool(plan["review"]["clean"])

    if code == "active_task":
        active = plan.get("activeTaskId") or plan.get("activeRunId") or "a task"
        return _step(
            "recovery-active-task",
            "Wait for the active task to finish",
            f"Task {active} is still active in this session. Wait until it reaches DONE "
            "or CANCELLED, then re-run the landing plan. Do not change the session "
            "branch or review worktree while a task is running.",
            [],
        )

    if code == "session_not_active":
        return _step(
            "recovery-session-state",
            "Investigate the unexpected session state",
            f"The recorded session state is {plan['state']}; only ACTIVE sessions can "
            "land, and NEEDS_SYNC sessions use their own recovery flow. Inspect the "
            "review worktree and task records, and reconcile the recorded session state "
            "through your normal local maintenance process before landing.",
            [
                _git_command(review_path, "status", "--short")
                if review_available
                else None
            ],
        )

    if code in {"repo_path_unsafe", "repo_unavailable", "repo_not_git"}:
        return _step(
            "recovery-repository",
            "Verify the project repository path",
            "The recorded project repository could not be inspected safely as a Git "
            "repository root. Check the session record and the repository location "
            "manually; landing will not run Git commands against an unverified path.",
            [],
        )

    if code in {
        "branch_name_unsafe",
        "base_ref_unsafe",
        "invalid_head_commit",
        "invalid_base_commit",
    }:
        safe_commands: list[str | None] = []
        if repo_path is not None:
            safe_commands.append(_git_command(repo_path, "status", "--short"))
            safe_commands.append(_git_command(repo_path, "branch", "--list"))
            safe_commands.append(
                _git_command(repo_path, "log", "--oneline", "--decorate", "-5")
            )
        return _step(
            "recovery-references",
            "Inspect the recorded Git references",
            "A recorded branch or commit reference is unsafe or malformed, so Sinan did "
            "not use it in Git commands. Inspect the session record and repository "
            "references manually and reconcile them through your normal maintenance "
            "process.",
            safe_commands,
        )

    if code in {
        "head_commit_unavailable",
        "base_commit_unavailable",
        "git_inspection_failed",
    }:
        commands: list[str | None] = []
        if repo_path is not None:
            commands.append(
                _git_command(repo_path, "log", "--oneline", "--decorate", "-5")
            )
            commands.append(_git_command(repo_path, "reflog", "--date=iso", "-10"))
            commands.append(_git_command(repo_path, "branch", "--list"))
        return _step(
            "recovery-history",
            "Inspect the repository history",
            "A recorded commit or a read-only Git inspection failed (for example after "
            "history was rewritten or objects were removed). Inspect branches and the "
            "reflog to locate the accepted commits; do not recreate or force-update "
            "branches until you know where they are.",
            commands,
        )

    if code == "branch_missing":
        commands = []
        if review_available:
            commands.append(
                _git_command(review_path, "log", "--oneline", "--decorate", "-5")
            )
        if repo_path is not None:
            commands.append(_git_command(repo_path, "branch", "--list"))
            commands.append(_git_command(repo_path, "reflog", "--date=iso", "-10"))
        return _step(
            "recovery-branch-missing",
            "Locate the session branch",
            f"The recorded branch {branch} is missing from the repository. Check "
            "whether it was renamed or deleted; accepted commits may still be on the "
            "review worktree HEAD or in the reflog. Do not recreate or force-update the "
            "branch until you know where the accepted commits are.",
            commands,
        )

    if code == "session_branch_moved":
        commands = []
        if repo_path is not None and branch_safe:
            commands.append(
                _git_command(
                    repo_path, "log", "--oneline", "--decorate", "-10", branch
                )
            )
            if head_ok:
                commands.append(
                    _git_command(repo_path, "log", "--oneline", f"{head_commit}..{branch}")
                )
        if review_available:
            commands.append(_git_command(review_path, "status", "--short"))
        return _step(
            "recovery-branch-moved",
            "Reconcile the session branch tip",
            f"The branch {branch} has moved past the recorded session head "
            f"({head_commit[:12]}), for example because of manual commits. Decide "
            "whether the extra commits belong to this landing and reconcile the "
            "recorded session head through your normal maintenance process before "
            "landing. Do not discard commits or force-update the branch.",
            commands,
        )

    if code == "review_worktree_unsafe":
        commands = []
        if repo_path is not None:
            commands.append(_git_command(repo_path, "worktree", "list"))
        return _step(
            "recovery-review-unsafe",
            "Verify the review worktree path",
            "The recorded review worktree path is unsafe, missing its Git metadata or "
            "does not belong to the session repository; Sinan did not inspect or "
            "modify it. Check the session record and registered worktrees manually.",
            commands,
        )

    if code == "review_worktree_missing":
        commands = []
        can_add_worktree = False
        if repo_path is not None:
            commands.append(_git_command(repo_path, "worktree", "list"))
            if branch_safe:
                commands.append(_git_command(repo_path, "branch", "--list", branch))
                if review_path is not None:
                    commands.append(
                        _git_command(
                            repo_path, "worktree", "add", str(review_path), branch
                        )
                    )
                    can_add_worktree = True
        return _step(
            "recovery-review-missing",
            "Restore the review worktree",
            f"The review worktree directory is missing. Inspect registered worktrees "
            f"and the session branch {branch}. If the path is free and the branch is "
            "not checked out elsewhere, `git worktree add` can restore a review "
            "checkout; only run it after checking the list. Never prune or remove other "
            "worktrees, and do not force-update the branch.",
            commands,
            requires_confirmation=can_add_worktree,
        )

    if code == "review_worktree_branch_mismatch":
        commands = []
        if review_available:
            commands.append(_git_command(review_path, "status", "--short"))
            commands.append(
                _git_command(review_path, "rev-parse", "--abbrev-ref", "HEAD")
            )
            commands.append(
                _git_command(review_path, "log", "--oneline", "--decorate", "-3")
            )
            if branch_safe:
                commands.append(_git_command(review_path, "switch", branch))
        return _step(
            "recovery-review-branch",
            "Put the review worktree back on the session branch",
            f"The review worktree is not on branch {branch} (it may be detached or on "
            "another branch). Inspect it first; if it has uncommitted changes, back "
            "them up before switching. Do not discard changes or force-update branches; "
            "a plain switch refuses when it would overwrite local work.",
            commands,
            requires_confirmation=bool(review_available and branch_safe),
        )

    if code == "review_worktree_dirty":
        commands = []
        if review_available:
            backup_path = _backup_patch_path(ctx)
            commands.append(_git_command(review_path, "status", "--short"))
            commands.append(_git_command(review_path, "diff"))
            commands.append(
                (_git_command(review_path, "diff", "--binary") or "")
                + " > "
                + _q(backup_path)
            )
            commands.append(
                _git_command(
                    review_path,
                    "stash",
                    "push",
                    "--include-untracked",
                    "-m",
                    f"sinan-backup-{_safe_filename(ctx['session_id'])}",
                )
            )
        return _step(
            "recovery-review-dirty",
            "Back up and reconcile uncommitted review changes",
            "The review worktree has uncommitted changes. Back them up first (export a "
            "patch of tracked changes and copy untracked files, or stash with "
            "`--include-untracked`, or commit them on a separate backup branch), then "
            "decide whether they belong in the session: commit intended changes "
            "deliberately on the session branch, or keep them in the backup so the "
            "review worktree is clean. Do not discard changes with destructive reset "
            "or clean commands; this plan never runs them.",
            commands,
            requires_confirmation=review_available,
        )

    if code == "review_out_of_sync":
        commands = []
        if review_available:
            commands.append(_git_command(review_path, "status", "--short"))
            commands.append(_git_command(review_path, "rev-parse", "HEAD", ))
            commands.append(
                _git_command(review_path, "log", "--oneline", "--decorate", "-5")
            )
            if head_ok:
                commands.append(
                    _git_command(
                        review_path, "merge-base", "--is-ancestor", head_commit, "HEAD"
                    )
                )
                if review_clean:
                    commands.append(
                        _git_command(review_path, "merge", "--ff-only", head_commit)
                    )
        return _step(
            "recovery-review-sync",
            "Reconcile the review worktree HEAD",
            "The review worktree HEAD differs from the recorded session head; it may be "
            "behind, detached or manually advanced. Inspect the status and log. If the "
            "worktree is clean and behind, a manual fast-forward to the recorded head "
            "is safe (`git merge --ff-only`); if it is ahead, decide whether those "
            "commits belong to this landing and reconcile the recorded head. Do not "
            "discard local work.",
            commands,
            requires_confirmation=bool(commands and head_ok and review_clean),
        )

    if code == "review_inspection_failed":
        commands = []
        if repo_path is not None:
            commands.append(_git_command(repo_path, "worktree", "list"))
        if review_path is not None:
            commands.append(_git_command(review_path, "status", "--short"))
        return _step(
            "recovery-review-inspect",
            "Inspect the review worktree manually",
            "A read-only inspection command failed for the review worktree. Check that "
            "it is readable and is a valid Git worktree associated with the session "
            "repository; do not modify or delete it.",
            commands,
        )

    return _step(
        f"recovery-{re.sub(r'[^a-z0-9]+', '-', code.lower()).strip('-') or 'other'}",
        f"Resolve {code}",
        _message(code),
        [],
    )
