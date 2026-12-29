"""Commercialization Round 5: quorum approvals and decision records."""

from __future__ import annotations

import copy
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from services.coordinator.api import CoordinatorApp
from services.coordinator.audit_export import export_audit_bundle
from services.coordinator.identity import trusted_header_actor_resolver
from services.coordinator.service import (
    Principal,
    SequenceIdGenerator,
    TaskService,
    parse_approver_subjects,
)
from services.coordinator.store import SqliteStore
from services.coordinator.tests.helpers import (
    FakeClock,
    correction_bound_facts,
    final_bound_facts,
    make_service,
    p2_request,
)

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


def headers(
    subject: str,
    *,
    projects: str | None = "P9",
    roles: str | None = None,
) -> dict[str, str]:
    result = {"X-Authenticated-Subject": subject}
    if projects is not None:
        result["X-Authenticated-Projects"] = projects
    if roles is not None:
        result["X-Authenticated-Roles"] = roles
    return result


class QuorumPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store, self.service, self.clock = make_service(
            enforce_device_scope=True
        )
        self.addCleanup(self.store.close)
        self.app = CoordinatorApp(
            self.service,
            actor_resolver=trusted_header_actor_resolver(),
        )
        self.counter = 0
        self.creator = headers("alice@example.com", projects="P9")

    def next_key(self, prefix: str) -> str:
        self.counter += 1
        return f"{prefix}-{self.counter}"

    def q1(self, task_id: str):
        status, task = self.app.handle(
            "GET",
            f"/v1/tasks/{task_id}",
            self.creator,
            b"",
        )
        self.assertEqual(status, 200, task)
        return task

    def create(
        self,
        *,
        approval_policy: object = None,
        scenario_pack_id: str | None = None,
        scenario_pack_version: str | None = None,
        key: str | None = None,
    ):
        body = copy.deepcopy(p2_request())
        body["clientTaskId"] = self.next_key("quorum-client")
        if approval_policy is not None:
            body["approvalPolicy"] = approval_policy
        if scenario_pack_id is not None:
            body["scenarioPackId"] = scenario_pack_id
        if scenario_pack_version is not None:
            body["scenarioPackVersion"] = scenario_pack_version
        return self.app.handle(
            "POST",
            "/v1/tasks",
            {**self.creator, "Idempotency-Key": key or self.next_key("create")},
            json.dumps(body).encode(),
        )

    def test_custom_quorum_policy_validation_and_q1_list(self):
        status, created = self.create(
            approval_policy={"makerChecker": True, "requiredApprovals": 3}
        )
        self.assertEqual(status, 201, created)
        task = self.q1(created["taskId"])
        self.assertEqual(
            task["approvalPolicy"],
            {
                "correction": "required",
                "final": "required",
                "makerChecker": True,
                "requiredApprovals": 3,
            },
        )
        status, listing = self.app.handle(
            "GET",
            "/v1/tasks",
            self.creator,
            b"",
        )
        self.assertEqual(status, 200, listing)
        self.assertEqual(listing["items"][0]["requiredApprovals"], 3)
        self.assertTrue(listing["items"][0]["makerCheckerRequired"])
        created_event = self.store.query_one(
            "SELECT payload_json FROM outbox WHERE event_type='TaskCreated' "
            "AND task_id = ?",
            (created["taskId"],),
        )
        payload = json.loads(created_event["payload_json"])
        self.assertEqual(payload["requiredApprovals"], 3)
        self.assertEqual(payload["approvalPolicy"]["requiredApprovals"], 3)

        # N=1 / default and explicit N=1 are accepted.
        for index, policy in enumerate(
            (
                None,
                {"makerChecker": False},
                {"makerChecker": True},
                {"makerChecker": True, "requiredApprovals": 1},
                {"makerChecker": False, "requiredApprovals": 1},
                {"makerChecker": True, "requiredApprovals": 5},
            )
        ):
            with self.subTest(policy=policy):
                status, result = self.create(
                    approval_policy=policy,
                    key=f"policy-ok-{index}",
                )
                self.assertEqual(status, 201, result)
                task = self.q1(result["taskId"])
                expected_n = (
                    policy.get("requiredApprovals", 1)
                    if isinstance(policy, dict)
                    else 1
                )
                self.assertEqual(
                    task["approvalPolicy"]["requiredApprovals"],
                    expected_n,
                )
                self.assertEqual(
                    task["approvalPolicy"]["makerChecker"],
                    bool(policy and policy.get("makerChecker")),
                )

        for index, bad in enumerate(
            (
                {"requiredApprovals": 2},
                {"makerChecker": False, "requiredApprovals": 2},
                {"makerChecker": True, "requiredApprovals": True},
                {"makerChecker": True, "requiredApprovals": 0},
                {"makerChecker": True, "requiredApprovals": 6},
                {"makerChecker": True, "requiredApprovals": "2"},
                {"makerChecker": True, "requiredApprovals": 2, "extra": 1},
                "maker",
            )
        ):
            with self.subTest(bad=bad):
                status, error = self.create(
                    approval_policy=bad,
                    key=f"policy-bad-{index}",
                )
                self.assertEqual(status, 400, error)
                self.assertEqual(error["code"], "INVALID_REQUEST")

        # Changing quorum under the same idempotency key -> KEY_REUSED.
        status, _ = self.create(
            approval_policy={"makerChecker": True, "requiredApprovals": 2},
            key="quorum-reuse",
        )
        self.assertEqual(status, 201)
        status, error = self.create(
            approval_policy={"makerChecker": True, "requiredApprovals": 3},
            key="quorum-reuse",
        )
        self.assertEqual(status, 409, error)
        self.assertEqual(error["code"], "KEY_REUSED")

    def test_scenario_pack_quorum_and_policy_conflicts(self):
        status, packs = self.app.handle(
            "GET",
            "/v1/scenario-packs",
            self.creator,
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [pack["id"] for pack in packs["packs"]],
            [
                "controlled-fix",
                "dual-approval",
                "frontend-change",
                "read-only-query",
            ],
        )
        by_id = {pack["id"]: pack for pack in packs["packs"]}
        self.assertEqual(
            by_id["dual-approval"]["approvalPolicy"],
            {
                "correction": "required",
                "final": "required",
                "makerChecker": True,
                "requiredApprovals": 2,
            },
        )
        self.assertEqual(
            by_id["controlled-fix"]["approvalPolicy"]["requiredApprovals"],
            1,
        )
        self.assertEqual(
            by_id["frontend-change"]["approvalPolicy"]["requiredApprovals"],
            1,
        )
        # Pack policy authoritative; omitted override accepted.
        status, created = self.create(scenario_pack_id="dual-approval")
        self.assertEqual(status, 201, created)
        task = self.q1(created["taskId"])
        self.assertEqual(task["approvalPolicy"]["requiredApprovals"], 2)
        self.assertTrue(task["approvalPolicy"]["makerChecker"])
        self.assertEqual(task["scenarioPack"]["id"], "dual-approval")
        self.assertEqual(task["scenarioPack"]["version"], "1.0.0")
        # Matching explicit override accepted.
        status, matched = self.create(
            scenario_pack_id="dual-approval",
            approval_policy={"makerChecker": True, "requiredApprovals": 2},
        )
        self.assertEqual(status, 201, matched)
        # Mismatch on makerChecker or requiredApprovals -> 409.
        for index, policy in enumerate(
            (
                {"makerChecker": False},
                {"makerChecker": True},
                {"makerChecker": True, "requiredApprovals": 1},
                {"makerChecker": True, "requiredApprovals": 3},
            )
        ):
            with self.subTest(policy=policy):
                status, error = self.create(
                    scenario_pack_id="dual-approval",
                    approval_policy=policy,
                    key=f"conflict-{index}",
                )
                self.assertEqual(status, 409, error)
                self.assertEqual(error["code"], "APPROVAL_POLICY_CONFLICT")
        # Pack with non-maker cannot validate requiredApprovals > 1.
        from services.coordinator.scenario_packs import (
            ScenarioPackError,
            validate_scenario_pack,
        )

        pack = json.loads(
            (MIGRATIONS.parent / "scenario_packs/frontend-change.json").read_text()
        )
        pack["approvalPolicy"]["requiredApprovals"] = 2
        with self.assertRaises(ScenarioPackError):
            validate_scenario_pack(pack)

    def test_migration_017_old_db_defaults_and_new_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "old.sqlite"
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, "
                "applied_at TEXT NOT NULL)"
            )
            for index in range(1, 17):
                migration = next(MIGRATIONS.glob(f"{index:03d}_*.sql"))
                conn.executescript(migration.read_text())
                conn.execute(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (?, ?)",
                    (index, "2026-01-01T00:00:00Z"),
                )
            conn.execute(
                """
                INSERT INTO tasks(
                    task_id, project_id, creator, client_task_id, goal_version,
                    phase, rev, current_run_id, created_at, updated_at
                ) VALUES ('old-task', 'P9', 'alice@example.com', 'old-client',
                          '1', 'QUEUED', 1, NULL, '2026-01-01T00:00:00Z',
                          '2026-01-01T00:00:00Z')
                """
            )
            conn.execute(
                """
                INSERT INTO approvals(
                    approval_id, task_id, run_id, kind, decision_ref, task_rev,
                    approval_rev, state, bound_digest, bound_facts_json,
                    choices_json, expires_at, actor, choice, created_at,
                    updated_at
                ) VALUES ('old-approval', 'old-task', 'run-old', 'CORRECTION',
                          'D1', 1, 1, 'PENDING', 'digest', '{}', '["CORRECT"]',
                          '2026-01-01T00:15:00Z', NULL, NULL,
                          '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
                """
            )
            conn.commit()
            conn.close()
            upgraded = SqliteStore(str(db_path))
            self.addCleanup(upgraded.close)
            columns = {
                row["name"]
                for row in upgraded.query_all("PRAGMA table_info(tasks)")
            }
            self.assertIn("required_approvals", columns)
            approval_columns = {
                row["name"]
                for row in upgraded.query_all("PRAGMA table_info(approvals)")
            }
            self.assertIn("required_approvals", approval_columns)
            self.assertEqual(
                upgraded.query_one(
                    "SELECT required_approvals FROM tasks WHERE task_id='old-task'"
                )["required_approvals"],
                1,
            )
            service = TaskService(
                upgraded,
                clock=FakeClock(),
                ids=SequenceIdGenerator(),
            )
            view = service.get_approval("old-approval")
            self.assertEqual(view["requiredApprovals"], 1)
            self.assertEqual(view["decisionCount"], 0)
            self.assertEqual(view["approvalsRemaining"], 1)
            self.assertEqual(view["decisions"], [])
            self.assertEqual(
                upgraded.query_one(
                    "SELECT version FROM schema_migrations WHERE version = 17"
                )["version"],
                17,
            )
            # Old DECIDED approval without decision rows synthesizes one view.
            with upgraded.transaction() as conn:
                conn.execute(
                    "UPDATE approvals SET state='DECIDED', actor='alice@example.com', "
                    "choice='CORRECT', approval_rev=2, "
                    "updated_at='2026-01-01T00:00:05Z' WHERE approval_id='old-approval'"
                )
            view = service.get_approval("old-approval")
            self.assertEqual(view["decisionCount"], 1)
            self.assertEqual(view["approvalsRemaining"], 0)
            self.assertEqual(view["actor"], "alice@example.com")
            self.assertEqual(
                view["decisions"],
                [
                    {
                        "decisionId": "old-approval:decision:1",
                        "actor": "alice@example.com",
                        "choice": "CORRECT",
                        # Stage 7B contract change: decision views expose a
                        # normalized reason; legacy synthesized decisions have
                        # no recorded reason.
                        "reason": None,
                        # Stage 15A: annotations always present (legacy -> []).
                        "annotations": [],
                        "decidedAt": "2026-01-01T00:00:05Z",
                    }
                ],
            )
            self.assertIsNone(view["decisionReason"])


