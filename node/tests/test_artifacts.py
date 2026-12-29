"""Artifact target and output policy unit tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from node.artifacts import (
    ArtifactPolicyError,
    OutputPolicy,
    paths_overlap,
    session_artifact_target,
    task_artifact_target,
)


class OutputPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "repo"
        self.source.mkdir()
        self.workspaces = self.root / "workspaces"
        self.workspaces.mkdir()

    def test_resolve_rejects_overlap_and_unsafe_roots(self):
        with self.assertRaises(ArtifactPolicyError):
            OutputPolicy.resolve(self.source, source_path=self.source)
        with self.assertRaises(ArtifactPolicyError):
            OutputPolicy.resolve(
                self.root / "workspaces" / "out",
                workspace_root=self.workspaces,
            )
        with self.assertRaises(ArtifactPolicyError):
            OutputPolicy.resolve(Path(self.root.anchor))
        with self.assertRaises(ArtifactPolicyError):
            OutputPolicy.resolve("   ")
        not_dir = self.root / "file"
        not_dir.write_text("x", encoding="utf-8")
        with self.assertRaises(ArtifactPolicyError):
            OutputPolicy.resolve(not_dir)
        policy = OutputPolicy.resolve(
            self.root / "out",
            source_path=self.source,
            workspace_root=self.workspaces,
        )
        self.assertEqual(policy.root, (self.root / "out").resolve())
        self.assertTrue(policy.session_index)

    def test_targets_and_relative_paths(self):
        policy = OutputPolicy.resolve(self.root / "out")
        task = task_artifact_target(policy, "task-abc")
        self.assertEqual(task.kind, "task")
        self.assertEqual(task.directory, policy.root / "task-abc")
        self.assertEqual(
            task.to_dict()["relativeDirectory"],
            "task-abc",
        )
        session = session_artifact_target(policy, "iter-1")
        self.assertEqual(session.kind, "session")
        self.assertEqual(session.directory, policy.root / "sessions" / "iter-1")
        self.assertEqual(
            session.to_dict()["relativeDirectory"], "sessions/iter-1"
        )
        self.assertEqual(
            policy.session_index_path("iter-1"),
            policy.root / "sessions" / "iter-1" / "index.json",
        )
        self.assertEqual(
            policy.session_latest_path("iter-1"),
            policy.root / "sessions" / "iter-1" / "latest.json",
        )

    def test_invalid_ids_are_rejected(self):
        policy = OutputPolicy.resolve(self.root / "out")
        for bad in ("../escape", "a/b", "", "bad id", ".hidden", "x" * 129):
            with self.subTest(task=bad):
                with self.assertRaises(ArtifactPolicyError):
                    policy.task_directory(bad)
        for bad in ("../escape", "a/b", "", "bad id", ".hidden", "x" * 65):
            with self.subTest(session=bad):
                with self.assertRaises(ArtifactPolicyError):
                    policy.session_directory(bad)

    def test_paths_overlap(self):
        self.assertTrue(paths_overlap(self.source, self.source / "sub"))
        self.assertTrue(paths_overlap(self.source / "sub", self.source))
        self.assertFalse(paths_overlap(self.source, self.root / "other"))


if __name__ == "__main__":
    unittest.main()
