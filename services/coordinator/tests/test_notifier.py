"""Commercialization Round 3: outbound approval notification worker tests."""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import logging
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from services.coordinator.api import CoordinatorApp
from services.coordinator.notifier import (
    ALLOWED_EVENTS,
    DEFAULT_EVENTS,
    EVENT_HEADER,
    DELIVERY_HEADER,
    SIGNATURE_HEADER,
    USER_AGENT,
    NotificationConfigError,
    NotificationDatabaseError,
    NotifierConfig,
    build_deep_link,
    build_payload,
    load_config,
    main,
    run_loop,
    run_once,
    status_report,
)
from services.coordinator.service import (
    SequenceIdGenerator,
    TaskService,
)
from services.coordinator.store import SqliteStore
from services.coordinator.tests.helpers import (
    FakeClock,
    correction_bound_facts,
    p2_request,
)


ROOT = Path(__file__).resolve().parents[3]


class ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(self.format(record))


def capture_logger(name: str) -> tuple[logging.Logger, ListHandler]:
    logger = logging.getLogger(f"test.notifier.{name}")
    logger.handlers[:] = []
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    handler = ListHandler()
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    logger.addHandler(handler)
    return logger, handler


class LocalWebhook:
    """Real stdlib HTTP server recording POSTs and returning scripted statuses."""

    def __init__(
        self,
        responder: Callable[[dict[str, Any]], tuple[int, bytes, dict[str, str]]]
        | tuple[int, bytes, dict[str, str]]
        | None = None,
        *,
        path: str = "/hook?token=WEBHOOK_URL_MARKER",
    ) -> None:
        self.requests: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        self.responder = responder or (200, b"ok", {})
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length)
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except Exception:
                    parsed = None
                record = {
                    "method": "POST",
                    "path": self.path,
                    "header_names": [
                        key for key, _ in self.headers.items()
                    ],
                    "headers": {
                        key.lower(): value
                        for key, value in self.headers.items()
                    },
                    "raw": raw,
                    "json": parsed,
                }
                with outer.lock:
                    outer.requests.append(record)
                    responder = outer.responder
                try:
                    result = responder(record) if callable(responder) else responder
                    if result is None:
                        status, body, headers = 200, b"ok", {}
                    else:
                        status, body, headers = result
                except Exception:
                    status, body, headers = 500, b"", {}
                self.send_response(status)
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except Exception:
                    pass

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}{path}"
        self.thread = threading.Thread(
            target=self.httpd.serve_forever,
            daemon=True,
        )
        self.thread.start()

    def close(self) -> None:
        try:
            self.httpd.shutdown()
        except Exception:
            pass
        try:
            self.httpd.server_close()
        except Exception:
            pass
        try:
            self.thread.join(timeout=2)
        except Exception:
            pass

    def wait_for(self, count: int, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.lock:
                if len(self.requests) >= count:
                    return True
            time.sleep(0.01)
        return False


def scripted_responder(
    responses: list[tuple[int, bytes, dict[str, str]]],
) -> Callable[[dict[str, Any]], tuple[int, bytes, dict[str, str]]]:
    queue = list(responses)
    lock = threading.Lock()

    def respond(record: dict[str, Any]) -> tuple[int, bytes, dict[str, str]]:
        with lock:
            if not queue:
                return (200, b"ok", {})
            return queue.pop(0)

    return respond


def cli_env(**overrides: str) -> dict[str, str]:
    env = dict(os.environ)
    for key in list(env):
        if key.startswith("AC_NOTIFY_") or key in {
            "AC_COORDINATOR_DB",
            "AC_IDENTITY_MODE",
        }:
            env.pop(key, None)
    env.update(overrides)
    return env


class NotifierTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.counter = 0
        self.stores: list[SqliteStore] = []
        self.servers: list[LocalWebhook] = []

    def next_key(self, prefix: str = "key") -> str:
        self.counter += 1
        return f"{prefix}-{self.counter}"

    def new_stack(self) -> tuple[SqliteStore, TaskService, CoordinatorApp, Path]:
        path = Path(self.tmp.name) / f"coordinator-{len(self.stores)}.sqlite"
        store = SqliteStore(str(path))
        self.stores.append(store)
        self.addCleanup(store.close)
        clock = FakeClock()
        service = TaskService(
            store,
            clock=clock,
            ids=SequenceIdGenerator(),
        )
        app = CoordinatorApp(service)
        return store, service, app, path

    def new_server(
        self,
        responder: Callable[[dict[str, Any]], tuple[int, bytes, dict[str, str]]]
        | tuple[int, bytes, dict[str, str]]
        | None = None,
        *,
        path: str = "/hook?token=WEBHOOK_URL_MARKER",
    ) -> LocalWebhook:
        server = LocalWebhook(responder, path=path)
        self.servers.append(server)
        self.addCleanup(server.close)
        return server

    def post_task(
        self,
        app: CoordinatorApp,
        *,
        creator: str = "actor:U7",
        instruction_ref: str | None = None,
        client_task_id: str | None = None,
    ) -> dict[str, Any]:
        body = copy.deepcopy(p2_request())
        body["clientTaskId"] = (
            client_task_id or self.next_key("client-task")
        )
        if instruction_ref is not None:
            body["goal"]["instructionRef"] = instruction_ref
        status, created = app.handle(
            "POST",
            "/v1/tasks",
            {
                "X-Actor": creator,
                "Idempotency-Key": self.next_key("create"),
            },
            json.dumps(body).encode(),
        )
        self.assertEqual(status, 201, created)
        return created

    def claim_and_hold(
        self,
        app: CoordinatorApp,
        created: dict[str, Any],
        *,
        creator: str = "actor:U7",
    ):
        task_id = created["taskId"]
        status, claim = app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/claim",
            {"Idempotency-Key": self.next_key("claim")},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200, claim)
        status, receipt = app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/receipts",
            {"Idempotency-Key": self.next_key("receipt")},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": claim["epoch"],
                    "receiptSeq": "1",
                    "status": "APPLIED",
                }
            ).encode(),
        )
        self.assertEqual(status, 200, receipt)
        status, held = app.handle(
            "POST",
            f"/v1/tasks/{task_id}/hold",
            {"X-Actor": creator, "Idempotency-Key": self.next_key("hold")},
            json.dumps(
                {
                    "expectedTaskRev": "3",
                    "reason": "hold for approval notification",
                }
            ).encode(),
        )
        self.assertEqual(status, 200, held)
        self.assertEqual(held["rev"], "4")
        return claim

    def open_approval(
        self,
        service: TaskService,
        app: CoordinatorApp,
        *,
        creator: str = "actor:U7",
        instruction_ref: str | None = None,
        bound_marker: str | None = None,
    ) -> dict[str, Any]:
        created = self.post_task(
            app,
            creator=creator,
            instruction_ref=instruction_ref,
        )
        claim = self.claim_and_hold(app, created, creator=creator)
        expires_at = "2026-12-22T09:15:00Z"
        bound_facts = correction_bound_facts(
            claim["runId"],
            task_id=created["taskId"],
            expires_at=expires_at,
        )
        if bound_marker is not None:
            bound_facts["marker"] = bound_marker
        approval = service.open_approval(
            run_id=claim["runId"],
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=bound_facts,
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at=expires_at,
            idempotency_key=self.next_key("open-approval"),
        )
        return {
            "taskId": created["taskId"],
            "runId": claim["runId"],
            "epoch": claim["epoch"],
            "approval": approval,
            "creator": creator,
        }

    def decide(
        self,
        app: CoordinatorApp,
        opened: dict[str, Any],
        *,
        actor: str = "actor:U7",
        choice: str = "CORRECT",
        reason: str = "approval decision",
    ) -> dict[str, Any]:
        approval = opened["approval"]
        status, decision = app.handle(
            "POST",
            f"/v1/approvals/{approval['approvalId']}/decisions",
            {
                "X-Actor": actor,
                "Idempotency-Key": self.next_key("decision"),
            },
            json.dumps(
                {
                    "choice": choice,
                    "expectedTaskRev": "5",
                    "expectedApprovalRev": "1",
                    "boundDigest": approval["boundDigest"],
                    "reason": reason,
                }
            ).encode(),
        )
        self.assertEqual(status, 200, decision)
        return decision

    def notify_config(
        self,
        db_path: Path,
        *,
        url: str | None,
        secret: str | None = None,
        public_url: str | None = "https://web.example/",
        format: str = "generic",
        events: str | None = None,
        timeout: str = "1",
        max_attempts: int = 5,
        backoff: str = "0",
        poll: str = "0.05",
        backfill: bool = False,
    ) -> NotifierConfig:
        env: dict[str, str] = {
            "AC_NOTIFY_WEBHOOK_URL": url or "",
            "AC_NOTIFY_FORMAT": format,
            "AC_NOTIFY_TIMEOUT_SECONDS": timeout,
            "AC_NOTIFY_MAX_ATTEMPTS": str(max_attempts),
            "AC_NOTIFY_BACKOFF_SECONDS": backoff,
            "AC_NOTIFY_POLL_SECONDS": poll,
        }
        if secret is not None:
            env["AC_NOTIFY_SECRET"] = secret
        if public_url is not None:
            env["AC_NOTIFY_PUBLIC_URL"] = public_url
        if events is not None:
            env["AC_NOTIFY_EVENTS"] = events
        return load_config(
            env,
            db=str(db_path),
            backfill=True if backfill else None,
        )

    def run_notifier(
        self,
        server: LocalWebhook,
        db_path: Path,
        *,
        now: datetime | None = None,
        **config_kwargs: Any,
    ) -> tuple[NotifierConfig, dict[str, Any], logging.Logger, ListHandler]:
        config = self.notify_config(
            db_path,
            url=server.url,
            **config_kwargs,
        )
        logger, handler = capture_logger(self.next_key("notifier-log"))
        summary = run_once(config, now=now, logger=logger)
        return config, summary, logger, handler

    @staticmethod
    def rows(
        db_path: Path,
        sql: str,
        params: tuple[Any, ...] = (),
    ) -> list[sqlite3.Row]:
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()


