"""Run the isolated Chrome/API acceptance journeys with python -m quality.acceptance.journeys.

Only synthetic snapshots enter Chrome. Each case starts an in-memory coordinator.
The trusted headers below represent the gateway's asserted, project-scoped identity.
"""
from __future__ import annotations

import json
import secrets
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from node.verification.probes import run_probes
from node.workspace.local import LocalWorkspaceManager
from quality.acceptance.probes import write_fixture
from services.coordinator.api import CoordinatorApp
from services.coordinator.identity import trusted_header_actor_resolver
from services.coordinator.service import TaskService
from services.coordinator.sops import sha256_digest
from services.coordinator.store import SqliteStore
from services.coordinator.tests.acceptance_fixture import creation, heartbeat, project, request
from services.coordinator.tests.helpers import FakeClock, run_event


AUTHOR = {"X-Authenticated-Subject": "author", "X-Authenticated-Projects": "P9"}
REVIEWER = {**AUTHOR, "X-Authenticated-Subject": "reviewer", "X-Authenticated-Roles": "P9:approver"}
SECOND = {**REVIEWER, "X-Authenticated-Subject": "second"}
BINDINGS = (
    "attemptId", "contractDigest", "epoch", "activationRef", "goalVersion", "planRef",
    "candidateDigest", "baselineDigest", "workspaceRev", "artifactRef", "verificationPlanDigest",
)