class QuorumFlowBase(unittest.TestCase):
    def setUp(self) -> None:
        self.store, self.service, self.clock = make_service(
            enforce_device_scope=True
        )
        self.addCleanup(self.store.close)
        self.app = CoordinatorApp(
            self.service,
            actor_resolver=trusted_header_actor_resolver(),
        )
        self.counter = 0
        self.creator = headers("alice@example.com", projects="P9")
        self.carol = headers(
            "carol@example.com",
            projects="P9",
            roles="P9:approver",
        )
        self.erin = headers(
            "erin@example.com",
            projects="P9",
            roles="approver",
        )
        self.frank = headers(
            "frank@example.com",
            projects="P9",
            roles="viewer",
        )
        self.dave = headers(
            "dave@example.com",
            projects="P10",
            roles="approver",
        )
        self.service.approver_subjects = parse_approver_subjects(
            "P9:carol@example.com,P9:erin@example.com"
        )
        self._last_claim = None

    def next_key(self, prefix: str) -> str:
        self.counter += 1
        return f"{prefix}-{self.counter}"

    def task(self, task_id: str):
        status, body = self.app.handle(
            "GET",
            f"/v1/tasks/{task_id}",
            self.creator,
            b"",
        )
        self.assertEqual(status, 200, body)
        return body

    def create_task(
        self,
        *,
        policy: dict | None = None,
        scenario_pack_id: str | None = None,
    ):
        body = copy.deepcopy(p2_request())
        body["clientTaskId"] = self.next_key("quorum-client")
        if policy is not None:
            body["approvalPolicy"] = policy
        if scenario_pack_id is not None:
            body["scenarioPackId"] = scenario_pack_id
        status, created = self.app.handle(
            "POST",
            "/v1/tasks",
            {**self.creator, "Idempotency-Key": self.next_key("create")},
            json.dumps(body).encode(),
        )
        self.assertEqual(status, 201, created)
        return created

    def _claim_and_open(
        self,
        *,
        kind: str = "CORRECTION",
        required: int = 2,
        scenario_pack_id: str | None = None,
    ):
        policy = None
        if scenario_pack_id is None:
            policy = {"makerChecker": True, "requiredApprovals": required}
        created = self.create_task(
            policy=policy,
            scenario_pack_id=scenario_pack_id,
        )
        task_id = created["taskId"]
        status, claim = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/claim",
            {"Idempotency-Key": self.next_key("claim")},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200, claim)
        status, receipt = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/receipts",
            {"Idempotency-Key": self.next_key("receipt")},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": claim["epoch"],
                    "receiptSeq": "1",
                    "status": "APPLIED",
                }
            ).encode(),
        )
        self.assertEqual(status, 200, receipt)
        status, held = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/hold",
            {**self.creator, "Idempotency-Key": self.next_key("hold")},
            json.dumps(
                {
                    "expectedTaskRev": "3",
                    "reason": "hold for quorum approval",
                }
            ).encode(),
        )
        self.assertEqual(status, 200, held)
        expires_at = "2026-12-22T09:15:00Z"
        if kind == "FINAL":
            with self.store.transaction() as conn:
                conn.execute(
                    "UPDATE tasks SET phase = 'AWAITING_ACCEPTANCE', rev = 9 "
                    "WHERE task_id = ?",
                    (task_id,),
                )
            expected_rev = 9
            bound = final_bound_facts(
                claim["runId"],
                task_id=task_id,
                expires_at=expires_at,
            )
            choices = ["ACCEPT", "RETURN"]
            decision_ref = "B1"
        else:
            expected_rev = 4
            bound = correction_bound_facts(
                claim["runId"],
                task_id=task_id,
                expires_at=expires_at,
            )
            choices = ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]
            decision_ref = "D1"
        approval = self.service.open_approval(
            run_id=claim["runId"],
            kind=kind,
            decision_ref=decision_ref,
            expected_task_rev=expected_rev,
            bound_facts=bound,
            choices=choices,
            expires_at=expires_at,
            idempotency_key=self.next_key("open-approval"),
        )
        self._last_claim = claim
        return created, approval

    def decide(
        self,
        approval: dict,
        actor_headers: dict[str, str],
        *,
        choice: str,
        expected_task_rev: str,
        expected_approval_rev: str,
        key: str | None = None,
        reason: str = "QUORUM_REASON_MARKER",
    ):
        return self.app.handle(
            "POST",
            f"/v1/approvals/{approval['approvalId']}/decisions",
            {
                **actor_headers,
                "Idempotency-Key": key or self.next_key("decision"),
            },
            json.dumps(
                {
                    "choice": choice,
                    "expectedTaskRev": expected_task_rev,
                    "expectedApprovalRev": expected_approval_rev,
                    "boundDigest": approval["boundDigest"],
                    "reason": reason,
                }
            ).encode(),
        )

    def overview(self, actor_headers: dict[str, str]):
        return self.app.handle(
            "GET",
            "/v1/projects/P9/overview",
            actor_headers,
            b"",
        )


