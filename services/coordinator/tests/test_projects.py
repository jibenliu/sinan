"""First-class project registry, Host registration lifecycle and ACL scope."""

from __future__ import annotations

import json
import unittest

from ..api import CoordinatorApp
from ..identity import trusted_header_actor_resolver
from ..service.types import Conflict
from .helpers import create_task, make_service


def registration(**overrides):
    payload = {
        "displayName": "Demo project",
        "kind": "git",
        "sourceLabel": "demo-repo",
        "sourceFingerprint": "sha256:" + "a" * 64,
        "hostId": "host-test",
        "hostLabel": "test-machine",
        "gitRemoteIdentity": "git@example.com:team/demo.git",
        "profileSummary": {
            "allowedModes": ["isolated_copy", "git_worktree"],
            "assertionPackCount": 2,
            "hasSource": True,
        },
    }
    payload.update(overrides)
    return payload


class ProjectRegistryTests(unittest.TestCase):
    def setUp(self):
        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)
        self.app = CoordinatorApp(self.service, node_token=())
        self._key = 0

    def key(self, prefix="key"):
        self._key += 1
        return f"{prefix}-{self._key}"

    def register(self, node_id="N3", project_id=None, *, payload=None, token=None, key=None):
        body = registration() if payload is None else payload
        if project_id is not None:
            body = {**body, "projectId": project_id}
        headers = {"Idempotency-Key": key or self.key("register")}
        if token is not None:
            headers["X-Node-Token"] = token
        return self.app.handle(
            "POST",
            f"/v1/nodes/{node_id}/projects",
            headers,
            json.dumps(body).encode(),
        )

    def remove(self, node_id, project_id, *, key=None):
        return self.app.handle(
            "DELETE",
            f"/v1/nodes/{node_id}/projects/{project_id}",
            {"Idempotency-Key": key or self.key("remove")},
            b"",
        )

    def list_projects(self, headers=None):
        return self.app.handle(
            "GET",
            "/v1/projects",
            headers or {"X-Actor": "actor:U7"},
            b"",
        )

    def node_directory(self, project_id="P9"):
        return self.app.handle(
            "GET",
            f"/v1/projects/{project_id}/nodes",
            {"X-Actor": "actor:U7"},
            b"",
        )

    def assert_api_error(self, result, status, code):
        self.assertIsInstance(result, tuple, result)
        actual_status, body = result
        self.assertEqual(actual_status, status, body)
        self.assertEqual(body["code"], code, body)
        return body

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

    def test_refresh_requires_idle_and_waits_for_new_catalog(self):
        payload = registration(requireIdle=True)
        self.assertEqual(self.register(project_id="P9", payload=payload)[0], 404)
        self.assertEqual(self.register(project_id="P9", payload=registration(requireIdle=1))[0], 400)
        self.assertEqual(self.register(project_id="P9")[0], 201)
        for _ in range(2):  # before the first heartbeat, and with a live worker
            self.assertEqual(self.register(project_id="P9", payload=payload)[0], 200)
            self.assertEqual(self.node_directory()[1]["nodes"], [])
            with self.assertRaises(Conflict) as pending:
                create_task(self.service)
            self.assertEqual(pending.exception.code, "NODE_CHECKS_CHANGED")
            self.heartbeat()
        create_task(self.service)
        self.assert_api_error(self.register(project_id="P9", payload=payload), 409, "PROJECT_HAS_ACTIVE_TASKS")
        self.assertEqual(len(self.node_directory()[1]["nodes"]), 1)

    def test_register_returns_project_and_lists_without_host_path(self):
        status, body = self.register(project_id="P9")
        self.assertEqual(status, 201, body)
        project = body["project"]
        self.assertEqual(project["projectId"], "P9")
        self.assertEqual(project["displayName"], "Demo project")
        self.assertEqual(project["sourceLabel"], "demo-repo")
        self.assertEqual(project["hostLabel"], "test-machine")
        self.assertTrue(project["registered"])
        self.assertEqual(project["nodeCount"], 0)
        self.assertFalse(project["workerOnline"])
        raw = json.dumps(body)
        self.assertNotIn("/Users/", raw)
        self.assertNotIn("sourcePath", raw)

        status, listing = self.list_projects()
        self.assertEqual(status, 200)
        self.assertEqual([item["projectId"] for item in listing["projects"]], ["P9"])

    def test_generated_project_id_reconciles_idempotently(self):
        status, first = self.register()
        self.assertEqual(status, 201)
        project_id = first["project"]["projectId"]
        self.assertTrue(project_id.startswith("prj-"))
        status, again = self.register(project_id=project_id)
        self.assertEqual(status, 200, again)
        self.assertFalse(again["created"])

    def test_registration_rejects_host_paths_and_unknown_fields(self):
        for field in ("sourcePath", "path", "workspacePath", "directory"):
            with self.subTest(field=field):
                payload = registration(**{field: "/secret/project"})
                self.assert_api_error(
                    self.register(project_id="P9", payload=payload),
                    400,
                    "INVALID_REQUEST",
                )
        payload = registration(extra="value")
        self.assert_api_error(
            self.register(project_id="P9", payload=payload),
            400,
            "INVALID_REQUEST",
        )

    def test_registration_validation_for_metadata(self):
        for overrides in (
            {"sourceLabel": "parent/child"},
            {"sourceLabel": ".."},
            {"sourceFingerprint": "sha256:abc"},
            {"kind": "unknown"},
            {"sourceFingerprint": "sha256:" + "A" * 64},
            {"gitRemoteIdentity": "https://user:pass@example.com/repo.git"},
            {"profileSummary": {"allowedModes": ["x"], "arbitrary": "drop"}},
        ):
            with self.subTest(overrides=overrides):
                self.assert_api_error(
                    self.register(
                        project_id="P9",
                        payload=registration(**overrides),
                    ),
                    400,
                    "INVALID_REQUEST",
                )

    def test_same_project_cannot_be_rebound_or_rehomed(self):
        status, _ = self.register(project_id="P9")
        self.assertEqual(status, 201)
        # Same node, different source fingerprint: never silently rebind.
        self.assert_api_error(
            self.register(
                project_id="P9",
                payload=registration(sourceFingerprint="sha256:" + "b" * 64),
            ),
            409,
            "PROJECT_SOURCE_CONFLICT",
        )
        # Another host or worker cannot take over the project id.
        self.assert_api_error(
            self.register(
                "N4",
                "P9",
                payload=registration(hostId="host-other", hostLabel="other"),
            ),
            409,
            "PROJECT_ALREADY_BOUND",
        )
        # The same worker cannot serve a second project.
        self.assert_api_error(
            self.register("N3", "P10", payload=registration(displayName="Other")),
            409,
            "NODE_ALREADY_BOUND",
        )

    def test_registered_project_binds_worker_for_heartbeat_and_tasks(self):
        self.register(project_id="P9")
        # Non-worker heartbeat is rejected once the project is registered.
        with self.assertRaises(Conflict) as wrong_node:
            self.heartbeat("N4", "P9")
        self.assertEqual(wrong_node.exception.code, "NODE_PROJECT_MISMATCH")
        # The registered worker becomes visible with Host metadata.
        self.heartbeat("N3", "P9")
        status, directory = self.app.handle(
            "GET",
            "/v1/projects/P9/nodes",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200)
        node = directory["nodes"][0]
        self.assertEqual(node["nodeId"], "N3")
        self.assertEqual(
            node["host"],
            {
                "hostId": "host-test",
                "hostLabel": "test-machine",
                "sourceLabel": "demo-repo",
                "kind": "git",
            },
        )
        # Tasks can target the registered worker, never another node id.
        created = create_task(self.service)
        self.assertEqual(created.task_id, "task-1")
        with self.assertRaises(Conflict) as wrong_target:
            create_task(
                self.service,
                node_id="N4",
                client_task_id="wrong-node",
                idempotency_key="wrong-node",
            )
        self.assertEqual(wrong_target.exception.code, "NODE_PROJECT_MISMATCH")

    def test_worker_cannot_switch_projects_after_registration(self):
        self.register(project_id="P9")
        self.heartbeat("N3", "P9")
        with self.assertRaises(Conflict) as switched:
            self.heartbeat("N3", "P10")
        self.assertEqual(switched.exception.code, "NODE_PROJECT_MISMATCH")

    def test_removed_project_is_tombstoned_and_never_falls_back(self):
        self.register(project_id="P9")
        self.heartbeat("N3", "P9")
        created = create_task(self.service)
        self.assert_api_error(
            self.remove("N3", "P9"),
            409,
            "PROJECT_HAS_ACTIVE_TASKS",
        )
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE tasks SET phase = 'DONE' WHERE task_id = ?",
                (created.task_id,),
            )
        status, removed = self.remove("N3", "P9")
        self.assertEqual(status, 200, removed)
        self.assertTrue(removed["removed"])
        self.assertFalse(removed["alreadyRemoved"])
        status, listing = self.list_projects()
        self.assertEqual(status, 200)
        self.assertEqual(listing["projects"], [])
        status, detail = self.app.handle(
            "GET", "/v1/projects/P9", {"X-Actor": "actor:U7"}, b""
        )
        self.assertEqual(status, 404)
        with self.assertRaises(Conflict) as heartbeat:
            self.heartbeat("N3", "P9")
        self.assertEqual(heartbeat.exception.code, "PROJECT_REMOVED")
        self.assert_api_error(
            self.register(project_id="P9"),
            409,
            "PROJECT_REMOVED",
        )
        status, again = self.remove("N3", "P9")
        self.assertEqual(status, 200)
        self.assertTrue(again["alreadyRemoved"])

    def test_legacy_nodes_appear_as_unregistered_projects(self):
        create_task(self.service)
        status, listing = self.list_projects()
        self.assertEqual(status, 200)
        self.assertEqual(len(listing["projects"]), 1)
        legacy = listing["projects"][0]
        self.assertEqual(legacy["projectId"], "P9")
        self.assertFalse(legacy["registered"])
        self.assertEqual(legacy["kind"], "unknown")
        self.assertEqual(legacy["nodeCount"], 1)
        self.assertEqual(legacy["onlineNodeCount"], 0)
        self.heartbeat()
        status, listing = self.list_projects()
        self.assertEqual(status, 200)
        self.assertEqual(listing["projects"][0]["onlineNodeCount"], 1)
        # Registering the same id upgrades it in place.
        status, _ = self.register(project_id="P9")
        self.assertEqual(status, 201)
        status, listing = self.list_projects()
        self.assertTrue(listing["projects"][0]["registered"])

    def test_legacy_node_directory_reports_unregistered_project(self):
        create_task(self.service)
        status, directory = self.node_directory("P9")
        self.assertEqual(status, 200, directory)
        self.assertEqual(
            directory["project"],
            {
                "projectId": "P9",
                "registered": False,
                "removed": False,
                "kind": "unknown",
            },
        )
        self.assertEqual(directory["nodes"], [])
        self.heartbeat()
        status, directory = self.node_directory("P9")
        self.assertEqual(status, 200)
        self.assertEqual([node["nodeId"] for node in directory["nodes"]], ["N3"])

    def test_registered_node_directory_exposes_bounded_project_metadata(self):
        status, _ = self.register(project_id="P9")
        self.assertEqual(status, 201)
        self.heartbeat("N3", "P9")
        status, directory = self.node_directory("P9")
        self.assertEqual(status, 200, directory)
        self.assertEqual(
            directory["project"],
            {
                "projectId": "P9",
                "registered": True,
                "removed": False,
                "kind": "git",
                "hostId": "host-test",
                "hostLabel": "test-machine",
                "workerNodeId": "N3",
            },
        )
        raw = json.dumps(directory)
        for forbidden in (
            "sourceFingerprint",
            "/Users/",
            "profileSummary",
        ):
            self.assertNotIn(forbidden, raw)
        self.assertEqual(
            set(directory["project"]),
            {
                "projectId",
                "registered",
                "removed",
                "kind",
                "hostId",
                "hostLabel",
                "workerNodeId",
            },
        )

        # A tombstone stays distinguishable from a legacy project even after
        # the worker stops; Node Console can refuse to start a runner for it.
        status, _ = self.remove("N3", "P9")
        self.assertEqual(status, 200)
        status, directory = self.node_directory("P9")
        self.assertEqual(status, 200)
        self.assertEqual(
            directory["project"],
            {
                "projectId": "P9",
                "registered": False,
                "removed": True,
                "kind": "git",
            },
        )

    def test_registration_requires_node_token_when_configured(self):
        app = CoordinatorApp(self.service, node_token="node-secret")
        body = json.dumps(registration()).encode()
        status, error = app.handle(
            "POST",
            "/v1/nodes/N3/projects",
            {"Idempotency-Key": "token-1"},
            body,
        )
        self.assertEqual(status, 401, error)
        self.assertEqual(error["code"], "NODE_UNAUTHENTICATED")
        status, error = app.handle(
            "POST",
            "/v1/nodes/N3/projects",
            {"Idempotency-Key": "token-2", "X-Node-Token": "wrong"},
            body,
        )
        self.assertEqual(status, 403, error)
        status, created = app.handle(
            "POST",
            "/v1/nodes/N3/projects",
            {"Idempotency-Key": "token-3", "X-Node-Token": "node-secret"},
            body,
        )
        self.assertEqual(status, 201, created)

    def test_per_node_token_cannot_register_for_another_node(self):
        app = CoordinatorApp(self.service, node_token_map={"N3": "token-n3"})
        status, error = app.handle(
            "POST",
            "/v1/nodes/N4/projects",
            {
                "Idempotency-Key": "per-node-1",
                "X-Node-Id": "N4",
                "X-Node-Token": "token-n3",
            },
            json.dumps(registration()).encode(),
        )
        self.assertEqual(status, 403, error)
        self.assertEqual(error["code"], "NODE_FORBIDDEN")

    def test_project_listing_respects_trusted_claims(self):
        store, service, clock = make_service(enforce_device_scope=True)
        self.addCleanup(store.close)
        app = CoordinatorApp(
            service,
            actor_resolver=trusted_header_actor_resolver(),
            node_token=(),
        )

        def register(node_id, project_id, host_id, label):
            payload = registration(
                hostId=host_id,
                hostLabel=label,
                displayName=label,
                sourceLabel=label,
            )
            payload["projectId"] = project_id
            status, body = app.handle(
                "POST",
                f"/v1/nodes/{node_id}/projects",
                {"Idempotency-Key": f"reg-{project_id}"},
                json.dumps(payload).encode(),
            )
            self.assertEqual(status, 201, body)

        register("N3", "P9", "host-a", "project-a")
        register("N4", "P10", "host-b", "project-b")
        headers = {
            "X-Authenticated-Subject": "actor:U7",
            "X-Authenticated-Projects": "P9",
        }
        status, listing = app.handle("GET", "/v1/projects", headers, b"")
        self.assertEqual(status, 200)
        self.assertEqual([p["projectId"] for p in listing["projects"]], ["P9"])
        status, detail = app.handle("GET", "/v1/projects/P10", headers, b"")
        self.assertEqual(status, 404)
        status, empty = app.handle(
            "GET",
            "/v1/projects",
            {
                "X-Authenticated-Subject": "actor:U7",
                "X-Authenticated-Projects": "",
            },
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(empty["projects"], [])
        status, error = app.handle(
            "GET",
            "/v1/projects",
            {**headers, "X-Node-Id": "N3"},
            b"",
        )
        self.assertEqual(status, 403)
        self.assertEqual(error["code"], "NODE_FORBIDDEN")

    def test_project_listing_falls_back_to_device_bindings_without_claims(self):
        store, service, clock = make_service(enforce_device_scope=True)
        self.addCleanup(store.close)
        app = CoordinatorApp(
            service,
            actor_resolver=trusted_header_actor_resolver(),
            node_token=(),
        )
        for node_id, project_id in (("N3", "P9"), ("N4", "P10")):
            payload = registration(
                hostId=f"host-{project_id}",
                hostLabel=f"host-{project_id}",
                displayName=f"project-{project_id}",
                sourceLabel=f"project-{project_id}",
                projectId=project_id,
            )
            status, body = app.handle(
                "POST",
                f"/v1/nodes/{node_id}/projects",
                {"Idempotency-Key": f"reg-{project_id}"},
                json.dumps(payload).encode(),
            )
            self.assertEqual(status, 201, body)
        subject_only = {"X-Authenticated-Subject": "actor:U7"}
        status, listing = app.handle("GET", "/v1/projects", subject_only, b"")
        self.assertEqual(status, 200)
        self.assertEqual(listing["projects"], [])
        pairing = service.create_pairing(
            project_id="P9",
            desktop_identity="desktop-U1",
            expires_in="10m",
            idempotency_key="pair-projects-device",
        )
        service.confirm_pairing(
            pairing["pairingId"],
            ticket=pairing["ticket"],
            mobile_identity="actor:U7",
            confirmation={"scope": {"projectId": "P9"}},
            idempotency_key="confirm-projects-device",
        )
        status, listing = app.handle("GET", "/v1/projects", subject_only, b"")
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["projectId"] for item in listing["projects"]],
            ["P9"],
        )
        status, error = app.handle(
            "GET",
            "/v1/projects/P10",
            subject_only,
            b"",
        )
        self.assertEqual(status, 404)

    def test_project_errors_are_405_for_wrong_methods(self):
        status, error = self.app.handle(
            "POST", "/v1/projects", {"X-Actor": "actor:U7"}, b"{}"
        )
        self.assertEqual(status, 405)
        self.assertEqual(error["code"], "METHOD_NOT_ALLOWED")


if __name__ == "__main__":
    unittest.main()
