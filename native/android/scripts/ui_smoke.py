#!/usr/bin/env python3
"""Headless Android emulator UI smoke for the native Android client APK.

Opt-in, local-only verification that actually boots an arm64 AVD headless,
installs the debug APK and drives the real Compose UI with `adb` +
`uiautomator` + screenshots. Nothing is stubbed: the app talks to a disposable
local dev stack (coordinator in `AC_IDENTITY_MODE=dev` + web client proxy) via
`adb reverse tcp:8081 -> host web port`, so the app's default dev config
(`http://127.0.0.1:8081`, `actor:U7`, project `P9`) works unchanged.

What is exercised on the emulator:
  * cold launch -> process/activity/focus, no crash; empty task list render
    (Workspace, dev identity, auto-refresh, "No tasks yet")
  * Create task screen -> Load nodes (seeded N3 heartbeat) -> verify no
    harness is preselected -> select Codex -> create a task and check the
    server list
  * task detail render (QUEUED, then node-claimed RUNNING after a Refresh):
    header/goal version/rev/run/epoch, Goal revision (P3) card, P4 controls
    card, latest control, Q6 audit section
  * Q6 context-manifest audit summary render from a real E3 upload
    (newest-first, "goal v1", token estimate, renderer, digests, counts; raw
    evidence refs are asserted absent from the UI hierarchy)
  * P4 STEER_RUN render: queued (PENDING, never delivered yet) -> node APPLIED
    delivery with receipt reason -> local empty-send validation, with stop/cancel
    still available and task phase/rev unchanged
  * HOLDING -> "Revise goal (P3)" editor render (prefilled rev/parent/goal,
    required reason, snapshot/effect cards)
  * A1 CORRECTION approval with boundFacts.preview rendered in the advisory
    Workspace preview card (summary, file flags, notices, binary/truncated
    rows, collapsed bounded diff expanded literally; decision buttons unchanged)
  * task list with the task card (HOLDING, then WAITING_DECISION + pending
    CORRECTION); Settings render + "Save & apply" confirmation; final
    pid/activity/crash checks

The emulator smoke does not drive the takeover picker, confirmation,
progress or run-handoff controls. Use the JVM and live development tests
for the underlying state transitions. Check these controls separately
when testing the UI.

Requirements (outside the repo):
  * Apple Silicon macOS with Hypervisor.framework (HVF) support
  * JDK 17 + Android SDK + emulator + `system-images;android-35;google_apis;arm64-v8a`
    installed by `scripts/setup-toolchain.sh --with-emulator`
  * a built debug APK (`scripts/build.sh assembleDebug`)

The script creates its AVD under `${ANDROID_TOOLCHAIN_DIR:-$HOME/.agentconsistency-toolchains/android}/avd`,
uses a random loopback port for the dev stack, writes evidence to
`native/android/verification/ui-smoke/` (gitignored), and removes the emulator
process, AVD, dev stack and temp state on exit. Use `--keep-avd` / `--keep-logs`
to retain them for debugging. No model turns and no production endpoints are
used. `--skip-dev-stack` runs a launch/error-state + Settings-only smoke.

Usage:
    python3 native/android/scripts/ui_smoke.py
    python3 native/android/scripts/ui_smoke.py --skip-dev-stack
    python3 native/android/scripts/ui_smoke.py --keep-logs --keep-avd
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.util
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
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ANDROID_DIR = SCRIPT_DIR.parent
DEFAULT_EVIDENCE_DIR = ANDROID_DIR / "verification" / "ui-smoke"

# Reuse the disposable dev-stack helpers from live_dev_stack.py.
_spec = importlib.util.spec_from_file_location("ac_live_dev_stack", str(SCRIPT_DIR / "live_dev_stack.py"))
assert _spec is not None and _spec.loader is not None
live = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(live)

PKG = "com.agentconsistency.nodeclient.android"
ACTIVITY = f"{PKG}/.MainActivity"
AVD_IMAGE = "system-images;android-35;google_apis;arm64-v8a"
AVD_DEVICE = "pixel_6"
DEFAULT_AVD_NAME = "ac_android_smoke"
IMAGE_DIR_REL = Path("system-images/android-35/google_apis/arm64-v8a")
ACTOR = "actor:U7"
PROJECT = "P9"
NODE_ID = "N3"
CAPABILITY_REF = "K1"
PASS_THRESHOLD = 14


class SmokeError(Exception):
    pass


def ensure(condition: bool, message: str) -> None:
    if not condition:
        raise SmokeError(message)


def tcp_port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def tcp_port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def pick_console_port() -> int:
    for port in range(5554, 5620, 2):
        if tcp_port_free(port) and tcp_port_free(port + 1):
            return port
    raise SmokeError("no free emulator console port in 5554..5619")


# ---------------------------------------------------------------------------
# Dev-stack + node-protocol/coordinator seeding (raw HTTP, local only)
# ---------------------------------------------------------------------------


class Seed:
    def __init__(self, stack: live.LiveStack):
        self.stack = stack
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.counter = 0

    def _key(self, prefix: str) -> str:
        self.counter += 1
        return f"ui-smoke-{prefix}-{self.counter}"

    def _ensure_stack(self) -> bool:
        """Restart a dead disposable dev stack on the same ports/state DB.

        The stack usually lives for the whole smoke run; if an external cleanup
        or host hiccup kills the coordinator/web process, restarting both from
        the retained SQLite DB preserves tasks/approvals so the UI run can
        continue (and the app's auto-refresh reconnects).
        """
        if not self.stack.processes:
            return False
        dead = [name for name, proc, _ in self.stack.processes if proc.poll() is not None]
        if not dead:
            return False
        print(f"==> dev stack process exited ({', '.join(dead)}); restarting on the same state DB", flush=True)
        self.stack.stop()
        self.stack.start()
        return True

    def _json(
        self,
        method: str,
        url: str,
        body: dict | None = None,
        headers: dict[str, str] | None = None,
        *,
        _retry: bool = True,
    ) -> tuple[int, dict]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request_headers = {"Content-Type": "application/json"}
        request_headers.update(headers or {})
        request = urllib.request.Request(url, data=data, method=method, headers=request_headers)
        try:
            with self.opener.open(request, timeout=15) as response:
                raw = response.read()
                return response.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as error:
            raw = error.read()
            try:
                payload = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                payload = {"raw": raw.decode("utf-8", errors="replace")}
            return error.code, payload
        except urllib.error.URLError as error:
            if _retry and "Connection refused" in str(error.reason) and self._ensure_stack():
                return self._json(method, url, body, headers, _retry=False)
            raise

    def web_identity(self) -> dict:
        status, payload = self._json("GET", f"{self.stack.base_url}/identity", headers={"X-Actor": ACTOR})
        ensure(status == 200 and payload.get("mode") == "dev", f"dev /identity mismatch: HTTP {status} {payload}")
        return payload

    def web_tasks(self) -> list[dict]:
        status, page = self._json(
            "GET",
            f"{self.stack.base_url}/api/v1/tasks?projectId={PROJECT}&limit=50&creator={urllib.parse.quote(ACTOR, safe='')}",
            headers={"X-Actor": ACTOR},
        )
        ensure(status == 200, f"web task list failed: HTTP {status} {page}")
        return page.get("items", [])

    def web_task(self, task_id: str) -> dict:
        status, task = self._json("GET", f"{self.stack.base_url}/api/v1/tasks/{urllib.parse.quote(task_id, safe='')}", headers={"X-Actor": ACTOR})
        ensure(status == 200, f"web task read failed: HTTP {status} {task}")
        return task

    def command(self, command_id: str) -> dict:
        status, payload = self._json("GET", f"{self.stack.coordinator_url}/v1/commands/{urllib.parse.quote(command_id, safe='')}")
        ensure(status == 200, f"command read failed for {command_id}: HTTP {status} {payload}")
        return payload

    def heartbeat_node(self, lease: dict | None = None) -> None:
        body = {
            "deviceVersion": "android-ui-smoke",
            "capabilities": [
                {"action": "write", "mode": "MANAGED_WRITE", "modes": ["MANAGED_WRITE", "IMPLEMENT"]},
                {"action": "read", "mode": "READ_ONLY"},
            ],
            "currentLease": lease or {},
            "lastCursor": "0",
            "projectId": PROJECT,
            "harness": "codex",
            "capabilityRef": CAPABILITY_REF,
        }
        status, payload = self._json(
            "PUT",
            f"{self.stack.coordinator_url}/v1/nodes/{NODE_ID}/heartbeat",
            body,
            {"Idempotency-Key": self._key("heartbeat")},
        )
        ensure(status == 200, f"node heartbeat failed: HTTP {status} {payload}")

    def pull_commands(self) -> list[dict]:
        status, page = self._json("GET", f"{self.stack.coordinator_url}/v1/nodes/{NODE_ID}/commands?afterCursor=0")
        ensure(status == 200, f"node command pull failed: HTTP {status} {page}")
        return page.get("commands", [])

    def claim_start_run(self, task_id: str, command_id: str | None) -> dict:
        """Claim the task's START_RUN and confirm APPLIED; returns {runId, epoch, taskPhase, taskRev}."""
        command = None
        for _ in range(25):
            commands = self.pull_commands()
            if command_id is not None:
                command = next((c for c in commands if c.get("commandId") == command_id), None)
            else:
                command = next(
                    (c for c in commands if c.get("kind") == "START_RUN" and c.get("status") in ("PENDING", "DELIVERED")),
                    None,
                )
            if command is not None and command.get("status") in ("PENDING", "DELIVERED"):
                break
            time.sleep(0.2)
        ensure(command is not None, f"START_RUN command {command_id or '(any)'} was not delivered to {NODE_ID}")
        cid = command["commandId"]
        status, claim = self._json(
            "POST",
            f"{self.stack.coordinator_url}/v1/commands/{cid}/claim",
            {"nodeId": NODE_ID, "capabilityRef": CAPABILITY_REF},
            {"Idempotency-Key": self._key("claim")},
        )
        ensure(status == 200, f"claim {cid} failed: HTTP {status} {claim}")
        status, receipt = self._json(
            "POST",
            f"{self.stack.coordinator_url}/v1/commands/{cid}/receipts",
            {
                "runId": claim["runId"],
                "epoch": int(claim["epoch"]),
                "receiptSeq": f"{cid}:1",
                "status": "APPLIED",
            },
            {"Idempotency-Key": self._key("receipt")},
        )
        ensure(status == 200, f"receipt {cid} failed: HTTP {status} {receipt}")
        return {
            "commandId": cid,
            "runId": claim["runId"],
            "epoch": str(claim["epoch"]),
            "taskPhase": receipt.get("taskPhase"),
            "taskRev": receipt.get("taskRev"),
            "taskId": task_id,
        }

    def store_manifest(self, run_id: str, goal_version: str, token_value: int, p0_digest: str) -> dict:
        manifest = {
            "goalVersion": goal_version,
            "planRef": "S1",
            "p0Digest": p0_digest,
            "includedEvidence": [
                {"kind": "GOAL", "ref": "goal:web/index.html", "digest": "sha256:goal"},
                {"kind": "CONSTRAINT", "ref": "constraint:allow", "digest": "sha256:constraint"},
            ],
            "omittedEntries": [{"ref": "history:1", "reason": "BUDGET"}],
            "summarySources": [{"ref": "summary:1", "digest": "sha256:summary"}],
            "renderer": {"name": "android-ui-smoke-renderer", "version": "1.0.0"},
            "tokenEstimate": {"method": "heuristic", "value": token_value},
        }
        status, stored = self._json(
            "POST",
            f"{self.stack.coordinator_url}/v1/runs/{urllib.parse.quote(run_id, safe='')}/context-manifests",
            {"manifest": manifest},
            {"Idempotency-Key": self._key("manifest")},
        )
        ensure(status == 201, f"E3 manifest upload failed: HTTP {status} {stored}")
        ensure(stored.get("runId") == run_id and stored.get("goalVersion") == goal_version, f"stored manifest mismatch: {stored}")
        ensure(str(stored.get("manifestDigest", "")).startswith("sha256:"), f"manifest digest missing: {stored}")
        return stored

    def send_steer(self, task_id: str, rev: str, run_id: str, epoch: str, instruction: str) -> dict:
        """Queue a P4 STEER_RUN through the real web proxy (202, PENDING)."""
        status, accepted = self._json(
            "POST",
            f"{self.stack.base_url}/api/v1/tasks/{task_id}/commands",
            {
                "expectedTaskRev": rev,
                "runId": run_id,
                "epoch": epoch,
                "kind": "STEER_RUN",
                "instruction": instruction,
                "reason": "android client: steer active turn",
            },
            {"X-Actor": ACTOR, "Idempotency-Key": self._key("steer")},
        )
        ensure(status == 202 and accepted.get("kind") == "STEER_RUN" and accepted.get("status") == "PENDING", f"steer failed: HTTP {status} {accepted}")
        return accepted

    def claim_and_receipt_command(self, task_id: str, run_id: str, epoch: str, command_id: str, status: str, reason: str) -> dict:
        """Claim a control/steer command as node N3 and submit its D4 receipt."""
        self.heartbeat_node({"taskId": task_id, "runId": run_id, "epoch": int(epoch)})
        code, claim = self._json(
            "POST",
            f"{self.stack.coordinator_url}/v1/commands/{command_id}/claim",
            {"nodeId": NODE_ID, "capabilityRef": CAPABILITY_REF},
            {"Idempotency-Key": self._key("claim")},
        )
        ensure(code == 200, f"claim {command_id} failed: HTTP {code} {claim}")
        ensure(claim.get("runId") == run_id and str(claim.get("epoch")) == str(epoch), f"claim binding mismatch for {command_id}: {claim}")
        code, receipt = self._json(
            "POST",
            f"{self.stack.coordinator_url}/v1/commands/{command_id}/receipts",
            {
                "runId": claim["runId"],
                "epoch": int(claim["epoch"]),
                "receiptSeq": f"{command_id}:1",
                "status": status,
                "reason": reason,
            },
            {"Idempotency-Key": self._key("receipt")},
        )
        ensure(code == 200, f"receipt {command_id} ({status}) failed: HTTP {code} {receipt}")
        return receipt

    @staticmethod
    def _canonical_json(value) -> str:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    @classmethod
    def _preview_digest(cls, preview: dict) -> str:
        covered = {key: value for key, value in preview.items() if key not in ("generatedAt", "previewDigest")}
        return "sha256:" + hashlib.sha256(cls._canonical_json(covered).encode("utf-8")).hexdigest()

    @classmethod
    def workspace_preview_object(cls, workspace_rev: str = "W0") -> dict:
        """Bounded WorkspacePreview fixture with computed canonical previewDigest."""
        base = {
            "schemaVersion": "1",
            "workspaceRev": workspace_rev,
            "baselineDigest": "sha256:baseline-smoke",
            "generatedAt": "2026-12-23T09:30:00Z",
            "files": [
                {
                    "path": "web/index.html",
                    "status": "MODIFIED",
                    "additions": 12,
                    "deletions": 4,
                    "binary": False,
                    "protected": False,
                    "outsideAllow": False,
                    "truncated": False,
                    "diff": "@@ -1 +1 @@\n-<title>Old</title>\n+<title>New timeline</title>\n",
                },
                {
                    "path": "ac/store.py",
                    "status": "DELETED",
                    "additions": 0,
                    "deletions": 20,
                    "binary": False,
                    "protected": True,
                    "outsideAllow": True,
                    "truncated": True,
                },
                {
                    "path": "assets/report.bin",
                    "status": "ADDED",
                    "additions": 0,
                    "deletions": 0,
                    "binary": True,
                    "protected": False,
                    "outsideAllow": False,
                    "truncated": False,
                },
            ],
            "fileCount": 3,
            "truncated": False,
            "redactions": 1,
        }
        base["previewDigest"] = cls._preview_digest(base)
        return base

    def open_correction_approval(self, task_id: str, run_id: str, epoch: str, preview: dict) -> dict:
        """Open an A1 CORRECTION approval carrying boundFacts.preview on the real coordinator."""
        task = self.web_task(task_id)
        expires_at = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
        choices = ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]
        body = {
            "kind": "CORRECTION",
            "decisionRef": "D1",
            "expectedTaskRev": task["rev"],
            "choices": choices,
            "expiresAt": expires_at,
            "boundFacts": {
                "taskId": task_id,
                "runId": run_id,
                "nodeId": NODE_ID,
                "epoch": epoch,
                "goalVersion": task["goalVersion"],
                "planRef": "S1",
                "workspaceRev": "W0",
                "decisionRef": "D1",
                "originalActionDigest": "sha256:original-action",
                "replacementPlanDigest": "sha256:replacement-plan",
                "capabilityRef": CAPABILITY_REF,
                "allowedChoiceSet": choices,
                "expiresAt": expires_at,
                "preview": preview,
            },
        }
        status, approval = self._json(
            "POST",
            f"{self.stack.coordinator_url}/v1/runs/{run_id}/approvals",
            body,
            {"Idempotency-Key": self._key("open-approval")},
        )
        ensure(status == 201, f"open CORRECTION approval failed: HTTP {status} {approval}")
        return approval

    def hold_task(self, task_id: str) -> dict:
        task = self.web_task(task_id)
        status, hold = self._json(
            "POST",
            f"{self.stack.base_url}/api/v1/tasks/{urllib.parse.quote(task_id, safe='')}/hold",
            {"expectedTaskRev": task["rev"], "reason": "ui smoke hold"},
            {"X-Actor": ACTOR, "Idempotency-Key": self._key("hold")},
        )
        ensure(status == 200, f"hold {task_id} failed: HTTP {status} {hold}")
        ensure(hold.get("phase") == "HOLDING", f"hold did not move the task to HOLDING: {hold}")
        return hold