class Scenario(unittest.TestCase):
    def connect(self, store, clock):
        self.store, self.clock = store, clock
        service = TaskService(store, clock=clock, enforce_device_scope=True, acceptance_projects={"P9": self.config})
        self.app = CoordinatorApp(
            service, actor_resolver=trusted_header_actor_resolver(),
            node_token_map={"N3": self.node["X-Node-Token"]},
            verifier_token_map={"verify-local": self.verifier["X-Verifier-Token"]},
        )

    @contextmanager
    def branch(self):
        """Replay a fault from this exact attempt without reusing evidence across attempts."""
        original = self.app, self.store, self.clock
        copy = SqliteStore()
        try:
            self.store.conn.backup(copy.conn)
            self.connect(copy, FakeClock(self.clock.now()))
            yield
        finally:
            self.app, self.store, self.clock = original
            copy.close()

    def call(self, path, data=None, *, actor=AUTHOR, key="request", status=200, verb=None):
        method = verb or ("GET" if data is None else "POST")
        body = json.dumps(data, ensure_ascii=False).encode() if data is not None else b""
        code, reply = self.app.handle(method, "/v1/" + path, {**actor, "Idempotency-Key": key}, body)
        self.assertEqual(code, status, (method, path, reply.get("code"), reply.get("message")))
        return reply

    def beat(self):
        self.call("nodes/N3/heartbeat", heartbeat(self.config), actor=self.node, verb="PUT")

    def claim(self):
        command, = self.call("nodes/N3/commands?afterCursor=0&waitSeconds=0", actor=self.node)["commands"]
        path = "commands/" + command["commandId"]
        claim = self.call(path + "/claim", {"nodeId": "N3", "capabilityRef": "K1"}, actor=self.node)
        self.assertEqual(claim["taskId"], self.task_id)
        return claim

    def receipt(self, claim, seq):
        body = {"runId": claim["runId"], "epoch": claim["epoch"], "receiptSeq": seq, "status": "APPLIED"}
        return self.call("commands/" + claim["commandId"] + "/receipts", body, actor=self.node)

    def settings(self, name):
        return project(name), request(name)

    def expected_origin(self, name):
        return {"wheel": "TEMPLATE", "pagination": "PROJECT_TEST", "paid-export": "COMPOSED"}[name]

    def start(self, name, candidate="good", *, baseline="good", votes=1, browser=True, consent=None):
        self.config, prompt = self.settings(name)
        self.config["effectivePolicy"]["requiredApprovals"] = votes
        if consent:
            self.config["isolatedAutomation"] = True
            self.config["effectivePolicy"].update(consent)
        self.node = {"X-Node-Id": "N3", "X-Node-Token": secrets.token_hex()}
        self.verifier = {"X-Verifier-Token": secrets.token_hex()}
        self.connect(SqliteStore(), FakeClock())
        self.addCleanup(self.store.close)
        self.beat()
        if consent:
            prompt["requestedPolicy"] = consent
        preview = self.call("acceptance/preview", prompt)
        self.assertEqual((preview["previewState"], preview["canCreate"]), ("READY", True))
        self.assertEqual(preview["methodProposal"]["origin"], self.expected_origin(name))
        confirmation = creation(preview)
        if consent:
            confirmation["requestedPolicy"] = consent
        task = self.call("acceptance/tasks", confirmation, status=201)
        self.task_id = task["taskId"]
        self.task = "tasks/" + self.task_id
        self.report = self.task + "/acceptance"
        self.assertEqual(self.call(self.task)["acceptanceRequirement"], prompt["requirement"])
        claim = self.claim()
        receipt = self.receipt(claim, "1")
        self.assertEqual(receipt["taskPhase"], "RUNNING")
        self.run_id = claim["runId"]
        self.run = "acceptance/runs/" + self.run_id
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        write_fixture(self.root / "W0", baseline)
        write_fixture(self.root / "W1", candidate)
        self.registration = {
            "goalVersion": task["goalVersion"], "planRef": "S1", "activationRef": claim["activationRef"],
            "epoch": int(claim["epoch"]), "expectedTaskRev": int(receipt["taskRev"]),
            "contractDigest": task["contractDigest"], "methodProposal": preview["methodProposal"],
            "baselineDigest": sha256_digest(LocalWorkspaceManager._manifest(self.root / "W0")),
            "candidateDigest": sha256_digest(LocalWorkspaceManager._manifest(self.root / "W1")),
            "artifactRef": "candidate-1", "workspaceRev": "W1",
        }
        return self.observe(self.registration, browser=browser)

    def observe(self, registration, *, browser=True):
        path = self.run + "/attempts"
        key = registration["activationRef"]
        attempt = self.call(path, registration, key=key, actor=self.node, status=201)
        detail = self.call(path + "/" + attempt["attemptId"], actor=self.verifier)
        self.assertEqual(detail["verificationPlanDigest"], attempt["verificationPlanDigest"])
        result = run_probes(
            detail["sample"], detail["catalog"], self.root / "W0", self.root / "W1",
            attempt_id=attempt["attemptId"], output_dir=self.root / attempt["attemptId"], browser=browser,
        )
        if browser:
            self.assertTrue(result["methodTrace"], result["controlSummary"])
            self.assertTrue(all(t["browserVersion"] for t in result["methodTrace"]))
            self.assertEqual(result["controlSummary"]["DETECTED"], len(result["controls"]))
        return {**{key: detail[key] for key in BINDINGS}, **result}

    def settle(self, data, expected="PASS", reason=None):
        path = self.run + "/bundles"
        key = data["attemptId"]
        self.call(path, data, actor=self.node, key=key, status=403)

        def submit(_):
            return self.call(path, data, key=key, actor=self.verifier, status=201)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, replay = pool.map(submit, range(2))
        self.assertEqual(first, replay)
        conflict = self.call(path, {**data, "checks": []}, actor=self.verifier, key=key, status=409)
        self.assertEqual(conflict["code"], "KEY_REUSED")
        view = self.call(self.report)
        report = view["attempt"]
        self.assertEqual(report["verifierId"], "verify-local")
        self.assertEqual(report["reportDigest"], first["reportDigest"])
        self.assertEqual({k: report[k] for k in BINDINGS}, {k: data[k] for k in BINDINGS})
        self.assertEqual(report["outcome"], expected, report["blockers"])
        self.assertEqual(report["blockers"], first["blockingReasons"])
        self.assertEqual(first["outcome"], expected)
        self.assertEqual(first["eligible"], reason is None)
        self.assertEqual(report["eligible"], first["eligible"])
        task = self.call(self.task)
        self.assertEqual(len(self.store.query_all("SELECT bundle_id FROM evidence_bundles")),
                         len(view["history"]))
        if reason:
            self.assertIn(reason, report["blockers"])
            self.assertIsNone(first["approvalId"])
            self.assertEqual(task["phase"], "VERIFYING")
            self.assertFalse(task["approvals"])
            remaining = view["remainingBudget"]
            cost = self.registration["methodProposal"]["expectedCost"]
            if any(remaining[k] < value for k, value in cost.items()):
                self.assertEqual(view["reverificationBlocked"], "BUDGET_EXHAUSTED")
                self.assertNotIn("REVERIFY", view["allowedActions"])
            else:
                self.assertIn("REVERIFY", view["allowedActions"])
        else:
            self.assertEqual(task["phase"], "AWAITING_ACCEPTANCE")
            self.assertFalse(report["blockers"])
            self.assertEqual(len(task["approvals"]), 1)
            self.assertTrue(all(c["status"] == "PASS" and c["evidenceIds"] for c in report["checks"]))
            item = report["evidence"][0]
            preview = self.call(self.report + "/evidence/" + item["evidenceId"], actor=REVIEWER)
            self.assertEqual(preview["digest"], item["digest"])
            self.sign(first, report)
        return report

    def sign(self, result, report):
        path = "approvals/" + result["approvalId"]
        decide = "acceptance/" + path + "/decisions"
        approval = self.call(path, actor=REVIEWER)
        self.assertEqual((approval["kind"], approval["state"]), ("FINAL", "PENDING"))
        self.assertEqual(approval["requiredApprovals"], self.config["effectivePolicy"]["requiredApprovals"])
        for field in ("attemptId", "contractDigest", "reportDigest", "candidateDigest",
                      "artifactRef", "verificationPlanDigest", "epoch", "planRef"):
            self.assertEqual(approval["boundFacts"][field], report[field])
        self.assertEqual(approval["boundFacts"]["bundleId"], result["bundleId"])
        vote = {
            "choice": "ACCEPT", "boundDigest": approval["boundDigest"],
            "expectedTaskRev": int(approval["taskRev"]), "expectedApprovalRev": int(approval["approvalRev"]),
            **{k: report[k] for k in ("attemptId", "contractDigest", "reportDigest")},
        }
        self.call(decide, vote, actor={**REVIEWER, **AUTHOR}, status=403)
        self.call(decide, {**vote, "reportDigest": sha256_digest("other")}, actor=REVIEWER, status=409)
        signed = self.call(decide, vote, actor=REVIEWER)
        self.assertEqual(self.call(decide, vote, actor=REVIEWER), signed)
        if approval["requiredApprovals"] == 2:
            self.assertEqual(self.call(self.task)["phase"], "AWAITING_ACCEPTANCE")
            self.assertEqual((signed["taskPhase"], signed["approvalsRemaining"]), ("AWAITING_ACCEPTANCE", 1))
            vote["expectedApprovalRev"] = int(signed["approvalRev"])
            repeated = self.call(decide, vote, actor=REVIEWER, key="repeat", status=409)
            self.assertEqual(repeated["code"], "APPROVAL_ALREADY_DECIDED")
            with self.branch():
                self.event(0, "UNKNOWN")
                changed = self.call(decide, vote, actor=SECOND, status=409)
                self.assertEqual(changed["code"], "REPORT_CHANGED")
                self.assertEqual(self.call(path, actor=SECOND)["decisionCount"], 1)
            with self.branch():
                self.clock.current = datetime.fromisoformat(approval["expiresAt"].replace("Z", "+00:00"))
                self.beat()
                expired = self.call(decide, vote, actor=SECOND, status=410)
                self.assertEqual(expired["code"], "EXPIRED")
                self.assertEqual(self.call(path, actor=SECOND)["decisionCount"], 1)
                self.assertNotEqual(self.call(self.task)["phase"], "DONE")
            signed = self.call(decide, vote, actor=SECOND)
        self.assertEqual((signed["taskPhase"], self.call(self.task)["phase"]), ("DONE", "DONE"))
        votes = self.store.query_all("SELECT origin,attempt_id FROM acceptance_decision_details")
        self.assertEqual([(v["origin"], v["attempt_id"]) for v in votes],
                         [("HUMAN", report["attemptId"])] * approval["requiredApprovals"])
        self.assertEqual(self.call(self.report)["attempt"]["reportDigest"], report["reportDigest"])

    def event(self, seq, effect="CHANGED"):
        event = run_event(f"event-{seq}", str(seq), task_id=self.task_id, run_id=self.run_id, effect=effect)
        payload = {"epoch": event["epoch"], "streamId": event["streamId"], "events": [event]}
        return self.call("runs/" + self.run_id + "/events", payload, key=event["eventId"], actor=self.node)


