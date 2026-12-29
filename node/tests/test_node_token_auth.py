"""Node protocol token tests (AC_NODE_TOKEN / X-Node-Token).

The coordinator protects its node-facing protocol when AC_NODE_TOKEN is
configured. These tests cover header placement, env/CLI wiring, rejection and
no-side-effect behavior, and the node-runner flow against a real local
CoordinatorApp behind a token guard that mirrors the coordinator contract.
"""

from __future__ import annotations

import contextlib
import http.server
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from node.adapters.sync import CoordinatorHttpClient
from node.adapters.sync.http import (
    NODE_TOKEN_ENV,
    NODE_TOKEN_FILE_ENV,
    NODE_TOKEN_HEADER,
    CoordinatorHttpError,
    resolve_node_token,
)
from node.core.application.verifier import AssertionSpec
from node.core.ports.harness import HarnessGuardProfile, HarnessResult
from node.runner import NodeRunner
from node.runner import build_parser
from node.runner import main as runner_main
from node.storage.sqlite.store import LocalNodeStore
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import (
    goal_with_acceptance_refs,
    make_service,
    p2_request,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
NODE_TOKEN = "node-token-secret-123"

_STRICT_NODE_ROUTES = (
    ("PUT", re.compile(r"^/v1/nodes/[^/]+/heartbeat$")),
    ("GET", re.compile(r"^/v1/nodes/[^/]+/commands$")),
    ("POST", re.compile(r"^/v1/commands/[^/]+/claim$")),
    ("POST", re.compile(r"^/v1/commands/[^/]+/receipts$")),
    ("POST", re.compile(r"^/v1/commands/[^/]+/consume$")),
    ("POST", re.compile(r"^/v1/runs/[^/]+/approvals$")),
    ("POST", re.compile(r"^/v1/runs/[^/]+/events$")),
    ("POST", re.compile(r"^/v1/runs/[^/]+/bundles$")),
)
_SHARED_NODE_ROUTES = (
    ("GET", re.compile(r"^/v1/tasks/[^/]+$")),
    ("GET", re.compile(r"^/v1/tasks/[^/]+/events$")),
    ("GET", re.compile(r"^/v1/approvals/[^/]+$")),
    ("GET", re.compile(r"^/v1/commands/[^/]+$")),
    ("POST", re.compile(r"^/v1/tasks/[^/]+/hold$")),
)


def _route_matches(
    method: str,
    path: str,
    patterns: tuple[tuple[str, re.Pattern[str]], ...],
) -> bool:
    return any(
        method == expected_method and pattern.match(path)
        for expected_method, pattern in patterns
    )


class RecordingCoordinatorApp:
    """Delegate to the real CoordinatorApp while recording request headers."""

    def __init__(self, app: CoordinatorApp):
        self.app = app
        self.requests: list[dict] = []

    def handle(
        self,
        method: str,
        path: str,
        headers: dict[str, str],
        body: bytes = b"",
    ) -> tuple[int, dict]:
        normalized = {str(key).lower(): str(value) for key, value in headers.items()}
        self.requests.append(
            {
                "method": method,
                "path": path.split("?", 1)[0],
                "headers": normalized,
            }
        )
        return self.app.handle(method, path, headers, body)


class _TestHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True


class _RecordingHandler(http.server.BaseHTTPRequestHandler):
    def _handle(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length:
            self.rfile.read(length)
        self.server.records.append(  # type: ignore[attr-defined]
            {
                "method": self.command,
                "path": self.path,
                "headers": {
                    key.lower(): value for key, value in self.headers.items()
                },
            }
        )
        body = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = _handle
    do_POST = _handle
    do_PUT = _handle

    def log_message(self, format: str, *args: object) -> None:
        return


class TokenFakeHarness:
    def __init__(self):
        self.kinds: list[str] = []

    def guard_profile(self):
        return HarnessGuardProfile(
            harness="codex",
            write_mode="workspace-write",
            write_capable=True,
            supported=True,
            native_policy="test token fake",
        )

    def execute(self, *, command, claim, workspace, prompt=None):
        self.kinds.append(str(command.get("kind") or ""))
        return HarnessResult(
            status="APPLIED",
            native_ref=f"token-turn-{len(self.kinds)}",
            observed_at="2026-12-23T09:00:00Z",
        )


class NodeTokenTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        (self.repo / "web").mkdir(parents=True)
        (self.repo / "web" / "index.html").write_text(
            "baseline",
            encoding="utf-8",
        )
        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)
        self.base_app = CoordinatorApp(
            self.service,
            node_token=NODE_TOKEN,
        )
        self.protected_app = RecordingCoordinatorApp(self.base_app)
        self.protected_url = self._start_server(self.protected_app)
        self.recording_server = _TestHTTPServer(
            ("127.0.0.1", 0),
            _RecordingHandler,
        )
        self.recording_server.records = []  # type: ignore[attr-defined]
        self.addCleanup(self.recording_server.server_close)
        self.addCleanup(self.recording_server.shutdown)
        threading.Thread(
            target=lambda: self.recording_server.serve_forever(
                poll_interval=0.05
            ),
            daemon=True,
        ).start()
        self.recording_url = (
            f"http://127.0.0.1:{self.recording_server.server_address[1]}"
        )

    def _start_server(self, app) -> str:
        server = create_server(app, host="127.0.0.1", port=0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.05),
            daemon=True,
        ).start()
        host, port = server.server_address[:2]
        return f"http://{host}:{port}"

    @contextlib.contextmanager
    def clean_token_env(self, **updates: str):
        with mock.patch.dict(os.environ, updates, clear=False):
            if NODE_TOKEN_ENV not in updates:
                os.environ.pop(NODE_TOKEN_ENV, None)
            yield

    def _task_payload(self) -> dict:
        payload = p2_request()
        payload["goal"] = goal_with_acceptance_refs("AC01")
        return payload

    def _user_methods(self, client: CoordinatorHttpClient) -> None:
        client.health()
        client.create_task(
            self._task_payload(),
            actor="actor:U7",
            idempotency_key="token-user-create",
        )
        client.list_tasks(project_id="P9")
        client.revise_goal(
            "task-1",
            {},
            actor="actor:U7",
            idempotency_key="token-user-revise",
        )
        client.list_nodes("P9")
        client.request_command(
            "task-1",
            expected_task_rev=1,
            run_id="run-1",
            epoch=1,
            kind="REQUEST_STOP",
            reason="test",
            actor="actor:U7",
            idempotency_key="token-user-request",
        )
        client.decide_approval(
            "approval-1",
            choice="CORRECT",
            expected_task_rev=1,
            expected_approval_rev=1,
            bound_digest="sha256:x",
            actor="actor:U7",
            idempotency_key="token-user-decide",
        )
        client.create_pairing(
            project_id="P9",
            desktop_identity="desktop-1",
            expires_in="5m",
            idempotency_key="token-user-pair",
        )
        client.confirm_pairing(
            "pairing-1",
            ticket="ticket-1",
            mobile_identity="mobile-1",
            confirmation={},
            idempotency_key="token-user-confirm",
        )
        client.revoke_device(
            "device-1",
            expected_device_rev="1",
            reason="test",
            actor="actor:U7",
            idempotency_key="token-user-revoke",
        )

    def _node_protocol_calls(self, client: CoordinatorHttpClient) -> None:
        client.get_task("task-1")
        client.heartbeat(
            "N3",
            device_version="token-test",
            capabilities=[],
            current_lease={},
            last_cursor="0",
            project_id="P9",
            harness="codex",
            capability_ref="K1",
        )
        client.pull_commands("N3", after_cursor="0", wait_seconds=0)
        client.claim_command(
            "cmd-1",
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        client.submit_receipt(
            "cmd-1",
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
        )
        client.consume_command(
            "cmd-1",
            run_id="run-1",
            epoch=1,
            observed_workspace_rev="W0",
            bound_digest="sha256:bound",
            capability_ref="K1",
            idempotency_key="token-consume",
        )
        client.open_approval(
            run_id="run-1",
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=1,
            bound_facts={},
            choices=["CORRECT"],
            expires_at="2026-12-23T10:00:00Z",
            idempotency_key="token-open-approval",
        )
        client.get_approval("approval-1")
        client.ingest_events(
            "run-1",
            epoch="1",
            stream_id="node-N3-run-1",
            events=[],
            idempotency_key="token-ingest",
        )
        client.submit_bundle(
            "run-1",
            workspace_rev="W1",
            goal_version="1",
            plan_ref="S1",
            bundle_ref="bundle-1",
            assertion_results=[],
            artifact_ref="artifact-1",
            idempotency_key="token-bundle",
        )
        client.store_context_manifest(
            "run-1",
            manifest={"goalVersion": "1"},
            command_id="cmd-1",
            idempotency_key="token-context-manifest",
        )

    def _shared_node_calls(self, client: CoordinatorHttpClient) -> None:
        client.get_task("task-1")
        client.get_command("cmd-1")
        client.get_approval("approval-1")
        client.list_context_manifests("task-1")
        client.hold_task(
            "task-1",
            expected_task_rev=1,
            reason="token hold",
            actor="actor:U7",
            idempotency_key="token-hold",
        )

    def test_resolve_node_token_semantics(self) -> None:
        with self.clean_token_env():
            self.assertIsNone(resolve_node_token(None))
            self.assertEqual(resolve_node_token(" secret "), "secret")
            with self.assertRaises(ValueError):
                resolve_node_token("")
            with self.assertRaises(ValueError):
                CoordinatorHttpClient(self.recording_url, node_token="")
            with self.assertRaises(ValueError):
                resolve_node_token("   ")
            with self.assertRaises(ValueError):
                resolve_node_token("bad\ntoken")
        with mock.patch.dict(
            os.environ,
            {NODE_TOKEN_ENV: " env-token "},
            clear=False,
        ):
            self.assertEqual(resolve_node_token(None), "env-token")
            self.assertEqual(resolve_node_token("explicit"), "explicit")
        with mock.patch.dict(os.environ, {NODE_TOKEN_ENV: ""}, clear=False):
            self.assertIsNone(resolve_node_token(None))
        with mock.patch.dict(
            os.environ,
            {NODE_TOKEN_ENV: "   "},
            clear=False,
        ):
            self.assertIsNone(resolve_node_token(None))
        with mock.patch.dict(
            os.environ,
            {NODE_TOKEN_ENV: "bad\r\ntoken"},
            clear=False,
        ):
            with self.assertRaises(ValueError):
                resolve_node_token(None)
        token_path = self.root / "node-token.txt"
        token_path.write_text(" file-token \n", encoding="utf-8")
        empty_path = self.root / "empty-token.txt"
        empty_path.write_text(" \n", encoding="utf-8")
        bad_path = self.root / "bad-token.txt"
        bad_path.write_text("line1\nline2\n", encoding="utf-8")
        missing_path = self.root / "missing-token.txt"
        with self.clean_token_env():
            self.assertEqual(
                resolve_node_token(None, token_file=token_path),
                "file-token",
            )
            self.assertEqual(
                resolve_node_token("explicit", token_file=token_path),
                "explicit",
            )
            with self.assertRaises(ValueError):
                resolve_node_token(None, token_file=missing_path)
            with self.assertRaises(ValueError):
                resolve_node_token(None, token_file=empty_path)
            with self.assertRaises(ValueError):
                resolve_node_token(None, token_file=bad_path)
            self.assertEqual(
                CoordinatorHttpClient(
                    self.recording_url,
                    node_token_file=token_path,
                ).node_token,
                "file-token",
            )
        with mock.patch.dict(
            os.environ,
            {
                NODE_TOKEN_ENV: "env-token",
                NODE_TOKEN_FILE_ENV: str(token_path),
            },
            clear=False,
        ):
            self.assertEqual(resolve_node_token(None), "env-token")
            self.assertEqual(
                resolve_node_token(None, token_file=token_path),
                "file-token",
            )
        with mock.patch.dict(
            os.environ,
            {
                NODE_TOKEN_ENV: "",
                NODE_TOKEN_FILE_ENV: str(token_path),
            },
            clear=False,
        ):
            self.assertEqual(resolve_node_token(None), "file-token")
        with mock.patch.dict(
            os.environ,
            {NODE_TOKEN_FILE_ENV: str(empty_path)},
            clear=False,
        ):
            with self.assertRaises(ValueError):
                resolve_node_token(None)

    def test_client_sends_token_only_on_node_protocol_and_shared_node_calls(
        self,
    ) -> None:
        with self.clean_token_env():
            client = CoordinatorHttpClient(
                self.recording_url,
                node_id="N3",
                node_token=NODE_TOKEN,
            )
            self._user_methods(client)
            self._node_protocol_calls(client)
            self._shared_node_calls(client)
        records = self.recording_server.records
        token_headers = [
            record["headers"].get(NODE_TOKEN_HEADER.lower())
            for record in records
        ]
        node_headers = [
            record["headers"].get("x-node-id")
            for record in records
        ]
        self.assertTrue(all(record["method"] for record in records))
        # First 10 calls are the user-only methods.
        self.assertEqual(len(token_headers), 10 + 11 + 5)
        self.assertEqual(token_headers[:10], [None] * 10)
        self.assertEqual(node_headers[:10], [None] * 10)
        self.assertEqual(
            token_headers[10:26],
            [NODE_TOKEN] * 16,
        )
        self.assertEqual(node_headers[10:26], ["N3"] * 16)
        # No node header ever appears on health or other user endpoints.
        for record in records[:10]:
            self.assertNotIn(
                NODE_TOKEN_HEADER.lower(),
                record["headers"],
            )
            self.assertNotIn("x-node-id", record["headers"])
        # A token-only node client (no node_id) sends the token on node-origin
        # shared calls; the coordinator derives the node from the token.
        with self.clean_token_env():
            token_only = CoordinatorHttpClient(
                self.recording_url,
                node_token=NODE_TOKEN,
            )
            token_only.health()
            token_only.get_task("task-1")
            token_only.get_command("cmd-1")
            token_only.get_approval("approval-1")
            token_only.list_context_manifests("task-1")
            token_only.hold_task(
                "task-1",
                expected_task_rev=1,
                actor="actor:U7",
                idempotency_key="user-style-hold",
            )
        token_only_records = self.recording_server.records[-6:]
        self.assertNotIn(
            NODE_TOKEN_HEADER.lower(),
            token_only_records[0]["headers"],
        )
        for record in token_only_records[1:]:
            self.assertEqual(
                record["headers"].get(NODE_TOKEN_HEADER.lower()),
                NODE_TOKEN,
            )
        for record in token_only_records:
            self.assertNotIn("x-node-id", record["headers"])
        # A plain user client (no token, no node_id) sends neither node header.
        with self.clean_token_env():
            plain_user = CoordinatorHttpClient(self.recording_url)
            plain_user.health()
            plain_user.get_task("task-1")
            plain_user.get_command("cmd-1")
            plain_user.get_approval("approval-1")
            plain_user.list_context_manifests("task-1")
            plain_user.hold_task(
                "task-1",
                expected_task_rev=1,
                actor="actor:U7",
                idempotency_key="plain-user-hold",
            )
        for record in self.recording_server.records[-6:]:
            self.assertNotIn(
                NODE_TOKEN_HEADER.lower(),
                record["headers"],
                record,
            )
            self.assertNotIn("x-node-id", record["headers"], record)

    def test_client_reads_env_and_explicit_token_overrides_env(self) -> None:
        with mock.patch.dict(
            os.environ,
            {NODE_TOKEN_ENV: "env-token"},
            clear=False,
        ):
            env_client = CoordinatorHttpClient(
                self.recording_url,
                node_id="N3",
            )
            env_client.heartbeat(
                "N3",
                device_version="v",
                capabilities=[],
                current_lease={},
                last_cursor="0",
            )
            explicit_client = CoordinatorHttpClient(
                self.recording_url,
                node_id="N3",
                node_token="explicit-token",
            )
            explicit_client.heartbeat(
                "N3",
                device_version="v",
                capabilities=[],
                current_lease={},
                last_cursor="0",
            )
        records = self.recording_server.records
        self.assertEqual(len(records), 2)
        self.assertEqual(
            records[0]["headers"][NODE_TOKEN_HEADER.lower()],
            "env-token",
        )
        self.assertEqual(
            records[1]["headers"][NODE_TOKEN_HEADER.lower()],
            "explicit-token",
        )

    def test_missing_and_wrong_tokens_rejected_without_side_effects(self) -> None:
        with self.clean_token_env():
            missing = CoordinatorHttpClient(
                self.protected_url,
                node_id="N3",
            )
            with self.assertRaises(CoordinatorHttpError) as missing_error:
                missing.heartbeat(
                    "N3",
                    device_version="v",
                    capabilities=[],
                    current_lease={},
                    last_cursor="0",
                    project_id="P9",
                    harness="codex",
                    capability_ref="K1",
                )
            self.assertEqual(missing_error.exception.status, 401)
            self.assertEqual(
                missing_error.exception.code,
                "NODE_UNAUTHENTICATED",
            )
            wrong = CoordinatorHttpClient(
                self.protected_url,
                node_id="N3",
                node_token="wrong-token",
            )
            with self.assertRaises(CoordinatorHttpError) as wrong_error:
                wrong.heartbeat(
                    "N3",
                    device_version="v",
                    capabilities=[],
                    current_lease={},
                    last_cursor="0",
                    project_id="P9",
                    harness="codex",
                    capability_ref="K1",
                )
            self.assertEqual(wrong_error.exception.status, 403)
            self.assertEqual(wrong_error.exception.code, "NODE_FORBIDDEN")
        self.assertEqual(self.service.list_nodes("P9"), [])
        self.assertEqual(len(self.protected_app.requests), 2)

        with self.clean_token_env():
            valid = CoordinatorHttpClient(
                self.protected_url,
                node_token=NODE_TOKEN,
            )
            heartbeat = valid.heartbeat(
                "N3",
                device_version="v",
                capabilities=[],
                current_lease={},
                last_cursor="0",
                project_id="P9",
                harness="codex",
                capability_ref="K1",
            )
        self.assertIn("serverTime", heartbeat)
        nodes = self.service.list_nodes("P9")
        self.assertEqual([node["nodeId"] for node in nodes], ["N3"])
        last = self.protected_app.requests[-1]
        self.assertEqual(last["method"], "PUT")
        self.assertTrue(last["path"].endswith("/v1/nodes/N3/heartbeat"))
        self.assertEqual(
            last["headers"][NODE_TOKEN_HEADER.lower()],
            NODE_TOKEN,
        )

    def test_shared_reads_and_hold_require_token_only_for_node_marked_calls(
        self,
    ) -> None:
        with self.clean_token_env():
            user = CoordinatorHttpClient(self.protected_url)
            user.create_task(
                self._task_payload(),
                actor="actor:U7",
                idempotency_key="token-shared-create",
            )
            self.assertEqual(user.get_task("task-1")["taskId"], "task-1")
            self.assertEqual(user.get_command("cmd-1")["commandId"], "cmd-1")
            self.assertEqual(
                user.list_context_manifests("task-1")["items"],
                [],
            )
            missing = CoordinatorHttpClient(
                self.protected_url,
                node_id="N3",
            )
            for call in (
                lambda: missing.get_task("task-1"),
                lambda: missing.get_command("cmd-1"),
                lambda: missing.get_approval("approval-1"),
                lambda: missing.list_context_manifests("task-1"),
                lambda: missing.hold_task(
                    "task-1",
                    expected_task_rev=1,
                    actor="actor:U7",
                    idempotency_key="token-shared-hold-missing",
                ),
            ):
                with self.assertRaises(CoordinatorHttpError) as caught:
                    call()
                self.assertEqual(caught.exception.status, 401)
                self.assertEqual(
                    caught.exception.code,
                    "NODE_UNAUTHENTICATED",
                )
            wrong = CoordinatorHttpClient(
                self.protected_url,
                node_id="N3",
                node_token="wrong",
            )
            with self.assertRaises(CoordinatorHttpError) as caught:
                wrong.get_task("task-1")
            self.assertEqual(caught.exception.status, 403)
            self.assertEqual(caught.exception.code, "NODE_FORBIDDEN")
            valid = CoordinatorHttpClient(
                self.protected_url,
                node_id="N3",
                node_token=NODE_TOKEN,
            )
            self.assertEqual(valid.get_task("task-1")["taskId"], "task-1")
            self.assertEqual(valid.get_command("cmd-1")["commandId"], "cmd-1")
            self.assertEqual(
                valid.list_context_manifests("task-1")["items"],
                [],
            )
            # Creating a task cannot register its requested worker as online.
            self.assertEqual(valid.list_nodes("P9")["nodes"], [])
            valid.heartbeat(
                "N3", device_version="v", capabilities=[], current_lease={},
                last_cursor="0", project_id="P9", harness="codex", capability_ref="K1",
            )
            nodes = valid.list_nodes("P9")
            self.assertEqual([node["nodeId"] for node in nodes["nodes"]], ["N3"])
            with self.assertRaises(CoordinatorHttpError) as caught:
                valid.get_approval("approval-1")
            self.assertEqual(caught.exception.status, 404)
        shared_user_paths = {
            "/v1/tasks/task-1",
            "/v1/commands/cmd-1",
            "/v1/tasks/task-1/context-manifests",
        }
        user_style = [
            request
            for request in self.protected_app.requests
            if request["path"] in shared_user_paths
            and "x-node-id" not in request["headers"]
        ]
        self.assertGreaterEqual(len(user_style), 2)
        for request in user_style:
            self.assertNotIn(
                NODE_TOKEN_HEADER.lower(),
                request["headers"],
                request,
            )
        node_style = [
            request
            for request in self.protected_app.requests
            if request["path"] in shared_user_paths
            and request["headers"].get("x-node-id") == "N3"
            and request["headers"].get(NODE_TOKEN_HEADER.lower())
            == NODE_TOKEN
        ]
        self.assertGreaterEqual(len(node_style), 2)
        self.assertEqual(
            self.protected_app.requests[0]["headers"].get("x-node-id"),
            None,
        )

    def test_client_accepts_any_token_from_coordinator_token_list(self) -> None:
        rotation_app = RecordingCoordinatorApp(
            CoordinatorApp(self.service, node_token="token-a, token-b")
        )
        rotation_url = self._start_server(rotation_app)
        with self.clean_token_env():
            for token in ("token-a", "token-b"):
                client = CoordinatorHttpClient(rotation_url, node_token=token)
                heartbeat = client.heartbeat(
                    "N3",
                    device_version="v",
                    capabilities=[],
                    current_lease={},
                    last_cursor="0",
                )
                self.assertIn("serverTime", heartbeat)
            wrong = CoordinatorHttpClient(
                rotation_url,
                node_token="token-c",
            )
            with self.assertRaises(CoordinatorHttpError) as caught:
                wrong.heartbeat(
                    "N3",
                    device_version="v",
                    capabilities=[],
                    current_lease={},
                    last_cursor="0",
                )
            self.assertEqual(caught.exception.status, 403)
            self.assertEqual(caught.exception.code, "NODE_FORBIDDEN")

    def test_runner_flow_works_with_token_and_user_decisions_unaffected(
        self,
    ) -> None:
        with self.clean_token_env():
            user = CoordinatorHttpClient(self.protected_url)
            user.create_task(
                self._task_payload(),
                actor="actor:U7",
                idempotency_key="token-runner-create",
            )
            node_client = CoordinatorHttpClient(
                self.protected_url,
                node_id="N3",
                node_token=NODE_TOKEN,
            )
            harness = TokenFakeHarness()
            local_store = LocalNodeStore(":memory:")
            self.addCleanup(local_store.close)
            runner = NodeRunner(
                coordinator=node_client,
                node_id="N3",
                capability_ref="K1",
                workspace_source=str(self.repo),
                workspace_root=str(self.root / "token-workspaces"),
                store=local_store,
                harness=harness,
                assertion_specs=[
                    AssertionSpec("AC01", "file_exists", path="web/index.html")
                ],
                clock=self.clock.now,
                poll_seconds=0,
                project_id="P9",
                harness_name="codex",
            )
            self.addCleanup(runner.close)

            runner.step()
            task = self.service.get_task("task-1")
            self.assertEqual(task["phase"], "WAITING_DECISION")
            correction = task["approvals"][0]
            user.decide_approval(
                approval_id=correction["approvalId"],
                choice="CORRECT",
                expected_task_rev=int(correction["taskRev"]),
                expected_approval_rev=int(correction["approvalRev"]),
                bound_digest=correction["boundDigest"],
                actor="actor:U7",
                idempotency_key="token-correct",
            )
            runner.step()
            task = self.service.get_task("task-1")
            self.assertEqual(task["phase"], "AWAITING_ACCEPTANCE")
            self.assertEqual(harness.kinds, ["START_RUN", "CORRECT"])
            final_approval = next(
                approval
                for approval in task["approvals"]
                if approval["kind"] == "FINAL"
            )
            user.decide_approval(
                approval_id=final_approval["approvalId"],
                choice="ACCEPT",
                expected_task_rev=int(final_approval["taskRev"]),
                expected_approval_rev=int(final_approval["approvalRev"]),
                bound_digest=final_approval["boundDigest"],
                actor="actor:U7",
                idempotency_key="token-accept",
            )
            self.assertEqual(self.service.get_task("task-1")["phase"], "DONE")
            runner.step()
            self.assertEqual(local_store.get_current_lease(), {})

        requests = self.protected_app.requests
        node_requests = [
            request
            for request in requests
            if _route_matches(
                request["method"],
                request["path"],
                _STRICT_NODE_ROUTES,
            )
            or (
                _route_matches(
                    request["method"],
                    request["path"],
                    _SHARED_NODE_ROUTES,
                )
                and "x-node-id" in request["headers"]
            )
        ]
        self.assertTrue(node_requests)
        for request in node_requests:
            self.assertEqual(
                request["headers"].get(NODE_TOKEN_HEADER.lower()),
                NODE_TOKEN,
                request,
            )
        user_requests = [
            request
            for request in requests
            if request["path"] == "/v1/tasks"
            or request["path"].endswith("/decisions")
        ]
        self.assertTrue(user_requests)
        for request in user_requests:
            self.assertNotIn(
                NODE_TOKEN_HEADER.lower(),
                request["headers"],
                request,
            )
        shared_paths = {
            request["path"]
            for request in node_requests
            if _route_matches(
                request["method"],
                request["path"],
                _SHARED_NODE_ROUTES,
            )
        }
        self.assertIn("/v1/tasks/task-1", shared_paths)
        self.assertIn("/v1/tasks/task-1/hold", shared_paths)
        self.assertTrue(
            any(
                path.startswith("/v1/approvals/")
                for path in shared_paths
            ),
            shared_paths,
        )

    def test_dev_mode_without_token_still_runs_runner_flow(self) -> None:
        dev_app = RecordingCoordinatorApp(
            CoordinatorApp(self.service, node_token=""),
        )
        dev_url = self._start_server(dev_app)
        with self.clean_token_env():
            user = CoordinatorHttpClient(dev_url)
            user.create_task(
                self._task_payload(),
                actor="actor:U7",
                idempotency_key="dev-create",
            )
            node_client = CoordinatorHttpClient(dev_url, node_id="N3")
            harness = TokenFakeHarness()
            local_store = LocalNodeStore(":memory:")
            self.addCleanup(local_store.close)
            runner = NodeRunner(
                coordinator=node_client,
                node_id="N3",
                capability_ref="K1",
                workspace_source=str(self.repo),
                workspace_root=str(self.root / "dev-workspaces"),
                store=local_store,
                harness=harness,
                assertion_specs=[
                    AssertionSpec("AC01", "file_exists", path="web/index.html")
                ],
                clock=self.clock.now,
                poll_seconds=0,
                project_id="P9",
                harness_name="codex",
            )
            self.addCleanup(runner.close)
            runner.step()
            task = self.service.get_task("task-1")
            self.assertEqual(task["phase"], "WAITING_DECISION")
            correction = task["approvals"][0]
            user.decide_approval(
                approval_id=correction["approvalId"],
                choice="CORRECT",
                expected_task_rev=int(correction["taskRev"]),
                expected_approval_rev=int(correction["approvalRev"]),
                bound_digest=correction["boundDigest"],
                actor="actor:U7",
                idempotency_key="dev-correct",
            )
            runner.step()
            task = self.service.get_task("task-1")
            self.assertEqual(task["phase"], "AWAITING_ACCEPTANCE")
            final_approval = next(
                approval
                for approval in task["approvals"]
                if approval["kind"] == "FINAL"
            )
            user.decide_approval(
                approval_id=final_approval["approvalId"],
                choice="ACCEPT",
                expected_task_rev=int(final_approval["taskRev"]),
                expected_approval_rev=int(final_approval["approvalRev"]),
                bound_digest=final_approval["boundDigest"],
                actor="actor:U7",
                idempotency_key="dev-accept",
            )
            self.assertEqual(self.service.get_task("task-1")["phase"], "DONE")
        # No token header was ever sent when no token was configured.
        self.assertTrue(dev_app.requests)
        for request in dev_app.requests:
            self.assertNotIn(
                NODE_TOKEN_HEADER.lower(),
                request["headers"],
            )

    def test_runner_cli_flag_and_env_fallbacks_against_token_protected_coordinator(
        self,
    ) -> None:
        env = dict(os.environ)
        env.pop(NODE_TOKEN_ENV, None)
        store_path = self.root / "runner-node.sqlite3"
        workspace_root = self.root / "runner-workspaces"
        base_args = [
            sys.executable,
            "-m",
            "node.runner",
            "--coordinator",
            self.protected_url,
            "--node-id",
            "N3",
            "--project-id",
            "P9",
            "--source",
            str(self.repo),
            "--assertion-pack",
            str(REPO_ROOT / "examples/demo/ac01.json"),
            "--store",
            str(store_path),
            "--workspace-root",
            str(workspace_root),
            "--once",
            "--poll-seconds",
            "0",
            "--harness",
            "codex",
        ]
        self.protected_app.requests.clear()
        wrong = subprocess.run(
            base_args + ["--node-token", "wrong-token"],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertNotEqual(wrong.returncode, 0)
        self.assertIn("403", wrong.stderr)
        self.assertNotIn("wrong-token", wrong.stdout + wrong.stderr)
        self.assertEqual(self.service.list_nodes("P9"), [])

        self.protected_app.requests.clear()
        cli = subprocess.run(
            base_args + ["--node-token", NODE_TOKEN],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(cli.returncode, 0, cli.stdout + cli.stderr)
        self.assertNotIn(NODE_TOKEN, cli.stdout + cli.stderr)
        self.assertNotIn("X-Node-Token", cli.stdout + cli.stderr)
        heartbeats = [
            request
            for request in self.protected_app.requests
            if request["path"] == "/v1/nodes/N3/heartbeat"
        ]
        self.assertEqual(len(heartbeats), 1, self.protected_app.requests)
        self.assertEqual(
            heartbeats[0]["headers"].get(NODE_TOKEN_HEADER.lower()),
            NODE_TOKEN,
        )

        self.protected_app.requests.clear()
        env_token = dict(env)
        env_token[NODE_TOKEN_ENV] = NODE_TOKEN
        env_run = subprocess.run(
            base_args,
            cwd=str(REPO_ROOT),
            env=env_token,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(env_run.returncode, 0, env_run.stdout + env_run.stderr)
        self.assertNotIn(NODE_TOKEN, env_run.stdout + env_run.stderr)
        heartbeats = [
            request
            for request in self.protected_app.requests
            if request["path"] == "/v1/nodes/N3/heartbeat"
        ]
        self.assertEqual(len(heartbeats), 1, self.protected_app.requests)
        self.assertEqual(
            heartbeats[0]["headers"].get(NODE_TOKEN_HEADER.lower()),
            NODE_TOKEN,
        )

    def test_runner_cli_rejects_empty_or_multiline_node_token(self) -> None:
        for bad_token in ("", "   ", "bad\ntoken"):
            with self.subTest(token=bad_token):
                with self.assertRaises(SystemExit) as caught:
                    runner_main(
                        [
                            "--source",
                            str(self.repo),
                            "--assertion-pack",
                            str(REPO_ROOT / "examples/demo/ac01.json"),
                            "--node-token",
                            bad_token,
                            "--harness",
                            "codex",
                        ]
                    )
                self.assertIn("--node-token", str(caught.exception))

    def test_runner_parser_exposes_node_token_flag(self) -> None:
        parser = build_parser()
        default = parser.parse_args(
            [
                "--source",
                "repo",
                "--assertion-pack",
                "pack.json",
                "--harness",
                "codex",
            ]
        )
        self.assertIsNone(default.node_token)
        self.assertIsNone(default.node_token_file)
        explicit = parser.parse_args(
            [
                "--source",
                "repo",
                "--assertion-pack",
                "pack.json",
                "--node-token",
                "abc",
                "--harness",
                "codex",
            ]
        )
        self.assertEqual(explicit.node_token, "abc")
        from_file = parser.parse_args(
            [
                "--source",
                "repo",
                "--assertion-pack",
                "pack.json",
                "--node-token-file",
                "/tmp/node-token",
                "--harness",
                "codex",
            ]
        )
        self.assertEqual(from_file.node_token_file, "/tmp/node-token")


if __name__ == "__main__":
    unittest.main()