# ---------------------------------------------------------------------------
# adb + emulator
# ---------------------------------------------------------------------------


class Adb:
    def __init__(self, adb_path: Path, serial: str):
        self.adb_path = str(adb_path)
        self.serial = serial

    def run(self, args: list[str], *, timeout: float = 30.0, check: bool = True) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [self.adb_path, "-s", self.serial, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if check and result.returncode != 0:
            raise SmokeError(f"adb {' '.join(args[:3])}... failed (rc={result.returncode}): {result.stdout.strip()} {result.stderr.strip()}")
        return result

    def shell(self, command: str, *, timeout: float = 30.0, check: bool = True) -> str:
        result = self.run(["shell", command], timeout=timeout, check=check)
        return result.stdout

    def get_state(self) -> str:
        result = self.run(["get-state"], timeout=10, check=False)
        return result.stdout.strip()

    def boot_completed(self) -> bool:
        return self.shell("getprop sys.boot_completed", check=False).strip() == "1"

    def wait_boot(self, timeout: float) -> float:
        started = time.monotonic()
        deadline = started + timeout
        last_state = ""
        while time.monotonic() < deadline:
            state = self.get_state()
            if state != last_state:
                last_state = state
            if state == "device" and self.boot_completed():
                self.shell("input keyevent KEYCODE_WAKEUP", check=False)
                self.shell("wm dismiss-keyguard", check=False)
                for setting in ("window_animation_scale", "transition_animation_scale", "animator_duration_scale"):
                    self.shell(f"settings put global {setting} 0", check=False)
                time.sleep(1.5)
                return time.monotonic() - started
            time.sleep(2.0)
        raise SmokeError(f"emulator {self.serial} did not finish booting within {timeout:.0f}s (adb state={last_state or 'none'})")

    def prepare_device(self) -> None:
        self.shell("input keyevent KEYCODE_WAKEUP", check=False)
        self.shell("wm dismiss-keyguard", check=False)
        for setting in ("window_animation_scale", "transition_animation_scale", "animator_duration_scale"):
            self.shell(f"settings put global {setting} 0", check=False)
        self.shell("settings put system screen_off_timeout 2147483647", check=False)
        time.sleep(1.0)

    def reverse(self, device_port: int, host_port: int) -> None:
        self.run(["reverse", f"tcp:{device_port}", f"tcp:{host_port}"], timeout=15)
        listing = self.run(["reverse", "--list"], timeout=10).stdout
        ensure(f"tcp:{device_port} tcp:{host_port}" in listing, f"adb reverse not registered: {listing.strip()}")

    def install(self, apk: Path) -> str:
        result = self.run(["install", "-r", str(apk)], timeout=180)
        output = (result.stdout + result.stderr).strip()
        ensure("Success" in output, f"adb install failed: {output}")
        return output

    def launch(self) -> str:
        result = self.run(["shell", "am", "start", "-W", "-n", ACTIVITY], timeout=60)
        output = (result.stdout + result.stderr).strip()
        ensure("Status: ok" in output or "Activity:" in output, f"activity launch failed: {output}")
        return output

    def pid(self) -> str:
        return self.shell(f"pidof {PKG}", check=False).strip()

    def screen_size(self) -> tuple[int, int]:
        output = self.shell("wm size", check=False)
        match = re.search(r"(\d+)x(\d+)", output)
        ensure(match is not None, f"could not determine screen size: {output}")
        return int(match.group(1)), int(match.group(2))

    def logcat(self, buffer: str | None = None, clear: bool = False) -> str:
        args = ["logcat"]
        if clear:
            args.append("-c")
            if buffer:
                args += ["-b", buffer]
            self.run(args, timeout=20)
            return ""
        args.append("-d")
        if buffer:
            args += ["-b", buffer]
        result = self.run(args, timeout=40, check=False)
        return result.stdout


@dataclass
class UiNode:
    text: str
    desc: str
    bounds: tuple[int, int, int, int]
    cls: str = ""
    clickable: str = ""

    @property
    def center(self) -> tuple[int, int]:
        x1, y1, x2, y2 = self.bounds
        return (x1 + x2) // 2, (y1 + y2) // 2


@dataclass
class UiDump:
    nodes: list[UiNode]
    raw: str

    @property
    def texts(self) -> set[str]:
        return {node.text for node in self.nodes if node.text}

    @property
    def descs(self) -> set[str]:
        return {node.desc for node in self.nodes if node.desc}

    def find_text(self, text: str, *, exact: bool = True, below: int = 0) -> UiNode | None:
        matches = []
        for node in self.nodes:
            if not node.text:
                continue
            if (node.text == text) if exact else (text in node.text):
                if node.center[1] >= below:
                    matches.append(node)
        return matches[0] if matches else None

    def find_desc(self, desc: str) -> UiNode | None:
        return next((node for node in self.nodes if node.desc == desc), None)


class UiDriver:
    def __init__(self, adb: Adb, artifacts: Path, passed: list[str]):
        self.adb = adb
        self.artifacts = artifacts
        self.passed = passed
        self.width, self.height = adb.screen_size()
        self._dump_counter = 0

    def pass_step(self, message: str) -> None:
        self.passed.append(message)
        print(f"PASS ui {message}", flush=True)

    def dump(self, label: str | None = None) -> UiDump:
        last_error = ""
        for attempt in range(8):
            self.adb.shell("uiautomator dump /sdcard/window.xml", check=False)
            raw = self.adb.run(["exec-out", "cat", "/sdcard/window.xml"], timeout=20, check=False).stdout
            if raw.strip().startswith("<?xml") and "<hierarchy" in raw:
                try:
                    root = ET.fromstring(raw)
                except ET.ParseError as error:
                    last_error = str(error)
                else:
                    nodes: list[UiNode] = []
                    for element in root.iter("node"):
                        bounds_match = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", element.get("bounds", ""))
                        if not bounds_match:
                            continue
                        bounds = tuple(int(value) for value in bounds_match.groups())
                        nodes.append(
                            UiNode(
                                text=(element.get("text") or "").strip(),
                                desc=(element.get("content-desc") or "").strip(),
                                bounds=bounds,  # type: ignore[arg-type]
                                cls=element.get("class", ""),
                                clickable=element.get("clickable", ""),
                            )
                        )
                    ui = UiDump(nodes=nodes, raw=raw)
                    if label:
                        (self.artifacts / f"ui-{label}.xml").write_text(raw, encoding="utf-8")
                    return ui
            last_error = raw.strip()[:200] or "empty uiautomator dump"
            time.sleep(0.6)
        raise SmokeError(f"uiautomator dump failed after retries: {last_error}")

    def screenshot(self, label: str) -> Path:
        result = subprocess.run(
            [self.adb.adb_path, "-s", self.adb.serial, "exec-out", "screencap", "-p"],
            capture_output=True,
            timeout=30,
        )
        data = result.stdout
        ensure(result.returncode == 0 and data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) > 8000, f"screencap failed for {label} (rc={result.returncode}, {len(data)} bytes)")
        path = self.artifacts / f"screen-{label}.png"
        path.write_bytes(data)
        return path

    def ensure_keyboard_hidden(self, *, allow_back: bool = True, attempts: int = 8) -> None:
        """Close the soft IME if a scroll/tap focused a text field.

        Every swipe is performed on the right screen margin (outside text
        fields and the FAB) so ordinary scrolling never focuses an input; this
        guard is a safety net. ESC (111) closes the IME without dispatching
        BACK to the activity; BACK is only a fallback for non-dialog screens
        (`allow_back=False` inside AlertDialogs, because BACK dismisses the
        dialog just like closing the keyboard).
        """
        for _ in range(attempts):
            state = self.adb.shell("dumpsys input_method | grep -E 'mInputShown|mIsInputViewShown' | head -3", check=False)
            if "mInputShown=true" not in state and "mIsInputViewShown=true" not in state:
                return
            self.adb.shell("input keyevent 111", check=False)
            time.sleep(0.35)
        state = self.adb.shell("dumpsys input_method | grep -E 'mInputShown|mIsInputViewShown' | head -3", check=False)
        if allow_back and ("mInputShown=true" in state or "mIsInputViewShown=true" in state):
            self.adb.shell("input keyevent 4", check=False)
            time.sleep(0.6)

    def _swipe(self, y1: int, y2: int, duration_ms: int = 480) -> None:
        # Swipe on the right screen margin: inside the scrollable container but
        # outside text fields (which end ~x=1011) and the FAB, so scrolling never
        # focuses an input field or opens the soft keyboard. The ~800px, ~0.5s
        # swipe is deliberately slow to avoid momentum flings that skip UI nodes.
        self.ensure_keyboard_hidden()
        x = self.width - 20
        self.adb.shell(f"input swipe {x} {y1} {x} {y2} {duration_ms}", check=False)
        time.sleep(0.5)

    def scroll_down_content(self) -> None:
        self._swipe(int(self.height * 0.70), int(self.height * 0.36))

    def scroll_up_content(self) -> None:
        self._swipe(int(self.height * 0.36), int(self.height * 0.70))

    def scroll_to_top(self, swipes: int = 9) -> None:
        for _ in range(swipes):
            self._swipe(int(self.height * 0.36), int(self.height * 0.74), 420)

    def wait_for_text(self, text: str, *, timeout: float = 20.0, exact: bool = True) -> tuple[UiDump, UiNode]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ui = self.dump()
            node = ui.find_text(text, exact=exact)
            if node is not None:
                return ui, node
            time.sleep(0.6)
        texts = sorted(self.dump().texts)
        raise SmokeError(f"timed out waiting for text {text!r}; visible texts: {texts}")

    def find_with_scroll(self, predicate, *, from_top: bool = True, max_swipes: int = 12) -> tuple[UiDump, UiNode]:
        if from_top:
            self.scroll_to_top()
        for attempt in range(max_swipes + 1):
            ui = self.dump()
            matches = [node for node in ui.nodes if predicate(node)]
            if matches:
                return ui, matches[0]
            if attempt < max_swipes:
                self.scroll_down_content()
        raise SmokeError(f"could not find requested UI node after {max_swipes} scrolls")

    def tap_node(self, node: UiNode, *, hide_keyboard: bool = True) -> None:
        x, y = node.center
        x = max(5, min(self.width - 5, x))
        y = max(5, min(self.height - 40, y))
        self.adb.shell(f"input tap {x} {y}", check=False)
        time.sleep(0.8)
        if hide_keyboard:
            self.ensure_keyboard_hidden()

    def tap_button(self, text: str, *, from_top: bool = True, max_swipes: int = 12) -> None:
        """Tap a button/row whose text is `text`, excluding the top app bar."""
        predicate = lambda node: node.text == text and node.center[1] > 300
        if from_top:
            self.scroll_to_top()
        for attempt in range(max_swipes + 1):
            ui = self.dump()
            matches = [node for node in ui.nodes if predicate(node)]
            if matches:
                node = matches[0]
                # If the button sits in the bottom navigation/gesture area, nudge the content once.
                if node.center[1] > self.height - 180:
                    self.scroll_down_content()
                    ui = self.dump()
                    matches = [n for n in ui.nodes if predicate(n)]
                    if matches:
                        node = matches[0]
                self.tap_node(node)
                return
            if attempt < max_swipes:
                self.scroll_down_content()
        raise SmokeError(f"button {text!r} not found after {max_swipes} scrolls")

    def tap_dialog_button(self, text: str, *, anchor: str | None = None) -> None:
        """Tap a dialog button, matching the row of the anchor button when given.

        Compose AlertDialog renders in a separate window; a plain text match can
        also hit a same-text button on the task detail behind it (e.g. an
        approval "Cancel"). Matching the confirm button's row avoids that.
        """
        ui = self.dump()
        anchor_node = ui.find_text(anchor) if anchor else None
        matches = [
            node
            for node in ui.nodes
            if node.text == text
            and node.center[1] > 300
            and (anchor_node is None or abs(node.center[1] - anchor_node.center[1]) <= 90)
        ]
        ensure(matches, f"dialog button {text!r} not found (anchor={anchor!r}); visible: {sorted(ui.texts)}")
        # Never auto-hide the keyboard after a dialog tap: when the IME is
        # already hidden, the fallback BACK key would dismiss the dialog (or
        # navigate away after a successful submit).
        self.tap_node(matches[0], hide_keyboard=False)

    def tap_desc(self, desc: str, *, exact: bool = True) -> None:
        ui = self.dump()
        node = ui.find_desc(desc) if exact else next((n for n in ui.nodes if desc in n.desc), None)
        ensure(node is not None, f"node with content-desc {desc!r} not found; visible descs: {sorted(ui.descs)}")
        self.tap_node(node)

    def press_back(self) -> None:
        self.adb.shell("input keyevent KEYCODE_BACK", check=False)
        time.sleep(1.2)

    def assert_visible(self, texts: list[str], *, ui: UiDump | None = None) -> UiDump:
        current = ui or self.dump()
        missing = [text for text in texts if current.find_text(text) is None]
        ensure(not missing, f"expected UI texts missing: {missing}; visible: {sorted(current.texts)}")
        return current

    def collect_while_scrolling(self, *, from_top: bool = True, max_swipes: int = 12) -> tuple[set[str], set[str], str]:
        if from_top:
            self.scroll_to_top()
        texts: set[str] = set()
        descs: set[str] = set()
        raws: list[str] = []
        previous = None
        for attempt in range(max_swipes + 1):
            ui = self.dump()
            signature = (tuple(sorted(ui.texts)), tuple(sorted(ui.descs)))
            texts.update(ui.texts)
            descs.update(ui.descs)
            raws.append(ui.raw)
            if attempt < max_swipes and signature != previous:
                previous = signature
                self.scroll_down_content()
            elif signature == previous:
                break
        return texts, descs, "".join(raws)


