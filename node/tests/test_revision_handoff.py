"""A3 REQUEST_REVISION -> P3 goal revision lease handoff tests.

A3 REQUEST_REVISION creates no command or draft; the node runner releases its
local lease and waits for P3 to create the next run. The E2E tests use a real
coordinator HTTP server and a fake harness (no model call).
"""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from node.adapters.sync import CoordinatorHttpClient
from node.core.application.verifier import AssertionSpec
from node.runner import NodeRunner
from node.storage.sqlite.store import LocalNodeStore
from node.tests.test_runner import FakeHarness
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import (
    create_task,
    goal_with_acceptance_refs,
    make_service,
)


class RevisionHandoffE2ETests(unittest.TestCase):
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
        self.harness = FakeHarness()
        self.runner = NodeRunner(
            coordinator=self.node_http,
            node_id="N3",
            capability_ref="K1",
            workspace_source=str(self.repo),
            workspace_root=str(self.root / "workspaces"),
            store=self.local_store,
            harness=self.harness,
            assertion_specs=[
                AssertionSpec("AC01", "file_exists", path="web/index.html")
            ],
            clock=self.clock.now,
            poll_seconds=0,
            project_id="P9",
            harness_name="codex",
        )
        self.addCleanup(self.runner.close)
        self.created = create_task(
            self.service,
            goal=goal_with_acceptance_refs("AC01"),
        )

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _events(self, event_type: str) -> list[dict]:
        return [
            event
            for event in self.local_store.events()
            if event["eventType"] == event_type
        ]

    def _commands(self) -> list[dict]:
        return self.store.query_all(
            "SELECT * FROM commands ORDER BY rowid ASC"
        )

    def _approvals(self) -> list[dict]:
        return self.service.get_task("task-1")["approvals"]

    def _pending_correction(self, *, run_id: str | None = None) -> dict:
        for approval in self._approvals():
            if (
                approval["kind"] == "CORRECTION"
                and approval["state"] == "PENDING"
                and (run_id is None or approval["runId"] == run_id)
            ):
                return approval
        raise AssertionError("no pending CORRECTION approval found")

    def _decide(self, choice: str, *, key: str) -> dict:
        approval = self._pending_correction()
        return self.user.decide_approval(
            approval_id=approval["approvalId"],
            choice=choice,
            expected_task_rev=int(approval["taskRev"]),
            expected_approval_rev=int(approval["approvalRev"]),
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key=key,
        )

    def _revise_goal(self, *, key: str) -> dict:
        task = self.service.get_task("task-1")
        return self.user.revise_goal(
            "task-1",
            payload={
                "expectedTaskRev": int(task["rev"]),
                "parentGoalVersion": task["goalVersion"],
                "goal": goal_with_acceptance_refs("AC01"),
                "reason": "revise goal after A3 REQUEST_REVISION",
            },
            actor="actor:U7",
            idempotency_key=key,
        )

    def _manifests(self) -> list[dict]:
        return self.user.list_context_manifests("task-1")["items"]

    # ------------------------------------------------------------------
    # tests
    # ------------------------------------------------------------------
    def test_request_revision_releases_lease_then_p3_starts_run2(self) -> None:
        first = self.runner.step()
        self.assertEqual(first["tick"]["claimed"], ["cmd-1"])
        self.assertEqual(first["actions"], ["approval-opened"])
        self.assertEqual(self.harness.kinds, ["START_RUN"])
        lease = self.local_store.get_current_lease()
        self.assertEqual(lease["runId"], "run-1")
        self.assertEqual(lease["epoch"], "1")
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(len(task["approvals"]), 1)
        self.assertEqual(len(self._commands()), 1)
        self.assertEqual(
            [(item["runId"], item["goalVersion"]) for item in self._manifests()],
            [("run-1", "1")],
        )
        self.assertEqual(len(self._events("ContextManifestPublished")), 1)
        self.assertEqual(len(self._events("ExecutionGuardPassed")), 1)

        decision = self._decide("REQUEST_REVISION", key="revision-decision-1")
        self.assertEqual(decision["choice"], "REQUEST_REVISION")
        self.assertEqual(decision["taskPhase"], "WAITING_DECISION")
        self.assertNotIn("commandId", decision)
        # REQUEST_REVISION invents no command and no new approval.
        self.assertEqual(len(self._commands()), 1)
        self.assertEqual(len(self._approvals()), 1)
        self.assertEqual(self._pending_correction_count(), 0)

        cleared = self.runner.step()
        self.assertEqual(cleared["tick"]["claimed"], [])
        self.assertEqual(cleared["tick"]["executed"], [])
        self.assertEqual(cleared["actions"], ["lease-cleared"])
        self.assertEqual(self.local_store.get_current_lease(), {})
        released = self._events("RevisionLeaseReleased")
        self.assertEqual(len(released), 1)
        self.assertEqual(released[0]["payload"]["taskId"], "task-1")
        self.assertEqual(released[0]["payload"]["runId"], "run-1")
        self.assertEqual(released[0]["payload"]["epoch"], "1")
        self.assertEqual(
            released[0]["payload"]["approvalId"],
            decision["approvalId"],
        )
        self.assertIn("REQUEST_REVISION", released[0]["payload"]["reason"])
        # Still no command/approval invented, and no managed write occurred.
        self.assertEqual(len(self._commands()), 1)
        self.assertEqual(len(self._approvals()), 1)
        self.assertEqual(self.harness.kinds, ["START_RUN"])
        self.assertEqual(self.service.get_task("task-1")["phase"], "WAITING_DECISION")

        revision = self._revise_goal(key="revision-p3-1")
        self.assertEqual(revision["phase"], "QUEUED")
        self.assertEqual(revision["goalVersion"], "2")
        task_after_revision = self.service.get_task("task-1")
        self.assertIsNone(task_after_revision["currentRunId"])
        new_starts = self.store.query_all(
            "SELECT * FROM commands WHERE kind = 'START_RUN' AND status = 'PENDING'"
        )
        self.assertEqual(len(new_starts), 1)
        new_command_id = new_starts[0]["command_id"]

        second = self.runner.step()
        self.assertEqual(second["tick"]["claimed"], [new_command_id])
        self.assertEqual(second["tick"]["executed"], [new_command_id])
        self.assertEqual(second["actions"], ["approval-opened"])
        self.assertEqual(
            self.harness.kinds,
            ["START_RUN", "START_RUN"],
        )
        lease2 = self.local_store.get_current_lease()
        self.assertEqual(lease2["runId"], "run-2")
        self.assertEqual(lease2["epoch"], "2")
        self.assertEqual(lease2["taskId"], "task-1")

        task_final = self.service.get_task("task-1")
        self.assertEqual(task_final["phase"], "WAITING_DECISION")
        self.assertEqual(task_final["goalVersion"], "2")
        self.assertEqual(task_final["currentRunId"], "run-2")
        run2_approvals = [
            approval
            for approval in task_final["approvals"]
            if approval["runId"] == "run-2"
        ]
        self.assertEqual(len(run2_approvals), 1)
        run2_approval = run2_approvals[0]
        self.assertEqual(run2_approval["kind"], "CORRECTION")
        self.assertEqual(run2_approval["state"], "PENDING")
        self.assertEqual(
            [
                approval["state"]
                for approval in task_final["approvals"]
                if approval["runId"] == "run-1"
            ],
            ["DECIDED"],
        )

        commands = self._commands()
        self.assertEqual(
            [(command["kind"], command["status"]) for command in commands],
            [("START_RUN", "APPLIED"), ("START_RUN", "APPLIED")],
        )
        self.assertEqual(
            [command["run_id"] for command in commands],
            ["run-1", "run-2"],
        )
        self.assertEqual(
            [command["epoch"] for command in commands],
            [1, 2],
        )
        manifests = self._manifests()
        self.assertEqual(
            [(item["runId"], item["goalVersion"]) for item in manifests],
            [("run-1", "1"), ("run-2", "2")],
        )
        self.assertEqual(
            [item["commandId"] for item in manifests],
            ["cmd-1", new_command_id],
        )
        self.assertEqual(
            [
                event["payload"]["runId"]
                for event in self._events("ContextManifestPublished")
            ],
            ["run-1", "run-2"],
        )
        self.assertEqual(len(self._events("ExecutionGuardPassed")), 2)
        self.assertEqual(self._events("ContextManifestPublishFailed"), [])
        self.assertEqual(self._events("ExecutionGuardViolation"), [])

        # A third step with the new pending approval must not release run-2's
        # lease (normal WAITING_DECISION approval flow stays intact).
        idle = self.runner.step()
        self.assertEqual(idle["actions"], [])
        self.assertEqual(self.local_store.get_current_lease()["runId"], "run-2")
        self.assertEqual(len(self._events("RevisionLeaseReleased")), 1)

    def test_normal_waiting_decision_pending_approval_keeps_lease(self) -> None:
        self.runner.step()
        lease = self.local_store.get_current_lease()
        self.assertEqual(lease["runId"], "run-1")
        again = self.runner.step()
        self.assertEqual(again["actions"], [])
        self.assertEqual(self.local_store.get_current_lease()["runId"], "run-1")
        self.assertEqual(self._events("RevisionLeaseReleased"), [])
        self.assertEqual(self._pending_correction_count(), 1)

    def test_queued_command_delays_revision_lease_release(self) -> None:
        self.runner.step()
        self._decide("REQUEST_REVISION", key="revision-decision-queued")
        self.local_store.persist_command_page(
            {
                "commands": [
                    {
                        "commandId": "cmd-queued",
                        "kind": "REQUEST_REPLAN",
                        "status": "PENDING",
                        "runId": "run-1",
                        "epoch": "1",
                        "expectedPhase": "WAITING_DECISION",
                        "payloadDigest": "sha256:queued",
                    }
                ],
                "nextCursor": "99",
            },
            now="2026-12-22T09:00:00Z",
        )
        actions = self.runner._reconcile()
        self.assertEqual(actions, [])
        self.assertEqual(self.local_store.get_current_lease()["runId"], "run-1")
        self.assertEqual(self._events("RevisionLeaseReleased"), [])

    def test_request_revision_then_p3_before_reconcile_clears_stale_lease(self) -> None:
        self.runner.step()
        self._decide("REQUEST_REVISION", key="revision-decision-race")
        revision = self._revise_goal(key="revision-p3-race")
        self.assertEqual(revision["phase"], "QUEUED")
        # The runner has not reconciled the revision yet; the old local lease
        # remains while the coordinator already queued the run-2 START_RUN.
        self.assertEqual(self.local_store.get_current_lease()["runId"], "run-1")

        raced = self.runner.step()
        self.assertEqual(raced["tick"]["claimed"], [])
        self.assertEqual(raced["tick"]["executed"], [])
        self.assertEqual(raced["actions"], ["lease-cleared"])
        self.assertEqual(self.local_store.get_current_lease(), {})
        released = self._events("RevisionLeaseReleased")
        self.assertEqual(len(released), 1)
        self.assertIn("QUEUED", released[0]["payload"]["reason"])
        self.assertEqual(self.harness.kinds, ["START_RUN"])
        self.assertEqual(len(self._manifests()), 1)

        resumed = self.runner.step()
        self.assertEqual(len(resumed["tick"]["claimed"]), 1)
        self.assertEqual(len(resumed["tick"]["executed"]), 1)
        self.assertEqual(resumed["actions"], ["approval-opened"])
        lease2 = self.local_store.get_current_lease()
        self.assertEqual(lease2["runId"], "run-2")
        self.assertEqual(lease2["epoch"], "2")
        self.assertEqual(self.harness.kinds, ["START_RUN", "START_RUN"])
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(task["goalVersion"], "2")
        self.assertEqual(
            len(
                [
                    approval
                    for approval in task["approvals"]
                    if approval["runId"] == "run-2"
                    and approval["state"] == "PENDING"
                ]
            ),
            1,
        )
        self.assertEqual(
            [item["runId"] for item in self._manifests()],
            ["run-1", "run-2"],
        )
        self.assertEqual(len(self._events("ExecutionGuardPassed")), 2)

    def _pending_correction_count(self) -> int:
        return len(
            [
                approval
                for approval in self._approvals()
                if approval["kind"] == "CORRECTION"
                and approval["state"] == "PENDING"
            ]
        )


if __name__ == "__main__":
    unittest.main()
