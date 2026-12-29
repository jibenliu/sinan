#!/usr/bin/env python3
"""Live verification for the native iOS client core / NodeClientCheck CLI.

Starts a disposable local dev stack (coordinator in AC_IDENTITY_MODE=dev +
web client proxy in dev identity mode) on free loopback ports, seeds tasks and
CORRECTION/FINAL approvals through the real coordinator node/approval APIs
(no model turns), then drives the native Swift core via `NodeClientCheck`:

  * task list enrichment (pending approval count/kind/actionable)
  * task detail (goal, phase, approvals, latest control, guidance)
  * CORRECTION decisions: CORRECT / REPLAN / REQUEST_REVISION / CANCEL
  * FINAL decisions: ACCEPT / RETURN
  * authoritative post-decision phases and control projections
  * double-decision rejection (no optimistic/stale success)
  * P3 goal revision from HOLDING (conflict probes + success) and from
    WAITING_DECISION (after a P4 replan), proving run-2/epoch-2 starts
  * P4 controls: REQUEST_STOP / CANCEL_RUN with degraded receipts, STOPPING
    retry, APPLIED -> CANCELLED (never optimistic CANCELLED), and REQUEST_REPLAN
  * Q6 context-manifest uploads (run-1/goal v1 and run-2/goal v2) and summary
    reads through `NodeClientCheck manifests` (no raw manifest contents)
  * 1.1 approval workspace preview via A1/A2 `boundFacts.preview` (summary,
    files, flags, redactions, advisory note) and FINAL preview via E2
    `workspacePreview`
  * 1.1 soft active-turn `STEER_RUN`: active phases (PREPARING/CORRECTING/
    RUNNING), PENDING→APPLIED/REJECTED/UNSUPPORTED with receipt reasons,
    F10 stale rejection, no optimistic delivery, idempotent replay/KEY_REUSED,
    STEER_IN_PROGRESS/phase/rev/run/epoch errors, and stop/cancel remaining
    available while a steer is pending (steer receipts stay record-only)
  * 1.1 run handoff (Q1 `latestHandoff`): P3 run-2 handoff from run-1 and
    same-node takeover handoff (prior approvals/bundle/assertions/manifests,
    instruction refs, unresolved effects, digest recomputation, CLI `handoff`/
    `show`, advisory note, no raw evidence)
  * P6 same-node takeover:
    safe-phase request with explicit confirmation/reason, 202 → QUEUED with
    superseded approvals (not complete), no optimistic completion, replay +
    KEY_REUSED + repeat-while-QUEUED + active-turn errors, creator/node/
    unauthenticated/unknown-targetNodeId/rev/run/epoch error probes, then
    node claim → new run/epoch + handoff
  * P6 cross-node takeover: two online project nodes (N3 source, N4 target),
    target picker data (`nodes` online/lastSeen), unknown-target
    TARGET_NODE_UNAVAILABLE, 202 EXPORT_PENDING, source EXPORT_WORKSPACE claim
    + bundle upload (digest/size validation), READY, target download +
    START_RUN claim → CLAIMED + handoff, BLOB cleared after receipt, and a
    failed export receipt → FAILED + BLOCKED fail-closed

It also runs the opt-in `LiveDevStackIntegrationTests` XCTest against the same
stack. Everything is written under a temporary directory that is removed on
exit; no repository state, database, model call, or external network is used.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
CORE_DIR = REPO_ROOT / "native/ios/NodeClientCore"
ACTOR = "actor:U7"
PROJECT = "P9"
NODE_ID = "N3"
TARGET_NODE = "N4"
CAPABILITY_REF = "K1"
# Direct opener: the coordinator/web are loopback services and must not be
# intercepted by the host's system proxy.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def workspace_preview_fixture(workspace_rev: str, *, label: str = "live") -> dict:
    """Bounded advisory preview fixture matching the web/coordinator tests."""

    preview = {
        "schemaVersion": "1",
        "workspaceRev": workspace_rev,
        "baselineDigest": f"sha256:baseline-{label}",
        "generatedAt": "2026-12-23T10:00:00Z",
        "files": [
            {
                "path": "web/index.html",
                "status": "MODIFIED",
                "additions": 12,
                "deletions": 4,
                "binary": False,
                "protected": False,
                "outsideAllow": False,
                "diff": "@@ -1,2 +1,3 @@\n-<h1>Old</h1>\n+<h1>New</h1>\n+<p>Preview</p>",
            },
            {
                "path": "web/notes.md",
                "status": "ADDED",
                "additions": 3,
                "deletions": 0,
                "binary": False,
                "protected": True,
                "outsideAllow": False,
                "diff": "@@ -0,0 +1,2 @@\n+note one\n+note two",
            },
            {
                "path": "secrets/.env",
                "status": "MODIFIED",
                "additions": 1,
                "deletions": 1,
                "binary": False,
                "protected": False,
                "outsideAllow": True,
                "diff": "@@ -1 +1 @@\n-TOKEN=old\n+TOKEN=[REDACTED]",
            },
            {
                "path": "assets/logo.png",
                "status": "ADDED",
                "additions": 0,
                "deletions": 0,
                "binary": True,
                "protected": False,
                "outsideAllow": False,
                "diff": "binary-diff-should-not-render",
            },
        ],
        "fileCount": 4,
        "truncated": False,
        "redactions": 2,
    }
    payload = {key: value for key, value in preview.items() if key not in {"generatedAt", "previewDigest"}}
    preview["previewDigest"] = "sha256:" + hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
    return preview

COORDINATOR_BOOTSTRAP = r"""
import logging
import os

from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.service import TaskService
from services.coordinator.store import SqliteStore

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
store = SqliteStore(os.environ["AC_LIVE_COORDINATOR_DB"])
app = CoordinatorApp(TaskService(store))
server = create_server(app, port=int(os.environ["AC_LIVE_COORDINATOR_PORT"]))
logging.info("live dev coordinator listening on %s:%s", *server.server_address[:2])
try:
    server.serve_forever()
finally:
    server.server_close()
    store.close()
