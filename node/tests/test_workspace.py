import hashlib
import os
import stat
import tempfile
import unittest
from pathlib import Path

from node.workspace import (
    LocalWorkspaceManager,
    WorkspaceError,
    WorkspaceModifiedAfterSeal,
    WorkspaceQuarantined,
)


def file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class WorkspaceManagerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.boundary = Path(self.temporary.name)
        self.repo = self.boundary / "repo"
        (self.repo / "sub").mkdir(parents=True)
        (self.repo / ".git").mkdir()
        (self.repo / "a.txt").write_text("one", encoding="utf-8")
        (self.repo / "sub" / "b.txt").write_text("two", encoding="utf-8")
        (self.repo / ".git" / "config").write_text(
            "source-only",
            encoding="utf-8",
        )
        self.manager = LocalWorkspaceManager(self.boundary / "workspaces")

    def test_prepare_copies_without_writing_source(self):
        before = {
            "a": file_digest(self.repo / "a.txt"),
            "b": file_digest(self.repo / "sub" / "b.txt"),
            "config": file_digest(self.repo / ".git" / "config"),
        }
        handle = self.manager.prepare(str(self.repo), base_ref="main")
        work = Path(handle.working_copy)

        self.assertNotEqual(work.resolve(), self.repo.resolve())
        self.assertEqual(handle.workspace_rev, "W0")
        self.assertTrue(handle.baseline_digest.startswith("sha256:"))
        self.assertFalse((work / ".git").exists())
        self.assertEqual((work / "a.txt").read_text(encoding="utf-8"), "one")
        after = {
            "a": file_digest(self.repo / "a.txt"),
            "b": file_digest(self.repo / "sub" / "b.txt"),
            "config": file_digest(self.repo / ".git" / "config"),
        }
        self.assertEqual(before, after)

        snapshot = self.manager.snapshot(handle)
        self.assertEqual(snapshot["workspaceRev"], "W0")
        self.assertEqual(snapshot["manifestDigest"], handle.baseline_digest)
        self.assertEqual(
            [entry["path"] for entry in snapshot["files"]],
            ["a.txt", "sub/b.txt"],
        )

    def test_diff_tracks_added_modified_and_deleted_files(self):
        handle = self.manager.prepare(str(self.repo))
        work = Path(handle.working_copy)
        (work / "a.txt").write_text("changed", encoding="utf-8")
        (work / "c.txt").write_text("three", encoding="utf-8")
        (work / "sub" / "b.txt").unlink()

        self.assertEqual(self.manager.observe_revision(handle), "W1")
        difference = self.manager.diff(handle)
        self.assertEqual(difference["added"], ["c.txt"])
        self.assertEqual(difference["modified"], ["a.txt"])
        self.assertEqual(difference["deleted"], ["sub/b.txt"])
        self.assertTrue(difference["changeDigest"].startswith("sha256:"))
        self.assertEqual(
            {change["kind"] for change in difference["changes"]},
            {"added", "modified", "deleted"},
        )

        snapshot = self.manager.snapshot(handle)
        self.assertEqual(snapshot["workspaceRev"], "W1")
        self.assertNotEqual(snapshot["manifestDigest"], handle.baseline_digest)

    def test_seal_freezes_candidate_and_detects_tamper(self):
        handle = self.manager.prepare(str(self.repo))
        work = Path(handle.working_copy)
        (work / "a.txt").write_text("changed", encoding="utf-8")

        sealed = self.manager.seal(handle)
        self.assertTrue(sealed["sealed"])
        self.assertEqual(sealed["workspaceRev"], "W1")
        self.assertEqual(
            stat.S_IMODE((work / "a.txt").stat().st_mode) & 0o222,
            0,
        )
        self.assertTrue(self.manager.snapshot(handle)["sealed"])

        os.chmod(work / "a.txt", 0o644)
        (work / "a.txt").write_text("tampered", encoding="utf-8")
        with self.assertRaises(WorkspaceModifiedAfterSeal):
            self.manager.snapshot(handle)
        with self.assertRaises(WorkspaceModifiedAfterSeal):
            self.manager.seal(handle)

    def test_quarantine_blocks_seal_and_keeps_evidence(self):
        handle = self.manager.prepare(str(self.repo))
        result = self.manager.quarantine(handle, "unexpected workspace change")
        self.assertTrue(result["quarantined"])
        marker = (
            self.manager.root
            / handle.workspace_id
            / "QUARANTINE.json"
        )
        self.assertTrue(marker.is_file())
        self.assertTrue(self.manager.snapshot(handle)["quarantined"])
        with self.assertRaises(WorkspaceQuarantined):
            self.manager.seal(handle)

    def test_source_symlink_is_rejected(self):
        os.symlink(self.repo / "a.txt", self.repo / "link.txt")
        with self.assertRaises(WorkspaceError):
            self.manager.prepare(str(self.repo))

    def test_source_and_workspace_root_overlap_is_rejected(self):
        nested_manager = LocalWorkspaceManager(self.repo / "workspaces")
        with self.assertRaises(WorkspaceError):
            nested_manager.prepare(str(self.repo))

        container_manager = LocalWorkspaceManager(self.boundary / "container")
        nested_repo = self.boundary / "container" / "repo"
        nested_repo.mkdir(parents=True)
        (nested_repo / "x.txt").write_text("x", encoding="utf-8")
        with self.assertRaises(WorkspaceError):
            container_manager.prepare(str(nested_repo))

