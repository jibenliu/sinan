"""Trusted goals for TrustedIdentityIntegrationTests."""

import json

from services.coordinator.service import Principal
from services.coordinator.tests.helpers import correction_bound_facts, p2_request

from .fixtures import http_request


class TrustedGoalCases:
    def test_trusted_goal_compiler_compile_and_allowlist(self):
        service, base_url = self._start_stack(enforce_device_scope=True)
        subject = "actor:U7"
        trusted = {
            "X-Authenticated-Subject": subject,
            "X-Authenticated-Projects": "P9",
            "Content-Type": "application/json",
        }
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks",
            body=p2_request(),
            headers={
                **trusted,
                "Idempotency-Key": "ui-task:trusted-compile",
                "X-Actor": "actor:EVIL",
            },
        )
        self.assertEqual(status, 201)
        created = json.loads(payload)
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
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/hold",
            body={"expectedTaskRev": "3", "reason": "manual policy hold"},
            headers={**trusted, "Idempotency-Key": "ui-hold:task-1:3"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["phase"], "HOLDING")

        requirement = (
            "Only modify web/index.html and do not modify "
            "web/protected.js. AC01"
        )
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/goals/compile",
            body={
                "requirement": requirement,
                "acceptanceRefs": ["AC01"],
                "sourceRefs": ["user-message:trusted"],
            },
            headers={
                **trusted,
                "Idempotency-Key": "ui-compile:trusted",
                "X-Actor": "actor:EVIL",
                "X-Node-Id": "N3",
                "X-Node-Token": "spoofed-node-token",
            },
        )
        self.assertEqual(status, 200)
        compiled = json.loads(payload)
        self.assertEqual(compiled["compilerVersion"], "goal-compiler/1.0")
        self.assertEqual(
            compiled["policy"],
            "CANDIDATES_ONLY_REQUIRES_CONFIRMATION",
        )
        self.assertIs(compiled["requiresConfirmation"], True)
        self.assertTrue(compiled["clauses"])
        self.assertIn(
            "path:web/index.html",
            {
                clause["objectRef"]
                for clause in compiled["clauses"]
                if clause["kind"] == "ALLOW"
            },
        )
        suggested = compiled["suggestedGoal"]
        self.assertNotIn("digest", suggested)
        self.assertEqual(suggested["instructionRef"], requirement)
        self.assertTrue(
            all(
                entry["confirmedBy"] == subject
                for entry in suggested["allow"] + suggested["deny"]
            )
        )

        # Compile is stateless: the task is unchanged.
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks/task-1",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9",
            },
        )
        self.assertEqual(status, 200)
        task = json.loads(payload)
        self.assertEqual(task["phase"], "HOLDING")
        self.assertEqual(task["rev"], "4")
        self.assertEqual(task["goalVersion"], "1")
        self.assertEqual(
            {
                key: value
                for key, value in task["goal"].items()
                if key != "digest"
            },
            p2_request()["goal"],
        )

        # Missing identity and POST-only allowlist are enforced by the proxy.
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/goals/compile",
            body={"requirement": requirement},
            headers={
                "X-Authenticated-Projects": "P9",
                "Content-Type": "application/json",
            },
        )
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(payload)["code"], "UNAUTHENTICATED")
        for method, path in (
            ("GET", "/api/v1/goals/compile"),
            ("PUT", "/api/v1/goals/compile"),
            ("GET", "/api/v1/goals/compile/extra"),
            ("POST", "/api/v1/goals/compile/extra"),
            ("POST", "/api/v1/tasks/task-1/goals/compile"),
            ("POST", "/api/v1/goals/compile%2Fextra"),
        ):
            status, _, payload = http_request(
                base_url,
                method,
                path,
                headers=trusted,
                body={} if method in {"POST", "PUT"} else None,
            )
            self.assertEqual(status, 403, f"{method} {path}")
            self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")

        # The trusted user can still submit the returned draft through P3.
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/goals",
            body={
                "expectedTaskRev": "4",
                "parentGoalVersion": "1",
                "goal": suggested,
                "reason": "Submit compiler draft after review",
            },
            headers={
                **trusted,
                "Idempotency-Key": "ui-goal:trusted-compiler:4",
            },
        )
        self.assertEqual(status, 202)
        revision = json.loads(payload)
        self.assertEqual(revision["goalVersion"], "2")
        self.assertEqual(revision["phase"], "QUEUED")

    def test_trusted_group_role_approver_quorum_without_env_allowlist(self):
        service, base_url = self._start_stack(enforce_device_scope=True)
        self.assertFalse(service.approver_subjects)
        expires_at = "2026-12-22T09:15:00Z"

        def group_headers(subject, groups, *, roles=None):
            headers = {
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": groups,
                "Content-Type": "application/json",
            }
            if roles is not None:
                headers["X-Authenticated-Roles"] = roles
            return headers

        alice = group_headers("actor:U7", "P9")
        carol = group_headers("actor:U8", "P9,role:P9:approver")
        grace = group_headers("actor:U9", "P9,role:approver")
        dave = group_headers("actor:U10", "P9")
        frank = group_headers("actor:U11", "role:P9:approver")
        plainrole = group_headers("actor:U13", "role:viewer")
        badrole = group_headers("actor:U12", "P9,role:bad role")

        def identity(headers):
            status, _, payload = http_request(
                base_url, "GET", "/identity", headers=headers
            )
            return status, json.loads(payload)

        # /identity partitions OIDC groups: role groups become roles (never
        # projects); project groups remain projects; source/prefix reported.
        status, carol_identity = identity(carol)
        self.assertEqual(status, 200)
        self.assertEqual(carol_identity["actor"], "actor:U8")
        self.assertEqual(carol_identity["projects"], ["P9"])
        self.assertEqual(carol_identity["roles"], ["P9:approver"])
        self.assertEqual(carol_identity["rolesSource"], "groups")
        self.assertEqual(carol_identity["groupRolePrefix"], "role:")
        self.assertEqual(carol_identity["rolesHeader"], "X-Authenticated-Roles")
        status, grace_identity = identity(grace)
        self.assertEqual(status, 200)
        self.assertEqual(grace_identity["projects"], ["P9"])
        self.assertEqual(grace_identity["roles"], ["approver"])
        self.assertEqual(grace_identity["rolesSource"], "groups")
        status, frank_identity = identity(frank)
        self.assertEqual(status, 200)
        self.assertEqual(frank_identity["projects"], [])
        self.assertEqual(frank_identity["roles"], ["P9:approver"])
        self.assertEqual(frank_identity["rolesSource"], "groups")
        self.assertEqual(frank_identity["groupRolePrefix"], "role:")
        status, plain_identity = identity(plainrole)
        self.assertEqual(status, 200)
        self.assertEqual(plain_identity["projects"], [])
        self.assertEqual(plain_identity["roles"], ["viewer"])
        self.assertEqual(plain_identity["rolesSource"], "groups")
        status, alice_identity = identity(alice)
        self.assertEqual(status, 200)
        self.assertEqual(alice_identity["projects"], ["P9"])
        self.assertEqual(alice_identity["roles"], [])
        self.assertEqual(alice_identity["rolesSource"], "none")
        status, _, payload = http_request(
            base_url, "GET", "/identity", headers=badrole
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(payload)["code"], "INVALID_ROLES")
        self.assertIn("group-role prefix", json.loads(payload)["message"])

        # Creator (project group P9) creates a dual-approval quorum task.
        body = p2_request()
        body["clientTaskId"] = "group-quorum-1"
        body["scenarioPackId"] = "dual-approval"
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks",
            body=body,
            headers={
                **alice,
                "X-Actor": "actor:EVIL",
                "Idempotency-Key": "ui-task:group-quorum-1:dual-approval:1.0.0",
            },
        )
        self.assertEqual(status, 201, payload)
        created = json.loads(payload)
        self.assertEqual(created["taskId"], "task-1")
        claimed = service.claim_command(
            created["commandId"], node_id="N3", capability_ref="K1"
        )
        service.submit_receipt(
            created["commandId"],
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        service.hold_task(
            "task-1",
            expected_rev=3,
            reason="manual policy hold",
            actor="actor:U7",
            principal=Principal(
                subject="actor:U7",
                authorized_projects=frozenset({"P9"}),
            ),
            idempotency_key="ui-hold:task-1:3",
        )
        approval = service.open_approval(
            run_id=claimed.run_id,
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=correction_bound_facts(
                claimed.run_id, task_id="task-1", expires_at=expires_at
            ),
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at=expires_at,
            idempotency_key="group-quorum-approval-1",
        )
        self.assertEqual(approval["approvalId"], "approval-1")

        # Group-derived role grants approver read/overview access; group-less
        # project members and project-less role-only users are denied.
        status, _, payload = http_request(
            base_url, "GET", "/api/v1/tasks/task-1", headers=carol
        )
        self.assertEqual(status, 200)
        task = json.loads(payload)
        self.assertEqual(task["approvalPolicy"]["requiredApprovals"], 2)
        self.assertEqual(task["approvals"][0]["requiredApprovals"], 2)
        # Project-less role-only users with no approving role fail closed (no
        # device fallback); a P9:approver role-user is authorized by the role.
        for headers in (dave, plainrole):
            status, _, payload = http_request(
                base_url, "GET", "/api/v1/tasks/task-1", headers=headers
            )
            self.assertEqual(status, 403, headers["X-Authenticated-Subject"])
            self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")
        status, _, payload = http_request(
            base_url, "GET", "/api/v1/tasks/task-1", headers=frank
        )
        self.assertEqual(status, 200)
        status, _, payload = http_request(
            base_url, "GET", "/api/v1/projects/P9/overview", headers=carol
        )
        self.assertEqual(status, 200)
        carol_overview = json.loads(payload)
        self.assertEqual(
            carol_overview["access"],
            {
                "canApproveMakerChecker": True,
                "projectScopedRole": "P9:approver",
            },
        )
        self.assertEqual(
            [entry["approvalId"] for entry in carol_overview["queue"]],
            ["approval-1"],
        )
        status, _, payload = http_request(
            base_url, "GET", "/api/v1/projects/P9/overview", headers=grace
        )
        self.assertEqual(status, 200)
        grace_overview = json.loads(payload)
        self.assertEqual(
            grace_overview["access"],
            {
                "canApproveMakerChecker": True,
                "projectScopedRole": None,
            },
        )
        self.assertEqual(
            [entry["approvalId"] for entry in grace_overview["queue"]],
            ["approval-1"],
        )
        # Role-only users: `role:P9:approver` authorizes project overview via
        # the approver role; a non-approver role-only user has no project claims
        # and fails closed rather than falling back to device scope.
        status, _, payload = http_request(
            base_url, "GET", "/api/v1/projects/P9/overview", headers=frank
        )
        self.assertEqual(status, 200)
        frank_overview = json.loads(payload)
        self.assertEqual(
            frank_overview["access"],
            {
                "canApproveMakerChecker": True,
                "projectScopedRole": "P9:approver",
            },
        )
        self.assertEqual(
            [entry["approvalId"] for entry in frank_overview["queue"]],
            ["approval-1"],
        )
        status, _, payload = http_request(
            base_url, "GET", "/api/v1/projects/P9/overview", headers=plainrole
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")

        # Creator (P9 only) and non-approver dave cannot decide; role-group
        # carol and grace can, without AC_APPROVER_SUBJECTS.
        status, _, payload = http_request(
            base_url, "GET", "/api/v1/tasks/task-1", headers=carol
        )
        pending = json.loads(payload)["approvals"][0]
        partial_body = {
            "choice": "CORRECT",
            "expectedTaskRev": pending["taskRev"],
            "expectedApprovalRev": pending["approvalRev"],
            "boundDigest": pending["boundDigest"],
        }
        for headers, expected_code in (
            (alice, "SELF_APPROVAL_FORBIDDEN"),
            (dave, "APPROVER_NOT_AUTHORIZED"),
        ):
            status, _, payload = http_request(
                base_url,
                "POST",
                "/api/v1/approvals/approval-1/decisions",
                body=partial_body,
                headers={
                    **headers,
                    "Idempotency-Key": f"ui-decision:deny:{expected_code}",
                },
            )
            self.assertEqual(status, 403)
            self.assertEqual(json.loads(payload)["code"], expected_code)
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/approvals/approval-1/decisions",
            body=partial_body,
            headers={
                **carol,
                "X-Actor": "actor:EVIL",
                "Idempotency-Key": "ui-decision:approval-1:CORRECT:1:5",
            },
        )
        self.assertEqual(status, 200, payload)
        partial = json.loads(payload)
        self.assertEqual(partial["approvalState"], "PENDING")
        self.assertEqual(partial["decisionCount"], 1)
        self.assertEqual(partial["approvalsRemaining"], 1)
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/approvals/approval-1/decisions",
            body={**partial_body, "expectedApprovalRev": "2"},
            headers={
                **grace,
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
        status, _, payload = http_request(
            base_url, "GET", "/api/v1/tasks/task-1", headers=carol
        )
        decided = json.loads(payload)
        self.assertEqual(decided["phase"], "CORRECTING")
        self.assertEqual(decided["approvals"][0]["actor"], "actor:U9")
        self.assertEqual(
            [entry["actor"] for entry in decided["approvals"][0]["decisions"]],
            ["actor:U8", "actor:U9"],
        )
        status, _, payload = http_request(
            base_url, "GET", "/api/v1/projects/P9/overview", headers=grace
        )
        self.assertEqual(status, 200)
        done_overview = json.loads(payload)
        self.assertEqual(done_overview["approvals"]["pending"], 0)
        self.assertEqual(done_overview["queue"], [])
        self.assertEqual(
            done_overview["approvals"]["decisions"]["makerCheckerDecided"], 1
        )

        # Prefix disabled ("") restores pre-R7 behavior: role: groups are not
        # extracted, so they are forwarded as project claims and grant no
        # approver authority (and project access fails closed for role-only).
        service2, base2 = self._start_stack(
            enforce_device_scope=True, group_role_prefix=""
        )
        self.assertFalse(service2.approver_subjects)
        status, _, payload = http_request(
            base2, "GET", "/identity", headers=carol
        )
        self.assertEqual(status, 200)
        disabled_identity = json.loads(payload)
        self.assertEqual(disabled_identity["projects"], ["P9", "role:P9:approver"])
        self.assertEqual(disabled_identity["roles"], [])
        self.assertEqual(disabled_identity["rolesSource"], "none")
        self.assertIsNone(disabled_identity["groupRolePrefix"])
        status, _, payload = http_request(
            base2, "GET", "/api/v1/projects/P9/overview", headers=carol
        )
        self.assertEqual(status, 200)
        disabled_overview = json.loads(payload)
        self.assertEqual(
            disabled_overview["access"],
            {"canApproveMakerChecker": False, "projectScopedRole": None},
        )
