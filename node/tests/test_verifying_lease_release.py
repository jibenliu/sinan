"""A VERIFYING task must not hold the node lease forever and block queued tasks."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from node.runner import NodeRunner
from node.storage.sqlite.store import LocalNodeStore


class _Coordinator:
    def get_task(self, task_id):
        return {"taskId": task_id, "phase": "VERIFYING", "approvals": []}


class _OtherProjectCoordinator:
    def get_task(self, task_id):
        return {
            "taskId": task_id,
            "projectId": "P10",
            "phase": "RUNNING",
            "approvals": [],
        }


class VerifyingLeaseReleaseTests(unittest.TestCase):
    def test_verifying_task_releases_local_lease(self):
        runner = NodeRunner.__new__(NodeRunner)
        runner.store = LocalNodeStore()
        self.addCleanup(runner.store.close)
        runner.store.set_current_lease({"taskId": "task-verifying", "runId": "run-1", "epoch": 1})
        runner.coordinator = _Coordinator()
        actions = runner._reconcile()
        self.assertEqual(actions, ["lease-cleared-verifying"])
        self.assertEqual(runner.store.get_current_lease(), {})

    def test_done_task_still_clears_lease(self):
        runner = NodeRunner.__new__(NodeRunner)
        runner.store = LocalNodeStore()
        self.addCleanup(runner.store.close)
        runner.store.set_current_lease({"taskId": "task-verifying", "runId": "run-1", "epoch": 1})
        runner.node_id = "N3"
        runner.coordinator = type(
            "C", (), {"get_task": lambda self, task_id: {
                "taskId": task_id, "phase": "DONE", "approvals": [], "currentRunId": "run-1",
                "currentRunNodeId": "N3", "currentRunEpoch": "1", "outputReceipt": {"status": "EXPORTED"},
            }}
        )()
        self.assertEqual(runner._reconcile(), ["lease-cleared"])
        self.assertEqual(runner.store.get_current_lease(), {})

    def test_missing_terminal_identity_cannot_export(self):
        runner = NodeRunner.__new__(NodeRunner)
        runner.store = LocalNodeStore()
        self.addCleanup(runner.store.close)
        runner.store.set_current_lease({"taskId": "task-verifying", "runId": "run-1", "epoch": 1})
        runner.coordinator = type(
            "C", (), {"get_task": lambda self, task_id: {"taskId": task_id, "phase": "DONE", "approvals": []}}
        )()
        self.assertEqual(runner._reconcile(), ["stale-terminal-lease"])
        self.assertEqual(runner.store.get_current_lease(), {})

    def test_worker_releases_lease_for_task_from_another_project(self):
        runner = NodeRunner.__new__(NodeRunner)
        runner.store = LocalNodeStore()
        self.addCleanup(runner.store.close)
        runner.store.set_current_lease(
            {"taskId": "task-foreign", "runId": "run-1", "epoch": 1}
        )
        runner.coordinator = _OtherProjectCoordinator()
        runner.project_id = "P9"
        runner.clock = lambda: datetime(2026, 12, 30, tzinfo=timezone.utc)
        runner.runtime = SimpleNamespace(_record=lambda *args: None)
        self.assertEqual(runner._reconcile(), ["project-mismatch"])
        self.assertEqual(runner.store.get_current_lease(), {})


if __name__ == "__main__":
    unittest.main()
