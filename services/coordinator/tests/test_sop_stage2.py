import copy
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from services.coordinator.api import CoordinatorApp
from services.coordinator.identity import trusted_header_actor_resolver
from services.coordinator.service import (
    Conflict,
    SequenceIdGenerator,
    TaskService,
    parse_approver_subjects,
)
from services.coordinator.store import SqliteStore
from services.coordinator.tests.helpers import (
    FakeClock,
    assertion_result,
    context_manifest,
    correction_bound_facts,
    create_task,
    final_bound_facts,
    hold_for_decision,
    make_service,
    p2_request,
    run_event,
)


MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
GOLDEN_WORKFLOW = json.loads(
    (
        Path(__file__).resolve().parents[3]
        / "quality/fixtures/t42/goldens/workflow-timeline-change.json"
    ).read_text()
)


def alice_headers(**extra):
    return {
        "X-Authenticated-Subject": "alice@example.com",
        "X-Authenticated-Projects": "P9",
        **extra,
    }


def carol_headers(**extra):
    return {
        "X-Authenticated-Subject": "carol@example.com",
        "X-Authenticated-Projects": "P9",
        "X-Authenticated-Roles": "P9:approver",
        **extra,
    }


def all_pass_assertions():
    return [
        assertion_result(f"AC0{index}", "PASS")
        for index in range(1, 10)
    ]


