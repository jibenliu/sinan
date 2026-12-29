"""Provider planning, Git worktree sessions and cross-task iteration."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from node.adapters.sync import CoordinatorHttpClient
from node.core.application.verifier import AssertionSpec
from node.core.ports.harness import HarnessGuardProfile, HarnessResult
from node.runner import NodeRunner, _resolve_runner_options, build_parser
from node.storage.sqlite.store import LocalNodeStore
from node.workspace import LocalWorkspaceManager
from node.workspace.development import DevelopmentWorkspaceProvider
from node.workspace.git_worktree import GitWorktreeProvider, SessionError
from node.workspace.planner import (
    GitFacts,
    WorkspacePlanningError,
    git_facts,
    plan_execution,
    task_delivery_type,
    workspace_capability,
)
from node.workspace.session_status import (
    SessionStatusError,
    main as session_status_main,
    read_sessions,
)
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import (
    create_task,
    goal_with_acceptance_refs,
    make_service,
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


def make_git_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.invalid")
    (repo / "protected.txt").write_text("keep\n", encoding="utf-8")
    (repo / "README.md").write_text("# Project\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "initial")
    return repo


def code_goal(*allow_paths: str, acceptance_refs: tuple[str, ...] = ("AC01",)):
    goal = goal_with_acceptance_refs(*acceptance_refs)
    template = goal["allow"][0]
    goal["instructionRef"] = "Implement the requested change."
    goal["allow"] = [
        {
            **template,
            "clauseId": f"C-ALLOW-{index}",
            "objectRef": f"path:{path}",
            "conditions": ["only inside the isolated workspace"],
        }
        for index, path in enumerate(allow_paths, 1)
    ]
    goal["deny"] = []
    return goal


class PlanningTests(unittest.TestCase):
    def test_cli_workspace_flags(self):
        args = build_parser().parse_args(
            [
                "--source",
                "repo",
                "--assertion-pack",
                "pack.json",
                "--harness",
                "codex",
                "--workspace-mode",
                "git_worktree",
                "--worktree-root",
                "../worktrees",
                "--base-ref",
                "main",
            ]
        )
        options = _resolve_runner_options(args, None)
        self.assertEqual(options["workspace_mode"], "git_worktree")
        self.assertEqual(options["worktree_root"], "../worktrees")
        self.assertEqual(options["base_ref"], "main")
        default = build_parser().parse_args(
            [
                "--source",
                "repo",
                "--assertion-pack",
                "pack.json",
                "--harness",
                "codex",
            ]
        )
        self.assertIsNone(default.workspace_mode)
        self.assertIsNone(default.worktree_root)
        self.assertIsNone(default.base_ref)
        resolved = _resolve_runner_options(default, None)
        self.assertEqual(resolved["workspace_mode"], "auto")
        self.assertIsNone(resolved["worktree_root"])
        self.assertEqual(resolved["base_ref"], "HEAD")
        self.assertEqual(resolved["project_id"], "P9")
        self.assertEqual(resolved["output_dir"], ".artifacts/output")

    def test_analysis_and_code_plans(self):
        facts = GitFacts(True, True, "/tmp/project", False)
        analysis = plan_execution(
            {"deliveryType": "analysis"},
            facts=facts,
            node_mode="auto",
        )
        self.assertEqual(analysis.mode, "isolated_copy")
        self.assertIsNone(analysis.session_id)
        code = plan_execution({"deliveryType": "code"}, facts=facts, node_mode="auto")
        self.assertEqual(code.mode, "git_worktree")
        self.assertTrue(code.session_id.startswith("sess-"))
        self.assertEqual(code.branch, f"sinan/{code.session_id}")
        joined = plan_execution(
            {"deliveryType": "code", "developmentSession": "iter-1"},
            facts=facts,
            node_mode="auto",
        )
        self.assertEqual(joined.session_id, "iter-1")
        self.assertEqual(joined.branch, "sinan/iter-1")
        copy = plan_execution(
            {"deliveryType": "code", "workspaceMode": "isolated_copy"},
            facts=facts,
            node_mode="auto",
        )
        self.assertEqual(copy.mode, "isolated_copy")

    def test_analysis_profile_goal_is_detected_without_explicit_delivery(self):
        goal = {
            "allow": [
                {
                    "objectRef": "path:docs/analysis.md",
                    "sourceRef": "requirement#analysis-doc-profile",
                }
            ]
        }
        self.assertEqual(task_delivery_type({"goal": goal}), "analysis")
        self.assertEqual(task_delivery_type({"goal": goal, "deliveryType": "code"}), "code")

    def test_policy_restrictions_and_errors(self):
        git = GitFacts(True, True, "/tmp/project", False)
        non_git = GitFacts(True, False, None, False)
        with self.assertRaises(WorkspacePlanningError):
            plan_execution(
                {"deliveryType": "code", "workspaceMode": "git_worktree"},
                facts=non_git,
                node_mode="auto",
            )
        with self.assertRaises(WorkspacePlanningError):
            plan_execution(
                {"deliveryType": "code", "workspaceMode": "git_worktree"},
                facts=git,
                node_mode="isolated_copy",
            )
        with self.assertRaises(WorkspacePlanningError):
            plan_execution(
                {"deliveryType": "analysis", "workspaceMode": "git_worktree"},
                facts=git,
            )
        with self.assertRaises(WorkspacePlanningError):
            plan_execution(
                {"deliveryType": "code", "workspaceMode": "direct"},
                facts=git,
            )
        with self.assertRaises(WorkspacePlanningError):
            plan_execution(
                {"deliveryType": "analysis", "developmentSession": "iter-1"},
                facts=git,
            )
        with self.assertRaises(WorkspacePlanningError):
            plan_execution(
                {"deliveryType": "code", "developmentSession": "iter-1"},
                facts=non_git,
            )
        fallback = plan_execution({"deliveryType": "code"}, facts=non_git)
        self.assertEqual(fallback.mode, "isolated_copy")
        v1 = plan_execution(
            {"deliveryType": "code", "acceptanceMode": "ACCEPTANCE_V1"},
            facts=git,
            node_mode="auto",
        )
        self.assertEqual(v1.mode, "isolated_copy")
        with self.assertRaises(WorkspacePlanningError):
            plan_execution(
                {
                    "deliveryType": "code",
                    "acceptanceMode": "ACCEPTANCE_V1",
                    "workspaceMode": "git_worktree",
                },
                facts=git,
                node_mode="auto",
            )

    def test_project_policy_allowed_modes(self):
        git = GitFacts(True, True, "/tmp/project", False)
        copy_only = plan_execution(
            {"deliveryType": "code"},
            facts=git,
            node_mode="auto",
            allowed_modes=("isolated_copy",),
        )
        self.assertEqual(copy_only.mode, "isolated_copy")
        self.assertIn("policy", copy_only.reason)
        with self.assertRaises(WorkspacePlanningError):
            plan_execution(
                {"deliveryType": "code", "workspaceMode": "git_worktree"},
                facts=git,
                node_mode="auto",
                allowed_modes=("isolated_copy",),
            )
        with self.assertRaises(WorkspacePlanningError):
            plan_execution(
                {"deliveryType": "code", "developmentSession": "iter-1"},
                facts=git,
                node_mode="auto",
                allowed_modes=("isolated_copy",),
            )
        worktree_only = plan_execution(
            {"deliveryType": "code"},
            facts=git,
            node_mode="auto",
            allowed_modes=("git_worktree",),
        )
        self.assertEqual(worktree_only.mode, "git_worktree")
        with self.assertRaises(WorkspacePlanningError):
            plan_execution(
                {"deliveryType": "analysis"},
                facts=git,
                node_mode="auto",
                allowed_modes=("git_worktree",),
            )
        with self.assertRaises(WorkspacePlanningError):
            plan_execution(
                {"deliveryType": "code", "workspaceMode": "isolated_copy"},
                facts=git,
                node_mode="auto",
                allowed_modes=("git_worktree",),
            )
        with self.assertRaises(WorkspacePlanningError):
            plan_execution(
                {"deliveryType": "code"},
                facts=git,
                node_mode="git_worktree",
                allowed_modes=("isolated_copy",),
            )

    def test_workspace_capability_advertises_effective_policy(self):
        git = GitFacts(True, True, "/tmp/project", True)
        non_git = GitFacts(True, False, None, False)
        full = workspace_capability(
            facts=git,
            node_mode="auto",
            allowed_modes=("isolated_copy", "git_worktree"),
            project_profile={"projectId": "P9"},
        )
        self.assertEqual(full["providers"], ["isolated_copy", "git_worktree"])
        self.assertTrue(full["gitRoot"])
        self.assertTrue(full["gitDirty"])
        self.assertTrue(full["supportsDevelopmentSessions"])
        self.assertEqual(full["projectProfile"], {"projectId": "P9"})
        copy_node = workspace_capability(
            facts=git,
            node_mode="isolated_copy",
            allowed_modes=("isolated_copy", "git_worktree"),
        )
        self.assertEqual(copy_node["allowedModes"], ["isolated_copy"])
        self.assertEqual(copy_node["providers"], ["isolated_copy"])
        self.assertFalse(copy_node["supportsDevelopmentSessions"])
        plain = workspace_capability(
            facts=non_git,
            node_mode="auto",
            allowed_modes=("isolated_copy", "git_worktree"),
        )
        self.assertEqual(plain["providers"], ["isolated_copy"])
        self.assertFalse(plain["gitRoot"])
        self.assertFalse(plain["supportsDevelopmentSessions"])
        worktree_only = workspace_capability(
            facts=git,
            node_mode="auto",
            allowed_modes=("git_worktree",),
        )
        self.assertEqual(worktree_only["providers"], ["git_worktree"])
        self.assertEqual(worktree_only["allowedModes"], ["git_worktree"])

    def test_plan_warnings_explain_dirty_main_worktree_and_subdirectory(self):
        dirty = GitFacts(True, True, "/tmp/project", True)
        plan = plan_execution({"deliveryType": "code"}, facts=dirty, node_mode="auto")
        self.assertEqual(plan.mode, "git_worktree")
        self.assertTrue(any("uncommitted" in item for item in plan.warnings))
        subdirectory = GitFacts(True, False, "/tmp/project", False)
        fallback = plan_execution(
            {"deliveryType": "code"}, facts=subdirectory, node_mode="auto"
        )
        self.assertEqual(fallback.mode, "isolated_copy")
        self.assertTrue(any("subdirectory" in item for item in fallback.warnings))
        analysis = plan_execution(
            {"deliveryType": "analysis"}, facts=subdirectory, node_mode="auto"
        )
        self.assertEqual(analysis.warnings, ())


class GitWorktreeProviderTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = make_git_repo(self.root)
        self.store = LocalNodeStore(":memory:")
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

    def _task(self, task_id="task-1", session="iter-1"):
        return {"taskId": task_id, "projectId": "P9", "deliveryType": "code", "developmentSession": session}

    def test_session_prepare_and_advance(self):
        handle = self.provider.prepare_task(
            task=self._task(),
            task_id="task-1",
            run_id="run-1",
            session_id="iter-1",
            branch="sinan/iter-1",
            base_ref="HEAD",
            now_text="2026-12-22T09:00:00Z",
        )
        session = self.store.get_development_session("iter-1")
        self.assertIsNotNone(session)
        self.assertEqual(session["state"], "ACTIVE")
        self.assertEqual(session["active_run_id"], "run-1")
        self.assertTrue(Path(session["review_worktree"]).is_dir())
        self.assertEqual(Path(handle.working_copy).name, "work")
        self.assertTrue((Path(handle.source_path) / "README.md").is_file())
        # baseline excludes .git and is W0
        snapshot = self.manager.snapshot(handle)
        self.assertEqual(snapshot["workspaceRev"], "W0")
        self.assertNotIn(".git", {entry["path"] for entry in snapshot["files"]})
        (Path(handle.working_copy) / "feature.txt").write_text("one\n", encoding="utf-8")
        summary = self.provider.finalize_task(
            task=self._task(),
            run_id="run-1",
            phase="DONE",
            now_text="2026-12-22T09:01:00Z",
        )
        self.assertEqual(summary["state"], "ACCEPTED")
        self.assertIsNotNone(summary["commit"])
        review = Path(session["review_worktree"])
        self.assertTrue((review / "feature.txt").is_file())
        self.assertEqual(self.store.get_development_session("iter-1")["active_run_id"], None)
        task_session = self.store.get_task_session("run-1")
        self.assertEqual(task_session["state"], "ACCEPTED")

    def test_continue_session_and_abandon_cancelled_task(self):
        handle_a = self.provider.prepare_task(
            task=self._task("task-a"),
            task_id="task-a",
            run_id="run-a",
            session_id="iter-1",
            branch="sinan/iter-1",
            base_ref="HEAD",
            now_text="2026-12-22T09:00:00Z",
        )
        Path(handle_a.working_copy, "a.txt").write_text("a\n", encoding="utf-8")
        self.provider.finalize_task(
            task=self._task("task-a"),
            run_id="run-a",
            phase="DONE",
            now_text="2026-12-22T09:01:00Z",
        )
        # Rejected task must not advance the session.
        handle_b = self.provider.prepare_task(
            task=self._task("task-b"),
            task_id="task-b",
            run_id="run-b",
            session_id="iter-1",
            branch="sinan/iter-1",
            base_ref="HEAD",
            now_text="2026-12-22T09:02:00Z",
        )
        self.assertTrue((Path(handle_b.working_copy) / "a.txt").is_file())
        Path(handle_b.working_copy, "b.txt").write_text("b\n", encoding="utf-8")
        abandoned = self.provider.finalize_task(
            task=self._task("task-b"),
            run_id="run-b",
            phase="CANCELLED",
            now_text="2026-12-22T09:03:00Z",
        )
        self.assertEqual(abandoned["state"], "ABANDONED")
        session = self.store.get_development_session("iter-1")
        self.assertEqual(session["active_run_id"], None)
        review = Path(session["review_worktree"])
        self.assertFalse((review / "b.txt").exists())
        # Next task starts from accepted state only.
        handle_c = self.provider.prepare_task(
            task=self._task("task-c"),
            task_id="task-c",
            run_id="run-c",
            session_id="iter-1",
            branch="sinan/iter-1",
            base_ref="HEAD",
            now_text="2026-12-22T09:04:00Z",
        )
        self.assertTrue((Path(handle_c.working_copy) / "a.txt").is_file())
        self.assertFalse((Path(handle_c.working_copy) / "b.txt").exists())

    def test_version_requires_local_history_and_unchanged_review_branch(self):
        def prepare(name, version):
            return self.provider.prepare_task(
                task={**self._task(name), "expectedSessionVersion": version},
                task_id=name, run_id="run-" + name, session_id="iter-1",
                branch="sinan/iter-1", base_ref="HEAD", now_text="2026-12-22T09:02:00Z",
            )

        initial = _git(self.repo, "rev-parse", "HEAD")
        selection = {"baseCommit": initial, "headCommit": initial, "latestTaskId": "task-1"}
        with self.assertRaisesRegex(SessionError, "missing locally"):
            prepare("task-2", selection)
        self.assertIsNone(self.store.get_development_session("iter-1"))
        self.provider.prepare_task(
            task=self._task(), task_id="task-1", run_id="run-1",
            session_id="iter-1", branch="sinan/iter-1", base_ref="HEAD",
            now_text="2026-12-22T09:00:00Z",
        )
        self.provider.finalize_task(
            task=self._task(), run_id="run-1", phase="DONE", now_text="2026-12-22T09:01:00Z",
        )
        for key in selection:
            with self.subTest(key=key), self.assertRaisesRegex(SessionError, "version changed"):
                prepare("task-2", {**selection, key: "f" * 40})
        prepare("task-2", selection)
        self.provider.finalize_task(
            task=self._task("task-2"), run_id="run-task-2", phase="DONE", now_text="2026-12-22T09:03:00Z",
        )
        # A newer no-op task changes the choice even if Git itself did not advance.
        with self.assertRaisesRegex(SessionError, "version changed"):
            prepare("task-3", selection)
        session = self.store.get_development_session("iter-1")
        _git(Path(session["review_worktree"]), "commit", "--allow-empty", "-m", "manual")
        with self.assertRaisesRegex(SessionError, "out of sync"):
            prepare("task-3", {**selection, "latestTaskId": "task-2"})
        self.assertIsNone(self.store.get_task_session("run-task-3"))

    def test_dirty_review_worktree_blocks_next_task(self):
        handle = self.provider.prepare_task(
            task=self._task(),
            task_id="task-1",
            run_id="run-1",
            session_id="iter-1",
            branch="sinan/iter-1",
            base_ref="HEAD",
            now_text="2026-12-22T09:00:00Z",
        )
        Path(handle.working_copy, "feature.txt").write_text("one\n", encoding="utf-8")
        self.provider.finalize_task(
            task=self._task(),
            run_id="run-1",
            phase="DONE",
            now_text="2026-12-22T09:01:00Z",
        )
        session = self.store.get_development_session("iter-1")
        (Path(session["review_worktree"]) / "README.md").write_text("dirty\n", encoding="utf-8")
        with self.assertRaises(SessionError):
            self.provider.prepare_task(
                task=self._task("task-2"),
                task_id="task-2",
                run_id="run-2",
                session_id="iter-1",
                branch="sinan/iter-1",
                base_ref="HEAD",
                now_text="2026-12-22T09:02:00Z",
            )

    def test_dirty_review_on_done_creates_rescue_branch_and_needs_sync(self):
        handle = self.provider.prepare_task(
            task=self._task(),
            task_id="task-1",
            run_id="run-1",
            session_id="iter-1",
            branch="sinan/iter-1",
            base_ref="HEAD",
            now_text="2026-12-22T09:00:00Z",
        )
        session = self.store.get_development_session("iter-1")
        review = Path(session["review_worktree"])
        (review / "README.md").write_text("uncommitted reviewer edit\n", encoding="utf-8")
        Path(handle.working_copy, "feature.txt").write_text("one\n", encoding="utf-8")
        summary = self.provider.finalize_task(
            task=self._task(),
            run_id="run-1",
            phase="DONE",
            now_text="2026-12-22T09:01:00Z",
        )
        self.assertEqual(summary["state"], "NEEDS_SYNC")
        self.assertEqual(
            summary["rescueBranch"], "sinan-rescue/iter-1/task-1"
        )
        self.assertIsNotNone(summary["commit"])
        self.assertEqual(
            _git(self.repo, "rev-parse", summary["rescueBranch"]).strip(),
            summary["commit"],
        )
        # The dirty reviewer edit is preserved and the session branch did not move.
        self.assertEqual(
            (review / "README.md").read_text(encoding="utf-8"),
            "uncommitted reviewer edit\n",
        )
        self.assertEqual(
            _git(self.repo, "rev-parse", "sinan/iter-1").strip(),
            session["head_commit"],
        )
        updated = self.store.get_development_session("iter-1")
        self.assertEqual(updated["state"], "NEEDS_SYNC")
        self.assertIsNone(updated["active_run_id"])
        task_session = self.store.get_task_session("run-1")
        self.assertEqual(task_session["state"], "NEEDS_SYNC")
        with self.assertRaises(SessionError):
            self.provider.prepare_task(
                task=self._task("task-2"),
                task_id="task-2",
                run_id="run-2",
                session_id="iter-1",
                branch="sinan/iter-1",
                base_ref="HEAD",
                now_text="2026-12-22T09:02:00Z",
            )

    def test_non_git_auto_provider_uses_copy(self):
        non_git = self.root / "plain"
        non_git.mkdir()
        (non_git / "README.md").write_text("plain\n", encoding="utf-8")
        manager = LocalWorkspaceManager(self.root / "plain-workspaces")
        store = LocalNodeStore(":memory:")
        self.addCleanup(store.close)
        provider = DevelopmentWorkspaceProvider(
            store=store,
            workspace_manager=manager,
            project_id="P9",
            source=non_git,
            workspace_root=self.root / "plain-workspaces",
            node_mode="auto",
            worktree_root=self.root / "plain-worktrees",
        )
        handle = provider.prepare_task(
            task={"taskId": "task-1", "projectId": "P9"},
            task_id="task-1",
            run_id="run-1",
            now_text="2026-12-22T09:00:00Z",
        )
        self.assertEqual(handle.workspace_id, "ws-" + handle.workspace_id.split("-", 1)[1])
        self.assertEqual(provider.task_summary({"deliveryType": "code"})["mode"], "isolated_copy")


class SessionStatusTests(unittest.TestCase):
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

    def test_read_only_session_status_and_landing_hints(self):
        task = {
            "taskId": "task-a",
            "projectId": "P9",
            "deliveryType": "code",
            "developmentSession": "iter-status",
        }
        handle = self.provider.prepare_task(
            task=task,
            task_id="task-a",
            run_id="run-a",
            session_id="iter-status",
            branch="sinan/iter-status",
            base_ref="HEAD",
            now_text="2026-12-22T09:00:00Z",
        )
        Path(handle.working_copy, "feature.txt").write_text("x\n", encoding="utf-8")
        self.provider.finalize_task(
            task=task,
            run_id="run-a",
            phase="DONE",
            now_text="2026-12-22T09:01:00Z",
        )
        items = read_sessions(self.store_path)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["sessionId"], "iter-status")
        self.assertEqual(item["branch"], "sinan/iter-status")
        self.assertTrue(item["review"]["clean"])
        self.assertTrue(item["review"]["inSync"])
        self.assertEqual(item["tasks"][0]["state"], "ACCEPTED")
        self.assertTrue(any("push/PR/merge" in hint for hint in item["landingHints"]))

        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = session_status_main(
                ["--store", str(self.store_path), "--session", "iter-status", "--json"]
            )
        self.assertEqual(code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["sessions"][0]["headCommit"], item["headCommit"])
        with self.assertRaises(SessionStatusError):
            read_sessions(self.store_path, session_id="missing")


class IterationHarness:
    def __init__(self):
        self.kinds = []
        self.files = []

    def guard_profile(self):
        return HarnessGuardProfile(
            harness="codex",
            write_mode="workspace-write",
            write_capable=True,
            supported=True,
            native_policy="test fake",
        )

    def execute(self, *, command, claim, workspace, prompt=None):
        kind = command.get("kind")
        self.kinds.append(kind)
        if kind == "CORRECT":
            filename = self.files.pop(0)
            (Path(workspace.working_copy) / filename).write_text(
                f"created {filename}\n", encoding="utf-8"
            )
        return HarnessResult(
            status="APPLIED",
            native_ref=f"turn-{len(self.kinds)}",
            observed_at="2026-12-22T09:00:00Z",
        )


class NodeRunnerSessionIterationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = make_git_repo(self.root)
        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)
        self.local_store = LocalNodeStore(":memory:")
        self.addCleanup(self.local_store.close)
        self.server = create_server(
            CoordinatorApp(self.service), host="127.0.0.1", port=0
        )
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        host, port = self.server.server_address[:2]
        self.harness = IterationHarness()
        self.runner = NodeRunner(
            coordinator=CoordinatorHttpClient(f"http://{host}:{port}", node_id="N3"),
            node_id="N3",
            capability_ref="K1",
            project_id="P9",
            harness=self.harness,
            workspace_source=str(self.repo),
            workspace_root=str(self.root / "workspaces"),
            store=self.local_store,
            assertion_specs=[
                AssertionSpec(
                    "AC01",
                    "path_scope",
                    expected=["feature-a.txt", "feature-b.txt"],
                )
            ],
            output_dir=self.root / "out",
            workspace_mode="auto",
            clock=self.clock.now,
            poll_seconds=0,
        )
        self.addCleanup(self.runner.close)

    def _start_and_correct(self, task_id, filename):
        self.harness.files.append(filename)
        self.runner.step()
        task = self.service.get_task(task_id)
        self.assertEqual(task["phase"], "WAITING_DECISION", task)
        correction = task["approvals"][0]
        self.service.decide_approval(
            approval_id=correction["approvalId"],
            choice="CORRECT",
            expected_task_rev=int(correction["taskRev"]),
            expected_approval_rev=int(correction["approvalRev"]),
            bound_digest=correction["boundDigest"],
            actor="actor:U7",
            idempotency_key=f"correct-{task_id}",
        )
        self.runner.step()
        task = self.service.get_task(task_id)
        self.assertEqual(task["phase"], "AWAITING_ACCEPTANCE", task)
        final = next(a for a in task["approvals"] if a["kind"] == "FINAL")
        self.service.decide_approval(
            approval_id=final["approvalId"],
            choice="ACCEPT",
            expected_task_rev=int(final["taskRev"]),
            expected_approval_rev=int(final["approvalRev"]),
            bound_digest=final["boundDigest"],
            actor="actor:U7",
            idempotency_key=f"final-{task_id}",
        )
        self.runner.step()
        return self.service.get_task(task_id)

    def test_two_tasks_build_on_the_same_session(self):
        task_a = create_task(
            self.service,
            client_task_id="iter-task-a",
            idempotency_key="iter-key-a",
            goal=code_goal("feature-a.txt"),
            delivery_type="code",
            workspace_mode="auto",
            development_session="iter-int",
        )
        self.assertEqual(self._start_and_correct(task_a.task_id, "feature-a.txt")["phase"], "DONE")
        session = self.local_store.get_development_session("iter-int")
        review = Path(session["review_worktree"])
        self.assertEqual(session["state"], "ACTIVE")
        self.assertTrue((review / "feature-a.txt").is_file())
        self.assertEqual((review / "feature-a.txt").read_text(encoding="utf-8"), "created feature-a.txt\n")
        self.assertTrue((self.root / "out" / task_a.task_id / "feature-a.txt").is_file())

        recorded = self.service.get_development_session("P9", "iter-int", actor="actor:U7")
        selected = {key: recorded[key] for key in ("latestTaskId", "baseCommit", "headCommit")}
        self.assertEqual(selected["headCommit"], _git(review, "rev-parse", "HEAD"))
        self.assertEqual(selected["baseCommit"], _git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual(selected["latestTaskId"], task_a.task_id)
        task_b = create_task(
            self.service,
            expected_session_version=selected,
            client_task_id="iter-task-b",
            idempotency_key="iter-key-b",
            goal=code_goal("feature-b.txt"),
            delivery_type="code",
            workspace_mode="auto",
            development_session="iter-int",
        )
        self.assertEqual(self._start_and_correct(task_b.task_id, "feature-b.txt")["phase"], "DONE")
        session = self.local_store.get_development_session("iter-int")
        review = Path(session["review_worktree"])
        self.assertTrue((review / "feature-a.txt").is_file())
        self.assertTrue((review / "feature-b.txt").is_file())
        log = _git(review, "log", "--oneline", "--format=%s")
        self.assertIn("sinan: accept " + task_a.task_id, log)
        self.assertIn("sinan: accept " + task_b.task_id, log)
        self.assertEqual(len(log.splitlines()), 3)
        # Task B's accepted output contains only its own increment.
        self.assertFalse((self.root / "out" / task_b.task_id / "feature-a.txt").exists())
        self.assertTrue((self.root / "out" / task_b.task_id / "feature-b.txt").is_file())

    def test_runner_blocks_unreported_local_iteration_before_harness(self):
        first = create_task(
            self.service, goal=code_goal("feature-a.txt"), development_session="iter-local",
        )
        self.assertEqual(self._start_and_correct(first.task_id, "feature-a.txt")["phase"], "DONE")
        report = self.service.get_development_session("P9", "iter-local", actor="actor:U7")
        selected = {key: report[key] for key in ("latestTaskId", "baseCommit", "headCommit")}
        pending = create_task(
            self.service, client_task_id="pending", idempotency_key="pending",
            goal=code_goal("feature-b.txt"), development_session="iter-local",
            expected_session_version=selected,
        )
        # The coordinator never learns about this intervening local no-op.
        provider = self.runner.workspace_provider
        local = {"taskId": "local-only", "deliveryType": "code", "developmentSession": "iter-local"}
        provider.prepare_task(
            task=local, task_id="local-only", run_id="local-run", now_text="2026-12-22T09:03:00Z",
        )
        summary = provider.finalize_task(
            task=local, run_id="local-run", phase="DONE", now_text="2026-12-22T09:04:00Z",
        )
        self.assertEqual(summary["state"], "ACCEPTED_NO_COMMIT")
        turns = self.harness.kinds.copy()
        self.runner.step()
        self.assertEqual(self.harness.kinds, turns)
        failed = [event["payload"] for event in self.local_store.events()
                  if event["eventType"] == "WorkspacePreparationFailed"]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["commandId"], pending.command_id)
        self.assertIn("version changed", failed[0]["error"])
        self.assertEqual(self.service.get_task(pending.task_id)["phase"], "BLOCKED")
        receipt = self.service.get_command(pending.command_id)["nativeReceipt"]
        self.assertEqual(receipt["status"], "REJECTED")
        self.assertNotIn(str(self.root), receipt["reason"])
        self.assertEqual(self.local_store.get_current_lease(), {})

    def test_heartbeat_advertises_workspace_capability_and_preflight(self):
        self.runner.runtime.heartbeat()
        nodes = self.service.list_nodes("P9")
        self.assertEqual(len(nodes), 1)
        workspace = nodes[0]["workspace"]
        self.assertEqual(workspace["mode"], "auto")
        self.assertEqual(workspace["providers"], ["isolated_copy", "git_worktree"])
        self.assertTrue(workspace["gitRoot"])
        self.assertTrue(workspace["supportsDevelopmentSessions"])
        self.assertTrue(workspace["supportsSessionVersion"])
        self.assertFalse(workspace["supportsDirect"])
        from services.coordinator.service.types import Conflict

        with self.assertRaises(Conflict) as caught:
            create_task(
                self.service,
                client_task_id="preflight-analysis-worktree",
                idempotency_key="preflight-analysis-worktree-key",
                goal=code_goal("docs/analysis.md"),
                delivery_type="analysis",
                workspace_mode="git_worktree",
            )
        self.assertEqual(caught.exception.code, "WORKSPACE_MODE_UNAVAILABLE")
        created = create_task(
            self.service,
            client_task_id="preflight-worktree-ok",
            idempotency_key="preflight-worktree-ok-key",
            goal=code_goal("feature-a.txt"),
            delivery_type="code",
            workspace_mode="git_worktree",
            development_session="iter-preflight",
        )
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "QUEUED")
        self.assertEqual(task["developmentSession"], "iter-preflight")


if __name__ == "__main__":
    unittest.main()
