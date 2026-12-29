"""T15. A failing sealed fixture, one authorized correction, two independent replays."""
from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from node.verification.candidates import CandidateStore
from services.coordinator.acceptance import automation, review
from services.coordinator.tests.acceptance_fixture import creation, project, request
from . import independent
from .probes import write_fixture


class RepairFixture(independent.FakeHarness):
    supports_isolated_rework = True

    def execute(self, *, command, claim, workspace, prompt=None):
        result = super().execute(command=command, claim=claim, workspace=workspace, prompt=prompt)
        if command["kind"] == "CORRECT":
            write_fixture(Path(workspace.working_copy), "duplicate")
        elif command["kind"] == "REWORK_CANDIDATE":
            write_fixture(Path(workspace.working_copy), "good")
        return result


class IsolatedRework(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source = self.root / "source"
        write_fixture(source, "duplicate")
        self.work = self.root / "workspaces"
        self.store = self.root / "node.db"
        local = independent.LocalNodeStore(self.store)
        self.addCleanup(local.close)
        settings = project("pagination")
        settings["scope"]["allow"] = ["fixture.json"]
        settings["isolatedAutomation"] = True
        policy = {"allowAutoRework": True, "maxReworks": 2}
        settings["effectivePolicy"].update(policy)
        db = independent.SqliteStore(self.root / "coordinator.db")
        self.addCleanup(db.close)
        self.api = independent.TaskService(
            db, ids=independent.SequenceIdGenerator(), clock=independent.FakeClock(),
            acceptance_projects={"P9": settings},
        )
        token, verifier = secrets.token_urlsafe(), secrets.token_urlsafe()
        identity = self.root / "verifier.identity"
        identity.write_text(verifier)
        identity.chmod(0o600)
        self.app = independent.CoordinatorApp(
            self.api, node_token_map={"N3": token}, verifier_token_map={"verify-local": verifier},
        )
        self.url = self.enterContext(independent.serve(independent.create_server(self.app, host="127.0.0.1", port=0)))
        self.client = independent.CoordinatorHttpClient(self.url, node_id="N3", node_token=token)
        self.writer = RepairFixture()
        self.runner = independent.NodeRunner(
            coordinator=self.client, node_id="N3", capability_ref="K1", project_id="P9", harness_name="codex",
            workspace_source=str(source), workspace_root=str(self.work), store=local, harness=self.writer,
            clock=self.api.clock.now, poll_seconds=0, assertion_specs=[],
            project_explorer=independent.ProjectExplorer(
                root=source, project_id="P9", version="docs@1",
                capabilities=settings["effectivePolicy"]["allowedActions"],
            ),
        )
        self.addCleanup(self.runner.close)
        self.archive = CandidateStore(local, self.runner.workspace_manager)
        self.runner.runtime.heartbeat()
        self.actor = independent.Principal("alice")
        draft = self.api.acceptance.preview(self.actor, {**request("pagination"), "requestedPolicy": policy})
        task = self.api.acceptance.create(self.actor, {**creation(draft), "requestedPolicy": policy}, "create")
        self.task_id = task["taskId"]

    def verify(self, attempt):
        node = shutil.which("node")
        self.assertIsNotNone(node)
        result = subprocess.run(
            [sys.executable, "-B", "-m", "node.verification.worker", "--attempt-id", attempt["attemptId"],
             "--coordinator", self.url, "--token-file", str(self.root / "verifier.identity"),
             "--store", str(self.store), "--workspace-root", str(self.work),
             "--output-root", str(self.root / "observations")],
            cwd=independent.ROOT, env={"PATH": str(Path(node).parent) + os.pathsep + os.defpath,
                                      "HOME": str(self.root), "TMPDIR": str(self.root), "PYTHONNOUSERSITE": "1"},
            capture_output=True, text=True, timeout=100, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(result.stderr, result.stderr)
        return json.loads(result.stdout)

    def decision(self, approval, choice, **bindings):
        status, result = self.app.handle(
            "POST", "/v1/acceptance/approvals/" + approval["approvalId"] + "/decisions",
            {"X-Actor": "bob", "Idempotency-Key": choice},
            json.dumps({"choice": choice, "expectedTaskRev": int(self.api.get_task(self.task_id)["rev"]),
                        "expectedApprovalRev": int(approval["approvalRev"]), "boundDigest": approval["boundDigest"],
                        **bindings}).encode(),
        )
        self.assertIn(status, (200, 201), result)
        return result

    def test_rework_once_on_a_fork(self):
        self.runner.step()
        task = self.api.get_task(self.task_id)
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.decision(task["approvals"][0], "CORRECT")
        self.runner.step()
        first = self.api.get_task(self.task_id)["activeAttempt"]
        failed = self.verify(first)
        self.assertEqual(failed["outcome"], "FAIL", failed)
        self.assertIsNone(failed["approvalId"])
        view = review.read(self.api.acceptance, self.actor, self.task_id)
        report = view["attempt"]
        original = self.archive.load(
            report["runId"], first["artifactRef"], contract_digest=report["contractDigest"],
            baseline_digest=report["baselineDigest"], candidate_digest=report["candidateDigest"],
        )
        self.assertFalse((original.candidate_dir / "fixture.json").stat().st_mode & 0o222)
        action = automation.advance(
            self.api.acceptance, report["runId"], attempt_id=first["attemptId"],
            expected_rev=view["taskRev"], key="try", metered=True,
            proposal={"evidenceIds": report["diagnosis"]["failures"][0]["evidenceIds"],
                      "method": "Advance the next page past the previous page's final row.",
                      "expectedImprovement": "Each row appears once across the page boundary.",
                      "expectedCost": {"toolCalls": 1, "modelCostMicros": 0, "durationMs": 1200}},
        )
        self.assertIn("commandId", action)
        with patch.object(self.client, "consume_command", wraps=self.client.consume_command) as consume:
            result = self.runner.step()
            self.assertEqual(result["actions"], ["verification-dispatched"], result)
            self.runner.step()
            consume.assert_called_once()
            self.assertEqual(consume.call_args.args, (action["commandId"],))
        self.assertEqual(self.writer.kinds, ["START_RUN", "CORRECT", "REWORK_CANDIDATE"])
        self.assertIn("rework-feedback:", self.writer.prompts[-1])
        second = self.api.get_task(self.task_id)["activeAttempt"]
        self.assertEqual(second["activationRef"], action["commandId"])
        self.assertEqual(second["actionId"], action["actionId"])
        self.assertNotEqual(second["artifactRef"], first["artifactRef"])
        self.assertEqual(self.client.get_command(action["commandId"])["status"], "APPLIED")
        passed = self.verify(second)
        self.assertTrue(passed["eligible"], passed)
        self.assertEqual(passed["outcome"], "PASS")
        current = review.read(self.api.acceptance, self.actor, self.task_id)
        self.assertEqual(current["remainingBudget"]["reworks"], 1)
        fixed = current["attempt"]
        self.assertEqual(fixed["baselineDigest"], original.baseline_digest)
        self.assertNotEqual(fixed["candidateDigest"], original.candidate_digest)
        self.assertEqual(current["methodHistory"][0], current["methodHistory"][1])
        expected = {("page.unique", "trial-1"), ("page.filtered", "trial-1")}
        for run in (report, fixed):
            self.assertEqual({(x["checkId"], x["instanceId"]) for x in run["checks"]}, expected)
            self.assertEqual({(x["checkId"], x["instanceId"]) for x in run["methodTrace"]
                              if x["workspaceRev"] == "W1"}, expected)
        self.assertTrue(all(x["status"] == "PASS" for x in fixed["checks"]))
        historical = review.read(self.api.acceptance, self.actor, self.task_id, attempt_id=first["attemptId"])
        self.assertEqual(historical["attempt"], report)
        self.assertTrue(historical["historical"])
        for path in (original.baseline_dir, original.candidate_dir, Path(original.handle.working_copy)):
            self.assertEqual(json.loads((path / "fixture.json").read_text()), {"overlap": True})
        accepted = self.decision(
            self.api.get_approval(passed["approvalId"]), "ACCEPT", reportDigest=passed["reportDigest"],
            attemptId=second["attemptId"], contractDigest=fixed["contractDigest"],
        )
        self.assertEqual(accepted["taskPhase"], "DONE")
        self.assertEqual(self.api.get_task(self.task_id)["acceptedCandidate"]["artifactRef"], second["artifactRef"])