class QuorumDecisionTests(QuorumFlowBase):
    def test_p3_goal_revision_preserves_quorum_policy(self):
        created = self.create_task(
            policy={"makerChecker": True, "requiredApprovals": 3}
        )
        task_id = created["taskId"]
        status, claim = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/claim",
            {"Idempotency-Key": self.next_key("claim")},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        status, _ = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/receipts",
            {"Idempotency-Key": self.next_key("receipt")},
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
        status, held = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/hold",
            {**self.creator, "Idempotency-Key": self.next_key("hold")},
            json.dumps({"expectedTaskRev": "3", "reason": "hold"}).encode(),
        )
        self.assertEqual(status, 200)
        goal = copy.deepcopy(p2_request()["goal"])
        status, revised = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/goals",
            {**self.creator, "Idempotency-Key": self.next_key("p3")},
            json.dumps(
                {
                    "expectedTaskRev": "4",
                    "parentGoalVersion": "1",
                    "goal": goal,
                    "reason": "keep quorum policy",
                }
            ).encode(),
        )
        self.assertEqual(status, 202, revised)
        task = self.task(task_id)
        self.assertEqual(task["approvalPolicy"]["requiredApprovals"], 3)
        self.assertEqual(task["approvalPolicy"]["makerChecker"], True)
        status, listing = self.app.handle(
            "GET",
            "/v1/tasks",
            self.creator,
            b"",
        )
        self.assertEqual(status, 200)
        item = next(
            entry for entry in listing["items"] if entry["taskId"] == task_id
        )
        self.assertEqual(item["requiredApprovals"], 3)
        self.assertTrue(item["makerCheckerRequired"])

    def test_n2_partial_final_correct_and_duplicate_actor(self):
        created, approval = self._claim_and_open(required=2)
        task_id = created["taskId"]
        # Creator self-approval forbidden.
        status, error = self.decide(
            approval,
            self.creator,
            choice="CORRECT",
            expected_task_rev="5",
            expected_approval_rev="1",
        )
        self.assertEqual(status, 403)
        self.assertEqual(error["code"], "SELF_APPROVAL_FORBIDDEN")
        # Non-approver non-creator denied.
        status, error = self.decide(
            approval,
            self.frank,
            choice="CORRECT",
            expected_task_rev="5",
            expected_approval_rev="1",
        )
        self.assertEqual(status, 403)
        self.assertEqual(error["code"], "APPROVER_NOT_AUTHORIZED")
        # Other-project approver denied.
        status, error = self.decide(
            approval,
            self.dave,
            choice="CORRECT",
            expected_task_rev="5",
            expected_approval_rev="1",
        )
        self.assertEqual(status, 403)
        self.assertEqual(error["code"], "APPROVER_NOT_AUTHORIZED")

        status, first = self.decide(
            approval,
            self.carol,
            choice="CORRECT",
            expected_task_rev="5",
            expected_approval_rev="1",
            key="quorum-carol-partial",
        )
        self.assertEqual(status, 200, first)
        self.assertEqual(first["approvalState"], "PENDING")
        self.assertEqual(first["taskRev"], "5")
        self.assertEqual(first["taskPhase"], "WAITING_DECISION")
        self.assertEqual(first["approvalRev"], "2")
        self.assertEqual(first["requiredApprovals"], 2)
        self.assertEqual(first["decisionCount"], 1)
        self.assertEqual(first["approvalsRemaining"], 1)
        self.assertEqual(first["choice"], "CORRECT")
        self.assertNotIn("commandId", first)
        self.assertEqual(first["decisionId"], f"{approval['approvalId']}:decision:1")
        self.assertEqual(self.task(task_id)["rev"], "5")
        self.assertEqual(self.task(task_id)["phase"], "WAITING_DECISION")
        self.assertEqual(
            self.store.query_one(
                "SELECT COUNT(*) AS n FROM commands WHERE task_id = ?",
                (task_id,),
            )["n"],
            1,
        )
        view = self.service.get_approval(approval["approvalId"])
        self.assertEqual(view["state"], "PENDING")
        self.assertIsNone(view["actor"])
        self.assertIsNone(view["decidedBy"])
        self.assertIsNone(view["choice"])
        self.assertTrue(view["executable"])
        self.assertEqual(view["approvalRev"], "2")
        self.assertEqual(view["requiredApprovals"], 2)
        self.assertEqual(view["decisionCount"], 1)
        self.assertEqual(view["approvalsRemaining"], 1)
        self.assertEqual(
            view["decisions"],
            [
                {
                    "decisionId": f"{approval['approvalId']}:decision:1",
                    "actor": "carol@example.com",
                    "choice": "CORRECT",
                    # Stage 7B contract change: reason is visible in decision
                    # views (quorum helper defaults to this marker).
                    "reason": "QUORUM_REASON_MARKER",
                    # Stage 15A: annotations always present; none on this
                    # reason-only decision.
                    "annotations": [],
                    "decidedAt": "2026-12-22T09:00:00Z",
                }
            ],
        )
        self.assertEqual(view["decisionReason"], "QUORUM_REASON_MARKER")
        task_view = self.task(task_id)
        self.assertEqual(
            task_view["approvals"][0]["decisions"],
            view["decisions"],
        )
        recorded = self.store.query_all(
            "SELECT * FROM outbox WHERE event_type='ApprovalDecisionRecorded'"
        )
        self.assertEqual(len(recorded), 1)
        payload = json.loads(recorded[0]["payload_json"])
        self.assertEqual(payload["decisionId"], first["decisionId"])
        self.assertEqual(payload["actor"], "carol@example.com")
        self.assertEqual(payload["choice"], "CORRECT")
        self.assertEqual(payload["requiredApprovals"], 2)
        self.assertEqual(payload["decisionCount"], 1)
        self.assertEqual(payload["approvalsRemaining"], 1)
        self.assertEqual(payload["approvalRev"], 2)
        self.assertEqual(payload["taskRev"], 5)
        self.assertEqual(payload["reason"], "QUORUM_REASON_MARKER")
        # Same-key replay returns the stored partial response.
        status, replay = self.decide(
            approval,
            self.carol,
            choice="CORRECT",
            expected_task_rev="5",
            expected_approval_rev="1",
            key="quorum-carol-partial",
        )
        self.assertEqual(status, 200)
        self.assertEqual(replay, first)
        # Duplicate actor with current rev and a new key -> ALREADY_DECIDED.
        status, error = self.decide(
            approval,
            self.carol,
            choice="CORRECT",
            expected_task_rev="5",
            expected_approval_rev="2",
        )
        self.assertEqual(status, 409, error)
        self.assertEqual(error["code"], "APPROVAL_ALREADY_DECIDED")
        self.assertIn("already recorded a decision", error["message"])
        # Duplicate actor with a stale rev -> REV_CONFLICT.
        status, error = self.decide(
            approval,
            self.carol,
            choice="CORRECT",
            expected_task_rev="5",
            expected_approval_rev="1",
        )
        self.assertEqual(status, 409, error)
        self.assertEqual(error["code"], "REV_CONFLICT")
        # Another approver with a stale rev -> REV_CONFLICT.
        status, error = self.decide(
            approval,
            self.erin,
            choice="CORRECT",
            expected_task_rev="5",
            expected_approval_rev="1",
        )
        self.assertEqual(status, 409, error)
        self.assertEqual(error["code"], "REV_CONFLICT")
        # Second distinct approver reaches quorum -> final DECIDED.
        self.clock.advance(8)
        status, final = self.decide(
            approval,
            self.erin,
            choice="CORRECT",
            expected_task_rev="5",
            expected_approval_rev="2",
            key="quorum-erin-final",
        )
        self.assertEqual(status, 200, final)
        self.assertEqual(final["approvalState"], "DECIDED")
        self.assertEqual(final["approvalsRemaining"], 0)
        self.assertEqual(final["requiredApprovals"], 2)
        self.assertEqual(final["decisionCount"], 2)
        self.assertEqual(final["approvalRev"], "3")
        self.assertEqual(final["taskRev"], "6")
        self.assertEqual(final["taskPhase"], "CORRECTING")
        self.assertIn("commandId", final)
        self.assertEqual(final["decisionId"], f"{approval['approvalId']}:decision:2")
        view = self.service.get_approval(approval["approvalId"])
        self.assertEqual(view["state"], "DECIDED")
        self.assertEqual(view["actor"], "erin@example.com")
        self.assertEqual(view["decidedBy"], "erin@example.com")
        self.assertEqual(view["choice"], "CORRECT")
        self.assertEqual(view["approvalRev"], "3")
        self.assertEqual(view["decisionCount"], 2)
        self.assertEqual(view["approvalsRemaining"], 0)
        self.assertEqual(
            [entry["actor"] for entry in view["decisions"]],
            ["carol@example.com", "erin@example.com"],
        )
        self.assertFalse(view["executable"])
        # No ApprovalDecisionRecorded for the final decision; ApprovalDecided
        # carries quorum fields.
        self.assertEqual(
            self.store.query_one(
                "SELECT COUNT(*) AS n FROM outbox "
                "WHERE event_type='ApprovalDecisionRecorded'"
            )["n"],
            1,
        )
        decided_events = self.store.query_all(
            "SELECT payload_json FROM outbox WHERE event_type='ApprovalDecided'"
        )
        self.assertEqual(len(decided_events), 1)
        decided_payload = json.loads(decided_events[0]["payload_json"])
        self.assertEqual(decided_payload["actor"], "erin@example.com")
        self.assertEqual(decided_payload["choice"], "CORRECT")
        self.assertEqual(decided_payload["requiredApprovals"], 2)
        self.assertEqual(decided_payload["decisionCount"], 2)
        self.assertEqual(decided_payload["approvalsRemaining"], 0)
        # Decision rows persisted in sequence order.
        rows = self.store.query_all(
            "SELECT * FROM approval_decisions WHERE approval_id = ? "
            "ORDER BY decision_seq",
            (approval["approvalId"],),
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual([row["decision_seq"] for row in rows], [1, 2])
        self.assertEqual([row["actor"] for row in rows], ["carol@example.com", "erin@example.com"])
        self.assertEqual([row["choice"] for row in rows], ["CORRECT", "CORRECT"])
        self.assertEqual([row["approval_rev"] for row in rows], [1, 2])
        self.assertEqual(rows[0]["decision_id"], f"{approval['approvalId']}:decision:1")
        # Same-key replay of final; new-key after DECIDED -> APPROVAL_FINAL.
        status, replay = self.decide(
            approval,
            self.erin,
            choice="CORRECT",
            expected_task_rev="5",
            expected_approval_rev="2",
            key="quorum-erin-final",
        )
        self.assertEqual(status, 200)
        self.assertEqual(replay, final)
        status, error = self.decide(
            approval,
            self.erin,
            choice="CORRECT",
            expected_task_rev="5",
            expected_approval_rev="2",
        )
        self.assertEqual(status, 409, error)
        self.assertEqual(error["code"], "APPROVAL_FINAL")
    def test_n3_partial_progress_and_final(self):
        created, approval = self._claim_and_open(required=3)
        status, first = self.decide(
            approval,
            self.carol,
            choice="CORRECT",
            expected_task_rev="5",
            expected_approval_rev="1",
        )
        self.assertEqual(status, 200, first)
        self.assertEqual(
            (first["decisionCount"], first["approvalsRemaining"], first["approvalRev"]),
            (1, 2, "2"),
        )
        status, second = self.decide(
            approval,
            self.erin,
            choice="CORRECT",
            expected_task_rev="5",
            expected_approval_rev="2",
        )
        self.assertEqual(status, 200, second)
        self.assertEqual(second["approvalState"], "PENDING")
        self.assertEqual(
            (second["decisionCount"], second["approvalsRemaining"], second["approvalRev"]),
            (2, 1, "3"),
        )
        self.assertEqual(
            self.task(created["taskId"])["rev"],
            "5",
        )
        view = self.service.get_approval(approval["approvalId"])
        self.assertEqual(view["decisionCount"], 2)
        self.assertEqual(view["approvalsRemaining"], 1)
        self.assertEqual(len(view["decisions"]), 2)
        # Third distinct approver; use env project-specific grant via a new role.
        pat = headers(
            "pat@example.com",
            projects="P9",
            roles="P9:approver",
        )
        status, final = self.decide(
            approval,
            pat,
            choice="CORRECT",
            expected_task_rev="5",
            expected_approval_rev="3",
        )
        self.assertEqual(status, 200, final)
        self.assertEqual(final["approvalState"], "DECIDED")
        self.assertEqual(final["decisionCount"], 3)
        self.assertEqual(final["approvalsRemaining"], 0)
        self.assertEqual(final["taskPhase"], "CORRECTING")
        view = self.service.get_approval(approval["approvalId"])
        self.assertEqual(view["actor"], "pat@example.com")
        self.assertEqual(
            [entry["actor"] for entry in view["decisions"]],
            ["carol@example.com", "erin@example.com", "pat@example.com"],
        )
        self.assertEqual(
            self.store.query_one(
                "SELECT COUNT(*) AS n FROM outbox "
                "WHERE event_type='ApprovalDecisionRecorded'"
            )["n"],
            2,
        )

    def test_each_negative_choice_is_immediate_veto(self):
        for choice in ("REPLAN", "REQUEST_REVISION", "CANCEL"):
            with self.subTest(choice=choice):
                created, approval = self._claim_and_open(required=2)
                status, decision = self.decide(
                    approval,
                    self.carol,
                    choice=choice,
                    expected_task_rev="5",
                    expected_approval_rev="1",
                    key=f"veto-{choice}",
                )
                self.assertEqual(status, 200, decision)
                self.assertEqual(decision["approvalState"], "DECIDED")
                self.assertEqual(decision["decisionCount"], 1)
                self.assertEqual(decision["approvalsRemaining"], 0)
                self.assertEqual(decision["requiredApprovals"], 2)
                view = self.service.get_approval(approval["approvalId"])
                self.assertEqual(view["actor"], "carol@example.com")
                self.assertEqual(view["choice"], choice)
                self.assertEqual(len(view["decisions"]), 1)
                self.assertEqual(
                    self.store.query_one(
                        "SELECT COUNT(*) AS n FROM outbox "
                        "WHERE task_id = ? AND event_type='ApprovalDecisionRecorded'",
                        (created["taskId"],),
                    )["n"],
                    0,
                )
                self.assertEqual(
                    self.store.query_one(
                        "SELECT COUNT(*) AS n FROM outbox "
                        "WHERE task_id = ? AND event_type='ApprovalDecided'",
                        (created["taskId"],),
                    )["n"],
                    1,
                )
        # FINAL negative choice RETURN vetoes immediately.
        created, approval = self._claim_and_open(kind="FINAL", required=2)
        status, decision = self.decide(
            approval,
            self.carol,
            choice="RETURN",
            expected_task_rev="9",
            expected_approval_rev="1",
        )
        self.assertEqual(status, 200, decision)
        self.assertEqual(decision["approvalState"], "DECIDED")
        self.assertEqual(decision["taskPhase"], "RUNNING")
        self.assertEqual(decision["decisionCount"], 1)
        self.assertEqual(decision["approvalsRemaining"], 0)
        self.assertIn("commandId", decision)

    def test_veto_after_partial_finalizes_with_prior_decisions(self):
        created, approval = self._claim_and_open(required=2)
        status, partial = self.decide(
            approval,
            self.carol,
            choice="CORRECT",
            expected_task_rev="5",
            expected_approval_rev="1",
        )
        self.assertEqual(status, 200, partial)
        self.clock.advance(5)
        status, veto = self.decide(
            approval,
            self.erin,
            choice="CANCEL",
            expected_task_rev="5",
            expected_approval_rev="2",
        )
        self.assertEqual(status, 200, veto)
        self.assertEqual(veto["approvalState"], "DECIDED")
        self.assertEqual(veto["choice"], "CANCEL")
        self.assertEqual(veto["decisionCount"], 2)
        self.assertEqual(veto["approvalsRemaining"], 0)
        self.assertEqual(veto["taskPhase"], "STOPPING")
        view = self.service.get_approval(approval["approvalId"])
        self.assertEqual(view["actor"], "erin@example.com")
        self.assertEqual(view["choice"], "CANCEL")
        self.assertEqual(
            [(entry["actor"], entry["choice"]) for entry in view["decisions"]],
            [
                ("carol@example.com", "CORRECT"),
                ("erin@example.com", "CANCEL"),
            ],
        )
        decided = json.loads(
            self.store.query_one(
                "SELECT payload_json FROM outbox WHERE task_id = ? "
                "AND event_type='ApprovalDecided'",
                (created["taskId"],),
            )["payload_json"]
        )
        self.assertEqual(decided["decisionCount"], 2)
        self.assertEqual(decided["approvalsRemaining"], 0)
        self.assertEqual(decided["requiredApprovals"], 2)

    def test_final_n2_accept_partial_and_final(self):
        created, approval = self._claim_and_open(kind="FINAL", required=2)
        task_id = created["taskId"]
        status, first = self.decide(
            approval,
            self.carol,
            choice="ACCEPT",
            expected_task_rev="9",
            expected_approval_rev="1",
        )
        self.assertEqual(status, 200, first)
        self.assertEqual(first["approvalState"], "PENDING")
        self.assertEqual(first["taskRev"], "9")
        self.assertEqual(first["taskPhase"], "AWAITING_ACCEPTANCE")
        self.assertEqual(first["approvalsRemaining"], 1)
        self.assertNotIn("commandId", first)
        self.assertEqual(
            self.task(task_id)["phase"],
            "AWAITING_ACCEPTANCE",
        )
        status, final = self.decide(
            approval,
            self.erin,
            choice="ACCEPT",
            expected_task_rev="9",
            expected_approval_rev="2",
        )
        self.assertEqual(status, 200, final)
        self.assertEqual(final["approvalState"], "DECIDED")
        self.assertEqual(final["taskPhase"], "DONE")
        self.assertEqual(final["taskRev"], "10")
        self.assertEqual(final["decisionCount"], 2)
        self.assertEqual(final["approvalsRemaining"], 0)
        view = self.service.get_approval(approval["approvalId"])
        self.assertEqual(view["actor"], "erin@example.com")
        self.assertEqual(view["choice"], "ACCEPT")
        self.assertEqual(
            [entry["choice"] for entry in view["decisions"]],
            ["ACCEPT", "ACCEPT"],
        )

    def test_n1_maker_and_non_maker_unchanged_with_decision_rows(self):
        for maker in (True, False):
            with self.subTest(maker=maker):
                policy = {"makerChecker": True} if maker else None
                created = self.create_task(policy=policy)
                task_id = created["taskId"]
                status, claim = self.app.handle(
                    "POST",
                    f"/v1/commands/{created['commandId']}/claim",
                    {"Idempotency-Key": self.next_key("claim")},
                    json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
                )
                self.assertEqual(status, 200)
                status, _ = self.app.handle(
                    "POST",
                    f"/v1/commands/{created['commandId']}/receipts",
                    {"Idempotency-Key": self.next_key("receipt")},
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
                status, held = self.app.handle(
                    "POST",
                    f"/v1/tasks/{task_id}/hold",
                    {**self.creator, "Idempotency-Key": self.next_key("hold")},
                    json.dumps(
                        {"expectedTaskRev": "3", "reason": "hold"}
                    ).encode(),
                )
                self.assertEqual(status, 200)
                expires_at = "2026-12-22T09:15:00Z"
                approval = self.service.open_approval(
                    run_id=claim["runId"],
                    kind="CORRECTION",
                    decision_ref="D1",
                    expected_task_rev=4,
                    bound_facts=correction_bound_facts(
                        claim["runId"],
                        task_id=task_id,
                        expires_at=expires_at,
                    ),
                    choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
                    expires_at=expires_at,
                    idempotency_key=self.next_key("open"),
                )
                self.assertEqual(approval["requiredApprovals"], 1)
                actor = self.carol if maker else self.creator
                status, decision = self.decide(
                    approval,
                    actor,
                    choice="CORRECT",
                    expected_task_rev="5",
                    expected_approval_rev="1",
                )
                self.assertEqual(status, 200, decision)
                self.assertEqual(decision["approvalState"], "DECIDED")
                self.assertEqual(decision["requiredApprovals"], 1)
                self.assertEqual(decision["decisionCount"], 1)
                self.assertEqual(decision["approvalsRemaining"], 0)
                self.assertEqual(
                    self.store.query_one(
                        "SELECT COUNT(*) AS n FROM outbox "
                        "WHERE task_id = ? AND event_type='ApprovalDecisionRecorded'",
                        (task_id,),
                    )["n"],
                    0,
                )
                view = self.service.get_approval(approval["approvalId"])
                self.assertEqual(view["decisionCount"], 1)
                self.assertEqual(len(view["decisions"]), 1)
                self.assertEqual(view["decisions"][0]["actor"], actor["X-Authenticated-Subject"])
                # Existing DECIDED new-key behavior remains APPROVAL_FINAL.
                status, error = self.decide(
                    approval,
                    actor,
                    choice="CORRECT",
                    expected_task_rev="5",
                    expected_approval_rev="1",
                )
                self.assertEqual(status, 409)
                self.assertEqual(error["code"], "APPROVAL_FINAL")

    def test_legacy_decided_without_rows_and_old_pending_views(self):
        created, approval = self._claim_and_open(required=1)
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE approvals SET state='DECIDED', actor='carol@example.com', "
                "choice='CORRECT', approval_rev=2 WHERE approval_id = ?",
                (approval["approvalId"],),
            )
        view = self.service.get_approval(approval["approvalId"])
        self.assertEqual(view["decisionCount"], 1)
        self.assertEqual(view["approvalsRemaining"], 0)
        self.assertEqual(
            view["decisions"],
            [
                {
                    "decisionId": f"{approval['approvalId']}:decision:1",
                    "actor": "carol@example.com",
                    "choice": "CORRECT",
                    # Stage 7B contract change: legacy synthesized decisions
                    # expose reason null and top-level decisionReason null.
                    "reason": None,
                    "annotations": [],
                    "decidedAt": "2026-12-22T09:00:00Z",
                }
            ],
        )
        self.assertIsNone(view["decisionReason"])


class QuorumOverviewAuditTests(QuorumFlowBase):
    def test_overview_partial_final_metrics_and_queue_exclusion(self):
        created, approval = self._claim_and_open(required=2)
        task_id = created["taskId"]
        status, initial = self.overview(self.erin)
        self.assertEqual(status, 200, initial)
        self.assertEqual(initial["approvals"]["pending"], 1)
        self.assertEqual(initial["approvals"]["partiallyApproved"], 0)
        self.assertEqual(initial["approvals"]["decisions"]["recorded"], 0)
        self.assertEqual(len(initial["queue"]), 1)
        row = initial["queue"][0]
        self.assertEqual(
            (
                row["requiredApprovals"],
                row["decisionCount"],
                row["approvalsRemaining"],
            ),
            (2, 0, 2),
        )
        status, carol_queue = self.overview(self.carol)
        self.assertEqual(status, 200)
        self.assertEqual(
            (carol_queue["queue"][0]["requiredApprovals"], carol_queue["queue"][0]["approvalsRemaining"]),
            (2, 2),
        )
        status, creator_view = self.overview(self.creator)
        self.assertEqual(status, 200)
        self.assertEqual(creator_view["queue"], [])
        status, partial = self.decide(
            approval,
            self.carol,
            choice="CORRECT",
            expected_task_rev="5",
            expected_approval_rev="1",
        )
        self.assertEqual(status, 200, partial)
        status, mid = self.overview(self.erin)
        self.assertEqual(status, 200, mid)
        self.assertEqual(mid["approvals"]["pending"], 1)
        self.assertEqual(mid["approvals"]["partiallyApproved"], 1)
        self.assertEqual(mid["approvals"]["decisions"]["recorded"], 1)
        self.assertEqual(mid["approvals"]["decisions"]["total"], 0)
        self.assertEqual(mid["projectPendingApprovals"], 1)
        self.assertEqual(len(mid["queue"]), 1)
        self.assertEqual(
            (
                mid["queue"][0]["requiredApprovals"],
                mid["queue"][0]["decisionCount"],
                mid["queue"][0]["approvalsRemaining"],
                mid["queue"][0]["approvalRev"],
            ),
            (2, 1, 1, "2"),
        )
        # Actor who already decided is excluded from their own queue.
        status, carol_mid = self.overview(self.carol)
        self.assertEqual(status, 200)
        self.assertEqual(carol_mid["queue"], [])
        self.assertEqual(carol_mid["approvals"]["partiallyApproved"], 1)
        self.assertEqual(carol_mid["approvals"]["decisions"]["recorded"], 1)
        self.clock.advance(6)
        status, final = self.decide(
            approval,
            self.erin,
            choice="CORRECT",
            expected_task_rev="5",
            expected_approval_rev="2",
        )
        self.assertEqual(status, 200, final)
        status, after = self.overview(self.erin)
        self.assertEqual(status, 200, after)
        self.assertEqual(after["approvals"]["pending"], 0)
        self.assertEqual(after["approvals"]["partiallyApproved"], 0)
        self.assertEqual(after["approvals"]["decisions"]["total"], 1)
        self.assertEqual(after["approvals"]["decisions"]["recorded"], 2)
        self.assertEqual(after["approvals"]["decisions"]["byKindChoice"]["CORRECTION:CORRECT"], 1)
        self.assertEqual(after["approvals"]["waitSeconds"]["sampleCount"], 1)
        self.assertEqual(after["approvals"]["waitSeconds"]["avg"], 6.0)
        self.assertEqual(after["approvals"]["waitSeconds"]["median"], 6.0)
        self.assertEqual(
            after["approvals"]["waitSeconds"]["byKind"]["CORRECTION"]["avg"],
            6.0,
        )
        self.assertEqual(after["queue"], [])
        self.assertEqual(after["projectPendingApprovals"], 0)

    def test_overview_old_db_017_absent_is_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "old.sqlite"
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, "
                "applied_at TEXT NOT NULL)"
            )
            for index in range(1, 17):
                migration = next(MIGRATIONS.glob(f"{index:03d}_*.sql"))
                conn.executescript(migration.read_text())
                conn.execute(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (?, ?)",
                    (index, "2026-01-01T00:00:00Z"),
                )
            conn.commit()
            conn.close()
            store = SqliteStore(str(db_path), initialize=False)
            self.addCleanup(store.close)
            service = TaskService(
                store,
                clock=FakeClock(),
                ids=SequenceIdGenerator(),
                enforce_device_scope=False,
            )
            app = CoordinatorApp(service)
            status, body = app.handle(
                "GET",
                "/v1/projects/P9/overview",
                {"X-Actor": "actor:U7"},
                b"",
            )
            self.assertEqual(status, 200, body)
            self.assertEqual(body["approvals"]["partiallyApproved"], 0)
            self.assertEqual(body["approvals"]["decisions"]["recorded"], 0)
            self.assertEqual(body["queue"], [])

    def test_audit_export_includes_quorum_and_decision_views(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "audit.sqlite"
            store = SqliteStore(str(db_path))
            self.addCleanup(store.close)
            service = TaskService(
                store,
                clock=FakeClock(),
                ids=SequenceIdGenerator(),
                enforce_device_scope=True,
            )
            app = CoordinatorApp(
                service,
                actor_resolver=trusted_header_actor_resolver(),
            )
            service.approver_subjects = parse_approver_subjects(
                "P9:carol@example.com,P9:erin@example.com"
            )
            body = copy.deepcopy(p2_request())
            body["clientTaskId"] = "audit-quorum"
            body["approvalPolicy"] = {
                "makerChecker": True,
                "requiredApprovals": 2,
            }
            status, created = app.handle(
                "POST",
                "/v1/tasks",
                {
                    **self.creator,
                    "Idempotency-Key": "audit-create",
                },
                json.dumps(body).encode(),
            )
            self.assertEqual(status, 201, created)
            task_id = created["taskId"]
            status, claim = app.handle(
                "POST",
                f"/v1/commands/{created['commandId']}/claim",
                {"Idempotency-Key": "audit-claim"},
                json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
            )
            self.assertEqual(status, 200)
            status, _ = app.handle(
                "POST",
                f"/v1/commands/{created['commandId']}/receipts",
                {"Idempotency-Key": "audit-receipt"},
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
            status, _ = app.handle(
                "POST",
                f"/v1/tasks/{task_id}/hold",
                {**self.creator, "Idempotency-Key": "audit-hold"},
                json.dumps({"expectedTaskRev": "3", "reason": "hold"}).encode(),
            )
            self.assertEqual(status, 200)
            expires_at = "2026-12-22T09:15:00Z"
            approval = service.open_approval(
                run_id=claim["runId"],
                kind="CORRECTION",
                decision_ref="D1",
                expected_task_rev=4,
                bound_facts=correction_bound_facts(
                    claim["runId"],
                    task_id=task_id,
                    expires_at=expires_at,
                ),
                choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
                expires_at=expires_at,
                idempotency_key="audit-open",
            )
            for index, actor in enumerate((self.carol, self.erin), start=1):
                status, decision = app.handle(
                    "POST",
                    f"/v1/approvals/{approval['approvalId']}/decisions",
                    {
                        **actor,
                        "Idempotency-Key": f"audit-decision-{index}",
                    },
                    json.dumps(
                        {
                            "choice": "CORRECT",
                            "expectedTaskRev": "5",
                            "expectedApprovalRev": str(index),
                            "boundDigest": approval["boundDigest"],
                            "reason": "audit quorum decision",
                        }
                    ).encode(),
                )
                self.assertEqual(status, 200, decision)
                self.assertEqual(decision["approvalState"], "DECIDED" if index == 2 else "PENDING")
            self.assertEqual(
                len(
                    store.query_all(
                        "SELECT * FROM approval_decisions WHERE approval_id = ?",
                        (approval["approvalId"],),
                    )
                ),
                2,
            )
            bundle = export_audit_bundle(db_path)
            task_bundle = next(
                entry for entry in bundle["tasks"] if entry["task"]["taskId"] == task_id
            )
            self.assertEqual(
                task_bundle["task"]["approvalPolicy"],
                {
                    "correction": "required",
                    "final": "required",
                    "makerChecker": True,
                    "requiredApprovals": 2,
                },
            )
            self.assertEqual(task_bundle["task"]["requiredApprovals"], 2)
            approval_audit = task_bundle["approvals"][0]
            self.assertEqual(approval_audit["requiredApprovals"], 2)
            self.assertEqual(approval_audit["decisionCount"], 2)
            self.assertEqual(approval_audit["approvalsRemaining"], 0)
            self.assertEqual(
                [entry["actor"] for entry in approval_audit["decisions"]],
                ["carol@example.com", "erin@example.com"],
            )
            # Stage 7B contract change: audit approvals embed normalized
            # per-decision reasons and top-level latest decisionReason.
            for entry in approval_audit["decisions"]:
                self.assertEqual(entry["reason"], "audit quorum decision")
            self.assertEqual(
                approval_audit["decisionReason"],
                "audit quorum decision",
            )
            self.assertIn(
                "ApprovalDecisionRecorded",
                {event.get("eventType") or event.get("kind") for event in task_bundle["taskEvents"]},
            )
            created_event = next(
                event
                for event in task_bundle["taskEvents"]
                if event.get("eventType") == "TaskCreated"
                or event.get("kind") == "TaskCreated"
            )
            self.assertEqual(
                created_event["payload"]["requiredApprovals"],
                2,
            )


if __name__ == "__main__":
    unittest.main()
