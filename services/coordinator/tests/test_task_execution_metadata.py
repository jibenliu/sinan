"""Optional task execution intent (delivery/workspace/session) persistence."""

from __future__ import annotations

import json
import unittest

from services.coordinator.api import CoordinatorApp
from services.coordinator.service.types import Conflict, ValidationError
from services.coordinator.tests.helpers import create_task, make_service, p2_request


class TaskExecutionMetadataTests(unittest.TestCase):
    def setUp(self):
        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)
        self.app = CoordinatorApp(self.service)

    def test_fields_are_optional_and_persisted(self):
        legacy = create_task(
            self.service,
            client_task_id="legacy-task",
            idempotency_key="legacy-key",
        )
        legacy_task = self.service.get_task(legacy.task_id)
        self.assertNotIn("deliveryType", legacy_task)
        self.assertNotIn("workspaceMode", legacy_task)
        self.assertNotIn("developmentSession", legacy_task)

        created = create_task(
            self.service,
            client_task_id="worktree-task",
            idempotency_key="worktree-key",
            delivery_type="code",
            workspace_mode="git_worktree",
            development_session="iter-1",
        )
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["deliveryType"], "code")
        self.assertEqual(task["workspaceMode"], "git_worktree")
        self.assertEqual(task["developmentSession"], "iter-1")
        listed = self.service.list_tasks(project_id="P9", actor="actor:U7")
        row = next(item for item in listed["items"] if item["taskId"] == created.task_id)
        self.assertEqual(row["developmentSession"], "iter-1")
        self.assertEqual(row["workspaceMode"], "git_worktree")
        legacy_row = next(
            item for item in listed["items"] if item["taskId"] == legacy.task_id
        )
        self.assertNotIn("developmentSession", legacy_row)

    def test_invalid_values_are_rejected(self):
        cases = [
            {"delivery_type": "other"},
            {"workspace_mode": "direct"},
            {"development_session": "bad session"},
            {"delivery_type": "analysis", "development_session": "iter-1"},
            {"workspace_mode": "isolated_copy", "development_session": "iter-1"},
        ]
        for case in cases:
            with self.subTest(case=case):
                with self.assertRaises(ValidationError):
                    create_task(
                        self.service,
                        client_task_id="invalid-task",
                        idempotency_key="invalid-key",
                        **case,
                    )

    def test_api_roundtrip(self):
        payload = p2_request()
        payload.update(
            {
                "clientTaskId": "api-worktree-task",
                "deliveryType": "code",
                "workspaceMode": "auto",
                "developmentSession": "iter-api",
            }
        )
        status, created = self.app.handle(
            "POST",
            "/v1/tasks",
            {"Idempotency-Key": "api-worktree-key", "X-Actor": "actor:U7"},
            json.dumps(payload).encode(),
        )
        self.assertEqual(status, 201, created)
        status, task = self.app.handle(
            "GET",
            f"/v1/tasks/{created['taskId']}",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200, task)
        self.assertEqual(task["deliveryType"], "code")
        self.assertEqual(task["workspaceMode"], "auto")
        self.assertEqual(task["developmentSession"], "iter-api")

    def test_api_rejects_invalid_fields(self):
        payload = p2_request()
        payload.update({"deliveryType": "other"})
        status, body = self.app.handle(
            "POST",
            "/v1/tasks",
            {"Idempotency-Key": "api-invalid-key", "X-Actor": "actor:U7"},
            json.dumps(payload).encode(),
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "INVALID_REQUEST")


