"""Tests for read-only audit export and dry-run-first retention tooling."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from services.coordinator import audit_export, audit_retention
from services.coordinator.audit_export import (
    SCHEMA as EXPORT_SCHEMA,
    AuditToolError,
    compute_bundle_digest,
    encode_bundle,
    export_audit_bundle,
    load_export_file,
    verify_bundle_digest,
)
from services.coordinator.audit_retention import (
    apply_retention,
    build_retention_plan,
)
from services.coordinator.service import SequenceIdGenerator, TaskService
from services.coordinator.store import SqliteStore
from services.coordinator.tests.helpers import (
    FakeClock,
    assertion_result,
    context_manifest,
    correction_bound_facts,
    create_task,
    run_event,
)


ROOT = Path(__file__).resolve().parents[3]


def _z(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _event(
    event_id: str,
    seq: str,
    *,
    run_id: str,
    task_id: str,
    stream_id: str,
    observed_at: str,
) -> dict:
    event = run_event(
        event_id,
        seq,
        run_id=run_id,
        task_id=task_id,
        stream_id=stream_id,
        effect="NONE_CONFIRMED",
        call_id=None,
    )
    event["observedAt"] = observed_at
    return event


def seed_audit_database(db_path: Path) -> dict:
    """Seed a file-backed coordinator DB with old/active/recent audit rows."""
    t0 = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    t1 = datetime(2026, 12, 1, 1, 0, tzinfo=timezone.utc)
    t1b = datetime(2026, 12, 1, 1, 1, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc)
    store = SqliteStore(db_path)
    clock = FakeClock(t0)
    service = TaskService(store, clock=clock, ids=SequenceIdGenerator())

    # Active task (task-1): rich lifecycle, remains AWAITING_ACCEPTANCE.
    task1 = create_task(service, sop_ref="legacy-audit@1")
    claim1 = service.claim_command(
        task1.command_id,
        node_id="N3",
        capability_ref="K1",
    )
    service.submit_receipt(
        task1.command_id,
        run_id=claim1.run_id,
        epoch=claim1.epoch,
        receipt_seq="1",
        status="APPLIED",
    )
    service.ingest_events(
        "run-1",
        epoch="1",
        stream_id="node-N3-R1",
        events=[
            _event(
                "EVT-OLD-1",
                "0",
                run_id="run-1",
                task_id="task-1",
                stream_id="node-N3-R1",
                observed_at=_z(t0),
            )
        ],
        idempotency_key="audit-evt-old-1",
    )
    manifest1 = service.store_context_manifest(
        "run-1",
        manifest=context_manifest(plan_ref="S1"),
        command_id="cmd-1",
        idempotency_key="audit-cm-1",
    )

    clock.current = t1
    service.hold_task("task-1", expected_rev=3, reason="audit hold")
    expires_at = _z(t1.replace(hour=2))
    approval = service.open_approval(
        run_id="run-1",
        kind="CORRECTION",
        decision_ref="D1",
        expected_task_rev=4,
        bound_facts=correction_bound_facts(
            "run-1",
            task_id="task-1",
            expires_at=expires_at,
        ),
        choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
        expires_at=expires_at,
        idempotency_key="audit-approval-1",
    )
    decision = service.decide_approval(
        approval_id=approval["approvalId"],
        choice="CORRECT",
        expected_task_rev=5,
        expected_approval_rev=1,
        bound_digest=approval["boundDigest"],
        actor="actor:U7",
        idempotency_key="audit-decision-1",
    )
    service.heartbeat(
        "N3",
        device_version="node-audit",
        capabilities=[],
        current_lease={"taskId": "task-1", "runId": "run-1", "epoch": "1"},
        last_cursor="0",
    )
    service.claim_command(
        decision["commandId"],
        node_id="N3",
        capability_ref="K1",
        expected_epoch=1,
    )
    service.consume_command(
        decision["commandId"],
        run_id="run-1",
        epoch=1,
        observed_workspace_rev="W0",
        bound_digest=approval["boundDigest"],
        capability_ref="K1",
        idempotency_key="audit-consume-1",
    )
    service.submit_receipt(
        decision["commandId"],
        run_id="run-1",
        epoch=1,
        receipt_seq="2",
        status="APPLIED",
    )
    bundle = service.submit_bundle(
        "run-1",
        workspace_rev="W1",
        goal_version="1",
        plan_ref="S1",
        bundle_ref="B1",
        assertion_results=[
            assertion_result(f"AC0{index}", "PASS")
            for index in range(1, 10)
        ],
        artifact_ref="artifact:W1",
        idempotency_key="audit-bundle-1",
    )
    manifest2 = service.store_context_manifest(
        "run-1",
        manifest=context_manifest(plan_ref="S2"),
        command_id="cmd-1",
        idempotency_key="audit-cm-2",
    )

    # Terminal task (task-2): old audit rows, cancelled at t1b.
    task2 = create_task(
        service,
        client_task_id="terminal-audit-draft",
        idempotency_key="audit-terminal-task",
        sop_ref="legacy-audit@1",
    )
    claim2 = service.claim_command(
        task2.command_id,
        node_id="N3",
        capability_ref="K1",
    )
    service.submit_receipt(
        task2.command_id,
        run_id=claim2.run_id,
        epoch=claim2.epoch,
        receipt_seq="1",
        status="APPLIED",
    )
    service.ingest_events(
        "run-2",
        epoch="1",
        stream_id="node-N3-R2",
        events=[
            _event(
                "EVT-OLD-2",
                "0",
                run_id="run-2",
                task_id="task-2",
                stream_id="node-N3-R2",
                observed_at=_z(t1),
            )
        ],
        idempotency_key="audit-evt-old-2",
    )
    manifest3 = service.store_context_manifest(
        "run-2",
        manifest=context_manifest(plan_ref="S3"),
        command_id=task2.command_id,
        idempotency_key="audit-cm-3",
    )

    clock.current = t1b
    manifest4 = service.store_context_manifest(
        "run-2",
        manifest=context_manifest(plan_ref="S4"),
        command_id=task2.command_id,
        idempotency_key="audit-cm-4",
    )
    stop = service.request_command(
        "task-2",
        expected_task_rev=3,
        run_id="run-2",
        epoch=1,
        kind="CANCEL_RUN",
        reason="audit terminal cancellation",
        actor="actor:U7",
        idempotency_key="audit-stop-2",
    )
    service.heartbeat(
        "N3",
        device_version="node-audit",
        capabilities=[],
        current_lease={"taskId": "task-2", "runId": "run-2", "epoch": "1"},
        last_cursor="0",
    )
    service.claim_command(
        stop["commandId"],
        node_id="N3",
        capability_ref="K1",
        expected_epoch=1,
    )
    service.submit_receipt(
        stop["commandId"],
        run_id="run-2",
        epoch=1,
        receipt_seq="1",
        status="APPLIED",
        reason="cancelled for audit fixture",
    )

    # Recent rows for the active task at t2.
    clock.current = t2
    service.ingest_events(
        "run-1",
        epoch="1",
        stream_id="node-N3-R1",
        events=[
            _event(
                "EVT-NEW-1",
                "1",
                run_id="run-1",
                task_id="task-1",
                stream_id="node-N3-R1",
                observed_at=_z(t2),
            )
        ],
        idempotency_key="audit-evt-new-1",
    )
    manifest5 = service.store_context_manifest(
        "run-1",
        manifest=context_manifest(plan_ref="S5"),
        command_id="cmd-1",
        idempotency_key="audit-cm-5",
    )
    pairing = service.create_pairing(
        project_id="P9",
        desktop_identity="desktop-U1",
        expires_in="10m",
        idempotency_key="audit-pairing-1",
    )
    service.confirm_pairing(
        pairing["pairingId"],
        ticket=pairing["ticket"],
        mobile_identity="actor:U7",
        confirmation={"scope": {"projectId": "P9"}},
        idempotency_key="audit-pairing-confirm-1",
    )
    device_row = store.query_one(
        "SELECT device_id FROM devices ORDER BY rowid LIMIT 1"
    )
    store.close()
    return {
        "db": str(db_path),
        "task1": task1,
        "task2": task2,
        "approval": approval,
        "decision": decision,
        "bundle": bundle,
        "manifest_ids": [
            manifest1["manifestId"],
            manifest2["manifestId"],
            manifest3["manifestId"],
            manifest4["manifestId"],
            manifest5["manifestId"],
        ],
        "pairing_ticket": pairing["ticket"],
        "pairing_id": pairing["pairingId"],
        "device_id": device_row["device_id"] if device_row else None,
        "run1": claim1.run_id,
        "run2": claim2.run_id,
        "stop2_command": stop["commandId"],
        "t0": _z(t0),
        "t1": _z(t1),
        "t1b": _z(t1b),
        "t2": _z(t2),
    }


def _file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _db_snapshot(db_path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for candidate in sorted(db_path.parent.glob(db_path.name + "*")):
        # -shm is SQLite shared-memory lock/index state, not persistent DB data;
        # even a read-only reader updates its read marks.
        if candidate.is_file() and not candidate.name.endswith("-shm"):
            result[candidate.name] = _file_digest(candidate)
    return result


class AuditToolingTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.tmp = Path(self._temp.name)
        self.db = self.tmp / "coordinator.sqlite3"
        self.facts = seed_audit_database(self.db)
        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "AC_NODE_TOKEN": "env-shared-secret-sentinel",
                "AC_NODE_TOKENS": '{"N3":"env-per-node-secret-sentinel"}',
            },
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    def _run_cli(self, func, argv: list[str]) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = func(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_export_completeness_determinism_digest_and_readonly(self) -> None:
        before = _db_snapshot(self.db)
        bundle = export_audit_bundle(self.db)
        after = _db_snapshot(self.db)
        self.assertEqual(before, after)
        self.assertEqual(bundle["manifest"]["schema"], EXPORT_SCHEMA)
        self.assertEqual(bundle["manifest"]["tool"], audit_export.TOOL)
        self.assertIsNone(bundle["manifest"]["filters"]["taskIds"])
        self.assertTrue(bundle["manifest"]["filters"]["includeFullManifests"])
        self.assertFalse(bundle["manifest"]["filters"]["includePrompts"])
        self.assertEqual(
            [task["taskId"] for task in bundle["tasks"]],
            ["task-1", "task-2"],
        )
        self.assertTrue(verify_bundle_digest(bundle))
        self.assertEqual(
            bundle["bundleDigest"],
            compute_bundle_digest(bundle),
        )
        self.assertRegex(bundle["bundleDigest"], r"^sha256:[0-9a-f]{64}$")
        counts = bundle["manifest"]["counts"]
        self.assertEqual(counts["tasks"], 2)
        for section in audit_export.SECTION_ORDER:
            self.assertIn(section, counts)
            self.assertEqual(
                counts[section],
                sum(len(task[section]) for task in bundle["tasks"]),
            )

        task1 = next(
            task for task in bundle["tasks"] if task["taskId"] == "task-1"
        )
        task2 = next(
            task for task in bundle["tasks"] if task["taskId"] == "task-2"
        )
        self.assertEqual(task1["task"]["phase"], "AWAITING_ACCEPTANCE")
        self.assertEqual(task1["task"]["currentRunId"], "run-1")
        self.assertEqual(task1["task"]["currentRunEpoch"], "1")
        self.assertIsNone(task1["task"]["latestControlCommand"])
        self.assertEqual(task2["task"]["phase"], "CANCELLED")
        self.assertEqual(
            task2["task"]["latestControlCommand"]["commandId"],
            self.facts["stop2_command"],
        )
        self.assertEqual(
            task2["task"]["latestControlCommand"]["status"],
            "APPLIED",
        )
        self.assertEqual(len(task1["goalVersions"]), 1)
        self.assertIn("allow", task1["goalVersions"][0])
        self.assertIn("acceptanceRefs", task1["goalVersions"][0])
        self.assertEqual(len(task1["runs"]), 1)
        self.assertEqual(task1["runs"][0]["epoch"], "1")
        self.assertEqual(len(task1["leases"]), 1)
        self.assertEqual(task1["leases"][0]["epoch"], "1")
        self.assertEqual(len(task1["approvals"]), 2)
        approval = next(
            item
            for item in task1["approvals"]
            if item["approvalId"] == "approval-1"
        )
        self.assertEqual(approval["state"], "DECIDED")
        self.assertEqual(approval["actor"], "actor:U7")
        self.assertEqual(approval["choice"], "CORRECT")
        self.assertIsInstance(approval["boundFacts"], dict)
        self.assertIsInstance(approval["choices"], list)
        final_approval = next(
            item
            for item in task1["approvals"]
            if item["approvalId"] == "approval-2"
        )
        self.assertEqual(final_approval["kind"], "FINAL")
        self.assertEqual(final_approval["state"], "PENDING")
        self.assertEqual(len(task1["commands"]), 2)
        by_command = {
            command["commandId"]: command for command in task1["commands"]
        }
        self.assertEqual(by_command["cmd-1"]["status"], "APPLIED")
        self.assertEqual(
            by_command["cmd-1"]["nativeReceipt"]["status"],
            "APPLIED",
        )
        self.assertEqual(by_command["cmd-2"]["kind"], "CORRECT")
        self.assertEqual(
            by_command["cmd-2"]["consumptionId"],
            "consumption-1",
        )
        self.assertIn("nativeReceipt", by_command["cmd-2"])
        self.assertEqual(len(task1["evidenceBundles"]), 1)
        self.assertTrue(task1["evidenceBundles"][0]["acceptanceEligible"])
        self.assertIsInstance(
            task1["evidenceBundles"][0]["assertionResults"],
            list,
        )
        self.assertEqual(
            [item["manifestId"] for item in task1["contextManifests"]],
            [
                self.facts["manifest_ids"][0],
                self.facts["manifest_ids"][1],
                self.facts["manifest_ids"][4],
            ],
        )
        for item in task1["contextManifests"]:
            self.assertIn("manifest", item)
            self.assertIsInstance(item["manifest"], dict)
        self.assertEqual(
            [event["eventId"] for event in task1["runEvents"]],
            ["EVT-OLD-1", "EVT-NEW-1"],
        )
        self.assertTrue(
            all("payload" in event for event in task1["runEvents"])
        )
        self.assertTrue(task1["taskEvents"])
        self.assertTrue(
            all(
                isinstance(event["outboxId"], int)
                and "eventType" in event
                and "payload" in event
                for event in task1["taskEvents"]
            )
        )
        self.assertEqual(
            [item["manifestId"] for item in task2["contextManifests"]],
            [self.facts["manifest_ids"][2], self.facts["manifest_ids"][3]],
        )
        self.assertEqual(
            [event["eventId"] for event in task2["runEvents"]],
            ["EVT-OLD-2"],
        )

        # Deterministic repeat export and digest.
        bundle_again = export_audit_bundle(self.db)
        self.assertEqual(bundle_again, bundle)
        self.assertEqual(
            encode_bundle(bundle, fmt="json"),
            encode_bundle(bundle_again, fmt="json"),
        )
        # JSONL is valid, deterministic, and reconstructs the same digest.
        jsonl = encode_bundle(bundle, fmt="jsonl")
        lines = jsonl.splitlines()
        records = [json.loads(line) for line in lines]
        self.assertEqual(records[0]["recordType"], "manifest")
        self.assertEqual(records[0]["bundleDigest"], bundle["bundleDigest"])
        self.assertEqual(
            [record["task"]["taskId"] for record in records[1:]],
            ["task-1", "task-2"],
        )
        jsonl_path = self.tmp / "bundle.jsonl"
        jsonl_path.write_text(jsonl, encoding="utf-8")
        loaded = load_export_file(jsonl_path)
        self.assertEqual(loaded["tasks"], bundle["tasks"])
        self.assertEqual(loaded["manifest"], bundle["manifest"])
        self.assertTrue(verify_bundle_digest(loaded))

        # No coordinator tokens or pairing/device secrets leak into exports.
        text = encode_bundle(bundle, fmt="json")
        for secret in (
            "env-shared-secret-sentinel",
            "env-per-node-secret-sentinel",
            self.facts["pairing_ticket"],
            self.facts["pairing_id"],
            self.facts["device_id"] or "",
        ):
            if secret:
                self.assertNotIn(secret, text)

    def test_export_task_and_time_filters(self) -> None:
        only_one = export_audit_bundle(self.db, task_ids=["task-1"])
        self.assertEqual(
            [task["taskId"] for task in only_one["tasks"]],
            ["task-1"],
        )
        self.assertEqual(only_one["manifest"]["filters"]["taskIds"], ["task-1"])
        with self.assertRaises(AuditToolError):
            export_audit_bundle(self.db, task_ids=["task-missing"])
        comma = export_audit_bundle(self.db, task_ids="task-2, task-1")
        self.assertEqual(
            [task["taskId"] for task in comma["tasks"]],
            ["task-1", "task-2"],
        )

        window_bundle = export_audit_bundle(
            self.db,
            since=self.facts["t1"],
            until=self.facts["t1b"],
        )
        self.assertEqual(
            window_bundle["manifest"]["filters"]["since"],
            self.facts["t1"],
        )
        self.assertEqual(
            window_bundle["manifest"]["filters"]["until"],
            self.facts["t1b"],
        )
        self.assertEqual(
            [task["taskId"] for task in window_bundle["tasks"]],
            ["task-1", "task-2"],
        )
        task1 = next(
            task for task in window_bundle["tasks"] if task["taskId"] == "task-1"
        )
        self.assertEqual(
            [item["manifestId"] for item in task1["contextManifests"]],
            [self.facts["manifest_ids"][1]],
        )
        self.assertEqual(task1["runEvents"], [])
        self.assertEqual([item["version"] for item in task1["goalVersions"]], [])
        self.assertEqual(
            [command["commandId"] for command in task1["commands"]],
            ["cmd-2"],
        )
        self.assertEqual(
            [approval["approvalId"] for approval in task1["approvals"]],
            ["approval-1", "approval-2"],
        )
        self.assertTrue(task1["evidenceBundles"])
        task2 = next(
            task for task in window_bundle["tasks"] if task["taskId"] == "task-2"
        )
        self.assertEqual(
            [item["manifestId"] for item in task2["contextManifests"]],
            [self.facts["manifest_ids"][2], self.facts["manifest_ids"][3]],
        )
        self.assertEqual(
            [event["eventId"] for event in task2["runEvents"]],
            ["EVT-OLD-2"],
        )

        # A task whose own row is outside the window is still included when a
        # related audit row falls inside it (task-1 has t2 event/manifest).
        late_bundle = export_audit_bundle(
            self.db,
            since=self.facts["t2"],
            until=self.facts["t2"],
        )
        self.assertEqual(
            [task["taskId"] for task in late_bundle["tasks"]],
            ["task-1"],
        )
        late_task = late_bundle["tasks"][0]
        self.assertEqual(
            [item["manifestId"] for item in late_task["contextManifests"]],
            [self.facts["manifest_ids"][4]],
        )
        self.assertEqual(
            [event["eventId"] for event in late_task["runEvents"]],
            ["EVT-NEW-1"],
        )
        self.assertEqual(late_task["goalVersions"], [])
        self.assertEqual(late_task["approvals"], [])
        self.assertTrue(late_task["taskEvents"])

        # Explicit task selection still returns the task header with empty
        # sections when the window has no matching rows.
        empty_bundle = export_audit_bundle(
            self.db,
            task_ids=["task-1"],
            since="2026-11-01T00:00:00Z",
            until="2026-11-02T00:00:00Z",
        )
        self.assertEqual(len(empty_bundle["tasks"]), 1)
        span_task = empty_bundle["tasks"][0]
        self.assertEqual(span_task["taskId"], "task-1")
        for section in audit_export.SECTION_ORDER:
            self.assertEqual(span_task[section], [])

        with self.assertRaises(AuditToolError):
            export_audit_bundle(
                self.db,
                since=self.facts["t1b"],
                until=self.facts["t1"],
            )
        with self.assertRaises(AuditToolError):
            export_audit_bundle(self.db, since="not-a-date")
        with self.assertRaises(AuditToolError):
            export_audit_bundle(self.db, until="2026-13-40T00:00:00Z")

    def test_export_manifest_prompt_and_format_options(self) -> None:
        summary = export_audit_bundle(
            self.db,
            include_full_manifests=False,
            include_prompts=False,
        )
        self.assertFalse(
            summary["manifest"]["filters"]["includeFullManifests"]
        )
        for task in summary["tasks"]:
            for item in task["contextManifests"]:
                self.assertNotIn("manifest", item)
                self.assertIn("manifestDigest", item)
                self.assertIn("p0Digest", item)
        self.assertFalse(summary["manifest"]["promptHandling"]["included"])
        self.assertFalse(summary["manifest"]["promptHandling"]["available"])

        with_prompts = export_audit_bundle(
            self.db,
            include_full_manifests=True,
            include_prompts=True,
        )
        self.assertTrue(
            with_prompts["manifest"]["filters"]["includePrompts"]
        )
        self.assertTrue(with_prompts["manifest"]["promptHandling"]["included"])
        self.assertFalse(with_prompts["manifest"]["promptHandling"]["available"])
        for task in with_prompts["tasks"]:
            for item in task["contextManifests"]:
                self.assertIn("manifest", item)

        # CLI JSON/JSONL output, include/exclude flags, and stdout.
        json_out = self.tmp / "cli-bundle.json"
        code, stdout, stderr = self._run_cli(
            audit_export.main,
            [
                "--db",
                str(self.db),
                "--task",
                "task-1",
                "--format",
                "json",
                "--exclude-full-manifests",
                "--exclude-prompts",
                "--out",
                str(json_out),
            ],
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stdout, "")
        cli_bundle = json.loads(json_out.read_text(encoding="utf-8"))
        self.assertEqual(
            cli_bundle["manifest"]["filters"]["taskIds"],
            ["task-1"],
        )
        self.assertFalse(
            cli_bundle["manifest"]["filters"]["includeFullManifests"]
        )
        self.assertFalse(cli_bundle["manifest"]["filters"]["includePrompts"])
        for item in cli_bundle["tasks"][0]["contextManifests"]:
            self.assertNotIn("manifest", item)

        jsonl_out = self.tmp / "cli-bundle.jsonl"
        code, stdout, stderr = self._run_cli(
            audit_export.main,
            [
                "--db",
                str(self.db),
                "--task",
                "task-2",
                "--format",
                "jsonl",
                "--include-full-manifests",
                "--include-prompts",
                "--out",
                str(jsonl_out),
            ],
        )
        self.assertEqual(code, 0, stderr)
        lines = [
            json.loads(line)
            for line in jsonl_out.read_text(encoding="utf-8").splitlines()
        ]
        self.assertEqual(lines[0]["recordType"], "manifest")
        self.assertTrue(
            lines[0]["manifest"]["filters"]["includePrompts"]
        )
        self.assertEqual(lines[1]["task"]["taskId"], "task-2")
        loaded = load_export_file(jsonl_out)
        self.assertTrue(verify_bundle_digest(loaded))

        code, stdout, stderr = self._run_cli(
            audit_export.main,
            ["--db", str(self.db), "--task", "task-1"],
        )
        self.assertEqual(code, 0, stderr)
        stdout_bundle = json.loads(stdout)
        self.assertTrue(verify_bundle_digest(stdout_bundle))
        self.assertEqual(
            stdout_bundle["tasks"][0]["taskId"],
            "task-1",
        )

    def test_export_reads_live_wal_without_mutating_files(self) -> None:
        live_db = self.tmp / "live.sqlite3"
        store = SqliteStore(live_db)
        self.addCleanup(store.close)
        clock = FakeClock(datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc))
        service = TaskService(
            store,
            clock=clock,
            ids=SequenceIdGenerator(),
        )
        create_task(service)
        before = _db_snapshot(live_db)
        bundle = export_audit_bundle(live_db)
        after = _db_snapshot(live_db)
        self.assertEqual(
            [task["taskId"] for task in bundle["tasks"]],
            ["task-1"],
        )
        self.assertEqual(before, after)
        self.assertTrue(verify_bundle_digest(bundle))

    def test_retention_dry_run_and_active_task_protection(self) -> None:
        cutoff = "2026-12-10T00:00:00Z"
        now = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
        before = _db_snapshot(self.db)
        plan = build_retention_plan(self.db, cutoff, now=now)
        after = _db_snapshot(self.db)
        self.assertEqual(before, after)
        self.assertEqual(plan["mode"], "dry-run")
        self.assertTrue(plan["dryRun"])
        self.assertFalse(plan["applied"])
        self.assertEqual(plan["cutoff"], cutoff)
        self.assertFalse(plan["noop"])
        protected = {
            task["taskId"]: task for task in plan["protectedTasks"]
        }
        self.assertIn("task-1", protected)
        self.assertIn("phase:AWAITING_ACCEPTANCE", protected["task-1"]["reasons"])
        self.assertNotIn("task-2", protected)
        candidates = plan["candidates"]
        self.assertEqual(
            [item["manifestId"] for item in candidates["contextManifests"]],
            [self.facts["manifest_ids"][2], self.facts["manifest_ids"][3]],
        )
        self.assertEqual(
            [item["eventId"] for item in candidates["runEvents"]],
            ["EVT-OLD-2"],
        )
        self.assertTrue(candidates["outbox"])
        self.assertTrue(
            all(item["taskId"] == "task-2" for item in candidates["outbox"])
        )
        self.assertEqual(plan["counts"]["total"], 2 + 1 + len(candidates["outbox"]))
        self.assertEqual(
            plan["wouldDelete"],
            plan["counts"],
        )
        self.assertGreater(
            plan["skipped"]["contextManifests"]["protected"],
            0,
        )
        self.assertGreater(plan["skipped"]["runEvents"]["protected"], 0)
        self.assertGreater(plan["skipped"]["outbox"]["protected"], 0)

        # Dry-run via CLI is read-only and emits valid JSON.
        code, stdout, stderr = self._run_cli(
            audit_retention.main,
            ["--db", str(self.db), "--cutoff", cutoff],
        )
        self.assertEqual(code, 0, stderr)
        cli_plan = json.loads(stdout)
        self.assertEqual(cli_plan["counts"], plan["counts"])
        self.assertEqual(after, _db_snapshot(self.db))

    def test_retention_protects_active_runs_and_unexpired_leases(self) -> None:
        cutoff = "2026-12-10T00:00:00Z"
        now = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
        conn = sqlite3.connect(self.db)
        try:
            conn.execute(
                "UPDATE runs SET state = 'ACTIVE' WHERE run_id = 'run-2'"
            )
            conn.commit()
        finally:
            conn.close()
        plan = build_retention_plan(self.db, cutoff, now=now)
        protected = {
            task["taskId"]: task for task in plan["protectedTasks"]
        }
        self.assertIn("task-2", protected)
        self.assertTrue(
            any(reason.startswith("active_run:") for reason in protected["task-2"]["reasons"])
        )
        self.assertEqual(plan["counts"]["total"], 0)
        self.assertTrue(plan["noop"])

        conn = sqlite3.connect(self.db)
        try:
            conn.execute(
                "UPDATE runs SET state = 'CLOSED' WHERE run_id = 'run-2'"
            )
            conn.execute(
                "UPDATE leases SET expires_at = '2026-12-21T00:00:00Z' "
                "WHERE task_id = 'task-2'"
            )
            conn.commit()
        finally:
            conn.close()
        lease_plan = build_retention_plan(self.db, cutoff, now=now)
        lease_protected = {
            task["taskId"]: task for task in lease_plan["protectedTasks"]
        }
        self.assertIn("task-2", lease_protected)
        self.assertIn("lease:unexpired", lease_protected["task-2"]["reasons"])
        self.assertEqual(lease_plan["counts"]["total"], 0)
        expired_plan = build_retention_plan(
            self.db,
            cutoff,
            now=datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc),
        )
        self.assertGreater(expired_plan["counts"]["total"], 0)
        self.assertNotIn(
            "task-2",
            {task["taskId"] for task in expired_plan["protectedTasks"]},
        )

        conn = sqlite3.connect(self.db)
        try:
            conn.execute(
                "UPDATE tasks SET phase = 'BLOCKED' WHERE task_id = 'task-2'"
            )
            conn.commit()
        finally:
            conn.close()
        blocked_plan = build_retention_plan(
            self.db,
            cutoff,
            now=datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc),
        )
        blocked = {
            task["taskId"]: task for task in blocked_plan["protectedTasks"]
        }
        self.assertIn("task-2", blocked)
        self.assertIn("phase:BLOCKED", blocked["task-2"]["reasons"])
        self.assertEqual(blocked_plan["counts"]["total"], 0)

    def test_retention_preserves_orphan_and_invalid_timestamp_rows(self) -> None:
        cutoff = "2026-12-10T00:00:00Z"
        now = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
        manifest_json = json.dumps(context_manifest(plan_ref="S-BAD"))
        conn = sqlite3.connect(self.db)
        try:
            conn.execute(
                """
                INSERT INTO context_manifests(
                    manifest_id, run_id, task_id, command_id, goal_version,
                    manifest_json, p0_digest, manifest_digest, created_at
                ) VALUES (?, 'run-2', 'task-2', ?, '1', ?, ?, ?, ?)
                """,
                (
                    "manifest-bad-ts",
                    self.facts["task2"].command_id,
                    manifest_json,
                    "sha256:p0-goal-G1",
                    "sha256:bad-ts",
                    "not-a-timestamp",
                ),
            )
            conn.execute(
                """
                INSERT INTO outbox(
                    aggregate_type, aggregate_id, event_type, payload_json,
                    status, created_at, task_id
                ) VALUES ('system', 'orphan-1', 'OrphanAuditEvent', ?, 'PENDING', ?, NULL)
                """,
                (json.dumps({"note": "orphan old row"}), self.facts["t0"]),
            )
            conn.commit()
            orphan_outbox_id = conn.execute(
                "SELECT MAX(outbox_id) FROM outbox"
            ).fetchone()[0]
        finally:
            conn.close()

        plan = build_retention_plan(self.db, cutoff, now=now)
        self.assertEqual(plan["skipped"]["outbox"]["unknownTask"], 1)
        self.assertEqual(plan["skipped"]["contextManifests"]["invalidTimestamp"], 1)
        candidate_manifests = {
            item["manifestId"] for item in plan["candidates"]["contextManifests"]
        }
        self.assertNotIn("manifest-bad-ts", candidate_manifests)
        self.assertNotIn(
            orphan_outbox_id,
            [item["outboxId"] for item in plan["candidates"]["outbox"]],
        )

        export_path = self.tmp / "export-with-orphans.json"
        export_path.write_text(
            encode_bundle(export_audit_bundle(self.db), fmt="json"),
            encoding="utf-8",
        )
        result = apply_retention(
            self.db,
            cutoff,
            export_path=export_path,
            now=now,
        )
        self.assertEqual(result["deleted"], result["counts"])
        db = SqliteStore(self.db, initialize=False)
        try:
            self.assertIsNotNone(
                db.query_one(
                    "SELECT manifest_id FROM context_manifests "
                    "WHERE manifest_id = 'manifest-bad-ts'"
                )
            )
            self.assertIsNotNone(
                db.query_one(
                    "SELECT outbox_id FROM outbox WHERE outbox_id = ?",
                    (orphan_outbox_id,),
                )
            )
        finally:
            db.close()

    def test_retention_apply_requires_export_and_is_idempotent(self) -> None:
        cutoff = "2026-12-10T00:00:00Z"
        now = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
        before = _db_snapshot(self.db)

        with self.assertRaises(AuditToolError):
            apply_retention(self.db, cutoff, export_path=None, now=now)  # type: ignore[arg-type]
        code, _, stderr = self._run_cli(
            audit_retention.main,
            ["--db", str(self.db), "--cutoff", cutoff, "--apply"],
        )
        self.assertEqual(code, 2)
        self.assertIn("--export", stderr)
        code, _, stderr = self._run_cli(
            audit_retention.main,
            [
                "--db",
                str(self.db),
                "--cutoff",
                cutoff,
                "--apply",
                "--confirm",
            ],
        )
        self.assertEqual(code, 2)
        self.assertIn("--export", stderr)
        self.assertEqual(_db_snapshot(self.db), before)

        # A partial export does not cover the terminal task's candidates.
        partial_export = self.tmp / "partial.json"
        partial_export.write_text(
            encode_bundle(
                export_audit_bundle(self.db, task_ids=["task-1"]),
                fmt="json",
            ),
            encoding="utf-8",
        )
        with self.assertRaises(AuditToolError):
            apply_retention(
                self.db,
                cutoff,
                export_path=partial_export,
                now=now,
            )
        self.assertEqual(_db_snapshot(self.db), before)

        # Add a legacy outbox row whose task is only in the payload; the
        # export resolves it and retention includes/deletes it.
        conn = sqlite3.connect(self.db)
        try:
            conn.execute(
                """
                INSERT INTO outbox(
                    aggregate_type, aggregate_id, event_type, payload_json,
                    status, created_at, task_id
                ) VALUES ('task', 'task-2', 'LegacyAuditEvent', ?, 'PENDING', ?, NULL)
                """,
                (
                    json.dumps(
                        {
                            "taskId": "task-2",
                            "note": "legacy audit row with null task_id",
                        }
                    ),
                    self.facts["t1"],
                ),
            )
            conn.commit()
            legacy_outbox_id = conn.execute(
                "SELECT MAX(outbox_id) FROM outbox"
            ).fetchone()[0]
        finally:
            conn.close()
        plan = build_retention_plan(self.db, cutoff, now=now)
        self.assertIn(
            legacy_outbox_id,
            [item["outboxId"] for item in plan["candidates"]["outbox"]],
        )

        export_path = self.tmp / "full-export.jsonl"
        export_path.write_text(
            encode_bundle(export_audit_bundle(self.db), fmt="jsonl"),
            encoding="utf-8",
        )
        result = apply_retention(
            self.db,
            cutoff,
            export_path=export_path,
            now=now,
        )
        self.assertEqual(result["mode"], "apply")
        self.assertTrue(result["applied"])
        self.assertFalse(result["dryRun"])
        self.assertEqual(result["deleted"], plan["counts"])
        self.assertEqual(result["candidates"], plan["candidates"])
        self.assertTrue(result["export"]["coversCandidates"])
        db = SqliteStore(self.db, initialize=False)
        try:
            remaining_manifests = [
                row["manifest_id"]
                for row in db.query_all(
                    "SELECT manifest_id FROM context_manifests ORDER BY rowid"
                )
            ]
            remaining_events = [
                row["event_id"]
                for row in db.query_all(
                    "SELECT event_id FROM run_events ORDER BY event_id"
                )
            ]
            remaining_outbox_ids = {
                row["outbox_id"]
                for row in db.query_all("SELECT outbox_id FROM outbox")
            }
            # Core records and active-task audit rows are preserved.
            self.assertEqual(db.query_one("SELECT COUNT(*) AS n FROM tasks")["n"], 2)
            self.assertEqual(db.query_one("SELECT COUNT(*) AS n FROM goal_versions")["n"], 2)
            self.assertEqual(db.query_one("SELECT COUNT(*) AS n FROM approvals")["n"], 2)
            self.assertEqual(db.query_one("SELECT COUNT(*) AS n FROM commands")["n"], 4)
            self.assertEqual(db.query_one("SELECT COUNT(*) AS n FROM evidence_bundles")["n"], 1)
            self.assertEqual(db.query_one("SELECT COUNT(*) AS n FROM runs")["n"], 2)
            self.assertEqual(db.query_one("SELECT COUNT(*) AS n FROM leases")["n"], 2)
        finally:
            db.close()
        self.assertEqual(
            remaining_manifests,
            [
                self.facts["manifest_ids"][0],
                self.facts["manifest_ids"][1],
                self.facts["manifest_ids"][4],
            ],
        )
        self.assertEqual(remaining_events, ["EVT-NEW-1", "EVT-OLD-1"])
        self.assertNotIn(legacy_outbox_id, remaining_outbox_ids)
        # Task-2's old outbox rows were removed; task-1 rows remain.
        db = SqliteStore(self.db, initialize=False)
        try:
            task_outbox = {
                row["task_id"]: row["n"]
                for row in db.query_all(
                    "SELECT task_id, COUNT(*) AS n FROM outbox GROUP BY task_id"
                )
            }
            self.assertNotIn("task-2", task_outbox)
            self.assertGreater(task_outbox.get("task-1", 0), 0)
        finally:
            db.close()

        # Second apply with the same export is an idempotent no-op.
        after_first = _db_snapshot(self.db)
        second = apply_retention(
            self.db,
            cutoff,
            export_path=export_path,
            now=now,
        )
        self.assertTrue(second["noop"])
        self.assertEqual(second["deleted"]["total"], 0)
        self.assertEqual(_db_snapshot(self.db), after_first)

        # CLI apply with explicit confirmation/export is also a safe no-op.
        code, stdout, stderr = self._run_cli(
            audit_retention.main,
            [
                "--db",
                str(self.db),
                "--cutoff",
                cutoff,
                "--apply",
                "--export",
                str(export_path),
                "--confirm",
            ],
        )
        self.assertEqual(code, 0, stderr)
        cli_result = json.loads(stdout)
        self.assertTrue(cli_result["applied"])
        self.assertTrue(cli_result["noop"])
        self.assertEqual(_db_snapshot(self.db), after_first)

    def test_retention_rejects_tampered_or_noncovering_exports(self) -> None:
        cutoff = "2026-12-10T00:00:00Z"
        now = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
        export_path = self.tmp / "bundle.json"
        export_path.write_text(
            encode_bundle(export_audit_bundle(self.db), fmt="json"),
            encoding="utf-8",
        )
        tampered = json.loads(export_path.read_text(encoding="utf-8"))
        tampered["tasks"][0]["task"]["phase"] = "TAMPERED"
        tampered_path = self.tmp / "tampered.json"
        tampered_path.write_text(json.dumps(tampered), encoding="utf-8")
        before = _db_snapshot(self.db)
        with self.assertRaises(AuditToolError):
            apply_retention(
                self.db,
                cutoff,
                export_path=tampered_path,
                now=now,
            )
        self.assertEqual(_db_snapshot(self.db), before)

        # A valid export that does not cover the terminal task's old rows.
        noncovering = self.tmp / "noncovering.json"
        noncovering.write_text(
            encode_bundle(
                export_audit_bundle(
                    self.db,
                    since="2026-11-01T00:00:00Z",
                    until="2026-11-02T00:00:00Z",
                ),
                fmt="json",
            ),
            encoding="utf-8",
        )
        with self.assertRaises(AuditToolError):
            apply_retention(
                self.db,
                cutoff,
                export_path=noncovering,
                now=now,
            )
        self.assertEqual(_db_snapshot(self.db), before)

        # Malformed export file and missing export file fail safely.
        bad_export = self.tmp / "bad-export.json"
        bad_export.write_text("{not-json", encoding="utf-8")
        with self.assertRaises(AuditToolError):
            apply_retention(
                self.db,
                cutoff,
                export_path=bad_export,
                now=now,
            )
        with self.assertRaises(AuditToolError):
            apply_retention(
                self.db,
                cutoff,
                export_path=self.tmp / "missing.json",
                now=now,
            )
        self.assertEqual(_db_snapshot(self.db), before)

    def test_error_handling_missing_db_invalid_inputs_and_readonly_files(self) -> None:
        missing = self.tmp / "missing.sqlite3"
        with self.assertRaises(AuditToolError):
            export_audit_bundle(missing)
        self.assertFalse(missing.exists())
        code, _, stderr = self._run_cli(
            audit_export.main,
            ["--db", str(missing)],
        )
        self.assertEqual(code, 2)
        self.assertIn("not found", stderr)
        out_path = self.tmp / "should-not-exist.json"
        code, _, _ = self._run_cli(
            audit_export.main,
            ["--db", str(missing), "--out", str(out_path)],
        )
        self.assertEqual(code, 2)
        self.assertFalse(out_path.exists())
        before = _db_snapshot(self.db)
        code, _, stderr = self._run_cli(
            audit_export.main,
            ["--db", str(self.db), "--out", str(self.db)],
        )
        self.assertEqual(code, 2)
        self.assertIn("overwrite the database", stderr)
        self.assertEqual(_db_snapshot(self.db), before)
        export_path = self.tmp / "guard-export.json"
        export_path.write_text(
            encode_bundle(export_audit_bundle(self.db), fmt="json"),
            encoding="utf-8",
        )
        code, _, stderr = self._run_cli(
            audit_retention.main,
            [
                "--db",
                str(self.db),
                "--cutoff",
                "2026-12-10T00:00:00Z",
                "--apply",
                "--export",
                str(export_path),
                "--out",
                str(export_path),
            ],
        )
        self.assertEqual(code, 2)
        self.assertIn("overwrite the audit export", stderr)
        self.assertEqual(_db_snapshot(self.db), before)

        empty_db = self.tmp / "empty.sqlite3"
        sqlite3.connect(empty_db).close()
        with self.assertRaises(AuditToolError):
            export_audit_bundle(empty_db)
        with self.assertRaises(AuditToolError):
            build_retention_plan(empty_db, "2026-12-10T00:00:00Z")
        not_db = self.tmp / "not-a-db.bin"
        not_db.write_bytes(b"this is not sqlite")
        with self.assertRaises(AuditToolError):
            export_audit_bundle(not_db)

        with self.assertRaises(AuditToolError):
            export_audit_bundle(self.db, task_ids=["task-unknown"])
        with self.assertRaises(AuditToolError):
            build_retention_plan(self.db, "not-a-cutoff")
        with self.assertRaises(AuditToolError):
            build_retention_plan(missing, "2026-12-10T00:00:00Z")
        code, _, stderr = self._run_cli(
            audit_retention.main,
            ["--db", str(missing), "--cutoff", "2026-12-10T00:00:00Z"],
        )
        self.assertEqual(code, 2)
        self.assertIn("not found", stderr)
        code, _, stderr = self._run_cli(
            audit_export.main,
            ["--db", str(self.db), "--since", "bad-date"],
        )
        self.assertEqual(code, 2)
        self.assertIn("since", stderr)
        code, _, stderr = self._run_cli(
            audit_retention.main,
            ["--db", str(self.db), "--cutoff", "bad-date"],
        )
        self.assertEqual(code, 2)
        self.assertIn("cutoff", stderr)
        code, _, stderr = self._run_cli(
            audit_retention.main,
            [
                "--db",
                str(self.db),
                "--cutoff",
                "2026-12-10T00:00:00Z",
                "--apply",
                "--export",
                str(self.tmp / "missing-export.json"),
            ],
        )
        self.assertEqual(code, 2)
        self.assertIn("export file not found", stderr)
        directory_out = self.tmp / "a-directory"
        directory_out.mkdir()
        with self.assertRaises(AuditToolError):
            audit_export._write_text("{}", directory_out)

        # Read-only DB file permits export and retention dry-run.
        original_mode = self.db.stat().st_mode
        os.chmod(self.db, 0o444)
        self.addCleanup(lambda: os.chmod(self.db, original_mode))
        export_audit_bundle(self.db)
        build_retention_plan(
            self.db,
            "2026-12-10T00:00:00Z",
            now=datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc),
        )

    def test_module_cli_subprocess_invocation(self) -> None:
        export_out = self.tmp / "subprocess-export.json"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "services.coordinator.audit_export",
                "--db",
                str(self.db),
                "--task",
                "task-1",
                "--out",
                str(export_out),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        bundle = json.loads(export_out.read_text(encoding="utf-8"))
        self.assertTrue(verify_bundle_digest(bundle))
        self.assertEqual(bundle["tasks"][0]["taskId"], "task-1")

        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "services.coordinator.audit_retention",
                "--db",
                str(self.db),
                "--cutoff",
                "2026-12-10T00:00:00Z",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = json.loads(result.stdout)
        self.assertEqual(plan["mode"], "dry-run")
        self.assertIn("task-1", {t["taskId"] for t in plan["protectedTasks"]})


if __name__ == "__main__":
    unittest.main()
