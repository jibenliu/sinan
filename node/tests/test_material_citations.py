"""Material snapshot citations: Goal sourceRefs -> node verifier -> evidence."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path

from node.adapters.sync import CoordinatorHttpClient
from node.core.application.verifier import AssertionSpec, DeterministicVerifier
from node.core.ports.harness import HarnessGuardProfile, HarnessResult
from node.runner import NodeRunner, goal_material_refs
from node.storage.sqlite.store import LocalNodeStore
from node.workspace import LocalWorkspaceManager
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import (
    create_task,
    goal_with_acceptance_refs,
    make_service,
)

M1 = "material:0123456789abcdef"
M2 = "material:fedcba9876543210"
D1 = "sha256:" + "a" * 64 + " docs/spec.md"
D2 = "sha256:" + "b" * 64 + " https://example.test/guide"
ANALYSIS = f"""# Analysis

## Conclusion

Use read-only snapshots.

## Evidence

- [{M1}] docs/spec.md
- [{M2}] https://example.test/guide
"""


class MaterialCitationVerifierTests(unittest.TestCase):
    def _report(self, text: str | None, goal_materials):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            (repo / "README.md").parent.mkdir()
            (repo / "README.md").write_text("baseline", encoding="utf-8")
            manager = LocalWorkspaceManager(root / "workspaces")
            handle = manager.prepare(str(repo))
            if text is not None:
                path = Path(handle.working_copy) / "docs" / "analysis.md"
                path.parent.mkdir(parents=True)
                path.write_text(text, encoding="utf-8")
            report = DeterministicVerifier(manager).verify(
                handle,
                [AssertionSpec("AC01", "material_citations", path="docs/analysis.md")],
                goal_materials=goal_materials,
            )
            return report.assertion_results[0]

    def test_all_goal_materials_are_cited(self):
        row = self._report(ANALYSIS, [M1, M2])
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(row["actual"]["materialRefs"], [M1, M2])
        self.assertEqual(row["actual"]["cited"], [M1, M2])
        self.assertEqual(row["actual"]["missing"], [])
        self.assertEqual(row["actual"]["unknown"], [])

    def test_missing_or_unknown_materials_fail(self):
        missing = self._report(f"# Analysis\n\nOnly {M1}\n", [M1, M2])
        self.assertEqual(missing["status"], "FAIL")
        self.assertEqual(missing["actual"]["missing"], [M2])
        self.assertEqual(missing["actual"]["unknown"], [])

        unknown = self._report(
            f"# Analysis\n\n{M1} {M2} material:ffffffffffffffff\n", [M1, M2]
        )
        self.assertEqual(unknown["status"], "FAIL")
        self.assertEqual(unknown["actual"]["missing"], [])
        self.assertEqual(unknown["actual"]["unknown"], ["material:ffffffffffffffff"])

    def test_no_goal_materials_requires_no_fabricated_ids(self):
        clean = self._report("# Analysis\n\nNo attachments.\n", [])
        self.assertEqual(clean["status"], "PASS")
        fabricated = self._report(f"# Analysis\n\n{M1}\n", [])
        self.assertEqual(fabricated["status"], "FAIL")
        self.assertEqual(fabricated["actual"]["unknown"], [M1])

    def test_missing_document_fails(self):
        row = self._report(None, [M1])
        self.assertEqual(row["status"], "FAIL")
        self.assertEqual(row["actual"]["missing"], [M1])

    def test_goal_material_refs_reads_source_refs(self):
        goal = {
            "sourceRefs": [
                {"ref": "requirement", "locator": "p1"},
                {"ref": M1, "locator": D1},
                "material:aaaaaaaaaaaaaaaa",
                {"ref": M1, "locator": "duplicate"},
            ]
        }
        self.assertEqual(
            goal_material_refs(goal),
            [M1, "material:aaaaaaaaaaaaaaaa"],
        )
        self.assertEqual(goal_material_refs(None), [])


class DocHarness:
    def __init__(self):
        self.kinds = []
        self.text = ANALYSIS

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
            path = Path(workspace.working_copy) / "docs" / "analysis.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(self.text, encoding="utf-8")
        return HarnessResult(
            status="APPLIED",
            native_ref=f"turn-{len(self.kinds)}",
            observed_at="2026-12-22T09:00:00Z",
        )


class MaterialCitationNodeRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        (self.repo / "README.md").write_text("baseline", encoding="utf-8")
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
        self.harness = DocHarness()
        self.runner = NodeRunner(
            coordinator=CoordinatorHttpClient(f"http://{host}:{port}", node_id="N3"),
            node_id="N3",
            capability_ref="K1",
            workspace_source=str(self.repo),
            workspace_root=str(self.root / "workspaces"),
            store=self.local_store,
            harness=self.harness,
            assertion_specs=[
                AssertionSpec(
                    "AC01",
                    "material_citations",
                    path="docs/analysis.md",
                )
            ],
            output_dir=self.root / "out",
            clock=self.clock.now,
            poll_seconds=0,
        )
        self.addCleanup(self.runner.close)
        goal = goal_with_acceptance_refs("AC01")
        goal["instructionRef"] = "Write docs/analysis.md and cite the reference materials."
        goal["allow"] = [
            {
                **goal["allow"][0],
                "clauseId": "C-ALLOW-1",
                "objectRef": "path:docs/analysis.md",
                "conditions": ["only inside the isolated workspace"],
            }
        ]
        goal["deny"] = []
        goal["sourceRefs"] = [
            {"ref": "requirement", "locator": "p1"},
            {"ref": M1, "locator": D1},
            {"ref": M2, "locator": D2},
        ]
        self.created = create_task(self.service, goal=goal)

    def test_goal_material_refs_reach_evidence_and_pass(self):
        self.runner.step()
        task = self.service.get_task("task-1")
        correction = task["approvals"][0]
        self.service.decide_approval(
            approval_id=correction["approvalId"],
            choice="CORRECT",
            expected_task_rev=int(correction["taskRev"]),
            expected_approval_rev=int(correction["approvalRev"]),
            bound_digest=correction["boundDigest"],
            actor="actor:U7",
            idempotency_key="material-correct-1",
        )
        self.runner.step()
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "AWAITING_ACCEPTANCE")
        self.assertEqual(
            [item["ref"] for item in task["goal"]["sourceRefs"]],
            ["requirement", M1, M2],
        )
        bundle = self.service.list_evidence_bundles("task-1", actor="actor:U7")[
            "bundles"
        ][0]
        self.assertTrue(bundle["acceptanceEligible"])
        row = bundle["assertions"][0]
        self.assertEqual(row["assertionId"], "AC01")
        self.assertEqual(row["status"], "PASS")
        self.assertIn(M1, row["actual"])
        self.assertIn(M2, row["actual"])

        final = next(a for a in task["approvals"] if a["kind"] == "FINAL")
        self.service.decide_approval(
            approval_id=final["approvalId"],
            choice="ACCEPT",
            expected_task_rev=int(final["taskRev"]),
            expected_approval_rev=int(final["approvalRev"]),
            bound_digest=final["boundDigest"],
            actor="actor:U7",
            idempotency_key="material-final-1",
        )
        self.assertEqual(self.service.get_task("task-1")["phase"], "DONE")
        self.runner.step()
        exported = self.root / "out" / "task-1" / "docs" / "analysis.md"
        self.assertEqual(exported.read_text(encoding="utf-8"), ANALYSIS)
        latest = self.root / "out" / "latest.json"
        self.assertEqual(
            json.loads(latest.read_text(encoding="utf-8"))["taskId"],
            "task-1",
        )

    def test_missing_goal_material_reference_blocks_acceptance(self):
        self.harness.text = f"# Analysis\n\nOnly {M1}\n"
        self.runner.step()
        task = self.service.get_task("task-1")
        correction = task["approvals"][0]
        self.service.decide_approval(
            approval_id=correction["approvalId"],
            choice="CORRECT",
            expected_task_rev=int(correction["taskRev"]),
            expected_approval_rev=int(correction["approvalRev"]),
            bound_digest=correction["boundDigest"],
            actor="actor:U7",
            idempotency_key="material-correct-2",
        )
        self.runner.step()
        task = self.service.get_task("task-1")
        bundle = self.service.list_evidence_bundles("task-1", actor="actor:U7")[
            "bundles"
        ][0]
        row = bundle["assertions"][0]
        self.assertEqual(row["status"], "FAIL")
        self.assertIn('"missing":["' + M2 + '"]', row["actual"])
        self.assertFalse(bundle["acceptanceEligible"])
        self.assertNotEqual(task["phase"], "DONE")


if __name__ == "__main__":
    unittest.main()