class SopStage2Tests(unittest.TestCase):
    def states(self, projection):
        return {
            stage["stageId"]: stage["state"]
            for stage in projection["stages"]
        }

    def gates(self, projection):
        return {
            gate["gateId"]: gate
            for gate in projection["gates"]
        }

    def evidence(self, projection, stage_id):
        stage = next(
            item
            for item in projection["stages"]
            if item["stageId"] == stage_id
        )
        return {
            item["label"]: item["status"]
            for item in stage["exitEvidence"]
        }

    def _running_task(self, service, **overrides):
        created = create_task(service, **overrides)
        claim = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        service.submit_receipt(
            created.command_id,
            run_id=claim.run_id,
            epoch=claim.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        return created, claim

    def _submit_bundle(
        self,
        service,
        run_id,
        *,
        plan_ref="S1",
        assertions=None,
        key="bundle-1",
        bundle_ref="B1",
    ):
        return service.submit_bundle(
            run_id,
            workspace_rev="W1",
            goal_version="1",
            plan_ref=plan_ref,
            bundle_ref=bundle_ref,
            assertion_results=assertions or all_pass_assertions(),
            artifact_ref="artifact:W1",
            idempotency_key=key,
        )

    def _open_a1(
        self,
        service,
        *,
        required=1,
        expires_at="2026-12-22T09:15:00Z",
        key="a1-open",
    ):
        created = create_task(
            service,
            client_task_id=f"a1-{key}",
            idempotency_key=f"task-{key}",
            approval_policy={
                "makerChecker": True,
                "requiredApprovals": required,
            },
        )
        run_id, _ = hold_for_decision(service, created)
        approval = service.open_approval(
            run_id=run_id,
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=correction_bound_facts(
                run_id,
                task_id=created.task_id,
                expires_at=expires_at,
            ),
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at=expires_at,
            idempotency_key=key,
        )
        return created, run_id, approval

    def _revoke_device(
        self,
        service,
        *,
        the_actor: str = "actor:U7",
        key: str = "device",
    ):
        pairing = service.create_pairing(
            project_id="P9",
            desktop_identity=f"desktop-{key}",
            expires_in="10m",
            idempotency_key=f"pair-{key}",
        )
        device = service.confirm_pairing(
            pairing["pairingId"],
            ticket=pairing["ticket"],
            mobile_identity=the_actor,
            confirmation={"scope": {"projectId": "P9"}},
            idempotency_key=f"confirm-{key}",
        )
        return service.revoke_device(
            device["deviceId"],
            expected_device_rev="1",
            reason="review-fix test revoke",
            actor=the_actor,
            idempotency_key=f"revoke-{key}",
        )

    def _eligible_final_pending_task(
        self,
        service,
        *,
        key: str,
        approval_policy=None,
    ):
        created, claim = self._running_task(
            service,
            client_task_id=f"{key}-draft",
            idempotency_key=f"{key}-task",
            approval_policy=approval_policy
            or {"makerChecker": True, "requiredApprovals": 1},
        )
        bundle = self._submit_bundle(
            service,
            claim.run_id,
            key=f"{key}-bundle",
            bundle_ref=f"B-{key}",
        )
        return created, claim, bundle

    # ------------------------------------------------------------------
    # Catalog / detail / route auth
    # ------------------------------------------------------------------
    def test_sops_catalog_detail_auth_and_route_validation(self):
        store, service, _ = make_service(enforce_device_scope=True)
        self.addCleanup(store.close)
        app = CoordinatorApp(
            service,
            actor_resolver=trusted_header_actor_resolver(),
        )
        status, unauth = app.handle("GET", "/v1/sops", {}, b"")
        self.assertEqual(status, 401)
        status, node = app.handle(
            "GET",
            "/v1/sops",
            {"X-Node-Id": "N3", **alice_headers()},
            b"",
        )
        self.assertEqual(status, 403)
        self.assertEqual(node["code"], "NODE_FORBIDDEN")
        # No project scope is required for the catalog.
        status, catalog = app.handle(
            "GET",
            "/v1/sops",
            {"X-Authenticated-Subject": "anyone@example.com"},
            b"",
        )
        self.assertEqual(status, 200, catalog)
        self.assertEqual(catalog["schemaVersion"], "1")
        self.assertEqual(len(catalog["sops"]), 1)
        entry = catalog["sops"][0]
        self.assertEqual(entry["id"], "timeline-change")
        self.assertEqual(entry["version"], "1")
        self.assertEqual(entry["sopRef"], "timeline-change@1")
        self.assertEqual(entry["stageCount"], 10)
        self.assertRegex(entry["workflowDigest"], r"^sha256:[0-9a-f]{64}$")
        status, detail = app.handle(
            "GET",
            "/v1/sops/timeline-change/versions/1",
            alice_headers(),
            b"",
        )
        self.assertEqual(status, 200, detail)
        self.assertEqual(detail["workflow"], GOLDEN_WORKFLOW)
        self.assertEqual(len(detail["stages"]), 10)
        self.assertEqual(len(detail["gates"]), 14)
        self.assertEqual(
            [stage["stageId"] for stage in detail["stages"]],
            [
                "S00",
                "S10",
                "S20",
                "S30",
                "S40",
                "S45",
                "S50",
                "S60",
                "S70",
                "S80",
            ],
        )
        self.assertTrue(detail["allowedActions"])
        for path, method, headers, expected in [
            ("/v1/sops/timeline-change/versions/bad%2Fver", "GET", alice_headers(), 400),
            ("/v1/sops/Bad_ID/versions/1", "GET", alice_headers(), 400),
            ("/v1/sops/timeline-change/versions/9", "GET", alice_headers(), 404),
            ("/v1/sops/", "GET", alice_headers(), 404),
            ("/v1/sops/extra", "GET", alice_headers(), 404),
            ("/v1/sops", "POST", alice_headers(), 405),
            ("/v1/sops/timeline-change/versions/1", "DELETE", alice_headers(), 405),
            ("/v1/sops?foo=1", "GET", alice_headers(), 400),
        ]:
            with self.subTest(path=path, method=method):
                status, body = app.handle(method, path, headers, b"")
                self.assertEqual(status, expected, body)

    # ------------------------------------------------------------------
    # Plan pinning, claim, P3, legacy/unknown, planRef validation
    # ------------------------------------------------------------------
    def test_plan_pinning_claim_p3_and_mismatch_validation(self):
        store, service, clock = make_service()
        self.addCleanup(store.close)
        created = create_task(service)
        plans = store.query_all(
            "SELECT * FROM plans WHERE task_id = ?",
            (created.task_id,),
        )
        self.assertEqual(len(plans), 1)
        plan = plans[0]
        self.assertEqual(plan["plan_ref"], "S1")
        self.assertEqual(plan["plan_version"], 1)
        self.assertEqual(plan["sop_ref"], "timeline-change@1")
        self.assertEqual(plan["created_by"], "actor:U7")
        goal = store.query_one(
            "SELECT * FROM goal_versions WHERE task_id = ? AND version = '1'",
            (created.task_id,),
        )
        self.assertEqual(plan["goal_digest"], goal["digest"])
        step_graph = json.loads(plan["step_graph_json"])
        self.assertEqual(step_graph["steps"], GOLDEN_WORKFLOW["steps"])
        self.assertEqual(step_graph["edges"], GOLDEN_WORKFLOW["edges"])
        self.assertRegex(plan["plan_digest"], r"^sha256:[0-9a-f]{64}$")

        # Idempotent P2 replay must not create a second plan.
        replay = create_task(service)
        self.assertEqual(replay.task_id, created.task_id)
        self.assertEqual(
            store.query_one(
                "SELECT COUNT(*) AS n FROM plans WHERE task_id = ?",
                (created.task_id,),
            )["n"],
            1,
        )

        claim = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        run = store.query_one(
            "SELECT * FROM runs WHERE run_id = ?",
            (claim.run_id,),
        )
        self.assertEqual(run["plan_ref"], "S1")

        # E3 manifest / E2 bundle / A1 boundFacts must match pinned S1.
        with self.assertRaises(Conflict) as manifest_error:
            service.store_context_manifest(
                claim.run_id,
                manifest=context_manifest(plan_ref="S2"),
                command_id=created.command_id,
                idempotency_key="mismatch-manifest",
            )
        self.assertEqual(manifest_error.exception.code, "PLAN_REF_MISMATCH")
        service.submit_receipt(
            created.command_id,
            run_id=claim.run_id,
            epoch=claim.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        with self.assertRaises(Conflict) as bundle_error:
            self._submit_bundle(
                service,
                claim.run_id,
                plan_ref="S2",
                key="mismatch-bundle",
            )
        self.assertEqual(bundle_error.exception.code, "PLAN_REF_MISMATCH")

        # A1 CORRECTION boundFacts.planRef mismatch is rejected.
        created_a1 = create_task(
            service,
            client_task_id="mismatch-a1",
            idempotency_key="mismatch-a1-task",
            approval_policy={"makerChecker": True, "requiredApprovals": 1},
        )
        run_a1, _ = hold_for_decision(service, created_a1)
        bad_bound = correction_bound_facts(run_a1, task_id=created_a1.task_id)
        bad_bound["planRef"] = "S2"
        with self.assertRaises(Conflict) as approval_error:
            service.open_approval(
                run_id=run_a1,
                kind="CORRECTION",
                decision_ref="D1",
                expected_task_rev=4,
                bound_facts=bad_bound,
                choices=["CORRECT", "REPLAN"],
                expires_at="2026-12-22T09:15:00Z",
                idempotency_key="mismatch-approval",
            )
        self.assertEqual(approval_error.exception.code, "PLAN_REF_MISMATCH")

        # FINAL boundFacts has no planRef (existing contract) and is allowed;
        # a present planRef is checked when supplied.
        created_e2, claim_e2 = self._running_task(
            service,
            client_task_id="mismatch-final",
            idempotency_key="mismatch-final-task",
        )
        service.store_context_manifest(
            claim_e2.run_id,
            manifest=context_manifest(plan_ref="S1"),
            command_id=created_e2.command_id,
            idempotency_key="mismatch-final-manifest",
        )
        self._submit_bundle(service, claim_e2.run_id, key="mismatch-final-bundle")
        task_e2 = service.get_task(created_e2.task_id)
        self.assertEqual(task_e2["phase"], "AWAITING_ACCEPTANCE")
        self.assertEqual(len(task_e2["approvals"]), 1)
        self.assertNotIn("planRef", task_e2["approvals"][0]["boundFacts"])

        # P3 creates a new plan for the new goal version and carries sopRef.
        created_p3 = create_task(
            service,
            client_task_id="p3-draft",
            idempotency_key="p3-task",
            approval_policy={"makerChecker": True, "requiredApprovals": 1},
        )
        run_p3, _ = hold_for_decision(service, created_p3)
        goal_p3 = copy.deepcopy(p2_request()["goal"])
        goal_p3["instructionRef"] = "user-message:T42:instruction-v2"
        revision = service.revise_goal(
            created_p3.task_id,
            expected_task_rev=4,
            parent_goal_version="1",
            goal=goal_p3,
            reason="replan",
            actor="actor:U7",
            idempotency_key="p3-revision",
        )
        self.assertEqual(revision["goalVersion"], "2")
        self.assertEqual(revision["phase"], "QUEUED")
        plans_p3 = store.query_all(
            "SELECT * FROM plans WHERE task_id = ? ORDER BY goal_version",
            (created_p3.task_id,),
        )
        self.assertEqual(
            [(plan["goal_version"], plan["plan_ref"]) for plan in plans_p3],
            [("1", "S1"), ("2", "S1")],
        )
        self.assertNotEqual(
            plans_p3[0]["plan_id"],
            plans_p3[1]["plan_id"],
        )
        new_claim = service.claim_command(
            revision["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        new_run = store.query_one(
            "SELECT * FROM runs WHERE run_id = ?",
            (new_claim.run_id,),
        )
        self.assertEqual(new_run["plan_ref"], "S1")
        projection = service.get_task_sop(created_p3.task_id)
        self.assertEqual(projection["sopState"], "ACTIVE")
        self.assertEqual(projection["plan"]["goalVersion"], "2")
        self.assertEqual(projection["plan"]["planRef"], "S1")
        historical = service.get_task_sop(
            created_p3.task_id,
            run_id=run_p3,
        )
        self.assertTrue(historical["run"]["historical"])
        self.assertEqual(historical["plan"]["goalVersion"], "1")
        # Current projection never mixes the prior run's facts.
        current_run_refs = [
            ref["id"]
            for ref in projection["evidenceRefs"]
            if ref["kind"] == "RUN"
        ]
        self.assertEqual(current_run_refs, [new_claim.run_id])
        self.assertNotIn(
            run_p3,
            [ref["id"] for ref in projection["evidenceRefs"]],
        )
        self.assertEqual(
            [ref["id"] for ref in historical["evidenceRefs"] if ref["kind"] == "RUN"],
            [run_p3],
        )

        # Unknown sopRef is accepted at P2/P3 but pins no plan; claim keeps
        # runs.plan_ref NULL and Q9 reports UNSUPPORTED_SOP_REF.
        unknown = create_task(
            service,
            client_task_id="unknown-draft",
            idempotency_key="unknown-task",
            sop_ref="unknown-sop@1",
        )
        self.assertIsNone(
            store.query_one(
                "SELECT * FROM plans WHERE task_id = ?",
                (unknown.task_id,),
            )
        )
        unknown_claim = service.claim_command(
            unknown.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        self.assertIsNone(
            store.query_one(
                "SELECT plan_ref FROM runs WHERE run_id = ?",
                (unknown_claim.run_id,),
            )["plan_ref"]
        )
        missing = service.get_task_sop(unknown.task_id)
        self.assertEqual(missing["sopState"], "UNSUPPORTED_SOP_REF")
        self.assertEqual(
            missing["degraded"]["code"],
            "UNSUPPORTED_SOP_REF",
        )
        self.assertIsNone(missing["plan"])
        self.assertEqual(missing["stages"], [])
        # Legacy/no-plan paths keep accepting arbitrary planRef values.
        service.store_context_manifest(
            unknown_claim.run_id,
            manifest=context_manifest(plan_ref="S2"),
            command_id=unknown.command_id,
            idempotency_key="legacy-manifest",
        )

    # ------------------------------------------------------------------
    # Q9 correction/approval matrix
    # ------------------------------------------------------------------
    def test_q9_correction_and_approval_matrix(self):
        store, service, clock = make_service()
        self.addCleanup(store.close)
        created = create_task(service)

        queued = service.get_task_sop(created.task_id)
        self.assertEqual(queued["sopState"], "ACTIVE")
        self.assertEqual(queued["currentStage"]["stageId"], "S10")
        self.assertEqual(queued["currentStage"]["state"], "NOT_STARTED")
        queued_states = self.states(queued)
        self.assertEqual(queued_states["S00"], "PASSED")
        self.assertEqual(queued_states["S10"], "NOT_STARTED")
        self.assertEqual(queued_states["S20"], "NOT_OBSERVABLE")
        self.assertEqual(queued_states["S30"], "PASSED")
        queued_gates = self.gates(queued)
        self.assertEqual(queued_gates["E-S00-S10"]["status"], "PASS")
        self.assertEqual(queued_gates["E-S30-S40"]["status"], "WAITING")
        self.assertEqual(self.evidence(queued, "S00")["G1"], "PASS")
        self.assertEqual(self.evidence(queued, "S00")["K1"], "UNVERIFIED")

        claim = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        claimed = service.get_task_sop(created.task_id)
        claimed_states = self.states(claimed)
        self.assertEqual(claimed_states["S10"], "PASSED")
        self.assertEqual(claimed_states["S40"], "WAITING")
        self.assertEqual(claimed["currentStage"]["stageId"], "S40")
        self.assertEqual(claimed["currentStage"]["state"], "WAITING")
        claimed_evidence = self.evidence(claimed, "S10")
        self.assertEqual(claimed_evidence["RUN_CLAIMED"], "PASS")
        self.assertEqual(claimed_evidence["LEASE_ACTIVE"], "PASS")
        for label in ("W0", "B0", "write-boundary-proof"):
            self.assertEqual(claimed_evidence[label], "UNVERIFIED")
            self.assertNotEqual(claimed_evidence[label], "PASS")
        claimed_gates = self.gates(claimed)
        self.assertEqual(claimed_gates["E-S10-S20"]["status"], "UNKNOWN")
        self.assertEqual(claimed_gates["E-S30-S40"]["status"], "PASS")

        service.submit_receipt(
            created.command_id,
            run_id=claim.run_id,
            epoch=claim.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        running = service.get_task_sop(created.task_id)
        self.assertEqual(self.states(running)["S40"], "ACTIVE")
        self.assertEqual(running["currentStage"]["stageId"], "S40")
        self.assertEqual(running["currentStage"]["state"], "ACTIVE")
        self.assertEqual(
            self.gates(running)["E-S40-S60"]["status"],
            "WAITING",
        )
        self.assertTrue(running["allowedActions"])
        self.assertTrue(
            all(item["actor"] == "USER" for item in running["allowedActions"])
        )

        held = service.hold_task(created.task_id, expected_rev=3)
        self.assertEqual(held["phase"], "HOLDING")
        holding = service.get_task_sop(created.task_id)
        self.assertEqual(self.states(holding)["S45"], "ACTIVE")
        self.assertEqual(holding["currentStage"]["stageId"], "S45")
        holding_gates = self.gates(holding)
        self.assertEqual(holding_gates["E-S40-S45"]["status"], "PASS")
        self.assertEqual(holding_gates["E-S45-S50"]["status"], "WAITING")
        holding_x1 = self.evidence(holding, "S45")
        self.assertEqual(holding_x1["X1-denied"], "UNVERIFIED")
        self.assertEqual(holding_x1["workspace-snapshot"], "UNVERIFIED")
        self.assertEqual(holding_x1["D1"], "UNVERIFIED")

        approval = service.open_approval(
            run_id=claim.run_id,
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=correction_bound_facts(
                claim.run_id,
                expires_at="2026-12-22T09:15:00Z",
            ),
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at="2026-12-22T09:15:00Z",
            idempotency_key="a1-open",
        )
        pending = service.get_task_sop(created.task_id)
        self.assertEqual(pending["sopState"], "ACTIVE")
        self.assertEqual(self.states(pending)["S50"], "WAITING")
        self.assertEqual(pending["currentStage"]["stageId"], "S50")
        self.assertEqual(pending["currentStage"]["state"], "WAITING")
        pending_gates = self.gates(pending)
        self.assertEqual(pending_gates["E-S50-S40"]["status"], "WAITING")
        self.assertEqual(
            pending_gates["E-S50-S40"]["reasonCode"],
            "APPROVAL_PENDING",
        )
        self.assertEqual(self.evidence(pending, "S50")["A1-decision"], "WAITING")
        self.assertEqual(pending["allowedActions"][0]["actor"], "USER")

        # A1 CORRECT moves back to implementation; S50 passes.
        service.decide_approval(
            approval_id=approval["approvalId"],
            choice="CORRECT",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            reason="fix within scope",
            idempotency_key="a1-correct",
        )
        correcting = service.get_task_sop(created.task_id)
        self.assertEqual(self.states(correcting)["S50"], "PASSED")
        self.assertEqual(self.states(correcting)["S40"], "ACTIVE")
        self.assertEqual(correcting["currentStage"]["stageId"], "S40")
        self.assertEqual(
            self.gates(correcting)["E-S50-S40"]["status"],
            "PASS",
        )

        # Partial quorum: never PASS, WAITING with APPROVAL_PARTIAL.
        created_partial, run_partial, approval_partial = self._open_a1(
            service,
            required=2,
            key="a1-partial",
        )
        self.assertEqual(approval_partial["requiredApprovals"], 2)
        service.decide_approval(
            approval_id=approval_partial["approvalId"],
            choice="CORRECT",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval_partial["boundDigest"],
            actor="actor:U8",
            reason="first of two",
            idempotency_key="a1-partial-1",
        )
        partial = service.get_task_sop(created_partial.task_id)
        self.assertEqual(partial["sopState"], "ACTIVE")
        self.assertEqual(self.states(partial)["S50"], "WAITING")
        self.assertEqual(
            self.evidence(partial, "S50")["A1-decision"],
            "WAITING",
        )
        partial_gate = self.gates(partial)["E-S50-S40"]
        self.assertEqual(partial_gate["status"], "WAITING")
        self.assertEqual(partial_gate["reasonCode"], "APPROVAL_PARTIAL")
        self.assertNotEqual(self.states(partial)["S50"], "PASSED")
        self.assertNotEqual(
            self.evidence(partial, "S50")["A1-decision"],
            "PASS",
        )

        # Expired A1 is UNVERIFIED (not PASS); approval gate FAIL/UNKNOWN.
        created_exp, run_exp, approval_exp = self._open_a1(
            service,
            key="a1-expired",
            expires_at="2026-12-22T09:05:00Z",
        )
        clock.advance(6 * 60)
        service.heartbeat(
            node_id="N3",
            device_version="1",
            capabilities=[],
            current_lease={
                "taskId": created_exp.task_id,
                "runId": run_exp,
                "epoch": 1,
            },
            last_cursor="0",
        )
        expired = service.get_task_sop(created_exp.task_id)
        self.assertEqual(expired["sopState"], "ACTIVE")
        self.assertEqual(self.states(expired)["S50"], "UNVERIFIED")
        self.assertEqual(
            self.evidence(expired, "S50")["A1-decision"],
            "UNVERIFIED",
        )
        self.assertIn(
            self.gates(expired)["E-S50-S40"]["status"],
            {"FAIL", "UNKNOWN"},
        )

        # REPLAN: S50 PASSED, REPLAN edge PASS, CORRECT edge N/A.
        created_replan, run_replan, approval_replan = self._open_a1(
            service,
            key="a1-replan",
            expires_at="2026-12-22T09:15:00Z",
        )
        # Clock is at 09:06, expiry 09:15 is still valid.
        service.decide_approval(
            approval_id=approval_replan["approvalId"],
            choice="REPLAN",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval_replan["boundDigest"],
            actor="actor:U8",
            reason="new plan needed",
            idempotency_key="a1-replan-decision",
        )
        replan = service.get_task_sop(created_replan.task_id)
        self.assertEqual(self.states(replan)["S50"], "PASSED")
        self.assertEqual(replan["currentStage"]["stageId"], "S50")
        replan_gates = self.gates(replan)
        self.assertEqual(replan_gates["E-S50-S00"]["status"], "PASS")
        self.assertEqual(
            replan_gates["E-S50-S40"]["status"],
            "NOT_APPLICABLE",
        )

        # A1 CANCEL: decision passes S50, task enters STOPPING -> BLOCKED.
        created_cancel_a1, run_cancel_a1, approval_cancel_a1 = self._open_a1(
            service,
            key="a1-cancel",
            expires_at="2026-12-22T09:30:00Z",
        )
        service.decide_approval(
            approval_id=approval_cancel_a1["approvalId"],
            choice="CANCEL",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval_cancel_a1["boundDigest"],
            actor="actor:U8",
            reason="cancel via A1",
            idempotency_key="a1-cancel-decision",
        )
        cancel_a1 = service.get_task_sop(created_cancel_a1.task_id)
        self.assertEqual(self.states(cancel_a1)["S50"], "PASSED")
        self.assertEqual(cancel_a1["sopState"], "BLOCKED")
        self.assertEqual(cancel_a1["blockedReason"]["code"], "TASK_STOPPING")
        self.assertNotIn(
            "ACTIVE",
            {stage["state"] for stage in cancel_a1["stages"]},
        )
        self.assertNotIn(
            "WAITING",
            {stage["state"] for stage in cancel_a1["stages"]},
        )

    # ------------------------------------------------------------------
    # Q9 evidence / FINAL / terminal / conflict matrix
    # ------------------------------------------------------------------
    def test_q9_evidence_final_done_terminal_and_conflict_matrix(self):
        store, service, clock = make_service()
        self.addCleanup(store.close)
        created, claim = self._running_task(
            service,
            client_task_id="evidence-draft",
            idempotency_key="evidence-task",
            approval_policy={"makerChecker": True, "requiredApprovals": 1},
        )
        # Ineligible bundle (only one failing assertion, required missing).
        ineligible = self._submit_bundle(
            service,
            claim.run_id,
            assertions=[assertion_result("AC01", "FAIL")],
            key="ineligible-bundle",
            bundle_ref="B-bad",
        )
        self.assertFalse(ineligible["acceptanceEligible"])
        bad = service.get_task_sop(created.task_id)
        self.assertEqual(self.states(bad)["S60"], "ACTIVE")
        self.assertEqual(bad["currentStage"]["stageId"], "S60")
        bad_gates = self.gates(bad)
        self.assertEqual(bad_gates["E-S60-S70"]["status"], "FAIL")
        self.assertEqual(bad_gates["E-S60-S70"]["reasonCode"], "EVIDENCE_NOT_ELIGIBLE")
        self.assertEqual(bad_gates["E-S60-S40"]["status"], "UNKNOWN")
        self.assertEqual(bad_gates["E-S60-S45"]["status"], "UNKNOWN")
        self.assertEqual(self.states(bad)["S70"], "NOT_STARTED")
        self.assertEqual(self.evidence(bad, "S60")["auto-correction-limit"], "UNVERIFIED")

        # Eligible bundle supersedes it, opens FINAL, S60 PASSED / S70 WAITING.
        clock.advance(1)
        eligible = self._submit_bundle(
            service,
            claim.run_id,
            key="eligible-bundle",
            bundle_ref="B-ok",
        )
        self.assertTrue(eligible["acceptanceEligible"])
        pending = service.get_task_sop(created.task_id)
        self.assertEqual(pending["sopState"], "ACTIVE")
        self.assertEqual(self.states(pending)["S60"], "PASSED")
        self.assertEqual(self.states(pending)["S70"], "WAITING")
        self.assertEqual(pending["currentStage"]["stageId"], "S70")
        self.assertEqual(pending["currentStage"]["state"], "WAITING")
        pending_gates = self.gates(pending)
        self.assertEqual(pending_gates["E-S60-S70"]["status"], "PASS")
        self.assertEqual(pending_gates["E-S70-S80"]["status"], "WAITING")
        self.assertEqual(pending_gates["E-S70-S40"]["status"], "WAITING")
        self.assertEqual(self.evidence(pending, "S70")["A2-decision"], "WAITING")
        self.assertEqual(self.evidence(pending, "S60")["W1"], "PASS")
        self.assertEqual(self.evidence(pending, "S60")["B1"], "PASS")

        # Ambiguous latest bundle (same createdAt) -> CONFLICT.
        row = store.query_one(
            "SELECT * FROM evidence_bundles WHERE bundle_id = ?",
            (eligible["bundleId"],),
        )
        with store.transaction() as conn:
            conn.execute(
                """
                INSERT INTO evidence_bundles(
                    bundle_id, run_id, task_id, workspace_rev, goal_version,
                    plan_ref, bundle_ref, artifact_ref, assertion_results_json,
                    unresolved_effects_json, acceptance_eligible, digest,
                    created_at, missing_assertions_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "bundle-tie",
                    row["run_id"],
                    row["task_id"],
                    row["workspace_rev"],
                    row["goal_version"],
                    row["plan_ref"],
                    "B-tie",
                    row["artifact_ref"],
                    row["assertion_results_json"],
                    row["unresolved_effects_json"],
                    row["acceptance_eligible"],
                    row["digest"],
                    row["created_at"],
                    row["missing_assertions_json"],
                ),
            )
        tied = service.get_task_sop(created.task_id)
        self.assertEqual(tied["sopState"], "CONFLICT")
        self.assertEqual(tied["blockedReason"]["code"], "SOP_CONFLICT")
        self.assertIsNone(tied["currentStage"])
        self.assertEqual(tied["allowedActions"], [])
        self.assertNotIn(
            "PASSED",
            {stage["state"] for stage in tied["stages"]},
        )
        self.assertTrue(
            all(
                gate["status"] in {"CONFLICT", "NOT_APPLICABLE"}
                for gate in tied["gates"]
            )
        )
        self.assertFalse(
            any(ref["status"] == "PASS" for ref in tied["evidenceRefs"])
        )
        with store.transaction() as conn:
            conn.execute(
                "DELETE FROM evidence_bundles WHERE bundle_id = 'bundle-tie'"
            )

        # FINAL ACCEPT -> DONE, S80 PASSED, audit-record UNVERIFIED.
        task = service.get_task(created.task_id)
        final = task["approvals"][0]
        service.decide_approval(
            approval_id=final["approvalId"],
            choice="ACCEPT",
            expected_task_rev=int(final["taskRev"]),
            expected_approval_rev=int(final["approvalRev"]),
            bound_digest=final["boundDigest"],
            actor="actor:U8",
            reason="accepted",
            idempotency_key="final-accept",
        )
        done = service.get_task_sop(created.task_id)
        self.assertEqual(done["sopState"], "DONE")
        self.assertEqual(done["currentStage"]["stageId"], "S80")
        self.assertEqual(done["currentStage"]["state"], "PASSED")
        self.assertEqual(self.states(done)["S80"], "PASSED")
        done_exit = self.evidence(done, "S80")
        self.assertEqual(done_exit["TASK_DONE"], "PASS")
        self.assertEqual(done_exit["RUN_CLOSED"], "PASS")
        self.assertEqual(done_exit["LEASE_RELEASED"], "PASS")
        self.assertEqual(done_exit["audit-record"], "UNVERIFIED")
        self.assertEqual(self.gates(done)["E-S70-S80"]["status"], "PASS")
        self.assertIsNone(done["blockedReason"])
        self.assertIsNone(done["degraded"])

        # RETURN: S70 PASSED, run returns to S40 ACTIVE, RETURN edge PASS.
        created_ret, claim_ret = self._running_task(
            service,
            client_task_id="return-draft",
            idempotency_key="return-task",
            approval_policy={"makerChecker": True, "requiredApprovals": 1},
        )
        self._submit_bundle(service, claim_ret.run_id, key="return-bundle")
        task_ret = service.get_task(created_ret.task_id)
        final_ret = task_ret["approvals"][0]
        service.decide_approval(
            approval_id=final_ret["approvalId"],
            choice="RETURN",
            expected_task_rev=int(final_ret["taskRev"]),
            expected_approval_rev=int(final_ret["approvalRev"]),
            bound_digest=final_ret["boundDigest"],
            actor="actor:U8",
            reason="return for revision",
            idempotency_key="final-return",
        )
        returned = service.get_task_sop(created_ret.task_id)
        self.assertEqual(self.states(returned)["S70"], "PASSED")
        self.assertEqual(self.states(returned)["S40"], "ACTIVE")
        self.assertEqual(returned["currentStage"]["stageId"], "S40")
        self.assertEqual(self.gates(returned)["E-S70-S40"]["status"], "PASS")

        # Lease expiry: open run with expired lease -> BLOCKED/LEASE_EXPIRED.
        created_lease = create_task(
            service,
            client_task_id="lease-draft",
            idempotency_key="lease-task",
        )
        service.claim_command(
            created_lease.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        clock.advance(60)
        leased = service.get_task_sop(created_lease.task_id)
        self.assertEqual(leased["sopState"], "BLOCKED")
        self.assertEqual(leased["blockedReason"]["code"], "LEASE_EXPIRED")
        self.assertEqual(leased["currentStage"]["stageId"], "S10")
        self.assertEqual(leased["currentStage"]["state"], "BLOCKED")
        self.assertEqual(self.states(leased)["S10"], "BLOCKED")
        self.assertEqual(self.gates(leased)["E-S10-S20"]["status"], "FAIL")
        self.assertEqual(self.states(leased)["S10"], "BLOCKED")
        self.assertEqual(self.states(leased)["S30"], "UNVERIFIED")
        self.assertEqual(self.states(leased)["S40"], "UNVERIFIED")
        self.assertEqual(
            self.gates(leased)["E-S30-S40"]["status"],
            "UNKNOWN",
        )
        self.assertEqual(
            self.gates(leased)["E-S30-S40"]["reasonCode"],
            "LEASE_NOT_ACTIVE",
        )
        self.assertFalse(
            any(
                ref["status"] == "PASS"
                and ref["kind"]
                in {
                    "RUN",
                    "COMMAND",
                    "APPROVAL",
                    "EVIDENCE_BUNDLE",
                }
                for ref in leased["evidenceRefs"]
            )
        )
        lease_ref = next(
            ref for ref in leased["evidenceRefs"] if ref["kind"] == "LEASE"
        )
        self.assertEqual(lease_ref["status"], "FAIL")

        # Terminal STOPPING/CANCELLED overrides never leave ACTIVE/WAITING.
        created_cancel, claim_cancel = self._running_task(
            service,
            client_task_id="cancel-draft",
            idempotency_key="cancel-task",
        )
        stop = service.request_command(
            created_cancel.task_id,
            expected_task_rev=3,
            run_id=claim_cancel.run_id,
            epoch=1,
            kind="CANCEL_RUN",
            reason="cancel",
            actor="actor:U7",
            idempotency_key="cancel-command",
        )
        stopping = service.get_task_sop(created_cancel.task_id)
        self.assertEqual(stopping["sopState"], "BLOCKED")
        self.assertEqual(stopping["blockedReason"]["code"], "TASK_STOPPING")
        self.assertNotIn(
            "ACTIVE",
            {stage["state"] for stage in stopping["stages"]},
        )
        self.assertNotIn(
            "WAITING",
            {stage["state"] for stage in stopping["stages"]},
        )
        claimed_control = service.claim_command(
            stop["commandId"],
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        service.submit_receipt(
            stop["commandId"],
            run_id=claimed_control.run_id,
            epoch=claimed_control.epoch,
            receipt_seq="1",
            status="APPLIED",
            native_ref="native:cancel",
        )
        cancelled = service.get_task_sop(created_cancel.task_id)
        self.assertEqual(cancelled["sopState"], "BLOCKED")
        self.assertEqual(cancelled["blockedReason"]["code"], "TASK_CANCELLED")
        self.assertNotIn(
            "ACTIVE",
            {stage["state"] for stage in cancelled["stages"]},
        )

        # Plan digest mismatch -> CONFLICT (fail-closed).
        created_conflict = create_task(
            service,
            client_task_id="conflict-draft",
            idempotency_key="conflict-task",
        )
        with store.transaction() as conn:
            conn.execute(
                "UPDATE plans SET plan_digest = 'sha256:bad' WHERE task_id = ?",
                (created_conflict.task_id,),
            )
        conflict = service.get_task_sop(created_conflict.task_id)
        self.assertEqual(conflict["sopState"], "CONFLICT")
        self.assertEqual(conflict["blockedReason"]["code"], "SOP_CONFLICT")
        self.assertIsNone(conflict["currentStage"])
        self.assertEqual(conflict["allowedActions"], [])
        self.assertNotIn(
            "PASSED",
            {stage["state"] for stage in conflict["stages"]},
        )
        self.assertTrue(
            all(
                gate["status"] in {"CONFLICT", "NOT_APPLICABLE"}
                for gate in conflict["gates"]
            )
        )
        self.assertFalse(
            any(ref["status"] == "PASS" for ref in conflict["evidenceRefs"])
        )

    def test_parked_ineligible_verifying_without_lease_reports_evidence_failure(self):
        store, service, clock = make_service()
        self.addCleanup(store.close)
        created, claim = self._running_task(
            service,
            client_task_id="parked-evidence",
            idempotency_key="parked-evidence-task",
        )
        bad = self._submit_bundle(
            service,
            claim.run_id,
            assertions=[assertion_result("AC01", "FAIL")],
            key="parked-bad",
            bundle_ref="B-parked-bad",
        )
        self.assertFalse(bad["acceptanceEligible"])
        before = service.get_task_sop(created.task_id)
        self.assertEqual(self.states(before)["S60"], "ACTIVE")
        self.assertEqual(self.gates(before)["E-S60-S70"]["reasonCode"], "EVIDENCE_NOT_ELIGIBLE")
        # Node releases the lease (e.g. after the evidence-ineligible park) so
        # queued tasks are not blocked. The SOP must still explain the real
        # failure instead of reverting to S10 LEASE_EXPIRED.
        clock.advance(60)
        parked = service.get_task_sop(created.task_id)
        self.assertEqual(parked["sopState"], "BLOCKED")
        self.assertEqual(parked["blockedReason"]["code"], "EVIDENCE_NOT_ELIGIBLE")
        self.assertEqual(parked["currentStage"]["stageId"], "S60")
        self.assertEqual(parked["currentStage"]["state"], "BLOCKED")
        self.assertEqual(self.gates(parked)["E-S60-S70"]["status"], "FAIL")
        self.assertEqual(self.gates(parked)["E-S60-S70"]["reasonCode"], "EVIDENCE_NOT_ELIGIBLE")

    def test_q9_a1_correct_then_evidence_and_accept_has_no_false_conflict(self):
        store, service, _ = make_service()
        self.addCleanup(store.close)
        created, run_id, approval = self._open_a1(
            service,
            key="a1-then-evidence",
            expires_at="2026-12-22T09:15:00Z",
        )
        decision = service.decide_approval(
            approval_id=approval["approvalId"],
            choice="CORRECT",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U8",
            reason="correct then verify",
            idempotency_key="a1-then-evidence-correct",
        )
        command_id = decision["commandId"]
        claimed = service.claim_command(
            command_id,
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        service.consume_command(
            command_id,
            run_id=claimed.run_id,
            epoch=1,
            observed_workspace_rev="W0",
            bound_digest=approval["boundDigest"],
            capability_ref="K1",
            idempotency_key="a1-then-evidence-consume",
        )
        service.submit_receipt(
            command_id,
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        running = service.get_task_sop(created.task_id)
        self.assertEqual(running["sopState"], "ACTIVE")
        self.assertEqual(self.states(running)["S50"], "PASSED")
        self.assertEqual(self.states(running)["S40"], "ACTIVE")
        self.assertEqual(self.gates(running)["E-S50-S40"]["status"], "PASS")

        self._submit_bundle(
            service,
            run_id,
            key="a1-then-evidence-bundle",
        )
        pending = service.get_task_sop(created.task_id)
        # S40->S45 and S40->S60 both passed historically; this is not a
        # multi-branch conflict because they are sequential event edges.
        self.assertEqual(pending["sopState"], "ACTIVE")
        self.assertEqual(self.states(pending)["S45"], "PASSED")
        self.assertEqual(self.states(pending)["S40"], "PASSED")
        self.assertEqual(self.states(pending)["S50"], "PASSED")
        self.assertEqual(self.states(pending)["S60"], "PASSED")
        self.assertEqual(self.states(pending)["S70"], "WAITING")
        self.assertEqual(pending["currentStage"]["stageId"], "S70")
        pending_gates = self.gates(pending)
        self.assertEqual(pending_gates["E-S40-S45"]["status"], "PASS")
        self.assertEqual(pending_gates["E-S40-S60"]["status"], "PASS")
        self.assertEqual(pending_gates["E-S50-S40"]["status"], "PASS")
        self.assertEqual(pending_gates["E-S60-S70"]["status"], "PASS")
        self.assertEqual(pending_gates["E-S70-S80"]["status"], "WAITING")
        self.assertIsNone(pending["blockedReason"])

        task = service.get_task(created.task_id)
        final = task["approvals"][0]
        service.decide_approval(
            approval_id=final["approvalId"],
            choice="ACCEPT",
            expected_task_rev=int(final["taskRev"]),
            expected_approval_rev=int(final["approvalRev"]),
            bound_digest=final["boundDigest"],
            actor="actor:U8",
            reason="accept after correction",
            idempotency_key="a1-then-evidence-accept",
        )
        done = service.get_task_sop(created.task_id)
        self.assertEqual(done["sopState"], "DONE")
        self.assertEqual(done["currentStage"]["stageId"], "S80")
        self.assertIsNone(done["blockedReason"])

    # ------------------------------------------------------------------
    # Task-131 P0: FINAL expiry / revoke / takeover -> 200 fail-closed S70
    # ------------------------------------------------------------------
    def test_q9_final_expiry_revoke_takeover_and_q10_historical(self):
        store, service, clock = make_service()
        self.addCleanup(store.close)
        dev_app = CoordinatorApp(service)

        # (a) FINAL approval expiry -> ACTIVE / S70 UNVERIFIED, gates FAIL.
        created_exp, claim_exp, _ = self._eligible_final_pending_task(
            service,
            key="final-expired",
        )
        clock.advance(16 * 60)
        # Even when the lease also expired, approval invalidation takes
        # precedence for sopState/currentStage (approval-blocked over
        # lease-blocked), while S10 still records the expired lease honestly.
        both_blocked = service.get_task_sop(created_exp.task_id)
        self.assertEqual(both_blocked["sopState"], "ACTIVE")
        self.assertEqual(both_blocked["currentStage"]["stageId"], "S70")
        self.assertEqual(both_blocked["currentStage"]["state"], "UNVERIFIED")
        self.assertEqual(
            both_blocked["blockedReason"]["code"],
            "APPROVAL_EXPIRED",
        )
        self.assertEqual(self.states(both_blocked)["S10"], "BLOCKED")
        self.assertEqual(
            self.gates(both_blocked)["E-S10-S20"]["status"],
            "FAIL",
        )
        self.assertEqual(
            self.gates(both_blocked)["E-S70-S80"]["status"],
            "FAIL",
        )
        # Keep the run lease alive via real node-protocol heartbeat renewal so
        # the FINAL expiry is the blocking fact under test.
        service.heartbeat(
            node_id="N3",
            device_version="1",
            capabilities=[],
            current_lease={
                "taskId": created_exp.task_id,
                "runId": claim_exp.run_id,
                "epoch": 1,
            },
            last_cursor="0",
        )
        expired = service.get_task_sop(created_exp.task_id)
        self.assertEqual(expired["sopState"], "ACTIVE")
        self.assertEqual(expired["currentStage"]["stageId"], "S70")
        self.assertEqual(expired["currentStage"]["state"], "UNVERIFIED")
        self.assertEqual(expired["currentStage"]["attempt"], 1)
        self.assertEqual(expired["blockedReason"]["code"], "APPROVAL_EXPIRED")
        self.assertEqual(expired["allowedActions"], [])
        self.assertEqual(self.states(expired)["S70"], "UNVERIFIED")
        self.assertEqual(self.gates(expired)["E-S70-S80"]["status"], "FAIL")
        self.assertEqual(
            self.gates(expired)["E-S70-S80"]["reasonCode"],
            "APPROVAL_EXPIRED",
        )
        self.assertEqual(self.gates(expired)["E-S70-S40"]["status"], "FAIL")
        self.assertEqual(
            self.gates(expired)["E-S70-S40"]["reasonCode"],
            "APPROVAL_EXPIRED",
        )
        self.assertEqual(self.evidence(expired, "S70")["A2-decision"], "UNVERIFIED")
        approval_ref = next(
            ref for ref in expired["evidenceRefs"] if ref["kind"] == "APPROVAL"
        )
        self.assertEqual(approval_ref["status"], "UNVERIFIED")
        self.assertEqual(expired["evidenceRefs"][0]["kind"], "GOAL_VERSION")
        status, http_expired = dev_app.handle(
            "GET",
            f"/v1/tasks/{created_exp.task_id}/sop",
            {},
            b"",
        )
        self.assertEqual(status, 200, http_expired)
        self.assertEqual(http_expired["sopState"], "ACTIVE")
        self.assertEqual(
            http_expired["currentStage"]["stageId"],
            "S70",
        )
        self.assertEqual(
            http_expired["currentStage"]["state"],
            "UNVERIFIED",
        )

        # (b) Device-revoked FINAL approval -> APPROVAL_REVOKED.
        created_rev, claim_rev, _ = self._eligible_final_pending_task(
            service,
            key="final-revoked",
        )
        self._revoke_device(service, the_actor="actor:U7", key="final-revoked")
        revoked = service.get_task_sop(created_rev.task_id)
        self.assertEqual(revoked["sopState"], "ACTIVE")
        self.assertEqual(revoked["currentStage"]["stageId"], "S70")
        self.assertEqual(revoked["currentStage"]["state"], "UNVERIFIED")
        self.assertEqual(revoked["blockedReason"]["code"], "APPROVAL_REVOKED")
        self.assertEqual(self.gates(revoked)["E-S70-S80"]["status"], "FAIL")
        self.assertEqual(
            self.gates(revoked)["E-S70-S80"]["reasonCode"],
            "APPROVAL_REVOKED",
        )
        self.assertEqual(
            self.gates(revoked)["E-S70-S40"]["reasonCode"],
            "APPROVAL_REVOKED",
        )
        self.assertEqual(revoked["allowedActions"], [])

        # (c) P6 takeover while AWAITING_ACCEPTANCE -> old FINAL SUPERSEDED,
        # default Q9 selects the old closed run (historical) and returns 200
        # S70 UNVERIFIED (never 500); plan/run planRef stay S1.
        created_to, claim_to, _ = self._eligible_final_pending_task(
            service,
            key="takeover-awaiting",
        )
        task_to = service.get_task(created_to.task_id)
        takeover = service.takeover_run(
            created_to.task_id,
            expected_task_rev=int(task_to["rev"]),
            run_id=claim_to.run_id,
            epoch=1,
            reason="takeover while awaiting acceptance",
            actor="actor:U7",
            idempotency_key="takeover-awaiting-acceptance",
        )
        self.assertEqual(takeover["phase"], "QUEUED")
        self.assertEqual(
            store.query_one(
                "SELECT COUNT(*) AS n FROM plans WHERE task_id = ?",
                (created_to.task_id,),
            )["n"],
            1,
        )
        take_q9 = service.get_task_sop(created_to.task_id)
        self.assertEqual(take_q9["sopState"], "ACTIVE")
        self.assertEqual(take_q9["currentStage"]["stageId"], "S70")
        self.assertEqual(take_q9["currentStage"]["state"], "UNVERIFIED")
        self.assertEqual(
            take_q9["blockedReason"]["code"],
            "APPROVAL_SUPERSEDED",
        )
        self.assertTrue(take_q9["run"]["historical"])
        self.assertEqual(take_q9["run"]["runId"], claim_to.run_id)
        self.assertEqual(take_q9["run"]["planRef"], "S1")
        self.assertEqual(take_q9["plan"]["planRef"], "S1")
        self.assertEqual(self.states(take_q9)["S10"], "PASSED")
        self.assertEqual(self.states(take_q9)["S40"], "PASSED")
        self.assertEqual(self.states(take_q9)["S60"], "PASSED")
        self.assertEqual(self.states(take_q9)["S70"], "UNVERIFIED")
        self.assertEqual(self.gates(take_q9)["E-S70-S80"]["status"], "FAIL")
        self.assertEqual(
            self.gates(take_q9)["E-S70-S80"]["reasonCode"],
            "APPROVAL_SUPERSEDED",
        )
        self.assertEqual(
            self.gates(take_q9)["E-S70-S40"]["reasonCode"],
            "APPROVAL_SUPERSEDED",
        )
        self.assertEqual(take_q9["allowedActions"], [])
        status, http_takeover = dev_app.handle(
            "GET",
            f"/v1/tasks/{created_to.task_id}/sop",
            {},
            b"",
        )
        self.assertEqual(status, 200, http_takeover)
        self.assertEqual(http_takeover["sopState"], "ACTIVE")
        self.assertEqual(
            http_takeover["currentStage"]["state"],
            "UNVERIFIED",
        )
        # Old run evidence remains addressable explicitly / by default while
        # no new run exists; a foreign task runId is rejected 404.
        old_q10 = service.list_evidence_bundles(
            created_to.task_id,
            run_id=claim_to.run_id,
        )
        self.assertEqual(len(old_q10["bundles"]), 1)
        self.assertTrue(old_q10["bundles"][0]["acceptanceEligible"])
        default_q10 = service.list_evidence_bundles(created_to.task_id)
        self.assertEqual(default_q10["runId"], claim_to.run_id)
        self.assertEqual(len(default_q10["bundles"]), 1)
        other, other_claim = self._running_task(
            service,
            client_task_id="takeover-other",
            idempotency_key="takeover-other-task",
        )
        from services.coordinator.service import NotFound

        with self.assertRaises(NotFound):
            service.list_evidence_bundles(
                created_to.task_id,
                run_id=other_claim.run_id,
            )
        # New run claim reuses the same plan and never mixes old facts.
        new_claim = service.claim_command(
            takeover["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        new_run = store.query_one(
            "SELECT * FROM runs WHERE run_id = ?",
            (new_claim.run_id,),
        )
        self.assertNotEqual(new_claim.run_id, claim_to.run_id)
        self.assertEqual(new_run["plan_ref"], "S1")
        service.submit_receipt(
            takeover["commandId"],
            run_id=new_claim.run_id,
            epoch=new_claim.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        fresh = service.get_task_sop(created_to.task_id)
        self.assertEqual(fresh["sopState"], "ACTIVE")
        self.assertEqual(fresh["currentStage"]["stageId"], "S40")
        self.assertEqual(fresh["currentStage"]["state"], "ACTIVE")
        self.assertFalse(fresh["run"]["historical"])
        self.assertEqual(fresh["run"]["runId"], new_claim.run_id)
        self.assertEqual(
            [ref["id"] for ref in fresh["evidenceRefs"] if ref["kind"] == "RUN"],
            [new_claim.run_id],
        )
        self.assertEqual(
            [ref["id"] for ref in fresh["evidenceRefs"] if ref["kind"] == "APPROVAL"],
            [],
        )
        self.assertEqual(self.states(fresh)["S60"], "NOT_STARTED")
        self.assertEqual(self.states(fresh)["S70"], "NOT_STARTED")
        fresh_default_q10 = service.list_evidence_bundles(created_to.task_id)
        self.assertEqual(fresh_default_q10["runId"], new_claim.run_id)
        self.assertEqual(fresh_default_q10["bundles"], [])
        fresh_old_q10 = service.list_evidence_bundles(
            created_to.task_id,
            run_id=claim_to.run_id,
        )
        self.assertEqual(len(fresh_old_q10["bundles"]), 1)
        self.assertEqual(
            store.query_one(
                "SELECT COUNT(*) AS n FROM plans WHERE task_id = ?",
                (created_to.task_id,),
            )["n"],
            1,
        )

    # ------------------------------------------------------------------
    # Task-131 P1: A1 expiry/revoke/superseded -> current S50 UNVERIFIED
    # ------------------------------------------------------------------
    def test_q9_a1_expired_revoked_and_superseded_current_stage(self):
        store, service, clock = make_service()
        self.addCleanup(store.close)

        # (a) A1 expired in WAITING_DECISION.
        created_exp, run_exp, approval_exp = self._open_a1(
            service,
            key="a1-expired-current",
            expires_at="2026-12-22T09:05:00Z",
        )
        clock.advance(6 * 60)
        service.heartbeat(
            node_id="N3",
            device_version="1",
            capabilities=[],
            current_lease={
                "taskId": created_exp.task_id,
                "runId": run_exp,
                "epoch": 1,
            },
            last_cursor="0",
        )
        expired = service.get_task_sop(created_exp.task_id)
        self.assertEqual(expired["sopState"], "ACTIVE")
        self.assertEqual(expired["currentStage"]["stageId"], "S50")
        self.assertEqual(expired["currentStage"]["state"], "UNVERIFIED")
        self.assertEqual(expired["currentStage"]["attempt"], 1)
        self.assertEqual(expired["blockedReason"]["code"], "APPROVAL_EXPIRED")
        self.assertEqual(self.states(expired)["S50"], "UNVERIFIED")
        self.assertEqual(self.states(expired)["S40"], "PASSED")
        self.assertEqual(self.gates(expired)["E-S50-S40"]["status"], "FAIL")
        self.assertEqual(
            self.gates(expired)["E-S50-S40"]["reasonCode"],
            "APPROVAL_EXPIRED",
        )
        self.assertEqual(self.gates(expired)["E-S50-S00"]["status"], "FAIL")
        self.assertEqual(
            self.gates(expired)["E-S50-S00"]["reasonCode"],
            "APPROVAL_EXPIRED",
        )
        self.assertEqual(self.evidence(expired, "S50")["A1-decision"], "UNVERIFIED")
        self.assertEqual(expired["allowedActions"], [])

        # (b) Device-revoked A1 in WAITING_DECISION.
        created_rev, _run_rev, approval_rev = self._open_a1(
            service,
            key="a1-revoked-current",
            expires_at="2026-12-22T09:30:00Z",
        )
        self._revoke_device(service, the_actor="actor:U7", key="a1-revoked-current")
        revoked = service.get_task_sop(created_rev.task_id)
        self.assertEqual(revoked["sopState"], "ACTIVE")
        self.assertEqual(revoked["currentStage"]["stageId"], "S50")
        self.assertEqual(revoked["currentStage"]["state"], "UNVERIFIED")
        self.assertEqual(revoked["blockedReason"]["code"], "APPROVAL_REVOKED")
        self.assertEqual(self.states(revoked)["S50"], "UNVERIFIED")
        self.assertEqual(self.states(revoked)["S40"], "PASSED")
        self.assertEqual(self.gates(revoked)["E-S50-S40"]["status"], "FAIL")
        self.assertEqual(
            self.gates(revoked)["E-S50-S40"]["reasonCode"],
            "APPROVAL_REVOKED",
        )
        self.assertEqual(
            self.gates(revoked)["E-S50-S00"]["reasonCode"],
            "APPROVAL_REVOKED",
        )
        self.assertEqual(revoked["allowedActions"], [])

        # (c) Superseded A1 while still in WAITING_DECISION (edge state no
        # normal API can produce without changing task phase; mirror DB).
        created_sup, _run_sup, approval_sup = self._open_a1(
            service,
            key="a1-superseded-current",
            expires_at="2026-12-22T09:30:00Z",
        )
        with store.transaction() as conn:
            conn.execute(
                "UPDATE approvals SET state = 'SUPERSEDED', "
                "approval_rev = approval_rev + 1 WHERE approval_id = ?",
                (approval_sup["approvalId"],),
            )
        superseded = service.get_task_sop(created_sup.task_id)
        self.assertEqual(superseded["sopState"], "ACTIVE")
        self.assertEqual(superseded["currentStage"]["stageId"], "S50")
        self.assertEqual(superseded["currentStage"]["state"], "UNVERIFIED")
        self.assertEqual(
            superseded["blockedReason"]["code"],
            "APPROVAL_SUPERSEDED",
        )
        self.assertEqual(
            self.gates(superseded)["E-S50-S40"]["reasonCode"],
            "APPROVAL_SUPERSEDED",
        )
        self.assertEqual(
            self.gates(superseded)["E-S50-S00"]["reasonCode"],
            "APPROVAL_SUPERSEDED",
        )

    # ------------------------------------------------------------------
    # Task-131 P2: multi pending / auto-correction / coherence
    # ------------------------------------------------------------------
    def test_q9_multi_pending_and_auto_correction_conflict_coherence(self):
        store, service, _ = make_service()
        self.addCleanup(store.close)

        # Two pending FINAL approvals on one task -> CONFLICT, no derived PASS.
        created, claim, _bundle = self._eligible_final_pending_task(
            service,
            key="multi-final",
        )
        task = service.get_task(created.task_id)
        expires = "2026-12-22T09:15:00Z"
        service.open_approval(
            run_id=claim.run_id,
            kind="FINAL",
            decision_ref="B-duplicate",
            expected_task_rev=int(task["rev"]),
            bound_facts=final_bound_facts(
                claim.run_id,
                task_id=created.task_id,
                expires_at=expires,
            ),
            choices=["ACCEPT", "RETURN"],
            expires_at=expires,
            idempotency_key="second-pending-final",
        )
        conflict = service.get_task_sop(created.task_id)
        self.assertEqual(conflict["sopState"], "CONFLICT")
        self.assertIsNone(conflict["currentStage"])
        self.assertEqual(conflict["blockedReason"]["code"], "SOP_CONFLICT")
        self.assertIn(
            "multiple pending FINAL",
            conflict["blockedReason"]["message"],
        )
        self.assertEqual(conflict["allowedActions"], [])
        self.assertNotIn(
            "PASSED",
            {stage["state"] for stage in conflict["stages"]},
        )
        self.assertNotIn(
            "WAITING",
            {stage["state"] for stage in conflict["stages"]},
        )
        self.assertEqual(
            self.states(conflict)["S20"],
            "NOT_OBSERVABLE",
        )
        self.assertTrue(
            all(
                gate["status"] in {"CONFLICT", "NOT_APPLICABLE"}
                for gate in conflict["gates"]
            )
        )
        self.assertFalse(
            any(ref["status"] == "PASS" for ref in conflict["evidenceRefs"])
        )
        self.assertTrue(
            any(
                stage["stageId"] == "S60"
                and all(
                    item["status"] != "PASS"
                    for item in stage["exitEvidence"]
                )
                for stage in conflict["stages"]
            )
        )

        # Third A1 CORRECT decision exceeds maxAutoCorrections=2 -> CONFLICT.
        created_loop = create_task(
            service,
            client_task_id="auto-limit-draft",
            idempotency_key="auto-limit-task",
            approval_policy={"makerChecker": True, "requiredApprovals": 1},
        )
        run_id, _held_rev = hold_for_decision(service, created_loop)
        task_id = created_loop.task_id
        for index in range(1, 4):
            task_now = service.get_task(task_id)
            bound = correction_bound_facts(
                run_id,
                task_id=task_id,
                expires_at="2026-12-22T09:30:00Z",
            )
            bound["decisionRef"] = f"D{index}"
            approval = service.open_approval(
                run_id=run_id,
                kind="CORRECTION",
                decision_ref=f"D{index}",
                expected_task_rev=int(task_now["rev"]),
                bound_facts=bound,
                choices=[
                    "CORRECT",
                    "REPLAN",
                    "REQUEST_REVISION",
                    "CANCEL",
                ],
                expires_at="2026-12-22T09:30:00Z",
                idempotency_key=f"auto-limit-open-{index}",
            )
            decision = service.decide_approval(
                approval_id=approval["approvalId"],
                choice="CORRECT",
                expected_task_rev=int(approval["taskRev"]),
                expected_approval_rev=1,
                bound_digest=approval["boundDigest"],
                actor="actor:U8",
                reason=f"correction round {index}",
                idempotency_key=f"auto-limit-decide-{index}",
            )
            if index == 3:
                break
            command_id = decision["commandId"]
            claimed = service.claim_command(
                command_id,
                node_id="N3",
                capability_ref="K1",
                expected_epoch=1,
            )
            service.consume_command(
                command_id,
                run_id=claimed.run_id,
                epoch=1,
                observed_workspace_rev="W0",
                bound_digest=approval["boundDigest"],
                capability_ref="K1",
                idempotency_key=f"auto-limit-consume-{index}",
            )
            service.submit_receipt(
                command_id,
                run_id=claimed.run_id,
                epoch=claimed.epoch,
                receipt_seq="1",
                status="APPLIED",
            )
            running_task = service.get_task(task_id)
            self.assertEqual(running_task["phase"], "RUNNING")
            service.hold_task(
                task_id,
                expected_rev=int(running_task["rev"]),
            )
        limit_conflict = service.get_task_sop(task_id)
        self.assertEqual(limit_conflict["sopState"], "CONFLICT")
        self.assertIsNone(limit_conflict["currentStage"])
        self.assertEqual(
            limit_conflict["blockedReason"]["code"],
            "SOP_CONFLICT",
        )
        self.assertIn(
            "auto-correction limit exceeded",
            limit_conflict["blockedReason"]["message"],
        )
        self.assertEqual(limit_conflict["allowedActions"], [])
        self.assertNotIn(
            "PASSED",
            {stage["state"] for stage in limit_conflict["stages"]},
        )
        self.assertTrue(
            all(
                gate["status"] in {"CONFLICT", "NOT_APPLICABLE"}
                for gate in limit_conflict["gates"]
            )
        )
        self.assertFalse(
            any(
                ref["status"] == "PASS"
                for ref in limit_conflict["evidenceRefs"]
            )
        )

    # ------------------------------------------------------------------
    # Task-131 P2: truth-table edge cases (S20 gates, S60 WAITING)
    # ------------------------------------------------------------------
    def test_q9_s20_gate_and_s60_waiting_truth_table(self):
        store, service, _ = make_service()
        self.addCleanup(store.close)
        created = create_task(service)
        queued = service.get_task_sop(created.task_id)
        self.assertEqual(
            self.gates(queued)["E-S20-S30"]["status"],
            "UNKNOWN",
        )
        self.assertEqual(
            self.gates(queued)["E-S20-S30"]["reasonCode"],
            "ANALYSIS_NOT_OBSERVABLE",
        )
        self.assertEqual(
            self.gates(queued)["E-S10-S20"]["status"],
            "NOT_APPLICABLE",
        )
        self.assertEqual(self.states(queued)["S60"], "NOT_STARTED")

        claim = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        claimed = service.get_task_sop(created.task_id)
        self.assertEqual(
            self.gates(claimed)["E-S10-S20"]["status"],
            "UNKNOWN",
        )
        self.assertEqual(
            self.gates(claimed)["E-S10-S20"]["reasonCode"],
            "BASELINE_ANALYSIS_NOT_OBSERVABLE",
        )
        self.assertEqual(
            self.gates(claimed)["E-S20-S30"]["status"],
            "UNKNOWN",
        )
        self.assertEqual(self.states(claimed)["S60"], "NOT_STARTED")
        self.assertEqual(claimed["currentStage"]["stageId"], "S40")
        self.assertEqual(claimed["currentStage"]["state"], "WAITING")

        service.submit_receipt(
            created.command_id,
            run_id=claim.run_id,
            epoch=claim.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        running = service.get_task_sop(created.task_id)
        self.assertEqual(self.states(running)["S60"], "NOT_STARTED")
        self.assertEqual(running["currentStage"]["stageId"], "S40")
        self.assertEqual(running["currentStage"]["state"], "ACTIVE")

        # No-bundle VERIFYING is a synthetic edge (normal E2 submission
        # creates a bundle); direct phase mirror verifies S60 WAITING.
        with store.transaction() as conn:
            conn.execute(
                "UPDATE tasks SET phase = 'VERIFYING' WHERE task_id = ?",
                (created.task_id,),
            )
        verifying = service.get_task_sop(created.task_id)
        self.assertEqual(verifying["sopState"], "ACTIVE")
        self.assertEqual(self.states(verifying)["S60"], "WAITING")
        self.assertEqual(verifying["currentStage"]["stageId"], "S60")
        self.assertEqual(verifying["currentStage"]["state"], "WAITING")
        self.assertEqual(
            self.gates(verifying)["E-S60-S70"]["status"],
            "WAITING",
        )
        self.assertEqual(
            self.gates(verifying)["E-S60-S70"]["reasonCode"],
            "EVIDENCE_MISSING",
        )
        self.assertEqual(
            self.gates(verifying)["E-S40-S60"]["status"],
            "NOT_APPLICABLE",
        )
        self.assertEqual(self.states(verifying)["S40"], "PASSED")

    # ------------------------------------------------------------------
    # Q10 evidence read, auth, bounds, read-only
    # ------------------------------------------------------------------
    def test_q10_evidence_auth_bounds_and_read_only(self):
        store, service, _ = make_service(enforce_device_scope=True)
        self.addCleanup(store.close)
        service.approver_subjects = parse_approver_subjects(
            "P9:carol@example.com"
        )
        app = CoordinatorApp(
            service,
            actor_resolver=trusted_header_actor_resolver(),
            node_token="node-secret",
        )
        body = p2_request()
        body["clientTaskId"] = "q10-draft"
        body["approvalPolicy"] = {
            "makerChecker": True,
            "requiredApprovals": 1,
        }
        status, created = app.handle(
            "POST",
            "/v1/tasks",
            alice_headers(**{"Idempotency-Key": "q10-task"}),
            json.dumps(body).encode(),
        )
        self.assertEqual(status, 201, created)
        claim = service.claim_command(
            created["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        service.submit_receipt(
            created["commandId"],
            run_id=claim.run_id,
            epoch=claim.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        self._submit_bundle(
            service,
            claim.run_id,
            assertions=[assertion_result("AC01", "FAIL")],
            key="q10-bad",
            bundle_ref="B-bad",
        )
        self._submit_bundle(
            service,
            claim.run_id,
            key="q10-ok",
            bundle_ref="B-ok",
        )
        task_id = created["taskId"]

        before = {
            table: store.query_one(f"SELECT COUNT(*) AS n FROM {table}")["n"]
            for table in (
                "tasks",
                "commands",
                "approvals",
                "approval_decisions",
                "leases",
                "evidence_bundles",
                "outbox",
            )
        }
        status, q9 = app.handle(
            "GET",
            f"/v1/tasks/{task_id}/sop",
            alice_headers(),
            b"",
        )
        self.assertEqual(status, 200, q9)
        status, q10 = app.handle(
            "GET",
            f"/v1/tasks/{task_id}/evidence-bundles",
            alice_headers(),
            b"",
        )
        self.assertEqual(status, 200, q10)
        after = {
            table: store.query_one(f"SELECT COUNT(*) AS n FROM {table}")["n"]
            for table in before
        }
        self.assertEqual(before, after)

        # Q9 excludes instruction/boundFacts/assertion content.
        q9_text = json.dumps(q9)
        self.assertNotIn("user-message:T42:instruction", q9_text)
        self.assertNotIn("boundFacts", q9_text)
        self.assertNotIn("expected", q9_text)

        # Q10 newest first, bounded assertion fields, no raw manifest.
        self.assertEqual(q10["taskId"], task_id)
        self.assertEqual(q10["runId"], claim.run_id)
        self.assertFalse(q10["contentTruncated"])
        self.assertEqual(len(q10["bundles"]), 2)
        self.assertTrue(q10["bundles"][0]["acceptanceEligible"])
        self.assertFalse(q10["bundles"][1]["acceptanceEligible"])
        for projected_bundle in q10["bundles"]:
            self.assertFalse(projected_bundle["projectionTruncated"])
            self.assertFalse(projected_bundle["assertionsTruncated"])
            self.assertFalse(projected_bundle["unresolvedEffectsTruncated"])
            self.assertFalse(projected_bundle["missingAssertionsTruncated"])
        bundle = q10["bundles"][0]
        self.assertEqual(bundle["planRef"], "S1")
        self.assertEqual(bundle["artifactRef"], "artifact:W1")
        for assertion in bundle["assertions"]:
            self.assertEqual(
                set(assertion),
                {
                    "assertionId",
                    "status",
                    "expected",
                    "actual",
                    "source",
                    "evidenceRef",
                    "verifierVersion",
                    "contentRef",
                    "contentDigest",
                    "contentSizeBytes",
                    "contentKind",
                    "contentMediaType",
                    "truncatedFields",
                },
            )
            for key in (
                "assertionId",
                "expected",
                "actual",
                "source",
                "evidenceRef",
                "verifierVersion",
            ):
                self.assertLessEqual(len(assertion[key]), 500)
        self.assertNotIn("manifest", json.dumps(q10))
        self.assertNotIn("workspacePreview", json.dumps(q10))
        status, limited = app.handle(
            "GET",
            f"/v1/tasks/{task_id}/evidence-bundles?limit=1",
            alice_headers(),
            b"",
        )
        self.assertEqual(status, 200, limited)
        self.assertTrue(limited["truncated"])
        self.assertFalse(limited["contentTruncated"])
        self.assertEqual(len(limited["bundles"]), 1)
        self.assertTrue(limited["bundles"][0]["acceptanceEligible"])

        # Auth: creator, authorized approver, node-marked allowed; foreign
        # actors/node denied; unauthenticated 401.
        for headers in (
            carol_headers(),
            {"X-Node-Id": "N3", "X-Node-Token": "node-secret"},
        ):
            with self.subTest(headers=headers):
                status, body_q9 = app.handle(
                    "GET",
                    f"/v1/tasks/{task_id}/sop",
                    headers,
                    b"",
                )
                self.assertEqual(status, 200, body_q9)
                status, body_q10 = app.handle(
                    "GET",
                    f"/v1/tasks/{task_id}/evidence-bundles",
                    headers,
                    b"",
                )
                self.assertEqual(status, 200, body_q10)
        for headers, expected in (
            (
                {
                    "X-Authenticated-Subject": "bob@example.com",
                    "X-Authenticated-Projects": "P10",
                },
                403,
            ),
            ({}, 401),
        ):
            for suffix in ("/sop", "/evidence-bundles"):
                with self.subTest(headers=headers, suffix=suffix):
                    status, body = app.handle(
                        "GET",
                        f"/v1/tasks/{task_id}{suffix}",
                        headers,
                        b"",
                    )
                    self.assertEqual(status, expected, body)
        for path in (
            f"/v1/tasks/{task_id}/sop?limit=1",
            f"/v1/tasks/{task_id}/sop?foo=1",
            f"/v1/tasks/{task_id}/sop?runId=",
            f"/v1/tasks/{task_id}/evidence-bundles?limit=0",
            f"/v1/tasks/{task_id}/evidence-bundles?limit=21",
            f"/v1/tasks/{task_id}/evidence-bundles?limit=",
            f"/v1/tasks/{task_id}/evidence-bundles?runId=bad%2Fid",
        ):
            with self.subTest(path=path):
                status, body = app.handle(
                    "GET",
                    path,
                    alice_headers(),
                    b"",
                )
                self.assertEqual(status, 400, body)
        status, missing_run = app.handle(
            "GET",
            f"/v1/tasks/{task_id}/evidence-bundles?runId=run-999",
            alice_headers(),
            b"",
        )
        self.assertEqual(status, 404)
        self.assertEqual(missing_run["code"], "NOT_FOUND")
        status, _ = app.handle(
            "POST",
            f"/v1/tasks/{task_id}/evidence-bundles",
            alice_headers(),
            b"{}",
        )
        self.assertEqual(status, 405)
        status, _ = app.handle(
            "POST",
            f"/v1/tasks/{task_id}/sop",
            alice_headers(),
            b"{}",
        )
        self.assertEqual(status, 405)
        # Q9/Q10 ignore body-free GET only; invalid path segments/traversal.
        for path in (
            f"/v1/tasks/{task_id}/sop/extra",
            f"/v1/tasks/{task_id}/evidence-bundles/",
        ):
            status, _ = app.handle("GET", path, alice_headers(), b"")
            self.assertEqual(status, 404)
        status, _ = app.handle(
            "GET",
            "/v1/tasks/bad%2Ftask/sop",
            alice_headers(),
            b"",
        )
        self.assertEqual(status, 400)

    # ------------------------------------------------------------------
    # Task-131 P2: Q10 truncation markers + real >500/>100 + newlines
    # ------------------------------------------------------------------
    def test_q10_truncation_markers_real_bounds_and_newlines(self):
        store, service, _ = make_service()
        self.addCleanup(store.close)
        # 101 assertions; required AC01..AC09 plus EX001..EX092.
        assertions = [
            assertion_result(f"AC{index:02d}", "PASS")
            for index in range(1, 10)
        ] + [
            assertion_result(f"EX{index:03d}", "PASS")
            for index in range(1, 93)
        ]
        self.assertEqual(len(assertions), 101)
        long_expected = "line-1\r\nline-2\t" + ("E" * 700)
        long_actual = "ok\n" + ("A" * 700)
        long_evidence_ref = "ev\n" + ("R" * 700)
        long_verifier = "verifier@1.0.0\n" + ("V" * 520)
        assertions[0]["expected"] = long_expected
        assertions[0]["actual"] = long_actual
        assertions[0]["evidenceRef"] = long_evidence_ref
        assertions[0]["verifierVersion"] = long_verifier
        created, claim = self._running_task(
            service,
            client_task_id="q10-long-draft",
            idempotency_key="q10-long-task",
        )
        bundle = service.submit_bundle(
            claim.run_id,
            workspace_rev="W1",
            goal_version="1",
            plan_ref="S1",
            bundle_ref="B-long",
            assertion_results=assertions,
            artifact_ref="artifact:W1",
            idempotency_key="q10-long-bundle",
        )
        self.assertTrue(bundle["acceptanceEligible"])
        page = service.list_evidence_bundles(created.task_id)
        self.assertFalse(page["truncated"])
        self.assertTrue(page["contentTruncated"])
        projected = page["bundles"][0]
        self.assertTrue(projected["projectionTruncated"])
        self.assertTrue(projected["assertionsTruncated"])
        self.assertFalse(projected["unresolvedEffectsTruncated"])
        self.assertFalse(projected["missingAssertionsTruncated"])
        self.assertEqual(len(projected["assertions"]), 100)
        first = projected["assertions"][0]
        self.assertEqual(
            first["truncatedFields"],
            ["expected", "actual", "evidenceRef", "verifierVersion"],
        )
        self.assertEqual(len(first["expected"]), 500)
        self.assertEqual(len(first["actual"]), 500)
        self.assertEqual(len(first["evidenceRef"]), 500)
        self.assertEqual(len(first["verifierVersion"]), 500)
        self.assertTrue(first["expected"].startswith("line-1\nline-2\tEEE"))
        self.assertIn("\n", first["expected"])
        self.assertIn("\t", first["expected"])
        self.assertNotIn("\r", first["expected"])
        self.assertTrue(first["actual"].startswith("ok\nAAA"))
        self.assertTrue(first["evidenceRef"].startswith("ev\nRRR"))
        self.assertTrue(
            first["verifierVersion"].startswith("verifier@1.0.0\nVVV")
        )
        self.assertEqual(projected["assertions"][1]["truncatedFields"], [])

        # >100 unresolved effects: list bounded at 100 + explicit marker.
        created_many, claim_many = self._running_task(
            service,
            client_task_id="q10-many-draft",
            idempotency_key="q10-many-task",
        )
        events = [
            run_event(
                f"UNRES-{index:03d}",
                str(index),
                run_id=claim_many.run_id,
                task_id=created_many.task_id,
                stream_id="node-N3-R1",
                call_id=f"C{index:03d}",
                effect="UNKNOWN",
            )
            for index in range(1, 102)
        ]
        service.ingest_events(
            claim_many.run_id,
            epoch="1",
            stream_id="node-N3-R1",
            events=events,
            idempotency_key="q10-many-events",
        )
        bundle_many = self._submit_bundle(
            service,
            claim_many.run_id,
            key="q10-many-bundle",
            bundle_ref="B-many",
        )
        self.assertFalse(bundle_many["acceptanceEligible"])
        page_many = service.list_evidence_bundles(created_many.task_id)
        self.assertFalse(page_many["truncated"])
        self.assertTrue(page_many["contentTruncated"])
        projected_many = page_many["bundles"][0]
        self.assertTrue(projected_many["projectionTruncated"])
        self.assertTrue(projected_many["unresolvedEffectsTruncated"])
        self.assertFalse(projected_many["assertionsTruncated"])
        self.assertFalse(projected_many["missingAssertionsTruncated"])
        self.assertEqual(len(projected_many["unresolvedEffects"]), 100)
        self.assertTrue(
            all(
                assertion["truncatedFields"] == []
                for assertion in projected_many["assertions"]
            )
        )

    # ------------------------------------------------------------------
    # TaskSummary additive fields
    # ------------------------------------------------------------------
    def test_task_summary_additive_instruction_preview_and_pending_count(self):
        store, service, clock = make_service()
        self.addCleanup(store.close)
        goal = copy.deepcopy(p2_request()["goal"])
        goal["instructionRef"] = (
            "  First   line\twith\x07 control  \nSecond line MUST NOT LEAK"
        )
        created = create_task(
            service,
            client_task_id="summary-draft",
            idempotency_key="summary-task",
            goal=goal,
        )
        page = service.list_tasks()
        item = next(
            row
            for row in page["items"]
            if row["taskId"] == created.task_id
        )
        self.assertEqual(
            item["instructionPreview"],
            "First line with control",
        )
        self.assertEqual(item["pendingApprovalCount"], 0)
        self.assertNotIn("Second line", json.dumps(page))

        # Long first line is bounded to 200 chars.
        goal_long = copy.deepcopy(p2_request()["goal"])
        goal_long["instructionRef"] = "x" * 260 + "\nsecond"
        created_long = create_task(
            service,
            client_task_id="summary-long",
            idempotency_key="summary-long-task",
            goal=goal_long,
        )
        page_long = service.list_tasks()
        long_item = next(
            row
            for row in page_long["items"]
            if row["taskId"] == created_long.task_id
        )
        self.assertEqual(len(long_item["instructionPreview"]), 200)
        self.assertEqual(long_item["instructionPreview"], "x" * 200)
        self.assertEqual(long_item["pendingApprovalCount"], 0)

        # Pending count tracks effective PENDING approval rows (partial count
        # is 1, not requiredApprovals) and drops when expired.
        created_a1, run_a1, approval = self._open_a1(
            service,
            required=2,
            key="summary-a1",
            expires_at="2026-12-22T09:10:00Z",
        )
        page_pending = service.list_tasks()
        pending_item = next(
            row
            for row in page_pending["items"]
            if row["taskId"] == created_a1.task_id
        )
        self.assertEqual(pending_item["pendingApprovalCount"], 1)
        self.assertEqual(
            pending_item["instructionPreview"],
            "user-message:T42:instruction",
        )
        clock.advance(11 * 60)
        page_expired = service.list_tasks()
        expired_item = next(
            row
            for row in page_expired["items"]
            if row["taskId"] == created_a1.task_id
        )
        self.assertEqual(expired_item["pendingApprovalCount"], 0)

    # ------------------------------------------------------------------
    # Old DB 001-018 upgrade / no-019 safety
    # ------------------------------------------------------------------
    def test_old_database_001_018_upgrade_and_legacy_projection(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "old.sqlite3"
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE schema_migrations ("
                "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            for index in range(1, 19):
                migration = next(MIGRATIONS.glob(f"{index:03d}_*.sql"))
                conn.executescript(migration.read_text())
                conn.execute(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (?, ?)",
                    (index, "2026-12-01T00:00:00Z"),
                )
            conn.commit()
            conn.close()

            clock = FakeClock()
            store = SqliteStore(db_path, initialize=False)
            service = TaskService(
                store,
                clock=clock,
                ids=SequenceIdGenerator(),
            )
            self.assertEqual(service.list_sops()["sops"], [])
            created = create_task(service)
            claim = service.claim_command(
                created.command_id,
                node_id="N3",
                capability_ref="K1",
            )
            self.assertIsNone(
                store.query_one(
                    "SELECT plan_ref FROM runs WHERE run_id = ?",
                    (claim.run_id,),
                )["plan_ref"]
            )
            legacy = service.get_task_sop(created.task_id)
            self.assertEqual(legacy["sopState"], "LEGACY_UNAVAILABLE")
            self.assertEqual(legacy["degraded"]["code"], "LEGACY_UNAVAILABLE")
            self.assertIsNone(legacy["currentStage"])
            self.assertEqual(legacy["stages"], [])
            self.assertEqual(legacy["gates"], [])
            self.assertEqual(
                service.list_evidence_bundles(created.task_id)["bundles"],
                [],
            )
            legacy_page = service.list_tasks()
            legacy_item = next(
                row
                for row in legacy_page["items"]
                if row["taskId"] == created.task_id
            )
            self.assertEqual(
                legacy_item["instructionPreview"],
                "user-message:T42:instruction",
            )
            self.assertEqual(legacy_item["pendingApprovalCount"], 0)
            store.close()

            # Reopen/upgrade to 019: built-in SOP seeds; old task stays legacy.
            upgraded = SqliteStore(db_path)
            upgraded_service = TaskService(
                upgraded,
                clock=clock,
                ids=SequenceIdGenerator(),
            )
            self.assertEqual(
                [item["sopRef"] for item in upgraded_service.list_sops()["sops"]],
                ["timeline-change@1"],
            )
            legacy_after = upgraded_service.get_task_sop(created.task_id)
            self.assertEqual(legacy_after["sopState"], "LEGACY_UNAVAILABLE")
            upgraded.close()
            # Re-open again: seed is idempotent (no duplicate/conflict).
            reopened = SqliteStore(db_path)
            reopened_service = TaskService(
                reopened,
                clock=clock,
                ids=SequenceIdGenerator(),
            )
            self.assertEqual(len(reopened_service.list_sops()["sops"]), 1)
            self.assertEqual(
                reopened.query_one(
                    "SELECT COUNT(*) AS n FROM sop_versions"
                )["n"],
                1,
            )
            reopened.close()

    def test_seed_workflow_digest_conflict_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "seed-conflict.sqlite3"
            store = SqliteStore(db_path)
            service = TaskService(
                store,
                clock=FakeClock(),
                ids=SequenceIdGenerator(),
            )
            self.assertEqual(len(service.list_sops()["sops"]), 1)
            with store.transaction() as conn:
                conn.execute(
                    "UPDATE sop_versions SET workflow_digest = 'sha256:bad' "
                    "WHERE sop_id = 'timeline-change' AND version = '1'"
                )
            store.close()
            reopened = SqliteStore(db_path, initialize=False)
            try:
                with self.assertRaises((RuntimeError, ValueError)):
                    TaskService(
                        reopened,
                        clock=FakeClock(),
                        ids=SequenceIdGenerator(),
                    )
            finally:
                reopened.close()


if __name__ == "__main__":
    unittest.main()
