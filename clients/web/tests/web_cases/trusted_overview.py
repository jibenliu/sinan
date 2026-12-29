"""Trusted overview for TrustedIdentityIntegrationTests."""

import json

from services.coordinator.tests.helpers import correction_bound_facts, p2_request

from .fixtures import http_request


class TrustedOverviewCases:
    def test_trusted_overview_allowlist_access_queue_and_maker_checker_metrics(self):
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

        def create_task(
            base,
            headers,
            client_task_id,
            key,
            extras=None,
        ):
            body = p2_request()
            body["clientTaskId"] = client_task_id
            body.update(extras or {})
            status, _, payload = http_request(
                base,
                "POST",
                "/api/v1/tasks",
                body=body,
                headers={**headers, "Idempotency-Key": key},
            )
            return status, json.loads(payload)

        def open_correction(
            svc,
            base,
            task_id,
            command_id,
            key_suffix,
        ):
            claimed = svc.claim_command(
                command_id, node_id="N3", capability_ref="K1"
            )
            svc.submit_receipt(
                command_id,
                run_id=claimed.run_id,
                epoch=claimed.epoch,
                receipt_seq="1",
                status="APPLIED",
            )
            status, _, payload = http_request(
                base,
                "POST",
                f"/api/v1/tasks/{task_id}/hold",
                body={"expectedTaskRev": "3", "reason": "manual policy hold"},
                headers={
                    **trusted("actor:U7"),
                    "Idempotency-Key": f"ui-hold:{task_id}:3",
                },
            )
            self.assertEqual(status, 200, payload)
            return svc.open_approval(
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
        status, created1 = create_task(
            base_url, u7, "trusted-ov-plain", "ui-task:trusted-ov-plain"
        )
        self.assertEqual(status, 201)
        status, created2 = create_task(
            base_url,
            u7,
            "trusted-ov-mc",
            "ui-task:trusted-ov-mc:maker-checker:required",
            {"approvalPolicy": {"makerChecker": True}},
        )
        self.assertEqual(status, 201)
        approval1 = open_correction(
            service, base_url, "task-1", created1["commandId"], "ov-trusted-1"
        )
        approval2 = open_correction(
            service, base_url, "task-2", created2["commandId"], "ov-trusted-2"
        )
        self.assertEqual(approval1["approvalId"], "approval-1")
        self.assertEqual(approval2["approvalId"], "approval-2")

        def get_overview(headers, base=base_url, project="P9"):
            status, _, payload = http_request(
                base, "GET", f"/api/v1/projects/{project}/overview", headers=headers
            )
            return status, json.loads(payload) if payload else {}

        # Creator: aggregates plus own non-maker actionable approval; maker item
        # is excluded (creator cannot self-approve), no approver authority.
        status, overview_creator = get_overview(u7)
        self.assertEqual(status, 200)
        self.assertEqual(
            overview_creator["access"],
            {"canApproveMakerChecker": False, "projectScopedRole": None},
        )
        self.assertEqual(overview_creator["tasks"]["total"], 2)
        self.assertEqual(overview_creator["tasks"]["makerCheckerRequired"], 1)
        self.assertEqual(overview_creator["approvals"]["pending"], 2)
        self.assertEqual(overview_creator["approvals"]["pendingMakerChecker"], 1)
        self.assertEqual(overview_creator["projectPendingApprovals"], 2)
        self.assertEqual(
            [entry["approvalId"] for entry in overview_creator["queue"]],
            ["approval-1"],
        )
        self.assertFalse(overview_creator["queue"][0]["makerCheckerRequired"])

        # Global approver: sees the maker-checker item from another creator, not
        # the creator's non-maker item; no project-scoped role string.
        u8_approver = trusted("actor:U8", roles="approver")
        status, overview_approver = get_overview(u8_approver)
        self.assertEqual(status, 200)
        self.assertEqual(
            overview_approver["access"],
            {"canApproveMakerChecker": True, "projectScopedRole": None},
        )
        self.assertEqual(
            [entry["approvalId"] for entry in overview_approver["queue"]],
            ["approval-2"],
        )
        self.assertTrue(
            overview_approver["queue"][0]["makerCheckerRequired"]
        )
        self.assertEqual(overview_approver["queue"][0]["creator"], "actor:U7")

        # Project-scoped approver role is surfaced and authorizes the queue.
        u8_project_approver = trusted("actor:U8", roles="P9:approver")
        status, overview_project = get_overview(u8_project_approver)
        self.assertEqual(status, 200)
        self.assertEqual(
            overview_project["access"],
            {
                "canApproveMakerChecker": True,
                "projectScopedRole": "P9:approver",
            },
        )
        self.assertEqual(
            [entry["approvalId"] for entry in overview_project["queue"]],
            ["approval-2"],
        )

        # Role for a different project does not grant P9 approver authority.
        u8_foreign_role = trusted("actor:U8", roles="P10:approver")
        status, overview_foreign_role = get_overview(u8_foreign_role)
        self.assertEqual(status, 200)
        self.assertEqual(
            overview_foreign_role["access"],
            {"canApproveMakerChecker": False, "projectScopedRole": None},
        )
        self.assertEqual(overview_foreign_role["queue"], [])

        # Unrelated project member gets aggregates but no actionable rows and no
        # approver authority.
        u9 = trusted("actor:U9")
        status, overview_u9 = get_overview(u9)
        self.assertEqual(status, 200)
        self.assertEqual(
            overview_u9["access"],
            {"canApproveMakerChecker": False, "projectScopedRole": None},
        )
        self.assertEqual(overview_u9["queue"], [])
        self.assertEqual(overview_u9["projectPendingApprovals"], 2)

        # Foreign project and invalid project ids are rejected safely.
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/projects/P10/overview",
            headers=u7,
        )
        self.assertEqual(status, 403)
        error = json.loads(payload)
        self.assertEqual(error["code"], "FORBIDDEN")
        self.assertIn(
            "project access is required for the project overview",
            error["message"],
        )
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/projects/-bad/overview",
            headers=u7,
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(payload)["code"], "INVALID_REQUEST")

        # Trusted proxy allowlist: overview is GET-only; writes, extra segments,
        # encoded traversal and unsupported methods never reach the coordinator.
        for method, path in (
            ("POST", "/api/v1/projects/P9/overview"),
            ("PUT", "/api/v1/projects/P9/overview"),
            ("GET", "/api/v1/projects/P9/overview/extra"),
            ("POST", "/api/v1/projects/P9/overview/extra"),
            ("GET", "/api/v1/projects/P9/overview%2Fextra"),
            ("POST", "/api/v1/projects/P9/overview%2Fextra"),
            ("GET", "/api/v1/projects/P9/overview/"),
            ("GET", "/api/v1/projects/P9/nodes/overview"),
            ("POST", "/api/v1/tasks/task-1/overview"),
        ):
            status, headers, payload = http_request(
                base_url,
                method,
                path,
                headers=u7,
                body={} if method in {"POST", "PUT"} else None,
            )
            self.assertEqual(status, 403, f"{method} {path}")
            self.assertEqual(headers["cache-control"], "no-store")
            self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")
        for method in ("DELETE", "PATCH"):
            status, _, _ = http_request(
                base_url,
                method,
                "/api/v1/projects/P9/overview",
                headers=u7,
            )
            self.assertIn(status, {403, 405, 501})

        # Direct coordinator auth/method checks.
        coord_host, coord_port = self.last_coordinator.server_address[:2]
        coord_base = f"http://{coord_host}:{coord_port}"
        status, _, payload = http_request(
            coord_base,
            "GET",
            "/v1/projects/P9/overview",
            headers={"X-Node-Id": "N3", "X-Node-Token": "spoofed-node-token"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(payload)["code"], "NODE_FORBIDDEN")
        status, _, payload = http_request(
            coord_base,
            "GET",
            "/v1/projects/P9/overview",
        )
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(payload)["code"], "UNAUTHENTICATED")
        for method in ("POST", "PUT"):
            status, _, payload = http_request(
                coord_base,
                method,
                "/v1/projects/P9/overview",
                body={},
                headers={"X-Actor": "actor:U7", "Content-Type": "application/json"},
            )
            self.assertEqual(status, 405)
            self.assertEqual(json.loads(payload)["code"], "METHOD_NOT_ALLOWED")

        # No goals, boundFacts, reasons or previews in any overview payload.
        serialized = json.dumps(
            {
                "creator": overview_creator,
                "approver": overview_approver,
                "project": overview_project,
                "foreign": overview_foreign_role,
                "u9": overview_u9,
            }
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

        # Authorized approver decides the maker-checker item; overview metrics
        # and queues update (creator keeps own non-maker item; approver queue
        # empties; decision/wait/maker-checker metrics recorded).
        status, task2 = get_overview(u7)  # still readable while pending
        self.assertEqual(status, 200)
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks/task-2",
            headers=u7,
        )
        pending2 = json.loads(payload)["approvals"][0]
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/approvals/approval-2/decisions",
            body={
                "choice": "CORRECT",
                "expectedTaskRev": pending2["taskRev"],
                "expectedApprovalRev": pending2["approvalRev"],
                "boundDigest": pending2["boundDigest"],
            },
            headers={
                **u8_project_approver,
                "Idempotency-Key": "ui-decision:approval-2:CORRECT:1:5",
            },
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual(json.loads(payload)["taskPhase"], "CORRECTING")
        status, after_approver = get_overview(u8_project_approver)
        self.assertEqual(status, 200)
        self.assertEqual(after_approver["queue"], [])
        self.assertEqual(after_approver["approvals"]["pending"], 1)
        self.assertEqual(after_approver["approvals"]["pendingMakerChecker"], 0)
        self.assertEqual(after_approver["approvals"]["decisions"]["total"], 1)
        self.assertEqual(
            after_approver["approvals"]["decisions"]["makerCheckerDecided"], 1
        )
        self.assertEqual(
            after_approver["approvals"]["waitSeconds"]["sampleCount"], 1
        )
        self.assertIsNotNone(after_approver["approvals"]["waitSeconds"]["avg"])
        self.assertEqual(after_approver["projectPendingApprovals"], 1)
        status, after_creator = get_overview(u7)
        self.assertEqual(status, 200)
        self.assertEqual(
            [entry["approvalId"] for entry in after_creator["queue"]],
            ["approval-1"],
        )
        self.assertEqual(after_creator["approvals"]["pending"], 1)
        self.assertEqual(after_creator["projectPendingApprovals"], 1)

        # Env allowlist fallback: no roles header, yet access.canApproveMakerChecker
        # is true and the maker-checker queue is visible to the allowlisted actor.
        allow_service, allow_base = self._start_stack(
            enforce_device_scope=True,
            approver_subjects="P9:actor:U8",
        )
        status, allow_created = create_task(
            allow_base,
            u7,
            "allow-ov-mc",
            "ui-task:allow-ov-mc:maker-checker:required",
            {"approvalPolicy": {"makerChecker": True}},
        )
        self.assertEqual(status, 201)
        open_correction(
            allow_service,
            allow_base,
            allow_created["taskId"],
            allow_created["commandId"],
            "ov-allow-1",
        )
        status, allow_overview = get_overview(
            trusted("actor:U8"), base=allow_base
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            allow_overview["access"],
            {"canApproveMakerChecker": True, "projectScopedRole": None},
        )
        self.assertEqual(len(allow_overview["queue"]), 1)
        self.assertTrue(allow_overview["queue"][0]["makerCheckerRequired"])


    def test_trusted_maker_checker_roles_approver_queue_and_decision(self):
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

        def get_json(headers, path, base=base_url):
            status, _, payload = http_request(base, "GET", path, headers=headers)
            return status, json.loads(payload) if payload else {}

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
        u7_approver = trusted("actor:U7", roles="approver")
        u8 = trusted("actor:U8")
        u8_approver = trusted("actor:U8", roles="approver")
        u8_no_roles = trusted("actor:U8")
        u8_foreign_role = trusted("actor:U8", roles="P10:approver")

        # U7 creates maker-checker task-1, own non-maker task-3; U8 creates own
        # non-maker task-2.
        status, created = create_task(
            u7,
            "trusted-mc-1",
            "ui-task:trusted-mc-1:maker-checker:required",
            {"approvalPolicy": {"makerChecker": True}},
        )
        self.assertEqual(status, 201)
        cmd1 = created["commandId"]
        status, created_u8 = create_task(
            u8, "trusted-own-1", "ui-task:trusted-own-1"
        )
        self.assertEqual(status, 201)
        status, created_plain = create_task(
            u7, "trusted-plain-1", "ui-task:trusted-plain-1"
        )
        self.assertEqual(status, 201)
        approval = open_correction("task-1", cmd1, "trusted-1")
        approval_id = approval["approvalId"]
        status, maker_task = get_json(u7, "/api/v1/tasks/task-1")
        self.assertEqual(status, 200)
        self.assertTrue(maker_task["approvalPolicy"]["makerChecker"])
        self.assertEqual(maker_task["phase"], "WAITING_DECISION")
        pending = maker_task["approvals"][0]
        decision_body = {
            "choice": "CORRECT",
            "expectedTaskRev": pending["taskRev"],
            "expectedApprovalRev": pending["approvalRev"],
            "boundDigest": pending["boundDigest"],
            "reason": "reviewed by approver",
        }
        decision_key = f"ui-decision:{approval_id}:CORRECT:1:5"

        def decide(headers, key=decision_key):
            return http_request(
                base_url,
                "POST",
                f"/api/v1/approvals/{approval_id}/decisions",
                body=decision_body,
                headers={**headers, "Idempotency-Key": key},
            )

        # Creator cannot self-approve, even with an approver role.
        status, _, payload = decide(u7_approver)
        self.assertEqual(status, 403)
        error = json.loads(payload)
        self.assertEqual(error["code"], "SELF_APPROVAL_FORBIDDEN")
        self.assertIn("different approver", error["message"])
        self.assertEqual(
            get_json(u7, "/api/v1/tasks/task-1")[1]["phase"],
            "WAITING_DECISION",
        )

        # Non-creator without approver authority fails closed.
        status, _, payload = decide(u8_no_roles)
        self.assertEqual(status, 403)
        self.assertEqual(
            json.loads(payload)["code"], "APPROVER_NOT_AUTHORIZED"
        )
        # A project approver role for a different project does not authorize P9.
        status, _, payload = decide(u8_foreign_role)
        self.assertEqual(status, 403)
        self.assertEqual(
            json.loads(payload)["code"], "APPROVER_NOT_AUTHORIZED"
        )
        # Malformed role tokens are forwarded raw by the web proxy and rejected
        # by the coordinator (web does not block API calls on role syntax).
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?limit=50",
            headers=trusted("actor:U8", roles="bad*role"),
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(payload)["code"], "INVALID_ROLES")

        # Approver queue: no creator filter returns own + maker-checker tasks in
        # approver projects; non-maker tasks of others and foreign projects stay
        # hidden/rejected.
        status, queue = get_json(u8_approver, "/api/v1/tasks?limit=50")
        self.assertEqual(status, 200)
        queue_ids = {item["taskId"] for item in queue["items"]}
        self.assertIn("task-1", queue_ids)
        self.assertIn("task-2", queue_ids)
        self.assertNotIn("task-3", queue_ids)
        status, own = get_json(
            u8_approver,
            "/api/v1/tasks?limit=50&creator=actor%3AU8",
        )
        self.assertEqual(status, 200)
        self.assertEqual({item["taskId"] for item in own["items"]}, {"task-2"})
        status, by_creator = get_json(
            u8_approver,
            "/api/v1/tasks?limit=50&creator=actor%3AU7",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            {item["taskId"] for item in by_creator["items"]}, {"task-1"}
        )
        # An authorized approver may filter by another creator; only that
        # creator's maker-checker tasks in approver projects are returned.
        status, by_other = get_json(
            u8_approver,
            "/api/v1/tasks?limit=50&creator=actor%3AU9",
        )
        self.assertEqual(status, 200)
        self.assertEqual(by_other["items"], [])
        # A non-approver querying another creator is forbidden.
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?limit=50&creator=actor%3AU8",
            headers=u7,
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?limit=50&projectId=P10",
            headers=u8_approver,
        )
        self.assertEqual(status, 403)
        status, queue_u7 = get_json(u7, "/api/v1/tasks?limit=50")
        self.assertEqual(status, 200)
        self.assertEqual(
            {item["taskId"] for item in queue_u7["items"]}, {"task-1", "task-3"}
        )

        # Approver can read the maker-checker task, events and Q6 manifests,
        # but not another creator's non-maker task and not P3/P4/hold.
        for path in (
            "/api/v1/tasks/task-1",
            "/api/v1/tasks/task-1/events?limit=10",
            "/api/v1/tasks/task-1/context-manifests",
        ):
            status, _ = get_json(u8_approver, path)
            self.assertEqual(status, 200, path)
        status, _ = get_json(u8_approver, "/api/v1/tasks/task-3")
        self.assertEqual(status, 403)
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/hold",
            body={"expectedTaskRev": "5", "reason": "approver hold"},
            headers={**u8_approver, "Idempotency-Key": "approver-hold"},
        )
        self.assertEqual(status, 403)
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/goals",
            body={
                "expectedTaskRev": "5",
                "parentGoalVersion": "1",
                "goal": p2_request()["goal"],
                "reason": "approver revision",
            },
            headers={**u8_approver, "Idempotency-Key": "approver-goal"},
        )
        self.assertEqual(status, 403)

        # Authorized global approver decides; actor/decidedBy are recorded.
        status, _, payload = decide(u8_approver)
        self.assertEqual(status, 200, payload)
        self.assertEqual(json.loads(payload)["taskPhase"], "CORRECTING")
        status, view = get_json(u8_approver, f"/api/v1/approvals/{approval_id}")
        self.assertEqual(status, 200)
        self.assertEqual(view["actor"], "actor:U8")
        self.assertEqual(view["decidedBy"], "actor:U8")
        self.assertEqual(view["state"], "DECIDED")

        # Project-scoped approver role (<project>:approver) authorizes too.
        status, created2 = create_task(
            u7,
            "trusted-mc-2",
            "ui-task:trusted-mc-2:maker-checker:required",
            {"approvalPolicy": {"makerChecker": True}},
        )
        self.assertEqual(status, 201)
        approval2 = open_correction(
            created2["taskId"], created2["commandId"], "trusted-2"
        )
        status, task2 = get_json(u7, f"/api/v1/tasks/{created2['taskId']}")
        pending2 = task2["approvals"][0]
        status, _, payload = http_request(
            base_url,
            "POST",
            f"/api/v1/approvals/{approval2['approvalId']}/decisions",
            body={
                "choice": "CORRECT",
                "expectedTaskRev": pending2["taskRev"],
                "expectedApprovalRev": pending2["approvalRev"],
                "boundDigest": pending2["boundDigest"],
            },
            headers={
                **trusted("actor:U8", roles="P9:approver"),
                "Idempotency-Key": (
                    f"ui-decision:{approval2['approvalId']}:CORRECT:1:5"
                ),
            },
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual(json.loads(payload)["taskPhase"], "CORRECTING")

        # Env allowlist fallback (no roles header sent by the browser/web):
        # AC_APPROVER_SUBJECTS grants approver authority for P9.
        allow_service, allow_base = self._start_stack(
            enforce_device_scope=True,
            approver_subjects="P9:actor:U8",
        )

        def create_on(base, headers, client_task_id, extras=None):
            body = p2_request()
            body["clientTaskId"] = client_task_id
            body.update(extras or {})
            status, _, payload = http_request(
                base,
                "POST",
                "/api/v1/tasks",
                body=body,
                headers={
                    **headers,
                    "Idempotency-Key": f"ui-task:{client_task_id}",
                },
            )
            return status, json.loads(payload)

        status, allow_created = create_on(
            allow_base,
            trusted("actor:U7"),
            "allow-mc-1",
            {"approvalPolicy": {"makerChecker": True}},
        )
        self.assertEqual(status, 201)
        allow_task_id = allow_created["taskId"]
        claimed = allow_service.claim_command(
            allow_created["commandId"], node_id="N3", capability_ref="K1"
        )
        allow_service.submit_receipt(
            allow_created["commandId"],
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        status, _, payload = http_request(
            allow_base,
            "POST",
            f"/api/v1/tasks/{allow_task_id}/hold",
            body={"expectedTaskRev": "3", "reason": "manual policy hold"},
            headers={
                **trusted("actor:U7"),
                "Idempotency-Key": "ui-hold:allow-mc-1:3",
            },
        )
        self.assertEqual(status, 200, payload)
        allow_approval = allow_service.open_approval(
            run_id=claimed.run_id,
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=correction_bound_facts(
                claimed.run_id,
                task_id=allow_task_id,
                expires_at=expires_at,
            ),
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at=expires_at,
            idempotency_key="approval-open-allow-1",
        )
        # Present-but-empty roles header reaches the coordinator as an empty
        # roles context: fail closed, no AC_APPROVER_SUBJECTS fallback.
        status, _, payload = http_request(
            allow_base,
            "GET",
            "/api/v1/tasks?limit=50",
            headers={
                **trusted("actor:U8"),
                "X-Authenticated-Roles": "   ",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["items"], [])
        # Absent roles header (the web proxy does not forward it) allows the
        # env allowlist fallback to authorize the approver queue.
        status, _, payload = http_request(
            allow_base,
            "GET",
            "/api/v1/tasks?limit=50",
            headers=trusted("actor:U8"),
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            {item["taskId"] for item in json.loads(payload)["items"]},
            {allow_task_id},
        )
        status, allow_task = get_json(
            trusted("actor:U7"),
            f"/api/v1/tasks/{allow_task_id}",
            allow_base,
        )
        allow_pending = allow_task["approvals"][0]
        status, _, payload = http_request(
            allow_base,
            "POST",
            f"/api/v1/approvals/{allow_approval['approvalId']}/decisions",
            body={
                "choice": "CORRECT",
                "expectedTaskRev": allow_pending["taskRev"],
                "expectedApprovalRev": allow_pending["approvalRev"],
                "boundDigest": allow_pending["boundDigest"],
            },
            headers={
                **trusted("actor:U8"),
                "Idempotency-Key": (
                    f"ui-decision:{allow_approval['approvalId']}:CORRECT:1:5"
                ),
            },
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual(json.loads(payload)["taskPhase"], "CORRECTING")
