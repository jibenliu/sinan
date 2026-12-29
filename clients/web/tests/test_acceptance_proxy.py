"""A-5 browser boundary on a recording upstream, with no task or node writes."""

import json

from clients.web.tests.web_cases.fixtures import http_request
from clients.web.tests.web_cases.proxy_fixture import ProxyFixture


class AcceptanceProxyTests(ProxyFixture):
    def test_preview_and_create_forward_only_the_browser_identity(self):
        upstream, url = self._start_upstream()
        _, web = self._start_web(url, identity_mode="trusted")
        headers = {
            "X-Authenticated-Subject": "actor:U7",
            "X-Authenticated-Projects": "P9",
            "X-Actor": "ignored",
            "X-Node-Id": "ignored",
            "Content-Type": "application/json",
        }
        for endpoint in ("preview", "tasks"):
            with self.subTest(endpoint=endpoint):
                path = "/v1/acceptance/" + endpoint
                body = {"projectId": "P9", "requirement": "导出全部付款订单"}
                if endpoint == "tasks":
                    headers["Idempotency-Key"] = "create-test"
                status, response_headers, _ = http_request(
                    web, "POST", "/api" + path, headers=headers, body=body
                )
                self.assertEqual(status, 200)
                self.assertEqual(response_headers["cache-control"], "no-store")
                record = upstream.records[-1]
                self.assertEqual(record["path"], path)
                self.assertEqual(json.loads(record["body"]), body)
                forwarded = record["headers"]
                self.assertEqual(forwarded["x-authenticated-subject"], "actor:U7")
                self.assertEqual(forwarded["x-authenticated-projects"], "P9")
                self.assertNotIn("x-actor", forwarded)
                self.assertNotIn("x-node-id", forwarded)
                self.assertEqual(
                    forwarded.get("idempotency-key"), headers.get("Idempotency-Key")
                )

    def test_only_user_posts_within_size_and_key_limits_reach_upstream(self):
        upstream, url = self._start_upstream()
        for mode in ("trusted", "dev"):
            _, web = self._start_web(url, identity_mode=mode)
            headers = {"X-Authenticated-Subject": "actor:U7"}
            for method, endpoint, expected in (
                ("GET", "preview", 403),
                ("PUT", "tasks", 403),
                ("POST", "preview?nodeId=N3", 403),
                ("POST", "runs/R1/bundles", 403),
                ("POST", "runs/R1/attempts", 403),
                ("POST", "tasks", 400),
            ):
                with self.subTest(mode=mode, method=method, endpoint=endpoint):
                    status, _, _ = http_request(
                        web, method, "/api/v1/acceptance/" + endpoint, headers=headers, body={}
                    )
                    self.assertEqual(status, expected)
            key = ("Idempotency-Key", "same")
            status, _, _ = http_request(
                web, "POST", "/api/v1/acceptance/tasks", headers=headers,
                raw_headers=[key, key], body={},
            )
            self.assertEqual(status, 400)
            headers["Idempotency-Key"] = "create-test"
            for endpoint in ("preview", "tasks"):
                for size, expected in ((131072, 200), (131073, 413)):
                    before = len(upstream.records)
                    status, _, _ = http_request(
                        web, "POST", "/api/v1/acceptance/" + endpoint,
                        headers=headers, body="x" * (size - 2),
                    )
                    self.assertEqual(status, expected)
                    self.assertEqual(len(upstream.records), before + int(expected == 200))
        self.assertEqual(len(upstream.records), 4)

    def test_task_reports_and_decisions_are_scoped_browser_routes(self):
        upstream, url = self._start_upstream()
        report = "/v1/tasks/T1/acceptance"
        evidence = report + "/evidence/attempt1%3A0"
        action = report + "/actions"
        decision = "/v1/acceptance/approvals/A1/decisions"
        for mode in ("trusted", "dev"):
            _, web = self._start_web(url, identity_mode=mode)
            headers = {"X-Authenticated-Subject": "actor:U7", "X-Node-Id": "ignored"}
            for path in (report, report + "?attemptId=a1&goalVersion=G1", report + "?cursor=x&limit=5", evidence):
                with self.subTest(mode=mode, path=path):
                    status, _, _ = http_request(web, "GET", "/api" + path, headers=headers)
                    self.assertEqual(status, 200)
                    self.assertEqual(upstream.records[-1]["path"], path)
            for path in (action, decision):
                for key, size, expected in ((None, 2, 400), ("key", 65536, 200), ("key", 65537, 413)):
                    with self.subTest(mode=mode, path=path, size=size):
                        before = len(upstream.records)
                        status, _, _ = http_request(
                            web, "POST", "/api" + path, body="x" * (size - 2),
                            headers={**headers, **({"Idempotency-Key": key} if key else {})},
                        )
                        self.assertEqual(status, expected)
                        self.assertEqual(len(upstream.records), before + int(expected == 200))
                        if expected == 200:
                            record = upstream.records[-1]
                            self.assertEqual(record["path"], path)
                            self.assertEqual(record["headers"]["idempotency-key"], key)
                            self.assertNotIn("x-node-id", record["headers"])
            before = len(upstream.records)
            for method, path in (
                ("POST", report), ("POST", evidence), ("GET", action), ("GET", decision),
                ("POST", action + "?force=1"), ("POST", decision + "?actor=x"),
                ("GET", report + "?attemptId=x&attemptId=y"), ("GET", report + "?projectId=x"),
                ("GET", evidence + "?raw=1"), ("GET", report + "/evidence/attempt1"),
                ("GET", report + "/evidence/attempt1%2F1"), ("POST", report + "/bundles"),
            ):
                with self.subTest(mode=mode, method=method, path=path):
                    status, _, _ = http_request(web, method, "/api" + path, headers=headers)
                    self.assertEqual(status, 403)
            self.assertEqual(len(upstream.records), before)
