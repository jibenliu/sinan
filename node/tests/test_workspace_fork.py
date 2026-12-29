"""Workspace candidate fork tests for same-node run takeover (task-74)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from node.core.ports.workspace import WorkspaceHandle
from node.workspace import (
    LocalWorkspaceManager,
    WorkspaceError,
    WorkspaceModifiedAfterSeal,
    WorkspaceNotFound,
    WorkspaceQuarantined,
)


def file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class WorkspaceForkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.boundary = Path(self.temporary.name)
        self.repo = self.boundary / "repo"
        (self.repo / "sub").mkdir(parents=True)
        (self.repo / ".git").mkdir()
        (self.repo / "a.txt").write_text("one\n", encoding="utf-8")
        (self.repo / "sub" / "b.txt").write_text("two\n", encoding="utf-8")
        (self.repo / ".git" / "config").write_text(
            "source-only\n",
            encoding="utf-8",
        )
        self.root = self.boundary / "workspaces"
        self.manager = LocalWorkspaceManager(self.root)

    def _modified_prior(self) -> WorkspaceHandle:
        handle = self.manager.prepare(str(self.repo), base_ref="main")
        work = Path(handle.working_copy)
        (work / "a.txt").write_text("one-candidate\n", encoding="utf-8")
        (work / "c.txt").write_text("added\n", encoding="utf-8")
        (work / "sub" / "b.txt").unlink()
        return handle

    def _workspace_dirs(self) -> list[str]:
        if not self.root.exists():
            return []
        return sorted(path.name for path in self.root.iterdir())

    def test_fork_preserves_candidate_edits_and_original_baseline(self) -> None:
        prior = self._modified_prior()
        prior_work = Path(prior.working_copy)
        prior_snapshot = self.manager.snapshot(prior)
        prior_diff = self.manager.diff(prior)
        prior_baseline = self.manager.baseline_snapshot(prior)
        prior_meta = json.loads(
            (self.root / prior.workspace_id / "meta.json").read_text(
                encoding="utf-8"
            )
        )
        prior_content = {
            "a": file_digest(prior_work / "a.txt"),
            "c": file_digest(prior_work / "c.txt"),
        }
        source_before = {
            "a": file_digest(self.repo / "a.txt"),
            "b": file_digest(self.repo / "sub" / "b.txt"),
            "config": file_digest(self.repo / ".git" / "config"),
        }

        fork = self.manager.fork_candidate(prior, from_run_id="run-1")
        fork_work = Path(fork.working_copy)

        self.assertNotEqual(fork.workspace_id, prior.workspace_id)
        self.assertNotEqual(fork_work.resolve(), prior_work.resolve())
        self.assertEqual(fork.workspace_rev, "W1")
        self.assertEqual(fork.baseline_digest, prior.baseline_digest)
        self.assertEqual(fork.base_ref, "main")
        self.assertEqual(fork.source_path, prior.source_path)
        self.assertEqual(
            self.manager.baseline_snapshot(fork),
            prior_baseline,
        )
        fork_snapshot = self.manager.snapshot(fork)
        self.assertEqual(fork_snapshot["workspaceRev"], "W1")
        self.assertEqual(
            fork_snapshot["manifestDigest"],
            prior_snapshot["manifestDigest"],
        )
        self.assertEqual(
            fork_snapshot["baselineDigest"],
            prior.baseline_digest,
        )
        self.assertEqual(self.manager.diff(fork), {
            **prior_diff,
            "workspaceId": fork.workspace_id,
        })
        self.assertEqual(
            (fork_work / "a.txt").read_text(encoding="utf-8"),
            "one-candidate\n",
        )
        self.assertEqual(
            (fork_work / "c.txt").read_text(encoding="utf-8"),
            "added\n",
        )
        self.assertFalse((fork_work / "sub" / "b.txt").exists())
        self.assertFalse((fork_work / ".git").exists())

        fork_meta = json.loads(
            (self.root / fork.workspace_id / "meta.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertFalse(fork_meta["sealed"])
        self.assertFalse(fork_meta["quarantined"])
        self.assertEqual(fork_meta["workspaceRev"], "W1")
        self.assertEqual(
            fork_meta["baselineDigest"],
            prior.baseline_digest,
        )
        self.assertEqual(
            fork_meta["forkedFromWorkspaceId"],
            prior.workspace_id,
        )
        self.assertEqual(fork_meta["forkedFromRunId"], "run-1")
        self.assertEqual(fork_meta["sourcePath"], prior_meta["sourcePath"])
        self.assertEqual(fork_meta["baseRef"], "main")
        self.assertEqual(fork_meta["exclude"], prior_meta["exclude"])

        # The prior workspace and source repository are only read.
        self.assertEqual(
            self.manager.snapshot(prior)["manifestDigest"],
            prior_snapshot["manifestDigest"],
        )
        self.assertEqual(
            self.manager.diff(prior),
            prior_diff,
        )
        self.assertEqual(
            file_digest(prior_work / "a.txt"),
            prior_content["a"],
        )
        self.assertEqual(
            file_digest(prior_work / "c.txt"),
            prior_content["c"],
        )
        self.assertEqual(
            {
                "a": file_digest(self.repo / "a.txt"),
                "b": file_digest(self.repo / "sub" / "b.txt"),
                "config": file_digest(self.repo / ".git" / "config"),
            },
            source_before,
        )

        # The fork is writable and edits there never leak into the prior.
        (fork_work / "a.txt").write_text("run2\n", encoding="utf-8")
        self.assertEqual(
            (fork_work / "a.txt").read_text(encoding="utf-8"),
            "run2\n",
        )
        self.assertEqual(
            (prior_work / "a.txt").read_text(encoding="utf-8"),
            "one-candidate\n",
        )
        self.assertNotEqual(
            self.manager.snapshot(fork)["manifestDigest"],
            prior_snapshot["manifestDigest"],
        )
        self.assertEqual(self.manager.observe_revision(prior), "W1")

    def test_fork_unmodified_workspace_stays_w0_and_metadata_is_stable(self) -> None:
        prior = self.manager.prepare(str(self.repo), base_ref="main")
        first = self.manager.fork_candidate(prior, from_run_id="run-1")
        second = self.manager.fork(prior, from_run_id="run-1")

        self.assertNotEqual(first.workspace_id, second.workspace_id)
        for fork in (first, second):
            self.assertEqual(fork.workspace_rev, "W0")
            self.assertEqual(fork.baseline_digest, prior.baseline_digest)
            self.assertEqual(
                self.manager.snapshot(fork)["manifestDigest"],
                prior.baseline_digest,
            )
            self.assertEqual(self.manager.diff(fork)["changes"], [])
            meta = json.loads(
                (self.root / fork.workspace_id / "meta.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(meta["sourcePath"], str(self.repo.resolve()))
            self.assertEqual(meta["baseRef"], "main")
            self.assertEqual(meta["workspaceRev"], "W0")
            self.assertFalse(meta["sealed"])

        first_meta = json.loads(
            (self.root / first.workspace_id / "meta.json").read_text(
                encoding="utf-8"
            )
        )
        second_meta = json.loads(
            (self.root / second.workspace_id / "meta.json").read_text(
                encoding="utf-8"
            )
        )
        for key in (
            "sourcePath",
            "baseRef",
            "exclude",
            "workspaceRev",
            "baselineDigest",
            "forkedFromWorkspaceId",
            "forkedFromRunId",
            "sealed",
            "quarantined",
        ):
            self.assertEqual(first_meta[key], second_meta[key])

    def test_fork_of_sealed_prior_reopens_only_the_copy(self) -> None:
        prior = self.manager.prepare(str(self.repo))
        work = Path(prior.working_copy)
        (work / "a.txt").write_text("sealed-candidate\n", encoding="utf-8")
        self.manager.seal(prior)
        prior_snapshot = self.manager.snapshot(prior)
        prior_meta_before = (
            self.root / prior.workspace_id / "meta.json"
        ).read_text(encoding="utf-8")

        fork = self.manager.fork_candidate(prior, from_run_id="run-1")
        fork_work = Path(fork.working_copy)
        self.assertEqual(fork.workspace_rev, "W1")
        self.assertEqual(
            self.manager.snapshot(fork)["manifestDigest"],
            prior_snapshot["manifestDigest"],
        )
        self.assertFalse(self.manager.snapshot(fork)["sealed"])
        self.assertTrue(os.access(fork_work / "a.txt", os.W_OK))
        (fork_work / "a.txt").write_text("run-2-write\n", encoding="utf-8")
        self.assertEqual(
            (fork_work / "a.txt").read_text(encoding="utf-8"),
            "run-2-write\n",
        )
        self.assertEqual(
            (work / "a.txt").read_text(encoding="utf-8"),
            "sealed-candidate\n",
        )
        self.assertEqual(
            self.manager.snapshot(prior)["manifestDigest"],
            prior_snapshot["manifestDigest"],
        )
        self.assertEqual(
            (self.root / prior.workspace_id / "meta.json").read_text(
                encoding="utf-8"
            ),
            prior_meta_before,
        )

    def test_fork_refuses_missing_quarantined_symlink_and_tampered_prior(self) -> None:
        # Missing workspace id / directory / baseline.
        with self.assertRaises(WorkspaceNotFound):
            self.manager.fork("ws-does-not-exist")
        with self.assertRaises(WorkspaceNotFound):
            self.manager.fork_candidate(
                WorkspaceHandle(
                    workspace_id="../escape",
                    source_path=str(self.repo),
                    working_copy="",
                    base_ref=None,
                    workspace_rev="W0",
                    baseline_digest="sha256:x",
                )
            )

        missing = self.manager.prepare(str(self.repo))
        shutil.rmtree(self.root / missing.workspace_id)
        with self.assertRaises(WorkspaceNotFound):
            self.manager.fork_candidate(missing)

        no_baseline = self.manager.prepare(str(self.repo))
        (self.root / no_baseline.workspace_id / "baseline.json").unlink()
        with self.assertRaises(WorkspaceNotFound):
            self.manager.fork_candidate(no_baseline)

        quarantined = self.manager.prepare(str(self.repo))
        self.manager.quarantine(quarantined, "earlier guard violation")
        before = self._workspace_dirs()
        with self.assertRaises(WorkspaceQuarantined) as caught:
            self.manager.fork_candidate(quarantined)
        self.assertIn("quarantined", str(caught.exception))
        self.assertEqual(self._workspace_dirs(), before)

        symlinked = self.manager.prepare(str(self.repo))
        os.symlink(
            Path(symlinked.working_copy) / "a.txt",
            Path(symlinked.working_copy) / "link.txt",
        )
        before = self._workspace_dirs()
        with self.assertRaises(WorkspaceError):
            self.manager.fork_candidate(symlinked)
        self.assertEqual(self._workspace_dirs(), before)

        tampered = self.manager.prepare(str(self.repo))
        work = Path(tampered.working_copy)
        (work / "a.txt").write_text("candidate\n", encoding="utf-8")
        self.manager.seal(tampered)
        os.chmod(work / "a.txt", 0o644)
        (work / "a.txt").write_text("tampered\n", encoding="utf-8")
        before = self._workspace_dirs()
        with self.assertRaises(WorkspaceModifiedAfterSeal):
            self.manager.fork_candidate(tampered)
        self.assertEqual(self._workspace_dirs(), before)

        bad_baseline = self.manager.prepare(str(self.repo))
        baseline_path = self.root / bad_baseline.workspace_id / "baseline.json"
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        baseline[0]["sha256"] = "sha256:" + "0" * 64
        baseline_path.write_text(json.dumps(baseline), encoding="utf-8")
        before = self._workspace_dirs()
        with self.assertRaises(WorkspaceError):
            self.manager.fork_candidate(bad_baseline)
        self.assertEqual(self._workspace_dirs(), before)

        traversal = self.manager.prepare(str(self.repo))
        traversal_path = self.root / traversal.workspace_id / "baseline.json"
        payload = json.loads(traversal_path.read_text(encoding="utf-8"))
        payload[0]["path"] = "../escape.txt"
        traversal_path.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaises(WorkspaceError):
            self.manager.fork_candidate(traversal)

    def test_fork_accepts_prior_workspace_id_and_alias(self) -> None:
        prior = self._modified_prior()
        by_id = self.manager.fork(prior.workspace_id, from_run_id="run-1")
        by_handle = self.manager.fork_candidate(prior, from_run_id="run-2")
        for fork in (by_id, by_handle):
            self.assertEqual(fork.workspace_rev, "W1")
            self.assertEqual(fork.baseline_digest, prior.baseline_digest)
            self.assertEqual(
                self.manager.snapshot(fork)["manifestDigest"],
                self.manager.snapshot(prior)["manifestDigest"],
            )
        self.assertEqual(
            json.loads(
                (self.root / by_id.workspace_id / "meta.json").read_text(
                    encoding="utf-8"
                )
            )["forkedFromRunId"],
            "run-1",
        )
        self.assertEqual(
            json.loads(
                (self.root / by_handle.workspace_id / "meta.json").read_text(
                    encoding="utf-8"
                )
            )["forkedFromRunId"],
            "run-2",
        )


if __name__ == "__main__":
    unittest.main()