class Journeys(Scenario):
    def test_export(self):
        data = self.start("paid-export", votes=2)
        check, = self.settle(data)["checks"]
        self.assertEqual(check["observation"]["counts"], {"O1": 1, "O3": 1, "O4": 1})

    def test_export_count_differences(self):
        for variant, missing, extra in [
            ("first-only", {"O3": 1, "O4": 1}, {}),
            ("unpaid", {}, {"O2": 1}),
            ("equal-count", {"O4": 1}, {"O3": 1}),
        ]:
            with self.subTest(variant=variant):
                data = self.start("paid-export", variant)
                check, = self.settle(data, "FAIL", "COUNT_MISMATCH")["checks"]
                actual = check["observation"]
                self.assertEqual((actual["missing"], actual["extra"]), (missing, extra))

    def test_wheel(self):
        data = self.start("wheel")
        checks = data["checks"]
        for code, invalid in [
            ("DUPLICATE_CHECK", [*checks, checks[0]]),
            ("UNTRUSTED_SOURCE", [{**checks[0], "source": "USER"}, *checks[1:]]),
        ]:
            with self.subTest(invalid=code):
                response = self.call(self.run + "/bundles", {**data, "checks": invalid},
                                     actor=self.verifier, status=422)
                self.assertEqual(response["code"], code)
                self.assertFalse(self.call(self.task)["approvals"])
        for reason, change in [
            ("MISSING_CHECK", {"checks": checks[1:]}),
            ("MISSING_EVIDENCE", {"evidence": data["evidence"][1:]}),
            ("RESULT_CONFLICT", {"checks": [{**checks[0], "status": "FAIL"}, *checks[1:]]}),
        ]:
            with self.subTest(reason=reason), self.branch():
                self.settle({**data, **change}, "UNKNOWN", reason)
        report = self.settle(data)
        self.assertEqual(len(report["checks"]), 6)
        self.assertEqual(report["summary"]["required"]["passed"], 2)

    def test_wheel_faults(self):
        for variant, expected, reason in [
            ("wrong-label", "FAIL", "PRIZE_MISMATCH"),
            ("stationary", "FAIL", "NO_MOTION"),
            ("boundary", "UNKNOWN", "SECTOR_BOUNDARY"),
            ("no-browser", "UNKNOWN", "BROWSER_UNAVAILABLE"),
        ]:
            with self.subTest(variant=variant):
                browser = variant != "no-browser"
                data = self.start("wheel", variant if browser else "good", browser=browser)
                report = self.settle(data, expected, reason)
                affected = [c for c in report["checks"] if reason in c["reasonCodes"]]
                self.assertEqual(len(affected), 3 if browser else 6)
                if variant == "wrong-label":
                    self.assertEqual(affected[0]["observation"]["expectedPrize"], "月亮")
                    self.assertEqual(affected[0]["observation"]["localDeg"], 150)

    def test_pagination_event_gap_and_reverification(self):
        data = self.start("pagination", baseline="duplicate")
        with self.branch():
            self.event(0, "UNKNOWN")
            self.settle(data, "PASS", "UNKNOWN_EFFECT")
        self.assertEqual(self.event(1)["missingRanges"], [{"from": "0", "to": "0"}])
        blocked = self.settle(data, "PASS", "EVENT_GAP")
        self.assertTrue(blocked["summary"]["functionalPass"])
        self.assertEqual(self.event(0)["missingRanges"], [])
        view = self.call(self.report)
        self.assertFalse(view["attempt"]["eligible"])
        action = self.call(self.report + "/actions", {
            "action": "REVERIFY", "attemptId": data["attemptId"], "contractDigest": data["contractDigest"],
            "expectedTaskRev": view["taskRev"], "reason": "Event sequence restored",
        }, status=202)
        claim = self.claim()
        self.assertEqual(claim["activationRef"], action["commandId"])
        fresh = self.observe({
            **self.registration, "activationRef": claim["activationRef"],
            "expectedTaskRev": action["rev"], "actionId": action["actionId"],
        })
        self.receipt(claim, "2")
        self.assertNotEqual(fresh["attemptId"], data["attemptId"])
        self.assertEqual(fresh["candidateDigest"], data["candidateDigest"])
        report = self.settle(fresh)
        fix, preserve = report["checks"]
        self.assertTrue(fix["baselineEstablished"])
        self.assertEqual(fix["baselineObservation"]["value"], [["A", "B"], ["B", "D"]])
        self.assertEqual((fix["baselineStatus"], preserve["baselineStatus"]), ("FAIL", "PASS"))
        history = self.call(self.report + "?attemptId=" + data["attemptId"])
        self.assertTrue(history["historical"])
        self.assertEqual(history["allowedActions"], [])
        self.assertEqual(history["attempt"]["reportDigest"], blocked["reportDigest"])

    def test_pagination_faults(self):
        for baseline, candidate, expected, reason in [
            ("good", "good", "UNKNOWN", "BASELINE_NOT_ESTABLISHED"),
            ("duplicate", "regression", "FAIL", "ORDER_MISMATCH"),
        ]:
            with self.subTest(baseline=baseline, candidate=candidate):
                data = self.start("pagination", candidate, baseline=baseline)
                fix, preserve = self.settle(data, expected, reason)["checks"]
                self.assertEqual(fix["baselineEstablished"], baseline == "duplicate")
                self.assertEqual(preserve["regression"], candidate == "regression")


if __name__ == "__main__":
    unittest.main(verbosity=2)
