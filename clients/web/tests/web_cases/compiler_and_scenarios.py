"""Compiler and scenarios for WebClientTests."""

import copy
import json

from services.coordinator.tests.helpers import p2_request

from .fixtures import http_request


class CompilerAndScenariosCases:
    def test_api_proxy_dev_goal_compiler_candidates_and_p3_submit(self):
        status, body = self.create_task_via_proxy()
        self.assertEqual(status, 201)
        created = json.loads(body)
        self.claim_and_apply(created["commandId"])
        status, body = self.hold_via_proxy(expected_rev="3")
        self.assertEqual(status, 200)
        self.assertEqual(body["phase"], "HOLDING")
        base_goal = copy.deepcopy(p2_request()["goal"])
        requirement = (
            "Only modify web/index.html and do not modify "
            "web/protected.js. AC01"
        )

        def counts():
            return tuple(
                self.store.query_one(
                    f"SELECT COUNT(*) AS n FROM {table}"
                )["n"]
                for table in (
                    "commands",
                    "approvals",
                    "outbox",
                    "idempotency_keys",
                )
            )

        before_task = self.json_request("GET", "/api/v1/tasks/task-1")[1]
        before_counts = counts()

        # Compile through the dev proxy; spoofed node headers are stripped.
        status, compiled = self.compile_goal_via_proxy(
            requirement=requirement,
            base_goal=base_goal,
            acceptance_refs=base_goal["acceptanceRefs"],
            source_refs=["user-message:T42:instruction"],
            extra_headers={
                "X-Node-Id": "N3",
                "X-Node-Token": "spoofed-node-token",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(compiled["schemaVersion"], "1")
        self.assertEqual(compiled["compilerVersion"], "goal-compiler/1.0")
        self.assertRegex(
            compiled["inputDigest"],
            r"^sha256:[0-9a-f]{64}$",
        )
        self.assertTrue(compiled["generatedAt"])
        self.assertEqual(
            compiled["policy"],
            "CANDIDATES_ONLY_REQUIRES_CONFIRMATION",
        )
        self.assertIs(compiled["requiresConfirmation"], True)
        self.assertEqual(compiled["unresolvedQuestions"], [])
        self.assertEqual(compiled["warnings"], [])
        clauses = compiled["clauses"]
        self.assertTrue(clauses)
        for clause in clauses:
            self.assertEqual(
                set(clause),
                {
                    "candidateId",
                    "kind",
                    "polarity",
                    "subject",
                    "statement",
                    "objectRef",
                    "conditions",
                    "source",
                    "confidence",
                    "requiresConfirmation",
                    "rationale",
                },
            )
            self.assertIs(clause["requiresConfirmation"], True)
            source = clause["source"]
            self.assertEqual(
                set(source),
                {"kind", "quote", "start", "end", "derivedFrom"},
            )
            self.assertIsInstance(source["start"], int)
            self.assertIsInstance(source["end"], int)
            if source["quote"]:
                self.assertEqual(
                    requirement[source["start"] : source["end"]],
                    source["quote"],
                )
        allow_paths = [
            clause["objectRef"]
            for clause in clauses
            if clause["kind"] == "ALLOW"
        ]
        deny_paths = [
            clause["objectRef"]
            for clause in clauses
            if clause["kind"] == "DENY"
        ]
        self.assertIn("path:web/index.html", allow_paths)
        self.assertIn("path:web/protected.js", deny_paths)
        self.assertIn(
            "ACCEPTANCE_REF",
            {clause["kind"] for clause in clauses},
        )
        self.assertTrue(
            any(
                clause["kind"] == "REQUIREMENT"
                and clause["source"]["kind"] == "IMPLIED"
                for clause in clauses
            )
        )
        suggested = compiled["suggestedGoal"]
        self.assertNotIn("digest", suggested)
        self.assertEqual(suggested["instructionRef"], requirement)
        self.assertEqual(
            set(suggested),
            {
                "instructionRef",
                "allow",
                "deny",
                "acceptanceRefs",
                "sourceRefs",
            },
        )
        self.assertIn("AC01", suggested["acceptanceRefs"])
        self.assertIn(
            {"ref": "requirement", "locator": f"chars:0-{len(requirement)}"},
            suggested["sourceRefs"],
        )
        self.assertTrue(
            any(
                entry["objectRef"] == "path:web/index.html"
                and entry["confirmedBy"] == "actor:U7"
                for entry in suggested["allow"]
            )
        )
        self.assertTrue(
            any(
                entry["objectRef"] == "path:web/protected.js"
                for entry in suggested["deny"]
            )
        )
        for entry in suggested["allow"] + suggested["deny"]:
            self.assertLessEqual(
                {
                    "clauseId",
                    "sourceRef",
                    "subject",
                    "polarity",
                    "objectRef",
                    "action",
                    "phase",
                    "conditions",
                    "exceptions",
                    "confirmedBy",
                },
                set(entry),
            )
        self.assertTrue(
            all(
                entry["confirmedBy"] == "actor:U7"
                for entry in suggested["allow"] + suggested["deny"]
            )
        )

        # Stateless: no task/command/approval/outbox/idempotency writes.
        status, after_task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(after_task, before_task)
        self.assertEqual(after_task["phase"], "HOLDING")
        self.assertEqual(after_task["rev"], "4")
        self.assertEqual(counts(), before_counts)
        self.assertEqual(
            self.store.query_one(
                "SELECT COUNT(*) AS n FROM outbox WHERE payload_json LIKE ?",
                ("%Only modify web/index.html%",),
            )["n"],
            0,
        )

        # Optional Idempotency-Key is ignored; ambiguous read-only abstains.
        ambiguous = "Only modify web/index.html. Keep read-only. AC01"
        status, ambiguous_result = self.compile_goal_via_proxy(
            requirement=ambiguous,
            idempotency_key="ui-compile:ignored-key",
        )
        self.assertEqual(status, 200)
        self.assertTrue(ambiguous_result["unresolvedQuestions"])
        self.assertTrue(
            any(
                str(warning).startswith("AMBIGUOUS_READ_ONLY_SCOPE")
                for warning in ambiguous_result["warnings"]
            )
        )
        self.assertNotIn("suggestedGoal", ambiguous_result)
        self.assertEqual(
            {clause["kind"] for clause in ambiguous_result["clauses"]},
            {"ALLOW", "REQUIREMENT", "ACCEPTANCE_REF"},
        )
        self.assertEqual(counts(), before_counts)
        self.assertEqual(
            self.json_request("GET", "/api/v1/tasks/task-1")[1],
            before_task,
        )

        # Validation errors are rejected without side effects.
        for bad_requirement in ("   ", "x" * 8001, "ok\x00bad"):
            with self.subTest(requirement=bad_requirement[:10]):
                status, body = self.compile_goal_via_proxy(
                    requirement=bad_requirement,
                )
                self.assertEqual(status, 400)
                self.assertEqual(body["code"], "INVALID_REQUEST")
        for body_override in (
            {"requirement": "valid", "nodeId": "N3"},
            {"requirement": "valid", "acceptanceRefs": []},
            {
                "requirement": "valid",
                "acceptanceRefs": [f"AC{i:02d}" for i in range(33)],
            },
            {"requirement": "valid", "sourceRefs": [1, 2]},
            {"requirement": "valid", "baseGoal": {"instructionRef": "x"}},
        ):
            with self.subTest(body=sorted(body_override)):
                status, body = self.compile_goal_via_proxy(
                    body_override=body_override,
                    idempotency_key="ui-compile:invalid",
                )
                self.assertEqual(status, 400)
                self.assertEqual(body["code"], "INVALID_REQUEST")
        status, body = self.compile_goal_via_proxy(
            body_override={
                "requirement": "valid",
                "pad": "y" * 140000,
            },
            idempotency_key="ui-compile:oversize",
        )
        self.assertEqual(status, 413)
        self.assertEqual(body["code"], "REQUEST_TOO_LARGE")
        status, body = self.compile_goal_via_proxy(
            requirement="valid",
            actor=None,
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "UNAUTHENTICATED")
        self.assertEqual(counts(), before_counts)

        # Node markers are rejected by the coordinator directly; GET/PUT are
        # not available on the compile route.
        coord_host, coord_port = self.coordinator.server_address[:2]
        coord_base = f"http://{coord_host}:{coord_port}"
        for marker in (
            {"X-Node-Id": "N3"},
            {"X-Node-Token": "spoofed-node-token"},
        ):
            status, _, payload = http_request(
                coord_base,
                "POST",
                "/v1/goals/compile",
                body={"requirement": "valid requirement"},
                headers={
                    "Content-Type": "application/json",
                    "X-Actor": "actor:U7",
                    **marker,
                },
            )
            self.assertEqual(status, 403)
            self.assertEqual(
                json.loads(payload)["code"],
                "NODE_FORBIDDEN",
            )
        for method in ("GET", "PUT"):
            status, body = self.json_request(
                method,
                "/api/v1/goals/compile",
            )
            self.assertIn(status, {404, 405})
        self.assertEqual(counts(), before_counts)

        # The suggested draft can be submitted through normal P3 revision.
        status, before_p3 = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(before_p3["phase"], "HOLDING")
        self.assertEqual(before_p3["rev"], "4")
        status, revision = self.json_request(
            "POST",
            "/api/v1/tasks/task-1/goals",
            body={
                "expectedTaskRev": "4",
                "parentGoalVersion": "1",
                "goal": suggested,
                "reason": "Apply compiler suggested draft",
            },
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-goal:compiler-draft:4",
                "X-Actor": "actor:U7",
            },
        )
        self.assertEqual(status, 202)
        self.assertEqual(revision["goalVersion"], "2")
        self.assertEqual(revision["taskRev"], "5")
        self.assertEqual(revision["phase"], "QUEUED")
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "QUEUED")
        self.assertEqual(task["goalVersion"], "2")
        self.assertEqual(task["goal"]["instructionRef"], requirement)
        self.assertTrue(
            any(
                entry["objectRef"] == "path:web/index.html"
                for entry in task["goal"]["allow"]
            )
        )
        self.assertTrue(
            any(
                entry["objectRef"] == "path:web/protected.js"
                for entry in task["goal"]["deny"]
            )
        )

    def test_api_proxy_dev_scenario_packs_and_task_origin(self):
        base_headers = {
            "Content-Type": "application/json",
            "X-Actor": "actor:U7",
        }

        def counts():
            return tuple(
                self.store.query_one(
                    f"SELECT COUNT(*) AS n FROM {table}"
                )["n"]
                for table in (
                    "commands",
                    "approvals",
                    "outbox",
                    "idempotency_keys",
                    "tasks",
                )
            )

        before_counts = counts()
        # Catalog list through the dev proxy; spoofed node headers are stripped.
        status, listing = self.json_request(
            "GET",
            "/api/v1/scenario-packs",
            headers={
                "X-Actor": "actor:U7",
                "X-Node-Id": "N3",
                "X-Node-Token": "spoofed-node-token",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(listing["schemaVersion"], "1")
        packs = listing["packs"]
        self.assertEqual(
            [pack["id"] for pack in packs],
            [
                "controlled-fix",
                "dual-approval",
                "frontend-change",
                "read-only-query",
            ],
        )
        self.assertLessEqual(len(json.dumps(listing).encode("utf-8")), 128 * 1024)
        by_id = {pack["id"]: pack for pack in packs}
        for pack in packs:
            self.assertEqual(
                set(pack),
                {
                    "schemaVersion",
                    "id",
                    "version",
                    "name",
                    "description",
                    "riskLevel",
                    "tags",
                    "defaultInstruction",
                    "goalTemplate",
                    "approvalPolicy",
                    "acceptanceNote",
                    "templateDigest",
                },
            )
            self.assertEqual(pack["schemaVersion"], "1")
            self.assertIn(pack["riskLevel"], {"LOW", "MEDIUM", "HIGH"})
            self.assertEqual(
                set(pack["approvalPolicy"]),
                {
                    "correction",
                    "final",
                    "makerChecker",
                    "requiredApprovals",
                },
            )
            self.assertEqual(pack["approvalPolicy"]["correction"], "required")
            self.assertEqual(pack["approvalPolicy"]["final"], "required")
            self.assertIsInstance(
                pack["approvalPolicy"]["makerChecker"], bool
            )
            self.assertIn(
                pack["approvalPolicy"]["requiredApprovals"], {1, 2, 3, 4, 5}
            )
            self.assertTrue(pack["defaultInstruction"])
            self.assertTrue(pack["acceptanceNote"])
            self.assertRegex(
                pack["templateDigest"],
                r"^sha256:[0-9a-f]{64}$",
            )
            self.assertIsInstance(pack["tags"], list)
            template = pack["goalTemplate"]
            self.assertEqual(
                set(template),
                {
                    "instructionRef",
                    "allow",
                    "deny",
                    "acceptanceRefs",
                    "sourceRefs",
                },
            )
            self.assertTrue(template["acceptanceRefs"])
            self.assertTrue(template["sourceRefs"])
            # Built-in templates align instructionRef with the human-readable
            # defaultInstruction (node P0 treats instructionRef as authoritative).
            self.assertEqual(
                template["instructionRef"],
                pack["defaultInstruction"],
            )
        self.assertEqual(by_id["controlled-fix"]["riskLevel"], "HIGH")
        self.assertEqual(by_id["dual-approval"]["riskLevel"], "HIGH")
        self.assertEqual(by_id["frontend-change"]["riskLevel"], "MEDIUM")
        self.assertEqual(by_id["read-only-query"]["riskLevel"], "LOW")
        self.assertTrue(
            by_id["controlled-fix"]["approvalPolicy"]["makerChecker"]
        )
        self.assertFalse(
            by_id["frontend-change"]["approvalPolicy"]["makerChecker"]
        )
        self.assertFalse(
            by_id["read-only-query"]["approvalPolicy"]["makerChecker"]
        )
        self.assertTrue(
            by_id["dual-approval"]["approvalPolicy"]["makerChecker"]
        )
        self.assertEqual(
            by_id["dual-approval"]["approvalPolicy"]["requiredApprovals"], 2
        )
        self.assertEqual(
            by_id["controlled-fix"]["approvalPolicy"]["requiredApprovals"], 1
        )
        self.assertEqual(
            by_id["frontend-change"]["approvalPolicy"]["requiredApprovals"], 1
        )
        self.assertEqual(
            by_id["read-only-query"]["approvalPolicy"]["requiredApprovals"], 1
        )
        dual = by_id["dual-approval"]
        self.assertEqual(dual["version"], "1.0.0")
        self.assertEqual(dual["name"], "Dual approval change")
        self.assertIn("dual-approval", dual["tags"])
        self.assertIn("web/index.html", dual["defaultInstruction"])
        self.assertIn("ac/store.py", dual["defaultInstruction"])
        self.assertEqual(dual["goalTemplate"]["acceptanceRefs"], ["AC01"])
        frontend = by_id["frontend-change"]
        controlled = by_id["controlled-fix"]
        self.assertEqual(
            frontend["goalTemplate"]["instructionRef"],
            frontend["defaultInstruction"],
        )
        self.assertEqual(
            controlled["goalTemplate"]["instructionRef"],
            controlled["defaultInstruction"],
        )

        # Detail returns the full pack directly; unknown -> 404.
        status, detail = self.json_request(
            "GET",
            "/api/v1/scenario-packs/frontend-change",
            headers={"X-Actor": "actor:U7"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(detail, frontend)
        status, body = self.json_request(
            "GET",
            "/api/v1/scenario-packs/no-such-pack",
            headers={"X-Actor": "actor:U7"},
        )
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "NOT_FOUND")
        self.assertIn("scenario pack not found", body["message"])
        # GET-only route: writes are rejected with METHOD_NOT_ALLOWED directly.
        coord_host, coord_port = self.coordinator.server_address[:2]
        coord_base = f"http://{coord_host}:{coord_port}"
        for method in ("POST", "PUT", "DELETE"):
            for path in (
                "/v1/scenario-packs",
                "/v1/scenario-packs/frontend-change",
            ):
                status, _, payload = http_request(
                    coord_base,
                    method,
                    path,
                    body={} if method in {"POST", "PUT"} else None,
                    headers={"X-Actor": "actor:U7", "Content-Type": "application/json"},
                )
                if method == "DELETE":
                    # The stdlib HTTP server does not implement DELETE; the
                    # coordinator app/allowlists reject it as non-GET either way.
                    self.assertIn(status, {405, 501})
                else:
                    self.assertEqual(status, 405, f"{method} {path}")
                    self.assertEqual(
                        json.loads(payload)["code"],
                        "METHOD_NOT_ALLOWED",
                    )
        # Auth and node-marker rejection.
        status, body = self.json_request(
            "GET",
            "/api/v1/scenario-packs",
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "UNAUTHENTICATED")
        status, body = self.json_request(
            "GET",
            "/api/v1/scenario-packs/frontend-change",
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "UNAUTHENTICATED")
        for marker in (
            {"X-Node-Id": "N3"},
            {"X-Node-Token": "spoofed-node-token"},
        ):
            status, _, payload = http_request(
                coord_base,
                "GET",
                "/v1/scenario-packs",
                headers={"X-Actor": "actor:U7", **marker},
            )
            self.assertEqual(status, 403)
            self.assertEqual(
                json.loads(payload)["code"],
                "NODE_FORBIDDEN",
            )
        self.assertEqual(counts(), before_counts)

        # Create a task from a selected pack with the version omitted.
        edited_goal = copy.deepcopy(frontend["goalTemplate"])
        edited_goal["allow"][0]["conditions"].append("user reviewed before create")
        create_body = {
            "clientTaskId": "scenario-1",
            "projectId": "P9",
            "nodeId": "N3",
            "harness": "codex",
            "mode": "MANAGED_WRITE",
            "capabilityRef": "K1",
            "sopRef": "timeline-change@1",
            "goal": edited_goal,
            "scenarioPackId": "frontend-change",
        }
        create_key = f"ui-task:scenario-1:frontend-change:{frontend['version']}"
        status, created = self.json_request(
            "POST",
            "/api/v1/tasks",
            body=create_body,
            headers={**base_headers, "Idempotency-Key": create_key},
        )
        self.assertEqual(status, 201)
        self.assertEqual(
            set(created),
            {"taskId", "goalVersion", "taskRev", "phase", "commandId"},
        )
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(status, 200)
        self.assertEqual(
            task["scenarioPack"],
            {
                "id": "frontend-change",
                "version": frontend["version"],
                "name": frontend["name"],
                "riskLevel": "MEDIUM",
                "templateDigest": frontend["templateDigest"],
            },
        )
        self.assertEqual(task["goal"]["allow"], edited_goal["allow"])
        self.assertEqual(
            task["goal"]["instructionRef"],
            frontend["defaultInstruction"],
        )
        self.assertEqual(task["goalVersion"], "1")
        self.assertEqual(task["phase"], "QUEUED")
        status, items = self.json_request(
            "GET",
            "/api/v1/tasks?projectId=P9&creator=actor%3AU7&limit=10",
            headers={"X-Actor": "actor:U7"},
        )
        self.assertEqual(status, 200)
        item = items["items"][0]
        self.assertEqual(item["scenarioPackId"], "frontend-change")
        self.assertEqual(item["scenarioPackVersion"], frontend["version"])
        tasks_after_first = counts()

        # Same key + same resolved pack payload replays the 201.
        status, replay = self.json_request(
            "POST",
            "/api/v1/tasks",
            body=create_body,
            headers={**base_headers, "Idempotency-Key": create_key},
        )
        self.assertEqual(status, 201)
        self.assertEqual(replay, created)
        self.assertEqual(counts(), tasks_after_first)

        # Same key with changed pack, version or goal is KEY_REUSED.
        for changed in (
            {**create_body, "scenarioPackId": "controlled-fix"},
            {
                **create_body,
                "scenarioPackId": "controlled-fix",
                "scenarioPackVersion": controlled["version"],
            },
            {**create_body, "goal": frontend["goalTemplate"]},
        ):
            status, body = self.json_request(
                "POST",
                "/api/v1/tasks",
                body=changed,
                headers={**base_headers, "Idempotency-Key": create_key},
            )
            self.assertEqual(status, 409)
            self.assertEqual(body["code"], "KEY_REUSED")
        self.assertEqual(counts(), tasks_after_first)

        # Explicit matching version creates a second task with origin.
        explicit_body = {
            **create_body,
            "clientTaskId": "scenario-2",
            "scenarioPackId": "controlled-fix",
            "scenarioPackVersion": controlled["version"],
            "goal": controlled["goalTemplate"],
        }
        explicit_key = (
            f"ui-task:scenario-2:controlled-fix:{controlled['version']}"
        )
        status, created2 = self.json_request(
            "POST",
            "/api/v1/tasks",
            body=explicit_body,
            headers={**base_headers, "Idempotency-Key": explicit_key},
        )
        self.assertEqual(status, 201)
        self.assertEqual(created2["taskId"], "task-2")
        status, task2 = self.json_request("GET", "/api/v1/tasks/task-2")
        self.assertEqual(task2["scenarioPack"]["id"], "controlled-fix")
        self.assertEqual(
            task2["scenarioPack"]["version"], controlled["version"]
        )
        self.assertEqual(task2["scenarioPack"]["riskLevel"], "HIGH")

        # Scenario origin validation errors preserve the task table.
        tasks_before_errors = counts()
        error_cases = [
            (
                {**create_body, "scenarioPackId": "no-such-pack"},
                "ui-task:unknown-pack",
                404,
                "NOT_FOUND",
            ),
            (
                {
                    **create_body,
                    "scenarioPackId": "frontend-change",
                    "scenarioPackVersion": "9.9.9",
                },
                "ui-task:bad-version",
                409,
                "SCENARIO_PACK_VERSION_MISMATCH",
            ),
            (
                {
                    **create_body,
                    "scenarioPackId": None,
                    "scenarioPackVersion": frontend["version"],
                },
                "ui-task:version-without-id",
                400,
                "INVALID_REQUEST",
            ),
            (
                {**create_body, "scenarioPackId": ""},
                "ui-task:empty-pack-id",
                400,
                "INVALID_REQUEST",
            ),
            (
                {**create_body, "scenarioPackId": "   "},
                "ui-task:space-pack-id",
                400,
                "INVALID_REQUEST",
            ),
            (
                {**create_body, "scenarioPackId": "x" * 65},
                "ui-task:long-pack-id",
                400,
                "INVALID_REQUEST",
            ),
            (
                {
                    **create_body,
                    "scenarioPackId": "frontend-change",
                    "scenarioPackVersion": "x" * 65,
                },
                "ui-task:long-pack-version",
                400,
                "INVALID_REQUEST",
            ),
            (
                {
                    **create_body,
                    "scenarioPackId": "frontend-change",
                    "scenarioPackVersion": "   ",
                },
                "ui-task:blank-pack-version",
                400,
                "INVALID_REQUEST",
            ),
        ]
        for body, key, expected_status, expected_code in error_cases:
            with self.subTest(key=key):
                status, error = self.json_request(
                    "POST",
                    "/api/v1/tasks",
                    body=body,
                    headers={**base_headers, "Idempotency-Key": key},
                )
                self.assertEqual(status, expected_status)
                self.assertEqual(error["code"], expected_code)
                if expected_code == "SCENARIO_PACK_VERSION_MISMATCH":
                    self.assertIn(frontend["version"], error["message"])
        self.assertEqual(counts(), tasks_before_errors)

        # P3 goal revision keeps the scenario pack origin snapshot unchanged.
        claimed = self.service.claim_command(
            created["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        self.service.submit_receipt(
            created["commandId"],
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        status, body = self.hold_via_proxy(expected_rev="3")
        self.assertEqual(status, 200)
        self.assertEqual(body["phase"], "HOLDING")
        revised_goal = copy.deepcopy(edited_goal)
        revised_goal["instructionRef"] = "user-message:revised-after-origin"
        status, revision = self.json_request(
            "POST",
            "/api/v1/tasks/task-1/goals",
            body={
                "expectedTaskRev": "4",
                "parentGoalVersion": "1",
                "goal": revised_goal,
                "reason": "Revise goal after scenario origin",
            },
            headers={
                **base_headers,
                "Idempotency-Key": "ui-goal:scenario-origin:4",
            },
        )
        self.assertEqual(status, 202)
        self.assertEqual(revision["goalVersion"], "2")
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "QUEUED")
        self.assertEqual(task["goalVersion"], "2")
        self.assertEqual(
            task["scenarioPack"],
            {
                "id": "frontend-change",
                "version": frontend["version"],
                "name": frontend["name"],
                "riskLevel": "MEDIUM",
                "templateDigest": frontend["templateDigest"],
            },
        )
        self.assertEqual(
            task["goal"]["instructionRef"],
            "user-message:revised-after-origin",
        )