class WorkspacePreflightTests(unittest.TestCase):
    def setUp(self):
        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)
        self.app = CoordinatorApp(self.service)

    def _register(self, *, workspace=None):
        capabilities = [
            {
                "action": "write",
                "mode": "MANAGED_WRITE",
                "modes": ["MANAGED_WRITE", "IMPLEMENT"],
            }
        ]
        if workspace is not None:
            capabilities.append({"type": "workspace", **workspace})
        self.service.heartbeat(
            "N3",
            device_version="node@test",
            capabilities=capabilities,
            current_lease={},
            last_cursor="",
            project_id="P9",
            harness="codex",
            capability_ref="K1",
        )

    def _create(self, *, client_task_id, idempotency_key, **overrides):
        return create_task(
            self.service,
            client_task_id=client_task_id,
            idempotency_key=idempotency_key,
            **overrides,
        )

    def test_git_node_accepts_worktree_and_session(self):
        self._register(
            workspace={
                "mode": "auto",
                "allowedModes": ["isolated_copy", "git_worktree"],
                "providers": ["isolated_copy", "git_worktree"],
                "gitRoot": True,
                "gitDirty": False,
                "supportsDevelopmentSessions": True,
                "projectProfile": {
                    "schemaVersion": "1",
                    "projectId": "P9",
                    "defaultMode": "auto",
                    "allowedModes": ["isolated_copy", "git_worktree"],
                    "hasSource": True,
                    "source": "/secret/local/path",
                },
            }
        )
        created = self._create(
            client_task_id="worktree-ok",
            idempotency_key="worktree-ok-key",
            delivery_type="code",
            workspace_mode="git_worktree",
            development_session="iter-1",
        )
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["workspaceMode"], "git_worktree")
        self.assertEqual(task["developmentSession"], "iter-1")
        self._create(
            client_task_id="analysis-ok",
            idempotency_key="analysis-ok-key",
            delivery_type="analysis",
        )
        nodes = self.service.list_nodes("P9", harness="codex")
        workspace = nodes[0]["workspace"]
        self.assertTrue(workspace["gitRoot"])
        self.assertTrue(workspace["supportsDevelopmentSessions"])
        self.assertEqual(
            workspace["projectProfile"]["allowedModes"],
            ["isolated_copy", "git_worktree"],
        )
        self.assertNotIn("source", workspace["projectProfile"])
        self.assertNotIn("/secret", json.dumps(nodes))

    def test_non_git_node_rejects_worktree_and_session(self):
        self._register(
            workspace={
                "mode": "auto",
                "allowedModes": ["isolated_copy"],
                "providers": ["isolated_copy"],
                "gitRoot": False,
                "supportsDevelopmentSessions": False,
            }
        )
        with self.assertRaises(Conflict) as caught:
            self._create(
                client_task_id="worktree-bad",
                idempotency_key="worktree-bad-key",
                delivery_type="code",
                workspace_mode="git_worktree",
            )
        self.assertEqual(caught.exception.code, "WORKSPACE_MODE_UNAVAILABLE")
        self.assertEqual(caught.exception.status, 409)
        with self.assertRaises(Conflict) as caught:
            self._create(
                client_task_id="session-bad",
                idempotency_key="session-bad-key",
                delivery_type="code",
                development_session="iter-1",
            )
        self.assertEqual(caught.exception.code, "WORKSPACE_SESSION_UNAVAILABLE")
        # Auto code delivery still works on a copy-only node.
        created = self._create(
            client_task_id="copy-ok",
            idempotency_key="copy-ok-key",
        )
        self.assertEqual(self.service.get_task(created.task_id)["phase"], "QUEUED")

    def test_worktree_only_node_rejects_analysis(self):
        self._register(
            workspace={
                "mode": "auto",
                "allowedModes": ["git_worktree"],
                "providers": ["git_worktree"],
                "gitRoot": True,
                "supportsDevelopmentSessions": True,
            }
        )
        with self.assertRaises(Conflict) as caught:
            self._create(
                client_task_id="analysis-bad",
                idempotency_key="analysis-bad-key",
                delivery_type="analysis",
            )
        self.assertEqual(caught.exception.code, "WORKSPACE_MODE_UNAVAILABLE")
        created = self._create(
            client_task_id="worktree-auto",
            idempotency_key="worktree-auto-key",
            delivery_type="code",
        )
        self.assertEqual(self.service.get_task(created.task_id)["phase"], "QUEUED")

    def test_explicit_copy_node_rejects_worktree_even_with_git_root(self):
        self._register(
            workspace={
                "mode": "isolated_copy",
                "allowedModes": ["isolated_copy"],
                "providers": ["isolated_copy"],
                "gitRoot": True,
                "supportsDevelopmentSessions": False,
            }
        )
        with self.assertRaises(Conflict) as caught:
            self._create(
                client_task_id="copy-worktree-bad",
                idempotency_key="copy-worktree-bad-key",
                workspace_mode="git_worktree",
            )
        self.assertEqual(caught.exception.code, "WORKSPACE_MODE_UNAVAILABLE")

    def test_legacy_node_without_workspace_capability_keeps_behavior(self):
        self._register(workspace=None)
        created = self._create(
            client_task_id="legacy-workspace",
            idempotency_key="legacy-workspace-key",
            delivery_type="code",
            workspace_mode="git_worktree",
            development_session="iter-1",
        )
        self.assertEqual(
            self.service.get_task(created.task_id)["developmentSession"], "iter-1"
        )
        nodes = self.service.list_nodes("P9", harness="codex")
        self.assertNotIn("workspace", nodes[0])

    def test_api_maps_workspace_preflight_to_409(self):
        self._register(
            workspace={
                "mode": "auto",
                "allowedModes": ["isolated_copy"],
                "providers": ["isolated_copy"],
                "gitRoot": False,
                "supportsDevelopmentSessions": False,
            }
        )
        payload = p2_request()
        payload.update(
            {
                "clientTaskId": "api-worktree-bad",
                "deliveryType": "code",
                "workspaceMode": "git_worktree",
            }
        )
        status, body = self.app.handle(
            "POST",
            "/v1/tasks",
            {"Idempotency-Key": "api-worktree-bad-key", "X-Actor": "actor:U7"},
            json.dumps(payload).encode(),
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "WORKSPACE_MODE_UNAVAILABLE")
        status, directory = self.app.handle(
            "GET",
            "/v1/projects/P9/nodes",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(directory["nodes"][0]["workspace"]["allowedModes"], ["isolated_copy"])

    def test_delivery_profile_source_ref_selects_analysis_for_preflight(self):
        self._register(
            workspace={
                "mode": "auto",
                "allowedModes": ["git_worktree"],
                "providers": ["git_worktree"],
                "gitRoot": True,
                "supportsDevelopmentSessions": True,
            }
        )
        goal = p2_request()["goal"]
        goal["allow"][0]["sourceRef"] = "delivery-profile:analysis-doc@v1"
        with self.assertRaises(Conflict) as caught:
            create_task(
                self.service,
                client_task_id="profile-analysis-worktree",
                idempotency_key="profile-analysis-worktree-key",
                goal=goal,
            )
        self.assertEqual(caught.exception.code, "WORKSPACE_MODE_UNAVAILABLE")
        with self.assertRaises(ValidationError):
            create_task(
                self.service,
                client_task_id="profile-analysis-session",
                idempotency_key="profile-analysis-session-key",
                goal=goal,
                development_session="iter-1",
            )

    def test_delivery_profile_source_ref_does_not_allocate_session(self):
        self._register(
            workspace={
                "mode": "auto",
                "allowedModes": ["isolated_copy", "git_worktree"],
                "providers": ["isolated_copy", "git_worktree"],
                "gitRoot": True,
                "supportsDevelopmentSessions": True,
            }
        )
        goal = p2_request()["goal"]
        goal["allow"][0]["sourceRef"] = "delivery-profile:analysis-doc@v1"
        created = create_task(
            self.service,
            client_task_id="profile-analysis-no-session",
            idempotency_key="profile-analysis-no-session-key",
            goal=goal,
        )
        task = self.service.get_task(created.task_id)
        self.assertNotIn("developmentSession", task)
        self.assertNotIn("developmentSession", created.to_wire())


if __name__ == "__main__":
    unittest.main()
