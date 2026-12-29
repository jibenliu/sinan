"""Commercialization Round 2: maker-checker policy, roles, approver access."""

from __future__ import annotations

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from services.coordinator.api import CoordinatorApp
from services.coordinator.audit_export import (
    compute_bundle_digest,
    export_audit_bundle,
    verify_bundle_digest,
)
from services.coordinator.identity import (
    DEFAULT_ROLES_HEADER,
    parse_roles_header,
    trusted_header_actor_resolver,
)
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
    create_task,
    final_bound_facts,
    make_service,
    p2_request,
)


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


class RoleAndApproverConfigTests(unittest.TestCase):
    def test_roles_header_parser_contract(self):
        self.assertIsNone(parse_roles_header(None))
        self.assertEqual(parse_roles_header(""), frozenset())
        self.assertEqual(parse_roles_header("   "), frozenset())
        self.assertEqual(
            parse_roles_header("approver, P9:approver,approver"),
            frozenset({"approver", "P9:approver"}),
        )
        self.assertEqual(
            parse_roles_header('["approver", "P9:approver", "approver"]'),
            frozenset({"approver", "P9:approver"}),
        )
        self.assertEqual(
            parse_roles_header("approver,, P10:approver,"),
            frozenset({"approver", "P10:approver"}),
        )
        self.assertEqual(
            parse_roles_header("role_1,role.2,role-3,role@4,role:5,role/6,role+7,role=8"),
            frozenset(
                {
                    "role_1",
                    "role.2",
                    "role-3",
                    "role@4",
                    "role:5",
                    "role/6",
                    "role+7",
                    "role=8",
                }
            ),
        )
        max_tokens = ",".join(f"r{index}" for index in range(64))
        self.assertEqual(len(parse_roles_header(max_tokens)), 64)
        for bad in (
            "bad role",
            "approver;evil",
            "*",
            "P9:*",
            "approver\nx",
            "approver\x00",
            "x" * 65,
            "[",
            '{"approver": true}',
            '["approver", 5]',
            '["approver", null]',
            ",".join(f"r{index}" for index in range(65)),
            ",".join(["approver"] * 65),
            "a" * 4097,
            123,
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(Exception) as caught:
                    parse_roles_header(bad)
                self.assertEqual(
                    getattr(caught.exception, "code", None),
                    "INVALID_ROLES",
                )
                self.assertEqual(
                    getattr(caught.exception, "status", None),
                    400,
                )

    def test_trusted_resolver_roles_and_headers(self):
        resolver = trusted_header_actor_resolver()
        absent = resolver({"x-authenticated-subject": "alice"})
        self.assertEqual(absent.subject, "alice")
        self.assertIsNone(absent.roles)
        empty = resolver(
            {
                "x-authenticated-subject": "alice",
                "x-authenticated-roles": "",
            }
        )
        self.assertEqual(empty.roles, frozenset())
        parsed = resolver(
            {
                "x-authenticated-subject": "alice",
                "x-authenticated-projects": "P9",
                "x-authenticated-roles": "approver, P9:approver",
            }
        )
        self.assertEqual(parsed.subject, "alice")
        self.assertEqual(parsed.authorized_projects, frozenset({"P9"}))
        self.assertEqual(
            parsed.roles,
            frozenset({"approver", "P9:approver"}),
        )
        self.assertTrue(parsed.has_role("approver"))
        self.assertFalse(parsed.has_role("viewer"))
        self.assertFalse(absent.has_role("approver"))
        with self.assertRaises(Exception) as malformed:
            resolver(
                {
                    "x-authenticated-subject": "alice",
                    "x-authenticated-roles": "bad role",
                }
            )
        self.assertEqual(malformed.exception.code, "INVALID_ROLES")
        # Configurable roles header name; disabled roles parsing.
        custom = trusted_header_actor_resolver(
            roles_header_name="X-Custom-Roles"
        )
        self.assertEqual(
            custom(
                {
                    "x-authenticated-subject": "alice",
                    "x-custom-roles": "approver",
                }
            ).roles,
            frozenset({"approver"}),
        )
        self.assertIsNone(
            custom(
                {
                    "x-authenticated-subject": "alice",
                    "x-authenticated-roles": "approver",
                }
            ).roles
        )
        disabled = trusted_header_actor_resolver(roles_header_name=None)
        self.assertIsNone(
            disabled(
                {
                    "x-authenticated-subject": "alice",
                    "x-authenticated-roles": "approver",
                }
            ).roles
        )
        # API maps malformed trusted roles to 400 INVALID_ROLES.
        store, service, _ = make_service(enforce_device_scope=True)
        self.addCleanup(store.close)
        app = CoordinatorApp(service, actor_resolver=resolver)
        status, error = app.handle(
            "GET",
            "/v1/tasks",
            {
                "X-Authenticated-Subject": "alice",
                "X-Authenticated-Projects": "P9",
                "X-Authenticated-Roles": "bad role",
            },
            b"",
        )
        self.assertEqual(status, 400)
        self.assertEqual(error["code"], "INVALID_ROLES")

    def test_approver_subjects_parser_and_env_config(self):
        self.assertEqual(parse_approver_subjects(""), frozenset())
        self.assertEqual(
            parse_approver_subjects(
                "P9:alice@example.com, bob@example.com, actor:U7, P9:actor:U7"
            ),
            frozenset(
                {
                    "P9:alice@example.com",
                    "bob@example.com",
                    "actor:U7",
                    "P9:actor:U7",
                }
            ),
        )
        self.assertEqual(
            parse_approver_subjects(
                ["P9:alice@example.com", " P9:alice@example.com "]
            ),
            frozenset({"P9:alice@example.com"}),
        )
        for bad in (
            "P9:",
            ":alice",
            "P9:alice@example.com,*",
            "P9:alice@example.com, bad subject",
            "bad project:alice",
            "P9:alice;evil",
            "P9:" + "x" * 255,
            ["P9:alice@example.com", 5],
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    parse_approver_subjects(bad)
        with mock.patch.dict(
            os.environ,
            {"AC_APPROVER_SUBJECTS": "P9:alice@example.com,bob@example.com"},
        ):
            store = SqliteStore(":memory:")
            self.addCleanup(store.close)
            service = TaskService(store)
            self.assertEqual(
                service.approver_subjects,
                frozenset({"P9:alice@example.com", "bob@example.com"}),
            )
        with mock.patch.dict(
            os.environ,
            {"AC_APPROVER_SUBJECTS": "bad subject"},
        ):
            store = SqliteStore(":memory:")
            self.addCleanup(store.close)
            with self.assertRaises(ValueError):
                TaskService(store)
        store, service, _ = make_service()
        self.addCleanup(store.close)
        self.assertEqual(service.approver_subjects, frozenset())

    def test_scenario_pack_maker_checker_policy_values(self):
        store, service, _ = make_service()
        self.addCleanup(store.close)
        app = CoordinatorApp(service)
        status, listing = app.handle(
            "GET",
            "/v1/scenario-packs",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200)
        by_id = {pack["id"]: pack for pack in listing["packs"]}
        self.assertTrue(by_id["controlled-fix"]["approvalPolicy"]["makerChecker"])
        self.assertFalse(
            by_id["frontend-change"]["approvalPolicy"]["makerChecker"]
        )
        self.assertFalse(
            by_id["read-only-query"]["approvalPolicy"]["makerChecker"]
        )
        for pack in listing["packs"]:
            self.assertEqual(
                pack["approvalPolicy"],
                {
                    "correction": "required",
                    "final": "required",
                    "makerChecker": pack["id"]
                    in {"controlled-fix", "dual-approval"},
                    "requiredApprovals": (
                        2 if pack["id"] == "dual-approval" else 1
                    ),
                },
            )


class MakerCheckerPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        store, service, clock = make_service()
        self.addCleanup(store.close)
        self.store = store
        self.service = service
        self.clock = clock
        self.app = CoordinatorApp(service)
        self.counter = 0

    def next_key(self, prefix: str) -> str:
        self.counter += 1
        return f"{prefix}-{self.counter}"

    def post_task(
        self,
        *,
        key: str | None = None,
        client_task_id: str | None = None,
        **overrides,
    ):
        body = copy.deepcopy(p2_request())
        if client_task_id is None:
            client_task_id = f"mc-task-{self.counter}"
            self.counter += 1
        body["clientTaskId"] = client_task_id
        body.update(overrides)
        return self.app.handle(
            "POST",
            "/v1/tasks",
            {
                "X-Actor": "actor:U7",
                "Idempotency-Key": key or f"mc-key-{self.counter}",
            },
            json.dumps(body).encode(),
        )

    def test_task_creation_policy_matrix_q1_list_outbox(self):
        # Default custom task: makerChecker false.
        status, created = self.post_task(key="mc-default")
        self.assertEqual(status, 201, created)
        status, task = self.app.handle(
            "GET",
            f"/v1/tasks/{created['taskId']}",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            task["approvalPolicy"],
            {
                "correction": "required",
                "final": "required",
                "makerChecker": False,
                "requiredApprovals": 1,
            },
        )
        self.assertEqual(task["creator"], "actor:U7")
        status, listing = self.app.handle(
            "GET", "/v1/tasks", {"X-Actor": "actor:U7"}, b""
        )
        self.assertEqual(status, 200)
        self.assertFalse(listing["items"][0]["makerCheckerRequired"])
        event = self.store.query_one(
            "SELECT payload_json FROM outbox WHERE event_type='TaskCreated' "
            f"AND task_id='{created['taskId']}'"
        )
        payload = json.loads(event["payload_json"])
        self.assertFalse(payload["makerCheckerRequired"])
        self.assertFalse(payload["approvalPolicy"]["makerChecker"])

        # Explicit true / false on custom tasks.
        status, true_created = self.post_task(
            key="mc-explicit-true",
            approvalPolicy={"makerChecker": True},
        )
        self.assertEqual(status, 201, true_created)
        status, true_task = self.app.handle(
            "GET",
            f"/v1/tasks/{true_created['taskId']}",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertTrue(true_task["approvalPolicy"]["makerChecker"])
        status, false_created = self.post_task(
            key="mc-explicit-false",
            approvalPolicy={"makerChecker": False},
        )
        self.assertEqual(status, 201, false_created)
        status, false_task = self.app.handle(
            "GET",
            f"/v1/tasks/{false_created['taskId']}",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertFalse(false_task["approvalPolicy"]["makerChecker"])
        status, listing = self.app.handle(
            "GET", "/v1/tasks?limit=10", {"X-Actor": "actor:U7"}, b""
        )
        flags = {
            item["taskId"]: item["makerCheckerRequired"]
            for item in listing["items"]
        }
        self.assertTrue(flags[true_created["taskId"]])
        self.assertFalse(flags[false_created["taskId"]])

        # Scenario packs drive policy; matching override accepted.
        status, pack_true = self.post_task(
            key="mc-pack-true",
            scenarioPackId="controlled-fix",
            approvalPolicy={"makerChecker": True},
        )
        self.assertEqual(status, 201, pack_true)
        status, pack_task = self.app.handle(
            "GET",
            f"/v1/tasks/{pack_true['taskId']}",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertTrue(pack_task["approvalPolicy"]["makerChecker"])
        status, pack_false = self.post_task(
            key="mc-pack-false",
            scenarioPackId="frontend-change",
            approvalPolicy={"makerChecker": False},
        )
        self.assertEqual(status, 201, pack_false)
        status, pack_false_task = self.app.handle(
            "GET",
            f"/v1/tasks/{pack_false['taskId']}",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertFalse(pack_false_task["approvalPolicy"]["makerChecker"])
        # Omitted override uses pack policy.
        status, pack_default = self.post_task(
            key="mc-pack-default",
            scenarioPackId="controlled-fix",
        )
        self.assertEqual(status, 201, pack_default)
        status, pack_default_task = self.app.handle(
            "GET",
            f"/v1/tasks/{pack_default['taskId']}",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertTrue(pack_default_task["approvalPolicy"]["makerChecker"])

    def test_task_creation_policy_validation_and_conflicts(self):
        invalid_shapes = [
            "yes",
            [],
            {},
            {"makerChecker": "true"},
            {"makerChecker": 1},
            {"makerChecker": None},
            {"makerChecker": True, "extra": 1},
            {"correction": "required", "makerChecker": True},
        ]
        for index, policy in enumerate(invalid_shapes):
            with self.subTest(policy=policy):
                status, error = self.post_task(
                    key=f"mc-bad-policy-{index}",
                    approvalPolicy=policy,
                )
                self.assertEqual(status, 400, error)
                self.assertEqual(error["code"], "INVALID_REQUEST")
        # Explicit JSON null is not a strict approvalPolicy object.
        body = copy.deepcopy(p2_request())
        body["clientTaskId"] = "mc-null-policy"
        body["approvalPolicy"] = None
        status, error = self.app.handle(
            "POST",
            "/v1/tasks",
            {"X-Actor": "actor:U7", "Idempotency-Key": "mc-null-policy"},
            json.dumps(body).encode(),
        )
        self.assertEqual(status, 400, error)
        self.assertEqual(error["code"], "INVALID_REQUEST")
        before = self.store.query_one(
            "SELECT COUNT(*) AS count FROM tasks"
        )["count"]
        self.assertEqual(before, 0)

        conflicts = [
            ("controlled-fix", False),
            ("frontend-change", True),
            ("read-only-query", True),
        ]
        for index, (pack_id, requested) in enumerate(conflicts):
            with self.subTest(pack=pack_id):
                status, error = self.post_task(
                    key=f"mc-conflict-{index}",
                    scenarioPackId=pack_id,
                    approvalPolicy={"makerChecker": requested},
                )
                self.assertEqual(status, 409, error)
                self.assertEqual(error["code"], "APPROVAL_POLICY_CONFLICT")
                self.assertIn(pack_id, error["message"])
                self.assertIn(
                    f"makerChecker={str(requested).lower()}",
                    error["message"],
                )
        self.assertEqual(
            self.store.query_one("SELECT COUNT(*) AS count FROM tasks")[
                "count"
            ],
            0,
        )

    def test_policy_in_idempotency_digest(self):
        # Omitted custom policy (effective false) and explicit false share the
        # same effective policy: same key/body replays.
        client = "mc-idem-default-client"
        status, created = self.post_task(
            key="mc-idem-default",
            client_task_id=client,
        )
        self.assertEqual(status, 201, created)
        status, replay = self.post_task(
            key="mc-idem-default",
            client_task_id=client,
        )
        self.assertEqual(status, 201)
        self.assertEqual(replay, created)
        # Same key with makerChecker true -> KEY_REUSED.
        status, error = self.post_task(
            key="mc-idem-default",
            client_task_id=client,
            approvalPolicy={"makerChecker": True},
        )
        self.assertEqual(status, 409)
        self.assertEqual(error["code"], "KEY_REUSED")
        # Matching explicit false also replays (effective policy digest).
        status, replay_false = self.post_task(
            key="mc-idem-default",
            client_task_id=client,
            approvalPolicy={"makerChecker": False},
        )
        self.assertEqual(status, 201)
        self.assertEqual(replay_false, created)
        # Explicit true task replay; changed policy key reuse.
        true_client = "mc-idem-true-client"
        status, true_created = self.post_task(
            key="mc-idem-true",
            client_task_id=true_client,
            approvalPolicy={"makerChecker": True},
        )
        self.assertEqual(status, 201)
        status, true_replay = self.post_task(
            key="mc-idem-true",
            client_task_id=true_client,
            approvalPolicy={"makerChecker": True},
        )
        self.assertEqual(status, 201)
        self.assertEqual(true_replay, true_created)
        status, error = self.post_task(
            key="mc-idem-true",
            client_task_id=true_client,
            approvalPolicy={"makerChecker": False},
        )
        self.assertEqual(status, 409)
        self.assertEqual(error["code"], "KEY_REUSED")
        # Scenario pack policy is part of the digest: same key changed pack
        # (even both non-maker) -> KEY_REUSED.
        pack_client = "mc-idem-pack-client"
        status, frontend = self.post_task(
            key="mc-idem-pack",
            client_task_id=pack_client,
            scenarioPackId="frontend-change",
        )
        self.assertEqual(status, 201, frontend)
        status, error = self.post_task(
            key="mc-idem-pack",
            client_task_id=pack_client,
            scenarioPackId="read-only-query",
        )
        self.assertEqual(status, 409)
        self.assertEqual(error["code"], "KEY_REUSED")
        # Same key pack vs custom true -> KEY_REUSED.
        status, error = self.post_task(
            key="mc-idem-pack",
            client_task_id=pack_client,
            approvalPolicy={"makerChecker": True},
        )
        self.assertEqual(status, 409)
        self.assertEqual(error["code"], "KEY_REUSED")

    def test_p3_preserves_policy_and_migration_015(self):
        # Drive a maker-checker task to HOLDING and revise the goal.
        status, created = self.post_task(
            key="mc-p3",
            approvalPolicy={"makerChecker": True},
        )
        self.assertEqual(status, 201)
        task_id = created["taskId"]
        claim = self.service.claim_command(
            created["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        self.service.submit_receipt(
            created["commandId"],
            run_id=claim.run_id,
            epoch=claim.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        self.service.hold_task(
            task_id,
            expected_rev=3,
            actor="actor:U7",
            idempotency_key="mc-p3-hold",
        )
        goal = copy.deepcopy(p2_request()["goal"])
        status, revised = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/goals",
            {"X-Actor": "actor:U7", "Idempotency-Key": "mc-p3-revise"},
            json.dumps(
                {
                    "expectedTaskRev": "4",
                    "parentGoalVersion": "1",
                    "goal": goal,
                    "reason": "keep maker-checker policy",
                }
            ).encode(),
        )
        self.assertEqual(status, 202, revised)
        status, task = self.app.handle(
            "GET", f"/v1/tasks/{task_id}", {"X-Actor": "actor:U7"}, b""
        )
        self.assertEqual(status, 200)
        self.assertEqual(task["goalVersion"], "2")
        self.assertTrue(task["approvalPolicy"]["makerChecker"])
        self.assertEqual(task["approvalPolicy"]["correction"], "required")
        self.assertEqual(task["approvalPolicy"]["final"], "required")
        status, listing = self.app.handle(
            "GET", "/v1/tasks", {"X-Actor": "actor:U7"}, b""
        )
        item = next(
            item for item in listing["items"] if item["taskId"] == task_id
        )
        self.assertTrue(item["makerCheckerRequired"])

        columns = {
            row["name"]
            for row in self.store.query_all("PRAGMA table_info(tasks)")
        }
        self.assertIn("maker_checker_required", columns)
        self.assertEqual(
            self.store.query_one(
                "SELECT version FROM schema_migrations WHERE version = 15"
            )["version"],
            15,
        )
        column = next(
            row
            for row in self.store.query_all("PRAGMA table_info(tasks)")
            if row["name"] == "maker_checker_required"
        )
        self.assertEqual(column["dflt_value"], "0")
        # Upgrade an existing 001-014 database with a pre-existing task row.
        import sqlite3

        migrations = Path(__file__).resolve().parents[1] / "migrations"
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "old.sqlite"
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            for index in range(1, 15):
                migration = next(migrations.glob(f"{index:03d}_*.sql"))
                conn.executescript(migration.read_text())
                conn.execute(
                    "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                    (index, "2026-01-01T00:00:00Z"),
                )
            conn.execute(
                """
                INSERT INTO tasks(
                    task_id, project_id, creator, client_task_id, goal_version,
                    phase, rev, current_run_id, created_at, updated_at
                ) VALUES ('old-task', 'P9', 'actor:U7', 'old-client', '1',
                          'QUEUED', 1, NULL, '2026-01-01T00:00:00Z',
                          '2026-01-01T00:00:00Z')
                """
            )
            conn.commit()
            conn.close()
            upgraded = SqliteStore(str(db_path))
            self.addCleanup(upgraded.close)
            self.assertIn(
                "maker_checker_required",
                {
                    row["name"]
                    for row in upgraded.query_all("PRAGMA table_info(tasks)")
                },
            )
            old_row = upgraded.query_one(
                "SELECT maker_checker_required FROM tasks WHERE task_id='old-task'"
            )
            self.assertEqual(old_row["maker_checker_required"], 0)
            self.assertEqual(
                upgraded.query_one(
                    "SELECT version FROM schema_migrations WHERE version = 15"
                )["version"],
                15,
            )
            upgraded_service = TaskService(
                upgraded,
                clock=FakeClock(),
                ids=SequenceIdGenerator(),
            )
            old_task = upgraded_service.get_task(
                "old-task",
                principal=Principal("actor:U7", None),
            )
            self.assertEqual(
                old_task["approvalPolicy"],
                {
                    "correction": "required",
                    "final": "required",
                    "makerChecker": False,
                    "requiredApprovals": 1,
                },
            )
            old_page = upgraded_service.list_tasks(
                principal=Principal("actor:U7", None)
            )
            self.assertFalse(old_page["items"][0]["makerCheckerRequired"])


class MakerCheckerApprovalTests(unittest.TestCase):
    def setUp(self) -> None:
        store, service, clock = make_service(enforce_device_scope=True)
        self.addCleanup(store.close)
        self.store = store
        self.service = service
        self.clock = clock
        self.app = CoordinatorApp(
            service,
            actor_resolver=trusted_header_actor_resolver(),
        )
        self.counter = 0
        self.creator_headers = headers("actor:U7", projects="P9")
        self.approver_headers = headers(
            "actor:U8",
            projects="P9",
            roles="approver",
        )
        self._last_claim = None

    def next_key(self, prefix: str) -> str:
        self.counter += 1
        return f"{prefix}-{self.counter}"

    def set_approvers(self, value: str) -> None:
        self.service.approver_subjects = parse_approver_subjects(value)

    def post_task_api(
        self,
        actor_headers: dict[str, str],
        *,
        approval_policy: dict | None = None,
        scenario_pack_id: str | None = None,
        client_task_id: str | None = None,
        key: str | None = None,
    ):
        body = copy.deepcopy(p2_request())
        body["clientTaskId"] = client_task_id or self.next_key("mc-client")
        if approval_policy is not None:
            body["approvalPolicy"] = approval_policy
        if scenario_pack_id is not None:
            body["scenarioPackId"] = scenario_pack_id
        request_headers = {
            **actor_headers,
            "Idempotency-Key": key or self.next_key("mc-create"),
        }
        return self.app.handle(
            "POST",
            "/v1/tasks",
            request_headers,
            json.dumps(body).encode(),
        )

    def drive_to_correction(
        self,
        created: dict,
        creator_headers: dict[str, str],
    ):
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
            {
                **creator_headers,
                "Idempotency-Key": self.next_key("hold"),
            },
            json.dumps(
                {
                    "expectedTaskRev": "3",
                    "reason": "hold for maker-checker approval",
                }
            ).encode(),
        )
        self.assertEqual(status, 200, held)
        self.assertEqual(held["rev"], "4")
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
            idempotency_key=self.next_key("open-approval"),
        )
        self._last_claim = claim
        return claim, approval

    def decide_api(
        self,
        approval: dict,
        actor_headers: dict[str, str],
        *,
        choice: str = "CORRECT",
        key: str | None = None,
        expected_task_rev: str = "5",
        expected_approval_rev: str = "1",
    ):
        request_headers = {
            **actor_headers,
            "Idempotency-Key": key or self.next_key("decision"),
        }
        return self.app.handle(
            "POST",
            f"/v1/approvals/{approval['approvalId']}/decisions",
            request_headers,
            json.dumps(
                {
                    "choice": choice,
                    "expectedTaskRev": expected_task_rev,
                    "expectedApprovalRev": expected_approval_rev,
                    "boundDigest": approval["boundDigest"],
                    "reason": "maker-checker decision",
                }
            ).encode(),
        )

    def make_task_with_approval(
        self,
        *,
        approval_policy: dict | None = None,
        scenario_pack_id: str | None = None,
        creator_headers: dict[str, str] | None = None,
    ):
        creator = creator_headers or self.creator_headers
        status, created = self.post_task_api(
            creator,
            approval_policy=approval_policy,
            scenario_pack_id=scenario_pack_id,
        )
        self.assertEqual(status, 201, created)
        claim, approval = self.drive_to_correction(created, creator)
        return created, claim, approval

    def test_a3_self_unauthorized_and_authorized_approvers(self):
        # Self-approval is forbidden even when the creator has approver roles.
        creator_approver = headers(
            "actor:U7",
            projects="P9",
            roles="approver",
        )
        created, claim, approval = self.make_task_with_approval(
            approval_policy={"makerChecker": True},
            creator_headers=creator_approver,
        )
        status, error = self.decide_api(approval, creator_approver)
        self.assertEqual(status, 403, error)
        self.assertEqual(error["code"], "SELF_APPROVAL_FORBIDDEN")
        self.assertIn("maker-checker", error["message"])
        # Unauthorized non-creators fail closed.
        for actor_headers in (
            headers("actor:U9", projects="P9"),
            headers("actor:U9", projects="P9", roles="viewer"),
            headers("actor:U10", projects="P10", roles="approver"),
            headers("actor:U10", projects=None, roles="approver"),
        ):
            with self.subTest(actor_headers=actor_headers):
                status, error = self.decide_api(approval, actor_headers)
                self.assertEqual(status, 403, error)
                self.assertEqual(error["code"], "APPROVER_NOT_AUTHORIZED")
        status, error = self.decide_api(
            approval,
            headers("actor:U8", projects="P9", roles="bad role"),
        )
        self.assertEqual(status, 400)
        self.assertEqual(error["code"], "INVALID_ROLES")
        # Approval is still pending after rejected attempts.
        view = self.service.get_approval(approval["approvalId"])
        self.assertEqual(view["state"], "PENDING")
        self.assertIsNone(view["actor"])

        # Global approver role with project claims decides; actor/decidedBy
        # and the ApprovalDecided event record the approver.
        status, decision = self.decide_api(
            approval,
            self.approver_headers,
            key="mc-global-decision",
        )
        self.assertEqual(status, 200, decision)
        self.assertEqual(decision["taskPhase"], "CORRECTING")
        self.assertEqual(decision["approvalState"], "DECIDED")
        view = self.service.get_approval(approval["approvalId"])
        self.assertEqual(view["actor"], "actor:U8")
        self.assertEqual(view["decidedBy"], "actor:U8")
        event = self.store.query_one(
            "SELECT payload_json FROM outbox WHERE event_type='ApprovalDecided' "
            "AND task_id = ?",
            (created["taskId"],),
        )
        self.assertEqual(json.loads(event["payload_json"])["actor"], "actor:U8")
        status, task = self.app.handle(
            "GET",
            f"/v1/tasks/{created['taskId']}",
            self.creator_headers,
            b"",
        )
        self.assertTrue(task["approvalPolicy"]["makerChecker"])
        # Replay with same approver/key is cached; another actor -> KEY_REUSED.
        status, replay = self.decide_api(
            approval,
            self.approver_headers,
            key="mc-global-decision",
        )
        self.assertEqual(status, 200)
        self.assertEqual(replay, decision)
        status, error = self.decide_api(
            approval,
            headers("actor:U11", projects=None, roles="P9:approver"),
            key="mc-global-decision",
        )
        self.assertEqual(status, 409)
        self.assertEqual(error["code"], "KEY_REUSED")

        # Project-specific role implies approver authority for P9 without
        # project claims.
        project_role_headers = headers(
            "actor:U11",
            projects=None,
            roles="P9:approver",
        )
        _, _, project_approval = self.make_task_with_approval(
            approval_policy={"makerChecker": True},
        )
        status, decision = self.decide_api(
            project_approval,
            project_role_headers,
        )
        self.assertEqual(status, 200, decision)
        self.assertEqual(
            self.service.get_approval(project_approval["approvalId"])["actor"],
            "actor:U11",
        )

        # Env allowlist: project:subject implies project access.
        self.set_approvers("P9:alice@example.com")
        _, _, env_project_approval = self.make_task_with_approval(
            approval_policy={"makerChecker": True},
        )
        status, decision = self.decide_api(
            env_project_approval,
            headers("alice@example.com", projects=None),
        )
        self.assertEqual(status, 200, decision)
        # Env allowlist: bare subject requires project claims/device scope.
        self.set_approvers("bob@example.com")
        _, _, env_bare_approval = self.make_task_with_approval(
            approval_policy={"makerChecker": True},
        )
        status, decision = self.decide_api(
            env_bare_approval,
            headers("bob@example.com", projects="P9"),
        )
        self.assertEqual(status, 200, decision)
        _, _, env_bare_denied_approval = self.make_task_with_approval(
            approval_policy={"makerChecker": True},
        )
        status, error = self.decide_api(
            env_bare_denied_approval,
            headers("bob@example.com", projects=None),
        )
        self.assertEqual(status, 403, error)
        self.assertEqual(error["code"], "APPROVER_NOT_AUTHORIZED")
        # A present-but-empty roles header fails closed and does not fall back
        # to the env allowlist.
        status, error = self.decide_api(
            env_bare_denied_approval,
            headers("bob@example.com", projects="P9", roles=""),
        )
        self.assertEqual(status, 403, error)
        self.assertEqual(error["code"], "APPROVER_NOT_AUTHORIZED")
        # Env allowlist ignores unrelated subjects.
        status, error = self.decide_api(
            env_bare_denied_approval,
            headers("carol@example.com", projects="P9"),
        )
        self.assertEqual(status, 403)
        self.assertEqual(error["code"], "APPROVER_NOT_AUTHORIZED")
        # Bare subject with a colon (actor:U9) and project-scoped colon
        # subject (P9:actor:U10) are matched as exact entries.
        self.set_approvers("actor:U9,P9:actor:U10")
        _, _, colon_bare_approval = self.make_task_with_approval(
            approval_policy={"makerChecker": True},
        )
        status, decision = self.decide_api(
            colon_bare_approval,
            headers("actor:U9", projects="P9"),
        )
        self.assertEqual(status, 200, decision)
        _, _, colon_project_approval = self.make_task_with_approval(
            approval_policy={"makerChecker": True},
        )
        status, decision = self.decide_api(
            colon_project_approval,
            headers("actor:U10", projects=None),
        )
        self.assertEqual(status, 200, decision)

    def test_device_scope_for_global_role_and_bare_env(self):
        def bind(owner: str, key: str) -> None:
            pairing = self.service.create_pairing(
                project_id="P9",
                desktop_identity=f"desktop-{key}",
                expires_in="10m",
                idempotency_key=f"pair-{key}",
            )
            self.service.confirm_pairing(
                pairing["pairingId"],
                ticket=pairing["ticket"],
                mobile_identity=owner,
                confirmation={"scope": {"projectId": "P9"}},
                idempotency_key=f"confirm-{key}",
            )

        # Global approver role with an active device binding (no claims).
        bind("actor:U8", "u8")
        _, _, approval = self.make_task_with_approval(
            approval_policy={"makerChecker": True},
        )
        status, decision = self.decide_api(
            approval,
            headers("actor:U8", projects=None, roles="approver"),
        )
        self.assertEqual(status, 200, decision)
        # Bare env subject with an active device binding.
        self.set_approvers("bob@example.com")
        bind("bob@example.com", "bob")
        _, _, bare_approval = self.make_task_with_approval(
            approval_policy={"makerChecker": True},
        )
        status, decision = self.decide_api(
            bare_approval,
            headers("bob@example.com", projects=None),
        )
        self.assertEqual(status, 200, decision)
        # No binding and no claims -> not authorized.
        self.set_approvers("carol@example.com")
        _, _, denied_approval = self.make_task_with_approval(
            approval_policy={"makerChecker": True},
        )
        status, error = self.decide_api(
            denied_approval,
            headers("carol@example.com", projects=None),
        )
        self.assertEqual(status, 403, error)
        self.assertEqual(error["code"], "APPROVER_NOT_AUTHORIZED")

    def test_non_maker_tasks_keep_creator_only_f25(self):
        # Custom default and scenario non-maker task: approver is still denied;
        # creator decides normally.
        for index, scenario_pack_id in enumerate((None, "frontend-change")):
            with self.subTest(scenario_pack_id=scenario_pack_id):
                created, _, approval = self.make_task_with_approval(
                    scenario_pack_id=scenario_pack_id,
                )
                status, error = self.decide_api(approval, self.approver_headers)
                self.assertEqual(status, 403, error)
                self.assertEqual(error["code"], "FORBIDDEN")
                self.assertIn(
                    "managed Harness session belongs to another subject",
                    error["message"],
                )
                status, decision = self.decide_api(
                    approval,
                    self.creator_headers,
                    key=f"non-maker-creator-{index}",
                )
                self.assertEqual(status, 200, decision)
                self.assertEqual(decision["taskPhase"], "CORRECTING")

    def test_maker_final_approval_self_and_approver(self):
        status, created = self.post_task_api(
            self.creator_headers,
            approval_policy={"makerChecker": True},
        )
        self.assertEqual(status, 201, created)
        task_id = created["taskId"]
        status, claim = self.app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/claim",
            {"Idempotency-Key": self.next_key("final-claim")},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200, claim)
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE tasks SET phase = 'AWAITING_ACCEPTANCE', rev = 9 "
                "WHERE task_id = ?",
                (task_id,),
            )
        expires_at = "2026-12-22T09:15:00Z"
        approval = self.service.open_approval(
            run_id=claim["runId"],
            kind="FINAL",
            decision_ref="B1",
            expected_task_rev=9,
            bound_facts=final_bound_facts(
                claim["runId"],
                task_id=task_id,
                expires_at=expires_at,
            ),
            choices=["ACCEPT", "RETURN"],
            expires_at=expires_at,
            idempotency_key=self.next_key("open-final"),
        )
        status, error = self.decide_api(
            approval,
            self.creator_headers,
            choice="ACCEPT",
            expected_task_rev="9",
        )
        self.assertEqual(status, 403)
        self.assertEqual(error["code"], "SELF_APPROVAL_FORBIDDEN")
        status, decision = self.decide_api(
            approval,
            self.approver_headers,
            choice="ACCEPT",
            expected_task_rev="9",
        )
        self.assertEqual(status, 200, decision)
        self.assertEqual(decision["taskPhase"], "DONE")
        view = self.service.get_approval(approval["approvalId"])
        self.assertEqual(view["actor"], "actor:U8")
        self.assertEqual(view["decidedBy"], "actor:U8")

    def test_approver_read_list_events_q6_only_for_maker_tasks(self):
        status, maker = self.post_task_api(
            self.creator_headers,
            approval_policy={"makerChecker": True},
            client_task_id="mc-read-maker",
        )
        self.assertEqual(status, 201, maker)
        status, non_maker = self.post_task_api(
            self.creator_headers,
            client_task_id="mc-read-nonmaker",
        )
        self.assertEqual(status, 201, non_maker)
        status, own = self.post_task_api(
            self.approver_headers,
            client_task_id="mc-read-own",
        )
        self.assertEqual(status, 201, own)
        maker_id = maker["taskId"]
        non_maker_id = non_maker["taskId"]
        own_id = own["taskId"]

        # Global approver U8 (claims P9) can read only the maker-checker task.
        status, task = self.app.handle(
            "GET", f"/v1/tasks/{maker_id}", self.approver_headers, b""
        )
        self.assertEqual(status, 200, task)
        for method_path in (
            f"/v1/tasks/{maker_id}/events",
            f"/v1/tasks/{maker_id}/context-manifests",
        ):
            status, body = self.app.handle(
                "GET", method_path, self.approver_headers, b""
            )
            self.assertEqual(status, 200, (method_path, body))
        for path in (
            f"/v1/tasks/{non_maker_id}",
            f"/v1/tasks/{non_maker_id}/events",
            f"/v1/tasks/{non_maker_id}/context-manifests",
        ):
            status, error = self.app.handle(
                "GET", path, self.approver_headers, b""
            )
            self.assertEqual(status, 403, (path, error))
            self.assertEqual(error["code"], "FORBIDDEN")

        status, page = self.app.handle(
            "GET", "/v1/tasks", self.approver_headers, b""
        )
        self.assertEqual(status, 200, page)
        self.assertEqual(
            [item["taskId"] for item in page["items"]],
            [own_id, maker_id],
        )
        for query, expected in (
            ("?creator=actor:U7", [maker_id]),
            ("?creator=actor:U8", [own_id]),
            ("?projectId=P9", [own_id, maker_id]),
        ):
            status, page = self.app.handle(
                "GET",
                f"/v1/tasks{query}",
                self.approver_headers,
                b"",
            )
            self.assertEqual(status, 200, (query, page))
            self.assertEqual(
                [item["taskId"] for item in page["items"]],
                expected,
                query,
            )
        status, denied = self.app.handle(
            "GET",
            "/v1/tasks?projectId=P10",
            self.approver_headers,
            b"",
        )
        self.assertEqual(status, 403)
        self.assertEqual(denied["code"], "FORBIDDEN")

        # Non-approver U9 (claims P9) sees no tasks of others.
        u9 = headers("actor:U9", projects="P9")
        status, page = self.app.handle("GET", "/v1/tasks", u9, b"")
        self.assertEqual(status, 200)
        self.assertEqual(page["items"], [])
        for path in (
            f"/v1/tasks/{maker_id}",
            f"/v1/tasks/{maker_id}/events",
            f"/v1/tasks/{maker_id}/context-manifests",
        ):
            status, error = self.app.handle("GET", path, u9, b"")
            self.assertEqual(status, 403, (path, error))
        status, error = self.app.handle(
            "GET", "/v1/tasks?creator=actor:U7", u9, b""
        )
        self.assertEqual(status, 403)
        self.assertEqual(error["code"], "FORBIDDEN")

        # Project-specific approver role without claims reads maker tasks in P9.
        u11 = headers("actor:U11", projects=None, roles="P9:approver")
        status, task = self.app.handle(
            "GET", f"/v1/tasks/{maker_id}", u11, b""
        )
        self.assertEqual(status, 200, task)
        status, error = self.app.handle(
            "GET", f"/v1/tasks/{non_maker_id}", u11, b""
        )
        self.assertEqual(status, 403)
        status, page = self.app.handle("GET", "/v1/tasks", u11, b"")
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["taskId"] for item in page["items"]],
            [maker_id],
        )
        status, page = self.app.handle(
            "GET", "/v1/tasks?creator=actor:U7", u11, b""
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["taskId"] for item in page["items"]],
            [maker_id],
        )
        status, page = self.app.handle(
            "GET", "/v1/tasks?creator=actor:U8", u11, b""
        )
        self.assertEqual(status, 200)
        self.assertEqual(page["items"], [])
        status, error = self.app.handle(
            "GET", f"/v1/tasks/{own_id}", u11, b""
        )
        self.assertEqual(status, 403)

        # Env project-scoped approver reads maker tasks without claims.
        self.set_approvers("P9:alice@example.com")
        alice = headers("alice@example.com", projects=None)
        status, task = self.app.handle(
            "GET", f"/v1/tasks/{maker_id}", alice, b""
        )
        self.assertEqual(status, 200, task)
        status, page = self.app.handle("GET", "/v1/tasks", alice, b"")
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["taskId"] for item in page["items"]],
            [maker_id],
        )
        status, error = self.app.handle(
            "GET", f"/v1/tasks/{non_maker_id}", alice, b""
        )
        self.assertEqual(status, 403)

        # Global approver in another project cannot read or list P9 tasks.
        u10 = headers("actor:U10", projects="P10", roles="approver")
        status, error = self.app.handle(
            "GET", f"/v1/tasks/{maker_id}", u10, b""
        )
        self.assertEqual(status, 403)
        status, page = self.app.handle("GET", "/v1/tasks", u10, b"")
        self.assertEqual(status, 200)
        self.assertEqual(page["items"], [])
        # Creator still reads own tasks normally.
        status, task = self.app.handle(
            "GET", f"/v1/tasks/{non_maker_id}", self.creator_headers, b""
        )
        self.assertEqual(status, 200)
        status, events = self.app.handle(
            "GET",
            f"/v1/tasks/{maker_id}/events",
            self.creator_headers,
            b"",
        )
        self.assertEqual(status, 200)

    def test_approver_cannot_p3_p4_hold_or_takeover(self):
        created, claim, approval = self.make_task_with_approval(
            approval_policy={"makerChecker": True},
        )
        task_id = created["taskId"]
        goal = copy.deepcopy(p2_request()["goal"])
        status, error = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/goals",
            {
                **self.approver_headers,
                "Idempotency-Key": "mc-approver-p3",
            },
            json.dumps(
                {
                    "expectedTaskRev": "5",
                    "parentGoalVersion": "1",
                    "goal": goal,
                    "reason": "approver must not revise",
                }
            ).encode(),
        )
        self.assertEqual(status, 403, error)
        self.assertEqual(error["code"], "FORBIDDEN")
        status, error = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/hold",
            {
                **self.approver_headers,
                "Idempotency-Key": "mc-approver-hold",
            },
            json.dumps(
                {
                    "expectedTaskRev": "5",
                    "reason": "approver must not hold",
                }
            ).encode(),
        )
        self.assertEqual(status, 403, error)
        for kind in ("REQUEST_STOP", "STEER_RUN"):
            with self.subTest(kind=kind):
                payload = {
                    "expectedTaskRev": "5",
                    "runId": claim["runId"],
                    "epoch": claim["epoch"],
                    "kind": kind,
                    "reason": "approver must not control",
                }
                if kind == "STEER_RUN":
                    payload["instruction"] = "steer attempt"
                status, error = self.app.handle(
                    "POST",
                    f"/v1/tasks/{task_id}/commands",
                    {
                        **self.approver_headers,
                        "Idempotency-Key": f"mc-approver-{kind}",
                    },
                    json.dumps(payload).encode(),
                )
                self.assertEqual(status, 403, error)
                self.assertEqual(error["code"], "FORBIDDEN")
        status, error = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/takeover",
            {
                **self.approver_headers,
                "Idempotency-Key": "mc-approver-takeover",
            },
            json.dumps(
                {
                    "expectedTaskRev": "5",
                    "runId": claim["runId"],
                    "epoch": claim["epoch"],
                    "reason": "approver must not take over",
                }
            ).encode(),
        )
        self.assertEqual(status, 403, error)
        self.assertEqual(error["code"], "FORBIDDEN")
        # Approval still pending; the task is untouched.
        self.assertEqual(
            self.service.get_approval(approval["approvalId"])["state"],
            "PENDING",
        )
        status, task = self.app.handle(
            "GET", f"/v1/tasks/{task_id}", self.creator_headers, b""
        )
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(task["rev"], "5")
        self.assertTrue(task["approvalPolicy"]["makerChecker"])

    def test_dev_mode_maker_checker_and_roles_ignored(self):
        # Dev (unscoped) mode: creator self-approval still forbidden; any
        # non-creator can decide maker-checker tasks.
        store, service, clock = make_service()
        self.addCleanup(store.close)
        app = CoordinatorApp(service)
        created = create_task(
            service,
            approval_policy={"makerChecker": True},
            idempotency_key="dev-mc-create",
        )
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
        service.hold_task(created.task_id, expected_rev=3)
        approval = service.open_approval(
            run_id=claim.run_id,
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=correction_bound_facts(
                claim.run_id,
                task_id=created.task_id,
            ),
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at="2026-12-22T09:15:00Z",
            idempotency_key="dev-mc-open",
        )
        status, self_denied = app.handle(
            "POST",
            f"/v1/approvals/{approval['approvalId']}/decisions",
            {"X-Actor": "actor:U7", "Idempotency-Key": "dev-mc-self"},
            json.dumps(
                {
                    "choice": "CORRECT",
                    "expectedTaskRev": "5",
                    "expectedApprovalRev": "1",
                    "boundDigest": approval["boundDigest"],
                    "reason": "self",
                }
            ).encode(),
        )
        self.assertEqual(status, 403, self_denied)
        self.assertEqual(self_denied["code"], "SELF_APPROVAL_FORBIDDEN")
        status, decision = app.handle(
            "POST",
            f"/v1/approvals/{approval['approvalId']}/decisions",
            {"X-Actor": "actor:U8", "Idempotency-Key": "dev-mc-other"},
            json.dumps(
                {
                    "choice": "CORRECT",
                    "expectedTaskRev": "5",
                    "expectedApprovalRev": "1",
                    "boundDigest": approval["boundDigest"],
                    "reason": "dev other",
                }
            ).encode(),
        )
        self.assertEqual(status, 200, decision)
        self.assertEqual(
            service.get_approval(approval["approvalId"])["actor"],
            "actor:U8",
        )
        # Dev non-maker non-creator remains forbidden.
        non_maker = create_task(
            service,
            client_task_id="dev-nonmaker",
            idempotency_key="dev-nonmaker-create",
        )
        claim2 = service.claim_command(
            non_maker.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        service.submit_receipt(
            non_maker.command_id,
            run_id=claim2.run_id,
            epoch=claim2.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        service.hold_task(non_maker.task_id, expected_rev=3)
        approval2 = service.open_approval(
            run_id=claim2.run_id,
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=correction_bound_facts(
                claim2.run_id,
                task_id=non_maker.task_id,
            ),
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at="2026-12-22T09:15:00Z",
            idempotency_key="dev-nonmaker-open",
        )
        status, error = app.handle(
            "POST",
            f"/v1/approvals/{approval2['approvalId']}/decisions",
            {"X-Actor": "actor:U8", "Idempotency-Key": "dev-nonmaker-other"},
            json.dumps(
                {
                    "choice": "CORRECT",
                    "expectedTaskRev": "5",
                    "expectedApprovalRev": "1",
                    "boundDigest": approval2["boundDigest"],
                    "reason": "non-maker other",
                }
            ).encode(),
        )
        self.assertEqual(status, 403, error)
        self.assertEqual(error["code"], "FORBIDDEN")

        # Browser/roles headers in the default dev resolver are never trusted
        # when device-scope enforcement is enabled.
        scoped_store, scoped_service, _ = make_service(
            enforce_device_scope=True
        )
        self.addCleanup(scoped_store.close)
        scoped_app = CoordinatorApp(scoped_service)
        creator = Principal(
            "actor:U7",
            frozenset({"P9"}),
            frozenset(),
        )
        scoped_created = scoped_service.create_task(
            project_id="P9",
            creator="actor:U7",
            client_task_id="dev-roles-ignored",
            goal=p2_request()["goal"],
            node_id="N3",
            harness="codex",
            mode="MANAGED_WRITE",
            capability_ref="K1",
            sop_ref="timeline-change@1",
            idempotency_key="dev-roles-ignored",
            principal=creator,
            approval_policy={"makerChecker": True},
        )
        claim3 = scoped_service.claim_command(
            scoped_created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        scoped_service.submit_receipt(
            scoped_created.command_id,
            run_id=claim3.run_id,
            epoch=claim3.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        scoped_service.hold_task(
            scoped_created.task_id,
            expected_rev=3,
            principal=creator,
        )
        scoped_approval = scoped_service.open_approval(
            run_id=claim3.run_id,
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=correction_bound_facts(
                claim3.run_id,
                task_id=scoped_created.task_id,
            ),
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at="2026-12-22T09:15:00Z",
            idempotency_key="dev-roles-open",
        )
        status, error = scoped_app.handle(
            "POST",
            f"/v1/approvals/{scoped_approval['approvalId']}/decisions",
            {
                "X-Actor": "actor:U8",
                "X-Authenticated-Projects": "P9",
                "X-Authenticated-Roles": "approver",
                "Idempotency-Key": "dev-roles-decision",
            },
            json.dumps(
                {
                    "choice": "CORRECT",
                    "expectedTaskRev": "5",
                    "expectedApprovalRev": "1",
                    "boundDigest": scoped_approval["boundDigest"],
                    "reason": "headers must not be trusted in dev",
                }
            ).encode(),
        )
        self.assertEqual(status, 403, error)
        self.assertEqual(error["code"], "APPROVER_NOT_AUTHORIZED")

    def test_takeover_and_final_done_preserve_maker_checker_policy(self):
        created, claim, approval = self.make_task_with_approval(
            approval_policy={"makerChecker": True},
        )
        task_id = created["taskId"]
        # Creator (not approver) takes over the maker-checker task safely from
        # WAITING_DECISION; the policy snapshot is preserved.
        status, taken = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/takeover",
            {
                **self.creator_headers,
                "Idempotency-Key": "mc-creator-takeover",
            },
            json.dumps(
                {
                    "expectedTaskRev": "5",
                    "runId": claim["runId"],
                    "epoch": claim["epoch"],
                    "reason": "creator takeover for self",
                }
            ).encode(),
        )
        self.assertIn(status, {200, 201, 202}, taken)
        status, task = self.app.handle(
            "GET", f"/v1/tasks/{task_id}", self.creator_headers, b""
        )
        self.assertEqual(status, 200, task)
        self.assertEqual(task["phase"], "QUEUED")
        self.assertTrue(task["approvalPolicy"]["makerChecker"])
        status, page = self.app.handle(
            "GET", "/v1/tasks", self.creator_headers, b""
        )
        item = next(
            item for item in page["items"] if item["taskId"] == task_id
        )
        self.assertTrue(item["makerCheckerRequired"])
        # Terminal DONE after a maker-checker FINAL approval keeps the policy.
        status, final_created = self.post_task_api(
            self.creator_headers,
            approval_policy={"makerChecker": True},
        )
        self.assertEqual(status, 201, final_created)
        final_task_id = final_created["taskId"]
        status, final_claim = self.app.handle(
            "POST",
            f"/v1/commands/{final_created['commandId']}/claim",
            {"Idempotency-Key": self.next_key("done-claim")},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200, final_claim)
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE tasks SET phase = 'AWAITING_ACCEPTANCE', rev = 9 "
                "WHERE task_id = ?",
                (final_task_id,),
            )
        final_approval = self.service.open_approval(
            run_id=final_claim["runId"],
            kind="FINAL",
            decision_ref="B1",
            expected_task_rev=9,
            bound_facts=final_bound_facts(
                final_claim["runId"],
                task_id=final_task_id,
            ),
            choices=["ACCEPT", "RETURN"],
            expires_at="2026-12-22T09:15:00Z",
            idempotency_key=self.next_key("done-open"),
        )
        status, done = self.decide_api(
            final_approval,
            self.approver_headers,
            choice="ACCEPT",
            expected_task_rev="9",
        )
        self.assertEqual(status, 200, done)
        status, done_task = self.app.handle(
            "GET", f"/v1/tasks/{final_task_id}", self.creator_headers, b""
        )
        self.assertEqual(done_task["phase"], "DONE")
        self.assertTrue(done_task["approvalPolicy"]["makerChecker"])
        status, page = self.app.handle(
            "GET", "/v1/tasks", self.creator_headers, b""
        )
        done_item = next(
            item
            for item in page["items"]
            if item["taskId"] == final_task_id
        )
        self.assertTrue(done_item["makerCheckerRequired"])

    def test_audit_includes_policy_task_created_and_decided_by(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "coordinator.sqlite"
            store = SqliteStore(str(db_path))
            clock = FakeClock()
            service = TaskService(
                store,
                clock=clock,
                ids=SequenceIdGenerator(),
                enforce_device_scope=True,
                approver_subjects="P9:alice@example.com",
            )
            app = CoordinatorApp(
                service,
                actor_resolver=trusted_header_actor_resolver(),
            )
            creator = headers("actor:U7", projects="P9")
            status, created = app.handle(
                "POST",
                "/v1/tasks",
                {
                    **creator,
                    "Idempotency-Key": "audit-mc-create",
                },
                json.dumps(
                    {
                        **p2_request(),
                        "clientTaskId": "audit-mc-client",
                        "approvalPolicy": {"makerChecker": True},
                    }
                ).encode(),
            )
            self.assertEqual(status, 201, created)
            task_id = created["taskId"]
            status, claim = app.handle(
                "POST",
                f"/v1/commands/{created['commandId']}/claim",
                {"Idempotency-Key": "audit-mc-claim"},
                json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
            )
            self.assertEqual(status, 200, claim)
            status, receipt = app.handle(
                "POST",
                f"/v1/commands/{created['commandId']}/receipts",
                {"Idempotency-Key": "audit-mc-receipt"},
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
            status, held = app.handle(
                "POST",
                f"/v1/tasks/{task_id}/hold",
                {**creator, "Idempotency-Key": "audit-mc-hold"},
                json.dumps(
                    {
                        "expectedTaskRev": "3",
                        "reason": "audit hold",
                    }
                ).encode(),
            )
            self.assertEqual(status, 200, held)
            approval = service.open_approval(
                run_id=claim["runId"],
                kind="CORRECTION",
                decision_ref="D1",
                expected_task_rev=4,
                bound_facts=correction_bound_facts(
                    claim["runId"],
                    task_id=task_id,
                ),
                choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
                expires_at="2026-12-22T09:15:00Z",
                idempotency_key="audit-mc-open",
            )
            status, decision = app.handle(
                "POST",
                f"/v1/approvals/{approval['approvalId']}/decisions",
                {
                    **headers("alice@example.com", projects=None),
                    "Idempotency-Key": "audit-mc-decision",
                },
                json.dumps(
                    {
                        "choice": "CORRECT",
                        "expectedTaskRev": "5",
                        "expectedApprovalRev": "1",
                        "boundDigest": approval["boundDigest"],
                        "reason": "audit approver",
                    }
                ).encode(),
            )
            self.assertEqual(status, 200, decision)
            store.close()
            bundle = export_audit_bundle(str(db_path))
            self.assertTrue(verify_bundle_digest(bundle))
            self.assertEqual(
                bundle["bundleDigest"],
                compute_bundle_digest(bundle),
            )
            task_bundle = next(
                item
                for item in bundle["tasks"]
                if item["task"]["taskId"] == task_id
            )
            self.assertEqual(
                task_bundle["task"]["approvalPolicy"],
                {
                    "correction": "required",
                    "final": "required",
                    "makerChecker": True,
                    "requiredApprovals": 1,
                },
            )
            self.assertTrue(task_bundle["task"]["makerCheckerRequired"])
            created_events = [
                event
                for event in task_bundle["taskEvents"]
                if event.get("kind") == "TaskCreated"
                or event.get("eventType") == "TaskCreated"
            ]
            self.assertEqual(len(created_events), 1)
            payload = created_events[0].get(
                "payload",
                created_events[0].get("data", {}),
            )
            self.assertTrue(payload["makerCheckerRequired"])
            self.assertTrue(payload["approvalPolicy"]["makerChecker"])
            approval_view = next(
                item
                for item in task_bundle["approvals"]
                if item["approvalId"] == approval["approvalId"]
            )
            self.assertEqual(approval_view["actor"], "alice@example.com")
            self.assertEqual(
                approval_view["decidedBy"],
                "alice@example.com",
            )
            decided_events = [
                event
                for event in task_bundle["taskEvents"]
                if event.get("kind") == "ApprovalDecided"
                or event.get("eventType") == "ApprovalDecided"
            ]
            self.assertEqual(len(decided_events), 1)
            decided_payload = decided_events[0].get(
                "payload",
                decided_events[0].get("data", {}),
            )
            self.assertEqual(decided_payload["actor"], "alice@example.com")


if __name__ == "__main__":
    unittest.main()
