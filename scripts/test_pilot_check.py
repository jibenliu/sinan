"""Tests for the read-only pilot readiness CLI (`scripts/pilot_check.py`).

These tests run against real local HTTP servers (stdlib ThreadingHTTPServer)
and do not need the full deploy stack, Docker or a database. They cover the
passing path, warnings, auth/redirect/legacy/offline/timeout failures, JSON and
human output, identity header modes, read-only behaviour and secret redaction.
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import socket
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import pilot_check  # noqa: E402

PACKS = {
    "schemaVersion": "1",
    "packs": [
        {
            "id": "controlled-fix",
            "version": "1.0.0",
            "approvalPolicy": {"makerChecker": False, "requiredApprovals": 1},
        },
        {
            "id": "frontend-change",
            "version": "1.0.0",
            "approvalPolicy": {"makerChecker": False, "requiredApprovals": 1},
        },
        {
            "id": "read-only-query",
            "version": "1.0.0",
            "approvalPolicy": {"makerChecker": False, "requiredApprovals": 1},
        },
    ],
}


def make_overview(project: str = "P9", **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "schemaVersion": "1",
        "projectId": project,
        "generatedAt": "2026-12-24T05:00:00Z",
        "access": {
            "canApproveMakerChecker": True,
            "projectScopedRole": "P9:approver",
        },
        "tasks": {
            "total": 4,
            "byPhase": {"DONE": 2, "WAITING_DECISION": 1, "QUEUED": 1},
            "makerCheckerRequired": 1,
            "last24h": 2,
            "last7d": 4,
            "scenarioUsage": [
                {
                    "scenarioPackId": "frontend-change",
                    "scenarioPackVersion": "1.0.0",
                    "count": 2,
                },
                {"scenarioPackId": None, "scenarioPackVersion": None, "count": 2},
            ],
        },
        "approvals": {
            "total": 4,
            "byState": {"PENDING": 1, "DECIDED": 2, "SUPERSEDED": 1},
            "byKind": {"CORRECTION": 3, "FINAL": 1},
            "pending": 1,
            "pendingMakerChecker": 1,
            "oldestPendingAgeSeconds": 120.0,
            "avgPendingAgeSeconds": 120.0,
            "decisions": {
                "total": 2,
                "byKindChoice": {"CORRECTION:CORRECT": 1, "FINAL:ACCEPT": 1},
                "makerCheckerDecided": 1,
            },
            "waitSeconds": {
                "avg": 75.5,
                "median": 75.5,
                "sampleCount": 2,
                "byKind": {
                    "CORRECTION": {"avg": 90.0, "median": 90.0, "sampleCount": 1},
                    "FINAL": {"avg": 61.0, "median": 61.0, "sampleCount": 1},
                },
            },
        },
        "queue": [
            {
                "approvalId": "approval-1",
                "taskId": "task-1",
                "kind": "CORRECTION",
                "state": "PENDING",
                "taskRev": "5",
                "approvalRev": "1",
                "creator": "alice@example.com",
                "phase": "WAITING_DECISION",
                "goalVersion": "1",
                "scenarioPackId": "controlled-fix",
                "scenarioPackVersion": "1.0.0",
                "makerCheckerRequired": True,
                "expiresAt": "2026-12-24T06:00:00Z",
                "remainingSeconds": 3600,
                "ageSeconds": 120,
                "createdAt": "2026-12-24T04:58:00Z",
            }
        ],
        "queueLimit": 20,
        "queueTruncated": False,
        "projectPendingApprovals": 1,
        "nodes": {
            "total": 1,
            "online": 1,
            "offline": 0,
            "items": [
                {
                    "nodeId": "N3",
                    "online": True,
                    "lastSeen": "2026-12-24T04:59:50Z",
                    "harness": "codex",
                }
            ],
            "truncated": False,
        },
        "controls": {
            "commands": {
                "byKind": {
                    "START_RUN": 2,
                    "CORRECT": 1,
                    "STEER_RUN": 1,
                    "CANCEL_RUN": 1,
                },
                "byStatus": {"APPLIED": 4, "PENDING": 1, "UNSUPPORTED": 1},
            },
            "steer": {
                "total": 1,
                "APPLIED": 1,
                "REJECTED": 0,
                "UNSUPPORTED": 0,
                "UNKNOWN": 0,
            },
            "takeovers": {
                "total": 1,
                "byState": {"FAILED": 1},
                "failed": 1,
                "claimed": 0,
            },
            "exports": 0,
            "handoffs": 1,
        },
        "notifications": {
            "total": 2,
            "deliveriesByStatus": {
                "PENDING": 0,
                "RETRY": 0,
                "SENT": 2,
                "FAILED": 0,
            },
        },
        "evidence": {"contextManifests": 4, "evidenceBundles": 2, "handoffs": 1},
        "audit": {"outboxEvents": 12},
    }
    data.update(overrides)
    return data


def zero_overview(project: str = "P9") -> dict[str, Any]:
    data = make_overview(project)
    data["access"] = {"canApproveMakerChecker": False, "projectScopedRole": None}
    data["tasks"] = {
        "total": 0,
        "byPhase": {},
        "makerCheckerRequired": 0,
        "last24h": 0,
        "last7d": 0,
        "scenarioUsage": [],
    }
    data["approvals"] = {
        "total": 0,
        "byState": {},
        "byKind": {},
        "pending": 0,
        "pendingMakerChecker": 0,
        "oldestPendingAgeSeconds": None,
        "avgPendingAgeSeconds": None,
        "decisions": {"total": 0, "byKindChoice": {}, "makerCheckerDecided": 0},
        "waitSeconds": {"avg": None, "median": None, "sampleCount": 0, "byKind": {}},
    }
    data["queue"] = []
    data["queueTruncated"] = False
    data["projectPendingApprovals"] = 0
    data["nodes"] = {"total": 0, "online": 0, "offline": 0, "items": [], "truncated": False}
    data["controls"] = {
        "commands": {"byKind": {}, "byStatus": {}},
        "steer": {
            "total": 0,
            "APPLIED": 0,
            "REJECTED": 0,
            "UNSUPPORTED": 0,
            "UNKNOWN": 0,
        },
        "takeovers": {"total": 0, "byState": {}, "failed": 0, "claimed": 0},
        "exports": 0,
        "handoffs": 0,
    }
    data["notifications"] = {
        "total": 0,
        "deliveriesByStatus": {"PENDING": 0, "RETRY": 0, "SENT": 0, "FAILED": 0},
    }
    data["evidence"] = {"contextManifests": 0, "evidenceBundles": 0, "handoffs": 0}
    data["audit"] = {"outboxEvents": 0}
    return data


Responder = Callable[[str, str, dict[str, str]], tuple[int, Any] | tuple[int, Any, dict[str, str]]]


class StubServer:
    """Real local HTTP server with pluggable routes/responder and request log."""

    def __init__(self) -> None:
        self.routes: dict[str, tuple[int, Any]] = {}
        self.responder: Responder | None = None
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        state = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "PilotCheckTestStub/1.0"

            def _handle(self) -> None:
                headers = {key.lower(): value for key, value in self.headers.items()}
                with state._lock:
                    state.requests.append(
                        {
                            "method": self.command,
                            "path": self.path,
                            "headers": headers,
                        }
                    )
                if self.command != "GET":
                    payload: Any = {"code": "METHOD_NOT_ALLOWED", "message": "GET only"}
                    self._send(405, payload)
                    return
                if state.responder is not None:
                    result = state.responder(self.command, self.path, headers)
                else:
                    result = state.routes.get(self.path, (404, {"code": "NOT_FOUND", "message": "not found"}))
                status, body = result[0], result[1]
                extra_headers = result[2] if len(result) > 2 else None
                self._send(status, body, extra_headers or {})

            def do_GET(self) -> None:  # noqa: N802
                self._handle()

            def do_POST(self) -> None:  # noqa: N802
                self._handle()

            def do_PUT(self) -> None:  # noqa: N802
                self._handle()

            def do_DELETE(self) -> None:  # noqa: N802
                self._handle()

            def _send(self, status: int, body: Any, extra: dict[str, str] | None = None) -> None:
                if isinstance(body, (dict, list)):
                    raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                    content_type = "application/json"
                elif isinstance(body, bytes):
                    raw = body
                    content_type = "application/octet-stream"
                elif body is None:
                    raw = b""
                    content_type = "text/plain"
                else:
                    raw = str(body).encode("utf-8")
                    content_type = "text/plain"
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(raw)))
                    for name, value in (extra or {}).items():
                        self.send_header(name, value)
                    self.end_headers()
                    if raw:
                        self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        self.thread.start()

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2.0)


def coordinator_routes(
    *,
    project: str = "P9",
    overview: Any = None,
    nodes: Any = None,
    packs: Any = None,
    health: Any = None,
) -> dict[str, tuple[int, Any]]:
    return {
        "/v1/health": health if health is not None else (200, {"status": "ok"}),
        "/v1/scenario-packs": packs if packs is not None else (200, PACKS),
        f"/v1/projects/{project}/nodes": nodes
        if nodes is not None
        else (
            200,
            {
                "nodes": [
                    {
                        "nodeId": "N3",
                        "online": True,
                        "lastSeen": "2026-12-24T04:59:50Z",
                        "environment": {"harness": "codex"},
                    }
                ]
            },
        ),
        f"/v1/projects/{project}/overview": overview
        if overview is not None
        else (200, make_overview(project)),
    }


class PilotCheckTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.coordinator = StubServer()
        self.web = StubServer()
        self.coordinator.routes = coordinator_routes()
        self.web.routes = {"/healthz": (200, {"status": "ok"})}
        self._streams: list[StubServer] = [self.coordinator, self.web]

    def tearDown(self) -> None:
        for server in self._streams:
            server.close()

    def run_cli(
        self,
        args: list[str] | None = None,
        *,
        env: dict[str, str] | None = None,
    ) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        argv = [
            "--coordinator",
            self.coordinator.url,
            "--project",
            "P9",
            "--actor",
            "alice@example.com",
            "--projects",
            "P9",
        ]
        if args is not None:
            argv = list(args)
        code = pilot_check.main(
            argv,
            env={} if env is None else env,
            stdout=out,
            stderr=err,
        )
        return code, out.getvalue(), err.getvalue()

    def json_report(self, args: list[str], *, env: dict[str, str] | None = None) -> tuple[int, dict[str, Any], str, str]:
        code, out, err = self.run_cli([*args, "--json"], env=env)
        self.assertNotIn("Traceback", out + err)
        try:
            report = json.loads(out)
        except json.JSONDecodeError as error:
            self.fail(f"stdout was not JSON: {error}\nstdout={out!r}\nstderr={err!r}")
        return code, report, out, err


class HappyPathTests(PilotCheckTestCase):
    def test_all_required_checks_pass_human_and_json(self) -> None:
        args = ["--coordinator", self.coordinator.url, "--project", "P9", "--actor", "alice@example.com", "--web", self.web.url]
        code, out, err = self.run_cli(args)
        self.assertEqual(code, 0, out + err)
        self.assertNotIn("Traceback", out + err)
        for needle in (
            "Sinan pilot readiness check",
            "[PASS] coordinator health",
            "[PASS] Scenario Pack catalog",
            "3 pack(s): controlled-fix, frontend-change, read-only-query",
            "[PASS] project nodes online",
            "1 online / 1 total",
            "[PASS] project overview",
            "approvals: 1 pending",
            "queue: 1/1 actionable",
            "[PASS] web reachability",
            "Summary: 5 passed, 0 failed, 0 warning(s), 0 skipped",
            "Pilot readiness: READY",
        ):
            self.assertIn(needle, out, needle)
        self.assertEqual(err, "")

        code, report, out, err = self.json_report(args)
        self.assertEqual(code, 0)
        self.assertEqual(report["schemaVersion"], "1")
        self.assertEqual(report["tool"], "AgentConsistency-PilotCheck/1.0")
        self.assertEqual(report["project"], "P9")
        self.assertEqual(report["identity"]["mode"], "trusted")
        self.assertEqual(report["identity"]["actor"], "alice@example.com")
        self.assertEqual(report["identity"]["projects"], ["P9"])
        self.assertFalse(report["identity"]["tokenConfigured"])
        self.assertEqual(report["summary"], {"ready": True, "passed": 5, "failed": 0, "skipped": 0, "warnings": 0, "exitCode": 0})
        self.assertEqual([c["status"] for c in report["checks"]], ["pass"] * 5)
        self.assertEqual(report["overview"]["tasks"]["total"], 4)
        self.assertEqual(report["overview"]["approvals"]["pending"], 1)
        self.assertEqual(len(report["overview"]["queue"]), 1)
        self.assertEqual(report["checks"][3]["details"]["queue"]["preview"][0]["approvalId"], "approval-1")

    def test_web_omitted_is_skipped_not_failure(self) -> None:
        args = ["--coordinator", self.coordinator.url, "--project", "P9", "--actor", "alice@example.com"]
        code, out, err = self.run_cli(args)
        self.assertEqual(code, 0, out + err)
        self.assertIn("[SKIP] web reachability", out)
        self.assertIn("Summary: 4 passed, 0 failed, 0 warning(s), 1 skipped", out)
        code, report, _, _ = self.json_report(args)
        self.assertEqual(code, 0)
        self.assertEqual(report["summary"]["skipped"], 1)
        web_check = [c for c in report["checks"] if c["id"] == "web_reachability"][0]
        self.assertEqual(web_check["status"], "skipped")
        self.assertFalse(web_check["required"])

    def test_all_requests_are_get_and_loopback_bypasses_dead_proxy(self) -> None:
        dead_proxy = "http://127.0.0.1:9"
        with mock.patch.dict(
            os.environ,
            {"HTTP_PROXY": dead_proxy, "http_proxy": dead_proxy, "ALL_PROXY": dead_proxy, "NO_PROXY": ""},
            clear=False,
        ):
            code, out, err = self.run_cli(
                [
                    "--coordinator",
                    self.coordinator.url,
                    "--project",
                    "P9",
                    "--actor",
                    "alice@example.com",
                    "--web",
                    self.web.url,
                ]
            )
        self.assertEqual(code, 0, out + err)
        self.assertEqual(
            [req["method"] for req in self.coordinator.requests],
            ["GET"] * len(self.coordinator.requests),
        )
        self.assertEqual([req["method"] for req in self.web.requests], ["GET"])
        self.assertTrue(all(req["path"].startswith("/v1/") for req in self.coordinator.requests))


class IdentityAndSecretTests(PilotCheckTestCase):
    def test_trusted_headers_sent_and_identity_reported(self) -> None:
        code, report, out, err = self.json_report(
            [
                "--coordinator",
                self.coordinator.url,
                "--project",
                "P9",
                "--actor",
                "approver@example.com",
                "--projects",
                "P9,P10",
                "--roles",
                "approver,P9:approver",
            ]
        )
        self.assertEqual(code, 0, out + err)
        self.assertEqual(report["identity"]["projects"], ["P9", "P10"])
        self.assertEqual(report["identity"]["roles"], ["approver", "P9:approver"])
        overview_requests = [r for r in self.coordinator.requests if r["path"].endswith("/overview")]
        self.assertEqual(len(overview_requests), 1)
        headers = overview_requests[0]["headers"]
        self.assertEqual(headers.get("x-authenticated-subject"), "approver@example.com")
        self.assertEqual(headers.get("x-authenticated-projects"), "P9,P10")
        self.assertEqual(headers.get("x-authenticated-roles"), "approver,P9:approver")
        self.assertEqual(headers.get("x-client-kind"), "web")
        self.assertEqual(headers.get("x-client-version"), "0.2")
        self.assertNotIn("x-actor", headers)
        self.assertNotIn("x-node-token", headers)
        self.assertNotIn("x-node-id", headers)
        self.assertNotIn("authorization", headers)

    def test_dev_mode_sends_x_actor_and_ignores_projects_roles(self) -> None:
        code, report, out, err = self.json_report(
            [
                "--coordinator",
                self.coordinator.url,
                "--project",
                "P9",
                "--dev",
                "--actor",
                "actor:U7",
                "--projects",
                "P10",
                "--roles",
                "approver",
            ]
        )
        self.assertEqual(code, 0, out + err)
        self.assertEqual(report["identity"]["mode"], "dev")
        self.assertEqual(report["identity"]["actor"], "actor:U7")
        for request in self.coordinator.requests:
            headers = request["headers"]
            self.assertEqual(headers.get("x-actor"), "actor:U7")
            self.assertEqual(headers.get("x-client-kind"), "web")
            self.assertEqual(headers.get("x-client-version"), "0.2")
            self.assertNotIn("x-authenticated-subject", headers)
            self.assertNotIn("x-authenticated-projects", headers)
            self.assertNotIn("x-authenticated-roles", headers)

    def _maker_checker_catalog(self) -> dict[str, Any]:
        return {
            "schemaVersion": "1",
            "packs": [
                {
                    "id": "controlled-fix",
                    "version": "1.0.0",
                    "approvalPolicy": {"makerChecker": True, "requiredApprovals": 1},
                },
                {
                    "id": "dual-approval",
                    "version": "1.0.0",
                    "approvalPolicy": {"makerChecker": True, "requiredApprovals": 2},
                },
                {
                    "id": "frontend-change",
                    "version": "1.0.0",
                    "approvalPolicy": {"makerChecker": False, "requiredApprovals": 1},
                },
            ],
        }

    def test_dev_mode_with_maker_checker_packs_fails_required_check(self) -> None:
        self.coordinator.routes["/v1/scenario-packs"] = (200, self._maker_checker_catalog())
        code, report, out, err = self.json_report(
            [
                "--coordinator",
                self.coordinator.url,
                "--project",
                "P9",
                "--dev",
                "--actor",
                "actor:U7",
            ]
        )
        self.assertEqual(code, 2, out + err)
        self.assertFalse(report["summary"]["ready"])
        self.assertEqual(report["summary"]["exitCode"], 2)
        checks = {check["id"]: check for check in report["checks"]}
        self.assertEqual(checks["scenario_packs"]["status"], "pass")
        posture = checks["identity_posture"]
        self.assertEqual(posture["status"], "fail")
        self.assertTrue(posture["required"])
        self.assertEqual(
            posture["details"]["makerCheckerPackIds"],
            ["controlled-fix", "dual-approval"],
        )
        self.assertEqual(posture["details"]["identityMode"], "dev")
        self.assertIn("trusted-header/OIDC", posture["message"])
        self.assertNotIn("Traceback", out + err)
        human_code, human_out, human_err = self.run_cli(
            [
                "--coordinator",
                self.coordinator.url,
                "--project",
                "P9",
                "--dev",
                "--actor",
                "actor:U7",
            ]
        )
        self.assertEqual(human_code, 2, human_out + human_err)
        self.assertIn("[FAIL] dev identity vs maker-checker", human_out)
        self.assertIn("Pilot readiness: NOT READY", human_out)

        code, trusted_report, trusted_out, trusted_err = self.json_report(
            [
                "--coordinator",
                self.coordinator.url,
                "--project",
                "P9",
                "--actor",
                "alice@example.com",
            ]
        )
        self.assertEqual(code, 0, trusted_out + trusted_err)
        self.assertTrue(trusted_report["summary"]["ready"])
        self.assertNotIn(
            "identity_posture",
            [check["id"] for check in trusted_report["checks"]],
        )

    def test_dev_mode_env_also_triggers_maker_checker_failure(self) -> None:
        self.coordinator.routes["/v1/scenario-packs"] = (200, self._maker_checker_catalog())
        code, report, out, err = self.json_report(
            [
                "--coordinator",
                self.coordinator.url,
                "--project",
                "P9",
                "--actor",
                "actor:U7",
            ],
            env={"AC_PILOT_DEV": "1"},
        )
        self.assertEqual(code, 2, out + err)
        checks = {check["id"]: check for check in report["checks"]}
        self.assertEqual(checks["identity_posture"]["status"], "fail")
        self.assertEqual(report["identity"]["mode"], "dev")

    def test_token_is_sent_to_coordinator_only_and_never_printed(self) -> None:
        token = "pilot-readonly-token-SECRET-123"
        args = [
            "--coordinator",
            self.coordinator.url,
            "--project",
            "P9",
            "--actor",
            "alice@example.com",
            "--token",
            token,
            "--web",
            self.web.url,
        ]
        code, out, err = self.run_cli(args)
        self.assertEqual(code, 0, out + err)
        self.assertNotIn(token, out + err)
        overview_requests = [r for r in self.coordinator.requests if r["path"].endswith("/overview")]
        self.assertEqual(overview_requests[0]["headers"].get("authorization"), f"Bearer {token}")
        self.assertEqual(overview_requests[0]["headers"].get("x-client-kind"), "web")
        self.assertEqual(overview_requests[0]["headers"].get("x-client-version"), "0.2")
        self.assertNotIn("authorization", self.web.requests[0]["headers"])
        self.assertNotIn("x-client-kind", self.web.requests[0]["headers"])
        code, report, out, err = self.json_report(args)
        self.assertEqual(code, 0)
        self.assertNotIn(token, out + err)
        self.assertTrue(report["identity"]["tokenConfigured"])

    def test_env_defaults_are_used_and_token_not_printed(self) -> None:
        token = "env-token-SECRET-456"
        env = {
            "AC_PILOT_COORDINATOR": self.coordinator.url,
            "AC_PILOT_PROJECT": "P9",
            "AC_PILOT_ACTOR": "env-user@example.com",
            "AC_PILOT_PROJECTS": "P9",
            "AC_PILOT_ROLES": "approver",
            "AC_PILOT_TOKEN": token,
            "AC_PILOT_WEB": self.web.url,
        }
        code, out, err = self.run_cli([], env=env)
        self.assertEqual(code, 0, out + err)
        self.assertNotIn(token, out + err)
        self.assertIn("project: P9", out)
        self.assertIn("env-user@example.com", out)
        overview_request = [r for r in self.coordinator.requests if r["path"].endswith("/overview")][0]
        self.assertEqual(overview_request["headers"].get("authorization"), f"Bearer {token}")
        self.assertEqual(overview_request["headers"].get("x-authenticated-roles"), "approver")
        self.assertEqual(overview_request["headers"].get("x-client-kind"), "web")
        self.assertEqual(overview_request["headers"].get("x-client-version"), "0.2")
        web_request = self.web.requests[0]
        self.assertNotIn("authorization", web_request["headers"])

    def test_dev_env_flag(self) -> None:
        env = {
            "AC_PILOT_COORDINATOR": self.coordinator.url,
            "AC_PILOT_PROJECT": "P9",
            "AC_PILOT_ACTOR": "U7",
            "AC_PILOT_DEV": "1",
        }
        code, report, out, err = self.json_report([], env=env)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(report["identity"]["mode"], "dev")
        self.assertEqual(self.coordinator.requests[0]["headers"].get("x-actor"), "U7")
        self.assertEqual(self.coordinator.requests[0]["headers"].get("x-client-kind"), "web")
        self.assertEqual(self.coordinator.requests[0]["headers"].get("x-client-version"), "0.2")

    def test_url_credentials_rejected_without_echo(self) -> None:
        secret = "url-password-SECRET-789"
        code, out, err = self.run_cli(
            ["--coordinator", f"http://user:{secret}@127.0.0.1:8080", "--actor", "alice@example.com"]
        )
        self.assertEqual(code, 2)
        self.assertIn("must not embed credentials", err)
        self.assertNotIn(secret, out + err)
        self.assertNotIn("Traceback", out + err)

    def test_invalid_project_rejected_locally_without_requests(self) -> None:
        for bad in ("../etc", "bad project", "", "P9/extra", "x" * 129):
            code, out, err = self.run_cli(
                ["--coordinator", self.coordinator.url, "--project", bad, "--actor", "alice@example.com"]
            )
            self.assertEqual(code, 2, (bad, out, err))
            self.assertIn("project id must match", err)
            self.assertNotIn("Traceback", err)
        self.assertEqual(self.coordinator.requests, [])

    def test_invalid_project_json_error(self) -> None:
        code, out, err = self.run_cli(
            ["--coordinator", self.coordinator.url, "--project", "bad project", "--actor", "a@b.test", "--json"]
        )
        self.assertEqual(code, 2)
        report = json.loads(out)
        self.assertFalse(report["summary"]["ready"])
        self.assertEqual(report["error"]["code"], "INVALID_CONFIGURATION")
        self.assertNotIn("Traceback", out + err)


class FailurePathTests(PilotCheckTestCase):
    def test_unauthorized_401_reports_guidance_and_exit_2(self) -> None:
        def responder(method: str, path: str, headers: dict[str, str]):
            if path == "/v1/health":
                return 200, {"status": "ok"}
            return 401, {"code": "UNAUTHENTICATED", "message": "trusted identity header is missing"}

        self.coordinator.responder = responder
        args = ["--coordinator", self.coordinator.url, "--project", "P9"]
        code, out, err = self.run_cli(args)
        self.assertEqual(code, 2)
        self.assertNotIn("Traceback", out + err)
        self.assertIn("UNAUTHENTICATED", out)
        self.assertIn("--actor", out)
        self.assertIn("Pilot readiness: NOT READY", out)
        code, report, out, err = self.json_report(args)
        self.assertEqual(code, 2)
        self.assertFalse(report["summary"]["ready"])
        self.assertEqual(report["summary"]["failed"], 3)
        failed = [c for c in report["checks"] if c["status"] == "fail"]
        self.assertTrue(all("authentication" in c["message"] or "--actor" in c["message"] for c in failed))

    def test_forbidden_project_guidance(self) -> None:
        self.coordinator.routes["/v1/projects/P9/overview"] = (
            403,
            {"code": "FORBIDDEN", "message": "project access is required for the project overview"},
        )
        args = ["--coordinator", self.coordinator.url, "--project", "P9", "--actor", "other@example.com", "--projects", "P10"]
        code, out, err = self.run_cli(args)
        self.assertEqual(code, 2)
        self.assertNotIn("Traceback", out + err)
        self.assertIn("project access is required for 'P9'", out)
        self.assertIn("--projects", out)

    def test_node_marker_403_guidance(self) -> None:
        self.coordinator.routes["/v1/projects/P9/overview"] = (
            403,
            {"code": "NODE_FORBIDDEN", "message": "node tokens are not accepted for user routes"},
        )
        code, out, err = self.run_cli(
            ["--coordinator", self.coordinator.url, "--project", "P9", "--actor", "alice@example.com"]
        )
        self.assertEqual(code, 2)
        self.assertIn("reject node markers or node tokens", out)
        self.assertIn("do not pass node tokens", out)

    def test_overview_missing_404_legacy_guidance(self) -> None:
        self.coordinator.routes["/v1/projects/P9/overview"] = (
            404,
            {"code": "NOT_FOUND", "message": "not found"},
        )
        args = ["--coordinator", self.coordinator.url, "--project", "P9", "--actor", "alice@example.com"]
        code, out, err = self.run_cli(args)
        self.assertEqual(code, 2)
        self.assertNotIn("Traceback", out + err)
        self.assertIn("project overview endpoint is missing", out)
        self.assertIn("Unknown-but-authorized projects return 200 zeros", out)
        code, report, _, _ = self.json_report(args)
        self.assertEqual(code, 2)
        overview_check = [c for c in report["checks"] if c["id"] == "project_overview"][0]
        self.assertEqual(overview_check["status"], "fail")
        self.assertEqual(overview_check["httpStatus"], 404)

    def test_overview_schema_mismatch_fails_gracefully(self) -> None:
        bad = make_overview()
        del bad["queue"]
        bad["tasks"]["total"] = "four"
        self.coordinator.routes["/v1/projects/P9/overview"] = (200, bad)
        code, out, err = self.run_cli(
            ["--coordinator", self.coordinator.url, "--project", "P9", "--actor", "alice@example.com"]
        )
        self.assertEqual(code, 2)
        self.assertIn("overview schema mismatch", out)
        self.assertIn("queue", out)
        self.assertNotIn("Traceback", out + err)

    def test_unknown_project_zero_overview_passes_with_warnings(self) -> None:
        self.coordinator.routes = coordinator_routes(overview=(200, zero_overview("P9")))
        code, report, out, err = self.json_report(
            ["--coordinator", self.coordinator.url, "--project", "P9", "--actor", "alice@example.com"]
        )
        self.assertEqual(code, 0, out + err)
        self.assertTrue(report["summary"]["ready"])
        self.assertEqual(report["overview"]["tasks"]["total"], 0)
        self.assertGreaterEqual(report["summary"]["warnings"], 2)
        joined = " | ".join(report["warnings"])
        self.assertIn("no tasks in project yet", joined)
        self.assertIn("no pending approvals", joined)
        self.assertIn("no notification deliveries recorded", joined)

    def test_all_nodes_offline_fails_and_mixed_warns(self) -> None:
        offline_nodes = {
            "nodes": [
                {"nodeId": "N3", "online": False, "lastSeen": "2026-12-24T04:00:00Z", "environment": {"harness": "codex"}},
                {"nodeId": "N4", "online": True, "lastSeen": "2026-12-24T04:59:50Z", "environment": {"harness": "claude"}},
            ]
        }
        self.coordinator.routes["/v1/projects/P9/nodes"] = (200, offline_nodes)
        overview = make_overview()
        overview["nodes"] = {
            "total": 2,
            "online": 1,
            "offline": 1,
            "items": [
                {"nodeId": "N3", "online": False, "lastSeen": "2026-12-24T04:00:00Z", "harness": "codex"},
                {"nodeId": "N4", "online": True, "lastSeen": "2026-12-24T04:59:50Z", "harness": "claude"},
            ],
            "truncated": False,
        }
        self.coordinator.routes["/v1/projects/P9/overview"] = (200, overview)
        code, report, out, err = self.json_report(
            ["--coordinator", self.coordinator.url, "--project", "P9", "--actor", "alice@example.com"]
        )
        self.assertEqual(code, 0, out + err)
        self.assertEqual(report["checks"][2]["status"], "pass")
        self.assertIn("1 online / 2 total", report["checks"][2]["message"])
        self.assertTrue(any("1 node(s) offline" in w for w in report["warnings"]))

        all_offline = {
            "nodes": [
                {"nodeId": "N3", "online": False, "lastSeen": "2026-12-24T04:00:00Z", "environment": {"harness": "codex"}}
            ]
        }
        self.coordinator.routes["/v1/projects/P9/nodes"] = (200, all_offline)
        code, out, err = self.run_cli(
            ["--coordinator", self.coordinator.url, "--project", "P9", "--actor", "alice@example.com"]
        )
        self.assertEqual(code, 2)
        self.assertIn("0 of 1 node(s) online", out)
        self.assertIn("Pilot readiness: NOT READY", out)
        self.assertNotIn("Traceback", out + err)

    def test_empty_or_malformed_scenario_catalog_fails(self) -> None:
        self.coordinator.routes["/v1/scenario-packs"] = (200, {"schemaVersion": "1", "packs": []})
        code, out, err = self.run_cli(
            ["--coordinator", self.coordinator.url, "--project", "P9", "--actor", "alice@example.com"]
        )
        self.assertEqual(code, 2)
        self.assertIn("catalog returned 0 packs", out)
        self.assertNotIn("Traceback", out + err)

        self.coordinator.routes["/v1/scenario-packs"] = (200, {"schemaVersion": "1"})
        code, out, err = self.run_cli(
            ["--coordinator", self.coordinator.url, "--project", "P9", "--actor", "alice@example.com"]
        )
        self.assertEqual(code, 2)
        self.assertIn("missing packs[]", out)

    def test_queue_and_notification_warnings(self) -> None:
        overview = make_overview()
        overview["queue"] = []
        overview["queueTruncated"] = True
        overview["queueLimit"] = 20
        overview["projectPendingApprovals"] = 5
        overview["approvals"]["pending"] = 5
        overview["notifications"] = {
            "total": 3,
            "deliveriesByStatus": {"PENDING": 0, "RETRY": 0, "SENT": 1, "FAILED": 2},
        }
        self.coordinator.routes["/v1/projects/P9/overview"] = (200, overview)
        code, report, out, err = self.json_report(
            ["--coordinator", self.coordinator.url, "--project", "P9", "--actor", "alice@example.com"]
        )
        self.assertEqual(code, 0, out + err)
        joined = " | ".join(report["warnings"])
        self.assertIn("project has 5 pending approval(s) but 0 are actionable", joined)
        self.assertIn("actionable queue truncated at limit 20", joined)
        self.assertIn("2 notification delivery(ies) in FAILED state", joined)

    def test_unreachable_coordinator_fails_gracefully(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        dead_url = f"http://127.0.0.1:{port}"
        code, out, err = self.run_cli(
            ["--coordinator", dead_url, "--project", "P9", "--actor", "alice@example.com", "--timeout", "0.5"]
        )
        self.assertEqual(code, 2)
        self.assertNotIn("Traceback", out + err)
        self.assertIn("coordinator health", out)
        self.assertIn("not run: coordinator unreachable", out)
        self.assertIn("Pilot readiness: NOT READY", out)
        code, report, _, _ = self.json_report(
            ["--coordinator", dead_url, "--project", "P9", "--actor", "alice@example.com", "--timeout", "0.5"]
        )
        self.assertEqual(code, 2)
        self.assertFalse(report["summary"]["ready"])
        self.assertEqual(report["checks"][0]["httpStatus"], None)

    def test_timeout_is_reported_without_traceback(self) -> None:
        def slow(method: str, path: str, headers: dict[str, str]):
            if path == "/v1/health":
                time.sleep(1.5)
                return 200, {"status": "ok"}
            return 200, {}

        self.coordinator.responder = slow
        code, out, err = self.run_cli(
            [
                "--coordinator",
                self.coordinator.url,
                "--project",
                "P9",
                "--actor",
                "alice@example.com",
                "--timeout",
                "0.2",
            ]
        )
        self.assertEqual(code, 2)
        self.assertNotIn("Traceback", out + err)
        self.assertIn("request timed out", out)
        self.assertIn("not run: coordinator unreachable", out)

    def test_health_malformed_fails(self) -> None:
        self.coordinator.routes["/v1/health"] = (200, {"status": "starting"})
        code, out, err = self.run_cli(
            ["--coordinator", self.coordinator.url, "--project", "P9", "--actor", "alice@example.com"]
        )
        self.assertEqual(code, 2)
        self.assertIn("status=ok", out)
        self.assertNotIn("Traceback", out + err)


class WebCheckTests(PilotCheckTestCase):
    def test_web_healthz_pass(self) -> None:
        self.web.routes = {"/healthz": (200, {"status": "ok"})}
        code, report, out, err = self.json_report(
            ["--coordinator", self.coordinator.url, "--project", "P9", "--actor", "alice@example.com", "--web", self.web.url]
        )
        self.assertEqual(code, 0, out + err)
        check = [c for c in report["checks"] if c["id"] == "web_reachability"][0]
        self.assertEqual(check["status"], "pass")
        self.assertEqual(check["httpStatus"], 200)
        self.assertEqual(self.web.requests[0]["path"], "/healthz")

    def test_web_redirect_and_auth_gated_are_reachable(self) -> None:
        self.web.routes = {"/healthz": (302, None)}
        code, report, out, err = self.json_report(
            ["--coordinator", self.coordinator.url, "--project", "P9", "--actor", "alice@example.com", "--web", self.web.url]
        )
        self.assertEqual(code, 0, out + err)
        check = [c for c in report["checks"] if c["id"] == "web_reachability"][0]
        self.assertEqual(check["status"], "pass")
        self.assertIn("redirect", check["message"])

        self.web.requests.clear()
        self.web.routes = {"/healthz": (404, {"error": "not found"}), "/": (401, {"error": "auth"})}
        code, report, out, err = self.json_report(
            ["--coordinator", self.coordinator.url, "--project", "P9", "--actor", "alice@example.com", "--web", self.web.url]
        )
        self.assertEqual(code, 0, out + err)
        check = [c for c in report["checks"] if c["id"] == "web_reachability"][0]
        self.assertEqual(check["status"], "pass")
        self.assertEqual(check["details"]["path"], "/")
        self.assertIn("auth-gated", check["message"])
        self.assertEqual([r["path"] for r in self.web.requests], ["/healthz", "/"])

    def test_web_unreachable_or_5xx_fails_required(self) -> None:
        self.web.routes = {"/healthz": (500, {"error": "boom"})}
        code, report, out, err = self.json_report(
            ["--coordinator", self.coordinator.url, "--project", "P9", "--actor", "alice@example.com", "--web", self.web.url]
        )
        self.assertEqual(code, 2, out + err)
        check = [c for c in report["checks"] if c["id"] == "web_reachability"][0]
        self.assertEqual(check["status"], "fail")
        self.assertTrue(check["required"])
        self.assertFalse(report["summary"]["ready"])

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        code, out, err = self.run_cli(
            [
                "--coordinator",
                self.coordinator.url,
                "--project",
                "P9",
                "--actor",
                "alice@example.com",
                "--web",
                f"http://127.0.0.1:{port}",
                "--timeout",
                "0.5",
            ]
        )
        self.assertEqual(code, 2)
        self.assertIn("web unreachable", out)
        self.assertNotIn("Traceback", out + err)

    def test_invalid_web_url_is_config_error(self) -> None:
        code, out, err = self.run_cli(
            ["--coordinator", self.coordinator.url, "--project", "P9", "--actor", "alice@example.com", "--web", "ftp://example.test"]
        )
        self.assertEqual(code, 2)
        self.assertIn("web URL must use http:// or https://", err)
        self.assertNotIn("Traceback", err)


if __name__ == "__main__":
    unittest.main()
