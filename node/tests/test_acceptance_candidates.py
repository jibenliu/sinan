"""B1/T12. Replay, rework and exact export against synthetic local workspaces."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from node.storage.sqlite.store import LocalNodeStore
from node.verification.candidates import CandidateError, CandidateStore, load_for_export
from node.workspace.local import LocalWorkspaceManager


CONTRACT = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64
RUN = "run-1"


class AcceptanceCandidateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.db = self.root / "node.sqlite"
        self.source = self.root / "source"
        self.source.mkdir()
        (self.source / "nested").mkdir()
        (self.source / "nested" / "empty").mkdir()
        (self.source / "nested" / "binary").write_bytes(bytes(range(256)))
        (self.source / "app").write_text("W0")
        self.manager = LocalWorkspaceManager(self.root / "workspaces")
        self.handle = self.manager.prepare(str(self.source))
        self.work = Path(self.handle.working_copy)
        self.open_store()

    def open_store(self):
        self.store = LocalNodeStore(self.db)
        self.addCleanup(self.store.close)
        self.archive = CandidateStore(self.store, self.manager)

    def seal_first(self):
        self.archive.save_baseline(RUN, self.handle)
        (self.work / "app").write_text("candidate one")
        return self.archive.seal(RUN, self.handle, contract_digest=CONTRACT)

    def expected(self, item):
        return dict(
            contract_digest=item.contract_digest, baseline_digest=item.baseline_digest,
            candidate_digest=item.candidate_digest, workspace_rev=item.workspace_rev,
            generation=item.generation,
        )

    def export(self, item, **override):
        return load_for_export(
            self.db, self.manager.root, item.run_id, item.candidate_id,
            **(self.expected(item) | override),
        )

    def test_restart_replays_full_baseline_and_distinct_readonly_inputs(self):
        baseline = self.archive.save_baseline(RUN, self.handle)
        (self.source / "app").write_text("external change")
        (self.work / "nested" / "binary").unlink()
        (self.work / "app").write_text("new app")
        (self.work / "added").write_text("added")
        self.store.close()
        self.open_store()
        self.assertEqual(self.archive.save_baseline(RUN, self.handle), baseline)
        item = self.archive.seal(RUN, self.handle, contract_digest=CONTRACT)
        self.assertEqual((item.baseline_dir / "app").read_text(), "W0")
        self.assertEqual((baseline / "nested" / "binary").read_bytes(), bytes(range(256)))
        self.assertTrue((baseline / "nested" / "empty").is_dir())
        self.assertFalse((item.candidate_dir / "nested" / "binary").exists())
        self.assertEqual((item.candidate_dir / "added").read_text(), "added")
        self.assertNotEqual(item.candidate_dir, self.work)
        for root in (item.baseline_dir, item.candidate_dir):
            for path in [root, *root.rglob("*")]:
                self.assertEqual(path.stat().st_mode & 0o222, 0)
        self.assertEqual(
            item.binding(),
            {
                "artifactRef": item.candidate_id,
                "candidateDigest": self.manager.snapshot(self.handle)["manifestDigest"],
                "baselineDigest": self.handle.baseline_digest,
                "contractDigest": CONTRACT,
                "workspaceRev": "W1",
            },
        )
        row = self.store.get_candidate(item.candidate_id)
        self.assertNotIn(str(self.root), row["handle_json"])
        self.assertFalse(Path(row["evidence_dir"]).is_absolute())

    def test_t12_export_requires_exact_binding_and_never_uses_current_pointer(self):
        self.store.save_workspace("task-1", RUN, self.handle, now="1")
        first = self.seal_first()
        fork = self.manager.fork_candidate(first.handle, from_run_id=RUN)
        (Path(fork.working_copy) / "app").write_text("candidate two")
        self.store.save_workspace("task-1", RUN, fork, now="2")
        second = self.archive.seal(RUN, fork, contract_digest=CONTRACT)
        self.assertNotEqual(first.candidate_id, second.candidate_id)
        self.assertEqual((first.generation, second.generation), (1, 2))
        self.assertEqual(first.workspace_rev, second.workspace_rev)
        self.assertEqual(first.baseline_dir, second.baseline_dir)
        self.assertEqual(self.export(first), first)
        self.assertEqual(self.export(second), second)
        self.assertEqual((self.export(first).candidate_dir / "app").read_text(), "candidate one")
        result = self.manager.export_bundle(self.export(first).handle, from_run_id=RUN)
        self.assertEqual(result["metadata"]["candidateDigest"], first.candidate_digest)
        for field, value in [
            ("contract_digest", OTHER), ("baseline_digest", OTHER),
            ("candidate_digest", second.candidate_digest), ("workspace_rev", "W0"),
            ("generation", second.generation), ("generation", True),
        ]:
            with self.subTest(field=field), self.assertRaises(CandidateError):
                self.export(first, **{field: value})
        with self.assertRaises(CandidateError):
            self.export(replace(first, run_id="run-2"))
        with self.assertRaises(CandidateError):
            self.export(replace(first, candidate_id=second.candidate_id))
        self.assertEqual(self.export(first), first)

    def test_recovery_after_copy_before_commit_and_repeat_seal(self):
        with patch.object(self.store, "record_candidate", side_effect=sqlite3.OperationalError):
            with self.assertRaises(CandidateError):
                self.seal_first()
        self.store.close()
        self.open_store()
        first = self.archive.seal(RUN, self.handle, contract_digest=CONTRACT)
        self.assertEqual(first.generation, 1)
        self.assertEqual(self.archive.seal(RUN, self.handle, contract_digest=CONTRACT), first)
        with self.assertRaises(CandidateError):
            self.archive.seal(RUN, self.handle, contract_digest=OTHER)
        self.assertEqual(self.export(first), first)

    def test_restart_refuses_broken_seal_before_indexing_candidate(self):
        self.archive.save_baseline(RUN, self.handle)
        self.manager.seal(self.handle)
        (self.work.parent / "sealed.json").write_text("[]")
        with self.assertRaises(CandidateError):
            self.archive.seal(RUN, self.handle, contract_digest=CONTRACT)
        with self.store.transaction() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM node_candidates").fetchone()[0], 0)

    def test_same_digest_forks_allocate_distinct_generations(self):
        first = self.seal_first()
        forks = [self.manager.fork(first.handle, from_run_id=RUN) for _ in range(2)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(self.archive.seal, RUN, handle, contract_digest=CONTRACT)
                for handle in forks
            ]
            items = [first, *(future.result(timeout=10) for future in futures)]
        self.assertEqual({item.generation for item in items}, {1, 2, 3})
        self.assertEqual(len({item.candidate_id for item in items}), 3)
        self.assertEqual({item.candidate_digest for item in items}, {first.candidate_digest})

    def test_attempt_permission_boundary_and_evidence_isolation(self):
        item = self.seal_first()
        first = self.archive.attempt_dir(item, "attempt-1")
        (first / "observation.json").write_text("{}")
        self.assertEqual(self.archive.seal_evidence(item, "attempt-1"), first)
        self.assertEqual((first / "observation.json").stat().st_mode & 0o222, 0)
        self.assertEqual(first.stat().st_mode & 0o222, 0)
        second = self.archive.attempt_dir(item, "attempt-2")
        self.assertNotEqual(first, second)
        for name in ("attempt-1", "..", ".", "../escape", "/absolute", "a\\b"):
            with self.subTest(name=name), self.assertRaises(CandidateError):
                self.archive.attempt_dir(item, name)
        with self.assertRaises(CandidateError):
            self.archive.attempt_dir(replace(item, evidence_dir=self.source), "injected")
        self.assertFalse((self.source / "injected").exists())

    def test_baseline_required_before_writing_and_cannot_be_forged(self):
        with self.assertRaises(CandidateError):
            self.archive.seal(RUN, self.handle, contract_digest=CONTRACT)
        (self.work / "app").write_text("already started")
        with self.assertRaises(CandidateError):
            self.archive.save_baseline(RUN, self.handle)
        (self.work / "app").write_text("W0")
        with self.assertRaises(CandidateError):
            self.archive.save_baseline("../outside", self.handle)
        with self.assertRaises(CandidateError):
            self.archive.save_baseline(RUN, replace(self.handle, working_copy=str(self.source)))
        self.archive.save_baseline(RUN, self.handle)
        unrelated = self.manager.prepare(str(self.source))
        with self.assertRaises(CandidateError):
            self.archive.seal(RUN, unrelated, contract_digest=CONTRACT)
        self.assertFalse(self.manager.snapshot(unrelated)["sealed"])

    def test_missing_replay_is_not_recreated_from_source(self):
        item = self.seal_first()
        item.baseline_dir.parent.chmod(0o700)
        item.baseline_dir.chmod(0o700)
        item.baseline_dir.rename(item.baseline_dir.with_name("missing"))
        item.baseline_dir.parent.chmod(0o500)
        with self.assertRaises(CandidateError):
            self.archive.save_baseline(RUN, self.handle)
        with self.assertRaises(CandidateError):
            self.archive.seal(RUN, self.handle, contract_digest=CONTRACT)
        with self.assertRaises(CandidateError):
            self.export(item)

    def test_rejects_tampering_with_original_or_either_replay_even_when_readonly(self):
        item = self.seal_first()
        for root in (self.work, item.baseline_dir, item.candidate_dir):
            with self.subTest(root=root):
                path = root / "app"
                original = path.read_bytes()
                mode = path.stat().st_mode & 0o777
                path.chmod(0o600)
                path.write_bytes(b"drift")
                path.chmod(mode)
                with self.assertRaises(CandidateError):
                    self.export(item)
                path.chmod(0o600)
                path.write_bytes(original)
                path.chmod(mode)
                self.assertEqual(self.export(item), item)
        self.manager.quarantine(self.handle, "fixture")
        with self.assertRaises(CandidateError):
            self.export(item)

    def test_file_manifest_alone_cannot_hide_mode_or_empty_directory_drift(self):
        item = self.seal_first()
        app = item.candidate_dir / "app"
        original = app.stat().st_mode & 0o777
        app.chmod(original ^ 0o100)
        with self.assertRaises(CandidateError):
            self.export(item)
        app.chmod(original)
        self.assertEqual(self.export(item), item)

        parent = item.baseline_dir / "nested"
        original = parent.stat().st_mode & 0o777
        parent.chmod(0o700)
        (parent / "empty").rmdir()
        parent.chmod(original)
        with self.assertRaises(CandidateError):
            self.export(item)

    def test_archive_parent_cannot_redirect_baseline_capture(self):
        archive = self.manager.root / "acceptance"
        archive.symlink_to(self.source, target_is_directory=True)
        with self.assertRaises(CandidateError):
            self.archive.save_baseline(RUN, self.handle)
        self.assertIsNone(self.store.get_baseline(RUN))
        self.assertFalse((self.source / RUN).exists())

    def test_index_loss_and_cross_run_forks_cannot_rebind_a_candidate(self):
        item = self.seal_first()
        other = self.manager.prepare(str(self.source))
        self.archive.save_baseline("run-2", other)
        fork = self.manager.fork(item.handle, from_run_id=RUN)
        with self.assertRaises(CandidateError):
            self.archive.seal("run-2", fork, contract_digest=CONTRACT)
        self.assertFalse(self.manager.snapshot(fork)["sealed"])
        with self.store.transaction() as conn:
            conn.execute("DELETE FROM node_baselines WHERE run_id = ?", (RUN,))
        with self.assertRaises(CandidateError):
            self.export(item)

    def test_symlinks_and_hardlinks_refused_before_seal_can_change_permissions(self):
        self.archive.save_baseline(RUN, self.handle)
        outside = self.source / "app"
        original_mode = outside.stat().st_mode
        for target in (self.work / "bad", self.work.parent / "sealed.json.tmp"):
            target.symlink_to(outside)
            with self.assertRaises(CandidateError):
                self.archive.seal(RUN, self.handle, contract_digest=CONTRACT)
            target.unlink()
        os.link(outside, self.work / "hardlink")
        with self.assertRaises(CandidateError):
            self.archive.seal(RUN, self.handle, contract_digest=CONTRACT)
        self.assertEqual(outside.stat().st_mode, original_mode)
        self.assertEqual(outside.read_text(), "W0")
        self.assertFalse(self.manager.snapshot(self.handle)["sealed"])

    def test_archive_and_index_cannot_redirect_reads(self):
        item = self.seal_first()
        retained = item.evidence_dir.with_name("original")
        item.evidence_dir.rename(retained)
        item.evidence_dir.symlink_to(self.source, target_is_directory=True)
        with self.assertRaises(CandidateError):
            self.archive.attempt_dir(item, "attempt-1")
        self.assertFalse((self.source / "attempt-1").exists())
        item.evidence_dir.unlink()
        retained.rename(item.evidence_dir)
        with self.store.transaction() as conn:
            conn.execute("UPDATE node_candidates SET evidence_dir = '../outside'")
        with self.assertRaises(CandidateError):
            self.export(item)

    def test_legacy_store_export_does_not_upgrade_but_node_open_is_additive(self):
        legacy = self.root / "legacy.sqlite"
        conn = sqlite3.connect(legacy)
        self.addCleanup(conn.close)
        conn.executescript("""
            CREATE TABLE node_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO node_meta VALUES ('cursor', 'cursor-1');
            CREATE TABLE node_approvals(approval_id TEXT PRIMARY KEY);
        """)
        item = self.seal_first()
        before = legacy.read_bytes()
        with self.assertRaises(CandidateError):
            load_for_export(legacy, self.manager.root, RUN, item.candidate_id, **self.expected(item))
        self.assertEqual(before, legacy.read_bytes())
        store = LocalNodeStore(legacy)
        self.addCleanup(store.close)
        self.assertEqual(store.get_meta("cursor"), "cursor-1")
        self.assertIsNone(store.get_candidate(item.candidate_id))
        columns = {row[1] for row in conn.execute("PRAGMA table_info(node_approvals)")}
        self.assertIn("decision_reason", columns)
