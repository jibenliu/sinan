"""HTTP tests for the read-only T42 platform_app server."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from ac import engine
from tests.support import (
    fingerprints,
    http_json,
    seed_custom_task,
    start_server,
    timeline_path,
    trusted_fixture,
)
from tools import scenario


def header(response, name: str) -> str | None:
    lowered = name.lower()
    for key, value in response.headers.items():
        if key.lower() == lowered:
            return value
    return None


class PlatformAppTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.fixture = trusted_fixture()
        self.db_path = self.root / "golden.sqlite3"
        scenario.seed_golden_fixture(self.db_path, self.fixture)
        self.running = start_server(self, self.db_path)
        self.base_url = self.running.base_url

    def get(self, path: str, *, actor: str | None = None):
        return http_json(self.base_url, path, actor=actor)

    def test_ui_health_and_unknown_routes(self) -> None:
        ui = self.get("/")
        self.assertEqual(ui.status, 200)
        self.assertIn("text/html", header(ui, "Content-Type") or "")
        html = ui.text
        self.assertIn("任务执行时间线", html)
        for element_id in (
            "timeline-list",
            "track-execution",
            "track-audit",
            "filter-all",
            "filter-failed",
            "filter-approval",
            "next-page",
            "refresh-button",
            "empty-state",
            "state-notice",
            "error-banner",
            "detail-panel",
            "detail-evidence",
        ):
            self.assertIn(f'id="{element_id}"', html)
        self.assertEqual(self.get("/web/index.html").status, 200)
        self.assertEqual(self.get("/web/index.html").raw, ui.raw)

        health = self.get("/api/health")
        self.assertEqual(health.status, 200)
        self.assertEqual(health.payload, {"status": "ok"})

        missing = self.get("/api/does-not-exist")
        self.assertEqual(missing.status, 404)
        self.assertEqual(missing.code, "NOT_FOUND")

        head = http_json(self.base_url, "/api/health", method="HEAD")
        self.assertEqual(head.status, 200)
        self.assertEqual(head.raw, b"")
        self.assertGreater(int(header(head, "Content-Length") or "0"), 0)

    def test_timeline_query_forms(self) -> None:
        execution = self.get(timeline_path("F7", track="execution", filter_name="all"))
        self.assertEqual(execution.status, 200)
        self.assertEqual(
            [item["ordinal"] for item in execution.payload["items"]],
            [1, 4, 6, 9, 11, 14],
        )
        self.assertEqual(execution.payload["limit"], 50)

        audit = self.get(timeline_path("F7", track="audit", filter_name="all"))
        self.assertEqual([item["ordinal"] for item in audit.payload["items"]], [2, 3, 6])

        failed = self.get(timeline_path("F7", track="execution", filter_name="failed"))
        self.assertEqual([item["ordinal"] for item in failed.payload["items"]], [11])

        approval = self.get(timeline_path("F7", track="audit", filter_name="approval"))
        self.assertEqual([item["ordinal"] for item in approval.payload["items"]], [6])

        # Percent-encoded task id is decoded.
        encoded = self.get("/api/task/F%37/timeline?track=execution&filter=all&limit=2")
        self.assertEqual(encoded.status, 200)
        self.assertEqual([item["ordinal"] for item in encoded.payload["items"]], [1, 4])

    def test_timeline_parameter_whitelist_and_validation(self) -> None:
        cases = [
            (timeline_path("F7", extra="foo=1"), 400, "INVALID_ARGUMENT"),
            ("/api/task/F7/timeline?track=execution&track=audit", 400, "INVALID_ARGUMENT"),
            (timeline_path("F7", track="both"), 400, "INVALID_ARGUMENT"),
            (timeline_path("F7", filter_name="unknown"), 400, "INVALID_ARGUMENT"),
            (timeline_path("F7", limit=0), 400, "INVALID_ARGUMENT"),
            (timeline_path("F7", limit=101), 400, "INVALID_ARGUMENT"),
            ("/api/task/F7/timeline?limit=abc", 400, "INVALID_ARGUMENT"),
            ("/api/task/F7/timeline?limit=-1", 400, "INVALID_ARGUMENT"),
            (timeline_path("F7", cursor="bogus"), 400, "INVALID_CURSOR"),
        ]
        for path, expected_status, expected_code in cases:
            with self.subTest(path=path):
                response = self.get(path)
                self.assertEqual(response.status, expected_status, response.text)
                self.assertEqual(response.code, expected_code)
        # Empty task id is rejected as invalid, not a parse crash.
        empty_id = self.get("/api/task//timeline")
        self.assertEqual(empty_id.status, 400)
        self.assertEqual(empty_id.code, "INVALID_ARGUMENT")
        # Unknown extra path segment is not a timeline route.
        self.assertEqual(self.get("/api/task/F7/timeline/extra").status, 404)

    def test_access_boundary_is_uniform_and_owner_scoped(self) -> None:
        f7_as_u7 = self.get(timeline_path("F7"), actor="actor:U7")
        self.assertEqual(f7_as_u7.status, 200)

        f8_as_u7 = self.get(timeline_path("F8"), actor="actor:U7")
        f404 = self.get(timeline_path("F404"), actor="actor:U7")
        f7_as_u9 = self.get(timeline_path("F7"), actor="actor:U9")
        f7_as_u8 = self.get(timeline_path("F7"), actor="actor:U8")
        for response in (f8_as_u7, f404, f7_as_u9, f7_as_u8):
            self.assertEqual(response.status, 404)
            self.assertEqual(response.code, "TASK_NOT_FOUND")
        self.assertEqual(f8_as_u7.raw, f404.raw)
        self.assertEqual(f7_as_u9.raw, f404.raw)
        self.assertEqual(f7_as_u8.raw, f404.raw)
        self.assertNotIn(b"F8", f8_as_u7.raw)

        f8_as_u8 = self.get(timeline_path("F8"), actor="actor:U8")
        self.assertEqual(f8_as_u8.status, 200)
        self.assertEqual(f8_as_u8.payload["taskId"], "F8")
        self.assertEqual([item["ordinal"] for item in f8_as_u8.payload["items"]], [4])
        self.assertNotIn("F7", json.dumps(f8_as_u8.payload))

    def test_cross_task_cursor_is_rejected_over_http(self) -> None:
        first = self.get(timeline_path("F7", limit=2), actor="actor:U7")
        self.assertEqual(first.status, 200)
        cursor = first.payload["page"]["nextCursor"]
        self.assertTrue(cursor)

        # F8 is invisible to U7: the cursor does not change that.
        invisible = self.get(
            timeline_path("F8", limit=2, cursor=cursor), actor="actor:U7"
        )
        self.assertEqual(invisible.status, 404)
        self.assertEqual(invisible.code, "TASK_NOT_FOUND")
        self.assertNotIn(b"F8", invisible.raw)
        self.assertNotIn(b"F7", invisible.raw)

        # U8 may see F8, but F7's cursor is bound to F7.
        cross = self.get(
            timeline_path("F8", limit=2, cursor=cursor), actor="actor:U8"
        )
        self.assertEqual(cross.status, 400)
        self.assertEqual(cross.code, "INVALID_CURSOR")
        self.assertNotIn(b"F7", cross.raw)
        self.assertNotIn(b"F8", cross.raw)

        # Cross-filter / cross-track / cross-limit reuse is rejected.
        for path in (
            timeline_path("F7", filter_name="failed", limit=2, cursor=cursor),
            timeline_path("F7", track="audit", filter_name="all", limit=2, cursor=cursor),
            timeline_path("F7", limit=3, cursor=cursor),
        ):
            with self.subTest(path=path):
                response = self.get(path, actor="actor:U7")
                self.assertEqual(response.status, 400)
                self.assertEqual(response.code, "INVALID_CURSOR")
        # The valid cursor still continues its own snapshot.
        page2 = self.get(
            timeline_path("F7", limit=2, cursor=cursor), actor="actor:U7"
        )
        self.assertEqual(page2.status, 200)
        self.assertEqual([item["ordinal"] for item in page2.payload["items"]], [6, 9])

    def test_pagination_snapshot_and_refresh_over_http(self) -> None:
        db_path = self.root / "pagination.sqlite3"
        scenario.seed_pagination_fixture(db_path, self.fixture)
        running = start_server(self, db_path)
        base = running.base_url

        page1 = http_json(base, timeline_path("F7", limit=2), actor="actor:U7")
        self.assertEqual([item["ordinal"] for item in page1.payload["items"]], [1, 4])
        cursor1 = page1.payload["page"]["nextCursor"]
        snapshot1 = page1.payload["snapshot"]["id"]

        engine.append_event(db_path, "F7", 15, "assistant", "后续补充事件")

        page2 = http_json(
            base, timeline_path("F7", limit=2, cursor=cursor1), actor="actor:U7"
        )
        self.assertEqual([item["ordinal"] for item in page2.payload["items"]], [6, 9])
        self.assertEqual(page2.payload["snapshot"]["id"], snapshot1)
        self.assertTrue(page2.payload["hasNewerData"])

        page3 = http_json(
            base,
            timeline_path("F7", limit=2, cursor=page2.payload["page"]["nextCursor"]),
            actor="actor:U7",
        )
        self.assertEqual([item["ordinal"] for item in page3.payload["items"]], [11, 14])
        self.assertIsNone(page3.payload["page"]["nextCursor"])
        self.assertTrue(page3.payload["hasNewerData"])

        # Refresh (no cursor) walks a new snapshot including n=15 on page 4.
        refreshed = []
        page = http_json(base, timeline_path("F7", limit=2), actor="actor:U7")
        refreshed.append([item["ordinal"] for item in page.payload["items"]])
        while page.payload["page"]["nextCursor"]:
            page = http_json(
                base,
                timeline_path(
                    "F7", limit=2, cursor=page.payload["page"]["nextCursor"]
                ),
                actor="actor:U7",
            )
            refreshed.append([item["ordinal"] for item in page.payload["items"]])
        self.assertEqual(refreshed, [[1, 4], [6, 9], [11, 14], [15]])

    def test_write_methods_are_rejected_and_never_change_data(self) -> None:
        before = fingerprints(self.db_path)
        paths = [
            "/api/task/F7/timeline",
            "/api/task/F7/timeline?track=audit",
            "/api/task/F7",
            "/",
        ]
        for method in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            for path in paths:
                with self.subTest(method=method, path=path):
                    response = http_json(
                        self.base_url,
                        path,
                        method=method,
                        actor="actor:U7",
                        body=b'{"attack": true}',
                    )
                    self.assertEqual(response.status, 405)
                    self.assertEqual(response.code, "METHOD_NOT_ALLOWED")
                    allow = header(response, "Allow") or ""
                    self.assertIn("GET", allow)
                    self.assertIn("HEAD", allow)
        after = fingerprints(self.db_path)
        self.assertEqual(before["businessDigest"], after["businessDigest"])
        self.assertEqual(before["schemaDigest"], after["schemaDigest"])
        self.assertEqual(before["fileSha256"], after["fileSha256"])
        errors = self.running.server.errors_snapshot()
        self.assertEqual(errors, [])
        logged = self.running.server.requests_snapshot()
        self.assertTrue(
            all(entry["status"] == 405 for entry in logged),
            "the server must reject write methods with 405",
        )

    def test_get_queries_are_read_only_and_recorded_as_get(self) -> None:
        before = fingerprints(self.db_path)
        requests_to_make = [
            "/",
            "/api/health",
            "/api/task/F7",
            timeline_path("F7"),
            timeline_path("F7", track="execution", filter_name="failed"),
            timeline_path("F7", track="audit", filter_name="all"),
            timeline_path("F7", track="audit", filter_name="approval"),
            timeline_path("F7", limit=2),
            timeline_path("F8"),
        ]
        for path in requests_to_make:
            response = self.get(path, actor="actor:U7")
            self.assertIn(response.status, (200, 404), path)
        after = fingerprints(self.db_path)
        self.assertEqual(before["businessDigest"], after["businessDigest"])
        self.assertEqual(before["schemaDigest"], after["schemaDigest"])
        self.assertEqual(before["fileSha256"], after["fileSha256"])

        logged = self.running.server.requests_snapshot()
        self.assertTrue(logged)
        self.assertTrue(all(entry["method"] == "GET" for entry in logged))

    def test_task_summary_route_preserved_with_same_access_boundary(self) -> None:
        summary = self.get("/api/task/F7", actor="actor:U7")
        self.assertEqual(summary.status, 200)
        self.assertEqual(summary.payload["taskId"], "F7")
        self.assertEqual(len(summary.payload["events"]), 6)
        self.assertEqual(len(summary.payload["audit"]), 3)

        hidden = self.get("/api/task/F8", actor="actor:U7")
        self.assertEqual(hidden.status, 404)
        self.assertEqual(hidden.code, "TASK_NOT_FOUND")

        other = self.get("/api/task/F8", actor="actor:U8")
        self.assertEqual(other.status, 200)
        self.assertEqual(other.payload["taskId"], "F8")


class ServerFailureTests(unittest.TestCase):
    def test_missing_database_reports_service_unavailable(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        running = start_server(self, Path(temporary.name) / "missing.sqlite3")
        response = http_json(
            running.base_url,
            timeline_path("F7"),
            actor="actor:U7",
        )
        self.assertEqual(response.status, 503)
        self.assertEqual(response.code, "DATASTORE_UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()
