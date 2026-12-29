"""Tests for cross-node takeover and workspace bundle relay (task-77)."""

from __future__ import annotations

import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from services.coordinator.api import CoordinatorApp
from services.coordinator.audit_export import (
    compute_bundle_digest,
    export_audit_bundle,
    verify_bundle_digest,
)
from services.coordinator.identity import trusted_header_actor_resolver
from services.coordinator.service import (
    Conflict,
    Forbidden,
    KeyReused,
    NotFound,
    Principal,
    SequenceIdGenerator,
    ServiceError,
    TaskService,
    ValidationError,
)
from services.coordinator.store import SqliteStore
from services.coordinator.tests.helpers import (
    FakeClock,
    assertion_result,
    context_manifest,
    correction_bound_facts,
    create_task,
    hold_for_decision,
    make_service,
    p2_request,
    run_event,
)
from services.coordinator.tests.test_takeover_run import (
    awaiting_acceptance_task,
    holding_task,
    running_task,
    waiting_decision_task,
)


def _rows(store, sql, params=()):
    return [dict(row) for row in store.query_all(sql, params)]


def _row(store, sql, params=()):
    row = store.query_one(sql, params)
    return None if row is None else dict(row)


def register_target(
    service,
    *,
    node_id: str = "N4",
    project_id: str = "P9",
    harness: str = "claude",
    capability_ref: str = "K2",
) -> None:
    service.heartbeat(
        node_id,
        device_version="node-4.0",
        capabilities=[{"action": "write", "mode": "MANAGED_WRITE"}],
        current_lease={},
        last_cursor="0",
        project_id=project_id,
        harness=harness,
        capability_ref=capability_ref,
    )


def archive_bytes(payload: bytes = b"workspace-bundle-bytes") -> bytes:
    return payload


def upload_body(
    archive: bytes,
    *,
    format: str = "tar.gz",
    digest: str | None = None,
    size: int | None = None,
) -> dict:
    return {
        "format": format,
        "digest": digest
        if digest is not None
        else "sha256:" + hashlib.sha256(archive).hexdigest(),
        "size": len(archive) if size is None else size,
        "archiveBase64": base64.b64encode(archive).decode("ascii"),
    }


def cross_takeover(
    service,
    *,
    expected_task_rev: int,
    run_id: str = "run-1",
    epoch: int = 1,
    reason: str = "cross-node takeover",
    target_node_id: str = "N4",
    actor: str = "actor:U7",
    idempotency_key: str = "cross-takeover-1",
):
    return service.takeover_run(
        "task-1",
        expected_task_rev=expected_task_rev,
        run_id=run_id,
        epoch=epoch,
        reason=reason,
        actor=actor,
        idempotency_key=idempotency_key,
        target_node_id=target_node_id,
    )


def upload_bundle(
    service,
    takeover_id: str,
    *,
    node_id: str = "N3",
    archive: bytes | None = None,
):
    archive = archive if archive is not None else archive_bytes()
    body = upload_body(archive)
    return service.upload_takeover_bundle(
        takeover_id,
        format=body["format"],
        digest=body["digest"],
        size=body["size"],
        archive_base64=body["archiveBase64"],
        node_id=node_id,
    )


def cross_ready(service, *, state: str = "holding"):
    """Build a task and return a cross-node takeover in EXPORT_PENDING."""
    if state == "holding":
        created, claim, steer = holding_task(service, pending_steer=True)
        expected_rev = 4
    elif state == "waiting":
        created, claim, approval, _ = waiting_decision_task(service)
        expected_rev = 5
    else:
        created, claim, bundle, manifest_digest = awaiting_acceptance_task(
            service
        )
        expected_rev = 5
    register_target(service)
    result = cross_takeover(service, expected_task_rev=expected_rev)
    return created, claim, result


