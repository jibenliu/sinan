"""Task creation for WebClientTests."""

import json

from services.coordinator.tests.helpers import (
    assertion_result,
    correction_bound_facts,
    p2_request,
)


class TaskCreationCases:
    def test_api_proxy_forwards_health_and_task_creation(self):
        status, body = self.request("GET", "/api/v1/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"status": "ok"})
        status, body = self.request(
            "POST",
            "/api/v1/tasks",
            body=p2_request(),
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-task-1",
                "X-Actor": "actor:U7",
            },
        )
        self.assertEqual(status, 201)
        created = json.loads(body)
        self.assertEqual(created["taskId"], "task-1")
        status, body = self.request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["phase"], "QUEUED")
        status, body = self.request(
            "GET",
            "/api/v1/tasks/task-1/events?limit=2",
        )
        self.assertEqual(status, 200)
        page = json.loads(body)
        self.assertEqual(len(page["items"]), 2)
        self.assertEqual(page["items"][0]["taskId"], "task-1")
        status, body = self.request(
            "GET",
            "/api/v1/tasks?projectId=P9&creator=actor%3AU7&limit=10",
        )
        self.assertEqual(status, 200)
        tasks = json.loads(body)
        self.assertEqual(tasks["items"][0]["taskId"], "task-1")
        claimed = self.service.claim_command(
            "cmd-1",
            node_id="N3",
            capability_ref="K1",
        )
        self.service.submit_receipt(
            "cmd-1",
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        status, body = self.request(
            "POST",
            "/api/v1/tasks/task-1/hold",
            body={
                "expectedTaskRev": "3",
                "reason": "manual policy hold",
            },
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-hold-1",
                "X-Actor": "actor:U7",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["phase"], "HOLDING")

    def test_api_proxy_idempotency_and_rotated_client_task_id(self):
        status, body = self.create_task_via_proxy()
        self.assertEqual(status, 201)
        first = json.loads(body)
        self.assertEqual(first["taskId"], "task-1")

        # Reusing the client task id (and therefore ui-task:<id>) with a
        # different payload is what KEY_REUSED looks like to the client.
        reused = p2_request()
        reused["sopRef"] = "another-sop@1"
        status, body = self.request(
            "POST",
            "/api/v1/tasks",
            body=reused,
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-task:ui-task-1",
                "X-Actor": "actor:U7",
            },
        )
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)["code"], "KEY_REUSED")

        # The dev identity stub still requires X-Actor through the proxy.
        status, body = self.request(
            "POST",
            "/api/v1/tasks",
            body=p2_request(),
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-task:no-actor",
            },
        )
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body)["code"], "UNAUTHENTICATED")

        # After rotation the browser submits a fresh clientTaskId and
        # idempotency key, so a second task can be created immediately.
        status, body = self.create_task_via_proxy(
            client_task_id="ui-task-1-rotated",
        )
        self.assertEqual(status, 201)
        second = json.loads(body)
        self.assertEqual(second["taskId"], "task-2")
        status, body = self.request(
            "GET",
            "/api/v1/tasks?projectId=P9&creator=actor%3AU7&limit=10",
        )
        self.assertEqual(status, 200)
        items = json.loads(body)["items"]
        self.assertEqual([item["taskId"] for item in items], ["task-2", "task-1"])

    def test_api_proxy_discovers_pending_correction_approval(self):
        status, body = self.create_task_via_proxy()
        self.assertEqual(status, 201)
        created = json.loads(body)
        claimed = self.claim_and_apply(created["commandId"])

        status, body = self.json_request(
            "POST",
            "/api/v1/tasks/task-1/hold",
            body={
                "expectedTaskRev": "3",
                "reason": "manual policy hold",
            },
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-hold:task-1:3",
                "X-Actor": "actor:U7",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["phase"], "HOLDING")

        expires_at = "2026-12-22T09:15:00Z"
        choices = ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]
        status, body = self.json_request(
            "POST",
            f"/api/v1/runs/{claimed.run_id}/approvals",
            body={
                "kind": "CORRECTION",
                "decisionRef": "D1",
                "expectedTaskRev": "4",
                "boundFacts": correction_bound_facts(
                    claimed.run_id,
                    expires_at=expires_at,
                ),
                "choices": choices,
                "expiresAt": expires_at,
            },
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-approval-open-1",
            },
        )
        self.assertEqual(status, 201)
        approval = body
        self.assertEqual(approval["approvalId"], "approval-1")
        self.assertEqual(approval["state"], "PENDING")
        self.assertEqual(approval["taskRev"], "5")

        # Task detail is what the client inspects to discover the approval.
        status, body = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(status, 200)
        task = body
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(task["rev"], "5")
        self.assertEqual(len(task["approvals"]), 1)
        pending = task["approvals"][0]
        self.assertEqual(pending["approvalId"], "approval-1")
        self.assertEqual(pending["kind"], "CORRECTION")
        self.assertEqual(pending["state"], "PENDING")
        self.assertTrue(pending["executable"])
        self.assertEqual(pending["choices"], choices)
        self.assertEqual(pending["taskRev"], "5")
        self.assertGreater(pending["remainingSeconds"], 0)

        # Task list carries the phase the client renders before enrichment.
        status, body = self.json_request(
            "GET",
            "/api/v1/tasks?projectId=P9&creator=actor%3AU7&limit=10",
        )
        self.assertEqual(status, 200)
        items = body["items"]
        self.assertEqual(items[0]["taskId"], "task-1")
        self.assertEqual(items[0]["phase"], "WAITING_DECISION")
        self.assertEqual(items[0]["rev"], "5")

        status, body = self.json_request("GET", "/api/v1/approvals/approval-1")
        self.assertEqual(status, 200)
        self.assertEqual(body["kind"], "CORRECTION")
        self.assertEqual(body["state"], "PENDING")
        self.assertTrue(body["executable"])

        status, body = self.json_request(
            "POST",
            "/api/v1/approvals/approval-1/decisions",
            body={
                "choice": "CORRECT",
                "expectedTaskRev": pending["taskRev"],
                "expectedApprovalRev": pending["approvalRev"],
                "boundDigest": pending["boundDigest"],
                "reason": "keep scope",
            },
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-decision:approval-1:CORRECT:1:5",
                "X-Actor": "actor:U7",
            },
        )
        self.assertEqual(status, 200)
        decision = body
        self.assertEqual(decision["taskPhase"], "CORRECTING")
        self.assertEqual(decision["taskRev"], "6")

        status, body = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(status, 200)
        self.assertEqual(body["phase"], "CORRECTING")
        self.assertEqual(
            [item for item in body["approvals"] if item["state"] == "PENDING"],
            [],
        )

    def test_api_proxy_discovers_pending_final_approval(self):
        status, body = self.create_task_via_proxy()
        self.assertEqual(status, 201)
        created = json.loads(body)
        claimed = self.claim_and_apply(created["commandId"])

        assertion_results = [
            assertion_result(f"AC0{index}", "PASS") for index in range(1, 10)
        ]
        status, body = self.json_request(
            "POST",
            f"/api/v1/runs/{claimed.run_id}/bundles",
            body={
                "workspaceRev": "W1",
                "goalVersion": "1",
                "planRef": "S1",
                "bundleRef": "B1",
                "assertionResults": assertion_results,
                "artifactRef": "artifact:W1",
            },
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-bundle-1",
            },
        )
        self.assertEqual(status, 201)
        bundle = body
        self.assertTrue(bundle["acceptanceEligible"])
        self.assertEqual(bundle["unresolvedEffects"], [])
        self.assertEqual(bundle["approvalId"], "approval-1")

        status, body = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(status, 200)
        task = body
        self.assertEqual(task["phase"], "AWAITING_ACCEPTANCE")
        self.assertEqual(task["rev"], "5")
        self.assertEqual(len(task["approvals"]), 1)
        final = task["approvals"][0]
        self.assertEqual(final["approvalId"], "approval-1")
        self.assertEqual(final["kind"], "FINAL")
        self.assertEqual(final["state"], "PENDING")
        self.assertTrue(final["executable"])
        self.assertEqual(final["choices"], ["ACCEPT", "RETURN"])

        status, body = self.json_request(
            "GET",
            "/api/v1/tasks?projectId=P9&creator=actor%3AU7&limit=10",
        )
        self.assertEqual(status, 200)
        item = body["items"][0]
        self.assertEqual(item["phase"], "AWAITING_ACCEPTANCE")
        self.assertEqual(item["rev"], "5")

        status, body = self.json_request("GET", "/api/v1/approvals/approval-1")
        self.assertEqual(status, 200)
        self.assertEqual(body["kind"], "FINAL")
        self.assertEqual(body["state"], "PENDING")
        self.assertTrue(body["executable"])

        status, body = self.json_request(
            "POST",
            "/api/v1/approvals/approval-1/decisions",
            body={
                "choice": "ACCEPT",
                "expectedTaskRev": final["taskRev"],
                "expectedApprovalRev": final["approvalRev"],
                "boundDigest": final["boundDigest"],
            },
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-decision:approval-1:ACCEPT:1:5",
                "X-Actor": "actor:U7",
            },
        )
        self.assertEqual(status, 200)
        decision = body
        self.assertEqual(decision["taskPhase"], "DONE")
        self.assertEqual(decision["taskRev"], "6")

        status, body = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(status, 200)
        self.assertEqual(body["phase"], "DONE")
        self.assertEqual(body["approvals"][0]["state"], "DECIDED")

    def test_api_proxy_dev_goal_revision_and_idempotency(self):
        status, body = self.create_task_via_proxy()
        self.assertEqual(status, 201)
        created = json.loads(body)
        self.claim_and_apply(created["commandId"])
        status, body = self.hold_via_proxy()
        self.assertEqual(status, 200)
        self.assertEqual(body["phase"], "HOLDING")
        self.assertEqual(body["rev"], "4")

        revised_goal = p2_request()["goal"]
        revised_goal["instructionRef"] = "user-message:revised-instruction"
        revised_goal["acceptanceRefs"] = ["AC01", "AC02"]
        revision_body = {
            "expectedTaskRev": "4",
            "parentGoalVersion": "1",
            "goal": revised_goal,
            "reason": "Tighten scope after review",
        }
        revision_headers = {
            "Content-Type": "application/json",
            "Idempotency-Key": "ui-goal:task-1:4:1:review",
            "X-Actor": "actor:U7",
        }
        status, body = self.json_request(
            "POST",
            "/api/v1/tasks/task-1/goals",
            body=revision_body,
            headers=revision_headers,
        )
        self.assertEqual(status, 202)
        revision = body
        self.assertEqual(revision["taskId"], "task-1")
        self.assertEqual(revision["goalVersion"], "2")
        self.assertEqual(revision["previousGoalVersion"], "1")
        self.assertEqual(revision["phase"], "QUEUED")
        self.assertEqual(revision["taskRev"], "5")
        self.assertTrue(revision["commandId"])
        self.assertNotEqual(revision["commandId"], created["commandId"])

        status, body = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(status, 200)
        task = body
        self.assertEqual(task["phase"], "QUEUED")
        self.assertEqual(task["goalVersion"], "2")
        self.assertEqual(task["rev"], "5")
        self.assertIsNone(task["currentRunId"])
        self.assertEqual(
            task["goal"]["instructionRef"],
            "user-message:revised-instruction",
        )
        self.assertEqual(task["goal"]["acceptanceRefs"], ["AC01", "AC02"])

        status, body = self.json_request(
            "GET",
            "/api/v1/tasks?projectId=P9&creator=actor%3AU7&limit=10",
        )
        self.assertEqual(status, 200)
        item = body["items"][0]
        self.assertEqual(item["goalVersion"], "2")
        self.assertEqual(item["phase"], "QUEUED")
        self.assertEqual(item["rev"], "5")

        # Replaying the same key + payload returns the original response even
        # though the task revision has moved on.
        status, body = self.json_request(
            "POST",
            "/api/v1/tasks/task-1/goals",
            body=revision_body,
            headers=revision_headers,
        )
        self.assertEqual(status, 202)
        self.assertEqual(body, revision)

        # Reusing the key with a different payload is a conflict.
        changed = dict(revision_body, reason="A different reason")
        status, body = self.json_request(
            "POST",
            "/api/v1/tasks/task-1/goals",
            body=changed,
            headers=revision_headers,
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "KEY_REUSED")

    def test_api_proxy_dev_goal_revision_conflicts_and_validation(self):
        status, body = self.create_task_via_proxy()
        self.assertEqual(status, 201)
        created = json.loads(body)
        goal = p2_request()["goal"]
        base_headers = {
            "Content-Type": "application/json",
            "X-Actor": "actor:U7",
        }

        # P3 is only allowed in HOLDING / WAITING_DECISION.
        status, body = self.json_request(
            "POST",
            "/api/v1/tasks/task-1/goals",
            body={
                "expectedTaskRev": "1",
                "parentGoalVersion": "1",
                "goal": goal,
                "reason": "too early",
            },
            headers={**base_headers, "Idempotency-Key": "ui-goal:early"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "INVALID_TASK_STATE")

        self.claim_and_apply(created["commandId"])
        status, body = self.hold_via_proxy()
        self.assertEqual(status, 200)
        self.assertEqual(body["phase"], "HOLDING")
        self.assertEqual(body["rev"], "4")

        status, body = self.json_request(
            "POST",
            "/api/v1/tasks/task-1/goals",
            body={
                "expectedTaskRev": "3",
                "parentGoalVersion": "1",
                "goal": goal,
                "reason": "stale task rev",
            },
            headers={**base_headers, "Idempotency-Key": "ui-goal:stale-rev"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "REV_CONFLICT")

        status, body = self.json_request(
            "POST",
            "/api/v1/tasks/task-1/goals",
            body={
                "expectedTaskRev": "4",
                "parentGoalVersion": "99",
                "goal": goal,
                "reason": "stale parent goal version",
            },
            headers={**base_headers, "Idempotency-Key": "ui-goal:wrong-parent"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "GOAL_VERSION_CONFLICT")

        status, body = self.json_request(
            "POST",
            "/api/v1/tasks/task-1/goals",
            body={
                "expectedTaskRev": "4",
                "parentGoalVersion": "1",
                "goal": {"instructionRef": "missing arrays"},
                "reason": "invalid goal",
            },
            headers={**base_headers, "Idempotency-Key": "ui-goal:bad-goal"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "INVALID_REQUEST")

        # Dev mode still requires an actor header; the web proxy only
        # forwards X-Actor in dev mode.
        status, body = self.json_request(
            "POST",
            "/api/v1/tasks/task-1/goals",
            body={
                "expectedTaskRev": "4",
                "parentGoalVersion": "1",
                "goal": goal,
                "reason": "no actor",
            },
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-goal:no-actor",
            },
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "UNAUTHENTICATED")

        status, body = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(status, 200)
        self.assertEqual(body["phase"], "HOLDING")
        self.assertEqual(body["rev"], "4")
        self.assertEqual(body["goalVersion"], "1")

    def test_api_proxy_dev_goal_revision_after_request_revision(self):
        status, body = self.create_task_via_proxy()
        self.assertEqual(status, 201)
        created = json.loads(body)
        claimed = self.claim_and_apply(created["commandId"])
        status, body = self.hold_via_proxy()
        self.assertEqual(status, 200)
        status, approval = self.open_correction_via_proxy(claimed.run_id)
        self.assertEqual(status, 201)
        self.assertEqual(approval["taskRev"], "5")

        status, decision = self.decide_via_proxy(
            approval,
            "REQUEST_REVISION",
            expected_rev=5,
        )
        self.assertEqual(status, 200)
        self.assertEqual(decision["taskPhase"], "WAITING_DECISION")
        self.assertEqual(decision["taskRev"], "5")
        self.assertNotIn("commandId", decision)

        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(status, 200)
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(task["rev"], "5")
        self.assertEqual(task["approvals"][0]["state"], "DECIDED")
        self.assertEqual(task["approvals"][0]["choice"], "REQUEST_REVISION")

        revised_goal = p2_request()["goal"]
        revised_goal["instructionRef"] = "user-message:post-revision-request"
        status, body = self.json_request(
            "POST",
            "/api/v1/tasks/task-1/goals",
            body={
                "expectedTaskRev": "5",
                "parentGoalVersion": "1",
                "goal": revised_goal,
                "reason": "Revision requested via correction approval",
            },
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-goal:after-request-revision",
                "X-Actor": "actor:U7",
            },
        )
        self.assertEqual(status, 202)
        self.assertEqual(body["goalVersion"], "2")
        self.assertEqual(body["taskRev"], "6")
        self.assertEqual(body["phase"], "QUEUED")

        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(status, 200)
        self.assertEqual(task["phase"], "QUEUED")
        self.assertEqual(task["goalVersion"], "2")
        self.assertEqual(task["rev"], "6")
        self.assertEqual(task["approvals"][0]["state"], "DECIDED")

    def test_api_proxy_dev_goal_revision_after_replan(self):
        status, body = self.create_task_via_proxy()
        self.assertEqual(status, 201)
        created = json.loads(body)
        claimed = self.claim_and_apply(created["commandId"])
        status, body = self.hold_via_proxy()
        self.assertEqual(status, 200)
        status, approval = self.open_correction_via_proxy(claimed.run_id)
        self.assertEqual(status, 201)

        status, decision = self.decide_via_proxy(
            approval,
            "REPLAN",
            expected_rev=5,
        )
        self.assertEqual(status, 200)
        self.assertEqual(decision["taskPhase"], "WAITING_DECISION")
        self.assertEqual(decision["taskRev"], "6")
        self.assertTrue(decision["commandId"])

        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(status, 200)
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(task["rev"], "6")
        self.assertEqual(task["approvals"][0]["state"], "DECIDED")
        self.assertEqual(task["approvals"][0]["choice"], "REPLAN")

        revised_goal = p2_request()["goal"]
        revised_goal["instructionRef"] = "user-message:post-replan"
        status, body = self.json_request(
            "POST",
            "/api/v1/tasks/task-1/goals",
            body={
                "expectedTaskRev": "6",
                "parentGoalVersion": "1",
                "goal": revised_goal,
                "reason": "Replan requested via correction approval",
            },
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-goal:after-replan",
                "X-Actor": "actor:U7",
            },
        )
        self.assertEqual(status, 202)
        self.assertEqual(body["goalVersion"], "2")
        self.assertEqual(body["taskRev"], "7")
        self.assertEqual(body["phase"], "QUEUED")

        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(status, 200)
        self.assertEqual(task["phase"], "QUEUED")
        self.assertEqual(task["goalVersion"], "2")
        self.assertEqual(task["rev"], "7")
        self.assertIsNone(task["currentRunId"])
