"""Unit tests for deploy/scripts/bootstrap_device.py against a stub coordinator."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
PYTHON = sys.executable
SCRIPT = DEPLOY / "scripts" / "bootstrap_device.py"
TICKET = "TICKET-SECRET-SHOULD-NOT-BE-PRINTED"


class _Handler(BaseHTTPRequestHandler):
    records: list[dict] = []
    fail_confirm: bool = False

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        body = json.loads(raw.decode("utf-8")) if raw else {}
        types = type(self)
        types.records.append(
            {
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": body,
            }
        )
        if self.path == "/v1/pairings":
            self._respond(
                201,
                {
                    "pairingId": "pairing-1",
                    "ticket": TICKET,
                    "expiresAt": "2026-12-23T04:10:00Z",
                },
            )
            return
        if self.path == "/v1/pairings/pairing-1/confirm":
            if types.fail_confirm:
                self._respond(
                    403,
                    {
                        "code": "FORBIDDEN",
                        "message": "mobileIdentity must match the authenticated subject",
                    },
                )
                return
            self._respond(
                200,
                {
                    "deviceId": "device-1",
                    "owner": body.get("mobileIdentity"),
                    "status": "ACTIVE",
                    "bindingRev": "1",
                    "scope": (body.get("confirmation") or {}).get("scope"),
                },
            )
            return
        self._respond(404, {"code": "NOT_FOUND", "message": "route not found"})

    def _respond(self, status: int, payload: dict) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass


class BootstrapDeviceTests(unittest.TestCase):
    def setUp(self) -> None:
        _Handler.records = []
        _Handler.fail_confirm = False
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)
        host, port = self.server.server_address[:2]
        self.url = f"http://{host}:{port}"

    def _stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def run_tool(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [PYTHON, str(SCRIPT), "--coordinator-url", self.url, *args],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    def test_creates_binding_and_hides_ticket(self) -> None:
        result = self.run_tool(
            "--subject",
            "alice@example.com",
            "--project",
            "P9",
            "--actions",
            "create_task,read_task,approval",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("device binding created", result.stdout)
        self.assertIn('"deviceId": "device-1"', result.stdout)
        self.assertIn('"owner": "alice@example.com"', result.stdout)
        self.assertNotIn(TICKET, result.stdout + result.stderr)
        self.assertNotIn("pairingId", result.stdout)

        self.assertEqual(len(_Handler.records), 2)
        pairing, confirm = _Handler.records
        self.assertEqual(pairing["path"], "/v1/pairings")
        self.assertEqual(pairing["body"]["projectId"], "P9")
        self.assertEqual(pairing["body"]["desktopIdentity"], "pilot-browser")
        self.assertEqual(pairing["body"]["expiresIn"], "10m")
        self.assertTrue(pairing["headers"].get("idempotency-key"))

        self.assertEqual(confirm["path"], "/v1/pairings/pairing-1/confirm")
        self.assertEqual(confirm["headers"].get("x-authenticated-subject"), "alice@example.com")
        self.assertTrue(confirm["headers"].get("idempotency-key"))
        self.assertEqual(confirm["body"]["ticket"], TICKET)
        self.assertEqual(confirm["body"]["mobileIdentity"], "alice@example.com")
        self.assertEqual(
            confirm["body"]["confirmation"]["scope"],
            {
                "projectId": "P9",
                "actions": ["create_task", "read_task", "approval"],
            },
        )

    def test_default_scope_grants_all_project_actions(self) -> None:
        result = self.run_tool("--subject", "bob@example.com", "--project", "P7")
        self.assertEqual(result.returncode, 0, result.stderr)
        confirm = _Handler.records[1]
        self.assertEqual(
            confirm["body"]["confirmation"]["scope"], {"projectId": "P7"}
        )
        self.assertIn('"owner": "bob@example.com"', result.stdout)

    def test_unknown_action_is_rejected_without_requests(self) -> None:
        result = self.run_tool(
            "--subject", "alice@example.com", "--project", "P9", "--actions", "delete_everything"
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("unknown scope action", result.stderr)
        self.assertEqual(_Handler.records, [])

    def test_invalid_expiry_is_rejected_without_requests(self) -> None:
        result = self.run_tool(
            "--subject", "alice@example.com", "--project", "P9", "--expires-in", "soon"
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("--expires-in", result.stderr)
        self.assertEqual(_Handler.records, [])

    def test_coordinator_error_is_reported(self) -> None:
        _Handler.fail_confirm = True
        result = self.run_tool("--subject", "alice@example.com", "--project", "P9")
        self.assertEqual(result.returncode, 1)
        self.assertIn("HTTP 403", result.stderr)
        self.assertIn("FORBIDDEN", result.stderr)
        self.assertNotIn(TICKET, result.stdout + result.stderr)

    def test_dry_run_sends_no_requests(self) -> None:
        result = self.run_tool(
            "--subject", "alice@example.com", "--project", "P9", "--dry-run"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("dry-run", result.stdout)
        self.assertIn("alice@example.com", result.stdout)
        self.assertEqual(_Handler.records, [])


if __name__ == "__main__":
    unittest.main()