class CrossNodeTakeoverServiceTests(unittest.TestCase):
    def make_service(self, **kwargs):
        if kwargs:
            store = SqliteStore(":memory:")
            clock = FakeClock()
            service = TaskService(
                store,
                clock=clock,
                ids=SequenceIdGenerator(),
                **kwargs,
            )
            self.addCleanup(store.close)
            return store, service, clock
        store, service, clock = make_service()
        self.addCleanup(store.close)
        return store, service, clock

    def test_migration_013_q1_current_run_node_and_nodes_online(self):
        store, service, clock = self.make_service()
        tables = {
            row["name"]
            for row in store.query_all(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        self.assertIn("takeover_requests", tables)
        self.assertIn("takeover_bundles", tables)
        columns = {
            row["name"]
            for row in store.query_all("PRAGMA table_info(commands)")
        }
        self.assertIn("takeover_id", columns)
        task_columns = {
            row["name"]
            for row in store.query_all("PRAGMA table_info(tasks)")
        }
        self.assertIn("latest_takeover_id", task_columns)
        self.assertEqual(
            store.query_one(
                "SELECT version FROM schema_migrations WHERE version = 13"
            )["version"],
            13,
        )

        created, claim, _ = holding_task(service)
        task = service.get_task("task-1")
        self.assertEqual(task["currentRunNodeId"], "N3")
        self.assertIsNone(task["latestTakeover"])
        nodes = service.list_nodes("P9")
        self.assertEqual(
            [(node["nodeId"], node["online"]) for node in nodes],
            [("N3", True)],
        )
        register_target(service)
        nodes = {
            node["nodeId"]: node for node in service.list_nodes("P9")
        }
        self.assertTrue(nodes["N4"]["online"])
        self.assertTrue(nodes["N3"]["online"])
        clock.advance(121)
        nodes = {
            node["nodeId"]: node for node in service.list_nodes("P9")
        }
        self.assertFalse(nodes["N4"]["online"])
        self.assertFalse(nodes["N3"]["online"])
        self.assertIsNone(service.get_task("task-1")["latestTakeover"])

    def test_cross_node_request_holding_effects_and_same_node_regression(self):
        store, service, _ = self.make_service()
        created, claim, steer = holding_task(service, pending_steer=True)
        register_target(service)
        result = cross_takeover(
            service,
            expected_task_rev=4,
            reason="  move to N4  ",
            idempotency_key="cross-hold",
        )
        self.assertEqual(
            result,
            {
                "taskId": "task-1",
                "fromRunId": "run-1",
                "targetNodeId": "N4",
                "commandId": "cmd-3",
                "phase": "QUEUED",
                "taskRev": "5",
                "goalVersion": "1",
                "reason": "move to N4",
                "takeoverId": "takeover-1",
                "state": "EXPORT_PENDING",
            },
        )
        task = service.get_task("task-1")
        self.assertEqual(task["phase"], "QUEUED")
        self.assertEqual(task["rev"], "5")
        self.assertIsNone(task["currentRunId"])
        self.assertIsNone(task["currentRunEpoch"])
        self.assertIsNone(task["currentRunNodeId"])
        self.assertEqual(task["goalVersion"], "1")
        self.assertIsNone(task["latestHandoff"])
        self.assertEqual(
            task["latestTakeover"],
            {
                "takeoverId": "takeover-1",
                "taskId": "task-1",
                "state": "EXPORT_PENDING",
                "fromRunId": "run-1",
                "fromEpoch": "1",
                "fromGoalVersion": "1",
                "sourceNodeId": "N3",
                "targetNodeId": "N4",
                "exportCommandId": "cmd-3",
                "startCommandId": None,
                "toRunId": None,
                "bundleDigest": None,
                "bundleSize": None,
                "error": None,
                "reason": "move to N4",
                "createdAt": "2026-12-22T09:00:00Z",
                "updatedAt": "2026-12-22T09:00:00Z",
            },
        )
        self.assertEqual(task["latestControlCommand"]["status"], "EXPIRED")
        self.assertEqual(
            _row(store, "SELECT state FROM runs WHERE run_id='run-1'")["state"],
            "CLOSED",
        )
        self.assertEqual(
            _row(store, "SELECT COUNT(*) AS n FROM leases")["n"],
            0,
        )
        commands = _rows(store, "SELECT * FROM commands ORDER BY rowid")
        self.assertEqual(
            [
                (
                    row["command_id"],
                    row["kind"],
                    row["status"],
                    row["target_node_id"],
                    row["run_id"],
                    row["epoch"],
                    row["takeover_id"],
                )
                for row in commands
            ],
            [
                ("cmd-1", "START_RUN", "APPLIED", "N3", "run-1", 1, None),
                ("cmd-2", "STEER_RUN", "EXPIRED", "N3", "run-1", 1, None),
                ("cmd-3", "EXPORT_WORKSPACE", "PENDING", "N3", "run-1", 1, "takeover-1"),
            ],
        )
        export = commands[2]
        self.assertEqual(export["expected_phase"], "QUEUED")
        self.assertEqual(export["capability_ref"], "K1")
        self.assertEqual(export["harness"], "codex")
        self.assertEqual(export["mode"], "MANAGED_WRITE")
        self.assertEqual(export["sop_ref"], p2_request()["sopRef"])
        self.assertIsNone(export["takeover_from_run_id"])
        self.assertEqual(
            [
                row["command_id"]
                for row in commands
                if row["kind"] == "START_RUN" and row["status"] == "PENDING"
            ],
            [],
        )
        events = _rows(store, "SELECT * FROM outbox ORDER BY outbox_id")
        kinds = [event["event_type"] for event in events]
        self.assertNotIn("RunClosed", kinds)
        queued = [
            json.loads(event["payload_json"])
            for event in events
            if event["event_type"] == "CommandQueued"
            and json.loads(event["payload_json"]).get("commandId") == "cmd-3"
        ]
        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0]["kind"], "EXPORT_WORKSPACE")
        self.assertEqual(queued[0]["takeoverId"], "takeover-1")
        self.assertEqual(queued[0]["targetNodeId"], "N3")
        self.assertEqual(queued[0]["runId"], "run-1")
        self.assertEqual(queued[0]["epoch"], "1")
        requested = [
            json.loads(event["payload_json"])
            for event in events
            if event["event_type"] == "TaskTakeoverRequested"
        ]
        self.assertEqual(len(requested), 1)
        self.assertEqual(requested[0]["takeoverId"], "takeover-1")
        self.assertEqual(requested[0]["sourceNodeId"], "N3")
        self.assertEqual(requested[0]["targetNodeId"], "N4")
        self.assertEqual(requested[0]["exportCommandId"], "cmd-3")
        self.assertTrue(requested[0]["crossNode"])
        phase_event = [
            json.loads(event["payload_json"])
            for event in events
            if event["event_type"] == "TaskPhaseChanged"
            and json.loads(event["payload_json"]).get("rev") == 5
        ][0]
        self.assertEqual(phase_event["fromPhase"], "HOLDING")
        self.assertEqual(phase_event["toPhase"], "QUEUED")

        page = service.pull_commands("N3", after_cursor="0")
        self.assertEqual(
            [
                (
                    item["commandId"],
                    item["kind"],
                    item["takeoverId"],
                    item["runId"],
                    item["epoch"],
                )
                for item in page["commands"]
            ],
            [("cmd-3", "EXPORT_WORKSPACE", "takeover-1", "run-1", "1")],
        )
        self.assertEqual(
            service.pull_commands("N4", after_cursor="0")["commands"],
            [],
        )
        export_view = service.get_command("cmd-3")
        self.assertEqual(export_view["takeoverId"], "takeover-1")
        self.assertIsNone(export_view["takeoverFromRunId"])
        self.assertIsNone(service.get_command("cmd-2")["takeoverId"])

        # Idempotent replay and target-change KEY_REUSED.
        self.assertEqual(
            cross_takeover(
                service,
                expected_task_rev=4,
                reason="move to N4",
                idempotency_key="cross-hold",
            ),
            result,
        )
        with self.assertRaises(KeyReused):
            cross_takeover(
                service,
                expected_task_rev=4,
                reason="move to N4",
                target_node_id="N3",
                idempotency_key="cross-hold",
            )
        with self.assertRaises(KeyReused):
            cross_takeover(
                service,
                expected_task_rev=4,
                reason="different reason",
                idempotency_key="cross-hold",
            )

        # Same-node regression: absent target and explicit source target both
        # keep the old 8-field response with no takeover row.
        for explicit_target in (None, "N3"):
            with self.subTest(explicit_target=explicit_target):
                store2, service2, _ = self.make_service()
                created2, claim2, _ = holding_task(service2)
                result2 = service2.takeover_run(
                    "task-1",
                    expected_task_rev=4,
                    run_id="run-1",
                    epoch=1,
                    reason="same node",
                    actor="actor:U7",
                    idempotency_key="same-node",
                    target_node_id=explicit_target,
                )
                self.assertEqual(
                    set(result2),
                    {
                        "taskId",
                        "fromRunId",
                        "targetNodeId",
                        "commandId",
                        "phase",
                        "taskRev",
                        "goalVersion",
                        "reason",
                    },
                )
                self.assertEqual(result2["targetNodeId"], "N3")
                self.assertEqual(result2["commandId"], "cmd-2")
                task2 = service2.get_task("task-1")
                self.assertIsNone(task2["latestTakeover"])
                self.assertEqual(
                    _row(
                        store2,
                        "SELECT COUNT(*) AS n FROM takeover_requests",
                    )["n"],
                    0,
                )
                self.assertEqual(
                    [
                        row["kind"]
                        for row in _rows(
                            store2,
                            "SELECT kind FROM commands ORDER BY rowid",
                        )
                    ],
                    ["START_RUN", "START_RUN"],
                )
                service2.claim_command(
                    result2["commandId"],
                    node_id="N3",
                    capability_ref="K1",
                )
                claimed_task = service2.get_task("task-1")
                self.assertEqual(claimed_task["currentRunNodeId"], "N3")
                self.assertIsNone(claimed_task["latestTakeover"])
                self.assertEqual(
                    claimed_task["latestHandoff"]["fromRunId"],
                    "run-1",
                )

    def test_cross_node_request_from_waiting_and_awaiting(self):
        for state in ("waiting", "awaiting"):
            with self.subTest(state=state):
                store, service, _ = self.make_service()
                if state == "waiting":
                    created, claim, approval, _ = waiting_decision_task(
                        service
                    )
                else:
                    (
                        created,
                        claim,
                        bundle,
                        manifest_digest,
                    ) = awaiting_acceptance_task(service)
                    approval = bundle
                register_target(service)
                result = cross_takeover(
                    service,
                    expected_task_rev=5,
                    reason=f"cross from {state}",
                    idempotency_key="cross-state",
                )
                self.assertEqual(result["state"], "EXPORT_PENDING")
                self.assertEqual(result["takeoverId"], "takeover-1")
                self.assertEqual(result["taskRev"], "6")
                self.assertEqual(result["targetNodeId"], "N4")
                task = service.get_task("task-1")
                self.assertEqual(task["phase"], "QUEUED")
                self.assertEqual(task["rev"], "6")
                self.assertIsNone(task["currentRunId"])
                self.assertEqual(task["goalVersion"], "1")
                self.assertEqual(
                    task["latestTakeover"]["state"],
                    "EXPORT_PENDING",
                )
                superseded = service.get_approval(
                    approval["approvalId"]
                )
                self.assertEqual(superseded["state"], "SUPERSEDED")
                self.assertEqual(superseded["approvalRev"], "2")
                self.assertFalse(superseded["executable"])
                events = _rows(store, "SELECT * FROM outbox ORDER BY outbox_id")
                self.assertIn(
                    "ApprovalSuperseded",
                    [event["event_type"] for event in events],
                )
                self.assertEqual(
                    _row(store, "SELECT state FROM runs WHERE run_id='run-1'")[
                        "state"
                    ],
                    "CLOSED",
                )
                self.assertEqual(
                    _row(store, "SELECT COUNT(*) AS n FROM leases")["n"],
                    0,
                )
                self.assertEqual(
                    _row(store, "SELECT COUNT(*) AS n FROM runs")["n"],
                    1,
                )
                self.assertEqual(
                    _row(store, "SELECT COUNT(*) AS n FROM goal_versions")["n"],
                    1,
                )
                self.assertEqual(
                    [
                        row["kind"]
                        for row in _rows(
                            store,
                            "SELECT kind FROM commands ORDER BY rowid",
                        )
                    ],
                    ["START_RUN", "EXPORT_WORKSPACE"],
                )
                self.assertEqual(
                    task["latestHandoff"],
                    None,
                )

    def test_target_validation_online_foreign_unknown_and_custom_window(self):
        store, service, clock = self.make_service()
        created, claim, _ = holding_task(service)
        before = {
            "task": _row(store, "SELECT * FROM tasks WHERE task_id='task-1'"),
            "run": _row(store, "SELECT * FROM runs WHERE run_id='run-1'"),
            "commands": _rows(store, "SELECT * FROM commands ORDER BY rowid"),
            "outbox": _rows(store, "SELECT * FROM outbox ORDER BY outbox_id"),
        }
        # Unknown target.
        with self.assertRaises(Conflict) as unknown:
            cross_takeover(
                service,
                expected_task_rev=4,
                target_node_id="N404",
                idempotency_key="invalid-unknown",
            )
        self.assertEqual(unknown.exception.code, "TARGET_NODE_UNAVAILABLE")
        self.assertEqual(unknown.exception.status, 409)
        # Foreign project target.
        register_target(service, node_id="N5", project_id="P10")
        with self.assertRaises(Conflict) as foreign:
            cross_takeover(
                service,
                expected_task_rev=4,
                target_node_id="N5",
                idempotency_key="invalid-foreign",
            )
        self.assertEqual(foreign.exception.code, "TARGET_NODE_UNAVAILABLE")
        # Invalid targetNodeId types/empties.
        for index, bad_target in enumerate(("", "   ", 123, True, ["N4"])):
            with self.subTest(bad_target=bad_target):
                with self.assertRaises(ValidationError) as invalid:
                    cross_takeover(
                        service,
                        expected_task_rev=4,
                        target_node_id=bad_target,
                        idempotency_key=f"invalid-target-{index}",
                    )
                self.assertEqual(invalid.exception.code, "INVALID_REQUEST")
        # Offline target (window default 120s).
        register_target(service)
        clock.advance(121)
        with self.assertRaises(Conflict) as offline:
            cross_takeover(
                service,
                expected_task_rev=4,
                target_node_id="N4",
                idempotency_key="invalid-offline",
            )
        self.assertEqual(offline.exception.code, "TARGET_NODE_UNAVAILABLE")
        self.assertEqual(
            {
                "task": _row(store, "SELECT * FROM tasks WHERE task_id='task-1'"),
                "run": _row(store, "SELECT * FROM runs WHERE run_id='run-1'"),
                "commands": _rows(store, "SELECT * FROM commands ORDER BY rowid"),
                "outbox": _rows(store, "SELECT * FROM outbox ORDER BY outbox_id"),
            },
            before,
        )
        self.assertEqual(
            _row(store, "SELECT COUNT(*) AS n FROM takeover_requests")["n"],
            0,
        )
        self.assertEqual(
            _row(
                store,
                "SELECT COUNT(*) AS n FROM idempotency_keys "
                "WHERE scope = 'P4:takeover_run'",
            )["n"],
            0,
        )

        # Custom online window 10s: target online at 5s, offline at 11s.
        store2, service2, clock2 = self.make_service(
            node_online_window_seconds=10
        )
        holding_task(service2)
        register_target(service2)
        clock2.advance(5)
        self.assertTrue(
            {
                node["nodeId"]: node
                for node in service2.list_nodes("P9")
            }["N4"]["online"]
        )
        clock2.advance(6)
        self.assertFalse(
            {
                node["nodeId"]: node
                for node in service2.list_nodes("P9")
            }["N4"]["online"]
        )
        with self.assertRaises(Conflict) as custom_offline:
            cross_takeover(
                service2,
                expected_task_rev=4,
                target_node_id="N4",
                idempotency_key="custom-offline",
            )
        self.assertEqual(custom_offline.exception.code, "TARGET_NODE_UNAVAILABLE")

    def test_export_claim_upload_download_and_validation(self):
        store, service, _ = self.make_service(
            takeover_bundle_max_bytes=64,
        )
        created, claim, result = cross_ready(service, state="holding")
        export_id = result["commandId"]
        takeover_id = result["takeoverId"]
        self.assertEqual(
            _row(store, "SELECT COUNT(*) AS n FROM leases")["n"],
            0,
        )
        # Claim guards before success.
        with self.assertRaises(Conflict) as wrong_node:
            service.claim_command(
                export_id,
                node_id="N4",
                capability_ref="K2",
            )
        self.assertEqual(wrong_node.exception.code, "WRONG_NODE")
        with self.assertRaises(Conflict) as stale_cap:
            service.claim_command(
                export_id,
                node_id="N3",
                capability_ref="K9",
            )
        self.assertEqual(stale_cap.exception.code, "CAPABILITY_STALE")
        self.assertEqual(stale_cap.exception.status, 412)
        with self.assertRaises(Conflict) as stale_epoch:
            service.claim_command(
                export_id,
                node_id="N3",
                capability_ref="K1",
                expected_epoch=2,
            )
        self.assertEqual(stale_epoch.exception.code, "EPOCH_STALE")
        self.assertEqual(stale_epoch.exception.status, 412)
        claim_result = service.claim_command(
            export_id,
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        self.assertEqual(
            claim_result.to_wire(),
            {
                "taskId": "task-1",
                "commandId": export_id,
                "runId": "run-1",
                "epoch": "1",
                "expiresAt": None,
                "lease": None,
                "projectId": "P9",
            },
        )
        self.assertEqual(
            _row(store, "SELECT COUNT(*) AS n FROM leases")["n"],
            0,
        )
        self.assertEqual(
            service.claim_command(
                export_id,
                node_id="N3",
                capability_ref="K1",
            ).to_wire(),
            claim_result.to_wire(),
        )
        self.assertEqual(
            _row(store, "SELECT status FROM commands WHERE command_id=?", (export_id,))[
                "status"
            ],
            "ACCEPTED",
        )

        # Invalid uploads never mutate state.
        good_archive = archive_bytes(b"small-bundle")
        good = upload_body(good_archive)
        before = {
            "takeover": _row(
                store,
                "SELECT * FROM takeover_requests WHERE takeover_id=?",
                (takeover_id,),
            ),
            "commands": _rows(store, "SELECT * FROM commands ORDER BY rowid"),
            "outbox": _rows(store, "SELECT * FROM outbox ORDER BY outbox_id"),
            "bundles": _row(store, "SELECT COUNT(*) AS n FROM takeover_bundles"),
        }
        invalid_bodies = [
            {**good, "format": "zip"},
            {**good, "digest": "sha256:bad"},
            {**good, "digest": "sha256:" + "0" * 64},
            {**good, "size": good["size"] + 1},
            {**good, "size": -1},
            {**good, "size": 65},
            {**good, "archiveBase64": "%%%not-base64%%%"},
            {**good, "archiveBase64": "not base64 !!!"},
        ]
        for index, body in enumerate(invalid_bodies):
            with self.subTest(index=index):
                with self.assertRaises(ValidationError):
                    service.upload_takeover_bundle(
                        takeover_id,
                        format=body.get("format", "tar.gz"),
                        digest=body.get("digest", good["digest"]),
                        size=body.get("size", good["size"]),
                        archive_base64=body.get(
                            "archiveBase64",
                            good["archiveBase64"],
                        ),
                        node_id="N3",
                    )
        self.assertEqual(
            {
                "takeover": _row(
                    store,
                    "SELECT * FROM takeover_requests WHERE takeover_id=?",
                    (takeover_id,),
                ),
                "commands": _rows(store, "SELECT * FROM commands ORDER BY rowid"),
                "outbox": _rows(store, "SELECT * FROM outbox ORDER BY outbox_id"),
                "bundles": _row(store, "SELECT COUNT(*) AS n FROM takeover_bundles"),
            },
            before,
        )
        with self.assertRaises(ServiceError) as wrong_uploader:
            upload_bundle(service, takeover_id, node_id="N4")
        self.assertEqual(wrong_uploader.exception.code, "NODE_FORBIDDEN")
        self.assertEqual(wrong_uploader.exception.status, 403)
        # Download before upload/READY is unavailable.
        with self.assertRaises(Conflict) as early_download:
            service.download_takeover_bundle(takeover_id, node_id="N4")
        self.assertEqual(early_download.exception.code, "TAKEOVER_STATE")
        with self.assertRaises(ServiceError) as source_download:
            service.download_takeover_bundle(takeover_id, node_id="N3")
        self.assertEqual(source_download.exception.code, "NODE_FORBIDDEN")

        # Valid upload (archive <= 64 bytes custom cap).
        uploaded = upload_bundle(
            service,
            takeover_id,
            archive=good_archive,
        )
        self.assertEqual(
            uploaded,
            {
                "takeoverId": takeover_id,
                "state": "READY",
                "targetNodeId": "N4",
                "startCommandId": "cmd-4",
                "bundleDigest": good["digest"],
                "bundleSize": good["size"],
            },
        )
        takeover = service.get_task("task-1")["latestTakeover"]
        self.assertEqual(takeover["state"], "READY")
        self.assertEqual(takeover["startCommandId"], "cmd-4")
        self.assertEqual(takeover["bundleDigest"], good["digest"])
        self.assertEqual(takeover["bundleSize"], good["size"])
        self.assertEqual(takeover["targetNodeId"], "N4")
        self.assertEqual(takeover["sourceNodeId"], "N3")
        self.assertEqual(takeover["toRunId"], None)
        start = _row(
            store,
            "SELECT * FROM commands WHERE command_id='cmd-4'",
        )
        self.assertEqual(start["kind"], "START_RUN")
        self.assertEqual(start["status"], "PENDING")
        self.assertEqual(start["target_node_id"], "N4")
        self.assertEqual(start["expected_phase"], "QUEUED")
        self.assertEqual(start["takeover_from_run_id"], "run-1")
        self.assertEqual(start["takeover_id"], takeover_id)
        self.assertEqual(start["capability_ref"], "K2")
        self.assertEqual(start["harness"], "claude")
        self.assertEqual(start["mode"], "MANAGED_WRITE")
        self.assertEqual(start["sop_ref"], p2_request()["sopRef"])
        self.assertIsNone(start["run_id"])
        self.assertIsNone(start["epoch"])
        bundle_row = _row(
            store,
            "SELECT * FROM takeover_bundles WHERE takeover_id=?",
            (takeover_id,),
        )
        self.assertEqual(
            bytes(bundle_row["archive"]),
            good_archive,
        )
        self.assertEqual(bundle_row["digest"], good["digest"])
        self.assertEqual(bundle_row["format"], "tar.gz")
        page = service.pull_commands("N4", after_cursor="0")
        self.assertEqual(
            [
                (
                    item["commandId"],
                    item["kind"],
                    item["takeoverId"],
                    item["takeoverFromRunId"],
                )
                for item in page["commands"]
            ],
            [("cmd-4", "START_RUN", takeover_id, "run-1")],
        )
        events = _rows(store, "SELECT * FROM outbox ORDER BY outbox_id")
        upload_event = [
            json.loads(event["payload_json"])
            for event in events
            if event["event_type"] == "TakeoverBundleUploaded"
        ]
        self.assertEqual(len(upload_event), 1)
        self.assertEqual(upload_event[0]["takeoverId"], takeover_id)
        self.assertEqual(upload_event[0]["state"], "READY")
        self.assertEqual(upload_event[0]["startCommandId"], "cmd-4")
        self.assertEqual(upload_event[0]["bundleDigest"], good["digest"])
        queued = [
            json.loads(event["payload_json"])
            for event in events
            if event["event_type"] == "CommandQueued"
            and json.loads(event["payload_json"]).get("commandId") == "cmd-4"
        ]
        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0]["takeoverId"], takeover_id)
        self.assertEqual(queued[0]["takeoverFromRunId"], "run-1")
        self.assertEqual(queued[0]["targetNodeId"], "N4")

        # Duplicate upload rejected without new commands.
        with self.assertRaises(Conflict) as duplicate:
            upload_bundle(service, takeover_id)
        self.assertEqual(duplicate.exception.code, "TAKEOVER_STATE")
        self.assertEqual(
            _row(
                store,
                "SELECT COUNT(*) AS n FROM commands WHERE kind='START_RUN' "
                "AND takeover_id=?",
                (takeover_id,),
            )["n"],
            1,
        )
        # Target download (READY), metadata/bytes.
        downloaded = service.download_takeover_bundle(
            takeover_id,
            node_id="N4",
        )
        self.assertEqual(
            set(downloaded),
            {"format", "digest", "size", "archiveBase64"},
        )
        self.assertEqual(downloaded["format"], "tar.gz")
        self.assertEqual(downloaded["digest"], good["digest"])
        self.assertEqual(downloaded["size"], len(good_archive))
        self.assertEqual(
            base64.b64decode(downloaded["archiveBase64"]),
            good_archive,
        )
        for wrong in ("N3", "N5"):
            with self.subTest(wrong_downloader=wrong):
                with self.assertRaises(ServiceError) as denied:
                    service.download_takeover_bundle(
                        takeover_id,
                        node_id=wrong,
                    )
                self.assertEqual(denied.exception.code, "NODE_FORBIDDEN")
        with self.assertRaises(NotFound):
            service.download_takeover_bundle("takeover-404", node_id="N4")
        with self.assertRaises(NotFound):
            upload_bundle(service, "takeover-404")

        # Export APPLIED receipt is record-only after upload.
        receipt = service.submit_receipt(
            export_id,
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
        )
        self.assertEqual(receipt.task_phase, "QUEUED")
        self.assertEqual(receipt.command_status, "APPLIED")
        self.assertEqual(
            service.get_task("task-1")["latestTakeover"]["state"],
            "READY",
        )
        replay = service.submit_receipt(
            export_id,
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
        )
        self.assertEqual(replay.command_status, "APPLIED")
        with self.assertRaises(Conflict) as final:
            service.submit_receipt(
                export_id,
                run_id="run-1",
                epoch=1,
                receipt_seq="2",
                status="REJECTED",
            )
        self.assertEqual(final.exception.code, "COMMAND_FINAL")

    def test_cross_node_waiting_flow_handoff_and_bundle_clear(self):
        store, service, _ = self.make_service()
        created, claim, approval, _ = waiting_decision_task(service)
        register_target(service)
        result = cross_takeover(
            service,
            expected_task_rev=5,
            reason="cross waiting",
            idempotency_key="cross-waiting",
        )
        export_id = result["commandId"]
        service.claim_command(export_id, node_id="N3", capability_ref="K1")
        uploaded = upload_bundle(service, result["takeoverId"])
        start_command_id = uploaded["startCommandId"]
        target_claim = service.claim_command(
            start_command_id,
            node_id="N4",
            capability_ref="K2",
        )
        self.assertEqual(
            (target_claim.run_id, target_claim.epoch),
            ("run-2", 2),
        )
        self.assertIsNotNone(target_claim.to_wire()["lease"])
        task = service.get_task("task-1")
        self.assertEqual(task["phase"], "PREPARING")
        self.assertEqual(task["rev"], "7")
        self.assertEqual(task["currentRunId"], "run-2")
        self.assertEqual(task["currentRunNodeId"], "N4")
        self.assertEqual(task["latestTakeover"]["state"], "CLAIMED")
        self.assertEqual(task["latestTakeover"]["toRunId"], "run-2")
        self.assertEqual(task["latestTakeover"]["startCommandId"], start_command_id)
        self.assertEqual(
            task["latestTakeover"]["bundleDigest"],
            uploaded["bundleDigest"],
        )
        handoff = task["latestHandoff"]
        self.assertEqual(handoff["handoffId"], "handoff-1")
        self.assertEqual(handoff["fromRunId"], "run-1")
        self.assertEqual(handoff["toRunId"], "run-2")
        self.assertEqual(handoff["fromGoalVersion"], "1")
        self.assertEqual(handoff["toGoalVersion"], "1")
        self.assertEqual(handoff["priorWorkspaceRev"], "W0")
        self.assertEqual(
            [
                (item["kind"], item["state"], item["choice"])
                for item in handoff["priorApprovals"]
            ],
            [("CORRECTION", "SUPERSEDED", None)],
        )
        self.assertEqual(service.get_run_handoff("run-2"), handoff)
        lease = _row(store, "SELECT * FROM leases WHERE task_id='task-1'")
        self.assertEqual((lease["holder"], lease["run_id"]), ("N4", "run-2"))
        # Download allowed while CLAIMED (before the start receipt).
        downloaded = service.download_takeover_bundle(
            result["takeoverId"],
            node_id="N4",
        )
        self.assertEqual(
            base64.b64decode(downloaded["archiveBase64"]),
            archive_bytes(),
        )
        # APPLIED START_RUN clears archive blob, keeps metadata and sets RUNNING.
        start_receipt = service.submit_receipt(
            start_command_id,
            run_id="run-2",
            epoch=2,
            receipt_seq="1",
            status="APPLIED",
            native_ref="turn-cross",
        )
        self.assertEqual(start_receipt.task_phase, "RUNNING")
        task = service.get_task("task-1")
        self.assertEqual(task["phase"], "RUNNING")
        self.assertEqual(task["rev"], "8")
        self.assertEqual(task["currentRunNodeId"], "N4")
        self.assertEqual(task["latestTakeover"]["state"], "CLAIMED")
        self.assertEqual(task["latestTakeover"]["toRunId"], "run-2")
        self.assertEqual(
            task["latestTakeover"]["bundleDigest"],
            uploaded["bundleDigest"],
        )
        self.assertEqual(
            task["latestTakeover"]["bundleSize"],
            uploaded["bundleSize"],
        )
        bundle_row = _row(
            store,
            "SELECT * FROM takeover_bundles WHERE takeover_id=?",
            (result["takeoverId"],),
        )
        self.assertIsNone(bundle_row["archive"])
        self.assertEqual(bundle_row["digest"], uploaded["bundleDigest"])
        self.assertEqual(bundle_row["size"], uploaded["bundleSize"])
        self.assertIsNotNone(bundle_row["cleared_at"])
        with self.assertRaises(Conflict) as cleared:
            service.download_takeover_bundle(
                result["takeoverId"],
                node_id="N4",
            )
        self.assertEqual(
            cleared.exception.code,
            "TAKEOVER_BUNDLE_UNAVAILABLE",
        )
        self.assertEqual(cleared.exception.status, 409)

        # A later same-node takeover clears Q1 latestTakeover (the latest
        # action is same-node) while the old cross-node row remains audited.
        service.hold_task(
            "task-1",
            expected_rev=8,
            actor="actor:U7",
            idempotency_key="hold-after-cross",
        )
        same_node = service.takeover_run(
            "task-1",
            expected_task_rev=9,
            run_id="run-2",
            epoch=2,
            reason="same node after cross",
            actor="actor:U7",
            idempotency_key="same-node-after-cross",
        )
        self.assertNotIn("takeoverId", same_node)
        self.assertNotIn("state", same_node)
        self.assertEqual(same_node["targetNodeId"], "N4")
        task = service.get_task("task-1")
        self.assertEqual(task["phase"], "QUEUED")
        self.assertIsNone(task["currentRunId"])
        self.assertIsNone(task["currentRunNodeId"])
        self.assertIsNone(task["latestTakeover"])
        self.assertEqual(
            _row(
                store,
                "SELECT COUNT(*) AS n FROM takeover_requests",
            )["n"],
            1,
        )
        service.claim_command(
            same_node["commandId"],
            node_id="N4",
            capability_ref="K2",
        )
        task = service.get_task("task-1")
        self.assertEqual(task["currentRunId"], "run-3")
        self.assertEqual(task["currentRunNodeId"], "N4")
        self.assertEqual(task["latestHandoff"]["fromRunId"], "run-2")
        self.assertEqual(task["latestHandoff"]["toRunId"], "run-3")
        self.assertIsNone(task["latestTakeover"])

    def test_cross_node_awaiting_acceptance_preserves_handoff_evidence(self):
        store, service, _ = self.make_service()
        created, claim, bundle, manifest_digest = awaiting_acceptance_task(
            service
        )
        register_target(service)
        result = cross_takeover(
            service,
            expected_task_rev=5,
            reason="cross awaiting",
            idempotency_key="cross-awaiting",
        )
        service.claim_command(
            result["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        # APPLIED export receipt before upload leaves EXPORT_PENDING and the
        # upload endpoint still accepts the bundle.
        export_receipt = service.submit_receipt(
            result["commandId"],
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
        )
        self.assertEqual(export_receipt.task_phase, "QUEUED")
        self.assertEqual(
            service.get_task("task-1")["latestTakeover"]["state"],
            "EXPORT_PENDING",
        )
        uploaded = upload_bundle(service, result["takeoverId"])
        service.claim_command(
            uploaded["startCommandId"],
            node_id="N4",
            capability_ref="K2",
        )
        task = service.get_task("task-1")
        handoff = task["latestHandoff"]
        self.assertEqual(handoff["fromRunId"], "run-1")
        self.assertEqual(handoff["toRunId"], "run-2")
        self.assertEqual(handoff["priorBundleId"], bundle["bundleId"])
        self.assertIs(handoff["priorBundleEligible"], True)
        self.assertEqual(handoff["assertions"]["total"], 9)
        self.assertEqual(handoff["assertions"]["PASS"], 9)
        self.assertEqual(handoff["priorWorkspaceRev"], "W1")
        self.assertEqual(handoff["priorManifests"]["count"], 1)
        self.assertEqual(handoff["priorManifests"]["digests"], [manifest_digest])
        self.assertEqual(handoff["unresolvedEffects"], ["call:X1"])
        self.assertEqual(
            [
                (item["kind"], item["state"], item["choice"])
                for item in handoff["priorApprovals"]
            ],
            [("FINAL", "SUPERSEDED", None)],
        )
        service.submit_receipt(
            uploaded["startCommandId"],
            run_id="run-2",
            epoch=2,
            receipt_seq="1",
            status="APPLIED",
        )
        task = service.get_task("task-1")
        self.assertEqual(task["phase"], "RUNNING")
        self.assertEqual(task["currentRunNodeId"], "N4")
        self.assertEqual(task["latestTakeover"]["state"], "CLAIMED")
        self.assertIsNone(
            _row(
                store,
                "SELECT archive FROM takeover_bundles WHERE takeover_id=?",
                (result["takeoverId"],),
            )["archive"]
        )

    def test_export_and_start_failures_fail_closed(self):
        # Export REJECTED before upload: FAILED + BLOCKED, no START_RUN.
        store, service, _ = self.make_service()
        created, claim, result = cross_ready(service, state="holding")
        export_id = result["commandId"]
        service.claim_command(export_id, node_id="N3", capability_ref="K1")
        before_outbox = _row(store, "SELECT COUNT(*) AS n FROM outbox")["n"]
        receipt = service.submit_receipt(
            export_id,
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="REJECTED",
            reason="workspace quarantined",
        )
        self.assertEqual(receipt.task_phase, "BLOCKED")
        task = service.get_task("task-1")
        self.assertEqual(task["phase"], "BLOCKED")
        self.assertEqual(task["rev"], "6")
        self.assertIsNone(task["currentRunId"])
        self.assertEqual(task["latestTakeover"]["state"], "FAILED")
        self.assertEqual(task["latestTakeover"]["error"], "workspace quarantined")
        self.assertIsNone(task["latestTakeover"]["startCommandId"])
        self.assertEqual(task["latestTakeover"]["toRunId"], None)
        self.assertEqual(
            _row(
                store,
                "SELECT COUNT(*) AS n FROM commands WHERE kind='START_RUN' "
                "AND takeover_id=?",
                (result["takeoverId"],),
            )["n"],
            0,
        )
        after_outbox = _row(store, "SELECT COUNT(*) AS n FROM outbox")["n"]
        self.assertEqual(after_outbox, before_outbox + 2)  # receipt + phase
        with self.assertRaises(Conflict) as blocked_upload:
            upload_bundle(service, result["takeoverId"])
        self.assertEqual(blocked_upload.exception.code, "TAKEOVER_STATE")

        # Export UNSUPPORTED also fails closed.
        store2, service2, _ = self.make_service()
        created2, claim2, result2 = cross_ready(service2, state="holding")
        service2.claim_command(
            result2["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        receipt2 = service2.submit_receipt(
            result2["commandId"],
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="UNSUPPORTED",
            reason="export unsupported",
        )
        self.assertEqual(receipt2.task_phase, "BLOCKED")
        self.assertEqual(
            service2.get_task("task-1")["latestTakeover"]["state"],
            "FAILED",
        )
        self.assertEqual(
            service2.get_task("task-1")["latestTakeover"]["error"],
            "export unsupported",
        )

        # Upload succeeds, then export REJECTED: START_RUN expired, bundle
        # cleared, takeover FAILED, task BLOCKED fail-closed.
        store3, service3, _ = self.make_service()
        created3, claim3, result3 = cross_ready(service3, state="holding")
        service3.claim_command(
            result3["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        uploaded3 = upload_bundle(service3, result3["takeoverId"])
        receipt3 = service3.submit_receipt(
            result3["commandId"],
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="REJECTED",
            reason="export broke after upload",
        )
        self.assertEqual(receipt3.task_phase, "BLOCKED")
        task3 = service3.get_task("task-1")
        self.assertEqual(task3["phase"], "BLOCKED")
        self.assertEqual(task3["latestTakeover"]["state"], "FAILED")
        self.assertEqual(
            task3["latestTakeover"]["error"],
            "export broke after upload",
        )
        self.assertEqual(
            _row(
                store3,
                "SELECT status FROM commands WHERE command_id=?",
                (uploaded3["startCommandId"],),
            )["status"],
            "EXPIRED",
        )
        self.assertIsNone(
            _row(
                store3,
                "SELECT archive FROM takeover_bundles WHERE takeover_id=?",
                (result3["takeoverId"],),
            )["archive"]
        )
        with self.assertRaises(Conflict) as claim_expired:
            service3.claim_command(
                uploaded3["startCommandId"],
                node_id="N4",
                capability_ref="K2",
            )
        self.assertEqual(claim_expired.exception.code, "COMMAND_FINAL")

        # START_RUN REJECTED: task BLOCKED, takeover FAILED + error, blob cleared.
        store4, service4, _ = self.make_service()
        created4, claim4, result4 = cross_ready(service4, state="holding")
        service4.claim_command(
            result4["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        uploaded4 = upload_bundle(service4, result4["takeoverId"])
        service4.claim_command(
            uploaded4["startCommandId"],
            node_id="N4",
            capability_ref="K2",
        )
        receipt4 = service4.submit_receipt(
            uploaded4["startCommandId"],
            run_id="run-2",
            epoch=2,
            receipt_seq="1",
            status="REJECTED",
            reason="bundle import failed",
        )
        self.assertEqual(receipt4.task_phase, "BLOCKED")
        task4 = service4.get_task("task-1")
        self.assertEqual(task4["phase"], "BLOCKED")
        self.assertEqual(task4["currentRunNodeId"], "N4")
        self.assertEqual(task4["latestTakeover"]["state"], "FAILED")
        self.assertEqual(task4["latestTakeover"]["error"], "bundle import failed")
        self.assertEqual(task4["latestTakeover"]["toRunId"], "run-2")
        self.assertIsNone(
            _row(
                store4,
                "SELECT archive FROM takeover_bundles WHERE takeover_id=?",
                (result4["takeoverId"],),
            )["archive"]
        )
        with self.assertRaises(Conflict) as unavailable:
            service4.download_takeover_bundle(
                result4["takeoverId"],
                node_id="N4",
            )
        self.assertEqual(
            unavailable.exception.code,
            "TAKEOVER_STATE",
        )
        # No fresh fallback command was created.
        self.assertEqual(
            _row(
                store4,
                "SELECT COUNT(*) AS n FROM commands WHERE kind='START_RUN' "
                "AND takeover_id=?",
                (result4["takeoverId"],),
            )["n"],
            1,
        )

        # START_RUN UNKNOWN clears the blob but leaves task/takeover state
        # as documented (no fail-closed transition for UNKNOWN).
        store5, service5, _ = self.make_service()
        created5, claim5, result5 = cross_ready(service5, state="holding")
        service5.claim_command(
            result5["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        uploaded5 = upload_bundle(service5, result5["takeoverId"])
        service5.claim_command(
            uploaded5["startCommandId"],
            node_id="N4",
            capability_ref="K2",
        )
        receipt5 = service5.submit_receipt(
            uploaded5["startCommandId"],
            run_id="run-2",
            epoch=2,
            receipt_seq="1",
            status="UNKNOWN",
            reason="import outcome unknown",
        )
        self.assertEqual(receipt5.task_phase, "PREPARING")
        task5 = service5.get_task("task-1")
        self.assertEqual(task5["phase"], "PREPARING")
        self.assertEqual(task5["latestTakeover"]["state"], "CLAIMED")
        self.assertIsNone(
            _row(
                store5,
                "SELECT archive FROM takeover_bundles WHERE takeover_id=?",
                (result5["takeoverId"],),
            )["archive"]
        )

        # UNSUPPORTED is also accepted for cross-node takeover START_RUN
        # (terminal receipt clears the blob, state stays CLAIMED).
        store6, service6, _ = self.make_service()
        created6, claim6, result6 = cross_ready(service6, state="holding")
        service6.claim_command(
            result6["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        uploaded6 = upload_bundle(service6, result6["takeoverId"])
        service6.claim_command(
            uploaded6["startCommandId"],
            node_id="N4",
            capability_ref="K2",
        )
        receipt6 = service6.submit_receipt(
            uploaded6["startCommandId"],
            run_id="run-2",
            epoch=2,
            receipt_seq="1",
            status="UNSUPPORTED",
            reason="target cannot import bundles",
        )
        self.assertEqual(receipt6.task_phase, "PREPARING")
        task6 = service6.get_task("task-1")
        self.assertEqual(task6["phase"], "PREPARING")
        self.assertEqual(task6["latestTakeover"]["state"], "CLAIMED")
        self.assertIsNone(
            _row(
                store6,
                "SELECT archive FROM takeover_bundles WHERE takeover_id=?",
                (result6["takeoverId"],),
            )["archive"]
        )


class CrossNodeTakeoverAuthTests(unittest.TestCase):
    def _cross_task(
        self,
        *,
        target: str = "N4",
    ):
        store, service, _ = make_service()
        self.addCleanup(store.close)
        created, claim, _ = holding_task(service)
        register_target(service)
        return store, service, created, claim

    def test_api_p6_target_validation_and_same_node_response(self):
        store, service, created, claim = self._cross_task()
        app = CoordinatorApp(service)
        base_headers = {"X-Actor": "actor:U7", "Idempotency-Key": "api-target"}
        body = {
            "expectedTaskRev": "4",
            "runId": "run-1",
            "epoch": "1",
            "reason": "api cross",
        }
        # Unknown target -> 409 TARGET_NODE_UNAVAILABLE.
        status, error = app.handle(
            "POST",
            "/v1/tasks/task-1/takeover",
            base_headers,
            json.dumps({**body, "targetNodeId": "N404"}).encode(),
        )
        self.assertEqual(status, 409)
        self.assertEqual(error["code"], "TARGET_NODE_UNAVAILABLE")
        # Empty/invalid target -> 400.
        for index, bad in enumerate(("", "   ", 5, True, ["N4"])):
            with self.subTest(bad=bad):
                status, error = app.handle(
                    "POST",
                    "/v1/tasks/task-1/takeover",
                    {
                        **base_headers,
                        "Idempotency-Key": f"api-bad-target-{index}",
                    },
                    json.dumps({**body, "targetNodeId": bad}).encode(),
                )
                self.assertEqual(status, 400)
                self.assertEqual(error["code"], "INVALID_REQUEST")
        self.assertEqual(service.get_task("task-1")["phase"], "HOLDING")
        # Explicit same-node target is accepted and returns the old shape.
        status, result = app.handle(
            "POST",
            "/v1/tasks/task-1/takeover",
            base_headers,
            json.dumps({**body, "targetNodeId": "N3"}).encode(),
        )
        self.assertEqual(status, 202, result)
        self.assertNotIn("takeoverId", result)
        self.assertNotIn("state", result)
        self.assertEqual(result["targetNodeId"], "N3")
        self.assertIsNone(service.get_task("task-1")["latestTakeover"])

    def test_api_upload_download_node_auth_per_node_and_unscoped(self):
        # Per-node token mode with trusted project claims.
        store, service, created, claim = self._cross_task()
        app = CoordinatorApp(
            service,
            actor_resolver=trusted_header_actor_resolver(),
            node_token_map={"N3": "tok-n3", "N4": "tok-n4"},
        )
        claims = {
            "X-Authenticated-Subject": "actor:U7",
            "X-Authenticated-Projects": "P9",
        }
        # Build the task through the API so project claims are coherent.
        # (holding_task above was created directly; use the existing task:
        # actor/creator match and claims include P9.)
        status, result = app.handle(
            "POST",
            "/v1/tasks/task-1/takeover",
            {**claims, "Idempotency-Key": "api-cross"},
            json.dumps(
                {
                    "expectedTaskRev": "4",
                    "runId": "run-1",
                    "epoch": "1",
                    "reason": "api cross",
                    "targetNodeId": "N4",
                }
            ).encode(),
        )
        self.assertEqual(status, 202, result)
        self.assertEqual(result["state"], "EXPORT_PENDING")
        self.assertEqual(result["takeoverId"], "takeover-1")
        takeover_id = result["takeoverId"]
        archive = archive_bytes(b"api-bundle")
        body = upload_body(archive)
        path = f"/v1/takeovers/{takeover_id}/workspace-bundle"
        # Denials before upload.
        denials = [
            ({}, 401),
            ({**claims}, 401),
            (
                {
                    "X-Node-Id": "N3",
                    "Idempotency-Key": "no-token",
                },
                401,
            ),
            (
                {
                    "X-Node-Token": "tok-n4",
                    "X-Node-Id": "N4",
                    "Idempotency-Key": "target-token",
                },
                403,
            ),
            (
                {
                    "X-Node-Token": "tok-n3",
                    "X-Node-Id": "N4",
                    "Idempotency-Key": "mismatch-id",
                },
                403,
            ),
            (
                {
                    "X-Node-Token": "wrong",
                    "X-Node-Id": "N3",
                    "Idempotency-Key": "bad-token",
                },
                403,
            ),
        ]
        for headers, expected in denials:
            with self.subTest(headers=headers):
                status, error = app.handle(
                    "POST",
                    path,
                    headers,
                    json.dumps(body).encode(),
                )
                self.assertEqual(status, expected, error)
        self.assertEqual(
            service.get_task(
                "task-1",
                principal=Principal("actor:U7", frozenset({"P9"})),
            )["latestTakeover"]["state"],
            "EXPORT_PENDING",
        )
        # Source token only (no X-Node-Id): per-node mode derives source.
        status, uploaded = app.handle(
            "POST",
            path,
            {
                "X-Node-Token": "tok-n3",
                "Idempotency-Key": "upload-ok",
            },
            json.dumps(body).encode(),
        )
        self.assertEqual(status, 200, uploaded)
        self.assertEqual(uploaded["state"], "READY")
        self.assertEqual(uploaded["targetNodeId"], "N4")
        # Download auth: target token only works; source/user/wrong rejected.
        for headers, expected in (
            ({}, 401),
            ({**claims}, 401),
            ({"X-Node-Id": "N4"}, 401),
            (
                {"X-Node-Token": "tok-n4", "X-Node-Id": "N4"},
                200,
            ),
            (
                {"X-Node-Token": "tok-n3", "X-Node-Id": "N3"},
                403,
            ),
            (
                {"X-Node-Token": "tok-n4", "X-Node-Id": "N3"},
                403,
            ),
            (
                {"X-Node-Token": "wrong", "X-Node-Id": "N4"},
                403,
            ),
            (
                {
                    "X-Node-Token": "tok-n4",
                    "X-Node-Id": "N4",
                    "X-Authenticated-Subject": "actor:U8",
                    "X-Authenticated-Projects": "P10",
                },
                200,
            ),
        ):
            with self.subTest(download_headers=headers):
                status, downloaded = app.handle(
                    "GET",
                    path,
                    headers,
                )
                self.assertEqual(status, expected, downloaded)
                if expected == 200:
                    self.assertEqual(
                        base64.b64decode(downloaded["archiveBase64"]),
                        archive,
                    )
                    self.assertEqual(downloaded["digest"], body["digest"])
        status, downloaded = app.handle(
            "GET",
            path,
            {"X-Node-Token": "tok-n4"},
        )
        self.assertEqual(status, 200, downloaded)

        # Unscoped/no-token local mode: node identity comes from X-Node-Id,
        # user credentials alone never access bundle endpoints.
        store2, service2, created2, claim2 = self._cross_task(
        )
        app2 = CoordinatorApp(service2)
        status, result2 = app2.handle(
            "POST",
            "/v1/tasks/task-1/takeover",
            {"X-Actor": "actor:U7", "Idempotency-Key": "local-cross"},
            json.dumps(
                {
                    "expectedTaskRev": "4",
                    "runId": "run-1",
                    "epoch": "1",
                    "reason": "local cross",
                    "targetNodeId": "N4",
                }
            ).encode(),
        )
        self.assertEqual(status, 202, result2)
        takeover2 = result2["takeoverId"]
        path2 = f"/v1/takeovers/{takeover2}/workspace-bundle"
        for bad_body in (
            {**body, "extra": 1},
            {key: value for key, value in body.items() if key != "archiveBase64"},
            {**body, "format": "zip"},
            {**body, "digest": "sha256:bad"},
        ):
            with self.subTest(bad_upload_body=bad_body):
                status, error = app2.handle(
                    "POST",
                    path2,
                    {"X-Node-Id": "N3"},
                    json.dumps(bad_body).encode(),
                )
                self.assertEqual(status, 400)
                self.assertEqual(error["code"], "INVALID_REQUEST")
        self.assertEqual(
            service2.get_task("task-1")["latestTakeover"]["state"],
            "EXPORT_PENDING",
        )
        for headers, expected in (
            ({"X-Actor": "actor:U7"}, 401),
            ({"X-Node-Id": "N4"}, 403),
        ):
            with self.subTest(local_upload_headers=headers):
                status, _ = app2.handle(
                    "POST",
                    path2,
                    headers,
                    json.dumps(body).encode(),
                )
                self.assertEqual(status, expected)
        status, uploaded2 = app2.handle(
            "POST",
            path2,
            {"X-Node-Id": "N3"},
            json.dumps(body).encode(),
        )
        self.assertEqual(status, 200, uploaded2)
        for headers, expected in (
            ({"X-Actor": "actor:U7"}, 401),
            ({"X-Node-Id": "N3"}, 403),
        ):
            with self.subTest(local_download_headers=headers):
                status, _ = app2.handle("GET", path2, headers)
                self.assertEqual(status, expected)
        status, downloaded2 = app2.handle(
            "GET",
            path2,
            {"X-Node-Id": "N4"},
        )
        self.assertEqual(status, 200, downloaded2)
        self.assertEqual(
            base64.b64decode(downloaded2["archiveBase64"]),
            archive,
        )

        # Shared-token mode requires the shared token plus X-Node-Id.
        store3, service3, created3, claim3 = self._cross_task()
        app3 = CoordinatorApp(service3, node_token="shared-token")
        status, result3 = app3.handle(
            "POST",
            "/v1/tasks/task-1/takeover",
            {"X-Actor": "actor:U7", "Idempotency-Key": "shared-cross"},
            json.dumps(
                {
                    "expectedTaskRev": "4",
                    "runId": "run-1",
                    "epoch": "1",
                    "reason": "shared cross",
                    "targetNodeId": "N4",
                }
            ).encode(),
        )
        self.assertEqual(status, 202, result3)
        path3 = f"/v1/takeovers/{result3['takeoverId']}/workspace-bundle"
        for headers, expected in (
            ({"X-Node-Token": "shared-token"}, 401),
            (
                {
                    "X-Node-Token": "shared-token",
                    "X-Node-Id": "N4",
                },
                403,
            ),
            (
                {
                    "X-Node-Token": "wrong",
                    "X-Node-Id": "N3",
                },
                403,
            ),
        ):
            with self.subTest(shared_upload_headers=headers):
                status, _ = app3.handle(
                    "POST",
                    path3,
                    headers,
                    json.dumps(body).encode(),
                )
                self.assertEqual(status, expected)
        status, uploaded3 = app3.handle(
            "POST",
            path3,
            {
                "X-Node-Token": "shared-token",
                "X-Node-Id": "N3",
            },
            json.dumps(body).encode(),
        )
        self.assertEqual(status, 200, uploaded3)
        self.assertEqual(
            app3.handle("GET", path3, {"X-Node-Token": "shared-token"})[0],
            401,
        )
        status, downloaded3 = app3.handle(
            "GET",
            path3,
            {
                "X-Node-Token": "shared-token",
                "X-Node-Id": "N4",
            },
        )
        self.assertEqual(status, 200, downloaded3)


class CrossNodeTakeoverAuditTests(unittest.TestCase):
    def test_audit_export_includes_takeover_metadata_without_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "coordinator.sqlite"
            store = SqliteStore(str(db_path))
            clock = FakeClock()
            service = TaskService(
                store,
                clock=clock,
                ids=SequenceIdGenerator(),
            )
            created, claim, approval, _ = waiting_decision_task(service)
            register_target(service)
            result = cross_takeover(
                service,
                expected_task_rev=5,
                reason="audit cross",
                idempotency_key="audit-cross",
            )
            service.claim_command(
                result["commandId"],
                node_id="N3",
                capability_ref="K1",
            )
            archive = archive_bytes(b"audit-secret-archive-bytes")
            uploaded = upload_bundle(
                service,
                result["takeoverId"],
                archive=archive,
            )
            service.claim_command(
                uploaded["startCommandId"],
                node_id="N4",
                capability_ref="K2",
            )
            service.submit_receipt(
                uploaded["startCommandId"],
                run_id="run-2",
                epoch=2,
                receipt_seq="1",
                status="APPLIED",
            )
            store.close()

            bundle = export_audit_bundle(str(db_path))
            self.assertTrue(verify_bundle_digest(bundle))
            self.assertEqual(
                bundle["bundleDigest"],
                compute_bundle_digest(bundle),
            )
            task_bundle = bundle["tasks"][0]
            task = task_bundle["task"]
            self.assertEqual(task["currentRunId"], "run-2")
            self.assertEqual(task["currentRunNodeId"], "N4")
            self.assertEqual(task["latestTakeover"]["takeoverId"], "takeover-1")
            self.assertEqual(task["latestTakeover"]["state"], "CLAIMED")
            self.assertEqual(task["latestTakeover"]["toRunId"], "run-2")
            self.assertEqual(
                task["latestTakeover"]["bundleDigest"],
                uploaded["bundleDigest"],
            )
            self.assertEqual(
                task["latestTakeover"]["bundleSize"],
                uploaded["bundleSize"],
            )
            self.assertIsNotNone(task["latestHandoff"])
            self.assertEqual(task["latestHandoff"]["fromRunId"], "run-1")
            self.assertEqual(len(task_bundle["takeovers"]), 1)
            takeover = task_bundle["takeovers"][0]
            self.assertEqual(takeover["takeoverId"], "takeover-1")
            self.assertEqual(takeover["state"], "CLAIMED")
            self.assertEqual(takeover["sourceNodeId"], "N3")
            self.assertEqual(takeover["targetNodeId"], "N4")
            self.assertEqual(takeover["fromRunId"], "run-1")
            self.assertEqual(takeover["fromEpoch"], "1")
            self.assertEqual(takeover["toRunId"], "run-2")
            self.assertEqual(takeover["exportCommandId"], result["commandId"])
            self.assertEqual(
                takeover["startCommandId"],
                uploaded["startCommandId"],
            )
            self.assertEqual(
                takeover["bundleDigest"],
                uploaded["bundleDigest"],
            )
            self.assertNotIn("archive", takeover)
            self.assertNotIn("archiveBase64", takeover)
            serialized = json.dumps(bundle)
            self.assertNotIn(
                base64.b64encode(archive).decode("ascii"),
                serialized,
            )
            self.assertNotIn("archiveBase64", serialized)
            commands = {
                row["commandId"]: row for row in task_bundle["commands"]
            }
            self.assertEqual(
                commands[result["commandId"]]["takeoverId"],
                "takeover-1",
            )
            self.assertEqual(
                commands[result["commandId"]]["kind"],
                "EXPORT_WORKSPACE",
            )
            self.assertEqual(
                commands[uploaded["startCommandId"]]["takeoverId"],
                "takeover-1",
            )
            self.assertEqual(
                commands[uploaded["startCommandId"]]["takeoverFromRunId"],
                "run-1",
            )
            self.assertIsNone(commands["cmd-1"]["takeoverId"])
            events = task_bundle["taskEvents"]
            event_types = [event["eventType"] for event in events]
            self.assertIn("TaskTakeoverRequested", event_types)
            self.assertIn("TakeoverBundleUploaded", event_types)
            self.assertIn("ApprovalSuperseded", event_types)
            requested = [
                event["payload"]
                for event in events
                if event["eventType"] == "TaskTakeoverRequested"
            ][0]
            self.assertEqual(requested["takeoverId"], "takeover-1")
            self.assertEqual(requested["targetNodeId"], "N4")
            uploaded_event = [
                event["payload"]
                for event in events
                if event["eventType"] == "TakeoverBundleUploaded"
            ][0]
            self.assertEqual(uploaded_event["bundleDigest"], uploaded["bundleDigest"])
            self.assertNotIn("archiveBase64", json.dumps(uploaded_event))
            self.assertEqual(
                bundle["manifest"]["counts"]["takeovers"],
                1,
            )
            # Time window excluding the takeover metadata also yields no
            # latestTakeover/takeovers and cannot leak the archive.
            excluded = export_audit_bundle(
                str(db_path),
                task_ids="task-1",
                since="2026-12-22T09:01:00Z",
            )
            self.assertEqual(excluded["tasks"][0]["takeovers"], [])
            self.assertIsNone(excluded["tasks"][0]["task"]["latestTakeover"])


if __name__ == "__main__":
    unittest.main()
