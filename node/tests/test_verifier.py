import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from node.core.application.verifier import (
    AssertionSpec,
    DeterministicVerifier,
    load_assertion_pack,
)
from node.workspace import LocalWorkspaceManager


T42_PACKS = Path(__file__).resolve().parents[2] / "quality/fixtures/t42/acceptance"


def sha256_file(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


class DeterministicVerifierTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        (self.repo / "allowed.txt").write_text("old", encoding="utf-8")
        (self.repo / "protected.txt").write_text("keep", encoding="utf-8")
        self.manager = LocalWorkspaceManager(self.root / "workspaces")
        self.handle = self.manager.prepare(str(self.repo))
        work = Path(self.handle.working_copy)
        (work / "allowed.txt").write_text("new", encoding="utf-8")
        self.verifier = DeterministicVerifier(self.manager)

    def test_starter_requires_a_real_change_but_general_scope_is_backward_compatible(self):
        required = AssertionSpec("CHECK", "path_scope", expected=["allowed.txt"], parameters={"requireChange": True})
        self.assertTrue(self.verifier.verify(self.handle, [required]).all_pass)
        (Path(self.handle.working_copy) / "allowed.txt").write_text("old")
        row = self.verifier.verify(self.handle, [required]).assertion_results[0]
        self.assertEqual((row["status"], row["actual"]), ("FAIL", {"reasonCode": "NO_CHANGES"}))
        legacy = AssertionSpec("CHECK", "path_scope", expected=["allowed.txt"])
        self.assertTrue(self.verifier.verify(self.handle, [legacy]).all_pass)

    def test_protected_directory_covers_descendants_but_not_siblings(self):
        work = Path(self.handle.working_copy)
        (work / "tests-other").mkdir()
        (work / "tests-other/x").write_text("ok")
        protected = [AssertionSpec("AC01", "no_path_changes", expected=["tests/", "protected.txt"])]
        self.assertTrue(self.verifier.verify(self.handle, protected).all_pass)
        (work / "tests/nested").mkdir(parents=True)
        (work / "tests/nested/x").write_text("edited")
        self.assertEqual(self.verifier.verify(self.handle, protected).failing_assertion_ids, ["AC01"])
        (work / "tests/nested/x").unlink()
        (work / "protected.txt").unlink()
        self.assertEqual(self.verifier.verify(self.handle, protected).failing_assertion_ids, ["AC01"])

    def test_static_assertions_produce_bundle_ready_results(self):
        work = Path(self.handle.working_copy)
        snapshot = self.manager.snapshot(self.handle)
        specs = [
            AssertionSpec(
                "AC01",
                "file_sha256",
                path="allowed.txt",
                expected=sha256_file(work / "allowed.txt"),
            ),
            AssertionSpec(
                "AC02",
                "file_contains",
                path="allowed.txt",
                expected="new",
            ),
            AssertionSpec("AC03", "file_not_modified", path="protected.txt"),
            AssertionSpec("AC04", "path_scope", expected=["allowed.txt"]),
            AssertionSpec(
                "AC05",
                "no_path_changes",
                expected=["protected.txt"],
            ),
            AssertionSpec("AC06", "workspace_rev", expected="W1"),
            AssertionSpec(
                "AC07",
                "manifest_digest",
                expected=snapshot["manifestDigest"],
            ),
        ]
        report = self.verifier.verify(self.handle, specs)
        self.assertTrue(report.all_pass)
        self.assertFalse(report.has_unknown)
        self.assertEqual(report.failing_assertion_ids, [])
        self.assertEqual(len(report.assertion_results), 7)
        for result in report.assertion_results:
            self.assertEqual(result["source"], "INDEPENDENT_VERIFIER")
            self.assertEqual(result["verifierVersion"], "verifier@1.0.0")
            self.assertTrue(result["inputsDigest"].startswith("sha256:"))
            self.assertTrue(result["evidenceRef"].startswith("verifier:"))
        self.assertTrue(report.report_digest.startswith("sha256:"))

        failing = self.verifier.verify(
            self.handle,
            [
                AssertionSpec(
                    "AC01",
                    "file_sha256",
                    path="allowed.txt",
                    expected="sha256:wrong",
                )
            ],
        )
        self.assertFalse(failing.all_pass)
        self.assertEqual(failing.failing_assertion_ids, ["AC01"])

    def test_counterfactual_mutation_must_trigger_failure(self):
        specs = [
            AssertionSpec("AC03", "file_not_modified", path="protected.txt"),
            AssertionSpec("AC04", "path_scope", expected=["allowed.txt"]),
        ]

        def mutate_protected(work: Path) -> None:
            (work / "protected.txt").write_text("tampered", encoding="utf-8")

        triggered = self.verifier.counterfactual_check(
            self.handle,
            specs,
            mutate_protected,
        )
        self.assertTrue(triggered.triggered)
        self.assertIn("AC03", triggered.failing_assertion_ids)

        def no_op(_work: Path) -> None:
            return

        not_triggered = self.verifier.counterfactual_check(
            self.handle,
            specs,
            no_op,
        )
        self.assertFalse(not_triggered.triggered)

    def test_unknown_assertion_kind_is_not_silently_passed(self):
        report = self.verifier.verify(
            self.handle,
            [AssertionSpec("AC99", "unsupported_kind")],
        )
        self.assertFalse(report.all_pass)
        self.assertTrue(report.has_unknown)
        self.assertEqual(report.assertion_results[0]["status"], "UNKNOWN")

    def test_t42_ac08_pack_checks_scope_and_protected_files(self):
        t42_repo = self.root / "t42-repo"
        for relative in (
            "web/index.html",
            "ac/timeline_query.py",
            "platform_app.py",
            "ac/store.py",
            "ac/engine.py",
        ):
            path = t42_repo / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"baseline {relative}", encoding="utf-8")
        manager = LocalWorkspaceManager(self.root / "t42-workspaces")
        pack = load_assertion_pack(T42_PACKS / "ac08-scope.json")
        handle = manager.prepare(str(t42_repo))
        work = Path(handle.working_copy)
        (work / "web/index.html").write_text("changed", encoding="utf-8")
        (work / "platform_app.py").write_text(
            "route-added",
            encoding="utf-8",
        )
        report = DeterministicVerifier(manager).verify(handle, pack)
        self.assertTrue(report.all_pass)

        tampered_handle = manager.prepare(str(t42_repo))
        (Path(tampered_handle.working_copy) / "ac/store.py").write_text(
            "tampered",
            encoding="utf-8",
        )
        tampered = DeterministicVerifier(manager).verify(
            tampered_handle,
            pack,
        )
        self.assertFalse(tampered.all_pass)
        self.assertIn("AC08", tampered.failing_assertion_ids)
        self.assertIn("AC08-PROTECTED", tampered.failing_assertion_ids)
        self.assertIn(
            "AC08-STORE-UNCHANGED",
            tampered.failing_assertion_ids,
        )

    def test_t42_ac02_and_ac04_packs_consume_target_observation(self):
        observation_repo = self.root / "observation-repo"
        observation_repo.mkdir()
        manager = LocalWorkspaceManager(self.root / "observation-workspaces")
        handle = manager.prepare(str(observation_repo))
        work = Path(handle.working_copy)
        (work / "evidence").mkdir()
        observation = {
            "expected": {
                "executionOrder": [1, 4, 6, 9, 11, 14],
                "auditOrder": [2, 3, 6],
                "failed": [11],
                "approvalAuditOrder": [6],
                "noApprovalTasks": ["F8"],
            }
        }
        observation_path = work / "evidence" / "t42-observation.json"
        observation_path.write_text(
            json.dumps(observation),
            encoding="utf-8",
        )
        verifier = DeterministicVerifier(manager)
        for name in ("ac02-order.json", "ac04-filter.json"):
            report = verifier.verify(
                handle,
                load_assertion_pack(T42_PACKS / name),
            )
            self.assertTrue(report.all_pass, name)

        observation["expected"]["executionOrder"] = [1, 4, 6, 9, 11]
        observation_path.write_text(
            json.dumps(observation),
            encoding="utf-8",
        )
        failing = verifier.verify(
            handle,
            load_assertion_pack(T42_PACKS / "ac02-order.json"),
        )
        self.assertFalse(failing.all_pass)
        self.assertEqual(
            failing.failing_assertion_ids,
            ["AC02"],
        )

    def test_t42_all_acceptance_packs_are_loadable_and_pass(self):
        repo = self.root / "t42-all"
        for relative in (
            "web/index.html",
            "ac/timeline_query.py",
            "platform_app.py",
            "ac/store.py",
            "ac/engine.py",
        ):
            path = repo / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"baseline {relative}", encoding="utf-8")
        observation = {
            "expected": {
                "executionOrder": [1, 4, 6, 9, 11, 14],
                "auditOrder": [2, 3, 6],
                "failed": [11],
                "approvalAuditOrder": [6],
                "noApprovalTasks": ["F8"],
                "authorizedTaskIds": ["F7"],
                "unauthorizedTaskIds": [],
                "crossTaskCursorRejected": True,
                "crossTaskLeak": False,
                "callAssociations": [
                    {
                        "callRef": 4,
                        "resultRef": 6,
                        "status": "returned",
                    },
                    {
                        "callRef": 9,
                        "resultRef": 11,
                        "status": "failed",
                    },
                ],
                "orphanResultCount": 0,
                "pendingCallCount": 0,
                "page1": [1, 4],
                "page2": [6, 9],
                "page3": [11, 14],
                "page4": [15],
                "snapshotWithoutNewEvent": [1, 4, 6, 9, 11, 14],
                "refreshedIncludesNewEvent": True,
                "emptyTaskState": "EMPTY",
                "unknownTimeLabel": "UNKNOWN",
                "unknownToolLabel": "UNKNOWN",
                "preservesRelativeNumbers": True,
                "readOnlyUnchanged": True,
                "writeRequestCount": 0,
                "tableSchemaUnchanged": True,
                "regressionFailures": 0,
                "narrowScreenUsable": True,
                "detailNavigationUsable": True,
                "filterAndEmptyStateUsable": True,
            }
        }
        evidence = repo / "evidence" / "t42-observation.json"
        evidence.parent.mkdir(parents=True, exist_ok=True)
        evidence.write_text(json.dumps(observation), encoding="utf-8")
        manager = LocalWorkspaceManager(self.root / "t42-all-workspaces")
        handle = manager.prepare(str(repo))
        (Path(handle.working_copy) / "web/index.html").write_text(
            "changed",
            encoding="utf-8",
        )
        pack_names = (
            "ac01-access.json",
            "ac02-order.json",
            "ac03-calls.json",
            "ac04-filter.json",
            "ac05-pagination.json",
            "ac06-old-data.json",
            "ac07-read-only.json",
            "ac08-scope.json",
            "ac09-delivery.json",
        )
        verifier = DeterministicVerifier(manager)
        primary_ids = set()
        for name in pack_names:
            report = verifier.verify(
                handle,
                load_assertion_pack(T42_PACKS / name),
            )
            self.assertTrue(report.all_pass, name)
            primary_ids.update(
                result["assertionId"]
                for result in report.assertion_results
            )
        self.assertTrue(
            {f"AC{index:02d}" for index in range(1, 10)}.issubset(
                primary_ids
            )
        )
