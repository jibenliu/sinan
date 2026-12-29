import http.client
import json
import os
import tempfile
import threading
import unittest
from unittest import mock

from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.identity import Principal, trusted_header_actor_resolver
from services.coordinator.tests.helpers import (
    assertion_result,
    context_manifest,
    correction_bound_facts,
    create_task,
    make_service,
    p2_request,
    run_event,
)
from node.core.application.context import manifest_digest as node_manifest_digest


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.store, self.service, self.clock = make_service()
        self.app = CoordinatorApp(self.service)
        self.headers = {
            "Idempotency-Key": "mobile-draft-81",
            "X-Actor": "actor:U7",
        }

    def tearDown(self):
        self.store.close()

    def post_task(self):
        return self.app.handle(
            "POST",
            "/v1/tasks",
            self.headers,
            json.dumps(p2_request()).encode(),
        )

    def task_body(self, **overrides):
        payload = p2_request()
        payload.update(overrides)
        return json.dumps(payload).encode()

    def scoped_trusted_app(self, **resolver_kwargs):
        store, service, clock = make_service(enforce_device_scope=True)
        self.addCleanup(store.close)
        app = CoordinatorApp(
            service,
            actor_resolver=trusted_header_actor_resolver(**resolver_kwargs),
        )
        return store, service, clock, app

    def claim_and_apply_start(self, app, command_id, *, prefix="claims"):
        status, claim = app.handle(
            "POST",
            f"/v1/commands/{command_id}/claim",
            {"Idempotency-Key": f"{prefix}-claim-{command_id}"},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        status, receipt = app.handle(
            "POST",
            f"/v1/commands/{command_id}/receipts",
            {"Idempotency-Key": f"{prefix}-receipt-{command_id}"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": claim["epoch"],
                    "receiptSeq": "1",
                    "status": "APPLIED",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(receipt["taskPhase"], "RUNNING")
        return claim

    def pending_correction_approval(self):
        status, created = self.post_task()
        self.assertEqual(status, 201)
        status, claim = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/claim",
            {"Idempotency-Key": "claim-1"},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        status, receipt = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/receipts",
            {"Idempotency-Key": "receipt-1"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": claim["epoch"],
                    "receiptSeq": "1",
                    "status": "APPLIED",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(receipt["taskPhase"], "RUNNING")
        self.service.hold_task(created["taskId"], expected_rev=3)
        expires_at = "2026-12-22T09:15:00Z"
        approval = self.service.open_approval(
            run_id=claim["runId"],
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=correction_bound_facts(
                claim["runId"],
                expires_at=expires_at,
            ),
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at=expires_at,
            idempotency_key="approval-open-1",
        )
        return created, claim, approval

    def test_health(self):
        status, body = self.app.handle("GET", "/v1/health", {}, b"")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "ok"})

    def test_create_read_claim_and_receipt_flow(self):
        status, body = self.post_task()
        self.assertEqual(status, 201)
        task_id = body["taskId"]
        command_id = body["commandId"]
        self.assertEqual(task_id, "task-1")
        self.assertEqual(command_id, "cmd-1")

        status, task = self.app.handle("GET", f"/v1/tasks/{task_id}", {}, b"")
        self.assertEqual(status, 200)
        self.assertEqual(task["phase"], "QUEUED")

        status, claim = self.app.handle(
            "POST",
            f"/v1/commands/{command_id}/claim",
            {"Idempotency-Key": "claim-1"},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(claim["runId"], "run-1")

        status, receipt = self.app.handle(
            "POST",
            f"/v1/commands/{command_id}/receipts",
            {"Idempotency-Key": "receipt-1"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": claim["epoch"],
                    "receiptSeq": "1",
                    "status": "APPLIED",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(receipt["taskPhase"], "RUNNING")
        self.assertEqual(receipt["taskRev"], "3")

    def test_missing_idempotency_key(self):
        status, body = self.app.handle(
            "POST",
            "/v1/tasks",
            {"X-Actor": "actor:U7"},
            json.dumps(p2_request()).encode(),
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "INVALID_REQUEST")

    def test_missing_actor(self):
        status, body = self.app.handle(
            "POST",
            "/v1/tasks",
            {"Idempotency-Key": "mobile-draft-81"},
            json.dumps(p2_request()).encode(),
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "UNAUTHENTICATED")

    def test_idempotency_key_reuse(self):
        self.post_task()
        request = p2_request()
        request["sopRef"] = "another-sop@1"
        status, body = self.app.handle(
            "POST",
            "/v1/tasks",
            self.headers,
            json.dumps(request).encode(),
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "KEY_REUSED")

    def test_unknown_task_and_command(self):
        status, body = self.app.handle("GET", "/v1/tasks/missing", {}, b"")
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "NOT_FOUND")
        status, body = self.app.handle("GET", "/v1/commands/missing", {}, b"")
        self.assertEqual(status, 404)

    def test_approval_open_read_and_decide_flow(self):
        _, created = self.post_task()
        task_id = created["taskId"]
        command_id = created["commandId"]
        status, claim = self.app.handle(
            "POST",
            f"/v1/commands/{command_id}/claim",
            {"Idempotency-Key": "claim-1"},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        status, receipt = self.app.handle(
            "POST",
            f"/v1/commands/{command_id}/receipts",
            {"Idempotency-Key": "receipt-1"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": claim["epoch"],
                    "receiptSeq": "1",
                    "status": "APPLIED",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(receipt["taskPhase"], "RUNNING")

        self.service.hold_task(task_id, expected_rev=3)
        expires_at = "2026-12-22T09:15:00Z"
        status, approval = self.app.handle(
            "POST",
            f"/v1/runs/{claim['runId']}/approvals",
            {"Idempotency-Key": "approval-open-1"},
            json.dumps(
                {
                    "kind": "CORRECTION",
                    "decisionRef": "D1",
                    "expectedTaskRev": "4",
                    "boundFacts": correction_bound_facts(
                        claim["runId"],
                        expires_at=expires_at,
                    ),
                    "choices": [
                        "CORRECT",
                        "REPLAN",
                        "REQUEST_REVISION",
                        "CANCEL",
                    ],
                    "expiresAt": expires_at,
                }
            ).encode(),
        )
        self.assertEqual(status, 201)
        self.assertEqual(approval["state"], "PENDING")
        self.assertEqual(approval["taskRev"], "5")

        status, fetched = self.app.handle(
            "GET",
            f"/v1/approvals/{approval['approvalId']}",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(fetched["approvalId"], "approval-1")

        status, decision = self.app.handle(
            "POST",
            f"/v1/approvals/{approval['approvalId']}/decisions",
            {
                "Idempotency-Key": "decision-1",
                "X-Actor": "actor:U7",
            },
            json.dumps(
                {
                    "choice": "CORRECT",
                    "expectedTaskRev": "5",
                    "expectedApprovalRev": "1",
                    "boundDigest": approval["boundDigest"],
                    "reason": "keep scope",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(decision["taskPhase"], "CORRECTING")
        self.assertEqual(decision["taskRev"], "6")
        self.assertEqual(decision["commandId"], "cmd-2")

    def test_replan_decision_api_queues_unbound_control_command(self):
        created, claim, approval = self.pending_correction_approval()
        body = json.dumps(
            {
                "choice": "REPLAN",
                "expectedTaskRev": "5",
                "expectedApprovalRev": "1",
                "boundDigest": approval["boundDigest"],
                "reason": "need a new plan",
            }
        ).encode()
        decision_headers = {
            "Idempotency-Key": "decision-replan-1",
            "X-Actor": "actor:U7",
        }
        status, decision = self.app.handle(
            "POST",
            f"/v1/approvals/{approval['approvalId']}/decisions",
            decision_headers,
            body,
        )
        self.assertEqual(status, 200)
        self.assertEqual(decision["choice"], "REPLAN")
        self.assertEqual(decision["taskPhase"], "WAITING_DECISION")
        self.assertEqual(decision["taskRev"], "6")
        self.assertEqual(decision["approvalRev"], "2")
        self.assertEqual(decision["approvalState"], "DECIDED")
        self.assertEqual(decision["commandId"], "cmd-2")

        status, replay = self.app.handle(
            "POST",
            f"/v1/approvals/{approval['approvalId']}/decisions",
            decision_headers,
            body,
        )
        self.assertEqual(status, 200)
        self.assertEqual(replay, decision)
        status, reused = self.app.handle(
            "POST",
            f"/v1/approvals/{approval['approvalId']}/decisions",
            decision_headers,
            json.dumps(
                {
                    "choice": "REPLAN",
                    "expectedTaskRev": "5",
                    "expectedApprovalRev": "1",
                    "boundDigest": approval["boundDigest"],
                    "reason": "different reason",
                }
            ).encode(),
        )
        self.assertEqual(status, 409)
        self.assertEqual(reused["code"], "KEY_REUSED")

        status, task = self.app.handle(
            "GET",
            f"/v1/tasks/{created['taskId']}",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(task["rev"], "6")
        self.assertEqual(task["goalVersion"], "1")
        self.assertEqual(task["approvals"][0]["state"], "DECIDED")
        self.assertEqual(task["approvals"][0]["choice"], "REPLAN")
        self.assertEqual(task["approvals"][0]["approvalRev"], "2")

        status, command = self.app.handle(
            "GET",
            "/v1/commands/cmd-2",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(command["kind"], "REQUEST_REPLAN")
        self.assertEqual(command["status"], "PENDING")
        self.assertEqual(command["expectedPhase"], "WAITING_DECISION")
        self.assertEqual(command["runId"], claim["runId"])
        self.assertEqual(command["epoch"], "1")
        self.assertEqual(command["targetNodeId"], "N3")
        row = self.store.query_one(
            "SELECT * FROM commands WHERE command_id = 'cmd-2'"
        )
        self.assertIsNone(row["approval_id"])
        self.assertEqual(row["capability_ref"], "K1")
        self.assertIsNone(row["consumed_at"])

        status, consume = self.app.handle(
            "POST",
            "/v1/commands/cmd-2/consume",
            {"Idempotency-Key": "consume-replan"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": "1",
                    "observedWorkspaceRev": "W0",
                    "boundDigest": approval["boundDigest"],
                    "capabilityRef": "K1",
                }
            ).encode(),
        )
        self.assertEqual(status, 409)
        self.assertEqual(consume["code"], "COMMAND_NOT_AUTHORIZED")

        status, page = self.app.handle(
            "GET",
            "/v1/nodes/N3/commands?afterCursor=0&waitSeconds=0",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["commandId"] for item in page["commands"]],
            ["cmd-2"],
        )
        self.assertEqual(page["commands"][0]["kind"], "REQUEST_REPLAN")
        self.assertEqual(
            page["commands"][0]["expectedPhase"],
            "WAITING_DECISION",
        )
        self.assertEqual(
            self.store.query_one("SELECT COUNT(*) AS n FROM commands")["n"],
            2,
        )
        self.assertEqual(
            self.store.query_one(
                "SELECT COUNT(*) AS n FROM commands "
                "WHERE kind = 'REQUEST_REPLAN'"
            )["n"],
            1,
        )

    def test_replan_decision_api_node_ack_and_p3_goal_revision(self):
        created, claim, approval = self.pending_correction_approval()
        status, decision = self.app.handle(
            "POST",
            f"/v1/approvals/{approval['approvalId']}/decisions",
            {
                "Idempotency-Key": "decision-replan-1",
                "X-Actor": "actor:U7",
            },
            json.dumps(
                {
                    "choice": "REPLAN",
                    "expectedTaskRev": "5",
                    "expectedApprovalRev": "1",
                    "boundDigest": approval["boundDigest"],
                    "reason": "need a new plan",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        command_id = decision["commandId"]
        status, page = self.app.handle(
            "GET",
            "/v1/nodes/N3/commands?afterCursor=0&waitSeconds=0",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["commandId"] for item in page["commands"]],
            [command_id],
        )
        status, claimed = self.app.handle(
            "POST",
            f"/v1/commands/{command_id}/claim",
            {"Idempotency-Key": "claim-replan"},
            json.dumps(
                {
                    "nodeId": "N3",
                    "capabilityRef": "K1",
                    "expectedEpoch": "1",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(claimed["runId"], claim["runId"])
        status, receipt = self.app.handle(
            "POST",
            f"/v1/commands/{command_id}/receipts",
            {"Idempotency-Key": "receipt-replan"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": "1",
                    "receiptSeq": "1",
                    "status": "APPLIED",
                    "observedAt": "2026-12-22T09:01:00Z",
                    "reason": (
                        "replan acknowledged; no active turn; old plan "
                        "lease released; awaiting revised goal"
                    ),
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(receipt["taskPhase"], "WAITING_DECISION")
        self.assertEqual(receipt["taskRev"], "6")
        self.assertEqual(receipt["commandStatus"], "APPLIED")

        goal = p2_request()["goal"]
        goal["instructionRef"] = "user-message:T42:instruction-v2"
        status, revision = self.app.handle(
            "POST",
            f"/v1/tasks/{created['taskId']}/goals",
            {
                "Idempotency-Key": "goal-revise-after-replan",
                "X-Actor": "actor:U7",
            },
            json.dumps(
                {
                    "expectedTaskRev": "6",
                    "parentGoalVersion": "1",
                    "goal": goal,
                    "reason": "revised goal after replan",
                }
            ).encode(),
        )
        self.assertEqual(status, 202)
        self.assertEqual(revision["goalVersion"], "2")
        self.assertEqual(revision["phase"], "QUEUED")
        self.assertEqual(revision["taskRev"], "7")
        self.assertEqual(revision["commandId"], "cmd-3")
        status, task = self.app.handle(
            "GET",
            f"/v1/tasks/{created['taskId']}",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(task["phase"], "QUEUED")
        self.assertEqual(task["goalVersion"], "2")
        old_run = self.store.query_one(
            "SELECT * FROM runs WHERE run_id = ?",
            (claim["runId"],),
        )
        self.assertEqual(old_run["state"], "CLOSED")

        status, new_claim = self.app.handle(
            "POST",
            f"/v1/commands/{revision['commandId']}/claim",
            {"Idempotency-Key": "claim-start-2"},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(new_claim["runId"], "run-2")
        self.assertEqual(new_claim["epoch"], "2")
        lease = self.store.query_one(
            "SELECT * FROM leases WHERE task_id = ?",
            (created["taskId"],),
        )
        self.assertEqual(
            (lease["run_id"], lease["epoch"], lease["holder"]),
            ("run-2", 2, "N3"),
        )
        self.assertEqual(
            self.store.query_one(
                "SELECT COUNT(*) AS n FROM commands "
                "WHERE kind = 'REQUEST_REPLAN'"
            )["n"],
            1,
        )

    def test_approval_decision_requires_actor(self):
        _, created = self.post_task()
        task_id = created["taskId"]
        status, claim = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/claim",
            {"Idempotency-Key": "claim-1"},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        self.service.submit_receipt(
            created["commandId"],
            run_id=claim["runId"],
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
        )
        self.service.hold_task(task_id, expected_rev=3)
        expires_at = "2026-12-22T09:15:00Z"
        approval = self.service.open_approval(
            run_id=claim["runId"],
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=correction_bound_facts(
                claim["runId"],
                expires_at=expires_at,
            ),
            choices=["CORRECT"],
            expires_at=expires_at,
            idempotency_key="approval-open-1",
        )
        status, body = self.app.handle(
            "POST",
            f"/v1/approvals/{approval['approvalId']}/decisions",
            {"Idempotency-Key": "decision-1"},
            json.dumps(
                {
                    "choice": "CORRECT",
                    "expectedTaskRev": "5",
                    "expectedApprovalRev": "1",
                    "boundDigest": approval["boundDigest"],
                }
            ).encode(),
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "UNAUTHENTICATED")

    def test_consume_command_api(self):
        _, created = self.post_task()
        task_id = created["taskId"]
        command_id = created["commandId"]
        status, claim = self.app.handle(
            "POST",
            f"/v1/commands/{command_id}/claim",
            {"Idempotency-Key": "claim-1"},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        status, _ = self.app.handle(
            "POST",
            f"/v1/commands/{command_id}/receipts",
            {"Idempotency-Key": "receipt-1"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": claim["epoch"],
                    "receiptSeq": "1",
                    "status": "APPLIED",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.service.hold_task(task_id, expected_rev=3)
        expires_at = "2026-12-22T09:15:00Z"
        approval = self.service.open_approval(
            run_id=claim["runId"],
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=correction_bound_facts(
                claim["runId"],
                expires_at=expires_at,
            ),
            choices=["CORRECT"],
            expires_at=expires_at,
            idempotency_key="approval-open-1",
        )
        decision = self.service.decide_approval(
            approval_id=approval["approvalId"],
            choice="CORRECT",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="decision-1",
        )
        command2 = decision["commandId"]
        status, claim2 = self.app.handle(
            "POST",
            f"/v1/commands/{command2}/claim",
            {"Idempotency-Key": "claim-2"},
            json.dumps(
                {
                    "nodeId": "N3",
                    "capabilityRef": "K1",
                    "expectedEpoch": "1",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        status, consumed = self.app.handle(
            "POST",
            f"/v1/commands/{command2}/consume",
            {"Idempotency-Key": "consume-1"},
            json.dumps(
                {
                    "runId": claim2["runId"],
                    "epoch": claim2["epoch"],
                    "observedWorkspaceRev": "W0",
                    "boundDigest": approval["boundDigest"],
                    "capabilityRef": "K1",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(consumed["commandId"], command2)
        self.assertEqual(consumed["runId"], claim2["runId"])
        self.assertTrue(consumed["consumptionId"])
        self.assertTrue(consumed["validUntil"])
        status, receipt2 = self.app.handle(
            "POST",
            f"/v1/commands/{command2}/receipts",
            {"Idempotency-Key": "receipt-2"},
            json.dumps(
                {
                    "runId": claim2["runId"],
                    "epoch": claim2["epoch"],
                    "receiptSeq": "1",
                    "status": "APPLIED",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(receipt2["taskPhase"], "RUNNING")
        self.assertEqual(receipt2["taskRev"], "7")

    def test_goal_revision_api(self):
        _, created = self.post_task()
        task_id = created["taskId"]
        command_id = created["commandId"]
        status, claim = self.app.handle(
            "POST",
            f"/v1/commands/{command_id}/claim",
            {"Idempotency-Key": "claim-1"},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        status, _ = self.app.handle(
            "POST",
            f"/v1/commands/{command_id}/receipts",
            {"Idempotency-Key": "receipt-1"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": claim["epoch"],
                    "receiptSeq": "1",
                    "status": "APPLIED",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.service.hold_task(task_id, expected_rev=3)
        goal = p2_request()["goal"]
        goal["instructionRef"] = "user-message:T42:instruction-v2"
        status, revision = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/goals",
            {
                "Idempotency-Key": "goal-revise-1",
                "X-Actor": "actor:U7",
            },
            json.dumps(
                {
                    "expectedTaskRev": "4",
                    "parentGoalVersion": "1",
                    "goal": goal,
                    "reason": "change target",
                }
            ).encode(),
        )
        self.assertEqual(status, 202)
        self.assertEqual(revision["goalVersion"], "2")
        self.assertEqual(revision["previousGoalVersion"], "1")
        self.assertEqual(revision["phase"], "QUEUED")
        self.assertEqual(revision["taskRev"], "5")
        self.assertEqual(revision["commandId"], "cmd-2")

    def test_node_directory_heartbeat_and_command_pull_api(self):
        _, created = self.post_task()
        task_id = created["taskId"]
        request = p2_request()
        status, page = self.app.handle(
            "GET",
            "/v1/nodes/N3/commands?afterCursor=0&waitSeconds=0",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [command["commandId"] for command in page["commands"]],
            [created["commandId"]],
        )
        self.assertEqual(page["nextCursor"], "1")

        status, claim = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/claim",
            {"Idempotency-Key": "claim-1"},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        status, heartbeat = self.app.handle(
            "PUT",
            "/v1/nodes/N3/heartbeat",
            {"Idempotency-Key": "heartbeat-1"},
            json.dumps(
                {
                    "deviceVersion": "node-1.0",
                    "capabilities": [
                        {"action": "write", "mode": "IMPLEMENT"}
                    ],
                    "currentLease": {
                        "taskId": task_id,
                        "runId": claim["runId"],
                        "epoch": claim["epoch"],
                    },
                    "lastCursor": "1",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertTrue(heartbeat["leaseRenewal"]["renewed"])
        self.assertEqual(heartbeat["revokedDevices"], [])

        status, directory = self.app.handle(
            "GET",
            (
                f"/v1/projects/{request['projectId']}/nodes"
                f"?harness={request['harness']}&requiredMode=IMPLEMENT"
            ),
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(directory["nodes"]), 1)
        self.assertEqual(directory["nodes"][0]["nodeId"], "N3")
        self.assertEqual(directory["nodes"][0]["availableActions"], ["write"])
        self.assertEqual(directory["nodes"][0]["capabilityRef"], "K1")

        status, page_after_claim = self.app.handle(
            "GET",
            "/v1/nodes/N3/commands?afterCursor=0&waitSeconds=0",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(page_after_claim["commands"], [])

    def test_events_and_bundle_api(self):
        _, created = self.post_task()
        status, claim = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/claim",
            {"Idempotency-Key": "claim-1"},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        status, _ = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/receipts",
            {"Idempotency-Key": "receipt-1"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": claim["epoch"],
                    "receiptSeq": "1",
                    "status": "APPLIED",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        status, events = self.app.handle(
            "POST",
            f"/v1/runs/{claim['runId']}/events",
            {"Idempotency-Key": "e1-1"},
            json.dumps(
                {
                    "epoch": "1",
                    "streamId": "node-N3-R1",
                    "events": [run_event("EVT0", "0")],
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(events["contiguousSeq"], "0")
        self.assertEqual(events["duplicateIds"], [])

        status, bundle = self.app.handle(
            "POST",
            f"/v1/runs/{claim['runId']}/bundles",
            {"Idempotency-Key": "e2-1"},
            json.dumps(
                {
                    "workspaceRev": "W1",
                    "goalVersion": "1",
                    "planRef": "S1",
                    "bundleRef": "B1",
                    "assertionResults": [assertion_result("AC01", "PASS")],
                    "artifactRef": "artifact:W1",
                }
            ).encode(),
        )
        self.assertEqual(status, 201)
        self.assertFalse(bundle["acceptanceEligible"])
        self.assertEqual(bundle["unresolvedEffects"], ["call:X1"])

    def test_trusted_header_identity_resolver(self):
        app = CoordinatorApp(
            self.service,
            actor_resolver=trusted_header_actor_resolver(),
        )
        body = json.dumps(p2_request()).encode()
        status, missing = app.handle(
            "POST",
            "/v1/tasks",
            {"Idempotency-Key": "trusted-task-1"},
            body,
        )
        self.assertEqual(status, 401)
        self.assertEqual(missing["code"], "UNAUTHENTICATED")
        status, created = app.handle(
            "POST",
            "/v1/tasks",
            {
                "Idempotency-Key": "trusted-task-1",
                "X-Authenticated-Subject": "actor:U7",
            },
            body,
        )
        self.assertEqual(status, 201)
        self.assertEqual(created["taskId"], "task-1")

    def test_task_detail_approvals_and_event_projection_api(self):
        created = create_task(self.service)
        claimed = self.service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        self.service.submit_receipt(
            created.command_id,
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        self.service.hold_task(created.task_id, expected_rev=3)
        expires_at = "2026-12-22T09:15:00Z"
        approval = self.service.open_approval(
            run_id=claimed.run_id,
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=correction_bound_facts(
                claimed.run_id,
                expires_at=expires_at,
            ),
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at=expires_at,
            idempotency_key="open-1",
        )
        status, task = self.app.handle(
            "GET",
            "/v1/tasks/task-1",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(task["approvals"][0]["approvalId"], approval["approvalId"])
        self.assertEqual(task["approvals"][0]["state"], "PENDING")
        status, page = self.app.handle(
            "GET",
            "/v1/tasks/task-1/events?limit=2",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(page["items"]), 2)
        status, filtered = self.app.handle(
            "GET",
            "/v1/tasks/task-1/events?kind=ApprovalOpened",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(filtered["items"]), 1)
        self.assertEqual(filtered["items"][0]["kind"], "ApprovalOpened")

    def test_pairing_confirmation_requires_matching_trusted_subject(self):
        store, service, _ = make_service(enforce_pairing_identity=True)
        self.addCleanup(store.close)
        app = CoordinatorApp(
            service,
            actor_resolver=trusted_header_actor_resolver(),
        )
        pairing = service.create_pairing(
            project_id="P9",
            desktop_identity="desktop-U1",
            expires_in="10m",
            idempotency_key="pair-bind-api",
        )
        body = json.dumps(
            {
                "ticket": pairing["ticket"],
                "mobileIdentity": "actor:U8",
                "confirmation": {},
            }
        ).encode()
        status, missing = app.handle(
            "POST",
            f"/v1/pairings/{pairing['pairingId']}/confirm",
            {"Idempotency-Key": "confirm-api-none"},
            body,
        )
        self.assertEqual(status, 401)
        self.assertEqual(missing["code"], "UNAUTHENTICATED")
        status, forbidden = app.handle(
            "POST",
            f"/v1/pairings/{pairing['pairingId']}/confirm",
            {
                "Idempotency-Key": "confirm-api-wrong",
                "X-Authenticated-Subject": "actor:U7",
            },
            body,
        )
        self.assertEqual(status, 403)
        self.assertEqual(forbidden["code"], "FORBIDDEN")
        status, confirmed = app.handle(
            "POST",
            f"/v1/pairings/{pairing['pairingId']}/confirm",
            {
                "Idempotency-Key": "confirm-api-right",
                "X-Authenticated-Subject": "actor:U8",
            },
            body,
        )
        self.assertEqual(status, 200)
        self.assertEqual(confirmed["owner"], "actor:U8")

    def test_task_reads_use_trusted_actor_or_assigned_node(self):
        store, service, _ = make_service(enforce_device_scope=True)
        self.addCleanup(store.close)
        pairing = service.create_pairing(
            project_id="P9",
            desktop_identity="desktop-U1",
            expires_in="10m",
            idempotency_key="pair-read-api",
        )
        service.confirm_pairing(
            pairing["pairingId"],
            ticket=pairing["ticket"],
            mobile_identity="actor:U7",
            confirmation={"scope": {"projectId": "P9"}},
            idempotency_key="confirm-read-api",
        )
        created = create_task(service)
        service.heartbeat(
            "N3",
            device_version="node-1.0",
            capabilities=[{"action": "write", "mode": "IMPLEMENT"}],
            current_lease={},
            last_cursor="0",
        )
        app = CoordinatorApp(
            service,
            actor_resolver=trusted_header_actor_resolver(),
        )
        status, _ = app.handle("GET", "/v1/tasks/task-1", {}, b"")
        self.assertEqual(status, 401)
        status, task = app.handle(
            "GET",
            "/v1/tasks/task-1",
            {"X-Node-Id": "N3"},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(task["taskId"], "task-1")
        status, task = app.handle(
            "GET",
            "/v1/tasks/task-1",
            {"X-Authenticated-Subject": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200)
        status, _ = app.handle(
            "GET",
            "/v1/tasks/task-1",
            {"X-Authenticated-Subject": "actor:U8"},
            b"",
        )
        self.assertEqual(status, 403)
        status, page = app.handle(
            "GET",
            "/v1/tasks/task-1/events?limit=1",
            {"X-Node-Id": "N3"},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(page["items"][0]["taskId"], "task-1")
        status, _ = app.handle(
            "GET",
            "/v1/tasks/task-1/events",
            {},
            b"",
        )
        self.assertEqual(status, 401)

    def test_task_list_and_policy_hold_api(self):
        created = create_task(self.service)
        claimed = self.service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        self.service.submit_receipt(
            created.command_id,
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        status, page = self.app.handle(
            "GET",
            "/v1/tasks?projectId=P9&creator=actor%3AU7&limit=1",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(page["items"][0]["taskId"], "task-1")
        self.assertEqual(page["items"][0]["phase"], "RUNNING")
        body = json.dumps(
            {
                "expectedTaskRev": "3",
                "reason": "policy pause",
            }
        ).encode()
        status, held = self.app.handle(
            "POST",
            "/v1/tasks/task-1/hold",
            {"Idempotency-Key": "hold-api-1"},
            body,
        )
        self.assertEqual(status, 200)
        self.assertEqual(held["phase"], "HOLDING")
        self.assertEqual(held["rev"], "4")
        status, missing = self.app.handle(
            "POST",
            "/v1/tasks/task-1/hold",
            {},
            body,
        )
        self.assertEqual(status, 400)
        self.assertEqual(missing["code"], "INVALID_REQUEST")

    def test_heartbeat_self_registration_api(self):
        status, before = self.app.handle(
            "GET",
            "/v1/projects/P9/nodes",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(before["nodes"], [])

        heartbeat_body = {
            "deviceVersion": "node-2.0",
            "capabilities": [{"action": "write", "mode": "IMPLEMENT"}],
            "currentLease": {},
            "lastCursor": "0",
            "projectId": "P9",
            "harness": "codex",
            "capabilityRef": "K1",
        }
        status, heartbeat = self.app.handle(
            "PUT",
            "/v1/nodes/N9/heartbeat",
            {"Idempotency-Key": "heartbeat-reg-1"},
            json.dumps(heartbeat_body).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(heartbeat["revokedDevices"], [])

        status, directory = self.app.handle(
            "GET",
            "/v1/projects/P9/nodes?harness=codex&requiredMode=IMPLEMENT",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [node["nodeId"] for node in directory["nodes"]],
            ["N9"],
        )
        node = directory["nodes"][0]
        self.assertEqual(node["capabilityRef"], "K1")
        self.assertEqual(node["availableActions"], ["write"])
        self.assertEqual(node["environment"]["harness"], "codex")
        self.assertEqual(node["environment"]["deviceVersion"], "node-2.0")

        # Backwards-compatible heartbeat without optional self-registration.
        status, _ = self.app.handle(
            "PUT",
            "/v1/nodes/N9/heartbeat",
            {"Idempotency-Key": "heartbeat-reg-2"},
            json.dumps(
                {
                    "deviceVersion": "node-2.1",
                    "capabilities": [
                        {"action": "write", "mode": "IMPLEMENT"}
                    ],
                    "currentLease": {},
                    "lastCursor": "1",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        status, directory = self.app.handle(
            "GET",
            "/v1/projects/P9/nodes?harness=codex",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(directory["nodes"]), 1)
        self.assertEqual(
            directory["nodes"][0]["environment"]["deviceVersion"],
            "node-2.1",
        )

        status, invalid = self.app.handle(
            "PUT",
            "/v1/nodes/N9/heartbeat",
            {"Idempotency-Key": "heartbeat-reg-bad"},
            json.dumps({**heartbeat_body, "projectId": 42}).encode(),
        )
        self.assertEqual(status, 400)
        self.assertEqual(invalid["code"], "INVALID_REQUEST")

    def test_p4_task_command_api(self):
        status, created = self.post_task()
        self.assertEqual(status, 201)
        task_id = created["taskId"]
        status, initial_task = self.app.handle(
            "GET",
            f"/v1/tasks/{task_id}",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertIsNone(initial_task["currentRunId"])
        self.assertIsNone(initial_task["currentRunEpoch"])
        self.assertIsNone(initial_task["latestControlCommand"])
        status, claim = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/claim",
            {"Idempotency-Key": "claim-1"},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        status, receipt = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/receipts",
            {"Idempotency-Key": "receipt-1"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": claim["epoch"],
                    "receiptSeq": "1",
                    "status": "APPLIED",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(receipt["taskPhase"], "RUNNING")
        self.assertEqual(receipt["taskRev"], "3")

        valid_body = {
            "expectedTaskRev": "3",
            "runId": "run-1",
            "epoch": "1",
            "kind": "REQUEST_STOP",
            "reason": "operator requested stop",
        }
        status, unknown = self.app.handle(
            "POST",
            "/v1/tasks/missing/commands",
            {"Idempotency-Key": "p4-missing-task"},
            json.dumps(valid_body).encode(),
        )
        self.assertEqual(status, 404)
        self.assertEqual(unknown["code"], "NOT_FOUND")
        status, missing_key = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            {"X-Actor": "actor:U7"},
            json.dumps(valid_body).encode(),
        )
        self.assertEqual(status, 400)
        self.assertEqual(missing_key["code"], "INVALID_REQUEST")
        status, missing_reason = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            {"Idempotency-Key": "p4-missing-reason"},
            json.dumps(
                {key: value for key, value in valid_body.items() if key != "reason"}
            ).encode(),
        )
        self.assertEqual(status, 400)
        status, unsupported = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            {"Idempotency-Key": "p4-unsupported-kind"},
            json.dumps({**valid_body, "kind": "HOLD_WORKFLOW"}).encode(),
        )
        self.assertEqual(status, 422)
        self.assertEqual(unsupported["code"], "UNSUPPORTED")
        status, stale_rev = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            {"Idempotency-Key": "p4-stale-rev"},
            json.dumps({**valid_body, "expectedTaskRev": "2"}).encode(),
        )
        self.assertEqual(status, 409)
        self.assertEqual(stale_rev["code"], "REV_CONFLICT")
        status, stale_run = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            {"Idempotency-Key": "p4-stale-run"},
            json.dumps({**valid_body, "runId": "run-999"}).encode(),
        )
        self.assertEqual(status, 409)
        self.assertEqual(stale_run["code"], "RUN_CONFLICT")
        status, stale_epoch = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            {"Idempotency-Key": "p4-stale-epoch"},
            json.dumps({**valid_body, "epoch": "2"}).encode(),
        )
        self.assertEqual(status, 412)
        self.assertEqual(stale_epoch["code"], "EPOCH_STALE")

        status, command = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            {"Idempotency-Key": "p4-api-1", "X-Actor": "actor:U7"},
            json.dumps(valid_body).encode(),
        )
        self.assertEqual(status, 202)
        self.assertEqual(command["taskId"], task_id)
        self.assertEqual(command["commandId"], "cmd-2")
        self.assertEqual(command["kind"], "REQUEST_STOP")
        self.assertEqual(command["status"], "PENDING")
        self.assertEqual(command["phase"], "STOPPING")
        self.assertEqual(command["taskRev"], "4")
        self.assertEqual(command["commandUrl"], "/v1/commands/cmd-2")

        status, replay = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            {"Idempotency-Key": "p4-api-1", "X-Actor": "actor:U7"},
            json.dumps(valid_body).encode(),
        )
        self.assertEqual(status, 202)
        self.assertEqual(replay, command)

        status, task = self.app.handle("GET", f"/v1/tasks/{task_id}", {}, b"")
        self.assertEqual(status, 200)
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "4")
        status, command_view = self.app.handle(
            "GET",
            "/v1/commands/cmd-2",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(command_view["kind"], "REQUEST_STOP")
        self.assertEqual(command_view["status"], "PENDING")
        self.assertEqual(command_view["runId"], "run-1")
        self.assertEqual(command_view["epoch"], "1")
        self.assertEqual(command_view["expectedPhase"], "STOPPING")
        self.assertEqual(command_view["targetNodeId"], "N3")

        status, page = self.app.handle(
            "GET",
            "/v1/nodes/N3/commands?afterCursor=0&waitSeconds=0",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["commandId"] for item in page["commands"]],
            ["cmd-2"],
        )
        self.assertEqual(page["commands"][0]["kind"], "REQUEST_STOP")

        status, claimed = self.app.handle(
            "POST",
            "/v1/commands/cmd-2/claim",
            {"Idempotency-Key": "claim-2"},
            json.dumps(
                {
                    "nodeId": "N3",
                    "capabilityRef": "K1",
                    "expectedEpoch": "1",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(claimed["runId"], "run-1")
        status, degraded = self.app.handle(
            "POST",
            "/v1/commands/cmd-2/receipts",
            {"Idempotency-Key": "receipt-2"},
            json.dumps(
                {
                    "runId": "run-1",
                    "epoch": "1",
                    "receiptSeq": "1",
                    "status": "UNKNOWN",
                    "observedAt": "2026-12-22T09:01:00Z",
                    "reason": "native turn cancellation is not supported",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(degraded["taskPhase"], "STOPPING")
        self.assertEqual(degraded["taskRev"], "4")
        self.assertEqual(degraded["commandStatus"], "UNKNOWN")

        status, task = self.app.handle("GET", f"/v1/tasks/{task_id}", {}, b"")
        self.assertEqual(status, 200)
        self.assertEqual(task["phase"], "STOPPING")
        status, command_view = self.app.handle(
            "GET",
            "/v1/commands/cmd-2",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(command_view["status"], "UNKNOWN")
        self.assertEqual(
            command_view["nativeReceipt"]["reason"],
            "native turn cancellation is not supported",
        )

    def test_p4_task_command_authorization_api(self):
        store, service, _ = make_service(enforce_device_scope=True)
        self.addCleanup(store.close)
        pairing = service.create_pairing(
            project_id="P9",
            desktop_identity="desktop-U1",
            expires_in="10m",
            idempotency_key="pair-command-api",
        )
        service.confirm_pairing(
            pairing["pairingId"],
            ticket=pairing["ticket"],
            mobile_identity="actor:U7",
            confirmation={"scope": {"projectId": "P9"}},
            idempotency_key="confirm-command-api",
        )
        created = create_task(service)
        claimed = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        service.submit_receipt(
            created.command_id,
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        app = CoordinatorApp(
            service,
            actor_resolver=trusted_header_actor_resolver(),
        )
        body = json.dumps(
            {
                "expectedTaskRev": "3",
                "runId": claimed.run_id,
                "epoch": str(claimed.epoch),
                "kind": "REQUEST_STOP",
                "reason": "operator requested stop",
            }
        ).encode()
        status, missing = app.handle(
            "POST",
            "/v1/tasks/task-1/commands",
            {"Idempotency-Key": "p4-auth-none"},
            body,
        )
        self.assertEqual(status, 401)
        self.assertEqual(missing["code"], "UNAUTHENTICATED")
        status, wrong_actor = app.handle(
            "POST",
            "/v1/tasks/task-1/commands",
            {
                "Idempotency-Key": "p4-auth-other",
                "X-Authenticated-Subject": "actor:U8",
            },
            body,
        )
        self.assertEqual(status, 403)
        self.assertEqual(wrong_actor["code"], "FORBIDDEN")
        status, wrong_node = app.handle(
            "POST",
            "/v1/tasks/task-1/commands",
            {
                "Idempotency-Key": "p4-auth-node-4",
                "X-Node-Id": "N4",
            },
            body,
        )
        self.assertEqual(status, 403)
        status, by_actor = app.handle(
            "POST",
            "/v1/tasks/task-1/commands",
            {
                "Idempotency-Key": "p4-auth-creator",
                "X-Authenticated-Subject": "actor:U7",
            },
            body,
        )
        self.assertEqual(status, 202)
        self.assertEqual(by_actor["phase"], "STOPPING")

        second = create_task(
            service,
            client_task_id="draft-second",
            idempotency_key="second-task",
        )
        second_claim = service.claim_command(
            second.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        service.submit_receipt(
            second.command_id,
            run_id=second_claim.run_id,
            epoch=second_claim.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        second_body = json.dumps(
            {
                "expectedTaskRev": "3",
                "runId": second_claim.run_id,
                "epoch": str(second_claim.epoch),
                "kind": "REQUEST_STOP",
                "reason": "assigned node requested stop",
            }
        ).encode()
        status, by_node = app.handle(
            "POST",
            f"/v1/tasks/{second.task_id}/commands",
            {
                "Idempotency-Key": "p4-auth-node",
                "X-Node-Id": "N3",
            },
            second_body,
        )
        self.assertEqual(status, 202)
        self.assertEqual(by_node["phase"], "STOPPING")

    def test_pairing_and_device_revocation_api(self):
        _, created = self.post_task()
        status, claim = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/claim",
            {"Idempotency-Key": "claim-1"},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        status, pairing = self.app.handle(
            "POST",
            "/v1/pairings",
            {"Idempotency-Key": "pair-1"},
            json.dumps(
                {
                    "projectId": "P9",
                    "desktopIdentity": "desktop-U1",
                    "expiresIn": "10m",
                }
            ).encode(),
        )
        self.assertEqual(status, 201)
        self.assertEqual(pairing["pairingId"], "pairing-1")

        status, device = self.app.handle(
            "POST",
            f"/v1/pairings/{pairing['pairingId']}/confirm",
            {"Idempotency-Key": "confirm-1"},
            json.dumps(
                {
                    "ticket": pairing["ticket"],
                    "mobileIdentity": "actor:U8",
                    "confirmation": {"scope": {"projectId": "P9"}},
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(device["deviceId"], "device-1")

        status, revoked = self.app.handle(
            "POST",
            f"/v1/devices/{device['deviceId']}/revoke",
            {
                "Idempotency-Key": "revoke-1",
                "X-Actor": "actor:U8",
            },
            json.dumps(
                {
                    "expectedDeviceRev": "1",
                    "reason": "lost phone",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(revoked["status"], "REVOKED")
        self.assertEqual(revoked["bindingRev"], "2")

        status, heartbeat = self.app.handle(
            "PUT",
            "/v1/nodes/N3/heartbeat",
            {"Idempotency-Key": "heartbeat-1"},
            json.dumps(
                {
                    "deviceVersion": "node-1.0",
                    "capabilities": [],
                    "currentLease": {
                        "taskId": created["taskId"],
                        "runId": claim["runId"],
                        "epoch": claim["epoch"],
                    },
                    "lastCursor": "0",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(heartbeat["revokedDevices"], ["device-1"])

    def test_project_claims_authorize_task_reads_hold_and_approval_api(self):
        store, service, clock, app = self.scoped_trusted_app()
        claims = {
            "X-Authenticated-Subject": "actor:U7",
            "X-Authenticated-Projects": "P9",
        }
        status, created = app.handle(
            "POST",
            "/v1/tasks",
            {**claims, "Idempotency-Key": "claims-task-1"},
            self.task_body(),
        )
        self.assertEqual(status, 201)
        task_id = created["taskId"]
        self.assertEqual(task_id, "task-1")

        status, page = app.handle("GET", "/v1/tasks", claims, b"")
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["taskId"] for item in page["items"]],
            ["task-1"],
        )
        status, denied_list = app.handle(
            "GET",
            "/v1/tasks?projectId=P10",
            claims,
            b"",
        )
        self.assertEqual(status, 403)
        self.assertEqual(denied_list["code"], "FORBIDDEN")
        status, denied_read = app.handle(
            "GET",
            f"/v1/tasks/{task_id}",
            {"X-Authenticated-Subject": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 403)
        status, denied_owner = app.handle(
            "GET",
            f"/v1/tasks/{task_id}",
            {
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": "P9",
            },
            b"",
        )
        self.assertEqual(status, 403)
        status, task = app.handle(
            "GET",
            f"/v1/tasks/{task_id}",
            claims,
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(task["phase"], "QUEUED")
        status, events = app.handle(
            "GET",
            f"/v1/tasks/{task_id}/events",
            claims,
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(events["items"][0]["taskId"], task_id)

        claim = self.claim_and_apply_start(app, created["commandId"])
        status, held = app.handle(
            "POST",
            f"/v1/tasks/{task_id}/hold",
            {**claims, "Idempotency-Key": "claims-hold"},
            json.dumps(
                {
                    "expectedTaskRev": "3",
                    "reason": "hold with project claims",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(held["phase"], "HOLDING")
        self.assertEqual(held["rev"], "4")

        expires_at = "2026-12-22T09:15:00Z"
        status, approval = app.handle(
            "POST",
            f"/v1/runs/{claim['runId']}/approvals",
            {"Idempotency-Key": "claims-open"},
            json.dumps(
                {
                    "kind": "CORRECTION",
                    "decisionRef": "D1",
                    "expectedTaskRev": "4",
                    "boundFacts": correction_bound_facts(
                        claim["runId"],
                        expires_at=expires_at,
                    ),
                    "choices": [
                        "CORRECT",
                        "REPLAN",
                        "REQUEST_REVISION",
                        "CANCEL",
                    ],
                    "expiresAt": expires_at,
                }
            ).encode(),
        )
        self.assertEqual(status, 201)
        self.assertEqual(approval["taskRev"], "5")
        decision_body = {
            "choice": "CORRECT",
            "expectedTaskRev": "5",
            "expectedApprovalRev": "1",
            "boundDigest": approval["boundDigest"],
            "reason": "keep scope",
        }
        status, denied_decision = app.handle(
            "POST",
            f"/v1/approvals/{approval['approvalId']}/decisions",
            {
                "Idempotency-Key": "claims-decision-other",
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": "P9",
            },
            json.dumps(decision_body).encode(),
        )
        self.assertEqual(status, 403)
        status, decision = app.handle(
            "POST",
            f"/v1/approvals/{approval['approvalId']}/decisions",
            {**claims, "Idempotency-Key": "claims-decision"},
            json.dumps(decision_body).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(decision["taskPhase"], "CORRECTING")
        self.assertEqual(decision["taskRev"], "6")
        self.assertEqual(decision["commandId"], "cmd-2")

    def test_project_claims_authorize_p4_and_goal_revision_api(self):
        store, service, clock, app = self.scoped_trusted_app()
        claims = {
            "X-Authenticated-Subject": "actor:U7",
            "X-Authenticated-Projects": "P9",
        }
        status, created = app.handle(
            "POST",
            "/v1/tasks",
            {**claims, "Idempotency-Key": "claims-p4-task"},
            self.task_body(),
        )
        self.assertEqual(status, 201)
        claim = self.claim_and_apply_start(app, created["commandId"])
        p4_body = {
            "expectedTaskRev": "3",
            "runId": claim["runId"],
            "epoch": claim["epoch"],
            "kind": "REQUEST_STOP",
            "reason": "claims stop",
        }
        status, denied = app.handle(
            "POST",
            f"/v1/tasks/{created['taskId']}/commands",
            {
                "Idempotency-Key": "claims-p4-denied",
                "X-Authenticated-Subject": "actor:U7",
                "X-Authenticated-Projects": "P10",
            },
            json.dumps(p4_body).encode(),
        )
        self.assertEqual(status, 403)
        status, command = app.handle(
            "POST",
            f"/v1/tasks/{created['taskId']}/commands",
            {**claims, "Idempotency-Key": "claims-p4"},
            json.dumps(p4_body).encode(),
        )
        self.assertEqual(status, 202)
        self.assertEqual(command["phase"], "STOPPING")
        self.assertEqual(command["taskRev"], "4")

        status, second = app.handle(
            "POST",
            "/v1/tasks",
            {**claims, "Idempotency-Key": "claims-goal-task"},
            self.task_body(clientTaskId="claims-draft-2"),
        )
        self.assertEqual(status, 201)
        self.assertEqual(second["taskId"], "task-2")
        self.claim_and_apply_start(
            app,
            second["commandId"],
            prefix="claims-goal",
        )
        status, held = app.handle(
            "POST",
            f"/v1/tasks/{second['taskId']}/hold",
            {**claims, "Idempotency-Key": "claims-goal-hold"},
            json.dumps(
                {
                    "expectedTaskRev": "3",
                    "reason": "hold before revision",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(held["phase"], "HOLDING")
        goal = p2_request()["goal"]
        goal["instructionRef"] = "user-message:T42:instruction-claims"
        status, revision = app.handle(
            "POST",
            f"/v1/tasks/{second['taskId']}/goals",
            {**claims, "Idempotency-Key": "claims-goal"},
            json.dumps(
                {
                    "expectedTaskRev": "4",
                    "parentGoalVersion": "1",
                    "goal": goal,
                    "reason": "revise with project claims",
                }
            ).encode(),
        )
        self.assertEqual(status, 202)
        self.assertEqual(revision["phase"], "QUEUED")
        self.assertEqual(revision["goalVersion"], "2")
        self.assertEqual(revision["taskRev"], "5")

    def test_project_claims_list_and_read_filtering_api(self):
        store, service, clock, app = self.scoped_trusted_app()
        both = {
            "X-Authenticated-Subject": "actor:U7",
            "X-Authenticated-Projects": "P9,P10",
        }
        status, first = app.handle(
            "POST",
            "/v1/tasks",
            {**both, "Idempotency-Key": "filter-task-1"},
            self.task_body(),
        )
        self.assertEqual(status, 201)
        status, second = app.handle(
            "POST",
            "/v1/tasks",
            {**both, "Idempotency-Key": "filter-task-2"},
            self.task_body(
                projectId="P10",
                nodeId="N4",
                clientTaskId="filter-draft-2",
            ),
        )
        self.assertEqual(status, 201)
        self.assertEqual(
            [first["taskId"], second["taskId"]],
            ["task-1", "task-2"],
        )

        p9 = {
            "X-Authenticated-Subject": "actor:U7",
            "X-Authenticated-Projects": "P9",
        }
        status, page = app.handle("GET", "/v1/tasks", p9, b"")
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["taskId"] for item in page["items"]],
            ["task-1"],
        )
        status, denied = app.handle(
            "GET",
            "/v1/tasks?projectId=P10",
            p9,
            b"",
        )
        self.assertEqual(status, 403)
        status, denied_task = app.handle(
            "GET",
            "/v1/tasks/task-2",
            p9,
            b"",
        )
        self.assertEqual(status, 403)
        status, denied_events = app.handle(
            "GET",
            "/v1/tasks/task-2/events",
            p9,
            b"",
        )
        self.assertEqual(status, 403)

        status, page_both = app.handle("GET", "/v1/tasks", both, b"")
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["taskId"] for item in page_both["items"]],
            ["task-2", "task-1"],
        )
        status, task = app.handle("GET", "/v1/tasks/task-2", both, b"")
        self.assertEqual(status, 200)
        self.assertEqual(task["projectId"], "P10")
        status, events = app.handle(
            "GET",
            "/v1/tasks/task-2/events",
            both,
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(events["items"][0]["taskId"], "task-2")
        status, other_actor = app.handle(
            "GET",
            "/v1/tasks/task-1",
            {
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": "P9,P10",
            },
            b"",
        )
        self.assertEqual(status, 403)

    def test_project_claims_fallback_spoofing_and_header_config_api(self):
        store, service, clock, app = self.scoped_trusted_app()
        subject_only = {"X-Authenticated-Subject": "actor:U7"}
        status, denied = app.handle(
            "POST",
            "/v1/tasks",
            {**subject_only, "Idempotency-Key": "fallback-task-1"},
            self.task_body(),
        )
        self.assertEqual(status, 403)

        pairing = service.create_pairing(
            project_id="P9",
            desktop_identity="desktop-U1",
            expires_in="10m",
            idempotency_key="fallback-pair",
        )
        service.confirm_pairing(
            pairing["pairingId"],
            ticket=pairing["ticket"],
            mobile_identity="actor:U7",
            confirmation={"scope": {"projectId": "P9"}},
            idempotency_key="fallback-confirm",
        )
        status, created = app.handle(
            "POST",
            "/v1/tasks",
            {**subject_only, "Idempotency-Key": "fallback-task-1"},
            self.task_body(),
        )
        self.assertEqual(status, 201)
        self.assertEqual(created["taskId"], "task-1")
        status, page = app.handle("GET", "/v1/tasks", subject_only, b"")
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["taskId"] for item in page["items"]],
            ["task-1"],
        )

        status, override = app.handle(
            "POST",
            "/v1/tasks",
            {
                "X-Authenticated-Subject": "actor:U7",
                "X-Authenticated-Projects": "P10",
                "Idempotency-Key": "fallback-claim-override",
            },
            self.task_body(clientTaskId="fallback-draft-override"),
        )
        self.assertEqual(status, 403)
        status, claimed_p10 = app.handle(
            "POST",
            "/v1/tasks",
            {
                "X-Authenticated-Subject": "actor:U7",
                "X-Authenticated-Projects": "P10",
                "Idempotency-Key": "fallback-claim-p10",
            },
            self.task_body(
                projectId="P10",
                nodeId="N4",
                clientTaskId="fallback-draft-p10",
            ),
        )
        self.assertEqual(status, 201)
        self.assertEqual(claimed_p10["taskId"], "task-2")
        status, page = app.handle("GET", "/v1/tasks", subject_only, b"")
        self.assertEqual(
            [item["taskId"] for item in page["items"]],
            ["task-1"],
        )
        status, p10_page = app.handle(
            "GET",
            "/v1/tasks",
            {
                "X-Authenticated-Subject": "actor:U7",
                "X-Authenticated-Projects": "P10",
            },
            b"",
        )
        self.assertEqual(
            [item["taskId"] for item in p10_page["items"]],
            ["task-2"],
        )

        store2, service2, clock2 = make_service(enforce_device_scope=True)
        self.addCleanup(store2.close)
        dev_app = CoordinatorApp(service2)
        status, spoof = dev_app.handle(
            "POST",
            "/v1/tasks",
            {
                "X-Actor": "actor:U8",
                "X-Authenticated-Projects": "P9",
                "Idempotency-Key": "spoof-dev",
            },
            self.task_body(),
        )
        self.assertEqual(status, 403)
        self.assertEqual(spoof["code"], "FORBIDDEN")

        store3, service3, clock3 = make_service(enforce_device_scope=True)
        self.addCleanup(store3.close)
        custom_app = CoordinatorApp(
            service3,
            actor_resolver=trusted_header_actor_resolver(
                projects_header_name="X-Custom-Projects"
            ),
        )
        status, wrong_header = custom_app.handle(
            "POST",
            "/v1/tasks",
            {
                "X-Authenticated-Subject": "actor:U7",
                "X-Authenticated-Projects": "P9",
                "Idempotency-Key": "custom-default-header",
            },
            self.task_body(),
        )
        self.assertEqual(status, 403)
        status, right_header = custom_app.handle(
            "POST",
            "/v1/tasks",
            {
                "X-Authenticated-Subject": "actor:U7",
                "X-Custom-Projects": "P9",
                "Idempotency-Key": "custom-ok",
            },
            self.task_body(),
        )
        self.assertEqual(status, 201)

        store4, service4, clock4 = make_service(enforce_device_scope=True)
        self.addCleanup(store4.close)
        disabled_app = CoordinatorApp(
            service4,
            actor_resolver=trusted_header_actor_resolver(
                projects_header_name=None
            ),
        )
        status, disabled = disabled_app.handle(
            "POST",
            "/v1/tasks",
            {
                "X-Authenticated-Subject": "actor:U7",
                "X-Authenticated-Projects": "P9",
                "Idempotency-Key": "disabled-claims",
            },
            self.task_body(),
        )
        self.assertEqual(status, 403)

    def test_project_claims_header_validation_api(self):
        store, service, clock, app = self.scoped_trusted_app()
        status, created = app.handle(
            "POST",
            "/v1/tasks",
            {
                "X-Authenticated-Subject": "actor:U7",
                "X-Authenticated-Projects": '["P9","P10"]',
                "Idempotency-Key": "json-claims-1",
            },
            self.task_body(),
        )
        self.assertEqual(status, 201)
        status, created_p10 = app.handle(
            "POST",
            "/v1/tasks",
            {
                "X-Authenticated-Subject": "actor:U7",
                "X-Authenticated-Projects": " P10 , P10 , ",
                "Idempotency-Key": "comma-claims-2",
            },
            self.task_body(
                projectId="P10",
                nodeId="N4",
                clientTaskId="comma-draft-2",
            ),
        )
        self.assertEqual(status, 201)
        self.assertEqual(created["taskId"], "task-1")
        self.assertEqual(created_p10["taskId"], "task-2")

        bad_headers = (
            "*",
            "P9,*",
            '["P9", 7]',
            '["P9"',
            '{"P9": true}',
            "P9,\x01",
        )
        for index, raw in enumerate(bad_headers):
            with self.subTest(raw=raw):
                status, error = app.handle(
                    "POST",
                    "/v1/tasks",
                    {
                        "X-Authenticated-Subject": "actor:U7",
                        "X-Authenticated-Projects": raw,
                        "Idempotency-Key": f"bad-claims-{index}",
                    },
                    self.task_body(clientTaskId=f"bad-draft-{index}"),
                )
                self.assertEqual(status, 400)
                self.assertEqual(error["code"], "INVALID_PROJECT_CLAIMS")

        status, empty = app.handle(
            "POST",
            "/v1/tasks",
            {
                "X-Authenticated-Subject": "actor:U7",
                "X-Authenticated-Projects": "",
                "Idempotency-Key": "empty-claims",
            },
            self.task_body(clientTaskId="empty-draft"),
        )
        self.assertEqual(status, 403)
        status, commas = app.handle(
            "POST",
            "/v1/tasks",
            {
                "X-Authenticated-Subject": "actor:U7",
                "X-Authenticated-Projects": " , , ",
                "Idempotency-Key": "comma-only-claims",
            },
            self.task_body(clientTaskId="comma-only-draft"),
        )
        self.assertEqual(status, 403)
        status, unauth = app.handle(
            "POST",
            "/v1/tasks",
            {
                "X-Authenticated-Projects": "P9",
                "Idempotency-Key": "no-subject-claims",
            },
            self.task_body(clientTaskId="no-subject-draft"),
        )
        self.assertEqual(status, 401)
        self.assertEqual(unauth["code"], "UNAUTHENTICATED")

    def test_node_protocol_routes_require_node_token(self):
        app = CoordinatorApp(self.service, node_token="node-secret")
        token = {"X-Node-Token": "node-secret"}
        wrong = {"X-Node-Token": "wrong-secret"}
        heartbeat_body = json.dumps(
            {
                "deviceVersion": "node-1.0",
                "capabilities": [{"action": "write", "mode": "IMPLEMENT"}],
                "currentLease": {},
                "lastCursor": "0",
            }
        ).encode()
        nodes_before = self.store.query_one(
            "SELECT COUNT(*) AS n FROM nodes"
        )["n"]
        status, missing = app.handle(
            "PUT",
            "/v1/nodes/N9/heartbeat",
            {"Idempotency-Key": "hb-missing"},
            heartbeat_body,
        )
        self.assertEqual(status, 401)
        self.assertEqual(missing["code"], "NODE_UNAUTHENTICATED")
        status, invalid = app.handle(
            "PUT",
            "/v1/nodes/N9/heartbeat",
            {"Idempotency-Key": "hb-wrong", **wrong},
            heartbeat_body,
        )
        self.assertEqual(status, 403)
        self.assertEqual(invalid["code"], "NODE_FORBIDDEN")
        status, empty = app.handle(
            "PUT",
            "/v1/nodes/N9/heartbeat",
            {"Idempotency-Key": "hb-empty", "X-Node-Token": ""},
            heartbeat_body,
        )
        self.assertEqual(status, 401)
        self.assertEqual(empty["code"], "NODE_UNAUTHENTICATED")
        self.assertEqual(
            self.store.query_one("SELECT COUNT(*) AS n FROM nodes")["n"],
            nodes_before,
        )
        status, _ = app.handle(
            "PUT",
            "/v1/nodes/N9/heartbeat",
            {"Idempotency-Key": "hb-ok", **token},
            heartbeat_body,
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            self.store.query_one("SELECT COUNT(*) AS n FROM nodes")["n"],
            nodes_before + 1,
        )

        created = create_task(self.service)
        task_id = created.task_id
        command_id = created.command_id
        status, missing = app.handle(
            "GET",
            "/v1/nodes/N3/commands?afterCursor=0",
            {},
            b"",
        )
        self.assertEqual(status, 401)
        self.assertEqual(missing["code"], "NODE_UNAUTHENTICATED")
        status, invalid = app.handle(
            "GET",
            "/v1/nodes/N3/commands?afterCursor=0",
            wrong,
            b"",
        )
        self.assertEqual(status, 403)
        status, page = app.handle(
            "GET",
            "/v1/nodes/N3/commands?afterCursor=0",
            token,
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [command["commandId"] for command in page["commands"]],
            [command_id],
        )

        claim_body = json.dumps(
            {"nodeId": "N3", "capabilityRef": "K1"}
        ).encode()
        status, _ = app.handle(
            "POST",
            f"/v1/commands/{command_id}/claim",
            {"Idempotency-Key": "claim-missing"},
            claim_body,
        )
        self.assertEqual(status, 401)
        status, _ = app.handle(
            "POST",
            f"/v1/commands/{command_id}/claim",
            {"Idempotency-Key": "claim-wrong", **wrong},
            claim_body,
        )
        self.assertEqual(status, 403)
        self.assertEqual(self.service.get_command(command_id)["status"], "PENDING")
        self.assertEqual(
            self.store.query_one("SELECT COUNT(*) AS n FROM runs")["n"],
            0,
        )
        status, claimed = app.handle(
            "POST",
            f"/v1/commands/{command_id}/claim",
            {"Idempotency-Key": "claim-ok", **token},
            claim_body,
        )
        self.assertEqual(status, 200)
        self.assertEqual(claimed["runId"], "run-1")

        receipt_body = json.dumps(
            {
                "runId": "run-1",
                "epoch": "1",
                "receiptSeq": "1",
                "status": "APPLIED",
            }
        ).encode()
        status, _ = app.handle(
            "POST",
            f"/v1/commands/{command_id}/receipts",
            {"Idempotency-Key": "receipt-missing"},
            receipt_body,
        )
        self.assertEqual(status, 401)
        status, _ = app.handle(
            "POST",
            f"/v1/commands/{command_id}/receipts",
            {"Idempotency-Key": "receipt-wrong", **wrong},
            receipt_body,
        )
        self.assertEqual(status, 403)
        self.assertEqual(self.service.get_task(task_id)["phase"], "PREPARING")
        status, receipt = app.handle(
            "POST",
            f"/v1/commands/{command_id}/receipts",
            {"Idempotency-Key": "receipt-ok", **token},
            receipt_body,
        )
        self.assertEqual(status, 200)
        self.assertEqual(receipt["taskPhase"], "RUNNING")

        event_body = json.dumps(
            {
                "epoch": "1",
                "streamId": "node-N3-R1",
                "events": [
                    run_event(
                        "EVT0",
                        "0",
                        run_id="run-1",
                        task_id=task_id,
                        effect="NONE_CONFIRMED",
                        call_id=None,
                    )
                ],
            }
        ).encode()
        status, _ = app.handle(
            "POST",
            "/v1/runs/run-1/events",
            {"Idempotency-Key": "e1-missing"},
            event_body,
        )
        self.assertEqual(status, 401)
        status, _ = app.handle(
            "POST",
            "/v1/runs/run-1/events",
            {"Idempotency-Key": "e1-wrong", **wrong},
            event_body,
        )
        self.assertEqual(status, 403)
        self.assertEqual(
            self.store.query_one("SELECT COUNT(*) AS n FROM run_events")["n"],
            0,
        )
        status, events = app.handle(
            "POST",
            "/v1/runs/run-1/events",
            {"Idempotency-Key": "e1-ok", **token},
            event_body,
        )
        self.assertEqual(status, 200)
        self.assertEqual(events["contiguousSeq"], "0")

        before_hold = self.service.get_task(task_id)
        self.assertEqual(before_hold["phase"], "RUNNING")
        held = self.service.hold_task(
            task_id,
            expected_rev=int(before_hold["rev"]),
            reason="token approval flow",
        )
        self.assertEqual(held["phase"], "HOLDING")
        expires_at = "2026-12-22T09:15:00Z"
        approval_body = json.dumps(
            {
                "kind": "CORRECTION",
                "decisionRef": "D1",
                "expectedTaskRev": held["rev"],
                "boundFacts": correction_bound_facts(
                    "run-1",
                    expires_at=expires_at,
                ),
                "choices": [
                    "CORRECT",
                    "REPLAN",
                    "REQUEST_REVISION",
                    "CANCEL",
                ],
                "expiresAt": expires_at,
            }
        ).encode()
        status, _ = app.handle(
            "POST",
            "/v1/runs/run-1/approvals",
            {"Idempotency-Key": "a1-missing"},
            approval_body,
        )
        self.assertEqual(status, 401)
        status, _ = app.handle(
            "POST",
            "/v1/runs/run-1/approvals",
            {"Idempotency-Key": "a1-wrong", **wrong},
            approval_body,
        )
        self.assertEqual(status, 403)
        self.assertEqual(
            self.store.query_one("SELECT COUNT(*) AS n FROM approvals")["n"],
            0,
        )
        status, approval = app.handle(
            "POST",
            "/v1/runs/run-1/approvals",
            {"Idempotency-Key": "a1-ok", **token},
            approval_body,
        )
        self.assertEqual(status, 201)
        self.assertEqual(approval["approvalId"], "approval-1")

        decision = self.service.decide_approval(
            approval_id="approval-1",
            choice="CORRECT",
            expected_task_rev=int(approval["taskRev"]),
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="token-decision",
        )
        self.assertEqual(decision["commandId"], "cmd-2")
        status, _ = app.handle(
            "POST",
            "/v1/commands/cmd-2/claim",
            {"Idempotency-Key": "claim-correct-missing"},
            json.dumps(
                {
                    "nodeId": "N3",
                    "capabilityRef": "K1",
                    "expectedEpoch": "1",
                }
            ).encode(),
        )
        self.assertEqual(status, 401)
        status, _ = app.handle(
            "POST",
            "/v1/commands/cmd-2/claim",
            {"Idempotency-Key": "claim-correct-wrong", **wrong},
            json.dumps(
                {
                    "nodeId": "N3",
                    "capabilityRef": "K1",
                    "expectedEpoch": "1",
                }
            ).encode(),
        )
        self.assertEqual(status, 403)
        self.assertEqual(self.service.get_command("cmd-2")["status"], "PENDING")
        status, _ = app.handle(
            "POST",
            "/v1/commands/cmd-2/claim",
            {"Idempotency-Key": "claim-correct-ok", **token},
            json.dumps(
                {
                    "nodeId": "N3",
                    "capabilityRef": "K1",
                    "expectedEpoch": "1",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)

        consume_body = json.dumps(
            {
                "runId": "run-1",
                "epoch": "1",
                "observedWorkspaceRev": "W0",
                "boundDigest": approval["boundDigest"],
                "capabilityRef": "K1",
            }
        ).encode()
        status, _ = app.handle(
            "POST",
            "/v1/commands/cmd-2/consume",
            {"Idempotency-Key": "consume-missing"},
            consume_body,
        )
        self.assertEqual(status, 401)
        status, _ = app.handle(
            "POST",
            "/v1/commands/cmd-2/consume",
            {"Idempotency-Key": "consume-wrong", **wrong},
            consume_body,
        )
        self.assertEqual(status, 403)
        self.assertIsNone(
            self.store.query_one(
                "SELECT consumed_at FROM commands WHERE command_id = 'cmd-2'"
            )["consumed_at"]
        )
        status, consumption = app.handle(
            "POST",
            "/v1/commands/cmd-2/consume",
            {"Idempotency-Key": "consume-ok", **token},
            consume_body,
        )
        self.assertEqual(status, 200)
        self.assertIn("consumptionId", consumption)

        status, _ = app.handle(
            "POST",
            "/v1/commands/cmd-2/receipts",
            {"Idempotency-Key": "receipt-correct"},
            json.dumps(
                {
                    "runId": "run-1",
                    "epoch": "1",
                    "receiptSeq": "2",
                    "status": "APPLIED",
                }
            ).encode(),
        )
        self.assertEqual(status, 401)
        status, corrected = app.handle(
            "POST",
            "/v1/commands/cmd-2/receipts",
            {"Idempotency-Key": "receipt-correct-ok", **token},
            json.dumps(
                {
                    "runId": "run-1",
                    "epoch": "1",
                    "receiptSeq": "2",
                    "status": "APPLIED",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(corrected["taskPhase"], "RUNNING")

        bundle_body = json.dumps(
            {
                "workspaceRev": "W1",
                "goalVersion": "1",
                "planRef": "S1",
                "bundleRef": "B1",
                "assertionResults": [assertion_result("AC01", "PASS")],
                "artifactRef": "artifact:W1",
            }
        ).encode()
        status, _ = app.handle(
            "POST",
            "/v1/runs/run-1/bundles",
            {"Idempotency-Key": "e2-missing"},
            bundle_body,
        )
        self.assertEqual(status, 401)
        status, _ = app.handle(
            "POST",
            "/v1/runs/run-1/bundles",
            {"Idempotency-Key": "e2-wrong", **wrong},
            bundle_body,
        )
        self.assertEqual(status, 403)
        self.assertEqual(
            self.store.query_one(
                "SELECT COUNT(*) AS n FROM evidence_bundles"
            )["n"],
            0,
        )
        status, bundle = app.handle(
            "POST",
            "/v1/runs/run-1/bundles",
            {"Idempotency-Key": "e2-ok", **token},
            bundle_body,
        )
        self.assertEqual(status, 201)
        self.assertIn("bundleId", bundle)

    def test_node_marked_reads_and_hold_require_node_token(self):
        app = CoordinatorApp(self.service, node_token="node-secret")
        token = {"X-Node-Token": "node-secret"}
        wrong = {"X-Node-Token": "wrong-secret"}
        created = create_task(self.service)
        claimed = self.service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        self.service.submit_receipt(
            created.command_id,
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )

        for path in ("/v1/tasks/task-1", "/v1/tasks/task-1/events"):
            with self.subTest(path=path):
                status, _ = app.handle("GET", path, {}, b"")
                self.assertEqual(status, 200)
                status, body = app.handle(
                    "GET",
                    path,
                    {"X-Node-Id": "N3"},
                    b"",
                )
                self.assertEqual(status, 401)
                self.assertEqual(body["code"], "NODE_UNAUTHENTICATED")
                status, body = app.handle(
                    "GET",
                    path,
                    {"X-Node-Id": "N3", **wrong},
                    b"",
                )
                self.assertEqual(status, 403)
                self.assertEqual(body["code"], "NODE_FORBIDDEN")
                status, _ = app.handle(
                    "GET",
                    path,
                    {"X-Node-Id": "N3", **token},
                    b"",
                )
                self.assertEqual(status, 200)

        status, _ = app.handle("GET", "/v1/health", {"X-Node-Id": "N3"}, b"")
        self.assertEqual(status, 200)
        status, _ = app.handle(
            "GET",
            "/v1/projects/P9/nodes",
            {"X-Node-Id": "N3"},
            b"",
        )
        self.assertEqual(status, 200)

        hold_body = json.dumps(
            {"expectedTaskRev": "3", "reason": "node hold"}
        ).encode()
        status, _ = app.handle(
            "POST",
            "/v1/tasks/task-1/hold",
            {"Idempotency-Key": "hold-missing", "X-Node-Id": "N3"},
            hold_body,
        )
        self.assertEqual(status, 401)
        status, _ = app.handle(
            "POST",
            "/v1/tasks/task-1/hold",
            {"Idempotency-Key": "hold-wrong", "X-Node-Id": "N3", **wrong},
            hold_body,
        )
        self.assertEqual(status, 403)
        self.assertEqual(self.service.get_task("task-1")["phase"], "RUNNING")
        status, held = app.handle(
            "POST",
            "/v1/tasks/task-1/hold",
            {"Idempotency-Key": "hold-user"},
            hold_body,
        )
        self.assertEqual(status, 200)
        self.assertEqual(held["phase"], "HOLDING")

        second = create_task(
            self.service,
            client_task_id="draft-token-2",
            idempotency_key="token-task-2",
        )
        second_claim = self.service.claim_command(
            second.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        self.service.submit_receipt(
            second.command_id,
            run_id=second_claim.run_id,
            epoch=second_claim.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        status, held_node = app.handle(
            "POST",
            f"/v1/tasks/{second.task_id}/hold",
            {"Idempotency-Key": "hold-node-ok", "X-Node-Id": "N3", **token},
            json.dumps(
                {"expectedTaskRev": "3", "reason": "node hold with token"}
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(held_node["phase"], "HOLDING")

        expires_at = "2026-12-22T09:15:00Z"
        approval = self.service.open_approval(
            run_id=claimed.run_id,
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=correction_bound_facts(
                claimed.run_id,
                expires_at=expires_at,
            ),
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at=expires_at,
            idempotency_key="token-open-read",
        )
        for path in (
            "/v1/approvals/approval-1",
            "/v1/commands/cmd-1",
        ):
            with self.subTest(path=path):
                status, _ = app.handle("GET", path, {}, b"")
                self.assertEqual(status, 200)
                status, body = app.handle(
                    "GET",
                    path,
                    {"X-Node-Id": "N3"},
                    b"",
                )
                self.assertEqual(status, 401)
                self.assertEqual(body["code"], "NODE_UNAUTHENTICATED")
                status, _ = app.handle(
                    "GET",
                    path,
                    {"X-Node-Id": "N3", **wrong},
                    b"",
                )
                self.assertEqual(status, 403)
                status, _ = app.handle(
                    "GET",
                    path,
                    {"X-Node-Id": "N3", **token},
                    b"",
                )
                self.assertEqual(status, 200)
                status, _ = app.handle("GET", path, wrong, b"")
                self.assertEqual(status, 403)

    def test_node_token_is_not_user_identity_and_keeps_trusted_identity(self):
        store, service, clock = make_service(enforce_device_scope=True)
        self.addCleanup(store.close)
        app = CoordinatorApp(
            service,
            actor_resolver=trusted_header_actor_resolver(),
            node_token="node-secret",
        )
        claims = {
            "X-Authenticated-Subject": "actor:U7",
            "X-Authenticated-Projects": "P9",
        }
        status, created = app.handle(
            "POST",
            "/v1/tasks",
            {**claims, "Idempotency-Key": "user-claims-task"},
            self.task_body(),
        )
        self.assertEqual(status, 201)
        self.assertEqual(created["taskId"], "task-1")

        status, token_only = app.handle(
            "POST",
            "/v1/tasks",
            {
                "Idempotency-Key": "token-only-task",
                "X-Node-Token": "node-secret",
            },
            self.task_body(clientTaskId="token-only-draft"),
        )
        self.assertEqual(status, 401)
        self.assertEqual(token_only["code"], "UNAUTHENTICATED")
        self.assertEqual(
            store.query_one("SELECT COUNT(*) AS n FROM tasks")["n"],
            1,
        )

        status, _ = app.handle(
            "GET",
            "/v1/tasks/task-1",
            claims,
            b"",
        )
        self.assertEqual(status, 200)
        status, body = app.handle(
            "GET",
            "/v1/tasks/task-1",
            {**claims, "X-Node-Id": "N3"},
            b"",
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "NODE_UNAUTHENTICATED")
        status, _ = app.handle(
            "GET",
            "/v1/tasks/task-1",
            {"X-Node-Id": "N3", "X-Node-Token": "node-secret"},
            b"",
        )
        self.assertEqual(status, 200)

        claimed = service.claim_command(
            created["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        service.submit_receipt(
            created["commandId"],
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        status, held = app.handle(
            "POST",
            "/v1/tasks/task-1/hold",
            {**claims, "Idempotency-Key": "user-hold-claims"},
            json.dumps(
                {"expectedTaskRev": "3", "reason": "user hold"}
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(held["phase"], "HOLDING")

        status, token_hold = app.handle(
            "POST",
            "/v1/tasks/task-1/hold",
            {
                "Idempotency-Key": "token-only-hold",
                "X-Node-Token": "node-secret",
            },
            json.dumps(
                {"expectedTaskRev": "4", "reason": "token hold"}
            ).encode(),
        )
        self.assertEqual(status, 401)
        self.assertEqual(token_hold["code"], "UNAUTHENTICATED")
        status, token_list = app.handle(
            "GET",
            "/v1/tasks",
            {"X-Node-Token": "node-secret"},
            b"",
        )
        self.assertEqual(status, 401)
        self.assertEqual(token_list["code"], "UNAUTHENTICATED")
        self.assertEqual(
            service.get_task("task-1", principal=Principal("actor:U7", frozenset({"P9"})))[
                "phase"
            ],
            "HOLDING",
        )

    def test_node_token_config_variants_and_dev_backcompat(self):
        heartbeat_body = json.dumps(
            {
                "deviceVersion": "node-1.0",
                "capabilities": [],
                "currentLease": {},
                "lastCursor": "0",
            }
        ).encode()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AC_NODE_TOKEN", None)
            dev_app = CoordinatorApp(self.service)
            self.assertEqual(dev_app.node_tokens, ())
            status, _ = dev_app.handle(
                "PUT",
                "/v1/nodes/N9/heartbeat",
                {"Idempotency-Key": "hb-dev"},
                heartbeat_body,
            )
            self.assertEqual(status, 200)

        with mock.patch.dict(
            os.environ,
            {"AC_NODE_TOKEN": " env-one , env-two , , env-one "},
        ):
            env_app = CoordinatorApp(self.service)
            self.assertEqual(env_app.node_tokens, ("env-one", "env-two"))
            status, body = env_app.handle(
                "PUT",
                "/v1/nodes/N9/heartbeat",
                {"Idempotency-Key": "hb-env-missing"},
                heartbeat_body,
            )
            self.assertEqual(status, 401)
            self.assertEqual(body["code"], "NODE_UNAUTHENTICATED")
            status, _ = env_app.handle(
                "PUT",
                "/v1/nodes/N9/heartbeat",
                {"Idempotency-Key": "hb-env-one", "X-Node-Token": "env-one"},
                heartbeat_body,
            )
            self.assertEqual(status, 200)
            status, _ = env_app.handle(
                "PUT",
                "/v1/nodes/N9/heartbeat",
                {"Idempotency-Key": "hb-env-two", "X-Node-Token": "env-two"},
                heartbeat_body,
            )
            self.assertEqual(status, 200)
            disabled = CoordinatorApp(self.service, node_token="")
            self.assertEqual(disabled.node_tokens, ())
            status, _ = disabled.handle(
                "PUT",
                "/v1/nodes/N9/heartbeat",
                {"Idempotency-Key": "hb-env-disabled"},
                heartbeat_body,
            )
            self.assertEqual(status, 200)

        with mock.patch.dict(os.environ, {"AC_NODE_TOKEN": " , "}):
            empty_app = CoordinatorApp(self.service)
            self.assertEqual(empty_app.node_tokens, ())
            status, _ = empty_app.handle(
                "PUT",
                "/v1/nodes/N9/heartbeat",
                {"Idempotency-Key": "hb-env-empty"},
                heartbeat_body,
            )
            self.assertEqual(status, 200)

        listed = CoordinatorApp(
            self.service,
            node_tokens=["tok-a", "tok-b"],
        )
        self.assertEqual(listed.node_tokens, ("tok-a", "tok-b"))
        status, _ = listed.handle(
            "PUT",
            "/v1/nodes/N9/heartbeat",
            {"Idempotency-Key": "hb-list-a", "X-Node-Token": "tok-b"},
            heartbeat_body,
        )
        self.assertEqual(status, 200)
        status, body = listed.handle(
            "PUT",
            "/v1/nodes/N9/heartbeat",
            {"Idempotency-Key": "hb-list-wrong", "X-Node-Token": "tok-c"},
            heartbeat_body,
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["code"], "NODE_FORBIDDEN")
        comma = CoordinatorApp(self.service, node_token="tok-x, tok-y")
        self.assertEqual(comma.node_tokens, ("tok-x", "tok-y"))
        with self.assertRaises(ValueError):
            CoordinatorApp(self.service, node_token="bad\ntoken")

    def test_context_manifest_upload_requires_node_token_and_is_idempotent(self):
        app = CoordinatorApp(self.service, node_token="node-secret")
        token = {"X-Node-Token": "node-secret"}
        wrong = {"X-Node-Token": "wrong-secret"}
        created = create_task(self.service)
        claimed = self.service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        run_id = claimed.run_id
        manifest = context_manifest()
        body = json.dumps(
            {"manifest": manifest, "commandId": "cmd-1"}
        ).encode()
        status, missing = app.handle(
            "POST",
            f"/v1/runs/{run_id}/context-manifests",
            {"Idempotency-Key": "cm-missing"},
            body,
        )
        self.assertEqual(status, 401)
        self.assertEqual(missing["code"], "NODE_UNAUTHENTICATED")
        status, invalid = app.handle(
            "POST",
            f"/v1/runs/{run_id}/context-manifests",
            {"Idempotency-Key": "cm-wrong", **wrong},
            body,
        )
        self.assertEqual(status, 403)
        self.assertEqual(invalid["code"], "NODE_FORBIDDEN")
        self.assertEqual(
            self.store.query_one(
                "SELECT COUNT(*) AS n FROM context_manifests"
            )["n"],
            0,
        )
        status, missing_key = app.handle(
            "POST",
            f"/v1/runs/{run_id}/context-manifests",
            token,
            body,
        )
        self.assertEqual(status, 400)
        self.assertEqual(missing_key["code"], "INVALID_REQUEST")
        self.assertEqual(
            self.store.query_one(
                "SELECT COUNT(*) AS n FROM context_manifests"
            )["n"],
            0,
        )

        status, stored = app.handle(
            "POST",
            f"/v1/runs/{run_id}/context-manifests",
            {"Idempotency-Key": "cm-ok", **token},
            body,
        )
        self.assertEqual(status, 201)
        self.assertEqual(stored["manifestId"], "manifest-1")
        self.assertEqual(stored["taskId"], "task-1")
        self.assertEqual(stored["runId"], "run-1")
        self.assertEqual(stored["commandId"], "cmd-1")
        self.assertEqual(stored["goalVersion"], "1")
        self.assertEqual(stored["p0Digest"], manifest["p0Digest"])
        self.assertEqual(
            stored["manifestDigest"],
            node_manifest_digest(manifest),
        )
        self.assertEqual(stored["createdAt"], "2026-12-22T09:00:00Z")

        status, replay = app.handle(
            "POST",
            f"/v1/runs/{run_id}/context-manifests",
            {"Idempotency-Key": "cm-ok", **token},
            body,
        )
        self.assertEqual(status, 201)
        self.assertEqual(replay, stored)
        self.assertEqual(
            self.store.query_one(
                "SELECT COUNT(*) AS n FROM context_manifests"
            )["n"],
            1,
        )
        status, reused = app.handle(
            "POST",
            f"/v1/runs/{run_id}/context-manifests",
            {"Idempotency-Key": "cm-ok", **token},
            json.dumps(
                {
                    "manifest": context_manifest(plan_ref="S2"),
                    "commandId": "cmd-1",
                }
            ).encode(),
        )
        self.assertEqual(status, 409)
        self.assertEqual(reused["code"], "KEY_REUSED")

        missing_p0 = {
            key: value
            for key, value in manifest.items()
            if key != "p0Digest"
        }
        status, invalid_manifest = app.handle(
            "POST",
            f"/v1/runs/{run_id}/context-manifests",
            {"Idempotency-Key": "cm-invalid", **token},
            json.dumps({"manifest": missing_p0}).encode(),
        )
        self.assertEqual(status, 400)
        self.assertEqual(invalid_manifest["code"], "INVALID_REQUEST")
        self.assertIn("p0Digest", invalid_manifest["message"])
        status, mismatch = app.handle(
            "POST",
            f"/v1/runs/{run_id}/context-manifests",
            {"Idempotency-Key": "cm-mismatch", **token},
            json.dumps(
                {"manifest": context_manifest(goal_version="2")}
            ).encode(),
        )
        self.assertEqual(status, 409)
        self.assertEqual(mismatch["code"], "GOAL_VERSION_CONFLICT")
        status, missing_run = app.handle(
            "POST",
            "/v1/runs/run-999/context-manifests",
            {"Idempotency-Key": "cm-run-missing", **token},
            body,
        )
        self.assertEqual(status, 404)
        self.assertEqual(missing_run["code"], "NOT_FOUND")

        status, no_command = app.handle(
            "POST",
            f"/v1/runs/{run_id}/context-manifests",
            {"Idempotency-Key": "cm-no-command", **token},
            json.dumps(
                {"manifest": context_manifest(plan_ref="S1")}
            ).encode(),
        )
        self.assertEqual(status, 201)
        self.assertIsNone(no_command["commandId"])
        self.assertEqual(
            no_command["manifestDigest"],
            node_manifest_digest(context_manifest(plan_ref="S1")),
        )
        self.assertEqual(
            self.store.query_one(
                "SELECT COUNT(*) AS n FROM context_manifests"
            )["n"],
            2,
        )

        dev_app = CoordinatorApp(self.service, node_token="")
        status, dev_stored = dev_app.handle(
            "POST",
            f"/v1/runs/{run_id}/context-manifests",
            {"Idempotency-Key": "cm-dev"},
            json.dumps(
                {"manifest": context_manifest(plan_ref="S1")}
            ).encode(),
        )
        self.assertEqual(status, 201)
        self.assertEqual(dev_stored["goalVersion"], "1")

    def test_context_manifest_list_api_enforces_auth_and_filters(self):
        store, service, clock = make_service(enforce_device_scope=True)
        self.addCleanup(store.close)
        app = CoordinatorApp(
            service,
            actor_resolver=trusted_header_actor_resolver(),
            node_token="node-secret",
        )
        claims_p9 = {
            "X-Authenticated-Subject": "actor:U7",
            "X-Authenticated-Projects": "P9",
        }
        claims_both = {
            "X-Authenticated-Subject": "actor:U7",
            "X-Authenticated-Projects": "P9,P10",
        }
        status, created = app.handle(
            "POST",
            "/v1/tasks",
            {**claims_both, "Idempotency-Key": "cm-task-1"},
            self.task_body(),
        )
        self.assertEqual(status, 201)
        status, created_second = app.handle(
            "POST",
            "/v1/tasks",
            {**claims_both, "Idempotency-Key": "cm-task-2"},
            self.task_body(
                projectId="P10",
                nodeId="N4",
                clientTaskId="cm-draft-2",
            ),
        )
        self.assertEqual(status, 201)
        claim_one = service.claim_command(
            created["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        claim_two = service.claim_command(
            created_second["commandId"],
            node_id="N4",
            capability_ref="K1",
        )
        token = {"X-Node-Token": "node-secret"}
        status, first = app.handle(
            "POST",
            f"/v1/runs/{claim_one.run_id}/context-manifests",
            {"Idempotency-Key": "cm-store-1", **token},
            json.dumps(
                {
                    "manifest": context_manifest(plan_ref="S1"),
                    "commandId": "cmd-1",
                }
            ).encode(),
        )
        self.assertEqual(status, 201)
        status, second = app.handle(
            "POST",
            f"/v1/runs/{claim_one.run_id}/context-manifests",
            {"Idempotency-Key": "cm-store-2", **token},
            json.dumps(
                {
                    "manifest": context_manifest(
                        plan_ref="S1",
                        p0_digest="sha256:p0-store-2",
                    ),
                    "commandId": "cmd-1",
                }
            ).encode(),
        )
        self.assertEqual(status, 201)
        status, other = app.handle(
            "POST",
            f"/v1/runs/{claim_two.run_id}/context-manifests",
            {"Idempotency-Key": "cm-store-3", **token},
            json.dumps(
                {"manifest": context_manifest(), "commandId": "cmd-2"}
            ).encode(),
        )
        self.assertEqual(status, 201)

        task_one = created["taskId"]
        task_two = created_second["taskId"]
        status, page = app.handle(
            "GET",
            f"/v1/tasks/{task_one}/context-manifests",
            claims_p9,
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["manifestId"] for item in page["items"]],
            [first["manifestId"], second["manifestId"]],
        )
        self.assertEqual(
            page["items"][0]["manifest"],
            context_manifest(plan_ref="S1"),
        )
        self.assertEqual(
            page["items"][0]["manifestDigest"],
            first["manifestDigest"],
        )
        self.assertFalse(page["hasMore"])
        status, page_two = app.handle(
            "GET",
            f"/v1/tasks/{task_two}/context-manifests",
            claims_both,
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["manifestId"] for item in page_two["items"]],
            [other["manifestId"]],
        )

        status, denied = app.handle(
            "GET",
            f"/v1/tasks/{task_one}/context-manifests",
            {
                "X-Authenticated-Subject": "actor:U7",
                "X-Authenticated-Projects": "P10",
            },
            b"",
        )
        self.assertEqual(status, 403)
        self.assertEqual(denied["code"], "FORBIDDEN")
        status, unauthenticated = app.handle(
            "GET",
            f"/v1/tasks/{task_one}/context-manifests",
            {},
            b"",
        )
        self.assertEqual(status, 401)
        self.assertEqual(unauthenticated["code"], "UNAUTHENTICATED")
        status, other_actor = app.handle(
            "GET",
            f"/v1/tasks/{task_one}/context-manifests",
            {
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": "P9",
            },
            b"",
        )
        self.assertEqual(status, 403)

        status, node_missing = app.handle(
            "GET",
            f"/v1/tasks/{task_one}/context-manifests",
            {"X-Node-Id": "N3"},
            b"",
        )
        self.assertEqual(status, 401)
        self.assertEqual(node_missing["code"], "NODE_UNAUTHENTICATED")
        status, node_wrong = app.handle(
            "GET",
            f"/v1/tasks/{task_one}/context-manifests",
            {"X-Node-Id": "N3", "X-Node-Token": "wrong"},
            b"",
        )
        self.assertEqual(status, 403)
        self.assertEqual(node_wrong["code"], "NODE_FORBIDDEN")
        status, node_page = app.handle(
            "GET",
            f"/v1/tasks/{task_one}/context-manifests",
            {"X-Node-Id": "N3", **token},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["manifestId"] for item in node_page["items"]],
            [first["manifestId"], second["manifestId"]],
        )

        status, first_page = app.handle(
            "GET",
            f"/v1/tasks/{task_one}/context-manifests?limit=1",
            claims_p9,
            b"",
        )
        self.assertEqual(status, 200)
        self.assertTrue(first_page["hasMore"])
        self.assertEqual(
            [item["manifestId"] for item in first_page["items"]],
            [first["manifestId"]],
        )
        status, second_page = app.handle(
            "GET",
            (
                f"/v1/tasks/{task_one}/context-manifests?limit=1"
                f"&afterCursor={first_page['nextCursor']}"
            ),
            claims_p9,
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["manifestId"] for item in second_page["items"]],
            [second["manifestId"]],
        )
        self.assertFalse(second_page["hasMore"])
        status, filtered = app.handle(
            "GET",
            f"/v1/tasks/{task_one}/context-manifests?runId=run-2",
            claims_p9,
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(filtered["items"], [])
        status, bad_limit = app.handle(
            "GET",
            f"/v1/tasks/{task_one}/context-manifests?limit=0",
            claims_p9,
            b"",
        )
        self.assertEqual(status, 400)
        status, bad_cursor = app.handle(
            "GET",
            f"/v1/tasks/{task_one}/context-manifests?afterCursor=bad",
            claims_p9,
            b"",
        )
        self.assertEqual(status, 400)
        status, missing_task = app.handle(
            "GET",
            "/v1/tasks/task-missing/context-manifests",
            claims_p9,
            b"",
        )
        self.assertEqual(status, 404)

        pairing = service.create_pairing(
            project_id="P9",
            desktop_identity="desktop-U1",
            expires_in="10m",
            idempotency_key="cm-pair",
        )
        service.confirm_pairing(
            pairing["pairingId"],
            ticket=pairing["ticket"],
            mobile_identity="actor:U7",
            confirmation={"scope": {"projectId": "P9"}},
            idempotency_key="cm-confirm",
        )
        status, device_page = app.handle(
            "GET",
            f"/v1/tasks/{task_one}/context-manifests",
            {"X-Authenticated-Subject": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["manifestId"] for item in device_page["items"]],
            [first["manifestId"], second["manifestId"]],
        )

    def test_interrupted_start_run_receipts_api_keep_stopping_until_control_applied(self):
        status, created = self.post_task()
        self.assertEqual(status, 201)
        task_id = created["taskId"]
        status, claim = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/claim",
            {"Idempotency-Key": "claim-1"},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        status, control = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            {"Idempotency-Key": "stop-1", "X-Actor": "actor:U7"},
            json.dumps(
                {
                    "expectedTaskRev": "2",
                    "runId": claim["runId"],
                    "epoch": claim["epoch"],
                    "kind": "REQUEST_STOP",
                    "reason": "stop in-flight start",
                }
            ).encode(),
        )
        self.assertEqual(status, 202)
        self.assertEqual(control["phase"], "STOPPING")
        self.assertEqual(control["taskRev"], "3")
        status, task = self.app.handle(
            "GET",
            f"/v1/tasks/{task_id}",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["currentRunEpoch"], "1")
        self.assertEqual(
            task["latestControlCommand"]["commandId"],
            control["commandId"],
        )
        self.assertEqual(
            task["latestControlCommand"]["kind"],
            "REQUEST_STOP",
        )
        self.assertEqual(
            task["latestControlCommand"]["status"],
            "PENDING",
        )
        self.assertEqual(
            task["latestControlCommand"]["targetNodeId"],
            "N3",
        )
        self.assertIsNone(task["latestControlCommand"]["nativeReceipt"])
        lease_before = self.store.query_one(
            "SELECT * FROM leases WHERE task_id = ?",
            (task_id,),
        )

        status, receipt = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/receipts",
            {"Idempotency-Key": "receipt-interrupted"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": claim["epoch"],
                    "receiptSeq": "1",
                    "status": "APPLIED",
                    "nativeRef": "native:interrupted",
                    "observedAt": "2026-12-22T09:01:00Z",
                    "reason": "turn interrupted while starting",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(receipt["taskPhase"], "STOPPING")
        self.assertEqual(receipt["taskRev"], "3")
        self.assertEqual(receipt["commandStatus"], "APPLIED")
        status, task = self.app.handle(
            "GET",
            f"/v1/tasks/{task_id}",
            {},
            b"",
        )
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "3")
        self.assertEqual(
            task["latestControlCommand"]["status"],
            "PENDING",
        )
        self.assertEqual(
            self.store.query_one(
                "SELECT state FROM runs WHERE run_id = ?",
                (claim["runId"],),
            )["state"],
            "STOP_REQUESTED",
        )
        self.assertEqual(
            dict(
                self.store.query_one(
                    "SELECT * FROM leases WHERE task_id = ?",
                    (task_id,),
                )
            ),
            dict(lease_before),
        )
        status, command = self.app.handle(
            "GET",
            f"/v1/commands/{created['commandId']}",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(command["status"], "APPLIED")
        self.assertEqual(
            command["nativeReceipt"]["nativeRef"],
            "native:interrupted",
        )

        status, claimed_control = self.app.handle(
            "POST",
            f"/v1/commands/{control['commandId']}/claim",
            {"Idempotency-Key": "claim-control"},
            json.dumps(
                {
                    "nodeId": "N3",
                    "capabilityRef": "K1",
                    "expectedEpoch": "1",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(claimed_control["runId"], claim["runId"])
        status, task = self.app.handle(
            "GET",
            f"/v1/tasks/{task_id}",
            {},
            b"",
        )
        self.assertEqual(
            task["latestControlCommand"]["status"],
            "ACCEPTED",
        )
        status, control_receipt = self.app.handle(
            "POST",
            f"/v1/commands/{control['commandId']}/receipts",
            {"Idempotency-Key": "control-receipt"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": "1",
                    "receiptSeq": f"{control['commandId']}:1",
                    "status": "APPLIED",
                    "observedAt": "2026-12-22T09:02:00Z",
                    "reason": "stop confirmed",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(control_receipt["taskPhase"], "CANCELLED")
        self.assertEqual(control_receipt["taskRev"], "4")
        self.assertEqual(control_receipt["commandStatus"], "APPLIED")
        status, task = self.app.handle(
            "GET",
            f"/v1/tasks/{task_id}",
            {},
            b"",
        )
        self.assertEqual(task["phase"], "CANCELLED")
        self.assertEqual(task["rev"], "4")
        self.assertEqual(
            task["latestControlCommand"]["status"],
            "APPLIED",
        )
        self.assertEqual(
            task["latestControlCommand"]["nativeReceipt"]["reason"],
            "stop confirmed",
        )
        self.assertEqual(
            self.store.query_one(
                "SELECT state FROM runs WHERE run_id = ?",
                (claim["runId"],),
            )["state"],
            "CLOSED",
        )

        status, replay = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/receipts",
            {"Idempotency-Key": "receipt-interrupted-replay"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": claim["epoch"],
                    "receiptSeq": "1",
                    "status": "APPLIED",
                    "nativeRef": "native:interrupted",
                    "observedAt": "2026-12-22T09:01:00Z",
                    "reason": "turn interrupted while starting",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(replay["taskPhase"], "CANCELLED")
        self.assertEqual(replay["taskRev"], "4")
        self.assertEqual(replay["commandStatus"], "APPLIED")
        status, conflict = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/receipts",
            {"Idempotency-Key": "receipt-interrupted-conflict"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": claim["epoch"],
                    "receiptSeq": "2",
                    "status": "REJECTED",
                }
            ).encode(),
        )
        self.assertEqual(status, 409)
        self.assertEqual(conflict["code"], "COMMAND_FINAL")

    def test_interrupted_correct_receipt_and_control_unsupported_api(self):
        status, created = self.post_task()
        self.assertEqual(status, 201)
        task_id = created["taskId"]
        status, claim = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/claim",
            {"Idempotency-Key": "claim-1"},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        status, receipt = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/receipts",
            {"Idempotency-Key": "receipt-1"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": claim["epoch"],
                    "receiptSeq": "1",
                    "status": "APPLIED",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(receipt["taskPhase"], "RUNNING")
        self.service.hold_task(task_id, expected_rev=3)
        expires_at = "2026-12-22T09:15:00Z"
        approval = self.service.open_approval(
            run_id=claim["runId"],
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=correction_bound_facts(
                claim["runId"],
                expires_at=expires_at,
            ),
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at=expires_at,
            idempotency_key="approval-open-1",
        )
        decision = self.service.decide_approval(
            approval_id=approval["approvalId"],
            choice="CORRECT",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="decision-1",
        )
        corr_command = decision["commandId"]
        status, _ = self.app.handle(
            "POST",
            f"/v1/commands/{corr_command}/claim",
            {"Idempotency-Key": "claim-correct"},
            json.dumps(
                {
                    "nodeId": "N3",
                    "capabilityRef": "K1",
                    "expectedEpoch": "1",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        status, _ = self.app.handle(
            "POST",
            f"/v1/commands/{corr_command}/consume",
            {"Idempotency-Key": "consume-correct"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": "1",
                    "observedWorkspaceRev": "W0",
                    "boundDigest": approval["boundDigest"],
                    "capabilityRef": "K1",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        status, control = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            {
                "Idempotency-Key": "cancel-correct",
                "X-Actor": "actor:U7",
            },
            json.dumps(
                {
                    "expectedTaskRev": "6",
                    "runId": claim["runId"],
                    "epoch": "1",
                    "kind": "CANCEL_RUN",
                    "reason": "cancel during correction",
                }
            ).encode(),
        )
        self.assertEqual(status, 202)
        self.assertEqual(control["phase"], "STOPPING")
        self.assertEqual(control["taskRev"], "7")
        status, interrupted = self.app.handle(
            "POST",
            f"/v1/commands/{corr_command}/receipts",
            {"Idempotency-Key": "receipt-correct-interrupted"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": "1",
                    "receiptSeq": "1",
                    "status": "UNKNOWN",
                    "reason": "correction turn interrupted",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(interrupted["taskPhase"], "STOPPING")
        self.assertEqual(interrupted["taskRev"], "7")
        self.assertEqual(interrupted["commandStatus"], "UNKNOWN")
        status, task = self.app.handle(
            "GET",
            f"/v1/tasks/{task_id}",
            {},
            b"",
        )
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "7")
        self.assertEqual(
            task["latestControlCommand"]["commandId"],
            control["commandId"],
        )
        self.assertEqual(
            task["latestControlCommand"]["status"],
            "PENDING",
        )
        self.assertEqual(
            self.store.query_one(
                "SELECT state FROM runs WHERE run_id = ?",
                (claim["runId"],),
            )["state"],
            "STOP_REQUESTED",
        )
        status, _ = self.app.handle(
            "POST",
            f"/v1/commands/{control['commandId']}/claim",
            {"Idempotency-Key": "claim-cancel"},
            json.dumps(
                {
                    "nodeId": "N3",
                    "capabilityRef": "K1",
                    "expectedEpoch": "1",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        status, unsupported = self.app.handle(
            "POST",
            f"/v1/commands/{control['commandId']}/receipts",
            {"Idempotency-Key": "cancel-unsupported"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": "1",
                    "receiptSeq": f"{control['commandId']}:1",
                    "status": "UNSUPPORTED",
                    "observedAt": "2026-12-22T09:03:00Z",
                    "reason": "native turn cancellation is not supported",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(unsupported["taskPhase"], "STOPPING")
        self.assertEqual(unsupported["taskRev"], "7")
        self.assertEqual(unsupported["commandStatus"], "UNSUPPORTED")
        status, task = self.app.handle(
            "GET",
            f"/v1/tasks/{task_id}",
            {},
            b"",
        )
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "7")
        self.assertEqual(
            task["latestControlCommand"]["status"],
            "UNSUPPORTED",
        )
        self.assertEqual(
            task["latestControlCommand"]["nativeReceipt"]["reason"],
            "native turn cancellation is not supported",
        )
        self.assertEqual(
            self.store.query_one(
                "SELECT state FROM runs WHERE run_id = ?",
                (claim["runId"],),
            )["state"],
            "STOP_REQUESTED",
        )
        status, retry = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            {
                "Idempotency-Key": "stop-retry",
                "X-Actor": "actor:U7",
            },
            json.dumps(
                {
                    "expectedTaskRev": "7",
                    "runId": claim["runId"],
                    "epoch": "1",
                    "kind": "REQUEST_STOP",
                    "reason": "retry stop",
                }
            ).encode(),
        )
        self.assertEqual(status, 202)
        self.assertEqual(retry["phase"], "STOPPING")
        self.assertEqual(retry["taskRev"], "8")
        self.assertEqual(retry["kind"], "REQUEST_STOP")
        self.assertEqual(retry["status"], "PENDING")
        status, task = self.app.handle(
            "GET",
            f"/v1/tasks/{task_id}",
            {},
            b"",
        )
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "8")
        self.assertEqual(
            task["latestControlCommand"]["commandId"],
            retry["commandId"],
        )
        self.assertEqual(
            task["latestControlCommand"]["status"],
            "PENDING",
        )

    def test_retry_stop_api_degraded_then_applied_and_replay(self):
        status, created = self.post_task()
        self.assertEqual(status, 201)
        task_id = created["taskId"]
        status, claim = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/claim",
            {"Idempotency-Key": "claim-1"},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        status, control = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            {"Idempotency-Key": "p4-cancel-1", "X-Actor": "actor:U7"},
            json.dumps(
                {
                    "expectedTaskRev": "2",
                    "runId": claim["runId"],
                    "epoch": "1",
                    "kind": "CANCEL_RUN",
                    "reason": "operator cancel",
                }
            ).encode(),
        )
        self.assertEqual(status, 202)
        self.assertEqual(control["commandId"], "cmd-2")
        self.assertEqual(control["phase"], "STOPPING")
        self.assertEqual(control["taskRev"], "3")
        status, interrupted = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/receipts",
            {"Idempotency-Key": "start-interrupted"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": "1",
                    "receiptSeq": "1",
                    "status": "REJECTED",
                    "reason": "turn interrupted",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(interrupted["taskPhase"], "STOPPING")
        self.assertEqual(interrupted["taskRev"], "3")
        status, _ = self.app.handle(
            "POST",
            "/v1/commands/cmd-2/claim",
            {"Idempotency-Key": "claim-control-1"},
            json.dumps(
                {
                    "nodeId": "N3",
                    "capabilityRef": "K1",
                    "expectedEpoch": "1",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        status, unsupported = self.app.handle(
            "POST",
            "/v1/commands/cmd-2/receipts",
            {"Idempotency-Key": "control-unsupported"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": "1",
                    "receiptSeq": "1",
                    "status": "UNSUPPORTED",
                    "observedAt": "2026-12-22T09:01:00Z",
                    "reason": "native turn cancellation is not supported",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(unsupported["taskPhase"], "STOPPING")
        self.assertEqual(unsupported["taskRev"], "3")
        status, task = self.app.handle(
            "GET",
            f"/v1/tasks/{task_id}",
            {},
            b"",
        )
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "3")
        self.assertEqual(
            task["latestControlCommand"]["commandId"],
            "cmd-2",
        )
        self.assertEqual(
            task["latestControlCommand"]["status"],
            "UNSUPPORTED",
        )

        retry_body = json.dumps(
            {
                "expectedTaskRev": "3",
                "runId": claim["runId"],
                "epoch": "1",
                "kind": "REQUEST_STOP",
                "reason": "retry with native cancellation",
            }
        ).encode()
        retry_headers = {
            "Idempotency-Key": "p4-retry-1",
            "X-Actor": "actor:U7",
        }
        status, retry = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            retry_headers,
            retry_body,
        )
        self.assertEqual(status, 202)
        self.assertEqual(
            retry,
            {
                "taskId": task_id,
                "commandId": "cmd-3",
                "kind": "REQUEST_STOP",
                "status": "PENDING",
                "phase": "STOPPING",
                "taskRev": "4",
                "commandUrl": "/v1/commands/cmd-3",
            },
        )
        status, task = self.app.handle(
            "GET",
            f"/v1/tasks/{task_id}",
            {},
            b"",
        )
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "4")
        self.assertEqual(task["currentRunId"], claim["runId"])
        self.assertEqual(task["currentRunEpoch"], "1")
        self.assertEqual(
            task["latestControlCommand"]["commandId"],
            "cmd-3",
        )
        self.assertEqual(
            task["latestControlCommand"]["status"],
            "PENDING",
        )
        self.assertEqual(
            task["latestControlCommand"]["kind"],
            "REQUEST_STOP",
        )
        self.assertEqual(
            task["latestControlCommand"]["expectedPhase"],
            "STOPPING",
        )
        status, old_command = self.app.handle(
            "GET",
            "/v1/commands/cmd-2",
            {},
            b"",
        )
        self.assertEqual(old_command["status"], "UNSUPPORTED")

        status, replay = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            retry_headers,
            retry_body,
        )
        self.assertEqual(status, 202)
        self.assertEqual(replay, retry)
        status, pending = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            {
                "Idempotency-Key": "p4-retry-dup",
                "X-Actor": "actor:U7",
            },
            json.dumps(
                {
                    "expectedTaskRev": "4",
                    "runId": claim["runId"],
                    "epoch": "1",
                    "kind": "REQUEST_STOP",
                    "reason": "duplicate retry",
                }
            ).encode(),
        )
        self.assertEqual(status, 409)
        self.assertEqual(pending["code"], "CONTROL_IN_PROGRESS")
        status, replan = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            {
                "Idempotency-Key": "p4-replan-stopping",
                "X-Actor": "actor:U7",
            },
            json.dumps(
                {
                    "expectedTaskRev": "4",
                    "runId": claim["runId"],
                    "epoch": "1",
                    "kind": "REQUEST_REPLAN",
                    "reason": "replan while stopping",
                }
            ).encode(),
        )
        self.assertEqual(status, 409)
        self.assertEqual(replan["code"], "INVALID_TASK_STATE")

        status, retry_claim = self.app.handle(
            "POST",
            "/v1/commands/cmd-3/claim",
            {"Idempotency-Key": "claim-retry-1"},
            json.dumps(
                {
                    "nodeId": "N3",
                    "capabilityRef": "K1",
                    "expectedEpoch": "1",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(retry_claim["runId"], claim["runId"])
        status, applied = self.app.handle(
            "POST",
            "/v1/commands/cmd-3/receipts",
            {"Idempotency-Key": "control-applied-retry"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": "1",
                    "receiptSeq": "1",
                    "status": "APPLIED",
                    "observedAt": "2026-12-22T09:02:00Z",
                    "reason": "native cancel applied",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(applied["taskPhase"], "CANCELLED")
        self.assertEqual(applied["taskRev"], "5")
        self.assertEqual(applied["commandStatus"], "APPLIED")
        status, task = self.app.handle(
            "GET",
            f"/v1/tasks/{task_id}",
            {},
            b"",
        )
        self.assertEqual(task["phase"], "CANCELLED")
        self.assertEqual(task["rev"], "5")
        self.assertEqual(
            task["latestControlCommand"]["status"],
            "APPLIED",
        )
        self.assertEqual(
            self.store.query_one(
                "SELECT state FROM runs WHERE run_id = ?",
                (claim["runId"],),
            )["state"],
            "CLOSED",
        )
        status, replay_after = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            retry_headers,
            retry_body,
        )
        self.assertEqual(status, 202)
        self.assertEqual(replay_after, retry)
        status, after_cancel = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            {
                "Idempotency-Key": "p4-after-cancel",
                "X-Actor": "actor:U7",
            },
            json.dumps(
                {
                    "expectedTaskRev": "5",
                    "runId": claim["runId"],
                    "epoch": "1",
                    "kind": "REQUEST_STOP",
                    "reason": "after cancel",
                }
            ).encode(),
        )
        self.assertEqual(status, 409)
        self.assertEqual(after_cancel["code"], "INVALID_TASK_STATE")

    def test_retry_stop_api_validation_and_key_replay(self):
        status, created = self.post_task()
        self.assertEqual(status, 201)
        task_id = created["taskId"]
        status, claim = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/claim",
            {"Idempotency-Key": "claim-1"},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        status, control = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            {"Idempotency-Key": "p4-stop-1", "X-Actor": "actor:U7"},
            json.dumps(
                {
                    "expectedTaskRev": "2",
                    "runId": claim["runId"],
                    "epoch": "1",
                    "kind": "REQUEST_STOP",
                    "reason": "initial stop",
                }
            ).encode(),
        )
        self.assertEqual(status, 202)
        self.assertEqual(control["commandId"], "cmd-2")
        status, _ = self.app.handle(
            "POST",
            "/v1/commands/cmd-2/claim",
            {"Idempotency-Key": "claim-control-1"},
            json.dumps(
                {
                    "nodeId": "N3",
                    "capabilityRef": "K1",
                    "expectedEpoch": "1",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        status, _ = self.app.handle(
            "POST",
            "/v1/commands/cmd-2/receipts",
            {"Idempotency-Key": "control-unsupported"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": "1",
                    "receiptSeq": "1",
                    "status": "UNSUPPORTED",
                    "reason": "no native cancellation",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)

        valid = {
            "expectedTaskRev": "3",
            "runId": claim["runId"],
            "epoch": "1",
            "kind": "REQUEST_STOP",
            "reason": "retry stop",
        }
        status, missing_key = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            {"X-Actor": "actor:U7"},
            json.dumps(valid).encode(),
        )
        self.assertEqual(status, 400)
        self.assertEqual(missing_key["code"], "INVALID_REQUEST")
        status, missing_reason = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            {"Idempotency-Key": "retry-missing-reason"},
            json.dumps(
                {
                    key: value
                    for key, value in valid.items()
                    if key != "reason"
                }
            ).encode(),
        )
        self.assertEqual(status, 400)
        for key, body, expected_status, expected_code in (
            (
                "retry-stale-rev",
                {**valid, "expectedTaskRev": "2"},
                409,
                "REV_CONFLICT",
            ),
            (
                "retry-stale-run",
                {**valid, "runId": "run-999"},
                409,
                "RUN_CONFLICT",
            ),
            (
                "retry-stale-epoch",
                {**valid, "epoch": "2"},
                412,
                "EPOCH_STALE",
            ),
            (
                "retry-unsupported-kind",
                {**valid, "kind": "HOLD_WORKFLOW"},
                422,
                "UNSUPPORTED",
            ),
            (
                "retry-replan",
                {**valid, "kind": "REQUEST_REPLAN"},
                409,
                "INVALID_TASK_STATE",
            ),
        ):
            status, error = self.app.handle(
                "POST",
                f"/v1/tasks/{task_id}/commands",
                {
                    "Idempotency-Key": key,
                    "X-Actor": "actor:U7",
                },
                json.dumps(body).encode(),
            )
            self.assertEqual(status, expected_status, key)
            self.assertEqual(error["code"], expected_code, key)

        status, task = self.app.handle(
            "GET",
            f"/v1/tasks/{task_id}",
            {},
            b"",
        )
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "3")
        self.assertEqual(
            task["latestControlCommand"]["commandId"],
            "cmd-2",
        )
        self.assertEqual(
            task["latestControlCommand"]["status"],
            "UNSUPPORTED",
        )
        status, replay = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            {
                "Idempotency-Key": "retry-idem",
                "X-Actor": "actor:U7",
            },
            json.dumps(valid).encode(),
        )
        self.assertEqual(status, 202)
        self.assertEqual(replay["commandId"], "cmd-3")
        self.assertEqual(replay["taskRev"], "4")
        status, replay2 = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            {
                "Idempotency-Key": "retry-idem",
                "X-Actor": "actor:U7",
            },
            json.dumps(valid).encode(),
        )
        self.assertEqual(status, 202)
        self.assertEqual(replay2, replay)
        status, reused = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/commands",
            {
                "Idempotency-Key": "retry-idem",
                "X-Actor": "actor:U7",
            },
            json.dumps({**valid, "reason": "changed reason"}).encode(),
        )
        self.assertEqual(status, 409)
        self.assertEqual(reused["code"], "KEY_REUSED")

    def test_per_node_tokens_d1_d2_d3_d4_and_cross_node_isolation(self):
        app = CoordinatorApp(
            self.service,
            node_token_map={"N3": "tok-n3", "N4": "tok-n4"},
        )
        hb_body = json.dumps(
            {
                "deviceVersion": "node-1.0",
                "capabilities": [],
                "currentLease": {},
                "lastCursor": "0",
            }
        ).encode()
        nodes_before = self.store.query_one(
            "SELECT COUNT(*) AS n FROM nodes"
        )["n"]
        status, body = app.handle(
            "PUT",
            "/v1/nodes/N3/heartbeat",
            {"Idempotency-Key": "pnode-hb-missing"},
            hb_body,
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "NODE_UNAUTHENTICATED")
        status, body = app.handle(
            "PUT",
            "/v1/nodes/N3/heartbeat",
            {"Idempotency-Key": "pnode-hb-wrong", "X-Node-Token": "tok-n4"},
            hb_body,
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["code"], "NODE_FORBIDDEN")
        status, body = app.handle(
            "PUT",
            "/v1/nodes/N3/heartbeat",
            {
                "Idempotency-Key": "pnode-hb-header",
                "X-Node-Token": "tok-n3",
                "X-Node-Id": "N4",
            },
            hb_body,
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["code"], "NODE_FORBIDDEN")
        self.assertEqual(
            self.store.query_one("SELECT COUNT(*) AS n FROM nodes")["n"],
            nodes_before,
        )
        status, _ = app.handle(
            "PUT",
            "/v1/nodes/N3/heartbeat",
            {"Idempotency-Key": "pnode-hb-ok", "X-Node-Token": "tok-n3"},
            hb_body,
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            self.store.query_one("SELECT COUNT(*) AS n FROM nodes")["n"],
            nodes_before + 1,
        )

        created = create_task(self.service)
        status, body = app.handle(
            "GET",
            "/v1/nodes/N3/commands?afterCursor=0",
            {},
            b"",
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "NODE_UNAUTHENTICATED")
        status, body = app.handle(
            "GET",
            "/v1/nodes/N3/commands?afterCursor=0",
            {"X-Node-Token": "tok-n4"},
            b"",
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["code"], "NODE_FORBIDDEN")
        status, body = app.handle(
            "GET",
            "/v1/nodes/N3/commands?afterCursor=0",
            {"X-Node-Token": "tok-n3", "X-Node-Id": "N4"},
            b"",
        )
        self.assertEqual(status, 403)
        status, page = app.handle(
            "GET",
            "/v1/nodes/N3/commands?afterCursor=0",
            {"X-Node-Token": "tok-n3"},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [command["commandId"] for command in page["commands"]],
            [created.command_id],
        )

        claim_body = {"nodeId": "N3", "capabilityRef": "K1"}
        for key, headers, payload, expected_status in (
            ("pnode-claim-missing", {}, claim_body, 401),
            (
                "pnode-claim-wrong",
                {"X-Node-Token": "tok-n4"},
                claim_body,
                403,
            ),
            (
                "pnode-claim-header",
                {"X-Node-Token": "tok-n3", "X-Node-Id": "N4"},
                claim_body,
                403,
            ),
            (
                "pnode-claim-body",
                {"X-Node-Token": "tok-n3"},
                {**claim_body, "nodeId": "N4"},
                403,
            ),
        ):
            status, body = app.handle(
                "POST",
                f"/v1/commands/{created.command_id}/claim",
                {"Idempotency-Key": key, **headers},
                json.dumps(payload).encode(),
            )
            self.assertEqual(status, expected_status, key)
        self.assertEqual(
            self.service.get_command(created.command_id)["status"],
            "PENDING",
        )
        self.assertEqual(
            self.store.query_one("SELECT COUNT(*) AS n FROM runs")["n"],
            0,
        )
        status, claim = app.handle(
            "POST",
            f"/v1/commands/{created.command_id}/claim",
            {"Idempotency-Key": "pnode-claim-ok", "X-Node-Token": "tok-n3"},
            json.dumps(claim_body).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(claim["runId"], "run-1")

        receipt_body = {
            "runId": "run-1",
            "epoch": "1",
            "receiptSeq": "1",
            "status": "APPLIED",
        }
        for key, headers, expected_status in (
            ("pnode-receipt-missing", {}, 401),
            (
                "pnode-receipt-wrong",
                {"X-Node-Token": "tok-n4"},
                403,
            ),
            (
                "pnode-receipt-header",
                {"X-Node-Token": "tok-n3", "X-Node-Id": "N4"},
                403,
            ),
        ):
            status, _ = app.handle(
                "POST",
                f"/v1/commands/{created.command_id}/receipts",
                {"Idempotency-Key": key, **headers},
                json.dumps(receipt_body).encode(),
            )
            self.assertEqual(status, expected_status, key)
        self.assertEqual(
            self.service.get_task(created.task_id)["phase"],
            "PREPARING",
        )
        status, receipt = app.handle(
            "POST",
            f"/v1/commands/{created.command_id}/receipts",
            {
                "Idempotency-Key": "pnode-receipt-ok",
                "X-Node-Token": "tok-n3",
            },
            json.dumps(receipt_body).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(receipt["taskPhase"], "RUNNING")

        # Second task assigned to N4: two-way isolation.
        created2 = create_task(
            self.service,
            client_task_id="per-node-n4-draft",
            idempotency_key="per-node-n4-task",
            node_id="N4",
        )
        status, body = app.handle(
            "POST",
            f"/v1/commands/{created2.command_id}/claim",
            {"Idempotency-Key": "pnode-claim-n4-wrong", "X-Node-Token": "tok-n3"},
            json.dumps({"nodeId": "N4", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["code"], "NODE_FORBIDDEN")
        self.assertEqual(
            self.store.query_one("SELECT COUNT(*) AS n FROM runs")["n"],
            1,
        )
        status, claim2 = app.handle(
            "POST",
            f"/v1/commands/{created2.command_id}/claim",
            {"Idempotency-Key": "pnode-claim-n4-ok", "X-Node-Token": "tok-n4"},
            json.dumps({"nodeId": "N4", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(claim2["runId"], "run-2")
        receipt2_body = {
            "runId": "run-2",
            "epoch": "1",
            "receiptSeq": "1",
            "status": "APPLIED",
        }
        status, body = app.handle(
            "POST",
            f"/v1/commands/{created2.command_id}/receipts",
            {"Idempotency-Key": "pnode-receipt-n4-wrong", "X-Node-Token": "tok-n3"},
            json.dumps(receipt2_body).encode(),
        )
        self.assertEqual(status, 403)
        self.assertEqual(
            self.service.get_task(created2.task_id)["phase"],
            "PREPARING",
        )
        status, receipt2 = app.handle(
            "POST",
            f"/v1/commands/{created2.command_id}/receipts",
            {"Idempotency-Key": "pnode-receipt-n4-ok", "X-Node-Token": "tok-n4"},
            json.dumps(receipt2_body).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(receipt2["taskPhase"], "RUNNING")

    def test_per_node_tokens_a1_a4_e1_e2_e3_identity_and_isolation(self):
        app = CoordinatorApp(
            self.service,
            node_token_map={"N3": "tok-n3", "N4": "tok-n4"},
        )
        created = create_task(self.service)
        status, claim = app.handle(
            "POST",
            f"/v1/commands/{created.command_id}/claim",
            {"Idempotency-Key": "pnode-claim-1", "X-Node-Token": "tok-n3"},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        status, receipt = app.handle(
            "POST",
            f"/v1/commands/{created.command_id}/receipts",
            {"Idempotency-Key": "pnode-receipt-1", "X-Node-Token": "tok-n3"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": "1",
                    "receiptSeq": "1",
                    "status": "APPLIED",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(receipt["taskPhase"], "RUNNING")

        event_body = json.dumps(
            {
                "epoch": "1",
                "streamId": "node-N3-R1",
                "events": [
                    run_event(
                        "EVT0",
                        "0",
                        run_id="run-1",
                        task_id="task-1",
                        effect="NONE_CONFIRMED",
                        call_id=None,
                    )
                ],
            }
        ).encode()
        status, body = app.handle(
            "POST",
            "/v1/runs/run-1/events",
            {"Idempotency-Key": "pnode-e1-missing"},
            event_body,
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "NODE_UNAUTHENTICATED")
        for key, headers in (
            ("pnode-e1-wrong", {"X-Node-Token": "tok-n4"}),
            (
                "pnode-e1-header",
                {"X-Node-Token": "tok-n3", "X-Node-Id": "N4"},
            ),
        ):
            status, body = app.handle(
                "POST",
                "/v1/runs/run-1/events",
                {"Idempotency-Key": key, **headers},
                event_body,
            )
            self.assertEqual(status, 403)
            self.assertEqual(body["code"], "NODE_FORBIDDEN")
        self.assertEqual(
            self.store.query_one("SELECT COUNT(*) AS n FROM run_events")["n"],
            0,
        )
        status, events = app.handle(
            "POST",
            "/v1/runs/run-1/events",
            {"Idempotency-Key": "pnode-e1-ok", "X-Node-Token": "tok-n3"},
            event_body,
        )
        self.assertEqual(status, 200)
        self.assertEqual(events["contiguousSeq"], "0")

        held = self.service.hold_task(
            created.task_id,
            expected_rev=3,
            reason="node token approval flow",
        )
        self.assertEqual(held["phase"], "HOLDING")
        expires_at = "2026-12-22T09:15:00Z"
        approval_body = json.dumps(
            {
                "kind": "CORRECTION",
                "decisionRef": "D1",
                "expectedTaskRev": held["rev"],
                "boundFacts": correction_bound_facts(
                    claim["runId"],
                    expires_at=expires_at,
                ),
                "choices": [
                    "CORRECT",
                    "REPLAN",
                    "REQUEST_REVISION",
                    "CANCEL",
                ],
                "expiresAt": expires_at,
            }
        ).encode()
        status, body = app.handle(
            "POST",
            "/v1/runs/run-1/approvals",
            {"Idempotency-Key": "pnode-a1-missing"},
            approval_body,
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "NODE_UNAUTHENTICATED")
        for key, headers in (
            ("pnode-a1-wrong", {"X-Node-Token": "tok-n4"}),
            (
                "pnode-a1-header",
                {"X-Node-Token": "tok-n3", "X-Node-Id": "N4"},
            ),
        ):
            status, body = app.handle(
                "POST",
                "/v1/runs/run-1/approvals",
                {"Idempotency-Key": key, **headers},
                approval_body,
            )
            self.assertEqual(status, 403)
            self.assertEqual(body["code"], "NODE_FORBIDDEN")
        self.assertEqual(
            self.store.query_one("SELECT COUNT(*) AS n FROM approvals")["n"],
            0,
        )
        status, approval = app.handle(
            "POST",
            "/v1/runs/run-1/approvals",
            {"Idempotency-Key": "pnode-a1-ok", "X-Node-Token": "tok-n3"},
            approval_body,
        )
        self.assertEqual(status, 201)
        self.assertEqual(approval["approvalId"], "approval-1")

        decision = self.service.decide_approval(
            approval_id="approval-1",
            choice="CORRECT",
            expected_task_rev=int(approval["taskRev"]),
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="pnode-decision",
        )
        self.assertEqual(decision["commandId"], "cmd-2")
        status, body = app.handle(
            "POST",
            "/v1/commands/cmd-2/claim",
            {"Idempotency-Key": "pnode-claim-correct-wrong", "X-Node-Token": "tok-n4"},
            json.dumps(
                {
                    "nodeId": "N3",
                    "capabilityRef": "K1",
                    "expectedEpoch": "1",
                }
            ).encode(),
        )
        self.assertEqual(status, 403)
        self.assertEqual(self.service.get_command("cmd-2")["status"], "PENDING")
        status, _ = app.handle(
            "POST",
            "/v1/commands/cmd-2/claim",
            {"Idempotency-Key": "pnode-claim-correct-ok", "X-Node-Token": "tok-n3"},
            json.dumps(
                {
                    "nodeId": "N3",
                    "capabilityRef": "K1",
                    "expectedEpoch": "1",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)

        consume_body = json.dumps(
            {
                "runId": "run-1",
                "epoch": "1",
                "observedWorkspaceRev": "W0",
                "boundDigest": approval["boundDigest"],
                "capabilityRef": "K1",
            }
        ).encode()
        status, body = app.handle(
            "POST",
            "/v1/commands/cmd-2/consume",
            {"Idempotency-Key": "pnode-a4-missing"},
            consume_body,
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "NODE_UNAUTHENTICATED")
        for key, headers in (
            ("pnode-a4-wrong", {"X-Node-Token": "tok-n4"}),
            (
                "pnode-a4-header",
                {"X-Node-Token": "tok-n3", "X-Node-Id": "N4"},
            ),
        ):
            status, body = app.handle(
                "POST",
                "/v1/commands/cmd-2/consume",
                {"Idempotency-Key": key, **headers},
                consume_body,
            )
            self.assertEqual(status, 403)
            self.assertEqual(body["code"], "NODE_FORBIDDEN")
        self.assertIsNone(
            self.store.query_one(
                "SELECT consumed_at FROM commands WHERE command_id = 'cmd-2'"
            )["consumed_at"]
        )
        status, consumption = app.handle(
            "POST",
            "/v1/commands/cmd-2/consume",
            {"Idempotency-Key": "pnode-a4-ok", "X-Node-Token": "tok-n3"},
            consume_body,
        )
        self.assertEqual(status, 200)
        self.assertIn("consumptionId", consumption)

        status, body = app.handle(
            "POST",
            "/v1/commands/cmd-2/receipts",
            {"Idempotency-Key": "pnode-receipt-correct-wrong", "X-Node-Token": "tok-n4"},
            json.dumps(
                {
                    "runId": "run-1",
                    "epoch": "1",
                    "receiptSeq": "2",
                    "status": "APPLIED",
                }
            ).encode(),
        )
        self.assertEqual(status, 403)
        self.assertEqual(
            self.service.get_task("task-1")["phase"],
            "CORRECTING",
        )
        status, corrected = app.handle(
            "POST",
            "/v1/commands/cmd-2/receipts",
            {"Idempotency-Key": "pnode-receipt-correct-ok", "X-Node-Token": "tok-n3"},
            json.dumps(
                {
                    "runId": "run-1",
                    "epoch": "1",
                    "receiptSeq": "2",
                    "status": "APPLIED",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(corrected["taskPhase"], "RUNNING")

        bundle_body = json.dumps(
            {
                "workspaceRev": "W1",
                "goalVersion": "1",
                "planRef": "S1",
                "bundleRef": "B1",
                "assertionResults": [assertion_result("AC01", "PASS")],
                "artifactRef": "artifact:W1",
            }
        ).encode()
        status, body = app.handle(
            "POST",
            "/v1/runs/run-1/bundles",
            {"Idempotency-Key": "pnode-e2-missing"},
            bundle_body,
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "NODE_UNAUTHENTICATED")
        status, body = app.handle(
            "POST",
            "/v1/runs/run-1/bundles",
            {"Idempotency-Key": "pnode-e2-wrong", "X-Node-Token": "tok-n4"},
            bundle_body,
        )
        self.assertEqual(status, 403)
        self.assertEqual(
            self.store.query_one(
                "SELECT COUNT(*) AS n FROM evidence_bundles"
            )["n"],
            0,
        )
        status, bundle = app.handle(
            "POST",
            "/v1/runs/run-1/bundles",
            {"Idempotency-Key": "pnode-e2-ok", "X-Node-Token": "tok-n3"},
            bundle_body,
        )
        self.assertEqual(status, 201)
        self.assertIn("bundleId", bundle)

        manifest_body = json.dumps(
            {"manifest": context_manifest(), "commandId": "cmd-1"}
        ).encode()
        status, body = app.handle(
            "POST",
            "/v1/runs/run-1/context-manifests",
            {"Idempotency-Key": "pnode-e3-missing"},
            manifest_body,
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "NODE_UNAUTHENTICATED")
        for key, headers in (
            ("pnode-e3-wrong", {"X-Node-Token": "tok-n4"}),
            (
                "pnode-e3-header",
                {"X-Node-Token": "tok-n3", "X-Node-Id": "N4"},
            ),
        ):
            status, body = app.handle(
                "POST",
                "/v1/runs/run-1/context-manifests",
                {"Idempotency-Key": key, **headers},
                manifest_body,
            )
            self.assertEqual(status, 403)
            self.assertEqual(body["code"], "NODE_FORBIDDEN")
        self.assertEqual(
            self.store.query_one(
                "SELECT COUNT(*) AS n FROM context_manifests"
            )["n"],
            0,
        )
        status, stored = app.handle(
            "POST",
            "/v1/runs/run-1/context-manifests",
            {"Idempotency-Key": "pnode-e3-ok", "X-Node-Token": "tok-n3"},
            manifest_body,
        )
        self.assertEqual(status, 201)
        self.assertEqual(stored["manifestId"], "manifest-1")

    def test_per_node_tokens_node_marked_reads_hold_and_p4(self):
        app = CoordinatorApp(
            self.service,
            node_token_map={"N3": "tok-n3", "N4": "tok-n4"},
        )
        created1 = create_task(self.service)
        claim1 = self.service.claim_command(
            created1.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        self.service.submit_receipt(
            created1.command_id,
            run_id=claim1.run_id,
            epoch=claim1.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        created2 = create_task(
            self.service,
            client_task_id="per-node-read-draft-2",
            idempotency_key="per-node-read-2",
        )
        claim2 = self.service.claim_command(
            created2.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        self.service.submit_receipt(
            created2.command_id,
            run_id=claim2.run_id,
            epoch=claim2.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        self.service.hold_task(
            created2.task_id,
            expected_rev=3,
            reason="hold for approval read",
        )
        expires_at = "2026-12-22T09:15:00Z"
        approval = self.service.open_approval(
            run_id=claim2.run_id,
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=correction_bound_facts(
                claim2.run_id,
                task_id=created2.task_id,
                expires_at=expires_at,
            ),
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at=expires_at,
            idempotency_key="pnode-read-approval",
        )

        task_paths = (
            f"/v1/tasks/{created1.task_id}",
            f"/v1/tasks/{created1.task_id}/events",
            f"/v1/tasks/{created1.task_id}/context-manifests",
        )
        for path in task_paths:
            with self.subTest(path=path):
                status, _ = app.handle(
                    "GET",
                    path,
                    {"X-Actor": "actor:U7"},
                    b"",
                )
                self.assertEqual(status, 200)
                status, body = app.handle(
                    "GET",
                    path,
                    {"X-Node-Id": "N3"},
                    b"",
                )
                self.assertEqual(status, 401)
                self.assertEqual(body["code"], "NODE_UNAUTHENTICATED")
                for headers in (
                    {"X-Node-Id": "N4", "X-Node-Token": "tok-n4"},
                    {"X-Node-Id": "N4", "X-Node-Token": "tok-n3"},
                    {"X-Node-Id": "N3", "X-Node-Token": "tok-n4"},
                ):
                    status, body = app.handle("GET", path, headers, b"")
                    self.assertEqual(status, 403)
                    self.assertEqual(body["code"], "NODE_FORBIDDEN")
                status, _ = app.handle(
                    "GET",
                    path,
                    {"X-Node-Id": "N3", "X-Node-Token": "tok-n3"},
                    b"",
                )
                self.assertEqual(status, 200)
                status, _ = app.handle(
                    "GET",
                    path,
                    {"X-Node-Token": "tok-n3"},
                    b"",
                )
                self.assertEqual(status, 200)
                status, body = app.handle(
                    "GET",
                    path,
                    {"X-Node-Token": "tok-n4"},
                    b"",
                )
                self.assertEqual(status, 403)
                self.assertEqual(body["code"], "NODE_FORBIDDEN")

        for path in (
            f"/v1/commands/{created1.command_id}",
            f"/v1/approvals/{approval['approvalId']}",
        ):
            with self.subTest(path=path):
                status, _ = app.handle(
                    "GET",
                    path,
                    {"X-Actor": "actor:U7"},
                    b"",
                )
                self.assertEqual(status, 200)
                for headers in (
                    {"X-Node-Id": "N4", "X-Node-Token": "tok-n4"},
                    {"X-Node-Id": "N4", "X-Node-Token": "tok-n3"},
                    {"X-Node-Id": "N3", "X-Node-Token": "tok-n4"},
                    {"X-Node-Token": "tok-n4"},
                ):
                    status, body = app.handle("GET", path, headers, b"")
                    self.assertEqual(status, 403)
                    self.assertEqual(body["code"], "NODE_FORBIDDEN")
                status, _ = app.handle(
                    "GET",
                    path,
                    {"X-Node-Id": "N3", "X-Node-Token": "tok-n3"},
                    b"",
                )
                self.assertEqual(status, 200)
                status, _ = app.handle(
                    "GET",
                    path,
                    {"X-Node-Token": "tok-n3"},
                    b"",
                )
                self.assertEqual(status, 200)

        hold_body = json.dumps(
            {"expectedTaskRev": "3", "reason": "node hold"}
        ).encode()
        status, body = app.handle(
            "POST",
            f"/v1/tasks/{created1.task_id}/hold",
            {"Idempotency-Key": "pnode-hold-missing", "X-Node-Id": "N3"},
            hold_body,
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "NODE_UNAUTHENTICATED")
        for key, headers in (
            (
                "pnode-hold-cross",
                {"X-Node-Id": "N4", "X-Node-Token": "tok-n4"},
            ),
            (
                "pnode-hold-header",
                {"X-Node-Id": "N4", "X-Node-Token": "tok-n3"},
            ),
        ):
            status, body = app.handle(
                "POST",
                f"/v1/tasks/{created1.task_id}/hold",
                {"Idempotency-Key": key, **headers},
                hold_body,
            )
            self.assertEqual(status, 403)
            self.assertEqual(body["code"], "NODE_FORBIDDEN")
        self.assertEqual(
            self.service.get_task(created1.task_id)["phase"],
            "RUNNING",
        )
        status, held = app.handle(
            "POST",
            f"/v1/tasks/{created1.task_id}/hold",
            {
                "Idempotency-Key": "pnode-hold-ok",
                "X-Node-Id": "N3",
                "X-Node-Token": "tok-n3",
            },
            hold_body,
        )
        self.assertEqual(status, 200)
        self.assertEqual(held["phase"], "HOLDING")

        p4_body = json.dumps(
            {
                "expectedTaskRev": "4",
                "runId": claim1.run_id,
                "epoch": "1",
                "kind": "REQUEST_STOP",
                "reason": "node requested stop",
            }
        ).encode()
        status, body = app.handle(
            "POST",
            f"/v1/tasks/{created1.task_id}/commands",
            {"Idempotency-Key": "pnode-p4-missing", "X-Node-Id": "N3"},
            p4_body,
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "NODE_UNAUTHENTICATED")
        for key, headers in (
            (
                "pnode-p4-cross",
                {"X-Node-Id": "N4", "X-Node-Token": "tok-n4"},
            ),
            (
                "pnode-p4-header",
                {"X-Node-Id": "N4", "X-Node-Token": "tok-n3"},
            ),
            (
                "pnode-p4-token",
                {"X-Node-Id": "N3", "X-Node-Token": "tok-n4"},
            ),
        ):
            status, body = app.handle(
                "POST",
                f"/v1/tasks/{created1.task_id}/commands",
                {"Idempotency-Key": key, **headers},
                p4_body,
            )
            self.assertEqual(status, 403)
            self.assertEqual(body["code"], "NODE_FORBIDDEN")
        self.assertEqual(
            self.service.get_task(created1.task_id)["phase"],
            "HOLDING",
        )
        status, p4 = app.handle(
            "POST",
            f"/v1/tasks/{created1.task_id}/commands",
            {
                "Idempotency-Key": "pnode-p4-ok",
                "X-Node-Id": "N3",
                "X-Node-Token": "tok-n3",
            },
            p4_body,
        )
        self.assertEqual(status, 202)
        self.assertEqual(p4["phase"], "STOPPING")
        self.assertEqual(p4["taskRev"], "5")

        # Token-only node hold derives the node identity from the token.
        created3 = create_task(
            self.service,
            client_task_id="per-node-token-only-hold",
            idempotency_key="per-node-token-only-hold",
        )
        claim3 = self.service.claim_command(
            created3.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        self.service.submit_receipt(
            created3.command_id,
            run_id=claim3.run_id,
            epoch=claim3.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        status, held_token_only = app.handle(
            "POST",
            f"/v1/tasks/{created3.task_id}/hold",
            {
                "Idempotency-Key": "pnode-hold-token-only",
                "X-Node-Token": "tok-n3",
            },
            json.dumps(
                {"expectedTaskRev": "3", "reason": "token-only node hold"}
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(held_token_only["phase"], "HOLDING")

        # User hold/P4 without node headers remain unaffected.
        created4 = create_task(
            self.service,
            client_task_id="per-node-user-hold",
            idempotency_key="per-node-user-hold",
        )
        claim4 = self.service.claim_command(
            created4.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        self.service.submit_receipt(
            created4.command_id,
            run_id=claim4.run_id,
            epoch=claim4.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        status, held_user = app.handle(
            "POST",
            f"/v1/tasks/{created4.task_id}/hold",
            {
                "Idempotency-Key": "pnode-user-hold",
                "X-Actor": "actor:U7",
            },
            json.dumps(
                {"expectedTaskRev": "3", "reason": "user hold"}
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(held_user["phase"], "HOLDING")
        created5 = create_task(
            self.service,
            client_task_id="per-node-user-p4",
            idempotency_key="per-node-user-p4",
        )
        claim5 = self.service.claim_command(
            created5.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        self.service.submit_receipt(
            created5.command_id,
            run_id=claim5.run_id,
            epoch=claim5.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        status, user_p4 = app.handle(
            "POST",
            f"/v1/tasks/{created5.task_id}/commands",
            {
                "Idempotency-Key": "pnode-user-p4",
                "X-Actor": "actor:U7",
            },
            json.dumps(
                {
                    "expectedTaskRev": "3",
                    "runId": claim5.run_id,
                    "epoch": "1",
                    "kind": "REQUEST_STOP",
                    "reason": "user stop",
                }
            ).encode(),
        )
        self.assertEqual(status, 202)
        self.assertEqual(user_p4["phase"], "STOPPING")

    def test_per_node_tokens_user_endpoints_unaffected(self):
        store, service, _ = make_service(enforce_device_scope=True)
        self.addCleanup(store.close)
        app = CoordinatorApp(
            service,
            actor_resolver=trusted_header_actor_resolver(),
            node_token_map={"N3": "tok-n3", "N4": "tok-n4"},
        )
        claims = {
            "X-Authenticated-Subject": "actor:U7",
            "X-Authenticated-Projects": "P9",
        }
        user_body = json.dumps(p2_request()).encode()
        status, body = app.handle(
            "POST",
            "/v1/tasks",
            {
                "Idempotency-Key": "pnode-user-token-only",
                "X-Node-Token": "tok-n3",
            },
            user_body,
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "UNAUTHENTICATED")
        status, body = app.handle(
            "GET",
            "/v1/tasks",
            {"X-Node-Token": "tok-n3"},
            b"",
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "UNAUTHENTICATED")
        self.assertEqual(
            store.query_one("SELECT COUNT(*) AS n FROM tasks")["n"],
            0,
        )

        status, created = app.handle(
            "POST",
            "/v1/tasks",
            {**claims, "Idempotency-Key": "pnode-user-task-1"},
            user_body,
        )
        self.assertEqual(status, 201)
        self.assertEqual(created["taskId"], "task-1")
        status, body = app.handle(
            "POST",
            "/v1/commands/cmd-1/claim",
            {
                "Idempotency-Key": "pnode-user-claim-wrong",
                "X-Node-Token": "tok-n4",
            },
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["code"], "NODE_FORBIDDEN")
        status, claim = app.handle(
            "POST",
            "/v1/commands/cmd-1/claim",
            {
                "Idempotency-Key": "pnode-user-claim-ok",
                "X-Node-Token": "tok-n3",
            },
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        status, receipt = app.handle(
            "POST",
            "/v1/commands/cmd-1/receipts",
            {
                "Idempotency-Key": "pnode-user-receipt-ok",
                "X-Node-Token": "tok-n3",
            },
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": "1",
                    "receiptSeq": "1",
                    "status": "APPLIED",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(receipt["taskPhase"], "RUNNING")

        status, _ = app.handle("GET", "/v1/tasks/task-1", claims, b"")
        self.assertEqual(status, 200)
        status, _ = app.handle(
            "GET",
            "/v1/tasks/task-1",
            {"X-Node-Id": "N3", "X-Node-Token": "tok-n3"},
            b"",
        )
        self.assertEqual(status, 200)
        status, body = app.handle(
            "GET",
            "/v1/tasks/task-1",
            {"X-Node-Id": "N4", "X-Node-Token": "tok-n4"},
            b"",
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["code"], "NODE_FORBIDDEN")
        status, p4 = app.handle(
            "POST",
            "/v1/tasks/task-1/commands",
            {**claims, "Idempotency-Key": "pnode-user-p4"},
            json.dumps(
                {
                    "expectedTaskRev": "3",
                    "runId": claim["runId"],
                    "epoch": "1",
                    "kind": "REQUEST_STOP",
                    "reason": "user stop",
                }
            ).encode(),
        )
        self.assertEqual(status, 202)
        self.assertEqual(p4["phase"], "STOPPING")

        # A node token never becomes the user identity on P2.
        user_body2 = p2_request()
        user_body2["clientTaskId"] = "pnode-user-task-2"
        status, created2 = app.handle(
            "POST",
            "/v1/tasks",
            {
                **claims,
                "Idempotency-Key": "pnode-user-task-2",
                "X-Node-Token": "tok-n3",
            },
            json.dumps(user_body2).encode(),
        )
        self.assertEqual(status, 201)
        self.assertEqual(created2["taskId"], "task-2")
        self.assertEqual(
            service.get_task(
                "task-2",
                principal=Principal("actor:U7", frozenset({"P9"})),
            )["creator"],
            "actor:U7",
        )
        status, claim2 = app.handle(
            "POST",
            f"/v1/commands/{created2['commandId']}/claim",
            {
                "Idempotency-Key": "pnode-user-claim-2",
                "X-Node-Token": "tok-n3",
            },
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        status, receipt2 = app.handle(
            "POST",
            f"/v1/commands/{created2['commandId']}/receipts",
            {
                "Idempotency-Key": "pnode-user-receipt-2",
                "X-Node-Token": "tok-n3",
            },
            json.dumps(
                {
                    "runId": claim2["runId"],
                    "epoch": "1",
                    "receiptSeq": "1",
                    "status": "APPLIED",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(receipt2["taskPhase"], "RUNNING")
        status, body = app.handle(
            "POST",
            "/v1/tasks/task-2/hold",
            {
                "Idempotency-Key": "pnode-user-hold-wrong",
                "X-Node-Id": "N4",
                "X-Node-Token": "tok-n4",
            },
            json.dumps(
                {"expectedTaskRev": "3", "reason": "wrong node hold"}
            ).encode(),
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["code"], "NODE_FORBIDDEN")
        status, held2 = app.handle(
            "POST",
            "/v1/tasks/task-2/hold",
            {
                "Idempotency-Key": "pnode-user-hold-ok",
                "X-Node-Id": "N3",
                "X-Node-Token": "tok-n3",
            },
            json.dumps(
                {"expectedTaskRev": "3", "reason": "node hold"}
            ).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(held2["phase"], "HOLDING")
        status, body = app.handle(
            "POST",
            "/v1/tasks/task-2/commands",
            {
                "Idempotency-Key": "pnode-user-p4-token-only",
                "X-Node-Token": "tok-n3",
            },
            json.dumps(
                {
                    "expectedTaskRev": "3",
                    "runId": "run-1",
                    "epoch": "1",
                    "kind": "REQUEST_STOP",
                    "reason": "token-only user endpoint",
                }
            ).encode(),
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "UNAUTHENTICATED")

    def test_per_node_token_config_rotation_file_and_malformed(self):
        hb_body = json.dumps(
            {
                "deviceVersion": "node-1.0",
                "capabilities": [],
                "currentLease": {},
                "lastCursor": "0",
            }
        ).encode()

        def heartbeat(app, node_id, token, key):
            return app.handle(
                "PUT",
                f"/v1/nodes/{node_id}/heartbeat",
                {
                    "Idempotency-Key": key,
                    "X-Node-Token": token,
                },
                hb_body,
            )

        app = CoordinatorApp(
            self.service,
            node_token_map={
                "N3": ["rot-old", "rot-new"],
                "N4": "tok-n4",
            },
        )
        self.assertEqual(app.node_tokens, ())
        self.assertEqual(
            app.node_token_map,
            {"N3": ("rot-old", "rot-new"), "N4": ("tok-n4",)},
        )
        for key, node_id, token, expected_status in (
            ("rot-old", "N3", "rot-old", 200),
            ("rot-new", "N3", "rot-new", 200),
            ("rot-cross", "N3", "tok-n4", 403),
            ("rot-other", "N4", "rot-new", 403),
        ):
            status, _ = heartbeat(app, node_id, token, key)
            self.assertEqual(status, expected_status, key)
        rotated = CoordinatorApp(
            self.service,
            node_token_map={"N3": "rot-new", "N4": "tok-n4"},
        )
        status, _ = heartbeat(rotated, "N3", "rot-old", "rot-removed")
        self.assertEqual(status, 403)
        status, _ = heartbeat(rotated, "N3", "rot-new", "rot-kept")
        self.assertEqual(status, 200)

        env_map = {"N3": "env-3", "N4": ["env-4a", "env-4b"]}
        with mock.patch.dict(
            os.environ,
            {"AC_NODE_TOKENS": json.dumps(env_map)},
            clear=True,
        ):
            env_app = CoordinatorApp(self.service)
            self.assertEqual(
                env_app.node_token_map,
                {"N3": ("env-3",), "N4": ("env-4a", "env-4b")},
            )
            for key, node_id, token, expected_status in (
                ("env-3", "N3", "env-3", 200),
                ("env-4a", "N4", "env-4a", 200),
                ("env-4b", "N4", "env-4b", 200),
                ("env-cross", "N4", "env-3", 403),
            ):
                status, _ = heartbeat(env_app, node_id, token, key)
                self.assertEqual(status, expected_status, key)

        with tempfile.TemporaryDirectory() as tmp:
            token_path = os.path.join(tmp, "node-tokens.json")
            with open(token_path, "w", encoding="utf-8") as handle:
                json.dump(env_map, handle)
            with mock.patch.dict(
                os.environ,
                {"AC_NODE_TOKENS": token_path},
                clear=True,
            ):
                path_app = CoordinatorApp(self.service)
                self.assertEqual(
                    path_app.node_token_map,
                    {"N3": ("env-3",), "N4": ("env-4a", "env-4b")},
                )
                status, _ = heartbeat(path_app, "N3", "env-3", "path-ok")
                self.assertEqual(status, 200)
            with mock.patch.dict(
                os.environ,
                {"AC_NODE_TOKENS_FILE": token_path},
                clear=True,
            ):
                file_app = CoordinatorApp(self.service)
                self.assertEqual(
                    file_app.node_token_map,
                    {"N3": ("env-3",), "N4": ("env-4a", "env-4b")},
                )
                status, _ = heartbeat(file_app, "N3", "env-3", "file-ok")
                self.assertEqual(status, 200)
            explicit_file = CoordinatorApp(
                self.service,
                node_tokens_file=token_path,
            )
            self.assertEqual(
                explicit_file.node_token_map,
                {"N3": ("env-3",), "N4": ("env-4a", "env-4b")},
            )
            with mock.patch.dict(
                os.environ,
                {
                    "AC_NODE_TOKEN": "shared-secret",
                    "AC_NODE_TOKENS": token_path,
                },
                clear=True,
            ):
                both = CoordinatorApp(self.service)
                self.assertEqual(both.node_tokens, ("shared-secret",))
                self.assertEqual(
                    both.node_token_map,
                    {"N3": ("env-3",), "N4": ("env-4a", "env-4b")},
                )
                status, _ = heartbeat(
                    both,
                    "N3",
                    "shared-secret",
                    "both-shared-rejected",
                )
                self.assertEqual(status, 403)
                status, _ = heartbeat(both, "N3", "env-3", "both-node-ok")
                self.assertEqual(status, 200)
                status, _ = heartbeat(
                    both,
                    "N4",
                    "shared-secret",
                    "both-shared-rejected-2",
                )
                self.assertEqual(status, 403)
            bad_path = os.path.join(tmp, "bad-node-tokens.json")
            with open(bad_path, "w", encoding="utf-8") as handle:
                handle.write("{not-json")
            with self.assertRaises(ValueError):
                CoordinatorApp(self.service, node_tokens_file=bad_path)

        with mock.patch.dict(
            os.environ,
            {"AC_NODE_TOKEN": "legacy-shared"},
            clear=True,
        ):
            legacy = CoordinatorApp(self.service)
            self.assertEqual(legacy.node_tokens, ("legacy-shared",))
            self.assertEqual(legacy.node_token_map, {})
            status, _ = heartbeat(legacy, "N3", "legacy-shared", "legacy-3")
            self.assertEqual(status, 200)
            status, _ = heartbeat(legacy, "N4", "legacy-shared", "legacy-4")
            self.assertEqual(status, 200)

        alias = CoordinatorApp(
            self.service,
            node_tokens={"N3": "alias-3"},
        )
        self.assertEqual(alias.node_token_map, {"N3": ("alias-3",)})
        dedup = CoordinatorApp(
            self.service,
            node_token_map={"N3": ["same", "same"]},
        )
        self.assertEqual(dedup.node_token_map, {"N3": ("same",)})

        bad_configs = (
            "not-json-and-missing-file",
            "[]",
            '{"N3": 5}',
            '{"N3": ""}',
            '{"": "tok"}',
            '{"N3": "tok\\n"}',
            '{"N3": "same", "N4": "same"}',
            '{"N3": ["tok", 5]}',
            '{"N3": []}',
            '{"N3": "a", " N3 ": "b"}',
        )
        for config in bad_configs:
            with self.subTest(config=config):
                with self.assertRaises(ValueError):
                    CoordinatorApp(self.service, node_token_map=config)
        for bad_map in (
            {"N3": 5},
            {"N3": ""},
            {1: "tok"},
            {"N3": ["a", 2]},
            {"N3": "same", "N4": "same"},
        ):
            with self.subTest(bad_map=bad_map):
                with self.assertRaises(ValueError):
                    CoordinatorApp(self.service, node_token_map=bad_map)
        with self.assertRaises(ValueError):
            CoordinatorApp(
                self.service,
                node_tokens_file="/nonexistent/node-tokens.json",
            )
        with mock.patch.dict(
            os.environ,
            {"AC_NODE_TOKENS": '{"N3":'},
            clear=True,
        ):
            with self.assertRaises(ValueError):
                CoordinatorApp(self.service)

    def test_invalid_json_and_method(self):
        status, body = self.app.handle(
            "POST",
            "/v1/tasks",
            self.headers,
            b"not-json",
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "INVALID_JSON")
        status, body = self.app.handle("PUT", "/v1/tasks", {}, b"")
        self.assertEqual(status, 405)
        self.assertEqual(body["code"], "METHOD_NOT_ALLOWED")

    def test_http_server_adapter(self):
        server = create_server(self.app, host="127.0.0.1", port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        connection = None
        try:
            host, port = server.server_address[:2]
            connection = http.client.HTTPConnection(host, port, timeout=5)
            body = json.dumps(p2_request()).encode()
            connection.request(
                "POST",
                "/v1/tasks",
                body=body,
                headers={
                    "Content-Type": "application/json",
                    "Idempotency-Key": "mobile-draft-81",
                    "X-Actor": "actor:U7",
                },
            )
            response = connection.getresponse()
            payload = json.loads(response.read())
            self.assertEqual(response.status, 201)
            self.assertEqual(payload["taskId"], "task-1")
        finally:
            if connection is not None:
                connection.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
