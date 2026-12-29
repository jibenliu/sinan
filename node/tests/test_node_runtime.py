import hashlib
import tempfile
import unittest
from pathlib import Path

from node.core.application.runtime import NodeRuntime
from node.core.application.runtime import (
    APPROVAL_CANCEL_IDLE_APPLIED_REASON,
    NATIVE_CANCEL_UNSUPPORTED_REASON,
    REPLAN_APPLIED_REASON,
)
from node.core.application.verifier import AssertionSpec
from node.core.ports.harness import HarnessGuardProfile, HarnessResult
from node.storage.sqlite.store import LocalNodeStore
from node.workspace import LocalWorkspaceManager
from services.coordinator.tests.helpers import (
    create_task,
    goal_with_acceptance_refs,
    make_service,
)


class FakeHarness:
    def __init__(self, *, write_capable=True):
        self.calls = []
        self.prompts = []
        self.write_capable = write_capable

    def guard_profile(self):
        return HarnessGuardProfile(
            harness="codex",
            write_mode="workspace-write",
            write_capable=self.write_capable,
            supported=True,
            native_policy="test fake",
        )

    def execute(self, *, command, claim, workspace, prompt=None):
        kind = command.get("kind")
        self.prompts.append(prompt)
        self.calls.append(
            {
                "commandId": command["commandId"],
                "kind": kind,
                "runId": claim["runId"],
                "workspaceId": workspace.workspace_id if workspace else None,
            }
        )
        if kind == "CANCEL_RUN":
            return HarnessResult(
                status="UNKNOWN",
                reason="cancel requires a concurrent turn controller",
            )
        return HarnessResult(
            status="APPLIED",
            native_ref=f"fake:{command['commandId']}",
        )


class ServiceCoordinator:
    """In-process adapter for the node runtime's coordinator port."""

    def __init__(self, service):
        self.service = service

    def heartbeat(
        self,
        node_id,
        *,
        device_version,
        capabilities,
        current_lease,
        last_cursor,
        project_id=None,
        harness=None,
        capability_ref=None,
    ):
        return self.service.heartbeat(
            node_id,
            device_version=device_version,
            capabilities=capabilities,
            current_lease=current_lease,
            last_cursor=last_cursor,
            project_id=project_id,
            harness=harness,
            capability_ref=capability_ref,
        )

    def pull_commands(
        self,
        node_id,
        *,
        after_cursor="0",
        wait_seconds=0,
    ):
        return self.service.pull_commands(
            node_id,
            after_cursor=after_cursor,
            wait_seconds=wait_seconds,
        )

    def get_task(self, task_id):
        return self.service.get_task(task_id)

    def claim_command(
        self,
        command_id,
        *,
        node_id,
        capability_ref,
        expected_epoch=None,
    ):
        return self.service.claim_command(
            command_id,
            node_id=node_id,
            capability_ref=capability_ref,
            expected_epoch=expected_epoch,
        ).to_wire()

    def open_approval(self, **kwargs):
        return self.service.open_approval(**kwargs)

    def get_approval(self, approval_id):
        return self.service.get_approval(approval_id)

    def consume_command(self, command_id, **kwargs):
        return self.service.consume_command(command_id, **kwargs)

    def submit_receipt(self, command_id, **kwargs):
        return self.service.submit_receipt(command_id, **kwargs).to_wire()

    def ingest_events(self, run_id, **kwargs):
        return self.service.ingest_events(run_id, **kwargs)

    def store_context_manifest(
        self,
        run_id,
        *,
        manifest,
        command_id=None,
        idempotency_key,
    ):
        return self.service.store_context_manifest(
            run_id,
            manifest=manifest,
            command_id=command_id,
            idempotency_key=idempotency_key,
        )

    def submit_bundle(self, run_id, **kwargs):
        return self.service.submit_bundle(run_id, **kwargs)


class NodeRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.store, self.service, self.clock = make_service()
        self.local = LocalNodeStore(":memory:")
        self.addCleanup(self.local.close)
        self.addCleanup(self.store.close)
        self.runtime = NodeRuntime(
            node_id="N3",
            capability_ref="K1",
            coordinator=ServiceCoordinator(self.service),
            store=self.local,
            clock=self.clock.now,
        )

    def test_tick_persists_then_claims_and_starts_lease(self):
        created = create_task(self.service)
        summary = self.runtime.tick()

        self.assertEqual(summary["pulled"], 1)
        self.assertEqual(summary["inserted"], 1)
        self.assertEqual(summary["claimed"], ["cmd-1"])
        self.assertEqual(summary["pending"], 0)
        self.assertEqual(summary["nextCursor"], "1")
        self.assertEqual(summary["lease"]["taskId"], "task-1")
        self.assertEqual(summary["lease"]["runId"], "run-1")
        self.assertEqual(summary["lease"]["epoch"], "1")
        self.assertEqual(self.local.pending_commands(), [])
        self.assertEqual(self.local.get_last_cursor(), "1")
        events = self.local.events()
        self.assertEqual([event["eventType"] for event in events], ["RunClaimed"])
        self.assertEqual(events[0]["payload"]["runId"], "run-1")

        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "PREPARING")
        self.assertEqual(task["rev"], "2")

    def test_second_tick_renews_lease_without_replaying_command(self):
        create_task(self.service)
        self.runtime.tick()
        self.clock.advance(30)
        summary = self.runtime.tick()

        self.assertEqual(summary["pulled"], 0)
        self.assertEqual(summary["claimed"], [])
        self.assertEqual(summary["lease"]["expiresAt"], "2026-12-22T09:01:15Z")
        self.assertEqual(len(self.local.events()), 1)
        lease = self.store.query_one(
            "SELECT * FROM leases WHERE task_id = ?",
            ("task-1",),
        )
        self.assertEqual(lease["expires_at"], "2026-12-22T09:01:15Z")

    def test_claim_failure_is_logged_and_command_stays_pending(self):
        runtime = NodeRuntime(
            node_id="N3",
            capability_ref="K2",
            coordinator=ServiceCoordinator(self.service),
            store=self.local,
            clock=self.clock.now,
        )
        create_task(self.service)
        summary = runtime.tick()
        self.assertEqual(summary["claimed"], [])
        self.assertEqual(summary["pending"], 1)
        events = self.local.events()
        self.assertEqual(
            [event["eventType"] for event in events],
            ["CommandClaimFailed"],
        )
        self.assertEqual(
            self.service.get_command("cmd-1")["status"],
            "PENDING",
        )

    def test_local_inbox_and_cursor_survive_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "node.sqlite"
            first = LocalNodeStore(path)
            page = {
                "commands": [
                    {
                        "commandId": "cmd-x",
                        "kind": "CORRECT",
                        "status": "PENDING",
                        "runId": "run-1",
                        "epoch": "1",
                        "expectedPhase": "CORRECTING",
                    }
                ],
                "nextCursor": "7",
            }
            self.assertEqual(
                first.persist_command_page(
                    page,
                    now="2026-12-22T09:00:00Z",
                ),
                1,
            )
            first.close()

            second = LocalNodeStore(path)
            self.addCleanup(second.close)
            self.assertEqual(second.get_last_cursor(), "7")
            pending = second.pending_commands()
            self.assertEqual([command["commandId"] for command in pending], ["cmd-x"])
            self.assertEqual(pending[0]["kind"], "CORRECT")

    def test_approval_bound_command_executes_with_workspace_and_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            (repo / "a.txt").write_text("one", encoding="utf-8")
            workspace_manager = LocalWorkspaceManager(Path(tmp) / "workspaces")
            harness = FakeHarness()
            runtime = NodeRuntime(
                node_id="N3",
                capability_ref="K1",
                coordinator=ServiceCoordinator(self.service),
                store=self.local,
                workspace_manager=workspace_manager,
                workspace_source=str(repo),
                harness=harness,
                clock=self.clock.now,
            )
            created = create_task(
                self.service,
                goal=goal_with_acceptance_refs("AC01"),
            )
            first = runtime.tick()
            self.assertEqual(first["claimed"], ["cmd-1"])
            self.assertEqual(first["executed"], ["cmd-1"])
            task = self.service.get_task(created.task_id)
            self.assertEqual(task["phase"], "RUNNING")
            self.assertEqual(task["rev"], "3")
            lease = self.local.get_current_lease()
            workspace = self.local.get_workspace(lease["runId"])
            self.assertIsNotNone(workspace)
            self.assertEqual(workspace.workspace_rev, "W0")

            self.service.hold_task(created.task_id, expected_rev=3)
            approval = runtime.request_approval(
                expected_task_rev=4,
                goal_version="1",
                plan_ref="S1",
                decision_ref="D1",
                original_action_digest="sha256:call-X1",
                replacement_plan_digest="sha256:kfix",
                expires_at="2026-12-22T09:15:00Z",
                idempotency_key="approval-open-1",
            )
            self.assertEqual(approval["state"], "PENDING")
            self.assertEqual(
                self.service.get_task(created.task_id)["phase"],
                "WAITING_DECISION",
            )

            decision = self.service.decide_approval(
                approval_id=approval["approvalId"],
                choice="CORRECT",
                expected_task_rev=5,
                expected_approval_rev=1,
                bound_digest=approval["boundDigest"],
                actor="actor:U7",
                idempotency_key="decision-1",
            )
            self.assertEqual(decision["taskPhase"], "CORRECTING")

            second = runtime.tick()
            self.assertEqual(second["claimed"], ["cmd-2"])
            self.assertEqual(second["executed"], ["cmd-2"])
            task = self.service.get_task(created.task_id)
            self.assertEqual(task["phase"], "RUNNING")
            self.assertEqual(task["rev"], "7")
            self.assertEqual(
                self.service.get_command("cmd-2")["status"],
                "APPLIED",
            )
            binding = self.local.get_approval_binding(lease["runId"])
            self.assertEqual(binding["state"], "DECIDED")
            self.assertEqual(len(harness.calls), 2)
            event_types = [
                event["eventType"] for event in self.local.events()
            ]
            self.assertIn("WorkspacePrepared", event_types)
            self.assertIn("CommandConsumed", event_types)
            self.assertIn("ReceiptSubmitted", event_types)
            reported = self.store.query_all(
                "SELECT * FROM run_events WHERE run_id = ? ORDER BY seq",
                (lease["runId"],),
            )
            self.assertEqual([row["seq"] for row in reported], [0, 1])
            self.assertEqual(
                [row["kind"] for row in reported],
                ["CommandExecuted", "CommandExecuted"],
            )
            assertion = AssertionSpec(
                "AC01",
                "file_sha256",
                path="a.txt",
                expected="sha256:"
                + hashlib.sha256(
                    (Path(workspace.working_copy) / "a.txt").read_bytes()
                ).hexdigest(),
            )
            verified = runtime.verify_and_submit_bundle(
                assertions=[assertion],
                plan_ref="S1",
                bundle_ref="B1",
                artifact_ref="artifact:W0",
                idempotency_key="e2-1",
            )
            self.assertTrue(verified["report"]["allPass"])
            self.assertEqual(verified["bundle"]["bundleId"], "bundle-1")
            self.assertTrue(verified["bundle"]["acceptanceEligible"])
            task_after = self.service.get_task(created.task_id)
            self.assertEqual(task_after["phase"], "AWAITING_ACCEPTANCE")
            self.assertEqual(task_after["rev"], "9")
            final_approval = self.service.get_approval(
                verified["bundle"]["approvalId"]
            )
            self.assertEqual(final_approval["kind"], "FINAL")
            self.assertEqual(final_approval["state"], "PENDING")
            self.assertEqual(final_approval["taskRev"], "9")
            final_decision = self.service.decide_approval(
                approval_id=verified["bundle"]["approvalId"],
                choice="ACCEPT",
                expected_task_rev=9,
                expected_approval_rev=1,
                bound_digest=final_approval["boundDigest"],
                actor="actor:U7",
                idempotency_key="final-decision-1",
            )
            self.assertEqual(final_decision["taskPhase"], "DONE")
            self.assertEqual(final_decision["taskRev"], "10")
            self.assertEqual(
                self.service.get_task(created.task_id)["phase"],
                "DONE",
            )

    def test_workspace_change_blocks_approval_consumption(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            (repo / "a.txt").write_text("one", encoding="utf-8")
            workspace_manager = LocalWorkspaceManager(Path(tmp) / "workspaces")
            harness = FakeHarness()
            runtime = NodeRuntime(
                node_id="N3",
                capability_ref="K1",
                coordinator=ServiceCoordinator(self.service),
                store=self.local,
                workspace_manager=workspace_manager,
                workspace_source=str(repo),
                harness=harness,
                clock=self.clock.now,
            )
            created = create_task(self.service)
            runtime.tick()
            self.service.hold_task(created.task_id, expected_rev=3)
            approval = runtime.request_approval(
                expected_task_rev=4,
                goal_version="1",
                plan_ref="S1",
                decision_ref="D1",
                original_action_digest="sha256:call-X1",
                replacement_plan_digest="sha256:kfix",
                expires_at="2026-12-22T09:15:00Z",
                idempotency_key="approval-open-1",
            )
            self.service.decide_approval(
                approval_id=approval["approvalId"],
                choice="CORRECT",
                expected_task_rev=5,
                expected_approval_rev=1,
                bound_digest=approval["boundDigest"],
                actor="actor:U7",
                idempotency_key="decision-1",
            )
            lease = self.local.get_current_lease()
            workspace = self.local.get_workspace(lease["runId"])
            changed = Path(workspace.working_copy) / "a.txt"
            # The execution guard leaves non-allowed paths read-only; an
            # out-of-band editor (or malicious bypass) must chmod first.
            changed.chmod(0o644)
            changed.write_text(
                "changed",
                encoding="utf-8",
            )

            summary = runtime.tick()
            self.assertEqual(summary["claimed"], [])
            self.assertEqual(summary["executed"], [])
            task = self.service.get_task(created.task_id)
            self.assertEqual(task["phase"], "CORRECTING")
            self.assertEqual(
                self.service.get_command("cmd-2")["status"],
                "PENDING",
            )
            event_types = [
                event["eventType"] for event in self.local.events()
            ]
            self.assertIn("WorkspaceRevisionMismatch", event_types)

    def _workspace_runtime(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        repo = root / "repo"
        (repo / "web").mkdir(parents=True)
        (repo / "web" / "index.html").write_text(
            "baseline",
            encoding="utf-8",
        )
        harness = FakeHarness()
        runtime = NodeRuntime(
            node_id="N3",
            capability_ref="K1",
            coordinator=ServiceCoordinator(self.service),
            store=self.local,
            workspace_manager=LocalWorkspaceManager(root / "workspaces"),
            workspace_source=str(repo),
            harness=harness,
            clock=self.clock.now,
            project_id="P9",
            harness_name="codex",
        )
        return runtime, harness

    def _open_correction_approval(self, runtime, created):
        self.service.hold_task(created.task_id, expected_rev=3)
        return runtime.request_approval(
            expected_task_rev=4,
            goal_version="1",
            plan_ref="S1",
            decision_ref="D1",
            original_action_digest="sha256:call-X1",
            replacement_plan_digest="sha256:kfix",
            expires_at="2026-12-22T09:15:00Z",
            idempotency_key="approval-open-1",
        )

    def test_heartbeat_self_registers_node_before_task_creation(self):
        runtime = NodeRuntime(
            node_id="N3",
            capability_ref="K1",
            coordinator=ServiceCoordinator(self.service),
            store=self.local,
            clock=self.clock.now,
            project_id="P9",
            harness_name="codex",
            capabilities=[
                {
                    "action": "write",
                    "mode": "MANAGED_WRITE",
                    "modes": ["MANAGED_WRITE", "IMPLEMENT"],
                },
                {"action": "read", "mode": "READ_ONLY"},
            ],
        )
        self.assertEqual(
            self.store.query_one("SELECT COUNT(*) AS n FROM tasks")["n"],
            0,
        )
        runtime.heartbeat()
        nodes = self.service.list_nodes(
            "P9",
            harness="codex",
            required_mode="MANAGED_WRITE",
        )
        self.assertEqual([node["nodeId"] for node in nodes], ["N3"])
        self.assertEqual(nodes[0]["capabilityRef"], "K1")
        self.assertEqual(nodes[0]["environment"]["harness"], "codex")

    def test_heartbeat_omits_optional_registration_fields(self):
        self.runtime.heartbeat()
        self.assertEqual(self.service.list_nodes("P9"), [])
        row = self.store.query_one(
            "SELECT * FROM nodes WHERE node_id = 'N3'"
        )
        self.assertIsNone(row["project_id"])
        self.assertIsNone(row["harness"])
        self.assertEqual(row["capability_ref"], "K1")

    def test_control_stop_from_running_reports_unsupported(self):
        runtime, harness = self._workspace_runtime()
        created = create_task(self.service)
        first = runtime.tick()
        self.assertEqual(first["executed"], ["cmd-1"])
        lease = self.local.get_current_lease()
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "RUNNING")

        stop = self.service.request_command(
            created.task_id,
            expected_task_rev=int(task["rev"]),
            run_id=lease["runId"],
            epoch=int(lease["epoch"]),
            kind="REQUEST_STOP",
            reason="operator requested stop",
            actor="actor:U7",
            idempotency_key="p4-stop-1",
        )
        self.assertEqual(stop["phase"], "STOPPING")

        summary = runtime.tick()
        self.assertEqual(summary["claimed"], [stop["commandId"]])
        self.assertEqual(summary["executed"], [])
        task_after = self.service.get_task(created.task_id)
        self.assertEqual(task_after["phase"], "STOPPING")
        command = self.service.get_command(stop["commandId"])
        self.assertEqual(command["status"], "UNSUPPORTED")
        self.assertEqual(
            command["nativeReceipt"]["reason"],
            NATIVE_CANCEL_UNSUPPORTED_REASON,
        )
        # P4 controls do not run a harness turn or A4 consumption.
        self.assertEqual(
            [call["commandId"] for call in harness.calls],
            ["cmd-1"],
        )
        row = self.store.query_one(
            "SELECT * FROM commands WHERE command_id = ?",
            (stop["commandId"],),
        )
        self.assertIsNone(row["approval_id"])
        self.assertIsNone(row["consumption_id"])
        self.assertEqual(
            self.local.get_current_lease()["runId"],
            lease["runId"],
        )
        event_types = [event["eventType"] for event in self.local.events()]
        self.assertIn("ControlCommandUnsupported", event_types)
        self.assertIn("ReceiptSubmitted", event_types)
        self.assertEqual(self.local.pending_commands(), [])

    def test_control_cancel_run_with_pending_approval_is_not_approval_bound(self):
        runtime, harness = self._workspace_runtime()
        created = create_task(
            self.service,
            goal=goal_with_acceptance_refs("AC01"),
        )
        runtime.tick()
        approval = self._open_correction_approval(runtime, created)
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "WAITING_DECISION")

        cancel = self.service.request_command(
            created.task_id,
            expected_task_rev=int(task["rev"]),
            run_id="run-1",
            epoch=1,
            kind="CANCEL_RUN",
            reason="operator requested cancel",
            actor="actor:U7",
            idempotency_key="p4-cancel-1",
        )
        self.assertEqual(cancel["phase"], "STOPPING")

        summary = runtime.tick()
        self.assertEqual(summary["claimed"], [cancel["commandId"]])
        self.assertEqual(summary["executed"], [])
        task_after = self.service.get_task(created.task_id)
        self.assertEqual(task_after["phase"], "STOPPING")
        self.assertEqual(
            self.service.get_approval(approval["approvalId"])["state"],
            "SUPERSEDED",
        )
        command = self.service.get_command(cancel["commandId"])
        self.assertEqual(command["status"], "UNSUPPORTED")
        self.assertEqual(
            command["nativeReceipt"]["reason"],
            NATIVE_CANCEL_UNSUPPORTED_REASON,
        )
        self.assertEqual(
            [call["commandId"] for call in harness.calls],
            ["cmd-1"],
        )
        row = self.store.query_one(
            "SELECT * FROM commands WHERE command_id = ?",
            (cancel["commandId"],),
        )
        self.assertIsNone(row["approval_id"])
        self.assertIsNone(row["consumption_id"])
        self.assertEqual(self.local.get_current_lease()["runId"], "run-1")

    def test_control_replan_applies_releases_lease_and_next_run_starts(self):
        runtime, harness = self._workspace_runtime()
        created = create_task(
            self.service,
            goal=goal_with_acceptance_refs("AC01"),
        )
        runtime.tick()
        approval = self._open_correction_approval(runtime, created)
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "WAITING_DECISION")

        replan = self.service.request_command(
            created.task_id,
            expected_task_rev=int(task["rev"]),
            run_id="run-1",
            epoch=1,
            kind="REQUEST_REPLAN",
            reason="operator requested replan",
            actor="actor:U7",
            idempotency_key="p4-replan-1",
        )
        self.assertEqual(replan["phase"], "WAITING_DECISION")

        summary = runtime.tick()
        self.assertEqual(summary["claimed"], [replan["commandId"]])
        self.assertEqual(summary["executed"], [])
        task_after = self.service.get_task(created.task_id)
        self.assertEqual(task_after["phase"], "WAITING_DECISION")
        self.assertEqual(
            self.service.get_approval(approval["approvalId"])["state"],
            "SUPERSEDED",
        )
        command = self.service.get_command(replan["commandId"])
        self.assertEqual(command["status"], "APPLIED")
        self.assertEqual(
            command["nativeReceipt"]["reason"],
            REPLAN_APPLIED_REASON,
        )
        self.assertEqual(self.local.get_current_lease(), {})
        event_types = [event["eventType"] for event in self.local.events()]
        self.assertIn("ControlCommandApplied", event_types)
        self.assertIn("ControlLeaseReleased", event_types)

        revision = self.service.revise_goal(
            created.task_id,
            expected_task_rev=int(task_after["rev"]),
            parent_goal_version="1",
            goal=goal_with_acceptance_refs("AC01"),
            reason="replan with revised goal",
            actor="actor:U7",
            idempotency_key="p3-replan-1",
        )
        self.assertEqual(revision["phase"], "QUEUED")
        next_tick = runtime.tick()
        self.assertEqual(next_tick["claimed"], [revision["commandId"]])
        self.assertEqual(next_tick["executed"], [revision["commandId"]])
        final_task = self.service.get_task(created.task_id)
        self.assertEqual(final_task["goalVersion"], "2")
        self.assertEqual(final_task["phase"], "RUNNING")
        self.assertEqual(self.local.get_current_lease()["runId"], "run-2")
        self.assertEqual(
            [call["commandId"] for call in harness.calls],
            ["cmd-1", revision["commandId"]],
        )

    def test_control_replan_from_holding_without_approval_binding(self):
        runtime, harness = self._workspace_runtime()
        created = create_task(self.service)
        runtime.tick()
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "RUNNING")
        held = self.service.hold_task(created.task_id, expected_rev=3)
        self.assertEqual(held["phase"], "HOLDING")
        replan = self.service.request_command(
            created.task_id,
            expected_task_rev=int(held["rev"]),
            run_id="run-1",
            epoch=1,
            kind="REQUEST_REPLAN",
            reason="replan from holding",
            actor="actor:U7",
            idempotency_key="p4-replan-holding",
        )
        self.assertEqual(replan["phase"], "WAITING_DECISION")
        summary = runtime.tick()
        self.assertEqual(summary["claimed"], [replan["commandId"]])
        self.assertEqual(summary["executed"], [])
        command = self.service.get_command(replan["commandId"])
        self.assertEqual(command["status"], "APPLIED")
        self.assertEqual(
            self.service.get_task(created.task_id)["phase"],
            "WAITING_DECISION",
        )
        self.assertEqual(self.local.get_current_lease(), {})
        self.assertEqual(
            [call["commandId"] for call in harness.calls],
            ["cmd-1"],
        )

    def test_approval_bound_cancel_run_confirms_idle_stop_without_harness(self):
        runtime, harness = self._workspace_runtime()
        created = create_task(
            self.service,
            goal=goal_with_acceptance_refs("AC01"),
        )
        runtime.tick()
        approval = self._open_correction_approval(runtime, created)
        decision = self.service.decide_approval(
            approval_id=approval["approvalId"],
            choice="CANCEL",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="cancel-decision-1",
        )
        self.assertEqual(decision["taskPhase"], "STOPPING")
        self.assertEqual(decision["commandId"], "cmd-2")

        summary = runtime.tick()
        self.assertEqual(summary["claimed"], ["cmd-2"])
        self.assertEqual(summary["executed"], [])
        task_after = self.service.get_task(created.task_id)
        self.assertEqual(task_after["phase"], "CANCELLED")
        command = self.service.get_command("cmd-2")
        self.assertEqual(command["status"], "APPLIED")
        self.assertEqual(
            command["nativeReceipt"]["reason"],
            APPROVAL_CANCEL_IDLE_APPLIED_REASON,
        )
        row = self.store.query_one(
            "SELECT * FROM commands WHERE command_id = 'cmd-2'"
        )
        self.assertIsNotNone(row["approval_id"])
        self.assertIsNotNone(row["consumption_id"])
        run = self.store.query_one(
            "SELECT * FROM runs WHERE run_id = 'run-1'"
        )
        self.assertEqual(run["state"], "CLOSED")
        self.assertEqual(
            [call["commandId"] for call in harness.calls],
            ["cmd-1"],
        )
        event_types = [event["eventType"] for event in self.local.events()]
        self.assertIn("CommandConsumed", event_types)
        self.assertIn("ControlCommandApplied", event_types)
        self.assertIn("ControlLeaseReleased", event_types)
        self.assertEqual(self.local.get_current_lease(), {})

    def test_control_stop_does_not_require_harness_or_approval_binding(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        repo = root / "repo"
        repo.mkdir()
        (repo / "a.txt").write_text("one", encoding="utf-8")
        runtime = NodeRuntime(
            node_id="N3",
            capability_ref="K1",
            coordinator=ServiceCoordinator(self.service),
            store=self.local,
            workspace_manager=LocalWorkspaceManager(root / "workspaces"),
            workspace_source=str(repo),
            clock=self.clock.now,
            project_id="P9",
            harness_name="codex",
        )
        created = create_task(self.service)
        first = runtime.tick()
        self.assertEqual(first["claimed"], ["cmd-1"])
        self.assertEqual(first["executed"], [])
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "PREPARING")
        lease = self.local.get_current_lease()
        stop = self.service.request_command(
            created.task_id,
            expected_task_rev=int(task["rev"]),
            run_id=lease["runId"],
            epoch=int(lease["epoch"]),
            kind="REQUEST_STOP",
            reason="stop without harness",
            actor="actor:U7",
            idempotency_key="p4-stop-no-harness",
        )
        summary = runtime.tick()
        self.assertEqual(summary["claimed"], [stop["commandId"]])
        self.assertEqual(summary["executed"], [])
        command = self.service.get_command(stop["commandId"])
        self.assertEqual(command["status"], "UNSUPPORTED")
        self.assertEqual(
            self.service.get_task(created.task_id)["phase"],
            "STOPPING",
        )

    def test_control_claim_with_expired_lease_is_lease_less_and_receipted(self):
        runtime, _harness = self._workspace_runtime()
        created = create_task(self.service)
        runtime.tick()
        task = self.service.get_task(created.task_id)
        lease = self.local.get_current_lease()
        stop = self.service.request_command(
            created.task_id,
            expected_task_rev=int(task["rev"]),
            run_id=lease["runId"],
            epoch=int(lease["epoch"]),
            kind="REQUEST_STOP",
            reason="stop after lease expiry",
            actor="actor:U7",
            idempotency_key="p4-stop-expired",
        )
        self.local.set_current_lease({})
        self.clock.advance(60)
        summary = runtime.tick()
        # P4 stop/cancel for a parked STOPPING task is now claimable without a
        # lease so manual cancellation can finish after the lease expired.
        self.assertEqual(summary["claimed"], [stop["commandId"]])
        self.assertEqual(summary["executed"], [])
        self.assertEqual(
            self.service.get_command(stop["commandId"])["status"],
            "UNSUPPORTED",
        )
        self.assertEqual(
            self.service.get_task(created.task_id)["phase"],
            "STOPPING",
        )
        event_types = [event["eventType"] for event in self.local.events()]
        self.assertNotIn("CommandClaimFailed", event_types)
        self.assertIn("ControlCommandUnsupported", event_types)
        self.assertEqual(self.local.get_current_lease(), {})
