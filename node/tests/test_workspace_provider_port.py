"""Formal workspace provider port, baseline refs and shared manifest helpers."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from node.core.ports.workspace import (
    BaselineRef,
    WorkspaceHandle,
    WorkspaceProvider,
)
from node.storage.sqlite.store import LocalNodeStore
from node.workspace import LocalWorkspaceManager
from node.workspace.copy import CopyWorkspaceProvider
from node.workspace.development import DevelopmentWorkspaceProvider
from node.workspace.git_worktree import GitWorktreeProvider
from node.workspace.manifest import manifest_tree
from node.workspace.planner import GitFacts


def _git(cwd: Path, *args: str) -> str:
    env = dict(os.environ)
    env["GIT_AUTHOR_NAME"] = "Test"
    env["GIT_AUTHOR_EMAIL"] = "test@example.invalid"
    env["GIT_COMMITTER_NAME"] = "Test"
    env["GIT_COMMITTER_EMAIL"] = "test@example.invalid"
    env["GIT_TERMINAL_PROMPT"] = "0"
    result = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        env=env,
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


class CopyProviderPortTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "source"
        self.source.mkdir()
        (self.source / "a.txt").write_text("hello\n", encoding="utf-8")
        (self.source / ".git").mkdir()
        (self.source / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        self.workspaces = self.root / "workspaces"
        self.manager = LocalWorkspaceManager(self.workspaces)

    def test_handle_exposes_formal_baseline_ref(self):
        handle = self.manager.prepare(str(self.source))
        self.assertIsInstance(handle, WorkspaceHandle)
        ref = handle.baseline_ref
        self.assertIsInstance(ref, BaselineRef)
        self.assertEqual(ref.kind, "materialized_source")
        self.assertEqual(ref.digest, handle.baseline_digest)
        self.assertEqual(ref.source_path, handle.source_path)
        self.assertIsNone(ref.base_ref)
        self.assertEqual(ref.to_dict()["digest"], handle.baseline_digest)

    def test_copy_provider_implements_task_port(self):
        provider = CopyWorkspaceProvider(
            workspace_manager=self.manager,
            source=self.source,
        )
        self.assertIsInstance(provider, WorkspaceProvider)
        handle = provider.prepare_task(
            task={"deliveryType": "analysis"},
            task_id="task-1",
            run_id="run-1",
            now_text="2026-12-22T09:00:00Z",
        )
        self.assertEqual(handle.baseline_ref.digest, handle.baseline_digest)
        self.assertTrue(
            (Path(handle.working_copy) / "a.txt").is_file()
        )
        baseline = self.manager.baseline_snapshot(handle)
        self.assertEqual([entry["path"] for entry in baseline], ["a.txt"])
        summary = provider.finalize_task(
            task={},
            run_id="run-1",
            phase="DONE",
            now_text="2026-12-22T09:00:00Z",
        )
        self.assertEqual(summary["state"], "NO_SESSION")
        self.assertIsNone(summary["sessionId"])

    def test_development_provider_uses_copy_provider_for_copy_plans(self):
        provider = DevelopmentWorkspaceProvider(
            store=LocalNodeStore(":memory:"),
            workspace_manager=self.manager,
            project_id="P9",
            source=self.source,
            workspace_root=self.workspaces,
            node_mode="auto",
            facts=GitFacts(False, False, None, False),
        )
        self.addCleanup(provider.store.close)
        self.assertIsInstance(provider, WorkspaceProvider)
        handle = provider.prepare_task(
            task={"deliveryType": "analysis"},
            task_id="task-2",
            run_id="run-2",
            now_text="2026-12-22T09:00:00Z",
        )
        self.assertEqual(handle.workspace_id[:3], "ws-")
        self.assertEqual(
            provider.finalize_task(
                task={"deliveryType": "analysis"},
                run_id="run-2",
                phase="DONE",
                now_text="2026-12-22T09:00:00Z",
            )["state"],
            "NO_SESSION",
        )

    def test_register_prepared_workspace_writes_standard_metadata(self):
        workspace_dir = self.workspaces / "ws-public"
        work = workspace_dir / "work"
        baseline_source = workspace_dir / "baseline_source"
        work.mkdir(parents=True)
        (work / "changed.txt").write_text("candidate\n", encoding="utf-8")
        (work / ".git").write_text("gitdir: /tmp/x\n", encoding="utf-8")
        shutil.copytree(
            work,
            baseline_source,
            ignore=shutil.ignore_patterns(".git"),
        )
        manifest = manifest_tree(work)
        self.assertEqual([entry["path"] for entry in manifest], ["changed.txt"])
        handle = LocalWorkspaceManager.register_prepared_workspace(
            workspace_dir,
            work=work,
            baseline_source=baseline_source,
            base_ref="abc123",
            now_text="2026-12-22T09:00:00Z",
            extra_meta={
                "provider": "git_worktree",
                "sessionId": "iter-1",
                "taskId": "task-1",
            },
        )
        meta = json.loads((workspace_dir / "meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["workspaceId"], "ws-public")
        self.assertEqual(meta["baseRef"], "abc123")
        self.assertEqual(meta["provider"], "git_worktree")
        self.assertEqual(meta["sessionId"], "iter-1")
        self.assertEqual(meta["baselineDigest"], handle.baseline_digest)
        baseline = json.loads(
            (workspace_dir / "baseline.json").read_text(encoding="utf-8")
        )
        self.assertEqual(baseline, manifest)
        snapshot = self.manager.snapshot(handle)
        self.assertEqual(snapshot["manifestDigest"], handle.baseline_digest)
        self.assertEqual(handle.baseline_ref.base_ref, "abc123")


class GitProviderPortTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = make_git_repo(self.root)
        self.workspaces = self.root / "workspaces"
        self.manager = LocalWorkspaceManager(self.workspaces)
        self.store = LocalNodeStore(":memory:")
        self.addCleanup(self.store.close)
        self.git = GitWorktreeProvider(
            store=self.store,
            workspace_manager=self.manager,
            project_id="P9",
            repo_root=self.repo,
            workspace_root=self.workspaces,
            worktree_root=self.root / "worktrees",
            base_ref="HEAD",
        )
        self.provider = DevelopmentWorkspaceProvider(
            store=self.store,
            workspace_manager=self.manager,
            project_id="P9",
            source=self.repo,
            workspace_root=self.workspaces,
            node_mode="auto",
            worktree_root=self.root / "worktrees",
            base_ref="HEAD",
        )

    def test_git_provider_uses_public_registration_without_private_helpers(self):
        self.assertIsInstance(self.provider, WorkspaceProvider)
        handle = self.git.prepare_task(
            task={
                "taskId": "task-git",
                "projectId": "P9",
                "deliveryType": "code",
                "developmentSession": "iter-port",
            },
            task_id="task-git",
            run_id="run-git",
            session_id="iter-port",
            branch="sinan/iter-port",
            base_ref="HEAD",
            now_text="2026-12-22T09:00:00Z",
        )
        workspace_dir = Path(handle.working_copy).parent
        meta = json.loads((workspace_dir / "meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["provider"], "git_worktree")
        self.assertEqual(meta["sessionId"], "iter-port")
        self.assertEqual(meta["taskId"], "task-git")
        self.assertEqual(meta["branch"], "sinan/iter-port")
        baseline = json.loads(
            (workspace_dir / "baseline.json").read_text(encoding="utf-8")
        )
        paths = {entry["path"] for entry in baseline}
        self.assertEqual(paths, {"protected.txt", "README.md"})
        self.assertTrue(all(".git" not in path.split("/") for path in paths))
        self.assertEqual(handle.baseline_ref.base_ref, meta["baseRef"])
        snapshot = self.manager.snapshot(handle)
        self.assertEqual(snapshot["manifestDigest"], handle.baseline_digest)
        self.assertEqual(snapshot["workspaceRev"], "W0")

    def test_git_worktree_manifest_uses_configured_exclusions(self):
        repo = make_git_repo(self.root / "excluded-repo")
        (repo / "src").mkdir()
        (repo / "src" / "keep.txt").write_text("keep\n", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "source")
        manager = LocalWorkspaceManager(
            self.root / "excluded-workspaces",
            default_exclude=(".git", "node_modules", "target"),
        )
        store = LocalNodeStore(":memory:")
        self.addCleanup(store.close)
        provider = GitWorktreeProvider(
            store=store,
            workspace_manager=manager,
            project_id="P9",
            repo_root=repo,
            workspace_root=manager.root,
            worktree_root=self.root / "excluded-worktrees",
            base_ref="HEAD",
        )
        handle = provider.prepare_task(
            task={
                "taskId": "task-excluded-worktree",
                "projectId": "P9",
                "deliveryType": "code",
                "developmentSession": "iter-excl",
            },
            task_id="task-excluded-worktree",
            run_id="run-excluded-worktree",
            session_id="iter-excl",
            branch="sinan/iter-excl",
            base_ref="HEAD",
            now_text="2026-12-22T09:00:00Z",
        )
        meta = json.loads(
            (Path(handle.working_copy).parent / "meta.json").read_text(encoding="utf-8")
        )
        self.assertEqual(meta["exclude"], [".git", "node_modules", "target"])
        work = Path(handle.working_copy)
        (work / "node_modules" / "dep").mkdir(parents=True)
        (work / "node_modules" / "dep" / "index.js").write_text("generated", encoding="utf-8")
        (work / "target").mkdir()
        (work / "target" / "compiled.bin").write_bytes(b"binary")
        snapshot = manager.snapshot(handle)
        self.assertEqual(snapshot["workspaceRev"], "W0")
        self.assertEqual(
            [entry["path"] for entry in snapshot["files"]],
            ["README.md", "protected.txt", "src/keep.txt"],
        )
        (work / "README.md").write_text("changed\n", encoding="utf-8")
        snapshot = manager.snapshot(handle)
        self.assertEqual(snapshot["workspaceRev"], "W1")
        self.assertEqual(
            [entry["path"] for entry in snapshot["files"]],
            ["README.md", "protected.txt", "src/keep.txt"],
        )
        final = provider.finalize_task(
            task={"taskId": "task-excluded-worktree"},
            run_id="run-excluded-worktree",
            phase="DONE",
            now_text="2026-12-22T09:10:00Z",
        )
        self.assertEqual(final["state"], "ACCEPTED")
        self.assertTrue(final["commit"])
        committed = _git(
            repo, "ls-tree", "-r", "--name-only", final["commit"]
        ).splitlines()
        self.assertIn("README.md", committed)
        self.assertNotIn("node_modules/dep/index.js", committed)
        self.assertNotIn("target/compiled.bin", committed)

    def test_source_no_longer_calls_local_manager_private_helpers(self):
        import node.workspace.git_worktree as git_module

        source = Path(git_module.__file__).read_text(encoding="utf-8")
        self.assertNotIn("LocalWorkspaceManager._manifest", source)
        self.assertNotIn("LocalWorkspaceManager._write_json", source)


if __name__ == "__main__":
    unittest.main()
