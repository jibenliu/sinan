"""Immutable node/project binding invariants across creation, heartbeat and claims."""

from __future__ import annotations

import unittest

from ..service.types import Conflict
from .helpers import create_task, make_service


class NodeProjectBindingTests(unittest.TestCase):
    def setUp(self):
        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)

    def heartbeat(self, node_id="N3", project_id="P9"):
        return self.service.heartbeat(
            node_id,
            device_version="node@test",
            capabilities=[{"action": "write", "mode": "MANAGED_WRITE"}],
            current_lease={},
            last_cursor="0",
            project_id=project_id,
            harness="codex",
            capability_ref="K1",
        )

    def test_heartbeat_cannot_rehome_a_bound_node(self):
        self.heartbeat("N3", "P9")
        with self.assertRaises(Conflict) as caught:
            self.heartbeat("N3", "P10")
        self.assertEqual(caught.exception.code, "NODE_PROJECT_MISMATCH")
        self.assertEqual(caught.exception.status, 409)
        row = self.store.query_one(
            "SELECT project_id FROM nodes WHERE node_id = 'N3'"
        )
        self.assertEqual(row["project_id"], "P9")

    def test_task_creation_cannot_rehome_a_bound_node(self):
        create_task(self.service)
        with self.assertRaises(Conflict) as caught:
            create_task(
                self.service,
                project_id="P10",
                node_id="N3",
                client_task_id="other-project",
                idempotency_key="other-project",
            )
        self.assertEqual(caught.exception.code, "NODE_PROJECT_MISMATCH")
        node = self.store.query_one(
            "SELECT project_id FROM nodes WHERE node_id = 'N3'"
        )
        self.assertEqual(node["project_id"], "P9")
        tasks = self.store.query_one("SELECT COUNT(*) AS n FROM tasks")
        self.assertEqual(tasks["n"], 1)

    def test_pull_only_returns_commands_for_the_nodes_project(self):
        create_task(self.service)
        # Simulate legacy/corrupt cross-project state that existed before the
        # binding invariant. Neither pull nor claim may leak the command.
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE tasks SET project_id = 'P10' WHERE task_id = 'task-1'"
            )
        page = self.service.pull_commands("N3", after_cursor="0")
        self.assertEqual(page["commands"], [])

    def test_claim_rejects_cross_project_task_even_after_pull(self):
        created = create_task(self.service)
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE tasks SET project_id = 'P10' WHERE task_id = 'task-1'"
            )
        with self.assertRaises(Conflict) as caught:
            self.service.claim_command(
                created.command_id,
                node_id="N3",
                capability_ref="K1",
            )
        self.assertEqual(caught.exception.code, "NODE_PROJECT_MISMATCH")
        self.assertEqual(caught.exception.status, 409)

    def test_claim_rejects_node_without_matching_project_binding(self):
        created = create_task(self.service)
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE nodes SET project_id = 'P10' WHERE node_id = 'N3'"
            )
        with self.assertRaises(Conflict) as caught:
            self.service.claim_command(
                created.command_id,
                node_id="N3",
                capability_ref="K1",
            )
        self.assertEqual(caught.exception.code, "NODE_PROJECT_MISMATCH")

    def test_claim_echoes_project_id_for_worker_defense_in_depth(self):
        created = create_task(self.service)
        claim = self.service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        self.assertEqual(claim.project_id, "P9")
        self.assertEqual(claim.to_wire()["projectId"], "P9")


if __name__ == "__main__":
    unittest.main()
