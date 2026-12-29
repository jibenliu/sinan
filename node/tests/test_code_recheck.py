"""A local recheck cannot create a new turn, select a different candidate or lower policy."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock

from node.core.application.verifier import AssertionSpec, DeterministicVerifier
from node.runner import code_recheck
from node.storage.sqlite.store import LocalNodeStore
from node.test_runs import TestSuiteRunner
from node.workspace import LocalWorkspaceManager


class RecheckTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.db = root / "worker.sqlite3"
        store = self.store = LocalNodeStore(self.db)
        self.addCleanup(store.close)
        repo = root / "repo"
        (repo / "src").mkdir(parents=True)
        (repo / "src/main").write_text("original")
        self.manager = LocalWorkspaceManager(root / "work")
        self.workspace = self.manager.prepare(str(repo))
        self.file = Path(self.workspace.working_copy) / "src/main"
        self.file.write_text("candidate")
        store.save_workspace("t", "r", self.workspace, now="now")
        self.lease = dict(runId="r", taskId="t", epoch=1)
        self.task = dict(
            taskId="t", projectId="p", creator="owner", currentRunNodeId="n", currentRunId="r",
            currentRunEpoch="1", phase="VERIFYING", goalVersion="1", goal={"acceptanceRefs": ["CODEUNIT"]},
            approvalPolicy=dict(makerChecker=False, requiredApprovals=1),
            approvals=[dict(kind="CORRECTION", runId="r", state="DECIDED", choice="CORRECT")],
        )
        test_runner = TestSuiteRunner.from_config({"suites": {"unit": {
            "command": ["unused"], "testPaths": ["tests/"], "pinnedTestSourceDigest": "sha256:" + "0" * 64,
        }}})
        self.runner = SimpleNamespace(
            store=store, project_id="p", node_id="n", plan_ref="plan", _verify=Mock(),
            coordinator=SimpleNamespace(get_task=Mock(return_value=self.task), latest_run_bundle=Mock(return_value="b")),
            runtime=SimpleNamespace(workspace_manager=self.manager,
                                    verifier=DeterministicVerifier(self.manager, test_runner=test_runner)),
            assertion_specs=[
                AssertionSpec("CODEUNIT", "path_scope", expected=["src/"], parameters={"requireChange": True}),
                AssertionSpec("CODEUNIT-TESTS", "tests_preserve", expected=["zero"],
                              parameters={"suite": "unit", "scopePaths": ["src/"]}),
                AssertionSpec("CODEUNIT-PROTECTED", "no_path_changes", expected=["tests/"]),
            ],
        )
        self.result = dict(
            bundle=dict(bundleId="b", acceptanceEligible=False, missingAssertionIds=[], unresolvedEffects=[]),
            report=dict(hasUnknown=True, manifestDigest=self.manager.snapshot(self.workspace)["manifestDigest"],
                        assertionResults=[dict(assertionId=s.assertion_id, status="UNKNOWN" if i == 1 else "PASS")
                                          for i, s in enumerate(self.runner.assertion_specs)]),
        )

    def offer(self):
        self.store.set_current_lease(self.lease)
        code_recheck.offer(self.runner, self.task, self.result)
        self.store.set_current_lease({})

    def queue(self, project="p", node="n", task="t", run="r", bundle="b"):
        return LocalNodeStore.queue_code_recheck(self.db, project, node, task, run, bundle)

    def test_one_click_one_check_and_no_lease_preemption(self):
        self.offer()
        for key in ("project", "node", "task", "run", "bundle"):
            self.assertFalse(self.queue(**{key: "other"}))
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(lambda _: self.queue(), range(4))), 1)
        self.store.set_current_lease({"runId": "busy"})
        self.assertFalse(code_recheck.resume(self.runner))
        self.store.set_current_lease({})
        self.assertEqual(code_recheck.resume(self.runner), ["code-rechecked"])
        self.runner._verify.assert_called_once_with(self.task, recheck_of="b")
        self.assertEqual(self.store.get_current_lease(), self.lease)
        self.offer()
        self.assertFalse(self.queue())

    def test_ambiguous_submission_cannot_replay_a_check(self):
        self.offer()
        self.assertTrue(self.queue())
        self.runner._verify.side_effect = TimeoutError()
        with self.assertLogs(level="WARNING"):
            self.assertEqual(code_recheck.resume(self.runner), ["code-recheck-unavailable"])
        self.assertFalse(self.queue())
        self.assertEqual(code_recheck.resume(self.runner), [])
        self.runner._verify.assert_called_once()

    def test_general_checks_do_not_block_code_recheck(self):
        self.runner.assertion_specs.extend([
            AssertionSpec("AGENTWORK", "workspace_rev", expected="W1"),
            AssertionSpec("ANALYSISDOC", "file_exists", path="docs/analysis.md"),
        ])
        self.offer()
        self.assertTrue(self.queue())
        self.assertEqual(code_recheck.resume(self.runner), ["code-rechecked"])
        self.runner._verify.assert_called_once_with(self.task, recheck_of="b")

    def test_assignment_and_rule_changes_prevent_reuse(self):
        changes = [
            lambda: self.task.update(currentRunEpoch="2"),
            lambda: self.task.update(currentRunNodeId="other"),
            lambda: self.task.update(phase="CANCELLED"),
            lambda: self.task.update(goalVersion="2"),
            lambda: self.task.update(acceptanceMode="ACCEPTANCE_V1"),
            lambda: self.task.update(approvalPolicy={"makerChecker": True, "requiredApprovals": 2}),
            lambda: setattr(self.runner.coordinator.latest_run_bundle, "return_value", "later"),
            lambda: self.runner.assertion_specs[1].expected.append("new"),
            lambda: self.file.write_text("unreviewed"),
        ]
        for index, change in enumerate(changes):
            with self.subTest(index=index):
                # Simulate one independent local worker for each case.
                with self.store.transaction() as conn:
                    conn.execute("DELETE FROM node_code_rechecks")
                self.task.update(currentRunEpoch="1", currentRunNodeId="n", phase="VERIFYING", goalVersion="1",
                                 acceptanceMode=None, approvalPolicy=dict(makerChecker=False, requiredApprovals=1))
                self.runner.coordinator.latest_run_bundle.return_value = "b"
                self.runner.assertion_specs[1].expected[:] = ["zero"]
                self.offer()
                self.assertTrue(self.queue())
                change()
                self.assertEqual(code_recheck.resume(self.runner), ["code-recheck-stale"])
                self.runner._verify.assert_not_called()
                self.assertFalse(self.store.get_current_lease())

    def test_no_recheck_on_failed_unresolved_partial_or_team_results(self):
        for changes in ({"unresolvedEffects": ["event:x"]}, {"missingAssertionIds": ["missing"]}):
            self.result["bundle"].update(changes)
            self.offer()
            self.assertFalse(self.queue())
            self.result["bundle"].update(unresolvedEffects=[], missingAssertionIds=[])
        self.result["report"]["assertionResults"][1]["status"] = "FAIL"
        self.offer()
        self.assertFalse(self.queue())
        self.result["report"]["assertionResults"][1]["status"] = "UNKNOWN"
        self.task["approvalPolicy"]["makerChecker"] = True
        self.offer()
        self.assertFalse(self.queue())
