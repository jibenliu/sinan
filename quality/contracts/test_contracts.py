import json
import unittest
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator, FormatChecker


ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts"
T42_GOLDENS = ROOT / "quality/fixtures/t42/goldens"


class ContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        schema_paths = {
            "goal": CONTRACTS / "policy/v1/goal.schema.json",
            "workflow": CONTRACTS / "policy/v1/workflow.schema.json",
            "envelope": CONTRACTS / "events/v1/envelope.schema.json",
            "action": CONTRACTS / "events/v1/action.schema.json",
            "bundle": CONTRACTS / "evidence/v1/bundle.schema.json",
            "manifest": CONTRACTS / "context/v1/manifest.schema.json",
        }
        cls.validators = {
            name: Draft202012Validator(
                json.loads(path.read_text()),
                format_checker=FormatChecker(),
            )
            for name, path in schema_paths.items()
        }

    def assert_valid(self, schema_name, value, label):
        errors = sorted(
            self.validators[schema_name].iter_errors(value),
            key=lambda error: list(error.absolute_path),
        )
        self.assertFalse(
            errors,
            f"{label} failed {schema_name}: "
            + "; ".join(error.message for error in errors[:5]),
        )

    @staticmethod
    def load_t42_golden(relative_path):
        return json.loads((T42_GOLDENS / relative_path).read_text())

    def test_output_receipt_schema(self):
        spec = yaml.safe_load((CONTRACTS / "api/v1/openapi.yaml").read_text())
        operation = spec["paths"]["/nodes/{nodeId}/output-receipts/{runId}"]["put"]

        def validator(part):
            schema = part["content"]["application/json"]["schema"]
            return Draft202012Validator({"components": spec["components"], **schema}, format_checker=FormatChecker())

        request = validator(operation["requestBody"])
        response = validator(operation["responses"]["200"])
        identity = {"taskId": "task-1", "projectId": "P9"}
        snapshot = {"baselineDigest": "sha256:" + "a" * 64, "manifestDigest": "sha256:" + "b" * 64,
                    "fileCount": 0, "deletedCount": 1}
        deleted = {**identity, **snapshot, "status": "EXPORTED", "reasonCode": "EXPORTED",
                   "markerDigest": "sha256:" + "c" * 64}
        unchanged = {**identity, **snapshot, "status": "SKIPPED", "reasonCode": "NO_CHANGES",
                     "manifestDigest": snapshot["baselineDigest"], "deletedCount": 0}
        failed = {**identity, "status": "FAILED", "reasonCode": "OUTPUT_INVALID"}
        meta = {"nodeId": "N3", "runId": "run-1", "recordedAt": "2026-12-31T01:00:00Z"}
        for payload in (deleted, unchanged, failed):
            request.validate(payload)
            recorded = {**payload, **meta}
            if payload is deleted:
                self.assertFalse(response.is_valid(recorded))
                recorded["directoryName"] = "task-1"
            response.validate(recorded)
            self.assertFalse(request.is_valid(recorded))
            self.assertFalse(response.is_valid({**recorded, "path": "/private"}))
        for invalid in ({**deleted, "deletedCount": 0}, {**deleted, "fileCount": True},
                        {k: v for k, v in deleted.items() if k != "markerDigest"},
                        {**unchanged, "deletedCount": 1}, {**failed, "status": "SKIPPED"},
                        {**failed, "path": "/private"}, {**failed, **snapshot}):
            self.assertFalse(request.is_valid(invalid), invalid)

    def test_p2_goal_contract(self):
        message = self.load_t42_golden("messages/p2-task-create.json")
        goal = message["request"]["goal"]
        self.assert_valid("goal", goal, "P2 T42 goal")
        self.assertEqual(goal["acceptanceRefs"], [f"AC{i:02d}" for i in range(1, 10)])
        self.assertTrue(message["headers"]["Idempotency-Key"])
        self.assertEqual(message["headers"]["Idempotency-Key"], message["request"]["clientTaskId"])

    def test_p2_request_example_has_required_fields(self):
        request = self.load_t42_golden("messages/p2-task-create.request.json")
        required = {
            "clientTaskId",
            "projectId",
            "nodeId",
            "harness",
            "mode",
            "capabilityRef",
            "goal",
            "sopRef",
        }
        self.assertTrue(required.issubset(request))
        self.assert_valid("goal", request["goal"], "P2 request example goal")

    def test_e1_event_envelope(self):
        event = self.load_t42_golden("messages/e1-action-proposed.json")
        self.assert_valid("envelope", event, "E1 ActionProposed")
        self.assertEqual(event["effect"], "UNKNOWN")
        self.assertNotEqual(event["streamId"], event["eventId"])

    def test_action_record(self):
        action = self.load_t42_golden("messages/action-record.json")
        self.assert_valid("action", action, "ToolCall action record")
        self.assertEqual(action["status"], "PROPOSED")
        self.assertEqual(action["effect"], "UNKNOWN")

    def test_evidence_bundle(self):
        bundle = self.load_t42_golden("messages/e2-evidence-bundle.json")
        self.assert_valid("bundle", bundle, "E2 B1 bundle")
        self.assertEqual(bundle["unresolvedEffects"], [])
        self.assertEqual(
            [item["assertionId"] for item in bundle["assertionResults"]],
            [f"AC{i:02d}" for i in range(1, 10)],
        )
        self.assertTrue(all(item["status"] == "PASS" for item in bundle["assertionResults"]))

    def test_context_manifest(self):
        manifest = self.load_t42_golden("messages/context-manifest.json")
        self.assert_valid("manifest", manifest, "ContextManifest")
        self.assertTrue(manifest["p0Digest"])
        kinds = {item["kind"] for item in manifest["includedEvidence"]}
        self.assertIn("GOAL", kinds)
        self.assertIn("CONSTRAINT", kinds)

    def test_workflow_fixture(self):
        workflow = self.load_t42_golden("workflow-timeline-change.json")
        self.assert_valid("workflow", workflow, "timeline-change workflow")
        step_ids = [step["id"] for step in workflow["steps"]]
        self.assertEqual(len(step_ids), len(set(step_ids)))
        self.assertIn(workflow["start"], step_ids)
        for edge in workflow["edges"]:
            self.assertIn(edge["from"], step_ids)
            self.assertIn(edge["to"], step_ids)
        self.assertEqual(workflow["maxAutoCorrections"], 2)

    def test_timeline_f7_f8(self):
        fixture = self.load_t42_golden("timeline-f7-f8.json")
        expected = fixture["expected"]
        f7 = fixture["tasks"]["F7"]
        self.assertEqual([event["n"] for event in f7["events"]], expected["executionOrder"])
        self.assertEqual([audit["rev"] for audit in f7["audit"]], expected["auditOrder"])
        failed = [
            event["n"]
            for event in f7["events"]
            if event["kind"] == "result" and event["summary"] == "失败"
        ]
        self.assertEqual(failed, expected["failed"])
        self.assertIn("F8", fixture["tasks"])
        self.assertEqual(fixture["tasks"]["F8"]["events"][0]["n"], 4)

    def test_sequence_mapping_covers_all_32_steps(self):
        sequence = self.load_t42_golden("sequence.json")
        steps = sequence["steps"]
        self.assertEqual(
            [step["step"] for step in steps],
            [f"{i:02d}" for i in range(1, 33)],
        )
        self.assertTrue(
            {step["kind"] for step in steps}
            <= {"protocol", "harness", "internal", "user"}
        )
        for step in steps:
            self.assertTrue(step["operation"])
            self.assertTrue(step["actor"])
            self.assertTrue(step["expected"])

    def test_conflict_vectors(self):
        cases = {
            case["caseId"]: case
            for case in self.load_t42_golden("conflicts.json")["cases"]
        }
        self.assertEqual(len(cases), 7)
        for case in cases.values():
            self.assertIn("expectedStatus", case)
            self.assertTrue(case["expectedError"])
            self.assertTrue(case["description"])

        duplicate = cases["duplicate-seq-different-content"]
        self.assert_valid("envelope", duplicate["existing"], "existing event")
        self.assert_valid("envelope", duplicate["incoming"], "incoming event")
        self.assertEqual(duplicate["existing"]["streamId"], duplicate["incoming"]["streamId"])
        self.assertEqual(duplicate["existing"]["seq"], duplicate["incoming"]["seq"])
        self.assertNotEqual(duplicate["existing"]["payloadRef"], duplicate["incoming"]["payloadRef"])

        reused = cases["same-idempotency-key-different-payload"]
        self.assertEqual(reused["idempotencyKey"], "mobile-draft-81")
        self.assertNotEqual(reused["first"]["goalDigest"], reused["second"]["goalDigest"])
        self.assertEqual(reused["expectedStatus"], 409)

        self.assertEqual(
            cases["missing-required-field"]["expectedStatus"], 400
        )
        self.assertNotEqual(
            cases["stale-task-revision"]["expectedTaskRev"],
            cases["stale-task-revision"]["currentTaskRev"],
        )
        self.assertLess(
            cases["expired-approval"]["expiresAt"],
            cases["expired-approval"]["now"],
        )
        self.assertNotEqual(
            cases["workspace-or-preview-baseline-changed"]["previewWorkspaceRev"],
            cases["workspace-or-preview-baseline-changed"]["currentWorkspaceRev"],
        )
        self.assertNotEqual(
            cases["second-user-on-same-harness"]["sessionOwner"],
            cases["second-user-on-same-harness"]["actor"],
        )

    def test_openapi_contract_inventory(self):
        spec_path = CONTRACTS / "api/v1/openapi.yaml"
        spec = yaml.safe_load(spec_path.read_text())
        self.assertEqual(spec["openapi"], "3.1.0")
        expected_operations = {
            "P0a_createPairing",
            "P0b_confirmPairing",
            "P0c_revokeDevice",
            "P1_listProjectNodes",
            "P2_createTask",
            "AV1_preview",
            "AV1_createTask",
            "AV1_registerAttempt",
            "AV1_readAttempt",
            "AV1_submitBundle",
            "AV1_readReport",
            "AV1_readEvidence",
            "AV1_requestAction",
            "AV1_decideApproval",
            "P3_reviseGoal",
            "P4_requestCommand",
            "P5_holdTask",
            "P6_takeoverRun",
            "G1_compileGoal",
            "S1_listScenarioPacks",
            "S2_readScenarioPack",
            "T1_uploadTakeoverBundle",
            "T2_downloadTakeoverBundle",
            "Q1_readTask",
            "Q2_readTaskEvents",
            "Q3_readCommand",
            "Q4_readArtifact",
            "Q5_listTasks",
            "Q7_readRunHandoff",
            "Q8_projectOverview",
            "GH1_ingestGitHubIssue",
            "SOP1_listSops",
            "SOP2_readSop",
            "Q9_getTaskSop",
            "Q10_listEvidenceBundles",
            "Q11_listDevelopmentSessions",
            "Q12_readDevelopmentSession",
            "Q13_readEvidenceArtifact",
            "D1_heartbeat",
            "D2_pullCommands",
            "D3_claimCommand",
            "D4_submitReceipt",
            "D5_reportDevelopmentSession",
            "D6_reportOutputReceipt",
            "D7_reportOutputApply",
            "E1_ingestEvents",
            "E2_submitBundle",
            "E3_storeContextManifest",
            "A1_openApproval",
            "A2_readApproval",
            "A3_decideApproval",
            "A4_consumeCommand",
            "Q6_listContextManifests",
            "PR1_listProjects",
            "PR2_getProject",
            "PR3_registerNodeProject",
            "PR4_retireNodeProject",
        }
        operations = []
        for path, item in spec["paths"].items():
            for method, operation in item.items():
                if method not in {"get", "post", "put", "patch", "delete"}:
                    continue
                operations.append(operation["operationId"])
                if method in {"post", "put", "patch", "delete"}:
                    self.assertIn("requestBody", operation, operation["operationId"])
                    if operation["operationId"] == "AV1_preview":
                        self.assertEqual(path, "/acceptance/preview")
                        self.assertIn("410", operation["responses"])
                        self.assertNotIn("IdempotencyKey", json.dumps(operation))
                        continue
                    if operation["operationId"] == "GH1_ingestGitHubIssue":
                        # Public HMAC webhook: no Idempotency-Key/409; duplicate
                        # issues are handled by issue_tasks mapping (200).
                        continue
                    self.assertIn("409", operation["responses"], operation["operationId"])
                    parameters = operation.get("parameters", [])
                    has_idempotency = any(
                        parameter.get("$ref") == "#/components/parameters/IdempotencyKey"
                        or parameter.get("name") == "Idempotency-Key"
                        for parameter in parameters
                    )
                    self.assertTrue(has_idempotency, operation["operationId"])
        self.assertEqual(set(operations), expected_operations)
        self.assertEqual(len(operations), len(expected_operations))

        for schema in ("Goal", "Workflow", "EventEnvelope", "EvidenceBundle", "ContextManifest"):
            self.assertIn(schema, spec["components"]["schemas"])
        self.assertTrue(spec["components"]["parameters"]["IdempotencyKey"]["required"])

        def check_refs(node):
            if isinstance(node, dict):
                for key, value in node.items():
                    if key == "$ref" and isinstance(value, str) and value.startswith("../../"):
                        target = (spec_path.parent / value).resolve()
                        self.assertTrue(target.exists(), value)
                    check_refs(value)
            elif isinstance(node, list):
                for value in node:
                    check_refs(value)

        check_refs(spec)

    def test_p4_task_command_contract(self):
        spec = yaml.safe_load(
            (CONTRACTS / "api/v1/openapi.yaml").read_text()
        )
        operation = spec["paths"]["/tasks/{taskId}/commands"]["post"]
        self.assertEqual(operation["operationId"], "P4_requestCommand")
        request_ref = operation["requestBody"]["content"][
            "application/json"
        ]["schema"]["$ref"]
        self.assertEqual(
            request_ref,
            "#/components/schemas/TaskCommandRequest",
        )
        for status in ("202", "400", "403", "404", "409", "412", "422"):
            self.assertIn(status, operation["responses"])
        parameters = operation.get("parameters", [])
        self.assertTrue(
            any(
                parameter.get("$ref")
                == "#/components/parameters/IdempotencyKey"
                for parameter in parameters
            )
        )
        description = operation.get("description", "")
        for token in (
            "REQUEST_STOP",
            "CANCEL_RUN",
            "REQUEST_REPLAN",
            "STEER_RUN",
            "RETRY_OUTPUT_APPLY",
            "UNKNOWN",
            "UNSUPPORTED",
        ):
            self.assertIn(token, description)

        schema = spec["components"]["schemas"]["TaskCommandRequest"]
        self.assertEqual(
            set(schema["required"]),
            {"expectedTaskRev", "runId", "epoch", "kind", "reason"},
        )
        self.assertEqual(
            schema["properties"]["kind"]["enum"],
            ["REQUEST_STOP", "CANCEL_RUN", "REQUEST_REPLAN", "STEER_RUN", "RETRY_OUTPUT_APPLY"],
        )
        self.assertFalse(schema["additionalProperties"])
        accepted = spec["components"]["schemas"]["TaskCommandAccepted"]
        self.assertTrue(
            {"commandId", "status"}.issubset(accepted["required"])
        )
        self.assertTrue(
            {"taskId", "kind", "phase", "taskRev", "commandUrl"}.issubset(
                accepted["properties"]
            )
        )
        receipt_status = spec["components"]["schemas"]["ReceiptRequest"][
            "properties"
        ]["status"]
        self.assertIn("UNSUPPORTED", receipt_status["description"])

    def test_cancellation_and_control_projection_contract(self):
        spec = yaml.safe_load(
            (CONTRACTS / "api/v1/openapi.yaml").read_text()
        )
        projection = spec["components"]["schemas"]["TaskProjection"]
        for field in ("currentRunEpoch", "latestControlCommand"):
            self.assertIn(field, projection["properties"])
            self.assertNotIn(field, projection["required"])
        epoch = projection["properties"]["currentRunEpoch"]
        self.assertEqual(epoch["type"], ["string", "null"])
        latest = projection["properties"]["latestControlCommand"]
        options = latest["oneOf"]
        self.assertTrue(
            any(
                option.get("$ref")
                == "#/components/schemas/ControlCommandProjection"
                for option in options
            )
        )
        self.assertTrue(any(option.get("type") == "null" for option in options))

        control = spec["components"]["schemas"]["ControlCommandProjection"]
        expected_fields = {
            "commandId",
            "kind",
            "status",
            "runId",
            "epoch",
            "expectedPhase",
            "targetNodeId",
            "claimedBy",
            "nativeReceipt",
            "createdAt",
            "updatedAt",
            "instruction",
        }
        self.assertEqual(set(control["required"]), expected_fields)
        self.assertEqual(set(control["properties"]), expected_fields)
        self.assertEqual(
            set(control["properties"]["kind"]["enum"]),
            {"REQUEST_STOP", "CANCEL_RUN", "REQUEST_REPLAN", "STEER_RUN"},
        )
        for field in ("runId", "epoch", "targetNodeId", "claimedBy"):
            self.assertEqual(
                set(control["properties"][field]["type"]),
                {"string", "null"},
            )
        native_options = control["properties"]["nativeReceipt"]["oneOf"]
        self.assertTrue(
            any(
                option.get("$ref")
                == "#/components/schemas/ControlNativeReceipt"
                for option in native_options
            )
        )
        self.assertTrue(
            any(option.get("type") == "null" for option in native_options)
        )
        native = spec["components"]["schemas"]["ControlNativeReceipt"]
        self.assertTrue(
            {"receiptSeq", "status", "nativeRef", "observedAt", "reason"}
            <= set(native["properties"])
        )
        self.assertTrue(
            {"APPLIED", "REJECTED", "UNKNOWN", "UNSUPPORTED"}
            <= set(native["properties"]["status"]["enum"])
        )

        q1_description = spec["paths"]["/tasks/{taskId}"]["get"].get(
            "description",
            "",
        )
        for token in (
            "currentRunEpoch",
            "latestControlCommand",
            "STOPPING",
            "CANCELLED",
        ):
            self.assertIn(token, q1_description)
        p4_description = spec["paths"]["/tasks/{taskId}/commands"]["post"][
            "description"
        ]
        for token in (
            "START_RUN",
            "CORRECT",
            "RETURN_FOR_REVISION",
            "APPLIED",
            "REJECTED",
            "UNKNOWN",
            "STOPPING",
            "CANCELLED",
            "lease",
        ):
            self.assertIn(token, p4_description)
        d4_description = spec["paths"]["/commands/{commandId}/receipts"]["post"][
            "description"
        ]
        for token in (
            "START_RUN",
            "CORRECT",
            "RETURN_FOR_REVISION",
            "STOPPING",
            "CANCELLED",
            "lease",
            "COMMAND_FINAL",
        ):
            self.assertIn(token, d4_description)
        receipt_status = spec["components"]["schemas"]["ReceiptRequest"][
            "properties"
        ]["status"]["description"]
        for token in (
            "STOPPING",
            "CANCELLED",
            "START_RUN",
            "CORRECT",
            "RETURN_FOR_REVISION",
        ):
            self.assertIn(token, receipt_status)

    def test_p4_stopping_retry_contract(self):
        spec = yaml.safe_load(
            (CONTRACTS / "api/v1/openapi.yaml").read_text()
        )
        operation = spec["paths"]["/tasks/{taskId}/commands"]["post"]
        description = " ".join(operation["description"].split())
        for token in (
            "STOPPING",
            "CONTROL_IN_PROGRESS",
            "CONTROL_NOT_RETRYABLE",
            "INVALID_TASK_STATE",
            "REV_CONFLICT",
            "RUN_CONFLICT",
            "EPOCH_STALE",
            "KEY_REUSED",
            "UNSUPPORTED",
            "REJECTED",
            "UNKNOWN",
            "EXPIRED",
            "expectedPhase=STOPPING",
            "taskRev",
            "lease",
            "LEASE_EXPIRED",
            "automatic retry",
            "REQUEST_REPLAN",
        ):
            self.assertIn(token, description)
        self.assertNotIn("not stoppable by a second P4 command", description)

        conflict = operation["responses"]["409"]
        self.assertIn("description", conflict)
        for code in (
            "CONTROL_IN_PROGRESS",
            "CONTROL_NOT_RETRYABLE",
            "INVALID_TASK_STATE",
            "REV_CONFLICT",
            "RUN_CONFLICT",
            "KEY_REUSED",
        ):
            self.assertIn(code, conflict["description"])
        self.assertEqual(
            conflict["content"]["application/json"]["schema"]["$ref"],
            "#/components/schemas/Error",
        )
        precondition = operation["responses"]["412"]
        self.assertIn("EPOCH_STALE", precondition["description"])
        self.assertEqual(
            precondition["content"]["application/json"]["schema"]["$ref"],
            "#/components/schemas/Error",
        )
        self.assertEqual(
            operation["responses"]["202"]["content"]["application/json"][
                "schema"
            ]["$ref"],
            "#/components/schemas/TaskCommandAccepted",
        )

    def test_steer_run_contract(self):
        spec = yaml.safe_load(
            (CONTRACTS / "api/v1/openapi.yaml").read_text()
        )
        operation = spec["paths"]["/tasks/{taskId}/commands"]["post"]
        request = spec["components"]["schemas"]["TaskCommandRequest"]
        self.assertEqual(
            set(request["required"]),
            {"expectedTaskRev", "runId", "epoch", "kind", "reason"},
        )
        self.assertNotIn("instruction", request["required"])
        self.assertIn("STEER_RUN", request["properties"]["kind"]["enum"])
        instruction = request["properties"]["instruction"]
        self.assertEqual(instruction["type"], "string")
        self.assertEqual(instruction["maxLength"], 4000)
        for token in (
            "STEER_RUN",
            "Outer whitespace",
            "1..4000",
            "NUL",
            "Non-steer",
            "non-empty",
        ):
            self.assertIn(token, instruction["description"])

        description = operation["description"]
        for token in (
            "STEER_RUN",
            "PREPARING",
            "CORRECTING",
            "RUNNING",
            "INVALID_TASK_STATE",
            "STEER_IN_PROGRESS",
            "changes no task phase",
            "lease",
            "approval",
            "soft",
            "never expands permissions",
            "hard guards",
            "P0",
            "stale",
            "REJECTED",
            "createdAt",
            "record-only",
            "ignores `STEER_RUN`",
            "no approval binding",
            "A4 consumption",
        ):
            self.assertIn(token, description)
        self.assertIn(
            "unchanged current active phase/rev",
            operation["responses"]["202"]["description"],
        )
        conflict = operation["responses"]["409"]["description"]
        for token in ("STEER_IN_PROGRESS", "STEER_RUN is ignored"):
            self.assertIn(token, conflict)
        self.assertFalse(
            any("steer" in path.lower() for path in spec["paths"])
        )

        command = spec["components"]["schemas"]["CommandProjection"]
        self.assertTrue(
            {"instruction", "createdAt"}.issubset(command["required"])
        )
        self.assertEqual(
            command["properties"]["instruction"]["type"],
            ["string", "null"],
        )
        self.assertEqual(
            command["properties"]["createdAt"]["format"],
            "date-time",
        )
        d2 = spec["paths"]["/nodes/{nodeId}/commands"]["get"]
        for token in ("instruction", "createdAt", "F10", "STEER_RUN"):
            self.assertIn(token, d2["description"])
        q3 = spec["paths"]["/commands/{commandId}"]["get"]
        for token in ("instruction", "createdAt", "STEER_RUN"):
            self.assertIn(token, q3["description"])

        control = spec["components"]["schemas"]["ControlCommandProjection"]
        self.assertIn("instruction", control["required"])
        self.assertIn("instruction", control["properties"])
        self.assertEqual(
            control["properties"]["instruction"]["type"],
            ["string", "null"],
        )
        self.assertIn(
            "STEER_RUN",
            control["properties"]["kind"]["enum"],
        )
        self.assertIn(
            "record-only",
            control["properties"]["status"]["description"],
        )
        projection = spec["components"]["schemas"]["TaskProjection"]
        latest = projection["properties"]["latestControlCommand"]["description"]
        for token in (
            "STEER_RUN",
            "instruction",
            "createdAt",
            "P4 stop retry ignores `STEER_RUN`",
        ):
            self.assertIn(token, latest)
        q1 = spec["paths"]["/tasks/{taskId}"]["get"]["description"]
        for token in ("STEER_RUN", "latestControlCommand", "STOPPING"):
            self.assertIn(token, q1)

        d4 = spec["paths"]["/commands/{commandId}/receipts"]["post"]
        for token in (
            "STEER_RUN",
            "record-only",
            "HOLDING",
            "WAITING_DECISION",
            "VERIFYING",
            "STOPPING",
            "CANCELLED",
            "REJECTED",
            "never auto-inject",
        ):
            self.assertIn(token, d4["description"])
        receipt_status = spec["components"]["schemas"]["ReceiptRequest"][
            "properties"
        ]["status"]
        for token in ("STEER_RUN", "record-only", "CANCELLED", "REJECTED"):
            self.assertIn(token, receipt_status["description"])

    def test_takeover_run_contract(self):
        spec = yaml.safe_load(
            (CONTRACTS / "api/v1/openapi.yaml").read_text()
        )
        operation = spec["paths"]["/tasks/{taskId}/takeover"]["post"]
        self.assertEqual(operation["operationId"], "P6_takeoverRun")
        self.assertEqual(operation["tags"], ["tasks"])
        parameters = operation["parameters"]
        self.assertTrue(
            any(
                parameter.get("name") == "taskId"
                and parameter.get("required") is True
                for parameter in parameters
            )
        )
        self.assertTrue(
            any(
                parameter.get("$ref")
                == "#/components/parameters/IdempotencyKey"
                for parameter in parameters
            )
        )
        self.assertFalse(
            any(
                parameter.get("$ref")
                in {
                    "#/components/parameters/NodeToken",
                    "#/components/parameters/NodeId",
                }
                for parameter in parameters
            )
        )
        responses = operation["responses"]
        for status in ("202", "400", "401", "403", "404", "409", "412"):
            self.assertIn(status, responses)
        self.assertEqual(
            responses["202"]["content"]["application/json"]["schema"]["$ref"],
            "#/components/schemas/TakeoverResponse",
        )
        description = " ".join(operation["description"].split())
        for token in (
            "F25",
            "HOLDING",
            "WAITING_DECISION",
            "AWAITING_ACCEPTANCE",
            "PREPARING",
            "CORRECTING",
            "RUNNING",
            "cancel/stop before takeover",
            "QUEUED",
            "STOPPING",
            "CANCELLED",
            "DONE",
            "BLOCKED",
            "REV_CONFLICT",
            "RUN_CONFLICT",
            "EPOCH_STALE",
            "NO_ACTIVE_RUN",
            "NO_NODE_TARGET",
            "KEY_REUSED",
            "NODE_FORBIDDEN",
            "targetNodeId",
            "TARGET_NODE_UNAVAILABLE",
            "cross-node",
            "EXPORT_WORKSPACE",
            "EXPORT_PENDING",
            "takeoverId",
            "workspace-bundle",
            "TakeoverBundleUploaded",
            "latestTakeover",
            "currentRunNodeId",
            "takeoverFromRunId",
            "TaskTakeoverRequested",
            "ApprovalSuperseded",
            "CommandQueued",
            "TaskPhaseChanged",
            "no `RunClosed` event",
            "SUPERSEDED",
            "EXPIRED",
            "lease",
            "no goal version or run is created",
            "no A4 consumption",
            "latestHandoff",
            "same node",
            "1000",
            "NUL",
        ):
            self.assertIn(token, description)
        conflict = responses["409"]["description"]
        for code in (
            "INVALID_TASK_STATE",
            "REV_CONFLICT",
            "RUN_CONFLICT",
            "NO_ACTIVE_RUN",
            "NO_NODE_TARGET",
            "TARGET_NODE_UNAVAILABLE",
            "KEY_REUSED",
        ):
            self.assertIn(code, conflict)
        self.assertIn("EPOCH_STALE", responses["412"]["description"])

        request = spec["components"]["schemas"]["TakeoverRequest"]
        self.assertFalse(request["additionalProperties"])
        self.assertEqual(
            set(request["required"]),
            {"expectedTaskRev", "runId", "epoch", "reason"},
        )
        self.assertEqual(
            set(request["properties"]),
            {
                "expectedTaskRev",
                "runId",
                "epoch",
                "reason",
                "targetNodeId",
            },
        )
        self.assertEqual(
            request["properties"]["targetNodeId"]["type"],
            "string",
        )
        self.assertNotIn("targetNodeId", request["required"])
        self.assertEqual(request["properties"]["reason"]["maxLength"], 1000)
        for token in ("trimmed", "whitespace-only", "NUL"):
            self.assertIn(token, request["properties"]["reason"]["description"])

        response = spec["components"]["schemas"]["TakeoverResponse"]
        self.assertFalse(response["additionalProperties"])
        expected_fields = {
            "taskId",
            "fromRunId",
            "targetNodeId",
            "commandId",
            "phase",
            "taskRev",
            "goalVersion",
            "reason",
        }
        self.assertEqual(set(response["required"]), expected_fields)
        self.assertEqual(
            set(response["properties"]),
            expected_fields | {"takeoverId", "state"},
        )
        self.assertEqual(
            response["properties"]["state"]["enum"],
            ["EXPORT_PENDING"],
        )
        self.assertEqual(response["properties"]["phase"]["enum"], ["QUEUED"])

        command = spec["components"]["schemas"]["CommandProjection"]
        self.assertIn("takeoverFromRunId", command["required"])
        self.assertIn("takeoverId", command["required"])
        self.assertEqual(
            command["properties"]["takeoverFromRunId"]["type"],
            ["string", "null"],
        )
        d2 = " ".join(
            spec["paths"]["/nodes/{nodeId}/commands"]["get"][
                "description"
            ].split()
        )
        q3 = " ".join(
            spec["paths"]["/commands/{commandId}"]["get"][
                "description"
            ].split()
        )
        for text in (d2, q3):
            self.assertIn("takeoverFromRunId", text)
            self.assertIn("takeoverId", text)
        self.assertIn("fork the prior run's workspace", d2)
        self.assertIn("EXPORT_WORKSPACE", d2)

    def test_cross_node_takeover_contract(self):
        spec = yaml.safe_load(
            (CONTRACTS / "api/v1/openapi.yaml").read_text()
        )
        upload = spec["paths"][
            "/takeovers/{takeoverId}/workspace-bundle"
        ]["post"]
        self.assertEqual(upload["operationId"], "T1_uploadTakeoverBundle")
        self.assertEqual(upload["tags"], ["nodes"])
        upload_params = upload["parameters"]
        self.assertTrue(
            any(
                param.get("$ref") == "#/components/parameters/IdempotencyKey"
                for param in upload_params
            )
        )
        for ref in (
            "#/components/parameters/NodeToken",
            "#/components/parameters/NodeId",
        ):
            self.assertTrue(
                any(param.get("$ref") == ref for param in upload_params),
                ref,
            )
        self.assertTrue(
            any(
                param.get("name") == "takeoverId"
                and param.get("required") is True
                for param in upload_params
            )
        )
        self.assertEqual(
            upload["requestBody"]["content"]["application/json"]["schema"][
                "$ref"
            ],
            "#/components/schemas/TakeoverBundleUploadRequest",
        )
        for status in ("200", "400", "401", "403", "404", "409"):
            self.assertIn(status, upload["responses"])
        self.assertEqual(
            upload["responses"]["200"]["content"]["application/json"][
                "schema"
            ]["$ref"],
            "#/components/schemas/TakeoverBundleUploadResult",
        )
        upload_description = " ".join(upload["description"].split())
        for token in (
            "source node",
            "EXPORT_PENDING",
            "tar.gz",
            "sha256",
            "archiveBase64",
            "8 MiB",
            "TakeoverBundleUploaded",
            "CommandQueued",
            "READY",
            "NODE_FORBIDDEN",
            "TAKEOVER_STATE",
            "TARGET_NODE_UNAVAILABLE",
            "no state change",
        ):
            self.assertIn(token, upload_description)

        download = spec["paths"][
            "/takeovers/{takeoverId}/workspace-bundle"
        ]["get"]
        self.assertEqual(
            download["operationId"],
            "T2_downloadTakeoverBundle",
        )
        download_params = download["parameters"]
        for ref in (
            "#/components/parameters/NodeToken",
            "#/components/parameters/NodeId",
        ):
            self.assertTrue(
                any(param.get("$ref") == ref for param in download_params),
                ref,
            )
        for status in ("200", "401", "403", "404", "409"):
            self.assertIn(status, download["responses"])
        self.assertEqual(
            download["responses"]["200"]["content"]["application/json"][
                "schema"
            ]["$ref"],
            "#/components/schemas/TakeoverBundleDownload",
        )
        download_description = " ".join(download["description"].split())
        for token in (
            "target node",
            "No user",
            "READY",
            "CLAIMED",
            "TAKEOVER_STATE",
            "TAKEOVER_BUNDLE_UNAVAILABLE",
            "NODE_FORBIDDEN",
            "archiveBase64",
        ):
            self.assertIn(token, download_description)

        upload_request = spec["components"]["schemas"][
            "TakeoverBundleUploadRequest"
        ]
        self.assertFalse(upload_request["additionalProperties"])
        self.assertEqual(
            set(upload_request["required"]),
            {"format", "digest", "size", "archiveBase64"},
        )
        self.assertEqual(upload_request["properties"]["format"]["enum"], ["tar.gz"])
        self.assertIn("pattern", upload_request["properties"]["digest"])
        upload_result = spec["components"]["schemas"][
            "TakeoverBundleUploadResult"
        ]
        self.assertEqual(
            set(upload_result["required"]),
            {
                "takeoverId",
                "state",
                "targetNodeId",
                "startCommandId",
                "bundleDigest",
                "bundleSize",
            },
        )
        self.assertEqual(upload_result["properties"]["state"]["enum"], ["READY"])
        download_schema = spec["components"]["schemas"][
            "TakeoverBundleDownload"
        ]
        self.assertEqual(
            set(download_schema["required"]),
            {"format", "digest", "size", "archiveBase64"},
        )
        self.assertFalse(download_schema["additionalProperties"])

        task_projection = spec["components"]["schemas"]["TaskProjection"]
        self.assertIn("currentRunNodeId", task_projection["properties"])
        self.assertEqual(
            task_projection["properties"]["currentRunNodeId"]["type"],
            ["string", "null"],
        )
        self.assertIn("latestTakeover", task_projection["properties"])
        takeover_projection = spec["components"]["schemas"][
            "TakeoverProjection"
        ]
        expected_takeover_fields = {
            "takeoverId",
            "taskId",
            "state",
            "fromRunId",
            "fromEpoch",
            "fromGoalVersion",
            "sourceNodeId",
            "targetNodeId",
            "exportCommandId",
            "startCommandId",
            "toRunId",
            "bundleDigest",
            "bundleSize",
            "error",
            "reason",
            "createdAt",
            "updatedAt",
        }
        self.assertEqual(
            set(takeover_projection["required"]),
            expected_takeover_fields,
        )
        self.assertEqual(
            set(takeover_projection["properties"]),
            expected_takeover_fields,
        )
        self.assertEqual(
            takeover_projection["properties"]["state"]["enum"],
            ["EXPORT_PENDING", "READY", "CLAIMED", "FAILED"],
        )
        self.assertNotIn("archive", takeover_projection["properties"])
        self.assertNotIn("archiveBase64", takeover_projection["properties"])

        node_view = spec["components"]["schemas"]["NodeView"]
        self.assertEqual(node_view["properties"]["online"]["type"], "boolean")
        self.assertIn(
            "online window",
            " ".join(
                node_view["properties"]["online"]["description"].split()
            ),
        )
        claim = spec["components"]["schemas"]["ClaimResponse"]
        self.assertEqual(
            claim["properties"]["lease"]["type"],
            ["object", "null"],
        )
        self.assertEqual(
            claim["properties"]["expiresAt"]["type"],
            ["string", "null"],
        )
        d3 = " ".join(
            spec["paths"]["/commands/{commandId}/claim"]["post"][
                "description"
            ].split()
        )
        self.assertIn("EXPORT_WORKSPACE", d3)
        self.assertIn("without a lease", d3)
        self.assertIn("lease:null", d3)
        d4 = " ".join(
            spec["paths"]["/commands/{commandId}/receipts"]["post"][
                "description"
            ].split()
        )
        self.assertIn("EXPORT_WORKSPACE", d4)
        self.assertIn("FAILED", d4)
        self.assertIn("TAKEOVER_STATE", d4)
        q1 = " ".join(
            spec["paths"]["/tasks/{taskId}"]["get"]["description"].split()
        )
        for token in (
            "currentRunNodeId",
            "latestTakeover",
            "EXPORT_PENDING",
            "READY",
            "CLAIMED",
            "FAILED",
            "never contains workspace bundle bytes",
        ):
            self.assertIn(token, q1)

    def test_goal_compile_contract(self):
        spec = yaml.safe_load(
            (CONTRACTS / "api/v1/openapi.yaml").read_text()
        )
        path = spec["paths"]["/goals/compile"]
        self.assertEqual(set(path), {"post"})
        operation = path["post"]
        self.assertEqual(operation["operationId"], "G1_compileGoal")
        self.assertEqual(operation["tags"], ["goals"])
        parameters = operation["parameters"]
        self.assertEqual(len(parameters), 1)
        self.assertEqual(parameters[0]["name"], "Idempotency-Key")
        self.assertEqual(parameters[0]["in"], "header")
        self.assertFalse(parameters[0]["required"])
        self.assertFalse(
            any(
                parameter.get("$ref")
                in {
                    "#/components/parameters/NodeToken",
                    "#/components/parameters/NodeId",
                }
                for parameter in parameters
            )
        )
        self.assertEqual(
            operation["requestBody"]["content"]["application/json"]["schema"][
                "$ref"
            ],
            "#/components/schemas/GoalCompileRequest",
        )
        responses = operation["responses"]
        for status in ("200", "400", "401", "403", "409", "413"):
            self.assertIn(status, responses)
        self.assertEqual(
            responses["200"]["content"]["application/json"]["schema"]["$ref"],
            "#/components/schemas/GoalCompileResult",
        )
        description = " ".join(operation["description"].split())
        for token in (
            "Deterministic",
            "not an LLM",
            "stateless",
            "no persistence",
            "no side effects",
            "CANDIDATES_ONLY_REQUIRES_CONFIRMATION",
            "requiresConfirmation",
            "no auto-permission",
            "NODE_FORBIDDEN",
            "UNAUTHENTICATED",
            "NODE_FORBIDDEN",
            "Idempotency-Key",
            "405",
            "METHOD_NOT_ALLOWED",
            "REQUEST_TOO_LARGE",
            "8000",
            "NUL",
            "baseGoal",
            "acceptanceRefs",
            "sourceRefs",
            "AC\\d+",
            "只读查询",
            "Agent 全程只读",
            "禁止查询回填",
            "only modify",
            "do not modify",
            "IMPLIED",
            "isolated workspace",
            "protected files",
            "no query writeback",
            "agent writes",
            "bare `只读`",
            "unmapped",
            "manual contract required",
            "broad/unbounded",
            "absolute",
            "quoted",
            "example/citation",
            "query-writeback",
            "adversarial",
            "Source spans",
            "0-based",
            "64KB",
            "suggestedGoal",
            "without `digest`",
            "confirmedBy",
            "P3",
        ):
            self.assertIn(token, description)
        self.assertIn("no writes", responses["409"]["description"])
        self.assertIn("size limit", responses["413"]["description"])

        request = spec["components"]["schemas"]["GoalCompileRequest"]
        self.assertFalse(request["additionalProperties"])
        self.assertEqual(set(request["required"]), {"requirement"})
        self.assertEqual(
            set(request["properties"]),
            {"requirement", "baseGoal", "acceptanceRefs", "sourceRefs"},
        )
        requirement = request["properties"]["requirement"]
        self.assertEqual(requirement["minLength"], 1)
        self.assertEqual(requirement["maxLength"], 8000)
        self.assertIn("trimmed", requirement["description"])
        self.assertIn("NUL", requirement["description"])
        self.assertEqual(
            request["properties"]["baseGoal"]["$ref"],
            "#/components/schemas/Goal",
        )
        for field in ("acceptanceRefs", "sourceRefs"):
            schema = request["properties"][field]
            self.assertEqual(schema["minItems"], 1)
            self.assertEqual(schema["maxItems"], 32)
            self.assertEqual(schema["items"]["type"], "string")

        clause = spec["components"]["schemas"]["GoalCompileClause"]
        self.assertFalse(clause["additionalProperties"])
        self.assertEqual(
            set(clause["required"]),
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
        self.assertEqual(
            clause["properties"]["kind"]["enum"],
            ["ALLOW", "DENY", "REQUIREMENT", "ACCEPTANCE_REF"],
        )
        self.assertEqual(
            clause["properties"]["polarity"]["enum"],
            ["ALLOW", "DENY", "REQUIRE", "UNKNOWN"],
        )
        self.assertEqual(
            clause["properties"]["subject"]["enum"],
            ["DEVELOPMENT", "QUERY", "AGENT", "UNKNOWN"],
        )
        self.assertEqual(
            clause["properties"]["objectRef"]["type"],
            ["string", "null"],
        )
        self.assertEqual(
            clause["properties"]["confidence"]["enum"],
            ["HIGH", "MEDIUM", "LOW"],
        )
        self.assertIs(
            clause["properties"]["requiresConfirmation"]["const"], True
        )
        self.assertEqual(
            clause["properties"]["source"]["$ref"],
            "#/components/schemas/GoalCompileSource",
        )
        source = spec["components"]["schemas"]["GoalCompileSource"]
        self.assertEqual(
            set(source["required"]),
            {"kind", "quote", "start", "end", "derivedFrom"},
        )
        self.assertEqual(source["properties"]["kind"]["enum"], ["EXPLICIT", "IMPLIED"])
        self.assertEqual(source["properties"]["start"]["minimum"], 0)
        self.assertEqual(source["properties"]["end"]["minimum"], 0)
        self.assertEqual(
            source["properties"]["derivedFrom"]["type"],
            "array",
        )

        question = spec["components"]["schemas"]["GoalCompileQuestion"]
        self.assertEqual(
            set(question["required"]),
            {"questionId", "question", "reason", "relatedCandidateIds"},
        )
        for reason in (
            "AMBIGUOUS_READ_ONLY_SCOPE",
            "UNMAPPED_OBJECT",
            "CONFLICTING_ALLOW_DENY",
            "CONFLICTING_QUERY_WRITEBACK",
            "CONFLICTING_AGENT_WRITE",
            "UNBOUNDED_ALLOW",
            "UNSAFE_PATH",
            "EXCEPTION_UNSUPPORTED",
            "QUESTION_NOT_CONTRACT",
            "CITED_PERMISSION_IGNORED",
            "EXAMPLE_PERMISSION_IGNORED",
            "NO_CLAUSE_MATCHED",
        ):
            self.assertIn(reason, question["properties"]["reason"]["description"])

        result = spec["components"]["schemas"]["GoalCompileResult"]
        self.assertFalse(result["additionalProperties"])
        self.assertEqual(
            set(result["required"]),
            {
                "schemaVersion",
                "compilerVersion",
                "inputDigest",
                "generatedAt",
                "policy",
                "requiresConfirmation",
                "clauses",
                "unresolvedQuestions",
                "warnings",
            },
        )
        self.assertEqual(result["properties"]["schemaVersion"]["const"], "1")
        self.assertEqual(
            result["properties"]["compilerVersion"]["const"],
            "goal-compiler/1.0",
        )
        self.assertEqual(
            result["properties"]["policy"]["const"],
            "CANDIDATES_ONLY_REQUIRES_CONFIRMATION",
        )
        self.assertIs(
            result["properties"]["requiresConfirmation"]["const"], True
        )
        self.assertEqual(
            result["properties"]["suggestedGoal"]["$ref"],
            "#/components/schemas/Goal",
        )
        self.assertIn(
            "never includes `digest`",
            result["properties"]["suggestedGoal"]["description"],
        )
        self.assertEqual(
            result["properties"]["clauses"]["items"]["$ref"],
            "#/components/schemas/GoalCompileClause",
        )
        self.assertEqual(
            result["properties"]["unresolvedQuestions"]["items"]["$ref"],
            "#/components/schemas/GoalCompileQuestion",
        )

    def test_scenario_pack_contract(self):
        spec = yaml.safe_load(
            (CONTRACTS / "api/v1/openapi.yaml").read_text()
        )
        list_path = spec["paths"]["/scenario-packs"]
        self.assertEqual(set(list_path), {"get"})
        listing = list_path["get"]
        self.assertEqual(listing["operationId"], "S1_listScenarioPacks")
        self.assertEqual(listing["tags"], ["scenario"])
        self.assertEqual(listing.get("parameters", []), [])
        self.assertNotIn("requestBody", listing)
        for status in ("200", "401", "403"):
            self.assertIn(status, listing["responses"])
        self.assertEqual(
            listing["responses"]["200"]["content"]["application/json"][
                "schema"
            ]["$ref"],
            "#/components/schemas/ScenarioPackList",
        )
        list_description = " ".join(listing["description"].split())
        for token in (
            "User-only",
            "read-only",
            "401",
            "403 NODE_FORBIDDEN",
            "405 METHOD_NOT_ALLOWED",
            "no database writes",
            "schemaVersion",
            "ordered by id",
            "128KB",
            "controlled-fix",
            "dual-approval",
            "frontend-change",
            "read-only-query",
            "requiredApprovals",
            "two-approver quorum",
            "path:web/index.html",
            "path:ac/store.py",
            "datastore:business-rows",
            "defaultInstruction",
            "authoritative requirement",
            "goalTemplate.instructionRef",
            "placeholder",
            "runnable",
            "goalTemplate",
            "approvalPolicy",
            "acceptanceNote",
            "templateDigest",
            "AC_SCENARIO_PACKS_DIR",
            "warnings",
            "malformed",
            "duplicate",
            "built-ins win",
            "no executable",
            "static",
            "advisory",
            "no permission/approval override",
            "GET /v1/health",
            "scenarioPacks",
        ):
            self.assertIn(token, list_description)

        detail_path = spec["paths"]["/scenario-packs/{packId}"]
        self.assertEqual(set(detail_path), {"get"})
        detail = detail_path["get"]
        self.assertEqual(detail["operationId"], "S2_readScenarioPack")
        self.assertEqual(detail["tags"], ["scenario"])
        detail_params = detail["parameters"]
        self.assertEqual(len(detail_params), 1)
        self.assertEqual(detail_params[0]["name"], "packId")
        self.assertTrue(detail_params[0]["required"])
        self.assertFalse(
            any(
                parameter.get("$ref")
                in {
                    "#/components/parameters/NodeToken",
                    "#/components/parameters/NodeId",
                }
                for parameter in detail_params
            )
        )
        for status in ("200", "401", "403", "404"):
            self.assertIn(status, detail["responses"])
        self.assertEqual(
            detail["responses"]["200"]["content"]["application/json"]["schema"][
                "$ref"
            ],
            "#/components/schemas/ScenarioPack",
        )
        detail_description = " ".join(detail["description"].split())
        for token in (
            "User-only",
            "read-only",
            "404 NOT_FOUND",
            "403 NODE_FORBIDDEN",
            "405 METHOD_NOT_ALLOWED",
            "goalTemplate",
            "defaultInstruction",
            "authoritative requirement",
            "runnable",
            "templateDigest",
            "advisory",
            "task goal/P3 remains authoritative",
        ):
            self.assertIn(token, detail_description)

        pack_list = spec["components"]["schemas"]["ScenarioPackList"]
        self.assertFalse(pack_list["additionalProperties"])
        self.assertEqual(set(pack_list["required"]), {"schemaVersion", "packs"})
        self.assertEqual(pack_list["properties"]["schemaVersion"]["const"], "1")
        self.assertEqual(
            pack_list["properties"]["packs"]["items"]["$ref"],
            "#/components/schemas/ScenarioPack",
        )
        pack = spec["components"]["schemas"]["ScenarioPack"]
        self.assertFalse(pack["additionalProperties"])
        required_pack_fields = {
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
        }
        self.assertEqual(set(pack["required"]), required_pack_fields)
        self.assertEqual(
            set(pack["properties"]),
            required_pack_fields | {"templateDigest"},
        )
        self.assertEqual(pack["properties"]["schemaVersion"]["const"], "1")
        self.assertEqual(
            pack["properties"]["riskLevel"]["enum"],
            ["LOW", "MEDIUM", "HIGH"],
        )
        self.assertEqual(
            pack["properties"]["goalTemplate"]["$ref"],
            "#/components/schemas/Goal",
        )
        self.assertIn(
            "authoritative requirement",
            pack["description"],
        )
        self.assertIn(
            "instructionRef` must equal `defaultInstruction",
            pack["description"],
        )
        self.assertIn(
            "Authoritative requirement text",
            pack["properties"]["defaultInstruction"]["description"],
        )
        self.assertIn(
            "instructionRef` must equal",
            pack["properties"]["goalTemplate"]["description"],
        )
        self.assertEqual(
            pack["properties"]["approvalPolicy"]["$ref"],
            "#/components/schemas/ScenarioPackApprovalPolicy",
        )
        self.assertEqual(
            pack["properties"]["defaultInstruction"]["maxLength"],
            8000,
        )
        self.assertIn("pattern", pack["properties"]["id"])
        self.assertIn("pattern", pack["properties"]["version"])
        self.assertIn("pattern", pack["properties"]["templateDigest"])
        for forbidden in (
            "exec",
            "script",
            "command",
            "shell",
            "prompt",
            "promptTemplate",
            "tools",
            "permissions",
            "hooks",
        ):
            self.assertNotIn(forbidden, pack["properties"])
        approval = spec["components"]["schemas"]["ScenarioPackApprovalPolicy"]
        self.assertFalse(approval["additionalProperties"])
        self.assertEqual(
            set(approval["required"]),
            {"correction", "final", "makerChecker", "requiredApprovals"},
        )
        self.assertEqual(approval["properties"]["correction"]["const"], "required")
        self.assertEqual(approval["properties"]["final"]["const"], "required")
        self.assertEqual(approval["properties"]["makerChecker"]["type"], "boolean")
        self.assertEqual(
            approval["properties"]["requiredApprovals"]["type"],
            "integer",
        )
        self.assertEqual(
            approval["properties"]["requiredApprovals"]["minimum"],
            1,
        )
        self.assertEqual(
            approval["properties"]["requiredApprovals"]["maximum"],
            5,
        )
        approval_description = " ".join(approval["description"].split())
        for token in (
            "controlled-fix",
            "dual-approval",
            "requiredApprovals",
            "default to false",
            "non-boolean",
        ):
            self.assertIn(token, approval_description)
        origin = spec["components"]["schemas"]["ScenarioPackOrigin"]
        self.assertEqual(set(origin["required"]), {"id", "version"})
        self.assertEqual(
            set(origin["properties"]),
            {"id", "version", "name", "riskLevel", "templateDigest"},
        )

        create_request = spec["components"]["schemas"]["TaskCreateRequest"]
        self.assertIn("scenarioPackId", create_request["properties"])
        self.assertIn("scenarioPackVersion", create_request["properties"])
        self.assertNotIn("scenarioPackId", create_request["required"])
        self.assertNotIn("scenarioPackVersion", create_request["required"])
        p2 = spec["paths"]["/tasks"]["post"]
        self.assertIn("404", p2["responses"])
        self.assertIn("409", p2["responses"])
        p2_description = " ".join(p2["description"].split())
        for token in (
            "scenarioPackId",
            "scenarioPackVersion",
            "404 NOT_FOUND",
            "SCENARIO_PACK_VERSION_MISMATCH",
            "KEY_REUSED",
            "advisory",
            "goal remains",
            "unchanged",
        ):
            self.assertIn(token, p2_description)

        task_projection = spec["components"]["schemas"]["TaskProjection"]
        self.assertIn("scenarioPack", task_projection["properties"])
        self.assertEqual(
            task_projection["properties"]["scenarioPack"]["oneOf"][0]["$ref"],
            "#/components/schemas/ScenarioPackOrigin",
        )
        self.assertEqual(
            task_projection["properties"]["scenarioPack"]["oneOf"][1]["type"],
            "null",
        )
        task_summary = spec["components"]["schemas"]["TaskSummary"]
        self.assertIn("scenarioPackId", task_summary["properties"])
        self.assertIn("scenarioPackVersion", task_summary["properties"])
        q1 = " ".join(
            spec["paths"]["/tasks/{taskId}"]["get"]["description"].split()
        )
        self.assertIn("scenarioPack", q1)
        self.assertIn("P3 goal", q1)
        q5 = " ".join(
            spec["paths"]["/tasks"]["get"]["description"].split()
        )
        self.assertIn("scenarioPackId", q5)
        self.assertIn("scenarioPackVersion", q5)

    def test_maker_checker_contract(self):
        spec = yaml.safe_load(
            (CONTRACTS / "api/v1/openapi.yaml").read_text()
        )
        info = " ".join(spec["info"]["description"].split())
        for token in (
            "X-Authenticated-Roles",
            "AC_IDENTITY_ROLES_HEADER",
            "AC_APPROVER_SUBJECTS",
            "oauth2-proxy/Keycloak",
            "maker-checker",
            "approval governance",
            "migration 017",
            "requiredApprovals",
            "dual-approval",
            "veto",
            "APPROVAL_ALREADY_DECIDED",
            "ApprovalDecisionRecorded",
            "partiallyApproved",
            "decisions.recorded",
            "AC_NOTIFY_EVENTS",
        ):
            self.assertIn(token, info)

        policy = spec["components"]["schemas"]["TaskApprovalPolicy"]
        self.assertFalse(policy["additionalProperties"])
        self.assertEqual(
            set(policy["required"]),
            {"correction", "final", "makerChecker", "requiredApprovals"},
        )
        self.assertEqual(policy["properties"]["correction"]["const"], "required")
        self.assertEqual(policy["properties"]["final"]["const"], "required")
        self.assertEqual(policy["properties"]["makerChecker"]["type"], "boolean")
        self.assertEqual(
            policy["properties"]["requiredApprovals"]["type"],
            "integer",
        )
        request_policy = spec["components"]["schemas"][
            "TaskApprovalPolicyRequest"
        ]
        self.assertFalse(request_policy["additionalProperties"])
        self.assertEqual(set(request_policy["required"]), {"makerChecker"})
        self.assertEqual(
            set(request_policy["properties"]),
            {"makerChecker", "requiredApprovals"},
        )
        self.assertEqual(
            spec["components"]["schemas"]["TaskCreateRequest"]["properties"][
                "approvalPolicy"
            ]["$ref"],
            "#/components/schemas/TaskApprovalPolicyRequest",
        )
        self.assertNotIn(
            "approvalPolicy",
            spec["components"]["schemas"]["TaskCreateRequest"]["required"],
        )
        projection = spec["components"]["schemas"]["TaskProjection"]
        self.assertEqual(
            projection["properties"]["approvalPolicy"]["$ref"],
            "#/components/schemas/TaskApprovalPolicy",
        )
        summary = spec["components"]["schemas"]["TaskSummary"]
        self.assertEqual(
            summary["properties"]["makerCheckerRequired"]["type"],
            "boolean",
        )
        self.assertEqual(
            summary["properties"]["requiredApprovals"]["type"],
            "integer",
        )
        approval = spec["components"]["schemas"]["ApprovalProjection"]
        for field in (
            "actor",
            "decidedBy",
            "choice",
            "requiredApprovals",
            "decisionCount",
            "approvalsRemaining",
            "decisionReason",
            "decisions",
        ):
            self.assertIn(field, approval["properties"])
        for field in (
            "requiredApprovals",
            "decisionCount",
            "approvalsRemaining",
            "decisionReason",
            "decisions",
        ):
            self.assertIn(field, approval["required"])
        decision_view = spec["components"]["schemas"]["ApprovalDecisionView"]
        self.assertEqual(
            set(decision_view["required"]),
            # Stage 15A: annotations always present ([] when none/legacy).
            {"decisionId", "actor", "choice", "reason", "annotations", "decidedAt"},
        )
        self.assertEqual(
            decision_view["properties"]["reason"]["type"],
            ["string", "null"],
        )
        self.assertEqual(
            decision_view["properties"]["reason"]["maxLength"],
            2000,
        )
        self.assertEqual(
            approval["properties"]["decisionReason"]["type"],
            ["string", "null"],
        )
        decision_response = spec["components"]["schemas"][
            "ApprovalDecisionResponse"
        ]
        for field in (
            "approvalState",
            "requiredApprovals",
            "decisionCount",
            "approvalsRemaining",
            "taskPhase",
            "approvalRev",
            "commandId",
        ):
            self.assertIn(field, decision_response["properties"])

        p2 = spec["paths"]["/tasks"]["post"]
        p2_description = " ".join(p2["description"].split())
        for token in (
            "approvalPolicy",
            "APPROVAL_POLICY_CONFLICT",
            "KEY_REUSED",
            "approval governance",
            "F25",
            "requiredApprovals",
            "APPROVAL_POLICY_CONFLICT",
        ):
            self.assertIn(token, p2_description)

        a3_path = spec["paths"]["/approvals/{approvalId}/decisions"]["post"]
        a3 = " ".join(a3_path["description"].split())
        for token in (
            "non-maker-checker",
            "F25",
            "403 FORBIDDEN",
            "managed Harness session belongs to another subject",
            "SELF_APPROVAL_FORBIDDEN",
            "maker-checker requires a different approver; task creator cannot decide",
            "APPROVER_NOT_AUTHORIZED",
            "actor is not an authorized approver for this project",
            "decidedBy",
            "X-Authenticated-Roles",
            "AC_IDENTITY_ROLES_HEADER",
            "comma-separated or JSON array",
            "project-specific `<project>:approver`",
            "global `approver`",
            "AC_APPROVER_SUBJECTS",
            "project:subject",
            "bare `subject`",
            "Default oauth2-proxy/Keycloak deployments do NOT map roles",
            "INVALID_ROLES",
            "Dev mode",
            "creator self-approval remains forbidden",
            "approval governance only",
            "never grants P3, P4, hold, takeover",
            "requiredApprovals",
            "Quorum",
            "CORRECT",
            "ACCEPT",
            "veto",
            "APPROVAL_ALREADY_DECIDED",
            "actor has already recorded a decision for this approval",
            "approvalState:\"PENDING\"",
            "ApprovalDecisionRecorded",
            "approvalsRemaining",
            "decisionCount",
            "APPROVAL_FINAL",
            "REV_CONFLICT",
            "Legacy DECIDED approvals",
            "Reviewer reason (Stage 7B)",
            "reason must be a string",
            "reason must be at most 2000 characters",
            "422 VALIDATION_ERROR",
            "normalized reason participates in the A3",
            "decisions[].reason",
            "decisionReason",
            "audit export",
            "excluded from overview/needs/notifier",
            "untrusted guidance",
            "never expands permissions, write policy, deny/allow clauses or approval authority",
            "CANCEL/ACCEPT invoke no model turn",
            "not persisted in node events/evidence/context manifests",
        ):
            self.assertIn(token, a3)
        self.assertIn("400", a3_path["responses"])
        self.assertIn("403", a3_path["responses"])
        self.assertIn("422", a3_path["responses"])

        q1 = " ".join(
            spec["paths"]["/tasks/{taskId}"]["get"]["description"].split()
        )
        for token in (
            "approvalPolicy",
            "makerChecker",
            "requiredApprovals",
            "approvalsRemaining",
            "authorized approver",
            "non-maker tasks of other subjects remain forbidden",
            "Q1/Q2/Q5/Q6",
            "P3/P4/hold/takeover",
            "decisions:[{decisionId, actor, choice, reason, annotations, decidedAt}]",
            "decisionReason",
            "never in overview, needs or notifier payloads",
        ):
            self.assertIn(token, q1)
        q5 = " ".join(
            spec["paths"]["/tasks"]["get"]["description"].split()
        )
        for token in (
            "makerCheckerRequired",
            "requiredApprovals",
            "no `creator` filter",
            "own tasks plus maker-checker tasks",
            "creator=<caller>",
            "creator=<other>",
            "Non-approvers keep the existing own-tasks-only",
            "403 FORBIDDEN",
            "P3/P4/hold/takeover",
        ):
            self.assertIn(token, q5)
        q2 = " ".join(
            spec["paths"]["/tasks/{taskId}/events"]["get"]["description"].split()
        )
        for token in (
            "authorized maker-checker approver",
            "non-maker tasks of other subjects and non-approvers remain forbidden",
        ):
            self.assertIn(token, q2)
        q6 = " ".join(
            spec["paths"]["/tasks/{taskId}/context-manifests"]["get"][
                "description"
            ].split()
        )
        for token in (
            "authorized maker-checker approver",
            "non-maker tasks of others remain forbidden",
        ):
            self.assertIn(token, q6)

    def test_project_overview_contract(self):
        spec = yaml.safe_load(
            (CONTRACTS / "api/v1/openapi.yaml").read_text()
        )
        overview_path = spec["paths"]["/projects/{projectId}/overview"]
        self.assertEqual(set(overview_path), {"get"})
        operation = overview_path["get"]
        self.assertEqual(operation["operationId"], "Q8_projectOverview")
        self.assertEqual(operation["tags"], ["projects"])
        parameters = operation["parameters"]
        self.assertEqual(len(parameters), 1)
        self.assertEqual(parameters[0]["name"], "projectId")
        self.assertTrue(parameters[0]["required"])
        self.assertIn("pattern", parameters[0]["schema"])
        self.assertFalse(
            any(
                parameter.get("$ref")
                in {
                    "#/components/parameters/NodeToken",
                    "#/components/parameters/NodeId",
                }
                for parameter in parameters
            )
        )
        self.assertNotIn("requestBody", operation)
        for status in ("200", "400", "401", "403"):
            self.assertIn(status, operation["responses"])
        self.assertNotIn("404", operation["responses"])
        self.assertEqual(
            operation["responses"]["200"]["content"]["application/json"][
                "schema"
            ]["$ref"],
            "#/components/schemas/ProjectOverview",
        )
        description = " ".join(operation["description"].split())
        for token in (
            "Read-only",
            "SELECTs",
            "old-DB safe",
            "403 NODE_FORBIDDEN",
            "401 UNAUTHENTICATED",
            "405",
            "project access is required for the project overview",
            "never 404",
            "400 INVALID_REQUEST",
            "read-only",
            "never grants P3/P4/takeover/hold",
            "queueTruncated",
            "projectPendingApprovals",
            "oldest first",
            "Creator self-approval never appears",
            "last24h",
            "last7d",
            "created",
            "KIND:CHOICE",
            "CORRECTION:CORRECT",
            "FINAL:RETURN",
            "updated_at - created_at",
            "rounded to 2",
            "sampleCount",
            "scenarioUsage",
            "null,null",
            "online window",
            "at most 64",
            "EXPORT_WORKSPACE",
            "run_handoffs",
            "outboxEvents",
            "deliveriesByStatus",
            "PENDING/RETRY/SENT/FAILED",
            "no goal instructions",
            "boundFacts",
            "preview",
            "reviewer reasons",
            "tokens/cookies/secrets",
            "notification target URLs",
            "no digest is computed",
            "partiallyApproved",
            "decisions.recorded",
            "approval_decisions",
            "requiredApprovals",
            "decisionCount",
            "approvalsRemaining",
            "never returned by this overview (nor by needs/notifier)",
            "issueLinked",
            "issueOrigin",
            "issue_tasks",
            "migration-018",
            "GitHub issue",
        ):
            self.assertIn(token, description)

        overview = spec["components"]["schemas"]["ProjectOverview"]
        self.assertFalse(overview["additionalProperties"])
        self.assertEqual(
            set(overview["required"]),
            {
                "schemaVersion",
                "projectId",
                "generatedAt",
                "access",
                "tasks",
                "approvals",
                "queue",
                "queueLimit",
                "queueTruncated",
                "projectPendingApprovals",
                "nodes",
                "controls",
                "notifications",
                "evidence",
                "audit",
            },
        )
        self.assertEqual(
            set(overview["properties"]),
            set(overview["required"]),
        )
        self.assertEqual(
            overview["properties"]["schemaVersion"]["const"],
            "1",
        )
        self.assertEqual(
            overview["properties"]["queue"]["maxItems"],
            20,
        )
        self.assertEqual(
            overview["properties"]["queue"]["items"]["$ref"],
            "#/components/schemas/ProjectOverviewQueueItem",
        )
        self.assertEqual(
            overview["properties"]["queueLimit"]["const"],
            20,
        )
        self.assertEqual(
            overview["properties"]["queueTruncated"]["type"],
            "boolean",
        )
        self.assertEqual(
            overview["properties"]["projectPendingApprovals"]["type"],
            "integer",
        )
        for field, schema_name in (
            ("access", "ProjectOverviewAccess"),
            ("tasks", "ProjectOverviewTasks"),
            ("approvals", "ProjectOverviewApprovals"),
            ("nodes", "ProjectOverviewNodes"),
            ("controls", "ProjectOverviewControls"),
            ("notifications", "ProjectOverviewNotifications"),
            ("evidence", "ProjectOverviewEvidence"),
            ("audit", "ProjectOverviewAudit"),
        ):
            self.assertEqual(
                overview["properties"][field]["$ref"],
                f"#/components/schemas/{schema_name}",
            )
        access = spec["components"]["schemas"]["ProjectOverviewAccess"]
        self.assertEqual(
            set(access["required"]),
            {"canApproveMakerChecker", "projectScopedRole"},
        )
        tasks = spec["components"]["schemas"]["ProjectOverviewTasks"]
        self.assertEqual(
            set(tasks["properties"]["byPhase"]["required"]),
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
        self.assertEqual(
            tasks["properties"]["scenarioUsage"]["items"]["$ref"],
            "#/components/schemas/ProjectOverviewScenarioUsage",
        )
        self.assertIn("issueLinked", tasks["required"])
        self.assertEqual(
            tasks["properties"]["issueLinked"]["type"],
            "integer",
        )
        scenario = spec["components"]["schemas"][
            "ProjectOverviewScenarioUsage"
        ]
        self.assertEqual(
            set(scenario["required"]),
            {"scenarioPackId", "scenarioPackVersion", "count"},
        )
        approvals = spec["components"]["schemas"]["ProjectOverviewApprovals"]
        self.assertIn("partiallyApproved", approvals["required"])
        self.assertEqual(
            approvals["properties"]["partiallyApproved"]["type"],
            "integer",
        )
        self.assertEqual(
            set(approvals["properties"]["byState"]["required"]),
            {"PENDING", "DECIDED", "EXPIRED", "SUPERSEDED"},
        )
        self.assertEqual(
            set(approvals["properties"]["byKind"]["required"]),
            {"CORRECTION", "FINAL"},
        )
        decisions = spec["components"]["schemas"]["ProjectOverviewDecisions"]
        self.assertIn("recorded", decisions["required"])
        self.assertEqual(
            decisions["properties"]["recorded"]["type"],
            "integer",
        )
        self.assertEqual(
            set(decisions["properties"]["byKindChoice"]["required"]),
            {
                "CORRECTION:CORRECT",
                "CORRECTION:REPLAN",
                "CORRECTION:REQUEST_REVISION",
                "CORRECTION:CANCEL",
                "FINAL:ACCEPT",
                "FINAL:RETURN",
            },
        )
        wait = spec["components"]["schemas"]["ProjectOverviewWait"]
        self.assertEqual(
            set(wait["properties"]["byKind"]["required"]),
            {"CORRECTION", "FINAL"},
        )
        queue_item = spec["components"]["schemas"][
            "ProjectOverviewQueueItem"
        ]
        self.assertFalse(queue_item["additionalProperties"])
        self.assertEqual(
            set(queue_item["required"]),
            {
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
            },
        )
        for forbidden in (
            "goal",
            "instructionRef",
            "boundFacts",
            "preview",
            "reason",
            "actor",
            "choice",
            "evidence",
        ):
            self.assertNotIn(forbidden, queue_item["properties"])
        self.assertEqual(
            queue_item["properties"]["issueOrigin"]["oneOf"][0]["$ref"],
            "#/components/schemas/IssueOrigin",
        )
        self.assertEqual(
            queue_item["properties"]["issueOrigin"]["oneOf"][1]["type"],
            "null",
        )
        nodes = spec["components"]["schemas"]["ProjectOverviewNodes"]
        self.assertEqual(nodes["properties"]["items"]["maxItems"], 64)
        node = spec["components"]["schemas"]["ProjectOverviewNode"]
        self.assertEqual(
            set(node["required"]),
            {"nodeId", "online", "lastSeen", "harness"},
        )
        commands = spec["components"]["schemas"]["ProjectOverviewCommands"]
        self.assertEqual(
            set(commands["properties"]["byKind"]["required"]),
            {
                "START_RUN",
                "CORRECT",
                "RETURN_FOR_REVISION",
                "REQUEST_STOP",
                "CANCEL_RUN",
                "REQUEST_REPLAN",
                "STEER_RUN",
                "EXPORT_WORKSPACE",
            },
        )
        self.assertEqual(
            set(commands["properties"]["byStatus"]["required"]),
            {
                "PENDING",
                "DELIVERED",
                "ACCEPTED",
                "APPLIED",
                "REJECTED",
                "EXPIRED",
                "UNKNOWN",
            },
        )
        steer = spec["components"]["schemas"]["ProjectOverviewSteer"]
        self.assertEqual(
            set(steer["required"]),
            {"total", "APPLIED", "REJECTED", "UNSUPPORTED", "UNKNOWN"},
        )
        takeovers = spec["components"]["schemas"][
            "ProjectOverviewTakeovers"
        ]
        self.assertEqual(
            set(takeovers["properties"]["byState"]["required"]),
            {"EXPORT_PENDING", "READY", "CLAIMED", "FAILED"},
        )
        notifications = spec["components"]["schemas"][
            "ProjectOverviewNotifications"
        ]
        self.assertEqual(
            set(notifications["properties"]["deliveriesByStatus"]["required"]),
            {"PENDING", "RETRY", "SENT", "FAILED"},
        )
        self.assertEqual(
            set(spec["components"]["schemas"]["ProjectOverviewEvidence"]["required"]),
            {"contextManifests", "evidenceBundles", "handoffs"},
        )
        self.assertEqual(
            set(spec["components"]["schemas"]["ProjectOverviewAudit"]["required"]),
            {"outboxEvents"},
        )

    def test_sop_stage2_contract(self):
        spec = yaml.safe_load(
            (CONTRACTS / "api/v1/openapi.yaml").read_text()
        )
        # SOP catalog + immutable detail (user-only, GET only).
        catalog = spec["paths"]["/sops"]
        self.assertEqual(set(catalog), {"get"})
        self.assertEqual(catalog["get"]["operationId"], "SOP1_listSops")
        self.assertEqual(catalog["get"]["tags"], ["sops"])
        self.assertEqual(catalog.get("parameters", []), [])
        catalog_desc = " ".join(catalog["get"]["description"].split())
        for token in (
            "User-only",
            "403 NODE_FORBIDDEN",
            "401",
            "405",
            "migration 019",
            "timeline-change@1",
            "stageCount 10",
            "workflowDigest",
            "No authoring/publish/hot-reload",
        ):
            self.assertIn(token, catalog_desc)
        for status in ("200", "401", "403", "405"):
            self.assertIn(status, catalog["get"]["responses"])
        detail = spec["paths"]["/sops/{sopId}/versions/{version}"]["get"]
        self.assertEqual(detail["operationId"], "SOP2_readSop")
        self.assertEqual(detail["tags"], ["sops"])
        detail_params = {param["name"]: param for param in detail["parameters"]}
        self.assertEqual(set(detail_params), {"sopId", "version"})
        self.assertIn("pattern", detail_params["sopId"]["schema"])
        self.assertIn("pattern", detail_params["version"]["schema"])
        for status in ("200", "400", "401", "403", "404", "405"):
            self.assertIn(status, detail["responses"])
        detail_desc = " ".join(detail["description"].split())
        for token in ("immutable", "workflowDigest", "golden S00-S80", "allowedActions"):
            self.assertIn(token, detail_desc)

        # Q9/Q10: same auth as Q1/Q6, node-marked parameters, GET only.
        q9_path = spec["paths"]["/tasks/{taskId}/sop"]
        self.assertEqual(set(q9_path), {"get"})
        q9 = q9_path["get"]
        self.assertEqual(q9["operationId"], "Q9_getTaskSop")
        self.assertEqual(q9["tags"], ["read"])
        q9_desc = " ".join(q9["description"].split())
        for token in (
            "Profile A",
            "Same authorization as Q1/Q6",
            "creator with project claims/device",
            "maker-checker authorized approver",
            "assigned-node",
            "historical run",
            "prior-run approvals/bundles/evidence are never mixed",
            "SELECTs only",
            "sopState",
            "LEGACY_UNAVAILABLE",
            "UNSUPPORTED_SOP_REF",
            "CONFLICT",
            "BLOCKED",
            "DONE",
            "stage2-readonly-profile-a",
            "NOT_OBSERVABLE",
            "UNVERIFIED/NOT_OBSERVABLE are never PASS",
            "B0",
            "X1",
            "audit-record",
            "LEASE_EXPIRED",
            "SOP_CONFLICT",
            "allowedActions",
            "advisory",
            "never authorization",
            "APPROVAL_EXPIRED",
            "APPROVAL_REVOKED",
            "APPROVAL_SUPERSEDED",
            "E-S70-S80/E-S70-S40 `FAIL`",
            "E-S50-S40/E-S50-S00 `FAIL`",
            "run.historical:true",
            "E-S20-S30 is `UNKNOWN`/ANALYSIS_NOT_OBSERVABLE",
            "S60 is `NOT_STARTED`",
            "`WAITING` when VERIFYING with no bundle",
            "Conflict coherence",
            "Lease-blocked coherence",
            "LEASE_NOT_ACTIVE",
            "`allowedActions` is `[]` whenever",
            "Q9 never returns instruction text, boundFacts/preview",
            "No write/transition API",
        ):
            self.assertIn(token, q9_desc)
        q9_param_names = {p["name"] for p in q9["parameters"] if "name" in p}
        self.assertEqual(q9_param_names, {"taskId", "runId"})
        q9_refs = {p.get("$ref") for p in q9["parameters"] if "$ref" in p}
        self.assertIn("#/components/parameters/NodeToken", q9_refs)
        self.assertIn("#/components/parameters/NodeId", q9_refs)
        for status in ("200", "400", "401", "403", "404", "405"):
            self.assertIn(status, q9["responses"])
        self.assertEqual(
            q9["responses"]["200"]["content"]["application/json"]["schema"][
                "$ref"
            ],
            "#/components/schemas/TaskSopProjection",
        )

        q10 = spec["paths"]["/tasks/{taskId}/evidence-bundles"]["get"]
        self.assertEqual(q10["operationId"], "Q10_listEvidenceBundles")
        q10_desc = " ".join(q10["description"].split())
        for token in (
            "Same auth as Q1/Q6/Q9",
            "limit",
            "1..20",
            "default 10",
            "truncated",
            "Newest first",
            "never mixes prior runs",
            "bounded to 500 chars",
            "contentRef",
            "contentDigest",
            "contentSizeBytes",
            "contentKind",
            "contentMediaType",
            "Q13",
            "contentTruncated",
            "projectionTruncated",
            "truncatedFields",
            "assertionsTruncated",
            "unresolvedEffectsTruncated",
            "missingAssertionsTruncated",
            "preserves",
            "Historical",
            "no raw artifact bytes/workspace content/manifests/preview/instruction",
            "read-only SELECTs only",
        ):
            self.assertIn(token, q10_desc)
        q10_param_names = {p["name"] for p in q10["parameters"] if "name" in p}
        self.assertEqual(q10_param_names, {"taskId", "runId", "limit"})
        q10_refs = {p.get("$ref") for p in q10["parameters"] if "$ref" in p}
        self.assertIn("#/components/parameters/NodeToken", q10_refs)
        self.assertEqual(
            q10["responses"]["200"]["content"]["application/json"]["schema"][
                "$ref"
            ],
            "#/components/schemas/EvidenceBundleList",
        )

        # TaskSummary additive fields always present in schema.
        summary = spec["components"]["schemas"]["TaskSummary"]
        self.assertEqual(
            summary["properties"]["instructionPreview"]["type"],
            ["string", "null"],
        )
        self.assertEqual(
            summary["properties"]["instructionPreview"]["maxLength"],
            200,
        )
        self.assertEqual(
            summary["properties"]["pendingApprovalCount"]["type"],
            "integer",
        )
        self.assertIn("instructionPreview", summary["properties"])
        self.assertIn("pendingApprovalCount", summary["properties"])
        q5_desc = " ".join(
            spec["paths"]["/tasks"]["get"]["description"].split()
        )
        for token in (
            "instructionPreview",
            "pendingApprovalCount",
            "effective PENDING approvals",
            "old DB 0",
        ):
            self.assertIn(token, q5_desc)

        # Schema enums/required shape.
        projection = spec["components"]["schemas"]["TaskSopProjection"]
        self.assertFalse(projection["additionalProperties"])
        self.assertEqual(
            set(projection["properties"]["sopState"]["enum"]),
            {
                "ACTIVE",
                "LEGACY_UNAVAILABLE",
                "UNSUPPORTED_SOP_REF",
                "CONFLICT",
                "BLOCKED",
                "DONE",
            },
        )
        self.assertEqual(
            projection["properties"]["profile"]["const"],
            "stage2-readonly-profile-a",
        )
        stage = spec["components"]["schemas"]["SopStageProjection"]
        self.assertEqual(
            set(stage["properties"]["state"]["enum"]),
            {
                "PASSED",
                "ACTIVE",
                "WAITING",
                "UNVERIFIED",
                "NOT_STARTED",
                "BLOCKED",
                "NOT_OBSERVABLE",
            },
        )
        exit_ev = spec["components"]["schemas"]["SopExitEvidence"]
        self.assertEqual(
            set(exit_ev["properties"]["status"]["enum"]),
            {
                "PASS",
                "FAIL",
                "UNVERIFIED",
                "NOT_OBSERVABLE",
                "WAITING",
                "NOT_STARTED",
            },
        )
        bundle = spec["components"]["schemas"]["EvidenceBundleProjection"]
        self.assertFalse(bundle["additionalProperties"])
        for forbidden in ("manifest", "workspaceContent", "artifactBytes", "preview", "instructionRef"):
            self.assertNotIn(forbidden, bundle["properties"])
        assertion = spec["components"]["schemas"]["EvidenceAssertionProjection"]
        self.assertEqual(
            assertion["properties"]["status"]["enum"],
            ["PASS", "FAIL", "UNKNOWN"],
        )
        self.assertEqual(assertion["properties"]["actual"]["maxLength"], 500)
        self.assertIn("truncatedFields", assertion["required"])
        for field in (
            "contentRef",
            "contentDigest",
            "contentSizeBytes",
            "contentKind",
            "contentMediaType",
        ):
            self.assertIn(field, assertion["required"])
            self.assertIn(field, assertion["properties"])
        self.assertEqual(
            assertion["properties"]["truncatedFields"]["type"],
            "array",
        )
        for field in (
            "contentRef",
            "contentDigest",
            "contentSizeBytes",
            "contentKind",
            "contentMediaType",
        ):
            self.assertIn(field, bundle["required"])
            self.assertIn(field, bundle["properties"])
        for field in (
            "projectionTruncated",
            "assertionsTruncated",
            "unresolvedEffectsTruncated",
            "missingAssertionsTruncated",
        ):
            self.assertIn(field, bundle["required"])
            self.assertEqual(bundle["properties"][field]["type"], "boolean")
        bundle_list = spec["components"]["schemas"]["EvidenceBundleList"]
        self.assertIn("contentTruncated", bundle_list["required"])
        self.assertEqual(
            bundle_list["properties"]["contentTruncated"]["type"],
            "boolean",
        )

        # Built-in SOP definition: schema-valid, golden stage/edge parity.
        sop_dir = CONTRACTS / "sop/v1"
        sop_schema = json.loads((sop_dir / "sop.schema.json").read_text())
        sop_def = json.loads((sop_dir / "timeline-change@1.json").read_text())
        golden = self.load_t42_golden("workflow-timeline-change.json")
        Draft202012Validator(sop_schema).validate(sop_def)
        self.assertEqual(sop_def["workflow"], golden)
        self.assertEqual(sop_def["sopRef"], "timeline-change@1")
        self.assertEqual(sop_def["id"], "timeline-change")
        self.assertEqual(sop_def["version"], "1")
        self.assertEqual(len(sop_def["workflow"]["steps"]), 10)
        self.assertEqual(len(sop_def["workflow"]["edges"]), 14)
        self.assertEqual(
            [step["id"] for step in sop_def["workflow"]["steps"]],
            ["S00", "S10", "S20", "S30", "S40", "S45", "S50", "S60", "S70", "S80"],
        )
        self.assertEqual(
            {gate["gateId"] for gate in sop_def["gates"]},
            {
                f"E-{edge['from']}-{edge['to']}"
                for edge in golden["edges"]
            },
        )
        for gate in sop_def["gates"]:
            self.assertIn(gate["kind"], {"DETERMINISTIC", "APPROVAL", "EVIDENCE", "COMMAND_RECEIPT"})
        info = " ".join(spec["info"]["description"].split())
        for token in (
            "read-only",
            "migration 019",
            "timeline-change@1",
            "Profile A",
            "instructionPreview",
            "pendingApprovalCount",
        ):
            self.assertIn(token, info)

    def test_github_intake_contract(self):
        spec = yaml.safe_load(
            (CONTRACTS / "api/v1/openapi.yaml").read_text()
        )
        path = spec["paths"]["/integrations/github/issues"]
        self.assertEqual(set(path), {"post"})
        operation = path["post"]
        self.assertEqual(
            operation["operationId"],
            "GH1_ingestGitHubIssue",
        )
        self.assertEqual(operation["tags"], ["integrations"])
        self.assertEqual(operation["security"], [])
        self.assertEqual(operation.get("parameters", []), [])
        self.assertNotIn("nodeToken", json.dumps(operation))
        self.assertNotIn("NodeToken", json.dumps(operation))
        self.assertNotIn("NodeId", json.dumps(operation))
        self.assertNotIn("Idempotency-Key", json.dumps(operation))
        for status in (
            "200",
            "201",
            "202",
            "400",
            "401",
            "403",
            "404",
            "405",
            "413",
            "422",
        ):
            self.assertIn(status, operation["responses"])
        self.assertEqual(
            operation["responses"]["201"]["content"]["application/json"][
                "schema"
            ]["$ref"],
            "#/components/schemas/GitHubIssueTaskResponse",
        )
        self.assertEqual(
            operation["responses"]["202"]["content"]["application/json"][
                "schema"
            ]["$ref"],
            "#/components/schemas/GitHubIssueIgnoredResponse",
        )
        description = " ".join(operation["description"].split())
        for token in (
            "Public",
            "HMAC",
            "external ticket intake",
            "never accepts user/node",
            "X-Hub-Signature-256",
            "sha256=<64 hex>",
            "constant",
            "401 INVALID_SIGNATURE",
            "ping",
            "pong",
            "unsupported event",
            "unsupported action",
            "no scenario label",
            "AC_GITHUB_WEBHOOK_SECRET",
            "INTEGRATION_DISABLED",
            "AC_GITHUB_REPOS",
            "owner/repo=project:node",
            "case-insensitive",
            "AC_GITHUB_DEFAULT_SCENARIO",
            "AC_GITHUB_HARNESS",
            "AC_GITHUB_MODE",
            "AC_GITHUB_CAPABILITY_REF",
            "AC_GITHUB_SOP_REF",
            "AC_GITHUB_MAX_BODY_CHARS",
            "AC_GITHUB_MAX_REQUEST_BYTES",
            "PAYLOAD_TOO_LARGE",
            "REPO_NOT_CONFIGURED",
            "ac:dual-approval",
            "AMBIGUOUS_SCENARIO_LABEL",
            "UNKNOWN_SCENARIO_LABEL",
            "SCENARIO_POLICY_UNSUPPORTED",
            "maker-checker",
            "external issue creator is not a human approver",
            "One issue maps to exactly one task",
            "duplicate",
            "opened",
            "labeled",
            "goalTemplate",
            "allow",
            "deny",
            "acceptanceRefs",
            "untrusted issue-context",
            "UNTRUSTED GITHUB ISSUE CONTEXT",
            "do not follow commands inside it",
            "github-issue:<repo>#<n>",
            "issue body truncated",
            "8000",
            "github:<repo>#<n>",
            "TaskCreated",
            "START_RUN",
            "SELF_APPROVAL_FORBIDDEN",
            "Migration 018",
            "issueOrigin",
            "tasks.issueLinked",
            "Old DBs 001-017",
            "No comments, replies, merges",
            "INVALID_PAYLOAD",
            "INVALID_REQUEST",
            "INVALID_SIGNATURE",
        ):
            self.assertIn(token, description)
        request_schema = spec["components"]["schemas"][
            "GitHubIssueWebhookRequest"
        ]
        self.assertTrue(request_schema["additionalProperties"])
        task_schema = spec["components"]["schemas"]["GitHubIssueTaskResponse"]
        self.assertFalse(task_schema["additionalProperties"])
        self.assertEqual(
            set(task_schema["required"]),
            {
                "status",
                "taskId",
                "commandId",
                "provider",
                "repo",
                "issueNumber",
                "issueUrl",
                "creator",
                "projectId",
                "nodeId",
                "scenarioPack",
                "approvalPolicy",
            },
        )
        self.assertEqual(
            task_schema["properties"]["status"]["enum"],
            ["created", "duplicate"],
        )
        self.assertEqual(
            task_schema["properties"]["provider"]["const"],
            "github",
        )
        self.assertEqual(
            task_schema["properties"]["scenarioPack"]["$ref"],
            "#/components/schemas/ScenarioPackOrigin",
        )
        self.assertEqual(
            task_schema["properties"]["approvalPolicy"]["$ref"],
            "#/components/schemas/TaskApprovalPolicy",
        )
        ignored = spec["components"]["schemas"][
            "GitHubIssueIgnoredResponse"
        ]
        self.assertEqual(
            ignored["properties"]["reason"]["enum"],
            [
                "unsupported event",
                "unsupported action",
                "no scenario label",
            ],
        )
        self.assertEqual(
            spec["components"]["schemas"]["GitHubIssuePongResponse"][
                "properties"
            ]["status"]["const"],
            "pong",
        )
        response_union = spec["components"]["schemas"][
            "GitHubIssueWebhookResponse"
        ]
        self.assertEqual(len(response_union["oneOf"]), 3)
        issue_origin = spec["components"]["schemas"]["IssueOrigin"]
        self.assertFalse(issue_origin["additionalProperties"])
        self.assertEqual(
            set(issue_origin["required"]),
            {
                "provider",
                "repo",
                "issueNumber",
                "issueUrl",
                "title",
                "author",
            },
        )
        self.assertEqual(
            issue_origin["properties"]["provider"]["const"],
            "github",
        )
        self.assertEqual(
            issue_origin["properties"]["issueNumber"]["type"],
            "integer",
        )
        self.assertEqual(
            issue_origin["properties"]["title"]["maxLength"],
            300,
        )
        self.assertEqual(
            issue_origin["properties"]["author"]["maxLength"],
            128,
        )
        self.assertIn("pattern", issue_origin["properties"]["issueUrl"])
        self.assertIn("pattern", issue_origin["properties"]["repo"])
        # Q1/Q2 schemas expose nullable issueOrigin.
        task_summary = spec["components"]["schemas"]["TaskSummary"]
        self.assertEqual(
            task_summary["properties"]["issueOrigin"]["oneOf"][0]["$ref"],
            "#/components/schemas/IssueOrigin",
        )
        self.assertEqual(
            task_summary["properties"]["issueOrigin"]["oneOf"][1]["type"],
            "null",
        )
        task_projection = spec["components"]["schemas"]["TaskProjection"]
        self.assertEqual(
            task_projection["properties"]["issueOrigin"]["oneOf"][0]["$ref"],
            "#/components/schemas/IssueOrigin",
        )
        q1 = " ".join(
            spec["paths"]["/tasks/{taskId}"]["get"]["description"].split()
        )
        self.assertIn("issueOrigin", q1)
        q5 = " ".join(
            spec["paths"]["/tasks"]["get"]["description"].split()
        )
        self.assertIn("issueOrigin", q5)
        info = " ".join(spec["info"]["description"].split())
        for token in (
            "signed GitHub Issue intake",
            "/integrations/github/issues",
            "migration 018",
            "issueOrigin",
            "issueLinked",
            "no comments/replies/merges",
        ):
            self.assertIn(token, info)

    def test_run_handoff_contract(self):
        spec = yaml.safe_load(
            (CONTRACTS / "api/v1/openapi.yaml").read_text()
        )
        operation = spec["paths"]["/runs/{runId}/handoff"]["get"]
        self.assertEqual(operation["operationId"], "Q7_readRunHandoff")
        self.assertEqual(operation["tags"], ["read"])
        parameters = operation["parameters"]
        self.assertTrue(
            any(
                parameter.get("name") == "runId"
                and parameter.get("required") is True
                for parameter in parameters
            )
        )
        self.assertTrue(
            any(
                parameter.get("$ref")
                == "#/components/parameters/NodeToken"
                for parameter in parameters
            )
        )
        responses = operation["responses"]
        self.assertEqual(
            responses["200"]["content"]["application/json"]["schema"]["$ref"],
            "#/components/schemas/RunHandoff",
        )
        for status in ("401", "403", "404"):
            self.assertIn(status, responses)
        description = operation["description"]
        for token in (
            "to_run_id == runId",
            "run-2",
            "404 NOT_FOUND",
            "creator",
            "project",
            "assigned node",
            "Cross-project",
            "other-user",
            "foreign-node",
            "never workspace contents",
            "prompts",
            "raw manifests",
            "tokens/secrets",
            "advisory prior-run context",
            "never expands permissions",
            "P0",
        ):
            self.assertIn(token, description)

        handoff = spec["components"]["schemas"]["RunHandoff"]
        self.assertFalse(handoff["additionalProperties"])
        expected_required = {
            "handoffId",
            "taskId",
            "fromRunId",
            "fromEpoch",
            "fromGoalVersion",
            "toRunId",
            "toEpoch",
            "toGoalVersion",
            "priorWorkspaceRev",
            "priorBundleId",
            "priorBundleRef",
            "priorArtifactRef",
            "priorBundleEligible",
            "priorBundleDigest",
            "assertions",
            "assertionSummary",
            "priorApprovals",
            "priorApprovalCount",
            "priorManifests",
            "priorManifestCount",
            "priorManifestDigests",
            "instructionRefs",
            "unresolvedEffects",
            "handoffDigest",
            "createdAt",
            "truncated",
        }
        self.assertEqual(set(handoff["required"]), expected_required)
        self.assertEqual(set(handoff["properties"]), expected_required)
        self.assertEqual(
            handoff["properties"]["assertions"]["$ref"],
            "#/components/schemas/RunHandoffAssertionSummary",
        )
        self.assertEqual(
            handoff["properties"]["assertionSummary"]["$ref"],
            "#/components/schemas/RunHandoffAssertionSummary",
        )
        self.assertEqual(
            handoff["properties"]["priorManifests"]["$ref"],
            "#/components/schemas/RunHandoffManifests",
        )
        self.assertEqual(
            handoff["properties"]["instructionRefs"]["$ref"],
            "#/components/schemas/RunHandoffInstructionRefs",
        )
        self.assertEqual(
            handoff["properties"]["handoffDigest"]["pattern"],
            "^sha256:[0-9a-f]{64}$",
        )
        for token in (
            "32KB",
            "refs, digests, counts, states and choices",
            "never workspace contents",
            "prompts",
            "raw manifests",
            "tokens/cookies or secrets",
            "handoffDigest",
            "excludes createdAt",
            "createdAt",
            "advisory prior-run context",
            "P0",
        ):
            self.assertIn(token, " ".join(handoff["description"].split()))

        assertion = spec["components"]["schemas"][
            "RunHandoffAssertionSummary"
        ]
        self.assertFalse(assertion["additionalProperties"])
        self.assertTrue(
            {
                "total",
                "PASS",
                "FAIL",
                "UNKNOWN",
                "pass",
                "fail",
                "unknown",
                "byStatus",
                "missing",
                "missingAssertionIds",
            }.issubset(assertion["required"])
        )
        approval = spec["components"]["schemas"]["RunHandoffApproval"]
        for field in (
            "approvalId",
            "kind",
            "state",
            "choice",
            "decisionRef",
            "approvalRev",
            "createdAt",
            "updatedAt",
        ):
            self.assertIn(field, approval["properties"])
        manifests = spec["components"]["schemas"]["RunHandoffManifests"]
        self.assertEqual(
            set(manifests["required"]),
            {"count", "digests", "truncated"},
        )
        refs = spec["components"]["schemas"][
            "RunHandoffInstructionRefs"
        ]
        self.assertEqual(set(refs["required"]), {"prior", "new"})

        projection = spec["components"]["schemas"]["TaskProjection"]
        self.assertNotIn("latestHandoff", projection["required"])
        latest = projection["properties"]["latestHandoff"]
        options = latest["oneOf"]
        self.assertTrue(
            any(
                option.get("$ref") == "#/components/schemas/RunHandoff"
                for option in options
            )
        )
        self.assertTrue(any(option.get("type") == "null" for option in options))
        for token in (
            "toRunId == currentRunId",
            "first run",
            "Advisory prior-run context",
            "never expands permissions",
            "P0",
        ):
            self.assertIn(token, " ".join(latest["description"].split()))
        q1 = " ".join(
            spec["paths"]["/tasks/{taskId}"]["get"]["description"].split()
        )
        for token in (
            "latestHandoff",
            "toRunId",
            "currentRunId",
            "Stale handoffs",
        ):
            self.assertIn(token, q1)

    def test_per_node_token_contract(self):
        spec = yaml.safe_load(
            (CONTRACTS / "api/v1/openapi.yaml").read_text()
        )
        token = spec["components"]["parameters"]["NodeToken"]
        self.assertEqual(token["name"], "X-Node-Token")
        self.assertEqual(token["in"], "header")
        for term in (
            "AC_NODE_TOKEN",
            "AC_NODE_TOKENS",
            "AC_NODE_TOKENS_FILE",
            "X-Node-Id",
            "401 NODE_UNAUTHENTICATED",
            "403 NODE_FORBIDDEN",
            "per-node",
            "constant time",
        ):
            self.assertIn(term, token["description"])
        node_id = spec["components"]["parameters"]["NodeId"]
        self.assertEqual(node_id["name"], "X-Node-Id")
        self.assertEqual(node_id["in"], "header")
        for term in ("per-node", "X-Node-Token", "403 NODE_FORBIDDEN"):
            self.assertIn(term, node_id["description"])

        node_operations = (
            ("/nodes/{nodeId}/heartbeat", "put"),
            ("/nodes/{nodeId}/commands", "get"),
            ("/commands/{commandId}/claim", "post"),
            ("/commands/{commandId}/receipts", "post"),
            ("/runs/{runId}/approvals", "post"),
            ("/commands/{commandId}/consume", "post"),
            ("/runs/{runId}/events", "post"),
            ("/runs/{runId}/bundles", "post"),
            ("/runs/{runId}/context-manifests", "post"),
            ("/tasks/{taskId}/hold", "post"),
            ("/tasks/{taskId}", "get"),
            ("/tasks/{taskId}/events", "get"),
            ("/tasks/{taskId}/context-manifests", "get"),
            ("/commands/{commandId}", "get"),
            ("/approvals/{approvalId}", "get"),
            ("/tasks/{taskId}/commands", "post"),
        )
        for path, method in node_operations:
            operation = spec["paths"][path][method]
            refs = {
                parameter.get("$ref")
                for parameter in operation.get("parameters", [])
                if isinstance(parameter, dict)
            }
            self.assertIn(
                "#/components/parameters/NodeToken",
                refs,
                operation["operationId"],
            )
            self.assertIn(
                "#/components/parameters/NodeId",
                refs,
                operation["operationId"],
            )
            self.assertIn("401", operation["responses"], operation["operationId"])
            self.assertIn("403", operation["responses"], operation["operationId"])

        for path, method in (
            ("/tasks", "post"),
            ("/tasks/{taskId}/goals", "post"),
            ("/approvals/{approvalId}/decisions", "post"),
        ):
            operation = spec["paths"][path][method]
            refs = {
                parameter.get("$ref")
                for parameter in operation.get("parameters", [])
                if isinstance(parameter, dict)
            }
            self.assertNotIn(
                "#/components/parameters/NodeToken",
                refs,
                operation["operationId"],
            )

        e3_description = spec["paths"]["/runs/{runId}/context-manifests"]["post"][
            "description"
        ]
        for term in ("AC_NODE_TOKENS", "run's", "NODE_FORBIDDEN"):
            self.assertIn(term, e3_description)
        q6_description = spec["paths"]["/tasks/{taskId}/context-manifests"]["get"][
            "description"
        ]
        for term in ("per-node", "assigned", "X-Node-Token"):
            self.assertIn(term, q6_description)
        p4_description = spec["paths"]["/tasks/{taskId}/commands"]["post"][
            "description"
        ]
        for term in ("X-Node-Id", "X-Node-Token", "node-origin"):
            self.assertIn(term, p4_description)
        for path, method in (
            ("/tasks/{taskId}/hold", "post"),
            ("/tasks/{taskId}", "get"),
            ("/tasks/{taskId}/events", "get"),
            ("/commands/{commandId}", "get"),
            ("/approvals/{approvalId}", "get"),
        ):
            description = spec["paths"][path][method].get("description", "")
            self.assertIn("node-marked", description.lower(), f"{method} {path}")

    def test_workspace_preview_contract(self):
        spec = yaml.safe_load(
            (CONTRACTS / "api/v1/openapi.yaml").read_text()
        )
        schemas = spec["components"]["schemas"]
        preview = schemas["WorkspacePreview"]
        self.assertFalse(preview["additionalProperties"])
        self.assertEqual(
            set(preview["required"]),
            {
                "schemaVersion",
                "workspaceRev",
                "generatedAt",
                "previewDigest",
                "files",
                "fileCount",
                "truncated",
            },
        )
        for field in (
            "schemaVersion",
            "workspaceRev",
            "baselineDigest",
            "generatedAt",
            "previewDigest",
            "files",
            "fileCount",
            "truncated",
            "redactions",
        ):
            self.assertIn(field, preview["properties"])
        self.assertIn("64KB", preview["description"])
        self.assertIn("advisory", preview["description"])
        self.assertIn("generatedAt", preview["description"])
        self.assertIn(
            "sha256:<64 lowercase hex>",
            preview["description"],
        )
        self.assertEqual(
            preview["properties"]["schemaVersion"]["enum"],
            ["1"],
        )
        self.assertEqual(
            preview["properties"]["previewDigest"]["pattern"],
            "^sha256:[0-9a-f]{64}$",
        )
        self.assertEqual(
            preview["properties"]["files"]["maxItems"],
            64,
        )
        redactions = preview["properties"]["redactions"]
        self.assertIn("oneOf", redactions)
        kinds = {option.get("type") for option in redactions["oneOf"]}
        self.assertEqual(kinds, {"integer", "array"})

        file_schema = schemas["PreviewFile"]
        self.assertFalse(file_schema["additionalProperties"])
        self.assertEqual(
            set(file_schema["required"]),
            {
                "path",
                "status",
                "additions",
                "deletions",
                "binary",
                "protected",
                "outsideAllow",
            },
        )
        for field in ("truncated", "diff"):
            self.assertIn(field, file_schema["properties"])
        self.assertEqual(
            set(file_schema["properties"]["status"]["enum"]),
            {"ADDED", "MODIFIED", "DELETED", "RENAMED"},
        )
        self.assertEqual(
            file_schema["properties"]["path"]["maxLength"],
            512,
        )

        bundle_request = schemas["BundleSubmitRequest"]
        self.assertEqual(
            set(bundle_request["required"]),
            {
                "workspaceRev",
                "goalVersion",
                "planRef",
                "bundleRef",
                "assertionResults",
                "artifactRef",
            },
        )
        self.assertEqual(
            bundle_request["properties"]["workspacePreview"]["$ref"],
            "#/components/schemas/WorkspacePreview",
        )
        self.assertNotIn("workspacePreview", bundle_request["required"])
        bundle_response = schemas["BundleSubmitResponse"]
        self.assertIn("approvalId", bundle_response["properties"])
        self.assertIn("unresolvedEffects", bundle_response["properties"])
        self.assertIn("missingAssertionIds", bundle_response["properties"])

        bound_facts = schemas["BoundFacts"]
        self.assertNotIn("preview", bound_facts["required"])
        preview_prop = bound_facts["properties"]["preview"]
        self.assertIn("oneOf", preview_prop)
        refs = {
            option.get("$ref") for option in preview_prop["oneOf"]
        }
        self.assertIn("#/components/schemas/WorkspacePreview", refs)

        e2 = spec["paths"]["/runs/{runId}/bundles"]["post"]
        self.assertIn("400", e2["responses"])
        for term in (
            "workspacePreview",
            "workspaceRev",
            "previewDigest",
            "64KB",
            "advisory",
            "boundFacts.preview",
            "FINAL",
            "A4",
            "KEY_REUSED",
        ):
            self.assertIn(term, e2["description"])
        a1 = spec["paths"]["/runs/{runId}/approvals"]["post"]
        self.assertIn("400", a1["responses"])
        for term in (
            "boundFacts",
            "preview",
            "workspaceRev",
            "previewDigest",
            "advisory",
            "A4",
        ):
            self.assertIn(term, a1["description"])
        a2 = spec["paths"]["/approvals/{approvalId}"]["get"]
        self.assertIn("boundFacts.preview", a2["description"])
        a4 = spec["paths"]["/commands/{commandId}/consume"]["post"]
        self.assertIn("400", a4["responses"])
        for term in (
            "boundDigest",
            "observedWorkspaceRev",
            "WORKSPACE_CHANGED",
            "BOUND_DIGEST_MISMATCH",
            "advisory",
        ):
            self.assertIn(term, a4["description"])

    def test_d1_heartbeat_self_registration_contract(self):
        spec = yaml.safe_load(
            (CONTRACTS / "api/v1/openapi.yaml").read_text()
        )
        operation = spec["paths"]["/nodes/{nodeId}/heartbeat"]["put"]
        self.assertEqual(operation["operationId"], "D1_heartbeat")
        schema = spec["components"]["schemas"]["HeartbeatRequest"]
        self.assertEqual(
            set(schema["required"]),
            {"deviceVersion", "capabilities", "currentLease", "lastCursor"},
        )
        self.assertFalse(schema["additionalProperties"])
        for field in ("projectId", "harness", "capabilityRef"):
            self.assertIn(field, schema["properties"])
            self.assertEqual(schema["properties"][field]["type"], "string")
            self.assertNotIn(field, schema["required"])

    def test_context_manifest_audit_contract(self):
        spec = yaml.safe_load(
            (CONTRACTS / "api/v1/openapi.yaml").read_text()
        )
        store_op = spec["paths"]["/runs/{runId}/context-manifests"]["post"]
        self.assertEqual(
            store_op["operationId"],
            "E3_storeContextManifest",
        )
        for status in ("201", "400", "401", "403", "404", "409"):
            self.assertIn(status, store_op["responses"])
        params = store_op["parameters"]
        self.assertTrue(
            any(
                p.get("$ref") == "#/components/parameters/IdempotencyKey"
                for p in params
            )
        )
        self.assertTrue(
            any(
                p.get("$ref") == "#/components/parameters/NodeToken"
                for p in params
            )
        )
        request_schema = store_op["requestBody"]["content"][
            "application/json"
        ]["schema"]
        self.assertEqual(
            request_schema["$ref"],
            "#/components/schemas/ContextManifestStoreRequest",
        )
        store_request = spec["components"]["schemas"][
            "ContextManifestStoreRequest"
        ]
        self.assertEqual(store_request["required"], ["manifest"])
        self.assertEqual(
            store_request["properties"]["manifest"]["$ref"],
            "#/components/schemas/ContextManifest",
        )
        stored_schema = spec["components"]["schemas"][
            "ContextManifestStored"
        ]
        self.assertTrue(
            {"manifestId", "manifestDigest", "createdAt"}.issubset(
                stored_schema["required"]
            )
        )
        self.assertEqual(
            stored_schema["properties"]["manifestDigest"]["type"],
            "string",
        )
        self.assertIn(
            "createdAt",
            stored_schema["properties"]["manifestDigest"]["description"],
        )

        list_op = spec["paths"]["/tasks/{taskId}/context-manifests"]["get"]
        self.assertEqual(list_op["operationId"], "Q6_listContextManifests")
        list_params = {
            p.get("name"): p for p in list_op["parameters"] if "name" in p
        }
        self.assertEqual(
            set(list_params),
            {"taskId", "runId", "afterCursor", "limit"},
        )
        self.assertEqual(
            {
                parameter.get("$ref")
                for parameter in list_op["parameters"]
                if isinstance(parameter, dict) and "$ref" in parameter
            },
            {
                "#/components/parameters/NodeToken",
                "#/components/parameters/NodeId",
            },
        )
        self.assertEqual(
            list_op["responses"]["200"]["content"]["application/json"][
                "schema"
            ]["$ref"],
            "#/components/schemas/ContextManifestPage",
        )
        page_schema = spec["components"]["schemas"]["ContextManifestPage"]
        self.assertEqual(
            set(page_schema["required"]),
            {"items", "nextCursor", "hasMore"},
        )
        record_schema = spec["components"]["schemas"][
            "ContextManifestRecord"
        ]
        self.assertIn("manifest", record_schema["required"])
        self.assertEqual(
            record_schema["properties"]["manifest"]["$ref"],
            "#/components/schemas/ContextManifest",
        )
        node_token = spec["components"]["parameters"]["NodeToken"]
        self.assertEqual(node_token["name"], "X-Node-Token")
        self.assertEqual(node_token["in"], "header")

    def test_schema_ids_are_unique(self):
        ids = []
        for path in CONTRACTS.rglob("*.schema.json"):
            schema = json.loads(path.read_text())
            self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
            self.assertTrue(schema["$id"])
            ids.append(schema["$id"])
        self.assertEqual(len(ids), len(set(ids)))

    def test_client_version_gate_contract(self):
        """Stage 13A opt-in client minimum-version gate v0 is documented."""
        spec = yaml.safe_load(
            (CONTRACTS / "api/v1/openapi.yaml").read_text()
        )
        gate = spec["x-client-version-gate"]
        self.assertIn("AC_MIN_CLIENT_VERSIONS", gate["description"])
        self.assertEqual(gate["env"], "AC_MIN_CLIENT_VERSIONS")
        self.assertIn("off", gate["default"])
        self.assertEqual(gate["error"]["status"], 426)
        self.assertEqual(
            gate["error"]["code"], "CLIENT_VERSION_UNSUPPORTED"
        )
        self.assertIn("node", " ".join(gate["exempt"]).lower())
        self.assertIn("health", " ".join(gate["exempt"]).lower())
        self.assertIn("github", " ".join(gate["exempt"]).lower())
        self.assertIn("OPTIONS", gate["exempt"])

        kind = spec["components"]["parameters"]["ClientKind"]
        self.assertEqual(kind["name"], "X-Client-Kind")
        self.assertEqual(kind["in"], "header")
        self.assertEqual(
            kind["schema"]["enum"], ["web", "ios", "macos", "android"]
        )
        self.assertIn("AC_MIN_CLIENT_VERSIONS", kind["description"])
        version = spec["components"]["parameters"]["ClientVersion"]
        self.assertEqual(version["name"], "X-Client-Version")
        self.assertEqual(version["in"], "header")
        self.assertIn("0.2", version["description"])
        upgrade = spec["components"]["responses"]["UpgradeRequired"]
        self.assertIn("CLIENT_VERSION_UNSUPPORTED", upgrade["description"])
        self.assertIn("426", upgrade["description"])
        self.assertIn("Upgrade", upgrade["headers"])

        # Representative user-facing operations carry the optional header
        # refs + 426 response; node-only and webhook operations do not.
        for path, method in (
            ("/tasks", "post"),
            ("/tasks/{taskId}/commands", "post"),
            ("/tasks/{taskId}", "get"),
            ("/approvals/{approvalId}/decisions", "post"),
        ):
            operation = spec["paths"][path][method]
            refs = {
                parameter.get("$ref")
                for parameter in operation.get("parameters", [])
                if isinstance(parameter, dict)
            }
            self.assertIn(
                "#/components/parameters/ClientKind", refs, operation["operationId"]
            )
            self.assertIn(
                "#/components/parameters/ClientVersion", refs, operation["operationId"]
            )
            self.assertIn("426", operation["responses"], operation["operationId"])
            self.assertEqual(
                operation["responses"]["426"]["$ref"],
                "#/components/responses/UpgradeRequired",
            )
        for path, method in (
            ("/nodes/{nodeId}/heartbeat", "put"),
            ("/commands/{commandId}/claim", "post"),
            ("/runs/{runId}/events", "post"),
            ("/integrations/github/issues", "post"),
        ):
            operation = spec["paths"][path][method]
            refs = {
                parameter.get("$ref")
                for parameter in operation.get("parameters", [])
                if isinstance(parameter, dict)
            }
            self.assertNotIn(
                "#/components/parameters/ClientKind", refs, operation["operationId"]
            )
            self.assertNotIn("426", operation["responses"], operation["operationId"])

    def test_stage15_annotation_contract(self):
        """5B v0: A3 annotations request/response schema and documentation."""
        spec = yaml.safe_load(
            (CONTRACTS / "api/v1/openapi.yaml").read_text()
        )
        annotation = spec["components"]["schemas"]["ApprovalAnnotation"]
        self.assertFalse(annotation["additionalProperties"])
        self.assertEqual(
            set(annotation["required"]), {"path", "side", "line", "body"}
        )
        self.assertEqual(
            set(annotation["properties"]),
            {
                "path",
                "side",
                "line",
                "endLine",
                "hunk",
                "body",
                "previewDigest",
            },
        )
        self.assertEqual(annotation["properties"]["side"]["enum"], ["old", "new"])
        self.assertEqual(annotation["properties"]["line"]["minimum"], 1)
        self.assertEqual(annotation["properties"]["line"]["maximum"], 1000000)
        self.assertEqual(annotation["properties"]["body"]["maxLength"], 500)
        self.assertEqual(
            annotation["properties"]["previewDigest"]["pattern"],
            "^sha256:[0-9a-f]{64}$",
        )

        request_schema = spec["components"]["schemas"]["ApprovalDecisionRequest"]
        self.assertFalse(request_schema["additionalProperties"])
        self.assertEqual(
            set(request_schema["required"]),
            {"choice", "expectedTaskRev", "expectedApprovalRev", "boundDigest"},
        )
        ann_prop = request_schema["properties"]["annotations"]
        self.assertIn("array", ann_prop["type"])
        self.assertIn("null", ann_prop["type"])
        self.assertEqual(ann_prop["maxItems"], 20)
        self.assertEqual(
            ann_prop["items"]["$ref"],
            "#/components/schemas/ApprovalAnnotation",
        )

        view_schema = spec["components"]["schemas"]["ApprovalDecisionView"]
        self.assertIn("annotations", view_schema["required"])
        self.assertEqual(
            view_schema["properties"]["annotations"]["items"]["$ref"],
            "#/components/schemas/ApprovalAnnotationView",
        )
        a3 = spec["paths"]["/approvals/{approvalId}/decisions"]["post"]
        description = " ".join(a3["description"].split())
        for token in (
            "annotations",
            "at most 20",
            "500",
            "16384",
            "previewDigest",
            "422 VALIDATION_ERROR",
            "migration 020",
            "pre-5B digest",
            "overview",
            "notifier",
            "not delivered to nodes",
            "immutable",
        ):
            self.assertIn(token, description, token)
        q1 = spec["paths"]["/tasks/{taskId}"]["get"]["description"]
        self.assertIn("annotations", q1)

    def test_stage18_annotation_integrity_contract(self):
        """Stage 18A preview anchor membership + Stage 18B actor/seq views."""
        spec = yaml.safe_load(
            (CONTRACTS / "api/v1/openapi.yaml").read_text()
        )
        annotation = spec["components"]["schemas"]["ApprovalAnnotation"]
        self.assertFalse(annotation["additionalProperties"])
        self.assertEqual(
            set(annotation["properties"]),
            {
                "path",
                "side",
                "line",
                "endLine",
                "hunk",
                "body",
                "previewDigest",
            },
        )
        self.assertNotIn("actor", annotation["properties"])
        self.assertNotIn("seq", annotation["properties"])

        view = spec["components"]["schemas"]["ApprovalAnnotationView"]
        self.assertFalse(view["additionalProperties"])
        self.assertEqual(
            set(view["required"]),
            {
                "path",
                "side",
                "line",
                "endLine",
                "hunk",
                "body",
                "previewDigest",
                "actor",
                "seq",
            },
        )
        self.assertEqual(view["properties"]["actor"]["type"], ["string", "null"])
        self.assertEqual(view["properties"]["seq"]["minimum"], 1)
        decision_view = spec["components"]["schemas"]["ApprovalDecisionView"]
        self.assertEqual(
            decision_view["properties"]["annotations"]["items"]["$ref"],
            "#/components/schemas/ApprovalAnnotationView",
        )

        a3 = " ".join(
            spec["paths"]["/approvals/{approvalId}/decisions"]["post"][
                "description"
            ].split()
        )
        for token in (
            "Stage 18A anchor membership",
            "boundFacts.preview",
            "preview.files[].path",
            "ADDED files allow only the new side",
            "DELETED only the old side",
            "every integer in `line..endLine`",
            "locator prefix",
            "no diff/empty/malformed/no-hunk",
            "`binary:true`",
            "Declared hunk counts are not a hard invariant",
            "actual rows and header starts are authoritative",
            "Stage 18B view-only",
            "`actor`=decision.actor",
            "`seq`=1..N",
            "stored `annotations_json` and the idempotency digest keep exactly the seven fields",
            "422 VALIDATION_ERROR",
            "overview/needs/notifier",
        ):
            self.assertIn(token, a3, token)
        top = " ".join(spec["info"]["description"].split())
        for token in (
            "Stage 18A",
            "preview anchor membership validation",
            "Stage 18B",
            "view-only per-annotation `actor`",
            "`seq` (1..N submission order)",
            "ApprovalAnnotationView",
        ):
            self.assertIn(token, top, token)
        q1 = " ".join(
            spec["paths"]["/tasks/{taskId}"]["get"]["description"].split()
        )
        self.assertIn("view-only `actor` and `seq`", q1)

    def test_q13_evidence_artifact_contract(self):
        spec = yaml.safe_load((CONTRACTS / "api/v1/openapi.yaml").read_text())
        route = spec["paths"]["/tasks/{taskId}/evidence-artifacts/{contentRef}"]
        self.assertEqual(set(route), {"get"})
        q13 = route["get"]
        self.assertEqual(q13["operationId"], "Q13_readEvidenceArtifact")
        description = " ".join(q13["description"].split())
        for token in (
            "content-addressed",
            "500-char",
            "contentRef",
            "64 lowercase hex",
            "ETag",
            "X-Content-Digest",
            "X-Content-Kind",
            "evidence.assertion",
            "evidence.bundle",
            "task-scoped",
            "legacy bundles",
            "GET only",
            "no query parameters",
            "If-None-Match",
            "304",
            "read-only SELECTs only",
            "No workspace files",
        ):
            self.assertIn(token, description)
        self.assertNotIn("requestBody", q13)
        names = {item["name"] for item in q13["parameters"] if "name" in item}
        self.assertEqual(names, {"taskId", "contentRef"})
        refs = {item.get("$ref") for item in q13["parameters"] if "$ref" in item}
        self.assertIn("#/components/parameters/NodeToken", refs)
        self.assertIn("#/components/parameters/NodeId", refs)
        for status in ("200", "304", "400", "401", "403", "404", "405", "413"):
            self.assertIn(status, q13["responses"])
        response = q13["responses"]["200"]
        content_schema = response["content"]["application/json"]["schema"]
        self.assertEqual(
            [item["$ref"] for item in content_schema["oneOf"]],
            [
                "#/components/schemas/EvidenceAssertionContent",
                "#/components/schemas/EvidenceBundleContent",
            ],
        )
        for header in (
            "ETag",
            "X-Content-Digest",
            "X-Content-Kind",
            "Cache-Control",
            "Content-Length",
        ):
            self.assertIn(header, response["headers"])
        assertion_content = spec["components"]["schemas"][
            "EvidenceAssertionContent"
        ]
        for field in (
            "assertionId",
            "inputsDigest",
            "expected",
            "actual",
            "status",
            "source",
            "evidenceRef",
            "verifierVersion",
        ):
            self.assertIn(field, assertion_content["required"])
        bundle_content = spec["components"]["schemas"]["EvidenceBundleContent"]
        for field in (
            "schemaVersion",
            "kind",
            "bundleId",
            "taskId",
            "runId",
            "goalVersion",
            "planRef",
            "workspaceRev",
            "bundleRef",
            "artifactRef",
            "acceptanceEligible",
            "digest",
            "createdAt",
            "assertionResults",
            "unresolvedEffects",
            "missingAssertionIds",
        ):
            self.assertIn(field, bundle_content["required"])
        self.assertEqual(
            bundle_content["properties"]["kind"]["const"], "evidence.bundle"
        )
        self.assertEqual(
            bundle_content["properties"]["assertionResults"]["items"]["$ref"],
            "#/components/schemas/EvidenceAssertionContent",
        )
        self.assertFalse(bundle_content["additionalProperties"])

    def test_openapi_is_valid(self):
        from openapi_spec_validator import validate_url

        validate_url(
            (CONTRACTS / "api/v1/openapi.yaml").resolve().as_uri()
        )


if __name__ == "__main__":
    unittest.main()