"""


class VerificationError(Exception):
    pass


def check(condition: bool, message: str) -> None:
    if not condition:
        raise VerificationError(message)


def http_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: dict | None = None,
    timeout: float = 15.0,
) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request_headers = dict(headers or {})
    if data is not None:
        request_headers.setdefault("Content-Type", "application/json")
    request = urllib.request.Request(url, data=data, method=method, headers=request_headers)
    try:
        with OPENER.open(request, timeout=timeout) as response:
            raw = response.read()
            return response.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as error:
        raw = error.read()
        try:
            payload = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            payload = {"raw": raw.decode("utf-8", errors="replace")}
        return error.code, payload
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise VerificationError(f"{method} {url} failed: {error}") from error


def wait_http(url: str, timeout: float, label: str) -> None:
    deadline = time.monotonic() + timeout
    last_error: str | None = None
    while time.monotonic() < deadline:
        try:
            with OPENER.open(url, timeout=1.0) as response:
                if response.status < 500:
                    return
        except Exception as error:  # noqa: BLE001 - readiness polling
            last_error = str(error)
        time.sleep(0.2)
    raise VerificationError(f"{label} did not become ready at {url}: {last_error}")


def port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def child_environment(extra: dict[str, str] | None = None) -> dict[str, str]:
    environment = dict(os.environ)
    for name in (
        "AC_NODE_TOKEN",
        "AC_IDENTITY_MODE",
        "AC_COORDINATOR_DB",
        "AC_WEB_IDENTITY_MODE",
        "AC_WEB_IDENTITY_HEADER",
        "AC_WEB_PROJECT_CLAIMS_HEADER",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
    ):
        environment.pop(name, None)
    environment["PYTHONUNBUFFERED"] = "1"
    environment.update(extra or {})
    return environment


class LiveStack:
    def __init__(self, work_dir: Path, coordinator_port: int, web_port: int, *, keep: bool = False):
        self.work_dir = work_dir
        self.coordinator_port = coordinator_port
        self.web_port = web_port
        self.keep = keep
        self.processes: list[tuple[str, subprocess.Popen[bytes], object]] = []
        self.coordinator_url = f"http://127.0.0.1:{coordinator_port}"
        self.base_url = f"http://127.0.0.1:{web_port}"
        self.api_base = f"{self.base_url}/api/v1"

    def _spawn(self, name: str, command: list[str], environment: dict[str, str]) -> None:
        log_path = self.work_dir / f"{name}.log"
        log = open(log_path, "wb")
        process = subprocess.Popen(
            command,
            cwd=str(REPO_ROOT),
            env=environment,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        self.processes.append((name, process, log))

    def start(self) -> None:
        for label, port in (("coordinator", self.coordinator_port), ("web", self.web_port)):
            check(port_is_free(port), f"port {port} ({label}) is already in use; stop the other process first")

        self._spawn(
            "coordinator",
            [sys.executable, "-c", COORDINATOR_BOOTSTRAP],
            child_environment(
                {
                    "AC_LIVE_COORDINATOR_DB": str(self.work_dir / "coordinator.sqlite3"),
                    "AC_LIVE_COORDINATOR_PORT": str(self.coordinator_port),
                }
            ),
        )
        wait_http(f"{self.coordinator_url}/v1/health", timeout=20, label="coordinator")

        self._spawn(
            "web",
            [
                sys.executable,
                "-m",
                "clients.web.server",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.web_port),
                "--coordinator",
                self.coordinator_url,
            ],
            child_environment(),
        )
        wait_http(f"{self.base_url}/healthz", timeout=20, label="web client")
        wait_http(f"{self.base_url}/identity", timeout=10, label="web identity")

    def stop(self) -> None:
        for name, process, log in reversed(self.processes):
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    process.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        pass
            try:
                log.close()
            except Exception:  # noqa: BLE001
                pass
        self.processes.clear()

    def tail(self, name: str, lines: int = 20) -> str:
        path = self.work_dir / f"{name}.log"
        if not path.is_file():
            return "(no log)"
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(content[-lines:])


class Driver:
    def __init__(self, stack: LiveStack, cli: Path):
        self.stack = stack
        self.cli = cli
        self.counter = 0
        self.seeded = 0
        self.decisions = 0
        self.p3_revisions = 0
        self.p4_controls = 0
        self.p4_retries = 0
        self.manifests_seeded = 0
        self.manifests_read = 0
        self.previews_seeded = 0
        self.previews_read = 0
        self.steers_queued = 0
        self.steer_applied = 0
        self.steer_rejected = 0
        self.steer_unsupported = 0
        self.handoffs_verified = 0
        self.takeovers_queued = 0
        self.cross_takeovers_queued = 0
        self.takeovers_failed = 0
        self.correcting_task: dict | None = None

    # -- low-level helpers -------------------------------------------------

    def _next_key(self, prefix: str) -> str:
        self.counter += 1
        return f"native-live-{prefix}-{self.counter}"

    def cli_run(self, *arguments: str, expect_ok: bool = True, actor: str = ACTOR) -> subprocess.CompletedProcess[str]:
        command = [
            str(self.cli),
            "--base-url",
            self.stack.base_url,
            "--mode",
            "dev",
            "--actor",
            actor,
            "--project",
            PROJECT,
            *arguments,
        ]
        result = subprocess.run(command, capture_output=True, text=True, timeout=90)
        if expect_ok and result.returncode != 0:
            raise VerificationError(
                f"NodeClientCheck {' '.join(arguments)} failed (exit {result.returncode})\n"
                f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
            )
        return result

    def web_task(self, task_id: str) -> dict:
        status, payload = http_json(
            "GET",
            f"{self.stack.api_base}/tasks/{urllib.parse.quote(task_id, safe='')}",
            headers={"X-Actor": ACTOR},
        )
        check(status == 200, f"GET task {task_id} failed: HTTP {status} {payload}")
        return payload

    def web_list(self) -> list[dict]:
        status, payload = http_json(
            "GET",
            f"{self.stack.api_base}/tasks?projectId={PROJECT}&creator={urllib.parse.quote(ACTOR, safe='')}&limit=100",
            headers={"X-Actor": ACTOR},
        )
        check(status == 200, f"GET tasks failed: HTTP {status} {payload}")
        return payload.get("items", [])

    # -- node protocol seeding --------------------------------------------

    def _heartbeat(self, lease: dict | None = None, *, node_id: str = NODE_ID) -> None:
        status, payload = http_json(
            "PUT",
            f"{self.stack.coordinator_url}/v1/nodes/{node_id}/heartbeat",
            headers={"Idempotency-Key": self._next_key("heartbeat")},
            body={
                "deviceVersion": "node-live-verify",
                "capabilities": [
                    {"action": "write", "mode": "MANAGED_WRITE", "modes": ["MANAGED_WRITE", "IMPLEMENT"]},
                    {"action": "read", "mode": "READ_ONLY"},
                ],
                "currentLease": lease or {},
                "lastCursor": "0",
                "projectId": PROJECT,
                "harness": "codex",
                "capabilityRef": CAPABILITY_REF,
            },
        )
        check(status == 200, f"heartbeat {node_id} failed: HTTP {status} {payload}")

    def _wait_for_command(
        self,
        command_id: str,
        *,
        lease: dict | None = None,
        kind: str | None = None,
        node_id: str = NODE_ID,
    ) -> dict:
        for _ in range(15):
            self._heartbeat(lease=lease, node_id=node_id)
            status, page = http_json(
                "GET",
                f"{self.stack.coordinator_url}/v1/nodes/{node_id}/commands?afterCursor=0",
            )
            check(status == 200, f"pull commands for {node_id} failed: HTTP {status} {page}")
            for command in page.get("commands", []):
                if command.get("commandId") != command_id:
                    continue
                if kind is not None and command.get("kind") != kind:
                    continue
                if command.get("status") in {"PENDING", "DELIVERED"}:
                    return command
            time.sleep(0.2)
        raise VerificationError(f"command {command_id} ({kind or 'any kind'}) was not delivered to {node_id}")

    def _claim_command(
        self,
        command_id: str,
        *,
        lease: dict | None = None,
        kind: str | None = None,
        node_id: str = NODE_ID,
    ) -> dict:
        self._wait_for_command(command_id, lease=lease, kind=kind, node_id=node_id)
        status, claim = http_json(
            "POST",
            f"{self.stack.coordinator_url}/v1/commands/{command_id}/claim",
            headers={"Idempotency-Key": self._next_key("claim")},
            body={"nodeId": node_id, "capabilityRef": CAPABILITY_REF},
        )
        check(status == 200, f"claim {command_id} by {node_id} failed: HTTP {status} {claim}")
        return claim

    def _receipt(
        self,
        claim: dict,
        status: str,
        *,
        reason: str | None = None,
        native_ref: str | None = None,
    ) -> dict:
        body = {
            "runId": claim["runId"],
            "epoch": claim["epoch"],
            "receiptSeq": f"{claim['commandId']}:1",
            "status": status,
        }
        if reason:
            body["reason"] = reason
        if native_ref:
            body["nativeRef"] = native_ref
        code, receipt = http_json(
            "POST",
            f"{self.stack.coordinator_url}/v1/commands/{claim['commandId']}/receipts",
            headers={"Idempotency-Key": self._next_key("receipt")},
            body=body,
        )
        check(code == 200, f"receipt {claim['commandId']} failed: HTTP {code} {receipt}")
        return receipt

    def _claim_start_run(self, task_id: str, command_id: str, *, node_id: str = NODE_ID) -> dict:
        claim = self._claim_command(command_id, kind="START_RUN", node_id=node_id)
        self._receipt(claim, "APPLIED")
        return claim

    def _upload_takeover_bundle(self, takeover_id: str, archive: bytes, *, node_id: str = NODE_ID) -> dict:
        digest = "sha256:" + hashlib.sha256(archive).hexdigest()
        encoded = base64.b64encode(archive).decode("ascii")
        status, result = http_json(
            "POST",
            f"{self.stack.coordinator_url}/v1/takeovers/{urllib.parse.quote(takeover_id, safe='')}/workspace-bundle",
            headers={"X-Node-Id": node_id},
            body={
                "format": "tar.gz",
                "digest": digest,
                "size": len(archive),
                "archiveBase64": encoded,
            },
        )
        check(status == 200, f"takeover bundle upload failed: HTTP {status} {result}")
        return result

    def _download_takeover_bundle(self, takeover_id: str, *, node_id: str) -> tuple[int, dict]:
        return http_json(
            "GET",
            f"{self.stack.coordinator_url}/v1/takeovers/{urllib.parse.quote(takeover_id, safe='')}/workspace-bundle",
            headers={"X-Node-Id": node_id},
        )

    def _claim_control(
        self,
        task_id: str,
        run_id: str,
        epoch: str,
        command_id: str,
        status: str,
        reason: str | None = None,
        native_ref: str | None = None,
    ) -> dict:
        lease = {"taskId": task_id, "runId": run_id, "epoch": int(epoch)}
        claim = self._claim_command(command_id, lease=lease)
        check(
            claim.get("runId") == run_id and str(claim.get("epoch")) == str(epoch),
            f"control claim mismatch for {command_id}: expected run {run_id}/epoch {epoch}, got {claim}",
        )
        self._receipt(claim, status, reason=reason, native_ref=native_ref)
        return claim

    def _hold(self, task_id: str) -> dict:
        task = self.web_task(task_id)
        status, hold = http_json(
            "POST",
            f"{self.stack.api_base}/tasks/{urllib.parse.quote(task_id, safe='')}/hold",
            headers={"X-Actor": ACTOR, "Idempotency-Key": self._next_key("hold")},
            body={"expectedTaskRev": task["rev"], "reason": "live dev stack hold"},
        )
        check(status == 200, f"hold failed: HTTP {status} {hold}")
        return hold

    def _create_running_task(self) -> tuple[str, str, dict]:
        created = self.cli_run("create", "--harness", "codex")
        match = re.search(r"result taskId=(\S+) commandId=(\S+)", created.stdout)
        check(match is not None, f"could not parse create output:\n{created.stdout}")
        task_id, start_command_id = match.group(1), match.group(2)
        claim = self._claim_start_run(task_id, start_command_id)
        task = self.web_task(task_id)
        check(
            task["phase"] == "RUNNING"
            and task["currentRunId"] == claim["runId"]
            and str(task["currentRunEpoch"]) == str(claim["epoch"])
            and task["goalVersion"] == "1",
            f"task {task_id} not RUNNING run-1/epoch-1 after receipt: {task}",
        )
        self.seeded += 1
        return task_id, start_command_id, claim

    def _store_manifest(
        self,
        run_id: str,
        goal_version: str,
        token_value: int,
        p0_digest: str,
        command_id: str | None = None,
    ) -> dict:
        manifest = {
            "goalVersion": str(goal_version),
            "planRef": "S1",
            "p0Digest": p0_digest,
            "includedEvidence": [
                {"kind": "GOAL", "ref": "goal:web/index.html", "digest": "sha256:goal"},
                {"kind": "CONSTRAINT", "ref": "constraint:allow", "digest": "sha256:constraint"},
            ],
            "omittedEntries": [{"ref": "history:1", "reason": "BUDGET"}],
            "summarySources": [{"ref": "summary:1", "digest": "sha256:summary"}],
            "renderer": {"name": "native-live-renderer", "version": "1.0.0"},
            "tokenEstimate": {"method": "heuristic", "value": token_value},
        }
        body: dict = {"manifest": manifest}
        if command_id:
            body["commandId"] = command_id
        status, stored = http_json(
            "POST",
            f"{self.stack.coordinator_url}/v1/runs/{urllib.parse.quote(run_id, safe='')}/context-manifests",
            headers={"Idempotency-Key": self._next_key("manifest")},
            body=body,
        )
        check(status == 201, f"store context manifest failed: HTTP {status} {stored}")
        check(stored.get("goalVersion") == str(goal_version), f"stored manifest goalVersion mismatch: {stored}")
        check(stored.get("runId") == run_id, f"stored manifest runId mismatch: {stored}")
        check(str(stored.get("manifestDigest", "")).startswith("sha256:"), f"stored manifest digest missing: {stored}")
        self.manifests_seeded += 1
        return stored

    def _open_correction_approval(self, task_id: str, claim: dict, preview: dict | None = None) -> tuple[str, dict]:
        task = self.web_task(task_id)
        status, hold = http_json(
            "POST",
            f"{self.stack.api_base}/tasks/{urllib.parse.quote(task_id, safe='')}/hold",
            headers={"X-Actor": ACTOR, "Idempotency-Key": self._next_key("hold")},
            body={"expectedTaskRev": task["rev"], "reason": "live dev stack correction seed"},
        )
        check(status == 200, f"hold failed: HTTP {status} {hold}")
        expires_at = (datetime.now(timezone.utc) + timedelta(minutes=15)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        choices = ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]
        bound_facts = {
            "taskId": task_id,
            "runId": claim["runId"],
            "nodeId": NODE_ID,
            "epoch": str(claim["epoch"]),
            "goalVersion": str(task["goalVersion"]),
            "planRef": "S1",
            "workspaceRev": "W0",
            "decisionRef": "D1",
            "originalActionDigest": "sha256:original-action",
            "replacementPlanDigest": "sha256:replacement-plan",
            "capabilityRef": CAPABILITY_REF,
            "allowedChoiceSet": choices,
            "expiresAt": expires_at,
        }
        if preview is not None:
            bound_facts["preview"] = preview
        status, approval = http_json(
            "POST",
            f"{self.stack.coordinator_url}/v1/runs/{claim['runId']}/approvals",
            headers={"Idempotency-Key": self._next_key("open-approval")},
            body={
                "kind": "CORRECTION",
                "decisionRef": "D1",
                "expectedTaskRev": str(hold["rev"]),
                "boundFacts": bound_facts,
                "choices": choices,
                "expiresAt": expires_at,
            },
        )
        check(status == 201, f"open CORRECTION approval failed: HTTP {status} {approval}")
        return approval["approvalId"], approval

    def _open_final_approval(self, task_id: str, claim: dict, preview: dict | None = None) -> tuple[str, dict]:
        task = self.web_task(task_id)
        assertion = {
            "assertionId": "AC01",
            "inputsDigest": "sha256:inputs",
            "expected": "PASS",
            "actual": "PASS",
            "status": "PASS",
            "source": "INDEPENDENT_VERIFIER",
            "evidenceRef": "evidence:AC01",
            "verifierVersion": "verifier@1.0.0",
        }
        bundle_body: dict = {
            "workspaceRev": "W1",
            "goalVersion": str(task["goalVersion"]),
            "planRef": "S1",
            "bundleRef": "B1",
            "assertionResults": [assertion],
            "artifactRef": "artifact:W1",
        }
        if preview is not None:
            bundle_body["workspacePreview"] = preview
        status, bundle = http_json(
            "POST",
            f"{self.stack.coordinator_url}/v1/runs/{claim['runId']}/bundles",
            headers={"Idempotency-Key": self._next_key("bundle")},
            body=bundle_body,
        )
        check(status == 201, f"submit E2 bundle failed: HTTP {status} {bundle}")
        check(bundle.get("acceptanceEligible") is True, f"bundle was not eligible: {bundle}")
        check(bool(bundle.get("approvalId")), f"eligible bundle did not create a FINAL approval: {bundle}")
        return bundle["approvalId"], bundle

    def seed_task(self, approval_kind: str, preview: dict | None = None) -> dict:
        """Create a task via the native CLI, drive node protocol to RUNNING,
        then open a CORRECTION or FINAL approval (optionally with a preview)."""
        created = self.cli_run("create", "--harness", "codex")
        match = re.search(r"result taskId=(\S+) commandId=(\S+)", created.stdout)
        check(match is not None, f"could not parse create output:\n{created.stdout}")
        task_id = match.group(1)
        start_command_id = match.group(2)
        claim = self._claim_start_run(task_id, start_command_id)
        task = self.web_task(task_id)
        check(task["phase"] == "RUNNING", f"task {task_id} not RUNNING after receipt: {task['phase']}")
        if approval_kind == "CORRECTION":
            approval_id, _ = self._open_correction_approval(task_id, claim, preview=preview)
            expected_phase = "WAITING_DECISION"
            expected_kind = "CORRECTION"
        elif approval_kind == "FINAL":
            approval_id, _ = self._open_final_approval(task_id, claim, preview=preview)
            expected_phase = "AWAITING_ACCEPTANCE"
            expected_kind = "FINAL"
        else:
            raise VerificationError(f"unknown approval kind {approval_kind}")
        task = self.web_task(task_id)
        check(task["phase"] == expected_phase, f"seeded task {task_id} phase {task['phase']} != {expected_phase}")
        approvals = [item for item in task.get("approvals", []) if item.get("approvalId") == approval_id]
        check(len(approvals) == 1, f"seeded approval {approval_id} not present on task {task_id}")
        check(approvals[0]["kind"] == expected_kind, f"approval kind mismatch: {approvals[0]['kind']}")
        check(approvals[0]["state"] == "PENDING", f"approval state mismatch: {approvals[0]['state']}")
        check(approvals[0]["executable"] is True, f"seeded approval is not executable: {approvals[0]}")
        self.seeded += 1
        if preview is not None:
            self.previews_seeded += 1
        return {
            "taskId": task_id,
            "approvalId": approval_id,
            "runId": claim["runId"],
            "kind": expected_kind,
        }

    def _post_control_direct(self, task: dict, kind: str, reason: str) -> tuple[int, dict]:
        body = {
            "expectedTaskRev": str(task["rev"]),
            "runId": task["currentRunId"],
            "epoch": str(task["currentRunEpoch"]),
            "kind": kind,
            "reason": reason,
        }
        return http_json(
            "POST",
            f"{self.stack.api_base}/tasks/{urllib.parse.quote(task['taskId'], safe='')}/commands",
            headers={"X-Actor": ACTOR, "Idempotency-Key": self._next_key("direct-control")},
            body=body,
        )

    def _takeover_direct(
        self,
        task: dict,
        *,
        reason: str,
        key: str | None = None,
        expected_rev: str | None = None,
        run_id: str | None = None,
        epoch: str | None = None,
        actor: str | None = ACTOR,
        extra_body: dict | None = None,
    ) -> tuple[int, dict]:
        body = {
            "expectedTaskRev": str(task["rev"] if expected_rev is None else expected_rev),
            "runId": task.get("currentRunId") if run_id is None else run_id,
            "epoch": str(task.get("currentRunEpoch") if epoch is None else epoch),
            "reason": reason,
        }
        if extra_body:
            body.update(extra_body)
        headers = {"Idempotency-Key": key or self._next_key("direct-takeover")}
        if actor is not None:
            headers["X-Actor"] = actor
        return http_json(
            "POST",
            f"{self.stack.api_base}/tasks/{urllib.parse.quote(task['taskId'], safe='')}/takeover",
            headers=headers,
            body=body,
        )

    def _check_handoff_digest(self, handoff: dict, label: str) -> None:
        check(isinstance(handoff, dict), f"{label}: handoff is not an object: {handoff!r}")
        payload = {key: value for key, value in handoff.items() if key not in {"createdAt", "handoffDigest"}}
        expected = "sha256:" + hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
        check(
            handoff.get("handoffDigest") == expected,
            f"{label}: handoffDigest mismatch (expected {expected}, got {handoff.get('handoffDigest')})",
        )
        check(
            re.fullmatch(r"sha256:[0-9a-f]{64}", str(handoff.get("handoffDigest", ""))) is not None,
            f"{label}: handoffDigest is not sha256:<64 hex>: {handoff.get('handoffDigest')}",
        )
        check(
            isinstance(handoff.get("createdAt"), str) and handoff["createdAt"].endswith("Z"),
            f"{label}: handoff createdAt missing/invalid: {handoff.get('createdAt')}",
        )
        check(handoff.get("truncated") is False, f"{label}: expected truncated=false: {handoff.get('truncated')}")

    # -- scenarios ---------------------------------------------------------

    def _list_row(self, task_id: str) -> str:
        output = self.cli_run("list").stdout
        for line in output.splitlines():
            if line.startswith("task ") and f"taskId={task_id} " in line:
                return line
        raise VerificationError(f"task {task_id} not found in CLI list:\n{output}")

    def _show(self, task_id: str) -> str:
        return self.cli_run("show", task_id).stdout

    def verify_projects_registry(self) -> None:
        """PR1 project registry: legacy P9 project inferred from node heartbeat."""
        self._heartbeat()
        output = self.cli_run("projects").stdout
        lines = [line for line in output.splitlines() if line.startswith("project ")]
        target = next((line for line in lines if "projectId=P9 " in line), None)
        check(target is not None, f"projects did not list P9:\n{output}")
        check('displayName="P9"' in target, f"legacy P9 displayName fallback mismatch: {target}")
        check("kind=unknown" in target and "registered=false" in target, f"legacy P9 kind/registration mismatch: {target}")
        check("workerNodeId=-" in target and "workerOnline=unknown" in target, f"legacy P9 worker projection mismatch: {target}")
        check("nodeCount=1 " in target and "onlineNodeCount=1" in target, f"P9 node counts mismatch: {target}")
        check("result projects=1" in output, f"expected one accessible project:\n{output}")

        status, payload = http_json("GET", f"{self.stack.api_base}/projects", headers={"X-Actor": ACTOR})
        check(status == 200, f"GET /api/v1/projects via web proxy failed: HTTP {status} {payload}")
        projects = payload.get("projects", [])
        check([item.get("projectId") for item in projects] == [PROJECT], f"web proxy project list mismatch: {payload}")
        project = projects[0]
        check(project.get("registered") is False and project.get("kind") == "unknown", f"legacy P9 registration mismatch: {project}")
        check(project.get("workerNodeId") is None and project.get("workerOnline") is None, f"legacy P9 worker projection mismatch: {project}")
        check("sourceLabel" in project and "hostLabel" in project and "profileSummary" in project, f"project metadata fields missing: {project}")
        check("path" not in project and "sourcePath" not in project, f"project projection must not expose Host paths: {project}")
        print(f"PASS project registry: P9 listed via CLI + web proxy (legacy, node {NODE_ID} online: 1/1)")

    def verify_execution_fields(self) -> None:
        """P2 additive execution/approval-policy fields via CLI + Q1 detail."""
        analysis_client_id = self._next_key("analysis")
        created_analysis = self.cli_run(
            "create",
            "--harness", "codex",
            "--delivery-type", "analysis",
            "--workspace-mode", "isolated_copy",
            "--client-task-id", analysis_client_id,
        )
        match = re.search(r"created taskId=(\S+) .*?developmentSession=(\S+)", created_analysis.stdout)
        check(match is not None, f"could not parse analysis create output:\n{created_analysis.stdout}")
        analysis_task_id, analysis_session = match.group(1), match.group(2)
        check(analysis_session == "-", f"analysis task must not carry a developmentSession: {created_analysis.stdout}")
        analysis_task = self.web_task(analysis_task_id)
        check(
            analysis_task.get("deliveryType") == "analysis"
            and analysis_task.get("workspaceMode") == "isolated_copy",
            f"analysis task detail mismatch: {analysis_task}",
        )
        check(not analysis_task.get("developmentSession"), f"analysis task should not have a session: {analysis_task}")
        analysis_show = self._show(analysis_task_id)
        check(
            "execution deliveryType=analysis workspaceMode=isolated_copy developmentSession=-" in analysis_show,
            f"show missing analysis execution metadata:\n{analysis_show}",
        )

        session_id = f"live-sess-{self.counter + 1}"
        session_client_id = self._next_key("session")
        created_session = self.cli_run(
            "create",
            "--harness", "codex",
            "--workspace-mode", "git_worktree",
            "--development-session", session_id,
            "--maker-checker",
            "--required-approvals", "2",
            "--client-task-id", session_client_id,
        )
        match = re.search(r"created taskId=(\S+) .*?developmentSession=(\S+)", created_session.stdout)
        check(match is not None, f"could not parse session create output:\n{created_session.stdout}")
        session_task_id, echoed_session = match.group(1), match.group(2)
        check(echoed_session == session_id, f"TaskAccepted developmentSession mismatch: {created_session.stdout}")
        session_task = self.web_task(session_task_id)
        check(
            session_task.get("workspaceMode") == "git_worktree"
            and session_task.get("developmentSession") == session_id,
            f"session task detail mismatch: {session_task}",
        )
        check(
            "deliveryType" not in session_task or session_task.get("deliveryType") is None,
            f"default code deliveryType should be absent on the task: {session_task}",
        )
        policy = session_task.get("approvalPolicy") or {}
        check(
            policy.get("makerChecker") is True and policy.get("requiredApprovals") == 2,
            f"approvalPolicy mismatch: {session_task.get('approvalPolicy')}",
        )
        session_show = self._show(session_task_id)
        check(
            f"execution deliveryType=- workspaceMode=git_worktree developmentSession={session_id}" in session_show,
            f"show missing session execution metadata:\n{session_show}",
        )

        self.seeded += 2
        print(
            f"PASS execution/approval fields: analysis+isolated_copy task={analysis_task_id}; "
            f"worktree+session+maker-checker(2) task={session_task_id}"
        )

    def verify_decision(self, choice: str, approval_kind: str) -> None:
        seed = self.seed_task(approval_kind)
        task_id = seed["taskId"]
        approval_id = seed["approvalId"]

        row = self._list_row(task_id)
        check("pending=1 " in row, f"list row should show 1 pending approval: {row}")
        check("actionable=true" in row, f"list row should be actionable: {row}")
        check(f"pendingKinds={seed['kind']}" in row, f"list row kind mismatch: {row}")

        detail_before = self._show(task_id)
        check(f"approval approvalId={approval_id} " in detail_before, f"show output missing approval: {detail_before}")
        check("preview state=missing" in detail_before, f"approval without preview should report missing preview state:\n{detail_before}")
        check("executable=true" in detail_before, f"approval should be executable: {detail_before}")
        check("guidance tone=pending title=\"Action needed\"" in detail_before, f"missing action-needed guidance: {detail_before}")
        for expected_choice in (["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"] if approval_kind == "CORRECTION" else ["ACCEPT", "RETURN"]):
            check(expected_choice in detail_before, f"show output missing choice {expected_choice}")

        decided = self.cli_run("decide", approval_id, choice, "--reason", f"live verification {choice}")
        output = decided.stdout
        match = re.search(
            r"result approvalId=(\S+) choice=(\S+) taskPhase=(\S+) taskRev=(\S+)",
            output,
        )
        check(match is not None, f"could not parse decide output:\n{output}")
        reported_phase = match.group(3)
        parsed_task_id = re.search(r"result taskId=(\S+)", output)
        check(parsed_task_id is not None, f"decide output did not include refreshed task:\n{output}")
        check(parsed_task_id.group(1) == task_id, f"decide refreshed wrong task: {parsed_task_id.group(1)}")

        expected_phase, expected_control = {
            "CORRECT": ("CORRECTING", None),
            "REPLAN": ("WAITING_DECISION", "REQUEST_REPLAN"),
            "REQUEST_REVISION": ("WAITING_DECISION", None),
            "CANCEL": ("STOPPING", "CANCEL_RUN"),
            "ACCEPT": ("DONE", None),
            "RETURN": ("RUNNING", None),
        }[choice]
        check(reported_phase == expected_phase, f"{choice}: reported phase {reported_phase} != {expected_phase}")

        task = self.web_task(task_id)
        check(task["phase"] == expected_phase, f"{choice}: authoritative phase {task['phase']} != {expected_phase}")
        approval = next(item for item in task["approvals"] if item["approvalId"] == approval_id)
        check(approval["state"] == "DECIDED", f"{choice}: approval state {approval['state']}")
        check(approval["choice"] == choice, f"{choice}: approval choice {approval['choice']}")

        controls = [item for item in [task.get("latestControlCommand")] if item]
        if expected_control is None:
            check(not controls, f"{choice}: unexpected latestControlCommand {controls}")
        else:
            check(len(controls) == 1, f"{choice}: expected latestControlCommand {expected_control}, got {controls}")
            control = controls[0]
            check(control["kind"] == expected_control, f"{choice}: control kind {control['kind']} != {expected_control}")
            check(control["status"] == "PENDING", f"{choice}: control status should still be PENDING, got {control['status']}")

        if choice == "CANCEL":
            check(task["phase"] != "CANCELLED", "CANCEL must not optimistically report CANCELLED")
            check("not cancelled yet" in output.lower(), f"CANCEL outcome should not claim cancellation:\n{output}")
            check("CANCELLED appears only after" in output, f"CANCEL outcome should explain APPLIED receipt requirement:\n{output}")
            check("Stop/cancel pending node confirmation" in output, f"CANCEL detail should show pending control summary:\n{output}")
        elif choice in {"REPLAN", "REQUEST_REVISION"}:
            check("P3" in output, f"{choice} outcome should direct to goal revision (P3):\n{output}")
        elif choice == "ACCEPT":
            check("Accepted — task DONE" in output or "task is done" in output.lower(), f"ACCEPT outcome missing DONE confirmation:\n{output}")
        elif choice == "CORRECT":
            check("Correction approved" in output, f"CORRECT outcome missing title:\n{output}")
        elif choice == "RETURN":
            check("Returned for revision" in output, f"RETURN outcome missing title:\n{output}")

        row_after = self._list_row(task_id)
        check("pending=0 " in row_after, f"list row should show 0 pending after {choice}: {row_after}")
        check("actionable=false" in row_after, f"list row should no longer be actionable after {choice}: {row_after}")

        detail_after = self._show(task_id)
        check(f"result taskId={task_id} phase={expected_phase}" in detail_after, f"refreshed show output mismatch after {choice}:\n{detail_after}")
        if expected_control is not None:
            check(f"control commandId={controls[0]['commandId']} kind={expected_control} status=PENDING" in detail_after, f"show missing latest control after {choice}:\n{detail_after}")
        else:
            check("control commandId=" not in detail_after, f"unexpected control in show after {choice}:\n{detail_after}")

        self.decisions += 1
        print(f"PASS decision {seed['kind']}/{choice}: task={task_id} phase={task['phase']} rev={task['rev']} control={expected_control or 'none'}")

    def verify_double_decision_is_rejected(self) -> None:
        final = next(
            (
                task
                for task in self.web_list()
                if task.get("phase") == "DONE"
            ),
            None,
        )
        check(final is not None, "no DONE task available for double-decision check")
        task = self.web_task(final["taskId"])
        approval = next(item for item in task["approvals"] if item["kind"] == "FINAL")
        result = self.cli_run("decide", approval["approvalId"], "ACCEPT", expect_ok=False)
        check(result.returncode == 2, f"double decision should fail with exit 2, got {result.returncode}\n{result.stdout}\n{result.stderr}")
        combined = result.stdout + result.stderr
        check("error:" in combined, f"double decision missing error line:\n{combined}")
        check(
            "APPROVAL_FINAL" in combined or "no longer pending" in combined or "APPROVAL_NOT_EXECUTABLE" in combined,
            f"double decision error not explicit:\n{combined}",
        )
        after = self.web_task(final["taskId"])
        check(after["phase"] == "DONE", f"task phase changed after rejected double decision: {after['phase']}")
        updated = next(item for item in after["approvals"] if item["approvalId"] == approval["approvalId"])
        check(updated["state"] == "DECIDED", f"approval state changed after rejected double decision: {updated['state']}")
        print(f"PASS double-decision rejected: task={final['taskId']} approval={approval['approvalId']} phase=DONE unchanged")


    # -- 1.1 preview / steer helpers ---------------------------------------

    def _approval_direct(self, approval_id: str) -> dict:
        status, payload = http_json(
            "GET",
            f"{self.stack.api_base}/approvals/{urllib.parse.quote(approval_id, safe='')}",
            headers={"X-Actor": ACTOR},
        )
        check(status == 200, f"GET approval {approval_id} failed: HTTP {status} {payload}")
        return payload

    def _get_command_direct(self, command_id: str) -> dict:
        status, payload = http_json(
            "GET",
            f"{self.stack.coordinator_url}/v1/commands/{urllib.parse.quote(command_id, safe='')}",
        )
        check(status == 200, f"GET command {command_id} failed: HTTP {status} {payload}")
        return payload

    def _post_command_direct(
        self,
        task: dict,
        kind: str,
        *,
        reason: str,
        instruction: str | None = None,
        expected_rev: str | None = None,
        run_id: str | None = None,
        epoch: str | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[int, dict]:
        body = {
            "expectedTaskRev": str(expected_rev if expected_rev is not None else task["rev"]),
            "runId": run_id if run_id is not None else task["currentRunId"],
            "epoch": str(epoch if epoch is not None else task["currentRunEpoch"]),
            "kind": kind,
            "reason": reason,
        }
        if instruction is not None:
            body["instruction"] = instruction
        return http_json(
            "POST",
            f"{self.stack.api_base}/tasks/{urllib.parse.quote(task['taskId'], safe='')}/commands",
            headers={"X-Actor": ACTOR, "Idempotency-Key": idempotency_key or self._next_key("direct-command")},
            body=body,
        )

    def _steer_cli(self, task_id: str, instruction: str, *, alias: bool = False, reason: str | None = None):
        if alias:
            arguments = ["steer", task_id, "--instruction", instruction]
        else:
            arguments = ["control", task_id, "STEER_RUN", "--instruction", instruction]
        if reason:
            arguments += ["--reason", reason]
        return self.cli_run(*arguments)

    def _parse_steer_result(self, stdout: str, context: str):
        match = re.search(
            r"result taskId=(\S+) kind=STEER_RUN phase=(\S+) taskRev=(\S+) commandId=(\S+) status=(\S+)",
            stdout,
        )
        check(match is not None, f"could not parse steer output ({context}):\n{stdout}")
        return match

    # -- 1.1 preview scenario ----------------------------------------------

    def verify_preview(self) -> None:
        # A1 CORRECTION approval with boundFacts.preview -> A2/Q1/CLI display.
        preview = workspace_preview_fixture("W0", label="a1")
        seed = self.seed_task("CORRECTION", preview=preview)
        task_id = seed["taskId"]
        approval_id = seed["approvalId"]

        direct = self._approval_direct(approval_id)
        bound_facts = direct.get("boundFacts") or {}
        check(bound_facts.get("preview") == preview, f"A2 did not return boundFacts.preview verbatim: {bound_facts.get('preview')}")
        check(bound_facts.get("workspaceRev") == "W0", f"A2 workspaceRev mismatch: {bound_facts.get('workspaceRev')}")
        check(str((bound_facts.get("preview") or {}).get("previewDigest", "")) == preview["previewDigest"], "A2 previewDigest mismatch")
        check(direct.get("executable") is True and direct.get("state") == "PENDING", f"A1 preview approval gating changed: {direct}")

        approval_out = self.cli_run("approval", approval_id).stdout
        check("preview state=available workspaceRev=W0" in approval_out, f"CLI approval missing preview summary:\n{approval_out}")
        check(f"previewDigest={preview['previewDigest']}" in approval_out, f"previewDigest missing from CLI output:\n{approval_out}")
        check("generatedAt=2026-12-23T10:00:00Z" in approval_out, f"generatedAt missing from CLI output:\n{approval_out}")
        check(
            "fileCount=4 filesShown=4 additions=16 deletions=5 truncated=false nodeTruncated=false redactions=2" in approval_out,
            f"preview summary totals mismatch:\n{approval_out}",
        )
        files = [line for line in approval_out.splitlines() if line.startswith("previewFile ")]
        check(len(files) == 4, f"expected 4 preview file rows, got {len(files)}:\n{approval_out}")
        check("path=web/index.html status=MODIFIED additions=12 deletions=4 binary=false protected=false outsideAllow=false" in files[0], f"file row 1 mismatch: {files[0]}")
        check("diffDisplayable=true diffLines=4" in files[0], f"file row 1 diff mismatch: {files[0]}")
        check("path=web/notes.md status=ADDED additions=3 deletions=0 binary=false protected=true outsideAllow=false" in files[1], f"file row 2 mismatch: {files[1]}")
        check("path=secrets/.env status=MODIFIED additions=1 deletions=1 binary=false protected=false outsideAllow=true" in files[2], f"file row 3 mismatch: {files[2]}")
        check("path=assets/logo.png status=ADDED additions=0 deletions=0 binary=true protected=false outsideAllow=false" in files[3], f"file row 4 mismatch: {files[3]}")
        check("diffDisplayable=false diffLines=0" in files[3], f"binary preview row must not expose a diff: {files[3]}")
        check("Preview flags: 1 protected file(s), 1 outsideAllow file(s). These flags are advisory and do not grant permissions." in approval_out, f"preview flags warning missing:\n{approval_out}")
        check("2 credential-like value(s) were redacted in diff excerpts by the node." in approval_out, f"preview redaction warning missing:\n{approval_out}")
        check("binary-diff-should-not-render" not in approval_out, f"binary diff content must not be rendered:\n{approval_out}")

        detail_out = self.cli_run("show", task_id).stdout
        check("preview state=available workspaceRev=W0" in detail_out, f"Q1 show missing preview summary:\n{detail_out}")
        check("previewFile path=web/index.html" in detail_out, f"Q1 show missing preview files:\n{detail_out}")
        row = self._list_row(task_id)
        check("pending=1 " in row and "actionable=true" in row, f"preview approval list row changed: {row}")

        # Decision gating/flow is unchanged by the preview: decide CORRECT and
        # verify the decision request still carries only the approval snapshot.
        decided = self.cli_run("decide", approval_id, "CORRECT", "--reason", "preview decision smoke")
        match = re.search(r"result approvalId=(\S+) choice=(\S+) taskPhase=(\S+) taskRev=(\S+)", decided.stdout)
        check(match is not None, f"could not parse preview decision output:\n{decided.stdout}")
        check(match.group(3) == "CORRECTING", f"preview decision phase changed: {match.groups()}")
        self.decisions += 1
        task = self.web_task(task_id)
        check(task["phase"] == "CORRECTING", f"authoritative phase after preview decision mismatch: {task['phase']}")
        approval = next(item for item in task["approvals"] if item["approvalId"] == approval_id)
        check(approval["state"] == "DECIDED" and approval["choice"] == "CORRECT", f"preview approval decision mismatch: {approval}")
        check((approval.get("boundFacts") or {}).get("preview") == preview, "Q1 lost boundFacts.preview after decision")
        task_after = self.web_task(task_id)
        check(task_after.get("currentRunId") and task_after.get("currentRunEpoch") is not None, f"CORRECTING task missing run/epoch: {task_after}")
        self.correcting_task = {
            "taskId": task_id,
            "runId": task_after["currentRunId"],
            "epoch": str(task_after["currentRunEpoch"]),
        }

        # A2 FINAL approval with E2 workspacePreview -> copied to boundFacts.preview.
        final_preview = workspace_preview_fixture("W1", label="a2")
        final_seed = self.seed_task("FINAL", preview=final_preview)
        final_task_id = final_seed["taskId"]
        final_approval_id = final_seed["approvalId"]
        final_direct = self._approval_direct(final_approval_id)
        final_facts = final_direct.get("boundFacts") or {}
        check(final_facts.get("preview") == final_preview, "A2 FINAL did not return boundFacts.preview verbatim")
        check(str((final_facts.get("preview") or {}).get("previewDigest", "")) == final_preview["previewDigest"], "A2 FINAL previewDigest mismatch")
        check(final_direct.get("executable") is True, f"A2 FINAL preview approval should stay executable: {final_direct}")
        final_out = self.cli_run("approval", final_approval_id).stdout
        check("preview state=available workspaceRev=W1" in final_out, f"FINAL CLI approval missing preview summary:\n{final_out}")
        check(f"previewDigest={final_preview['previewDigest']}" in final_out, f"FINAL previewDigest missing:\n{final_out}")
        check("additions=16 deletions=5" in final_out and "redactions=2" in final_out, f"FINAL preview totals mismatch:\n{final_out}")
        final_row = self._list_row(final_task_id)
        check("pending=1 " in final_row and "actionable=true" in final_row, f"FINAL preview approval list row changed: {final_row}")

        self.previews_read += 2
        print(
            f"PASS preview A1/A2: correction task={task_id} + final task={final_task_id} "
            f"files=4 each (protected=1, outsideAllow=1, binary=1) additions=16 deletions=5 redactions=2"
        )

    # -- 1.1 steer scenario -------------------------------------------------

    def verify_steer(self) -> None:
        # 1) RUNNING: full PENDING -> APPLIED / REJECTED (F10 stale) / UNSUPPORTED
        #    lifecycle plus stop/cancel remaining available while steer pending.
        task_id, start_cmd, claim = self._create_running_task()
        run_id = claim["runId"]
        epoch = str(claim["epoch"])
        task = self.web_task(task_id)
        rev_before = str(task["rev"])
        instruction = "  Prefer smaller edits and keep tests green.  "
        trimmed = "Prefer smaller edits and keep tests green."
        check(len(trimmed) == 42, "live steer fixture length drifted")

        steered = self._steer_cli(task_id, instruction)
        out = steered.stdout
        match = self._parse_steer_result(out, "RUNNING steer")
        phase1, rev1, cmd1 = match.group(2), match.group(3), match.group(4)
        check(phase1 == "RUNNING" and rev1 == rev_before and match.group(5) == "PENDING", f"steer queue changed phase/rev or status: {match.groups()}")
        check("Steer queued — awaiting node delivery" in out and "It is NOT delivered yet" in out, f"202 outcome must not claim delivery:\n{out}")
        check("Steer delivered" not in out, f"202 output must not say delivered:\n{out}")
        check(f"instructionLength=42" in out and f"runId={run_id}" in out and f"epoch={epoch}" in out, f"steer result metadata mismatch:\n{out}")
        self.steers_queued += 1

        task = self.web_task(task_id)
        check(task["phase"] == "RUNNING" and str(task["rev"]) == rev_before and task["currentRunId"] == run_id, f"steer changed task phase/rev/run: {task}")
        control = task["latestControlCommand"]
        check(
            control["commandId"] == cmd1 and control["kind"] == "STEER_RUN"
            and control["status"] == "PENDING" and control["instruction"] == trimmed,
            f"latest steer projection mismatch: {control}",
        )
        check(control["runId"] == run_id and str(control["epoch"]) == epoch and control["expectedPhase"] == "RUNNING", f"steer run/epoch/expectedPhase mismatch: {control}")
        check(task.get("approvals") == [], f"steer must not create/supersede approvals: {task.get('approvals')}")

        show = self._show(task_id)
        check(f"steer commandId={cmd1} status=PENDING" in show, f"show missing steer status:\n{show}")
        check(f"steerAvailability activePhase=true canSend=false" in show and f"steerBusy={cmd1}" in show, f"show steer availability mismatch:\n{show}")
        check("controlAvailability stopAllowed=true cancelAllowed=true" in show, f"stop/cancel must remain available while steer pending:\n{show}")
        check("Steer command " in show and "is awaiting node delivery; Request stop / Cancel run remain available independently." in show, f"hard-control hint missing pending steer note:\n{show}")
        check("Steer queued — awaiting node delivery" in show and "It is NOT delivered yet" in show, f"show missing queued steer summary:\n{show}")
        check("phase=CANCELLED" not in show, f"steer pending must not show CANCELLED:\n{show}")

        # Server-side second steer while first is pending -> STEER_IN_PROGRESS.
        status, payload = self._post_command_direct(
            task, "STEER_RUN", reason="live second steer probe", instruction="Second steer while first pending"
        )
        check(status == 409 and payload.get("code") == "STEER_IN_PROGRESS", f"second steer should be STEER_IN_PROGRESS: HTTP {status} {payload}")
        after = self.web_task(task_id)
        check(after["latestControlCommand"]["commandId"] == cmd1 and str(after["rev"]) == rev_before, "rejected STEER_IN_PROGRESS mutated task")

        # Node delivers to active turn -> APPLIED, task/rev/run unchanged.
        self._claim_control(task_id, run_id, epoch, cmd1, "APPLIED", reason="steer delivered to active turn", native_ref="turn-live-1")
        self.steer_applied += 1
        task = self.web_task(task_id)
        control = task["latestControlCommand"]
        check(task["phase"] == "RUNNING" and str(task["rev"]) == rev_before and task["currentRunId"] == run_id and str(task["currentRunEpoch"]) == epoch, f"APPLIED steer changed task/run/rev: {task}")
        check(control["commandId"] == cmd1 and control["status"] == "APPLIED", f"steer APPLIED projection mismatch: {control}")
        check(control["nativeReceipt"]["status"] == "APPLIED" and control["nativeReceipt"]["nativeRef"] == "turn-live-1" and control["nativeReceipt"]["reason"] == "steer delivered to active turn", f"steer APPLIED receipt mismatch: {control['nativeReceipt']}")
        q3 = self._get_command_direct(cmd1)
        check(q3["status"] == "APPLIED" and q3["instruction"] == trimmed and q3["kind"] == "STEER_RUN", f"Q3 steer projection mismatch: {q3}")
        show_applied = self._show(task_id)
        check(f"steer commandId={cmd1} status=APPLIED" in show_applied, f"show missing APPLIED steer:\n{show_applied}")
        check("Steer delivered — command " in show_applied and "not goal approval or execution proof" in show_applied, f"show missing delivered wording:\n{show_applied}")
        check("steerAvailability activePhase=true canSend=true" in show_applied, f"steer should be re-enabled after APPLIED:\n{show_applied}")
        check(f"steerInstruction text=\"{trimmed}\"" in show_applied, f"show missing latest steer instruction:\n{show_applied}")

        # Second attempt (alias `steer`): node rejects as stale/F10 -> REJECTED.
        steered2 = self._steer_cli(task_id, "Keep the diff minimal.", alias=True)
        out2 = steered2.stdout
        match2 = self._parse_steer_result(out2, "stale steer")
        cmd2 = match2.group(4)
        check(match2.group(2) == "RUNNING" and match2.group(3) == rev_before and match2.group(5) == "PENDING", f"second steer queue mismatch: {match2.groups()}")
        check(cmd2 != cmd1, "second steer must be a new command")
        self.steers_queued += 1
        stale_reason = "stale: steer createdAt precedes active turn start (F10)"
        self._claim_control(task_id, run_id, epoch, cmd2, "REJECTED", reason=stale_reason)
        self.steer_rejected += 1
        task = self.web_task(task_id)
        control = task["latestControlCommand"]
        check(task["phase"] == "RUNNING" and str(task["rev"]) == rev_before, f"REJECTED steer changed task: {task}")
        check(control["commandId"] == cmd2 and control["status"] == "REJECTED" and control["nativeReceipt"]["status"] == "REJECTED", f"steer REJECTED projection mismatch: {control}")
        check(control["nativeReceipt"]["reason"] == stale_reason, f"steer REJECTED reason mismatch: {control['nativeReceipt']}")
        show_rejected = self._show(task_id)
        check(f"steer commandId={cmd2} status=REJECTED" in show_rejected, f"show missing REJECTED steer:\n{show_rejected}")
        check("Steer rejected — command " in show_rejected and stale_reason in show_rejected and "F10 guard" in show_rejected, f"show missing F10/rejected wording:\n{show_rejected}")
        check("Steer delivered" not in show_rejected, f"REJECTED steer must not claim delivery:\n{show_rejected}")
        check("steerAvailability activePhase=true canSend=true" in show_rejected, f"steer should be re-enabled after REJECTED:\n{show_rejected}")

        # Third attempt: non-steer harness reports UNSUPPORTED.
        steered3 = self._steer_cli(task_id, "Please keep tests green.")
        out3 = steered3.stdout
        match3 = self._parse_steer_result(out3, "unsupported steer")
        cmd3 = match3.group(4)
        check(match3.group(2) == "RUNNING" and match3.group(3) == rev_before and match3.group(5) == "PENDING", f"third steer queue mismatch: {match3.groups()}")
        self.steers_queued += 1
        unsupported_reason = "native turn steering is not supported"
        self._claim_control(task_id, run_id, epoch, cmd3, "UNSUPPORTED", reason=unsupported_reason)
        self.steer_unsupported += 1
        task = self.web_task(task_id)
        control = task["latestControlCommand"]
        check(control["commandId"] == cmd3 and control["status"] == "UNSUPPORTED" and control["nativeReceipt"]["reason"] == unsupported_reason, f"steer UNSUPPORTED projection mismatch: {control}")
        show_unsupported = self._show(task_id)
        check(f"steer commandId={cmd3} status=UNSUPPORTED" in show_unsupported, f"show missing UNSUPPORTED steer:\n{show_unsupported}")
        check("Steer unsupported — command " in show_unsupported and "no instruction was delivered" in show_unsupported, f"show missing UNSUPPORTED wording:\n{show_unsupported}")
        check("Steer delivered" not in show_unsupported, f"UNSUPPORTED steer must not claim delivery:\n{show_unsupported}")

        # Fourth steer pending, then CANCEL_RUN must still be allowed; the steer
        # is not auto-cancelled, and a later steer receipt is record-only.
        steered4 = self._steer_cli(task_id, "One more soft nudge.")
        out4 = steered4.stdout
        match4 = self._parse_steer_result(out4, "pending steer before cancel")
        cmd4 = match4.group(4)
        check(match4.group(2) == "RUNNING" and match4.group(5) == "PENDING", f"fourth steer queue mismatch: {match4.groups()}")
        self.steers_queued += 1

        cancelled = self.cli_run("control", task_id, "CANCEL_RUN")
        match_cancel = re.search(r"result taskId=(\S+) kind=(\S+) phase=(\S+) taskRev=(\S+) commandId=(\S+) retry=(\S+)", cancelled.stdout)
        check(match_cancel is not None, f"could not parse CANCEL_RUN during steer:\n{cancelled.stdout}")
        cancel_cmd = match_cancel.group(5)
        check(match_cancel.group(2) == "CANCEL_RUN" and match_cancel.group(3) == "STOPPING" and match_cancel.group(6) == "false", f"cancel during steer mismatch: {match_cancel.groups()}")
        check("Cancel requested — not cancelled yet" in cancelled.stdout and "NOT cancelled" in cancelled.stdout, f"cancel during steer claimed cancellation:\n{cancelled.stdout}")
        self.p4_controls += 1
        task = self.web_task(task_id)
        check(task["phase"] == "STOPPING" and task["latestControlCommand"]["kind"] == "CANCEL_RUN" and task["latestControlCommand"]["commandId"] == cancel_cmd and task["latestControlCommand"]["status"] == "PENDING", f"task after cancel during steer mismatch: {task}")
        steer4_q3 = self._get_command_direct(cmd4)
        check(steer4_q3["status"] == "PENDING", f"pending steer must not be auto-cancelled: {steer4_q3}")
        show_stopping = self._show(task_id)
        check("phase=STOPPING" in show_stopping and "steerAvailability activePhase=false canSend=false" in show_stopping, f"show after cancel during steer mismatch:\n{show_stopping}")
        check("phase=CANCELLED" not in show_stopping, f"cancel during steer must not claim CANCELLED:\n{show_stopping}")

        # Steer receipt while STOPPING is record-only: task/rev/run and the
        # newer CANCEL_RUN control stay unchanged; the steer command is REJECTED.
        self._claim_control(task_id, run_id, epoch, cmd4, "REJECTED", reason="stale: no active turn to steer")
        self.steer_rejected += 1
        task = self.web_task(task_id)
        check(task["phase"] == "STOPPING" and str(task["rev"]) == match_cancel.group(4), f"steer receipt while STOPPING changed task: {task}")
        check(task["latestControlCommand"]["kind"] == "CANCEL_RUN" and task["latestControlCommand"]["commandId"] == cancel_cmd and task["latestControlCommand"]["status"] == "PENDING", f"steer receipt must not replace newer hard control: {task['latestControlCommand']}")
        steer4_after = self._get_command_direct(cmd4)
        check(steer4_after["status"] == "REJECTED" and steer4_after["nativeReceipt"]["reason"] == "stale: no active turn to steer", f"steer receipt after stop mismatch: {steer4_after}")

        self._claim_control(task_id, run_id, epoch, cancel_cmd, "APPLIED", reason="native live: cancel applied")
        task = self.web_task(task_id)
        check(task["phase"] == "CANCELLED" and task["latestControlCommand"]["commandId"] == cancel_cmd and task["latestControlCommand"]["status"] == "APPLIED", f"cancel after steer did not reach CANCELLED: {task}")
        self.p4_retries += 0

        # 2) Direct API contract probes: replay, KEY_REUSED, validation,
        #    rev/run/epoch conflicts, replay after terminal, phase gating.
        direct_task_id, _, direct_claim = self._create_running_task()
        direct_run = direct_claim["runId"]
        direct_epoch = str(direct_claim["epoch"])
        direct = self.web_task(direct_task_id)
        direct_rev = str(direct["rev"])
        direct_key = "live-steer-direct-replay-1"
        status, first = self._post_command_direct(
            direct, "STEER_RUN", reason="direct steer probe",
            instruction="Direct steer attempt A", idempotency_key=direct_key,
        )
        check(status == 202 and first.get("kind") == "STEER_RUN" and first.get("status") == "PENDING", f"direct steer queue failed: HTTP {status} {first}")
        direct_cmd = first["commandId"]
        check(first.get("phase") == "RUNNING" and str(first.get("taskRev")) == direct_rev, f"direct steer changed phase/rev: {first}")
        self.steers_queued += 1

        status, replay = self._post_command_direct(
            direct, "STEER_RUN", reason="direct steer probe",
            instruction="Direct steer attempt A", idempotency_key=direct_key,
        )
        check(status == 202 and replay.get("commandId") == direct_cmd, f"same-key steer replay mismatch: HTTP {status} {replay}")
        direct_after_replay = self.web_task(direct_task_id)
        check(direct_after_replay["latestControlCommand"]["commandId"] == direct_cmd, "replay created a different steer command")

        status, payload = self._post_command_direct(
            direct, "STEER_RUN", reason="direct steer probe",
            instruction="Direct steer attempt B", idempotency_key=direct_key,
        )
        check(status == 409 and payload.get("code") == "KEY_REUSED", f"changed instruction with same key should be KEY_REUSED: HTTP {status} {payload}")

        status, payload = self._post_command_direct(
            direct, "STEER_RUN", reason="second direct steer", instruction="Second steer while first pending",
        )
        check(status == 409 and payload.get("code") == "STEER_IN_PROGRESS", f"second direct steer should be STEER_IN_PROGRESS: HTTP {status} {payload}")

        for label, body_kwargs, expected_status, expected_code in [
            ("whitespace-only", {"instruction": "   \n\t "}, 400, "INVALID_REQUEST"),
            ("NUL", {"instruction": "ok\u0000bad"}, 400, "INVALID_REQUEST"),
            ("too-long", {"instruction": "x" * 4001}, 400, "INVALID_REQUEST"),
            ("non-steer instruction", {"kind": "REQUEST_STOP", "instruction": "not allowed"}, 400, "INVALID_REQUEST"),
            ("stale rev", {"expected_rev": str(int(direct_rev) - 1)}, 409, "REV_CONFLICT"),
            ("wrong run", {"run_id": "run-bogus"}, 409, "RUN_CONFLICT"),
            ("stale epoch", {"epoch": "99"}, 412, "EPOCH_STALE"),
        ]:
            kwargs = dict(body_kwargs)
            kind = kwargs.pop("kind", "STEER_RUN")
            instruction = kwargs.pop("instruction", "Steer contract probe")
            status, payload = self._post_command_direct(
                direct, kind, reason="steer contract probe",
                instruction=instruction,
                expected_rev=kwargs.get("expected_rev"),
                run_id=kwargs.get("run_id"),
                epoch=kwargs.get("epoch"),
            )
            check(status == expected_status and payload.get("code") == expected_code, f"steer probe {label} expected {expected_status}/{expected_code}: HTTP {status} {payload}")

        # Node rejects the first direct steer as stale; replaying the original
        # key+payload still returns the cached 202 and changes nothing.
        self._claim_control(direct_task_id, direct_run, direct_epoch, direct_cmd, "REJECTED", reason="stale: steer createdAt precedes active turn start (F10)")
        self.steer_rejected += 1
        direct = self.web_task(direct_task_id)
        check(direct["phase"] == "RUNNING" and str(direct["rev"]) == direct_rev and direct["latestControlCommand"]["status"] == "REJECTED", f"direct steer REJECTED changed task: {direct}")
        status, replay_after = self._post_command_direct(
            direct, "STEER_RUN", reason="direct steer probe",
            instruction="Direct steer attempt A", idempotency_key=direct_key,
        )
        check(status == 202 and replay_after.get("commandId") == direct_cmd, f"same-key replay after terminal mismatch: HTTP {status} {replay_after}")
        direct = self.web_task(direct_task_id)
        check(direct["latestControlCommand"]["commandId"] == direct_cmd and direct["latestControlCommand"]["status"] == "REJECTED", "replay after terminal changed the steer projection")

        # Steer outside active phases (HOLDING) -> INVALID_TASK_STATE.
        self._hold(direct_task_id)
        held = self.web_task(direct_task_id)
        check(held["phase"] == "HOLDING", f"hold before steer phase probe failed: {held['phase']}")
        status, payload = self._post_command_direct(
            held, "STEER_RUN", reason="steer while holding", instruction="Not allowed while holding"
        )
        check(status == 409 and payload.get("code") == "INVALID_TASK_STATE", f"steer in HOLDING should be INVALID_TASK_STATE: HTTP {status} {payload}")
        after_hold = self.web_task(direct_task_id)
        check(after_hold["phase"] == "HOLDING" and str(after_hold["rev"]) == str(held["rev"]), f"rejected HOLDING steer mutated task: {after_hold}")

        # 3) PREPARING: steer queues after START_RUN claim before the run receipt;
        #    the steer receipt is record-only and the run proceeds to RUNNING.
        created = self.cli_run("create", "--harness", "codex")
        match_create = re.search(r"result taskId=(\S+) commandId=(\S+)", created.stdout)
        check(match_create is not None, f"could not parse create output for PREPARING steer:\n{created.stdout}")
        prep_task_id, prep_start_cmd = match_create.group(1), match_create.group(2)
        self.seeded += 1
        prep_claim = self._claim_command(prep_start_cmd, kind="START_RUN")
        prep_run = prep_claim["runId"]
        prep_epoch = str(prep_claim["epoch"])
        prep_task = self.web_task(prep_task_id)
        check(prep_task["phase"] == "PREPARING" and prep_task["currentRunId"] == prep_run, f"claimed task should be PREPARING: {prep_task}")
        prep_rev = str(prep_task["rev"])
        prep_steer = self._steer_cli(prep_task_id, "Steer while preparing.")
        prep_out = prep_steer.stdout
        prep_match = self._parse_steer_result(prep_out, "PREPARING steer")
        prep_cmd = prep_match.group(4)
        check(prep_match.group(2) == "PREPARING" and prep_match.group(3) == prep_rev and prep_match.group(5) == "PENDING", f"PREPARING steer queue mismatch: {prep_match.groups()}")
        self.steers_queued += 1
        prep_task = self.web_task(prep_task_id)
        check(prep_task["phase"] == "PREPARING" and str(prep_task["rev"]) == prep_rev and prep_task["latestControlCommand"]["commandId"] == prep_cmd and prep_task["latestControlCommand"]["instruction"] == "Steer while preparing.", f"PREPARING steer projection mismatch: {prep_task}")
        self._claim_control(prep_task_id, prep_run, prep_epoch, prep_cmd, "APPLIED", reason="steer delivered to preparing turn", native_ref="turn-prep-1")
        self.steer_applied += 1
        prep_task = self.web_task(prep_task_id)
        check(prep_task["phase"] == "PREPARING" and prep_task["latestControlCommand"]["status"] == "APPLIED", f"APPLIED steer during PREPARING changed phase: {prep_task}")
        self._receipt(prep_claim, "APPLIED")
        prep_task = self.web_task(prep_task_id)
        check(prep_task["phase"] == "RUNNING" and prep_task["latestControlCommand"]["commandId"] == prep_cmd and prep_task["latestControlCommand"]["status"] == "APPLIED", f"START_RUN receipt after steer mismatch: {prep_task}")

        # 4) CORRECTING: reuse the CORRECTING task from the preview scenario.
        check(self.correcting_task is not None, "preview scenario did not leave a CORRECTING task for steer coverage")
        corr_task_id = self.correcting_task["taskId"]
        corr_run = self.correcting_task["runId"]
        corr_epoch = self.correcting_task["epoch"]
        corr_task = self.web_task(corr_task_id)
        check(corr_task["phase"] == "CORRECTING" and corr_task["currentRunId"] == corr_run, f"CORRECTING steer task mismatch: {corr_task}")
        corr_rev = str(corr_task["rev"])
        corr_steer = self._steer_cli(corr_task_id, "Steer the correction turn.")
        corr_out = corr_steer.stdout
        corr_match = self._parse_steer_result(corr_out, "CORRECTING steer")
        corr_cmd = corr_match.group(4)
        check(corr_match.group(2) == "CORRECTING" and corr_match.group(3) == corr_rev and corr_match.group(5) == "PENDING", f"CORRECTING steer queue mismatch: {corr_match.groups()}")
        self.steers_queued += 1
        corr_task = self.web_task(corr_task_id)
        check(corr_task["phase"] == "CORRECTING" and str(corr_task["rev"]) == corr_rev and corr_task["latestControlCommand"]["commandId"] == corr_cmd and corr_task["latestControlCommand"]["instruction"] == "Steer the correction turn.", f"CORRECTING steer projection mismatch: {corr_task}")
        self._claim_control(corr_task_id, corr_run, corr_epoch, corr_cmd, "APPLIED", reason="steer delivered to correcting turn", native_ref="turn-corr-1")
        self.steer_applied += 1
        corr_task = self.web_task(corr_task_id)
        check(corr_task["phase"] == "CORRECTING" and corr_task["latestControlCommand"]["status"] == "APPLIED" and str(corr_task["rev"]) == corr_rev, f"APPLIED steer during CORRECTING changed task: {corr_task}")

        print(
            f"PASS steer: queued={self.steers_queued} applied={self.steer_applied} "
            f"rejected={self.steer_rejected} unsupported={self.steer_unsupported} "
            f"phases=PREPARING/RUNNING/CORRECTING stale/F10=REJECTED replay+KEY_REUSED+STEER_IN_PROGRESS "
            f"stop/cancel-while-pending=ok"
        )

    # -- P3 / P4 / Q6 scenarios -------------------------------------------

    def verify_p3_goal_revision_from_holding(self) -> None:
        task_id, start1, claim1 = self._create_running_task()
        run1 = claim1["runId"]
        manifest1 = self._store_manifest(run1, "1", 111, "sha256:p0-run-1", command_id=start1)

        hold = self._hold(task_id)
        check(hold["phase"] == "HOLDING", f"hold did not move task to HOLDING: {hold}")
        task = self.web_task(task_id)
        rev_before = str(task["rev"])

        stale = self.cli_run(
            "revise-goal", task_id, "--reason", "live stale rev probe",
            "--expected-rev", str(int(rev_before) - 1), expect_ok=False,
        )
        combined = stale.stdout + stale.stderr
        check(stale.returncode == 2 and "REV_CONFLICT" in combined, f"stale P3 rev should fail with REV_CONFLICT:\n{combined}")

        wrong = self.cli_run(
            "revise-goal", task_id, "--reason", "live wrong parent probe",
            "--parent-goal-version", "99", expect_ok=False,
        )
        combined = wrong.stdout + wrong.stderr
        check(wrong.returncode == 2 and "GOAL_VERSION_CONFLICT" in combined, f"wrong P3 parent should fail with GOAL_VERSION_CONFLICT:\n{combined}")

        task = self.web_task(task_id)
        check(
            task["phase"] == "HOLDING" and task["goalVersion"] == "1" and str(task["rev"]) == rev_before,
            f"failed P3 probes mutated the task: {task}",
        )

        revised = self.cli_run("revise-goal", task_id, "--reason", "live P3 from HOLDING")
        out = revised.stdout
        match = re.search(r"result taskId=(\S+) goalVersion=(\S+) phase=(\S+) taskRev=(\S+) commandId=(\S+)", out)
        check(match is not None, f"could not parse revise-goal output:\n{out}")
        new_goal, new_phase, new_rev, start2 = match.group(2), match.group(3), match.group(4), match.group(5)
        check(new_goal == "2" and new_phase == "QUEUED", f"unexpected P3 result: {match.groups()}")
        check("Goal revised to v2" in out and "START_RUN command" in out and "queued" in out, f"P3 outcome missing queued wording:\n{out}")

        task = self.web_task(task_id)
        check(
            task["phase"] == "QUEUED" and task["goalVersion"] == "2"
            and task["currentRunId"] is None and str(task["rev"]) == new_rev,
            f"authoritative task after P3 mismatch: {task}",
        )
        check(
            task.get("latestControlCommand") is None
            or task["latestControlCommand"].get("status") != "PENDING",
            f"P3 should not leave a pending control: {task.get('latestControlCommand')}",
        )

        queued_probe = self.cli_run("revise-goal", task_id, "--reason", "queued probe", expect_ok=False)
        combined = queued_probe.stdout + queued_probe.stderr
        check(
            queued_probe.returncode == 2 and "HOLDING or WAITING_DECISION" in combined,
            f"P3 in QUEUED should be locally rejected:\n{combined}",
        )

        # Q1 latestHandoff is null while QUEUED (no current run yet); the
        # handoff only appears after the node claims the new run.
        check(task.get("latestHandoff") is None, f"QUEUED task should not carry a handoff yet: {task.get('latestHandoff')}")
        handoff_missing = self.cli_run("handoff", task_id).stdout
        check(
            "handoff state=missing" in handoff_missing
            and "Advisory prior-run context only" in handoff_missing,
            f"CLI handoff while QUEUED should report missing + advisory note:\n{handoff_missing}",
        )
        show_queued = self._show(task_id)
        check(
            "handoff state=missing" in show_queued
            and "takeoverAvailability safePhase=false activeTurnPhase=false canTakeover=false" in show_queued
            and "latestTakeover state=missing" in show_queued,
            f"CLI show while QUEUED should report missing handoff/takeover + takeover gating:\n{show_queued}",
        )

        claim2 = self._claim_start_run(task_id, start2)
        check(claim2["runId"] != run1, f"P3 new run reused old run id: {claim2}")
        check(str(claim2["epoch"]) == "2", f"P3 new run epoch should be 2, got {claim2['epoch']}")
        task = self.web_task(task_id)
        check(
            task["phase"] == "RUNNING" and task["goalVersion"] == "2"
            and task["currentRunId"] == claim2["runId"] and str(task["currentRunEpoch"]) == "2",
            f"authoritative task after run-2 claim mismatch: {task}",
        )
        handoff = task.get("latestHandoff")
        self._check_handoff_digest(handoff, "P3 handoff")
        check(
            handoff["fromRunId"] == run1 and handoff["toRunId"] == claim2["runId"]
            and handoff["fromEpoch"] == "1" and handoff["toEpoch"] == "2"
            and handoff["fromGoalVersion"] == "1" and handoff["toGoalVersion"] == "2",
            f"P3 handoff run/epoch/goal transition mismatch: {handoff}",
        )
        check(handoff["toRunId"] == task["currentRunId"], f"P3 handoff toRunId != currentRunId: {handoff}")
        check(handoff["priorApprovalCount"] == 0 and handoff["priorApprovals"] == [], f"P3 handoff should have no prior approvals: {handoff}")
        check(
            handoff["priorManifestCount"] == 1
            and handoff["priorManifests"]["count"] == 1
            and handoff["priorManifests"]["digests"] == [manifest1["manifestDigest"]]
            and handoff["priorManifestDigests"] == [manifest1["manifestDigest"]]
            and handoff["priorManifests"]["truncated"] is False,
            f"P3 handoff prior manifest summary mismatch: {handoff}",
        )
        check(
            handoff["assertions"]["total"] == 0 and handoff["assertions"]["PASS"] == 0
            and handoff["assertionSummary"] == handoff["assertions"],
            f"P3 handoff assertions should be zero/mirrored: {handoff}",
        )
        check(
            isinstance(handoff.get("instructionRefs"), dict)
            and bool(handoff["instructionRefs"].get("prior"))
            and bool(handoff["instructionRefs"].get("new")),
            f"P3 handoff instruction refs missing: {handoff.get('instructionRefs')}",
        )
        check(isinstance(handoff.get("unresolvedEffects"), list), f"P3 handoff unresolvedEffects not a list: {handoff}")
        handoff_cli = self.cli_run("handoff", task_id).stdout
        check(
            "handoff state=available" in handoff_cli
            and f"fromRunId={run1} fromEpoch=1 fromGoalVersion=1 toRunId={claim2['runId']} toEpoch=2 toGoalVersion=2" in handoff_cli,
            f"CLI handoff P3 transition mismatch:\n{handoff_cli}",
        )
        check(
            "priorApprovalCount=0 priorManifestCount=1" in handoff_cli
            and f"handoffManifestDigest {manifest1['manifestDigest']}" in handoff_cli
            and "handoffAssertions total 0 · PASS 0 · FAIL 0 · UNKNOWN 0 · missing 0" in handoff_cli
            and "handoffNote Advisory prior-run context only" in handoff_cli
            and "handoffApproval " not in handoff_cli,
            f"CLI handoff P3 summary mismatch:\n{handoff_cli}",
        )
        show_run2 = self._show(task_id)
        check(
            "handoff state=available" in show_run2
            and "handoffNote Advisory prior-run context only" in show_run2
            and "takeoverAvailability safePhase=false activeTurnPhase=true canTakeover=false" in show_run2,
            f"CLI show after run-2 should include handoff + active takeover gating:\n{show_run2}",
        )
        self._store_manifest(claim2["runId"], "2", 222, "sha256:p0-run-2", command_id=start2)

        listed = self.cli_run("manifests", task_id, "--limit", "100")
        lines = [line for line in listed.stdout.splitlines() if line.startswith("manifest ")]
        check(len(lines) == 2, f"expected 2 Q6 manifests, got:\n{listed.stdout}")
        check("goalVersion=2" in lines[0] and f"runId={claim2['runId']}" in lines[0], f"newest Q6 row should be run-2/goal v2:\n{lines}")
        check("goalVersion=1" in lines[1] and f"runId={run1}" in lines[1], f"older Q6 row should be run-1/goal v1:\n{lines}")
        check("p0Digest=sha256:p0-run-2" in lines[0] and "p0Digest=sha256:p0-run-1" in lines[1], f"p0Digest mismatch in Q6 output:\n{lines}")
        check("manifestDigest=sha256:" in lines[0] and "manifestDigest=sha256:" in lines[1], f"manifestDigest missing in Q6 output:\n{lines}")
        check(
            'tokenEstimate="222 tokens (heuristic)"' in lines[0]
            and 'tokenEstimate="111 tokens (heuristic)"' in lines[1],
            f"tokenEstimate mismatch in Q6 output:\n{lines}",
        )
        check("createdAt=" in lines[0] and "createdAt=" in lines[1], f"createdAt missing in Q6 output:\n{lines}")
        check('renderer="native-live-renderer 1.0.0"' in lines[0], f"renderer missing in Q6 output:\n{lines}")
        check("included=2 omitted=1 summarySources=1" in lines[0], f"manifest counts missing in Q6 output:\n{lines}")
        check("result manifests=2 hasMore=false" in listed.stdout, f"manifests summary missing:\n{listed.stdout}")
        check(
            "includedEvidence" not in listed.stdout
            and "goal:web/index.html" not in listed.stdout
            and "constraint:allow" not in listed.stdout,
            f"Q6 CLI must print summaries, not raw manifest contents:\n{listed.stdout}",
        )

        only1 = self.cli_run("manifests", task_id, "--run-id", run1)
        check(
            "result manifests=1 hasMore=false" in only1.stdout
            and f"runId={run1}" in only1.stdout
            and f"runId={claim2['runId']}" not in only1.stdout,
            f"Q6 runId filter mismatch:\n{only1.stdout}",
        )

        task = self.web_task(task_id)
        status, payload = http_json(
            "POST",
            f"{self.stack.api_base}/tasks/{task_id}/goals",
            headers={"X-Actor": ACTOR, "Idempotency-Key": self._next_key("goal-invalid-state")},
            body={
                "expectedTaskRev": str(task["rev"]),
                "parentGoalVersion": task["goalVersion"],
                "goal": task["goal"],
                "reason": "running probe",
            },
        )
        check(status == 409 and payload.get("code") == "INVALID_TASK_STATE", f"P3 on RUNNING should be INVALID_TASK_STATE: HTTP {status} {payload}")

        missing = self.cli_run("manifests", "task-does-not-exist", expect_ok=False)
        combined = missing.stdout + missing.stderr
        check(missing.returncode == 2 and "NOT_FOUND" in combined, f"Q6 missing task should surface NOT_FOUND:\n{combined}")

        self.p3_revisions += 1
        self.manifests_read += 2
        self.handoffs_verified += 1
        print(
            f"PASS P3 from HOLDING: task={task_id} goalVersion=1->2 run={run1}/epoch=1 -> "
            f"run={claim2['runId']}/epoch=2 manifests=2 handoff=run-1->run-2"
        )

    def verify_handoff_and_takeover(self) -> None:
        seed = self.seed_task("FINAL")
        task_id = seed["taskId"]
        approval_id = seed["approvalId"]
        run1 = seed["runId"]
        manifest1 = self._store_manifest(run1, "1", 555, "sha256:p0-takeover-run-1")

        task = self.web_task(task_id)
        check(
            task["phase"] == "AWAITING_ACCEPTANCE"
            and task["currentRunId"] == run1
            and str(task["currentRunEpoch"]) == "1"
            and task["goalVersion"] == "1",
            f"takeover seed task mismatch: {task}",
        )
        check(task.get("latestHandoff") is None, f"first run should not have a handoff: {task.get('latestHandoff')}")
        check(task.get("latestTakeover") is None, f"current same-node contract should not expose latestTakeover: {task.get('latestTakeover')}")
        original_rev = str(task["rev"])
        reason = "Fresh thread after final review; preserve workspace."
        key_offset = f"nodeclient-takeover:{task_id}:{original_rev}:{run1}:1:{len(reason)}:"

        # -- non-mutating error probes ------------------------------------
        status, payload = self._takeover_direct(task, reason="not the creator", actor="actor:U9")
        check(status == 403 and payload.get("code") == "FORBIDDEN", f"takeover by non-creator should be FORBIDDEN: HTTP {status} {payload}")

        # An unknown or offline cross-node target is rejected without side effects.
        status, payload = self._takeover_direct(task, reason="cross-node probe", extra_body={"targetNodeId": "N9"})
        check(
            status == 409 and payload.get("code") == "TARGET_NODE_UNAVAILABLE",
            f"unknown cross-node target should be TARGET_NODE_UNAVAILABLE: HTTP {status} {payload}",
        )

        status, payload = self._takeover_direct(task, reason="stale rev probe", expected_rev=str(int(original_rev) - 1))
        check(status == 409 and payload.get("code") == "REV_CONFLICT", f"stale takeover rev should be REV_CONFLICT: HTTP {status} {payload}")

        status, payload = self._takeover_direct(task, reason="wrong run probe", run_id="run-does-not-exist")
        check(status == 409 and payload.get("code") == "RUN_CONFLICT", f"wrong takeover run should be RUN_CONFLICT: HTTP {status} {payload}")

        status, payload = self._takeover_direct(task, reason="stale epoch probe", epoch="99")
        check(status == 412 and payload.get("code") == "EPOCH_STALE", f"stale takeover epoch should be EPOCH_STALE: HTTP {status} {payload}")

        coordinator_url = f"{self.stack.coordinator_url}/v1/tasks/{urllib.parse.quote(task_id, safe='')}/takeover"
        probe_body = {"expectedTaskRev": original_rev, "runId": run1, "epoch": "1", "reason": "node marker probe"}
        status, payload = http_json(
            "POST",
            coordinator_url,
            headers={"X-Node-Id": NODE_ID, "X-Actor": ACTOR, "Idempotency-Key": self._next_key("node-forbidden")},
            body=probe_body,
        )
        check(status == 403 and payload.get("code") == "NODE_FORBIDDEN", f"node-marked takeover should be NODE_FORBIDDEN: HTTP {status} {payload}")

        status, payload = http_json(
            "POST",
            coordinator_url,
            headers={"Idempotency-Key": self._next_key("takeover-unauth")},
            body=probe_body,
        )
        check(status == 401 and payload.get("code") == "UNAUTHENTICATED", f"takeover without actor should be UNAUTHENTICATED: HTTP {status} {payload}")

        unchanged = self.web_task(task_id)
        check(
            unchanged["phase"] == "AWAITING_ACCEPTANCE"
            and str(unchanged["rev"]) == original_rev
            and unchanged["currentRunId"] == run1
            and unchanged.get("latestHandoff") is None,
            f"failed takeover probes mutated the task: {unchanged}",
        )
        pending = [item for item in unchanged.get("approvals", []) if item.get("approvalId") == approval_id]
        check(len(pending) == 1 and pending[0]["state"] == "PENDING" and pending[0]["executable"] is True, f"failed takeover probes mutated the pending approval: {pending}")

        # CLI local confirmation / reason validation (no request/mutation).
        no_confirm = self.cli_run("takeover", task_id, "--reason", reason, expect_ok=False)
        combined = no_confirm.stdout + no_confirm.stderr
        check(no_confirm.returncode == 2 and "explicit --confirm" in combined, f"takeover without --confirm should be locally rejected:\n{combined}")

        too_long = self.cli_run("takeover", task_id, "--reason", "x" * 1001, "--confirm", expect_ok=False)
        combined = too_long.stdout + too_long.stderr
        check(too_long.returncode == 2 and "Takeover reason is too long" in combined and "max 1000" in combined, f"oversize takeover reason should be locally rejected:\n{combined}")

        still = self.web_task(task_id)
        check(still["phase"] == "AWAITING_ACCEPTANCE" and str(still["rev"]) == original_rev and still.get("latestHandoff") is None, f"local takeover validation mutated the task: {still}")

        # -- valid same-node takeover via CLI -----------------------------
        taken = self.cli_run("takeover", task_id, "--reason", f"  {reason}  ", "--confirm")
        out = taken.stdout
        match = re.search(
            r"result taskId=(\S+) phase=(\S+) taskRev=(\S+) goalVersion=(\S+) fromRunId=(\S+) targetNodeId=(\S+) commandId=(\S+) idempotencyKey=(\S+)",
            out,
        )
        check(match is not None, f"could not parse takeover result:\n{out}")
        t_id, phase, new_rev, new_goal, from_run, target_node, command_id, key = match.groups()
        check(
            t_id == task_id and phase == "QUEUED" and new_goal == "1"
            and from_run == run1 and target_node == NODE_ID
            and int(new_rev) == int(original_rev) + 1,
            f"unexpected takeover result: {match.groups()}",
        )
        check(
            "outcome tone=pending title=\"Takeover queued — awaiting new run\" complete=false" in out
            and "outcomeMessage Takeover queued: task QUEUED rev " + new_rev in out
            and "goal v1 unchanged" in out
            and "not complete" in out.lower()
            and "handoff card appears after the node claims the new run" in out,
            f"takeover outcome must be queued/not-complete:\n{out}",
        )
        check(key.startswith(key_offset) and re.fullmatch(r"[0-9a-f]{16}", key[len(key_offset):]) is not None, f"takeover idempotency key shape mismatch: {key}")
        check(
            f"takeover commandId={command_id} fromRunId={run1} targetNodeId={NODE_ID} phase=QUEUED taskRev={new_rev} goalVersion=1" in out,
            f"takeover diagnostic line mismatch:\n{out}",
        )
        self.takeovers_queued += 1

        queued = self.web_task(task_id)
        check(
            queued["phase"] == "QUEUED"
            and str(queued["rev"]) == new_rev
            and queued["goalVersion"] == "1"
            and queued["currentRunId"] is None
            and queued["currentRunEpoch"] is None
            and queued.get("latestHandoff") is None
            and queued.get("latestTakeover") is None,
            f"authoritative task after takeover mismatch: {queued}",
        )
        superseded = [item for item in queued.get("approvals", []) if item.get("approvalId") == approval_id]
        check(
            len(superseded) == 1
            and superseded[0]["state"] == "SUPERSEDED"
            and superseded[0]["executable"] is False
            and str(superseded[0]["approvalRev"]) == "2"
            and superseded[0].get("choice") is None,
            f"takeover should supersede the pending approval: {superseded}",
        )
        check(
            queued.get("latestControlCommand") is None
            or queued["latestControlCommand"].get("status") not in {"PENDING", "DELIVERED", "ACCEPTED"},
            f"takeover should not leave an in-flight control: {queued.get('latestControlCommand')}",
        )
        row = self._list_row(task_id)
        check("phase=QUEUED" in row and "pending=0" in row and "actionable=false" in row, f"list row after takeover mismatch: {row}")

        show_queued = self._show(task_id)
        check(
            "handoff state=missing" in show_queued
            and "takeoverAvailability safePhase=false activeTurnPhase=false canTakeover=false" in show_queued
            and "latestTakeover state=missing" in show_queued,
            f"CLI show after takeover should show QUEUED gating + missing handoff:\n{show_queued}",
        )
        handoff_missing = self.cli_run("handoff", task_id).stdout
        check("handoff state=missing" in handoff_missing and "Advisory prior-run context only" in handoff_missing, f"CLI handoff while QUEUED should be missing + advisory:\n{handoff_missing}")

        # Idempotent replay with the same key+body still returns the cached
        # 202 even though the task is now QUEUED; changed payload -> KEY_REUSED.
        status, replay = self._takeover_direct(task, reason=reason, key=key, expected_rev=original_rev, run_id=run1, epoch="1")
        check(
            status == 202 and replay.get("commandId") == command_id
            and replay.get("phase") == "QUEUED" and str(replay.get("taskRev")) == new_rev
            and replay.get("fromRunId") == run1 and replay.get("targetNodeId") == NODE_ID,
            f"takeover replay should return cached 202: HTTP {status} {replay}",
        )
        status, payload = self._takeover_direct(task, reason=reason + " changed", key=key, expected_rev=original_rev, run_id=run1, epoch="1")
        check(status == 409 and payload.get("code") == "KEY_REUSED", f"same takeover key + changed reason should be KEY_REUSED: HTTP {status} {payload}")

        status, payload = self._takeover_direct(queued, reason="repeat while queued", expected_rev=new_rev, run_id=run1, epoch="1")
        check(status == 409 and payload.get("code") == "INVALID_TASK_STATE", f"repeat takeover while QUEUED should be INVALID_TASK_STATE: HTTP {status} {payload}")

        repeat_cli = self.cli_run("takeover", task_id, "--reason", "repeat while queued", "--confirm", expect_ok=False)
        combined = repeat_cli.stdout + repeat_cli.stderr
        check(
            repeat_cli.returncode == 2
            and "QUEUED" in combined
            and "takeover requires HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE" in combined,
            f"CLI takeover while QUEUED should be locally rejected:\n{combined}",
        )
        queued_after = self.web_task(task_id)
        check(
            queued_after["phase"] == "QUEUED" and str(queued_after["rev"]) == new_rev
            and queued_after["currentRunId"] is None and queued_after.get("latestHandoff") is None,
            f"failed takeover errors mutated the QUEUED task: {queued_after}",
        )

        # -- node claims the takeover START_RUN -> new run + handoff ------
        claim2 = self._claim_start_run(task_id, command_id)
        check(claim2["runId"] != run1 and str(claim2["epoch"]) == "2", f"takeover new run/epoch mismatch: {claim2}")
        running = self.web_task(task_id)
        check(
            running["phase"] == "RUNNING" and running["goalVersion"] == "1"
            and running["currentRunId"] == claim2["runId"]
            and str(running["currentRunEpoch"]) == "2",
            f"authoritative task after takeover claim mismatch: {running}",
        )
        handoff = running.get("latestHandoff")
        self._check_handoff_digest(handoff, "takeover handoff")
        check(
            handoff["fromRunId"] == run1 and handoff["toRunId"] == claim2["runId"]
            and handoff["fromEpoch"] == "1" and handoff["toEpoch"] == "2"
            and handoff["fromGoalVersion"] == "1" and handoff["toGoalVersion"] == "1"
            and handoff["toRunId"] == running["currentRunId"],
            f"takeover handoff run/epoch/goal transition mismatch: {handoff}",
        )
        check(
            handoff["priorWorkspaceRev"] == "W1"
            and handoff["priorBundleEligible"] is True
            and handoff["priorBundleRef"] == "B1"
            and handoff["priorArtifactRef"] == "artifact:W1"
            and isinstance(handoff["priorBundleId"], str) and bool(handoff["priorBundleId"])
            and str(handoff["priorBundleDigest"]).startswith("sha256:"),
            f"takeover handoff prior bundle summary mismatch: {handoff}",
        )
        check(handoff["priorApprovalCount"] == 1 and len(handoff["priorApprovals"]) == 1, f"takeover handoff prior approval count mismatch: {handoff}")
        prior_approval = handoff["priorApprovals"][0]
        check(
            prior_approval["approvalId"] == approval_id
            and prior_approval["kind"] == "FINAL"
            and prior_approval["state"] == "SUPERSEDED"
            and prior_approval["choice"] is None
            and str(prior_approval["approvalRev"]) == "2"
            and prior_approval["decisionRef"] == handoff["priorBundleId"],
            f"takeover handoff prior approval entry mismatch: {prior_approval}",
        )
        check(
            handoff["priorManifestCount"] == 1
            and handoff["priorManifests"]["count"] == 1
            and handoff["priorManifests"]["digests"] == [manifest1["manifestDigest"]]
            and handoff["priorManifestDigests"] == [manifest1["manifestDigest"]]
            and handoff["priorManifests"]["truncated"] is False,
            f"takeover handoff prior manifest summary mismatch: {handoff}",
        )
        check(
            handoff["assertions"]["total"] == 1
            and handoff["assertions"]["PASS"] == 1
            and handoff["assertions"]["FAIL"] == 0
            and handoff["assertions"]["UNKNOWN"] == 0
            and handoff["assertions"]["missing"] == 0
            and handoff["assertions"]["missingAssertionIds"] == []
            and handoff["assertionSummary"] == handoff["assertions"],
            f"takeover handoff assertion summary mismatch: {handoff}",
        )
        check(
            isinstance(handoff.get("instructionRefs"), dict)
            and bool(handoff["instructionRefs"].get("prior"))
            and handoff["instructionRefs"].get("prior") == handoff["instructionRefs"].get("new"),
            f"takeover handoff instruction refs mismatch: {handoff.get('instructionRefs')}",
        )
        check(handoff.get("unresolvedEffects") == [], f"takeover handoff should have no unresolved effects: {handoff.get('unresolvedEffects')}")

        handoff_cli = self.cli_run("handoff", task_id).stdout
        check(
            "handoff state=available" in handoff_cli
            and f"fromRunId={run1} fromEpoch=1 fromGoalVersion=1 toRunId={claim2['runId']} toEpoch=2 toGoalVersion=1" in handoff_cli,
            f"CLI takeover handoff transition mismatch:\n{handoff_cli}",
        )
        check(
            "priorWorkspaceRev=W1 priorBundleEligible=true priorApprovalCount=1 priorManifestCount=1 unresolvedEffects=0 truncated=false" in handoff_cli
            and "handoffAssertions total 1 · PASS 1 · FAIL 0 · UNKNOWN 0 · missing 0" in handoff_cli
            and f"handoffApproval approvalId={approval_id} kind=FINAL state=SUPERSEDED choice=— decisionRef=" in handoff_cli
            and "approvalRev=2" in handoff_cli
            and f"handoffManifestDigest {manifest1['manifestDigest']}" in handoff_cli
            and "handoffInstructionRefs prior=\"" in handoff_cli
            and "handoffNote Advisory prior-run context only" in handoff_cli
            and "handoffBundle priorBundleId=" in handoff_cli
            and "priorBundleRef=B1 priorArtifactRef=artifact:W1" in handoff_cli,
            f"CLI takeover handoff summary mismatch:\n{handoff_cli}",
        )
        check(
            "includedEvidence" not in handoff_cli
            and "assertionResults" not in handoff_cli
            and "boundFacts" not in handoff_cli
            and "SECRET" not in handoff_cli,
            f"CLI handoff must not print raw evidence/boundFacts:\n{handoff_cli}",
        )
        show_run2 = self._show(task_id)
        check(
            "handoff state=available" in show_run2
            and "handoffNote Advisory prior-run context only" in show_run2
            and "takeoverAvailability safePhase=false activeTurnPhase=true canTakeover=false" in show_run2
            and "latestTakeover state=missing" in show_run2,
            f"CLI show after takeover claim should include handoff + active takeover gating:\n{show_run2}",
        )

        # Active turn (the new run) must be stopped before another takeover.
        status, payload = self._takeover_direct(running, reason="active turn probe")
        check(
            status == 409 and payload.get("code") == "INVALID_TASK_STATE"
            and "cancel/stop before takeover" in str(payload.get("message", "")),
            f"takeover during active new run should be INVALID_TASK_STATE: HTTP {status} {payload}",
        )
        active_cli = self.cli_run("takeover", task_id, "--reason", "active turn probe", "--confirm", expect_ok=False)
        combined = active_cli.stdout + active_cli.stderr
        check(
            active_cli.returncode == 2 and "cancel/stop before takeover" in combined,
            f"CLI takeover during active new run should be locally rejected:\n{combined}",
        )
        stable = self.web_task(task_id)
        check(
            stable["phase"] == "RUNNING" and stable["currentRunId"] == claim2["runId"]
            and str(stable["rev"]) == str(running["rev"])
            and stable.get("latestHandoff", {}).get("handoffDigest") == handoff["handoffDigest"],
            f"active-turn takeover errors mutated the new run/handoff: {stable}",
        )

        self.handoffs_verified += 1
        print(
            f"PASS handoff+takeover: task={task_id} handoff run={run1}->{claim2['runId']} "
            f"priorApprovals=1 priorManifests=1 assertions=1 workspaceRev=W1 "
            f"queue=QUEUED->RUNNING errors=rev/run/epoch/FORBIDDEN/UNAUTHENTICATED/NODE_FORBIDDEN/"
            f"TARGET_NODE_UNAVAILABLE/KEY_REUSED/QUEUED/active replay=ok"
        )

    def verify_cross_node_takeover(self) -> None:
        # Two online nodes in the same project: N3 (source) and N4 (target).
        self._heartbeat(node_id=TARGET_NODE)
        nodes_out = self.cli_run("nodes").stdout
        node_lines = {
            line.split(" nodeId=")[1].split(" ")[0]: line
            for line in nodes_out.splitlines()
            if line.startswith("node ")
        }
        check(
            "N3" in node_lines and TARGET_NODE in node_lines,
            f"expected both N3 and {TARGET_NODE} in project nodes:\n{nodes_out}",
        )
        check(
            "online=true" in node_lines["N3"] and "online=true" in node_lines[TARGET_NODE],
            f"both nodes should report online=true:\n{nodes_out}",
        )
        check("result nodes=2" in nodes_out, f"expected 2 project nodes:\n{nodes_out}")

        seed = self.seed_task("FINAL")
        task_id = seed["taskId"]
        approval_id = seed["approvalId"]
        run1 = seed["runId"]
        manifest1 = self._store_manifest(run1, "1", 666, "sha256:p0-cross-run-1")
        task = self.web_task(task_id)
        check(
            task["phase"] == "AWAITING_ACCEPTANCE"
            and task["currentRunNodeId"] == NODE_ID
            and task["currentRunId"] == run1
            and task["goalVersion"] == "1",
            f"cross-node seed task mismatch: {task}",
        )
        original_rev = str(task["rev"])
        reason = "Move run to N4 for a clean thread."
        result_pattern = (
            r"result taskId=(\S+) phase=(\S+) taskRev=(\S+) goalVersion=(\S+) "
            r"fromRunId=(\S+) targetNodeId=(\S+) commandId=(\S+) idempotencyKey=(\S+) "
            r"takeoverId=(\S+) state=(\S+) mode=(\S+)"
        )

        # Unknown target: TARGET_NODE_UNAVAILABLE, no mutation, no archive.
        unknown = self.cli_run(
            "takeover", task_id, "--target-node", "N9",
            "--reason", "unknown target probe", "--confirm", expect_ok=False,
        )
        combined = unknown.stdout + unknown.stderr
        check(
            unknown.returncode == 2
            and "TARGET_NODE_UNAVAILABLE" in combined
            and "Choose an online target node" in combined,
            f"unknown cross-node target should surface TARGET_NODE_UNAVAILABLE:\n{combined}",
        )
        unchanged = self.web_task(task_id)
        pending = [item for item in unchanged.get("approvals", []) if item.get("approvalId") == approval_id]
        check(
            unchanged["phase"] == "AWAITING_ACCEPTANCE"
            and str(unchanged["rev"]) == original_rev
            and unchanged["currentRunId"] == run1
            and unchanged.get("latestTakeover") is None
            and unchanged.get("latestHandoff") is None
            and len(pending) == 1 and pending[0]["state"] == "PENDING",
            f"unknown-target probe mutated the task: {unchanged}",
        )

        # Valid cross-node request: 202 EXPORT_PENDING (not complete).
        taken = self.cli_run(
            "takeover", task_id, "--target-node", TARGET_NODE,
            "--reason", f"  {reason}  ", "--confirm",
        )
        out = taken.stdout
        match = re.search(result_pattern, out)
        check(match is not None, f"could not parse cross-node takeover result:\n{out}")
        (
            t_id, phase, new_rev, new_goal, from_run, target_node,
            export_cmd, key, takeover_id, response_state, mode,
        ) = match.groups()
        check(
            t_id == task_id and phase == "QUEUED" and new_goal == "1"
            and from_run == run1 and target_node == TARGET_NODE
            and int(new_rev) == int(original_rev) + 1
            and mode == "cross-node" and response_state == "EXPORT_PENDING"
            and takeover_id.startswith("takeover-"),
            f"unexpected cross-node takeover result: {match.groups()}",
        )
        key_prefix = f"nodeclient-takeover:{task_id}:{original_rev}:{run1}:1:{TARGET_NODE}:{len(reason)}:"
        check(
            key.startswith(key_prefix)
            and re.fullmatch(r"[0-9a-f]{16}", key[len(key_prefix):]) is not None,
            f"cross-node idempotency key shape mismatch: {key}",
        )
        check(
            "outcome tone=pending title=\"Takeover queued — awaiting workspace relay and target claim\" complete=false" in out
            and f"outcomeMessage Takeover queued: task QUEUED rev {new_rev}; cross-node EXPORT_PENDING from node N3 to target node {TARGET_NODE} (takeover {takeover_id}, export command {export_cmd}). Not complete yet; awaiting workspace export/relay and target node claim." in out,
            f"cross-node takeover outcome mismatch:\n{out}",
        )
        self.takeovers_queued += 1
        self.cross_takeovers_queued += 1

        queued = self.web_task(task_id)
        check(
            queued["phase"] == "QUEUED"
            and str(queued["rev"]) == new_rev
            and queued["goalVersion"] == "1"
            and queued["currentRunId"] is None
            and queued["currentRunEpoch"] is None
            and queued["currentRunNodeId"] is None
            and queued.get("latestHandoff") is None,
            f"authoritative task after cross-node takeover mismatch: {queued}",
        )
        latest = queued.get("latestTakeover")
        check(
            isinstance(latest, dict)
            and latest.get("takeoverId") == takeover_id
            and latest.get("state") == "EXPORT_PENDING"
            and latest.get("taskId") == task_id
            and latest.get("fromRunId") == run1
            and latest.get("fromEpoch") == "1"
            and latest.get("fromGoalVersion") == "1"
            and latest.get("sourceNodeId") == NODE_ID
            and latest.get("targetNodeId") == TARGET_NODE
            and latest.get("exportCommandId") == export_cmd
            and latest.get("startCommandId") is None
            and latest.get("toRunId") is None
            and latest.get("bundleDigest") is None
            and latest.get("bundleSize") is None
            and latest.get("error") is None
            and latest.get("reason") == reason,
            f"EXPORT_PENDING latestTakeover projection mismatch: {latest}",
        )
        check(
            "archiveBase64" not in json.dumps(queued)
            and "bundleContent" not in json.dumps(queued),
            f"Q1 task projection must not expose archive bytes: {queued}",
        )
        superseded = [item for item in queued.get("approvals", []) if item.get("approvalId") == approval_id]
        check(
            len(superseded) == 1 and superseded[0]["state"] == "SUPERSEDED"
            and superseded[0]["executable"] is False
            and str(superseded[0]["approvalRev"]) == "2",
            f"cross-node takeover should supersede pending approval: {superseded}",
        )
        row = self._list_row(task_id)
        check("phase=QUEUED" in row and "pending=0" in row, f"list row after cross-node takeover mismatch: {row}")

        show_queued = self._show(task_id)
        check(
            f"latestTakeover state=available takeoverId={takeover_id} state=EXPORT_PENDING stateKnown=true" in show_queued
            and f"sourceNodeId=N3 targetNodeId={TARGET_NODE} exportCommandId={export_cmd} startCommandId=—" in show_queued
            and f"latestTakeoverMessage Takeover {takeover_id}: EXPORT_PENDING — exporting workspace from source node N3 to target node {TARGET_NODE} (export command {export_cmd}). Task is QUEUED; this is not complete yet. Awaiting workspace export/relay and the target node's new START_RUN." in show_queued
            and "takeoverAvailability safePhase=false activeTurnPhase=false canTakeover=false" in show_queued
            and "sourceNode=N3 latestState=EXPORT_PENDING inProgress=true" in show_queued
            and "handoff state=missing" in show_queued,
            f"CLI show after cross-node 202 mismatch:\n{show_queued}",
        )
        missing_handoff = self.cli_run("handoff", task_id).stdout
        check("handoff state=missing" in missing_handoff, f"handoff should be missing while QUEUED:\n{missing_handoff}")

        # Source node N3 claims EXPORT_WORKSPACE, uploads the bundle.
        export_claim = self._claim_command(export_cmd, kind="EXPORT_WORKSPACE", node_id=NODE_ID)
        check(
            export_claim.get("taskId") == task_id
            and export_claim.get("runId") == run1
            and str(export_claim.get("epoch")) == "1",
            f"EXPORT_WORKSPACE claim mismatch: {export_claim}",
        )
        archive = b"live-cross-node-workspace-bundle-v1: deterministic tar.gz payload"
        digest = "sha256:" + hashlib.sha256(archive).hexdigest()
        upload = self._upload_takeover_bundle(takeover_id, archive, node_id=NODE_ID)
        start2 = upload.get("startCommandId")
        check(
            upload.get("state") == "READY"
            and upload.get("targetNodeId") == TARGET_NODE
            and isinstance(start2, str) and bool(start2)
            and upload.get("bundleDigest") == digest
            and upload.get("bundleSize") == len(archive),
            f"workspace bundle upload mismatch: {upload}",
        )
        self._receipt(export_claim, "APPLIED")

        ready = self.web_task(task_id)
        latest = ready.get("latestTakeover")
        check(
            ready["phase"] == "QUEUED" and ready.get("latestHandoff") is None
            and isinstance(latest, dict)
            and latest.get("state") == "READY"
            and latest.get("takeoverId") == takeover_id
            and latest.get("exportCommandId") == export_cmd
            and latest.get("startCommandId") == start2
            and latest.get("toRunId") is None
            and latest.get("bundleDigest") == digest
            and latest.get("bundleSize") == len(archive)
            and latest.get("error") is None,
            f"READY latestTakeover projection mismatch: {latest}",
        )
        check("archiveBase64" not in json.dumps(ready), f"READY Q1 projection must not expose archive bytes: {ready}")
        show_ready = self._show(task_id)
        check(
            f"latestTakeover state=available takeoverId={takeover_id} state=READY stateKnown=true" in show_ready
            and f"startCommandId={start2}" in show_ready
            and f"bundleDigest={digest} bundleSize={len(archive)} bytes" in show_ready
            and f"latestTakeoverMessage Takeover {takeover_id}: READY — workspace bundle is ready (digest {digest}, size {len(archive)} bytes) and awaiting target node {TARGET_NODE} to claim new START_RUN {start2}. Task is QUEUED; this is not complete yet." in show_ready
            and "latestState=READY inProgress=true" in show_ready
            and "handoff state=missing" in show_ready,
            f"CLI show after bundle READY mismatch:\n{show_ready}",
        )
        check(
            "archiveBase64" not in show_ready and "live-cross-node-workspace-bundle" not in show_ready,
            f"CLI must not print archive bytes:\n{show_ready}",
        )

        # Only the target node may download; target downloads before receipt.
        status, forbidden = self._download_takeover_bundle(takeover_id, node_id=NODE_ID)
        check(status == 403 and forbidden.get("code") == "NODE_FORBIDDEN", f"source node must not download bundle: HTTP {status} {forbidden}")
        status, download = self._download_takeover_bundle(takeover_id, node_id=TARGET_NODE)
        check(
            status == 200
            and download.get("format") == "tar.gz"
            and download.get("digest") == digest
            and download.get("size") == len(archive)
            and base64.b64decode(download.get("archiveBase64", "")) == archive,
            f"target workspace bundle download mismatch: HTTP {status} {download}",
        )

        # Target N4 claims the new START_RUN -> run-2/epoch-2 + CLAIMED + handoff.
        start_claim = self._claim_command(start2, kind="START_RUN", node_id=TARGET_NODE)
        run2 = start_claim.get("runId")
        check(
            isinstance(run2, str) and run2 != run1
            and str(start_claim.get("epoch")) == "2"
            and start_claim.get("taskId") == task_id,
            f"target START_RUN claim mismatch: {start_claim}",
        )
        preparing = self.web_task(task_id)
        latest = preparing.get("latestTakeover")
        handoff = preparing.get("latestHandoff")
        check(
            preparing["phase"] == "PREPARING"
            and preparing["currentRunId"] == run2
            and str(preparing["currentRunEpoch"]) == "2"
            and preparing["currentRunNodeId"] == TARGET_NODE
            and preparing["goalVersion"] == "1"
            and isinstance(latest, dict)
            and latest.get("state") == "CLAIMED"
            and latest.get("toRunId") == run2
            and latest.get("startCommandId") == start2
            and latest.get("bundleDigest") == digest
            and latest.get("bundleSize") == len(archive),
            f"CLAIMED latestTakeover projection mismatch: {latest}",
        )
        self._check_handoff_digest(handoff, "cross-node handoff")
        check(
            handoff["fromRunId"] == run1 and handoff["toRunId"] == run2
            and handoff["fromEpoch"] == "1" and handoff["toEpoch"] == "2"
            and handoff["fromGoalVersion"] == "1" and handoff["toGoalVersion"] == "1"
            and handoff["toRunId"] == preparing["currentRunId"],
            f"cross-node handoff run/epoch/goal transition mismatch: {handoff}",
        )
        check(
            handoff["priorWorkspaceRev"] == "W1"
            and handoff["priorBundleEligible"] is True
            and handoff["priorBundleRef"] == "B1"
            and handoff["priorArtifactRef"] == "artifact:W1"
            and handoff["priorApprovalCount"] == 1
            and len(handoff["priorApprovals"]) == 1
            and handoff["priorApprovals"][0]["approvalId"] == approval_id
            and handoff["priorApprovals"][0]["kind"] == "FINAL"
            and handoff["priorApprovals"][0]["state"] == "SUPERSEDED"
            and handoff["priorApprovals"][0]["choice"] is None
            and str(handoff["priorApprovals"][0]["approvalRev"]) == "2"
            and handoff["priorManifestCount"] == 1
            and handoff["priorManifests"]["digests"] == [manifest1["manifestDigest"]]
            and handoff["assertions"]["total"] == 1
            and handoff["assertions"]["PASS"] == 1,
            f"cross-node handoff prior-run summary mismatch: {handoff}",
        )
        show_preparing = self._show(task_id)
        check(
            f"latestTakeover state=available takeoverId={takeover_id} state=CLAIMED stateKnown=true" in show_preparing
            and f"toRunId={run2}" in show_preparing
            and f"latestTakeoverMessage Takeover {takeover_id}: CLAIMED — target node {TARGET_NODE} claimed new run {run2} from source node N3 (start command {start2}). Task is PREPARING; see the run handoff card for prior-run context. Target claim is not task completion or approval." in show_preparing
            and "handoff state=available" in show_preparing
            and "takeoverAvailability safePhase=false activeTurnPhase=true canTakeover=false" in show_preparing
            and "latestState=CLAIMED inProgress=false" in show_preparing,
            f"CLI show after target claim mismatch:\n{show_preparing}",
        )

        # Target START_RUN receipt APPLIED -> RUNNING; bundle BLOB cleared.
        self._receipt(start_claim, "APPLIED")
        running = self.web_task(task_id)
        latest = running.get("latestTakeover")
        handoff = running.get("latestHandoff")
        check(
            running["phase"] == "RUNNING"
            and running["currentRunId"] == run2
            and str(running["currentRunEpoch"]) == "2"
            and running["currentRunNodeId"] == TARGET_NODE
            and running["goalVersion"] == "1"
            and isinstance(latest, dict)
            and latest.get("state") == "CLAIMED"
            and latest.get("toRunId") == run2
            and latest.get("bundleDigest") == digest
            and latest.get("bundleSize") == len(archive)
            and latest.get("error") is None,
            f"authoritative task after target receipt mismatch: {running}",
        )
        self._check_handoff_digest(handoff, "cross-node handoff after receipt")
        check(
            handoff["fromRunId"] == run1 and handoff["toRunId"] == run2
            and handoff["priorApprovalCount"] == 1
            and handoff["priorManifestCount"] == 1,
            f"cross-node handoff after receipt mismatch: {handoff}",
        )
        check("archiveBase64" not in json.dumps(running), f"RUNNING Q1 projection must not expose archive bytes: {running}")
        status, cleared = self._download_takeover_bundle(takeover_id, node_id=TARGET_NODE)
        check(
            status == 409 and cleared.get("code") == "TAKEOVER_BUNDLE_UNAVAILABLE",
            f"bundle archive should be cleared after terminal START_RUN receipt: HTTP {status} {cleared}",
        )

        show_running = self._show(task_id)
        check(
            f"latestTakeover state=available takeoverId={takeover_id} state=CLAIMED stateKnown=true" in show_running
            and f"latestTakeoverMessage Takeover {takeover_id}: CLAIMED — target node {TARGET_NODE} claimed new run {run2} from source node N3 (start command {start2}). Task is RUNNING; see the run handoff card for prior-run context. Target claim is not task completion or approval." in show_running
            and "handoff state=available" in show_running
            and "takeoverAvailability safePhase=false activeTurnPhase=true canTakeover=false" in show_running
            and "latestState=CLAIMED inProgress=false" in show_running,
            f"CLI show after cross-node target receipt mismatch:\n{show_running}",
        )
        handoff_cli = self.cli_run("handoff", task_id).stdout
        check(
            "handoff state=available" in handoff_cli
            and f"fromRunId={run1} fromEpoch=1 fromGoalVersion=1 toRunId={run2} toEpoch=2 toGoalVersion=1" in handoff_cli
            and "priorWorkspaceRev=W1 priorBundleEligible=true priorApprovalCount=1 priorManifestCount=1 unresolvedEffects=0 truncated=false" in handoff_cli
            and "handoffAssertions total 1 · PASS 1 · FAIL 0 · UNKNOWN 0 · missing 0" in handoff_cli
            and f"handoffApproval approvalId={approval_id} kind=FINAL state=SUPERSEDED choice=— decisionRef=" in handoff_cli
            and "approvalRev=2" in handoff_cli
            and f"handoffManifestDigest {manifest1['manifestDigest']}" in handoff_cli
            and "handoffNote Advisory prior-run context only" in handoff_cli
            and "includedEvidence" not in handoff_cli
            and "archiveBase64" not in handoff_cli,
            f"cross-node CLI handoff mismatch:\n{handoff_cli}",
        )
        self.handoffs_verified += 1

        # Failure path: export receipt REJECTED -> FAILED + BLOCKED fail-closed.
        seed2 = self.seed_task("CORRECTION")
        fail_task_id = seed2["taskId"]
        fail_approval_id = seed2["approvalId"]
        fail_run1 = seed2["runId"]
        fail_taken = self.cli_run(
            "takeover", fail_task_id, "--target-node", TARGET_NODE,
            "--reason", "cross-node failure probe", "--confirm",
        )
        fail_match = re.search(result_pattern, fail_taken.stdout)
        check(fail_match is not None, f"could not parse cross-node failure takeover:\n{fail_taken.stdout}")
        (
            ft_id, fphase, fnew_rev, fgoal, ffrom_run, ftarget,
            fexport_cmd, fkey, ftakeover_id, fstate, fmode,
        ) = fail_match.groups()
        check(
            ft_id == fail_task_id and fphase == "QUEUED" and ftarget == TARGET_NODE
            and ffrom_run == fail_run1 and fmode == "cross-node" and fstate == "EXPORT_PENDING",
            f"unexpected failure-scenario takeover result: {fail_match.groups()}",
        )
        self.takeovers_queued += 1
        self.cross_takeovers_queued += 1
        fail_export_claim = self._claim_command(fexport_cmd, kind="EXPORT_WORKSPACE", node_id=NODE_ID)
        self._receipt(fail_export_claim, "REJECTED", reason="export failed: workspace unreadable")

        failed = self.web_task(fail_task_id)
        latest = failed.get("latestTakeover")
        check(
            failed["phase"] == "BLOCKED"
            and failed["currentRunId"] is None
            and failed["currentRunNodeId"] is None
            and failed.get("latestHandoff") is None
            and isinstance(latest, dict)
            and latest.get("state") == "FAILED"
            and latest.get("takeoverId") == ftakeover_id
            and latest.get("targetNodeId") == TARGET_NODE
            and latest.get("toRunId") is None
            and latest.get("bundleDigest") is None
            and "export failed: workspace unreadable" in str(latest.get("error", "")),
            f"FAILED+BLOCKED latestTakeover projection mismatch: {latest}",
        )
        failed_rev = str(failed["rev"])
        check("archiveBase64" not in json.dumps(failed), f"FAILED Q1 projection must not expose archive bytes: {failed}")
        fail_approval = [item for item in failed.get("approvals", []) if item.get("approvalId") == fail_approval_id]
        check(len(fail_approval) == 1 and fail_approval[0]["state"] == "SUPERSEDED", f"failed takeover should supersede approval: {fail_approval}")
        show_failed = self._show(fail_task_id)
        check(
            f"latestTakeover state=available takeoverId={ftakeover_id} state=FAILED stateKnown=true" in show_failed
            and f"latestTakeoverMessage Takeover {ftakeover_id}: FAILED — " in show_failed
            and "Task is BLOCKED (BLOCKED, fail-closed); no new run was started and the workspace bundle relay did not complete." in show_failed
            and "takeoverAvailability safePhase=false activeTurnPhase=false canTakeover=false" in show_failed
            and 'state="Latest takeover FAILED — task is BLOCKED (BLOCKED, fail-closed); action is unavailable. See failure details below."' in show_failed
            and "latestState=FAILED inProgress=false" in show_failed
            and "handoff state=missing" in show_failed,
            f"CLI show after FAILED+BLOCKED mismatch:\n{show_failed}",
        )
        blocked_cli = self.cli_run(
            "takeover", fail_task_id, "--target-node", TARGET_NODE,
            "--reason", "retry blocked probe", "--confirm", expect_ok=False,
        )
        combined = blocked_cli.stdout + blocked_cli.stderr
        check(
            blocked_cli.returncode == 2
            and "BLOCKED" in combined
            and "takeover requires HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE" in combined,
            f"CLI takeover on BLOCKED should be locally rejected:\n{combined}",
        )
        still_failed = self.web_task(fail_task_id)
        check(
            still_failed["phase"] == "BLOCKED"
            and str(still_failed["rev"]) == failed_rev
            and still_failed.get("latestTakeover", {}).get("state") == "FAILED",
            f"failed takeover retry mutated the task: {still_failed}",
        )
        self.takeovers_failed += 1

        print(
            f"PASS cross-node takeover: task={task_id} N3->N4 takeover={takeover_id} "
            f"EXPORT_PENDING->READY->CLAIMED run={run1}->{run2} "
            f"bundleDigest={digest[:23]}... bundleSize={len(archive)} handoff=ok; "
            f"failure={fail_task_id} FAILED+BLOCKED"
        )

    def verify_p4_stop_retry_to_cancelled(self) -> None:
        task_id, _, claim = self._create_running_task()
        run_id = claim["runId"]
        epoch = str(claim["epoch"])

        stopped = self.cli_run("control", task_id, "REQUEST_STOP")
        out = stopped.stdout
        match = re.search(r"result taskId=(\S+) kind=(\S+) phase=(\S+) taskRev=(\S+) commandId=(\S+) retry=(\S+)", out)
        check(match is not None, f"could not parse control output:\n{out}")
        kind, phase1, rev1, cmd1 = match.group(2), match.group(3), match.group(4), match.group(5)
        check(kind == "REQUEST_STOP" and phase1 == "STOPPING" and match.group(6) == "false", f"unexpected control result: {match.groups()}")
        check(
            "Stop requested — awaiting node confirmation" in out
            and "NOT cancelled" in out and "HTTP 202 only queued" in out,
            f"stop outcome must not claim cancellation:\n{out}",
        )
        check("Task is CANCELLED" not in out and "Cancelled successfully" not in out, f"stop outcome claimed cancellation:\n{out}")

        task = self.web_task(task_id)
        check(task["phase"] == "STOPPING", f"task must be STOPPING, got {task['phase']}")
        control = task["latestControlCommand"]
        check(
            control["commandId"] == cmd1 and control["kind"] == "REQUEST_STOP" and control["status"] == "PENDING",
            f"latest control mismatch after stop: {control}",
        )
        check(str(task["rev"]) == rev1 and task["currentRunId"] == run_id, f"task rev/run mismatch after stop: {task}")

        detail_show = self._show(task_id)
        check(f"control commandId={cmd1} kind=REQUEST_STOP status=PENDING" in detail_show, f"show missing pending control:\n{detail_show}")
        check("retryAllowed=false" in detail_show and f"busy={cmd1}" in detail_show, f"show should block retry while pending:\n{detail_show}")
        check("phase=CANCELLED" not in detail_show, f"STOPPING detail must not show CANCELLED:\n{detail_show}")

        status, payload = self._post_control_direct(task, "REQUEST_STOP", "live in-flight retry probe")
        check(status == 409 and payload.get("code") == "CONTROL_IN_PROGRESS", f"server should reject retry while PENDING: HTTP {status} {payload}")

        self._claim_control(task_id, run_id, epoch, cmd1, "UNSUPPORTED", reason="native live: stop unsupported")
        task = self.web_task(task_id)
        control = task["latestControlCommand"]
        check(task["phase"] == "STOPPING", f"degraded stop must remain STOPPING, got {task['phase']}")
        check(
            control["commandId"] == cmd1 and control["status"] == "UNSUPPORTED"
            and control["nativeReceipt"]["status"] == "UNSUPPORTED",
            f"degraded control mismatch: {control}",
        )
        check(str(task["rev"]) == rev1, f"degraded receipt should not bump task rev: {task['rev']} != {rev1}")

        detail_show = self._show(task_id)
        check("retryAllowed=true" in detail_show and "defaultRetryKind=REQUEST_STOP" in detail_show, f"show should enable retry after degraded control:\n{detail_show}")
        check("node reported UNSUPPORTED" in detail_show and "Retry stop/cancel is available" in detail_show, f"show should explain degraded stop:\n{detail_show}")
        check("not cancelled" in detail_show.lower(), f"degraded STOPPING detail should say not cancelled:\n{detail_show}")
        check("phase=CANCELLED" not in detail_show, f"degraded STOPPING must not show CANCELLED:\n{detail_show}")

        retried = self.cli_run("retry-control", task_id, "REQUEST_STOP")
        out = retried.stdout
        match = re.search(r"result taskId=(\S+) kind=(\S+) phase=(\S+) taskRev=(\S+) commandId=(\S+) retry=(\S+)", out)
        check(match is not None, f"could not parse retry output:\n{out}")
        kind2, phase2, rev2, cmd2 = match.group(2), match.group(3), match.group(4), match.group(5)
        check(kind2 == "REQUEST_STOP" and phase2 == "STOPPING" and match.group(6) == "true", f"unexpected retry result: {match.groups()}")
        check(cmd2 != cmd1 and int(rev2) == int(rev1) + 1, f"retry should queue a new command and bump rev: {cmd1}/{rev1} -> {cmd2}/{rev2}")
        check(
            "Retry queued — task remains STOPPING" in out
            and f"Previous command {cmd1}" in out and "NOT cancelled" in out,
            f"retry outcome mismatch:\n{out}",
        )
        check("Task is CANCELLED" not in out, f"retry outcome claimed cancellation:\n{out}")

        task = self.web_task(task_id)
        check(task["phase"] == "STOPPING", f"retry must keep STOPPING, got {task['phase']}")
        control = task["latestControlCommand"]
        check(control["commandId"] == cmd2 and control["kind"] == "REQUEST_STOP" and control["status"] == "PENDING", f"latest control after retry mismatch: {control}")
        check(str(task["rev"]) == rev2, f"task rev after retry mismatch: {task['rev']} != {rev2}")

        status, payload = self._post_control_direct(task, "REQUEST_STOP", "live in-flight retry probe 2")
        check(status == 409 and payload.get("code") == "CONTROL_IN_PROGRESS", f"server should reject second retry while PENDING: HTTP {status} {payload}")

        self._claim_control(task_id, run_id, epoch, cmd2, "APPLIED", reason="native live: stop applied")
        task = self.web_task(task_id)
        check(task["phase"] == "CANCELLED", f"APPLIED receipt should confirm CANCELLED, got {task['phase']}")
        control = task["latestControlCommand"]
        check(
            control["commandId"] == cmd2 and control["status"] == "APPLIED"
            and control["nativeReceipt"]["status"] == "APPLIED",
            f"applied control mismatch: {control}",
        )
        check(int(task["rev"]) == int(rev2) + 1, f"APPLIED receipt should bump task rev: {task['rev']} vs {rev2}")

        detail_show = self._show(task_id)
        check("phase=CANCELLED" in detail_show and f"control commandId={cmd2} kind=REQUEST_STOP status=APPLIED" in detail_show, f"show missing confirmed cancellation:\n{detail_show}")
        check("retryAllowed=false" in detail_show and "CANCELLED — the node confirmed cancellation" in detail_show, f"show should disable retry after cancellation:\n{detail_show}")

        status, payload = self._post_control_direct(task, "REQUEST_STOP", "live retry after cancelled")
        check(status == 409 and payload.get("code") == "INVALID_TASK_STATE", f"server should reject retry after CANCELLED: HTTP {status} {payload}")

        late = self.cli_run("retry-control", task_id, "REQUEST_STOP", expect_ok=False)
        combined = late.stdout + late.stderr
        check(late.returncode == 2 and "while the task is STOPPING" in combined, f"CLI should refuse retry after CANCELLED:\n{combined}")
        after = self.web_task(task_id)
        check(after["phase"] == "CANCELLED" and after["latestControlCommand"]["commandId"] == cmd2, f"late retry mutated cancelled task: {after}")

        self.p4_controls += 1
        self.p4_retries += 1
        print(f"PASS P4 stop/retry: task={task_id} cmd={cmd1} PENDING->UNSUPPORTED -> retry {cmd2} PENDING->APPLIED phase=CANCELLED")

    def verify_p4_cancel_retry_to_cancelled(self) -> None:
        task_id, _, claim = self._create_running_task()
        run_id = claim["runId"]
        epoch = str(claim["epoch"])

        cancelled = self.cli_run("control", task_id, "CANCEL_RUN")
        out = cancelled.stdout
        match = re.search(r"result taskId=(\S+) kind=(\S+) phase=(\S+) taskRev=(\S+) commandId=(\S+) retry=(\S+)", out)
        check(match is not None, f"could not parse CANCEL_RUN output:\n{out}")
        kind, phase1, rev1, cmd1 = match.group(2), match.group(3), match.group(4), match.group(5)
        check(kind == "CANCEL_RUN" and phase1 == "STOPPING" and match.group(6) == "false", f"unexpected CANCEL_RUN result: {match.groups()}")
        check("Cancel requested — not cancelled yet" in out and "NOT cancelled" in out, f"CANCEL_RUN outcome must not claim cancellation:\n{out}")
        check("CANCELLED is shown only after" not in out or "NOT cancelled" in out, f"CANCEL_RUN outcome ambiguous:\n{out}")
        check("Task is CANCELLED" not in out, f"CANCEL_RUN outcome claimed cancellation:\n{out}")

        task = self.web_task(task_id)
        check(task["phase"] == "STOPPING" and task["latestControlCommand"]["kind"] == "CANCEL_RUN" and task["latestControlCommand"]["status"] == "PENDING", f"task after CANCEL_RUN mismatch: {task}")
        check(str(task["rev"]) == rev1 and task["latestControlCommand"]["commandId"] == cmd1, f"CANCEL_RUN command/rev mismatch: {task}")

        status, payload = self._post_control_direct(task, "REQUEST_REPLAN", "live replan while stopping")
        check(status == 409 and payload.get("code") == "INVALID_TASK_STATE", f"server should reject replan while STOPPING: HTTP {status} {payload}")

        self._claim_control(task_id, run_id, epoch, cmd1, "REJECTED", reason="native live: cancel rejected")
        task = self.web_task(task_id)
        control = task["latestControlCommand"]
        check(task["phase"] == "STOPPING" and control["status"] == "REJECTED" and control["nativeReceipt"]["status"] == "REJECTED", f"rejected cancel should remain STOPPING: {task}")
        detail_show = self._show(task_id)
        check("retryAllowed=true" in detail_show and "defaultRetryKind=CANCEL_RUN" in detail_show, f"show should offer default CANCEL_RUN retry after REJECTED:\n{detail_show}")
        check("node reported REJECTED" in detail_show, f"show should explain rejected cancel:\n{detail_show}")

        retried = self.cli_run("retry-control", task_id, "CANCEL_RUN")
        out = retried.stdout
        match = re.search(r"result taskId=(\S+) kind=(\S+) phase=(\S+) taskRev=(\S+) commandId=(\S+) retry=(\S+)", out)
        check(match is not None, f"could not parse retry cancel output:\n{out}")
        kind2, phase2, rev2, cmd2 = match.group(2), match.group(3), match.group(4), match.group(5)
        check(kind2 == "CANCEL_RUN" and phase2 == "STOPPING" and match.group(6) == "true", f"unexpected retry cancel result: {match.groups()}")
        check("Retry queued — task remains STOPPING" in out and f"Previous command {cmd1}" in out and "NOT cancelled" in out, f"retry cancel outcome mismatch:\n{out}")
        check("Task is CANCELLED" not in out, f"retry cancel outcome claimed cancellation:\n{out}")
        task = self.web_task(task_id)
        check(task["phase"] == "STOPPING" and task["latestControlCommand"]["commandId"] == cmd2 and task["latestControlCommand"]["kind"] == "CANCEL_RUN" and task["latestControlCommand"]["status"] == "PENDING", f"task after retry cancel mismatch: {task}")
        check(int(rev2) == int(rev1) + 1, f"retry cancel should bump rev: {rev1} -> {rev2}")

        self._claim_control(task_id, run_id, epoch, cmd2, "APPLIED", reason="native live: cancel applied")
        task = self.web_task(task_id)
        check(task["phase"] == "CANCELLED" and task["latestControlCommand"]["status"] == "APPLIED" and task["latestControlCommand"]["commandId"] == cmd2, f"applied retry cancel should confirm CANCELLED: {task}")
        detail_show = self._show(task_id)
        check("phase=CANCELLED" in detail_show and "CANCELLED — the node confirmed cancellation" in detail_show, f"show missing cancelled confirmation:\n{detail_show}")

        self.p4_controls += 1
        self.p4_retries += 1
        print(f"PASS P4 cancel/retry: task={task_id} cmd={cmd1} PENDING->REJECTED -> retry {cmd2} PENDING->APPLIED phase=CANCELLED")

    def verify_p4_replan_and_p3_from_waiting_decision(self) -> None:
        seed = self.seed_task("CORRECTION")
        task_id = seed["taskId"]
        approval_id = seed["approvalId"]
        run1 = seed["runId"]
        task = self.web_task(task_id)
        epoch1 = str(task["currentRunEpoch"])
        check(task["phase"] == "WAITING_DECISION" and task["currentRunId"] == run1, f"replan seed task not WAITING_DECISION: {task}")
        self._store_manifest(run1, "1", 333, "sha256:p0-replan-run-1")

        replan = self.cli_run("control", task_id, "REQUEST_REPLAN")
        out = replan.stdout
        match = re.search(r"result taskId=(\S+) kind=(\S+) phase=(\S+) taskRev=(\S+) commandId=(\S+) retry=(\S+)", out)
        check(match is not None, f"could not parse replan output:\n{out}")
        kind, phase1, rev1, cmd1 = match.group(2), match.group(3), match.group(4), match.group(5)
        check(kind == "REQUEST_REPLAN" and phase1 == "WAITING_DECISION" and match.group(6) == "false", f"unexpected replan result: {match.groups()}")
        check("Replan requested — waiting for node confirmation" in out and "WAITING_DECISION" in out and "P3" in out and "superseded" in out, f"replan outcome mismatch:\n{out}")
        check("Task is CANCELLED" not in out, f"replan outcome claimed cancellation:\n{out}")

        task = self.web_task(task_id)
        check(task["phase"] == "WAITING_DECISION" and task["latestControlCommand"]["commandId"] == cmd1 and task["latestControlCommand"]["kind"] == "REQUEST_REPLAN" and task["latestControlCommand"]["status"] == "PENDING", f"task after replan mismatch: {task}")
        check(str(task["rev"]) == rev1, f"replan rev mismatch: {task['rev']} != {rev1}")
        approval = next(item for item in task["approvals"] if item["approvalId"] == approval_id)
        check(approval["state"] == "SUPERSEDED", f"replan should supersede the pending approval: {approval['state']}")
        row = self._list_row(task_id)
        check("pending=0 " in row and "actionable=false" in row, f"list should show no pending approvals after replan: {row}")
        detail_show = self._show(task_id)
        check("replan command queued" in detail_show and "retryAllowed=false" in detail_show and f"busy={cmd1}" in detail_show, f"show should explain queued replan:\n{detail_show}")

        self._claim_control(task_id, run1, epoch1, cmd1, "APPLIED", reason="native live: replan applied")
        task = self.web_task(task_id)
        check(task["phase"] == "WAITING_DECISION" and task["latestControlCommand"]["status"] == "APPLIED", f"replan APPLIED should remain WAITING_DECISION: {task}")
        detail_show = self._show(task_id)
        check("replan command APPLIED" in detail_show and "revise the goal (P3)" in detail_show, f"show should point to P3 after replan APPLIED:\n{detail_show}")

        revised = self.cli_run("revise-goal", task_id, "--reason", "live P3 from WAITING_DECISION")
        out = revised.stdout
        match = re.search(r"result taskId=(\S+) goalVersion=(\S+) phase=(\S+) taskRev=(\S+) commandId=(\S+)", out)
        check(match is not None, f"could not parse P3-after-replan output:\n{out}")
        new_goal, new_phase, new_rev, start2 = match.group(2), match.group(3), match.group(4), match.group(5)
        check(new_goal == "2" and new_phase == "QUEUED", f"unexpected P3-after-replan result: {match.groups()}")
        task = self.web_task(task_id)
        check(task["phase"] == "QUEUED" and task["goalVersion"] == "2" and task["currentRunId"] is None and str(task["rev"]) == new_rev, f"authoritative task after P3-from-WAITING_DECISION mismatch: {task}")

        claim2 = self._claim_start_run(task_id, start2)
        check(claim2["runId"] != run1 and str(claim2["epoch"]) == "2", f"P3-after-replan should start run-2/epoch-2: {claim2}")
        task = self.web_task(task_id)
        check(task["phase"] == "RUNNING" and task["goalVersion"] == "2" and task["currentRunId"] == claim2["runId"] and str(task["currentRunEpoch"]) == "2", f"authoritative task after run-2 mismatch: {task}")
        self._store_manifest(claim2["runId"], "2", 444, "sha256:p0-replan-run-2", command_id=start2)

        listed = self.cli_run("manifests", task_id, "--limit", "100")
        lines = [line for line in listed.stdout.splitlines() if line.startswith("manifest ")]
        check(len(lines) == 2, f"expected 2 Q6 manifests after replan/P3, got:\n{listed.stdout}")
        check("goalVersion=2" in lines[0] and f"runId={claim2['runId']}" in lines[0] and 'tokenEstimate="444 tokens (heuristic)"' in lines[0], f"newest manifest mismatch:\n{lines}")
        check("goalVersion=1" in lines[1] and f"runId={run1}" in lines[1] and 'tokenEstimate="333 tokens (heuristic)"' in lines[1], f"older manifest mismatch:\n{lines}")
        check("result manifests=2 hasMore=false" in listed.stdout, f"manifests summary missing:\n{listed.stdout}")

        self.p3_revisions += 1
        self.p4_controls += 1
        self.manifests_read += 2
        print(f"PASS P4 replan + P3 from WAITING_DECISION: task={task_id} replan={cmd1} APPLIED goalVersion=1->2 run={run1}/epoch=1 -> run={claim2['runId']}/epoch=2 manifests=2")


def build_cli() -> Path:
    print("==> swift build --product NodeClientCheck")
    result = subprocess.run(
        ["swift", "build", "--product", "NodeClientCheck"],
        cwd=str(CORE_DIR),
        capture_output=True,
        text=True,
        timeout=300,
    )
    if result.returncode != 0:
        raise VerificationError(f"swift build failed:\n{result.stdout}\n{result.stderr}")
    binary = CORE_DIR / ".build/debug/NodeClientCheck"
    check(binary.is_file(), f"CLI binary not found at {binary}")
    return binary


def run_live_tests(base_url: str) -> None:
    print("==> swift test --filter LiveDevStackIntegrationTests")
    environment = child_environment(
        {
            "NODECLIENT_LIVE_BASE_URL": base_url,
            "NODECLIENT_LIVE_ACTOR": ACTOR,
            "NODECLIENT_LIVE_PROJECT": PROJECT,
        }
    )
    result = subprocess.run(
        ["swift", "test", "--filter", "LiveDevStackIntegrationTests"],
        cwd=str(CORE_DIR),
        env=environment,
        capture_output=True,
        text=True,
        timeout=300,
    )
    output = result.stdout + result.stderr
    if result.returncode != 0:
        raise VerificationError(f"live XCTest failed:\n{output}")
    executed = [line.strip() for line in output.splitlines() if "Executed" in line or "Test Case" in line]
    for line in executed[-8:]:
        print(f"    {line}")
    check("LiveDevStackIntegrationTests" in output, "live test suite did not run")
    print("PASS live XCTest (LiveDevStackIntegrationTests)")


def main() -> int:
    parser = argparse.ArgumentParser(description="Live dev-stack verification for the native iOS client core")
    parser.add_argument("--coordinator-port", type=int, default=18080, help="loopback port for the disposable coordinator (default: 18080)")
    parser.add_argument("--web-port", type=int, default=18081, help="loopback port for the web client proxy (default: 18081)")
    parser.add_argument("--keep", action="store_true", help="keep the temporary state/log directory")
    parser.add_argument("--skip-xctest", action="store_true", help="skip the opt-in live XCTest run")
    args = parser.parse_args()

    work_dir = Path(tempfile.mkdtemp(prefix="nodeclient-live-"))
    print(f"work dir: {work_dir}")
    stack = LiveStack(work_dir, args.coordinator_port, args.web_port, keep=args.keep)
    exit_code = 1
    try:
        stack.start()
        print(f"coordinator: {stack.coordinator_url}")
        print(f"web client:  {stack.base_url} (identity mode dev)")

        cli = build_cli()
        driver = Driver(stack, cli)

        identity = driver.cli_run("identity").stdout
        check("identity mode=dev" in identity, f"unexpected identity output:\n{identity}")
        health = driver.cli_run("health").stdout
        check("healthy=true" in health, f"health failed:\n{health}")
        nodes = driver.cli_run("nodes").stdout
        check("result nodes=" in nodes, f"nodes failed:\n{nodes}")

        # Initial list is empty (disposable DB).
        empty = driver.cli_run("list").stdout
        check("result tasks=0" in empty, f"expected empty task list:\n{empty}")
        print("PASS identity/health/nodes/list on live dev stack")

        driver.verify_projects_registry()
        driver.verify_execution_fields()

        for choice in ("CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"):
            driver.verify_decision(choice, "CORRECTION")
        for choice in ("ACCEPT", "RETURN"):
            driver.verify_decision(choice, "FINAL")
        driver.verify_double_decision_is_rejected()

        driver.verify_p3_goal_revision_from_holding()
        driver.verify_p4_stop_retry_to_cancelled()
        driver.verify_p4_cancel_retry_to_cancelled()
        driver.verify_p4_replan_and_p3_from_waiting_decision()
        driver.verify_preview()
        driver.verify_steer()
        driver.verify_handoff_and_takeover()
        driver.verify_cross_node_takeover()

        if not args.skip_xctest:
            run_live_tests(stack.base_url)

        print(
            f"LIVE_VERIFY_OK tasks_seeded={driver.seeded} decisions={driver.decisions} "
            f"p3_revisions={driver.p3_revisions} p4_controls={driver.p4_controls} "
            f"p4_retries={driver.p4_retries} manifests_seeded={driver.manifests_seeded} "
            f"manifests_read={driver.manifests_read} previews_seeded={driver.previews_seeded} "
            f"previews_read={driver.previews_read} steers_queued={driver.steers_queued} "
            f"steer_applied={driver.steer_applied} steer_rejected={driver.steer_rejected} "
            f"steer_unsupported={driver.steer_unsupported} handoffs_verified={driver.handoffs_verified} "
            f"takeovers_queued={driver.takeovers_queued} "
            f"cross_takeovers_queued={driver.cross_takeovers_queued} "
            f"takeovers_failed={driver.takeovers_failed} "
            f"choices=CORRECT,REPLAN,REQUEST_REVISION,CANCEL,ACCEPT,RETURN"
        )
        exit_code = 0
    except VerificationError as error:
        print(f"\nFAILED: {error}", file=sys.stderr)
        print("\n--- coordinator log tail ---", file=sys.stderr)
        print(stack.tail("coordinator"), file=sys.stderr)
        print("\n--- web log tail ---", file=sys.stderr)
        print(stack.tail("web"), file=sys.stderr)
    except subprocess.TimeoutExpired as error:
        print(f"\nFAILED: timeout: {error}", file=sys.stderr)
    finally:
        stack.stop()
        if args.keep:
            print(f"kept work dir: {work_dir}")
        else:
            shutil.rmtree(work_dir, ignore_errors=True)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
