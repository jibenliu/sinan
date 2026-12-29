"""Commercialization Round 7: signed audit-export SIEM push tests."""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from unittest import mock

from services.coordinator import audit_export
from services.coordinator.audit_export import (
    AuditPushSettings,
    PUSH_USER_AGENT,
    build_push_headers,
    encode_bundle,
    export_audit_bundle,
    load_export_file,
    resolve_push_settings,
    validate_push_url,
    verify_bundle_digest,
)
from services.coordinator.tests.test_audit_tooling import (
    _db_snapshot,
    seed_audit_database,
)

SECRET = "AUDIT_PUSH_SECRET_MARKER_7f3a"
URL_TOKEN = "AUDIT_PUSH_URL_TOKEN_MARKER_9c2e"
ROOT = Path(__file__).resolve().parents[3]


class _ReceiverServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, responder: Callable[[dict[str, Any]], Any]):
        super().__init__(("127.0.0.1", 0), _ReceiverHandler)
        self.responder = responder
        self.records: list[dict[str, Any]] = []
        self.lock = threading.Lock()


class _ReceiverHandler(BaseHTTPRequestHandler):
    server: _ReceiverServer

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(length) if length > 0 else b""
        record = {
            "method": "POST",
            "path": self.path,
            "headers": {key: value for key, value in self.headers.items()},
            "body": body,
        }
        with self.server.lock:
            self.server.records.append(record)
        spec = self.server.responder(record)
        if isinstance(spec, list):
            spec = spec[0]
        if isinstance(spec, tuple):
            status, headers, response_body = spec[:3]
            delay = spec[3] if len(spec) > 3 else 0
        else:
            status, headers, response_body, delay = 200, {}, b"", 0
        if delay:
            time.sleep(delay)
        try:
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(response_body)))
            self.end_headers()
            if response_body:
                self.wfile.write(response_body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, format: str, *args: object) -> None:
        return


class Receiver:
    def __init__(
        self,
        responder: Callable[[dict[str, Any]], Any] | None = None,
        *,
        path: str = "/hook",
    ) -> None:
        self.path = path
        self.server = _ReceiverServer(responder or (lambda record: (200, {}, b"ok")))
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            daemon=True,
        )
        self.thread.start()

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}{self.path}"

    @property
    def records(self) -> list[dict[str, Any]]:
        with self.server.lock:
            return list(self.server.records)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def _clean_env(**overrides: str) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("AC_AUDIT_PUSH_")
    }
    env.update(overrides)
    return env


class AuditPushTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.tmp = Path(self._temp.name)
        self.db = self.tmp / "coordinator.sqlite3"
        self.facts = seed_audit_database(self.db)
        self.receivers: list[Receiver] = []

    def receiver(
        self,
        responder: Callable[[dict[str, Any]], Any] | None = None,
        *,
        path: str = "/hook",
    ) -> Receiver:
        server = Receiver(responder, path=path)
        self.receivers.append(server)
        self.addCleanup(server.close)
        return server

    def run_cli(
        self,
        argv: list[str],
        *,
        env: dict[str, str] | None = None,
    ) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        clean = _clean_env(**(env or {}))
        with mock.patch.dict(os.environ, clean, clear=True):
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(
                stderr
            ):
                code = audit_export.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def assert_no_secret_leak(self, *texts: str) -> None:
        for text in texts:
            self.assertNotIn(SECRET, text)
            self.assertNotIn(URL_TOKEN, text)
            self.assertNotIn("PUSH_URL_TOKEN", text)
            self.assertNotIn("AUDIT_PUSH_SECRET", text)
            self.assertNotIn("coordinator-audit-bundle/v1", text)
            self.assertNotIn("task-1", text)
            self.assertNotIn("actor:U7", text)

    def assert_no_secret_or_url(self, *texts: str) -> None:
        for text in texts:
            self.assertNotIn(SECRET, text)
            self.assertNotIn(URL_TOKEN, text)
            self.assertNotIn("PUSH_URL_TOKEN", text)
            self.assertNotIn("AUDIT_PUSH_SECRET", text)

    @staticmethod
    def header(record: dict[str, Any], name: str) -> str | None:
        lower = name.lower()
        for key, value in record["headers"].items():
            if key.lower() == lower:
                return value
        return None

    def verify_signature(self, record: dict[str, Any], secret: str = SECRET) -> None:
        expected = "sha256=" + hmac.new(
            secret.encode("utf-8"),
            record["body"],
            hashlib.sha256,
        ).hexdigest()
        self.assertEqual(
            self.header(record, "X-AgentConsistency-Signature"),
            expected,
        )
        self.assertEqual(
            self.header(record, "X-AgentConsistency-Event"),
            "audit-export",
        )
        self.assertEqual(
            self.header(record, "User-Agent"),
            PUSH_USER_AGENT,
        )

    def test_json_push_success_headers_signature_digest_body_and_readonly(self):
        server = self.receiver(path=f"/hook?token={URL_TOKEN}")
        out = self.tmp / "audit.json"
        before_db = _db_snapshot(self.db)
        before_files = set(p.name for p in self.tmp.iterdir())
        code, stdout, stderr = self.run_cli(
            [
                "--db",
                str(self.db),
                "--out",
                str(out),
                "--format",
                "json",
                "--push-url",
                server.url,
                "--push-secret",
                SECRET,
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stdout, "")
        self.assertEqual(len(server.records), 1)
        record = server.records[0]
        self.assertEqual(record["method"], "POST")
        self.assertEqual(record["path"], f"/hook?token={URL_TOKEN}")
        expected_text = encode_bundle(export_audit_bundle(self.db), fmt="json")
        self.assertEqual(record["body"], expected_text.encode("utf-8"))
        expected_bundle = load_export_file(out)
        self.assertTrue(verify_bundle_digest(expected_bundle))
        self.assertEqual(
            self.header(record, "Content-Type"),
            "application/json",
        )
        self.assertEqual(
            self.header(record, "X-AgentConsistency-Bundle-Digest"),
            expected_bundle["bundleDigest"],
        )
        self.assertEqual(
            self.header(record, "X-AgentConsistency-Task-Count"),
            "2",
        )
        self.verify_signature(record)
        self.assertRegex(
            stderr,
            r"^pushed audit bundle: digest=sha256:[0-9a-f]{64} "
            r"tasks=2 status=200\n$",
        )
        self.assert_no_secret_leak(stdout, stderr)
        self.assertEqual(out.read_bytes(), record["body"])
        # Read-only: DB/WAL snapshot unchanged and no state/cursor files.
        self.assertEqual(_db_snapshot(self.db), before_db)
        after_files = set(p.name for p in self.tmp.iterdir())
        self.assertEqual(after_files - before_files, {"audit.json"})

    def test_jsonl_push_success_content_type_and_loadable_body(self):
        server = self.receiver()
        out = self.tmp / "audit.jsonl"
        code, stdout, stderr = self.run_cli(
            [
                "--db",
                str(self.db),
                "--out",
                str(out),
                "--format",
                "jsonl",
                "--push-url",
                server.url,
                "--push-secret",
                SECRET,
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stdout, "")
        self.assertEqual(len(server.records), 1)
        record = server.records[0]
        self.assertEqual(
            self.header(record, "Content-Type"),
            "application/x-ndjson",
        )
        loaded = load_export_file(out)
        self.assertEqual(
            self.header(record, "X-AgentConsistency-Bundle-Digest"),
            loaded["bundleDigest"],
        )
        self.assertEqual(
            self.header(record, "X-AgentConsistency-Task-Count"),
            "2",
        )
        self.verify_signature(record)
        self.assertEqual(out.read_bytes(), record["body"])
        self.assertEqual(
            record["body"].decode("utf-8").count("\n"),
            3,
        )
        self.assertIn("pushed audit bundle: ", stderr)
        self.assert_no_secret_leak(stdout, stderr)

    def test_push_without_out_keeps_stdout_bundle_and_stderr_summary(self):
        server = self.receiver()
        code, stdout, stderr = self.run_cli(
            [
                "--db",
                str(self.db),
                "--format",
                "json",
                "--push-url",
                server.url,
                "--push-secret",
                SECRET,
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(server.records), 1)
        self.assertEqual(stdout.encode("utf-8"), server.records[0]["body"])
        self.assertIn("pushed audit bundle: ", stderr)
        self.assertRegex(stderr, r"tasks=2 status=200")
        # The bundle itself is intentionally on stdout when --out is absent.
        self.assert_no_secret_or_url(stdout, stderr)
        # Existing non-push stdout behavior is unchanged (no summary stderr).
        code, plain_stdout, plain_stderr = self.run_cli(
            ["--db", str(self.db), "--format", "json"]
        )
        self.assertEqual(code, 0)
        self.assertEqual(plain_stderr, "")
        self.assertEqual(plain_stdout, stdout)

    def test_push_applies_task_and_time_filters(self):
        server = self.receiver()
        code, stdout, stderr = self.run_cli(
            [
                "--db",
                str(self.db),
                "--task",
                "task-1",
                "--out",
                str(self.tmp / "one.json"),
                "--push-url",
                server.url,
                "--push-secret",
                SECRET,
            ]
        )
        self.assertEqual(code, 0, stderr)
        record = server.records[0]
        loaded = load_export_file(self.tmp / "one.json")
        self.assertEqual(
            [task["taskId"] for task in loaded["tasks"]],
            ["task-1"],
        )
        self.assertEqual(
            self.header(record, "X-AgentConsistency-Task-Count"),
            "1",
        )
        self.assertEqual(
            self.header(record, "X-AgentConsistency-Bundle-Digest"),
            loaded["bundleDigest"],
        )
        self.assertEqual(
            loaded["manifest"]["filters"]["taskIds"],
            ["task-1"],
        )
        # --since/--until incremental window is encoded and pushed.
        server2 = self.receiver()
        code, _, stderr = self.run_cli(
            [
                "--db",
                str(self.db),
                "--since",
                "2026-02-01T00:00:00Z",
                "--until",
                "2026-03-01T00:00:00Z",
                "--push-url",
                server2.url,
                "--push-secret",
                SECRET,
            ]
        )
        self.assertEqual(code, 0, stderr)
        body = json.loads(server2.records[0]["body"])
        self.assertEqual(
            body["manifest"]["filters"]["since"],
            "2026-02-01T00:00:00Z",
        )
        self.assertEqual(
            body["manifest"]["filters"]["until"],
            "2026-03-01T00:00:00Z",
        )

    def test_push_failure_statuses_preserve_file_and_bound_errors(self):
        for status, marker in ((500, "HTTP status 500"), (401, "HTTP status 401")):
            with self.subTest(status=status):
                server = self.receiver(
                    lambda record, status=status: (status, {}, b"BODY_MARKER_" + str(status).encode())
                )
                out = self.tmp / f"failed-{status}.json"
                code, stdout, stderr = self.run_cli(
                    [
                        "--db",
                        str(self.db),
                        "--out",
                        str(out),
                        "--push-url",
                        server.url,
                        "--push-secret",
                        SECRET,
                    ]
                )
                self.assertEqual(code, 3)
                self.assertEqual(stdout, "")
                self.assertIn("audit push failed: " + marker, stderr)
                self.assertNotIn("pushed audit bundle", stderr)
                self.assert_no_secret_leak(stderr)
                self.assertNotIn("BODY_MARKER", stderr)
                self.assertEqual(len(server.records), 1)
                # File is written before/independent of push.
                loaded = load_export_file(out)
                self.assertEqual(
                    out.read_bytes(),
                    encode_bundle(export_audit_bundle(self.db), fmt="json").encode(
                        "utf-8"
                    ),
                )
                self.assertTrue(verify_bundle_digest(loaded))

    def test_no_redirects_followed(self):
        def responder(record: dict[str, Any]):
            if record["path"] == "/hook":
                return (
                    302,
                    {"Location": f"http://127.0.0.1:{server.server.server_address[1]}/redirected"},
                    b"redirect",
                )
            return (200, {}, b"should-not-be-called")

        server = self.receiver(responder)
        code, stdout, stderr = self.run_cli(
            [
                "--db",
                str(self.db),
                "--out",
                str(self.tmp / "redirect.json"),
                "--push-url",
                server.url,
                "--push-secret",
                SECRET,
            ]
        )
        self.assertEqual(code, 3)
        self.assertIn("audit push failed: HTTP status 302", stderr)
        self.assertIn("redirects are not followed", stderr)
        self.assertEqual(len(server.records), 1)
        self.assertEqual(server.records[0]["path"], "/hook")
        self.assert_no_secret_leak(stdout, stderr)

    def test_timeout_is_bounded_failure_and_file_preserved(self):
        server = self.receiver(
            lambda record: (200, {}, b"late", 3.0)
        )
        out = self.tmp / "timeout.json"
        started = time.monotonic()
        code, stdout, stderr = self.run_cli(
            [
                "--db",
                str(self.db),
                "--out",
                str(out),
                "--push-url",
                server.url,
                "--push-secret",
                SECRET,
                "--push-timeout",
                "1",
            ]
        )
        elapsed = time.monotonic() - started
        self.assertEqual(code, 3)
        self.assertIn("audit push failed: request timed out after 1s", stderr)
        self.assertLess(elapsed, 2.5)
        self.assertTrue(out.exists())
        load_export_file(out)
        self.assert_no_secret_leak(stdout, stderr)

    def test_connection_refused_is_bounded_failure(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        out = self.tmp / "refused.json"
        code, stdout, stderr = self.run_cli(
            [
                "--db",
                str(self.db),
                "--out",
                str(out),
                "--push-url",
                f"http://127.0.0.1:{port}/hook?token={URL_TOKEN}",
                "--push-secret",
                SECRET,
            ]
        )
        self.assertEqual(code, 3)
        self.assertIn("audit push failed: network error", stderr)
        self.assertTrue(out.exists())
        load_export_file(out)
        self.assert_no_secret_leak(stdout, stderr)

    def test_large_response_body_is_bounded_and_not_echoed(self):
        big = b"RESPONSE_BODY_MARKER_" + b"x" * 60000
        server = self.receiver(lambda record: (200, {}, big))
        code, stdout, stderr = self.run_cli(
            [
                "--db",
                str(self.db),
                "--out",
                str(self.tmp / "big.json"),
                "--push-url",
                server.url,
                "--push-secret",
                SECRET,
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("status=200", stderr)
        self.assertNotIn("RESPONSE_BODY_MARKER", stderr)
        self.assert_no_secret_leak(stdout, stderr)

    def test_env_fallback_cli_override_and_ignored_secret_without_url(self):
        env_server = self.receiver()
        cli_server = self.receiver()
        # Env fallback.
        code, _, stderr = self.run_cli(
            [
                "--db",
                str(self.db),
                "--out",
                str(self.tmp / "env.json"),
            ],
            env={
                "AC_AUDIT_PUSH_URL": env_server.url,
                "AC_AUDIT_PUSH_SECRET": SECRET,
            },
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(env_server.records), 1)
        self.verify_signature(env_server.records[0])
        # CLI overrides env URL and secret.
        code, _, stderr = self.run_cli(
            [
                "--db",
                str(self.db),
                "--out",
                str(self.tmp / "cli.json"),
                "--push-url",
                cli_server.url,
                "--push-secret",
                "CLI_OVERRIDE_SECRET",
            ],
            env={
                "AC_AUDIT_PUSH_URL": env_server.url,
                "AC_AUDIT_PUSH_SECRET": "ENV_SECRET_SHOULD_NOT_BE_USED",
            },
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(env_server.records), 1)
        self.assertEqual(len(cli_server.records), 1)
        self.verify_signature(cli_server.records[0], "CLI_OVERRIDE_SECRET")
        # Explicit empty CLI URL disables even when env URL is set.
        code, stdout, stderr = self.run_cli(
            ["--db", str(self.db), "--push-url", ""],
            env={
                "AC_AUDIT_PUSH_URL": env_server.url,
                "AC_AUDIT_PUSH_SECRET": SECRET,
            },
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(env_server.records), 1)
        self.assertTrue(stdout.startswith("{"))
        # Secret/timeout without URL are ignored (env preset or CLI).
        code, stdout, stderr = self.run_cli(
            [
                "--db",
                str(self.db),
                "--push-secret",
                SECRET,
                "--push-timeout",
                "0",
            ],
            env={"AC_AUDIT_PUSH_SECRET": SECRET},
        )
        self.assertEqual(code, 0, stderr)
        self.assertTrue(stdout.startswith("{"))
        self.assertEqual(stderr, "")
        # Env URL + CLI secret works; env URL + missing secret errors.
        code, _, stderr = self.run_cli(
            ["--db", str(self.db), "--push-secret", SECRET],
            env={"AC_AUDIT_PUSH_URL": cli_server.url},
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(cli_server.records), 2)
        code, _, stderr = self.run_cli(
            ["--db", str(self.db)],
            env={"AC_AUDIT_PUSH_URL": cli_server.url},
        )
        self.assertEqual(code, 2)
        self.assertIn("push secret is required", stderr)
        self.assert_no_secret_leak(stderr)

    def test_url_and_timeout_config_validation(self):
        server = self.receiver()
        bad_urls = [
            "ftp://127.0.0.1:1/hook",
            "file:///tmp/audit",
            "http://user:pass@127.0.0.1:1/hook",
            "http://user@127.0.0.1:1/hook",
            "http://",
            "not-a-url",
            "http://127.0.0.1:1/bad path",
            "http://127.0.0.1:1/\x00",
        ]
        for index, url in enumerate(bad_urls):
            with self.subTest(url=url):
                code, stdout, stderr = self.run_cli(
                    [
                        "--db",
                        str(self.db),
                        "--push-url",
                        url,
                        "--push-secret",
                        SECRET,
                    ]
                )
                self.assertEqual(code, 2)
                self.assertEqual(stdout, "")
                self.assertIn("audit export failed: ", stderr)
                self.assertNotIn(url, stderr)
                self.assertNotIn("127.0.0.1:1", stderr)
                self.assert_no_secret_leak(stderr)
                self.assertEqual(server.records, [])
        # URL without secret -> operator error, no request, no echo.
        code, stdout, stderr = self.run_cli(
            ["--db", str(self.db), "--push-url", server.url]
        )
        self.assertEqual(code, 2)
        self.assertIn("push secret is required", stderr)
        self.assertNotIn(server.url, stderr)
        self.assert_no_secret_leak(stderr)
        self.assertEqual(server.records, [])
        # Invalid timeout values/bounds.
        for bad in ("0", "0.5", "120.1", "121", "abc", "nan", "inf", "-1"):
            with self.subTest(timeout=bad):
                code, _, stderr = self.run_cli(
                    [
                        "--db",
                        str(self.db),
                        "--push-url",
                        server.url,
                        "--push-secret",
                        SECRET,
                        "--push-timeout",
                        bad,
                    ]
                )
                self.assertEqual(code, 2)
                self.assertIn("push timeout must be between 1 and 120", stderr)
                self.assertNotIn(server.url, stderr)
                self.assert_no_secret_leak(stderr)
        self.assertEqual(server.records, [])
        # Boundary values are accepted (1 and 120) and default is 10.
        for timeout in ("1", "120"):
            with self.subTest(timeout=timeout):
                code, _, stderr = self.run_cli(
                    [
                        "--db",
                        str(self.db),
                        "--push-url",
                        server.url,
                        "--push-secret",
                        SECRET,
                        "--push-timeout",
                        timeout,
                    ]
                )
                self.assertEqual(code, 0, stderr)
        settings = resolve_push_settings(
            url="https://siem.example/audit?token=x",
            secret=SECRET,
            timeout=None,
        )
        self.assertEqual(settings.timeout, 10.0)
        self.assertEqual(
            resolve_push_settings(url="", secret=SECRET),
            None,
        )
        self.assertEqual(
            resolve_push_settings(
                url="  ",
                secret=SECRET,
                timeout="bad",
            ),
            None,
        )
        self.assertEqual(
            validate_push_url("https://siem.example/audit?token=x"),
            "https://siem.example/audit?token=x",
        )
        with self.assertRaises(audit_export.AuditToolError) as caught:
            validate_push_url("http://u:p@siem.example/audit")
        self.assertNotIn("u:p", str(caught.exception))
        self.assertNotIn("siem.example", str(caught.exception))

    def test_at_least_once_two_invocations_same_digest_no_state(self):
        server = self.receiver()
        before_db = _db_snapshot(self.db)
        before_files = set(p.name for p in self.tmp.iterdir())
        argv = [
            "--db",
            str(self.db),
            "--out",
            str(self.tmp / "same.json"),
            "--push-url",
            server.url,
            "--push-secret",
            SECRET,
        ]
        for _ in range(2):
            code, _, stderr = self.run_cli(argv)
            self.assertEqual(code, 0, stderr)
        self.assertEqual(len(server.records), 2)
        first, second = server.records
        self.assertEqual(first["body"], second["body"])
        digest = self.header(first, "X-AgentConsistency-Bundle-Digest")
        self.assertEqual(
            digest,
            self.header(second, "X-AgentConsistency-Bundle-Digest"),
        )
        self.assertEqual(
            self.header(first, "X-AgentConsistency-Signature"),
            self.header(second, "X-AgentConsistency-Signature"),
        )
        self.assertEqual(_db_snapshot(self.db), before_db)
        after_files = set(p.name for p in self.tmp.iterdir())
        self.assertEqual(after_files - before_files, {"same.json"})

    def test_subprocess_cli_push_success(self):
        server = self.receiver()
        out = self.tmp / "subprocess.jsonl"
        env = _clean_env(
            AC_AUDIT_PUSH_URL=server.url,
            AC_AUDIT_PUSH_SECRET=SECRET,
        )
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "services.coordinator.audit_export",
                "--db",
                str(self.db),
                "--format",
                "jsonl",
                "--out",
                str(out),
            ],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("pushed audit bundle: ", result.stderr)
        self.assertEqual(len(server.records), 1)
        self.assertEqual(
            self.header(server.records[0], "Content-Type"),
            "application/x-ndjson",
        )
        self.verify_signature(server.records[0])
        self.assertEqual(
            self.header(server.records[0], "X-AgentConsistency-Bundle-Digest"),
            load_export_file(out)["bundleDigest"],
        )
        self.assert_no_secret_leak(result.stdout, result.stderr)

    def test_push_headers_helper_contract(self):
        payload = b'{"x":1}\n'
        headers = build_push_headers(
            payload,
            bundle_digest="sha256:" + "a" * 64,
            task_count=3,
            fmt="json",
            secret=SECRET,
        )
        self.assertEqual(
            set(headers),
            {
                "Content-Type",
                "User-Agent",
                "X-AgentConsistency-Event",
                "X-AgentConsistency-Bundle-Digest",
                "X-AgentConsistency-Task-Count",
                "X-AgentConsistency-Signature",
            },
        )
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(headers["User-Agent"], PUSH_USER_AGENT)
        self.assertEqual(headers["X-AgentConsistency-Event"], "audit-export")
        self.assertEqual(
            headers["X-AgentConsistency-Bundle-Digest"],
            "sha256:" + "a" * 64,
        )
        self.assertEqual(headers["X-AgentConsistency-Task-Count"], "3")
        self.assertEqual(
            headers["X-AgentConsistency-Signature"],
            "sha256="
            + hmac.new(
                SECRET.encode("utf-8"),
                payload,
                hashlib.sha256,
            ).hexdigest(),
        )
        self.assertEqual(
            build_push_headers(
                payload,
                bundle_digest="d",
                task_count=0,
                fmt="jsonl",
                secret=SECRET,
            )["Content-Type"],
            "application/x-ndjson",
        )
        with self.assertRaises(audit_export.AuditToolError):
            build_push_headers(
                payload,
                bundle_digest="d",
                task_count=0,
                fmt="xml",
                secret=SECRET,
            )
        settings = AuditPushSettings(
            url="http://127.0.0.1:1/hook",
            secret=SECRET,
        )
        self.assertNotIn(SECRET, repr(settings))

    # ------------------------------------------------------------------
    # Stage 21A: optional state / auto-window / retry / DLQ / replay / summary

    def _tooling_base(self, server: Receiver, *extra: str) -> list[str]:
        return [
            "--db",
            str(self.db),
            "--push-url",
            server.url,
            "--push-secret",
            SECRET,
            *extra,
        ]

    def _read_json(self, path: Path) -> dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8"))

    def test_state_success_auto_window_private_and_summary(self):
        server = self.receiver()
        state_path = self.tmp / "push-state.json"
        summary_path = self.tmp / "summary.json"
        out = self.tmp / "window.json"
        before_db = _db_snapshot(self.db)
        code, stdout, stderr = self.run_cli(
            self._tooling_base(
                server,
                "--out",
                str(out),
                "--since",
                "2026-02-01T00:00:00Z",
                "--until",
                "2026-03-01T00:00:00Z",
                "--state-file",
                str(state_path),
                "--summary-json",
                str(summary_path),
            )
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stdout, "")
        self.assertEqual(len(server.records), 1)
        self.assertEqual(_db_snapshot(self.db), before_db)
        self.assertTrue(state_path.is_file())
        self.assertEqual(state_path.stat().st_mode & 0o777, 0o600)
        self.assertFalse(Path(str(state_path) + ".lock").exists())
        state = self._read_json(state_path)
        target_hash = audit_export.push_target_hash(server.url)
        entry = state["targets"][target_hash]
        self.assertEqual(entry["targetHash"], target_hash)
        self.assertEqual(entry["lastSuccessUntil"], "2026-03-01T00:00:00Z")
        self.assertEqual(entry["attempts"], 1)
        self.assertEqual(
            entry["bundleDigest"],
            self.header(server.records[0], "X-AgentConsistency-Bundle-Digest"),
        )
        self.assertIn("generatedAt", entry)
        self.assertIn("updatedAt", entry)
        state_text = state_path.read_text(encoding="utf-8")
        for marker in (URL_TOKEN, SECRET, server.url, "127.0.0.1"):
            self.assertNotIn(marker, state_text)
        summary = self._read_json(summary_path)
        self.assertEqual(summary_path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(summary["outcome"], "delivered")
        self.assertEqual(summary["attempts"], 1)
        self.assertEqual(summary["status"], 200)
        self.assertEqual(summary["dlq"], None)
        self.assertEqual(summary["statePath"], str(state_path))
        self.assertIsNone(summary["nextAttemptAt"])
        summary_text = summary_path.read_text(encoding="utf-8")
        for marker in (SECRET, URL_TOKEN, server.url, "task-1", "actor:U7"):
            self.assertNotIn(marker, summary_text)
        self.assert_no_secret_leak(stderr)

        # Second run (same target URL/key): auto-window =
        # lastSuccessUntil - overlap .. now.
        out2 = self.tmp / "window2.json"
        summary2 = self.tmp / "summary2.json"
        started = time.time()
        code, stdout, stderr = self.run_cli(
            self._tooling_base(
                server,
                "--out",
                str(out2),
                "--state-file",
                str(state_path),
                "--auto-window",
                "--overlap-seconds",
                "60",
                "--summary-json",
                str(summary2),
            )
        )
        self.assertEqual(code, 0, stderr)
        second = load_export_file(out2)
        self.assertEqual(
            second["manifest"]["filters"]["since"],
            "2026-02-28T23:59:00Z",
        )
        until_value = second["manifest"]["filters"]["until"]
        self.assertIsInstance(until_value, str)
        self.assertGreaterEqual(
            audit_export.normalize_datetime(
                until_value, name="until"
            ).timestamp(),
            started - 2,
        )
        updated = self._read_json(state_path)["targets"][
            audit_export.push_target_hash(server.url)
        ]
        self.assertEqual(updated["lastSuccessUntil"], until_value)
        self.assertEqual(updated["attempts"], 1)
        self.assert_no_secret_leak(stderr)
        final_state = self._read_json(state_path)
        self.assertIn(target_hash, final_state["targets"])
        self.assertEqual(len(final_state["targets"]), 1)

    def test_retry_500_then_success_same_payload_and_state_attempts(self):
        calls = {"n": 0}

        def responder(record):
            calls["n"] += 1
            return (500, {}, b"retry-me") if calls["n"] < 3 else (200, {}, b"ok")

        server = self.receiver(responder)
        state_path = self.tmp / "retry-state.json"
        summary_path = self.tmp / "retry-summary.json"
        with mock.patch.object(audit_export, "_sleep") as sleeper:
            code, stdout, stderr = self.run_cli(
                self._tooling_base(
                    server,
                    "--out",
                    str(self.tmp / "retry-out.json"),
                    "--since",
                    "2026-02-01T00:00:00Z",
                    "--until",
                    "2026-03-01T00:00:00Z",
                    "--state-file",
                    str(state_path),
                    "--summary-json",
                    str(summary_path),
                    "--max-attempts",
                    "3",
                    "--retry-base-ms",
                    "10",
                    "--retry-max-ms",
                    "50",
                )
            )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(server.records), 3)
        self.assertEqual(sleeper.call_count, 2)
        for call in sleeper.call_args_list:
            self.assertGreater(call.args[0], 0)
            self.assertLessEqual(call.args[0], 0.05)
        bodies = [record["body"] for record in server.records]
        signatures = [
            self.header(record, "X-AgentConsistency-Signature")
            for record in server.records
        ]
        self.assertEqual(bodies[0], bodies[1])
        self.assertEqual(bodies[0], bodies[2])
        self.assertEqual(signatures[0], signatures[1])
        self.assertEqual(signatures[0], signatures[2])
        entry = self._read_json(state_path)["targets"][
            audit_export.push_target_hash(server.url)
        ]
        self.assertEqual(entry["attempts"], 3)
        summary = self._read_json(summary_path)
        self.assertEqual(summary["attempts"], 3)
        self.assertEqual(summary["status"], 200)
        self.assertEqual(
            [item["outcome"] for item in summary["attemptDetails"]],
            ["retryable_failure", "retryable_failure", "delivered"],
        )
        self.assert_no_secret_leak(stderr)

    def test_500_exhausts_dlq_state_preserved_replay_success_and_failures(self):
        behavior = {"fail": True}

        def responder(record):
            if behavior["fail"]:
                return (500, {}, b"down")
            return (200, {}, b"ok")

        server = self.receiver(responder)
        state_path = self.tmp / "dlq-state.json"
        dlq_path = self.tmp / "failed-dlq.json"
        summary_path = self.tmp / "dlq-summary.json"
        out = self.tmp / "dlq-out.json"
        with mock.patch.object(audit_export, "_sleep"):
            code, stdout, stderr = self.run_cli(
                self._tooling_base(
                    server,
                    "--out",
                    str(out),
                    "--since",
                    "2026-02-01T00:00:00Z",
                    "--until",
                    "2026-03-01T00:00:00Z",
                    "--state-file",
                    str(state_path),
                    "--dlq",
                    str(dlq_path),
                    "--summary-json",
                    str(summary_path),
                    "--max-attempts",
                    "3",
                    "--retry-base-ms",
                    "1",
                    "--retry-max-ms",
                    "5",
                )
            )
        self.assertEqual(code, 3)
        self.assertEqual(len(server.records), 3)
        self.assertIn("audit push failed: HTTP status 500", stderr)
        # Failed checkpoint: no state file was advanced/created.
        self.assertFalse(state_path.exists())
        self.assertTrue(out.exists())
        self.assertTrue(dlq_path.is_file())
        self.assertEqual(dlq_path.stat().st_mode & 0o777, 0o600)
        dlq = self._read_json(dlq_path)
        self.assertEqual(dlq["schema"], audit_export.PUSH_DLQ_SCHEMA)
        self.assertEqual(dlq["attempts"], 3)
        self.assertEqual(dlq["status"], 500)
        self.assertEqual(dlq["payloadText"].encode("utf-8"), server.records[0]["body"])
        self.assertEqual(
            dlq["payloadSha256"],
            "sha256:" + hashlib.sha256(server.records[0]["body"]).hexdigest(),
        )
        self.assertEqual(dlq["targetHash"], audit_export.push_target_hash(server.url))
        self.assertEqual(
            dlq["bundleDigest"],
            self.header(server.records[0], "X-AgentConsistency-Bundle-Digest"),
        )
        self.assertNotIn(URL_TOKEN, dlq_path.read_text(encoding="utf-8"))
        self.assertNotIn(SECRET, dlq_path.read_text(encoding="utf-8"))
        summary = self._read_json(summary_path)
        self.assertEqual(summary["outcome"], "failed")
        self.assertEqual(summary["attempts"], 3)
        self.assertEqual(summary["status"], 500)
        self.assertEqual(summary["dlq"], str(dlq_path))
        self.assertEqual(summary["statePath"], str(state_path))
        self.assertIsNone(summary["nextAttemptAt"])
        summary_text = summary_path.read_text(encoding="utf-8")
        for marker in (SECRET, URL_TOKEN, server.url, "task-1", "actor:U7"):
            self.assertNotIn(marker, summary_text)
        self.assert_no_secret_leak(stderr)

        # Replay while receiver still fails: exit 3, DLQ not marked delivered.
        before = len(server.records)
        replay_summary = self.tmp / "replay-fail.json"
        code, _, stderr = self.run_cli(
            self._tooling_base(
                server,
                "--replay-dlq",
                str(dlq_path),
                "--summary-json",
                str(replay_summary),
            )
        )
        self.assertEqual(code, 3)
        self.assertEqual(len(server.records), before + 1)
        self.assertEqual(server.records[-1]["body"], server.records[0]["body"])
        self.assertNotIn("deliveredAt", self._read_json(dlq_path))
        self.assertEqual(self._read_json(replay_summary)["outcome"], "replay_failed")

        # Replay to a different target is refused (no request sent).
        other = self.receiver()
        code, _, stderr = self.run_cli(
            [
                "--db",
                str(self.db),
                "--push-url",
                other.url,
                "--push-secret",
                SECRET,
                "--replay-dlq",
                str(dlq_path),
            ]
        )
        self.assertEqual(code, 3)
        self.assertIn("DLQ target does not match", stderr)
        self.assertEqual(other.records, [])

        # Success replay: same payload bytes, exit 0, DLQ marked delivered.
        behavior["fail"] = False
        replay_ok_summary = self.tmp / "replay-ok.json"
        code, _, stderr = self.run_cli(
            [
                "--push-url",
                server.url,
                "--push-secret",
                SECRET,
                "--replay-dlq",
                str(dlq_path),
                "--summary-json",
                str(replay_ok_summary),
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(server.records), before + 2)
        self.assertEqual(server.records[-1]["body"], server.records[0]["body"])
        marked = self._read_json(dlq_path)
        self.assertEqual(marked["deliveredStatus"], 200)
        self.assertIn("deliveredAt", marked)
        self.assertEqual(marked["payloadText"].encode("utf-8"), server.records[-1]["body"])
        replayed = self._read_json(replay_ok_summary)
        self.assertEqual(replayed["outcome"], "replayed")
        self.assertEqual(replayed["attempts"], 1)
        self.assertEqual(replayed["status"], 200)
        self.assertIn("replayed audit DLQ:", stderr)
        self.assert_no_secret_leak(stderr)

    def test_429_retry_after_capped_and_nonretryable_statuses(self):
        calls = {"n": 0}

        def responder(record):
            calls["n"] += 1
            return (
                (429, {"Retry-After": "2"}, b"slow-down")
                if calls["n"] == 1
                else (200, {}, b"ok")
            )

        server = self.receiver(responder)
        with mock.patch.object(audit_export, "_sleep") as sleeper:
            code, _, stderr = self.run_cli(
                self._tooling_base(
                    server,
                    "--out",
                    str(self.tmp / "rate.json"),
                    "--max-attempts",
                    "2",
                    "--retry-base-ms",
                    "10",
                    "--retry-max-ms",
                    "50",
                )
            )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(server.records), 2)
        sleeper.assert_called_once()
        self.assertAlmostEqual(sleeper.call_args.args[0], 0.05, places=6)
        self.assertEqual(
            server.records[0]["body"], server.records[1]["body"]
        )

        for status in (400, 401, 403, 302):
            with self.subTest(status=status):
                server = self.receiver(
                    lambda record, status=status: (status, {}, b"no-retry")
                )
                summary_path = self.tmp / f"no-retry-{status}.json"
                with mock.patch.object(audit_export, "_sleep") as sleeper:
                    code, _, stderr = self.run_cli(
                        self._tooling_base(
                            server,
                            "--out",
                            str(self.tmp / f"no-retry-{status}.json.out"),
                            "--max-attempts",
                            "3",
                            "--retry-base-ms",
                            "1",
                            "--retry-max-ms",
                            "5",
                            "--summary-json",
                            str(summary_path),
                        )
                    )
                self.assertEqual(code, 3)
                self.assertEqual(len(server.records), 1)
                self.assertEqual(sleeper.call_count, 0)
                self.assertEqual(self._read_json(summary_path)["attempts"], 1)

    def test_timeout_network_retry_bounded(self):
        # Connection refused is a retryable network error; attempts are bounded.
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        summary_path = self.tmp / "network-retry.json"
        with mock.patch.object(audit_export, "_sleep"):
            code, _, stderr = self.run_cli(
                [
                    "--db",
                    str(self.db),
                    "--push-url",
                    f"http://127.0.0.1:{port}/hook?token={URL_TOKEN}",
                    "--push-secret",
                    SECRET,
                    "--max-attempts",
                    "2",
                    "--retry-base-ms",
                    "1",
                    "--retry-max-ms",
                    "2",
                    "--summary-json",
                    str(summary_path),
                ]
            )
        self.assertEqual(code, 3)
        self.assertIn("audit push failed: network error", stderr)
        summary = self._read_json(summary_path)
        self.assertEqual(summary["attempts"], 2)
        self.assertEqual(
            [item["outcome"] for item in summary["attemptDetails"]],
            ["retryable_failure", "failed"],
        )
        self.assert_no_secret_leak(stderr)

        server = self.receiver(lambda record: (200, {}, b"late", 1.2))
        summary_path = self.tmp / "timeout-retry.json"
        started = time.monotonic()
        with mock.patch.object(audit_export, "_sleep"):
            code, _, stderr = self.run_cli(
                self._tooling_base(
                    server,
                    "--out",
                    str(self.tmp / "timeout-retry-out.json"),
                    "--push-timeout",
                    "1",
                    "--max-attempts",
                    "2",
                    "--retry-base-ms",
                    "1",
                    "--retry-max-ms",
                    "2",
                    "--summary-json",
                    str(summary_path),
                )
            )
        elapsed = time.monotonic() - started
        self.assertEqual(code, 3)
        self.assertEqual(len(server.records), 2)
        self.assertLess(elapsed, 4.5)
        self.assertIn("request timed out after 1s", stderr)
        self.assertEqual(self._read_json(summary_path)["attempts"], 2)
        self.assert_no_secret_leak(stderr)

    def test_corrupt_state_and_lock_fail_closed_without_send(self):
        server = self.receiver()
        state_path = self.tmp / "corrupt-state.json"
        state_path.write_text("{not-json", encoding="utf-8")
        before = state_path.read_bytes()
        out = self.tmp / "should-not-exist.json"
        code, _, stderr = self.run_cli(
            self._tooling_base(
                server,
                "--out",
                str(out),
                "--state-file",
                str(state_path),
                "--auto-window",
            )
        )
        self.assertEqual(code, 3)
        self.assertIn("push state file", stderr)
        self.assertNotIn("AUDIT_PUSH", stderr)
        self.assertEqual(server.records, [])
        self.assertFalse(out.exists())
        self.assertEqual(state_path.read_bytes(), before)
        self.assert_no_secret_leak(stderr)

        # Lock held -> refuse before export/send; existing lock preserved.
        valid_state = self.tmp / "locked-state.json"
        lock_path = Path(str(valid_state) + ".lock")
        lock_path.write_text("pid=other\n", encoding="utf-8")
        code, _, stderr = self.run_cli(
            self._tooling_base(
                server,
                "--out",
                str(out),
                "--state-file",
                str(valid_state),
                "--auto-window",
            )
        )
        self.assertEqual(code, 3)
        self.assertIn("lock is held", stderr)
        self.assertEqual(server.records, [])
        self.assertFalse(out.exists())
        self.assertFalse(valid_state.exists())
        self.assertTrue(lock_path.exists())
        self.assert_no_secret_leak(stderr)

    def test_auto_window_usage_and_state_validation(self):
        server = self.receiver()
        # auto-window requires state; overlap requires auto-window.
        code, _, stderr = self.run_cli(
            self._tooling_base(
                server, "--auto-window", "--out", str(self.tmp / "a.json")
            )
        )
        self.assertEqual(code, 2)
        self.assertIn("--auto-window requires --state-file", stderr)
        code, _, stderr = self.run_cli(
            self._tooling_base(
                server,
                "--state-file",
                str(self.tmp / "s.json"),
                "--overlap-seconds",
                "60",
                "--out",
                str(self.tmp / "b.json"),
            )
        )
        self.assertEqual(code, 2)
        self.assertIn("--overlap-seconds requires --auto-window", stderr)
        # New tooling without a push URL is a usage error, no export file.
        out = self.tmp / "no-push.json"
        code, _, stderr = self.run_cli(
            ["--db", str(self.db), "--out", str(out), "--state-file", str(self.tmp / "x.json")]
        )
        self.assertEqual(code, 2)
        self.assertIn("require a push URL", stderr)
        self.assertFalse(out.exists())
        # Malformed state schema is corrupt, even with valid JSON.
        bad_state = self.tmp / "bad-schema-state.json"
        bad_state.write_text('{"schema":"wrong","targets":{}}', encoding="utf-8")
        code, _, stderr = self.run_cli(
            self._tooling_base(
                server,
                "--out",
                str(out),
                "--state-file",
                str(bad_state),
            )
        )
        self.assertEqual(code, 3)
        self.assertIn("push state file is corrupt", stderr)
        self.assertEqual(server.records, [])
        self.assertFalse(out.exists())

    def test_failure_preserves_existing_state_and_retry_bounds(self):
        good = self.receiver()
        state_path = self.tmp / "preserve-state.json"
        code, _, stderr = self.run_cli(
            self._tooling_base(
                good,
                "--out",
                str(self.tmp / "preserve-out.json"),
                "--since",
                "2026-02-01T00:00:00Z",
                "--until",
                "2026-03-01T00:00:00Z",
                "--state-file",
                str(state_path),
            )
        )
        self.assertEqual(code, 0, stderr)
        before = state_path.read_bytes()
        entry_before = self._read_json(state_path)["targets"][
            audit_export.push_target_hash(good.url)
        ]
        bad = self.receiver(lambda record: (500, {}, b"down"))
        with mock.patch.object(audit_export, "_sleep"):
            code, _, stderr = self.run_cli(
                self._tooling_base(
                    bad,
                    "--out",
                    str(self.tmp / "preserve-fail.json"),
                    "--since",
                    "2026-02-01T00:00:00Z",
                    "--until",
                    "2026-03-01T00:00:00Z",
                    "--state-file",
                    str(state_path),
                    "--auto-window",
                    "--overlap-seconds",
                    "60",
                    "--max-attempts",
                    "2",
                    "--retry-base-ms",
                    "1",
                    "--retry-max-ms",
                    "2",
                )
            )
        self.assertEqual(code, 3)
        self.assertEqual(len(bad.records), 2)
        # Existing target checkpoint must remain byte-identical on failure.
        self.assertEqual(state_path.read_bytes(), before)
        self.assertEqual(
            self._read_json(state_path)["targets"][
                audit_export.push_target_hash(good.url)
            ],
            entry_before,
        )
        self.assertNotIn(
            audit_export.push_target_hash(bad.url),
            self._read_json(state_path)["targets"],
        )
        # Usage validation: retry bounds / attempts.
        for extra, message in (
            (["--max-attempts", "0"], "max attempts must be between 1 and 10"),
            (["--max-attempts", "11"], "max attempts must be between 1 and 10"),
            (
                ["--max-attempts", "2", "--retry-base-ms", "20", "--retry-max-ms", "10"],
                "retry base ms must not exceed retry max ms",
            ),
            (
                ["--max-attempts", "2", "--retry-base-ms", "60001"],
                "retry base ms must be between 0 and 60000",
            ),
        ):
            with self.subTest(extra=extra):
                code, _, stderr = self.run_cli(
                    self._tooling_base(
                        good,
                        "--out",
                        str(self.tmp / "bad-args.json"),
                        *extra,
                    )
                )
                self.assertEqual(code, 2)
                self.assertIn(message, stderr)
                self.assert_no_secret_leak(stderr)


if __name__ == "__main__":
    unittest.main()
