"""Material snapshot resolver + local web endpoint tests."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from clients.web import materials
from clients.web.server import WebClientServer


class MaterialResolverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "docs").mkdir()
        (self.root / "docs" / "spec.md").write_text(
            "# Payment spec\n\nRefunds must keep the original order id.\n",
            encoding="utf-8",
        )

    def test_local_repo_path_snapshot(self):
        raw = (self.root / "docs" / "spec.md").read_bytes()
        result = materials.resolve_materials(
            {"paths": ["docs/spec.md"]}, repo_root=self.root
        )
        self.assertEqual(result["errors"], [])
        self.assertEqual(len(result["materials"]), 1)
        item = result["materials"][0]
        self.assertEqual(item["kind"], "repo_path")
        self.assertEqual(item["source"], "docs/spec.md")
        self.assertEqual(item["title"], "Payment spec")
        self.assertEqual(item["digest"], "sha256:" + hashlib.sha256(raw).hexdigest())
        self.assertEqual(item["id"], "material:" + hashlib.sha256(raw).hexdigest()[:16])
        self.assertIn("Refunds must keep the original order id.", item["excerpt"])

    def test_path_escape_absolute_and_missing_are_per_item_errors(self):
        for path in ("../outside.md", "/etc/passwd", "docs/missing.md", "docs//spec.md"):
            with self.subTest(path=path):
                result = materials.resolve_materials(
                    {"paths": [path]}, repo_root=self.root
                )
                self.assertEqual(result["materials"], [])
                self.assertEqual(len(result["errors"]), 1)
                self.assertIn(result["errors"][0]["code"], {"INVALID_PATH", "PATH_ESCAPE", "NOT_FOUND"})

    def test_remote_html_is_snapshotted_with_title_and_text(self):
        body = b"<html><head><title>Remote Spec</title><script>evil()</script></head><body><h1>API</h1><p>Must keep compatibility.</p></body></html>"

        def fake(url):
            return url, "text/html; charset=utf-8", body, "utf-8"

        result = materials.resolve_materials(
            {"links": ["https://example.com/spec"]}, repo_root=self.root, fetch=fake
        )
        self.assertEqual(result["errors"], [])
        item = result["materials"][0]
        self.assertEqual(item["kind"], "url")
        self.assertEqual(item["title"], "Remote Spec")
        self.assertIn("Must keep compatibility.", item["excerpt"])
        self.assertNotIn("evil()", item["excerpt"])
        self.assertEqual(item["digest"], "sha256:" + hashlib.sha256(body).hexdigest())

    def test_private_loopback_link_is_blocked_by_default(self):
        result = materials.resolve_materials(
            {"links": ["http://127.0.0.1:9/private"]}, repo_root=self.root
        )
        self.assertEqual(result["materials"], [])
        self.assertEqual(result["errors"][0]["code"], "PRIVATE_ADDRESS")

    def test_unsupported_content_type_is_reported(self):
        result = materials.resolve_materials(
            {"links": ["https://example.com/image"]},
            repo_root=self.root,
            fetch=lambda url: (url, "image/png", b"\x89PNG\x00binary", "utf-8"),
        )
        self.assertEqual(result["materials"], [])
        self.assertEqual(result["errors"][0]["code"], "UNSUPPORTED_CONTENT")

    def test_payload_validation_and_limit(self):
        with self.assertRaises(materials.MaterialError) as caught:
            materials.resolve_materials({"unknown": []}, repo_root=self.root)
        self.assertEqual(caught.exception.code, "INVALID_REQUEST")
        with self.assertRaises(materials.MaterialError) as caught:
            materials.resolve_materials({"paths": [str(i) for i in range(9)]}, repo_root=self.root)
        self.assertEqual(caught.exception.code, "TOO_MANY_MATERIALS")

    def test_local_paths_never_default_to_the_web_repository(self):
        with self.assertRaises(materials.MaterialError):
            materials.resolve_materials({"paths": ["README.md"]})

    def test_optional_store_persists_immutable_snapshot(self):
        from node.materials import MaterialStore

        store = MaterialStore(self.root / "materials")
        result = materials.resolve_materials(
            {"paths": ["docs/spec.md"]},
            repo_root=self.root,
            store=store,
        )
        self.assertEqual(result["errors"], [])
        item = result["materials"][0]
        self.assertTrue(item["stored"])
        self.assertEqual(item["role"], "reference")
        snapshot = store.get(item["id"])
        self.assertEqual(snapshot.digest, item["digest"])
        self.assertEqual(snapshot.locator, "docs/spec.md")
        self.assertIn("Refunds must keep the original order id.", snapshot.text)
        self.assertIsNone(store.get(item["id"]).ref().to_source_ref().get("role"))

    def test_store_failure_is_reported_per_item(self):
        class BrokenStore:
            def put(self, **kwargs):
                raise RuntimeError("disk full")

        result = materials.resolve_materials(
            {"paths": ["docs/spec.md"]},
            repo_root=self.root,
            store=BrokenStore(),
        )
        self.assertEqual(result["materials"], [])
        self.assertEqual(result["errors"][0]["code"], "STORE_FAILED")


class MaterialsEndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "docs").mkdir()
        (self.root / "docs" / "spec.md").write_text("# Spec\n\nKeep history.\n", encoding="utf-8")

    def _start(self, server):
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def _server(self, **kwargs):
        server = WebClientServer(
            ("127.0.0.1", 0),
            "http://127.0.0.1:9",
            materials_enabled=kwargs.pop("materials_enabled", True),
            materials_repo_root=kwargs.pop("materials_repo_root", self.root),
            **kwargs,
        )
        return self._start(server)

    def _post(self, server, payload, *, headers=None):
        path = "/api/v1/materials/resolve"
        body = json.dumps(payload).encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
        conn.request(
            "POST", path, body=body,
            headers={"Content-Type": "application/json", **(headers or {})},
        )
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        return response.status, json.loads(raw.decode("utf-8"))

    def test_endpoint_returns_materials(self):
        server = self._server()
        status, payload = self._post(server, {"paths": ["docs/spec.md"], "links": []})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["errors"], [])
        self.assertEqual(payload["materials"][0]["title"], "Spec")
        self.assertEqual(payload["materials"][0]["kind"], "repo_path")

    def test_standalone_requires_explicit_root(self):
        request = {"projectId": "Notes", "paths": ["docs/spec.md"]}
        with patch.dict(os.environ, AC_WEB_MATERIALS_REPO_ROOT=""):
            server = self._server(materials_repo_root=None)
        status, error = self._post(server, request)
        self.assertEqual(status, 503, error)
        self.assertNotIn("materials", error)
        with patch.dict(os.environ, AC_WEB_MATERIALS_REPO_ROOT=str(self.root)):
            server = self._server(materials_repo_root=None)
        status, result = self._post(server, request)
        self.assertEqual(status, 200, result)
        self.assertEqual(result["materials"][0]["title"], "Spec")

    def test_local_host_scopes_same_named_files_and_refreshes_registration(self):
        from node.host.errors import HostError
        from node.host.server import create_server

        (self.root / "README.md").write_text("Wrong repository", encoding="utf-8")
        roots = {}
        for project_id in ("Notes", "Calendar"):
            root = (self.root / project_id).resolve()
            root.mkdir()
            (root / "README.md").write_text(f"# {project_id} project", encoding="utf-8")
            roots[project_id] = root
        (roots["Notes"] / "escape.md").symlink_to(roots["Calendar"] / "README.md")

        def get_project(project_id):
            if project_id not in roots:
                raise HostError("PROJECT_NOT_FOUND", "project not found", status=404)
            return {
                "project": {
                    "projectId": project_id,
                    "sourcePath": str(roots[project_id]),
                    "worker": {"state": "running"},
                }
            }

        manager = Mock(admin_token="test-only")
        manager.get_project.side_effect = get_project
        host = self._start(create_server(manager, port=0))
        host_url = f"http://127.0.0.1:{host.server_port}"
        server = self._server(host_bridge_url=host_url, host_bridge_token=manager.admin_token)
        for project_id in ("Notes", "Calendar", "Notes"):
            request = {"projectId": project_id, "paths": ["README.md"]}
            status, result = self._post(
                server, request, headers={"Origin": f"http://127.0.0.1:{server.server_port}"}
            )
            self.assertEqual(status, 200, result)
            self.assertEqual(result["errors"], [])
            self.assertEqual(result["materials"][0]["title"], f"{project_id} project")
            self.assertEqual(result["materials"][0]["source"], "README.md")
            self.assertNotIn(str(self.root), json.dumps(result))

        status, result = self._post(server, {
            "projectId": "Notes",
            "paths": ["escape.md", "../Calendar/README.md", "docs/spec.md"],
        })
        self.assertEqual(status, 200, result)
        self.assertEqual(result["materials"], [])
        self.assertEqual(
            [e["code"] for e in result["errors"]],
            ["PATH_ESCAPE", "INVALID_PATH", "NOT_FOUND"],
        )

        request = {"projectId": "Notes", "paths": ["README.md"]}
        denied = self._server(host_bridge_url=host_url, host_bridge_token="invalid-test-token")
        self.assertEqual(self._post(denied, request)[0], 503)
        notes = roots["Notes"]
        notes.rename(self.root / "moved")
        self.assertEqual(self._post(server, request)[0], 409)
        notes.symlink_to(roots["Calendar"], target_is_directory=True)
        self.assertEqual(self._post(server, request)[0], 409)
        del roots["Notes"]
        self.assertEqual(self._post(server, request)[0], 404)

    def test_local_file_checks_precede_host_lookup_and_remote_fetch(self):
        server = self._server(host_bridge_url="http://127.0.0.1:9")
        request = {
            "projectId": "Notes",
            "paths": ["docs/spec.md"],
            "links": ["https://example.com"],
        }
        with patch.object(server.host_bridge, "_request") as lookup, patch.object(
            materials, "_default_fetch"
        ) as fetch:
            for invalid in (
                {"paths": ["docs/spec.md"]},
                {**request, "projectId": "Notes/../Calendar"},
                {**request, "projectId": None},
                {**request, "sourcePath": str(self.root)},
            ):
                self.assertEqual(self._post(server, invalid)[0], 422)
            for headers, status in (
                ({"Origin": "https://other.test"}, 403),
                ({"Content-Type": "text/plain"}, 415),
            ):
                self.assertEqual(self._post(server, request, headers=headers)[0], status)
            with patch("clients.web.server.host_bridge_routes.LOOPBACK_CLIENTS", frozenset()):
                self.assertEqual(self._post(server, request)[0], 403)
            lookup.assert_not_called()
            fetch.assert_not_called()

            fetch.return_value = ("https://example.com", "text/plain", b"Remote", "utf-8")
            status, result = self._post(server, {"links": request["links"], "paths": []})
            self.assertEqual(status, 200, result)
            self.assertEqual(result["materials"][0]["title"], "Remote")
            lookup.assert_not_called()

    def test_failed_or_remote_bridge_never_selects_a_web_local_directory(self):
        request = {"projectId": "Notes", "paths": ["docs/spec.md"]}
        server = self._server(
            host_bridge_url="https://host.example", host_bridge_allow_remote=True,
        )
        with patch.object(server.host_bridge, "_request") as lookup:
            self.assertEqual(self._post(server, request)[0], 403)
            lookup.assert_not_called()

        server = self._server(host_bridge_url="http://127.0.0.1:9")
        project = {
            "projectId": "Notes", "sourcePath": str(self.root.resolve()),
            "worker": {"state": "running"},
        }
        for changes, status in (
            ({"projectId": "Calendar"}, 502),
            ({"sourcePath": "."}, 409),
            ({"sourcePath": "/"}, 409),
            ({"worker": {"state": "degraded"}}, 409),
            ({"worker": {"state": "failed"}}, 409),
            ({"worker": None}, 502),
        ):
            with self.subTest(changes=changes), patch.object(
                server.host_bridge, "_request", return_value={"project": {**project, **changes}}
            ):
                actual, error = self._post(server, request)
                self.assertEqual(actual, status, error)
                self.assertNotIn(str(self.root), json.dumps(error))

    def test_trusted_paths_require_enabled_bridge_identity_and_project_claim(self):
        config = {"identity_mode": "trusted-header", "host_bridge_url": "http://127.0.0.1:9"}
        request = {"projectId": "Notes", "paths": ["docs/spec.md"]}
        identity = {"X-Authenticated-Subject": "actor:test"}
        claims = "X-Authenticated-Projects"
        valid = {**identity, claims: '["role:approver","Notes"]'}
        self.assertEqual(self._post(self._server(**config), request, headers=valid)[0], 503)
        server = self._server(**config, host_bridge_allow_trusted=True)
        with patch.object(
            server.host_bridge, "local_project_root", return_value=self.root.resolve()
        ) as lookup:
            for headers, status in (
                ({}, 401),
                (identity, 403),
                ({**identity, claims: "Calendar"}, 403),
                ({**identity, claims: "role:Notes"}, 403),
                ({**identity, claims: "*"}, 400),
            ):
                self.assertEqual(self._post(server, request, headers=headers)[0], status)
            lookup.assert_not_called()
            status, result = self._post(server, request, headers=valid)
            self.assertEqual(status, 200, result)
            self.assertEqual(result["materials"][0]["title"], "Spec")
            lookup.assert_called_once_with("Notes")

    def test_endpoint_disabled_and_method(self):
        server = self._server(materials_enabled=False)
        status, payload = self._post(server, {"paths": ["docs/spec.md"]})
        self.assertEqual(status, 403)
        self.assertEqual(payload["code"], "MATERIALS_DISABLED")
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
        conn.request("GET", "/api/v1/materials/resolve")
        response = conn.getresponse()
        response.read()
        conn.close()
        self.assertEqual(response.status, 405)

    def test_endpoint_bad_payload(self):
        server = self._server()
        status, payload = self._post(server, {"links": "not-a-list"})
        self.assertEqual(status, 422)
        self.assertEqual(payload["code"], "MATERIALS_INVALID")

    def test_endpoint_can_persist_snapshots_to_store(self):
        from node.materials import MaterialStore

        store_dir = self.root / "materials-store"
        server = self._server(materials_store_dir=store_dir)
        status, payload = self._post(server, {"paths": ["docs/spec.md"], "links": []})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["errors"], [])
        item = payload["materials"][0]
        self.assertTrue(item["stored"])
        snapshot = MaterialStore(store_dir).get(item["id"])
        self.assertEqual(snapshot.digest, item["digest"])
        self.assertEqual(snapshot.locator, "docs/spec.md")

    def test_endpoint_reports_unavailable_store(self):
        with patch("clients.web.server._MaterialStore", None):
            server = self._server(materials_store_dir=self.root / "materials-store")
        status, payload = self._post(server, {"paths": ["docs/spec.md"], "links": []})
        self.assertEqual(status, 503)
        self.assertEqual(payload["code"], "MATERIALS_STORE_UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()
