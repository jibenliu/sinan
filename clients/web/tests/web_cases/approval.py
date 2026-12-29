"""Approval for WebClientTests."""

import json

from services.coordinator.tests.helpers import correction_bound_facts, p2_request

from .fixtures import create_issue_task, prepare_issue_correction_approval


class ApprovalCases:
    def test_api_proxy_dev_issue_origin_q1_q2_q8_and_issue_approver_flow(self):
        base_headers = {
            "Content-Type": "application/json",
            "X-Actor": "actor:U7",
        }
        created = create_issue_task(
            self.service,
            repo="octo/demo",
            issue_number=7,
            title="Fix <script>login</script>\n page",
            author="alice",
        )
        self.assertEqual(created["status"], "created")
        self.assertEqual(created["taskId"], "task-1")
        self.assertEqual(created["creator"], "github:octo/demo#7")
        self.assertEqual(created["issueUrl"], "https://github.com/octo/demo/issues/7")
        self.assertEqual(created["approvalPolicy"]["requiredApprovals"], 2)
        self.assertEqual(created["scenarioPack"]["id"], "dual-approval")
        approval = prepare_issue_correction_approval(
            self.service,
            task_id="task-1",
            command_id=created["commandId"],
            approval_key="issue-approval-1",
        )
        self.assertEqual(approval["approvalId"], "approval-1")

        # A legacy non-issue task keeps issueOrigin null end-to-end.
        legacy_payload = p2_request()
        legacy_payload["clientTaskId"] = "legacy-issue-test"
        status, legacy = self.json_request(
            "POST",
            "/api/v1/tasks",
            body=legacy_payload,
            headers={
                **base_headers,
                "Idempotency-Key": "ui-task:legacy-issue-test",
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(legacy["taskId"], "task-2")

        expected_origin = {
            "provider": "github",
            "repo": "octo/demo",
            "issueNumber": 7,
            "issueUrl": "https://github.com/octo/demo/issues/7",
            "title": "Fix <script>login</script> page",
            "author": "alice",
        }
        # Q1: issueOrigin shape/pass-through, creator/node-visible fields
        # unchanged, legacy task null.
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(status, 200)
        self.assertEqual(task["issueOrigin"], expected_origin)
        self.assertEqual(task["creator"], "github:octo/demo#7")
        self.assertEqual(task["clientTaskId"], "github:octo/demo#7")
        self.assertEqual(task["approvalPolicy"]["requiredApprovals"], 2)
        self.assertEqual(task["scenarioPack"]["id"], "dual-approval")
        self.assertEqual(task["approvals"][0]["requiredApprovals"], 2)
        status, legacy_task = self.json_request("GET", "/api/v1/tasks/task-2")
        self.assertEqual(status, 200)
        self.assertIsNone(legacy_task["issueOrigin"])

        # Q2: list items carry issueOrigin (always present; null for legacy).
        status, listing = self.json_request(
            "GET",
            "/api/v1/tasks?projectId=P9&creator=actor%3AU7&limit=20",
            headers={"X-Actor": "actor:U7"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["taskId"] for item in listing["items"]], ["task-2"]
        )
        self.assertIsNone(listing["items"][0]["issueOrigin"])
        status, listing = self.json_request(
            "GET",
            "/api/v1/tasks?projectId=P9&limit=20",
            headers={"X-Actor": "actor:U7"},
        )
        self.assertEqual(status, 200)
        by_id = {item["taskId"]: item for item in listing["items"]}
        self.assertEqual(by_id["task-1"]["issueOrigin"], expected_origin)
        self.assertIsNone(by_id["task-2"]["issueOrigin"])
        self.assertIn("issueOrigin", by_id["task-1"])
        self.assertIn("issueOrigin", by_id["task-2"])
        # No delivery id, body, labels or secret in the public issueOrigin.
        self.assertEqual(
            set(task["issueOrigin"]),
            {"provider", "repo", "issueNumber", "issueUrl", "title", "author"},
        )

        # Q8: tasks.issueLinked + queue item issueOrigin; legacy task not linked.
        status, overview = self.json_request(
            "GET",
            "/api/v1/projects/P9/overview",
            headers={"X-Actor": "actor:U8"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(overview["tasks"]["total"], 2)
        self.assertEqual(overview["tasks"]["issueLinked"], 1)
        self.assertEqual(len(overview["queue"]), 1)
        queue_item = overview["queue"][0]
        self.assertEqual(queue_item["approvalId"], "approval-1")
        self.assertEqual(queue_item["taskId"], "task-1")
        self.assertEqual(queue_item["creator"], "github:octo/demo#7")
        self.assertEqual(queue_item["issueOrigin"], expected_origin)
        self.assertIn("issueOrigin", queue_item)
        self.assertEqual(set(queue_item), {
            "approvalId",
            "taskId",
            "kind",
            "state",
            "taskRev",
            "approvalRev",
            "creator",
            "phase",
            "goalVersion",
            "scenarioPackId",
            "scenarioPackVersion",
            "makerCheckerRequired",
            "requiredApprovals",
            "decisionCount",
            "approvalsRemaining",
            "issueOrigin",
            "expiresAt",
            "remainingSeconds",
            "ageSeconds",
            "createdAt",
        })
        status, overview_u7 = self.json_request(
            "GET",
            "/api/v1/projects/P9/overview",
            headers={"X-Actor": "actor:U7"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["approvalId"] for item in overview_u7["queue"]],
            ["approval-1"],
        )
        self.assertEqual(
            overview_u7["queue"][0]["issueOrigin"], expected_origin
        )

        # Approver flow on the issue task works (quorum 2): no human creator,
        # A3 partial/final unchanged, issueOrigin persists in Q1/Q8.
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        pending = task["approvals"][0]
        partial_body = {
            "choice": "CORRECT",
            "expectedTaskRev": pending["taskRev"],
            "expectedApprovalRev": pending["approvalRev"],
            "boundDigest": pending["boundDigest"],
        }
        status, partial = self.json_request(
            "POST",
            "/api/v1/approvals/approval-1/decisions",
            body=partial_body,
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-decision:approval-1:CORRECT:1:5",
                "X-Actor": "actor:U8",
            },
        )
        self.assertEqual(status, 200, partial)
        self.assertEqual(partial["approvalState"], "PENDING")
        status, after_partial = self.json_request(
            "GET", "/api/v1/tasks/task-1"
        )
        self.assertEqual(after_partial["issueOrigin"], expected_origin)
        status, overview_partial = self.json_request(
            "GET",
            "/api/v1/projects/P9/overview",
            headers={"X-Actor": "actor:U9"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(overview_partial["tasks"]["issueLinked"], 1)
        self.assertEqual(
            overview_partial["queue"][0]["issueOrigin"], expected_origin
        )
        self.assertEqual(overview_partial["queue"][0]["decisionCount"], 1)
        status, final = self.json_request(
            "POST",
            "/api/v1/approvals/approval-1/decisions",
            body={**partial_body, "expectedApprovalRev": "2"},
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-decision:approval-1:CORRECT:2:5",
                "X-Actor": "actor:U9",
            },
        )
        self.assertEqual(status, 200, final)
        self.assertEqual(final["approvalState"], "DECIDED")
        self.assertEqual(final["taskPhase"], "CORRECTING")
        status, decided = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(decided["issueOrigin"], expected_origin)
        self.assertEqual(decided["creator"], "github:octo/demo#7")
        self.assertEqual(decided["approvals"][0]["actor"], "actor:U9")
        self.assertEqual(
            [entry["actor"] for entry in decided["approvals"][0]["decisions"]],
            ["actor:U8", "actor:U9"],
        )
        status, overview_done = self.json_request(
            "GET",
            "/api/v1/projects/P9/overview",
            headers={"X-Actor": "actor:U8"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(overview_done["tasks"]["issueLinked"], 1)
        self.assertEqual(overview_done["approvals"]["pending"], 0)
        self.assertEqual(overview_done["queue"], [])
        # Reads never wrote; only the two A3 POSTs were submitted from here.
        status, health = self.json_request("GET", "/api/v1/health")
        self.assertEqual(status, 200)


    def test_api_proxy_dev_quorum_partial_final_veto_and_overview(self):
        base_headers = {
            "Content-Type": "application/json",
            "X-Actor": "actor:U7",
        }
        expires_at = "2026-12-22T09:15:00Z"

        def create_task(extras, client_task_id, key):
            payload = p2_request()
            payload["clientTaskId"] = client_task_id
            payload.update(extras)
            return self.json_request(
                "POST",
                "/api/v1/tasks",
                body=payload,
                headers={**base_headers, "Idempotency-Key": key},
            )

        def prepare_approval(task_id, command_id, approval_key):
            claimed = self.claim_and_apply(command_id)
            status, _ = self.hold_via_proxy(task_id=task_id, expected_rev="3")
            self.assertEqual(status, 200)
            return self.service.open_approval(
                run_id=claimed.run_id,
                kind="CORRECTION",
                decision_ref="D1",
                expected_task_rev=4,
                bound_facts=correction_bound_facts(
                    claimed.run_id, task_id=task_id, expires_at=expires_at
                ),
                choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
                expires_at=expires_at,
                idempotency_key=approval_key,
            )

        def get_overview(actor):
            return self.json_request(
                "GET",
                "/api/v1/projects/P9/overview",
                headers={"X-Actor": actor},
            )

        # Policy validation and effective-digest key reuse.
        for bad_policy in (
            {"makerChecker": False, "requiredApprovals": 2},
            {"makerChecker": True, "requiredApprovals": 0},
            {"makerChecker": True, "requiredApprovals": 6},
            {"makerChecker": True, "requiredApprovals": True},
            {"makerChecker": True, "requiredApprovals": 2.5},
            {"makerChecker": True, "requiredApprovals": 2, "extra": 1},
        ):
            with self.subTest(bad_policy=bad_policy):
                status, error = create_task(
                    {"approvalPolicy": bad_policy},
                    "q-bad",
                    "ui-task:q-bad",
                )
                self.assertEqual(status, 400)
                self.assertEqual(error["code"], "INVALID_REQUEST")
        status, error = create_task(
            {
                "scenarioPackId": "dual-approval",
                "approvalPolicy": {"makerChecker": True, "requiredApprovals": 1},
            },
            "q-conflict",
            "ui-task:q-conflict:dual-approval:1.0.0",
        )
        self.assertEqual(status, 409)
        self.assertEqual(error["code"], "APPROVAL_POLICY_CONFLICT")

        # Custom quorum task (maker-checker x2), key includes quorum.
        quorum_key = "ui-task:q-dev-1:maker-checker:required:approvals:2"
        status, created1 = create_task(
            {"approvalPolicy": {"makerChecker": True, "requiredApprovals": 2}},
            "q-dev-1",
            quorum_key,
        )
        self.assertEqual(status, 201)
        task1_id = created1["taskId"]
        self.assertEqual(created1["taskId"], "task-1")
        status, task1 = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(status, 200)
        self.assertEqual(
            task1["approvalPolicy"],
            {
                "correction": "required",
                "final": "required",
                "makerChecker": True,
                "requiredApprovals": 2,
            },
        )
        status, listing = self.json_request(
            "GET", "/api/v1/tasks?projectId=P9&creator=actor%3AU7&limit=20",
            headers={"X-Actor": "actor:U7"},
        )
        by_task = {item["taskId"]: item for item in listing["items"]}
        self.assertTrue(by_task["task-1"]["makerCheckerRequired"])
        self.assertEqual(by_task["task-1"]["requiredApprovals"], 2)

        # Same key/payload replays; changed quorum with same key -> KEY_REUSED.
        status, replay = create_task(
            {"approvalPolicy": {"makerChecker": True, "requiredApprovals": 2}},
            "q-dev-1",
            quorum_key,
        )
        self.assertEqual(status, 201)
        self.assertEqual(replay, created1)
        status, error = create_task(
            {"approvalPolicy": {"makerChecker": True, "requiredApprovals": 3}},
            "q-dev-1",
            quorum_key,
        )
        self.assertEqual(status, 409)
        self.assertEqual(error["code"], "KEY_REUSED")

        # dual-approval scenario pack: policy comes from the pack; no override.
        status, created2 = create_task(
            {"scenarioPackId": "dual-approval"},
            "q-dev-scenario",
            "ui-task:q-dev-scenario:dual-approval:1.0.0",
        )
        self.assertEqual(status, 201)
        self.assertEqual(created2["taskId"], "task-2")
        status, task2 = self.json_request("GET", "/api/v1/tasks/task-2")
        self.assertEqual(status, 200)
        self.assertEqual(
            task2["approvalPolicy"],
            {
                "correction": "required",
                "final": "required",
                "makerChecker": True,
                "requiredApprovals": 2,
            },
        )
        self.assertEqual(task2["scenarioPack"]["id"], "dual-approval")

        # Matching explicit scenario override is accepted by the coordinator.
        status, created3 = create_task(
            {
                "scenarioPackId": "dual-approval",
                "approvalPolicy": {"makerChecker": True, "requiredApprovals": 2},
            },
            "q-dev-match",
            "ui-task:q-dev-match:dual-approval:1.0.0",
        )
        self.assertEqual(status, 201)
        self.assertEqual(created3["taskId"], "task-3")

        # Open approvals for task-1 (custom quorum) and task-2 (dual pack).
        approval1 = prepare_approval("task-1", created1["commandId"], "q-open-1")
        self.assertEqual(approval1["approvalId"], "approval-1")
        approval2 = prepare_approval("task-2", created2["commandId"], "q-open-2")
        self.assertEqual(approval2["approvalId"], "approval-2")

        status, view = self.json_request("GET", "/api/v1/approvals/approval-1")
        self.assertEqual(status, 200)
        self.assertEqual(view["state"], "PENDING")
        self.assertEqual(view["requiredApprovals"], 2)
        self.assertEqual(view["decisionCount"], 0)
        self.assertEqual(view["approvalsRemaining"], 2)
        self.assertEqual(view["decisions"], [])
        self.assertIsNone(view["actor"])
        self.assertIsNone(view["decidedBy"])
        self.assertIsNone(view["choice"])
        self.assertTrue(view["executable"])

        # Queue/actionability and metrics before any decision.
        status, overview_u8 = get_overview("actor:U8")
        self.assertEqual(status, 200)
        self.assertEqual(overview_u8["approvals"]["pending"], 2)
        self.assertEqual(overview_u8["approvals"]["pendingMakerChecker"], 2)
        self.assertEqual(overview_u8["approvals"]["partiallyApproved"], 0)
        self.assertEqual(overview_u8["approvals"]["decisions"]["recorded"], 0)
        u8_queue = {item["approvalId"]: item for item in overview_u8["queue"]}
        self.assertIn("approval-1", u8_queue)
        self.assertEqual(u8_queue["approval-1"]["requiredApprovals"], 2)
        self.assertEqual(u8_queue["approval-1"]["decisionCount"], 0)
        self.assertEqual(u8_queue["approval-1"]["approvalsRemaining"], 2)
        status, overview_creator = get_overview("actor:U7")
        self.assertEqual(status, 200)
        self.assertEqual(overview_creator["queue"], [])
        status, overview_u9 = get_overview("actor:U9")
        self.assertEqual(status, 200)
        self.assertEqual(
            sorted(item["approvalId"] for item in overview_u9["queue"]),
            ["approval-1", "approval-2"],
        )

        # First approver partial CORRECT: 200 PENDING, no commandId, task
        # phase/rev unchanged, new approvalRev/decision row.
        status, task1 = self.json_request("GET", "/api/v1/tasks/task-1")
        pending = task1["approvals"][0]
        annotation = {
            "path": "web/index.html",
            "side": "new",
            "line": 12,
            "endLine": 14,
            "hunk": "@@ -10,3 +10,4 @@",
            "body": "Keep the footer copy consistent with the approved wording.",
            "previewDigest": None,
        }
        partial_body = {
            "choice": "CORRECT",
            "expectedTaskRev": pending["taskRev"],
            "expectedApprovalRev": pending["approvalRev"],
            "boundDigest": pending["boundDigest"],
            "annotations": [annotation],
        }
        partial_key = "ui-decision:approval-1:CORRECT:1:5"
        status, partial = self.json_request(
            "POST",
            "/api/v1/approvals/approval-1/decisions",
            body=partial_body,
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": partial_key,
                "X-Actor": "actor:U8",
            },
        )
        self.assertEqual(status, 200, partial)
        self.assertEqual(
            set(partial),
            {
                "decisionId",
                "approvalId",
                "taskId",
                "choice",
                "taskRev",
                "taskPhase",
                "approvalRev",
                "approvalState",
                "requiredApprovals",
                "decisionCount",
                "approvalsRemaining",
            },
        )
        self.assertEqual(partial["approvalId"], "approval-1")
        self.assertEqual(partial["taskId"], "task-1")
        self.assertEqual(partial["choice"], "CORRECT")
        self.assertEqual(partial["taskRev"], "5")
        self.assertEqual(partial["taskPhase"], "WAITING_DECISION")
        self.assertEqual(partial["approvalRev"], "2")
        self.assertEqual(partial["approvalState"], "PENDING")
        self.assertEqual(partial["requiredApprovals"], 2)
        self.assertEqual(partial["decisionCount"], 1)
        self.assertEqual(partial["approvalsRemaining"], 1)
        self.assertNotIn("commandId", partial)

        # Same-key replay returns the stored partial response.
        status, replay_partial = self.json_request(
            "POST",
            "/api/v1/approvals/approval-1/decisions",
            body=partial_body,
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": partial_key,
                "X-Actor": "actor:U8",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(replay_partial, partial)

        # Q1 reflects the partial state/decisions; task rev/phase unchanged.
        status, task1 = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task1["phase"], "WAITING_DECISION")
        self.assertEqual(task1["rev"], "5")
        approval_view = task1["approvals"][0]
        self.assertEqual(approval_view["approvalRev"], "2")
        self.assertEqual(approval_view["state"], "PENDING")
        self.assertEqual(approval_view["decisionCount"], 1)
        self.assertEqual(approval_view["approvalsRemaining"], 1)
        self.assertIsNone(approval_view["actor"])
        self.assertIsNone(approval_view["choice"])
        self.assertEqual(
            set(approval_view["decisions"][0]),
            {"decisionId", "actor", "choice", "decidedAt", "reason", "annotations"},
        )
        self.assertEqual(approval_view["decisions"][0]["annotations"], [{**annotation, "actor": "actor:U8", "seq": 1}])
        self.assertEqual(approval_view["decisions"][0]["actor"], "actor:U8")
        self.assertEqual(approval_view["decisions"][0]["choice"], "CORRECT")
        # Second approver sees the first approver's persisted annotations after
        # the partial PENDING decision (approval detail + task approvals views).
        status, second_view = self.json_request(
            "GET",
            "/api/v1/approvals/approval-1",
            headers={"X-Actor": "actor:U9"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(second_view["decisions"][0]["annotations"], [{**annotation, "actor": "actor:U8", "seq": 1}])
        status, second_task = self.json_request(
            "GET", "/api/v1/tasks/task-1", headers={"X-Actor": "actor:U9"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            second_task["approvals"][0]["decisions"][0]["annotations"], [{**annotation, "actor": "actor:U8", "seq": 1}]
        )
        # Stage 7B backend: decisions always expose nullable reason; this decision
        # had no reason supplied.
        self.assertIsNone(approval_view["decisions"][0]["reason"])

        # Same actor + stale rev -> REV_CONFLICT (precedence); same actor +
        # current rev + new key -> 409 APPROVAL_ALREADY_DECIDED.
        stale_body = {**partial_body, "expectedApprovalRev": "1"}
        # The second approver's final decision omits annotations (the U8 ones stay
        # attached to U8's decision); both decisions are visible in history.
        final_body = {k: v for k, v in partial_body.items() if k != "annotations"}
        status, error = self.json_request(
            "POST",
            "/api/v1/approvals/approval-1/decisions",
            body=stale_body,
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-decision:approval-1:CORRECT:1:5:stale",
                "X-Actor": "actor:U8",
            },
        )
        self.assertEqual(status, 409)
        self.assertEqual(error["code"], "REV_CONFLICT")
        dup_body = {**final_body, "expectedApprovalRev": "2"}
        status, error = self.json_request(
            "POST",
            "/api/v1/approvals/approval-1/decisions",
            body=dup_body,
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-decision:approval-1:CORRECT:2:5:dup",
                "X-Actor": "actor:U8",
            },
        )
        self.assertEqual(status, 409)
        self.assertEqual(error["code"], "APPROVAL_ALREADY_DECIDED")
        self.assertIn("already recorded a decision", error["message"])

        # Overview after partial: partiallyApproved/recorded metrics; the
        # deciding actor is excluded from the queue, another approver sees it.
        status, overview_u8_after = get_overview("actor:U8")
        self.assertEqual(overview_u8_after["approvals"]["pending"], 2)
        self.assertEqual(overview_u8_after["approvals"]["partiallyApproved"], 1)
        self.assertEqual(
            overview_u8_after["approvals"]["decisions"]["recorded"], 1
        )
        self.assertNotIn(
            "approval-1",
            [item["approvalId"] for item in overview_u8_after["queue"]],
        )
        status, overview_u9_after = get_overview("actor:U9")
        u9_item = next(
            item
            for item in overview_u9_after["queue"]
            if item["approvalId"] == "approval-1"
        )
        self.assertEqual(u9_item["requiredApprovals"], 2)
        self.assertEqual(u9_item["decisionCount"], 1)
        self.assertEqual(u9_item["approvalsRemaining"], 1)
        self.assertEqual(overview_u9_after["projectPendingApprovals"], 2)
        # Overview stays minimal: persisted annotation bodies are not exposed.
        self.assertNotIn(
            "Keep the footer copy consistent", json.dumps(overview_u9_after)
        )

        # Second distinct approver completes the quorum: existing final
        # transition response with DECIDED/quorum fields and commandId.
        final_key = "ui-decision:approval-1:CORRECT:2:5"
        status, final = self.json_request(
            "POST",
            "/api/v1/approvals/approval-1/decisions",
            body=dup_body,
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": final_key,
                "X-Actor": "actor:U9",
            },
        )
        self.assertEqual(status, 200, final)
        self.assertEqual(final["approvalState"], "DECIDED")
        self.assertEqual(final["requiredApprovals"], 2)
        self.assertEqual(final["decisionCount"], 2)
        self.assertEqual(final["approvalsRemaining"], 0)
        self.assertEqual(final["taskPhase"], "CORRECTING")
        self.assertEqual(final["taskRev"], "6")
        self.assertIn("commandId", final)
        status, task1 = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task1["phase"], "CORRECTING")
        decided = task1["approvals"][0]
        self.assertEqual(decided["state"], "DECIDED")
        self.assertEqual(decided["actor"], "actor:U9")
        self.assertEqual(decided["decidedBy"], "actor:U9")
        self.assertEqual(decided["choice"], "CORRECT")
        self.assertEqual(decided["decisionCount"], 2)
        self.assertEqual(decided["approvalsRemaining"], 0)
        self.assertEqual(
            [item["actor"] for item in decided["decisions"]],
            ["actor:U8", "actor:U9"],
        )
        self.assertEqual(decided["decisions"][0]["annotations"], [{**annotation, "actor": "actor:U8", "seq": 1}])
        self.assertEqual(decided["decisions"][1]["annotations"], [])

        # Veto task (dual-approval pack): a single negative choice finalizes
        # immediately with decisionCount 1 / remaining 0.
        status, task2 = self.json_request("GET", "/api/v1/tasks/task-2")
        pending2 = task2["approvals"][0]
        veto_body = {
            "choice": "CANCEL",
            "expectedTaskRev": pending2["taskRev"],
            "expectedApprovalRev": pending2["approvalRev"],
            "boundDigest": pending2["boundDigest"],
        }
        status, veto = self.json_request(
            "POST",
            "/api/v1/approvals/approval-2/decisions",
            body=veto_body,
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-decision:approval-2:CANCEL:1:5",
                "X-Actor": "actor:U8",
            },
        )
        self.assertEqual(status, 200, veto)
        self.assertEqual(veto["approvalState"], "DECIDED")
        self.assertEqual(veto["requiredApprovals"], 2)
        self.assertEqual(veto["decisionCount"], 1)
        self.assertEqual(veto["approvalsRemaining"], 0)
        # CANCEL from WAITING_DECISION queues a cancel command -> STOPPING
        # (the existing single-approver veto transition).
        self.assertEqual(veto["taskPhase"], "STOPPING")
        self.assertEqual(veto["taskRev"], "6")

        # Overview after partial+final+veto: no partially approved rows left,
        # recorded decision rows include all decisions, choices counted.
        status, overview_after = get_overview("actor:U9")
        self.assertEqual(status, 200)
        self.assertEqual(overview_after["approvals"]["partiallyApproved"], 0)
        self.assertEqual(
            overview_after["approvals"]["decisions"]["recorded"], 3
        )
        self.assertEqual(overview_after["approvals"]["decisions"]["total"], 2)
        choices = overview_after["approvals"]["decisions"]["byKindChoice"]
        self.assertEqual(choices["CORRECTION:CORRECT"], 1)
        self.assertEqual(choices["CORRECTION:CANCEL"], 1)
        self.assertEqual(overview_after["approvals"]["pending"], 0)
        self.assertEqual(overview_after["projectPendingApprovals"], 0)
        self.assertEqual(overview_after["queue"], [])
        self.assertEqual(
            overview_after["approvals"]["waitSeconds"]["sampleCount"], 2
        )
        self.assertGreaterEqual(
            overview_after["approvals"]["waitSeconds"]["avg"], 0
        )
