"""Accepted isolated copies can be applied to the project without overwriting local edits."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from node import source_apply
from node.output_export import OutputExportError
from node.source_apply import (
    SourceApplyConflict,
    SourceApplyError,
    apply_accepted_outputs,
)
from node.workspace import LocalWorkspaceManager


class SourceApplyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "repo"
        (self.repo / "docs").mkdir(parents=True)
        (self.repo / "docs" / "a.txt").write_text("old\n", encoding="utf-8")
        (self.repo / "gone.txt").write_text("delete me\n", encoding="utf-8")
        self.manager = LocalWorkspaceManager(self.root / "workspaces")
        self.handle = self.manager.prepare(str(self.repo))
        self.work = Path(self.handle.working_copy)
        (self.work / "docs" / "a.txt").write_text("new\n", encoding="utf-8")
        (self.work / "added.txt").write_text("added\n", encoding="utf-8")
        (self.work / "gone.txt").unlink()
        self.task = {"taskId": "task-apply", "phase": "DONE"}

    def _apply(self, **overrides):
        values = {
            "workspace_manager": self.manager,
            "workspace": self.handle,
            "task": self.task,
            "run_id": "run-1",
        }
        values.update(overrides)
        return apply_accepted_outputs(**values)

    def test_applies_added_modified_and_deleted_files_to_source(self):
        result = self._apply(exclude_names=self.manager.default_exclude)
        self.assertTrue(result["applied"])
        self.assertEqual(result["reasonCode"], "APPLIED")
        self.assertEqual((self.repo / "docs" / "a.txt").read_text(), "new\n")
        self.assertEqual((self.repo / "added.txt").read_text(), "added\n")
        self.assertFalse((self.repo / "gone.txt").exists())
        # Subsequent accepted changes start from the updated project.
        self.assertEqual((self.repo / "docs" / "a.txt").read_text(), "new\n")

    def test_reapply_is_idempotent(self):
        self._apply()
        again = self._apply()
        self.assertFalse(again["applied"])
        self.assertEqual(again["reasonCode"], "ALREADY_APPLIED")
        self.assertEqual((self.repo / "docs" / "a.txt").read_text(), "new\n")

    def test_local_change_after_baseline_is_not_overwritten(self):
        (self.repo / "docs" / "a.txt").write_text("someone else\n", encoding="utf-8")
        with self.assertRaises(SourceApplyConflict) as caught:
            self._apply()
        self.assertEqual(caught.exception.paths, ("docs/a.txt",))
        self.assertEqual(caught.exception.total, 1)
        self.assertEqual((self.repo / "docs" / "a.txt").read_text(), "someone else\n")
        self.assertFalse((self.repo / "added.txt").exists())
        self.assertTrue((self.repo / "gone.txt").exists())

    def test_all_preflight_conflicts_are_collected_in_a_bounded_list(self):
        (self.repo / "docs" / "a.txt").write_text("someone else\n", encoding="utf-8")
        (self.repo / "added.txt").write_text("another value\n", encoding="utf-8")
        (self.repo / "gone.txt").write_text("changed instead of deleted\n", encoding="utf-8")
        with self.assertRaises(SourceApplyConflict) as caught:
            self._apply()
        self.assertEqual(
            caught.exception.paths,
            ("added.txt", "docs/a.txt", "gone.txt"),
        )
        self.assertEqual(caught.exception.total, 3)
        self.assertEqual((self.repo / "docs" / "a.txt").read_text(), "someone else\n")
        self.assertEqual((self.repo / "added.txt").read_text(), "another value\n")

        repo = self.root / "many"
        repo.mkdir()
        names = [f"file-{index:02d}.txt" for index in range(25)]
        for name in names:
            (repo / name).write_text("old\n", encoding="utf-8")
        manager = LocalWorkspaceManager(self.root / "many-workspaces")
        handle = manager.prepare(str(repo))
        work = Path(handle.working_copy)
        for name in names:
            (work / name).write_text("new\n", encoding="utf-8")
            (repo / name).write_text("local\n", encoding="utf-8")
        with self.assertRaises(SourceApplyConflict) as many:
            apply_accepted_outputs(
                workspace_manager=manager,
                workspace=handle,
                task={"taskId": "task-many", "phase": "DONE"},
                run_id="run-many",
            )
        self.assertEqual(len(many.exception.paths), 20)
        self.assertEqual(many.exception.total, 25)

    def test_symlink_target_and_parent_are_rejected(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "a.txt").write_text("keep\n", encoding="utf-8")
        (self.repo / "docs" / "a.txt").unlink()
        os.symlink(outside / "a.txt", self.repo / "docs" / "a.txt")
        with self.assertRaises(SourceApplyConflict):
            self._apply()
        self.assertEqual((outside / "a.txt").read_text(), "keep\n")
        (self.repo / "docs" / "a.txt").unlink()
        (self.repo / "docs" / "a.txt").write_text("old\n", encoding="utf-8")
        (self.work / "linked" / "new.txt").parent.mkdir()
        (self.work / "linked" / "new.txt").write_text("new", encoding="utf-8")
        os.symlink(outside, self.repo / "linked")
        with self.assertRaises(SourceApplyConflict):
            self._apply()
        self.assertFalse((outside / "new.txt").exists())
        self.assertFalse((outside / "linked").exists())

    def test_excluded_and_vcs_paths_are_never_applied(self):
        (self.work / "node_modules").mkdir()
        (self.work / "node_modules" / "x.js").write_text("x", encoding="utf-8")
        (self.work / ".git").mkdir()
        (self.work / ".git" / "config").write_text("bad", encoding="utf-8")
        result = self._apply(exclude_names=("node_modules",))
        self.assertTrue(result["applied"])
        self.assertEqual(result["ignored"], 1)
        self.assertFalse((self.repo / "node_modules").exists())
        self.assertFalse((self.repo / ".git").exists())
        self.assertEqual((self.repo / "added.txt").read_text(), "added\n")

    def test_development_sessions_and_incomplete_tasks_are_rejected(self):
        with self.assertRaises(SourceApplyError):
            self._apply(task={**self.task, "developmentSession": "iter-1"})
        with self.assertRaises(OutputExportError):
            self._apply(task={**self.task, "phase": "VERIFYING"})

    def test_empty_project_can_receive_its_first_nested_file(self):
        source = self.root / "empty"
        source.mkdir()
        manager = LocalWorkspaceManager(self.root / "empty-workspaces")
        handle = manager.prepare(str(source))
        work = Path(handle.working_copy)
        (work / "src").mkdir()
        (work / "src" / "main.py").write_text("print('hello')\n", encoding="utf-8")
        result = apply_accepted_outputs(
            workspace_manager=manager,
            workspace=handle,
            task={"taskId": "task-empty", "phase": "DONE"},
            run_id="run-empty",
        )
        self.assertEqual(result["reasonCode"], "APPLIED")
        self.assertEqual(
            (source / "src" / "main.py").read_text(encoding="utf-8"),
            "print('hello')\n",
        )

    def test_mid_apply_failure_restores_files_already_changed(self):
        original = source_apply._copy_atomic
        failed = {"done": False}

        def flaky(source, target, expected):
            if target == self.repo.resolve() / "docs" / "a.txt" and not failed["done"]:
                failed["done"] = True
                raise OSError("disk full")
            return original(source, target, expected)

        with mock.patch("node.source_apply._copy_atomic", side_effect=flaky):
            with self.assertRaises(SourceApplyError):
                self._apply()
        self.assertEqual((self.repo / "docs" / "a.txt").read_text(), "old\n")
        self.assertFalse((self.repo / "added.txt").exists())
        self.assertEqual((self.repo / "gone.txt").read_text(), "delete me\n")


if __name__ == "__main__":
    unittest.main()
