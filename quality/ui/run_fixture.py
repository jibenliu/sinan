#!/usr/bin/env python3
"""Deterministic, dev-only fixture for UI Stage 1 browser evidence.

Starts a real concurrent coordinator HTTP server (real TaskService + SQLite,
deterministic clock and SequenceIdGenerator; task-123 thread-safe per-thread
file connections) and a real web client server in trusted-header mode, then
seeds data **only through the real HTTP API / node protocol / GitHub intake
endpoint**. No rows are inserted directly into SQLite and no
coordinator/web business semantics are bypassed.

The fixture is for screenshots, browser golden-path checks, axe-core and
keyboard checks in quality/ui/. It must never be used in production or as a
security boundary:
  * both servers bind 127.0.0.1 only;
  * Playwright contexts supply the trusted headers (X-Authenticated-*);
  * the GitHub webhook secret and node token are ephemeral test constants;
  * everything is created in a temp dir under .artifacts/ui/.smoke/ and removed
    on exit unless --keep is passed.

Usage:
  python3 quality/ui/run_fixture.py --check
  python3 quality/ui/run_fixture.py --serve --state-file /tmp/ui-fixture.json
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.coordinator.api import CoordinatorApp, create_server  # noqa: E402
from services.coordinator.github_intake import load_github_intake_config  # noqa: E402
from services.coordinator.identity import trusted_header_actor_resolver  # noqa: E402
from services.coordinator.service import SequenceIdGenerator, TaskService  # noqa: E402
from services.coordinator.store import SqliteStore  # noqa: E402

FIXTURE_VERSION = "1"
T42_REQUEST = ROOT / "quality/fixtures/t42/goldens/messages/p2-task-create.request.json"
BASE_NOW = datetime(2026, 12, 24, 8, 0, 0, tzinfo=timezone.utc)
SUBJECT_HEADER = "X-Authenticated-Subject"
PROJECTS_HEADER = "X-Authenticated-Projects"
ROLES_HEADER = "X-Authenticated-Roles"
NODE_TOKEN = "ui-fixture-node-token-only"
GITHUB_SECRET = "ui-fixture-github-webhook-secret-only"
POPULATED_PROJECT = "P9"
EMPTY_PROJECT = "P10"
ISSUE_REPO = "octo/demo"
ISSUE_NUMBER = 7
ISSUE_TITLE = "Fix the login page"
ISSUE_BODY = (
    "The login page footer is clipped on narrow viewports.\n\n"
    "Acceptance: the footer remains fully visible at 390x844."
)

ACTORS: dict[str, dict[str, Any]] = {
    "alice": {
        "subject": "alice@example.com",
        "projects": POPULATED_PROJECT,
        "roles": None,
        "description": "creator of pending maker-checker/quorum tasks; no approver role",
    },
    "carol": {
        "subject": "carol@example.com",
        "projects": POPULATED_PROJECT,
        "roles": "P9:approver",
        "description": "project-scoped approver; creator of DONE/RUNNING/QUEUED tasks; Needs you actor",
    },
    "erin": {
        "subject": "erin@example.com",
        "projects": POPULATED_PROJECT,
        "roles": "P9:approver",
        "description": "second distinct approver (partial quorum / DONE approvals)",
    },
    "operator": {
        "subject": "operator@example.com",
        "projects": f"{POPULATED_PROJECT},{EMPTY_PROJECT}",
        "roles": None,
        "description": "read-only operator able to inspect populated P9 and empty P10",
    },
}


def actor_headers(actor: str) -> dict[str, str]:
    entry = ACTORS[actor]
    headers = {SUBJECT_HEADER: entry["subject"]}
    if entry["projects"]:
        headers[PROJECTS_HEADER] = entry["projects"]
    if entry["roles"]:
        headers[ROLES_HEADER] = entry["roles"]
    return headers


class FixtureClock:
    """Thread-safe deterministic clock anchored to BASE_NOW."""

    def __init__(self, current: datetime | None = None) -> None:
        self._current = current or BASE_NOW
        self._lock = threading.Lock()

    def now(self) -> datetime:
        with self._lock:
            return self._current

    def advance(self, seconds: int) -> None:
        with self._lock:
            self._current = self._current + timedelta(seconds=seconds)

    def iso(self) -> str:
        return self.now().strftime("%Y-%m-%dT%H:%M:%SZ")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _task_payload(
    client_task_id: str,
    scenario_pack: str,
    title: str,
    *,
    sop_ref: str | None = None,
) -> dict[str, Any]:
    golden = json.loads(T42_REQUEST.read_text(encoding="utf-8"))
    payload = dict(golden)
    payload["clientTaskId"] = client_task_id
    payload["projectId"] = POPULATED_PROJECT
    payload["nodeId"] = "N10"
    payload["harness"] = "codex"
    payload["scenarioPackId"] = scenario_pack
    if sop_ref is not None:
        payload["sopRef"] = sop_ref
    goal = dict(golden["goal"])
    # instructionRef is runnable text in Stage 1B/compile output; use the human
    # summary here so the console list has a readable title without any fake
    # title field or direct DB write.
    goal["instructionRef"] = title
    goal["acceptanceRefs"] = ["AC01"]
    payload["goal"] = goal
    return payload


class UiFixture:
    def __init__(
        self,
        *,
        workdir: Path | None = None,
        keep: bool = False,
        stage2: bool = False,
        stage3a: bool = False,
        stage3b: bool = False,
        stage4: bool = False,
        stage5: bool = False,
        stage7: bool = False,
    ) -> None:
        self.keep = keep
        self.stage7 = stage7
        self.stage5 = stage5 or stage7
        self.stage4 = stage4 or self.stage5
        self.stage3b = stage3b or self.stage4
        self.stage3a = stage3a or self.stage3b
        self.stage2 = stage2 or self.stage3a
        self._workdir_root = workdir or (ROOT / ".artifacts/ui/.smoke")
        self._workdir_root.mkdir(parents=True, exist_ok=True)
        self.tmpdir = Path(
            tempfile.mkdtemp(prefix=f"fixture-{os.getpid()}-", dir=str(self._workdir_root))
        )
        self.db_path = self.tmpdir / "coordinator.sqlite3"
        self.web_log_path = self.tmpdir / "web.log"
        self.clock = FixtureClock(BASE_NOW)
        self.store: SqliteStore | None = None
        self.server: Any = None
        self.thread: threading.Thread | None = None
        self.web_proc: subprocess.Popen[bytes] | None = None
        self.web_port: int | None = None
        self.coord_port: int | None = None
        self.state: dict[str, Any] = {}
        self._idempotency_counter = 0
        self._web_log_handle: Any = None

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> "UiFixture":
        self.clock = FixtureClock(BASE_NOW)
        self.store = SqliteStore(str(self.db_path))
        service = TaskService(
            self.store,
            clock=self.clock,
            ids=SequenceIdGenerator(),
            enforce_device_scope=True,
            enforce_pairing_identity=True,
        )
        github_config = load_github_intake_config(
            {
                "AC_GITHUB_WEBHOOK_SECRET": GITHUB_SECRET,
                "AC_GITHUB_REPOS": f"{ISSUE_REPO}={POPULATED_PROJECT}:N10",
                # Explicit fixture choice: GitHub intake requires an explicit
                # harness (no implicit codex default).
                "AC_GITHUB_HARNESS": "codex",
            },
            registry=service.scenario_pack_registry,
        )
        resolver = trusted_header_actor_resolver(
            SUBJECT_HEADER,
            projects_header_name=PROJECTS_HEADER,
            roles_header_name=ROLES_HEADER,
        )
        app = CoordinatorApp(
            service,
            actor_resolver=resolver,
            node_tokens=[NODE_TOKEN],
            github_config=github_config,
        )
        # No app.handle serialization: the fixture runs the real concurrent
        # ThreadingHTTPServer against coordinator's thread-safe SqliteStore
        # (task-123: per-thread file connections + serialized write
        # transactions + listen backlog 128). Concurrent browser page/detail
        # reads are therefore exercised for real; see
        # stress_coordinator_concurrency.mjs for the read-concurrency check.
        self.server = create_server(app, host="127.0.0.1", port=0)
        self.coord_port = int(self.server.server_address[1])
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            name="ui-fixture-coordinator",
            daemon=True,
        )
        self.thread.start()
        self._wait_coordinator()
        self._start_web()
        self._seed()
        self.state["fixtureReady"] = True
        return self

    def _start_web(self) -> None:
        assert self.coord_port is not None
        self.web_port = _free_port()
        env = os.environ.copy()
        env.update(
            {
                "AC_WEB_IDENTITY_MODE": "trusted-header",
                "AC_WEB_IDENTITY_HEADER": SUBJECT_HEADER,
                "AC_WEB_PROJECT_CLAIMS_HEADER": PROJECTS_HEADER,
                "AC_WEB_IDENTITY_ROLES_HEADER": ROLES_HEADER,
                "AC_WEB_GROUP_ROLE_PREFIX": "role:",
                "AC_WEB_HOST": "127.0.0.1",
                "AC_WEB_PORT": str(self.web_port),
                "AC_COORDINATOR_URL": f"http://127.0.0.1:{self.coord_port}",
                "AC_LOG_LEVEL": "WARNING",
            }
        )
        self._web_log_handle = open(self.web_log_path, "wb")
        self.web_proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "clients.web.server",
                "--identity-mode",
                "trusted-header",
                "--identity-header",
                SUBJECT_HEADER,
                "--project-claims-header",
                PROJECTS_HEADER,
                "--identity-roles-header",
                ROLES_HEADER,
                "--group-role-prefix",
                "role:",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.web_port),
                "--coordinator",
                f"http://127.0.0.1:{self.coord_port}",
            ],
            cwd=str(ROOT),
            env=env,
            stdout=self._web_log_handle,
            stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 25
        last_error: Exception | None = None
        while time.time() < deadline:
            if self.web_proc.poll() is not None:
                raise RuntimeError(
                    f"web server exited early ({self.web_proc.returncode}): "
                    f"{self._web_log_tail()}"
                )
            try:
                status, _ = self._request_raw(
                    "GET", "/healthz", port=self.web_port, expected=(200,)
                )
                if status == 200:
                    return
            except Exception as error:  # noqa: BLE001 - polling startup
                last_error = error
                time.sleep(0.1)
        raise RuntimeError(
            f"web server did not become ready: {last_error}; log: {self._web_log_tail()}"
        )

    def _web_log_tail(self, limit: int = 2500) -> str:
        try:
            data = self.web_log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return "<no web log>"
        return data[-limit:]

    def _wait_coordinator(self) -> None:
        assert self.coord_port is not None
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                status, _ = self._request_raw(
                    "GET", "/v1/health", port=self.coord_port, expected=(200,)
                )
                if status == 200:
                    return
            except Exception:  # noqa: BLE001
                time.sleep(0.05)
        raise RuntimeError("coordinator server did not become ready")

    def cleanup(self) -> None:
        errors: list[str] = []
        if self.web_proc is not None and self.web_proc.poll() is None:
            self.web_proc.terminate()
            try:
                self.web_proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.web_proc.kill()
                self.web_proc.wait(timeout=5)
        if self._web_log_handle is not None:
            try:
                self._web_log_handle.close()
            except OSError:
                pass
        if self.server is not None:
            try:
                self.server.shutdown()
                self.server.server_close()
            except Exception as error:  # noqa: BLE001
                errors.append(f"server: {error}")
        if self.thread is not None:
            self.thread.join(timeout=5)
        if self.store is not None:
            try:
                self.store.close()
            except Exception as error:  # noqa: BLE001
                errors.append(f"store: {error}")
        if self.keep:
            print(f"fixture kept at: {self.tmpdir}", file=sys.stderr)
        else:
            shutil.rmtree(self.tmpdir, ignore_errors=True)
        if errors:
            print("cleanup warnings: " + "; ".join(errors), file=sys.stderr)

    # -- HTTP helpers ------------------------------------------------------
    def _request_raw(
        self,
        method: str,
        path: str,
        *,
        port: int,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        expected: tuple[int, ...] | None = None,
        timeout: float = 30,
    ) -> tuple[int, Any]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            raw = response.read()
            status = response.status
        finally:
            conn.close()
        parsed: Any = None
        if raw:
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                parsed = raw.decode("utf-8", errors="replace")
        if expected is not None and status not in expected:
            raise RuntimeError(
                f"{method} {path} -> {status} (expected {expected}): {parsed!r}"
            )
        return status, parsed

    def coord(
        self,
        method: str,
        path: str,
        *,
        actor: str | None = None,
        body: Any = None,
        headers: dict[str, str] | None = None,
        expected: tuple[int, ...] = (200, 201),
    ) -> Any:
        assert self.coord_port is not None
        hdrs = dict(headers or {})
        if actor is not None:
            hdrs.update(actor_headers(actor))
        raw: bytes | None = None
        if body is not None:
            raw = (
                body
                if isinstance(body, bytes)
                else json.dumps(body, separators=(",", ":")).encode("utf-8")
            )
            hdrs.setdefault("Content-Type", "application/json")
        status, parsed = self._request_raw(
            method,
            path,
            port=self.coord_port,
            body=raw,
            headers=hdrs,
            expected=expected,
        )
        return parsed if parsed is not None else status

    def web(
        self,
        method: str,
        path: str,
        *,
        actor: str | None = None,
        headers: dict[str, str] | None = None,
        expected: tuple[int, ...] = (200,),
    ) -> Any:
        assert self.web_port is not None
        hdrs = dict(headers or {})
        if actor is not None:
            hdrs.update(actor_headers(actor))
        _, parsed = self._request_raw(
            method,
            path,
            port=self.web_port,
            headers=hdrs,
            expected=expected,
        )
        return parsed

    def _idem(self, label: str) -> str:
        self._idempotency_counter += 1
        return f"ui-fixture-{label}-{self._idempotency_counter:03d}"

    def _node_headers(self, node: str, label: str) -> dict[str, str]:
        return {
            "X-Node-Id": node,
            "X-Node-Token": NODE_TOKEN,
            "Idempotency-Key": self._idem(label),
        }

    # -- real API seeding --------------------------------------------------
    def heartbeat(self, node: str, *, current_lease: dict[str, Any] | None = None) -> Any:
        return self.coord(
            "PUT",
            f"/v1/nodes/{node}/heartbeat",
            body={
                "deviceVersion": "ui-fixture-1.0.0",
                "capabilities": [
                    {
                        "action": "write",
                        "mode": "MANAGED_WRITE",
                        "modes": ["MANAGED_WRITE", "IMPLEMENT"],
                    }
                ],
                "currentLease": current_lease or {},
                "lastCursor": "0",
                "projectId": POPULATED_PROJECT,
                "harness": "codex",
                "capabilityRef": "K1",
            },
            headers=self._node_headers(node, f"heartbeat-{node}"),
        )

    def create_task(
        self,
        client_task_id: str,
        scenario_pack: str,
        title: str,
        *,
        actor: str,
        sop_ref: str | None = None,
    ) -> dict[str, Any]:
        created = self.coord(
            "POST",
            "/v1/tasks",
            actor=actor,
            body=_task_payload(client_task_id, scenario_pack, title, sop_ref=sop_ref),
            headers={"Idempotency-Key": self._idem(f"create-{client_task_id}")},
            expected=(201,),
        )
        assert created.get("taskId") and created.get("commandId"), created
        return created

    def hold_task(
        self,
        task_id: str,
        *,
        actor: str,
        label: str,
        reason: str = "UI Stage 2 fixture hold before correction approval",
    ) -> dict[str, Any]:
        task = self.task_detail(task_id, actor=actor)
        result = self.coord(
            "POST",
            f"/v1/tasks/{task_id}/hold",
            actor=actor,
            body={"expectedTaskRev": str(task["rev"]), "reason": reason},
            headers={"Idempotency-Key": self._idem(label)},
            expected=(200,),
        )
        assert result.get("phase") == "HOLDING", result
        return result

    def open_correction(
        self,
        *,
        task_id: str,
        run_id: str,
        epoch: str,
        hold_rev: str,
        goal_version: str,
        label: str,
        reader: str = "alice",
        expires_in_seconds: int = 900,
        with_preview: bool = False,
        preview_files: list[dict[str, Any]] | None = None,
        preview_truncated: bool = False,
        preview_redactions: Any = 0,
        preview_file_count: int | None = None,
        decision_ref: str = "D1",
    ) -> dict[str, Any]:
        """Open an A1 CORRECTION approval through the node-token protocol."""
        choices = ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]
        expires_at = (self.clock.now() + timedelta(seconds=expires_in_seconds)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        body = {
            "kind": "CORRECTION",
            "decisionRef": decision_ref,
            "expectedTaskRev": str(hold_rev),
            "choices": choices,
            "expiresAt": expires_at,
            "boundFacts": {
                "taskId": task_id,
                "runId": run_id,
                "nodeId": "N10",
                "epoch": str(epoch),
                "goalVersion": str(goal_version),
                "planRef": "S1",
                "workspaceRev": "W0",
                "decisionRef": decision_ref,
                "originalActionDigest": f"sha256:ui-fixture-{label}-x1",
                "replacementPlanDigest": f"sha256:ui-fixture-{label}-kfix",
                "capabilityRef": "K1",
                "allowedChoiceSet": choices,
                "expiresAt": expires_at,
            },
        }
        if with_preview:
            # Stage 5A: real preview bound into a CORRECTION approval (W0
            # matches this boundFacts.workspaceRev; validated by coordinator).
            body["boundFacts"]["preview"] = self._workspace_preview(
                f"{label}-preview",
                workspace_rev="W0",
                files=preview_files if preview_files is not None else self._review_preview_files(),
                truncated=preview_truncated,
                redactions=preview_redactions,
                file_count=preview_file_count,
            )
        approval = self.coord(
            "POST",
            f"/v1/runs/{run_id}/approvals",
            body=body,
            headers={
                **self._node_headers("N10", f"a1-open-{label}"),
                "Idempotency-Key": self._idem(f"a1-open-{label}"),
            },
            expected=(201,),
        )
        assert approval.get("state") == "PENDING", approval
        assert approval.get("kind") == "CORRECTION", approval
        detail = self.task_detail(task_id, actor=reader)
        assert detail.get("phase") == "WAITING_DECISION", detail
        return approval

    def claim_and_apply(self, created: dict[str, Any], *, node: str = "N10") -> dict[str, Any]:
        command_id = created["commandId"]
        claim = self.coord(
            "POST",
            f"/v1/commands/{command_id}/claim",
            body={"nodeId": node, "capabilityRef": "K1"},
            headers=self._node_headers(node, f"claim-{command_id}"),
            expected=(200,),
        )
        assert claim.get("runId") and claim.get("epoch") is not None, claim
        receipt = self.coord(
            "POST",
            f"/v1/commands/{command_id}/receipts",
            body={
                "runId": claim["runId"],
                "epoch": claim["epoch"],
                "receiptSeq": "1",
                "status": "APPLIED",
            },
            headers=self._node_headers(node, f"receipt-{command_id}"),
            expected=(200,),
        )
        assert receipt.get("taskPhase") == "RUNNING", receipt
        return claim

    def claim_command(
        self,
        command_id: str,
        *,
        label: str,
        node: str = "N10",
        expect_phase: str | None = None,
    ) -> dict[str, Any]:
        """Claim + APPLIED receipt for an existing queued command (e.g. the
        new-run command created by P6 takeover); creates a real run/handoff."""
        claim = self.coord(
            "POST",
            f"/v1/commands/{command_id}/claim",
            body={"nodeId": node, "capabilityRef": "K1"},
            headers=self._node_headers(node, f"claim-{label}-{command_id}"),
            expected=(200,),
        )
        assert claim.get("runId") and claim.get("epoch") is not None, claim
        receipt = self.coord(
            "POST",
            f"/v1/commands/{command_id}/receipts",
            body={
                "runId": claim["runId"],
                "epoch": claim["epoch"],
                "receiptSeq": "1",
                "status": "APPLIED",
            },
            headers=self._node_headers(node, f"receipt-{label}-{command_id}"),
            expected=(200,),
        )
        if expect_phase is not None:
            assert receipt.get("taskPhase") == expect_phase, receipt
        return {"claim": claim, "receipt": receipt}

    def store_context_manifest(
        self,
        *,
        run_id: str,
        command_id: str,
        label: str,
        goal_version: str = "1",
        p0_digest: str = "sha256:ui-stage3a-p0-goal-1",
    ) -> dict[str, Any]:
        """Seed a real E3 ContextManifest for Q6 audit (node-token protocol)."""
        manifest = {
            "goalVersion": goal_version,
            "planRef": "S1",
            "p0Digest": p0_digest,
            "includedEvidence": [
                {"kind": "GOAL", "ref": "goal:1", "digest": "sha256:ui-stage3a-goal-1"},
                {
                    "kind": "CONSTRAINT",
                    "ref": "clause:C-DENY-1",
                    "digest": "sha256:ui-stage3a-clause-1",
                },
            ],
            "omittedEntries": [
                {"ref": "history:old-exploration", "reason": "PRIORITY"},
            ],
            "summarySources": [
                {"ref": "history:summary-1", "digest": "sha256:ui-stage3a-history-1"},
            ],
            "renderer": {"name": "agentconsistency-context-policy", "version": "1.0.0"},
            "tokenEstimate": {"method": "conservative-char-estimate", "value": 1200},
            "createdAt": self.clock.iso(),
        }
        result = self.coord(
            "POST",
            f"/v1/runs/{run_id}/context-manifests",
            body={"manifest": manifest, "commandId": command_id},
            headers={
                **self._node_headers("N10", f"e3-{label}"),
                "Idempotency-Key": self._idem(f"e3-{label}"),
            },
            expected=(201,),
        )
        assert result.get("manifestId") and result.get("manifestDigest"), result
        return result

    def task_detail(self, task_id: str, *, actor: str) -> dict[str, Any]:
        return self.coord("GET", f"/v1/tasks/{task_id}", actor=actor)

    def approval_detail(self, approval_id: str) -> dict[str, Any]:
        return self.coord("GET", f"/v1/approvals/{approval_id}")

    def _review_preview_files(self) -> list[dict[str, Any]]:
        """Preview files for Stage 5A review-note refs (real diff hunks)."""
        return [
            {
                "path": "web/index.html",
                "status": "MODIFIED",
                "additions": 2,
                "deletions": 1,
                "binary": False,
                "protected": False,
                "outsideAllow": False,
                "truncated": False,
                "diff": (
                    "@@ -1,2 +1,2 @@\n"
                    "-<footer>Old footer copy</footer>\n"
                    "+<footer>Updated footer copy</footer>\n"
                ),
            },
            {
                "path": "web/styles.css",
                "status": "MODIFIED",
                "additions": 3,
                "deletions": 0,
                "binary": False,
                "protected": False,
                "outsideAllow": False,
                "truncated": False,
                "diff": (
                    "@@ -40,0 +41,3 @@\n"
                    "+.ac-review-note { margin-top: 12px; }\n"
                    "+.ac-review-note textarea { min-height: 72px; }\n"
                    "+.ac-review-note .ac-wb-hint { margin-top: 4px; }\n"
                ),
            },
            {
                "path": "src/app.js",
                "status": "MODIFIED",
                "additions": 1,
                "deletions": 1,
                "binary": False,
                "protected": False,
                "outsideAllow": False,
                "truncated": False,
                "diff": (
                    "@@ -12,4 +12,4 @@\n"
                    " function boot() {\n"
                    "-  renderFooter('Old footer copy');\n"
                    "+  renderFooter('Updated footer copy');\n"
                    " }\n"
                ),
            },
        ]

    def _workspace_preview(
        self,
        label: str,
        *,
        workspace_rev: str = "W1",
        files: list[dict[str, Any]] | None = None,
        truncated: bool = False,
        redactions: Any = 0,
        file_count: int | None = None,
    ) -> dict[str, Any]:
        """Advisory E2/CORRECTION workspace preview bound into an approval."""
        preview: dict[str, Any] = {
            "schemaVersion": "1",
            "workspaceRev": workspace_rev,
            "baselineDigest": "sha256:ui-fixture-baseline",
            "generatedAt": self.clock.iso(),
            "files": files
            if files is not None
            else [
                {
                    "path": "web/index.html",
                    "status": "MODIFIED",
                    "additions": 2,
                    "deletions": 1,
                    "binary": False,
                    "protected": False,
                    "outsideAllow": False,
                    "truncated": False,
                    "diff": (
                        "@@ -1,2 +1,2 @@\n"
                        "-<footer>Old footer copy</footer>\n"
                        "+<footer>Updated footer copy</footer>\n"
                    ),
                }
            ],
            "fileCount": file_count if file_count is not None else (len(files) if files is not None else 1),
            "truncated": truncated,
            "redactions": redactions,
        }
        canonical = json.dumps(
            {
                key: value
                for key, value in preview.items()
                if key not in {"generatedAt", "previewDigest"}
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        preview["previewDigest"] = "sha256:" + hashlib.sha256(
            canonical.encode("utf-8")
        ).hexdigest()
        return preview

    def event_and_bundle(
        self,
        created: dict[str, Any],
        claim: dict[str, Any],
        *,
        reader: str,
        label: str,
        with_preview: bool = False,
        preview_files: list[dict[str, Any]] | None = None,
        preview_truncated: bool = False,
        preview_redactions: Any = 0,
        preview_file_count: int | None = None,
        assertion_status: str = "PASS",
        expect_eligible: bool = True,
        send_event: bool = True,
    ) -> dict[str, Any]:
        task_id = created["taskId"]
        run_id = claim["runId"]
        epoch = str(claim["epoch"])
        detail = self.task_detail(task_id, actor=reader)
        goal_version = str(detail["goalVersion"])
        stream_id = f"node-N10-{run_id}"
        event = {
            "schemaVersion": "1",
            "eventId": f"ui-evt-{label}-1",
            "kind": "ActionProposed",
            "taskId": task_id,
            "runId": run_id,
            "epoch": epoch,
            "goalVersion": goal_version,
            "streamId": stream_id,
            "seq": "0",
            "causedBy": "EVT0",
            "turnRef": "U1",
            "parentCallId": None,
            "action": "write",
            "objectRef": "path:web/index.html",
            "effect": "NONE_CONFIRMED",
            "payloadRef": f"local:ui-evt-{label}-1",
            "observedAt": self.clock.iso(),
        }
        if send_event:
            events = self.coord(
                "POST",
                f"/v1/runs/{run_id}/events",
                body={"epoch": epoch, "streamId": stream_id, "events": [event]},
                headers=self._node_headers("N10", f"events-{label}"),
                expected=(200,),
            )
            assert events.get("duplicateIds") == [], events
        bundle_body: dict[str, Any] = {
            "workspaceRev": "W1",
            "goalVersion": goal_version,
            "planRef": "S1",
            "bundleRef": f"B1-{label}",
            "assertionResults": [
                {
                    "assertionId": "AC01",
                    "inputsDigest": f"sha256:ui-fixture-{label}",
                    "expected": assertion_status,
                    "actual": assertion_status,
                    "status": assertion_status,
                    "source": "INDEPENDENT_VERIFIER",
                    "evidenceRef": "evidence:AC01",
                    "verifierVersion": "verifier@1.0.0",
                }
            ],
            "artifactRef": "artifact:W1",
        }
        if with_preview:
            bundle_body["workspacePreview"] = self._workspace_preview(
                label,
                files=preview_files,
                truncated=preview_truncated,
                redactions=preview_redactions,
                file_count=preview_file_count,
            )
        bundle = self.coord(
            "POST",
            f"/v1/runs/{run_id}/bundles",
            body=bundle_body,
            headers=self._node_headers("N10", f"bundle-{label}"),
            expected=(201,),
        )
        assert bundle.get("unresolvedEffects") == [], bundle
        if expect_eligible:
            assert bundle.get("acceptanceEligible") is True, bundle
            assert bundle.get("missingAssertionIds") == [], bundle
            approval_id = bundle.get("approvalId")
            assert approval_id, bundle
        else:
            assert bundle.get("acceptanceEligible") is False, bundle
            assert not bundle.get("approvalId"), bundle
            approval_id = None
        return {
            "approvalId": approval_id,
            "bundle": bundle,
            "task": self.task_detail(task_id, actor=reader),
        }

    def takeover_task(
        self,
        task_id: str,
        *,
        actor: str,
        label: str,
        reason: str = "UI Stage 2 fixture takeover",
    ) -> dict[str, Any]:
        """P6 same/target-node takeover as the task creator (real user API)."""
        detail = self.task_detail(task_id, actor=actor)
        assert detail.get("currentRunId") and detail.get("currentRunEpoch") is not None, detail
        result = self.coord(
            "POST",
            f"/v1/tasks/{task_id}/takeover",
            actor=actor,
            body={
                "expectedTaskRev": str(detail["rev"]),
                "runId": detail["currentRunId"],
                "epoch": int(detail["currentRunEpoch"]),
                "reason": reason,
            },
            headers={"Idempotency-Key": self._idem(label)},
            expected=(202,),
        )
        assert result.get("commandId"), result
        return result

    def pair_device(
        self,
        *,
        subject: str,
        actor: str,
        project: str = POPULATED_PROJECT,
        label: str = "stage2-device",
    ) -> dict[str, Any]:
        """Create an ACTIVE device binding via the real P0a/P0b pairing APIs."""
        pairing = self.coord(
            "POST",
            "/v1/pairings",
            body={
                "projectId": project,
                "desktopIdentity": "ui-fixture-desktop",
                "expiresIn": "10m",
            },
            headers={"Idempotency-Key": self._idem(f"{label}-pair")},
            expected=(201, 200),
        )
        assert pairing.get("pairingId") and pairing.get("ticket"), pairing
        device = self.coord(
            "POST",
            f"/v1/pairings/{pairing['pairingId']}/confirm",
            actor=actor,
            body={
                "ticket": pairing["ticket"],
                "mobileIdentity": subject,
                "confirmation": {"scope": {"projectId": project}},
            },
            headers={"Idempotency-Key": self._idem(f"{label}-confirm")},
            expected=(201, 200),
        )
        assert device.get("deviceId") and device.get("owner") == subject, device
        return device

    def revoke_device(
        self,
        device: dict[str, Any],
        *,
        actor: str,
        label: str = "stage2-device-revoke",
    ) -> dict[str, Any]:
        """Revoke a device via P0c (revokes that owner's pending approvals)."""
        result = self.coord(
            "POST",
            f"/v1/devices/{device['deviceId']}/revoke",
            actor=actor,
            body={
                "expectedDeviceRev": str(device["bindingRev"]),
                "reason": "UI Stage 2 fixture device revocation",
            },
            headers={"Idempotency-Key": self._idem(label)},
            expected=(200,),
        )
        assert result.get("status") == "REVOKED", result
        return result

    def decide(
        self,
        approval_id: str,
        *,
        actor: str,
        choice: str = "ACCEPT",
        reason: str = "UI Stage 1 fixture decision",
        label: str,
    ) -> dict[str, Any]:
        approval = self.approval_detail(approval_id)
        task_id = approval["taskId"]
        task = self.task_detail(task_id, actor=actor)
        body = {
            "choice": choice,
            "expectedTaskRev": str(task["rev"]),
            "expectedApprovalRev": str(approval.get("approvalRev", "1")),
            "boundDigest": approval["boundDigest"],
            "reason": reason,
        }
        result = self.coord(
            "POST",
            f"/v1/approvals/{approval_id}/decisions",
            actor=actor,
            body=body,
            headers={"Idempotency-Key": self._idem(label)},
            expected=(200,),
        )
        return result

    def create_issue_task(self) -> dict[str, Any]:
        payload = {
            "action": "opened",
            "issue": {
                "number": ISSUE_NUMBER,
                "title": ISSUE_TITLE,
                "body": ISSUE_BODY,
                "user": {"login": "octo-user"},
                "labels": [{"name": "ac:dual-approval"}],
            },
            "repository": {"full_name": ISSUE_REPO},
        }
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        signature = "sha256=" + hmac.new(
            GITHUB_SECRET.encode("utf-8"), raw, hashlib.sha256
        ).hexdigest()
        headers = {
            "Content-Type": "application/json",
            "X-GitHub-Event": "issues",
            "X-GitHub-Delivery": "ui-fixture-issue-7",
            "X-Hub-Signature-256": signature,
        }
        created = self.coord(
            "POST",
            "/v1/integrations/github/issues",
            body=raw,
            headers=headers,
            expected=(201,),
        )
        assert created.get("status") == "created", created
        assert created.get("taskId") and created.get("commandId"), created
        assert created.get("issueNumber") == ISSUE_NUMBER, created
        assert created.get("creator") == f"github:{ISSUE_REPO}#{ISSUE_NUMBER}", created
        return created

    def _create_run_e2(
        self,
        client_task_id: str,
        scenario_pack: str,
        title: str,
        *,
        actor: str,
        reader: str,
        label: str,
        with_preview: bool = False,
        preview_files: list[dict[str, Any]] | None = None,
        preview_truncated: bool = False,
        preview_redactions: Any = 0,
        preview_file_count: int | None = None,
    ) -> dict[str, Any]:
        created = self.create_task(client_task_id, scenario_pack, title, actor=actor)
        claim = self.claim_and_apply(created)
        e2 = self.event_and_bundle(
            created,
            claim,
            reader=reader,
            label=label,
            with_preview=with_preview,
            preview_files=preview_files,
            preview_truncated=preview_truncated,
            preview_redactions=preview_redactions,
            preview_file_count=preview_file_count,
        )
        return {
            "created": created,
            "claim": claim,
            "approvalId": e2["approvalId"],
            "task": e2["task"],
        }

    # -- seed scenario -----------------------------------------------------
    def _seed(self) -> None:
        # Node registration: N3 heartbeats early and goes offline at the end;
        # N10 heartbeats are refreshed near the final clock.
        self.heartbeat("N3")
        self.heartbeat("N10")
        self.clock.advance(45)

        # 1. DONE maker-checker task (controlled-fix N=1) created by carol and
        #    approved by erin. Carol sees it as creator; erin recorded the
        #    decision. No self-approval.
        done = self._create_run_e2(
            "ui-done-footer-copy",
            "controlled-fix",
            "Update footer copy",
            actor="carol",
            reader="carol",
            label="done-footer",
        )
        done_decision = self.decide(
            done["approvalId"], actor="erin", label="decide-done-footer"
        )
        assert done_decision.get("approvalState") == "DECIDED", done_decision
        assert done_decision.get("taskPhase") == "DONE", done_decision
        self.clock.advance(75)

        # 2. RUNNING task (non-maker frontend-change) created by carol.
        running_created = self.create_task(
            "ui-running-timeline-filters",
            "frontend-change",
            "Refine timeline filters",
            actor="carol",
        )
        running_claim = self.claim_and_apply(running_created)
        self.clock.advance(55)

        # 3. QUEUED task (non-maker frontend-change) created by carol.
        queued_created = self.create_task(
            "ui-queued-empty-state",
            "frontend-change",
            "Add empty-state illustration",
            actor="carol",
        )
        self.clock.advance(80)

        # 4. Issue-origin DONE task (dual-approval N=2) created through the real
        #    signed GitHub webhook intake; carol partial + erin final.
        issue_created = self.create_issue_task()
        issue_claim = self.claim_and_apply(issue_created)
        issue_e2 = self.event_and_bundle(
            issue_created, issue_claim, reader="carol", label="issue-login"
        )
        issue_partial = self.decide(
            issue_e2["approvalId"],
            actor="carol",
            reason="Issue fix verified; first quorum approval",
            label="decide-issue-carol",
        )
        assert issue_partial.get("approvalState") == "PENDING", issue_partial
        assert issue_partial.get("approvalRev") == "2", issue_partial
        issue_final = self.decide(
            issue_e2["approvalId"],
            actor="erin",
            reason="Issue fix verified; second quorum approval",
            label="decide-issue-erin",
        )
        assert issue_final.get("approvalState") == "DECIDED", issue_final
        assert issue_final.get("taskPhase") == "DONE", issue_final
        self.clock.advance(95)

        # 4b. Stage 2: seed the FINAL-expired task at the current clock and then
        #     jump past the 15-minute FINAL approval TTL BEFORE seeding the
        #     Stage 1 pending-FINAL tasks, so those stay unexpired at the final
        #     clock while this task's FINAL is honestly expired.
        final_expired = None
        if self.stage2:
            final_expired = self._create_run_e2(
                "ui-stage2-final-expired",
                "controlled-fix",
                "Review expired acceptance",
                actor="alice",
                reader="alice",
                label="stage2-final-expired",
            )
            self.clock.advance(901)

        # 5. Pending maker-checker FINAL (controlled-fix N=1), creator alice.
        pending_maker = self._create_run_e2(
            "ui-pending-maker-boundary",
            "controlled-fix",
            "Correct timeline query boundary",
            actor="alice",
            reader="alice",
            label="pending-maker",
            with_preview=True,
        )
        self.clock.advance(85)

        # 6. Pending quorum FINAL (dual-approval N=2, zero decisions), creator alice.
        pending_quorum = self._create_run_e2(
            "ui-pending-quorum-login",
            "dual-approval",
            "Harden the login page",
            actor="alice",
            reader="alice",
            label="pending-quorum",
            with_preview=True,
        )
        self.clock.advance(85)

        # 7. Pending quorum FINAL with erin's partial ACCEPT (N=2 remaining=1),
        #    creator alice; carol is still eligible to finish it.
        pending_partial = self._create_run_e2(
            "ui-pending-quorum-session",
            "dual-approval",
            "Enforce session timeout",
            actor="alice",
            reader="alice",
            label="pending-partial",
            with_preview=True,
        )
        partial_decision = self.decide(
            pending_partial["approvalId"],
            actor="erin",
            reason="Session timeout validated; awaiting second approver",
            label="decide-pending-partial-erin",
        )
        assert partial_decision.get("approvalState") == "PENDING", partial_decision
        assert partial_decision.get("decisionCount") == 1, partial_decision
        assert partial_decision.get("approvalsRemaining") == 1, partial_decision
        assert partial_decision.get("approvalRev") == "2", partial_decision
        assert partial_decision.get("taskPhase") == "AWAITING_ACCEPTANCE", partial_decision
        self.clock.advance(30)

        # Refresh N10 heartbeat near the final clock; N3 remains offline.
        self.heartbeat("N10")
        self.clock.advance(20)

        stage2 = self._seed_stage2() if self.stage2 else None
        stage3a = self._seed_stage3a() if self.stage3a else None
        stage3b = self._seed_stage3b() if self.stage3b else None
        stage4 = self._seed_stage4() if self.stage4 else None
        stage5 = self._seed_stage5() if self.stage5 else None
        stage7 = self._seed_stage7() if self.stage7 else None
        if self.stage2:
            renew_targets: dict[str, str] = {
                "running": running_created["taskId"],
                "pendingMaker": pending_maker["created"]["taskId"],
                "pendingQuorumZero": pending_quorum["created"]["taskId"],
                "pendingQuorumPartial": pending_partial["created"]["taskId"],
                "a1Expired": stage2["tasks"]["a1Expired"]["taskId"],
                "a1Pending": stage2["tasks"]["a1Pending"]["taskId"],
                "a1Partial": stage2["tasks"]["a1Partial"]["taskId"],
                "finalRevoked": stage2["tasks"]["finalRevoked"]["taskId"],
                "conflict": stage2["tasks"]["conflict"]["taskId"],
            }
            if stage3a:
                for key, value in stage3a["tasks"].items():
                    renew_targets[key] = value["taskId"]
            if stage3b:
                for key, value in stage3b["tasks"].items():
                    renew_targets[key] = value["taskId"]
            if stage4:
                for key in stage4["meta"]["runningKeys"]:
                    renew_targets[key] = stage4["tasks"][key]["taskId"]
            if stage7:
                # Preserve Stage 5A baseline state for reviewA1 (its lease would
                # otherwise expire during the extra Stage 7 seeding clock
                # advances) and keep the new Stage 7 pending approvals active.
                if stage5:
                    renew_targets["reviewA1"] = stage5["tasks"]["reviewA1"]["taskId"]
                for key in ("richReview", "richFinal", "reviewEdge", "reasonPendingPartial"):
                    renew_targets[key] = stage7["tasks"][key]["taskId"]
            if final_expired is not None:
                renew_targets["finalExpired"] = final_expired["created"]["taskId"]
            self._renew_active_leases(renew_targets)

        self.state.update(
            {
                "schemaVersion": "1",
                "fixtureVersion": "7" if self.stage7 else ("6" if self.stage5 else ("5" if self.stage4 else ("4" if self.stage3b else ("3" if self.stage3a else ("2" if self.stage2 else FIXTURE_VERSION))))),
                "kind": (
                    "ui-stage7-deterministic-fixture"
                    if self.stage7
                    else "ui-stage5-deterministic-fixture"
                    if self.stage5
                    else "ui-stage4-deterministic-fixture"
                    if self.stage4
                    else "ui-stage3b-deterministic-fixture"
                    if self.stage3b
                    else "ui-stage3a-deterministic-fixture"
                    if self.stage3a
                    else "ui-stage2-deterministic-fixture"
                    if self.stage2
                    else "ui-stage1-deterministic-fixture"
                ),
                "devOnly": True,
                "fixedNow": self.clock.iso(),
                "baseNow": BASE_NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "timezone": "Asia/Shanghai",
                "populatedProject": POPULATED_PROJECT,
                "emptyProject": EMPTY_PROJECT,
                "coordinatorUrl": f"http://127.0.0.1:{self.coord_port}",
                "webUrl": f"http://127.0.0.1:{self.web_port}",
                "actors": {
                    name: {
                        "subject": entry["subject"],
                        "projects": entry["projects"],
                        "roles": entry["roles"],
                        "description": entry["description"],
                        "headers": actor_headers(name),
                    }
                    for name, entry in ACTORS.items()
                },
                "tasks": {
                    "done": {
                        "taskId": done["created"]["taskId"],
                        "commandId": done["created"]["commandId"],
                        "approvalId": done["approvalId"],
                        "title": "Update footer copy",
                        "creator": "carol@example.com",
                        "scenarioPack": "controlled-fix",
                        "phase": "DONE",
                        "requiredApprovals": 1,
                        "decidedBy": ["erin@example.com"],
                    },
                    "running": {
                        "taskId": running_created["taskId"],
                        "commandId": running_created["commandId"],
                        "runId": running_claim["runId"],
                        "title": "Refine timeline filters",
                        "creator": "carol@example.com",
                        "scenarioPack": "frontend-change",
                        "phase": "RUNNING",
                    },
                    "queued": {
                        "taskId": queued_created["taskId"],
                        "commandId": queued_created["commandId"],
                        "title": "Add empty-state illustration",
                        "creator": "carol@example.com",
                        "scenarioPack": "frontend-change",
                        "phase": "QUEUED",
                    },
                    "issueDone": {
                        "taskId": issue_created["taskId"],
                        "commandId": issue_created["commandId"],
                        "approvalId": issue_e2["approvalId"],
                        "issueNumber": ISSUE_NUMBER,
                        "issueUrl": f"https://github.com/{ISSUE_REPO}/issues/{ISSUE_NUMBER}",
                        "title": ISSUE_TITLE,
                        "creator": f"github:{ISSUE_REPO}#{ISSUE_NUMBER}",
                        "scenarioPack": "dual-approval",
                        "phase": "DONE",
                        "requiredApprovals": 2,
                        "decidedBy": ["carol@example.com", "erin@example.com"],
                    },
                    "pendingMaker": {
                        "taskId": pending_maker["created"]["taskId"],
                        "commandId": pending_maker["created"]["commandId"],
                        "approvalId": pending_maker["approvalId"],
                        "title": "Correct timeline query boundary",
                        "creator": "alice@example.com",
                        "scenarioPack": "controlled-fix",
                        "phase": "AWAITING_ACCEPTANCE",
                        "requiredApprovals": 1,
                        "decisionCount": 0,
                        "approvalsRemaining": 1,
                    },
                    "pendingQuorumZero": {
                        "taskId": pending_quorum["created"]["taskId"],
                        "commandId": pending_quorum["created"]["commandId"],
                        "approvalId": pending_quorum["approvalId"],
                        "title": "Harden the login page",
                        "creator": "alice@example.com",
                        "scenarioPack": "dual-approval",
                        "phase": "AWAITING_ACCEPTANCE",
                        "requiredApprovals": 2,
                        "decisionCount": 0,
                        "approvalsRemaining": 2,
                    },
                    "pendingQuorumPartial": {
                        "taskId": pending_partial["created"]["taskId"],
                        "commandId": pending_partial["created"]["commandId"],
                        "approvalId": pending_partial["approvalId"],
                        "title": "Enforce session timeout",
                        "creator": "alice@example.com",
                        "scenarioPack": "dual-approval",
                        "phase": "AWAITING_ACCEPTANCE",
                        "requiredApprovals": 2,
                        "decisionCount": 1,
                        "decidedBy": ["erin@example.com"],
                        "approvalsRemaining": 1,
                    },
                    **(
                        {
                            "finalExpired": {
                                "taskId": final_expired["created"]["taskId"],
                                "commandId": final_expired["created"]["commandId"],
                                "approvalId": final_expired["approvalId"],
                                "title": "Review expired acceptance",
                                "creator": "alice@example.com",
                                "scenarioPack": "controlled-fix",
                                "phase": "AWAITING_ACCEPTANCE",
                                "requiredApprovals": 1,
                                "decisionCount": 0,
                                "approvalsRemaining": 1,
                                "sopRef": "timeline-change@1",
                            }
                        }
                        if final_expired
                        else {}
                    ),
                    **((stage2 or {}).get("tasks") or {}),
                    **((stage3a or {}).get("tasks") or {}),
                    **((stage3b or {}).get("tasks") or {}),
                    **((stage4 or {}).get("tasks") or {}),
                    **((stage5 or {}).get("tasks") or {}),
                    **((stage7 or {}).get("tasks") or {}),
                },
                **({"stage2": stage2["meta"]} if stage2 else {}),
                **({"stage3a": stage3a["meta"]} if stage3a else {}),
                **({"stage3b": stage3b["meta"]} if stage3b else {}),
                **({"stage4": stage4["meta"]} if stage4 else {}),
                **({"stage5": stage5["meta"]} if stage5 else {}),
                **({"stage7": stage7["meta"]} if stage7 else {}),
                "cleanup": {
                    "tempDir": str(self.tmpdir),
                    "removedByDefault": not self.keep,
                    "webLog": str(self.web_log_path),
                },
            }
        )
        self.state["verification"] = self._verify()

    def _renew_active_leases(self, task_ids: dict[str, str]) -> None:
        """Renew N10 leases for open-run tasks so Stage 2 Profile A S10 sees
        LEASE_ACTIVE. Only node-protocol heartbeats mutate leases; no direct DB
        writes. Stage 1 default never calls this (frozen fixture unchanged).
        """
        readers = {
            "running": "carol",
            "pendingMaker": "alice",
            "pendingQuorumZero": "alice",
            "pendingQuorumPartial": "alice",
            "finalExpired": "alice",
            "a1Expired": "alice",
            "a1Pending": "alice",
            "a1Partial": "alice",
            "finalRevoked": "carol",
            "conflict": "alice",
            "a1Decision": "alice",
            "a2Decision": "alice",
            "staleDecision": "alice",
            "doubleClick": "alice",
            "holdTask": "carol",
            "handoffQ6": "alice",
            "keyboardDecision": "alice",
            "p3Holding": "alice",
            "p3Waiting": "alice",
            "p3Revision": "alice",
            "p4Running": "carol",
            "p4Cancel": "carol",
            "p4ReplanHolding": "carol",
            "p4ReplanWaiting": "carol",
            "p4Degraded": "carol",
            "steerRunning": "carol",
            "steerCorrecting": "carol",
            "p6Holding": "alice",
            "p6Waiting": "alice",
            "p6Acceptance": "alice",
            "p6Progress": "alice",
            "s4SelfMaker": "carol",
            "s4PartialQuorum": "carol",
            "reviewA1": "alice",
            "richReview": "alice",
            "richFinal": "alice",
            "reviewEdge": "alice",
            "reasonPendingPartial": "alice",
            **{f"s4Run{j:02d}": "carol" for j in range(1, 15)},
        }
        renewed: list[dict[str, Any]] = []
        for key, task_id in task_ids.items():
            detail = self.task_detail(task_id, actor=readers[key])
            run_id = detail.get("currentRunId")
            epoch = detail.get("currentRunEpoch")
            if not run_id or epoch is None or detail.get("phase") == "DONE":
                continue
            result = self.heartbeat(
                "N10",
                current_lease={
                    "taskId": task_id,
                    "runId": run_id,
                    "epoch": int(epoch),
                },
            )
            renewal = result.get("leaseRenewal") or result.get("lease_renewal") or {}
            assert renewal.get("renewed") is True, (key, result)
            renewed.append(
                {
                    "taskKey": key,
                    "taskId": task_id,
                    "runId": run_id,
                    "epoch": str(epoch),
                    "expiresAt": renewal.get("expiresAt"),
                }
            )
        self._renewed_leases = renewed

    def _seed_stage2(self) -> dict[str, Any]:
        """Add Stage 2 tasks through real P2/P3/P5/P6/A1/E2/D4 + pairing APIs.

        Stage 1 default (no --stage2) keeps the exact frozen 7-task fixture.
        Stage 2 extends the fixture (the FINAL-expired task is seeded earlier in
        `_seed`, before the 15-minute TTL jump) with:
          * a1Expired: A1 CORRECTION opened with a short expiry, then expired
          * blockedLease: claimed RUNNING task whose lease is allowed to expire
          * a1Pending: A1 CORRECTION open 0/2
          * a1Partial: A1 CORRECTION partially approved 1/2
          * legacyUnsupported: unknown sopRef (no plan; unsupported degradation)
          * finalRevoked: E2 FINAL pending, then creator device revoked -> REVOKED
          * finalTakeover: E2 FINAL pending, then P6 takeover -> SUPERSEDED
          * conflict: ineligible + eligible E2 bundles at the same fixed clock
            timestamp -> ambiguous latest bundle -> Q9 CONFLICT coherence
        Existing Stage 1 tasks still provide DONE-eligible evidence, RUNNING,
        QUEUED, FINAL pending/partial and issue-origin unsupported-SOP cases.
        """
        tasks: dict[str, Any] = {}

        # 8. A1 expired: open CORRECTION with 20s expiry, then advance past it.
        a1_expired_created = self.create_task(
            "ui-stage2-a1-expired",
            "dual-approval",
            "Review expired correction",
            actor="alice",
        )
        a1_expired_claim = self.claim_and_apply(a1_expired_created)
        a1_expired_hold = self.hold_task(
            a1_expired_created["taskId"],
            actor="alice",
            label="stage2-a1-expired-hold",
        )
        a1_expired_detail = self.task_detail(a1_expired_created["taskId"], actor="alice")
        a1_expired_approval = self.open_correction(
            task_id=a1_expired_created["taskId"],
            run_id=a1_expired_claim["runId"],
            epoch=str(a1_expired_claim["epoch"]),
            hold_rev=str(a1_expired_hold["rev"]),
            goal_version=str(a1_expired_detail["goalVersion"]),
            label="stage2-a1-expired",
            expires_in_seconds=20,
        )
        self.clock.advance(61)
        tasks["a1Expired"] = {
            "taskId": a1_expired_created["taskId"],
            "commandId": a1_expired_created["commandId"],
            "runId": a1_expired_claim["runId"],
            "approvalId": a1_expired_approval["approvalId"],
            "title": "Review expired correction",
            "creator": "alice@example.com",
            "scenarioPack": "dual-approval",
            "phase": "WAITING_DECISION",
            "requiredApprovals": 2,
            "decisionCount": 0,
            "approvalsRemaining": 2,
            "goalVersion": str(a1_expired_detail["goalVersion"]),
            "sopRef": "timeline-change@1",
            "expired": True,
        }

        # 9. Lease-expired task: claim, advance 60s (>45s lease), never renew.
        blocked_created = self.create_task(
            "ui-stage2-blocked-lease",
            "frontend-change",
            "Run with expired lease",
            actor="carol",
        )
        blocked_claim = self.claim_and_apply(blocked_created)
        self.clock.advance(60)
        tasks["blockedLease"] = {
            "taskId": blocked_created["taskId"],
            "commandId": blocked_created["commandId"],
            "runId": blocked_claim["runId"],
            "title": "Run with expired lease",
            "creator": "carol@example.com",
            "scenarioPack": "frontend-change",
            "phase": "RUNNING",
            "sopRef": "timeline-change@1",
            "leaseExpired": True,
        }

        # 10. A1 CORRECTION pending (dual-approval N=2, no decisions).
        a1_pending_created = self.create_task(
            "ui-stage2-a1-pending",
            "dual-approval",
            "Review pending correction",
            actor="alice",
        )
        a1_pending_claim = self.claim_and_apply(a1_pending_created)
        a1_pending_hold = self.hold_task(
            a1_pending_created["taskId"],
            actor="alice",
            label="stage2-a1-pending-hold",
        )
        a1_pending_detail = self.task_detail(a1_pending_created["taskId"], actor="alice")
        a1_pending_approval = self.open_correction(
            task_id=a1_pending_created["taskId"],
            run_id=a1_pending_claim["runId"],
            epoch=str(a1_pending_claim["epoch"]),
            hold_rev=str(a1_pending_hold["rev"]),
            goal_version=str(a1_pending_detail["goalVersion"]),
            label="stage2-a1-pending",
        )
        self.clock.advance(45)
        tasks["a1Pending"] = {
            "taskId": a1_pending_created["taskId"],
            "commandId": a1_pending_created["commandId"],
            "runId": a1_pending_claim["runId"],
            "approvalId": a1_pending_approval["approvalId"],
            "title": "Review pending correction",
            "creator": "alice@example.com",
            "scenarioPack": "dual-approval",
            "phase": "WAITING_DECISION",
            "requiredApprovals": 2,
            "decisionCount": 0,
            "approvalsRemaining": 2,
            "goalVersion": str(a1_pending_detail["goalVersion"]),
            "sopRef": "timeline-change@1",
        }

        # 11. A1 CORRECTION partial: erin CORRECT -> PENDING 1/2.
        a1_partial_created = self.create_task(
            "ui-stage2-a1-partial",
            "dual-approval",
            "Review partially approved correction",
            actor="alice",
        )
        a1_partial_claim = self.claim_and_apply(a1_partial_created)
        a1_partial_hold = self.hold_task(
            a1_partial_created["taskId"],
            actor="alice",
            label="stage2-a1-partial-hold",
        )
        a1_partial_detail = self.task_detail(a1_partial_created["taskId"], actor="alice")
        a1_partial_approval = self.open_correction(
            task_id=a1_partial_created["taskId"],
            run_id=a1_partial_claim["runId"],
            epoch=str(a1_partial_claim["epoch"]),
            hold_rev=str(a1_partial_hold["rev"]),
            goal_version=str(a1_partial_detail["goalVersion"]),
            label="stage2-a1-partial",
        )
        partial_decision = self.decide(
            a1_partial_approval["approvalId"],
            actor="erin",
            choice="CORRECT",
            reason="Stage 2 fixture partial A1 CORRECTION",
            label="stage2-a1-partial-erin",
        )
        assert partial_decision.get("approvalState") == "PENDING", partial_decision
        assert partial_decision.get("decisionCount") == 1, partial_decision
        assert partial_decision.get("approvalsRemaining") == 1, partial_decision
        assert partial_decision.get("taskPhase") == "WAITING_DECISION", partial_decision
        self.clock.advance(45)
        tasks["a1Partial"] = {
            "taskId": a1_partial_created["taskId"],
            "commandId": a1_partial_created["commandId"],
            "runId": a1_partial_claim["runId"],
            "approvalId": a1_partial_approval["approvalId"],
            "title": "Review partially approved correction",
            "creator": "alice@example.com",
            "scenarioPack": "dual-approval",
            "phase": "WAITING_DECISION",
            "requiredApprovals": 2,
            "decisionCount": 1,
            "decidedBy": ["erin@example.com"],
            "approvalsRemaining": 1,
            "goalVersion": str(a1_partial_detail["goalVersion"]),
            "sopRef": "timeline-change@1",
        }

        # 12. Legacy/unsupported SOP task: P2 accepts unknown sopRef and creates
        #     no plan; Q9 must degrade honestly (no fake SOP).
        legacy_created = self.create_task(
            "ui-stage2-legacy-unsupported",
            "frontend-change",
            "Legacy SOP demo",
            actor="carol",
            sop_ref="unsupported-sop@1",
        )
        self.clock.advance(35)
        tasks["legacyUnsupported"] = {
            "taskId": legacy_created["taskId"],
            "commandId": legacy_created["commandId"],
            "title": "Legacy SOP demo",
            "creator": "carol@example.com",
            "scenarioPack": "frontend-change",
            "phase": "QUEUED",
            "sopRef": "unsupported-sop@1",
        }

        # 13. FINAL revoked: carol-created E2 FINAL pending, then carve out a
        #     device binding for carol and revoke it (P0c revokes that owner's
        #     pending approvals on P9 tasks -> this FINAL becomes REVOKED).
        final_revoked_created = self._create_run_e2(
            "ui-stage2-final-revoked",
            "controlled-fix",
            "Review revoked acceptance",
            actor="carol",
            reader="carol",
            label="stage2-final-revoked",
        )
        device = self.pair_device(
            subject="carol@example.com",
            actor="carol",
            project=POPULATED_PROJECT,
            label="stage2-carol-device",
        )
        revoked = self.revoke_device(device, actor="carol", label="stage2-carol-device-revoke")
        revoked_approval = self.approval_detail(final_revoked_created["approvalId"])
        assert revoked_approval.get("state") == "REVOKED", revoked_approval
        self.clock.advance(20)
        tasks["finalRevoked"] = {
            "taskId": final_revoked_created["created"]["taskId"],
            "commandId": final_revoked_created["created"]["commandId"],
            "runId": final_revoked_created["claim"]["runId"],
            "approvalId": final_revoked_created["approvalId"],
            "title": "Review revoked acceptance",
            "creator": "carol@example.com",
            "scenarioPack": "controlled-fix",
            "phase": "AWAITING_ACCEPTANCE",
            "requiredApprovals": 1,
            "decisionCount": 0,
            "approvalsRemaining": 1,
            "sopRef": "timeline-change@1",
            "deviceId": device["deviceId"],
            "bindingRev": str(device["bindingRev"]),
            "revokedBy": "carol@example.com",
            "deviceRevoked": revoked.get("status"),
        }

        # 14. P6 takeover while AWAITING_ACCEPTANCE: old FINAL is SUPERSEDED and
        #     the task queues a new run (current_run_id cleared); Q9 default
        #     selects the old closed run as historical.
        takeover_created = self._create_run_e2(
            "ui-stage2-final-takeover",
            "controlled-fix",
            "Review superseded acceptance",
            actor="alice",
            reader="alice",
            label="stage2-final-takeover",
        )
        takeover_result = self.takeover_task(
            takeover_created["created"]["taskId"],
            actor="alice",
            label="stage2-final-takeover-p6",
        )
        takeover_detail = self.task_detail(takeover_created["created"]["taskId"], actor="alice")
        assert takeover_detail.get("phase") == "QUEUED", takeover_detail
        assert takeover_detail.get("currentRunId") is None, takeover_detail
        superseded_approval = self.approval_detail(takeover_created["approvalId"])
        assert superseded_approval.get("state") == "SUPERSEDED", superseded_approval
        self.clock.advance(20)
        tasks["finalTakeover"] = {
            "taskId": takeover_created["created"]["taskId"],
            "commandId": takeover_result.get("commandId"),
            "oldRunId": takeover_created["claim"]["runId"],
            "approvalId": takeover_created["approvalId"],
            "title": "Review superseded acceptance",
            "creator": "alice@example.com",
            "scenarioPack": "controlled-fix",
            "phase": "QUEUED",
            "requiredApprovals": 1,
            "sopRef": "timeline-change@1",
            "supersededBy": "takeover",
        }

        # 15. CONFLICT: two E2 bundles for the same run at the same fixed clock
        #     timestamp (first ineligible FAIL, then eligible PASS). The latest
        #     bundle is ambiguous (same createdAt) -> Q9 CONFLICT coherence.
        conflict_created = self.create_task(
            "ui-stage2-conflict-bundles",
            "controlled-fix",
            "Ambiguous evidence bundle",
            actor="alice",
        )
        conflict_claim = self.claim_and_apply(conflict_created)
        conflict_ineligible = self.event_and_bundle(
            conflict_created,
            conflict_claim,
            reader="alice",
            label="stage2-conflict-ineligible",
            assertion_status="FAIL",
            expect_eligible=False,
        )
        conflict_eligible = self.event_and_bundle(
            conflict_created,
            conflict_claim,
            reader="alice",
            label="stage2-conflict-eligible",
            assertion_status="PASS",
            expect_eligible=True,
            send_event=False,
        )
        conflict_detail = self.task_detail(conflict_created["taskId"], actor="alice")
        assert conflict_detail.get("phase") == "AWAITING_ACCEPTANCE", conflict_detail
        self.clock.advance(20)
        tasks["conflict"] = {
            "taskId": conflict_created["taskId"],
            "commandId": conflict_created["commandId"],
            "runId": conflict_claim["runId"],
            "approvalId": conflict_eligible["approvalId"],
            "ineligibleBundleId": conflict_ineligible["bundle"].get("bundleId"),
            "eligibleBundleId": conflict_eligible["bundle"].get("bundleId"),
            "title": "Ambiguous evidence bundle",
            "creator": "alice@example.com",
            "scenarioPack": "controlled-fix",
            "phase": "AWAITING_ACCEPTANCE",
            "requiredApprovals": 1,
            "sopRef": "timeline-change@1",
            "conflict": "same-createdAt-bundles",
        }

        return {
            "tasks": tasks,
            "meta": {
                "stage": 2,
                "knownSopRef": "timeline-change@1",
                "unsupportedSopRef": "unsupported-sop@1",
                "a1PendingApprovalId": a1_pending_approval["approvalId"],
                "a1PartialApprovalId": a1_partial_approval["approvalId"],
                "a1ExpiredApprovalId": a1_expired_approval["approvalId"],
                "finalRevokedApprovalId": final_revoked_created["approvalId"],
                "finalTakeoverApprovalId": takeover_created["approvalId"],
                "conflictApprovalId": conflict_eligible["approvalId"],
                "legacyTaskId": legacy_created["taskId"],
                "blockedLeaseTaskId": blocked_created["taskId"],
                "deviceRevoked": {"deviceId": device["deviceId"], "bindingRev": str(device["bindingRev"])},
                "taskKeys": {
                    "done": "done",
                    "running": "running",
                    "queued": "queued",
                    "issueDone": "issueDone",
                    "finalExpired": "finalExpired",
                    "finalPendingMaker": "pendingMaker",
                    "finalPendingQuorum": "pendingQuorumZero",
                    "finalPartialQuorum": "pendingQuorumPartial",
                    "a1Expired": "a1Expired",
                    "blockedLease": "blockedLease",
                    "a1Pending": "a1Pending",
                    "a1Partial": "a1Partial",
                    "legacyUnsupported": "legacyUnsupported",
                    "finalRevoked": "finalRevoked",
                    "finalTakeover": "finalTakeover",
                    "conflict": "conflict",
                },
            },
        }

    def _seed_stage3a(self) -> dict[str, Any]:
        """Add Stage 3A workbench/decision/handoff/Q6 states through real APIs.

        Only used with --stage3a (which implies --stage2 seeding); Stage 1 and
        --stage2 fixtures remain byte-identical. Dedicated decision tasks keep
        real decisions isolated from read-only/screenshot states.
        """
        tasks: dict[str, Any] = {}

        # 1. A1 CORRECTION 0/2 (dual-approval): carol CAN both CORRECT decisions
        #    via the native workbench (partial PENDING 1/2, then DECIDED 2/2).
        a1_created = self.create_task(
            "ui-stage3a-a1-decision",
            "dual-approval",
            "Approve correction decision",
            actor="alice",
        )
        a1_claim = self.claim_and_apply(a1_created)
        a1_hold = self.hold_task(
            a1_created["taskId"],
            actor="alice",
            label="stage3a-a1-decision-hold",
            reason="UI Stage 3A fixture hold before A1 CORRECTION",
        )
        a1_approval = self.open_correction(
            task_id=a1_created["taskId"],
            run_id=a1_claim["runId"],
            epoch=str(a1_claim["epoch"]),
            hold_rev=str(a1_hold["rev"]),
            goal_version="1",
            label="stage3a-a1-decision",
            reader="alice",
            expires_in_seconds=900,
        )
        assert a1_approval.get("requiredApprovals") == 2, a1_approval
        assert a1_approval.get("executable") is True, a1_approval
        tasks["a1Decision"] = {
            "taskId": a1_created["taskId"],
            "commandId": a1_created["commandId"],
            "runId": a1_claim["runId"],
            "approvalId": a1_approval["approvalId"],
            "title": "Approve correction decision",
            "creator": "alice@example.com",
            "scenarioPack": "dual-approval",
            "phase": "WAITING_DECISION",
            "requiredApprovals": 2,
            "decisionCount": 0,
            "approvalsRemaining": 2,
            "approvalKind": "CORRECTION",
            "approvalChoices": list(a1_approval.get("choices") or []),
            "sopRef": "timeline-change@1",
        }
        self.clock.advance(10)

        # 2. A2 FINAL quorum 1/2 partial (dual-approval, erin already ACCEPT):
        #    erin is already-decided; carol can finish quorum -> DECIDED/DONE.
        a2_created = self.create_task(
            "ui-stage3a-a2-decision",
            "dual-approval",
            "Accept partial dual approval",
            actor="alice",
        )
        a2_claim = self.claim_and_apply(a2_created)
        a2_e2 = self.event_and_bundle(
            a2_created,
            a2_claim,
            reader="alice",
            label="stage3a-a2-decision",
            with_preview=True,
        )
        a2_erin = self.decide(
            a2_e2["approvalId"],
            actor="erin",
            choice="ACCEPT",
            reason="UI Stage 3A fixture partial quorum approval",
            label="stage3a-a2-decision-erin",
        )
        assert a2_erin.get("approvalState") == "PENDING", a2_erin
        assert a2_erin.get("decisionCount") == 1, a2_erin
        assert a2_erin.get("approvalsRemaining") == 1, a2_erin
        tasks["a2Decision"] = {
            "taskId": a2_created["taskId"],
            "commandId": a2_created["commandId"],
            "runId": a2_claim["runId"],
            "approvalId": a2_e2["approvalId"],
            "title": "Accept partial dual approval",
            "creator": "alice@example.com",
            "scenarioPack": "dual-approval",
            "phase": "AWAITING_ACCEPTANCE",
            "requiredApprovals": 2,
            "decisionCount": 1,
            "decidedBy": ["erin@example.com"],
            "approvalsRemaining": 1,
            "approvalKind": "FINAL",
            "approvalChoices": ["ACCEPT", "RETURN"],
            "preview": True,
            "sopRef": "timeline-change@1",
        }
        self.clock.advance(10)

        # 3. Stale-decision task: controlled-fix FINAL 0/1 with preview. Checks
        #    decide it via API (erin) and then click a stale native button
        #    (409 APPROVAL_FINAL) to verify error retention/no optimistic state.
        stale = self._create_run_e2(
            "ui-stage3a-stale-decision",
            "controlled-fix",
            "Handle stale acceptance decision",
            actor="alice",
            reader="alice",
            label="stage3a-stale-decision",
            with_preview=True,
        )
        tasks["staleDecision"] = {
            "taskId": stale["created"]["taskId"],
            "commandId": stale["created"]["commandId"],
            "runId": stale["claim"]["runId"],
            "approvalId": stale["approvalId"],
            "title": "Handle stale acceptance decision",
            "creator": "alice@example.com",
            "scenarioPack": "controlled-fix",
            "phase": "AWAITING_ACCEPTANCE",
            "requiredApprovals": 1,
            "decisionCount": 0,
            "approvalsRemaining": 1,
            "approvalKind": "FINAL",
            "approvalChoices": ["ACCEPT", "RETURN"],
            "preview": True,
            "sopRef": "timeline-change@1",
        }
        self.clock.advance(10)

        # 4. In-flight double-click task: controlled-fix FINAL 0/1, no preview
        #    (covers preview-state none + single-submit guard + ACCEPT->DONE).
        double = self._create_run_e2(
            "ui-stage3a-double-click",
            "controlled-fix",
            "Confirm single submission",
            actor="alice",
            reader="alice",
            label="stage3a-double-click",
            with_preview=False,
        )
        tasks["doubleClick"] = {
            "taskId": double["created"]["taskId"],
            "commandId": double["created"]["commandId"],
            "runId": double["claim"]["runId"],
            "approvalId": double["approvalId"],
            "title": "Confirm single submission",
            "creator": "alice@example.com",
            "scenarioPack": "controlled-fix",
            "phase": "AWAITING_ACCEPTANCE",
            "requiredApprovals": 1,
            "decisionCount": 0,
            "approvalsRemaining": 1,
            "approvalKind": "FINAL",
            "approvalChoices": ["ACCEPT", "RETURN"],
            "preview": False,
            "sopRef": "timeline-change@1",
        }
        self.clock.advance(10)

        # 5. Dedicated holdable RUNNING task (frontend-change, carol creator),
        #    so native Hold can be exercised without mutating the shared running
        #    task used for screenshots/other checks.
        hold_created = self.create_task(
            "ui-stage3a-hold-task",
            "frontend-change",
            "Hold running task from workbench",
            actor="carol",
        )
        hold_claim = self.claim_and_apply(hold_created)
        tasks["holdTask"] = {
            "taskId": hold_created["taskId"],
            "commandId": hold_created["commandId"],
            "runId": hold_claim["runId"],
            "title": "Hold running task from workbench",
            "creator": "carol@example.com",
            "scenarioPack": "frontend-change",
            "phase": "RUNNING",
            "sopRef": "timeline-change@1",
        }
        self.clock.advance(10)

        # 6. Handoff + Q6 + activity container: E2 bundle + preview, real E3
        #    ContextManifest on the first run, P6 takeover, then a real new-run
        #    claim (node protocol) which creates the deterministic handoff from
        #    the prior run. Current run is RUNNING (S40 ACTIVE), old FINAL is
        #    SUPERSEDED, Q6 has one manifest, Q2 events are real.
        hq_created = self.create_task(
            "ui-stage3a-handoff-q6",
            "controlled-fix",
            "Handoff and context audit evidence",
            actor="alice",
        )
        hq_claim = self.claim_and_apply(hq_created)
        hq_e2 = self.event_and_bundle(
            hq_created,
            hq_claim,
            reader="alice",
            label="stage3a-handoff-q6",
            with_preview=True,
        )
        hq_manifest = self.store_context_manifest(
            run_id=hq_claim["runId"],
            command_id=hq_created["commandId"],
            label="stage3a-handoff-q6",
        )
        hq_takeover = self.takeover_task(
            hq_created["taskId"],
            actor="alice",
            label="stage3a-handoff-q6-takeover",
            reason="UI Stage 3A fixture takeover to seed real handoff",
        )
        hq_claim2 = self.claim_command(
            hq_takeover["commandId"],
            label="stage3a-handoff-q6-newrun",
            expect_phase="RUNNING",
        )
        hq_detail = self.task_detail(hq_created["taskId"], actor="alice")
        hq_handoff = hq_detail.get("latestHandoff")
        assert isinstance(hq_handoff, dict), hq_detail
        assert hq_detail["currentRunId"] == hq_claim2["claim"]["runId"], hq_detail
        assert hq_handoff["fromRunId"] == hq_claim["runId"], hq_handoff
        assert hq_handoff["toRunId"] == hq_claim2["claim"]["runId"], hq_handoff
        assert hq_handoff["priorManifestCount"] == 1, hq_handoff
        assert hq_handoff["priorBundleEligible"] is True, hq_handoff
        assert hq_handoff["priorApprovalCount"] == 1, hq_handoff
        hq_events = self.coord(
            "GET",
            f"/v1/tasks/{hq_created['taskId']}/events?limit=100",
            actor="alice",
        )
        hq_manifests = self.coord(
            "GET",
            f"/v1/tasks/{hq_created['taskId']}/context-manifests",
            actor="alice",
        )
        assert len(hq_manifests.get("items") or []) == 1, hq_manifests
        assert hq_manifests["items"][0]["manifestId"] == hq_manifest["manifestId"], hq_manifests
        assert len(hq_events.get("items") or []) >= 6, hq_events
        tasks["handoffQ6"] = {
            "taskId": hq_created["taskId"],
            "commandId": hq_created["commandId"],
            "oldRunId": hq_claim["runId"],
            "runId": hq_claim2["claim"]["runId"],
            "epoch": str(hq_claim2["claim"]["epoch"]),
            "approvalId": hq_e2["approvalId"],
            "manifestId": hq_manifest["manifestId"],
            "manifestDigest": hq_manifest["manifestDigest"],
            "handoffId": hq_handoff["handoffId"],
            "handoffDigest": hq_handoff["handoffDigest"],
            "priority": "P5",
            "title": "Handoff and context audit evidence",
            "creator": "alice@example.com",
            "scenarioPack": "controlled-fix",
            "phase": "RUNNING",
            "priorBundleId": hq_handoff.get("priorBundleId"),
            "priorBundleEligible": hq_handoff.get("priorBundleEligible"),
            "priorManifestCount": hq_handoff.get("priorManifestCount"),
            "eventCount": len(hq_events.get("items") or []),
            "sopRef": "timeline-change@1",
        }
        self.clock.advance(10)

        # 7. Keyboard-only decision task: controlled-fix FINAL 0/1 with preview,
        #    carol approver; used only by the Stage 3A keyboard/a11y check.
        keyboard = self._create_run_e2(
            "ui-stage3a-keyboard-decision",
            "controlled-fix",
            "Keyboard acceptance decision",
            actor="alice",
            reader="alice",
            label="stage3a-keyboard-decision",
            with_preview=True,
        )
        tasks["keyboardDecision"] = {
            "taskId": keyboard["created"]["taskId"],
            "commandId": keyboard["created"]["commandId"],
            "runId": keyboard["claim"]["runId"],
            "approvalId": keyboard["approvalId"],
            "title": "Keyboard acceptance decision",
            "creator": "alice@example.com",
            "scenarioPack": "controlled-fix",
            "phase": "AWAITING_ACCEPTANCE",
            "requiredApprovals": 1,
            "decisionCount": 0,
            "approvalsRemaining": 1,
            "approvalKind": "FINAL",
            "approvalChoices": ["ACCEPT", "RETURN"],
            "preview": True,
            "sopRef": "timeline-change@1",
        }
        self.clock.advance(10)

        return {
            "tasks": tasks,
            "meta": {
                "stage": 3,
                "stage3a": True,
                "taskKeys": {
                    "a1Decision": "a1Decision",
                    "a2Decision": "a2Decision",
                    "staleDecision": "staleDecision",
                    "doubleClick": "doubleClick",
                    "holdTask": "holdTask",
                    "handoffQ6": "handoffQ6",
                    "keyboardDecision": "keyboardDecision",
                },
                "a1DecisionApprovalId": tasks["a1Decision"]["approvalId"],
                "a2DecisionApprovalId": tasks["a2Decision"]["approvalId"],
                "staleDecisionApprovalId": tasks["staleDecision"]["approvalId"],
                "doubleClickApprovalId": tasks["doubleClick"]["approvalId"],
                "keyboardDecisionApprovalId": tasks["keyboardDecision"]["approvalId"],
                "handoffTaskId": tasks["handoffQ6"]["taskId"],
                "handoffOldRunId": tasks["handoffQ6"]["oldRunId"],
                "handoffNewRunId": tasks["handoffQ6"]["runId"],
                "handoffManifestId": tasks["handoffQ6"]["manifestId"],
                "handoffId": tasks["handoffQ6"]["handoffId"],
                "selfTaskKey": "pendingMaker",
                "alreadyDecidedTaskKey": "a2Decision",
                "expiredTaskKey": "finalExpired",
                "decidedTaskKey": "done",
                "holdTaskKey": "holdTask",
                "legacyTaskKey": "legacyUnsupported",
                "runningTaskKey": "running",
                "doneTaskKey": "done",
            },
        }

    # -- Stage 3B seeding --------------------------------------------------
    def _seed_stage3b(self) -> dict[str, Any]:
        """Add Stage 3B native P3/P4/steer/P6 states through real APIs only.

        Builds on the frozen Stage 1/2/3A seed (37 tasks total). All flows use
        the real coordinator, node-token protocol and existing endpoints; no
        direct DB writes. Dedicated tasks keep real writes isolated from
        read-only/eligibility checks. N11 is a second online compatible node in
        P9 (N10 source node; N3 remains offline).
        """
        import copy

        golden = json.loads(T42_REQUEST.read_text(encoding="utf-8"))
        goal_v2 = copy.deepcopy(golden["goal"])
        goal_v2["instructionRef"] = "ui-stage3b:goal-v2-replan"
        goal_v2["acceptanceRefs"] = sorted(set(goal_v2.get("acceptanceRefs") or []) | {"AC-STAGE3B"})
        goal_v2["sourceRefs"] = list(goal_v2.get("sourceRefs") or []) + [
            {"ref": "user-message:stage3b:instruction", "locator": "p1"}
        ]
        allow_extra = copy.deepcopy((goal_v2.get("allow") or [{}])[0])
        allow_extra.update(
            {
                "clauseId": "C-ALLOW-STAGE3B",
                "objectRef": "path:clients/web/console/main.js",
                "action": "write",
                "phase": "IMPLEMENT",
                "verification": "AC-STAGE3B",
                "conditions": ["Stage 3B native workbench"],
            }
        )
        goal_v2["allow"] = list(goal_v2.get("allow") or []) + [allow_extra]
        goal_v2.pop("digest", None)

        def revise(task_id: str, actor: str, goal: dict[str, Any], reason: str, label: str) -> dict[str, Any]:
            detail = self.task_detail(task_id, actor=actor)
            result = self.coord(
                "POST",
                f"/v1/tasks/{task_id}/goals",
                actor=actor,
                body={
                    "expectedTaskRev": str(detail["rev"]),
                    "parentGoalVersion": str(detail["goalVersion"]),
                    "goal": goal,
                    "reason": reason,
                },
                headers={"Idempotency-Key": self._idem(label)},
                expected=(202,),
            )
            assert result.get("goalVersion") and result.get("commandId"), result
            return result

        def control(
            task_id: str,
            actor: str,
            kind: str,
            reason: str,
            label: str,
            *,
            instruction: str | None = None,
        ) -> dict[str, Any]:
            detail = self.task_detail(task_id, actor=actor)
            body: dict[str, Any] = {
                "expectedTaskRev": str(detail["rev"]),
                "runId": detail["currentRunId"],
                "epoch": int(detail["currentRunEpoch"]),
                "kind": kind,
                "reason": reason,
            }
            if instruction is not None:
                body["instruction"] = instruction
            return self.coord(
                "POST",
                f"/v1/tasks/{task_id}/commands",
                actor=actor,
                body=body,
                headers={"Idempotency-Key": self._idem(label)},
                expected=(202,),
            )

        def node_receipt(
            command_id: str,
            run_id: str,
            epoch: int,
            *,
            node: str,
            status: str,
            label: str,
            reason: str | None = None,
        ) -> dict[str, Any]:
            self.coord(
                "POST",
                f"/v1/commands/{command_id}/claim",
                body={"nodeId": node, "capabilityRef": "K1"},
                headers=self._node_headers(node, f"{label}-claim"),
                expected=(200,),
            )
            body: dict[str, Any] = {
                "runId": run_id,
                "epoch": epoch,
                "receiptSeq": "1",
                "status": status,
            }
            if reason is not None:
                body["reason"] = reason
            return self.coord(
                "POST",
                f"/v1/commands/{command_id}/receipts",
                body=body,
                headers=self._node_headers(node, f"{label}-receipt"),
                expected=(200,),
            )

        tasks: dict[str, Any] = {}

        def task_state(
            key: str,
            created: dict[str, Any],
            title: str,
            actor: str,
            scenario_pack: str,
            *,
            task_id: str | None = None,
            approval_id: str | None = None,
            **extra: Any,
        ) -> dict[str, Any]:
            tid = task_id or created["taskId"]
            detail = self.task_detail(tid, actor=actor)
            state: dict[str, Any] = {
                "taskId": tid,
                "commandId": created.get("commandId"),
                "title": title,
                "creator": f"{actor}@example.com",
                "scenarioPack": scenario_pack,
                "phase": detail["phase"],
                "rev": detail["rev"],
                "goalVersion": detail.get("goalVersion"),
                "runId": detail.get("currentRunId"),
                "epoch": detail.get("currentRunEpoch"),
                "sopRef": "timeline-change@1",
            }
            if approval_id:
                state["approvalId"] = approval_id
            state.update(extra)
            tasks[key] = state
            return state

        # 1. p3Holding: HOLDING, goal v2 clause objects, real REPLAN history
        #    (controlled-fix; alice creator, carol approver decides REPLAN).
        p3h = self.create_task("ui-stage3b-p3-holding", "controlled-fix", "Revise held goal", actor="alice")
        p3h_claim = self.claim_and_apply(p3h)
        p3h_hold = self.hold_task(p3h["taskId"], actor="alice", label="stage3b-p3h-hold1", reason="UI Stage 3B fixture hold before replan")
        p3h_a1 = self.open_correction(
            task_id=p3h["taskId"],
            run_id=p3h_claim["runId"],
            epoch=str(p3h_claim["epoch"]),
            hold_rev=str(p3h_hold["rev"]),
            goal_version="1",
            label="stage3b-p3h-a1",
            reader="alice",
        )
        p3h_replan = self.decide(
            p3h_a1["approvalId"],
            actor="carol",
            choice="REPLAN",
            reason="Replan requested via correction approval",
            label="stage3b-p3h-replan",
        )
        assert p3h_replan.get("taskPhase") == "WAITING_DECISION", p3h_replan
        p3h_rev = revise(p3h["taskId"], "alice", goal_v2, "Replan requested via correction approval", "stage3b-p3h-goal-v2")
        p3h_claim2 = self.claim_and_apply({"taskId": p3h["taskId"], "commandId": p3h_rev["commandId"]})
        p3h_hold2 = self.hold_task(p3h["taskId"], actor="alice", label="stage3b-p3h-hold2", reason="UI Stage 3B fixture hold at goal v2")
        p3h_detail = self.task_detail(p3h["taskId"], actor="alice")
        assert p3h_detail["phase"] == "HOLDING" and p3h_detail["goalVersion"] == "2", p3h_detail
        task_state(
            "p3Holding",
            p3h,
            "Revise held goal",
            "alice",
            "controlled-fix",
            runId=p3h_claim2["runId"],
            epoch=p3h_claim2["epoch"],
            goalVersion="2",
            approvalId=p3h_a1["approvalId"],
            approvalKind="CORRECTION",
            approvalState="DECIDED",
            approvalChoice="REPLAN",
            replanCommandId=p3h_replan.get("commandId"),
        )
        self.clock.advance(10)

        # 2. p3Waiting: WAITING_DECISION, goal v2 clause objects, pending A1 0/2
        #    (dual-approval). P3 apply supersedes the pending A1 per server.
        p3w = self.create_task("ui-stage3b-p3-waiting", "dual-approval", "Revise goal during pending correction", actor="alice")
        self.claim_and_apply(p3w)
        self.hold_task(p3w["taskId"], actor="alice", label="stage3b-p3w-hold1")
        p3w_rev = revise(p3w["taskId"], "alice", goal_v2, "Replan requested via correction approval", "stage3b-p3w-goal-v2")
        self.claim_and_apply({"taskId": p3w["taskId"], "commandId": p3w_rev["commandId"]})
        p3w_hold = self.hold_task(p3w["taskId"], actor="alice", label="stage3b-p3w-hold2", reason="UI Stage 3B fixture hold at goal v2")
        p3w_detail = self.task_detail(p3w["taskId"], actor="alice")
        p3w_a1 = self.open_correction(
            task_id=p3w["taskId"],
            run_id=p3w_detail["currentRunId"],
            epoch=str(p3w_detail["currentRunEpoch"]),
            hold_rev=str(p3w_hold["rev"]),
            goal_version="2",
            label="stage3b-p3w-a1",
            reader="alice",
        )
        assert p3w_a1.get("requiredApprovals") == 2 and p3w_a1.get("executable") is True, p3w_a1
        task_state(
            "p3Waiting",
            p3w,
            "Revise goal during pending correction",
            "alice",
            "dual-approval",
            goalVersion="2",
            approvalId=p3w_a1["approvalId"],
            approvalKind="CORRECTION",
            approvalState="PENDING",
            requiredApprovals=2,
            decisionCount=0,
        )
        self.clock.advance(10)

        # 3. p3Revision: WAITING_DECISION after real REQUEST_REVISION decision
        #    (controlled-fix, goal v1, alice creator; carol approver).
        p3r = self.create_task("ui-stage3b-p3-revision", "controlled-fix", "Revise goal after revision request", actor="alice")
        p3r_claim = self.claim_and_apply(p3r)
        p3r_hold = self.hold_task(p3r["taskId"], actor="alice", label="stage3b-p3r-hold", reason="UI Stage 3B fixture hold before revision request")
        p3r_a1 = self.open_correction(
            task_id=p3r["taskId"],
            run_id=p3r_claim["runId"],
            epoch=str(p3r_claim["epoch"]),
            hold_rev=str(p3r_hold["rev"]),
            goal_version="1",
            label="stage3b-p3r-a1",
            reader="alice",
        )
        p3r_req = self.decide(
            p3r_a1["approvalId"],
            actor="carol",
            choice="REQUEST_REVISION",
            reason="Revision requested via correction approval",
            label="stage3b-p3r-request-revision",
        )
        assert p3r_req.get("taskPhase") == "WAITING_DECISION", p3r_req
        task_state(
            "p3Revision",
            p3r,
            "Revise goal after revision request",
            "alice",
            "controlled-fix",
            runId=p3r_claim["runId"],
            epoch=p3r_claim["epoch"],
            approvalId=p3r_a1["approvalId"],
            approvalKind="CORRECTION",
            approvalState="DECIDED",
            approvalChoice="REQUEST_REVISION",
        )
        self.clock.advance(10)

        # 4. P4 tasks (carol creator): RUNNING stop, RUNNING cancel, HOLDING
        #    replan, WAITING_DECISION replan, and real degraded STOPPING.
        p4s = self.create_task("ui-stage3b-p4-running", "frontend-change", "Stop running task", actor="carol")
        p4s_claim = self.claim_and_apply(p4s)
        task_state("p4Running", p4s, "Stop running task", "carol", "frontend-change", runId=p4s_claim["runId"], epoch=p4s_claim["epoch"])
        self.clock.advance(5)

        p4c = self.create_task("ui-stage3b-p4-cancel", "frontend-change", "Cancel running task", actor="carol")
        p4c_claim = self.claim_and_apply(p4c)
        task_state("p4Cancel", p4c, "Cancel running task", "carol", "frontend-change", runId=p4c_claim["runId"], epoch=p4c_claim["epoch"])
        self.clock.advance(5)

        p4rh = self.create_task("ui-stage3b-p4-replan-holding", "frontend-change", "Replan held task", actor="carol")
        self.claim_and_apply(p4rh)
        self.hold_task(p4rh["taskId"], actor="carol", label="stage3b-p4rh-hold", reason="UI Stage 3B fixture hold before replan")
        task_state("p4ReplanHolding", p4rh, "Replan held task", "carol", "frontend-change")
        self.clock.advance(5)

        p4rw = self.create_task("ui-stage3b-p4-replan-waiting", "controlled-fix", "Replan waiting task", actor="carol")
        p4rw_claim = self.claim_and_apply(p4rw)
        p4rw_hold = self.hold_task(p4rw["taskId"], actor="carol", label="stage3b-p4rw-hold", reason="UI Stage 3B fixture hold before correction")
        p4rw_a1 = self.open_correction(
            task_id=p4rw["taskId"],
            run_id=p4rw_claim["runId"],
            epoch=str(p4rw_claim["epoch"]),
            hold_rev=str(p4rw_hold["rev"]),
            goal_version="1",
            label="stage3b-p4rw-a1",
            reader="carol",
        )
        task_state(
            "p4ReplanWaiting",
            p4rw,
            "Replan waiting task",
            "carol",
            "controlled-fix",
            runId=p4rw_claim["runId"],
            epoch=p4rw_claim["epoch"],
            approvalId=p4rw_a1["approvalId"],
            approvalKind="CORRECTION",
            approvalState="PENDING",
            requiredApprovals=1,
            decisionCount=0,
        )
        self.clock.advance(5)

        p4d = self.create_task("ui-stage3b-p4-degraded", "frontend-change", "Stop degraded task", actor="carol")
        p4d_claim = self.claim_and_apply(p4d)
        p4d_cancel = control(p4d["taskId"], "carol", "CANCEL_RUN", "web client: cancel run", "stage3b-p4d-cancel")
        assert p4d_cancel.get("phase") == "STOPPING", p4d_cancel
        p4d_unsup = node_receipt(
            p4d_cancel["commandId"],
            p4d_claim["runId"],
            int(p4d_claim["epoch"]),
            node="N10",
            status="UNSUPPORTED",
            label="stage3b-p4d-unsupported",
            reason="native turn cancellation is not supported",
        )
        assert p4d_unsup.get("taskPhase") == "STOPPING" and p4d_unsup.get("commandStatus") == "UNSUPPORTED", p4d_unsup
        p4d_detail = self.task_detail(p4d["taskId"], actor="carol")
        assert (p4d_detail.get("latestControlCommand") or {}).get("status") == "UNSUPPORTED", p4d_detail.get("latestControlCommand")
        task_state(
            "p4Degraded",
            p4d,
            "Stop degraded task",
            "carol",
            "frontend-change",
            runId=p4d_claim["runId"],
            epoch=p4d_claim["epoch"],
            degradedCommandId=p4d_cancel["commandId"],
            degradedStatus="UNSUPPORTED",
            latestControlCommand=p4d_detail.get("latestControlCommand"),
        )
        self.clock.advance(10)

        # 5. Steer tasks: RUNNING and CORRECTING (real A1 CORRECT by alice).
        st_r = self.create_task("ui-stage3b-steer-running", "frontend-change", "Steer running task", actor="carol")
        st_r_claim = self.claim_and_apply(st_r)
        task_state("steerRunning", st_r, "Steer running task", "carol", "frontend-change", runId=st_r_claim["runId"], epoch=st_r_claim["epoch"])
        self.clock.advance(5)

        st_c = self.create_task("ui-stage3b-steer-correcting", "controlled-fix", "Steer correcting task", actor="carol")
        st_c_claim = self.claim_and_apply(st_c)
        st_c_hold = self.hold_task(st_c["taskId"], actor="carol", label="stage3b-stc-hold", reason="UI Stage 3B fixture hold before correction")
        st_c_a1 = self.open_correction(
            task_id=st_c["taskId"],
            run_id=st_c_claim["runId"],
            epoch=str(st_c_claim["epoch"]),
            hold_rev=str(st_c_hold["rev"]),
            goal_version="1",
            label="stage3b-stc-a1",
            reader="carol",
        )
        st_c_correct = self.decide(
            st_c_a1["approvalId"],
            actor="erin",
            choice="CORRECT",
            reason="Correction approved for Stage 3B steer state",
            label="stage3b-stc-correct",
        )
        assert st_c_correct.get("taskPhase") == "CORRECTING", st_c_correct
        task_state(
            "steerCorrecting",
            st_c,
            "Steer correcting task",
            "carol",
            "controlled-fix",
            runId=st_c_claim["runId"],
            epoch=st_c_claim["epoch"],
            approvalId=st_c_a1["approvalId"],
            approvalState="DECIDED",
            approvalChoice="CORRECT",
        )
        self.clock.advance(10)

        # 6. P6 tasks (alice creator): HOLDING same-node, WAITING_DECISION
        #    cross-node, AWAITING_ACCEPTANCE, and post-cross takeover progress.
        p6h = self.create_task("ui-stage3b-p6-holding", "controlled-fix", "Take over held task", actor="alice")
        p6h_claim = self.claim_and_apply(p6h)
        self.hold_task(p6h["taskId"], actor="alice", label="stage3b-p6h-hold", reason="UI Stage 3B fixture hold before takeover")
        task_state("p6Holding", p6h, "Take over held task", "alice", "controlled-fix", runId=p6h_claim["runId"], epoch=p6h_claim["epoch"])
        self.clock.advance(5)

        p6w = self.create_task("ui-stage3b-p6-waiting", "controlled-fix", "Take over waiting task", actor="alice")
        p6w_claim = self.claim_and_apply(p6w)
        p6w_hold = self.hold_task(p6w["taskId"], actor="alice", label="stage3b-p6w-hold", reason="UI Stage 3B fixture hold before correction")
        p6w_a1 = self.open_correction(
            task_id=p6w["taskId"],
            run_id=p6w_claim["runId"],
            epoch=str(p6w_claim["epoch"]),
            hold_rev=str(p6w_hold["rev"]),
            goal_version="1",
            label="stage3b-p6w-a1",
            reader="alice",
        )
        task_state(
            "p6Waiting",
            p6w,
            "Take over waiting task",
            "alice",
            "controlled-fix",
            runId=p6w_claim["runId"],
            epoch=p6w_claim["epoch"],
            approvalId=p6w_a1["approvalId"],
            approvalKind="CORRECTION",
            approvalState="PENDING",
        )
        self.clock.advance(5)

        p6a = self._create_run_e2(
            "ui-stage3b-p6-acceptance",
            "controlled-fix",
            "Take over task at acceptance",
            actor="alice",
            reader="alice",
            label="stage3b-p6-acceptance",
            with_preview=True,
        )
        assert p6a["created"]["taskId"] and p6a["approvalId"], p6a
        task_state(
            "p6Acceptance",
            p6a["created"],
            "Take over task at acceptance",
            "alice",
            "controlled-fix",
            runId=p6a["claim"]["runId"],
            epoch=p6a["claim"]["epoch"],
            approvalId=p6a["approvalId"],
            approvalKind="FINAL",
            approvalState="PENDING",
            requiredApprovals=1,
            decisionCount=0,
            preview=True,
        )
        self.clock.advance(5)

        # Second online compatible node N11 in P9 (N3 stays offline).
        self.heartbeat("N11")
        self.clock.advance(5)
        p6p = self.create_task("ui-stage3b-p6-progress", "frontend-change", "Cross-node takeover progress", actor="alice")
        p6p_claim = self.claim_and_apply(p6p)
        self.hold_task(p6p["taskId"], actor="alice", label="stage3b-p6p-hold", reason="UI Stage 3B fixture hold before cross-node takeover")
        p6p_hold_detail = self.task_detail(p6p["taskId"], actor="alice")
        p6p_takeover = self.coord(
            "POST",
            f"/v1/tasks/{p6p['taskId']}/takeover",
            actor="alice",
            body={
                "expectedTaskRev": str(p6p_hold_detail["rev"]),
                "runId": p6p_hold_detail["currentRunId"],
                "epoch": int(p6p_hold_detail["currentRunEpoch"]),
                "reason": "UI Stage 3B fixture cross-node takeover progress",
                "targetNodeId": "N11",
            },
            headers={"Idempotency-Key": self._idem("stage3b-p6p-cross")},
            expected=(202,),
        )
        assert p6p_takeover.get("state") == "EXPORT_PENDING", p6p_takeover
        p6p_detail = self.task_detail(p6p["taskId"], actor="alice")
        assert p6p_detail["phase"] == "QUEUED" and (p6p_detail.get("latestTakeover") or {}).get("state") == "EXPORT_PENDING", p6p_detail
        task_state(
            "p6Progress",
            p6p,
            "Cross-node takeover progress",
            "alice",
            "frontend-change",
            runId=p6p_claim["runId"],
            epoch=p6p_claim["epoch"],
            fromRunId=p6p_claim["runId"],
            takeoverId=p6p_takeover.get("takeoverId"),
            takeoverState="EXPORT_PENDING",
            targetNodeId="N11",
            exportCommandId=p6p_takeover.get("commandId"),
        )
        self.clock.advance(10)
        self.heartbeat("N11")
        self.heartbeat("N10")

        return {
            "tasks": tasks,
            "meta": {
                "stage": 3,
                "stage3b": True,
                "taskKeys": {
                    key: key
                    for key in (
                        "p3Holding",
                        "p3Waiting",
                        "p3Revision",
                        "p4Running",
                        "p4Cancel",
                        "p4ReplanHolding",
                        "p4ReplanWaiting",
                        "p4Degraded",
                        "steerRunning",
                        "steerCorrecting",
                        "p6Holding",
                        "p6Waiting",
                        "p6Acceptance",
                        "p6Progress",
                    )
                },
                "creatorByTask": {key: value["creator"] for key, value in tasks.items()},
                "onlineNodes": ["N10", "N11"],
                "offlineNodes": ["N3"],
                "crossTargetNodeId": "N11",
                "p3HoldingTaskId": tasks["p3Holding"]["taskId"],
                "p3WaitingTaskId": tasks["p3Waiting"]["taskId"],
                "p3WaitingApprovalId": tasks["p3Waiting"]["approvalId"],
                "p4DegradedTaskId": tasks["p4Degraded"]["taskId"],
                "p6ProgressTaskId": tasks["p6Progress"]["taskId"],
                "p6ProgressTakeoverId": tasks["p6Progress"]["takeoverId"],
                "nodeIds": ["N10", "N11", "N3"],
            },
        }

    # -- verification ------------------------------------------------------
    def _seed_stage4(self) -> dict[str, Any]:
        """Add Stage 4 control/utility fixture states through real APIs only.

        Extends Stage 3B (37 tasks) with 196 real tasks = 233 total:
          * 180 bulk QUEUED tasks (creator carol) so the native task list can be
            paged via Load more to >=200 loaded tasks for palette/list perf;
          * 14 RUNNING tasks (creator carol, real claim + APPLIED receipt) for
            workspace section nav / controls / steer / perf;
          * s4SelfMaker: carol-created controlled-fix FINAL N=1 PENDING
            (carol is maker + approver -> self/maker-checker preflight);
          * s4PartialQuorum: alice-created dual-approval FINAL N=2 with erin
            already ACCEPT -> PENDING 1/2, carol eligible (partial quorum
            preflight + Needs dock row).
        No direct DB writes; Stage 1/2/3A/3B seeding is unchanged.
        """
        themes = [
            "timeline filters",
            "login footer",
            "deployment rollback",
            "quorum approval",
            "offline shell",
            "mobile drawer",
            "command palette",
            "shortcut help",
            "evidence bundle",
            "telemetry retention",
            "onboarding wizard",
            "audit export",
            "goal compiler",
            "node heartbeat",
            "workspace handoff",
        ]
        tasks: dict[str, Any] = {}
        bulk_keys: list[str] = []
        running_keys: list[str] = []
        bulk_titles: dict[str, str] = {}

        for i in range(1, 181):
            key = f"bulk{i:03d}"
            theme = themes[(i - 1) % len(themes)]
            title = f"Stage 4 bulk task {i:03d} — {theme} (case-{i:03d})"
            client_task_id = f"ui-stage4-bulk-{i:03d}"
            created = self.create_task(
                client_task_id, "frontend-change", title, actor="carol"
            )
            tasks[key] = {
                "taskId": created["taskId"],
                "commandId": created["commandId"],
                "title": title,
                "clientTaskId": client_task_id,
                "creator": "carol@example.com",
                "scenarioPack": "frontend-change",
                "phase": "QUEUED",
                "sopRef": "timeline-change@1",
                "theme": theme,
                "bulk": True,
            }
            bulk_keys.append(key)
            bulk_titles[key] = title

        for j in range(1, 15):
            key = f"s4Run{j:02d}"
            theme = themes[(j - 1) % len(themes)]
            title = f"Stage 4 running task {j:02d} — {theme} (run-{j:02d})"
            client_task_id = f"ui-stage4-run-{j:02d}"
            created = self.create_task(
                client_task_id, "frontend-change", title, actor="carol"
            )
            claim = self.claim_and_apply(created)
            tasks[key] = {
                "taskId": created["taskId"],
                "commandId": created["commandId"],
                "runId": claim["runId"],
                "epoch": claim["epoch"],
                "title": title,
                "clientTaskId": client_task_id,
                "creator": "carol@example.com",
                "scenarioPack": "frontend-change",
                "phase": "RUNNING",
                "sopRef": "timeline-change@1",
                "theme": theme,
                "running": True,
            }
            running_keys.append(key)

        # s4SelfMaker: carol is both creator (maker) and P9 approver.
        self_created = self._create_run_e2(
            "ui-stage4-preflight-self",
            "controlled-fix",
            "Stage 4 preflight self maker-checker",
            actor="carol",
            reader="carol",
            label="stage4-preflight-self",
            with_preview=True,
        )
        self_tid = self_created["created"]["taskId"]
        self_detail = self.task_detail(self_tid, actor="carol")
        assert self_detail["phase"] == "AWAITING_ACCEPTANCE", self_detail
        self_approval = self.approval_detail(self_created["approvalId"])
        assert self_approval["kind"] == "FINAL", self_approval
        assert self_approval["state"] == "PENDING", self_approval
        assert self_approval["requiredApprovals"] == 1, self_approval
        assert self_approval["decisionCount"] == 0, self_approval
        tasks["s4SelfMaker"] = {
            "taskId": self_tid,
            "commandId": self_created["created"]["commandId"],
            "runId": self_created["claim"]["runId"],
            "epoch": self_created["claim"]["epoch"],
            "approvalId": self_created["approvalId"],
            "title": "Stage 4 preflight self maker-checker",
            "creator": "carol@example.com",
            "scenarioPack": "controlled-fix",
            "phase": "AWAITING_ACCEPTANCE",
            "requiredApprovals": 1,
            "decisionCount": 0,
            "approvalsRemaining": 1,
            "goalVersion": str(self_detail["goalVersion"]),
            "sopRef": "timeline-change@1",
            "preflight": "self-maker-checker",
        }

        # s4PartialQuorum: alice creator, erin has accepted once (N=2, 1/2).
        part_created = self._create_run_e2(
            "ui-stage4-preflight-quorum",
            "dual-approval",
            "Stage 4 preflight partial quorum",
            actor="alice",
            reader="carol",
            label="stage4-preflight-quorum",
            with_preview=True,
        )
        part_tid = part_created["created"]["taskId"]
        part_decision = self.decide(
            part_created["approvalId"],
            actor="erin",
            choice="ACCEPT",
            reason="Stage 4 fixture partial quorum first acceptance",
            label="stage4-preflight-quorum-erin",
        )
        assert part_decision.get("approvalState") == "PENDING", part_decision
        assert part_decision.get("decisionCount") == 1, part_decision
        assert part_decision.get("approvalsRemaining") == 1, part_decision
        part_detail = self.task_detail(part_tid, actor="carol")
        assert part_detail["phase"] == "AWAITING_ACCEPTANCE", part_detail
        part_approval = self.approval_detail(part_created["approvalId"])
        assert part_approval["kind"] == "FINAL", part_approval
        assert part_approval["requiredApprovals"] == 2, part_approval
        assert part_approval["decisionCount"] == 1, part_approval
        tasks["s4PartialQuorum"] = {
            "taskId": part_tid,
            "commandId": part_created["created"]["commandId"],
            "runId": part_created["claim"]["runId"],
            "epoch": part_created["claim"]["epoch"],
            "approvalId": part_created["approvalId"],
            "title": "Stage 4 preflight partial quorum",
            "creator": "alice@example.com",
            "scenarioPack": "dual-approval",
            "phase": "AWAITING_ACCEPTANCE",
            "requiredApprovals": 2,
            "decisionCount": 1,
            "decidedBy": ["erin@example.com"],
            "approvalsRemaining": 1,
            "goalVersion": str(part_detail["goalVersion"]),
            "sopRef": "timeline-change@1",
            "preflight": "partial-quorum",
        }

        self.heartbeat("N10")
        self.heartbeat("N11")
        return {
            "tasks": tasks,
            "meta": {
                "stage": 4,
                "stage4": True,
                "bulkKeys": bulk_keys,
                "runningKeys": running_keys,
                "bulkCount": len(bulk_keys),
                "runningCount": len(running_keys),
                "preflightKeys": ["s4SelfMaker", "s4PartialQuorum"],
                "s4SelfMakerTaskId": tasks["s4SelfMaker"]["taskId"],
                "s4SelfMakerApprovalId": tasks["s4SelfMaker"]["approvalId"],
                "s4PartialQuorumTaskId": tasks["s4PartialQuorum"]["taskId"],
                "s4PartialQuorumApprovalId": tasks["s4PartialQuorum"]["approvalId"],
                "sampleBulkTitles": {key: bulk_titles[key] for key in ("bulk001", "bulk042", "bulk090", "bulk180")},
                "searchTerms": {
                    "timeline": "timeline filters",
                    "palette": "command palette",
                    "offline": "offline shell",
                    "handoff": "workspace handoff",
                    "case042": "case-042",
                    "clientBulk077": "ui-stage4-bulk-077",
                    "run07": "run-07",
                },
                "expectedTotalTasks": 233,
                "expectedCarolLoaded": 209,
                "expectedCarolProjectListLoaded": 232,
                "selfApprovalId": tasks["s4SelfMaker"]["approvalId"],
                "partialQuorumApprovalId": tasks["s4PartialQuorum"]["approvalId"],
            },
        }

    def _verify(self) -> dict[str, Any]:
        overview = self.coord("GET", f"/v1/projects/{POPULATED_PROJECT}/overview", actor="carol")
        nodes = self.coord("GET", f"/v1/projects/{POPULATED_PROJECT}/nodes", actor="carol")
        tasks = self.coord(
            "GET", f"/v1/tasks?projectId={POPULATED_PROJECT}", actor="carol"
        )
        empty_overview = self.coord(
            "GET", f"/v1/projects/{EMPTY_PROJECT}/overview", actor="operator"
        )
        empty_tasks = self.coord(
            "GET", f"/v1/tasks?projectId={EMPTY_PROJECT}", actor="operator"
        )
        identities = {
            name: self.web("GET", "/identity", actor=name) for name in ACTORS
        }
        carol_queue = overview.get("queue", [])
        pending_keys = [
            "pendingMaker",
            "pendingQuorumZero",
            "pendingQuorumPartial",
            *(["a1Pending", "a1Partial", "conflict"] if self.stage2 else []),
            *(["a1Decision", "a2Decision", "staleDecision", "doubleClick", "keyboardDecision"] if self.stage3a else []),
            *(["p3Waiting", "p6Waiting", "p6Acceptance"] if self.stage3b else []),
            *(["s4SelfMaker", "s4PartialQuorum"] if self.stage4 else []),
            *(["reviewA1"] if self.stage5 else []),
        ]
        pending_ids = {
            self.state["tasks"][key]["approvalId"]
            for key in pending_keys
        }
        if self.stage7:
            # Stage 7 pending approvals: richReview has two PENDING CORRECTION
            # approvals on one task (WAITING_DECISION -> WAITING_DECISION REPLAN
            # transition), plus richFinal, reviewEdge and reasonPendingPartial
            # (all created by alice; carol can decide; reasonPendingPartial has
            # erin's partial decision already).
            for key in ("richFinal", "reviewEdge", "reasonPendingPartial"):
                pending_ids.add(self.state["tasks"][key]["approvalId"])
            pending_ids.add(self.state["tasks"]["richReview"]["executableApprovalId"])
        queue_expected = set(pending_ids)
        if self.stage3b:
            # p4ReplanWaiting is created by carol (maker-checker self): it is
            # PENDING in the DB but not approvable by carol, so not in her queue.
            queue_expected.discard(self.state["tasks"]["p4ReplanWaiting"]["approvalId"])
            pending_ids.add(self.state["tasks"]["p4ReplanWaiting"]["approvalId"])
        if self.stage4:
            # s4SelfMaker is created by carol (self/maker-checker): PENDING in
            # the DB but not approvable by carol, so not in her queue.
            queue_expected.discard(self.state["tasks"]["s4SelfMaker"]["approvalId"])
            pending_ids.add(self.state["tasks"]["s4SelfMaker"]["approvalId"])
        queue_ids = {item["approvalId"] for item in carol_queue}
        assert queue_expected == queue_ids, (queue_expected, queue_ids)
        partial_item = next(
            item
            for item in carol_queue
            if item["approvalId"]
            == self.state["tasks"]["pendingQuorumPartial"]["approvalId"]
        )
        assert partial_item["requiredApprovals"] == 2, partial_item
        assert partial_item["decisionCount"] == 1, partial_item
        assert partial_item["approvalsRemaining"] == 1, partial_item
        expected = (
            {
                "total": 241,
                "done": 5,
                "running": 21,
                "queued": 184,
                "waiting": 11,
                "awaiting": 15,
                "pending": 25,
                "partiallyApproved": 5,
                "recorded": 13,
                "makerCheckerRequired": 36,
            }
            if self.stage7
            else {
                "total": 234,
                "done": 2,
                "running": 21,
                "queued": 184,
                "waiting": 9,
                "awaiting": 13,
                "pending": 20,
                "partiallyApproved": 4,
                "recorded": 10,
                "makerCheckerRequired": 29,
            }
            if self.stage5
            else {
                "total": 233,
                "done": 2,
                "running": 21,
                "queued": 184,
                "waiting": 8,
                "awaiting": 13,
                "pending": 19,
                "partiallyApproved": 4,
                "recorded": 10,
                "makerCheckerRequired": 28,
            }
            if self.stage4
            else {
                "total": 37,
                "done": 2,
                "running": 7,
                "queued": 4,
                "waiting": 8,
                "awaiting": 11,
                "pending": 17,
                "partiallyApproved": 3,
                "recorded": 9,
                "makerCheckerRequired": 26,
            }
            if self.stage3b
            else {
                "total": 23,
                "done": 2,
                "running": 4,
                "queued": 3,
                "waiting": 4,
                "awaiting": 10,
                "pending": 13,
                "partiallyApproved": 3,
                "recorded": 6,
                "makerCheckerRequired": 18,
            }
            if self.stage3a
            else {
                "total": 16,
                "done": 2,
                "running": 2,
                "queued": 3,
                "waiting": 3,
                "awaiting": 6,
                # overview.approvals.pending counts DB PENDING rows (incl.
                # expired PENDING approvals); the effective-PENDING queue is
                # separately asserted via pending_ids/queue_ids above.
                "pending": 8,
                "partiallyApproved": 2,
                "recorded": 5,
                "makerCheckerRequired": 12,
            }
            if self.stage2
            else {
                "total": 7,
                "done": 2,
                "running": 1,
                "queued": 1,
                "waiting": 0,
                "awaiting": 3,
                "pending": 3,
                "partiallyApproved": 1,
                "recorded": 4,
                "makerCheckerRequired": 5,
            }
        )
        assert overview["approvals"]["partiallyApproved"] == expected["partiallyApproved"], overview["approvals"]
        assert overview["approvals"]["pending"] == expected["pending"], overview["approvals"]
        assert overview["approvals"]["decisions"]["recorded"] == expected["recorded"], overview["approvals"]
        assert overview["tasks"]["total"] == expected["total"], overview["tasks"]
        assert overview["tasks"]["byPhase"]["DONE"] == expected["done"], overview["tasks"]
        assert overview["tasks"]["byPhase"]["RUNNING"] == expected["running"], overview["tasks"]
        assert overview["tasks"]["byPhase"]["QUEUED"] == expected["queued"], overview["tasks"]
        assert overview["tasks"]["byPhase"]["AWAITING_ACCEPTANCE"] == expected["awaiting"], overview["tasks"]
        if expected["waiting"]:
            assert overview["tasks"]["byPhase"]["WAITING_DECISION"] == expected["waiting"], overview["tasks"]
        assert overview["tasks"]["makerCheckerRequired"] == expected["makerCheckerRequired"], overview["tasks"]
        assert overview["tasks"]["issueLinked"] == 1, overview["tasks"]
        assert overview["access"]["canApproveMakerChecker"] is True, overview["access"]
        assert overview["access"]["projectScopedRole"] == "P9:approver", overview["access"]
        previews: dict[str, Any] = {}
        for key in ("pendingMaker", "pendingQuorumZero", "pendingQuorumPartial"):
            approval_id = self.state["tasks"][key]["approvalId"]
            approval = self.approval_detail(approval_id)
            preview = (approval.get("boundFacts") or {}).get("preview")
            assert isinstance(preview, dict), (key, approval.get("boundFacts"))
            assert preview["files"][0]["path"] == "web/index.html", preview
            assert preview["fileCount"] == 1, preview
            previews[key] = {
                "approvalId": approval_id,
                "workspaceRev": preview["workspaceRev"],
                "fileCount": preview["fileCount"],
                "previewDigest": preview["previewDigest"],
            }
        node_items = {item["nodeId"]: item for item in nodes["nodes"]}
        assert node_items["N10"]["online"] is True, node_items
        assert node_items["N3"]["online"] is False, node_items
        assert empty_overview["tasks"]["total"] == 0, empty_overview["tasks"]
        assert empty_overview["approvals"]["pending"] == 0, empty_overview["approvals"]
        assert empty_overview["queue"] == [], empty_overview["queue"]
        assert empty_tasks.get("items", []) == [], empty_tasks
        result = {
            "overview": {
                "generatedAt": overview.get("generatedAt"),
                "tasksTotal": overview["tasks"]["total"],
                "byPhase": overview["tasks"]["byPhase"],
                "makerCheckerRequired": overview["tasks"]["makerCheckerRequired"],
                "issueLinked": overview["tasks"]["issueLinked"],
                "pendingApprovals": overview["approvals"]["pending"],
                "partiallyApproved": overview["approvals"]["partiallyApproved"],
                "decisionsRecorded": overview["approvals"]["decisions"]["recorded"],
                "queueForCarol": [
                    {
                        "approvalId": item["approvalId"],
                        "taskId": item["taskId"],
                        "kind": item["kind"],
                        "requiredApprovals": item["requiredApprovals"],
                        "decisionCount": item["decisionCount"],
                        "approvalsRemaining": item["approvalsRemaining"],
                        "creator": item["creator"],
                        "scenarioPackId": item.get("scenarioPackId"),
                    }
                    for item in carol_queue
                ],
                "nodes": {
                    node: {"online": item["online"], "harness": item.get("harness")}
                    for node, item in sorted(node_items.items())
                },
            },
            "emptyOverview": {
                "tasksTotal": empty_overview["tasks"]["total"],
                "pendingApprovals": empty_overview["approvals"]["pending"],
                "queue": empty_overview["queue"],
                "generatedAt": empty_overview.get("generatedAt"),
            },
            "taskListForCarol": {
                "count": len(tasks.get("items", [])),
                "taskIds": [item.get("taskId") for item in tasks.get("items", [])],
            },
            "identities": {
                name: {
                    "actor": identity.get("actor"),
                    "projects": identity.get("projects"),
                    "roles": identity.get("roles"),
                    "rolesSource": identity.get("rolesSource"),
                    "mode": identity.get("mode"),
                }
                for name, identity in identities.items()
            },
            "previews": previews,
        }
        if self.stage2:
            result["stage2"] = self._verify_stage2()
        if self.stage3a:
            result["stage3a"] = self._verify_stage3a()
        if self.stage3b:
            result["stage3b"] = self._verify_stage3b()
        if self.stage4:
            result["stage4"] = self._verify_stage4()
        if self.stage5 and not self.stage7:
            result["stage5"] = self._verify_stage5()
        if self.stage7:
            result["stage7"] = self._verify_stage7()
        return result

    def _verify_stage2(self) -> dict[str, Any]:
        """Verify the pinned Stage 2 Q9/Q10/sops/TaskSummary contract against
        the real seeded coordinator (read-only GETs only).
        """
        tasks = self.state["tasks"]
        forbidden_q9_keys = {
            "instructionRef",
            "boundFacts",
            "workspacePreview",
            "previewDigest",
            "diff",
            "manifest",
        }

        def q9(key: str, actor: str, path_suffix: str = "") -> dict[str, Any]:
            return self.coord(
                "GET",
                f"/v1/tasks/{tasks[key]['taskId']}/sop{path_suffix}",
                actor=actor,
                expected=(200,),
            )

        def q10(
            key: str, actor: str, query: str = ""
        ) -> dict[str, Any]:
            return self.coord(
                "GET",
                f"/v1/tasks/{tasks[key]['taskId']}/evidence-bundles{query}",
                actor=actor,
                expected=(200,),
            )

        def stage_states(q9_body: dict[str, Any]) -> dict[str, str]:
            return {
                stage["stageId"]: stage["state"]
                for stage in q9_body.get("stages", [])
            }

        def gate_statuses(q9_body: dict[str, Any]) -> dict[str, str]:
            return {
                gate["gateId"]: gate["status"]
                for gate in q9_body.get("gates", [])
            }

        def assert_no_forbidden(body: Any, keys: set[str], label: str) -> None:
            text = json.dumps(body, ensure_ascii=False)
            for key in keys:
                assert f'"{key}"' not in text, (label, key)

        def db_row_counts() -> dict[str, int]:
            """Read-only snapshot of every table's row count (does not write)."""
            tables = self.store.query_all(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
            counts: dict[str, int] = {}
            for row in tables:
                name = row["name"]
                counts[name] = int(
                    self.store.query_one(f'SELECT COUNT(*) AS c FROM "{name}"')["c"]
                )
            return counts

        # -- read-only before snapshot -------------------------------------
        before_db_counts = db_row_counts()
        before_overview = self.coord(
            "GET", f"/v1/projects/{POPULATED_PROJECT}/overview", actor="carol"
        )
        before_tasks = {
            key: self.task_detail(tasks[key]["taskId"], actor=actor)
            for key, actor in (
                ("done", "carol"),
                ("running", "carol"),
                ("finalExpired", "alice"),
                ("pendingQuorumPartial", "alice"),
                ("a1Expired", "alice"),
                ("blockedLease", "carol"),
                ("a1Pending", "alice"),
                ("a1Partial", "alice"),
                ("legacyUnsupported", "carol"),
                ("finalRevoked", "carol"),
                ("finalTakeover", "alice"),
                ("conflict", "alice"),
            )
        }
        before_approvals = {
            key: self.approval_detail(tasks[key]["approvalId"])
            for key in (
                "pendingMaker",
                "pendingQuorumZero",
                "pendingQuorumPartial",
                "finalExpired",
                "a1Expired",
                "a1Pending",
                "a1Partial",
                "finalRevoked",
                "finalTakeover",
                "conflict",
            )
        }

        # -- catalog + immutable definition --------------------------------
        catalog = self.coord("GET", "/v1/sops", actor="carol")
        assert catalog.get("schemaVersion") == "1", catalog
        sop_items = catalog.get("sops") or []
        builtin = [
            item
            for item in sop_items
            if item.get("sopRef") == "timeline-change@1"
        ]
        assert len(builtin) == 1, catalog
        assert builtin[0]["id"] == "timeline-change", builtin
        assert builtin[0]["version"] == "1", builtin
        assert builtin[0]["stageCount"] == 10, builtin
        assert str(builtin[0]["workflowDigest"]).startswith("sha256:"), builtin
        detail = self.coord(
            "GET", "/v1/sops/timeline-change/versions/1", actor="alice"
        )
        assert detail.get("sopRef") == "timeline-change@1", detail
        assert detail.get("workflowDigest") == builtin[0]["workflowDigest"], detail
        detail_stage_ids = [stage["stageId"] for stage in detail.get("stages", [])]
        assert detail_stage_ids == [
            "S00",
            "S10",
            "S20",
            "S30",
            "S40",
            "S45",
            "S50",
            "S60",
            "S70",
            "S80",
        ], detail_stage_ids
        assert len(detail.get("gates", [])) == 14, len(detail.get("gates", []))
        assert len(detail.get("allowedActions", [])) == 25, len(
            detail.get("allowedActions", [])
        )
        assert_no_forbidden(detail, forbidden_q9_keys, "sop detail")

        # -- Q9 done --------------------------------------------------------
        done_q9 = q9("done", "carol")
        assert done_q9.get("schemaVersion") == "1", done_q9
        assert done_q9.get("taskId") == tasks["done"]["taskId"], done_q9
        assert done_q9.get("profile") == "stage2-readonly-profile-a", done_q9
        assert done_q9.get("sopState") == "DONE", done_q9.get("sopState")
        assert not done_q9.get("degraded"), done_q9.get("degraded")
        assert done_q9["plan"]["planRef"] == "S1", done_q9.get("plan")
        assert done_q9["plan"]["sopRef"] == "timeline-change@1", done_q9.get("plan")
        assert done_q9["run"]["planRef"] == "S1", done_q9.get("run")
        assert done_q9["currentStage"]["stageId"] == "S80", done_q9.get("currentStage")
        assert done_q9["currentStage"]["state"] == "PASSED", done_q9["currentStage"]
        assert stage_states(done_q9) == {
            "S00": "PASSED",
            "S10": "PASSED",
            "S20": "NOT_OBSERVABLE",
            "S30": "PASSED",
            "S40": "PASSED",
            "S45": "NOT_STARTED",
            "S50": "NOT_STARTED",
            "S60": "PASSED",
            "S70": "PASSED",
            "S80": "PASSED",
        }, stage_states(done_q9)
        done_gates = gate_statuses(done_q9)
        assert done_gates["E-S10-S20"] == "UNKNOWN", done_gates
        assert done_gates["E-S40-S60"] == "PASS", done_gates
        assert done_gates["E-S60-S70"] == "PASS", done_gates
        assert done_gates["E-S70-S80"] == "PASS", done_gates
        assert done_gates["E-S40-S45"] == "NOT_APPLICABLE", done_gates
        for stage in done_q9["stages"]:
            for evidence in stage.get("exitEvidence", []):
                if evidence["label"] in {
                    "W0",
                    "B0",
                    "write-boundary-proof",
                    "X1-denied",
                    "workspace-snapshot",
                    "diff-manifest",
                    "call-links",
                    "audit-record",
                    "D1",
                }:
                    assert evidence["status"] != "PASS", (stage, evidence)
        done_audit = [
            evidence
            for evidence in done_q9["stages"][-1].get("exitEvidence", [])
            if evidence["label"] == "audit-record"
        ]
        assert done_audit and done_audit[0]["status"] == "UNVERIFIED", done_audit
        done_ref_kinds = {ref["kind"] for ref in done_q9.get("evidenceRefs", [])}
        assert {"GOAL_VERSION", "PLAN", "RUN", "LEASE", "COMMAND", "APPROVAL"} <= done_ref_kinds, done_ref_kinds
        assert done_q9.get("blockedReason") in (None, {}), done_q9.get("blockedReason")
        assert all(action.get("actor") == "USER" for action in done_q9.get("allowedActions", [])), done_q9.get("allowedActions")
        assert_no_forbidden(done_q9, forbidden_q9_keys, "done Q9")

        # -- Q10 done -------------------------------------------------------
        done_q10 = q10("done", "carol")
        assert done_q10.get("schemaVersion") == "1", done_q10
        assert done_q10.get("taskId") == tasks["done"]["taskId"], done_q10
        assert done_q10.get("runId") == done_q9["run"]["runId"], done_q10
        assert len(done_q10.get("bundles", [])) == 1, done_q10.get("bundles")
        done_bundle = done_q10["bundles"][0]
        assert done_bundle["acceptanceEligible"] is True, done_bundle
        assert done_bundle["planRef"] == "S1", done_bundle
        assert done_bundle["workspaceRev"] == "W1", done_bundle
        assert done_bundle["goalVersion"] == "1", done_bundle
        assert str(done_bundle["digest"]).startswith("sha256:"), done_bundle
        assert done_bundle["unresolvedEffects"] == [], done_bundle
        assert done_bundle["missingAssertions"] == [], done_bundle
        done_assertions = {a["assertionId"]: a for a in done_bundle["assertions"]}
        assert done_assertions["AC01"]["status"] == "PASS", done_assertions
        assert done_assertions["AC01"]["expected"] == "PASS", done_assertions
        assert done_assertions["AC01"]["actual"] == "PASS", done_assertions
        assert done_assertions["AC01"]["source"] == "INDEPENDENT_VERIFIER", done_assertions
        assert done_assertions["AC01"]["verifierVersion"] == "verifier@1.0.0", done_assertions
        assert done_q10.get("truncated") is False, done_q10
        assert_no_forbidden(
            done_q10,
            forbidden_q9_keys | {"workflow"},
            "done Q10",
        )

        # -- running / A1 / FINAL pending ----------------------------------
        running_q9 = q9("running", "carol")
        assert running_q9["sopState"] == "ACTIVE", running_q9.get("sopState")
        assert running_q9["currentStage"]["stageId"] == "S40", running_q9.get("currentStage")
        assert running_q9["currentStage"]["state"] == "ACTIVE", running_q9.get("currentStage")
        assert stage_states(running_q9)["S20"] == "NOT_OBSERVABLE", stage_states(running_q9)
        assert gate_statuses(running_q9)["E-S40-S60"] == "WAITING", gate_statuses(running_q9)
        assert q10("running", "carol").get("bundles") == [], "running Q10 must be empty"

        a1_q9: dict[str, dict[str, Any]] = {}
        for key in ("a1Pending", "a1Partial"):
            body = q9(key, "alice")
            a1_q9[key] = body
            assert body["sopState"] == "ACTIVE", (key, body.get("sopState"))
            assert body["currentStage"]["stageId"] == "S50", (key, body.get("currentStage"))
            assert body["currentStage"]["state"] == "WAITING", (key, body.get("currentStage"))
            assert stage_states(body)["S45"] == "PASSED", (key, stage_states(body))
            gates = gate_statuses(body)
            assert gates["E-S50-S40"] == "WAITING", (key, gates)
            assert gates["E-S50-S00"] == "WAITING", (key, gates)
            assert gates["E-S60-S40"] == "NOT_APPLICABLE", (key, gates)
            approval_refs = [
                ref
                for ref in body.get("evidenceRefs", [])
                if ref["kind"] == "APPROVAL"
            ]
            assert approval_refs and approval_refs[0]["status"] == "WAITING", (key, approval_refs)
            assert q10(key, "alice").get("bundles") == [], (key, "Q10 must be empty")

        # Approver access parity with Q1/Q6 (principal must be propagated).
        for key, actor in (
            ("pendingQuorumPartial", "carol"),
            ("a1Pending", "carol"),
            ("a1Partial", "erin"),
        ):
            body = q9(key, actor)
            assert body["sopState"] == "ACTIVE", (key, actor, body.get("sopState"))
            assert q10(key, actor).get("schemaVersion") == "1", (key, actor)
        # Foreign project user (operator: P9/P10, no roles, not creator).
        operator_status = self._request_raw(
            "GET",
            f"/v1/tasks/{tasks['a1Pending']['taskId']}/sop",
            port=self.coord_port,
            headers=actor_headers("operator"),
            expected=None,
        )
        assert operator_status[0] in {403, 404}, operator_status

        # Pending FINAL (S70) for maker/quorum/partial.
        final_q9: dict[str, dict[str, Any]] = {}
        for key in (
            "pendingMaker",
            "pendingQuorumZero",
            "pendingQuorumPartial",
        ):
            body = q9(key, "alice")
            final_q9[key] = body
            assert body["sopState"] == "ACTIVE", (key, body.get("sopState"))
            assert body["currentStage"]["stageId"] == "S70", (key, body.get("currentStage"))
            assert body["currentStage"]["state"] == "WAITING", (key, body.get("currentStage"))
            gates = gate_statuses(body)
            assert gates["E-S60-S70"] == "PASS", (key, gates)
            assert gates["E-S70-S80"] == "WAITING", (key, gates)
            assert stage_states(body)["S60"] == "PASSED", (key, stage_states(body))
            assert stage_states(body)["S70"] == "WAITING", (key, stage_states(body))
            bundle = q10(key, "alice")["bundles"]
            assert bundle and bundle[0]["acceptanceEligible"] is True, (key, bundle)
            assert bundle[0]["assertions"][0]["assertionId"] == "AC01", (key, bundle[0])

        # -- invalidated FINAL / A1 / lease / CONFLICT coherence -----------
        def assert_s70_invalidated(
            body: dict[str, Any],
            code: str,
            *,
            label: str,
            historical: bool = False,
            run_state: str | None = None,
        ) -> None:
            assert body["sopState"] == "ACTIVE", (label, body.get("sopState"))
            assert body["currentStage"]["stageId"] == "S70", (label, body.get("currentStage"))
            assert body["currentStage"]["state"] == "UNVERIFIED", (label, body.get("currentStage"))
            assert body["blockedReason"]["code"] == code, (label, body.get("blockedReason"))
            stages = stage_states(body)
            assert stages["S00"] == "PASSED" and stages["S10"] == "PASSED", (label, stages)
            assert stages["S20"] == "NOT_OBSERVABLE", (label, stages)
            assert stages["S30"] == "PASSED" and stages["S40"] == "PASSED", (label, stages)
            assert stages["S45"] == "NOT_STARTED" and stages["S50"] == "NOT_STARTED", (label, stages)
            assert stages["S60"] == "PASSED" and stages["S70"] == "UNVERIFIED", (label, stages)
            assert stages["S80"] == "NOT_STARTED", (label, stages)
            gates = gate_statuses(body)
            assert gates["E-S60-S70"] == "PASS", (label, gates)
            assert gates["E-S70-S40"] == "FAIL" and gates["E-S70-S80"] == "FAIL", (label, gates)
            assert gates["E-S20-S30"] == "UNKNOWN", (label, gates)
            assert body.get("allowedActions") == [], (label, body.get("allowedActions"))
            approval_refs = [r for r in body.get("evidenceRefs", []) if r["kind"] == "APPROVAL"]
            assert approval_refs and approval_refs[0]["status"] == "UNVERIFIED", (label, approval_refs)
            assert body["plan"]["planRef"] == "S1", (label, body.get("plan"))
            assert body["run"]["planRef"] == "S1", (label, body.get("run"))
            assert body["run"]["historical"] is historical, (label, body.get("run"))
            if run_state is not None:
                assert body["run"]["state"] == run_state, (label, body.get("run"))

        final_expired_q9 = q9("finalExpired", "alice")
        assert_s70_invalidated(final_expired_q9, "APPROVAL_EXPIRED", label="finalExpired")
        final_expired_approval = self.approval_detail(tasks["finalExpired"]["approvalId"])
        assert final_expired_approval["state"] == "EXPIRED", final_expired_approval
        assert final_expired_approval["expiresAt"] < final_expired_q9["evaluatedAt"], (
            final_expired_approval["expiresAt"],
            final_expired_q9["evaluatedAt"],
        )
        assert q10("finalExpired", "alice")["bundles"][0]["acceptanceEligible"] is True

        final_revoked_q9 = q9("finalRevoked", "carol")
        assert_s70_invalidated(final_revoked_q9, "APPROVAL_REVOKED", label="finalRevoked")
        final_revoked_approval = self.approval_detail(tasks["finalRevoked"]["approvalId"])
        assert final_revoked_approval["state"] == "REVOKED", final_revoked_approval
        assert q10("finalRevoked", "carol")["bundles"][0]["acceptanceEligible"] is True

        final_takeover_q9 = q9("finalTakeover", "alice")
        assert_s70_invalidated(
            final_takeover_q9,
            "APPROVAL_SUPERSEDED",
            label="finalTakeover",
            historical=True,
            run_state="CLOSED",
        )
        final_takeover_approval = self.approval_detail(tasks["finalTakeover"]["approvalId"])
        assert final_takeover_approval["state"] == "SUPERSEDED", final_takeover_approval
        takeover_task = self.task_detail(tasks["finalTakeover"]["taskId"], actor="alice")
        assert takeover_task["phase"] == "QUEUED" and takeover_task["currentRunId"] is None, takeover_task
        old_run_id = tasks["finalTakeover"]["oldRunId"]
        old_bundle_q10 = q10("finalTakeover", "alice", f"?runId={old_run_id}")
        assert old_bundle_q10["runId"] == old_run_id, old_bundle_q10
        assert old_bundle_q10["bundles"] and old_bundle_q10["bundles"][0]["acceptanceEligible"] is True, old_bundle_q10

        a1_expired_q9 = q9("a1Expired", "alice")
        assert a1_expired_q9["sopState"] == "ACTIVE", a1_expired_q9.get("sopState")
        assert a1_expired_q9["currentStage"]["stageId"] == "S50", a1_expired_q9.get("currentStage")
        assert a1_expired_q9["currentStage"]["state"] == "UNVERIFIED", a1_expired_q9.get("currentStage")
        assert a1_expired_q9["blockedReason"]["code"] == "APPROVAL_EXPIRED", a1_expired_q9.get("blockedReason")
        a1_expired_stages = stage_states(a1_expired_q9)
        assert a1_expired_stages["S40"] == "PASSED" and a1_expired_stages["S45"] == "PASSED", a1_expired_stages
        assert a1_expired_stages["S50"] == "UNVERIFIED", a1_expired_stages
        assert a1_expired_stages["S60"] == "NOT_STARTED" and a1_expired_stages["S70"] == "NOT_STARTED", a1_expired_stages
        a1_expired_gates = gate_statuses(a1_expired_q9)
        assert a1_expired_gates["E-S45-S50"] == "PASS", a1_expired_gates
        assert a1_expired_gates["E-S50-S40"] == "FAIL" and a1_expired_gates["E-S50-S00"] == "FAIL", a1_expired_gates
        assert a1_expired_q9.get("allowedActions") == [], a1_expired_q9.get("allowedActions")
        a1_expired_refs = [r for r in a1_expired_q9["evidenceRefs"] if r["kind"] == "APPROVAL"]
        assert a1_expired_refs and a1_expired_refs[0]["status"] == "UNVERIFIED", a1_expired_refs
        a1_expired_approval = self.approval_detail(tasks["a1Expired"]["approvalId"])
        assert a1_expired_approval["state"] == "EXPIRED", a1_expired_approval
        assert q10("a1Expired", "alice")["bundles"] == []

        blocked_q9 = q9("blockedLease", "carol")
        assert blocked_q9["sopState"] == "BLOCKED", blocked_q9.get("sopState")
        assert blocked_q9["currentStage"]["stageId"] == "S10", blocked_q9.get("currentStage")
        assert blocked_q9["currentStage"]["state"] == "BLOCKED", blocked_q9.get("currentStage")
        assert blocked_q9["blockedReason"]["code"] == "LEASE_EXPIRED", blocked_q9.get("blockedReason")
        blocked_stages = stage_states(blocked_q9)
        assert blocked_stages["S10"] == "BLOCKED", blocked_stages
        assert blocked_stages["S30"] == "UNVERIFIED" and blocked_stages["S40"] == "UNVERIFIED", blocked_stages
        assert blocked_stages["S60"] == "NOT_STARTED" and blocked_stages["S70"] == "NOT_STARTED", blocked_stages
        blocked_gates = gate_statuses(blocked_q9)
        assert blocked_gates["E-S10-S20"] == "FAIL", blocked_gates
        assert blocked_gates["E-S30-S40"] == "UNKNOWN" and blocked_gates["E-S40-S60"] == "UNKNOWN", blocked_gates
        blocked_refs = {r["kind"]: r["status"] for r in blocked_q9["evidenceRefs"]}
        assert blocked_refs["LEASE"] == "FAIL", blocked_refs
        assert blocked_refs["RUN"] == "UNKNOWN" and blocked_refs["COMMAND"] == "UNKNOWN", blocked_refs
        assert blocked_refs["GOAL_VERSION"] == "PASS" and blocked_refs["PLAN"] == "PASS", blocked_refs
        assert blocked_q9.get("allowedActions") == [], blocked_q9.get("allowedActions")
        assert q10("blockedLease", "carol")["bundles"] == []

        conflict_q9 = q9("conflict", "alice")
        assert conflict_q9["sopState"] == "CONFLICT", conflict_q9.get("sopState")
        assert conflict_q9["currentStage"] is None, conflict_q9.get("currentStage")
        assert conflict_q9["blockedReason"]["code"] == "SOP_CONFLICT", conflict_q9.get("blockedReason")
        assert "ambiguous" in conflict_q9["blockedReason"]["message"], conflict_q9.get("blockedReason")
        conflict_stages = stage_states(conflict_q9)
        assert not ({"PASSED", "ACTIVE", "WAITING"} & set(conflict_stages.values())), conflict_stages
        assert conflict_stages["S20"] == "NOT_OBSERVABLE", conflict_stages
        assert conflict_stages["S45"] == "NOT_STARTED" and conflict_stages["S50"] == "NOT_STARTED", conflict_stages
        assert conflict_stages["S80"] == "NOT_STARTED", conflict_stages
        assert conflict_stages["S10"] in {"UNVERIFIED", "BLOCKED"}, conflict_stages
        assert all(
            gate["status"] in {"CONFLICT", "NOT_APPLICABLE"}
            for gate in conflict_q9["gates"]
        ), conflict_q9["gates"]
        assert not any(ref["status"] == "PASS" for ref in conflict_q9["evidenceRefs"]), conflict_q9["evidenceRefs"]
        assert conflict_q9.get("allowedActions") == [], conflict_q9.get("allowedActions")
        conflict_q10 = q10("conflict", "alice")
        assert len(conflict_q10["bundles"]) == 2, conflict_q10["bundles"]
        assert conflict_q10["bundles"][0]["acceptanceEligible"] is True, conflict_q10["bundles"]
        assert conflict_q10["bundles"][1]["acceptanceEligible"] is False, conflict_q10["bundles"]

        # -- legacy / unsupported ------------------------------------------
        legacy_q9 = q9("legacyUnsupported", "carol")
        assert legacy_q9["sopState"] == "UNSUPPORTED_SOP_REF", legacy_q9.get("sopState")
        assert legacy_q9["degraded"]["code"] == "UNSUPPORTED_SOP_REF", legacy_q9.get("degraded")
        assert legacy_q9.get("sop") is None, legacy_q9.get("sop")
        assert legacy_q9.get("plan") is None, legacy_q9.get("plan")
        assert legacy_q9.get("currentStage") is None, legacy_q9.get("currentStage")
        assert legacy_q9.get("stages") == [], legacy_q9.get("stages")
        assert legacy_q9.get("gates") == [], legacy_q9.get("gates")
        assert legacy_q9.get("allowedActions") == [], legacy_q9.get("allowedActions")
        assert legacy_q9.get("evidenceRefs") == [], legacy_q9.get("evidenceRefs")
        legacy_q10 = q10("legacyUnsupported", "carol")
        assert legacy_q10.get("bundles") == [], legacy_q10
        assert legacy_q10.get("runId") is None, legacy_q10

        issue_q9 = q9("issueDone", "carol")
        assert issue_q9["sopState"] in {"UNSUPPORTED_SOP_REF", "LEGACY_UNAVAILABLE"}, issue_q9.get("sopState")
        assert issue_q9["degraded"]["code"] == issue_q9["sopState"], issue_q9.get("degraded")
        assert issue_q9.get("plan") is None and issue_q9.get("stages") == [], "issue Q9 must degrade"
        issue_q10 = q10("issueDone", "carol")
        assert issue_q10["bundles"] and issue_q10["bundles"][0]["acceptanceEligible"] is True, issue_q10

        # -- negative semantics ---------------------------------------------
        unknown = self._request_raw(
            "GET",
            "/v1/tasks/task-999/sop",
            port=self.coord_port,
            headers=actor_headers("carol"),
            expected=None,
        )
        assert unknown[0] == 404, unknown
        bad_limit = self._request_raw(
            "GET",
            f"/v1/tasks/{tasks['done']['taskId']}/evidence-bundles?limit=21",
            port=self.coord_port,
            headers=actor_headers("carol"),
            expected=None,
        )
        assert bad_limit[0] == 400 and bad_limit[1].get("code") == "INVALID_REQUEST", bad_limit
        q9_bad_query = self._request_raw(
            "GET",
            f"/v1/tasks/{tasks['done']['taskId']}/sop?limit=10",
            port=self.coord_port,
            headers=actor_headers("carol"),
            expected=None,
        )
        assert q9_bad_query[0] == 400, q9_bad_query
        unknown_run = self._request_raw(
            "GET",
            f"/v1/tasks/{tasks['done']['taskId']}/sop?runId=run-999",
            port=self.coord_port,
            headers=actor_headers("carol"),
            expected=None,
        )
        assert unknown_run[0] == 404, unknown_run
        node_sops = self.coord(
            "GET",
            "/v1/sops",
            headers=self._node_headers("N10", "node-sops"),
            expected=(403,),
        )
        assert node_sops.get("code") == "NODE_FORBIDDEN", node_sops
        node_q9 = self.coord(
            "GET",
            f"/v1/tasks/{tasks['running']['taskId']}/sop",
            headers=self._node_headers("N10", "node-q9"),
            expected=(200,),
        )
        assert node_q9["sopState"] == "ACTIVE", node_q9.get("sopState")

        # -- TaskSummary additive list fields ------------------------------
        # Stage 4 seeds >=200 tasks; page through so all Stage 1/2 tasks are
        # still visible to this assertion. Earlier stages fit on one page.
        if self.stage4:
            task_list = self.coord(
                "GET",
                f"/v1/tasks?projectId={POPULATED_PROJECT}&limit=100",
                actor="carol",
            )
            items = list(task_list.get("items") or [])
            pages = 1
            while task_list.get("hasMore") and task_list.get("nextCursor") and pages < 10:
                task_list = self.coord(
                    "GET",
                    f"/v1/tasks?projectId={POPULATED_PROJECT}&limit=100&afterCursor={task_list['nextCursor']}",
                    actor="carol",
                )
                items.extend(task_list.get("items") or [])
                pages += 1
        else:
            task_list = self.coord(
                "GET", f"/v1/tasks?projectId={POPULATED_PROJECT}", actor="carol"
            )
            items = task_list.get("items") or []
        # p6Progress is created by alice with no approval/current run, so it is
        # not in carol's owner/approver-scoped task list (direct GET still works).
        expected_item_count = (len(tasks) - 1) if self.stage3b else (23 if self.stage3a else 16)
        assert len(items) == expected_item_count, (len(items), expected_item_count)
        summaries = {item["taskId"]: item for item in items}
        expected_pending = {
            "done": 0,
            "running": 0,
            "queued": 0,
            "issueDone": 0,
            "pendingMaker": 1,
            "pendingQuorumZero": 1,
            "pendingQuorumPartial": 1,
            "finalExpired": 0,
            "a1Expired": 0,
            "blockedLease": 0,
            "a1Pending": 1,
            "a1Partial": 1,
            "legacyUnsupported": 0,
            "finalRevoked": 0,
            "finalTakeover": 0,
            "conflict": 1,
            **(
                {
                    "a1Decision": 1,
                    "a2Decision": 1,
                    "staleDecision": 1,
                    "doubleClick": 1,
                    "holdTask": 0,
                    "handoffQ6": 0,
                    "keyboardDecision": 1,
                }
                if self.stage3a
                else {}
            ),
            **(
                {
                    "p3Holding": 0,
                    "p3Waiting": 1,
                    "p3Revision": 0,
                    "p4Running": 0,
                    "p4Cancel": 0,
                    "p4ReplanHolding": 0,
                    "p4ReplanWaiting": 1,
                    "p4Degraded": 0,
                    "steerRunning": 0,
                    "steerCorrecting": 0,
                    "p6Holding": 0,
                    "p6Waiting": 1,
                    "p6Acceptance": 1,
                    "p6Progress": 0,
                }
                if self.stage3b
                else {}
            ),
        }
        for key, expected_count in expected_pending.items():
            if tasks[key]["taskId"] not in summaries:
                assert key == "p6Progress" and self.stage3b, (key, "missing from carol list")
                continue
            item = summaries[tasks[key]["taskId"]]
            assert "instructionPreview" in item, (key, sorted(item))
            assert "pendingApprovalCount" in item, (key, sorted(item))
            assert item["pendingApprovalCount"] == expected_count, (
                key,
                item["pendingApprovalCount"],
            )
            preview = item["instructionPreview"]
            assert preview is None or (
                isinstance(preview, str)
                and "\n" not in preview
                and "\r" not in preview
                and len(preview) <= 200
            ), (key, preview)
        assert summaries[tasks["done"]["taskId"]]["instructionPreview"] == "Update footer copy"
        assert summaries[tasks["a1Pending"]["taskId"]]["instructionPreview"] == "Review pending correction"
        issue_preview = summaries[tasks["issueDone"]["taskId"]]["instructionPreview"]
        assert issue_preview and issue_preview.startswith("只修改前端页面"), issue_preview
        assert summaries[tasks["legacyUnsupported"]["taskId"]]["instructionPreview"] == "Legacy SOP demo"

        # -- read-only after comparison ------------------------------------
        after_overview = self.coord(
            "GET", f"/v1/projects/{POPULATED_PROJECT}/overview", actor="carol"
        )
        after_db_counts = db_row_counts()
        assert after_db_counts == before_db_counts, (
            "Q9/Q10 changed DB row counts",
            {k: (before_db_counts[k], after_db_counts.get(k)) for k in before_db_counts if before_db_counts[k] != after_db_counts.get(k)},
        )
        assert after_overview["tasks"] == before_overview["tasks"], "Q9/Q10 mutated tasks"
        assert after_overview["approvals"] == before_overview["approvals"], "Q9/Q10 mutated approvals"
        assert after_overview["queue"] == before_overview["queue"], "Q9/Q10 mutated queue"
        for key, actor in (
            ("done", "carol"),
            ("running", "carol"),
            ("finalExpired", "alice"),
            ("pendingQuorumPartial", "alice"),
            ("a1Expired", "alice"),
            ("blockedLease", "carol"),
            ("a1Pending", "alice"),
            ("a1Partial", "alice"),
            ("legacyUnsupported", "carol"),
            ("finalRevoked", "carol"),
            ("finalTakeover", "alice"),
            ("conflict", "alice"),
        ):
            after = self.task_detail(tasks[key]["taskId"], actor=actor)
            before = before_tasks[key]
            assert after["rev"] == before["rev"] and after["phase"] == before["phase"], (
                key,
                "Q9/Q10 mutated task",
            )
        for key in (
            "pendingMaker",
            "pendingQuorumZero",
            "pendingQuorumPartial",
            "finalExpired",
            "a1Expired",
            "a1Pending",
            "a1Partial",
            "finalRevoked",
            "finalTakeover",
            "conflict",
        ):
            after = self.approval_detail(tasks[key]["approvalId"])
            before = before_approvals[key]
            assert after["state"] == before["state"], (key, "Q9/Q10 mutated approval state")
            assert after["decisionCount"] == before["decisionCount"], (
                key,
                "Q9/Q10 mutated approval decisions",
            )

        return {
            "stage": 2,
            "profile": "stage2-readonly-profile-a",
            "catalog": {
                "count": len(sop_items),
                "sopRef": builtin[0]["sopRef"],
                "stageCount": builtin[0]["stageCount"],
                "workflowDigest": builtin[0]["workflowDigest"],
                "gates": len(detail.get("gates", [])),
                "allowedActions": len(detail.get("allowedActions", [])),
            },
            "q9": {
                "done": {
                    "sopState": done_q9["sopState"],
                    "currentStage": done_q9["currentStage"]["stageId"],
                    "stages": stage_states(done_q9),
                    "gates": done_gates,
                },
                "running": {
                    "sopState": running_q9["sopState"],
                    "currentStage": running_q9["currentStage"]["stageId"],
                    "stages": stage_states(running_q9),
                    "gates": gate_statuses(running_q9),
                },
                "a1Pending": {
                    "sopState": a1_q9["a1Pending"]["sopState"],
                    "currentStage": a1_q9["a1Pending"]["currentStage"]["stageId"],
                    "stages": stage_states(a1_q9["a1Pending"]),
                    "gates": gate_statuses(a1_q9["a1Pending"]),
                },
                "a1Partial": {
                    "sopState": a1_q9["a1Partial"]["sopState"],
                    "currentStage": a1_q9["a1Partial"]["currentStage"]["stageId"],
                    "stages": stage_states(a1_q9["a1Partial"]),
                    "gates": gate_statuses(a1_q9["a1Partial"]),
                },
                "pendingQuorumPartial": {
                    "sopState": final_q9["pendingQuorumPartial"]["sopState"],
                    "currentStage": final_q9["pendingQuorumPartial"]["currentStage"]["stageId"],
                    "stages": stage_states(final_q9["pendingQuorumPartial"]),
                    "gates": gate_statuses(final_q9["pendingQuorumPartial"]),
                },
                "finalExpired": {
                    "sopState": final_expired_q9["sopState"],
                    "currentStage": final_expired_q9["currentStage"]["stageId"],
                    "currentStageState": final_expired_q9["currentStage"]["state"],
                    "blockedReason": final_expired_q9["blockedReason"],
                    "stages": stage_states(final_expired_q9),
                    "gates": gate_statuses(final_expired_q9),
                },
                "finalRevoked": {
                    "sopState": final_revoked_q9["sopState"],
                    "currentStage": final_revoked_q9["currentStage"]["stageId"],
                    "currentStageState": final_revoked_q9["currentStage"]["state"],
                    "blockedReason": final_revoked_q9["blockedReason"],
                    "stages": stage_states(final_revoked_q9),
                    "gates": gate_statuses(final_revoked_q9),
                },
                "finalTakeover": {
                    "sopState": final_takeover_q9["sopState"],
                    "currentStage": final_takeover_q9["currentStage"]["stageId"],
                    "currentStageState": final_takeover_q9["currentStage"]["state"],
                    "blockedReason": final_takeover_q9["blockedReason"],
                    "historical": final_takeover_q9["run"]["historical"],
                    "stages": stage_states(final_takeover_q9),
                    "gates": gate_statuses(final_takeover_q9),
                },
                "a1Expired": {
                    "sopState": a1_expired_q9["sopState"],
                    "currentStage": a1_expired_q9["currentStage"]["stageId"],
                    "currentStageState": a1_expired_q9["currentStage"]["state"],
                    "blockedReason": a1_expired_q9["blockedReason"],
                    "stages": stage_states(a1_expired_q9),
                    "gates": gate_statuses(a1_expired_q9),
                },
                "blockedLease": {
                    "sopState": blocked_q9["sopState"],
                    "currentStage": blocked_q9["currentStage"]["stageId"],
                    "currentStageState": blocked_q9["currentStage"]["state"],
                    "blockedReason": blocked_q9["blockedReason"],
                    "stages": stage_states(blocked_q9),
                    "gates": gate_statuses(blocked_q9),
                },
                "conflict": {
                    "sopState": conflict_q9["sopState"],
                    "currentStage": conflict_q9.get("currentStage"),
                    "blockedReason": conflict_q9["blockedReason"],
                    "stages": stage_states(conflict_q9),
                    "gates": gate_statuses(conflict_q9),
                },
                "legacyUnsupported": {
                    "sopState": legacy_q9["sopState"],
                    "degraded": legacy_q9["degraded"],
                },
                "issueDone": {
                    "sopState": issue_q9["sopState"],
                    "degraded": issue_q9["degraded"],
                },
                "approverRead": {
                    "pendingQuorumPartial": "ACTIVE",
                    "a1Pending": "ACTIVE",
                    "a1Partial": "ACTIVE",
                },
            },
            "q10": {
                "done": {
                    "bundleId": done_bundle["bundleId"],
                    "acceptanceEligible": done_bundle["acceptanceEligible"],
                    "planRef": done_bundle["planRef"],
                    "workspaceRev": done_bundle["workspaceRev"],
                    "digest": done_bundle["digest"],
                    "assertions": [
                        {
                            "assertionId": a["assertionId"],
                            "status": a["status"],
                        }
                        for a in done_bundle["assertions"]
                    ],
                },
                "pendingQuorumPartial": {
                    "count": len(
                        self.coord(
                            "GET",
                            f"/v1/tasks/{tasks['pendingQuorumPartial']['taskId']}/evidence-bundles",
                            actor="alice",
                        )["bundles"]
                    )
                },
                "legacyUnsupported": {"count": 0},
                "issueDone": {
                    "count": len(issue_q10["bundles"]),
                    "eligible": issue_q10["bundles"][0]["acceptanceEligible"],
                },
                "finalExpired": {
                    "count": len(q10("finalExpired", "alice")["bundles"]),
                    "eligible": q10("finalExpired", "alice")["bundles"][0]["acceptanceEligible"],
                },
                "finalRevoked": {
                    "count": len(q10("finalRevoked", "carol")["bundles"]),
                    "eligible": q10("finalRevoked", "carol")["bundles"][0]["acceptanceEligible"],
                },
                "finalTakeoverOldRun": {
                    "count": len(old_bundle_q10["bundles"]),
                    "eligible": old_bundle_q10["bundles"][0]["acceptanceEligible"],
                    "runId": old_bundle_q10["runId"],
                },
                "a1Expired": {"count": 0},
                "blockedLease": {"count": 0},
                "conflict": {
                    "count": len(conflict_q10["bundles"]),
                    "eligible": [b["acceptanceEligible"] for b in conflict_q10["bundles"]],
                },
            },
            "taskSummary": {
                "count": len(items),
                "pendingApprovalCount": {
                    key: summaries[tasks[key]["taskId"]]["pendingApprovalCount"]
                    for key in expected_pending
                    if tasks[key]["taskId"] in summaries
                },
                "instructionPreview": {
                    key: summaries[tasks[key]["taskId"]]["instructionPreview"]
                    for key in expected_pending
                    if tasks[key]["taskId"] in summaries
                },
            },
            "readOnly": {
                "overviewTasksUnchanged": True,
                "overviewApprovalsUnchanged": True,
                "queueUnchanged": True,
                "taskRevsUnchanged": True,
                "approvalStatesUnchanged": True,
                "dbRowCountsUnchanged": True,
                "dbTables": len(before_db_counts),
                "dbRows": sum(before_db_counts.values()),
            },
            "auth": {
                "nodeSops": 403,
                "nodeQ9Assigned": 200,
                "operatorQ9": operator_status[0],
                "approverQ9Q10": "200",
            },
            "negative": {
                "unknownTask": 404,
                "limit21": 400,
                "q9Limit": 400,
                "unknownRun": 404,
            },
            "leaseRenewal": getattr(self, "_renewed_leases", []),
        }

    def _verify_stage3a(self) -> dict[str, Any]:
        """Verify the Stage 3A fixture states through read-only APIs."""
        tasks = self.state["tasks"]

        def db_row_counts() -> dict[str, int]:
            tables = self.store.query_all(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
            counts: dict[str, int] = {}
            for row in tables:
                name = row["name"]
                counts[name] = int(
                    self.store.query_one(f'SELECT COUNT(*) AS c FROM "{name}"')["c"]
                )
            return counts

        before_counts = db_row_counts()
        before_overview = self.coord(
            "GET", f"/v1/projects/{POPULATED_PROJECT}/overview", actor="carol"
        )

        def q9(key: str, actor: str, suffix: str = "") -> dict[str, Any]:
            return self.coord(
                "GET",
                f"/v1/tasks/{tasks[key]['taskId']}/sop{suffix}",
                actor=actor,
                expected=(200,),
            )

        def q10(key: str, actor: str, suffix: str = "") -> dict[str, Any]:
            return self.coord(
                "GET",
                f"/v1/tasks/{tasks[key]['taskId']}/evidence-bundles{suffix}",
                actor=actor,
                expected=(200,),
            )

        def q10_row(q9_body: dict[str, Any]) -> dict[str, Any]:
            return {
                "sopState": q9_body["sopState"],
                "current": (
                    {
                        "stageId": q9_body["currentStage"]["stageId"],
                        "state": q9_body["currentStage"]["state"],
                    }
                    if q9_body.get("currentStage")
                    else None
                ),
            }

        # -- A1 CORRECTION 0/2 ---------------------------------------------
        a1_task = self.task_detail(tasks["a1Decision"]["taskId"], actor="alice")
        assert a1_task["phase"] == "WAITING_DECISION", a1_task
        assert a1_task["creator"] == "alice@example.com", a1_task
        a1 = self.approval_detail(tasks["a1Decision"]["approvalId"])
        assert a1["kind"] == "CORRECTION" and a1["state"] == "PENDING", a1
        assert a1["requiredApprovals"] == 2 and a1["decisionCount"] == 0, a1
        assert a1["executable"] is True, a1
        assert a1["choices"] == ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"], a1
        for field in ("taskId", "runId", "nodeId", "epoch", "goalVersion", "planRef", "originalActionDigest", "replacementPlanDigest"):
            assert field in (a1.get("boundFacts") or {}), (field, a1.get("boundFacts"))
        a1_q9 = q9("a1Decision", "alice")
        assert a1_q9["sopState"] == "ACTIVE" and a1_q9["currentStage"]["stageId"] == "S50" and a1_q9["currentStage"]["state"] == "WAITING", a1_q9
        assert q10("a1Decision", "alice")["bundles"] == []

        # -- A2 FINAL 1/2 (erin decided; carol eligible) -------------------
        a2_task = self.task_detail(tasks["a2Decision"]["taskId"], actor="alice")
        assert a2_task["phase"] == "AWAITING_ACCEPTANCE", a2_task
        a2 = self.approval_detail(tasks["a2Decision"]["approvalId"])
        assert a2["kind"] == "FINAL" and a2["state"] == "PENDING", a2
        assert a2["requiredApprovals"] == 2 and a2["decisionCount"] == 1, a2
        assert a2["approvalsRemaining"] == 1 and a2["executable"] is True, a2
        assert [d["actor"] for d in a2["decisions"]] == ["erin@example.com"], a2["decisions"]
        assert a2["choices"] == ["ACCEPT", "RETURN"], a2
        assert isinstance((a2.get("boundFacts") or {}).get("preview"), dict), a2.get("boundFacts")
        a2_q9 = q9("a2Decision", "alice")
        assert a2_q9["sopState"] == "ACTIVE" and a2_q9["currentStage"]["stageId"] == "S70" and a2_q9["currentStage"]["state"] == "WAITING", a2_q9
        a2_bundles = q10("a2Decision", "alice")["bundles"]
        assert len(a2_bundles) == 1 and a2_bundles[0]["acceptanceEligible"] is True, a2_bundles

        # -- Stale-decision + double-click tasks ---------------------------
        stale_task = self.task_detail(tasks["staleDecision"]["taskId"], actor="alice")
        assert stale_task["phase"] == "AWAITING_ACCEPTANCE", stale_task
        stale = self.approval_detail(tasks["staleDecision"]["approvalId"])
        assert stale["kind"] == "FINAL" and stale["state"] == "PENDING", stale
        assert stale["requiredApprovals"] == 1 and stale["decisionCount"] == 0 and stale["executable"] is True, stale
        assert isinstance((stale.get("boundFacts") or {}).get("preview"), dict), stale.get("boundFacts")
        double = self.approval_detail(tasks["doubleClick"]["approvalId"])
        assert double["kind"] == "FINAL" and double["state"] == "PENDING", double
        assert double["requiredApprovals"] == 1 and double["decisionCount"] == 0 and double["executable"] is True, double
        assert "preview" not in (double.get("boundFacts") or {}), double.get("boundFacts")
        assert q10("doubleClick", "alice")["bundles"][0]["acceptanceEligible"] is True
        keyboard = self.approval_detail(tasks["keyboardDecision"]["approvalId"])
        assert keyboard["kind"] == "FINAL" and keyboard["state"] == "PENDING", keyboard
        assert keyboard["requiredApprovals"] == 1 and keyboard["decisionCount"] == 0 and keyboard["executable"] is True, keyboard
        assert keyboard["choices"] == ["ACCEPT", "RETURN"], keyboard
        assert isinstance((keyboard.get("boundFacts") or {}).get("preview"), dict), keyboard.get("boundFacts")

        # -- Self (maker-checker) task -------------------------------------
        self_task = self.task_detail(tasks["pendingMaker"]["taskId"], actor="alice")
        assert self_task["creator"] == "alice@example.com", self_task
        policy = self_task.get("approvalPolicy") or {}
        assert policy.get("makerChecker") is True or self_task.get("makerCheckerRequired") is True, self_task
        self_approval = self.approval_detail(tasks["pendingMaker"]["approvalId"])
        assert self_approval["kind"] == "FINAL" and self_approval["state"] == "PENDING", self_approval
        assert self_approval["executable"] is True and self_approval["requiredApprovals"] == 1, self_approval
        assert isinstance((self_approval.get("boundFacts") or {}).get("preview"), dict), self_approval.get("boundFacts")

        # -- Holdable RUNNING task -----------------------------------------
        hold_task = self.task_detail(tasks["holdTask"]["taskId"], actor="carol")
        assert hold_task["phase"] == "RUNNING" and hold_task["creator"] == "carol@example.com", hold_task
        hold_q9 = q9("holdTask", "carol")
        assert hold_q9["sopState"] == "ACTIVE" and hold_q9["currentStage"]["stageId"] == "S40" and hold_q9["currentStage"]["state"] == "ACTIVE", hold_q9

        # -- Handoff + Q6 + events -----------------------------------------
        hq = tasks["handoffQ6"]
        hq_task = self.task_detail(hq["taskId"], actor="alice")
        assert hq_task["phase"] == "RUNNING", hq_task
        assert hq_task["currentRunId"] == hq["runId"] and str(hq_task["currentRunEpoch"]) == hq["epoch"], hq_task
        handoff = hq_task.get("latestHandoff")
        assert isinstance(handoff, dict), hq_task.get("latestHandoff")
        assert handoff["fromRunId"] == hq["oldRunId"] and handoff["toRunId"] == hq["runId"], handoff
        assert handoff["fromEpoch"] == "1" and handoff["toEpoch"] == "2", handoff
        assert handoff["priorBundleEligible"] is True and handoff["priorManifestCount"] == 1, handoff
        assert handoff["priorApprovalCount"] == 1 and handoff["priorApprovals"][0]["state"] == "SUPERSEDED", handoff
        assert handoff["priorManifests"]["count"] == 1 and handoff["priorManifests"]["digests"] == [hq["manifestDigest"]], handoff
        assert handoff["truncated"] is False and handoff["unresolvedEffects"] == [], handoff
        assert handoff["assertionSummary"]["PASS"] == 1, handoff["assertionSummary"]
        assert isinstance(handoff.get("handoffDigest"), str), handoff
        hq_q9 = q9("handoffQ6", "alice")
        assert hq_q9["sopState"] == "ACTIVE" and hq_q9["currentStage"]["stageId"] == "S40" and hq_q9["currentStage"]["state"] == "ACTIVE", hq_q9
        assert hq_q9["run"]["historical"] is False, hq_q9["run"]
        assert q10("handoffQ6", "alice")["bundles"] == [], "new run should have no bundle yet"
        old_bundles = q10("handoffQ6", "alice", f"?runId={hq['oldRunId']}")["bundles"]
        assert len(old_bundles) == 1 and old_bundles[0]["acceptanceEligible"] is True, old_bundles
        assert old_bundles[0]["bundleId"] == hq["priorBundleId"], old_bundles
        manifests = self.coord("GET", f"/v1/tasks/{hq['taskId']}/context-manifests", actor="alice")
        assert len(manifests["items"]) == 1, manifests
        manifest = manifests["items"][0]
        assert manifest["manifestId"] == hq["manifestId"] and manifest["runId"] == hq["oldRunId"], manifest
        assert manifest["manifestDigest"] == hq["manifestDigest"], manifest
        body = manifest["manifest"]
        assert body["p0Digest"] == "sha256:ui-stage3a-p0-goal-1", body
        assert len(body["includedEvidence"]) == 2 and len(body["omittedEntries"]) == 1, body
        assert body["renderer"]["name"] == "agentconsistency-context-policy", body
        assert body["tokenEstimate"]["value"] == 1200, body
        events = self.coord("GET", f"/v1/tasks/{hq['taskId']}/events?limit=100", actor="alice")
        assert len(events["items"]) >= 6, events
        assert events["items"][0]["taskId"] == hq["taskId"], events["items"][0]
        assert all(item.get("kind") for item in events["items"]), events["items"][:3]

        after_counts = db_row_counts()
        assert after_counts == before_counts, (
            "Stage 3A verification reads changed DB row counts",
            {k: (before_counts[k], after_counts.get(k)) for k in before_counts if before_counts[k] != after_counts.get(k)},
        )
        after_overview = self.coord(
            "GET", f"/v1/projects/{POPULATED_PROJECT}/overview", actor="carol"
        )
        assert after_overview["tasks"] == before_overview["tasks"], "Stage 3A verification reads changed overview.tasks"
        assert after_overview["approvals"] == before_overview["approvals"], "Stage 3A verification reads changed overview.approvals"

        return {
            "stage": 3,
            "taskCount": len(tasks),
            "a1Decision": {
                "taskId": tasks["a1Decision"]["taskId"],
                "approvalId": tasks["a1Decision"]["approvalId"],
                "state": a1["state"],
                "requiredApprovals": a1["requiredApprovals"],
                "choices": a1["choices"],
                "q9": q10_row(a1_q9),
            },
            "a2Decision": {
                "taskId": tasks["a2Decision"]["taskId"],
                "approvalId": tasks["a2Decision"]["approvalId"],
                "state": a2["state"],
                "requiredApprovals": a2["requiredApprovals"],
                "decisionCount": a2["decisionCount"],
                "remaining": a2["approvalsRemaining"],
                "decidedBy": [d["actor"] for d in a2["decisions"]],
                "q9": q10_row(a2_q9),
            },
            "staleDecision": {"taskId": tasks["staleDecision"]["taskId"], "approvalId": tasks["staleDecision"]["approvalId"], "preview": True},
            "doubleClick": {"taskId": tasks["doubleClick"]["taskId"], "approvalId": tasks["doubleClick"]["approvalId"], "preview": False},
            "keyboardDecision": {"taskId": tasks["keyboardDecision"]["taskId"], "approvalId": tasks["keyboardDecision"]["approvalId"]},
            "selfMaker": {"taskId": tasks["pendingMaker"]["taskId"], "approvalId": tasks["pendingMaker"]["approvalId"], "creator": self_task["creator"], "executable": self_approval["executable"]},
            "holdTask": {"taskId": tasks["holdTask"]["taskId"], "runId": hold_task["currentRunId"], "phase": hold_task["phase"], "q9": q10_row(hold_q9)},
            "handoffQ6": {
                "taskId": hq["taskId"],
                "oldRunId": hq["oldRunId"],
                "runId": hq["runId"],
                "manifestId": hq["manifestId"],
                "handoffId": hq["handoffId"],
                "handoffDigest": hq["handoffDigest"],
                "events": len(events["items"]),
                "priorBundleId": handoff["priorBundleId"],
                "priorApprovalCount": handoff["priorApprovalCount"],
                "priorManifestCount": handoff["priorManifestCount"],
                "q9": q10_row(hq_q9),
            },
            "readOnly": {
                "dbRowCountsUnchanged": True,
                "dbTables": len(before_counts),
                "dbRows": sum(before_counts.values()),
                "overviewTasksUnchanged": True,
                "overviewApprovalsUnchanged": True,
            },
            "leaseRenewal": getattr(self, "_renewed_leases", []),
        }

    # -- state -------------------------------------------------------------
    def _verify_stage3b(self) -> dict[str, Any]:
        """Verify Stage 3B fixture states through read-only APIs."""
        tasks = self.state["tasks"]
        nodes = self.coord("GET", f"/v1/projects/{POPULATED_PROJECT}/nodes", actor="alice")
        node_items = {item["nodeId"]: item for item in nodes["nodes"]}
        assert node_items["N10"]["online"] is True, node_items
        assert node_items["N11"]["online"] is True, node_items
        assert node_items["N3"]["online"] is False, node_items

        def detail(key: str, actor: str | None = None) -> dict[str, Any]:
            actor = actor or tasks[key]["creator"].split("@")[0]
            return self.task_detail(tasks[key]["taskId"], actor=actor)

        p3h = detail("p3Holding", "alice")
        assert p3h["phase"] == "HOLDING" and p3h["goalVersion"] == "2", p3h
        goal = p3h.get("goal") or {}
        assert isinstance(goal.get("allow"), list) and goal["allow"] and isinstance(goal["allow"][0], dict), goal
        assert any(c.get("clauseId") == "C-ALLOW-STAGE3B" for c in goal["allow"]), goal["allow"]
        assert goal["allow"][0].get("objectRef") and goal["allow"][0].get("action"), goal["allow"][0]
        p3h_a1 = self.approval_detail(tasks["p3Holding"]["approvalId"])
        assert p3h_a1["state"] == "DECIDED" and p3h_a1["choice"] == "REPLAN", p3h_a1

        p3w = detail("p3Waiting", "alice")
        assert p3w["phase"] == "WAITING_DECISION" and p3w["goalVersion"] == "2", p3w
        p3w_a1 = self.approval_detail(tasks["p3Waiting"]["approvalId"])
        assert p3w_a1["kind"] == "CORRECTION" and p3w_a1["state"] == "PENDING", p3w_a1
        assert p3w_a1["requiredApprovals"] == 2 and p3w_a1["decisionCount"] == 0 and p3w_a1["executable"] is True, p3w_a1

        p3r = detail("p3Revision", "alice")
        assert p3r["phase"] == "WAITING_DECISION" and p3r["goalVersion"] == "1", p3r
        p3r_a1 = self.approval_detail(tasks["p3Revision"]["approvalId"])
        assert p3r_a1["state"] == "DECIDED" and p3r_a1["choice"] == "REQUEST_REVISION", p3r_a1

        for key, phase in (
            ("p4Running", "RUNNING"),
            ("p4Cancel", "RUNNING"),
            ("p4ReplanHolding", "HOLDING"),
            ("p4ReplanWaiting", "WAITING_DECISION"),
            ("steerRunning", "RUNNING"),
            ("steerCorrecting", "CORRECTING"),
            ("p6Holding", "HOLDING"),
            ("p6Waiting", "WAITING_DECISION"),
            ("p6Acceptance", "AWAITING_ACCEPTANCE"),
        ):
            item = detail(key, tasks[key]["creator"].split("@")[0])
            assert item["phase"] == phase, (key, item["phase"], phase)
            if key == "p6Progress":
                continue
        for key in ("p4ReplanWaiting", "p6Waiting", "p6Acceptance"):
            approval = self.approval_detail(tasks[key]["approvalId"])
            assert approval["state"] == "PENDING", (key, approval["state"])

        p4d = detail("p4Degraded", "carol")
        assert p4d["phase"] == "STOPPING", p4d
        latest = p4d.get("latestControlCommand") or {}
        assert latest.get("kind") == "CANCEL_RUN" and latest.get("status") == "UNSUPPORTED", latest
        assert (latest.get("nativeReceipt") or {}).get("status") == "UNSUPPORTED", latest

        p6p = detail("p6Progress", "alice")
        assert p6p["phase"] == "QUEUED", p6p
        takeover = p6p.get("latestTakeover") or {}
        assert takeover.get("state") == "EXPORT_PENDING" and takeover.get("targetNodeId") == "N11", takeover

        return {
            "nodes": {node: {"online": item["online"]} for node, item in sorted(node_items.items())},
            "phases": {
                key: detail(key)["phase"]
                for key in (
                    "p3Holding",
                    "p3Waiting",
                    "p3Revision",
                    "p4Running",
                    "p4Cancel",
                    "p4ReplanHolding",
                    "p4ReplanWaiting",
                    "p4Degraded",
                    "steerRunning",
                    "steerCorrecting",
                    "p6Holding",
                    "p6Waiting",
                    "p6Acceptance",
                    "p6Progress",
                )
            },
            "p3HoldingGoalVersion": p3h["goalVersion"],
            "p3HoldingClauses": len(goal.get("allow") or []),
            "p4Degraded": {"phase": p4d["phase"], "commandStatus": latest.get("status"), "kind": latest.get("kind")},
            "p6Progress": {"phase": p6p["phase"], "takeoverState": takeover.get("state"), "targetNodeId": takeover.get("targetNodeId")},
        }

    def _verify_stage4(self) -> dict[str, Any]:
        """Verify Stage 4 fixture states through read-only APIs."""
        tasks = self.state["tasks"]
        meta = self.state["stage4"]
        expected_total = 241 if self.stage7 else (234 if self.stage5 else 233)
        expected_project_list = 240 if self.stage7 else (233 if self.stage5 else 232)
        assert len(tasks) == expected_total, len(tasks)

        # Bulk queued tasks are real tasks with goal v1 and no controls/takeover.
        for key in ("bulk001", "bulk042", "bulk090", "bulk180"):
            detail = self.task_detail(tasks[key]["taskId"], actor="carol")
            assert detail["phase"] == "QUEUED", (key, detail["phase"])
            assert detail["goalVersion"] == "1", (key, detail["goalVersion"])
            assert detail.get("latestControlCommand") is None, (key, detail.get("latestControlCommand"))
            assert detail.get("latestTakeover") is None, (key, detail.get("latestTakeover"))
            assert tasks[key]["title"] in (detail.get("goal") or {}).get("instructionRef", ""), (key, detail.get("goal"))

        # Running tasks have a real current run + epoch and renew leases.
        for key in ("s4Run01", "s4Run07", "s4Run14"):
            detail = self.task_detail(tasks[key]["taskId"], actor="carol")
            assert detail["phase"] == "RUNNING", (key, detail["phase"])
            assert detail.get("currentRunId") and detail.get("currentRunEpoch") is not None, (key, detail)

        # Carol's loaded task list: page through projectId + creator=carol.
        items: list[dict[str, Any]] = []
        cursor = ""
        pages = 0
        while pages < 10:
            query = "/v1/tasks?projectId=P9&creator=carol%40example.com&limit=100"
            if cursor:
                query += f"&afterCursor={cursor}"
            page = self.coord("GET", query, actor="carol")
            items.extend(page.get("items") or [])
            pages += 1
            if not page.get("hasMore") or not page.get("nextCursor"):
                break
            cursor = page["nextCursor"]
        carol_ids = {item["taskId"] for item in items}
        assert len(carol_ids) == len(items), "duplicate task ids across pages"
        assert len(carol_ids) >= 200, len(carol_ids)
        # The native list (approver queue for carol) pages through the project
        # list: own + maker-checker rows in P9 = all tasks except p6Progress.
        list_items: list[dict[str, Any]] = []
        list_cursor = ""
        list_pages = 0
        while list_pages < 10:
            query = "/v1/tasks?projectId=P9&limit=100"
            if list_cursor:
                query += f"&afterCursor={list_cursor}"
            page = self.coord("GET", query, actor="carol")
            list_items.extend(page.get("items") or [])
            list_pages += 1
            if not page.get("hasMore") or not page.get("nextCursor"):
                break
            list_cursor = page["nextCursor"]
        list_ids = {item["taskId"] for item in list_items}
        assert len(list_ids) == expected_project_list, len(list_ids)
        assert tasks["p6Progress"]["taskId"] not in list_ids, "p6Progress should be outside carol project list"
        for key in ("bulk001", "bulk180", "s4Run01", "s4Run14", "s4SelfMaker", "s4PartialQuorum"):
            assert tasks[key]["taskId"] in list_ids, key
        for key in ("bulk001", "bulk180", "s4Run01", "s4Run14", "s4SelfMaker"):
            assert tasks[key]["taskId"] in carol_ids, key
        for key in ("s4PartialQuorum", "p3Holding", "p6Acceptance"):
            assert tasks[key]["taskId"] not in carol_ids, key

        # Needs-you queue: s4PartialQuorum is in carol's queue; s4SelfMaker is
        # self/maker-checker and therefore not approvable by carol.
        overview = self.coord("GET", f"/v1/projects/{POPULATED_PROJECT}/overview", actor="carol")
        queue_ids = {item["approvalId"] for item in overview.get("queue", [])}
        assert meta["s4PartialQuorumApprovalId"] in queue_ids, queue_ids
        assert meta["s4SelfMakerApprovalId"] not in queue_ids, queue_ids

        # s4SelfMaker: carol is creator (maker) + approver; FINAL N=1 pending.
        self_tid = tasks["s4SelfMaker"]["taskId"]
        self_detail = self.task_detail(self_tid, actor="carol")
        assert self_detail["phase"] == "AWAITING_ACCEPTANCE", self_detail
        assert self_detail["creator"] == "carol@example.com", self_detail
        self_approval = self.approval_detail(tasks["s4SelfMaker"]["approvalId"])
        assert self_approval["kind"] == "FINAL" and self_approval["state"] == "PENDING", self_approval
        assert self_approval["requiredApprovals"] == 1 and self_approval["decisionCount"] == 0, self_approval
        assert self_approval["executable"] is True, self_approval

        # s4PartialQuorum: alice creator; FINAL N=2 with erin's ACCEPT (1/2).
        part_tid = tasks["s4PartialQuorum"]["taskId"]
        part_detail = self.task_detail(part_tid, actor="carol")
        assert part_detail["phase"] == "AWAITING_ACCEPTANCE", part_detail
        assert part_detail["creator"] == "alice@example.com", part_detail
        part_approval = self.approval_detail(tasks["s4PartialQuorum"]["approvalId"])
        assert part_approval["kind"] == "FINAL" and part_approval["state"] == "PENDING", part_approval
        assert part_approval["requiredApprovals"] == 2, part_approval
        assert part_approval["decisionCount"] == 1 and part_approval["approvalsRemaining"] == 1, part_approval
        decisions = part_approval.get("decisions") or []
        assert len(decisions) == 1 and decisions[0].get("actor") == "erin@example.com" and decisions[0].get("choice") == "ACCEPT", decisions
        assert part_approval["executable"] is True, part_approval

        return {
            "counts": {
                "totalTasks": len(tasks),
                "carolLoaded": len(items),
                "carolProjectListLoaded": len(list_items),
                "carolPages": pages,
                "bulkQueued": meta["bulkCount"],
                "running": meta["runningCount"],
                "preflightTasks": len(meta["preflightKeys"]),
                "carolQueue": len(overview.get("queue", [])),
            },
            "samples": {
                "bulk": {
                    key: {
                        "taskId": tasks[key]["taskId"],
                        "title": tasks[key]["title"],
                        "phase": self.task_detail(tasks[key]["taskId"], actor="carol")["phase"],
                    }
                    for key in ("bulk001", "bulk042", "bulk090", "bulk180")
                },
                "running": {
                    key: {
                        "taskId": tasks[key]["taskId"],
                        "title": tasks[key]["title"],
                        "runId": tasks[key]["runId"],
                        "epoch": tasks[key]["epoch"],
                    }
                    for key in ("s4Run01", "s4Run07", "s4Run14")
                },
            },
            "preflight": {
                "selfMaker": {
                    "taskId": self_tid,
                    "approvalId": tasks["s4SelfMaker"]["approvalId"],
                    "creator": self_detail["creator"],
                    "kind": self_approval["kind"],
                    "state": self_approval["state"],
                    "requiredApprovals": self_approval["requiredApprovals"],
                    "decisionCount": self_approval["decisionCount"],
                    "executable": self_approval["executable"],
                    "inCarolQueue": meta["s4SelfMakerApprovalId"] in queue_ids,
                },
                "partialQuorum": {
                    "taskId": part_tid,
                    "approvalId": tasks["s4PartialQuorum"]["approvalId"],
                    "creator": part_detail["creator"],
                    "kind": part_approval["kind"],
                    "state": part_approval["state"],
                    "requiredApprovals": part_approval["requiredApprovals"],
                    "decisionCount": part_approval["decisionCount"],
                    "approvalsRemaining": part_approval["approvalsRemaining"],
                    "decisions": decisions,
                    "inCarolQueue": meta["s4PartialQuorumApprovalId"] in queue_ids,
                },
            },
        }

    # ------------------------------------------------------------------
    # Stage 7A/7B fixtures (--stage7): rich multi-file diff previews,
    # truncated/malformed preview edge, and A3 decision-reason cases.
    # Additive only: --stage5 fixtures remain byte-identical (234 tasks).
    # ------------------------------------------------------------------
    def _stage7_hunk(self, old_start: int, new_start: int, body: list[str], *, declared_old: int | None = None, declared_new: int | None = None) -> str:
        """Build one unified-diff hunk with exact @@ counts from its body.

        ``declared_old``/``declared_new`` let the truncated edge fixture claim a
        longer range than the body actually contains (partial hunk).
        """
        old = sum(1 for line in body if not line.startswith("+") and not line.startswith("\\"))
        new = sum(1 for line in body if not line.startswith("-") and not line.startswith("\\"))
        old = old if declared_old is None else declared_old
        new = new if declared_new is None else declared_new
        return f"@@ -{old_start},{old} +{new_start},{new} @@\n" + "\n".join(body) + "\n"

    def _stage7_diff_stats(self, diff: str) -> tuple[int, int]:
        additions = deletions = 0
        for line in diff.splitlines():
            if line.startswith("+++") or line.startswith("---"):
                continue
            if line.startswith("+"):
                additions += 1
            elif line.startswith("-"):
                deletions += 1
        return additions, deletions

    def _stage7_file(self, path: str, status: str, diff: str, *, binary: bool = False, protected: bool = False, outside_allow: bool = False, truncated: bool = False) -> dict[str, Any]:
        additions, deletions = self._stage7_diff_stats(diff) if diff else (0, 0)
        item: dict[str, Any] = {
            "path": path,
            "status": status,
            "additions": additions,
            "deletions": deletions,
            "binary": binary,
            "protected": protected,
            "outsideAllow": outside_allow,
        }
        if truncated:
            item["truncated"] = True
        if diff:
            item["diff"] = diff
        return item

    def _stage7_rich_preview_files(self) -> list[dict[str, Any]]:
        """Rich multi-file unified diff for the Stage 7A viewer.

        8 files: two MODIFIED multi-hunk files with long context runs (foldable
        unchanged lines), one ADDED file with a no-newline marker, one DELETED
        file, one RENAMED file, plus binary / protected / outsideAllow markers.
        """
        index_hunk1 = self._stage7_hunk(
            8,
            8,
            [
                " <!doctype html>",
                ' <html lang="en">',
                " <head>",
                '   <meta charset="utf-8">',
                '   <meta name="viewport" content="width=device-width, initial-scale=1">',
                "   <title>Timeline Console</title>",
                '   <link rel="stylesheet" href="/web/styles.css">',
                '   <link rel="manifest" href="/manifest.webmanifest">',
                " </head>",
                " <body>",
                '   <main id="app">',
                '     <header class="app-header">',
                "       <h1>Timeline Console</h1>",
                '-      <p class="footer-note" id="footer">Old footer copy</p>',
                '+      <p class="footer-note" id="footer" data-stage="7">Updated footer copy — review mode</p>',
                '+      <p class="footer-meta" id="footerMeta">Release candidate r7</p>',
                "     </header>",
                '     <section id="timeline" aria-live="polite">',
                '       <div class="timeline-list" id="timelineList"></div>',
                "     </section>",
            ],
        )
        index_hunk2 = self._stage7_hunk(
            44,
            45,
            [
                '   <section id="status" class="status-panel">',
                "     <h2>Status</h2>",
                "     <ul>",
                '       <li data-status="queued">Queued</li>',
                '       <li data-status="running">Running</li>',
                '       <li data-status="done">Done</li>',
                "     </ul>",
                '-    <p id="statusFootnote">Static footnote</p>',
                '+    <p id="statusFootnote">Static footnote (reviewed)</p>',
                '+    <p id="statusRevision">Revision 7</p>',
                "   </section>",
                " </body>",
                " </html>",
            ],
        )
        css_hunk1 = self._stage7_hunk(
            1,
            1,
            [
                " :root {",
                "   --bg: #f6f7f9;",
                "   --fg: #1b1f24;",
                "-  --accent: #3b6fd8;",
                "+  --accent: #2f5fbf;",
                "   --muted: #5b6572;",
                " }",
            ],
        )
        css_hunk2 = self._stage7_hunk(
            36,
            36,
            [
                " .timeline-list {",
                "   display: grid;",
                "   gap: 8px;",
                "+  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));",
                " }",
                " ",
                " .ac-review-note { margin-top: 12px; }",
                " .ac-review-note textarea { min-height: 72px; }",
                " .ac-review-note .ac-wb-hint { margin-top: 4px; }",
                "+.ac-review-batch { margin-top: 12px; }",
                "+.ac-review-batch pre { max-height: 180px; overflow: auto; }",
                "+.ac-diff-row[data-row-type=\"add\"] { background: #e7f6ea; }",
                "+.ac-diff-row[data-row-type=\"remove\"] { background: #fdebea; }",
                "+.ac-diff-row[data-row-type=\"context\"] { color: #3c4652; }",
                "+.ac-diff-fold { color: #5b6572; }",
                " ",
                " .ac-review-note select { max-width: 100%; }",
            ],
        )
        workspace_hunk = self._stage7_hunk(
            1,
            1,
            [
                " // Workspace key helpers (renamed module).",
                "-export const WORKSPACE_KEY = \"workspace:v1\";",
                "+export const WORKSPACE_KEY = \"workspace:v2\";",
                " export function workspaceKey(taskId) {",
                "   return `${WORKSPACE_KEY}:${taskId}`;",
                " }",
            ],
        )
        schema_hunk = self._stage7_hunk(
            1,
            1,
            [
                " export const schemaVersion = \"1\";",
                "-export const diffBudget = 48000;",
                "+export const diffBudget = 64000;",
                " export const maxFiles = 64;",
            ],
        )
        guard_hunk = self._stage7_hunk(
            12,
            12,
            [
                " def check_write(path, allow, deny):",
                "     if path in deny:",
                "-        return False",
                "+        return False  # deny wins over allow",
                "+    # Stage 7 review: explicit protected-path guard",
                "     return path in allow",
            ],
        )
        added_lines = [
            "+// In-memory review comments (Stage 7A). Never persisted.",
            "+export const REVIEW_COMMENTS_MAX = 12;",
            "+export const REVIEW_COMMENT_MAX_CHARS = 500;",
            "+",
            "+export function commentAnchor(path, fromLine, toLine) {",
            "+  if (!toLine || toLine === fromLine) return `${path}:L${fromLine}`;",
            "+  return `${path}:L${fromLine}-L${toLine}`;",
            "+}",
            "+",
            "+export function unresolvedComments(comments) {",
            "+  return (comments || []).filter((item) => !item.resolved);",
            "+}",
            "+",
            "+export function batchText(note, refs, comments) {",
            "+  const rows = [note || \"\"];",
            "+  for (const item of unresolvedComments(comments)) rows.push(`- ${item.anchor}: ${item.text}`);",
            "+  return rows.join(\"\\n\");",
            "+}",
            "\\ No newline at end of file",
        ]
        deleted_lines = [
            "-// Legacy footer helper (removed in Stage 7A).",
            "-export function legacyFooter() {",
            "-  return \"Old footer copy\";",
            "-}",
            "-",
            "-export function legacyFooterNode() {",
            "-  const el = document.createElement(\"p\");",
            "-  el.textContent = legacyFooter();",
            "-  return el;",
            "-}",
        ]
        return [
            self._stage7_file("web/index.html", "MODIFIED", index_hunk1 + index_hunk2),
            self._stage7_file("web/styles.css", "MODIFIED", css_hunk1 + css_hunk2),
            self._stage7_file("src/review/comments.js", "ADDED", self._stage7_hunk(0, 1, added_lines)),
            self._stage7_file("src/legacy/footer.js", "DELETED", self._stage7_hunk(1, 0, deleted_lines)),
            self._stage7_file("src/review/workspace_key.js", "RENAMED", workspace_hunk),
            self._stage7_file("assets/logo.png", "MODIFIED", "", binary=True),
            self._stage7_file("vendor/third_party.js", "MODIFIED", schema_hunk, outside_allow=True),
            self._stage7_file("ac/hard_guard.py", "MODIFIED", guard_hunk, protected=True),
        ]

    def _stage7_rich_preview_files_alt(self) -> list[dict[str, Any]]:
        """Second pending approval's own (smaller) rich preview."""
        index_hunk = self._stage7_hunk(
            10,
            10,
            [
                " <body>",
                '   <main id="app">',
                '     <header class="app-header">',
                "       <h1>Timeline Console</h1>",
                '-      <p class="footer-note" id="footer">Old footer copy</p>',
                '+      <p class="footer-note" id="footer">Updated footer copy (second approval)</p>',
                "     </header>",
                '     <section id="timeline" aria-live="polite">',
                "     </section>",
                "   </main>",
            ],
        )
        added = self._stage7_hunk(
            0,
            1,
            [
                "+export const REVIEW_BATCH_MAX = 12;",
                "+export function batchNoteCount(note, comments) {",
                "+  return (note ? 1 : 0) + (comments || []).length;",
                "+}",
                "\\ No newline at end of file",
            ],
        )
        return [
            self._stage7_file("web/index.html", "MODIFIED", index_hunk),
            self._stage7_file("src/review/batch.js", "ADDED", added),
        ]

    def _stage7_edge_preview_files(self) -> list[dict[str, Any]]:
        """Truncated / malformed preview edge files (honest-fallback cases)."""
        # Cut the hunk off mid-run: claim a longer body than is present.
        truncated_index = self._stage7_hunk(
            1,
            1,
            [
                " <!doctype html>",
                ' <html lang="en">',
                " <head>",
                '   <meta charset="utf-8">',
                "-  <title>Old title</title>",
                "+  <title>Updated title</title>",
                '+  <meta name="review-stage" content="7">',
            ],
            declared_old=40,
            declared_new=44,
        )
        malformed = (
            "Preview budget exhausted before hunk headers were emitted.\n"
            "+ partial added line without a hunk header\n"
        )
        truncated_vendor = self._stage7_hunk(
            1,
            1,
            [
                " const a = 1;",
                "-const b = 2;",
                "+const b = 3;",
            ],
            declared_old=12,
            declared_new=14,
        )
        guard = self._stage7_hunk(
            3,
            3,
            [
                " def guard(path):",
                "-    return path.startswith(\"web/\")",
                "+    return path.startswith(\"web/\") and \"..\" not in path",
                " ",
            ],
        )
        return [
            self._stage7_file("web/index.html", "MODIFIED", truncated_index, truncated=True),
            self._stage7_file("src/generated/schema.js", "MODIFIED", malformed, truncated=True),
            self._stage7_file("assets/archive.bin", "MODIFIED", "", binary=True),
            self._stage7_file("vendor/generated.js", "MODIFIED", truncated_vendor, outside_allow=True, truncated=True),
            self._stage7_file("ac/hard_guard.py", "MODIFIED", guard, protected=True),
            self._stage7_file("docs/notes.md", "MODIFIED", ""),
        ]

    def _stage7_long_reason(self) -> str:
        lines = ["Reviewer summary (Stage 7B long reason):"]
        for i in range(1, 13):
            lines.append(
                f"- item {i:02d}: verified the timeline boundary, acceptance evidence, "
                "workspace preview bounds, and decision audit trail; no follow-up required."
            )
        lines.append("End of review. Scope stayed within web/index.html and src/review/*.")
        return "\n".join(lines)

    def _seed_stage7(self) -> dict[str, Any]:
        """Stage 7A/7B additive fixtures (7 tasks; Stage 5A 234 unchanged)."""
        import copy
        import sqlite3

        golden = json.loads(T42_REQUEST.read_text(encoding="utf-8"))

        def goal_v2_for(key: str) -> dict[str, Any]:
            goal = copy.deepcopy(golden["goal"])
            goal["instructionRef"] = f"ui-stage7:goal-v2-{key}"
            goal["acceptanceRefs"] = sorted(set(goal.get("acceptanceRefs") or []) | {"AC-STAGE7"})
            goal["sourceRefs"] = list(goal.get("sourceRefs") or []) + [
                {"ref": f"user-message:stage7:{key}", "locator": "p1"}
            ]
            goal.pop("digest", None)
            return goal

        def revise(task_id: str, actor: str, goal: dict[str, Any], reason: str, label: str) -> dict[str, Any]:
            detail = self.task_detail(task_id, actor=actor)
            result = self.coord(
                "POST",
                f"/v1/tasks/{task_id}/goals",
                actor=actor,
                body={
                    "expectedTaskRev": str(detail["rev"]),
                    "parentGoalVersion": str(detail["goalVersion"]),
                    "goal": goal,
                    "reason": reason,
                },
                headers={"Idempotency-Key": self._idem(label)},
                expected=(202,),
            )
            assert result.get("goalVersion") and result.get("commandId"), result
            return result

        def a1_task(task_key: str, client_task: str, title: str, files: list[dict[str, Any]], *, expires: int = 900, label: str, preview_truncated: bool = False, preview_redactions: Any = 0, preview_file_count: int | None = None, decision_ref: str = "D1") -> dict[str, Any]:
            created = self.create_task(client_task, "dual-approval", title, actor="alice")
            self.claim_and_apply(created)
            hold1 = self.hold_task(created["taskId"], actor="alice", label=f"{label}-hold1")
            rev = revise(created["taskId"], "alice", goal_v2_for(task_key), "Replan requested via correction approval", f"{label}-goal-v2")
            self.claim_and_apply({"taskId": created["taskId"], "commandId": rev["commandId"]})
            hold2 = self.hold_task(created["taskId"], actor="alice", label=f"{label}-hold2", reason="UI Stage 7 fixture hold at goal v2")
            detail = self.task_detail(created["taskId"], actor="alice")
            approval = self.open_correction(
                task_id=created["taskId"],
                run_id=detail["currentRunId"],
                epoch=str(detail["currentRunEpoch"]),
                hold_rev=str(hold2["rev"]),
                goal_version="2",
                label=label,
                reader="alice",
                expires_in_seconds=expires,
                with_preview=True,
                preview_files=files,
                preview_truncated=preview_truncated,
                preview_redactions=preview_redactions,
                preview_file_count=preview_file_count,
                decision_ref=decision_ref,
            )
            return {"created": created, "detail": detail, "hold": hold2, "approval": approval}

        def final_task(client_task: str, title: str, label: str, *, with_preview: bool = False, preview_files: list[dict[str, Any]] | None = None) -> dict[str, Any]:
            r = self._create_run_e2(
                client_task,
                "controlled-fix",
                title,
                actor="alice",
                reader="alice",
                label=label,
                with_preview=with_preview,
                preview_files=preview_files,
            )
            return r

        rich_files = self._stage7_rich_preview_files()
        rich_alt = self._stage7_rich_preview_files_alt()
        edge_files = self._stage7_edge_preview_files()
        assert sum(len(item.get("diff") or "") for item in rich_files) < 50 * 1024, "rich preview too large"

        # 1) richReview: two PENDING A1 CORRECTION approvals on one task
        #    (WAITING_DECISION -> WAITING_DECISION REPLAN transition is legal).
        #    Opening the second approval bumps task.rev, so the earlier PENDING
        #    approval becomes non-executable (coordinator executable rule:
        #    task.rev == approval.task_rev). The later approval is executable and
        #    is selected by default; it carries the full rich 8-file preview while
        #    the stale earlier one carries the 2-file alternate preview.
        rr = a1_task("rich-review", "ui-stage7-rich-review", "Stage 7 rich diff review (rich-01)", rich_alt, expires=900, label="stage7-rich-review-a1b", decision_ref="D1b")
        rr_detail = self.task_detail(rr["created"]["taskId"], actor="alice")
        assert rr_detail["phase"] == "WAITING_DECISION", rr_detail["phase"]
        rr2 = self.open_correction(
            task_id=rr["created"]["taskId"],
            run_id=rr_detail["currentRunId"],
            epoch=str(rr_detail["currentRunEpoch"]),
            hold_rev=str(rr_detail["rev"]),
            goal_version="2",
            label="stage7-rich-review-a1",
            reader="alice",
            expires_in_seconds=600,
            with_preview=True,
            preview_files=rich_files,
            decision_ref="D1",
        )
        self.clock.advance(5)
        rich_review_task = {
            "taskId": rr["created"]["taskId"],
            "commandId": rr["created"]["commandId"],
            "runId": rr["detail"]["currentRunId"],
            "epoch": rr["detail"]["currentRunEpoch"],
            "approvalId": rr2["approvalId"],
            "approvalIds": [rr["approval"]["approvalId"], rr2["approvalId"]],
            "staleApprovalId": rr["approval"]["approvalId"],
            "executableApprovalId": rr2["approvalId"],
            "approvalExpiries": [rr["approval"]["expiresAt"], rr2["expiresAt"]],
            "pendingApprovals": 2,
            "executablePendingApprovals": 1,
            "title": "Stage 7 rich diff review (rich-01)",
            "clientTaskId": "ui-stage7-rich-review",
            "creator": "alice@example.com",
            "scenarioPack": "dual-approval",
            "phase": "WAITING_DECISION",
            "approvalKind": "CORRECTION",
            "approvalState": "PENDING",
            "requiredApprovals": 2,
            "decisionCount": 0,
            "approvalsRemaining": 2,
            "goalVersion": "2",
            "previewFiles": [item["path"] for item in rich_files],
            "previewFileCount": len(rich_files),
            "previewAltFiles": [item["path"] for item in rich_alt],
            "previewAltFileCount": len(rich_alt),
        }
        self.clock.advance(5)

        # 2) richFinal: A2 FINAL pending with the same rich multi-file preview.
        rf = final_task("ui-stage7-rich-final", "Stage 7 rich diff FINAL review", "stage7-rich-final", with_preview=True, preview_files=rich_files)
        rich_final_task = {
            "taskId": rf["created"]["taskId"],
            "commandId": rf["created"]["commandId"],
            "runId": rf["claim"]["runId"],
            "epoch": rf["claim"]["epoch"],
            "approvalId": rf["approvalId"],
            "title": "Stage 7 rich diff FINAL review",
            "clientTaskId": "ui-stage7-rich-final",
            "creator": "alice@example.com",
            "scenarioPack": "controlled-fix",
            "phase": "AWAITING_ACCEPTANCE",
            "approvalKind": "FINAL",
            "approvalState": "PENDING",
            "requiredApprovals": 1,
            "decisionCount": 0,
            "approvalsRemaining": 1,
            "previewFiles": [item["path"] for item in rich_files],
            "previewFileCount": len(rich_files),
        }
        self.clock.advance(5)

        # 3) reviewEdge: truncated preview + truncated/malformed/non-diff files.
        re = a1_task("review-edge", "ui-stage7-review-edge", "Stage 7 preview edge (truncated diff)", edge_files, expires=600, label="stage7-review-edge-a1", preview_truncated=True, preview_redactions=2, preview_file_count=9)
        review_edge_task = {
            "taskId": re["created"]["taskId"],
            "commandId": re["created"]["commandId"],
            "runId": re["detail"]["currentRunId"],
            "epoch": re["detail"]["currentRunEpoch"],
            "approvalId": re["approval"]["approvalId"],
            "title": "Stage 7 preview edge (truncated diff)",
            "clientTaskId": "ui-stage7-review-edge",
            "creator": "alice@example.com",
            "scenarioPack": "dual-approval",
            "phase": "WAITING_DECISION",
            "approvalKind": "CORRECTION",
            "approvalState": "PENDING",
            "requiredApprovals": 2,
            "decisionCount": 0,
            "approvalsRemaining": 2,
            "goalVersion": "2",
            "previewFiles": [item["path"] for item in edge_files],
            "previewFileCount": 9,
            "previewTruncated": True,
            "previewRedactions": 2,
        }
        self.clock.advance(5)

        # 4) reasonPendingPartial: dual FINAL partial 1/2 by erin WITH reason;
        #    carol is the remaining decider.
        partial_reason_raw = "Partial approval: timeline tests pass.\r\nAwaiting the second approver's sign-off.  "
        rp = self.create_task("ui-stage7-reason-partial", "dual-approval", "Stage 7 partial decision with reason", actor="alice")
        rp_claim = self.claim_and_apply(rp)
        rp_approval = self.event_and_bundle(rp, rp_claim, reader="alice", label="stage7-reason-partial")
        rp_dec = self.decide(rp_approval["approvalId"], actor="erin", choice="ACCEPT", reason=partial_reason_raw, label="stage7-reason-partial-erin")
        assert rp_dec.get("approvalState") == "PENDING" and str(rp_dec.get("approvalRev")) == "2", rp_dec
        reason_partial_task = {
            "taskId": rp["taskId"],
            "commandId": rp["commandId"],
            "runId": rp_claim["runId"],
            "epoch": rp_claim["epoch"],
            "approvalId": rp_approval["approvalId"],
            "title": "Stage 7 partial decision with reason",
            "clientTaskId": "ui-stage7-reason-partial",
            "creator": "alice@example.com",
            "scenarioPack": "dual-approval",
            "phase": "AWAITING_ACCEPTANCE",
            "approvalKind": "FINAL",
            "approvalState": "PENDING",
            "requiredApprovals": 2,
            "decisionCount": 1,
            "approvalsRemaining": 1,
            "decidedBy": ["erin@example.com"],
            "seededReason": partial_reason_raw,
            "expectedReason": "Partial approval: timeline tests pass.\nAwaiting the second approver's sign-off.",
        }
        self.clock.advance(5)

        # 5) reasonDecided: DECIDED FINAL with a normalized multi-line reason.
        decided_reason_raw = "  Verified the footer copy and tests.\r\nScope kept to web/index.html; no follow-up needed.  "
        rd = final_task("ui-stage7-reason-decided", "Stage 7 decided approval with reason", "stage7-reason-decided", with_preview=True)
        rd_dec = self.decide(rd["approvalId"], actor="erin", choice="ACCEPT", reason=decided_reason_raw, label="stage7-reason-decided-erin")
        assert rd_dec.get("approvalState") == "DECIDED" and rd_dec.get("taskPhase") == "DONE", rd_dec
        reason_decided_task = {
            "taskId": rd["created"]["taskId"],
            "commandId": rd["created"]["commandId"],
            "approvalId": rd["approvalId"],
            "title": "Stage 7 decided approval with reason",
            "clientTaskId": "ui-stage7-reason-decided",
            "creator": "alice@example.com",
            "scenarioPack": "controlled-fix",
            "phase": "DONE",
            "approvalKind": "FINAL",
            "approvalState": "DECIDED",
            "requiredApprovals": 1,
            "decisionCount": 1,
            "decidedBy": ["erin@example.com"],
            "seededReason": decided_reason_raw,
            "expectedReason": "Verified the footer copy and tests.\nScope kept to web/index.html; no follow-up needed.",
        }
        self.clock.advance(5)

        # 6) reasonLong: DECIDED FINAL with a long (~1.7k chars) multi-line reason
        #    for long-text collapse/audit coverage.
        long_reason = self._stage7_long_reason()
        assert 1200 <= len(long_reason) <= 2000, len(long_reason)
        rl = final_task("ui-stage7-reason-long", "Stage 7 decided approval with long reason", "stage7-reason-long", with_preview=True)
        rl_dec = self.decide(rl["approvalId"], actor="erin", choice="ACCEPT", reason=long_reason, label="stage7-reason-long-erin")
        assert rl_dec.get("approvalState") == "DECIDED" and rl_dec.get("taskPhase") == "DONE", rl_dec
        reason_long_task = {
            "taskId": rl["created"]["taskId"],
            "commandId": rl["created"]["commandId"],
            "approvalId": rl["approvalId"],
            "title": "Stage 7 decided approval with long reason",
            "clientTaskId": "ui-stage7-reason-long",
            "creator": "alice@example.com",
            "scenarioPack": "controlled-fix",
            "phase": "DONE",
            "approvalKind": "FINAL",
            "approvalState": "DECIDED",
            "requiredApprovals": 1,
            "decisionCount": 1,
            "decidedBy": ["erin@example.com"],
            "expectedReasonLength": len(long_reason),
        }
        self.clock.advance(5)

        # 7) legacyDecided: DECIDED approval with NO decision rows (legacy
        #    synthesized read path). Seeded through real APIs, then only this
        #    fixture's own approval_decisions rows are removed in the dev DB.
        lg = final_task("ui-stage7-legacy-decided", "Stage 7 legacy decided approval (no decision row)", "stage7-legacy-decided", with_preview=False)
        lg_dec = self.decide(lg["approvalId"], actor="erin", choice="ACCEPT", reason="Seed row removed for legacy fixture", label="stage7-legacy-decided-erin")
        assert lg_dec.get("approvalState") == "DECIDED" and lg_dec.get("taskPhase") == "DONE", lg_dec
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute("DELETE FROM approval_decisions WHERE approval_id = ?", (lg["approvalId"],))
            conn.commit()
        finally:
            conn.close()
        legacy_decided_task = {
            "taskId": lg["created"]["taskId"],
            "commandId": lg["created"]["commandId"],
            "approvalId": lg["approvalId"],
            "title": "Stage 7 legacy decided approval (no decision row)",
            "clientTaskId": "ui-stage7-legacy-decided",
            "creator": "alice@example.com",
            "scenarioPack": "controlled-fix",
            "phase": "DONE",
            "approvalKind": "FINAL",
            "approvalState": "DECIDED",
            "requiredApprovals": 1,
            "decisionCount": 1,
            "decidedBy": ["erin@example.com"],
            "legacy": True,
        }
        self.clock.advance(10)
        self.heartbeat("N10")

        return {
            "tasks": {
                "richReview": rich_review_task,
                "richFinal": rich_final_task,
                "reviewEdge": review_edge_task,
                "reasonPendingPartial": reason_partial_task,
                "reasonDecided": reason_decided_task,
                "reasonLong": reason_long_task,
                "legacyDecided": legacy_decided_task,
            },
            "meta": {
                "stage": 7,
                "stage7": True,
                "keys": ["richReview", "richFinal", "reviewEdge", "reasonPendingPartial", "reasonDecided", "reasonLong", "legacyDecided"],
                "richReviewTaskIds": [rich_review_task["taskId"]],
                "richReviewApprovalIds": rich_review_task["approvalIds"],
                "richFinalApprovalId": rich_final_task["approvalId"],
                "reviewEdgeApprovalId": review_edge_task["approvalId"],
                "reasonPendingPartialApprovalId": reason_partial_task["approvalId"],
                "reasonDecidedApprovalId": reason_decided_task["approvalId"],
                "reasonLongApprovalId": reason_long_task["approvalId"],
                "legacyDecidedApprovalId": legacy_decided_task["approvalId"],
                "expectedTotalTasks": 241,
                "legacyDecidedSeed": "approval_decisions rows removed for legacyDecided only (dev-only legacy synthesis coverage)",
            },
        }

    def _seed_stage5(self) -> dict[str, Any]:
        """Stage 5A: pending A1 CORRECTION with a real preview file diff.

        Extends Stage 4 (233 tasks) with reviewA1 (234 total): alice-created,
        dual-approval task held at goal v2 with a pending A1 CORRECTION 0/2
        whose boundFacts.preview carries 3 diff files (web/index.html,
        web/styles.css, src/app.js). WAITING_DECISION -> P3 goal revision is
        eligible, steer is unavailable; approval detail exposes preview files
        for review-note refs. No direct DB writes; Stage 1-4 seeding unchanged.
        """
        import copy

        golden = json.loads(T42_REQUEST.read_text(encoding="utf-8"))
        goal_v2 = copy.deepcopy(golden["goal"])
        goal_v2["instructionRef"] = "ui-stage5:goal-v2-review"
        goal_v2["acceptanceRefs"] = sorted(set(goal_v2.get("acceptanceRefs") or []) | {"AC-STAGE5"})
        goal_v2["sourceRefs"] = list(goal_v2.get("sourceRefs") or []) + [
            {"ref": "user-message:stage5:instruction", "locator": "p1"}
        ]
        allow_extra = copy.deepcopy((goal_v2.get("allow") or [{}])[0])
        allow_extra.update(
            {
                "clauseId": "C-ALLOW-STAGE5",
                "objectRef": "path:clients/web/console/main.js",
                "action": "write",
                "phase": "IMPLEMENT",
                "verification": "AC-STAGE5",
                "conditions": ["Stage 5A review note"],
            }
        )
        goal_v2["allow"] = list(goal_v2.get("allow") or []) + [allow_extra]
        goal_v2.pop("digest", None)

        def revise(task_id: str, actor: str, goal: dict[str, Any], reason: str, label: str) -> dict[str, Any]:
            detail = self.task_detail(task_id, actor=actor)
            result = self.coord(
                "POST",
                f"/v1/tasks/{task_id}/goals",
                actor=actor,
                body={
                    "expectedTaskRev": str(detail["rev"]),
                    "parentGoalVersion": str(detail["goalVersion"]),
                    "goal": goal,
                    "reason": reason,
                },
                headers={"Idempotency-Key": self._idem(label)},
                expected=(202,),
            )
            assert result.get("goalVersion") and result.get("commandId"), result
            return result

        r = self.create_task(
            "ui-stage5-review-a1",
            "dual-approval",
            "Stage 5 review note A1 preview (review-01)",
            actor="alice",
        )
        self.claim_and_apply(r)
        self.hold_task(r["taskId"], actor="alice", label="stage5-review-a1-hold1")
        r_rev = revise(r["taskId"], "alice", goal_v2, "Replan requested via correction approval", "stage5-review-a1-goal-v2")
        self.claim_and_apply({"taskId": r["taskId"], "commandId": r_rev["commandId"]})
        r_hold = self.hold_task(r["taskId"], actor="alice", label="stage5-review-a1-hold2", reason="UI Stage 5 fixture hold at goal v2")
        r_detail = self.task_detail(r["taskId"], actor="alice")
        r_a1 = self.open_correction(
            task_id=r["taskId"],
            run_id=r_detail["currentRunId"],
            epoch=str(r_detail["currentRunEpoch"]),
            hold_rev=str(r_hold["rev"]),
            goal_version="2",
            label="stage5-review-a1",
            reader="alice",
            with_preview=True,
            preview_files=self._review_preview_files(),
        )
        assert r_a1.get("requiredApprovals") == 2 and r_a1.get("executable") is True, r_a1
        assert self.task_detail(r["taskId"], actor="alice").get("phase") == "WAITING_DECISION"
        review_task = {
            "taskId": r["taskId"],
            "commandId": r["commandId"],
            "runId": r_detail["currentRunId"],
            "epoch": r_detail["currentRunEpoch"],
            "approvalId": r_a1["approvalId"],
            "title": "Stage 5 review note A1 preview (review-01)",
            "clientTaskId": "ui-stage5-review-a1",
            "creator": "alice@example.com",
            "scenarioPack": "dual-approval",
            "phase": "WAITING_DECISION",
            "approvalKind": "CORRECTION",
            "approvalState": "PENDING",
            "requiredApprovals": 2,
            "decisionCount": 0,
            "approvalsRemaining": 2,
            "goalVersion": "2",
            "sopRef": "timeline-change@1",
            "previewFiles": ["web/index.html", "web/styles.css", "src/app.js"],
            "reviewNote": True,
        }
        self.clock.advance(10)
        self.heartbeat("N10")
        return {
            "tasks": {"reviewA1": review_task},
            "meta": {
                "stage": 5,
                "stage5": True,
                "reviewKeys": ["reviewA1"],
                "reviewA1TaskId": review_task["taskId"],
                "reviewA1ApprovalId": review_task["approvalId"],
                "reviewA1PreviewFiles": review_task["previewFiles"],
                "expectedTotalTasks": 234,
                "expectedCarolProjectList": 233,
                "expectedCarolQueue": 16,
                "expectedPendingApprovals": 20,
            },
        }

    def _verify_stage7(self) -> dict[str, Any]:
        """Verify Stage 7A/7B fixture states through read-only APIs."""
        tasks = self.state["tasks"]
        assert len(tasks) == 241, len(tasks)

        # richReview: two pending CORRECTION approvals on one task.
        rr = tasks["richReview"]
        rr_detail = self.task_detail(rr["taskId"], actor="carol")
        assert rr_detail["phase"] == "WAITING_DECISION", rr_detail["phase"]
        rr_pending = [a for a in rr_detail.get("approvals", []) if a.get("state") == "PENDING"]
        assert len(rr_pending) == 2 and all(a.get("kind") == "CORRECTION" for a in rr_pending), rr_pending
        rr_exec = [a for a in rr_pending if a.get("executable") is True]
        assert len(rr_exec) == 1 and rr_exec[0]["approvalId"] == rr["executableApprovalId"], rr_pending
        assert rr["staleApprovalId"] in [a["approvalId"] for a in rr_pending if a.get("executable") is False], rr_pending
        stale_appr = self.approval_detail(rr["staleApprovalId"])
        rich_appr = self.approval_detail(rr["executableApprovalId"])
        rich = (rich_appr.get("boundFacts") or {}).get("preview") or {}
        alt = (stale_appr.get("boundFacts") or {}).get("preview") or {}
        assert rich.get("fileCount") == 8 and len(rich.get("files") or []) == 8, rich.get("fileCount")
        assert alt.get("fileCount") == 2 and len(alt.get("files") or []) == 2, alt.get("fileCount")
        paths = [f["path"] for f in rich["files"]]
        assert paths == [
            "web/index.html",
            "web/styles.css",
            "src/review/comments.js",
            "src/legacy/footer.js",
            "src/review/workspace_key.js",
            "assets/logo.png",
            "vendor/third_party.js",
            "ac/hard_guard.py",
        ], paths
        statuses = {f["path"]: f["status"] for f in rich["files"]}
        assert statuses["src/review/comments.js"] == "ADDED" and statuses["src/legacy/footer.js"] == "DELETED" and statuses["src/review/workspace_key.js"] == "RENAMED", statuses
        assert any(f.get("binary") for f in rich["files"]) and any(f.get("protected") for f in rich["files"]) and any(f.get("outsideAllow") for f in rich["files"]), "markers missing"
        assert any("No newline at end of file" in (f.get("diff") or "") for f in rich["files"]), "no-newline marker missing"
        assert rich.get("truncated") is False and rich.get("redactions") == 0, (rich.get("truncated"), rich.get("redactions"))
        # foldable long context runs + multi-hunk
        index_diff = next(f["diff"] for f in rich["files"] if f["path"] == "web/index.html")
        assert index_diff.count("@@ ") >= 2 and "\n \n" not in index_diff, "index multi-hunk/context"
        assert rich_appr["expiresAt"] < stale_appr["expiresAt"], (rich_appr["expiresAt"], stale_appr["expiresAt"])

        # richFinal: A2 FINAL pending with rich preview.
        rf = tasks["richFinal"]
        rf_detail = self.task_detail(rf["taskId"], actor="carol")
        assert rf_detail["phase"] == "AWAITING_ACCEPTANCE", rf_detail["phase"]
        rf_appr = self.approval_detail(rf["approvalId"])
        assert rf_appr["kind"] == "FINAL" and rf_appr["state"] == "PENDING" and rf_appr["executable"] is True, rf_appr
        rf_prev = (rf_appr.get("boundFacts") or {}).get("preview") or {}
        assert rf_prev.get("fileCount") == 8 and len(rf_prev.get("files") or []) == 8, rf_prev.get("fileCount")

        # reviewEdge: truncated preview + truncated/malformed/binary/no-diff files.
        re = tasks["reviewEdge"]
        re_detail = self.task_detail(re["taskId"], actor="carol")
        assert re_detail["phase"] == "WAITING_DECISION", re_detail["phase"]
        re_appr = self.approval_detail(re["approvalId"])
        edge = (re_appr.get("boundFacts") or {}).get("preview") or {}
        assert edge.get("truncated") is True and edge.get("fileCount") == 9 and edge.get("redactions") == 2, (edge.get("truncated"), edge.get("fileCount"), edge.get("redactions"))
        edge_files = edge.get("files") or []
        assert len(edge_files) == 6, len(edge_files)
        edge_by_path = {f["path"]: f for f in edge_files}
        assert edge_by_path["web/index.html"].get("truncated") is True, "index truncated marker"
        assert edge_by_path["src/generated/schema.js"].get("truncated") is True and "@@" not in (edge_by_path["src/generated/schema.js"].get("diff") or ""), "malformed diff fixture"
        assert edge_by_path["assets/archive.bin"].get("binary") is True and not edge_by_path["assets/archive.bin"].get("diff"), "binary no-diff"
        assert "diff" not in edge_by_path["docs/notes.md"], "no-diff file"
        assert any(f.get("protected") for f in edge_files) and any(f.get("outsideAllow") for f in edge_files), "edge markers"

        # reasonPendingPartial: pending dual FINAL partial (1/2) with erin reason.
        rp = tasks["reasonPendingPartial"]
        rp_detail = self.task_detail(rp["taskId"], actor="carol")
        assert rp_detail["phase"] == "AWAITING_ACCEPTANCE", rp_detail["phase"]
        rp_appr = self.approval_detail(rp["approvalId"])
        assert rp_appr["state"] == "PENDING" and rp_appr["requiredApprovals"] == 2 and rp_appr["decisionCount"] == 1 and str(rp_appr["approvalRev"]) == "2", rp_appr
        rp_dec = rp_appr.get("decisions") or []
        assert len(rp_dec) == 1 and rp_dec[0]["actor"] == "erin@example.com" and rp_dec[0]["choice"] == "ACCEPT", rp_dec
        if "reason" in rp_dec[0]:
            assert rp_dec[0]["reason"] == rp["expectedReason"], rp_dec[0]["reason"]
        if "decisionReason" in rp_appr:
            assert rp_appr["decisionReason"] == rp["expectedReason"], rp_appr["decisionReason"]

        # reasonDecided: DECIDED with normalized multi-line reason.
        rd = tasks["reasonDecided"]
        rd_detail = self.task_detail(rd["taskId"], actor="alice")
        assert rd_detail["phase"] == "DONE", rd_detail["phase"]
        rd_appr = self.approval_detail(rd["approvalId"])
        assert rd_appr["state"] == "DECIDED", rd_appr["state"]
        rd_dec = rd_appr.get("decisions") or []
        assert len(rd_dec) == 1 and rd_dec[0]["choice"] == "ACCEPT", rd_dec
        if "reason" in rd_dec[0]:
            assert rd_dec[0]["reason"] == rd["expectedReason"], repr(rd_dec[0]["reason"])

        # reasonLong: DECIDED with bounded long reason.
        rl = tasks["reasonLong"]
        rl_appr = self.approval_detail(rl["approvalId"])
        rl_dec = rl_appr.get("decisions") or []
        assert rl_appr["state"] == "DECIDED" and len(rl_dec) == 1, rl_appr["state"]
        if "reason" in rl_dec[0]:
            assert isinstance(rl_dec[0]["reason"], str) and 1200 <= len(rl_dec[0]["reason"]) <= 2000, len(rl_dec[0]["reason"] or "")

        # legacyDecided: DECIDED approval without decision rows -> synthesized view.
        lg = tasks["legacyDecided"]
        lg_detail = self.task_detail(lg["taskId"], actor="alice")
        assert lg_detail["phase"] == "DONE", lg_detail["phase"]
        lg_appr = self.approval_detail(lg["approvalId"])
        assert lg_appr["state"] == "DECIDED", lg_appr["state"]
        lg_dec = lg_appr.get("decisions") or []
        assert len(lg_dec) == 1 and lg_dec[0]["actor"] == "erin@example.com" and lg_dec[0]["choice"] == "ACCEPT", lg_dec
        assert lg_dec[0]["decisionId"] == f"{lg['approvalId']}:decision:1", lg_dec[0]["decisionId"]
        if "reason" in lg_dec[0]:
            assert lg_dec[0]["reason"] is None, lg_dec[0]["reason"]
        if "decisionReason" in lg_appr:
            assert lg_appr["decisionReason"] is None, lg_appr["decisionReason"]

        return {
            "counts": {
                "totalTasks": len(tasks),
                "richReviewPending": len(rr_pending),
                "richPreviewFiles": rich.get("fileCount"),
                "edgePreviewFiles": edge.get("fileCount"),
                "edgePreviewEntries": len(edge_files),
            },
            "richPaths": paths,
            "richStatuses": statuses,
            "expiries": {"executable": rich_appr["expiresAt"], "stale": stale_appr["expiresAt"]},
            "edge": {"truncated": edge.get("truncated"), "redactions": edge.get("redactions"), "fileCount": edge.get("fileCount")},
            "reasonFixtures": {
                "pendingPartial": rp["approvalId"],
                "decided": rd["approvalId"],
                "long": rl["approvalId"],
                "legacy": lg["approvalId"],
            },
        }

    def _verify_stage5(self) -> dict[str, Any]:
        """Verify Stage 5A review-note fixture states (read-only APIs)."""
        tasks = self.state["tasks"]
        meta = self.state["stage5"]
        assert len(tasks) == 234, len(tasks)
        task = tasks["reviewA1"]
        detail = self.task_detail(task["taskId"], actor="carol")
        assert detail["phase"] == "WAITING_DECISION", detail["phase"]
        assert detail["creator"] == "alice@example.com", detail["creator"]
        approval = self.approval_detail(task["approvalId"])
        assert approval["kind"] == "CORRECTION", approval["kind"]
        assert approval["state"] == "PENDING", approval["state"]
        assert approval["requiredApprovals"] == 2 and approval["decisionCount"] == 0, approval
        assert approval["executable"] is True, approval
        preview = (approval.get("boundFacts") or {}).get("preview")
        assert isinstance(preview, dict), "reviewA1 A1 boundFacts.preview missing"
        files = preview.get("files") or []
        paths = [f["path"] for f in files]
        assert paths == ["web/index.html", "web/styles.css", "src/app.js"], paths
        assert all(f.get("diff") for f in files), "preview diff missing"
        assert preview.get("previewDigest", "").startswith("sha256:"), preview.get("previewDigest")
        overview = self.coord("GET", f"/v1/projects/{POPULATED_PROJECT}/overview", actor="carol")
        queue_ids = {item["approvalId"] for item in overview.get("queue", [])}
        assert task["approvalId"] in queue_ids, "reviewA1 not in carol queue"
        return {
            "counts": {
                "totalTasks": len(tasks),
                "carolProjectListLoaded": meta["expectedCarolProjectList"],
                "carolQueue": len(overview.get("queue", [])),
                "pendingApprovals": meta["expectedPendingApprovals"],
            },
            "reviewA1": {
                "taskId": task["taskId"],
                "approvalId": task["approvalId"],
                "phase": detail["phase"],
                "approvalKind": approval["kind"],
                "approvalState": approval["state"],
                "requiredApprovals": approval["requiredApprovals"],
                "decisionCount": approval["decisionCount"],
                "creator": detail["creator"],
                "previewFiles": paths,
                "previewFileCount": preview.get("fileCount"),
                "previewDigest": preview.get("previewDigest"),
                "inCarolQueue": task["approvalId"] in queue_ids,
            },
        }

    def state_payload(self) -> dict[str, Any]:
        payload = dict(self.state)
        payload["capturedBy"] = "quality/ui/run_fixture.py"
        payload["commands"] = {
            "seed": "python3 quality/ui/run_fixture.py --check",
            "stage2Seed": "python3 quality/ui/run_fixture.py --check --stage2",
            "stage3aSeed": "python3 quality/ui/run_fixture.py --check --stage3a",
            "stage3bSeed": "python3 quality/ui/run_fixture.py --check --stage3b",
            "stage4Seed": "python3 quality/ui/run_fixture.py --check --stage4",
            "stage5Seed": "python3 quality/ui/run_fixture.py --check --stage5",
            "stage7Seed": "python3 quality/ui/run_fixture.py --check --stage7",
            "stage7SeedMethod": "Stage 7A/7B additions use real coordinator HTTP API + node protocol; the legacyDecided fixture deletes only its own approval_decisions rows directly in the dev SQLite DB (existing fixtures untouched) to exercise the legacy synthesized DECIDED read path",
            "serve": "python3 quality/ui/run_fixture.py --serve --state-file <path>",
            "seedMethod": "real coordinator HTTP API + node protocol + signed GitHub webhook intake; no direct DB inserts",
        }
        return payload

    def write_state(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_text(json.dumps(self.state_payload(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
        temp.replace(path)


def serve(args: argparse.Namespace) -> int:
    fixture = UiFixture(keep=args.keep, stage2=args.stage2, stage3a=args.stage3a, stage3b=args.stage3b, stage4=args.stage4, stage5=args.stage5, stage7=args.stage7)
    stop = threading.Event()

    def _stop(signum: int, _frame: Any) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        fixture.start()
        state_path = Path(args.state_file).resolve() if args.state_file else (
            fixture.tmpdir / "state.json"
        )
        fixture.write_state(state_path)
        print(f"UI_FIXTURE_READY {state_path}", flush=True)
        print(
            f"coordinator={fixture.state['coordinatorUrl']} web={fixture.state['webUrl']} "
            f"fixedNow={fixture.state['fixedNow']}",
            flush=True,
        )
        deadline = time.time() + args.timeout if args.timeout else None
        while not stop.is_set():
            if fixture.web_proc is not None and fixture.web_proc.poll() is not None:
                print("web server exited unexpectedly", file=sys.stderr, flush=True)
                return 1
            if deadline is not None and time.time() > deadline:
                break
            stop.wait(0.2)
        return 0
    finally:
        fixture.cleanup()


def check(args: argparse.Namespace) -> int:
    fixture = UiFixture(keep=args.keep, stage2=args.stage2, stage3a=args.stage3a, stage3b=args.stage3b, stage4=args.stage4, stage5=args.stage5, stage7=args.stage7)
    try:
        fixture.start()
        state_path = Path(args.state_file).resolve() if args.state_file else None
        if state_path:
            fixture.write_state(state_path)
        summary = {
            "ok": True,
            "fixedNow": fixture.state["fixedNow"],
            "webUrl": fixture.state["webUrl"],
            "coordinatorUrl": fixture.state["coordinatorUrl"],
            "tasks": {
                key: {
                    "taskId": value["taskId"],
                    "phase": value["phase"],
                    **({"approvalId": value["approvalId"]} if "approvalId" in value else {}),
                    **({"requiredApprovals": value["requiredApprovals"]} if "requiredApprovals" in value else {}),
                }
                for key, value in fixture.state["tasks"].items()
            },
            "verification": fixture.state["verification"],
        }
        if args.json:
            print(json.dumps(fixture.state_payload(), indent=2, sort_keys=True))
        else:
            print(json.dumps(summary, indent=2, sort_keys=True))
        return 0
    finally:
        fixture.cleanup()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="seed, verify, print summary and exit (default)")
    mode.add_argument("--serve", action="store_true", help="keep fixture running until SIGTERM/SIGINT")
    parser.add_argument("--state-file", help="write fixture state JSON here")
    parser.add_argument("--json", action="store_true", help="--check: print full state JSON")
    parser.add_argument("--keep", action="store_true", help="keep temp dir/logs for debugging")
    parser.add_argument(
        "--stage2",
        action="store_true",
        help="seed Stage 2 tasks (A1 pending/partial + legacy/unsupported SOP) in addition to the frozen 7 Stage 1 tasks",
    )
    parser.add_argument(
        "--stage3a",
        action="store_true",
        help="seed Stage 3A workbench/decision/handoff/Q6 tasks (implies --stage2) in addition to Stage 1/2 tasks",
    )
    parser.add_argument(
        "--stage3b",
        action="store_true",
        help="seed Stage 3B native goal/control/steer/takeover tasks (implies --stage3a/--stage2) in addition to Stage 1/2/3A tasks",
    )
    parser.add_argument(
        "--stage4",
        action="store_true",
        help="seed Stage 4 control/utility layer tasks (233 total: 37 Stage 3B + 180 bulk queued + 14 running + 2 preflight; implies --stage3b)",
    )
    parser.add_argument(
        "--stage5",
        action="store_true",
        help="seed Stage 5A review-note tasks (234 total: Stage 4 233 + reviewA1 pending A1 CORRECTION with preview diff; implies --stage4)",
    )
    parser.add_argument(
        "--stage7",
        action="store_true",
        help="seed Stage 7A/7B fixtures (241 total: Stage 5A 234 + richReview/richFinal/reviewEdge + reason fixtures; implies --stage5)",
    )
    parser.add_argument("--timeout", type=float, default=0, help="--serve: optional auto-exit seconds")
    args = parser.parse_args(argv)
    if args.serve:
        return serve(args)
    args.check = True
    return check(args)


if __name__ == "__main__":
    sys.exit(main())