class Emulator:
    def __init__(self, toolchain: Path, avd_name: str, artifacts: Path, console_port: int, boot_timeout: float, keep_avd: bool):
        self.toolchain = toolchain
        self.sdk = toolchain / "sdk"
        self.avd_home = toolchain / "avd"
        self.avd_name = avd_name
        self.console_port = console_port
        self.boot_timeout = boot_timeout
        self.keep_avd = keep_avd
        self.artifacts = artifacts
        self.emulator = self.sdk / "emulator" / "emulator"
        self.avdmanager = self.sdk / "cmdline-tools" / "latest" / "bin" / "avdmanager"
        self.adb_path = self.sdk / "platform-tools" / "adb"
        self.log_path = artifacts / "emulator.log"
        self.process: subprocess.Popen[bytes] | None = None
        self.log_handle = None
        self.serial = f"emulator-{console_port}"
        self.boot_seconds: float | None = None

    def env(self) -> dict[str, str]:
        environment = os.environ.copy()
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            environment.pop(name, None)
        environment["ANDROID_HOME"] = str(self.sdk)
        environment["ANDROID_SDK_ROOT"] = str(self.sdk)
        environment["ANDROID_AVD_HOME"] = str(self.avd_home)
        environment["PATH"] = f"{self.sdk / 'platform-tools'}:{self.sdk / 'emulator'}:{environment.get('PATH', '')}"
        jdk = self.toolchain / "jdk" / "Contents" / "Home"
        if jdk.is_dir():
            environment.setdefault("JAVA_HOME", str(jdk))
        return environment

    def create_avd(self) -> None:
        self.avd_home.mkdir(parents=True, exist_ok=True)
        self.avd_dir = self.avd_home / f"{self.avd_name}.avd"
        if self.avd_dir.exists():
            shutil.rmtree(self.avd_dir)
        ini = self.avd_home / f"{self.avd_name}.ini"
        if ini.exists():
            ini.unlink()
        result = subprocess.run(
            [str(self.avdmanager), "create", "avd", "-n", self.avd_name, "-k", AVD_IMAGE, "-d", AVD_DEVICE, "--force"],
            input="no\n",
            text=True,
            capture_output=True,
            env=self.env(),
            timeout=180,
        )
        ensure(result.returncode == 0 and self.avd_dir.is_dir(), f"avdmanager create failed (rc={result.returncode}): {result.stdout} {result.stderr}")
        config_path = self.avd_dir / "config.ini"
        config = config_path.read_text()
        for old, new in {
            "disk.dataPartition.size=800M": "disk.dataPartition.size=6G",
            "hw.ramSize=1536M": "hw.ramSize=3072",
            "hw.keyboard=no": "hw.keyboard=yes",
            "vm.heapSize=228M": "vm.heapSize=512M",
        }.items():
            config = config.replace(old, new)
        config_path.write_text(config)

    def start(self) -> Adb:
        command = [
            str(self.emulator),
            "-avd",
            self.avd_name,
            "-no-window",
            "-no-snapshot",
            "-gpu",
            "swiftshader_indirect",
            "-no-audio",
            "-no-boot-anim",
            "-no-metrics",
            "-no-snapshot-save",
            "-wipe-data",
            "-port",
            str(self.console_port),
        ]
        self.log_handle = open(self.log_path, "wb")
        self.process = subprocess.Popen(
            command,
            env=self.env(),
            stdout=self.log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        adb = Adb(self.adb_path, self.serial)
        deadline = time.monotonic() + self.boot_timeout
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise SmokeError(
                    f"emulator exited early (rc={self.process.returncode}); log tail:\n{self.log_tail()}",
                )
            try:
                state = adb.get_state()
            except Exception:  # noqa: BLE001 - device not visible yet
                state = ""
            if state == "device" and adb.boot_completed():
                # Device node exists and boot completed; prepare and return.
                adb.prepare_device()
                return adb
            time.sleep(2.0)
        raise SmokeError(f"emulator did not boot within {self.boot_timeout:.0f}s; log tail:\n{self.log_tail()}")

    def log_tail(self, lines: int = 40) -> str:
        if not self.log_path.is_file():
            return "(no emulator log)"
        content = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(content[-lines:])

    def stop(self) -> None:
        adb = Adb(self.adb_path, self.serial)
        try:
            adb.run(["emu", "kill"], timeout=10, check=False)
        except Exception:  # noqa: BLE001
            pass
        if self.process is not None:
            try:
                self.process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(self.process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    self.process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(self.process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    try:
                        self.process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass
        if self.log_handle is not None:
            try:
                self.log_handle.close()
            except Exception:  # noqa: BLE001
                pass
            self.log_handle = None
        # Wait until adb no longer lists the serial.
        for _ in range(10):
            try:
                listing = adb.run(["devices"], timeout=10, check=False).stdout
            except Exception:  # noqa: BLE001
                break
            if self.serial not in listing:
                break
            time.sleep(1.0)

    def remove_avd(self) -> None:
        if self.keep_avd:
            return
        if getattr(self, "avd_dir", None) and self.avd_dir.exists():
            shutil.rmtree(self.avd_dir, ignore_errors=True)
        ini = self.avd_home / f"{self.avd_name}.ini"
        if ini.exists():
            ini.unlink()


# ---------------------------------------------------------------------------
# Flows
# ---------------------------------------------------------------------------


def harness_radio_checked(ui: UiDump, name: str) -> bool:
    """Return whether the harness radio row labelled `name` is checked."""
    match = re.search(
        r'checkable="true" checked="(true|false)"[^>]*>\s*<node[^>]*text="%s"' % re.escape(name),
        ui.raw,
    )
    ensure(match is not None, f"harness option {name!r} radio row not found in UI dump")
    return match.group(1) == "true"


def flow_with_dev_stack(ui: UiDriver, adb: Adb, seed: Seed, evidence: dict) -> None:
    # 1. Empty task list render (dev identity, default config, reverse-mapped web proxy).
    ui.wait_for_text("Tasks", timeout=25)
    ui.wait_for_text("Workspace", timeout=15)
    ui.wait_for_text("No tasks yet", timeout=25)
    ui.assert_visible(["Dev actor: actor:U7", "P9", "http://127.0.0.1:8081", "every 3s", "No tasks yet", "Auto-refresh"])
    ui.dump("01-list-empty")
    ui.screenshot("01-list-empty")
    ui.pass_step("launch + empty task list render (dev identity, default config via adb reverse)")

    # 2. Seed node heartbeat, open Create task, load nodes.
    seed.heartbeat_node()
    ui.tap_button("New task", from_top=False)
    ui.wait_for_text("Create task (P2)", timeout=20)
    create_ui = ui.assert_visible([
        "clientTaskId", "projectId", "nodeId", "Harness (required)", "codex", "claude",
        "MANAGED_WRITE", "K1", "timeline-change@1", "Goal JSON",
        "Select Codex or Claude explicitly — no default harness is applied and Create stays disabled until you choose one.",
    ])
    ensure(
        not harness_radio_checked(create_ui, "codex") and not harness_radio_checked(create_ui, "claude"),
        "no harness may be preselected on the create form",
    )
    ui.dump("02-create")
    ui.screenshot("02-create")
    ui.pass_step("create task screen render (no harness preselected; Create disabled until Codex/Claude is chosen)")

    ui.tap_button("Load nodes", from_top=False)
    ui.wait_for_text("Registered nodes in project P9:", timeout=20)
    ui.assert_visible(["N3 · codex · K1", "actions: write, read"])
    ui.dump("03-create-nodes")
    ui.screenshot("03-create-nodes")

    # Selecting a node must not auto-fill the harness: the warning and disabled
    # Create button remain until the user taps Codex or Claude explicitly.
    _, codex_node = ui.find_with_scroll(lambda node: node.text == "codex")
    pre_pick_ui = ui.dump()
    ensure(
        "Select Codex or Claude explicitly" in pre_pick_ui.raw,
        "harness warning must remain after node selection (no reportedHarness auto-fill)",
    )
    ensure(
        not harness_radio_checked(pre_pick_ui, "codex") and not harness_radio_checked(pre_pick_ui, "claude"),
        "node selection must not check a harness radio (reported codex must not auto-fill)",
    )
    ui.pass_step("Load nodes picker render (node N3 reported codex; selecting it does not set the harness)")

    ui.tap_node(codex_node)
    post_pick_ui = ui.dump()
    ensure(
        "Select Codex or Claude explicitly" not in post_pick_ui.raw,
        "harness warning must clear once Codex is explicitly selected",
    )
    ensure(
        harness_radio_checked(post_pick_ui, "codex") and not harness_radio_checked(post_pick_ui, "claude"),
        "explicit Codex tap must select only Codex (Create becomes enabled via isHarnessSelected)",
    )
    ui.pass_step("explicit harness selection (Codex) enables Create task")

    # 3. Create the task from the UI; verify banner/task id and server state.
    ui.tap_button("Create task", from_top=False)
    ui.wait_for_text("Task detail", timeout=30)
    ui.wait_for_text("Task created", timeout=15)
    created_dump = ui.dump("04-detail-queued")
    ui.screenshot("04-detail-queued")
    ui.assert_visible(["Task created", "Queued", "Task", "Goal version", "Task rev", "Goal revision (P3)", "Task controls (P4)"], ui=created_dump)
    task_match = re.search(r"task-[0-9a-f]{32}", created_dump.raw)
    command_match = re.search(r"command (cmd-[0-9a-f]{32})", created_dump.raw)
    ensure(task_match is not None, f"created task id not found in detail UI: {sorted(created_dump.texts)}")
    ensure(command_match is not None, f"START_RUN command id not found in create banner: {sorted(created_dump.texts)}")
    task_id = task_match.group(0)
    command_id = command_match.group(1)
    evidence["taskId"] = task_id
    evidence["startCommandId"] = command_id

    web_task = seed.web_task(task_id)
    ensure(web_task.get("phase") == "QUEUED" and web_task.get("goalVersion") == "1", f"server task after UI create mismatch: {web_task}")
    ensure(web_task.get("creator") == ACTOR and web_task.get("projectId") == PROJECT, f"server task identity mismatch: {web_task}")
    ensure(task_id in [item["taskId"] for item in seed.web_tasks()], "UI-created task missing from server task list")
    ui.pass_step(f"UI create task P2 -> QUEUED; server reconciled task={task_id} command={command_id}")

    # Dismiss the creation notice so later screenshots stay clean.
    dismiss = created_dump.find_text("Dismiss")
    if dismiss is not None:
        ui.tap_node(dismiss)

    # 4. Node claims START_RUN + APPLIED receipt; E3 manifest upload; refresh detail.
    claim = seed.claim_start_run(task_id, command_id)
    evidence["run1"] = claim
    manifest = seed.store_manifest(claim["runId"], "1", 111, "sha256:p0-ui-smoke")
    evidence["manifest"] = {
        "manifestId": manifest.get("manifestId"),
        "manifestDigest": manifest.get("manifestDigest"),
        "goalVersion": manifest.get("goalVersion"),
        "runId": manifest.get("runId"),
    }
    ui.tap_desc("Refresh task")
    ui.wait_for_text("Running", timeout=25)
    running_dump = ui.dump("05-detail-running")
    ui.screenshot("05-detail-running")
    ui.assert_visible(
        ["Running", "The node is working on the current run. Approvals appear here when action is needed.", task_id, claim["runId"], "Run epoch", "1"],
        ui=running_dump,
    )
    ui.pass_step(f"detail refresh after node claim -> RUNNING run={claim['runId']} epoch={claim['epoch']}")

    # 5. Q6 context audit summaries (real E3 upload; newest-first, summary-only).
    ui.find_with_scroll(lambda n: n.text == "Context & audit (Q6)", from_top=False, max_swipes=12)
    ui.scroll_down_content()  # bring the section subtitle / summary card into view
    ui.wait_for_text("Context-manifest audit summaries", timeout=10)
    # The manual Refresh task reloads Q6; if it raced the E3 upload (or the
    # summary is not visible yet), use the section Refresh button and wait.
    q6_ready = False
    current = ui.dump()
    if current.find_text("1 manifest record · newest first") is not None:
        q6_ready = True
    for _ in range(3):
        if q6_ready:
            break
        ui.tap_button("Refresh", from_top=False)
        try:
            ui.wait_for_text("1 manifest record · newest first", timeout=12)
            q6_ready = True
        except SmokeError:
            time.sleep(1.0)
    ensure(q6_ready, "Q6 audit summary did not render '1 manifest record · newest first'")
    ui.dump("06-detail-q6")
    ui.screenshot("06-detail-q6")
    q6_texts, _, q6_raw = ui.collect_while_scrolling(from_top=False, max_swipes=10)
    expected_q6 = [
        "Context & audit (Q6)",
        "Context-manifest audit summaries",
        "1 manifest record · newest first",
        "goal v1",
        "111 tokens (heuristic)",
        "android-ui-smoke-renderer 1.0.0",
        "included 2 · omitted 1 · summary sources 1",
        "sha256:p0-ui-smoke",
        manifest["manifestId"],
        manifest["manifestDigest"],
    ]
    missing_q6 = [text for text in expected_q6 if text not in q6_texts]
    ensure(not missing_q6, f"Q6 audit summary texts missing: {missing_q6}; visible: {sorted(q6_texts)}")
    forbidden_raw = ["goal:web/index.html", "constraint:allow", "history:1", "summary:1", "sha256:goal", "sha256:summary", "session-cookie", "Bearer"]
    leaked = [token for token in forbidden_raw if token in q6_raw]
    ensure(not leaked, f"Q6 UI hierarchy leaked raw evidence/secret tokens: {leaked}")
    ui.pass_step(
        f"Q6 audit render: 1 manifest newest-first, manifest={manifest['manifestId']}, token=111, renderer=android-ui-smoke-renderer 1.0.0, raw refs absent",
    )

    # 6. P4 STEER_RUN render: queued (never delivered yet) -> APPLIED delivery ->
    #    local empty-send validation; stops/cancels remain available throughout.
    steer_task = seed.web_task(task_id)
    steer_rev = steer_task["rev"]
    steer_instruction = "focus on the failing test"
    steer_accepted = seed.send_steer(task_id, steer_rev, claim["runId"], claim["epoch"], steer_instruction)
    steer_command_id = steer_accepted["commandId"]
    evidence["steer"] = {"commandId": steer_command_id, "instruction": steer_instruction, "taskRev": steer_rev}
    ui.tap_desc("Refresh task")
    time.sleep(1.0)
    ui.scroll_to_top()
    ui.wait_for_text("Running", timeout=20)
    ui.find_with_scroll(lambda n: n.text == "Steer active turn (soft)", from_top=False, max_swipes=14)
    ui.scroll_down_content()
    ui.wait_for_text("Steer queued — not delivered yet", timeout=12)
    ui.dump("07-steer-pending")
    ui.screenshot("07-steer-pending")
    pending_visible = ui.dump()
    ui.assert_visible(["Steer active turn (soft)", "Steer queued — not delivered yet"], ui=pending_visible)
    pending_texts, _, _ = ui.collect_while_scrolling(from_top=False, max_swipes=10)
    pending_joined = "\n".join(sorted(pending_texts))
    for needle in [
        "Soft guidance for the active turn only.",
        "F10: steers arriving after the turn ended or changed are rejected",
        f"Steer queued — command {steer_command_id} is PENDING; awaiting node delivery. It is NOT delivered yet.",
        f"Steer command {steer_command_id} is PENDING — awaiting node confirmation; steer input is disabled until a terminal steer receipt. Request stop / Cancel run remain available.",
        f"Latest steer instruction: {steer_instruction}",
        "Send steer",
        "Clear",
        "Request stop",
        "Cancel run",
    ]:
        ensure(needle in pending_joined, f"pending steer render missing {needle!r}; visible: {sorted(pending_texts)}")
    steer_after_queue = seed.web_task(task_id)
    ensure(steer_after_queue.get("phase") == "RUNNING" and steer_after_queue.get("rev") == steer_rev, f"pending steer changed task state: {steer_after_queue}")
    ui.pass_step(f"P4 steer PENDING render: command={steer_command_id} queued not delivered; input disabled; stop/cancel still available")

    seed.claim_and_receipt_command(task_id, claim["runId"], claim["epoch"], steer_command_id, "APPLIED", "delivered to active turn")
    ui.tap_desc("Refresh task")
    time.sleep(1.0)
    ui.scroll_to_top()
    ui.wait_for_text("Running", timeout=20)
    ui.find_with_scroll(lambda n: n.text == "Steer active turn (soft)", from_top=False, max_swipes=14)
    ui.scroll_down_content()
    ui.wait_for_text("Steer delivered — node APPLIED receipt", timeout=12)
    ui.dump("08-steer-delivered")
    ui.screenshot("08-steer-delivered")
    delivered_visible = ui.dump()
    ui.assert_visible(["Steer active turn (soft)", "Steer delivered — node APPLIED receipt", f"Latest steer instruction: {steer_instruction}"], ui=delivered_visible)
    delivered_texts, _, _ = ui.collect_while_scrolling(from_top=False, max_swipes=10)
    delivered_joined = "\n".join(sorted(delivered_texts))
    for needle in [
        f"Steer delivered — command {steer_command_id} APPLIED",
        "reason: delivered to active turn",
        "not goal approval or execution proof",
        f"Latest steer instruction: {steer_instruction}",
        "Active turn (RUNNING) — steer is available as soft guidance. Request stop / Cancel run remain available independently.",
        "Send steer",
        "Clear",
    ]:
        ensure(needle in delivered_joined, f"delivered steer render missing {needle!r}; visible: {sorted(delivered_texts)}")
    # Empty send is rejected locally (no POST) and shown inline in the Steer card.
    ui.scroll_to_top()
    ui.find_with_scroll(lambda n: n.text == "Steer active turn (soft)", from_top=False, max_swipes=14)
    ui.scroll_down_content()
    ui.tap_button("Send steer", from_top=False)
    ui.wait_for_text("Enter a non-empty steer instruction; whitespace-only instructions are not sent.", timeout=12)
    ui.dump("09-steer-validation")
    ui.screenshot("09-steer-validation")
    ui.assert_visible(
        [
            "Enter a non-empty steer instruction; whitespace-only instructions are not sent.",
            "Send steer",
            "Clear",
            "Steer instruction (soft guidance)",
            "0 / 4000",
        ],
    )
    steer_after_validation = seed.web_task(task_id)
    ensure(
        steer_after_validation.get("phase") == "RUNNING"
        and steer_after_validation.get("rev") == steer_rev
        and steer_after_validation["latestControlCommand"]["status"] == "APPLIED"
        and steer_after_validation["latestControlCommand"]["commandId"] == steer_command_id,
        f"empty steer validation must not send a command: {steer_after_validation}",
    )
    # Dismiss the queued steer banner now that the Steer card shows the APPLIED outcome.
    ui.scroll_to_top()
    dismiss_steer = ui.dump().find_text("Dismiss")
    if dismiss_steer is not None:
        ui.tap_node(dismiss_steer)
    ui.pass_step(
        f"P4 steer APPLIED render + empty validation: command={steer_command_id} delivered (reason shown, task unchanged); empty send rejected locally",
    )

    # 7. HOLD -> HOLDING -> Revise goal (P3) editor render (prefilled snapshot/goal).
    hold = seed.hold_task(task_id)
    evidence["hold"] = hold
    ui.tap_desc("Refresh task")
    time.sleep(1.0)
    ui.scroll_to_top()
    ui.wait_for_text("Holding", timeout=25)
    ui.tap_button("Revise goal (P3)", from_top=False)
    ui.wait_for_text("Task snapshot", timeout=20)
    editor_dump = ui.dump("10-revise-goal")
    ui.screenshot("10-revise-goal")
    ui.assert_visible(
        [
            "Revise goal (P3)",
            "Task snapshot",
            "Expected task rev",
            "Parent goal version",
            "Reason (required)",
            f"rev {hold['rev']} · goal v1",
        ],
        ui=editor_dump,
    )
    editor_texts, _, _ = ui.collect_while_scrolling(from_top=False, max_swipes=10)
    for expected in ["Revised goal (full replacement JSON)", "Effect of P3", "Reset to current goal", "Sample goal", "Format JSON"]:
        ensure(expected in editor_texts, f"P3 editor missing {expected!r}; visible: {sorted(editor_texts)}")
    ui.pass_step(f"P3 editor render from HOLDING: prefilled rev={hold['rev']} parentGoalVersion=1 goal=v1 required reason")
    ui.press_back()
    ui.wait_for_text("Task detail", timeout=15)

    # 8. Back to list: task card with HOLDING phase and no pending approvals.
    ui.press_back()
    ui.wait_for_text("Tasks", timeout=15)
    ui.wait_for_text("Holding", timeout=15)
    list_dump = ui.dump("11-list-holding")
    ui.screenshot("11-list-holding")
    ui.assert_visible(
        [task_id, "Holding", "No pending approvals", f"goal v1 · rev {hold['rev']}", f"run {claim['runId']} · creator {ACTOR}"],
        ui=list_dump,
    )
    ui.pass_step(f"task list render after hold: task={task_id} Holding rev={hold['rev']} run={claim['runId']}")

    # 9. Approval workspace preview (A1): bounded advisory summary/files, collapsed
    #    bounded diff, and unchanged decision buttons. The approval is opened on
    #    the real coordinator for the HOLDING task, moving it to WAITING_DECISION.
    ui.tap_button(task_id, from_top=False)
    ui.wait_for_text("Task detail", timeout=15)
    ui.wait_for_text("Holding", timeout=15)
    preview_payload = seed.workspace_preview_object("W0")
    approval = seed.open_correction_approval(task_id, claim["runId"], claim["epoch"], preview_payload)
    evidence["preview"] = {
        "approvalId": approval.get("approvalId"),
        "workspaceRev": "W0",
        "previewDigest": preview_payload["previewDigest"],
        "files": 3,
    }
    ui.tap_desc("Refresh task")
    time.sleep(1.0)
    ui.scroll_to_top()
    ui.wait_for_text("Waiting decision", timeout=20)
    _, preview_header = ui.find_with_scroll(lambda n: n.text == "Workspace preview (advisory)", from_top=False, max_swipes=22)
    ensure(preview_header.text == "Workspace preview (advisory)", "Workspace preview section header not found")
    ui.find_with_scroll(lambda n: n.text == "Changed files (3)", from_top=False, max_swipes=8)
    ui.dump("12-preview")
    ui.screenshot("12-preview")
    # Re-anchor at the preview card header before collecting: the takeover card
    # above pushes the preview down, so a relative scroll from "Changed files"
    # can leave the advisory sentence above the viewport.
    ui.scroll_to_top()
    ui.find_with_scroll(lambda n: n.text == "Workspace preview (advisory)", from_top=False, max_swipes=25)
    preview_texts, _, preview_raw = ui.collect_while_scrolling(from_top=False, max_swipes=12)
    preview_joined = "\n".join(sorted(preview_texts))
    for needle in [
        "Advisory only: this workspace preview is UI/audit information, not execution proof or approval.",
        "schema v1",
        "redactions: 1",
        "1 warning file(s)",
        "Workspace rev",
        "W0",
        "Preview digest",
        preview_payload["previewDigest"],
        "Generated at",
        "File count",
        "Additions",
        "Deletions",
        "Redactions",
        "Preview notices",
        "1 credential-like value(s) were redacted in diff excerpts by the node.",
        "1 protected file(s), 1 outsideAllow file(s)",
        "Changed files (3)",
        "web/index.html",
        "ac/store.py",
        "assets/report.bin",
        "Binary file — no diff excerpt displayed.",
        "No diff excerpt available (truncated by the node).",
        "Show diff excerpt (+12 / -4)",
        "Approve correction",
        "Replan",
        "Request revision",
        "Cancel",
    ]:
        ensure(needle in preview_joined, f"approval preview render missing {needle!r}; visible: {sorted(preview_texts)}")
    ensure("New timeline" not in preview_joined, "diff excerpt must stay collapsed until Show diff excerpt is tapped")
    for leaked in ["session-cookie", "Bearer", "cookie=", "authorization:"]:
        ensure(leaked not in preview_raw, f"approval preview UI leaked {leaked!r}")
    # Expand the bounded diff excerpt and verify it renders literally (no HTML interpretation).
    ui.scroll_to_top()
    ui.find_with_scroll(lambda n: n.text == "Show diff excerpt (+12 / -4)", from_top=False, max_swipes=22)
    ui.tap_button("Show diff excerpt (+12 / -4)", from_top=False)
    ui.wait_for_text("New timeline", exact=False, timeout=12)
    diff_dump = ui.dump("13-preview-diff")
    ui.screenshot("13-preview-diff")
    ensure(any("New timeline" in text for text in diff_dump.texts), f"expanded diff text missing; visible: {sorted(diff_dump.texts)}")
    ensure(any("-<title>Old</title>" in text for text in diff_dump.texts), f"expanded diff should show old title literally; visible: {sorted(diff_dump.texts)}")
    ensure("Hide diff excerpt (+12 / -4)" in diff_dump.texts, f"expanded toggle label missing; visible: {sorted(diff_dump.texts)}")
    ui.pass_step(
        f"approval preview render: A1 approval={approval['approvalId']} summary/files/notices/binary+flagged rows; bounded diff expanded literally; decision buttons unchanged",
    )
    ui.press_back()
    ui.wait_for_text("Tasks", timeout=15)
    ui.wait_for_text("Waiting decision", timeout=15)
    ui.wait_for_text("Action needed: 1 pending CORRECTION", timeout=15)
    ui.pass_step("task list render after preview approval: Waiting decision + Action needed: 1 pending CORRECTION")

    # 10. Settings render + Save & apply.
    ui.tap_desc("Settings")
    ui.wait_for_text("Connection & identity", timeout=15)
    settings_dump = ui.dump("14-settings")
    ui.assert_visible(["Settings", "Connection & identity", "Identity mode", "Dev actor", "Endpoints", "http://127.0.0.1:8081", "P9"], ui=settings_dump)
    ui.screenshot("14-settings")
    ui.find_with_scroll(lambda n: n.text == "Save & apply" and n.center[1] > 300, from_top=False)
    ui.tap_button("Save & apply", from_top=False)
    time.sleep(2.0)
    ui.scroll_to_top()
    ui.wait_for_text("Configuration applied", timeout=20)
    ui.wait_for_text("Saved and applied: http://127.0.0.1:8081 (Dev actor).", timeout=10)
    saved_dump = ui.dump("15-settings-saved")
    ui.screenshot("15-settings-saved")
    ui.assert_visible(["Configuration applied", "Saved and applied: http://127.0.0.1:8081 (Dev actor)."], ui=saved_dump)
    ui.pass_step("settings render + Save & apply confirmation (dev actor, base URL, project)")
    ui.press_back()
    ui.wait_for_text("Tasks", timeout=15)
    ui.wait_for_text("Waiting decision", timeout=15)
    ui.screenshot("16-list-final")


def flow_without_dev_stack(ui: UiDriver, adb: Adb) -> None:
    ui.wait_for_text("Tasks", timeout=25)
    ui.wait_for_text("Workspace", timeout=15)
    ui.wait_for_text("Could not load tasks", timeout=25)
    ui.assert_visible(["Dev actor: actor:U7", "http://127.0.0.1:8081", "Could not load tasks", "Could not connect to the web client or edge. Is it running and reachable? — Check connectivity to the web client/edge and retry. Auto-refresh will retry while the screen is open.", "Retry"])
    ui.dump("01-list-no-stack")
    ui.screenshot("01-list-no-stack")
    ui.pass_step("launch without dev stack -> explicit connection error + Retry (no crash)")

    ui.tap_desc("Settings")
    ui.wait_for_text("Connection & identity", timeout=15)
    ui.assert_visible(["Settings", "Connection & identity", "Identity mode", "Dev actor", "Endpoints"])
    ui.dump("02-settings")
    ui.screenshot("02-settings")
    ui.pass_step("settings render without dev stack")


# ---------------------------------------------------------------------------
# Main orchestration
# ---------------------------------------------------------------------------


def write_summary(artifacts: Path, passed: list[str], evidence: dict, error: str | None = None) -> None:
    lines = ["==> headless emulator UI smoke", f"status: {'FAILED' if error else 'PASSED'}", f"checks: {len(passed)}"]
    for line in passed:
        lines.append(f"PASS ui {line}")
    if error:
        lines.append(f"FAIL: {error}")
    (artifacts / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (artifacts / "evidence.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")


def run(args: argparse.Namespace) -> int:
    toolchain = live.toolchain_dir()
    sdk = toolchain / "sdk"
    avd_home = toolchain / "avd"
    adb_path = sdk / "platform-tools" / "adb"
    emulator_path = sdk / "emulator" / "emulator"
    avdmanager_path = sdk / "cmdline-tools" / "latest" / "bin" / "avdmanager"
    image_dir = sdk / IMAGE_DIR_REL
    artifacts: Path = args.evidence_dir
    if artifacts.exists():
        shutil.rmtree(artifacts)
    artifacts.mkdir(parents=True, exist_ok=True)

    apk = args.apk
    passed: list[str] = []
    evidence: dict = {
        "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "host": {"platform": sys.platform, "machine": os.uname().machine},
        "apk": None,
        "devStack": not args.skip_dev_stack,
        "artifactsDir": str(artifacts),
        "cleanup": {},
    }
    stack: live.LiveStack | None = None
    stack_work_dir: Path | None = None
    emulator: Emulator | None = None
    adb: Adb | None = None
    adb_was_running = tcp_port_open(5037)
    exit_code = 0
    error_message: str | None = None
    try:
        # Preflight: fail with an explicit blocker if toolchain/emulator is missing.
        ensure(apk.is_file(), f"debug APK not found at {apk}; run scripts/build.sh assembleDebug first")
        ensure(adb_path.is_file(), f"adb not found at {adb_path}; run scripts/setup-toolchain.sh")
        ensure(avdmanager_path.is_file(), f"avdmanager not found at {avdmanager_path}; run scripts/setup-toolchain.sh")
        ensure(emulator_path.is_file(), f"Android emulator not installed at {emulator_path}; run scripts/setup-toolchain.sh --with-emulator")
        ensure(image_dir.is_dir(), f"system image {AVD_IMAGE} not installed at {image_dir}; run scripts/setup-toolchain.sh --with-emulator")
        ensure(os.uname().machine == "arm64", f"this smoke uses an arm64-v8a image and requires Apple Silicon (host: {os.uname().machine})")
        probe_env = os.environ.copy()
        probe_env.update({"ANDROID_HOME": str(sdk), "ANDROID_SDK_ROOT": str(sdk), "ANDROID_AVD_HOME": str(avd_home)})
        for proxy_name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            probe_env.pop(proxy_name, None)
        accel = subprocess.run([str(emulator_path), "-accel-check"], capture_output=True, text=True, timeout=30, env=probe_env)
        evidence["emulatorAccelCheck"] = (accel.stdout + accel.stderr).strip()
        evidence["emulatorVersion"] = subprocess.run([str(emulator_path), "-version"], capture_output=True, text=True, timeout=30, env=probe_env).stdout.splitlines()[:2]
        evidence["apk"] = {
            "path": str(apk),
            "bytes": apk.stat().st_size,
            "sha256": subprocess.run(["shasum", "-a", "256", str(apk)], capture_output=True, text=True, timeout=30).stdout.split()[0],
        }

        console_port = args.console_port or pick_console_port()
        evidence["consolePort"] = console_port
        evidence["serial"] = f"emulator-{console_port}"

        if not args.skip_dev_stack:
            stack_work_dir = Path(tempfile.mkdtemp(prefix="ac-ui-smoke-stack-"))
            coordinator_port = live.find_free_port()
            web_port = live.find_free_port()
            while web_port == coordinator_port:
                web_port = live.find_free_port()
            stack = live.LiveStack(stack_work_dir, coordinator_port, web_port)
            stack.start()
            evidence["devStackInfo"] = {"web": stack.base_url, "coordinator": stack.coordinator_url, "webPort": web_port}
            print(f"==> disposable dev stack: web={stack.base_url} coordinator={stack.coordinator_url}", flush=True)
            seed = Seed(stack)
            evidence["webIdentity"] = seed.web_identity()
        else:
            seed = None

        emulator = Emulator(toolchain, args.avd_name, artifacts, console_port, args.boot_timeout, args.keep_avd)
        print(f"==> creating AVD {args.avd_name} ({AVD_IMAGE}) under {avd_home}", flush=True)
        emulator.create_avd()
        print(f"==> booting headless emulator on port {console_port} (-no-window -gpu swiftshader_indirect)", flush=True)
        boot_started = time.monotonic()
        adb = emulator.start()
        evidence["bootSeconds"] = round(time.monotonic() - boot_started, 1)
        print(f"==> booted {adb.serial} in {evidence['bootSeconds']}s", flush=True)

        # Device + boot evidence.
        evidence["device"] = {
            "serial": adb.serial,
            "release": adb.shell("getprop ro.build.version.release").strip(),
            "sdk": adb.shell("getprop ro.build.version.sdk").strip(),
            "model": adb.shell("getprop ro.product.model").strip(),
            "fingerprint": adb.shell("getprop ro.build.fingerprint").strip(),
            "screen": adb.shell("wm size").strip(),
            "density": adb.shell("wm density").strip(),
            "bootCompleted": adb.shell("getprop sys.boot_completed").strip(),
            "bootAnim": adb.shell("getprop init.svc.bootanim").strip(),
        }

        if stack is not None:
            adb.reverse(8081, stack.web_port)
            evidence["adbReverse"] = adb.run(["reverse", "--list"]).stdout.strip()
            print(f"==> adb reverse tcp:8081 -> host web port {stack.web_port}", flush=True)

        print(f"==> installing {apk.name}", flush=True)
        evidence["installOutput"] = adb.install(apk)
        adb.logcat(clear=True)
        adb.logcat(buffer="crash", clear=True)
        print("==> launching MainActivity", flush=True)
        evidence["launchOutput"] = adb.launch()
        time.sleep(3.0)
        pid = adb.pid()
        ensure(bool(pid), "app process is not running after launch (pidof empty)")
        evidence["pidAfterLaunch"] = pid
        activity = adb.shell("dumpsys activity activities | grep -E 'topResumedActivity|mResumedActivity' | head -3", check=False)
        focus = adb.shell("dumpsys window | grep -E 'mCurrentFocus|mFocusedApp' | head -3", check=False)
        ensure(PKG in activity and "MainActivity" in activity, f"MainActivity is not the resumed activity after launch: {activity.strip()}")
        ensure(PKG in focus, f"app window is not focused after launch: {focus.strip()}")
        evidence["activityAfterLaunch"] = activity.strip()
        evidence["focusAfterLaunch"] = focus.strip()

        ui = UiDriver(adb, artifacts, passed)
        if seed is not None:
            flow_with_dev_stack(ui, adb, seed, evidence)
        else:
            flow_without_dev_stack(ui, adb)

        # Final process/activity/crash checks.
        time.sleep(1.0)
        final_pid = adb.pid()
        ensure(final_pid != "" and final_pid == pid, f"app process died or restarted during smoke (pid {pid} -> {final_pid or 'none'})")
        activity_final = adb.shell("dumpsys activity activities | grep -E 'topResumedActivity|mResumedActivity' | head -3", check=False)
        focus_final = adb.shell("dumpsys window | grep -E 'mCurrentFocus|mFocusedApp' | head -3", check=False)
        ensure(PKG in activity_final and "MainActivity" in activity_final, f"MainActivity is not resumed at end of smoke: {activity_final.strip()}")
        ensure(PKG in focus_final, f"app window not focused at end of smoke: {focus_final.strip()}")

        crash_buffer = adb.logcat(buffer="crash")
        logcat = adb.logcat()
        (artifacts / "crash-buffer.txt").write_text(crash_buffer, encoding="utf-8")
        (artifacts / "logcat.txt").write_text(logcat, encoding="utf-8")
        (artifacts / "activity.txt").write_text(
            "== launch ==\n" + evidence["launchOutput"] + "\n== activity ==\n" + evidence["activityAfterLaunch"] + "\n== focus ==\n" + evidence["focusAfterLaunch"] + "\n== final activity ==\n" + activity_final + "\n== final focus ==\n" + focus_final + "\n",
            encoding="utf-8",
        )
        (artifacts / "device.txt").write_text(json.dumps(evidence["device"], indent=2) + "\n", encoding="utf-8")
        ensure(PKG not in crash_buffer and "FATAL EXCEPTION" not in crash_buffer, f"app crash recorded in crash buffer: {crash_buffer[:600]}")
        ensure("FATAL EXCEPTION" not in logcat and f"Process: {PKG}" not in logcat and f"ANR in {PKG}" not in logcat, "fatal/ANR lines found in logcat")
        evidence["pidFinal"] = final_pid
        evidence["activityFinal"] = activity_final.strip()
        evidence["focusFinal"] = focus_final.strip()
        evidence["crashBufferLines"] = len([line for line in crash_buffer.splitlines() if line.strip()])
        ui.pass_step("final checks: pid alive, MainActivity resumed/focused, empty crash buffer, no FATAL/ANR in logcat")
        evidence["screenshots"] = sorted(path.name for path in artifacts.glob("screen-*.png"))
        evidence["uiDumps"] = sorted(path.name for path in artifacts.glob("ui-*.xml"))
        evidence["finishedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        evidence["checks"] = len(passed)

        ensure(len(passed) >= (PASS_THRESHOLD if not args.skip_dev_stack else 3), f"expected at least {PASS_THRESHOLD if not args.skip_dev_stack else 3} PASS checks, got {len(passed)}")
        write_summary(artifacts, passed, evidence)
        print(f"==> headless emulator UI smoke passed ({len(passed)} checks)", flush=True)
    except Exception as error:  # noqa: BLE001 - report exact blocker, clean up below
        error_message = str(error)
        exit_code = 1
        evidence["error"] = error_message
        evidence["checks"] = len(passed)
        if adb is not None:
            try:
                raw = adb.run(["exec-out", "cat", "/sdcard/window.xml"], timeout=15, check=False).stdout
                (artifacts / "failure-ui.xml").write_text(raw, encoding="utf-8")
            except Exception:  # noqa: BLE001
                pass
            try:
                data = subprocess.run([adb.adb_path, "-s", adb.serial, "exec-out", "screencap", "-p"], capture_output=True, timeout=30).stdout
                if data.startswith(b"\x89PNG"):
                    (artifacts / "failure.png").write_bytes(data)
            except Exception:  # noqa: BLE001
                pass
            try:
                (artifacts / "failure-logcat.txt").write_text(adb.logcat(), encoding="utf-8")
            except Exception:  # noqa: BLE001
                pass
        write_summary(artifacts, passed, evidence, error=error_message)
        print(f"FAIL: {error_message}", file=sys.stderr, flush=True)
    finally:
        # Cleanup: emulator -> dev stack -> adb server -> AVD / temp dirs.
        if emulator is not None:
            emulator.stop()
        if stack is not None:
            try:
                for name in ("coordinator", "web"):
                    source = stack_work_dir / f"{name}.log" if stack_work_dir else None
                    if source and source.is_file():
                        shutil.copyfile(source, artifacts / f"devstack-{name}.log")
            except Exception:  # noqa: BLE001
                pass
            stack.stop()
        if not adb_was_running:
            try:
                subprocess.run([str(adb_path), "kill-server"], capture_output=True, timeout=15)
            except Exception:  # noqa: BLE001
                pass
        if emulator is not None:
            try:
                emulator.remove_avd()
                evidence["cleanup"]["avdRemoved"] = not args.keep_avd
            except Exception:  # noqa: BLE001
                evidence["cleanup"]["avdRemoved"] = False
        if stack_work_dir is not None:
            if args.keep_logs or exit_code != 0:
                evidence["cleanup"]["stackWorkDir"] = str(stack_work_dir)
            else:
                shutil.rmtree(stack_work_dir, ignore_errors=True)
                evidence["cleanup"]["stackWorkDir"] = "removed"
        # Re-write summary/evidence with cleanup details.
        try:
            write_summary(artifacts, passed, evidence, error=error_message)
        except Exception:  # noqa: BLE001
            pass
        print(f"==> evidence: {artifacts}", flush=True)
        if args.keep_avd:
            print(f"==> AVD kept: {avd_home / (args.avd_name + '.avd')}", flush=True)
        if args.keep_logs and stack_work_dir is not None:
            print(f"==> dev-stack logs kept: {stack_work_dir}", flush=True)
    return exit_code


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apk", type=Path, default=ANDROID_DIR / "app/build/outputs/apk/debug/app-debug.apk", help="debug APK to install (default: app/build/outputs/apk/debug/app-debug.apk)")
    parser.add_argument("--avd-name", default=DEFAULT_AVD_NAME, help=f"temporary AVD name (default: {DEFAULT_AVD_NAME})")
    parser.add_argument("--evidence-dir", type=Path, default=DEFAULT_EVIDENCE_DIR, help=f"artifact directory (default: {DEFAULT_EVIDENCE_DIR})")
    parser.add_argument("--console-port", type=int, default=None, help="emulator console port (default: first free even port in 5554..5619)")
    parser.add_argument("--boot-timeout", type=float, default=300.0, help="boot timeout in seconds (default: 300)")
    parser.add_argument("--skip-dev-stack", action="store_true", help="do not start the dev stack; smoke launch/error-state + Settings only")
    parser.add_argument("--keep-avd", action="store_true", help="keep the temporary AVD under the toolchain dir for debugging")
    parser.add_argument("--keep-logs", action="store_true", help="keep the temporary dev-stack directory/logs for debugging")
    args = parser.parse_args()
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
