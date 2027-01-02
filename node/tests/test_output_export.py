"""Accepted task output mirroring into a stable output directory."""

from __future__ import annotations

import json
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from node.output_export import (
    LATEST_LINK_NAME,
    LATEST_POINTER_NAME,
    MARKER_NAME,
    OutputExportError,
    export_accepted_outputs,
    validate_output_dir,
    verify_output_directory,
)
from node.runner import _resolve_runner_options, build_parser
from node.workspace import LocalWorkspaceManager


class OutputExportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        (self.repo / "docs").mkdir(parents=True)
        (self.repo / "docs" / "keep.md").write_text("keep\n", encoding="utf-8")
        (self.repo / "old.txt").write_text("remove me\n", encoding="utf-8")
        self.manager = LocalWorkspaceManager(self.root / "workspaces")
        self.handle = self.manager.prepare(str(self.repo))
        self.work = Path(self.handle.working_copy)
        (self.work / "docs" / "keep.md").write_text("keep\n", encoding="utf-8")
        (self.work / "old.txt").unlink()
        self.out = self.root / "out"
        self.task = {"taskId": "task-abc123", "phase": "DONE"}

    def _export(self, **overrides):
        values = {
            "workspace_manager": self.manager,
            "workspace": self.handle,
            "output_dir": self.out,
            "task": self.task,
            "run_id": "run-1",
        }
        values.update(overrides)
        return export_accepted_outputs(**values)

    def test_exports_changed_files_with_latest_pointer(self):
        (self.work / "docs" / "analysis.md").write_text(
            "# Analysis\n\nmaterial:0123456789abcdef\n", encoding="utf-8"
        )
        result = self._export()
        self.assertTrue(result["exported"])
        self.assertEqual(result["files"], ["docs/analysis.md"])
        self.assertEqual(result["deleted"], ["old.txt"])
        task_dir = self.out / "task-abc123"
        self.assertEqual(
            (task_dir / "docs" / "analysis.md").read_text(encoding="utf-8"),
            "# Analysis\n\nmaterial:0123456789abcdef\n",
        )
        marker = json.loads((task_dir / MARKER_NAME).read_text(encoding="utf-8"))
        self.assertEqual(marker["kind"], "sinan-accepted-output")
        self.assertEqual(marker["taskId"], "task-abc123")
        self.assertEqual(marker["files"][0]["path"], "docs/analysis.md")
        self.assertEqual(marker["deleted"], ["old.txt"])
        pointer = json.loads(
            (self.out / LATEST_POINTER_NAME).read_text(encoding="utf-8")
        )
        self.assertEqual(pointer["taskId"], "task-abc123")
        self.assertEqual(pointer["directory"], "task-abc123")
        latest = self.out / LATEST_LINK_NAME
        if latest.is_symlink():
            self.assertEqual(latest.resolve(), task_dir.resolve())
            self.assertEqual(
                (latest / "docs" / "analysis.md").read_text(encoding="utf-8"),
                "# Analysis\n\nmaterial:0123456789abcdef\n",
            )
        self.assertFalse((self.out / "docs" / "keep.md").exists())

    def test_generated_excluded_directories_are_never_exported(self):
        repo = self.root / "excluded-repo"
        (repo / "src").mkdir(parents=True)
        (repo / "src" / "keep.txt").write_text("old\n", encoding="utf-8")
        manager = LocalWorkspaceManager(
            self.root / "excluded-workspaces",
            default_exclude=(".git", "node_modules", "build", "cache"),
        )
        handle = manager.prepare(str(repo))
        work = Path(handle.working_copy)
        (work / "src" / "keep.txt").write_text("new\n", encoding="utf-8")
        (work / "node_modules" / "dep").mkdir(parents=True)
        (work / "node_modules" / "dep" / "index.js").write_text("generated", encoding="utf-8")
        (work / "build").mkdir()
        (work / "build" / "compiled.bin").write_bytes(b"binary")
        result = export_accepted_outputs(
            workspace_manager=manager,
            workspace=handle,
            output_dir=self.root / "excluded-out",
            task={"taskId": "task-excluded", "phase": "DONE"},
            run_id="run-excluded",
        )
        self.assertEqual(result["reasonCode"], "EXPORTED")
        self.assertEqual(result["files"], ["src/keep.txt"])
        self.assertEqual(result["deleted"], [])
        target = self.root / "excluded-out" / "task-excluded"
        self.assertEqual((target / "src" / "keep.txt").read_text(), "new\n")
        self.assertFalse((target / "node_modules").exists())
        self.assertFalse((target / "build").exists())

    def test_export_is_idempotent(self):
        (self.work / "docs" / "analysis.md").write_text("# A\n", encoding="utf-8")
        first = self._export()
        self.assertTrue(first["exported"])
        second = self._export()
        self.assertFalse(second["exported"])
        self.assertEqual(second["reasonCode"], "ALREADY_EXPORTED")
        marker = json.loads(
            (self.out / "task-abc123" / MARKER_NAME).read_text(encoding="utf-8")
        )
        self.assertEqual(marker["runId"], "run-1")

    def test_task_id_reuse_does_not_replace_a_previous_runs_output(self):
        (self.work / "note.txt").write_text("approved")
        first = self._export()
        path = self.out / self.task["taskId"]
        with self.assertRaises(OutputExportError):
            self._export(run_id="run-2")
        self.assertEqual(verify_output_directory(path, first["markerDigest"]), {"fileCount": 1, "deletedCount": 1})

    def test_replay_and_read_only_verification_detect_later_edits(self):
        (self.work / "note.txt").write_text("approved")
        first = self._export()
        path = self.out / self.task["taskId"]
        digest = first["markerDigest"]
        self.assertEqual(verify_output_directory(path, digest), {"fileCount": 1, "deletedCount": 1})
        for changed in ("unexpected.txt", "note.txt", MARKER_NAME):
            with self.subTest(changed=changed):
                item = path / changed
                old = item.read_bytes() if item.exists() else None
                item.write_text("{}")
                with self.assertRaises(OutputExportError):
                    verify_output_directory(path, digest)
                with self.assertRaises(OutputExportError):
                    self._export()
                self.assertEqual(item.read_text(), "{}")
                if old is not None:
                    item.write_bytes(old)
                else:
                    item.unlink()
        (path / "note.txt").unlink()
        with self.assertRaises(OutputExportError):
            self._export()

    def test_corrupt_copy_and_marker_collision_never_published(self):
        (self.work / "note.txt").write_text("approved")
        with mock.patch("node.output_export._copy_file",
                        side_effect=lambda src, dst: dst.write_bytes(b"different")):
            with self.assertRaises(OutputExportError):
                self._export()
        (self.work / MARKER_NAME).write_text("not metadata")
        with self.assertRaises(OutputExportError):
            self._export()
        self.assertFalse((self.out / self.task["taskId"]).exists())
        self.assertFalse((self.out / LATEST_POINTER_NAME).exists())

    def test_independent_acceptance_checks_current_run_baseline_rev_and_candidate(self):
        snapshot = self.manager.snapshot(self.handle)
        binding = dict(runId="run-1", contractDigest="contract",
                       candidateDigest=snapshot["manifestDigest"], baselineDigest=self.handle.baseline_digest,
                       workspaceRev=snapshot["workspaceRev"])
        task = dict(self.task, currentRunId="run-1", acceptanceMode="ACCEPTANCE_V1",
                    contractDigest="contract", acceptedCandidate=binding)
        for key in binding:
            with self.subTest(key=key), self.assertRaises(OutputExportError):
                self._export(task=dict(task, acceptedCandidate={**binding, key: "other"}))
        with self.assertRaises(OutputExportError):
            self._export(task=dict(task, acceptedCandidate=None))
        self.assertFalse(self.out.exists())
        self.assertTrue(self._export(task=task)["exported"])

    def test_non_done_or_no_changes_are_not_exported(self):
        with self.assertRaises(OutputExportError):
            self._export(task={"taskId": "task-abc123", "phase": "WAITING_DECISION"})
        # Restore a candidate whose changes exactly match the baseline.
        self.handle = self.manager.prepare(str(self.repo))
        self.work = Path(self.handle.working_copy)
        (self.work / "docs" / "keep.md").write_text("keep\n", encoding="utf-8")
        (self.work / "old.txt").write_text("remove me\n", encoding="utf-8")
        result = self._export()
        self.assertFalse(result["exported"])
        self.assertEqual(result["reasonCode"], "NO_CHANGES")
        self.assertFalse((self.out / "task-abc123").exists())

    def test_deletion_only_export_records_manifest(self):
        result = self._export()
        self.assertTrue(result["exported"])
        self.assertEqual(result["files"], [])
        self.assertEqual(result["deleted"], ["old.txt"])
        marker = json.loads(
            (self.out / "task-abc123" / MARKER_NAME).read_text(encoding="utf-8")
        )
        self.assertEqual(marker["files"], [])
        self.assertEqual(marker["deleted"], ["old.txt"])

    def test_refuses_unowned_target_and_overlapping_output(self):
        unowned = self.out / "task-abc123"
        unowned.mkdir(parents=True)
        (unowned / "user.txt").write_text("mine", encoding="utf-8")
        (self.work / "docs" / "analysis.md").write_text("# A\n", encoding="utf-8")
        with self.assertRaises(OutputExportError):
            self._export()
        self.assertTrue((unowned / "user.txt").is_file())

        with self.assertRaises(OutputExportError):
            self._export(output_dir=self.repo)
        with self.assertRaises(OutputExportError):
            self._export(output_dir=self.work)
        with self.assertRaises(OutputExportError):
            self._export(output_dir=self.root)

    def test_validate_output_dir_rejects_workspace_root_overlap(self):
        validate_output_dir(
            self.root / "out",
            source_path=self.repo,
            workspace_root=self.root / "workspaces",
        )
        for bad in (
            self.repo,
            self.work,
            self.root / "workspaces",
            self.root / "workspaces" / "child",
            self.root,
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(OutputExportError):
                    validate_output_dir(
                        bad,
                        source_path=self.repo,
                        workspace_root=self.root / "workspaces",
                    )

    def test_parser_default_output_dir(self):
        args = build_parser().parse_args(
            [
                "--source",
                "repo",
                "--assertion-pack",
                "pack.json",
                "--harness",
                "codex",
            ]
        )
        self.assertIsNone(args.output_dir)
        options = _resolve_runner_options(args, None)
        self.assertEqual(options["output_dir"], ".artifacts/output")
        self.assertTrue(options["output_session_index"])

    def test_session_index_can_be_disabled_by_policy(self):
        (self.work / "docs" / "analysis.md").write_text("# A\n", encoding="utf-8")
        result = self._export(
            task={
                "taskId": "task-abc123",
                "phase": "DONE",
                "developmentSession": "iter-out",
            },
            session_index=False,
        )
        self.assertTrue(result["exported"])
        self.assertNotIn("session", result)
        self.assertFalse((self.out / "sessions").exists())

    def test_session_index_groups_tasks_and_tracks_latest(self):
        (self.work / "docs" / "analysis.md").write_text("# A\n", encoding="utf-8")
        task_one = {
            "taskId": "task-abc123",
            "phase": "DONE",
            "developmentSession": "iter-out",
            "updatedAt": "2026-12-22T09:00:00Z",
        }
        first = self._export(task=task_one)
        self.assertTrue(first["exported"])
        self.assertEqual(first["session"]["sessionId"], "iter-out")
        session_dir = self.out / "sessions" / "iter-out"
        index = json.loads((session_dir / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(index["kind"], "sinan-session-output-index")
        self.assertEqual(index["latestTaskId"], "task-abc123")
        self.assertEqual([item["taskId"] for item in index["tasks"]], ["task-abc123"])
        self.assertEqual(index["tasks"][0]["files"], ["docs/analysis.md"])
        marker = json.loads(
            (self.out / "task-abc123" / MARKER_NAME).read_text(encoding="utf-8")
        )
        self.assertEqual(marker["sessionId"], "iter-out")
        pointer = json.loads(
            (self.out / LATEST_POINTER_NAME).read_text(encoding="utf-8")
        )
        self.assertEqual(pointer["sessionId"], "iter-out")
        latest = json.loads((session_dir / "latest.json").read_text(encoding="utf-8"))
        self.assertEqual(latest["taskId"], "task-abc123")
        self.assertEqual(latest["directory"], "task-abc123")
        sessions = json.loads(
            (self.out / "sessions" / "index.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            sessions["sessions"][0],
            {
                "sessionId": "iter-out",
                "relativeDirectory": "sessions/iter-out",
                "latestTaskId": "task-abc123",
                "taskCount": 1,
            },
        )

        handle_two = self.manager.prepare(str(self.repo))
        work_two = Path(handle_two.working_copy)
        (work_two / "docs" / "more.md").write_text("# B\n", encoding="utf-8")
        task_two = {
            "taskId": "task-def456",
            "phase": "DONE",
            "developmentSession": "iter-out",
            "updatedAt": "2026-12-22T09:05:00Z",
        }
        second = self._export(task=task_two, workspace=handle_two)
        self.assertTrue(second["exported"])
        index = json.loads((session_dir / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(index["latestTaskId"], "task-def456")
        self.assertEqual(index["taskCount"], 2)
        self.assertEqual(
            [item["taskId"] for item in index["tasks"]],
            ["task-abc123", "task-def456"],
        )
        # Re-exporting an older task is idempotent and does not move latest back.
        replay = self._export(task=task_one)
        self.assertEqual(replay["reasonCode"], "ALREADY_EXPORTED")
        index = json.loads((session_dir / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(index["latestTaskId"], "task-def456")
        self.assertEqual(index["taskCount"], 2)

    def test_two_sessions_have_independent_latest_pointers(self):
        (self.work / "docs" / "a.md").write_text("# A\n", encoding="utf-8")
        self._export(
            task={
                "taskId": "task-session-a",
                "phase": "DONE",
                "developmentSession": "iter-a",
            }
        )
        (self.work / "docs" / "b.md").write_text("# B\n", encoding="utf-8")
        self._export(
            task={
                "taskId": "task-session-b",
                "phase": "DONE",
                "developmentSession": "iter-b",
            }
        )
        a = json.loads(
            (self.out / "sessions" / "iter-a" / "latest.json").read_text(
                encoding="utf-8"
            )
        )
        b = json.loads(
            (self.out / "sessions" / "iter-b" / "latest.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(a["taskId"], "task-session-a")
        self.assertEqual(b["taskId"], "task-session-b")
        sessions = json.loads(
            (self.out / "sessions" / "index.json").read_text(encoding="utf-8")
        )
        by_id = {item["sessionId"]: item for item in sessions["sessions"]}
        self.assertEqual(by_id["iter-a"]["latestTaskId"], "task-session-a")
        self.assertEqual(by_id["iter-b"]["latestTaskId"], "task-session-b")
        global_pointer = json.loads(
            (self.out / LATEST_POINTER_NAME).read_text(encoding="utf-8")
        )
        self.assertEqual(global_pointer["taskId"], "task-session-b")

    def test_task_without_session_does_not_create_session_index(self):
        (self.work / "docs" / "analysis.md").write_text("# A\n", encoding="utf-8")
        result = self._export()
        self.assertTrue(result["exported"])
        self.assertNotIn("session", result)
        self.assertFalse((self.out / "sessions").exists())

    def test_session_index_rejects_symlinked_sessions_directory(self):
        (self.work / "docs" / "analysis.md").write_text("# A\n", encoding="utf-8")
        self.out.mkdir(parents=True)
        outside = self.root / "outside"
        outside.mkdir()
        (self.out / "sessions").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(OutputExportError):
            self._export(
                task={
                    "taskId": "task-abc123",
                    "phase": "DONE",
                    "developmentSession": "iter-out",
                }
            )
        self.assertEqual(list(outside.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