class NotifierConfigTests(unittest.TestCase):
    def test_defaults_overrides_and_repr_safety(self):
        config = load_config({})
        self.assertFalse(config.enabled)
        self.assertIsNone(config.webhook_url)
        self.assertIsNone(config.target_key)
        self.assertEqual(config.format, "generic")
        self.assertEqual(config.events, DEFAULT_EVENTS)
        self.assertEqual(config.db_path, "coordinator.sqlite3")
        self.assertEqual(config.timeout_seconds, 5.0)
        self.assertEqual(config.max_attempts, 5)
        self.assertEqual(config.backoff_seconds, 5.0)
        self.assertEqual(config.poll_seconds, 10.0)
        self.assertFalse(config.backfill)
        self.assertIsNone(config.public_url)
        env = {
            "AC_NOTIFY_WEBHOOK_URL": "https://hooks.example/WEBHOOK_URL_MARKER",
            "AC_NOTIFY_SECRET": "SECRET_MARKER",
            "AC_NOTIFY_FORMAT": "Slack",
            "AC_NOTIFY_EVENTS": "ApprovalDecided, ApprovalOpened,ApprovalDecided",
            "AC_NOTIFY_PUBLIC_URL": "https://web.example/",
            "AC_NOTIFY_TIMEOUT_SECONDS": "2.5",
            "AC_NOTIFY_MAX_ATTEMPTS": "3",
            "AC_NOTIFY_BACKOFF_SECONDS": "0.25",
            "AC_NOTIFY_POLL_SECONDS": "0.5",
            "AC_NOTIFY_BACKFILL": "1",
            "AC_NOTIFY_DB": "/tmp/env-notify.sqlite",
            "AC_COORDINATOR_DB": "/tmp/env-coordinator.sqlite",
        }
        config = load_config(env)
        self.assertTrue(config.enabled)
        self.assertEqual(config.format, "slack")
        self.assertEqual(
            config.events,
            ("ApprovalDecided", "ApprovalOpened"),
        )
        self.assertEqual(config.public_url, "https://web.example")
        self.assertEqual(config.timeout_seconds, 2.5)
        self.assertEqual(config.max_attempts, 3)
        self.assertEqual(config.backoff_seconds, 0.25)
        self.assertEqual(config.poll_seconds, 0.5)
        self.assertTrue(config.backfill)
        self.assertEqual(config.db_path, "/tmp/env-notify.sqlite")
        self.assertEqual(
            config.target_key,
            "sha256:"
            + hashlib.sha256(
                b"https://hooks.example/WEBHOOK_URL_MARKER"
            ).hexdigest(),
        )
        self.assertNotIn("WEBHOOK_URL_MARKER", repr(config))
        self.assertNotIn("SECRET_MARKER", repr(config))
        self.assertNotIn("WEBHOOK_URL_MARKER", str(config))
        self.assertNotIn("SECRET_MARKER", str(config))
        self.assertNotIn("SECRET_MARKER", repr(config))

        # DB precedence: explicit db > AC_NOTIFY_DB > AC_COORDINATOR_DB.
        self.assertEqual(
            load_config({"AC_COORDINATOR_DB": "/tmp/c.sqlite"}).db_path,
            "/tmp/c.sqlite",
        )
        self.assertEqual(
            load_config(
                {
                    "AC_COORDINATOR_DB": "/tmp/c.sqlite",
                    "AC_NOTIFY_DB": "/tmp/n.sqlite",
                }
            ).db_path,
            "/tmp/n.sqlite",
        )
        self.assertEqual(
            load_config(
                {
                    "AC_COORDINATOR_DB": "/tmp/c.sqlite",
                    "AC_NOTIFY_DB": "/tmp/n.sqlite",
                },
                db="/tmp/flag.sqlite",
            ).db_path,
            "/tmp/flag.sqlite",
        )
        # Backfill env/flag precedence.
        self.assertTrue(
            load_config({"AC_NOTIFY_BACKFILL": "true"}).backfill
        )
        self.assertFalse(
            load_config(
                {"AC_NOTIFY_BACKFILL": "true"},
                backfill=False,
            ).backfill
        )
        # Empty URL/secret are treated as disabled/absent.
        disabled = load_config(
            {"AC_NOTIFY_WEBHOOK_URL": "   ", "AC_NOTIFY_SECRET": ""}
        )
        self.assertFalse(disabled.enabled)
        self.assertIsNone(disabled.secret)
        # from_env alias.
        self.assertEqual(
            NotifierConfig.from_env({"AC_NOTIFY_FORMAT": "feishu"}).format,
            "feishu",
        )

    def test_invalid_config_errors_never_leak_url_or_secret(self):
        cases = [
            {"AC_NOTIFY_WEBHOOK_URL": "ftp://host/WEBHOOK_URL_MARKER"},
            {"AC_NOTIFY_WEBHOOK_URL": "not a url WEBHOOK_URL_MARKER"},
            {"AC_NOTIFY_WEBHOOK_URL": "https://"},
            {
                "AC_NOTIFY_WEBHOOK_URL": "https://hooks.example/WEBHOOK_URL_MARKER",
                "AC_NOTIFY_SECRET": "SECRET_MARKER",
                "AC_NOTIFY_FORMAT": "pager",
            },
            {
                "AC_NOTIFY_WEBHOOK_URL": "https://hooks.example/WEBHOOK_URL_MARKER",
                "AC_NOTIFY_SECRET": "SECRET_MARKER",
                "AC_NOTIFY_EVENTS": "ApprovalOpened,Bogus",
            },
            {
                "AC_NOTIFY_WEBHOOK_URL": "https://hooks.example/WEBHOOK_URL_MARKER",
                "AC_NOTIFY_SECRET": "SECRET_MARKER",
                "AC_NOTIFY_TIMEOUT_SECONDS": "0",
            },
            {
                "AC_NOTIFY_WEBHOOK_URL": "https://hooks.example/WEBHOOK_URL_MARKER",
                "AC_NOTIFY_TIMEOUT_SECONDS": "abc",
            },
            {
                "AC_NOTIFY_WEBHOOK_URL": "https://hooks.example/WEBHOOK_URL_MARKER",
                "AC_NOTIFY_BACKOFF_SECONDS": "-1",
            },
            {
                "AC_NOTIFY_WEBHOOK_URL": "https://hooks.example/WEBHOOK_URL_MARKER",
                "AC_NOTIFY_POLL_SECONDS": "0",
            },
            {
                "AC_NOTIFY_WEBHOOK_URL": "https://hooks.example/WEBHOOK_URL_MARKER",
                "AC_NOTIFY_MAX_ATTEMPTS": "0",
            },
            {
                "AC_NOTIFY_WEBHOOK_URL": "https://hooks.example/WEBHOOK_URL_MARKER",
                "AC_NOTIFY_MAX_ATTEMPTS": "abc",
            },
            {
                "AC_NOTIFY_WEBHOOK_URL": "https://hooks.example/WEBHOOK_URL_MARKER",
                "AC_NOTIFY_BACKFILL": "maybe",
            },
            {
                "AC_NOTIFY_WEBHOOK_URL": "https://hooks.example/WEBHOOK_URL_MARKER",
                "AC_NOTIFY_PUBLIC_URL": "ftp://web.example",
            },
            {
                "AC_NOTIFY_WEBHOOK_URL": "https://hooks.example/WEBHOOK_URL_MARKER",
                "AC_NOTIFY_PUBLIC_URL": "https://web.example/?x=1",
            },
            {
                "AC_NOTIFY_WEBHOOK_URL": "https://hooks.example/WEBHOOK_URL_MARKER",
                "AC_NOTIFY_PUBLIC_URL": "https://web.example/#frag",
            },
            {
                "AC_NOTIFY_WEBHOOK_URL": "https://hooks.example/WEBHOOK_URL_MARKER",
                "AC_NOTIFY_SECRET": "x" * 8193,
            },
            {
                "AC_NOTIFY_WEBHOOK_URL": "https://hooks.example/WEBHOOK_URL_MARKER",
                "AC_NOTIFY_MAX_ATTEMPTS": "1001",
            },
        ]
        for env in cases:
            with self.subTest(env_keys=sorted(env)):
                with self.assertRaises(NotificationConfigError) as caught:
                    load_config(env)
                message = str(caught.exception)
                self.assertNotIn("WEBHOOK_URL_MARKER", message)
                self.assertNotIn("SECRET_MARKER", message)
                self.assertNotIn("hooks.example", message)

    def test_deep_link_encoding_and_payload_shapes(self):
        self.assertEqual(
            build_deep_link(
                "https://web.example/",
                "task/1 x",
                "appr&2",
            ),
            "https://web.example/?task=task%2F1%20x&approval=appr%262",
        )
        self.assertIsNone(build_deep_link(None, "task-1", "approval-1"))
        self.assertIsNone(build_deep_link("https://web.example", "", "approval-1"))
        self.assertIsNone(
            build_deep_link("https://web.example", "task-1", None)
        )
        for format_name in ("generic", "slack", "teams", "feishu", "dingtalk"):
            with self.subTest(format=format_name):
                config = load_config(
                    {
                        "AC_NOTIFY_WEBHOOK_URL": "https://hooks.example/hook",
                        "AC_NOTIFY_FORMAT": format_name,
                        "AC_NOTIFY_PUBLIC_URL": "https://web.example/",
                    }
                )
                payload = build_payload(
                    config,
                    event="ApprovalDecided",
                    delivery_id="ntf-test-1",
                    outbox_id=7,
                    occurred_at="2026-12-22T09:00:00Z",
                    task_id="task-1",
                    approval_id="approval-1",
                    project_id="P9",
                    creator="*maker* <script>",
                    phase="CORRECTING",
                    goal_version="1",
                    kind="CORRECTION",
                    choice="CORRECT",
                    actor="*approver* [x](http://evil)",
                    expires_at="2026-12-22T09:15:00Z",
                    approval_state="DECIDED",
                )
                serialized = json.dumps(payload, ensure_ascii=False)
                self.assertIn(
                    "https://web.example/?task=task-1&approval=approval-1",
                    serialized,
                )
                self.assertIn("task-1", serialized)
                self.assertIn("approval-1", serialized)
                self.assertNotIn("BOUNDFACTS_MARKER", serialized)
                self.assertNotIn("INSTRUCTION_MARKER", serialized)
                if format_name == "generic":
                    for key in (
                        "schemaVersion",
                        "event",
                        "deliveryId",
                        "outboxId",
                        "occurredAt",
                        "taskId",
                        "projectId",
                        "approvalId",
                        "kind",
                        "creator",
                        "phase",
                        "goalVersion",
                        "choice",
                        "actor",
                        "expiresAt",
                        "deepLink",
                        "title",
                        "text",
                    ):
                        self.assertIn(key, payload)
                    self.assertEqual(payload["title"], "Approval decided: CORRECTION")
                    self.assertEqual(payload["choice"], "CORRECT")
                    self.assertEqual(payload["actor"], "*approver* [x](http://evil)")
                    self.assertIn("Decided by: *approver*", payload["text"])
                elif format_name == "slack":
                    self.assertEqual(set(payload), {"text", "blocks"})
                    self.assertEqual(payload["blocks"][0]["type"], "header")
                    action = payload["blocks"][-1]
                    self.assertEqual(action["type"], "actions")
                    self.assertEqual(
                        action["elements"][0]["url"],
                        "https://web.example/?task=task-1&approval=approval-1",
                    )
                    # Dynamic free text is escaped for mrkdwn; no markup injection.
                    self.assertNotIn("*approver*", serialized)
                    self.assertNotIn("<script>", serialized)
                    self.assertNotIn("[x](http://evil)", serialized)
                elif format_name == "teams":
                    self.assertEqual(payload["@type"], "MessageCard")
                    self.assertEqual(payload["summary"], "Approval decided: CORRECTION")
                    self.assertTrue(payload["sections"])
                    action = payload["potentialAction"][0]
                    self.assertEqual(action["@type"], "OpenUri")
                    self.assertEqual(
                        action["targets"][0]["uri"],
                        "https://web.example/?task=task-1&approval=approval-1",
                    )
                    self.assertNotIn("*approver*", serialized)
                    self.assertNotIn("<script>", serialized)
                elif format_name == "feishu":
                    self.assertEqual(payload["msg_type"], "text")
                    self.assertIn("task-1", payload["content"]["text"])
                    self.assertIn("approval-1", payload["content"]["text"])
                    self.assertIn(
                        "https://web.example/?task=task-1&approval=approval-1",
                        payload["content"]["text"],
                    )
                elif format_name == "dingtalk":
                    self.assertEqual(payload["msgtype"], "markdown")
                    self.assertEqual(
                        payload["markdown"]["title"],
                        "Approval decided: CORRECTION",
                    )
                    md = payload["markdown"]["text"]
                    self.assertIn("task-1", md)
                    self.assertIn("approval-1", md)
                    self.assertIn(
                        "https://web.example/?task=task-1&approval=approval-1",
                        md,
                    )
                    self.assertNotIn("*approver*", serialized)
                    self.assertNotIn("[x](http://evil)", serialized)
                # No private/free-text fields exist in any payload.
                for forbidden in (
                    "boundFacts",
                    "bound_facts",
                    "preview",
                    "instructionRef",
                    "instruction",
                    "reason",
                    "evidence",
                    "prompt",
                    "signature",
                ):
                    self.assertNotIn(forbidden, serialized)

    def test_payload_without_public_url_has_no_link(self):
        for format_name in ("generic", "slack", "teams", "feishu", "dingtalk"):
            with self.subTest(format=format_name):
                config = load_config(
                    {
                        "AC_NOTIFY_WEBHOOK_URL": "https://hooks.example/hook",
                        "AC_NOTIFY_FORMAT": format_name,
                    }
                )
                payload = build_payload(
                    config,
                    event="ApprovalOpened",
                    delivery_id="ntf-1",
                    outbox_id=1,
                    occurred_at="2026-12-22T09:00:00Z",
                    task_id="task-1",
                    approval_id="approval-1",
                    project_id="P9",
                    creator="actor:U7",
                    phase="WAITING_DECISION",
                    goal_version="1",
                    kind="CORRECTION",
                    expires_at="2026-12-22T09:15:00Z",
                    approval_state="PENDING",
                )
                serialized = json.dumps(payload, ensure_ascii=False)
                self.assertNotIn("deepLink", serialized)
                self.assertNotIn("https://web.example", serialized)
                self.assertNotIn("potentialAction", serialized)
                self.assertNotIn("Open approval", serialized)
                if format_name == "generic":
                    self.assertNotIn("choice", payload)
                    self.assertNotIn("actor", payload)
                    self.assertEqual(
                        payload["title"],
                        "Approval required: CORRECTION",
                    )


