"""A3 approval-bound CANCEL_RUN idle-confirmation tests.

A3 CANCEL is only decidable in WAITING_DECISION, so no model turn is active.
After A4 validation/consumption the node confirms the idle stop directly and
never invokes the harness for CANCEL_RUN. Real CoordinatorApp + NodeRunner;
fake harness (no model call).
"""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from node.adapters.sync import CoordinatorHttpClient
from node.core.application.runtime import APPROVAL_CANCEL_IDLE_APPLIED_REASON
from node.core.application.verifier import AssertionSpec
from node.runner import NodeRunner
from node.storage.sqlite.store import LocalNodeStore
from node.tests.test_native_cancellation import NativeCancelHarness
from node.tests.test_runner import FakeHarness
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import (
    create_task,
    goal_with_acceptance_refs,
    make_service,
)


class A3CancelConfirmationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        (self.repo / "web").mkdir(parents=True)
        (self.repo / "web" / "index.html").write_text(
            "baseline page",
            encoding="utf-8",
        )
        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)
        self.local_store = LocalNodeStore(":memory:")
        self.addCleanup(self.local_store.close)
        self.server = create_server(
            CoordinatorApp(self.service),
            host="127.0.0.1",
            port=0,
        )
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(
            target=lambda: self.server.serve_forever(poll_interval=0.05),
            daemon=True,
        ).start()
        host, port = self.server.server_address[:2]
        self.base_url = f"http://{host}:{port}"
        self.user = CoordinatorHttpClient(self.base_url)
        self.node_http = CoordinatorHttpClient(
            self.base_url,
            node_id="N3",
        )
        self.created = create_task(
            self.service,
            goal=goal_with_acceptance_refs("AC01"),
        )

    def _runner(self, harness) -> NodeRunner:
        runner = NodeRunner(
            coordinator=self.node_http,
            node_id="N3",
            capability_ref="K1",
            workspace_source=str(self.repo),
            workspace_root=str(self.root / "workspaces"),
            store=self.local_store,
            harness=harness,
            assertion_specs=[
                AssertionSpec("AC01", "file_exists", path="web/index.html")
            ],
            clock=self.clock.now,
            poll_seconds=0,
            project_id="P9",
            harness_name="codex",
            cancel_poll_seconds=0.01,
        )
        self.addCleanup(runner.close)
        return runner

    def _events(self, event_type: str) -> list[dict]:
        return [
            event
            for event in self.local_store.events()
            if event["eventType"] == event_type
        ]

    def _decide_cancel(self, *, key: str = "a3-cancel-decision") -> dict:
        task = self.service.get_task("task-1")
        approval = next(
            item
            for item in task["approvals"]
            if item["kind"] == "CORRECTION"
            and item["state"] == "PENDING"
            and item["runId"] == "run-1"
        )
        return self.user.decide_approval(
            approval_id=approval["approvalId"],
            choice="CANCEL",
            expected_task_rev=int(approval["taskRev"]),
            expected_approval_rev=int(approval["approvalRev"]),
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key=key,
        )

    def _command_row(self, command_id: str) -> dict:
        return self.store.query_one(
            "SELECT * FROM commands WHERE command_id = ?",
            (command_id,),
        )

    def test_a3_cancel_confirms_idle_stop_without_harness_turn(self) -> None:
        harness = FakeHarness()
        runner = self._runner(harness)
        runner.step()
        before = self.service.get_task("task-1")
        self.assertEqual(before["phase"], "WAITING_DECISION")
        approval_id = before["approvals"][0]["approvalId"]
        self.assertEqual(before["approvals"][0]["state"], "PENDING")

        decision = self._decide_cancel()
        self.assertEqual(decision["taskPhase"], "STOPPING")
        command_id = decision["commandId"]
        task_stopping = self.service.get_task("task-1")
        self.assertEqual(task_stopping["phase"], "STOPPING")
        approval = self.service.get_approval(approval_id)
        self.assertEqual(approval["state"], "DECIDED")
        self.assertEqual(approval["choice"], "CANCEL")
        pending = self._command_row(command_id)
        self.assertEqual(pending["kind"], "CANCEL_RUN")
        self.assertEqual(pending["status"], "PENDING")
        self.assertIsNotNone(pending["approval_id"])

        result = runner.step()
        self.assertEqual(result["tick"]["claimed"], [command_id])
        self.assertEqual(result["tick"]["executed"], [])
        self.assertEqual(result["actions"], [])
        task_after = self.service.get_task("task-1")
        self.assertEqual(task_after["phase"], "CANCELLED")
        self.assertEqual(task_after["approvals"][0]["state"], "DECIDED")
        run = self.store.query_one(
            "SELECT * FROM runs WHERE run_id = 'run-1'"
        )
        self.assertEqual(run["state"], "CLOSED")
        self.assertEqual(self.local_store.get_current_lease(), {})

        command = self.service.get_command(command_id)
        self.assertEqual(command["status"], "APPLIED")
        self.assertEqual(
            command["nativeReceipt"]["reason"],
            APPROVAL_CANCEL_IDLE_APPLIED_REASON,
        )
        self.assertIsNone(command["nativeReceipt"]["nativeRef"])
        self.assertIn(
            "native idle stop confirmed",
            command["nativeReceipt"]["reason"],
        )
        self.assertNotIn(
            "turn interrupted",
            command["nativeReceipt"]["reason"],
        )
        row = self._command_row(command_id)
        self.assertIsNotNone(row["approval_id"])
        self.assertIsNotNone(row["consumption_id"])
        self.assertIsNotNone(row["consumed_at"])
        self.assertEqual(
            self.local_store.get_meta(f"approval_consumed:{approval_id}"),
            command_id,
        )
        # A3 CANCEL never invokes the harness for CANCEL_RUN, even on a
        # generic/non-native harness.
        self.assertEqual(harness.kinds, ["START_RUN"])
        events = [event["eventType"] for event in self.local_store.events()]
        self.assertEqual(events.count("CommandConsumed"), 1)
        self.assertEqual(events.count("ControlCommandApplied"), 1)
        self.assertEqual(events.count("ControlLeaseReleased"), 1)
        self.assertLess(
            events.index("CommandConsumed"),
            events.index("ControlCommandApplied"),
        )
        self.assertLess(
            events.index("ControlCommandApplied"),
            events.index("ControlLeaseReleased"),
        )
        self.assertNotIn("NativeTurnInterruptSignalled", events)
        self.assertNotIn("NativeTurnInterrupted", events)
        self.assertEqual(len(self._events("ReceiptSubmitted")), 2)
        self.assertEqual(
            len(self.service.list_context_manifests("task-1")["items"]),
            1,
        )
        self.assertEqual(len(self._events("ExecutionGuardPassed")), 1)

        # Replay/retry: no second claim, consumption or receipt.
        events_before = len(self.local_store.events())
        replay = runner.step()
        self.assertEqual(replay["tick"]["claimed"], [])
        self.assertEqual(replay["tick"]["executed"], [])
        self.assertEqual(replay["actions"], [])
        self.assertEqual(len(self.local_store.events()), events_before)
        self.assertEqual(self.local_store.get_current_lease(), {})
        self.assertEqual(
            self._command_row(command_id)["consumption_id"],
            row["consumption_id"],
        )
        self.assertEqual(self.service.get_task("task-1")["phase"], "CANCELLED")

    def test_a3_cancel_a4_consumption_replay_is_idempotent(self) -> None:
        harness = FakeHarness()
        runner = self._runner(harness)
        runner.step()
        decision = self._decide_cancel(key="a3-cancel-a4-replay")
        command_id = decision["commandId"]
        runner.step()
        row = self._command_row(command_id)
        self.assertEqual(self.service.get_task("task-1")["phase"], "CANCELLED")
        self.assertEqual(row["status"], "APPLIED")

        replay = self.node_http.consume_command(
            command_id,
            run_id=row["run_id"],
            epoch=int(row["epoch"]),
            observed_workspace_rev=row["consumption_observed_workspace_rev"],
            bound_digest=row["consumption_bound_digest"],
            capability_ref=row["consumption_capability_ref"],
            idempotency_key=f"node:N3:{command_id}:consume",
        )
        self.assertEqual(replay["consumptionId"], row["consumption_id"])
        self.assertEqual(
            self._command_row(command_id)["consumption_id"],
            row["consumption_id"],
        )
        self.assertEqual(
            self._command_row(command_id)["status"],
            "APPLIED",
        )
        self.assertEqual(self.service.get_task("task-1")["phase"], "CANCELLED")
        self.assertEqual(len(self._events("CommandConsumed")), 1)
        self.assertEqual(harness.kinds, ["START_RUN"])

    def test_a3_cancel_native_harness_is_not_interrupted_or_invoked(self) -> None:
        harness = NativeCancelHarness()
        runner = self._runner(harness)
        runner.step()
        decision = self._decide_cancel(key="a3-cancel-native")
        result = runner.step()
        self.assertEqual(result["tick"]["claimed"], [decision["commandId"]])
        self.assertEqual(result["tick"]["executed"], [])
        self.assertEqual(self.service.get_task("task-1")["phase"], "CANCELLED")
        self.assertEqual(
            self.service.get_command(decision["commandId"])["status"],
            "APPLIED",
        )
        self.assertEqual(self.local_store.get_current_lease(), {})
        self.assertEqual(
            self.store.query_one(
                "SELECT state FROM runs WHERE run_id = 'run-1'"
            )["state"],
            "CLOSED",
        )
        self.assertEqual(harness.calls, ["START_RUN"])
        self.assertEqual(harness.interrupt_calls, 0)
        self.assertEqual(harness.interrupt_true, 0)
        self.assertEqual(self._events("NativeTurnInterruptSignalled"), [])
        self.assertEqual(self._events("NativeTurnInterrupted"), [])

    def test_a3_cancel_invalid_task_phase_never_reports_applied(self) -> None:
        harness = FakeHarness()
        runner = self._runner(harness)
        runner.step()
        decision = self._decide_cancel(key="a3-cancel-invalid-phase")
        command_id = decision["commandId"]
        # Force an inconsistent state: approval-bound CANCEL_RUN queued, but
        # the task is no longer STOPPING.
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE tasks SET phase = 'RUNNING' WHERE task_id = 'task-1'"
            )
        result = runner.step()
        self.assertEqual(result["tick"]["claimed"], [])
        self.assertEqual(result["tick"]["executed"], [])
        self.assertEqual(result["actions"], [])
        self.assertEqual(self.service.get_task("task-1")["phase"], "RUNNING")
        command = self.service.get_command(command_id)
        self.assertEqual(command["status"], "PENDING")
        self.assertIsNone(command["nativeReceipt"])
        row = self._command_row(command_id)
        self.assertIsNone(row["consumption_id"])
        self.assertEqual(self._events("CommandConsumed"), [])
        self.assertEqual(self._events("ControlCommandApplied"), [])
        rejected = self._events("ApprovalCancelRejected")
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0]["payload"]["phase"], "RUNNING")
        # A stale DECIDED CANCEL approval must not trigger verification either.
        self.assertEqual(len(self._events("ExecutionGuardPassed")), 1)
        self.assertEqual(
            [event["eventType"] for event in self.local_store.events()].count(
                "ReceiptSubmitted"
            ),
            1,
        )
        self.assertEqual(harness.kinds, ["START_RUN"])
        self.assertEqual(
            self.local_store.get_current_lease()["runId"],
            "run-1",
        )

        # Once the phase is valid again, the pending command is confirmed and
        # reaches CANCELLED.
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE tasks SET phase = 'STOPPING' WHERE task_id = 'task-1'"
            )
        retry = runner.step()
        self.assertEqual(retry["tick"]["claimed"], [command_id])
        self.assertEqual(retry["tick"]["executed"], [])
        self.assertEqual(self.service.get_task("task-1")["phase"], "CANCELLED")
        self.assertEqual(
            self.service.get_command(command_id)["status"],
            "APPLIED",
        )
        self.assertEqual(self.local_store.get_current_lease(), {})
        self.assertEqual(harness.kinds, ["START_RUN"])

    def test_a3_cancel_workspace_binding_mismatch_never_reports_applied(self) -> None:
        harness = FakeHarness()
        runner = self._runner(harness)
        runner.step()
        decision = self._decide_cancel(key="a3-cancel-workspace-mismatch")
        command_id = decision["commandId"]
        workspace = self.local_store.get_workspace("run-1")
        self.assertIsNotNone(workspace)
        (Path(workspace.working_copy) / "web" / "index.html").write_text(
            "changed after approval binding",
            encoding="utf-8",
        )
        result = runner.step()
        self.assertEqual(result["tick"]["claimed"], [])
        self.assertEqual(result["tick"]["executed"], [])
        self.assertEqual(self.service.get_task("task-1")["phase"], "STOPPING")
        command = self.service.get_command(command_id)
        self.assertEqual(command["status"], "PENDING")
        self.assertIsNone(command["nativeReceipt"])
        self.assertIsNone(self._command_row(command_id)["consumption_id"])
        self.assertEqual(len(self._events("WorkspaceRevisionMismatch")), 1)
        self.assertEqual(self._events("ControlCommandApplied"), [])
        self.assertEqual(harness.kinds, ["START_RUN"])
        self.assertEqual(
            self.local_store.get_current_lease()["runId"],
            "run-1",
        )


if __name__ == "__main__":
    unittest.main()
