"""Attempts, node/verifier separation and manual review on a synthetic project."""
from __future__ import annotations

import json
import secrets
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from node.verification.probes import run_probes
from quality.acceptance.probes import write_fixture
from ..api import CoordinatorApp
from ..service import TaskService
from ..service.types import Principal, SequenceIdGenerator
from ..sops import sha256_digest
from ..store import SqliteStore
from .acceptance_fixture import creation, heartbeat, project, request
from .helpers import FakeClock


class VerificationTests(unittest.TestCase):
    def setUp(self):
        self.store = SqliteStore()
        self.addCleanup(self.store.close)
        self.clock = FakeClock()
        self.config = project("pagination")
        self.service = TaskService(self.store, ids=SequenceIdGenerator(), clock=self.clock,
                                   acceptance_projects={"P9": self.config})
        self.node = {"X-Node-Id": "N3", "X-Node-Token": secrets.token_hex()}
        self.worker = {"X-Verifier-Token": secrets.token_hex()}
        self.app = CoordinatorApp(self.service, node_token_map={"N3": self.node["X-Node-Token"]},
                                  verifier_token_map={"verify-local": self.worker["X-Verifier-Token"]})
        self.beat()
        creator = Principal("alice")
        draft = self.service.acceptance.preview(creator, request("pagination"))
        self.task = self.service.acceptance.create(creator, creation(draft), "origin")
        self.lease = self.service.claim_command("cmd-1", node_id="N3", capability_ref="K1").to_wire()["lease"]
        self.service.submit_receipt("cmd-1", run_id="run-1", epoch=1, receipt_seq="1", status="APPLIED")
        self.reg = {"goalVersion": "1", "planRef": "S1", "activationRef": "cmd-1", "expectedTaskRev": 3,
                    "epoch": 1, "contractDigest": self.task["contractDigest"],
                    "baselineDigest": sha256_digest("baseline"), "candidateDigest": sha256_digest("fixed"),
                    "artifactRef": "candidate-1", "workspaceRev": "W1", "actionId": None,
                    "methodProposal": draft["methodProposal"]}
        self.path = "acceptance/runs/run-1/"

    def call(self, path, data=None, *, headers=None, key="test", status=200):
        headers = {**(headers or {"X-Actor": "alice"}), "Idempotency-Key": key}
        code, result = self.app.handle("POST" if data is not None else "GET", "/v1/" + path, headers,
                                       json.dumps(data).encode() if data is not None else b"")
        self.assertEqual(code, status, result)
        return result

    def beat(self, lease=None, status=200):
        data = {**heartbeat(self.config), "currentLease": lease or {}}
        code, reply = self.app.handle("PUT", "/v1/nodes/N3/heartbeat", {**self.node, "Idempotency-Key": "beat"},
                                      json.dumps(data).encode())
        self.assertEqual(code, status, reply)
        return reply

    def register(self, data=None, key="reg"):
        return self.call(self.path+"attempts", data or self.reg, key=key, headers=self.node, status=201)

    def observations(self, attempt, *, available=True):
        detail = self.call(self.path+"attempts/"+attempt["attemptId"], headers=self.worker)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            if available:
                write_fixture(root / "W0", "duplicate")
                write_fixture(root / "W1", "good")
            report = run_probes(detail["sample"], detail["catalog"], root/"W0", root/"W1",
                                attempt_id=attempt["attemptId"], output_dir=root/"out", browser=False)
            return {**{k: detail[k] for k in ("attemptId", "contractDigest", "epoch", "activationRef", "goalVersion",
                                              "planRef", "candidateDigest", "baselineDigest", "workspaceRev",
                                              "artifactRef", "verificationPlanDigest")}, **report}

    def test_worker_auth_activation_and_stale_response(self):
        self.call(self.path+"attempts", self.reg, headers=self.worker, status=403)
        self.call(self.path+"attempts", self.reg, status=401)
        self.beat({**self.lease, "activationRef": "other"}, 409)
        self.assertEqual(self.beat(self.lease)["leaseRenewal"]["activationRef"], "cmd-1")
        attempt = self.register()
        self.assertEqual(self.register(), attempt)
        self.assertEqual(self.service.get_task("task-1")["phase"], "VERIFYING")
        self.call(self.path+"attempts", {**self.reg, "epoch": 2}, key="reg", headers=self.node, status=409)
        self.assertNotIn("catalog", self.call(self.path+"attempts/va-1", headers=self.node))
        self.call(self.path+"bundles", {}, headers=self.node, status=403)
        data = self.observations(attempt)
        self.call(self.path+"bundles", {**data, "artifactRef": "also-W1"}, headers=self.worker, status=409)
        self.call(self.path+"bundles", {**data, "epoch": 2}, headers=self.worker, status=412)
        self.clock.advance(46)
        self.beat(self.lease, 409)
        self.call(self.path+"bundles", data, headers=self.worker, status=412)
        self.assertFalse(self.store.query_all("SELECT * FROM evidence_bundles"))

    def test_unknown_reverify_after_lease_expiry_and_read_only_history(self):
        first = self.register()
        data = self.observations(first, available=False)
        def send(_):
            return self.call(self.path+"bundles", data, headers=self.worker, status=201)
        with ThreadPoolExecutor(2) as pool:
            a, b = list(pool.map(send, range(2)))
        self.assertEqual(a, b)
        self.assertEqual(a["outcome"], "UNKNOWN")
        self.assertFalse(a["eligible"])
        self.assertIsNone(a["approvalId"])
        self.assertEqual(len(self.store.query_all("SELECT * FROM evidence_bundles")), 1)
        self.call(self.path+"bundles", {**data, "checks": []}, headers=self.worker, status=409)
        self.call(self.path+"bundles", data, key="another", headers=self.worker, status=409)
        report = self.call("tasks/task-1/acceptance")
        self.assertIn("REVERIFY", report["allowedActions"])
        self.clock.advance(46)
        self.beat()
        ask = {"action": "REVERIFY", "attemptId": first["attemptId"], "expectedTaskRev": report["taskRev"],
               "contractDigest": report["contractDigest"], "reason": "driver restored"}
        action = self.call("tasks/task-1/acceptance/actions", ask, status=202)
        self.assertEqual(self.call("tasks/task-1/acceptance/actions", ask, status=202), action)
        commands = self.service.pull_commands("N3", after_cursor="0")["commands"]
        self.assertEqual(commands[0]["actionId"], action["actionId"])
        self.assertEqual(commands[0]["artifactRef"], self.reg["artifactRef"])
        claim = self.service.claim_command(action["commandId"], node_id="N3", capability_ref="K1", expected_epoch=1)
        self.assertEqual(claim.activation_ref, action["commandId"])
        self.beat(self.lease, 409)
        self.beat(claim.to_wire()["lease"])
        retry = {**self.reg, "expectedTaskRev": action["rev"], "actionId": action["actionId"],
                 "activationRef": claim.activation_ref}
        self.call(self.path+"attempts", {**retry, "candidateDigest": sha256_digest("changed")},
                  headers=self.node, status=409)
        second = self.register(retry, "reg-2")
        self.assertEqual(second["attemptNo"], 2)
        self.service.submit_receipt(action["commandId"], run_id="run-1", epoch=1, receipt_seq="2", status="APPLIED")
        history = self.call("tasks/task-1/acceptance?attemptId=va-1&limit=1")
        self.assertTrue(history["historical"])
        self.assertEqual(history["allowedActions"], [])
        self.assertTrue(history["nextCursor"])
        self.assertFalse(self.store.query_all("SELECT * FROM approvals"))

    def test_timeout_void_and_no_partial_evidence(self):
        self.register()
        self.clock.advance(301)
        report = self.call("tasks/task-1/acceptance")
        self.assertEqual(report["attempt"]["state"], "VOID")
        self.assertEqual(report["remainingBudget"]["durationMs"], 0)
        self.assertEqual(report["allowedActions"], [])
        self.assertEqual(report["reverificationBlocked"], "BUDGET_EXHAUSTED")
        self.beat()
        blocked = self.call("tasks/task-1/acceptance/actions", {
            "action": "REVERIFY", "attemptId": report["attempt"]["attemptId"], "expectedTaskRev": report["taskRev"],
            "contractDigest": report["contractDigest"], "reason": "timeout",
        }, status=409)
        self.assertEqual(blocked["code"], "BUDGET_EXHAUSTED")
        self.assertFalse(self.store.query_all("SELECT * FROM verification_actions"))
        self.assertFalse(self.store.query_all("SELECT * FROM approvals"))
