"""Overview for WebClientTests."""

import json

from services.coordinator.tests.helpers import correction_bound_facts, p2_request

from .fixtures import http_request


class OverviewCases:
    def test_api_proxy_dev_overview_metrics_and_actionable_queue(self):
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
            status, body = self.hold_via_proxy(task_id=task_id, expected_rev="3")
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

        # task-1: custom non-maker (creator-actionable); task-2: maker-checker.
        status, created1 = create_task({}, "overview-plain-1", "ui-task:overview-plain-1")
        self.assertEqual(status, 201)
        status, created2 = create_task(
            {"approvalPolicy": {"makerChecker": True}},
            "overview-mc-1",
            "ui-task:overview-mc-1:maker-checker:required",
        )
        self.assertEqual(status, 201)
        approval1 = prepare_approval("task-1", created1["commandId"], "approval-open-ov-1")
        approval2 = prepare_approval("task-2", created2["commandId"], "approval-open-ov-2")
        self.assertEqual(approval1["approvalId"], "approval-1")
        self.assertEqual(approval2["approvalId"], "approval-2")

        def counts():
            return tuple(
                self.store.query_one(f"SELECT COUNT(*) AS n FROM {table}")["n"]
                for table in ("tasks", "approvals", "outbox", "idempotency_keys")
            )

        before = counts()
        status, overview = self.json_request(
            "GET",
            "/api/v1/projects/P9/overview",
            headers={
                "X-Actor": "actor:U7",
                "X-Node-Id": "N3",
                "X-Node-Token": "spoofed-node-token",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(overview["schemaVersion"], "1")
        self.assertEqual(overview["projectId"], "P9")
        self.assertIn("generatedAt", overview)
        self.assertEqual(
            overview["access"],
            {"canApproveMakerChecker": True, "projectScopedRole": None},
        )
        self.assertEqual(overview["tasks"]["total"], 2)
        self.assertEqual(overview["tasks"]["issueLinked"], 0)
        self.assertEqual(
            set(overview["tasks"]["byPhase"]),
            {
                "QUEUED",
                "PREPARING",
                "RUNNING",
                "HOLDING",
                "WAITING_DECISION",
                "CORRECTING",
                "VERIFYING",
                "AWAITING_ACCEPTANCE",
                "DONE",
                "BLOCKED",
                "STOPPING",
                "CANCELLED",
                "FAILED",
            },
        )
        self.assertEqual(overview["tasks"]["byPhase"]["WAITING_DECISION"], 2)
        self.assertEqual(overview["tasks"]["makerCheckerRequired"], 1)
        self.assertGreaterEqual(overview["tasks"]["last24h"], 2)
        self.assertIsInstance(overview["tasks"]["scenarioUsage"], list)
        self.assertEqual(overview["approvals"]["total"], 2)
        self.assertEqual(overview["approvals"]["pending"], 2)
        self.assertEqual(overview["approvals"]["pendingMakerChecker"], 1)
        self.assertEqual(overview["approvals"]["byState"]["PENDING"], 2)
        self.assertEqual(overview["approvals"]["byKind"]["CORRECTION"], 2)
        self.assertIsInstance(overview["approvals"]["oldestPendingAgeSeconds"], (int, float))
        self.assertIsInstance(overview["approvals"]["avgPendingAgeSeconds"], (int, float))
        self.assertEqual(overview["approvals"]["decisions"]["total"], 0)
        self.assertEqual(overview["approvals"]["partiallyApproved"], 0)
        self.assertEqual(overview["approvals"]["decisions"]["recorded"], 0)
        self.assertEqual(overview["approvals"]["waitSeconds"]["sampleCount"], 0)
        self.assertIsNone(overview["approvals"]["waitSeconds"]["avg"])
        self.assertEqual(overview["projectPendingApprovals"], 2)
        self.assertEqual(overview["queueLimit"], 20)
        self.assertFalse(overview["queueTruncated"])
        self.assertEqual(
            set(overview["nodes"]), {"total", "online", "offline", "items", "truncated"}
        )
        self.assertIn("commands", overview["controls"])
        self.assertIn("steer", overview["controls"])
        self.assertIn("takeovers", overview["controls"])
        self.assertEqual(
            set(overview["notifications"]),
            {"total", "deliveriesByStatus"},
        )
        self.assertEqual(
            set(overview["notifications"]["deliveriesByStatus"]),
            {"PENDING", "RETRY", "SENT", "FAILED"},
        )
        self.assertEqual(
            set(overview["evidence"]),
            {"contextManifests", "evidenceBundles", "handoffs"},
        )
        self.assertEqual(set(overview["audit"]), {"outboxEvents"})

        queue_keys = {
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
        }
        # Creator queue: own non-maker approval only; maker item excluded (self).
        self.assertEqual(len(overview["queue"]), 1)
        self.assertEqual(set(overview["queue"][0]), queue_keys)
        item = overview["queue"][0]
        self.assertEqual(item["approvalId"], "approval-1")
        self.assertEqual(item["taskId"], "task-1")
        self.assertEqual(item["kind"], "CORRECTION")
        self.assertEqual(item["state"], "PENDING")
        self.assertEqual(item["creator"], "actor:U7")
        self.assertEqual(item["phase"], "WAITING_DECISION")
        self.assertFalse(item["makerCheckerRequired"])
        self.assertEqual(item["requiredApprovals"], 1)
        self.assertEqual(item["decisionCount"], 0)
        self.assertEqual(item["approvalsRemaining"], 1)
        self.assertIsNone(item["issueOrigin"])
        self.assertIsNone(item["scenarioPackId"])
        self.assertIsInstance(item["remainingSeconds"], int)
        self.assertIsInstance(item["ageSeconds"], int)

        # Non-creator dev actor sees the maker-checker item, not the creator's
        # non-maker item (dev is permissive for maker-checker decisions).
        status, overview_u8 = self.json_request(
            "GET",
            "/api/v1/projects/P9/overview",
            headers={"X-Actor": "actor:U8"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            overview_u8["access"],
            {"canApproveMakerChecker": True, "projectScopedRole": None},
        )
        self.assertEqual(
            [entry["approvalId"] for entry in overview_u8["queue"]],
            ["approval-2"],
        )
        self.assertTrue(overview_u8["queue"][0]["makerCheckerRequired"])

        # In dev mode any non-creator may decide maker-checker approvals, so
        # an unrelated non-creator sees the maker item (but not the creator's
        # non-maker approval); dev is not a security boundary.
        status, overview_u9 = self.json_request(
            "GET",
            "/api/v1/projects/P9/overview",
            headers={"X-Actor": "actor:U9"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [entry["approvalId"] for entry in overview_u9["queue"]],
            ["approval-2"],
        )
        self.assertEqual(overview_u9["projectPendingApprovals"], 2)

        # Authorized project without data returns zeros (no 404).
        status, empty = self.json_request(
            "GET",
            "/api/v1/projects/P10/overview",
            headers={"X-Actor": "actor:U7"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(empty["projectId"], "P10")
        self.assertEqual(empty["tasks"]["total"], 0)
        self.assertEqual(empty["approvals"]["total"], 0)
        self.assertEqual(empty["queue"], [])
        self.assertEqual(empty["projectPendingApprovals"], 0)
        self.assertEqual(counts(), before)

        # Read-only response contains no goals, boundFacts, reasons or previews.
        serialized = json.dumps(
            {"u7": overview, "u8": overview_u8, "u9": overview_u9}
        )
        for forbidden in (
            "instructionRef",
            "boundFacts",
            "preview",
            "replacementPlanDigest",
            "allowedChoiceSet",
            '"reason"',
            "allow",
            "deny",
        ):
            self.assertNotIn(forbidden, serialized)

        # GET-only and user-only at the coordinator; overview reads wrote nothing.
        coord_host, coord_port = self.coordinator.server_address[:2]
        coord_base = f"http://{coord_host}:{coord_port}"
        for method in ("POST", "PUT"):
            status, _, payload = http_request(
                coord_base,
                method,
                "/v1/projects/P9/overview",
                body={},
                headers={"X-Actor": "actor:U7", "Content-Type": "application/json"},
            )
            self.assertEqual(status, 405, method)
            self.assertEqual(json.loads(payload)["code"], "METHOD_NOT_ALLOWED")
        for method in ("POST", "PUT"):
            status, _ = self.json_request(
                method,
                "/api/v1/projects/P9/overview",
                body={},
                headers={**base_headers, "Idempotency-Key": f"overview-{method}"},
            )
            self.assertEqual(status, 405, method)
        for path in (
            "/api/v1/projects/P9/overview/extra",
            "/api/v1/projects/P9/overview%2Fextra",
        ):
            status, _ = self.json_request("GET", path, headers={"X-Actor": "actor:U7"})
            self.assertIn(status, (403, 404))
        status, _, payload = http_request(
            coord_base,
            "GET",
            "/v1/projects/P9/overview",
            headers={"X-Node-Id": "N3"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(payload)["code"], "NODE_FORBIDDEN")
        status, _, payload = http_request(
            coord_base, "GET", "/v1/projects/P9/overview"
        )
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(payload)["code"], "UNAUTHENTICATED")

        # Decide the creator-actionable non-maker approval, then verify decision
        # and wait metrics plus the updated queue.
        status, task1 = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(status, 200)
        pending = task1["approvals"][0]
        status, decision = self.json_request(
            "POST",
            "/api/v1/approvals/approval-1/decisions",
            body={
                "choice": "CORRECT",
                "expectedTaskRev": pending["taskRev"],
                "expectedApprovalRev": pending["approvalRev"],
                "boundDigest": pending["boundDigest"],
            },
            headers={**base_headers, "Idempotency-Key": "ui-decision:approval-1:CORRECT:1:5"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(decision["taskPhase"], "CORRECTING")
        status, after = self.json_request(
            "GET",
            "/api/v1/projects/P9/overview",
            headers={"X-Actor": "actor:U7"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(after["approvals"]["pending"], 1)
        self.assertEqual(after["approvals"]["pendingMakerChecker"], 1)
        self.assertEqual(after["approvals"]["decisions"]["total"], 1)
        self.assertEqual(after["approvals"]["partiallyApproved"], 0)
        self.assertEqual(after["approvals"]["decisions"]["recorded"], 1)
        choices = after["approvals"]["decisions"]["byKindChoice"]
        self.assertEqual(choices["CORRECTION:CORRECT"], 1)
        self.assertEqual(choices.get("CORRECTION:REPLAN", 0), 0)
        self.assertEqual(after["approvals"]["waitSeconds"]["sampleCount"], 1)
        self.assertIsNotNone(after["approvals"]["waitSeconds"]["avg"])
        self.assertIsNotNone(after["approvals"]["waitSeconds"]["median"])
        self.assertEqual(
            set(after["approvals"]["waitSeconds"]["byKind"]),
            {"CORRECTION", "FINAL"},
        )
        self.assertEqual(after["projectPendingApprovals"], 1)
        self.assertEqual(after["queue"], [])


    def test_api_proxy_dev_maker_checker_and_approver_flow(self):
        base_headers = {
            "Content-Type": "application/json",
            "X-Actor": "actor:U7",
        }

        def create_task(body_extra, client_task_id, key):
            payload = p2_request()
            payload["clientTaskId"] = client_task_id
            payload.update(body_extra)
            return self.json_request(
                "POST",
                "/api/v1/tasks",
                body=payload,
                headers={**base_headers, "Idempotency-Key": key},
            )

        def open_correction_approval(task_id, command_id, key_suffix):
            claimed = self.claim_and_apply(command_id)
            status, body = self.hold_via_proxy(task_id=task_id, expected_rev="3")
            self.assertEqual(status, 200)
            expires_at = "2026-12-22T09:15:00Z"
            status, approval = self.json_request(
                "POST",
                f"/api/v1/runs/{claimed.run_id}/approvals",
                body={
                    "kind": "CORRECTION",
                    "decisionRef": "D1",
                    "expectedTaskRev": "4",
                    "boundFacts": correction_bound_facts(
                        claimed.run_id,
                        task_id=task_id,
                        expires_at=expires_at,
                    ),
                    "choices": [
                        "CORRECT",
                        "REPLAN",
                        "REQUEST_REVISION",
                        "CANCEL",
                    ],
                    "expiresAt": expires_at,
                },
                headers={
                    "Content-Type": "application/json",
                    "Idempotency-Key": f"ui-approval-open-{key_suffix}",
                },
            )
            self.assertEqual(status, 201, approval)
            return approval

        # Custom maker-checker task: Q1 + list policy fields.
        maker_key = "ui-task:mc-custom-1:maker-checker:required"
        status, created = create_task(
            {"approvalPolicy": {"makerChecker": True}},
            "mc-custom-1",
            maker_key,
        )
        self.assertEqual(status, 201)
        created_body = created
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(status, 200)
        task = task
        self.assertEqual(
            task["approvalPolicy"],
            {
                "correction": "required",
                "final": "required",
                "makerChecker": True,
                "requiredApprovals": 1,
            },
        )
        status, listing = self.json_request(
            "GET", "/api/v1/tasks?projectId=P9&creator=actor%3AU7&limit=20",
            headers={"X-Actor": "actor:U7"},
        )
        self.assertEqual(status, 200)
        by_task = {item["taskId"]: item for item in listing["items"]}
        self.assertTrue(by_task["task-1"]["makerCheckerRequired"])
        self.assertEqual(by_task["task-1"]["creator"], "actor:U7")

        # Replay same key/payload; changed policy with same key -> KEY_REUSED.
        status, replay = create_task(
            {"approvalPolicy": {"makerChecker": True}},
            "mc-custom-1",
            maker_key,
        )
        self.assertEqual(status, 201)
        self.assertEqual(replay, created_body)
        status, error = create_task({}, "mc-custom-1", maker_key)
        self.assertEqual(status, 409)
        self.assertEqual(error["code"], "KEY_REUSED")

        # Strict approvalPolicy validation and scenario policy conflicts.
        for bad_policy in (
            {},
            {"makerChecker": "true"},
            {"makerChecker": True, "extra": 1},
            "yes",
        ):
            with self.subTest(bad_policy=bad_policy):
                status, error = create_task(
                    {"approvalPolicy": bad_policy},
                    "mc-bad-policy",
                    "ui-task:mc-bad-policy",
                )
                self.assertEqual(status, 400)
                self.assertEqual(error["code"], "INVALID_REQUEST")
        status, error = create_task(
            {
                "scenarioPackId": "frontend-change",
                "approvalPolicy": {"makerChecker": True},
            },
            "mc-conflict-1",
            "ui-task:mc-conflict-1:frontend-change:1.0.0",
        )
        self.assertEqual(status, 409)
        self.assertEqual(error["code"], "APPROVAL_POLICY_CONFLICT")
        status, error = create_task(
            {
                "scenarioPackId": "frontend-change",
                "approvalPolicy": {"makerChecker": False},
            },
            "mc-conflict-2",
            "ui-task:mc-conflict-2:frontend-change:1.0.0",
        )
        # Matching override is accepted by the coordinator (web never sends it).
        self.assertEqual(status, 201)
        matching = error
        status, task = self.json_request(
            "GET", f"/api/v1/tasks/{matching['taskId']}"
        )
        self.assertEqual(status, 200)
        task = task
        self.assertFalse(task["approvalPolicy"]["makerChecker"])
        self.assertEqual(task["scenarioPack"]["id"], "frontend-change")

        # Scenario packs carry maker-checker from the pack, with no override.
        status, created = create_task(
            {"scenarioPackId": "controlled-fix"},
            "mc-scenario-1",
            "ui-task:mc-scenario-1:controlled-fix:1.0.0",
        )
        self.assertEqual(status, 201)
        controlled_id = created["taskId"]
        status, task = self.json_request(
            "GET", f"/api/v1/tasks/{controlled_id}"
        )
        self.assertEqual(status, 200)
        task = task
        self.assertTrue(task["approvalPolicy"]["makerChecker"])
        self.assertEqual(task["scenarioPack"]["id"], "controlled-fix")
        status, created = create_task(
            {"scenarioPackId": "read-only-query"},
            "mc-scenario-2",
            "ui-task:mc-scenario-2:read-only-query:1.0.0",
        )
        self.assertEqual(status, 201)
        read_only_id = created["taskId"]
        status, task = self.json_request(
            "GET", f"/api/v1/tasks/{read_only_id}"
        )
        self.assertEqual(status, 200)
        self.assertFalse(task["approvalPolicy"]["makerChecker"])

        # Maker-checker CORRECTION flow: creator cannot self-approve; a second
        # dev actor can decide and is recorded as actor/decidedBy.
        approval = open_correction_approval(
            "task-1", created_body["commandId"], "maker-1"
        )
        approval_id = approval["approvalId"]
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(status, 200)
        task = task
        pending = task["approvals"][0]
        self.assertEqual(pending["state"], "PENDING")
        decision_body = {
            "choice": "CORRECT",
            "expectedTaskRev": pending["taskRev"],
            "expectedApprovalRev": pending["approvalRev"],
            "boundDigest": pending["boundDigest"],
            "reason": "reviewed by second actor",
        }
        self_key = f"ui-decision:{approval_id}:CORRECT:1:5"
        status, error = self.json_request(
            "POST",
            f"/api/v1/approvals/{approval_id}/decisions",
            body=decision_body,
            headers={**base_headers, "Idempotency-Key": self_key},
        )
        self.assertEqual(status, 403)
        self.assertEqual(error["code"], "SELF_APPROVAL_FORBIDDEN")
        self.assertIn("different approver", error["message"])
        for method, path in (
            ("GET", f"/api/v1/approvals/{approval_id}"),
            ("GET", "/api/v1/tasks/task-1"),
        ):
            status, body = self.json_request(method, path)
            self.assertEqual(status, 200)
            if method == "GET" and path.endswith("/approvals/" + approval_id):
                self.assertEqual(body["state"], "PENDING")
        status, decision = self.json_request(
            "POST",
            f"/api/v1/approvals/{approval_id}/decisions",
            body=decision_body,
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": self_key,
                "X-Actor": "actor:U8",
            },
        )
        self.assertEqual(status, 200)
        decision = decision
        self.assertEqual(decision["taskPhase"], "CORRECTING")
        self.assertEqual(decision["taskRev"], "6")
        status, view = self.json_request(
            "GET", f"/api/v1/approvals/{approval_id}",
            headers={"X-Actor": "actor:U8"},
        )
        self.assertEqual(status, 200)
        view = view
        self.assertEqual(view["state"], "DECIDED")
        self.assertEqual(view["choice"], "CORRECT")
        self.assertEqual(view["actor"], "actor:U8")
        self.assertEqual(view["decidedBy"], "actor:U8")

        # Non-maker custom task: non-creator still gets FORBIDDEN; creator can
        # decide with the existing payload/idempotency shape.
        status, created_plain = create_task(
            {}, "mc-custom-2", "ui-task:mc-custom-2"
        )
        self.assertEqual(status, 201)
        plain = created_plain
        plain_approval = open_correction_approval(
            plain["taskId"], plain["commandId"], "plain-1"
        )
        status, plain_task = self.json_request(
            "GET", f"/api/v1/tasks/{plain['taskId']}"
        )
        plain_pending = plain_task["approvals"][0]
        self.assertFalse(
            plain_task["approvalPolicy"]["makerChecker"]
        )
        plain_body = {
            "choice": "CORRECT",
            "expectedTaskRev": plain_pending["taskRev"],
            "expectedApprovalRev": plain_pending["approvalRev"],
            "boundDigest": plain_pending["boundDigest"],
        }
        plain_key = (
            f"ui-decision:{plain_approval['approvalId']}:CORRECT:1:5"
        )
        status, error = self.json_request(
            "POST",
            f"/api/v1/approvals/{plain_approval['approvalId']}/decisions",
            body=plain_body,
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": plain_key,
                "X-Actor": "actor:U8",
            },
        )
        self.assertEqual(status, 403)
        self.assertEqual(error["code"], "FORBIDDEN")
        status, body = self.json_request(
            "POST",
            f"/api/v1/approvals/{plain_approval['approvalId']}/decisions",
            body=plain_body,
            headers={**base_headers, "Idempotency-Key": plain_key},
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["taskPhase"], "CORRECTING")
