"""Read-only landing plans for development sessions."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

from node.storage.sqlite.store import LocalNodeStore
from node.tests.test_workspace_sessions import make_git_repo
from node.workspace import LocalWorkspaceManager
from node.workspace.git_worktree import GitWorktreeProvider
from node.workspace.landing import (
    PLAN_KIND,
    landing_cli_hint,
    main as landing_main,
    read_landing_plan,
    render_landing_markdown,
)

DANGEROUS_COMMAND_FRAGMENTS = (
    " reset",
    " clean",
    "--force",
    " -D ",
    "push --force",
    "reset --hard",
    "clean -fd",
)


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_AUTHOR_NAME"] = "Test"
    env["GIT_AUTHOR_EMAIL"] = "test@example.invalid"
    env["GIT_COMMITTER_NAME"] = "Test"
    env["GIT_COMMITTER_EMAIL"] = "test@example.invalid"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        env=_git_env(),
        check=True,
    )
    return result.stdout.strip()


def _all_commands(item: dict) -> list[str]:
    commands: list[str] = []
    for step in item["steps"]:
        commands.extend(step["commands"])
    commands.extend(item["cleanup"]["commands"])
    return commands


class LandingPlanTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = make_git_repo(self.root)
        self.store_path = self.root / "node.sqlite3"
        self.store = LocalNodeStore(self.store_path)
        self.addCleanup(self.store.close)
        self.workspaces = self.root / "workspaces"
        self.manager = LocalWorkspaceManager(self.workspaces)
        self.provider = GitWorktreeProvider(
            store=self.store,
            workspace_manager=self.manager,
            project_id="P9",
            repo_root=self.repo,
            workspace_root=self.workspaces,
            worktree_root=self.root / "worktrees",
            base_ref="HEAD",
        )

    # -- helpers ---------------------------------------------------------
    def _task(self, task_id: str = "task-a", session: str = "iter-1") -> dict:
        return {
            "taskId": task_id,
            "projectId": "P9",
            "deliveryType": "code",
            "developmentSession": session,
        }

    def _prepare(self, task_id: str = "task-a", session: str = "iter-1"):
        run_id = f"run-{task_id}"
        return self.provider.prepare_task(
            task=self._task(task_id, session),
            task_id=task_id,
            run_id=run_id,
            session_id=session,
            branch=f"sinan/{session}",
            base_ref="HEAD",
            now_text="2026-12-22T09:00:00Z",
        )

    def _accept(
        self,
        task_id: str = "task-a",
        session: str = "iter-1",
        *,
        filename: str = "feature.txt",
        content: str = "one\n",
    ) -> dict:
        handle = self._prepare(task_id, session)
        Path(handle.working_copy, filename).write_text(content, encoding="utf-8")
        summary = self.provider.finalize_task(
            task=self._task(task_id, session),
            run_id=f"run-{task_id}",
            phase="DONE",
            now_text="2026-12-22T09:01:00Z",
        )
        self.assertEqual(summary["state"], "ACCEPTED")
        return summary

    def _mark_needs_sync(self, session_id: str, run_id: str, commit: str) -> None:
        session = self.store.get_development_session(session_id)
        self.assertIsNotNone(session)
        session["state"] = "NEEDS_SYNC"
        session["active_run_id"] = None
        session["active_task_id"] = None
        self.store.save_development_session(session, now="2026-12-22T09:01:00Z")
        self.store.finish_task_session(
            run_id,
            state="NEEDS_SYNC",
            commit_id=commit,
            now="2026-12-22T09:01:00Z",
        )

    def _run_cli(self, args: list[str]) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = landing_main(args)
        return code, stdout.getvalue(), stderr.getvalue()

    def _snapshot(self, review: Path, *, include_store: bool = True) -> dict[str, str]:
        snapshot = {
            "repo_branch": _git(self.repo, "rev-parse", "--abbrev-ref", "HEAD"),
            "repo_head": _git(self.repo, "rev-parse", "HEAD"),
            "repo_status": _git(self.repo, "status", "--porcelain"),
            "repo_refs": _git(
                self.repo, "for-each-ref", "--format=%(refname) %(objectname)"
            ),
            "repo_worktrees": _git(self.repo, "worktree", "list", "--porcelain"),
            "review_branch": _git(review, "rev-parse", "--abbrev-ref", "HEAD"),
            "review_head": _git(review, "rev-parse", "HEAD"),
            "review_status": _git(review, "status", "--porcelain"),
        }
        if include_store:
            snapshot["store_sha256"] = hashlib.sha256(
                self.store_path.read_bytes()
            ).hexdigest()
        return snapshot

    # -- readiness: ready ------------------------------------------------
    def test_accepted_task_is_ready_with_commits_files_and_steps(self):
        summary = self._accept()
        session = self.store.get_development_session("iter-1")
        base_commit = _git(self.repo, "rev-parse", "HEAD")
        head_commit = summary["headCommit"]
        review = Path(session["review_worktree"])

        report = read_landing_plan(self.store_path)
        self.assertEqual(report["kind"], PLAN_KIND)
        self.assertTrue(report["readOnly"])
        self.assertFalse(report["autoExecuted"])
        self.assertIn("push", report["operationsNotPerformed"])
        self.assertEqual(report["sessionsTotal"], 1)
        self.assertFalse(report["sessionsTruncated"])
        item = report["sessions"][0]

        self.assertEqual(item["sessionId"], "iter-1")
        self.assertEqual(item["state"], "ACTIVE")
        self.assertEqual(item["readiness"], "ready")
        self.assertEqual(item["reasons"], ["commits_ahead"])
        self.assertTrue(item["requiresLanding"])
        self.assertFalse(item["alreadyMerged"])
        self.assertEqual(item["branch"], "sinan/iter-1")
        self.assertEqual(item["baseRef"], "HEAD")
        self.assertEqual(item["baseCommit"], base_commit)
        self.assertEqual(item["headCommit"], head_commit)
        self.assertEqual(item["branchTip"], head_commit)
        self.assertEqual(item["baseCurrentCommit"], base_commit)
        self.assertFalse(item["baseMoved"])
        self.assertEqual(item["baseBranch"], _git(self.repo, "rev-parse", "--abbrev-ref", "HEAD"))
        self.assertEqual(
            item["commits"],
            [
                {
                    "hash": head_commit,
                    "shortHash": head_commit[:7],
                    "subject": "sinan: accept task-a",
                }
            ],
        )
        self.assertEqual(item["commitsTotal"], 1)
        self.assertFalse(item["commitsTruncated"])
        self.assertEqual(
            item["changedFiles"], [{"status": "A", "path": "feature.txt"}]
        )
        self.assertEqual(item["changedFilesTotal"], 1)
        self.assertFalse(item["changedFilesTruncated"])
        self.assertEqual(len(item["tasks"]), 1)
        task = item["tasks"][0]
        self.assertEqual(task["taskId"], "task-a")
        self.assertEqual(task["runId"], "run-task-a")
        self.assertEqual(task["state"], "ACCEPTED")
        self.assertEqual(task["commit"], head_commit)
        self.assertIsNone(task["rescueBranch"])
        self.assertTrue(task["inSessionHead"])
        self.assertEqual(item["reviewWorktree"], str(review))
        self.assertEqual(item["review"]["path"], str(review))
        self.assertTrue(item["review"]["safe"])
        self.assertTrue(item["review"]["exists"])
        self.assertTrue(item["review"]["clean"])
        self.assertTrue(item["review"]["inSync"])
        self.assertTrue(item["review"]["branchMatches"])
        self.assertTrue(item["review"]["headMatches"])
        self.assertEqual(item["review"]["branch"], "sinan/iter-1")
        self.assertEqual(item["review"]["head"], head_commit)
        self.assertEqual(item["rescueBranches"], [])
        self.assertIsNone(item["recovery"])
        self.assertEqual(item["warnings"], [])
        self.assertEqual(item["gitErrors"], [])

        pr = item["pr"]
        self.assertTrue(pr["suggested"])
        self.assertFalse(pr["autoCreated"])
        self.assertIn("task-a", pr["title"])
        self.assertIn("sinan: accept task-a", pr["body"])
        self.assertIn("feature.txt", pr["body"])
        self.assertIn("not been pushed", pr["body"])
        self.assertEqual(pr["headBranch"], "sinan/iter-1")
        self.assertEqual(pr["baseBranch"], item["baseBranch"])
        self.assertEqual(
            [option["strategy"] for option in item["mergeOptions"]],
            ["merge-commit", "squash", "rebase-merge"],
        )

        self.assertEqual(
            [step["id"] for step in item["steps"]],
            [
                "review",
                "push",
                "pull-request",
                "merge",
                "verify-merged",
                "cleanup",
            ],
        )
        for step in item["steps"]:
            self.assertFalse(step["autoExecuted"])
        steps = {step["id"]: step for step in item["steps"]}
        self.assertIn("push -u origin sinan/iter-1", " ".join(steps["push"]["commands"]))
        self.assertTrue(steps["push"]["requiresConfirmation"])
        self.assertFalse(steps["review"]["requiresConfirmation"])
        self.assertTrue(any("merge-base --is-ancestor" in c for c in steps["verify-merged"]["commands"]))
        cleanup = item["cleanup"]
        self.assertTrue(cleanup["required"])
        self.assertTrue(cleanup["requiresConfirmation"])
        self.assertFalse(cleanup["autoExecuted"])
        self.assertTrue(any("worktree remove" in c for c in cleanup["commands"]))
        self.assertTrue(any("branch -d sinan/iter-1" in c for c in cleanup["commands"]))
        for command in _all_commands(item):
            for fragment in DANGEROUS_COMMAND_FRAGMENTS:
                self.assertNotIn(fragment, command)

        markdown = render_landing_markdown(report)
        self.assertIn("## Session `iter-1` - READY", markdown)
        self.assertIn("Suggested pull request (not created automatically)", markdown)
        self.assertIn("Post-merge cleanup (manual, requires confirmation)", markdown)
        self.assertIn("No command in this document was executed", markdown)

    # -- readiness: empty ------------------------------------------------
    def test_no_commit_sessions_are_empty(self):
        # ACCEPTED_NO_COMMIT: task DONE without changing any file.
        handle = self._prepare("task-empty", "iter-empty")
        self.assertFalse((Path(handle.working_copy) / "unchanged.txt").exists())
        summary = self.provider.finalize_task(
            task=self._task("task-empty", "iter-empty"),
            run_id="run-task-empty",
            phase="DONE",
            now_text="2026-12-22T09:01:00Z",
        )
        self.assertEqual(summary["state"], "ACCEPTED_NO_COMMIT")
        # ABANDONED: cancelled task leaves the session head unchanged.
        self._prepare("task-cancel", "iter-cancel")
        cancelled = self.provider.finalize_task(
            task=self._task("task-cancel", "iter-cancel"),
            run_id="run-task-cancel",
            phase="CANCELLED",
            now_text="2026-12-22T09:02:00Z",
        )
        self.assertEqual(cancelled["state"], "ABANDONED")

        report = read_landing_plan(self.store_path)
        items = {item["sessionId"]: item for item in report["sessions"]}
        self.assertEqual(set(items), {"iter-empty", "iter-cancel"})
        for item in items.values():
            self.assertEqual(item["readiness"], "empty")
            self.assertEqual(item["reasons"], ["no_commits_ahead"])
            self.assertFalse(item["requiresLanding"])
            self.assertEqual(item["commits"], [])
            self.assertEqual(item["commitsTotal"], 0)
            self.assertEqual(item["changedFiles"], [])
            self.assertIsNone(item["pr"])
            self.assertEqual(item["mergeOptions"], [])
            self.assertFalse(item["cleanup"]["required"])
            self.assertEqual(item["cleanup"]["commands"], [])
            self.assertEqual([step["id"] for step in item["steps"]], ["no-landing"])
            self.assertIn("nothing to push", item["steps"][0]["description"])
        self.assertEqual(
            items["iter-empty"]["tasks"][0]["state"], "ACCEPTED_NO_COMMIT"
        )
        self.assertEqual(items["iter-cancel"]["tasks"][0]["state"], "ABANDONED")
        self.assertIn(
            "No landing needed",
            render_landing_markdown(read_landing_plan(self.store_path, session_id="iter-empty")),
        )

    # -- readiness: blocked (active task) ---------------------------------
    def test_active_task_blocks_landing(self):
        self._prepare("task-active", "iter-active")
        item = read_landing_plan(self.store_path, session_id="iter-active")["sessions"][0]
        self.assertEqual(item["readiness"], "blocked")
        self.assertEqual(item["reasons"], ["active_task"])
        self.assertEqual(item["activeTaskId"], "task-active")
        self.assertEqual(item["activeRunId"], "run-task-active")
        self.assertEqual(item["tasks"][0]["state"], "PREPARED")
        self.assertIsNone(item["pr"])
        self.assertFalse(item["requiresLanding"])
        self.assertEqual(
            [step["id"] for step in item["steps"]], ["recovery-active-task"]
        )
        self.assertIn("Wait until it reaches DONE or CANCELLED", item["steps"][0]["description"])

    # -- readiness: already merged / base moved ----------------------------
    def test_already_merged_session_suggests_verify_and_cleanup_only(self):
        summary = self._accept()
        session = self.store.get_development_session("iter-1")
        review = Path(session["review_worktree"])
        _git(self.repo, "merge", "--ff-only", "sinan/iter-1")
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD"), summary["headCommit"])
        before = self._snapshot(review)

        item = read_landing_plan(self.store_path)["sessions"][0]
        self.assertEqual(item["readiness"], "ready")
        self.assertEqual(item["reasons"], ["commits_ahead", "already_merged"])
        self.assertTrue(item["alreadyMerged"])
        self.assertFalse(item["requiresLanding"])
        self.assertTrue(item["baseMoved"])
        self.assertEqual(item["baseCurrentCommit"], summary["headCommit"])
        self.assertEqual(item["commitsTotal"], 1)
        self.assertIsNone(item["pr"])
        self.assertEqual(item["mergeOptions"], [])
        self.assertEqual(
            [step["id"] for step in item["steps"]], ["verify-merged", "cleanup"]
        )
        self.assertTrue(any("already contained" in w for w in item["warnings"]))
        self.assertTrue(item["cleanup"]["required"])
        self.assertTrue(
            any("branch -d sinan/iter-1" in c for c in item["cleanup"]["commands"])
        )
        self.assertEqual(self._snapshot(review), before)

    def test_base_moved_after_session_start_is_reported(self):
        self._accept()
        session = self.store.get_development_session("iter-1")
        review = Path(session["review_worktree"])
        initial_base = _git(self.repo, "rev-parse", "HEAD")
        (self.repo / "other.txt").write_text("base advance\n", encoding="utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-m", "advance base")
        advanced = _git(self.repo, "rev-parse", "HEAD")
        before = self._snapshot(review)

        item = read_landing_plan(self.store_path)["sessions"][0]
        self.assertEqual(item["readiness"], "ready")
        self.assertEqual(item["reasons"], ["commits_ahead"])
        self.assertEqual(item["baseCommit"], initial_base)
        self.assertEqual(item["baseCurrentCommit"], advanced)
        self.assertTrue(item["baseMoved"])
        self.assertFalse(item["alreadyMerged"])
        self.assertTrue(any("has moved" in w for w in item["warnings"]))
        self.assertIsNotNone(item["pr"])
        self.assertEqual(
            item["pr"]["baseBranch"],
            _git(self.repo, "rev-parse", "--abbrev-ref", "HEAD"),
        )
        self.assertEqual(self._snapshot(review), before)

    # -- readiness: blocked (dirty review) --------------------------------
    def test_dirty_review_worktree_is_blocked_with_safe_recovery(self):
        self._accept()
        session = self.store.get_development_session("iter-1")
        review = Path(session["review_worktree"])
        (review / "README.md").write_text("dirty\n", encoding="utf-8")
        before = self._snapshot(review)

        item = read_landing_plan(self.store_path)["sessions"][0]
        self.assertEqual(item["readiness"], "blocked")
        self.assertIn("review_worktree_dirty", item["reasons"])
        self.assertTrue(item["requiresLanding"])
        self.assertFalse(item["review"]["clean"])
        self.assertFalse(item["review"]["inSync"])
        self.assertTrue(item["review"]["dirtyFiles"])
        self.assertIn("README.md", " ".join(item["review"]["dirtyFiles"]))
        self.assertIn("uncommitted changes", item["review"]["issue"])
        self.assertEqual(item["commitsTotal"], 1)
        self.assertIsNone(item["pr"])
        self.assertEqual(item["mergeOptions"], [])
        self.assertFalse(item["cleanup"]["required"])
        self.assertEqual(item["cleanup"]["commands"], [])
        self.assertEqual(
            [step["id"] for step in item["steps"]], ["recovery-review-dirty"]
        )
        step = item["steps"][0]
        self.assertTrue(step["requiresConfirmation"])
        joined = " ".join(step["commands"])
        self.assertIn("status --short", joined)
        self.assertIn(" > ", joined)  # patch backup export
        self.assertIn("stash push --include-untracked", joined)
        self.assertIn("Do not discard", step["description"])
        self.assertIsNotNone(item["recovery"])
        self.assertFalse(item["recovery"]["dirtyReview"]["clean"])
        self.assertTrue(item["recovery"]["dirtyReview"]["files"])
        for command in _all_commands(item):
            for fragment in DANGEROUS_COMMAND_FRAGMENTS:
                self.assertNotIn(fragment, command)
        markdown = render_landing_markdown(
            read_landing_plan(self.store_path, session_id="iter-1")
        )
        self.assertIn("## Session `iter-1` - BLOCKED", markdown)
        self.assertNotIn("reset --hard", markdown)
        self.assertNotIn("clean -fd", markdown)
        self.assertEqual(self._snapshot(review), before)

    # -- readiness: needs_sync --------------------------------------------
    def test_needs_sync_outputs_rescue_guidance_without_destructive_commands(self):
        handle = self._prepare("task-a", "iter-sync")
        Path(handle.working_copy, "feature.txt").write_text("one\n", encoding="utf-8")
        session = self.store.get_development_session("iter-sync")
        review = Path(session["review_worktree"])
        (review / "README.md").write_text("dirty\n", encoding="utf-8")
        summary = self.provider.finalize_task(
            task=self._task("task-a", "iter-sync"),
            run_id="run-task-a",
            phase="DONE",
            now_text="2026-12-22T09:01:00Z",
        )
        self.assertEqual(summary["state"], "NEEDS_SYNC")
        rescue_branch = summary["rescueBranch"]
        self.assertEqual(rescue_branch, "sinan-rescue/iter-sync/task-a")
        self.assertTrue(_git(self.repo, "show-ref", "--verify", f"refs/heads/{rescue_branch}"))
        self.assertEqual(self.store.get_development_session("iter-sync")["state"], "NEEDS_SYNC")
        before = self._snapshot(review)

        item = read_landing_plan(self.store_path, session_id="iter-sync")["sessions"][0]
        self.assertEqual(item["state"], "NEEDS_SYNC")
        self.assertEqual(item["readiness"], "needs_sync")
        self.assertIn("session_needs_sync", item["reasons"])
        self.assertIn("task_needs_sync", item["reasons"])
        self.assertIn("rescue_branch_present", item["reasons"])
        self.assertIn("review_worktree_dirty", item["reasons"])
        self.assertTrue(item["requiresLanding"])
        self.assertEqual(item["commitsTotal"], 0)
        self.assertEqual(len(item["rescueBranches"]), 1)
        rescue = item["rescueBranches"][0]
        self.assertEqual(rescue["branch"], rescue_branch)
        self.assertEqual(rescue["taskId"], "task-a")
        self.assertEqual(rescue["taskState"], "NEEDS_SYNC")
        self.assertEqual(rescue["commit"], summary["commit"])
        self.assertEqual(rescue["subject"], "sinan: accept task-a")
        self.assertIs(rescue["inSessionBranch"], False)
        task = item["tasks"][0]
        self.assertEqual(task["state"], "NEEDS_SYNC")
        self.assertEqual(task["rescueBranch"], rescue_branch)
        self.assertEqual(task["commit"], summary["commit"])
        self.assertIs(task["inSessionHead"], False)
        self.assertIsNone(item["pr"])
        self.assertEqual(item["mergeOptions"], [])
        self.assertFalse(item["cleanup"]["required"])
        self.assertEqual(item["cleanup"]["commands"], [])
        self.assertEqual(
            [step["id"] for step in item["steps"]],
            [
                "needs-sync-inspect",
                "needs-sync-backup",
                "needs-sync-reconcile",
                "needs-sync-verify",
            ],
        )
        steps = {step["id"]: step for step in item["steps"]}
        self.assertTrue(
            any(f"merge {rescue_branch}" in command for command in steps["needs-sync-reconcile"]["commands"])
        )
        self.assertTrue(
            any(f"show --stat {rescue_branch}" in command for command in steps["needs-sync-inspect"]["commands"])
        )
        self.assertTrue(
            any("stash push --include-untracked" in command for command in steps["needs-sync-backup"]["commands"])
        )
        self.assertTrue(
            any(
                f"merge-base --is-ancestor {summary['commit']} HEAD" in command
                for command in steps["needs-sync-verify"]["commands"]
            )
        )
        self.assertTrue(steps["needs-sync-backup"]["requiresConfirmation"])
        self.assertIn("NEEDS_SYNC", steps["needs-sync-verify"]["description"])
        self.assertIn("does not clear NEEDS_SYNC", steps["needs-sync-verify"]["description"])
        self.assertIsNotNone(item["recovery"])
        self.assertEqual(item["recovery"]["rescueBranches"], [rescue_branch])
        self.assertTrue(item["recovery"]["dirtyReview"]["files"])
        self.assertTrue(any("Do not discard" in note for note in item["recovery"]["doNotRun"]))
        for command in _all_commands(item):
            for fragment in DANGEROUS_COMMAND_FRAGMENTS:
                self.assertNotIn(fragment, command)

        markdown = render_landing_markdown(
            read_landing_plan(self.store_path, session_id="iter-sync")
        )
        self.assertIn("## Session `iter-sync` - NEEDS_SYNC", markdown)
        self.assertIn(rescue_branch, markdown)
        self.assertIn("Recovery notes", markdown)
        self.assertIn("Back up any uncommitted review changes", markdown)
        self.assertNotIn("reset --hard", markdown)
        self.assertNotIn("clean -fd", markdown)
        self.assertEqual(self._snapshot(review), before)

    def test_needs_sync_falls_back_to_custom_branch_or_recorded_task_commit(self):
        # A rescue-like branch under a non-standard name is detected via
        # `for-each-ref --points-at <task commit>`.
        handle = self._prepare("task-a", "iter-custom")
        work = Path(handle.working_copy)
        (work / "custom.txt").write_text("one\n", encoding="utf-8")
        _git(work, "add", "-A")
        _git(work, "commit", "-m", "sinan: accept task-a")
        custom_commit = _git(work, "rev-parse", "HEAD")
        custom_branch = "rescue/iter-custom/task-a"
        _git(self.repo, "branch", custom_branch, custom_commit)
        self._mark_needs_sync("iter-custom", "run-task-a", custom_commit)

        # No branch preserves the accepted commit: recovery falls back to the
        # commit recorded on the NEEDS_SYNC task session.
        handle = self._prepare("task-b", "iter-nobranch")
        work = Path(handle.working_copy)
        (work / "nobranch.txt").write_text("two\n", encoding="utf-8")
        _git(work, "add", "-A")
        _git(work, "commit", "-m", "sinan: accept task-b")
        recorded_commit = _git(work, "rev-parse", "HEAD")
        self._mark_needs_sync("iter-nobranch", "run-task-b", recorded_commit)

        report = read_landing_plan(self.store_path)
        items = {item["sessionId"]: item for item in report["sessions"]}

        custom = items["iter-custom"]
        self.assertEqual(custom["readiness"], "needs_sync")
        self.assertEqual(len(custom["rescueBranches"]), 1)
        rescue = custom["rescueBranches"][0]
        self.assertEqual(rescue["branch"], custom_branch)
        self.assertEqual(rescue["taskId"], "task-a")
        self.assertEqual(rescue["commit"], custom_commit)
        self.assertEqual(rescue["subject"], "sinan: accept task-a")
        self.assertEqual(custom["tasks"][0]["rescueBranch"], custom_branch)
        self.assertIs(custom["tasks"][0]["inSessionHead"], False)
        self.assertTrue(custom["requiresLanding"])
        custom_steps = {step["id"]: step for step in custom["steps"]}
        self.assertTrue(
            any(
                f"merge {custom_branch}" in command
                for command in custom_steps["needs-sync-reconcile"]["commands"]
            )
        )

        nobranch = items["iter-nobranch"]
        self.assertEqual(nobranch["readiness"], "needs_sync")
        self.assertEqual(nobranch["rescueBranches"], [])
        self.assertIsNone(nobranch["tasks"][0]["rescueBranch"])
        self.assertEqual(nobranch["tasks"][0]["commit"], recorded_commit)
        self.assertIs(nobranch["tasks"][0]["inSessionHead"], False)
        self.assertTrue(nobranch["requiresLanding"])
        self.assertIn("task_needs_sync", nobranch["reasons"])
        no_branch_steps = {step["id"]: step for step in nobranch["steps"]}
        self.assertTrue(
            any(
                f"show --stat {recorded_commit}" in command
                for command in no_branch_steps["needs-sync-inspect"]["commands"]
            )
        )
        self.assertTrue(
            any(
                f"cherry-pick {recorded_commit}" in command
                for command in no_branch_steps["needs-sync-reconcile"]["commands"]
            )
        )
        self.assertTrue(
            any(
                f"merge-base --is-ancestor {recorded_commit} HEAD" in command
                for command in no_branch_steps["needs-sync-verify"]["commands"]
            )
        )
        self.assertIn(
            "No rescue branch was found",
            no_branch_steps["needs-sync-reconcile"]["description"],
        )
        for item in (custom, nobranch):
            for command in _all_commands(item):
                for fragment in DANGEROUS_COMMAND_FRAGMENTS:
                    self.assertNotIn(fragment, command)

    # -- unsafe / missing review worktrees --------------------------------
    def test_unsafe_or_missing_review_worktree_is_blocked(self):
        self._accept()
        session = self.store.get_development_session("iter-1")
        real_review = Path(session["review_worktree"])

        # Review path overlapping the project repository: never inspected/used.
        session["review_worktree"] = str(self.repo)
        self.store.save_development_session(session, now="2026-12-22T09:02:00Z")
        before = self._snapshot(real_review, include_store=False)
        item = read_landing_plan(self.store_path)["sessions"][0]
        self.assertEqual(item["readiness"], "blocked")
        self.assertIn("review_worktree_unsafe", item["reasons"])
        self.assertFalse(item["review"]["safe"])
        self.assertFalse(item["review"]["exists"])
        self.assertIsNone(item["pr"])
        self.assertEqual(item["steps"][0]["id"], "recovery-review-unsafe")
        for command in _all_commands(item):
            self.assertNotIn(f" -C {self.repo} status", command)
            self.assertNotIn("worktree remove", command)
        self.assertEqual(self._snapshot(real_review, include_store=False), before)

        # Symlinked review path is refused rather than followed.
        link = self.root / "review-link"
        os.symlink(real_review, link)
        session["review_worktree"] = str(link)
        self.store.save_development_session(session, now="2026-12-22T09:03:00Z")
        before = self._snapshot(real_review, include_store=False)
        item = read_landing_plan(self.store_path)["sessions"][0]
        self.assertEqual(item["readiness"], "blocked")
        self.assertIn("review_worktree_unsafe", item["reasons"])
        for command in _all_commands(item):
            self.assertNotIn(str(link), command)
        self.assertEqual(self._snapshot(real_review, include_store=False), before)

        # Missing review worktree: blocked, with a manual restore suggestion.
        missing = self.root / "missing-review"
        session["review_worktree"] = str(missing)
        self.store.save_development_session(session, now="2026-12-22T09:04:00Z")
        before = self._snapshot(real_review)
        item = read_landing_plan(self.store_path)["sessions"][0]
        self.assertEqual(item["readiness"], "blocked")
        self.assertIn("review_worktree_missing", item["reasons"])
        self.assertTrue(item["review"]["safe"])
        self.assertFalse(item["review"]["exists"])
        self.assertEqual(item["steps"][0]["id"], "recovery-review-missing")
        joined = " ".join(item["steps"][0]["commands"])
        self.assertIn("worktree list", joined)
        self.assertIn("worktree add", joined)
        self.assertTrue(item["steps"][0]["requiresConfirmation"])
        self.assertNotIn("--force", joined)
        self.assertEqual(self._snapshot(real_review), before)

    # -- CLI: JSON, read-only guarantee -----------------------------------
    def test_cli_json_is_read_only_and_reports_session(self):
        head_commit = self._accept()["headCommit"]
        session = self.store.get_development_session("iter-1")
        before = self._snapshot(Path(session["review_worktree"]))

        code, stdout, stderr = self._run_cli(
            ["--store", str(self.store_path), "--json"]
        )
        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        payload = json.loads(stdout)
        self.assertEqual(payload["kind"], PLAN_KIND)
        self.assertTrue(payload["readOnly"])
        self.assertFalse(payload["autoExecuted"])
        self.assertEqual(payload["schemaVersion"], "1")
        self.assertEqual([s["sessionId"] for s in payload["sessions"]], ["iter-1"])
        self.assertEqual(payload["sessions"][0]["headCommit"], head_commit)
        self.assertEqual(payload["sessions"][0]["readiness"], "ready")

        code, stdout, _ = self._run_cli(
            ["--store", str(self.store_path), "--session", "iter-1", "--json"]
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            [s["sessionId"] for s in json.loads(stdout)["sessions"]], ["iter-1"]
        )

        # Human output is the same Markdown plan.
        code, stdout, _ = self._run_cli(
            ["--store", str(self.store_path), "--session", "iter-1"]
        )
        self.assertEqual(code, 0)
        self.assertIn("# Sinan landing plan", stdout)
        self.assertIn("## Session `iter-1` - READY", stdout)
        self.assertEqual(self._snapshot(Path(session["review_worktree"])), before)

    def test_error_inputs_return_nonzero(self):
        code, stdout, _ = self._run_cli(
            ["--store", str(self.root / "missing.sqlite3")]
        )
        self.assertNotEqual(code, 0)
        self.assertIn("error:", stdout)
        self.assertIn("does not exist", stdout)

        self._accept()
        code, stdout, _ = self._run_cli(
            ["--store", str(self.store_path), "--session", "missing"]
        )
        self.assertNotEqual(code, 0)
        self.assertIn("development session not found: missing", stdout)

        empty_db = self.root / "empty.sqlite3"
        sqlite3.connect(empty_db).close()
        code, stdout, _ = self._run_cli(["--store", str(empty_db)])
        self.assertEqual(code, 0)
        self.assertIn("No development sessions recorded.", stdout)
        code, stdout, _ = self._run_cli(
            ["--store", str(empty_db), "--session", "iter-1"]
        )
        self.assertNotEqual(code, 0)
        self.assertIn("not found", stdout)

        code, stdout, _ = self._run_cli(
            ["--store", str(self.store_path), "--overwrite"]
        )
        self.assertNotEqual(code, 0)
        self.assertIn("--overwrite requires --write-dir", stdout)

    # -- --write-dir -------------------------------------------------------
    def test_write_dir_writes_plans_and_keeps_git_state_unchanged(self):
        self._accept()
        session = self.store.get_development_session("iter-1")
        review = Path(session["review_worktree"])
        before = self._snapshot(review)
        out = self.root / "plans"

        code, stdout, _ = self._run_cli(
            ["--store", str(self.store_path), "--write-dir", str(out)]
        )
        self.assertEqual(code, 0)
        self.assertIn("Wrote landing plan:", stdout)
        markdown_path = out / "landing-plan.md"
        json_path = out / "landing.json"
        self.assertTrue(markdown_path.is_file())
        self.assertTrue(json_path.is_file())
        self.assertIn("## Session `iter-1` - READY", markdown_path.read_text(encoding="utf-8"))
        payload = json.loads(json_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["kind"], PLAN_KIND)
        self.assertEqual(payload["sessionsTotal"], 1)
        self.assertEqual(payload["sessions"][0]["sessionId"], "iter-1")
        self.assertEqual(payload["sessions"][0]["readiness"], "ready")
        self.assertEqual(self._snapshot(review), before)

        # Re-running with identical content is allowed and leaves files untouched.
        markdown_mtime = markdown_path.stat().st_mtime_ns
        code, stdout, _ = self._run_cli(
            ["--store", str(self.store_path), "--write-dir", str(out)]
        )
        self.assertEqual(code, 0)
        self.assertIn("Unchanged landing plan:", stdout)
        self.assertEqual(markdown_path.stat().st_mtime_ns, markdown_mtime)
        self.assertEqual(self._snapshot(review), before)

        # Existing different content is refused unless --overwrite is explicit.
        json_path.write_text('{"stale": true}\n', encoding="utf-8")
        code, stdout, _ = self._run_cli(
            ["--store", str(self.store_path), "--write-dir", str(out)]
        )
        self.assertNotEqual(code, 0)
        self.assertIn("refusing to overwrite", stdout)
        self.assertEqual(json_path.read_text(encoding="utf-8"), '{"stale": true}\n')
        self.assertEqual(markdown_path.stat().st_mtime_ns, markdown_mtime)

        code, stdout, _ = self._run_cli(
            [
                "--store",
                str(self.store_path),
                "--write-dir",
                str(out),
                "--overwrite",
            ]
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(json_path.read_text(encoding="utf-8"))["sessions"][0][
                "sessionId"
            ],
            "iter-1",
        )
        self.assertEqual(self._snapshot(review), before)

    def test_write_dir_multiple_sessions_use_session_subdirectories(self):
        self._accept("task-a", "iter-a", filename="a.txt")
        self._accept("task-b", "iter-b", filename="b.txt")
        out = self.root / "plans"
        code, stdout, _ = self._run_cli(
            ["--store", str(self.store_path), "--write-dir", str(out)]
        )
        self.assertEqual(code, 0)
        self.assertFalse((out / "landing-plan.md").exists())
        for session_id in ("iter-a", "iter-b"):
            session_dir = out / session_id
            self.assertTrue((session_dir / "landing-plan.md").is_file())
            payload = json.loads((session_dir / "landing.json").read_text(encoding="utf-8"))
            self.assertEqual(payload["sessionsTotal"], 1)
            self.assertEqual(payload["sessions"][0]["sessionId"], session_id)
            self.assertIn(f"## Session `{session_id}` - READY", (session_dir / "landing-plan.md").read_text(encoding="utf-8"))

        # Single-session selection writes the flat layout.
        flat = self.root / "flat-plans"
        code, _, _ = self._run_cli(
            [
                "--store",
                str(self.store_path),
                "--session",
                "iter-b",
                "--write-dir",
                str(flat),
            ]
        )
        self.assertEqual(code, 0)
        payload = json.loads((flat / "landing.json").read_text(encoding="utf-8"))
        self.assertEqual([s["sessionId"] for s in payload["sessions"]], ["iter-b"])

    def test_write_dir_rejects_unsafe_paths_and_symlinks(self):
        self._accept()
        session = self.store.get_development_session("iter-1")
        review = Path(session["review_worktree"])
        task_worktree = Path(self.store.get_task_session("run-task-a")["task_worktree"])
        before = self._snapshot(review)

        for directory, fragment in (
            (self.repo, "must not overlap"),
            (self.repo / "plans", "must not overlap"),
            (review, "must not overlap"),
            (task_worktree, "must not overlap"),
            (self.root / "worktrees", "must not overlap"),
            (self.root, "must not overlap"),  # parent of the repository
            (Path("/"), "filesystem root"),
        ):
            code, stdout, _ = self._run_cli(
                ["--store", str(self.store_path), "--write-dir", str(directory)]
            )
            self.assertNotEqual(code, 0, directory)
            self.assertIn("error:", stdout)
            self.assertIn(fragment, stdout)
        self.assertFalse((self.repo / "plans").exists())

        # Existing file where a directory is expected.
        blocking_file = self.root / "not-a-dir"
        blocking_file.write_text("x\n", encoding="utf-8")
        code, stdout, _ = self._run_cli(
            ["--store", str(self.store_path), "--write-dir", str(blocking_file)]
        )
        self.assertNotEqual(code, 0)
        self.assertIn("not a directory", stdout)

        # Symlinked write directory and symlinked target are refused.
        real = self.root / "real-plans"
        real.mkdir()
        link = self.root / "linked-plans"
        os.symlink(real, link)
        code, stdout, _ = self._run_cli(
            ["--store", str(self.store_path), "--write-dir", str(link)]
        )
        self.assertNotEqual(code, 0)
        self.assertIn("symlink", stdout)

        target_out = self.root / "target-plans"
        target_out.mkdir()
        victim = self.root / "victim.txt"
        victim.write_text("keep\n", encoding="utf-8")
        os.symlink(victim, target_out / "landing.json")
        code, stdout, _ = self._run_cli(
            ["--store", str(self.store_path), "--write-dir", str(target_out)]
        )
        self.assertNotEqual(code, 0)
        self.assertIn("symlink", stdout)
        self.assertEqual(victim.read_text(encoding="utf-8"), "keep\n")
        self.assertFalse((target_out / "landing-plan.md").exists())

        # Empty write directory value is refused.
        code, stdout, _ = self._run_cli(
            ["--store", str(self.store_path), "--write-dir", ""]
        )
        self.assertNotEqual(code, 0)
        self.assertIn("must not be empty", stdout)
        self.assertEqual(self._snapshot(review), before)

    # -- session_status hint helper ---------------------------------------
    def test_landing_cli_hint_points_at_store_and_session(self):
        self._accept()
        hint = landing_cli_hint(self.store_path, "iter-1")
        self.assertIn("node.workspace.landing", hint)
        self.assertIn(str(self.store_path.resolve()), hint)
        self.assertIn("--session iter-1", hint)


if __name__ == "__main__":
    unittest.main()
