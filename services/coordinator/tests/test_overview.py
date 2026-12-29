"""Commercialization Round 4: read-only project overview metrics tests."""

from __future__ import annotations

import copy
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from services.coordinator.api import CoordinatorApp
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


BASE = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)


def headers(
    subject: str = "actor:U7",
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


def iso(value: datetime) -> str:
    return (
        value.astimezone(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


class OverviewBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.counter = 0
        self.use_stack(trusted=True)

    def use_stack(
        self,
        *,
        trusted: bool,
        approvers: str | None = None,
    ) -> None:
        try:
            self.store.close()
        except Exception:
            pass
        self.counter += 1
        db_path = Path(self.tmp.name) / f"overview-{self.counter}.sqlite"
        store = SqliteStore(str(db_path))
        clock = FakeClock(BASE)
        service = TaskService(
            store,
            clock=clock,
            ids=SequenceIdGenerator(),
            enforce_device_scope=trusted,
            approver_subjects=parse_approver_subjects(approvers or ""),
        )
        self.store = store
        self.db_path = db_path
        self.addCleanup(store.close)
        self.service = service
        self.clock = clock
        self.app = CoordinatorApp(
            service,
            actor_resolver=(
                trusted_header_actor_resolver() if trusted else None
            ),
        )
        self.trusted = trusted
        self.creator_headers = headers("actor:U7", projects="P9")
        self.approver_headers = headers(
            "actor:U8",
            projects="P9",
            roles="approver",
        )

    def next_key(self, prefix: str = "key") -> str:
        self.counter += 1
        return f"{prefix}-{self.counter}"

    def overview(
        self,
        project_id: str,
        request_headers: dict[str, str],
        *,
        app: CoordinatorApp | None = None,
    ):
        return (app or self.app).handle(
            "GET",
            f"/v1/projects/{project_id}/overview",
            request_headers,
            b"",
        )

    def db_fingerprint(self) -> dict[str, list[tuple]]:
        tables = [
            row["name"]
            for row in self.store.query_all(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        return {
            table: [
                tuple(sorted(dict(row).items()))
                for row in self.store.query_all(f"SELECT * FROM {table}")
            ]
            for table in tables
        }

    def post_task(
        self,
        creator_headers: dict[str, str],
        *,
        client_task_id: str | None = None,
        project_id: str | None = None,
        node_id: str | None = None,
        scenario_pack_id: str | None = None,
        maker_checker: bool | None = None,
        instruction_ref: str | None = None,
        key: str | None = None,
    ) -> dict:
        body = copy.deepcopy(p2_request())
        body["clientTaskId"] = client_task_id or self.next_key("client")
        if project_id is not None:
            body["projectId"] = project_id
        if node_id is not None:
            body["nodeId"] = node_id
        if scenario_pack_id is not None:
            body["scenarioPackId"] = scenario_pack_id
        if maker_checker is not None:
            body["approvalPolicy"] = {"makerChecker": maker_checker}
        if instruction_ref is not None:
            body["goal"]["instructionRef"] = instruction_ref
        status, created = self.app.handle(
            "POST",
            "/v1/tasks",
            {**creator_headers, "Idempotency-Key": key or self.next_key("create")},
            json.dumps(body).encode(),
        )
        self.assertEqual(status, 201, created)
        return created

    def claim_and_receipt(self, created: dict) -> dict:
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
        return claim

    def hold(
        self,
        created: dict,
        creator_headers: dict[str, str],
    ) -> dict:
        status, held = self.app.handle(
            "POST",
            f"/v1/tasks/{created['taskId']}/hold",
            {
                **creator_headers,
                "Idempotency-Key": self.next_key("hold"),
            },
            json.dumps(
                {
                    "expectedTaskRev": "3",
                    "reason": "hold for overview test",
                }
            ).encode(),
        )
        self.assertEqual(status, 200, held)
        self.assertEqual(held["rev"], "4")
        return held

    def open_correction(
        self,
        created: dict,
        claim: dict,
        *,
        expires_at: str,
        bound_marker: str | None = None,
    ) -> dict:
        bound_facts = correction_bound_facts(
            claim["runId"],
            task_id=created["taskId"],
            expires_at=expires_at,
        )
        if bound_marker is not None:
            bound_facts["marker"] = bound_marker
        return self.service.open_approval(
            run_id=claim["runId"],
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=bound_facts,
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at=expires_at,
            idempotency_key=self.next_key("open"),
        )

    def pending_correction(
        self,
        creator_headers: dict[str, str],
        *,
        open_at: datetime,
        expires_at: datetime,
        maker_checker: bool | None = None,
        scenario_pack_id: str | None = None,
        client_task_id: str | None = None,
        instruction_ref: str | None = None,
        bound_marker: str | None = None,
        phase_override: str | None = None,
    ) -> dict:
        self.clock.current = open_at
        created = self.post_task(
            creator_headers,
            client_task_id=client_task_id,
            scenario_pack_id=scenario_pack_id,
            maker_checker=maker_checker,
            instruction_ref=instruction_ref,
        )
        claim = self.claim_and_receipt(created)
        self.hold(created, creator_headers)
        approval = self.open_correction(
            created,
            claim,
            expires_at=iso(expires_at),
            bound_marker=bound_marker,
        )
        if phase_override is not None:
            with self.store.transaction() as conn:
                conn.execute(
                    "UPDATE tasks SET phase = ? WHERE task_id = ?",
                    (phase_override, created["taskId"]),
                )
        return {
            "taskId": created["taskId"],
            "runId": claim["runId"],
            "epoch": claim["epoch"],
            "approval": approval,
            "approvalId": approval["approvalId"],
            "opensAt": open_at,
            "expiresAt": expires_at,
        }

    def decide(
        self,
        approval: dict,
        actor_headers: dict[str, str],
        *,
        choice: str = "CORRECT",
        expected_task_rev: str = "5",
        reason: str = "overview decision",
        key: str | None = None,
    ) -> dict:
        status, decision = self.app.handle(
            "POST",
            f"/v1/approvals/{approval['approvalId']}/decisions",
            {
                **actor_headers,
                "Idempotency-Key": key or self.next_key("decide"),
            },
            json.dumps(
                {
                    "choice": choice,
                    "expectedTaskRev": expected_task_rev,
                    "expectedApprovalRev": "1",
                    "boundDigest": approval["boundDigest"],
                    "reason": reason,
                }
            ).encode(),
        )
        self.assertEqual(status, 200, decision)
        return decision

    def open_final(
        self,
        creator_headers: dict[str, str],
        *,
        open_at: datetime,
        expires_at: datetime,
    ) -> dict:
        self.clock.current = open_at
        created = self.post_task(creator_headers)
        claim = self.claim_and_receipt(created)
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE tasks SET phase = 'AWAITING_ACCEPTANCE', rev = 9 "
                "WHERE task_id = ?",
                (created["taskId"],),
            )
        approval = self.service.open_approval(
            run_id=claim["runId"],
            kind="FINAL",
            decision_ref="B1",
            expected_task_rev=9,
            bound_facts=final_bound_facts(
                claim["runId"],
                task_id=created["taskId"],
                expires_at=iso(expires_at),
            ),
            choices=["ACCEPT", "RETURN"],
            expires_at=iso(expires_at),
            idempotency_key=self.next_key("open-final"),
        )
        return {
            "taskId": created["taskId"],
            "runId": claim["runId"],
            "epoch": claim["epoch"],
            "approval": approval,
            "approvalId": approval["approvalId"],
        }


class OverviewAccessAndEmptyTests(OverviewBase):
    def test_empty_project_shape_readonly_and_errors(self):
        before = self.db_fingerprint()
        status, body = self.overview("P9", self.creator_headers)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["schemaVersion"], "1")
        self.assertEqual(body["projectId"], "P9")
        self.assertEqual(body["generatedAt"], iso(BASE))
        self.assertEqual(
            body["access"],
            {"canApproveMakerChecker": False, "projectScopedRole": None},
        )
        self.assertEqual(body["tasks"]["total"], 0)
        self.assertEqual(len(body["tasks"]["byPhase"]), 13)
        self.assertTrue(
            all(value == 0 for value in body["tasks"]["byPhase"].values())
        )
        self.assertEqual(body["tasks"]["scenarioUsage"], [])
        self.assertEqual(body["approvals"]["total"], 0)
        self.assertEqual(body["approvals"]["pending"], 0)
        self.assertEqual(body["approvals"]["oldestPendingAgeSeconds"], None)
        self.assertEqual(body["approvals"]["avgPendingAgeSeconds"], None)
        self.assertEqual(
            body["approvals"]["waitSeconds"],
            {
                "avg": None,
                "median": None,
                "sampleCount": 0,
                "byKind": {
                    "CORRECTION": {
                        "avg": None,
                        "median": None,
                        "sampleCount": 0,
                    },
                    "FINAL": {
                        "avg": None,
                        "median": None,
                        "sampleCount": 0,
                    },
                },
            },
        )
        self.assertEqual(body["queue"], [])
        self.assertEqual(body["queueLimit"], 20)
        self.assertFalse(body["queueTruncated"])
        self.assertEqual(body["projectPendingApprovals"], 0)
        self.assertEqual(
            body["nodes"],
            {
                "total": 0,
                "online": 0,
                "offline": 0,
                "items": [],
                "truncated": False,
            },
        )
        self.assertEqual(body["controls"]["steer"]["total"], 0)
        self.assertEqual(body["controls"]["exports"], 0)
        self.assertEqual(body["controls"]["handoffs"], 0)
        self.assertEqual(
            body["notifications"],
            {
                "total": 0,
                "deliveriesByStatus": {
                    "PENDING": 0,
                    "RETRY": 0,
                    "SENT": 0,
                    "FAILED": 0,
                },
            },
        )
        self.assertEqual(
            body["evidence"],
            {"contextManifests": 0, "evidenceBundles": 0, "handoffs": 0},
        )
        self.assertEqual(body["audit"], {"outboxEvents": 0})
        self.assertEqual(self.db_fingerprint(), before)

        # Unknown but authorized project -> 200 zeros, never 404.
        status, unknown = self.overview(
            "P9",
            headers("actor:U7", projects="P9,P10"),
        )
        self.assertEqual(status, 200, unknown)
        status, other = self.overview(
            "P10",
            headers("actor:U7", projects="P9,P10"),
        )
        self.assertEqual(status, 200, other)
        self.assertEqual(other["projectId"], "P10")
        # Foreign project -> 403 FORBIDDEN.
        status, error = self.overview("P10", self.creator_headers)
        self.assertEqual(status, 403)
        self.assertEqual(error["code"], "FORBIDDEN")
        self.assertIn("project access is required", error["message"])
        # Invalid project id -> 400 INVALID_REQUEST.
        for bad in ("bad%20id", "..", ".hidden", "x" * 129):
            status, error = self.overview(bad, self.creator_headers)
            self.assertEqual(status, 400, (bad, error))
            self.assertEqual(error["code"], "INVALID_REQUEST")
        # Authentication: missing user -> 401; node markers -> 403.
        status, error = self.overview("P9", {})
        self.assertEqual(status, 401)
        self.assertEqual(error["code"], "UNAUTHENTICATED")
        for node_headers in (
            {"X-Node-Id": "N3"},
            {"X-Node-Token": "tok"},
            {"X-Node-Id": "N3", "X-Node-Token": "tok"},
            {**self.creator_headers, "X-Node-Id": "N3"},
            {**self.creator_headers, "X-Node-Token": "tok"},
        ):
            with self.subTest(node_headers=node_headers):
                status, error = self.overview("P9", node_headers)
                self.assertEqual(status, 403, error)
                self.assertEqual(error["code"], "NODE_FORBIDDEN")
        per_node = CoordinatorApp(
            self.service,
            actor_resolver=trusted_header_actor_resolver(),
            node_token_map={"N3": "tok-n3"},
        )
        status, error = self.overview(
            "P9",
            {"X-Node-Id": "N3", "X-Node-Token": "tok-n3"},
            app=per_node,
        )
        self.assertEqual(status, 403)
        self.assertEqual(error["code"], "NODE_FORBIDDEN")
        # GET only; extra segments -> 404.
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            status, error = self.app.handle(
                method,
                "/v1/projects/P9/overview",
                self.creator_headers,
                b"{}",
            )
            self.assertEqual(status, 405)
            self.assertEqual(error["code"], "METHOD_NOT_ALLOWED")
        status, error = self.overview("P9/extra", self.creator_headers)
        self.assertEqual(status, 404)
        self.assertEqual(self.db_fingerprint(), before)

    def test_access_matrix_roles_env_device_claims_and_dev(self):
        # Base claims access.
        status, body = self.overview("P9", self.creator_headers)
        self.assertEqual(status, 200, body)
        self.assertFalse(body["access"]["canApproveMakerChecker"])
        # Non-approver with project claims.
        status, body = self.overview(
            "P9",
            headers("actor:U9", projects="P9"),
        )
        self.assertEqual(status, 200)
        self.assertFalse(body["access"]["canApproveMakerChecker"])
        # Device binding read access, no approver role.
        pairing = self.service.create_pairing(
            project_id="P9",
            desktop_identity="desktop-U8",
            expires_in="10m",
            idempotency_key="overview-pair",
        )
        self.service.confirm_pairing(
            pairing["pairingId"],
            ticket=pairing["ticket"],
            mobile_identity="actor:U8",
            confirmation={"scope": {"projectId": "P9"}},
            idempotency_key="overview-confirm",
        )
        device_headers = headers("actor:U8", projects=None)
        status, body = self.overview("P9", device_headers)
        self.assertEqual(status, 200, body)
        self.assertFalse(body["access"]["canApproveMakerChecker"])
        # Project-scoped approver role implies project access/approver.
        project_role_headers = headers(
            "actor:U11",
            projects=None,
            roles="P9:approver",
        )
        status, body = self.overview("P9", project_role_headers)
        self.assertEqual(status, 200, body)
        self.assertEqual(
            body["access"],
            {
                "canApproveMakerChecker": True,
                "projectScopedRole": "P9:approver",
            },
        )
        # Project-scoped role for another project does not grant P9.
        status, error = self.overview(
            "P9",
            headers("actor:U11", projects=None, roles="P10:approver"),
        )
        self.assertEqual(status, 403, error)
        # Global approver needs project claims/device scope.
        status, body = self.overview(
            "P9",
            headers("actor:U8", projects="P9", roles="approver"),
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            body["access"],
            {"canApproveMakerChecker": True, "projectScopedRole": None},
        )
        status, error = self.overview(
            "P9",
            headers("actor:U10", projects="P10", roles="approver"),
        )
        self.assertEqual(status, 403)
        status, error = self.overview(
            "P9",
            headers("actor:U12", projects=None, roles="approver"),
        )
        self.assertEqual(status, 403)
        # Env allowlist: project-scoped implies project; bare needs claims/device.
        self.use_stack(trusted=True, approvers="P9:alice@example.com,bob@example.com")
        alice = headers("alice@example.com", projects=None)
        status, body = self.overview("P9", alice)
        self.assertEqual(status, 200, body)
        self.assertEqual(
            body["access"],
            {"canApproveMakerChecker": True, "projectScopedRole": None},
        )
        status, error = self.overview(
            "P9",
            headers("alice@example.com", projects=None),
        )
        self.assertEqual(status, 200)
        status, error = self.overview(
            "P9",
            headers("bob@example.com", projects=None),
        )
        self.assertEqual(status, 403)
        status, body = self.overview(
            "P9",
            headers("bob@example.com", projects="P9"),
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["access"]["canApproveMakerChecker"])
        # Dev mode is permissive for an authenticated actor; missing -> 401.
        self.use_stack(trusted=False)
        status, body = self.overview("P9", {"X-Actor": "actor:U7"})
        self.assertEqual(status, 200, body)
        self.assertEqual(
            body["access"],
            {"canApproveMakerChecker": True, "projectScopedRole": None},
        )
        status, error = self.overview("P9", {})
        self.assertEqual(status, 401)
        self.assertEqual(error["code"], "UNAUTHENTICATED")


class OverviewMetricsTests(OverviewBase):
    def test_task_phase_scenario_and_time_window_metrics(self):
        # A created 8 days before generatedAt (outside 7d).
        self.clock.current = BASE
        self.post_task(self.creator_headers, client_task_id="task-a")
        # B created 6 days before generatedAt (inside 7d, outside 24h), HOLDING.
        self.clock.current = BASE + timedelta(days=2)
        created_b = self.post_task(self.creator_headers, client_task_id="task-b")
        claim_b = self.claim_and_receipt(created_b)
        self.hold(created_b, self.creator_headers)
        # C created 6 days - 1h before, controlled-fix WAITING_DECISION.
        self.clock.current = BASE + timedelta(days=2, hours=1)
        created_c = self.post_task(
            self.creator_headers,
            client_task_id="task-c",
            scenario_pack_id="controlled-fix",
        )
        claim_c = self.claim_and_receipt(created_c)
        self.hold(created_c, self.creator_headers)
        expires_c = self.clock.current + timedelta(minutes=15)
        approval_c = self.open_correction(
            created_c,
            claim_c,
            expires_at=iso(expires_c),
        )
        # D created 12 hours before generatedAt, custom maker-checker RUNNING.
        self.clock.current = BASE + timedelta(days=8, hours=-12)
        created_d = self.post_task(
            self.creator_headers,
            client_task_id="task-d",
            maker_checker=True,
        )
        self.claim_and_receipt(created_d)
        # E created 1 hour before generatedAt, frontend-change QUEUED.
        self.clock.current = BASE + timedelta(days=8, hours=-1)
        self.post_task(
            self.creator_headers,
            client_task_id="task-e",
            scenario_pack_id="frontend-change",
        )
        generated = BASE + timedelta(days=8)
        self.clock.current = generated
        status, body = self.overview("P9", self.creator_headers)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["generatedAt"], iso(generated))
        tasks = body["tasks"]
        self.assertEqual(tasks["total"], 5)
        self.assertEqual(tasks["byPhase"]["QUEUED"], 2)
        self.assertEqual(tasks["byPhase"]["HOLDING"], 1)
        self.assertEqual(tasks["byPhase"]["WAITING_DECISION"], 1)
        self.assertEqual(tasks["byPhase"]["RUNNING"], 1)
        self.assertTrue(
            all(
                tasks["byPhase"][phase] == 0
                for phase in (
                    "PREPARING",
                    "CORRECTING",
                    "VERIFYING",
                    "AWAITING_ACCEPTANCE",
                    "DONE",
                    "BLOCKED",
                    "STOPPING",
                    "CANCELLED",
                    "FAILED",
                )
            )
        )
        self.assertEqual(tasks["makerCheckerRequired"], 2)
        self.assertEqual(tasks["last24h"], 2)
        self.assertEqual(tasks["last7d"], 4)
        self.assertEqual(
            tasks["scenarioUsage"],
            [
                {
                    "scenarioPackId": "controlled-fix",
                    "scenarioPackVersion": "1.0.0",
                    "count": 1,
                },
                {
                    "scenarioPackId": "frontend-change",
                    "scenarioPackVersion": "1.0.0",
                    "count": 1,
                },
                {
                    "scenarioPackId": None,
                    "scenarioPackVersion": None,
                    "count": 3,
                },
            ],
        )
        approvals = body["approvals"]
        self.assertEqual(approvals["total"], 1)
        self.assertEqual(approvals["byState"]["PENDING"], 1)
        self.assertEqual(approvals["pending"], 1)
        self.assertEqual(approvals["pendingMakerChecker"], 1)
        expected_age = (
            generated - (BASE + timedelta(days=2, hours=1))
        ).total_seconds()
        self.assertEqual(approvals["oldestPendingAgeSeconds"], expected_age)
        self.assertEqual(approvals["avgPendingAgeSeconds"], expected_age)
        # Expired pending approval is not actionable.
        self.assertEqual(body["queue"], [])
        self.assertFalse(body["queueTruncated"])
        self.assertEqual(body["projectPendingApprovals"], 1)
        self.assertEqual(
            body["audit"]["outboxEvents"] > 0,
            True,
        )

    def test_approval_wait_metrics_and_decisions(self):
        def open_at(ts: datetime):
            self.clock.current = ts

        # CORRECTION waits: 30s, 60s, 50s.
        open_at(BASE + timedelta(seconds=10))
        c1 = self.post_task(self.creator_headers, client_task_id="wait-1")
        claim1 = self.claim_and_receipt(c1)
        self.hold(c1, self.creator_headers)
        a1 = self.open_correction(
            c1,
            claim1,
            expires_at=iso(BASE + timedelta(hours=1)),
        )
        open_at(BASE + timedelta(seconds=40))
        self.decide(a1, self.creator_headers, choice="CORRECT")

        open_at(BASE + timedelta(seconds=60))
        c2 = self.post_task(self.creator_headers, client_task_id="wait-2")
        claim2 = self.claim_and_receipt(c2)
        self.hold(c2, self.creator_headers)
        a2 = self.open_correction(
            c2,
            claim2,
            expires_at=iso(BASE + timedelta(hours=1)),
        )
        open_at(BASE + timedelta(seconds=120))
        self.decide(a2, self.creator_headers, choice="CORRECT")

        open_at(BASE + timedelta(seconds=130))
        c3 = self.post_task(self.creator_headers, client_task_id="wait-3")
        claim3 = self.claim_and_receipt(c3)
        self.hold(c3, self.creator_headers)
        a3 = self.open_correction(
            c3,
            claim3,
            expires_at=iso(BASE + timedelta(hours=1)),
        )
        open_at(BASE + timedelta(seconds=180))
        self.decide(a3, self.creator_headers, choice="REPLAN")

        # FINAL wait: 60s.
        open_at(BASE + timedelta(seconds=200))
        final_open = self.open_final(
            self.creator_headers,
            open_at=BASE + timedelta(seconds=200),
            expires_at=BASE + timedelta(hours=2),
        )
        open_at(BASE + timedelta(seconds=260))
        self.decide(
            final_open["approval"],
            self.creator_headers,
            choice="ACCEPT",
            expected_task_rev="9",
        )
        generated = BASE + timedelta(seconds=300)
        self.clock.current = generated
        status, body = self.overview("P9", self.creator_headers)
        self.assertEqual(status, 200, body)
        approvals = body["approvals"]
        self.assertEqual(approvals["total"], 4)
        self.assertEqual(approvals["byState"]["DECIDED"], 4)
        self.assertEqual(approvals["byKind"], {"CORRECTION": 3, "FINAL": 1})
        self.assertEqual(approvals["pending"], 0)
        self.assertEqual(approvals["pendingMakerChecker"], 0)
        self.assertIsNone(approvals["oldestPendingAgeSeconds"])
        self.assertIsNone(approvals["avgPendingAgeSeconds"])
        decisions = approvals["decisions"]
        self.assertEqual(decisions["total"], 4)
        self.assertEqual(decisions["byKindChoice"]["CORRECTION:CORRECT"], 2)
        self.assertEqual(decisions["byKindChoice"]["CORRECTION:REPLAN"], 1)
        self.assertEqual(decisions["byKindChoice"]["FINAL:ACCEPT"], 1)
        self.assertEqual(decisions["byKindChoice"]["FINAL:RETURN"], 0)
        self.assertEqual(decisions["byKindChoice"]["CORRECTION:CANCEL"], 0)
        self.assertEqual(decisions["makerCheckerDecided"], 0)
        waits = approvals["waitSeconds"]
        self.assertEqual(waits["avg"], 50.0)
        self.assertEqual(waits["median"], 55.0)
        self.assertEqual(waits["sampleCount"], 4)
        self.assertEqual(
            waits["byKind"]["CORRECTION"],
            {"avg": 46.67, "median": 50.0, "sampleCount": 3},
        )
        self.assertEqual(
            waits["byKind"]["FINAL"],
            {"avg": 60.0, "median": 60.0, "sampleCount": 1},
        )
        self.assertEqual(body["queue"], [])
        self.assertEqual(body["projectPendingApprovals"], 0)

    def test_queue_actionability_ordering_truncation_and_actors(self):
        # A: creator U7 non-maker pending -> U7 actionable.
        a = self.pending_correction(
            self.creator_headers,
            open_at=BASE,
            expires_at=BASE + timedelta(seconds=1000),
            client_task_id="q-a",
        )
        # B: creator U7 custom maker-checker -> approver actionable.
        b = self.pending_correction(
            self.creator_headers,
            open_at=BASE + timedelta(seconds=10),
            expires_at=BASE + timedelta(seconds=1100),
            maker_checker=True,
            client_task_id="q-b",
        )
        # C: creator U7 controlled-fix (maker-checker) -> approver actionable.
        c = self.pending_correction(
            self.creator_headers,
            open_at=BASE + timedelta(seconds=20),
            expires_at=BASE + timedelta(seconds=1200),
            scenario_pack_id="controlled-fix",
            client_task_id="q-c",
        )
        # D: pending approval whose task phase no longer matches -> stale.
        d = self.pending_correction(
            self.creator_headers,
            open_at=BASE + timedelta(seconds=30),
            expires_at=BASE + timedelta(seconds=1300),
            client_task_id="q-d",
            phase_override="HOLDING",
        )
        # E: pending approval that expires before generatedAt.
        e = self.pending_correction(
            self.creator_headers,
            open_at=BASE + timedelta(seconds=40),
            expires_at=BASE + timedelta(seconds=50),
            client_task_id="q-e",
        )
        # F: U8's own non-maker pending -> U8 actionable as creator.
        self.clock.current = BASE + timedelta(seconds=60)
        u8_headers = headers("actor:U8", projects="P9")
        f = self.pending_correction(
            u8_headers,
            open_at=BASE + timedelta(seconds=60),
            expires_at=BASE + timedelta(seconds=1400),
            client_task_id="q-f",
        )
        # 19 more maker-checker pending tasks for U7 at +70s.
        loop_tasks = []
        for index in range(19):
            loop_tasks.append(
                self.pending_correction(
                    self.creator_headers,
                    open_at=BASE + timedelta(seconds=70),
                    expires_at=BASE + timedelta(seconds=3000),
                    maker_checker=True,
                    client_task_id=f"q-loop-{index:02d}",
                )
            )
        generated = BASE + timedelta(seconds=100)
        self.clock.current = generated

        # Creator U7: only own non-maker A (maker items self-approval blocked).
        status, body = self.overview("P9", self.creator_headers)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["projectPendingApprovals"], 25)
        self.assertEqual(body["approvals"]["pending"], 25)
        self.assertEqual(body["approvals"]["pendingMakerChecker"], 21)
        self.assertEqual(
            body["approvals"]["byState"]["PENDING"],
            25,
        )
        self.assertEqual(body["approvals"]["oldestPendingAgeSeconds"], 100.0)
        self.assertEqual(body["approvals"]["avgPendingAgeSeconds"], 40.4)
        self.assertFalse(body["access"]["canApproveMakerChecker"])
        self.assertEqual(
            [item["approvalId"] for item in body["queue"]],
            [a["approvalId"]],
        )
        self.assertFalse(body["queueTruncated"])
        item = body["queue"][0]
        self.assertEqual(
            set(item),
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
        self.assertEqual(item["state"], "PENDING")
        self.assertEqual(item["taskRev"], "5")
        self.assertEqual(item["approvalRev"], "1")
        self.assertEqual(item["creator"], "actor:U7")
        self.assertEqual(item["phase"], "WAITING_DECISION")
        self.assertEqual(item["goalVersion"], "1")
        self.assertIsNone(item["scenarioPackId"])
        self.assertIsNone(item["scenarioPackVersion"])
        self.assertFalse(item["makerCheckerRequired"])
        self.assertEqual(item["requiredApprovals"], 1)
        self.assertEqual(item["decisionCount"], 0)
        self.assertEqual(item["approvalsRemaining"], 1)
        self.assertIsNone(item["issueOrigin"])
        self.assertEqual(item["remainingSeconds"], 900)
        self.assertEqual(item["ageSeconds"], 100)
        self.assertEqual(item["createdAt"], iso(BASE))

        # Global approver U8: maker items (B, C, 19) + own non-maker F.
        # Oldest first: B, C, F, then loop tasks (same timestamp sorted by
        # approvalId); limit 20, truncated.
        loop_ids_sorted = sorted(
            task["approvalId"] for task in loop_tasks
        )
        status, body = self.overview("P9", self.approver_headers)
        self.assertEqual(status, 200, body)
        self.assertEqual(
            body["access"],
            {"canApproveMakerChecker": True, "projectScopedRole": None},
        )
        self.assertEqual(len(body["queue"]), 20)
        self.assertTrue(body["queueTruncated"])
        self.assertEqual(
            [item["approvalId"] for item in body["queue"][:3]],
            [b["approvalId"], c["approvalId"], f["approvalId"]],
        )
        self.assertEqual(
            [item["approvalId"] for item in body["queue"][3:]],
            loop_ids_sorted[:17],
        )
        queue_ids = [item["approvalId"] for item in body["queue"]]
        self.assertNotIn(a["approvalId"], queue_ids)
        self.assertNotIn(d["approvalId"], queue_ids)
        self.assertNotIn(e["approvalId"], queue_ids)
        b_item = next(
            item for item in body["queue"] if item["approvalId"] == b["approvalId"]
        )
        self.assertTrue(b_item["makerCheckerRequired"])
        self.assertEqual(b_item["requiredApprovals"], 1)
        self.assertEqual(b_item["decisionCount"], 0)
        self.assertEqual(b_item["approvalsRemaining"], 1)
        self.assertEqual(b_item["remainingSeconds"], 1000)
        self.assertEqual(b_item["ageSeconds"], 90)
        self.assertIsNone(b_item["scenarioPackId"])
        c_item = next(
            item for item in body["queue"] if item["approvalId"] == c["approvalId"]
        )
        self.assertTrue(c_item["makerCheckerRequired"])
        self.assertEqual(c_item["requiredApprovals"], 1)
        self.assertEqual(c_item["scenarioPackId"], "controlled-fix")
        self.assertEqual(c_item["scenarioPackVersion"], "1.0.0")
        self.assertEqual(c_item["remainingSeconds"], 1100)
        self.assertEqual(c_item["ageSeconds"], 80)
        f_item = next(
            item for item in body["queue"] if item["approvalId"] == f["approvalId"]
        )
        self.assertFalse(f_item["makerCheckerRequired"])
        self.assertEqual(f_item["requiredApprovals"], 1)
        self.assertEqual(f_item["creator"], "actor:U8")
        self.assertEqual(f_item["remainingSeconds"], 1300)
        self.assertEqual(f_item["ageSeconds"], 40)

        # Project-scoped approver role (no claims): maker items only; F excluded.
        status, body = self.overview(
            "P9",
            headers("actor:U11", projects=None, roles="P9:approver"),
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(
            body["access"],
            {
                "canApproveMakerChecker": True,
                "projectScopedRole": "P9:approver",
            },
        )
        self.assertEqual(len(body["queue"]), 20)
        self.assertTrue(body["queueTruncated"])
        self.assertEqual(
            [item["approvalId"] for item in body["queue"][:2]],
            [b["approvalId"], c["approvalId"]],
        )
        self.assertEqual(
            [item["approvalId"] for item in body["queue"][2:]],
            loop_ids_sorted[:18],
        )
        self.assertNotIn(
            f["approvalId"],
            [item["approvalId"] for item in body["queue"]],
        )

        # Env project-scoped approver: same maker-only queue, no claims.
        self.service.approver_subjects = parse_approver_subjects(
            "P9:alice@example.com"
        )
        status, body = self.overview(
            "P9",
            headers("alice@example.com", projects=None),
        )
        self.assertEqual(status, 200, body)
        self.assertTrue(body["access"]["canApproveMakerChecker"])
        self.assertIsNone(body["access"]["projectScopedRole"])
        self.assertEqual(len(body["queue"]), 20)
        self.assertTrue(body["queueTruncated"])
        self.assertNotIn(
            f["approvalId"],
            [item["approvalId"] for item in body["queue"]],
        )

        # Non-approver with project claims: no actionable items.
        status, body = self.overview(
            "P9",
            headers("actor:U9", projects="P9"),
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["queue"], [])
        self.assertFalse(body["queueTruncated"])
        self.assertEqual(body["projectPendingApprovals"], 25)

    def test_dev_mode_actionable_queue_and_self_approval(self):
        self.use_stack(trusted=False)
        dev_u7 = {"X-Actor": "actor:U7"}
        dev_u8 = {"X-Actor": "actor:U8"}
        dev_u9 = {"X-Actor": "actor:U9"}
        a = self.pending_correction(
            dev_u7,
            open_at=BASE,
            expires_at=BASE + timedelta(seconds=600),
            client_task_id="dev-a",
        )
        b = self.pending_correction(
            dev_u7,
            open_at=BASE + timedelta(seconds=10),
            expires_at=BASE + timedelta(seconds=700),
            maker_checker=True,
            client_task_id="dev-b",
        )
        self.clock.current = BASE + timedelta(seconds=30)
        # Creator sees own non-maker only.
        status, body = self.overview("P9", dev_u7)
        self.assertEqual(status, 200, body)
        self.assertEqual(
            [item["approvalId"] for item in body["queue"]],
            [a["approvalId"]],
        )
        # Any non-creator can decide maker-checker tasks in dev.
        for actor_headers in (dev_u8, dev_u9):
            with self.subTest(actor=actor_headers):
                status, body = self.overview("P9", actor_headers)
                self.assertEqual(status, 200, body)
                self.assertTrue(body["access"]["canApproveMakerChecker"])
                self.assertEqual(
                    [item["approvalId"] for item in body["queue"]],
                    [b["approvalId"]],
                )
                self.assertTrue(
                    body["queue"][0]["makerCheckerRequired"]
                )


class OverviewControlsAndCompatibilityTests(OverviewBase):
    def test_nodes_bounded_online_window_and_truncation(self):
        self.clock.current = BASE
        for index in range(65):
            self.service.heartbeat(
                f"N{index + 1:02d}",
                device_version="1.0",
                capabilities=[],
                current_lease={},
                last_cursor="0",
                project_id="P9",
                harness="codex",
                capability_ref="K1",
            )
        self.service.heartbeat(
            "NP10",
            device_version="1.0",
            capabilities=[],
            current_lease={},
            last_cursor="0",
            project_id="P10",
            harness="codex",
            capability_ref="K1",
        )
        status, body = self.overview("P9", self.creator_headers)
        self.assertEqual(status, 200, body)
        nodes = body["nodes"]
        self.assertEqual(nodes["total"], 65)
        self.assertEqual(nodes["online"], 65)
        self.assertEqual(nodes["offline"], 0)
        self.assertEqual(len(nodes["items"]), 64)
        self.assertTrue(nodes["truncated"])
        self.assertEqual(nodes["items"][0]["nodeId"], "N01")
        self.assertEqual(nodes["items"][-1]["nodeId"], "N64")
        self.assertEqual(
            set(nodes["items"][0]),
            {"nodeId", "online", "lastSeen", "harness"},
        )
        self.assertTrue(nodes["items"][0]["online"])
        # After the online window all become offline; counts still total.
        self.clock.current = BASE + timedelta(seconds=121)
        status, body = self.overview("P9", self.creator_headers)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["nodes"]["total"], 65)
        self.assertEqual(body["nodes"]["online"], 0)
        self.assertEqual(body["nodes"]["offline"], 65)
        self.assertTrue(body["nodes"]["truncated"])

    def test_controls_steer_takeovers_handoffs_evidence_notifications_audit(self):
        self.clock.current = BASE - timedelta(seconds=500)
        self.service.heartbeat(
            "N2",
            device_version="1.0",
            capabilities=[],
            current_lease={},
            last_cursor="0",
            project_id="P9",
            harness="claude",
            capability_ref="K1",
        )
        self.clock.current = BASE
        self.service.heartbeat(
            "N1",
            device_version="1.0",
            capabilities=[],
            current_lease={},
            last_cursor="0",
            project_id="P9",
            harness="codex",
            capability_ref="K1",
        )
        self.service.heartbeat(
            "N3",
            device_version="1.0",
            capabilities=[],
            current_lease={},
            last_cursor="0",
            project_id="P9",
            harness="codex",
            capability_ref="K1",
        )
        self.service.heartbeat(
            "N10",
            device_version="1.0",
            capabilities=[],
            current_lease={},
            last_cursor="0",
            project_id="P10",
            harness="codex",
            capability_ref="K1",
        )
        t1 = self.post_task(self.creator_headers, client_task_id="ctrl-1")
        self.claim_and_receipt(t1)
        t2 = self.post_task(self.creator_headers, client_task_id="ctrl-2")
        self.claim_and_receipt(t2)
        p10 = self.post_task(
            headers("actor:U7", projects="P10"),
            client_task_id="ctrl-p10",
            project_id="P10",
            node_id="N10",
        )
        t1_id = t1["taskId"]
        t2_id = t2["taskId"]
        created_at = iso(BASE)
        conn = sqlite3.connect(str(self.db_path))
        try:
            def command(command_id: str, task_id: str, kind: str, status: str):
                conn.execute(
                    """
                    INSERT INTO commands(
                        command_id, task_id, kind, expected_phase, status,
                        payload_digest, created_at, updated_at
                    ) VALUES (?, ?, ?, 'X', ?, 'sha256:x', ?, ?)
                    """,
                    (command_id, task_id, kind, status, created_at, created_at),
                )

            for index, status in enumerate(
                ("APPLIED", "REJECTED", "UNSUPPORTED", "UNKNOWN", "PENDING")
            ):
                command(
                    f"steer-seed-{index}",
                    t1_id if index % 2 == 0 else t2_id,
                    "STEER_RUN",
                    status,
                )
            command("export-seed-1", t1_id, "EXPORT_WORKSPACE", "APPLIED")
            command("export-seed-2", t1_id, "EXPORT_WORKSPACE", "PENDING")
            command("stop-seed-1", t2_id, "REQUEST_STOP", "PENDING")
            command("correct-seed-1", t1_id, "CORRECT", "APPLIED")
            # P10 commands must not be counted for P9.
            command("p10-export", p10["taskId"], "EXPORT_WORKSPACE", "FAILED")

            def takeover(
                takeover_id: str,
                task_id: str,
                state: str,
            ) -> None:
                conn.execute(
                    """
                    INSERT INTO takeover_requests(
                        takeover_id, task_id, from_run_id, from_epoch,
                        from_goal_version, source_node_id, target_node_id,
                        state, reason, created_at, updated_at
                    ) VALUES (?, ?, 'run-x', 1, '1', 'N1', 'N3', ?,
                              'seed', ?, ?)
                    """,
                    (takeover_id, task_id, state, created_at, created_at),
                )

            takeover("take-1", t1_id, "EXPORT_PENDING")
            takeover("take-2", t1_id, "CLAIMED")
            takeover("take-3", t2_id, "FAILED")
            takeover("take-p10", p10["taskId"], "FAILED")

            for index, task_id in enumerate((t1_id, t2_id)):
                conn.execute(
                    """
                    INSERT INTO run_handoffs(
                        handoff_id, task_id, from_run_id, from_epoch,
                        from_goal_version, to_run_id, to_epoch,
                        to_goal_version, assertion_summary_json,
                        prior_approvals_json, prior_manifest_count,
                        prior_manifest_digests_json, unresolved_effects_json,
                        handoff_digest, summary_json, created_at
                    ) VALUES (?, ?, ?, 1, '1', ?, 2, '1',
                              '{}', '[]', 0, '[]', '[]', 'sha256:h', '{}', ?)
                    """,
                    (
                        f"handoff-{index}",
                        task_id,
                        f"run-a-{index}",
                        f"run-b-{index}",
                        created_at,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO context_manifests(
                        manifest_id, run_id, task_id, goal_version,
                        manifest_json, p0_digest, manifest_digest, created_at
                    ) VALUES (?, 'run-a', ?, '1', '{}', 'sha256:p0',
                              'sha256:m', ?)
                    """,
                    (f"manifest-{index}", task_id, created_at),
                )
            for index, task_id in enumerate((t1_id, t1_id, t2_id)):
                conn.execute(
                    """
                    INSERT INTO evidence_bundles(
                        bundle_id, run_id, task_id, workspace_rev,
                        goal_version, plan_ref, bundle_ref, artifact_ref,
                        assertion_results_json, unresolved_effects_json,
                        acceptance_eligible, digest, created_at
                    ) VALUES (?, 'run-a', ?, 'W1', '1', 'S1', 'B1', 'A1',
                              '[]', '[]', 1, 'sha256:b', ?)
                    """,
                    (f"bundle-{index}", task_id, created_at),
                )
            for index, status in enumerate(
                ("PENDING", "RETRY", "SENT", "SENT", "FAILED")
            ):
                conn.execute(
                    """
                    INSERT INTO notification_deliveries(
                        delivery_id, outbox_id, event_type, task_id,
                        approval_id, target_key, status, attempts,
                        next_attempt_at, last_status, last_error,
                        created_at, updated_at, sent_at
                    ) VALUES (?, ?, 'ApprovalOpened', ?, NULL, ?, ?, 0,
                              NULL, NULL, ?, ?, ?, NULL)
                    """,
                    (
                        f"delivery-{index}",
                        index + 1,
                        t1_id,
                        "sha256:URL_MARKER",
                        status,
                        "SECRET_ERROR_MARKER",
                        created_at,
                        created_at,
                    ),
                )
            conn.execute(
                """
                INSERT INTO notification_deliveries(
                    delivery_id, outbox_id, event_type, task_id,
                    approval_id, target_key, status, attempts,
                    last_error, created_at, updated_at
                ) VALUES ('delivery-p10', 99, 'ApprovalOpened', ?, NULL,
                          'sha256:other', 'FAILED', 1, 'http 500', ?, ?)
                """,
                (p10["taskId"], created_at, created_at),
            )
            conn.commit()
        finally:
            conn.close()

        status, body = self.overview("P9", self.creator_headers)
        self.assertEqual(status, 200, body)
        # Nodes.
        self.assertEqual(body["nodes"]["total"], 3)
        self.assertEqual(body["nodes"]["online"], 2)
        self.assertEqual(body["nodes"]["offline"], 1)
        self.assertEqual(
            [item["nodeId"] for item in body["nodes"]["items"]],
            ["N1", "N2", "N3"],
        )
        self.assertEqual(
            [item["online"] for item in body["nodes"]["items"]],
            [True, False, True],
        )
        self.assertEqual(
            body["nodes"]["items"][0]["harness"],
            "codex",
        )
        self.assertEqual(
            body["nodes"]["items"][1]["harness"],
            "claude",
        )
        # Controls.
        controls = body["controls"]
        self.assertEqual(controls["commands"]["byKind"]["START_RUN"], 2)
        self.assertEqual(controls["commands"]["byKind"]["STEER_RUN"], 5)
        self.assertEqual(
            controls["commands"]["byKind"]["EXPORT_WORKSPACE"],
            2,
        )
        self.assertEqual(controls["commands"]["byKind"]["REQUEST_STOP"], 1)
        self.assertEqual(controls["commands"]["byKind"]["CORRECT"], 1)
        self.assertEqual(controls["commands"]["byKind"]["CANCEL_RUN"], 0)
        self.assertEqual(controls["commands"]["byStatus"]["APPLIED"], 5)
        self.assertEqual(controls["commands"]["byStatus"]["PENDING"], 3)
        self.assertEqual(controls["commands"]["byStatus"]["REJECTED"], 1)
        self.assertEqual(controls["commands"]["byStatus"]["UNSUPPORTED"], 1)
        self.assertEqual(controls["commands"]["byStatus"]["UNKNOWN"], 1)
        self.assertEqual(controls["commands"]["byStatus"]["EXPIRED"], 0)
        self.assertEqual(
            controls["steer"],
            {
                "total": 5,
                "APPLIED": 1,
                "REJECTED": 1,
                "UNSUPPORTED": 1,
                "UNKNOWN": 1,
            },
        )
        self.assertEqual(
            controls["takeovers"],
            {
                "total": 3,
                "byState": {
                    "EXPORT_PENDING": 1,
                    "READY": 0,
                    "CLAIMED": 1,
                    "FAILED": 1,
                },
                "failed": 1,
                "claimed": 1,
            },
        )
        self.assertEqual(controls["exports"], 2)
        self.assertEqual(controls["handoffs"], 2)
        # Notifications: five P9 deliveries; P10 excluded; no URL/error leak.
        self.assertEqual(
            body["notifications"],
            {
                "total": 5,
                "deliveriesByStatus": {
                    "PENDING": 1,
                    "RETRY": 1,
                    "SENT": 2,
                    "FAILED": 1,
                },
            },
        )
        # Evidence and audit.
        self.assertEqual(
            body["evidence"],
            {"contextManifests": 2, "evidenceBundles": 3, "handoffs": 2},
        )
        expected_outbox = self.store.query_one(
            """
            SELECT COUNT(*) AS count FROM outbox o
            JOIN tasks t ON t.task_id = o.task_id
            WHERE t.project_id = 'P9'
            """
        )["count"]
        self.assertEqual(body["audit"]["outboxEvents"], expected_outbox)
        self.assertGreater(expected_outbox, 0)
        # P10 task is not in the project totals.
        self.assertEqual(body["tasks"]["total"], 2)
        serialized = json.dumps(body, ensure_ascii=False)
        for marker in ("URL_MARKER", "SECRET_ERROR_MARKER", "sha256:URL"):
            self.assertNotIn(marker, serialized)

    def test_overview_privacy_no_instruction_boundfacts_reason_or_secrets(self):
        pending = self.pending_correction(
            self.creator_headers,
            open_at=BASE,
            expires_at=BASE + timedelta(seconds=600),
            instruction_ref="INSTRUCTION_SECRET_MARKER",
            bound_marker="BOUNDFACTS_SECRET_MARKER",
            client_task_id="privacy-pending",
        )
        self.clock.current = BASE + timedelta(seconds=10)
        status, body = self.overview("P9", self.creator_headers)
        self.assertEqual(status, 200, body)
        self.assertEqual(
            [item["approvalId"] for item in body["queue"]],
            [pending["approvalId"]],
        )
        # Add a decided approval with a reviewer reason marker and seed a
        # notification row containing URL/secret-like markers.
        decided = self.pending_correction(
            self.creator_headers,
            open_at=BASE + timedelta(seconds=20),
            expires_at=BASE + timedelta(seconds=2000),
            instruction_ref="INSTRUCTION_SECRET_MARKER_2",
            bound_marker="BOUNDFACTS_SECRET_MARKER_2",
            client_task_id="privacy-decided",
        )
        self.clock.current = BASE + timedelta(seconds=40)
        self.decide(
            decided["approval"],
            self.creator_headers,
            reason="REVIEWER_REASON_SECRET_MARKER",
            key="privacy-decision",
        )
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                INSERT INTO notification_deliveries(
                    delivery_id, outbox_id, event_type, task_id, approval_id,
                    target_key, status, attempts, last_status, last_error,
                    created_at, updated_at
                ) VALUES ('privacy-delivery', 999, 'ApprovalDecided', ?,
                          NULL, 'sha256:TARGET_SECRET_MARKER', 'FAILED', 2,
                          500, 'WEBHOOK_URL_MARKER SECRET_MARKER', ?, ?)
                """,
                (pending["taskId"], iso(BASE), iso(BASE)),
            )
            conn.commit()
        finally:
            conn.close()
        status, body = self.overview("P9", self.creator_headers)
        self.assertEqual(status, 200, body)
        serialized = json.dumps(body, ensure_ascii=False)
        for marker in (
            "INSTRUCTION_SECRET_MARKER",
            "BOUNDFACTS_SECRET_MARKER",
            "REVIEWER_REASON_SECRET_MARKER",
            "TARGET_SECRET_MARKER",
            "WEBHOOK_URL_MARKER",
            "SECRET_MARKER",
            "boundFacts",
            "instructionRef",
            "lastError",
            "targetKey",
            "reviewer",
        ):
            self.assertNotIn(marker, serialized)
        self.assertEqual(body["notifications"]["total"], 1)
        self.assertEqual(body["notifications"]["deliveriesByStatus"]["FAILED"], 1)

    def test_old_database_without_newer_tables_or_columns(self):
        old_path = Path(self.tmp.name) / "old-overview.sqlite"
        migrations = Path(__file__).resolve().parents[1] / "migrations"
        conn = sqlite3.connect(str(old_path))
        try:
            conn.execute(
                "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            for index in range(1, 8):
                migration = next(migrations.glob(f"{index:03d}_*.sql"))
                conn.executescript(migration.read_text())
                conn.execute(
                    "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                    (index, "2026-01-01T00:00:00Z"),
                )
            conn.execute(
                """
                INSERT INTO tasks(
                    task_id, project_id, creator, client_task_id,
                    goal_version, phase, rev, current_run_id,
                    created_at, updated_at
                ) VALUES ('old-task', 'P9', 'actor:U7', 'old-client', '1',
                          'HOLDING', 4, NULL, ?, ?)
                """,
                (iso(BASE), iso(BASE)),
            )
            conn.execute(
                """
                INSERT INTO approvals(
                    approval_id, task_id, run_id, kind, decision_ref,
                    task_rev, approval_rev, state, bound_digest,
                    bound_facts_json, choices_json, expires_at,
                    created_at, updated_at
                ) VALUES ('old-approval', 'old-task', 'old-run', 'CORRECTION',
                          'D1', 4, 1, 'PENDING', 'sha256:x', '{}', '[]', ?, ?, ?)
                """,
                (
                    iso(BASE + timedelta(hours=1)),
                    iso(BASE),
                    iso(BASE),
                ),
            )
            conn.execute(
                """
                INSERT INTO outbox(
                    aggregate_type, aggregate_id, event_type, payload_json,
                    status, created_at
                ) VALUES ('task', 'old-task', 'TaskCreated', '{}',
                          'PENDING', ?)
                """,
                (iso(BASE),),
            )
            conn.commit()
        finally:
            conn.close()
        old_store = SqliteStore(str(old_path), initialize=False)
        self.addCleanup(old_store.close)
        old_service = TaskService(
            old_store,
            clock=FakeClock(BASE),
            ids=SequenceIdGenerator(),
            enforce_device_scope=True,
        )
        old_app = CoordinatorApp(
            old_service,
            actor_resolver=trusted_header_actor_resolver(),
        )
        status, body = self.overview(
            "P9",
            self.creator_headers,
            app=old_app,
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["tasks"]["total"], 1)
        self.assertEqual(body["tasks"]["byPhase"]["HOLDING"], 1)
        self.assertEqual(body["tasks"]["makerCheckerRequired"], 0)
        self.assertEqual(body["tasks"]["last24h"], 1)
        self.assertEqual(body["tasks"]["last7d"], 1)
        self.assertEqual(
            body["tasks"]["scenarioUsage"],
            [
                {
                    "scenarioPackId": None,
                    "scenarioPackVersion": None,
                    "count": 1,
                }
            ],
        )
        self.assertEqual(body["approvals"]["total"], 1)
        self.assertEqual(body["approvals"]["pending"], 1)
        self.assertEqual(body["approvals"]["pendingMakerChecker"], 0)
        self.assertEqual(body["approvals"]["oldestPendingAgeSeconds"], 0.0)
        self.assertEqual(body["approvals"]["avgPendingAgeSeconds"], 0.0)
        self.assertEqual(body["queue"], [])
        self.assertEqual(body["projectPendingApprovals"], 1)
        self.assertEqual(
            body["notifications"],
            {
                "total": 0,
                "deliveriesByStatus": {
                    "PENDING": 0,
                    "RETRY": 0,
                    "SENT": 0,
                    "FAILED": 0,
                },
            },
        )
        self.assertEqual(
            body["evidence"],
            {"contextManifests": 0, "evidenceBundles": 0, "handoffs": 0},
        )
        self.assertEqual(body["controls"]["takeovers"]["total"], 0)
        self.assertEqual(body["controls"]["handoffs"], 0)
        self.assertEqual(body["controls"]["commands"]["byKind"]["START_RUN"], 0)
        self.assertEqual(body["audit"]["outboxEvents"], 1)


if __name__ == "__main__":
    unittest.main()
