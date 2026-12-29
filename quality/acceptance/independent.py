"""Local B-4 replay via real SQLite archives and an independent subprocess."""
from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path

from node.export_result import export_accepted_result
from node.storage.sqlite.store import LocalNodeStore
from node.adapters.sync.http import CoordinatorHttpClient
from node.exploration import ProjectExplorer
from node.runner import NodeRunner
from node.tests.test_runner import FakeHarness
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.service import Principal, SequenceIdGenerator, TaskService
from services.coordinator.store import SqliteStore
from services.coordinator.tests.acceptance_fixture import creation, project, request
from services.coordinator.tests.helpers import FakeClock
from .live import ROOT, serve
from .probes import write_fixture


class FixtureWriter(FakeHarness):
    def execute(self, *, command, claim, workspace, prompt=None):
        result = super().execute(command=command, claim=claim, workspace=workspace, prompt=prompt)
        if command["kind"] == "CORRECT":
            write_fixture(Path(workspace.working_copy), "good")
        elif command["kind"] == "RETURN_FOR_REVISION":
            write_fixture(Path(workspace.working_copy), "async")
        return result


class IsolatedVerification(unittest.TestCase):
    def replay(self, name, initial, *, blocked=None, return_once=False):
        with ExitStack() as stack:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            src, work, store = root/"source", root/"workspaces", root/"node.db"
            write_fixture(src, initial)
            local = LocalNodeStore(store)
            stack.callback(local.close)
            settings = project(name)
            settings["scope"]["allow"] = ["fixture.json"]
            db = SqliteStore(root/"coordinator.db")
            stack.callback(db.close)
            api = TaskService(db, ids=SequenceIdGenerator(), clock=FakeClock(), acceptance_projects={"P9": settings})
            worker, node = secrets.token_urlsafe(), secrets.token_urlsafe()
            app = CoordinatorApp(api, node_token_map={"N3": node}, verifier_token_map={"verify-local": worker})
            url = stack.enter_context(serve(create_server(app, host="127.0.0.1", port=0)))

            def post(path, body, headers):
                status, result = app.handle("POST", "/v1/"+path, headers, json.dumps(body).encode())
                self.assertIn(status, (200, 201), result)
                return result

            client = CoordinatorHttpClient(url, node_id="N3", node_token=node)
            writer = FixtureWriter()
            runner = NodeRunner(
                coordinator=client, node_id="N3", capability_ref="K1", project_id="P9", harness_name="codex",
                workspace_source=str(src), workspace_root=str(work), store=local, harness=writer,
                clock=api.clock.now, poll_seconds=0, assertion_specs=[],
                project_explorer=ProjectExplorer(root=src, project_id="P9", version="docs@1",
                                                 capabilities=settings["effectivePolicy"]["allowedActions"]),
            )
            stack.callback(runner.close)
            runner.runtime.heartbeat()
            draft = api.acceptance.preview(Principal("alice"), request(name))
            task = api.acceptance.create(Principal("alice"), creation(draft), "create")
            runner.step()
            pending = api.get_task(task["taskId"])
            self.assertEqual(pending["phase"], "WAITING_DECISION")
            approval = pending["approvals"][0]
            post("acceptance/approvals/"+approval["approvalId"]+"/decisions", {
                "choice": "CORRECT", "expectedTaskRev": int(pending["rev"]),
                "expectedApprovalRev": int(approval["approvalRev"]), "boundDigest": approval["boundDigest"],
            }, {"X-Actor": "bob", "Idempotency-Key": "correct"})
            dispatched = runner.step()
            self.assertEqual(writer.kinds, ["START_RUN", "CORRECT"])
            verifying = api.get_task(task["taskId"])
            self.assertEqual(verifying["phase"], "VERIFYING", dispatched)
            attempt = verifying["activeAttempt"]
            self.assertEqual(attempt["state"], "ACTIVE")
            self.assertEqual(api.get_task(task["taskId"])["acceptanceRequirement"], request(name)["requirement"])
            identity = root/"verifier.identity"
            identity.write_text(worker)
            identity.chmod(0o600)
            node_binary = shutil.which("node")
            self.assertIsNotNone(node_binary)
            command = [sys.executable, "-m", "node.verification.worker", "--attempt-id", attempt["attemptId"],
                       "--coordinator", url, "--token-file", str(identity), "--store", str(store),
                       "--workspace-root", str(work), "--output-root", str(root/"observations")]

            def execute():
                result = subprocess.run(
                    command, cwd=ROOT, env={"PATH": str(Path(node_binary).parent)+os.pathsep+os.defpath,
                                           "HOME": str(root), "TMPDIR": str(root), "PYTHONNOUSERSITE": "1"},
                    capture_output=True, text=True, timeout=100, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(result.stderr, result.stderr)
                return json.loads(result.stdout)

            verdict = execute()
            if blocked:
                self.assertEqual(verdict["outcome"], "UNKNOWN", verdict)
                self.assertIn(blocked, verdict["blockingReasons"])
                self.assertFalse(verdict["eligible"])
                self.assertIsNone(verdict["approvalId"])
                self.assertEqual(api.get_task(task["taskId"])["phase"], "VERIFYING")
                return
            self.assertEqual(verdict["outcome"], "PASS", verdict)
            self.assertTrue(verdict["eligible"], verdict)
            self.assertEqual(api.get_task(task["taskId"])["phase"], "AWAITING_ACCEPTANCE")
            self.assertEqual(execute()["state"], "CLOSED")
            approval = api.get_approval(verdict["approvalId"])
            if return_once:
                returned = post("acceptance/approvals/"+verdict["approvalId"]+"/decisions", {
                    "choice": "RETURN", "expectedTaskRev": int(approval["taskRev"]), "reason": "verify async delivery",
                    "expectedApprovalRev": int(approval["approvalRev"]), "boundDigest": approval["boundDigest"],
                    "reportDigest": verdict["reportDigest"], "attemptId": attempt["attemptId"],
                    "contractDigest": task["contractDigest"],
                }, {"X-Actor": "bob", "Idempotency-Key": "return"})
                self.assertEqual(returned["taskPhase"], "RUNNING")
                tick = runner.step()
                self.assertEqual(writer.kinds[-1], "RETURN_FOR_REVISION", tick)
                candidate = api.get_task(task["taskId"])
                self.assertEqual(candidate["phase"], "VERIFYING", tick)
                new = candidate["activeAttempt"]
                self.assertNotEqual(new["artifactRef"], attempt["artifactRef"])
                command[command.index(attempt["attemptId"])] = new["attemptId"]
                attempt = new
                verdict = execute()
                self.assertTrue(verdict["eligible"], verdict)
                approval = api.get_approval(verdict["approvalId"])
                history = db.query_all("SELECT * FROM verification_attempts ORDER BY attempt_no")
                self.assertEqual(len(history), 2)
                self.assertEqual(history[0]["baseline_digest"], history[1]["baseline_digest"])
                self.assertNotEqual(history[0]["candidate_digest"], history[1]["candidate_digest"])
            decision = post("acceptance/approvals/"+verdict["approvalId"]+"/decisions", {
                "choice": "ACCEPT", "expectedTaskRev": int(approval["taskRev"]),
                "expectedApprovalRev": int(approval["approvalRev"]), "boundDigest": approval["boundDigest"],
                "reportDigest": verdict["reportDigest"], "attemptId": attempt["attemptId"],
                "contractDigest": task["contractDigest"],
            }, {"X-Actor": "bob", "Idempotency-Key": "accepted"})
            self.assertEqual(decision["taskPhase"], "DONE")
            accepted = api.get_task(task["taskId"])["acceptedCandidate"]
            self.assertEqual(accepted["artifactRef"], attempt["artifactRef"])
            export_accepted_result(
                task_id=task["taskId"], run_id=accepted["runId"], store_path=store, workspace_root=work,
                out_path=root/"result", source_path=src, coordinator=url, node_id="N3", node_token=node,
            )
            self.assertTrue((root/"result"/"manifest.json").is_file())
            self.assertEqual(db.query_one("SELECT COUNT(*) n FROM approval_decisions")["n"], 2 + int(return_once))
            self.assertEqual(db.query_one("SELECT COUNT(*) n FROM acceptance_decision_details")["n"], 1 + int(return_once))

    def test_final_return(self):
        self.replay("paid-export", "first-only", return_once=True)

    def test_wheel(self):
        self.replay("wheel", "wrong-label")

    def test_ambiguous_baseline(self):
        self.replay("wheel", "stationary", blocked="SECTOR_BOUNDARY")

    def test_pagination(self):
        self.replay("pagination", "duplicate")

    def test_filtered_export(self):
        self.replay("paid-export", "first-only")
