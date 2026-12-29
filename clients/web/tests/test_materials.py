"""Material snapshot resolver + local web endpoint tests."""

from __future__ import annotations

import hashlib
import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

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

    def _server(self, **kwargs):
        server = WebClientServer(
            ("127.0.0.1", 0),
            "http://127.0.0.1:9",
            materials_enabled=kwargs.pop("materials_enabled", True),
            materials_repo_root=self.root,
            **kwargs,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def _post(self, server, payload, *, path="/api/v1/materials/resolve"):
        body = json.dumps(payload).encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
        conn.request("POST", path, body=body, headers={"Content-Type": "application/json", "Content-Length": str(len(body))})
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
        from unittest.mock import patch

        with patch("clients.web.server._MaterialStore", None):
            server = self._server(materials_store_dir=self.root / "materials-store")
        status, payload = self._post(server, {"paths": ["docs/spec.md"], "links": []})
        self.assertEqual(status, 503)
        self.assertEqual(payload["code"], "MATERIALS_STORE_UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()
