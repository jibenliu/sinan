"""C: real browser observations, revision collisions, votes and recovery."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from services.coordinator.acceptance.automation import advance
from services.coordinator.service.types import Conflict
from services.coordinator.tests.acceptance_fixture import creation, request
from .journeys import REVIEWER, SECOND, Scenario


class Adaptive(Scenario):
    def act(self, data, **kwargs):
        return self.call(self.report + "/actions", data, status=202, **kwargs)

    def test_recovery_and_stop(self):
        data = self.start("pagination", baseline="duplicate", browser=False, consent={"maxReverifies": 1})
        report = self.settle(data, "UNKNOWN", "BROWSER_UNAVAILABLE")
        old_rev = self.call(self.report)["taskRev"]

        def retry(key, **kw):
            return advance(self.app.service.acceptance, self.run_id, key=key, attempt_id=report["attemptId"],
                           expected_rev=old_rev, metered=True, **kw)

        self.assertEqual(retry("missing")["reasonCode"], "RECOVERY_REQUIRED")
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, repeated = pool.map(lambda _: retry("restored", recovered=True), range(2))
        self.assertEqual(first, repeated)
        self.assertEqual(self.call(self.report)["remainingBudget"]["reverifies"], 0)
        self.assertEqual(self.call(self.report)["remainingBudget"]["toolCalls"], 24)
        with self.branch():
            self.call(self.task+"/commands", {
                "expectedTaskRev": first["rev"], "runId": self.run_id, "epoch": 1,
                "kind": "REQUEST_STOP", "reason": "cancel during recovery",
            }, status=202)
            self.assertEqual(self.store.query_one("SELECT state FROM verification_actions")["state"], "VOID")
            self.assertEqual(self.call(self.task)["phase"], "STOPPING")
            with self.assertRaises(Conflict):
                retry("late", recovered=True)
        claim = self.claim()
        fresh = self.observe({**self.registration, "expectedTaskRev": first["rev"],
                              "actionId": first["actionId"], "activationRef": claim["activationRef"]})
        self.receipt(claim, "2")
        self.assertEqual(fresh["candidateDigest"], data["candidateDigest"])
        self.assertEqual(self.settle(fresh)["outcome"], "PASS")
        self.assertEqual(self.call(self.report)["remainingBudget"]["toolCalls"], 24)

    def test_revise_new_plan_and_reject_stale_grant(self):
        data = self.start("pagination", "duplicate", baseline="duplicate",
                          consent={"maxReworks": 2, "allowAutoRework": True})
        result = self.call(self.run+"/bundles", data, actor=self.verifier, status=201)
        self.assertEqual(result["outcome"], "FAIL")
        view = self.call(self.report)
        report = view["attempt"]
        proposal = {"evidenceIds": report["diagnosis"]["failures"][0]["evidenceIds"],
                    "method": "correct the page offset", "expectedImprovement": "unique IDs on both pages",
                    "expectedCost": {"durationMs": 1500, "toolCalls": 1, "modelCostMicros": 0}}

        def propose(key="try", metered=True):
            return advance(self.app.service.acceptance, self.run_id, attempt_id=data["attemptId"],
                           expected_rev=view["taskRev"], proposal=proposal, metered=metered, key=key)

        self.assertEqual(propose("meter", False)["reasonCode"], "METERING_UNAVAILABLE")
        first = propose()
        self.assertIn("commandId", first, first)
        self.assertEqual(first, propose())
        self.assertEqual(self.call(self.report)["remainingBudget"]["toolCalls"], 23)
        with self.branch():
            claim = self.claim()
            consume = "commands/" + claim["commandId"] + "/consume"
            args = {"runId": self.run_id, "epoch": 1, "observedWorkspaceRev": "W1",
                    "capabilityRef": "K1", "boundDigest": self.store.query_one(
                        "SELECT grant_digest FROM verification_actions")["grant_digest"]}
            self.call(consume, {**args, "boundDigest": "stale"}, actor=self.node, status=409)
            self.assertEqual(self.call(self.task)["phase"], "VERIFYING")
            receipt = self.call(consume, args, actor=self.node)
            self.assertEqual(self.call(consume, args, actor=self.node), receipt)
            self.assertEqual(self.call(self.task)["phase"], "RUNNING")
            self.assertEqual(self.call(self.report)["remainingBudget"]["reworks"], 1)
            self.assertEqual(len(self.store.query_all("SELECT * FROM commands WHERE consumed_at IS NOT NULL")), 1)
            # Acknowledgments cannot publish a write after an activation has expired.
            self.clock.advance(46)
            path = "commands/" + claim["commandId"] + "/receipts"
            stale = {"runId": self.run_id, "epoch": 1, "receiptSeq": "2", "status": "APPLIED"}
            self.call(path, stale, actor=self.node, status=412)
            uncertain = {**stale, "status": "UNKNOWN", "reason": "no durable outcome"}
            self.call(path, uncertain, actor=self.node)
            self.call(path, uncertain, actor=self.node)
            self.call(path, {**uncertain, "reason": "changed"}, actor=self.node, status=409)
            self.assertEqual(self.store.query_one("SELECT state FROM verification_actions")["state"], "UNCERTAIN")
            self.assertFalse(self.store.query_all("SELECT * FROM approvals"))
        with self.branch():
            claim = self.claim()
            rejected = {"runId": self.run_id, "epoch": 1, "receiptSeq": "3", "status": "REJECTED",
                        "reason": "sealed candidate missing"}
            self.call("commands/" + claim["commandId"] + "/receipts", rejected, actor=self.node)
            self.assertEqual(self.store.query_one("SELECT state FROM verification_actions")["state"], "VOID")
            self.assertEqual(self.call(self.report)["remainingBudget"]["reworks"], 2)
        with self.branch():
            self.claim()
            self.clock.advance(61)
            self.call(consume, args, actor=self.node, status=412)
        preview = self.call("acceptance/preview", request("pagination"))
        change = {"action": "REVISE_GOAL", "reason": "withdraw automatic corrections",
                  "parentGoalVersion": "1", "contractDigest": data["contractDigest"],
                  "expectedTaskRev": first["rev"], "preview": creation(preview)}
        self.call(self.report+"/actions", {**change, "expectedTaskRev": view["taskRev"]}, status=409)
        result = self.act(change)
        self.assertEqual(result["goalVersion"], "2")
        self.assertEqual(self.act(change), result)
        self.assertNotEqual(result["contractDigest"], data["contractDigest"])
        self.assertEqual(self.call(self.task)["phase"], "QUEUED")
        self.assertTrue(self.call(self.report+"?goalVersion=1")["historical"])
        self.assertEqual(self.store.query_one("SELECT state FROM verification_actions")["state"], "VOID")
        with self.assertRaises(Conflict):
            propose("late")
        self.assertNotEqual(self.claim()["runId"], self.run_id)

    def test_unavailable_or_sensitive_evidence(self):
        data = self.start("pagination", baseline="duplicate")
        evidence = data["evidence"][0]
        reference = self.report + "/evidence/" + evidence["evidenceId"]
        with self.branch():
            evidence.update(availability="EXPIRED")
            result = self.call(self.run + "/bundles", data, actor=self.verifier, status=201)
            self.assertFalse(result["eligible"])
            self.call(reference, status=410)
            self.assertNotIn("preview", self.call(self.report)["attempt"]["evidence"][0])
        evidence.update(availability="AVAILABLE", byteSize=33 * 1024 * 1024, preview="Password: DEMO_VALUE")
        result = self.call(self.run + "/bundles", data, actor=self.verifier, status=201)
        self.assertFalse(result["eligible"])
        self.assertIn("SENSITIVE_MATERIAL", result["blockingReasons"])
        self.assertIn("EVIDENCE_BUDGET_EXCEEDED", result["blockingReasons"])
        self.assertEqual(self.call(reference)["redaction"], "REDACTED")
        self.assertNotIn("DEMO_VALUE", self.store.query_one("SELECT report_json FROM verification_attempts")[0])
        # A project-specific role independently grants that project's read access.
        other = {**REVIEWER, "X-Authenticated-Projects": "other", "X-Authenticated-Roles": "other:approver"}
        self.call(reference, actor=other, status=403)

    def test_reopen_clears_votes(self):
        result = self.start("pagination", baseline="duplicate", votes=2)
        self.call(self.run + "/bundles", result, actor=self.verifier, status=201)
        report = self.call(self.report)["attempt"]
        approval = self.call(self.task)["approvals"][0]
        path = "acceptance/approvals/" + approval["approvalId"] + "/decisions"
        vote = {"choice": "ACCEPT", "boundDigest": approval["boundDigest"],
                "expectedTaskRev": int(self.call(self.task)["rev"]), "expectedApprovalRev": 1,
                **{k: report[k] for k in ("attemptId", "contractDigest", "reportDigest")}}
        first = self.call(path, vote, actor=REVIEWER)
        self.clock.current = datetime.fromisoformat(approval["expiresAt"].replace("Z", "+00:00"))
        self.beat()
        reopen = {"action": "REOPEN_FINAL", "approvalId": approval["approvalId"],
                  "expectedTaskRev": int(self.call(self.task)["rev"]), "boundDigest": approval["boundDigest"],
                  "expectedApprovalRev": int(first["approvalRev"]), "contractDigest": report["contractDigest"],
                  "reason": "expired after first vote"}
        new = self.act(reopen, actor=SECOND)
        self.assertEqual(self.act(reopen, actor=SECOND), new)
        self.assertNotEqual(new["approvalId"], approval["approvalId"])
        fresh = self.call("approvals/"+new["approvalId"], actor=SECOND)
        self.assertEqual(fresh["decisionCount"], 0)
        vote.update(expectedTaskRev=new["taskRev"], boundDigest=fresh["boundDigest"])
        next_path = "acceptance/approvals/" + new["approvalId"] + "/decisions"
        partial = self.call(next_path, vote, actor=SECOND)
        self.assertEqual(partial["approvalsRemaining"], 1)
        vote.update(expectedApprovalRev=int(partial["approvalRev"]))
        self.assertEqual(self.call(next_path, vote, actor=REVIEWER)["taskPhase"], "DONE")