class NotifierFlowTests(NotifierTestBase):
    def test_first_run_cursor_avoids_historical_flood_and_backfill(self):
        # History before the first run is not delivered (cursor initializes to
        # the current max outbox id).
        store, service, app, db_path = self.new_stack()
        server = self.new_server()
        opened = self.open_approval(service, app)
        max_outbox = self.rows(
            db_path, "SELECT MAX(outbox_id) AS max_id FROM outbox"
        )[0]["max_id"]
        config, summary, _, _ = self.run_notifier(server, db_path)
        self.assertEqual(config.target_key.split(":")[0], "sha256")
        self.assertEqual(server.requests, [])
        self.assertEqual(summary["enqueued"], 0)
        self.assertEqual(summary["attempted"], 0)
        self.assertEqual(summary["cursor"], max_outbox)
        self.assertEqual(
            self.rows(
                db_path,
                "SELECT COUNT(*) AS count FROM notification_deliveries",
            )[0]["count"],
            0,
        )
        state = self.rows(
            db_path,
            "SELECT value FROM notification_state WHERE key = 'cursor'",
        )[0]
        self.assertEqual(int(state["value"]), max_outbox)
        # New events after initialization are delivered exactly once.
        self.decide(app, opened)
        t0 = datetime(2026, 12, 22, 9, 1, tzinfo=timezone.utc)
        _, summary, _, _ = self.run_notifier(server, db_path, now=t0)
        self.assertEqual(summary["enqueued"], 1)
        self.assertEqual(summary["sent"], 1)
        self.assertEqual(len(server.requests), 1)
        self.assertEqual(
            server.requests[0]["json"]["event"],
            "ApprovalDecided",
        )
        self.run_notifier(server, db_path, now=t0 + timedelta(seconds=5))
        self.assertEqual(len(server.requests), 1)

        # AC_NOTIFY_BACKFILL / --backfill starts at 0 and delivers history.
        store2, service2, app2, db_path2 = self.new_stack()
        server2 = self.new_server()
        opened2 = self.open_approval(service2, app2)
        _, summary, _, _ = self.run_notifier(
            server2,
            db_path2,
            backfill=True,
            events="ApprovalOpened",
        )
        self.assertEqual(summary["enqueued"], 1)
        self.assertEqual(len(server2.requests), 1)
        self.assertEqual(
            server2.requests[0]["json"]["event"],
            "ApprovalOpened",
        )
        self.assertEqual(
            server2.requests[0]["json"]["taskId"],
            opened2["taskId"],
        )

        # First run with an empty outbox initializes cursor at 0.
        store3, _, _, db_path3 = self.new_stack()
        server3 = self.new_server()
        _, summary, _, _ = self.run_notifier(server3, db_path3)
        self.assertEqual(summary["cursor"], 0)
        self.assertEqual(server3.requests, [])

    def test_opened_and_decided_generic_real_http_and_privacy(self):
        store, service, app, db_path = self.new_stack()
        server = self.new_server(
            path="/hook?token=WEBHOOK_URL_MARKER&x=1",
        )
        # Initialize cursor before creating events so both are new.
        self.run_notifier(server, db_path)
        self.assertEqual(server.requests, [])
        opened = self.open_approval(
            service,
            app,
            instruction_ref="INSTRUCTION_SECRET_MARKER",
            bound_marker="BOUNDFACTS_SECRET_MARKER",
        )
        t0 = datetime(2026, 12, 22, 9, 1, tzinfo=timezone.utc)
        _, summary, _, handler = self.run_notifier(
            server,
            db_path,
            now=t0,
        )
        self.assertEqual(summary["enqueued"], 1)
        self.assertEqual(summary["sent"], 1)
        self.assertEqual(len(server.requests), 1)
        request = server.requests[0]
        self.assertEqual(request["method"], "POST")
        self.assertEqual(
            request["path"],
            "/hook?token=WEBHOOK_URL_MARKER&x=1",
        )
        self.assertEqual(
            request["headers"]["content-type"],
            "application/json",
        )
        for expected_name in (
            "Content-Type",
            "User-Agent",
            "X-AgentConsistency-Event",
            "X-AgentConsistency-Delivery",
        ):
            self.assertIn(expected_name, request["header_names"])
        self.assertEqual(request["headers"]["user-agent"], USER_AGENT)
        self.assertEqual(
            request["headers"][EVENT_HEADER.lower()],
            "ApprovalOpened",
        )
        self.assertNotIn(SIGNATURE_HEADER.lower(), request["headers"])
        payload = request["json"]
        self.assertEqual(payload["schemaVersion"], "1")
        self.assertEqual(payload["event"], "ApprovalOpened")
        self.assertIsInstance(payload["outboxId"], int)
        outbox_event = self.rows(
            db_path,
            "SELECT event_type FROM outbox WHERE outbox_id = ?",
            (payload["outboxId"],),
        )[0]
        self.assertEqual(outbox_event["event_type"], "ApprovalOpened")
        self.assertEqual(payload["occurredAt"], "2026-12-22T09:00:00Z")
        self.assertEqual(payload["taskId"], opened["taskId"])
        self.assertEqual(payload["projectId"], "P9")
        self.assertEqual(
            payload["approvalId"],
            opened["approval"]["approvalId"],
        )
        self.assertEqual(payload["kind"], "CORRECTION")
        self.assertEqual(payload["creator"], "actor:U7")
        self.assertEqual(payload["phase"], "WAITING_DECISION")
        self.assertEqual(payload["goalVersion"], "1")
        self.assertEqual(payload["expiresAt"], "2026-12-22T09:15:00Z")
        self.assertEqual(
            payload["deepLink"],
            f"https://web.example/?task={opened['taskId']}"
            f"&approval={opened['approval']['approvalId']}",
        )
        self.assertEqual(payload["title"], "Approval required: CORRECTION")
        self.assertIn("Approval required: CORRECTION", payload["text"])
        self.assertIn(opened["taskId"], payload["text"])
        self.assertIn(opened["approval"]["approvalId"], payload["text"])
        self.assertNotIn("choice", payload)
        self.assertNotIn("actor", payload)
        serialized = request["raw"].decode("utf-8")
        for marker in (
            "INSTRUCTION_SECRET_MARKER",
            "BOUNDFACTS_SECRET_MARKER",
            "WEBHOOK_URL_MARKER",
            "SECRET_SIGNING_MARKER",
        ):
            self.assertNotIn(marker, serialized)
        delivery = self.rows(
            db_path,
            "SELECT * FROM notification_deliveries "
            "WHERE outbox_id = ?",
            (payload["outboxId"],),
        )[0]
        self.assertEqual(delivery["status"], "SENT")
        self.assertEqual(delivery["attempts"], 1)
        self.assertEqual(delivery["last_status"], 200)
        self.assertIsNone(delivery["last_error"])
        self.assertIsNotNone(delivery["sent_at"])
        self.assertEqual(
            delivery["delivery_id"],
            payload["deliveryId"],
        )
        self.assertEqual(
            request["headers"][DELIVERY_HEADER.lower()],
            payload["deliveryId"],
        )
        self.assertTrue(
            delivery["target_key"].startswith("sha256:")
        )
        self.assertEqual(
            delivery["target_key"],
            "sha256:"
            + hashlib.sha256(server.url.encode("utf-8")).hexdigest(),
        )
        # The webhook URL/secret markers never appear in notification tables.
        for row in self.rows(
            db_path,
            "SELECT * FROM notification_deliveries",
        ):
            row_text = json.dumps(dict(row), ensure_ascii=False)
            for marker in (
                "WEBHOOK_URL_MARKER",
                "SECRET_SIGNING_MARKER",
                "INSTRUCTION_SECRET_MARKER",
                "BOUNDFACTS_SECRET_MARKER",
            ):
                self.assertNotIn(marker, row_text)
        for row in self.rows(db_path, "SELECT * FROM notification_state"):
            row_text = json.dumps(dict(row), ensure_ascii=False)
            self.assertNotIn("WEBHOOK_URL_MARKER", row_text)

        # Decided event: choice/actor included; reviewer reason never leaks.
        self.decide(
            app,
            opened,
            reason="REVIEWER_REASON_SECRET_MARKER",
        )
        _, summary, _, handler2 = self.run_notifier(
            server,
            db_path,
            now=t0 + timedelta(seconds=1),
        )
        self.assertEqual(summary["sent"], 1)
        self.assertEqual(len(server.requests), 2)
        decided = server.requests[1]["json"]
        self.assertEqual(decided["event"], "ApprovalDecided")
        self.assertEqual(decided["choice"], "CORRECT")
        self.assertEqual(decided["actor"], "actor:U7")
        self.assertEqual(decided["title"], "Approval decided: CORRECTION")
        self.assertIn("Choice: CORRECT", decided["text"])
        self.assertIn("Decided by: actor:U7", decided["text"])
        self.assertIn(
            f"https://web.example/?task={opened['taskId']}"
            f"&approval={opened['approval']['approvalId']}",
            decided["text"],
        )
        decided_text = server.requests[1]["raw"].decode("utf-8")
        for marker in (
            "REVIEWER_REASON_SECRET_MARKER",
            "INSTRUCTION_SECRET_MARKER",
            "BOUNDFACTS_SECRET_MARKER",
            "WEBHOOK_URL_MARKER",
        ):
            self.assertNotIn(marker, decided_text)
        # Exactly once: a second run sends nothing new.
        _, summary, _, _ = self.run_notifier(
            server,
            db_path,
            now=t0 + timedelta(seconds=10),
        )
        self.assertEqual(summary["attempted"], 0)
        self.assertEqual(len(server.requests), 2)
        self.assertEqual(
            self.rows(
                db_path,
                "SELECT COUNT(*) AS count FROM notification_deliveries",
            )[0]["count"],
            2,
        )
        all_logs = "\n".join(handler.messages + handler2.messages)
        for marker in (
            "WEBHOOK_URL_MARKER",
            "SECRET_SIGNING_MARKER",
            "INSTRUCTION_SECRET_MARKER",
            "BOUNDFACTS_SECRET_MARKER",
            "REVIEWER_REASON_SECRET_MARKER",
        ):
            self.assertNotIn(marker, all_logs)

    def test_privacy_retries_errors_logs_and_db_no_markers(self):
        store, service, app, db_path = self.new_stack()
        echo_body = (
            b"WEBHOOK_URL_MARKER SECRET_SIGNING_MARKER "
            b"INSTRUCTION_SECRET_MARKER BOUNDFACTS_SECRET_MARKER "
            b"REVIEWER_REASON_SECRET_MARKER"
        )
        server = self.new_server(
            scripted_responder(
                [
                    (500, echo_body, {}),
                    (500, echo_body, {}),
                    (200, b"ok", {}),
                ]
            )
        )
        self.run_notifier(server, db_path)
        opened = self.open_approval(
            service,
            app,
            instruction_ref="INSTRUCTION_SECRET_MARKER",
            bound_marker="BOUNDFACTS_SECRET_MARKER",
        )
        t0 = datetime(2026, 12, 22, 9, 1, tzinfo=timezone.utc)
        _, summary, _, handler = self.run_notifier(
            server,
            db_path,
            now=t0,
            secret="SECRET_SIGNING_MARKER",
            max_attempts=2,
            backoff="0.5",
        )
        self.assertEqual(summary["retry"], 1)
        row = self.rows(
            db_path,
            "SELECT * FROM notification_deliveries ORDER BY rowid LIMIT 1",
        )[0]
        self.assertEqual(row["status"], "RETRY")
        self.assertEqual(row["attempts"], 1)
        self.assertEqual(row["last_status"], 500)
        self.assertEqual(row["last_error"], "http 500")
        # Not due before backoff expires.
        _, summary, _, _ = self.run_notifier(
            server,
            db_path,
            now=t0 + timedelta(seconds=0.4),
            secret="SECRET_SIGNING_MARKER",
            max_attempts=2,
            backoff="0.5",
        )
        self.assertEqual(summary["attempted"], 0)
        self.assertEqual(len(server.requests), 1)
        # Second attempt -> FAILED after max attempts.
        _, summary, _, handler2 = self.run_notifier(
            server,
            db_path,
            now=t0 + timedelta(seconds=0.6),
            secret="SECRET_SIGNING_MARKER",
            max_attempts=2,
            backoff="0.5",
        )
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(len(server.requests), 2)
        row = self.rows(
            db_path,
            "SELECT * FROM notification_deliveries ORDER BY rowid LIMIT 1",
        )[0]
        self.assertEqual(row["status"], "FAILED")
        self.assertEqual(row["attempts"], 2)
        self.assertEqual(row["last_error"], "http 500")
        # A decided event created later is still delivered.
        self.decide(
            app,
            opened,
            reason="REVIEWER_REASON_SECRET_MARKER",
        )
        _, summary, _, handler3 = self.run_notifier(
            server,
            db_path,
            now=t0 + timedelta(seconds=1),
            secret="SECRET_SIGNING_MARKER",
            max_attempts=2,
            backoff="0.5",
        )
        self.assertEqual(summary["sent"], 1)
        self.assertEqual(len(server.requests), 3)
        all_bodies = [request["raw"] for request in server.requests]
        all_logs = "\n".join(
            handler.messages + handler2.messages + handler3.messages
        )
        for marker in (
            "WEBHOOK_URL_MARKER",
            "SECRET_SIGNING_MARKER",
            "INSTRUCTION_SECRET_MARKER",
            "BOUNDFACTS_SECRET_MARKER",
            "REVIEWER_REASON_SECRET_MARKER",
        ):
            self.assertNotIn(marker.encode(), b"\n".join(all_bodies))
            self.assertNotIn(marker, all_logs)
            for table in ("notification_deliveries", "notification_state"):
                for db_row in self.rows(
                    db_path,
                    f"SELECT * FROM {table}",
                ):
                    self.assertNotIn(
                        marker,
                        json.dumps(dict(db_row), ensure_ascii=False),
                    )
            # Echoed server response bodies never reach last_error.
            for delivery_row in self.rows(
                db_path,
                "SELECT * FROM notification_deliveries",
            ):
                self.assertNotIn(
                    marker,
                    str(delivery_row["last_error"] or ""),
                )

    def test_formats_real_http_shapes_and_link(self):
        for format_name in ("generic", "slack", "teams", "feishu", "dingtalk"):
            with self.subTest(format=format_name):
                store, service, app, db_path = self.new_stack()
                server = self.new_server()
                self.run_notifier(
                    server,
                    db_path,
                    format=format_name,
                    events="ApprovalDecided",
                )
                opened = self.open_approval(service, app)
                self.decide(app, opened)
                t0 = datetime(2026, 12, 22, 9, 1, tzinfo=timezone.utc)
                _, summary, _, _ = self.run_notifier(
                    server,
                    db_path,
                    now=t0,
                    format=format_name,
                    events="ApprovalDecided",
                )
                self.assertEqual(summary["sent"], 1)
                self.assertEqual(len(server.requests), 1)
                payload = server.requests[0]["json"]
                deep_link = (
                    f"https://web.example/?task={opened['taskId']}"
                    f"&approval={opened['approval']['approvalId']}"
                )
                serialized = json.dumps(payload, ensure_ascii=False)
                self.assertIn(deep_link, serialized)
                self.assertIn(opened["taskId"], serialized)
                self.assertIn(
                    opened["approval"]["approvalId"],
                    serialized,
                )
                if format_name == "generic":
                    self.assertEqual(payload["event"], "ApprovalDecided")
                    self.assertEqual(payload["deepLink"], deep_link)
                    self.assertEqual(payload["choice"], "CORRECT")
                    self.assertEqual(payload["actor"], "actor:U7")
                elif format_name == "slack":
                    self.assertEqual(set(payload), {"text", "blocks"})
                    self.assertIn(
                        deep_link,
                        payload["blocks"][-1]["elements"][0]["url"],
                    )
                    self.assertIn("Approval decided", payload["text"])
                elif format_name == "teams":
                    self.assertEqual(payload["@type"], "MessageCard")
                    self.assertEqual(
                        payload["potentialAction"][0]["@type"],
                        "OpenUri",
                    )
                    self.assertEqual(
                        payload["potentialAction"][0]["targets"][0]["uri"],
                        deep_link,
                    )
                elif format_name == "feishu":
                    self.assertEqual(set(payload), {"msg_type", "content"})
                    self.assertEqual(payload["msg_type"], "text")
                    self.assertIn(deep_link, payload["content"]["text"])
                elif format_name == "dingtalk":
                    self.assertEqual(set(payload), {"msgtype", "markdown"})
                    self.assertEqual(payload["msgtype"], "markdown")
                    self.assertIn(deep_link, payload["markdown"]["text"])
                    self.assertIn("Approval decided", payload["markdown"]["title"])

    def test_hmac_signature_header_and_secret_privacy(self):
        store, service, app, db_path = self.new_stack()
        server = self.new_server()
        self.run_notifier(
            server,
            db_path,
            secret="SECRET_SIGNING_MARKER",
            events="ApprovalOpened",
        )
        opened = self.open_approval(service, app)
        t0 = datetime(2026, 12, 22, 9, 1, tzinfo=timezone.utc)
        config, _, _, logger_handler = self.run_notifier(
            server,
            db_path,
            now=t0,
            secret="SECRET_SIGNING_MARKER",
            events="ApprovalOpened",
        )
        self.assertEqual(len(server.requests), 1)
        request = server.requests[0]
        signature = request["headers"][SIGNATURE_HEADER.lower()]
        self.assertIn(
            "X-AgentConsistency-Signature",
            request["header_names"],
        )
        self.assertTrue(signature.startswith("sha256="))
        expected = "sha256=" + hmac.new(
            b"SECRET_SIGNING_MARKER",
            request["raw"],
            hashlib.sha256,
        ).hexdigest()
        self.assertEqual(signature, expected)
        self.assertEqual(
            hmac.compare_digest(signature, expected),
            True,
        )
        self.assertNotIn(
            "SECRET_SIGNING_MARKER",
            request["raw"].decode("utf-8"),
        )
        self.assertNotIn("SECRET_SIGNING_MARKER", signature)
        self.assertNotIn("SECRET_SIGNING_MARKER", repr(config))
        for row in self.rows(
            db_path,
            "SELECT * FROM notification_deliveries",
        ):
            self.assertNotIn(
                "SECRET_SIGNING_MARKER",
                json.dumps(dict(row), ensure_ascii=False),
            )
        self.assertNotIn(
            "SECRET_SIGNING_MARKER",
            "\n".join(logger_handler.messages),
        )
        self.assertNotIn(
            "WEBHOOK_URL_MARKER",
            "\n".join(logger_handler.messages),
        )
        # Without a secret no signature header is sent.
        store2, service2, app2, db_path2 = self.new_stack()
        server2 = self.new_server()
        self.run_notifier(server2, db_path2, events="ApprovalOpened")
        self.open_approval(service2, app2)
        self.run_notifier(
            server2,
            db_path2,
            now=t0,
            events="ApprovalOpened",
        )
        self.assertEqual(len(server2.requests), 1)
        self.assertNotIn(
            SIGNATURE_HEADER.lower(),
            server2.requests[0]["headers"],
        )

    def test_retry_backoff_and_max_attempts(self):
        store, service, app, db_path = self.new_stack()
        server = self.new_server(
            scripted_responder(
                [
                    (500, b"e1", {}),
                    (500, b"e2", {}),
                    (200, b"ok", {}),
                ]
            )
        )
        self.run_notifier(
            server,
            db_path,
            events="ApprovalOpened",
            backoff="1",
            max_attempts=3,
        )
        self.open_approval(service, app)
        t0 = datetime(2026, 12, 22, 9, 1, tzinfo=timezone.utc)
        kwargs = dict(
            events="ApprovalOpened",
            backoff="1",
            max_attempts=3,
        )
        _, summary, _, _ = self.run_notifier(server, db_path, now=t0, **kwargs)
        self.assertEqual((summary["retry"], summary["sent"], summary["failed"]), (1, 0, 0))
        self.assertEqual(len(server.requests), 1)
        row = self.rows(
            db_path,
            "SELECT * FROM notification_deliveries",
        )[0]
        self.assertEqual(row["status"], "RETRY")
        self.assertEqual(row["attempts"], 1)
        self.assertEqual(
            row["next_attempt_at"],
            "2026-12-22T09:01:01.000000Z",
        )
        # Before the due time no attempt is made.
        _, summary, _, _ = self.run_notifier(
            server,
            db_path,
            now=t0 + timedelta(seconds=0.5),
            **kwargs,
        )
        self.assertEqual(summary["attempted"], 0)
        self.assertEqual(len(server.requests), 1)
        # Second attempt at t0+1 -> exponential delay 2 seconds.
        _, summary, _, _ = self.run_notifier(
            server,
            db_path,
            now=t0 + timedelta(seconds=1),
            **kwargs,
        )
        self.assertEqual(summary["retry"], 1)
        self.assertEqual(len(server.requests), 2)
        row = self.rows(
            db_path,
            "SELECT * FROM notification_deliveries",
        )[0]
        self.assertEqual(row["attempts"], 2)
        self.assertEqual(
            row["next_attempt_at"],
            "2026-12-22T09:01:03.000000Z",
        )
        self.assertEqual(
            self.run_notifier(
                server,
                db_path,
                now=t0 + timedelta(seconds=2.9),
                **kwargs,
            )[1]["attempted"],
            0,
        )
        _, summary, _, _ = self.run_notifier(
            server,
            db_path,
            now=t0 + timedelta(seconds=3),
            **kwargs,
        )
        self.assertEqual(summary["sent"], 1)
        row = self.rows(
            db_path,
            "SELECT * FROM notification_deliveries",
        )[0]
        self.assertEqual(row["status"], "SENT")
        self.assertEqual(row["attempts"], 3)
        self.assertEqual(row["last_status"], 200)
        self.assertIsNone(row["last_error"])
        self.assertEqual(
            row["sent_at"],
            "2026-12-22T09:01:03.000000Z",
        )
        self.assertEqual(len(server.requests), 3)

    def test_404_redirect_and_timeout_failures(self):
        # 404 -> RETRY then FAILED after max attempts; no further requests.
        store, service, app, db_path = self.new_stack()
        server = self.new_server((404, b"not found", {}))
        self.run_notifier(
            server,
            db_path,
            events="ApprovalOpened",
            max_attempts=2,
            backoff="0",
        )
        self.open_approval(service, app)
        t0 = datetime(2026, 12, 22, 9, 1, tzinfo=timezone.utc)
        kwargs = dict(
            events="ApprovalOpened",
            max_attempts=2,
            backoff="0",
        )
        _, summary, _, _ = self.run_notifier(server, db_path, now=t0, **kwargs)
        self.assertEqual(summary["retry"], 1)
        _, summary, _, _ = self.run_notifier(server, db_path, now=t0, **kwargs)
        self.assertEqual(summary["failed"], 1)
        row = self.rows(
            db_path,
            "SELECT * FROM notification_deliveries",
        )[0]
        self.assertEqual(row["status"], "FAILED")
        self.assertEqual(row["attempts"], 2)
        self.assertEqual(row["last_status"], 404)
        self.assertEqual(row["last_error"], "http 404")
        self.run_notifier(
            server,
            db_path,
            now=t0 + timedelta(seconds=10),
            **kwargs,
        )
        self.assertEqual(len(server.requests), 2)

        # Redirects are never followed; 3xx is a failed delivery.
        target = self.new_server()
        redirect = self.new_server(
            (302, b"", {"Location": target.url})
        )
        store2, service2, app2, db_path2 = self.new_stack()
        self.run_notifier(
            redirect,
            db_path2,
            events="ApprovalOpened",
            max_attempts=1,
            backoff="0",
        )
        self.open_approval(service2, app2)
        _, summary, _, _ = self.run_notifier(
            redirect,
            db_path2,
            now=t0,
            events="ApprovalOpened",
            max_attempts=1,
            backoff="0",
        )
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(len(redirect.requests), 1)
        self.assertEqual(target.requests, [])
        row = self.rows(
            db_path2,
            "SELECT * FROM notification_deliveries",
        )[0]
        self.assertEqual(row["status"], "FAILED")
        self.assertEqual(row["last_status"], 302)
        self.assertEqual(row["last_error"], "http 302")

        # Timeout -> bounded "timeout" error, no URL/exception leakage.
        slow = self.new_server(
            lambda record: (
                time.sleep(0.4) or (200, b"too late", {})
            )
        )
        store3, service3, app3, db_path3 = self.new_stack()
        self.run_notifier(
            slow,
            db_path3,
            events="ApprovalOpened",
            timeout="0.1",
            max_attempts=1,
        )
        self.open_approval(service3, app3)
        started = time.monotonic()
        _, summary, _, _ = self.run_notifier(
            slow,
            db_path3,
            now=t0,
            events="ApprovalOpened",
            timeout="0.1",
            max_attempts=1,
        )
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual(summary["failed"], 1)
        row = self.rows(
            db_path3,
            "SELECT * FROM notification_deliveries",
        )[0]
        self.assertEqual(row["status"], "FAILED")
        self.assertIsNone(row["last_status"])
        self.assertEqual(row["last_error"], "timeout")
        self.assertNotIn("WEBHOOK_URL_MARKER", row["last_error"])

    def test_superseded_event_and_configured_event_filter(self):
        # ApprovalSuperseded is opt-in and never includes its free-text reason.
        store, service, app, db_path = self.new_stack()
        server = self.new_server()
        self.run_notifier(
            server,
            db_path,
            events="ApprovalOpened,ApprovalDecided,ApprovalSuperseded",
        )
        opened = self.open_approval(service, app)
        task_id = opened["taskId"]
        status, revised = app.handle(
            "POST",
            f"/v1/tasks/{task_id}/goals",
            {
                "X-Actor": "actor:U7",
                "Idempotency-Key": self.next_key("supersede-p3"),
            },
            json.dumps(
                {
                    "expectedTaskRev": "5",
                    "parentGoalVersion": "1",
                    "goal": copy.deepcopy(p2_request()["goal"]),
                    "reason": "REASON_SUPERSEDED_SECRET_MARKER",
                }
            ).encode(),
        )
        self.assertEqual(status, 202, revised)
        t0 = datetime(2026, 12, 22, 9, 1, tzinfo=timezone.utc)
        _, summary, _, _ = self.run_notifier(
            server,
            db_path,
            now=t0,
            events="ApprovalOpened,ApprovalDecided,ApprovalSuperseded",
        )
        self.assertEqual(summary["sent"], 2)
        self.assertEqual(len(server.requests), 2)
        events = [request["json"]["event"] for request in server.requests]
        self.assertEqual(events, ["ApprovalOpened", "ApprovalSuperseded"])
        superseded = server.requests[1]["json"]
        self.assertEqual(
            superseded["title"],
            "Approval superseded: CORRECTION",
        )
        self.assertNotIn("choice", superseded)
        self.assertNotIn("actor", superseded)
        self.assertEqual(
            superseded["deepLink"],
            f"https://web.example/?task={task_id}"
            f"&approval={opened['approval']['approvalId']}",
        )
        for request in server.requests:
            serialized = request["raw"].decode("utf-8")
            self.assertNotIn(
                "REASON_SUPERSEDED_SECRET_MARKER",
                serialized,
            )
        # Configured event filter: only ApprovalDecided is enqueued; the
        # cursor still advances past unconfigured events.
        store2, service2, app2, db_path2 = self.new_stack()
        server2 = self.new_server()
        self.run_notifier(
            server2,
            db_path2,
            events="ApprovalDecided",
        )
        opened2 = self.open_approval(service2, app2)
        self.decide(app2, opened2)
        _, summary, _, _ = self.run_notifier(
            server2,
            db_path2,
            now=t0,
            events="ApprovalDecided",
        )
        self.assertEqual(summary["enqueued"], 1)
        self.assertEqual(summary["sent"], 1)
        self.assertEqual(len(server2.requests), 1)
        self.assertEqual(
            server2.requests[0]["json"]["event"],
            "ApprovalDecided",
        )
        deliveries = self.rows(
            db_path2,
            "SELECT event_type FROM notification_deliveries",
        )
        self.assertEqual(
            [row["event_type"] for row in deliveries],
            ["ApprovalDecided"],
        )
        max_outbox = self.rows(
            db_path2,
            "SELECT MAX(outbox_id) AS max_id FROM outbox",
        )[0]["max_id"]
        cursor = self.rows(
            db_path2,
            "SELECT value FROM notification_state WHERE key = 'cursor'",
        )[0]["value"]
        self.assertEqual(int(cursor), max_outbox)

    def test_dedupe_cursor_reset_and_target_key_change(self):
        store, service, app, db_path = self.new_stack()
        server = self.new_server()
        self.run_notifier(
            server,
            db_path,
            events="ApprovalOpened",
        )
        opened = self.open_approval(service, app)
        t0 = datetime(2026, 12, 22, 9, 1, tzinfo=timezone.utc)
        kwargs = dict(events="ApprovalOpened")
        self.run_notifier(server, db_path, now=t0, **kwargs)
        self.assertEqual(len(server.requests), 1)
        # Reset cursor -> same outbox/target is deduped, no resend.
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                "UPDATE notification_state SET value = '0' WHERE key = 'cursor'"
            )
            conn.commit()
        finally:
            conn.close()
        _, summary, _, _ = self.run_notifier(
            server,
            db_path,
            now=t0 + timedelta(seconds=1),
            **kwargs,
        )
        self.assertEqual(summary["enqueued"], 0)
        self.assertEqual(summary["attempted"], 0)
        self.assertEqual(len(server.requests), 1)
        rows = self.rows(
            db_path,
            "SELECT * FROM notification_deliveries",
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "SENT")
        # A changed webhook URL is a distinct target key; cursor reset can
        # enqueue the same event for the new target, while URLs stay unpersisted.
        server2 = self.new_server(
            path="/hook2?token=WEBHOOK_URL_MARKER_2"
        )
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                "UPDATE notification_state SET value = '0' WHERE key = 'cursor'"
            )
            conn.commit()
        finally:
            conn.close()
        self.run_notifier(
            server2,
            db_path,
            now=t0 + timedelta(seconds=2),
            **kwargs,
        )
        self.assertEqual(len(server2.requests), 1)
        rows = self.rows(
            db_path,
            "SELECT * FROM notification_deliveries ORDER BY rowid",
        )
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0]["target_key"], rows[1]["target_key"])
        for row in rows:
            self.assertTrue(row["target_key"].startswith("sha256:"))
            serialized = json.dumps(dict(row), ensure_ascii=False)
            self.assertNotIn("WEBHOOK_URL_MARKER", serialized)
        self.assertEqual(
            rows[0]["target_key"],
            "sha256:"
            + hashlib.sha256(server.url.encode("utf-8")).hexdigest(),
        )
        self.assertEqual(
            rows[1]["target_key"],
            "sha256:"
            + hashlib.sha256(server2.url.encode("utf-8")).hexdigest(),
        )
        self.assertEqual(rows[0]["outbox_id"], rows[1]["outbox_id"])


