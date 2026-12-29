"""Tests for the opt-in client minimum-version gate v0 (Stage 13A).

The gate is OFF by default; these tests opt in with explicit configuration
(or the env variable) and prove fail-closed 426 behavior, exemptions and
no-side-effect rejection.
"""

from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import unittest
from unittest import mock

from services.coordinator.api import CoordinatorApp, create_server, main
from services.coordinator.client_version import (
    CLIENT_VERSION_UNSUPPORTED,
    CLIENT_VERSION_UNSUPPORTED_MESSAGE,
    MIN_CLIENT_VERSIONS_ENV,
    ClientVersionConfigError,
    ClientVersionGate,
    ClientVersionUnsupported,
    parse_client_version,
    parse_min_client_versions,
)
from services.coordinator.tests.helpers import (
    create_task,
    make_service,
    p2_request,
)


GATE_CONFIG = "web=0.2,ios=0.1.0,android=0.1.0,macos=0.1.0"
WEB_HEADERS = {"X-Client-Kind": "web", "X-Client-Version": "0.2"}
ACTOR_HEADERS = {"X-Actor": "actor:U7"}
JSON_HEADERS = {"Content-Type": "application/json"}


class ClientVersionParsingTests(unittest.TestCase):
    def test_versions_are_numeric_1_to_3_components(self):
        self.assertEqual(parse_client_version("0.2"), (0, 2, 0))
        self.assertEqual(parse_client_version("0.2.0"), (0, 2, 0))
        self.assertEqual(parse_client_version("0.1.0"), (0, 1, 0))
        self.assertEqual(parse_client_version(" 10.20.30 "), (10, 20, 30))
        self.assertEqual(parse_client_version("1"), (1, 0, 0))
        self.assertLess(
            parse_client_version("0.1.9"), parse_client_version("0.2")
        )
        self.assertLess(
            parse_client_version("0.2.0"), parse_client_version("0.10.0")
        )

    def test_invalid_versions_are_rejected(self):
        for bad in (
            None,
            5,
            "",
            "   ",
            "v0.2",
            "0.2.0-rc1",
            "0.2.0+build1",
            "0.2.0.0",
            "0.2.",
            ".2",
            "0..2",
            "0.02",
            "00.2",
            "0.2x",
            "1e2",
            "1234567890.1",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    parse_client_version(bad)

    def test_default_off_and_valid_env(self):
        self.assertEqual(parse_min_client_versions(None), {})
        self.assertEqual(parse_min_client_versions(""), {})
        self.assertEqual(parse_min_client_versions("   \t "), {})
        self.assertFalse(ClientVersionGate.from_config(None).enabled)
        self.assertFalse(ClientVersionGate.from_config("").enabled)
        gate = ClientVersionGate.from_config(
            " web=0.2 , IOS=0.1.0,android=0.1.0 , macos=0.1.0 "
        )
        self.assertTrue(gate.enabled)
        self.assertEqual(
            gate.minimums,
            {
                "web": (0, 2, 0),
                "ios": (0, 1, 0),
                "android": (0, 1, 0),
                "macos": (0, 1, 0),
            },
        )
        self.assertEqual(
            ClientVersionGate.from_env(
                {MIN_CLIENT_VERSIONS_ENV: "web=0.2.0"}
            ).minimums,
            {"web": (0, 2, 0)},
        )
        self.assertFalse(
            ClientVersionGate.from_env({MIN_CLIENT_VERSIONS_ENV: " "}).enabled
        )

    def test_malformed_env_is_rejected(self):
        for bad in (
            "web",
            "web=",
            "=0.2",
            "web=0.2,",
            ",web=0.2",
            "web=0.2,,ios=0.1.0",
            "web=0.2,web=0.3",
            "unknown=1.0",
            "web=abc",
            "web=v0.2",
            "web=0.2.0.0",
            "web=0.2,ios",
            "web=0.2,ios=0.1.0,android=0.1.0,macos=",
            "web = 0.2 = extra",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ClientVersionConfigError):
                    parse_min_client_versions(bad)

    def test_check_reason_and_stable_error(self):
        gate = ClientVersionGate.from_config("web=0.2")
        with self.assertRaises(ClientVersionUnsupported) as cm:
            gate.check({})
        self.assertEqual(cm.exception.code, CLIENT_VERSION_UNSUPPORTED)
        self.assertEqual(cm.exception.status, 426)
        self.assertEqual(
            cm.exception.message, CLIENT_VERSION_UNSUPPORTED_MESSAGE
        )
        # Valid requests do not raise.
        gate.check(
            {"x-client-kind": "web", "x-client-version": "0.2.0"}
        )
        gate.check(
            {"X-Client-Kind": "IOS", "X-Client-Version": "0.1.0"}
        )


class ClientVersionGateApiTests(unittest.TestCase):
    def setUp(self):
        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)
        self.gate = ClientVersionGate.from_config(GATE_CONFIG)
        self.app = CoordinatorApp(
            self.service,
            client_version_gate=self.gate,
        )

    def request(self, method, path, headers=None, body=b""):
        return self.app.handle(
            method,
            path,
            headers or {},
            body,
        )

    def counts(self):
        return {
            "tasks": self.store.query_one(
                "SELECT count(*) AS n FROM tasks"
            )["n"],
            "commands": self.store.query_one(
                "SELECT count(*) AS n FROM commands"
            )["n"],
            "idempotency": self.store.query_one(
                "SELECT count(*) AS n FROM idempotency_keys"
            )["n"],
        }

    def test_gate_off_by_default_and_blank_env_is_off(self):
        store, service, _ = make_service()
        self.addCleanup(store.close)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(MIN_CLIENT_VERSIONS_ENV, None)
            app = CoordinatorApp(service)
        self.assertFalse(app.client_version_gate.enabled)
        status, body = app.handle(
            "GET",
            "/v1/tasks?projectId=P9",
            {"X-Actor": "actor:U7"},
        )
        self.assertEqual(status, 200, body)
        with mock.patch.dict(
            os.environ, {MIN_CLIENT_VERSIONS_ENV: "  "}, clear=False
        ):
            app2 = CoordinatorApp(service)
        self.assertFalse(app2.client_version_gate.enabled)
        status, _ = app2.handle(
            "GET", "/v1/tasks?projectId=P9", {"X-Actor": "actor:U7"}
        )
        self.assertEqual(status, 200)

    def test_valid_new_versions_pass(self):
        status, body = self.request(
            "GET",
            "/v1/tasks?projectId=P9",
            {**ACTOR_HEADERS, **WEB_HEADERS},
        )
        self.assertEqual(status, 200, body)
        for kind, version in (
            ("web", "0.2.0"),
            ("web", "0.3"),
            ("ios", "0.1.0"),
            ("android", "0.1.0"),
            ("macos", "0.1.0"),
            ("IOS", "0.1.0"),
        ):
            status, body = self.request(
                "GET",
                "/v1/tasks?projectId=P9",
                {
                    **ACTOR_HEADERS,
                    "X-Client-Kind": kind,
                    "X-Client-Version": version,
                },
            )
            self.assertEqual(status, 200, (kind, version, body))

    def test_known_kind_without_configured_minimum_is_allowed(self):
        app = CoordinatorApp(
            self.service,
            client_version_gate=ClientVersionGate.from_config("web=0.2"),
        )
        status, body = app.handle(
            "GET",
            "/v1/tasks?projectId=P9",
            {
                **ACTOR_HEADERS,
                "X-Client-Kind": "ios",
                "X-Client-Version": "0.1.0",
            },
        )
        self.assertEqual(status, 200, body)

    def test_missing_unknown_old_bad_headers_return_426(self):
        cases = (
            {},
            {"X-Client-Kind": "web"},
            {"X-Client-Version": "0.2"},
            {"X-Client-Kind": "web", "X-Client-Version": ""},
            {"X-Client-Kind": "", "X-Client-Version": "0.2"},
            {"X-Client-Kind": "desktop", "X-Client-Version": "0.2"},
            {"X-Client-Kind": "web", "X-Client-Version": "0.1.9"},
            {"X-Client-Kind": "web", "X-Client-Version": "0.1"},
            {"X-Client-Kind": "ios", "X-Client-Version": "0.0.9"},
            {"X-Client-Kind": "android", "X-Client-Version": "0.0.0"},
            {"X-Client-Kind": "macos", "X-Client-Version": "0.0.1"},
            {"X-Client-Kind": "web", "X-Client-Version": "v0.2"},
            {"X-Client-Kind": "web", "X-Client-Version": "0.2.0-rc1"},
            {"X-Client-Kind": "web", "X-Client-Version": "abc"},
            {"X-Client-Kind": "web", "X-Client-Version": "0.2.0.1"},
            {"X-Client-Kind": "web", "X-Client-Version": "00.2"},
            {"X-Client-Kind": "web,ios", "X-Client-Version": "0.2"},
            {"X-Client-Kind": "web", "X-Client-Version": "0.2,0.3"},
        )
        for client_headers in cases:
            with self.subTest(client_headers=client_headers):
                status, body = self.request(
                    "GET",
                    "/v1/tasks?projectId=P9",
                    {**ACTOR_HEADERS, **client_headers},
                )
                self.assertEqual(status, 426, body)
                self.assertEqual(
                    body,
                    {
                        "code": "CLIENT_VERSION_UNSUPPORTED",
                        "message": CLIENT_VERSION_UNSUPPORTED_MESSAGE,
                    },
                )
                self.assertNotIn("details", body)

    def test_rejection_has_no_write_or_idempotency_side_effect(self):
        before = self.counts()
        body = json.dumps(p2_request()).encode()
        headers = {
            **JSON_HEADERS,
            "Idempotency-Key": "gate-task-1",
            "X-Actor": "actor:U7",
        }
        status, payload = self.request(
            "POST", "/v1/tasks", headers, body
        )
        self.assertEqual(status, 426, payload)
        self.assertEqual(payload["code"], "CLIENT_VERSION_UNSUPPORTED")
        after = self.counts()
        self.assertEqual(after, before)
        # The same Idempotency-Key is not poisoned: the valid retry succeeds.
        status, created = self.request(
            "POST",
            "/v1/tasks",
            {**headers, **WEB_HEADERS},
            body,
        )
        self.assertEqual(status, 201, created)
        self.assertEqual(created["taskId"], "task-1")
        self.assertEqual(self.counts()["tasks"], 1)

    def test_health_is_exempt_with_any_headers(self):
        for headers in (
            {},
            {"X-Client-Kind": "web", "X-Client-Version": "0.0.1"},
            {"X-Client-Kind": "desktop", "X-Client-Version": "bad"},
        ):
            with self.subTest(headers=headers):
                status, body = self.request("GET", "/v1/health", headers)
                self.assertEqual(status, 200, body)
                self.assertEqual(body["status"], "ok")
        status, body = self.request("GET", "/v1/health?verbose=1", {})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["status"], "ok")
        status, body = self.request("POST", "/v1/health", {})
        self.assertNotEqual(status, 426)
        self.assertNotEqual(body.get("code"), CLIENT_VERSION_UNSUPPORTED)

    def test_github_webhook_and_options_are_exempt(self):
        status, body = self.request(
            "POST",
            "/v1/integrations/github/issues",
            {**JSON_HEADERS, "X-GitHub-Event": "ping"},
            b"{}",
        )
        self.assertNotEqual(status, 426, body)
        self.assertNotEqual(
            body.get("code"), CLIENT_VERSION_UNSUPPORTED
        )
        status, body = self.request("OPTIONS", "/v1/tasks", {})
        self.assertNotEqual(status, 426, body)

    def test_node_protocol_claim_is_unaffected(self):
        created = create_task(self.service)
        before = self.counts()
        status, claim = self.request(
            "POST",
            f"/v1/commands/{created.command_id}/claim",
            {"Idempotency-Key": "claim-gate-1"},
            json.dumps(
                {"nodeId": "N3", "capabilityRef": "K1"}
            ).encode(),
        )
        self.assertEqual(status, 200, claim)
        self.assertEqual(claim["runId"], "run-1")
        self.assertEqual(self.counts()["commands"], before["commands"])
        # A user write to the same task still needs client headers.
        status, body = self.request(
            "GET", f"/v1/tasks/{created.task_id}", ACTOR_HEADERS
        )
        self.assertEqual(status, 426, body)

    def test_heartbeat_is_unaffected(self):
        status, body = self.request(
            "PUT",
            "/v1/nodes/N3/heartbeat",
            {"Idempotency-Key": "heartbeat-gate-1"},
            json.dumps(
                {
                    "deviceVersion": "phase1-node",
                    "capabilities": [],
                    "currentLease": {},
                    "lastCursor": "0",
                }
            ).encode(),
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["leaseRenewal"]["renewed"], False)

    def test_node_marked_read_is_unaffected_after_node_auth(self):
        created = create_task(self.service)
        app = CoordinatorApp(
            self.service,
            node_token_map={"N3": "node-secret"},
            client_version_gate=self.gate,
        )
        status, body = app.handle(
            "GET", f"/v1/tasks/{created.task_id}", {}, b""
        )
        self.assertEqual(status, 426, body)
        # A browser presenting a node header without the node token is
        # rejected by node auth (401), not allowed to skip the gate.
        status, body = app.handle(
            "GET",
            f"/v1/tasks/{created.task_id}",
            {"X-Node-Id": "N3", "X-Actor": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 401, body)
        self.assertEqual(body["code"], "NODE_UNAUTHENTICATED")
        status, body = app.handle(
            "GET",
            f"/v1/tasks/{created.task_id}",
            {"X-Node-Token": "node-secret", "X-Node-Id": "N3"},
            b"",
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["taskId"], created.task_id)

    def test_malformed_env_fails_at_startup_before_db(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "should-not-exist.sqlite3")
            with mock.patch.dict(
                os.environ,
                {
                    "AC_COORDINATOR_DB": db_path,
                    MIN_CLIENT_VERSIONS_ENV: "web=not-a-version",
                },
                clear=False,
            ):
                with self.assertRaises(SystemExit) as cm:
                    main()
            self.assertIn(MIN_CLIENT_VERSIONS_ENV, str(cm.exception))
            self.assertIn("invalid", str(cm.exception))
            self.assertFalse(os.path.exists(db_path))
        with mock.patch.dict(
            os.environ, {MIN_CLIENT_VERSIONS_ENV: "web=0.2,web=0.3"}
        ):
            with self.assertRaises(ClientVersionConfigError):
                CoordinatorApp(self.service)

    def test_http_426_has_upgrade_header(self):
        server = create_server(self.app, host="127.0.0.1", port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        connection = None
        try:
            host, port = server.server_address[:2]
            connection = http.client.HTTPConnection(host, port, timeout=5)
            connection.request(
                "GET",
                "/v1/tasks?projectId=P9",
                headers={**ACTOR_HEADERS},
            )
            response = connection.getresponse()
            payload = json.loads(response.read())
            self.assertEqual(response.status, 426)
            self.assertEqual(
                response.getheader("Upgrade"), "client-version"
            )
            self.assertEqual(
                payload["code"], "CLIENT_VERSION_UNSUPPORTED"
            )
            # Same HTTP path with client headers passes and has no Upgrade.
            connection.request(
                "GET",
                "/v1/tasks?projectId=P9",
                headers={**ACTOR_HEADERS, **WEB_HEADERS},
            )
            response = connection.getresponse()
            payload = json.loads(response.read())
            self.assertEqual(response.status, 200, payload)
            self.assertIsNone(response.getheader("Upgrade"))
        finally:
            if connection is not None:
                connection.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
