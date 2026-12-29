"""Trusted approvals for TrustedIdentityIntegrationTests."""

import json

from services.coordinator.tests.helpers import correction_bound_facts, p2_request

from .fixtures import create_issue_task, http_request, prepare_issue_correction_approval


class TrustedApprovalCases:
    def test_trusted_issue_origin_pass_through_approver_flow_and_no_webhook_route(self):
        service, base_url = self._start_stack(enforce_device_scope=True)

        def trusted(subject, *, roles=None, projects="P9"):
            headers = {
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": projects,
                "Content-Type": "application/json",
            }
            if roles is not None:
                headers["X-Authenticated-Roles"] = roles
            return headers

        u7 = trusted("actor:U7")
        u8 = trusted("actor:U8", roles="approver")
        u9 = trusted("actor:U9", roles="approver")
        created = create_issue_task(
            service,
            repo="octo/demo",
            issue_number=7,
            title="Trusted issue <b>title</b>",
            author="alice",
        )
        self.assertEqual(created["taskId"], "task-1")
        approval = prepare_issue_correction_approval(
            service,
            task_id="task-1",
            command_id=created["commandId"],
            approval_key="trusted-issue-approval-1",
        )
        self.assertEqual(approval["approvalId"], "approval-1")
        expected_origin = {
            "provider": "github",
            "repo": "octo/demo",
            "issueNumber": 7,
            "issueUrl": "https://github.com/octo/demo/issues/7",
            "title": "Trusted issue <b>title</b>",
            "author": "alice",
        }

        # Q1/Q2 pass-through for trusted approvers (creator is `github:...`).
        for headers in (u8, u9):
            status, _, payload = http_request(
                base_url, "GET", "/api/v1/tasks/task-1", headers=headers
            )
            self.assertEqual(status, 200)
            task = json.loads(payload)
            self.assertEqual(task["issueOrigin"], expected_origin)
            self.assertEqual(set(task["issueOrigin"]), {
                "provider",
                "repo",
                "issueNumber",
                "issueUrl",
                "title",
                "author",
            })
            self.assertEqual(task["creator"], "github:octo/demo#7")
            self.assertEqual(task["approvalPolicy"]["requiredApprovals"], 2)
            self.assertEqual(task["scenarioPack"]["id"], "dual-approval")
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?projectId=P9&limit=20",
            headers=u8,
        )
        self.assertEqual(status, 200)
        items = json.loads(payload)["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["issueOrigin"], expected_origin)
        self.assertEqual(items[0]["taskId"], "task-1")
        self.assertEqual(items[0]["creator"], "github:octo/demo#7")

        # Q8 overview: issueLinked + queue issueOrigin; approver queue unchanged.
        status, _, payload = http_request(
            base_url, "GET", "/api/v1/projects/P9/overview", headers=u8
        )
        self.assertEqual(status, 200)
        overview = json.loads(payload)
        self.assertEqual(overview["tasks"]["total"], 1)
        self.assertEqual(overview["tasks"]["issueLinked"], 1)
        self.assertEqual(len(overview["queue"]), 1)
        queue_item = overview["queue"][0]
        self.assertEqual(queue_item["approvalId"], "approval-1")
        self.assertEqual(queue_item["issueOrigin"], expected_origin)
        self.assertEqual(queue_item["creator"], "github:octo/demo#7")
        status, _, payload = http_request(
            base_url, "GET", "/api/v1/projects/P9/overview", headers=u7
        )
        # Project-claim readers get overview aggregates (issue tasks included),
        # while Q1 reads are limited to the task creator/approvers.
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["tasks"]["issueLinked"], 1)

        # Approvers (not the `github:` creator) decide the quorum; a non-approver
        # project member is unauthorized; issueOrigin persists afterwards.
        status, _, payload = http_request(
            base_url, "GET", "/api/v1/tasks/task-1", headers=u8
        )
        pending = json.loads(payload)["approvals"][0]
        partial_body = {
            "choice": "CORRECT",
            "expectedTaskRev": pending["taskRev"],
            "expectedApprovalRev": pending["approvalRev"],
            "boundDigest": pending["boundDigest"],
        }
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/approvals/approval-1/decisions",
            body=partial_body,
            headers={
                **u7,
                "Idempotency-Key": "ui-decision:approval-1:CORRECT:1:5:u7",
            },
        )
        self.assertEqual(status, 403)
        self.assertEqual(
            json.loads(payload)["code"], "APPROVER_NOT_AUTHORIZED"
        )
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/approvals/approval-1/decisions",
            body=partial_body,
            headers={
                **u8,
                "Idempotency-Key": "ui-decision:approval-1:CORRECT:1:5",
            },
        )
        self.assertEqual(status, 200, payload)
        partial = json.loads(payload)
        self.assertEqual(partial["approvalState"], "PENDING")
        status, _, payload = http_request(
            base_url, "GET", "/api/v1/tasks/task-1", headers=u8
        )
        self.assertEqual(json.loads(payload)["issueOrigin"], expected_origin)
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/projects/P9/overview",
            headers=u9,
        )
        self.assertEqual(status, 200)
        overview_partial = json.loads(payload)
        self.assertEqual(overview_partial["tasks"]["issueLinked"], 1)
        self.assertEqual(
            overview_partial["queue"][0]["issueOrigin"], expected_origin
        )
        self.assertEqual(overview_partial["queue"][0]["decisionCount"], 1)
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/approvals/approval-1/decisions",
            body={**partial_body, "expectedApprovalRev": "2"},
            headers={
                **u9,
                "Idempotency-Key": "ui-decision:approval-1:CORRECT:2:5",
            },
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual(json.loads(payload)["approvalState"], "DECIDED")
        status, _, payload = http_request(
            base_url, "GET", "/api/v1/tasks/task-1", headers=u9
        )
        decided = json.loads(payload)
        self.assertEqual(decided["issueOrigin"], expected_origin)
        self.assertEqual(decided["creator"], "github:octo/demo#7")
        self.assertEqual(decided["approvals"][0]["actor"], "actor:U9")
        self.assertEqual(
            [entry["actor"] for entry in decided["approvals"][0]["decisions"]],
            ["actor:U8", "actor:U9"],
        )
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/projects/P9/overview",
            headers=u8,
        )
        self.assertEqual(status, 200)
        overview_done = json.loads(payload)
        self.assertEqual(overview_done["tasks"]["issueLinked"], 1)
        self.assertEqual(overview_done["tasks"]["total"], 1)
        self.assertEqual(overview_done["approvals"]["pending"], 0)
        self.assertEqual(overview_done["queue"], [])

        # No webhook route at the web layer: trusted allowlist blocks the
        # coordinator's public integration path (GET/POST/extra) before any
        # upstream call; web never handles HMAC/credentials.
        for method in ("GET", "POST"):
            for path in (
                "/api/v1/integrations/github/issues",
                "/api/v1/integrations/github/issues/extra",
                "/api/v1/integrations/github",
            ):
                status, headers, payload = http_request(
                    base_url,
                    method,
                    path,
                    headers=u7,
                    body={} if method == "POST" else None,
                )
                self.assertEqual(status, 403, f"{method} {path}")
                self.assertEqual(headers["cache-control"], "no-store")
                self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")
        # Existing reads remain unchanged after the blocked integration probes.
        status, _, payload = http_request(
            base_url, "GET", "/api/v1/health", headers=u7
        )
        self.assertEqual(status, 200)
        status, _, payload = http_request(
            base_url, "GET", "/api/v1/tasks/task-1", headers=u8
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["issueOrigin"], expected_origin)


    def test_trusted_quorum_approvers_partial_final_duplicate_and_overview(self):
        service, base_url = self._start_stack(enforce_device_scope=True)
        expires_at = "2026-12-22T09:15:00Z"

        def trusted(subject, *, roles=None, projects="P9"):
            headers = {
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": projects,
                "Content-Type": "application/json",
            }
            if roles is not None:
                headers["X-Authenticated-Roles"] = roles
            return headers

        def create_task(headers, client_task_id, key, extras=None):
            body = p2_request()
            body["clientTaskId"] = client_task_id
            body.update(extras or {})
            status, _, payload = http_request(
                base_url,
                "POST",
                "/api/v1/tasks",
                body=body,
                headers={**headers, "Idempotency-Key": key},
            )
            return status, json.loads(payload)

        def open_correction(task_id, command_id, key_suffix):
            claimed = service.claim_command(
                command_id, node_id="N3", capability_ref="K1"
            )
            service.submit_receipt(
                command_id,
                run_id=claimed.run_id,
                epoch=claimed.epoch,
                receipt_seq="1",
                status="APPLIED",
            )
            status, _, payload = http_request(
                base_url,
                "POST",
                f"/api/v1/tasks/{task_id}/hold",
                body={"expectedTaskRev": "3", "reason": "manual policy hold"},
                headers={
                    **trusted("actor:U7"),
                    "Idempotency-Key": f"ui-hold:{task_id}:3",
                },
            )
            self.assertEqual(status, 200, payload)
            return service.open_approval(
                run_id=claimed.run_id,
                kind="CORRECTION",
                decision_ref="D1",
                expected_task_rev=4,
                bound_facts=correction_bound_facts(
                    claimed.run_id, task_id=task_id, expires_at=expires_at
                ),
                choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
                expires_at=expires_at,
                idempotency_key=f"approval-open-{key_suffix}",
            )

        u7 = trusted("actor:U7")
        u8 = trusted("actor:U8", roles="approver")
        u9 = trusted("actor:U9", roles="approver")
        u10 = trusted("actor:U10")

        # task-1 from the dual-approval pack (quorum 2); task-2 custom quorum 2.
        status, created1 = create_task(
            u7,
            "trusted-q-dual",
            "ui-task:trusted-q-dual:dual-approval:1.0.0",
            {"scenarioPackId": "dual-approval"},
        )
        self.assertEqual(status, 201, created1)
        status, created2 = create_task(
            u7,
            "trusted-q-custom",
            "ui-task:trusted-q-custom:maker-checker:required:approvals:2",
            {"approvalPolicy": {"makerChecker": True, "requiredApprovals": 2}},
        )
        self.assertEqual(status, 201, created2)
        status, _, task1 = http_request(
            base_url, "GET", "/api/v1/tasks/task-1", headers=u7
        )
        self.assertEqual(status, 200)
        task1_body = json.loads(task1)
        self.assertEqual(task1_body["scenarioPack"]["id"], "dual-approval")
        self.assertEqual(
            task1_body["approvalPolicy"],
            {
                "correction": "required",
                "final": "required",
                "makerChecker": True,
                "requiredApprovals": 2,
            },
        )
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?projectId=P9&creator=actor%3AU7&limit=20",
            headers=u7,
        )
        self.assertEqual(status, 200)
        items = {
            item["taskId"]: item for item in json.loads(payload)["items"]
        }
        self.assertEqual(items["task-1"]["requiredApprovals"], 2)
        self.assertEqual(items["task-2"]["requiredApprovals"], 2)
        self.assertTrue(items["task-1"]["makerCheckerRequired"])

        approval1 = open_correction("task-1", created1["commandId"], "tq-1")
        approval2 = open_correction("task-2", created2["commandId"], "tq-2")
        self.assertEqual(approval1["approvalId"], "approval-1")
        self.assertEqual(approval2["approvalId"], "approval-2")

        def overview(headers):
            status, _, payload = http_request(
                base_url, "GET", "/api/v1/projects/P9/overview", headers=headers
            )
            return status, json.loads(payload)

        # Initial overview: both maker-checker quorum approvals pending; creator
        # queue empty; approvers see both rows.
        status, overview_u9 = overview(u9)
        self.assertEqual(status, 200)
        self.assertEqual(overview_u9["approvals"]["pending"], 2)
        self.assertEqual(overview_u9["approvals"]["partiallyApproved"], 0)
        self.assertEqual(overview_u9["approvals"]["decisions"]["recorded"], 0)
        self.assertEqual(
            sorted(item["approvalId"] for item in overview_u9["queue"]),
            ["approval-1", "approval-2"],
        )
        for item in overview_u9["queue"]:
            self.assertEqual(item["requiredApprovals"], 2)
            self.assertEqual(item["decisionCount"], 0)
            self.assertEqual(item["approvalsRemaining"], 2)
        status, overview_u7 = overview(u7)
        self.assertEqual(status, 200)
        self.assertEqual(overview_u7["queue"], [])

        # U8 records the first CORRECT (partial PENDING).
        status, _, task1_payload = http_request(
            base_url, "GET", "/api/v1/tasks/task-1", headers=u7
        )
        pending = json.loads(task1_payload)["approvals"][0]
        partial_body = {
            "choice": "CORRECT",
            "expectedTaskRev": pending["taskRev"],
            "expectedApprovalRev": pending["approvalRev"],
            "boundDigest": pending["boundDigest"],
        }
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/approvals/approval-1/decisions",
            body=partial_body,
            headers={
                **u8,
                "Idempotency-Key": "ui-decision:approval-1:CORRECT:1:5",
            },
        )
        self.assertEqual(status, 200, payload)
        partial = json.loads(payload)
        self.assertEqual(partial["approvalState"], "PENDING")
        self.assertEqual(partial["requiredApprovals"], 2)
        self.assertEqual(partial["decisionCount"], 1)
        self.assertEqual(partial["approvalsRemaining"], 1)
        self.assertEqual(partial["taskRev"], "5")
        self.assertEqual(partial["taskPhase"], "WAITING_DECISION")
        self.assertNotIn("commandId", partial)

        # Same actor/current rev/new key -> APPROVAL_ALREADY_DECIDED; creator ->
        # SELF_APPROVAL_FORBIDDEN; unauthorized non-creator -> APPROVER_NOT_AUTHORIZED.
        duplicate_body = {**partial_body, "expectedApprovalRev": "2"}
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/approvals/approval-1/decisions",
            body=duplicate_body,
            headers={**u8, "Idempotency-Key": "ui-decision:approval-1:CORRECT:2:5:dup"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(
            json.loads(payload)["code"], "APPROVAL_ALREADY_DECIDED"
        )
        self.assertIn(
            "already recorded a decision", json.loads(payload)["message"]
        )
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/approvals/approval-1/decisions",
            body=duplicate_body,
            headers={
                **trusted("actor:U7", roles="approver"),
                "Idempotency-Key": "ui-decision:approval-1:CORRECT:2:5:creator",
            },
        )
        self.assertEqual(status, 403)
        self.assertEqual(
            json.loads(payload)["code"], "SELF_APPROVAL_FORBIDDEN"
        )
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/approvals/approval-1/decisions",
            body=duplicate_body,
            headers={
                **u10,
                "Idempotency-Key": "ui-decision:approval-1:CORRECT:2:5:unauth",
            },
        )
        self.assertEqual(status, 403)
        self.assertEqual(
            json.loads(payload)["code"], "APPROVER_NOT_AUTHORIZED"
        )

        # Overview after partial: U8 (already decided) is excluded; U9 sees the
        # partial row with counts; resolved metrics recorded.
        status, overview_u8_after = overview(u8)
        self.assertNotIn(
            "approval-1",
            [item["approvalId"] for item in overview_u8_after["queue"]],
        )
        status, overview_u9_after = overview(u9)
        u9_items = {
            item["approvalId"]: item for item in overview_u9_after["queue"]
        }
        self.assertIn("approval-1", u9_items)
        self.assertEqual(u9_items["approval-1"]["decisionCount"], 1)
        self.assertEqual(u9_items["approval-1"]["approvalsRemaining"], 1)
        self.assertEqual(u9_items["approval-1"]["requiredApprovals"], 2)
        self.assertEqual(overview_u9_after["approvals"]["partiallyApproved"], 1)
        self.assertEqual(
            overview_u9_after["approvals"]["decisions"]["recorded"], 1
        )

        # U9 completes the quorum -> DECIDED with final actor U9.
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/approvals/approval-1/decisions",
            body=duplicate_body,
            headers={
                **u9,
                "Idempotency-Key": "ui-decision:approval-1:CORRECT:2:5",
            },
        )
        self.assertEqual(status, 200, payload)
        final = json.loads(payload)
        self.assertEqual(final["approvalState"], "DECIDED")
        self.assertEqual(final["decisionCount"], 2)
        self.assertEqual(final["approvalsRemaining"], 0)
        self.assertEqual(final["taskPhase"], "CORRECTING")
        self.assertEqual(final["taskRev"], "6")
        self.assertIn("commandId", final)
        status, _, payload = http_request(
            base_url, "GET", "/api/v1/tasks/task-1", headers=u7
        )
        decided = json.loads(payload)["approvals"][0]
        self.assertEqual(decided["actor"], "actor:U9")
        self.assertEqual(decided["decidedBy"], "actor:U9")
        self.assertEqual(decided["choice"], "CORRECT")
        self.assertEqual(
            [item["actor"] for item in decided["decisions"]],
            ["actor:U8", "actor:U9"],
        )

        # Veto task-2 immediately as U8.
        status, _, task2_payload = http_request(
            base_url, "GET", "/api/v1/tasks/task-2", headers=u7
        )
        pending2 = json.loads(task2_payload)["approvals"][0]
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/approvals/approval-2/decisions",
            body={
                "choice": "CANCEL",
                "expectedTaskRev": pending2["taskRev"],
                "expectedApprovalRev": pending2["approvalRev"],
                "boundDigest": pending2["boundDigest"],
            },
            headers={
                **u8,
                "Idempotency-Key": "ui-decision:approval-2:CANCEL:1:5",
            },
        )
        self.assertEqual(status, 200, payload)
        veto = json.loads(payload)
        self.assertEqual(veto["approvalState"], "DECIDED")
        self.assertEqual(veto["decisionCount"], 1)
        self.assertEqual(veto["approvalsRemaining"], 0)
        self.assertEqual(veto["taskPhase"], "STOPPING")

        # Final overview: decisions recorded/choices/wait metrics updated;
        # no partial rows, no pending approvals, empty queues.
        status, overview_final = overview(u9)
        self.assertEqual(status, 200)
        self.assertEqual(overview_final["approvals"]["pending"], 0)
        self.assertEqual(overview_final["approvals"]["partiallyApproved"], 0)
        self.assertEqual(
            overview_final["approvals"]["decisions"]["recorded"], 3
        )
        self.assertEqual(overview_final["approvals"]["decisions"]["total"], 2)
        self.assertEqual(
            overview_final["approvals"]["decisions"]["makerCheckerDecided"], 2
        )
        choices = overview_final["approvals"]["decisions"]["byKindChoice"]
        self.assertEqual(choices["CORRECTION:CORRECT"], 1)
        self.assertEqual(choices["CORRECTION:CANCEL"], 1)
        self.assertEqual(overview_final["queue"], [])
        self.assertEqual(overview_final["projectPendingApprovals"], 0)
        self.assertEqual(
            overview_final["approvals"]["waitSeconds"]["sampleCount"], 2
        )
        # No goal/boundFacts/reason leakage in overview or partial responses.
        serialized = json.dumps(
            {"overview": overview_final, "partial": partial, "final": final}
        )
        for forbidden in (
            "instructionRef",
            "boundFacts",
            "preview",
            '"reason"',
            "replacementPlanDigest",
        ):
            self.assertNotIn(forbidden, serialized)