class NotifierStatusCliTests(NotifierTestBase):
    def test_status_report_and_cli_counts_readonly_no_leak(self):
        store, service, app, db_path = self.new_stack()
        server = self.new_server()
        self.run_notifier(server, db_path)
        opened = self.open_approval(service, app)
        self.decide(app, opened)
        t0 = datetime(2026, 12, 22, 9, 1, tzinfo=timezone.utc)
        self.run_notifier(server, db_path, now=t0)
        self.assertEqual(len(server.requests), 2)
        # Add one due PENDING, one future RETRY and one FAILED row.
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                """
                INSERT INTO notification_deliveries(
                    delivery_id, outbox_id, event_type, task_id, approval_id,
                    target_key, status, attempts, next_attempt_at,
                    last_status, last_error, created_at, updated_at, sent_at
                ) VALUES ('ntf-pending', 9001, 'ApprovalOpened', 'task-x',
                          'appr-x', 'sha256:aaa', 'PENDING', 0,
                          '2020-01-01T00:00:00Z', NULL, NULL,
                          '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', NULL)
                """
            )
            conn.execute(
                """
                INSERT INTO notification_deliveries(
                    delivery_id, outbox_id, event_type, task_id, approval_id,
                    target_key, status, attempts, next_attempt_at,
                    last_status, last_error, created_at, updated_at, sent_at
                ) VALUES ('ntf-retry', 9002, 'ApprovalOpened', 'task-x',
                          'appr-x', 'sha256:bbb', 'RETRY', 1,
                          '2999-01-01T00:00:00Z', 500, 'http 500',
                          '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', NULL)
                """
            )
            conn.execute(
                """
                INSERT INTO notification_deliveries(
                    delivery_id, outbox_id, event_type, task_id, approval_id,
                    target_key, status, attempts, next_attempt_at,
                    last_status, last_error, created_at, updated_at, sent_at
                ) VALUES ('ntf-failed', 9003, 'ApprovalOpened', 'task-x',
                          'appr-x', 'sha256:ccc', 'FAILED', 5, NULL,
                          404, 'http 404',
                          '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', NULL)
                """
            )
            conn.commit()
        finally:
            conn.close()
        expected_cursor = max(
            row["outbox_id"]
            for row in self.rows(db_path, "SELECT outbox_id FROM outbox")
        )
        report = status_report(
            self.notify_config(
                db_path,
                url=server.url,
                secret="SECRET_SIGNING_MARKER",
            ),
            now=datetime(2026, 12, 22, 9, 2, tzinfo=timezone.utc),
        )
        self.assertEqual(
            report,
            {
                "schemaVersion": "1",
                "enabled": True,
                "dbReady": True,
                "cursor": expected_cursor,
                "deliveries": {
                    "total": 5,
                    "pending": 1,
                    "retry": 1,
                    "sent": 2,
                    "failed": 1,
                    "due": 1,
                },
            },
        )
        report_text = json.dumps(report)
        for marker in (
            "WEBHOOK_URL_MARKER",
            "SECRET_SIGNING_MARKER",
            "sha256:aaa",
            "sha256:bbb",
            "sha256:ccc",
            server.url,
        ):
            self.assertNotIn(marker, report_text)
        # Read-only status: row counts unchanged after report.
        before = self.rows(
            db_path,
            "SELECT COUNT(*) AS count FROM notification_deliveries",
        )[0]["count"]
        status_report(
            self.notify_config(db_path, url=server.url),
        )
        after = self.rows(
            db_path,
            "SELECT COUNT(*) AS count FROM notification_deliveries",
        )[0]["count"]
        self.assertEqual(before, after)

        # CLI --status: one-line JSON, exit 0, no URL/secret/target leaks.
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "services.coordinator.notifier",
                "--status",
                "--db",
                str(db_path),
            ],
            cwd=ROOT,
            env=cli_env(
                AC_NOTIFY_WEBHOOK_URL=server.url,
                AC_NOTIFY_SECRET="SECRET_SIGNING_MARKER",
            ),
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        cli_report = json.loads(lines[0])
        self.assertEqual(cli_report["dbReady"], True)
        self.assertEqual(cli_report["enabled"], True)
        self.assertEqual(cli_report["deliveries"]["total"], 5)
        self.assertEqual(cli_report["deliveries"]["due"], 1)
        self.assertEqual(cli_report["cursor"], expected_cursor)
        combined = result.stdout + result.stderr
        for marker in (
            "WEBHOOK_URL_MARKER",
            "SECRET_SIGNING_MARKER",
            "sha256:aaa",
            server.url,
        ):
            self.assertNotIn(marker, combined)
        # Disabled status works without URL and preserves counts.
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "services.coordinator.notifier",
                "--status",
                "--db",
                str(db_path),
            ],
            cwd=ROOT,
            env=cli_env(AC_NOTIFY_WEBHOOK_URL=""),
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        disabled_report = json.loads(
            [line for line in result.stdout.splitlines() if line.strip()][0]
        )
        self.assertFalse(disabled_report["enabled"])
        self.assertEqual(disabled_report["deliveries"]["total"], 5)

    def test_status_cli_missing_db_and_invalid_config_safe(self):
        missing = Path(self.tmp.name) / "missing.sqlite"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "services.coordinator.notifier",
                "--status",
                "--db",
                str(missing),
            ],
            cwd=ROOT,
            env=cli_env(
                AC_NOTIFY_WEBHOOK_URL="http://127.0.0.1:9/WEBHOOK_URL_MARKER",
                AC_NOTIFY_SECRET="SECRET_SIGNING_MARKER",
            ),
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 2)
        self.assertFalse(missing.exists())
        report = json.loads(
            [line for line in result.stdout.splitlines() if line.strip()][0]
        )
        self.assertFalse(report["dbReady"])
        self.assertEqual(report["deliveries"]["total"], 0)
        combined = result.stdout + result.stderr
        self.assertNotIn("WEBHOOK_URL_MARKER", combined)
        self.assertNotIn("SECRET_SIGNING_MARKER", combined)
        # Invalid config never echoes URL/secret and exits 2.
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "services.coordinator.notifier",
                "--once",
                "--db",
                str(missing),
            ],
            cwd=ROOT,
            env=cli_env(
                AC_NOTIFY_WEBHOOK_URL="ftp://host/WEBHOOK_URL_MARKER",
                AC_NOTIFY_SECRET="SECRET_SIGNING_MARKER",
            ),
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 2)
        combined = result.stdout + result.stderr
        self.assertIn("configuration error", combined)
        self.assertNotIn("WEBHOOK_URL_MARKER", combined)
        self.assertNotIn("SECRET_SIGNING_MARKER", combined)

    def test_once_loop_backfill_and_disabled_cli_real_http(self):
        # --once: first run initializes cursor; second delivers one new event.
        store, service, app, db_path = self.new_stack()
        server = self.new_server()
        opened = self.open_approval(service, app)
        env = cli_env(
            AC_NOTIFY_WEBHOOK_URL=server.url,
            AC_NOTIFY_SECRET="SECRET_SIGNING_MARKER",
            AC_NOTIFY_PUBLIC_URL="https://web.example/",
            AC_NOTIFY_POLL_SECONDS="0.05",
            AC_NOTIFY_TIMEOUT_SECONDS="1",
            AC_NOTIFY_BACKOFF_SECONDS="0",
        )
        first = subprocess.run(
            [
                sys.executable,
                "-m",
                "services.coordinator.notifier",
                "--once",
                "--db",
                str(db_path),
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(server.requests, [])
        self.assertNotIn("WEBHOOK_URL_MARKER", first.stderr)
        self.assertNotIn("SECRET_SIGNING_MARKER", first.stderr)
        self.decide(app, opened)
        second = subprocess.run(
            [
                sys.executable,
                "-m",
                "services.coordinator.notifier",
                "--once",
                "--db",
                str(db_path),
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(len(server.requests), 1)
        self.assertEqual(
            server.requests[0]["json"]["event"],
            "ApprovalDecided",
        )
        self.assertNotIn("WEBHOOK_URL_MARKER", second.stderr)
        self.assertNotIn("SECRET_SIGNING_MARKER", second.stderr)
        # --backfill delivers an event created before the first run.
        store2, service2, app2, db_path2 = self.new_stack()
        server2 = self.new_server()
        opened2 = self.open_approval(service2, app2)
        backfill = subprocess.run(
            [
                sys.executable,
                "-m",
                "services.coordinator.notifier",
                "--once",
                "--backfill",
                "--db",
                str(db_path2),
            ],
            cwd=ROOT,
            env=cli_env(
                AC_NOTIFY_WEBHOOK_URL=server2.url,
                AC_NOTIFY_EVENTS="ApprovalOpened",
                AC_NOTIFY_BACKOFF_SECONDS="0",
            ),
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(backfill.returncode, 0, backfill.stderr)
        self.assertEqual(len(server2.requests), 1)
        self.assertEqual(
            server2.requests[0]["json"]["event"],
            "ApprovalOpened",
        )
        self.assertEqual(
            server2.requests[0]["json"]["taskId"],
            opened2["taskId"],
        )
        # AC_NOTIFY_BACKFILL=1 env has the same effect without the flag.
        store_env, service_env, app_env, db_env = self.new_stack()
        server_env = self.new_server()
        self.open_approval(service_env, app_env)
        env_backfill = subprocess.run(
            [
                sys.executable,
                "-m",
                "services.coordinator.notifier",
                "--once",
                "--db",
                str(db_env),
            ],
            cwd=ROOT,
            env=cli_env(
                AC_NOTIFY_WEBHOOK_URL=server_env.url,
                AC_NOTIFY_EVENTS="ApprovalOpened",
                AC_NOTIFY_BACKFILL="1",
                AC_NOTIFY_BACKOFF_SECONDS="0",
            ),
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(env_backfill.returncode, 0, env_backfill.stderr)
        self.assertEqual(len(server_env.requests), 1)
        self.assertEqual(
            server_env.requests[0]["json"]["event"],
            "ApprovalOpened",
        )
        # Disabled (empty URL): exit 0, no DB access/creation, no HTTP.
        store3, _, _, db_path3 = self.new_stack()
        server3 = self.new_server()
        disabled = subprocess.run(
            [
                sys.executable,
                "-m",
                "services.coordinator.notifier",
                "--once",
                "--db",
                str(db_path3),
            ],
            cwd=ROOT,
            env=cli_env(AC_NOTIFY_WEBHOOK_URL=""),
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(disabled.returncode, 0, disabled.stderr)
        self.assertIn("disabled", disabled.stderr.lower())
        self.assertEqual(server3.requests, [])
        disabled_loop_config = load_config(
            {"AC_NOTIFY_WEBHOOK_URL": ""},
            db=str(db_path3),
        )
        self.assertEqual(
            run_loop(disabled_loop_config, max_cycles=2),
            0,
        )
        self.assertEqual(server3.requests, [])
        self.assertEqual(
            self.rows(
                db_path3,
                "SELECT COUNT(*) AS count FROM notification_deliveries",
            )[0]["count"],
            0,
        )

        # --loop delivers events created after startup and stops cleanly on
        # SIGTERM (exit 0).
        store4, service4, app4, db_path4 = self.new_stack()
        server4 = self.new_server()
        env4 = cli_env(
            AC_NOTIFY_WEBHOOK_URL=server4.url,
            AC_NOTIFY_SECRET="SECRET_SIGNING_MARKER",
            AC_NOTIFY_PUBLIC_URL="https://web.example/",
            AC_NOTIFY_POLL_SECONDS="0.05",
            AC_NOTIFY_TIMEOUT_SECONDS="1",
            AC_NOTIFY_BACKOFF_SECONDS="0",
        )
        subprocess.run(
            [
                sys.executable,
                "-m",
                "services.coordinator.notifier",
                "--once",
                "--db",
                str(db_path4),
            ],
            cwd=ROOT,
            env=env4,
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        )
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "services.coordinator.notifier",
                "--loop",
                "--db",
                str(db_path4),
            ],
            cwd=ROOT,
            env=env4,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            time.sleep(0.35)
            opened4 = self.open_approval(service4, app4)
            self.decide(app4, opened4)
            self.assertTrue(
                server4.wait_for(2, timeout=8),
                "loop did not deliver approval events",
            )
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGTERM)
            try:
                stdout, stderr = process.communicate(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                stdout, stderr = process.communicate(timeout=5)
        self.assertEqual(process.returncode, 0, stderr)
        events = [request["json"]["event"] for request in server4.requests]
        self.assertEqual(events, ["ApprovalOpened", "ApprovalDecided"])
        for marker in (
            "WEBHOOK_URL_MARKER",
            "SECRET_SIGNING_MARKER",
            "traceback",
        ):
            self.assertNotIn(marker.lower(), (stdout + stderr).lower())


class NotifierMigrationTests(NotifierTestBase):
    def test_migration_016_tables_columns_constraints_and_upgrade(self):
        store, _, _, db_path = self.new_stack()
        tables = {
            row["name"]
            for row in self.rows(
                db_path,
                "SELECT name FROM sqlite_master WHERE type = 'table'",
            )
        }
        self.assertIn("notification_deliveries", tables)
        self.assertIn("notification_state", tables)
        columns = {
            row["name"]
            for row in self.rows(
                db_path, "PRAGMA table_info(notification_deliveries)"
            )
        }
        for column in (
            "delivery_id",
            "outbox_id",
            "event_type",
            "task_id",
            "approval_id",
            "target_key",
            "status",
            "attempts",
            "next_attempt_at",
            "last_status",
            "last_error",
            "created_at",
            "updated_at",
            "sent_at",
        ):
            self.assertIn(column, columns)
        state_columns = {
            row["name"]
            for row in self.rows(db_path, "PRAGMA table_info(notification_state)")
        }
        self.assertEqual(state_columns, {"key", "value", "updated_at"})
        self.assertEqual(
            self.rows(
                db_path,
                "SELECT version FROM schema_migrations WHERE version = 16",
            )[0]["version"],
            16,
        )
        indexes = {
            row["name"]
            for row in self.rows(
                db_path, "PRAGMA index_list(notification_deliveries)"
            )
        }
        self.assertTrue(any("notification_deliveries" in name for name in indexes))
        # Unique (outbox_id, target_key).
        conn = sqlite3.connect(str(db_path))
        try:
            insert = """
                INSERT INTO notification_deliveries(
                    delivery_id, outbox_id, event_type, target_key, status,
                    attempts, created_at, updated_at
                ) VALUES (?, ?, 'ApprovalOpened', ?, 'PENDING', 0,
                          '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
            """
            conn.execute(insert, ("ntf-1", 1, "sha256:one"))
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(insert, ("ntf-2", 1, "sha256:one"))
            conn.execute(insert, ("ntf-2", 1, "sha256:two"))
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    """
                    INSERT INTO notification_deliveries(
                        delivery_id, outbox_id, event_type, target_key,
                        status, attempts, created_at, updated_at
                    ) VALUES ('ntf-bad', 4, 'ApprovalOpened', 'sha256:x',
                              'BOGUS', 0, '2026-01-01T00:00:00Z',
                              '2026-01-01T00:00:00Z')
                    """
                )
            conn.commit()
        finally:
            conn.close()
        # Upgrade a pre-016 (001-015) database with existing data.
        old_path = Path(self.tmp.name) / "old.sqlite"
        migrations = Path(__file__).resolve().parents[1] / "migrations"
        conn = sqlite3.connect(str(old_path))
        try:
            conn.execute(
                "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            for index in range(1, 16):
                migration = next(migrations.glob(f"{index:03d}_*.sql"))
                conn.executescript(migration.read_text())
                conn.execute(
                    "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                    (index, "2026-01-01T00:00:00Z"),
                )
            conn.execute(
                """
                INSERT INTO outbox(
                    aggregate_type, aggregate_id, event_type, payload_json,
                    status, created_at
                ) VALUES ('task', 'old-task', 'TaskCreated', '{}',
                          'PENDING', '2026-01-01T00:00:00Z')
                """
            )
            conn.commit()
        finally:
            conn.close()
        upgraded = SqliteStore(str(old_path))
        self.addCleanup(upgraded.close)
        upgraded_tables = {
            row["name"]
            for row in self.rows(
                old_path,
                "SELECT name FROM sqlite_master WHERE type = 'table'",
            )
        }
        self.assertIn("notification_deliveries", upgraded_tables)
        self.assertIn("notification_state", upgraded_tables)
        self.assertEqual(
            self.rows(
                old_path,
                "SELECT COUNT(*) AS count FROM outbox WHERE aggregate_id = 'old-task'",
            )[0]["count"],
            1,
        )
        self.assertEqual(
            self.rows(
                old_path,
                "SELECT version FROM schema_migrations WHERE version = 16",
            )[0]["version"],
            16,
        )


class QuorumNotifierTests(NotifierTestBase):
    def _quorum_approval(self, service, app):
        body = copy.deepcopy(p2_request())
        body["clientTaskId"] = self.next_key("quorum-notify-client")
        body["approvalPolicy"] = {
            "makerChecker": True,
            "requiredApprovals": 2,
        }
        status, created = app.handle(
            "POST",
            "/v1/tasks",
            {"X-Actor": "actor:U7", "Idempotency-Key": self.next_key("create")},
            json.dumps(body).encode(),
        )
        self.assertEqual(status, 201, created)
        claim = self.claim_and_hold(app, created)
        expires_at = "2026-12-22T09:15:00Z"
        approval = service.open_approval(
            run_id=claim["runId"],
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=correction_bound_facts(
                claim["runId"],
                task_id=created["taskId"],
                expires_at=expires_at,
            ),
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at=expires_at,
            idempotency_key=self.next_key("open"),
        )
        return {
            "taskId": created["taskId"],
            "approval": approval,
        }

    def _decide_quorum(
        self,
        app,
        approval: dict[str, Any],
        *,
        actor: str,
        expected_approval_rev: str,
        key: str,
    ):
        status, decision = app.handle(
            "POST",
            f"/v1/approvals/{approval['approvalId']}/decisions",
            {
                "X-Actor": actor,
                "Idempotency-Key": key,
            },
            json.dumps(
                {
                    "choice": "CORRECT",
                    "expectedTaskRev": "5",
                    "expectedApprovalRev": expected_approval_rev,
                    "boundDigest": approval["boundDigest"],
                    "reason": "QUORUM_NOTIFY_REASON_MARKER",
                }
            ).encode(),
        )
        self.assertEqual(status, 200, decision)
        return decision

    def test_quorum_opened_recorded_decided_payloads_and_titles(self):
        store, service, app, db_path = self.new_stack()
        server = self.new_server()
        # Initialize cursor before events.
        self.run_notifier(server, db_path)
        self.assertEqual(server.requests, [])
        opened = self._quorum_approval(service, app)
        approval = opened["approval"]
        events = "ApprovalOpened,ApprovalDecided,ApprovalDecisionRecorded"
        t0 = datetime(2026, 12, 22, 9, 1, tzinfo=timezone.utc)
        _, summary, _, _ = self.run_notifier(
            server,
            db_path,
            now=t0,
            events=events,
        )
        self.assertEqual(summary["sent"], 1)
        opened_payload = server.requests[0]["json"]
        self.assertEqual(opened_payload["event"], "ApprovalOpened")
        self.assertEqual(
            opened_payload["title"],
            "Approval required: CORRECTION (2 approvals)",
        )
        self.assertEqual(opened_payload["requiredApprovals"], 2)
        self.assertEqual(opened_payload["decisionCount"], 0)
        self.assertEqual(opened_payload["approvalsRemaining"], 2)
        self.assertIn("Approvals required: 2", opened_payload["text"])
        self.assertIn("Progress: 0/2", opened_payload["text"])
        self.assertEqual(
            opened_payload["deepLink"],
            f"https://web.example/?task={opened['taskId']}"
            f"&approval={approval['approvalId']}",
        )

        partial = self._decide_quorum(
            app,
            approval,
            actor="actor:U8",
            expected_approval_rev="1",
            key="quorum-notify-partial",
        )
        self.assertEqual(partial["approvalState"], "PENDING")
        _, summary, _, _ = self.run_notifier(
            server,
            db_path,
            now=t0 + timedelta(seconds=1),
            events=events,
        )
        self.assertEqual(summary["sent"], 1)
        recorded = server.requests[1]["json"]
        self.assertEqual(recorded["event"], "ApprovalDecisionRecorded")
        self.assertEqual(
            recorded["title"],
            "Approval decision recorded: CORRECTION",
        )
        self.assertEqual(recorded["actor"], "actor:U8")
        self.assertEqual(recorded["choice"], "CORRECT")
        self.assertEqual(recorded["requiredApprovals"], 2)
        self.assertEqual(recorded["decisionCount"], 1)
        self.assertEqual(recorded["approvalsRemaining"], 1)
        self.assertEqual(recorded["decisionId"], partial["decisionId"])
        self.assertIn("Recorded by: actor:U8", recorded["text"])
        self.assertIn("Choice: CORRECT", recorded["text"])
        self.assertIn("Approvals required: 2", recorded["text"])
        self.assertIn("Progress: 1/2", recorded["text"])
        self.assertNotIn("reason", recorded)
        self.assertNotIn(
            "QUORUM_NOTIFY_REASON_MARKER",
            server.requests[1]["raw"].decode("utf-8"),
        )
        self.assertNotIn(
            "QUORUM_NOTIFY_REASON_MARKER",
            opened_payload["text"],
        )

        final = self._decide_quorum(
            app,
            approval,
            actor="actor:U9",
            expected_approval_rev="2",
            key="quorum-notify-final",
        )
        self.assertEqual(final["approvalState"], "DECIDED")
        _, summary, _, _ = self.run_notifier(
            server,
            db_path,
            now=t0 + timedelta(seconds=2),
            events=events,
        )
        self.assertEqual(summary["sent"], 1)
        decided = server.requests[2]["json"]
        self.assertEqual(decided["event"], "ApprovalDecided")
        self.assertEqual(
            decided["title"],
            "Approval decided: CORRECTION (2 approvals)",
        )
        self.assertEqual(decided["actor"], "actor:U9")
        self.assertEqual(decided["choice"], "CORRECT")
        self.assertEqual(decided["requiredApprovals"], 2)
        self.assertEqual(decided["decisionCount"], 2)
        self.assertEqual(decided["approvalsRemaining"], 0)
        self.assertIn("Approvals required: 2", decided["text"])
        self.assertIn("Progress: 2/2", decided["text"])
        self.assertIn("Decided by: actor:U9", decided["text"])
        self.assertNotIn("reason", decided)
        self.assertNotIn(
            "QUORUM_NOTIFY_REASON_MARKER",
            server.requests[2]["raw"].decode("utf-8"),
        )
        # Default event allowlist remains ApprovalOpened,ApprovalDecided and
        # ApprovalDecisionRecorded is explicitly allowed.
        self.assertIn("ApprovalDecisionRecorded", ALLOWED_EVENTS)
        self.assertEqual(
            DEFAULT_EVENTS,
            ("ApprovalOpened", "ApprovalDecided"),
        )


if __name__ == "__main__":
    unittest.main()
