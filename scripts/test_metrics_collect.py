"""Stage 22A tests: operator-side metrics snapshot collector M1.

Uses a real local HTTP server wrapping a real CoordinatorApp overview, plus
small stub servers for failure/shape/auth cases. All sidecar files live in a
per-test temp dir; the coordinator DB is a real SQLite file whose bytes are
checked unchanged after collection.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from unittest import mock

from scripts import metrics_collect
from scripts.metrics_collect import (
    build_metrics,
    metrics_digest,
    upsert_sample,
)
from services.coordinator.api import CoordinatorApp
from services.coordinator.service import SequenceIdGenerator, TaskService
from services.coordinator.store import SqliteStore
from services.coordinator.tests.helpers import (
    FakeClock,
    create_task,
)

TOKEN = "METRICS_COLLECT_TOKEN_MARKER_9d2a"
ROOT = Path(__file__).resolve().parents[1]


class _HTTPServer:
    def __init__(
        self,
        *,
        app: CoordinatorApp | None = None,
        responder: Callable[[str, dict[str, str]], tuple] | None = None,
        delay: float = 0.0,
    ) -> None:
        self.app = app
        self.responder = responder
        self.delay = delay
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        state = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                headers = {
                    key: value for key, value in self.headers.items()
                }
                with state._lock:
                    state.requests.append(
                        {"path": self.path, "headers": headers}
                    )
                if state.delay:
                    time.sleep(state.delay)
                if state.responder is not None:
                    result = state.responder(self.path, headers)
                    status = int(result[0])
                    body = result[1]
                    extra = result[2] if len(result) > 2 else {}
                elif state.app is not None:
                    status, body = state.app.handle(
                        "GET", self.path, headers, b""
                    )
                    extra = {}
                else:  # pragma: no cover
                    status, body, extra = 404, {}, {}
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for key, value in extra.items():
                    self.send_header(key, value)
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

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
        self.thread.join(timeout=3.0)


class MetricsCollectTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.tmp = Path(self._temp.name)
        self.db_path = self.tmp / "coordinator.sqlite3"
        self.store = SqliteStore(self.db_path)
        self.addCleanup(self.store.close)
        self.service = TaskService(
            self.store,
            clock=FakeClock(),
            ids=SequenceIdGenerator(),
        )
        self.app = CoordinatorApp(self.service)
        self.created = create_task(
            self.service,
            client_task_id="metrics-draft-1",
            idempotency_key="metrics-task-1",
        )
        self.server = _HTTPServer(app=self.app)
        self.addCleanup(self.server.close)

    def run_cli(
        self, argv: list[str], *, env: dict[str, str] | None = None
    ) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        clean = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("AC_PILOT_")
        }
        clean.update(env or {})
        with mock.patch.dict(os.environ, clean, clear=True):
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(
                stderr
            ):
                code = metrics_collect.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def _db_digest(self) -> str:
        return hashlib.sha256(self.db_path.read_bytes()).hexdigest()

    def _overview(self, project: str = "P9") -> dict[str, Any]:
        status, body = self.app.handle(
            "GET",
            f"/v1/projects/{project}/overview",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200, body)
        return body

    def _rows(self, sidecar: Path) -> list[sqlite3.Row]:
        conn = sqlite3.connect(str(sidecar))
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute(
                "SELECT * FROM metric_samples ORDER BY project, bucket_start"
            ).fetchall()
        finally:
            conn.close()

    def _append_sample(
        self,
        sidecar: Path,
        *,
        project: str,
        bucket: str,
        captured: str,
        generated: str,
        metrics: dict[str, Any],
    ) -> None:
        conn = metrics_collect._connect_write(sidecar)
        try:
            upsert_sample(
                conn,
                project=project,
                bucket_start=bucket,
                captured_at=captured,
                generated_at=generated,
                metrics=metrics,
                digest=metrics_digest(metrics),
            )
        finally:
            conn.close()

    def _base_args(self, out: Path, *extra: str) -> list[str]:
        return [
            "--coordinator",
            self.server.url,
            "--project",
            "P9",
            "--dev",
            "--actor",
            "actor:U7",
            "--out",
            str(out),
            *extra,
        ]

    def test_real_overview_http_once_idempotent_utc_0600_whitelist_db_unchanged(self):
        out = self.tmp / "metrics-sidecar.sqlite3"
        before_db = self._db_digest()
        when = datetime(2026, 12, 26, 12, 3, 7, tzinfo=timezone.utc)
        with mock.patch.object(
            metrics_collect, "_utc_now", return_value=when
        ):
            code, stdout, stderr = self.run_cli(
                self._base_args(out, "--json")
            )
        self.assertEqual(code, 0, stderr)
        summary = json.loads(stdout)
        self.assertEqual(summary["project"], "P9")
        self.assertEqual(summary["bucketStart"], "2026-12-26T12:00:00Z")
        self.assertEqual(summary["capturedAt"], "2026-12-26T12:03:07Z")
        self.assertEqual(summary["dryRun"], False)
        self.assertEqual(summary["written"], True)
        self.assertEqual(
            summary["digest"], metrics_digest(summary["metrics"])
        )
        self.assertEqual(self._db_digest(), before_db)
        self.assertEqual(
            [request["path"] for request in self.server.requests],
            ["/v1/projects/P9/overview"],
        )
        sent = self.server.requests[0]["headers"]
        self.assertEqual(sent.get("X-Actor"), "actor:U7")
        self.assertEqual(sent.get("X-Client-Kind"), "web")
        self.assertNotIn(
            "authorization", {key.lower() for key in sent}
        )
        self.assertEqual(out.stat().st_mode & 0o777, 0o600)
        rows = self._rows(out)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(
            set(row.keys()),
            {
                "project",
                "bucket_start",
                "captured_at",
                "generated_at",
                "metrics_json",
                "digest",
            },
        )
        self.assertEqual(row["project"], "P9")
        self.assertEqual(row["bucket_start"], "2026-12-26T12:00:00Z")
        self.assertEqual(row["generated_at"], summary["generatedAt"])
        metrics = json.loads(row["metrics_json"])
        self.assertEqual(metrics, summary["metrics"])
        self.assertEqual(row["digest"], summary["digest"])
        self.assertEqual(metrics["tasks"]["total"], 1)
        # Whitelist privacy: no raw goal/actor/queue/scenario/access detail.
        for forbidden in (
            '"goal"',
            '"actor"',
            '"approvalId"',
            '"taskId"',
            '"scenarioUsage"',
            '"access"',
            '"preview"',
            "actor:U7",
            "Fix",
        ):
            self.assertNotIn(forbidden, row["metrics_json"])
        # Same bucket re-collection overwrites exactly one row (idempotent).
        when2 = datetime(2026, 12, 26, 12, 4, 59, tzinfo=timezone.utc)
        with mock.patch.object(
            metrics_collect, "_utc_now", return_value=when2
        ):
            code, stdout, stderr = self.run_cli(
                self._base_args(out, "--json")
            )
        self.assertEqual(code, 0, stderr)
        rows = self._rows(out)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["captured_at"], "2026-12-26T12:04:59Z")
        self.assertEqual(rows[0]["digest"], summary["digest"])
        # Changed DB state in the same bucket still yields one (updated) row.
        create_task(
            self.service,
            client_task_id="metrics-draft-2",
            idempotency_key="metrics-task-2",
        )
        after_create_db = self._db_digest()
        when3 = datetime(2026, 12, 26, 12, 4, 59, tzinfo=timezone.utc)
        with mock.patch.object(
            metrics_collect, "_utc_now", return_value=when3
        ):
            code, stdout, stderr = self.run_cli(
                self._base_args(out, "--json")
            )
        self.assertEqual(code, 0, stderr)
        updated = json.loads(stdout)
        self.assertEqual(updated["metrics"]["tasks"]["total"], 2)
        self.assertNotEqual(updated["digest"], summary["digest"])
        rows = self._rows(out)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["digest"], updated["digest"])
        self.assertEqual(json.loads(rows[0]["metrics_json"])["tasks"]["total"], 2)
        self.assertEqual(self._db_digest(), after_create_db)

    def test_loop_max_cycles_multi_bucket_and_sleep(self):
        out = self.tmp / "loop.sqlite3"
        before_db = self._db_digest()
        times = [
            datetime(2026, 12, 26, 12, 4, 59, tzinfo=timezone.utc),
            datetime(2026, 12, 26, 12, 5, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 26, 12, 9, 0, tzinfo=timezone.utc),
        ]
        with mock.patch.object(
            metrics_collect, "_utc_now", side_effect=times
        ), mock.patch.object(metrics_collect.time, "sleep") as sleeper:
            code, stdout, stderr = self.run_cli(
                self._base_args(
                    out,
                    "--loop",
                    "--interval-seconds",
                    "0.01",
                    "--max-cycles",
                    "3",
                    "--json",
                )
            )
        self.assertEqual(code, 0, stderr)
        summaries = [json.loads(line) for line in stdout.splitlines()]
        self.assertEqual(
            [item["bucketStart"] for item in summaries],
            [
                "2026-12-26T12:00:00Z",
                "2026-12-26T12:05:00Z",
                "2026-12-26T12:05:00Z",
            ],
        )
        # Third cycle overwrote the second bucket: two rows, not three.
        rows = self._rows(out)
        self.assertEqual(
            [row["bucket_start"] for row in rows],
            ["2026-12-26T12:00:00Z", "2026-12-26T12:05:00Z"],
        )
        self.assertEqual(sleeper.call_count, 2)
        self.assertEqual(self._db_digest(), before_db)

    def test_dry_run_and_bad_shape_do_not_write(self):
        out = self.tmp / "dry-run.sqlite3"
        before_db = self._db_digest()
        when = datetime(2026, 12, 26, 12, 3, 7, tzinfo=timezone.utc)
        with mock.patch.object(
            metrics_collect, "_utc_now", return_value=when
        ):
            code, stdout, stderr = self.run_cli(
                self._base_args(out, "--dry-run", "--json")
            )
        self.assertEqual(code, 0, stderr)
        planned = json.loads(stdout)
        self.assertEqual(planned["dryRun"], True)
        self.assertEqual(planned["written"], False)
        self.assertEqual(planned["bucketStart"], "2026-12-26T12:00:00Z")
        self.assertEqual(planned["digest"], metrics_digest(planned["metrics"]))
        self.assertFalse(out.exists())
        self.assertEqual(self._db_digest(), before_db)

        bad_out = self.tmp / "bad-shape.sqlite3"
        stub = _HTTPServer(
            responder=lambda path, headers: (200, {"schemaVersion": "1"})
        )
        self.addCleanup(stub.close)
        args = [
            "--coordinator",
            stub.url,
            "--project",
            "P9",
            "--dev",
            "--actor",
            "actor:U7",
            "--out",
            str(bad_out),
            "--json",
        ]
        code, stdout, stderr = self.run_cli(args)
        self.assertEqual(code, 3)
        self.assertIn("schema mismatch", stdout)
        self.assertFalse(bad_out.exists())
        self.assertEqual(stub.requests and len(stub.requests), 1)

    def test_auth_headers_http_failures_and_no_token_leak(self):
        overview = self._overview()
        captured: list[dict[str, str]] = []

        def ok_responder(path, headers):
            captured.append(headers)
            return (200, overview, {})

        stub = _HTTPServer(responder=ok_responder)
        self.addCleanup(stub.close)
        trusted_out = self.tmp / "trusted.sqlite3"
        code, stdout, stderr = self.run_cli(
            [
                "--coordinator",
                stub.url,
                "--project",
                "P9",
                "--actor",
                "alice",
                "--projects",
                "P9",
                "--roles",
                "approver",
                "--token",
                TOKEN,
                "--out",
                str(trusted_out),
                "--json",
            ]
        )
        self.assertEqual(code, 0, stderr)
        lower = {key.lower(): value for key, value in captured[-1].items()}
        self.assertEqual(lower["x-authenticated-subject"], "alice")
        self.assertEqual(lower["x-authenticated-projects"], "P9")
        self.assertEqual(lower["x-authenticated-roles"], "approver")
        self.assertEqual(lower["authorization"], f"Bearer {TOKEN}")
        self.assertEqual(lower["x-client-kind"], "web")
        self.assertNotIn("x-actor", lower)
        self.assertTrue(trusted_out.exists())
        for text in (stdout, stderr):
            self.assertNotIn(TOKEN, text)
            self.assertNotIn("Authorization", text)
        # --dev mode sends X-Actor and no trusted headers.
        dev_out = self.tmp / "dev.sqlite3"
        code, _, stderr = self.run_cli(
            [
                "--coordinator",
                stub.url,
                "--project",
                "P9",
                "--dev",
                "--actor",
                "bob",
                "--out",
                str(dev_out),
                "--json",
            ]
        )
        self.assertEqual(code, 0, stderr)
        lower = {key.lower(): value for key, value in captured[-1].items()}
        self.assertEqual(lower["x-actor"], "bob")
        self.assertNotIn("x-authenticated-subject", lower)
        self.assertNotIn("authorization", lower)

        cases = [
            (
                "401",
                lambda path, headers: (
                    401,
                    {"code": "UNAUTHORIZED", "message": "no access"},
                    {},
                ),
                lambda r: "401" in r,
            ),
            (
                "302",
                lambda path, headers: (
                    302,
                    {"code": "REDIRECT"},
                    {"Location": "http://127.0.0.1/login"},
                ),
                lambda r: "302" in r and "redirect" in r.lower(),
            ),
            (
                "badshape",
                lambda path, headers: (200, {"schemaVersion": "1"}, {}),
                lambda r: "schema mismatch" in r,
            ),
        ]
        for name, responder, check in cases:
            with self.subTest(case=name):
                server = _HTTPServer(responder=responder)
                self.addCleanup(server.close)
                out = self.tmp / f"fail-{name}.sqlite3"
                code, stdout, stderr = self.run_cli(
                    [
                        "--coordinator",
                        server.url,
                        "--project",
                        "P9",
                        "--actor",
                        "alice",
                        "--projects",
                        "P9",
                        "--token",
                        TOKEN,
                        "--out",
                        str(out),
                        "--json",
                    ]
                )
                self.assertEqual(code, 3)
                rendered = stdout + stderr
                self.assertTrue(check(rendered), rendered)
                self.assertNotIn(TOKEN, rendered)
                self.assertFalse(out.exists())
                self.assertLessEqual(len(server.requests), 1)
        # Timeout is bounded and fails without a write.
        slow = _HTTPServer(
            responder=lambda path, headers: (200, overview, {}),
            delay=1.2,
        )
        self.addCleanup(slow.close)
        out = self.tmp / "timeout.sqlite3"
        started = time.monotonic()
        code, stdout, stderr = self.run_cli(
            [
                "--coordinator",
                slow.url,
                "--project",
                "P9",
                "--dev",
                "--actor",
                "actor:U7",
                "--timeout",
                "1",
                "--out",
                str(out),
                "--json",
            ]
        )
        elapsed = time.monotonic() - started
        self.assertEqual(code, 3)
        self.assertIn("timed out", stdout + stderr)
        self.assertLess(elapsed, 2.5)
        self.assertFalse(out.exists())

    def test_range_report_gaps_deltas_wait_trend_and_boundaries(self):
        out = self.tmp / "range.sqlite3"
        base = copy.deepcopy(self._overview())

        def with_values(total, wait_avg, wait_samples):
            data = copy.deepcopy(base)
            data["tasks"]["total"] = total
            data["approvals"]["waitSeconds"] = {
                "avg": wait_avg,
                "median": wait_avg,
                "sampleCount": wait_samples,
                "byKind": {
                    "CORRECTION": {
                        "avg": wait_avg,
                        "median": wait_avg,
                        "sampleCount": wait_samples,
                    }
                },
            }
            return build_metrics(data)

        self._append_sample(
            out,
            project="P9",
            bucket="2026-12-26T12:00:00Z",
            captured="2026-12-26T12:00:03Z",
            generated="2026-12-26T11:59:00Z",
            metrics=with_values(3, 10.0, 1),
        )
        self._append_sample(
            out,
            project="P9",
            bucket="2026-12-26T12:10:00Z",
            captured="2026-12-26T12:10:03Z",
            generated="2026-12-26T12:09:00Z",
            metrics=with_values(5, 20.0, 3),
        )
        self._append_sample(
            out,
            project="P9",
            bucket="2026-12-26T12:20:00Z",
            captured="2026-12-26T12:20:03Z",
            generated="2026-12-26T12:19:00Z",
            metrics=with_values(6, 25.0, 4),
        )
        # Other project rows must not leak into P9's report.
        self._append_sample(
            out,
            project="P8",
            bucket="2026-12-26T12:10:00Z",
            captured="2026-12-26T12:10:03Z",
            generated="2026-12-26T12:09:00Z",
            metrics=with_values(99, 99.0, 99),
        )
        code, stdout, stderr = self.run_cli(
            [
                "--project",
                "P9",
                "--out",
                str(out),
                "--since",
                "2026-12-26T12:00:00Z",
                "--until",
                "2026-12-26T12:30:00Z",
                "--bucket-seconds",
                "300",
                "--json",
            ]
        )
        self.assertEqual(code, 0, stderr)
        report = json.loads(stdout)
        self.assertEqual(report["schema"], "agentconsistency-metrics-range/v1")
        self.assertEqual(report["samples"], 3)
        self.assertEqual(report["expectedBucketCount"], 7)
        self.assertEqual(report["presentBucketCount"], 3)
        self.assertEqual(report["missingBucketCount"], 4)
        self.assertEqual(
            report["missingBuckets"],
            [
                "2026-12-26T12:05:00Z",
                "2026-12-26T12:15:00Z",
                "2026-12-26T12:25:00Z",
                "2026-12-26T12:30:00Z",
            ],
        )
        self.assertFalse(report["missingBucketsTruncated"])
        self.assertEqual(report["first"]["bucketStart"], "2026-12-26T12:00:00Z")
        self.assertEqual(report["last"]["bucketStart"], "2026-12-26T12:20:00Z")
        self.assertEqual(report["countsDelta"]["tasks.total"], {"first": 3, "last": 6, "delta": 3})
        self.assertEqual(report["waitSeconds"]["first"]["sampleCount"], 1)
        self.assertEqual(report["waitSeconds"]["last"]["sampleCount"], 4)
        self.assertEqual(report["waitSeconds"]["sampleCountDelta"], 3)
        self.assertEqual(
            [entry["avg"] for entry in report["waitSeconds"]["trend"]],
            [10.0, 20.0, 25.0],
        )
        self.assertEqual(
            report["waitSeconds"]["trend"][0]["bucketStart"],
            "2026-12-26T12:00:00Z",
        )
        # Corrupt metrics_json is an error (exit 3), not a usage error.
        corrupt = self.tmp / "corrupt-range.sqlite3"
        shutil.copyfile(out, corrupt)
        conn = sqlite3.connect(str(corrupt))
        conn.execute(
            "UPDATE metric_samples SET metrics_json = 'not-json' "
            "WHERE project = 'P9' AND bucket_start = '2026-12-26T12:10:00Z'"
        )
        conn.commit()
        conn.close()
        code, stdout, stderr = self.run_cli(
            [
                "--project",
                "P9",
                "--out",
                str(corrupt),
                "--since",
                "2026-12-26T12:00:00Z",
                "--until",
                "2026-12-26T12:30:00Z",
                "--json",
            ]
        )
        self.assertEqual(code, 3)
        corrupt_error = json.loads(stdout)
        self.assertEqual(corrupt_error["error"]["code"], "RANGE_FAILED")
        self.assertIn("metrics_json is corrupt", corrupt_error["error"]["message"])
        # Missing sidecar is an explicit no-data boundary, exit 0.
        missing = self.tmp / "missing-sidecar.sqlite3"
        code, stdout, stderr = self.run_cli(
            [
                "--project",
                "P9",
                "--out",
                str(missing),
                "--since",
                "2026-12-26T12:00:00Z",
                "--until",
                "2026-12-26T12:30:00Z",
                "--json",
            ]
        )
        self.assertEqual(code, 0, stderr)
        empty = json.loads(stdout)
        self.assertEqual(empty["databasePresent"], False)
        self.assertEqual(empty["samples"], 0)
        self.assertEqual(empty["missingBucketCount"], 7)
        self.assertIsNone(empty["first"])
        self.assertIsNone(empty["last"])
        # Boundary/usage errors.
        for extra in (
            ["--range", "1h", "--since", "2026-12-26T12:00:00Z"],
            ["--range", "bogus"],
            ["--since", "not-a-date"],
            ["--until", "2026-12-26T12:30:00Z"],
            ["--range", "1h", "--retention-days", "7"],
        ):
            with self.subTest(extra=extra):
                code, stdout, stderr = self.run_cli(
                    [
                        "--project",
                        "P9",
                        "--out",
                        str(out),
                        "--json",
                        *extra,
                    ]
                )
                self.assertEqual(code, 2)
                self.assertIn("error", json.loads(stdout))

    def test_retention_dry_run_apply_vacuum_and_project_scope(self):
        out = self.tmp / "retention.sqlite3"
        base = copy.deepcopy(self._overview())
        metrics = build_metrics(base)
        for project, bucket in (
            ("P9", "2026-12-01T12:00:00Z"),
            ("P9", "2026-12-26T12:00:00Z"),
            ("P8", "2026-12-01T12:00:00Z"),
        ):
            self._append_sample(
                out,
                project=project,
                bucket=bucket,
                captured=bucket,
                generated=bucket,
                metrics=metrics,
            )
        now = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)
        before = out.read_bytes()
        with mock.patch.object(
            metrics_collect, "_utc_now", return_value=now
        ):
            code, stdout, stderr = self.run_cli(
                [
                    "--project",
                    "P9",
                    "--out",
                    str(out),
                    "--retention-days",
                    "10",
                    "--json",
                ]
            )
        self.assertEqual(code, 0, stderr)
        dry = json.loads(stdout)
        self.assertEqual(dry["dryRun"], True)
        self.assertEqual(dry["candidateCount"], 1)
        self.assertEqual(dry["deletedCount"], 0)
        self.assertEqual(dry["cutoff"], "2026-12-16T12:00:00Z")
        self.assertEqual(out.read_bytes(), before)
        self.assertEqual(len(self._rows(out)), 3)
        with mock.patch.object(
            metrics_collect, "_utc_now", return_value=now
        ):
            code, stdout, stderr = self.run_cli(
                [
                    "--project",
                    "P9",
                    "--out",
                    str(out),
                    "--retention-days",
                    "10",
                    "--apply",
                    "--vacuum",
                    "--json",
                ]
            )
        self.assertEqual(code, 0, stderr)
        applied = json.loads(stdout)
        self.assertEqual(applied["dryRun"], False)
        self.assertEqual(applied["candidateCount"], 1)
        self.assertEqual(applied["deletedCount"], 1)
        self.assertEqual(applied["vacuumed"], True)
        remaining = self._rows(out)
        self.assertEqual(
            [(row["project"], row["bucket_start"]) for row in remaining],
            [("P8", "2026-12-01T12:00:00Z"), ("P9", "2026-12-26T12:00:00Z")],
        )
        self.assertEqual(out.stat().st_mode & 0o777, 0o600)
        # Usage: apply/vacuum need retention; vacuum needs apply.
        for extra in (
            ["--apply"],
            ["--vacuum", "--retention-days", "10"],
            ["--apply", "--dry-run", "--retention-days", "10"],
        ):
            with self.subTest(extra=extra):
                code, _, _ = self.run_cli(
                    [
                        "--project",
                        "P9",
                        "--out",
                        str(out),
                        *extra,
                    ]
                )
                self.assertEqual(code, 2)

    def test_usage_validation_does_not_send_requests(self):
        out = self.tmp / "usage.sqlite3"
        before = len(self.server.requests)
        cases = [
            ["--once", "--loop"],
            ["--max-cycles", "2"],
            ["--interval-seconds", "1"],
            ["--loop", "--range", "1h"],
            ["--once", "--range", "1h"],
            ["--range", "1h", "--since", "2026-12-26T00:00:00Z"],
            ["--bucket-seconds", "0"],
        ]
        for extra in cases:
            with self.subTest(extra=extra):
                argv = self._base_args(out, "--json", *extra)
                code, stdout, stderr = self.run_cli(argv)
                self.assertEqual(code, 2, stderr)
                if extra == ["--bucket-seconds", "0"]:
                    self.assertIn("bucket seconds", stderr)
                else:
                    self.assertIn("error", json.loads(stdout))
                self.assertFalse(out.exists())
        self.assertEqual(len(self.server.requests), before)


if __name__ == "__main__":
    unittest.main()
