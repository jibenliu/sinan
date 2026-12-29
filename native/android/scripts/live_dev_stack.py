#!/usr/bin/env python3
"""Live verification for the native Android client core.

Starts a disposable local dev stack (coordinator in `AC_IDENTITY_MODE=dev` +
web client proxy in dev identity mode) on free loopback ports, then runs the
opt-in JVM integration test `LiveDevStackIntegrationTest` against it through
the real `./gradlew :core:test` task.

The test seeds tasks/approvals with the real web P2/P5/A1/E2 endpoints and the
node protocol (heartbeat/pull/claim/receipt/consume), and drives the same core
that the Android app uses:

  * identity / health / node self-registration
  * PR1 project registry discovery (GET /v1/projects returns the seeded P9
    project with node counts)
  * P2 create + START_RUN + task list enrichment and detail
  * CORRECTION: CORRECT / REPLAN / REQUEST_REVISION (stale snapshot) / CANCEL
  * FINAL: ACCEPT / RETURN
  * P4 controls: REQUEST_STOP -> STOPPING -> UNSUPPORTED -> STOPPING retry ->
    APPLIED -> CANCELLED, and REQUEST_REPLAN from HOLDING
  * P3 goal revision: FORBIDDEN / stale-rev / wrong-parent conflict probes,
    revision from HOLDING and from WAITING_DECISION -> QUEUED, node-claimed
    run-2/epoch-2, pending-approval supersede, no claimed run before the claim
  * Q1 run handoff (advisory): null while QUEUED, present after the new
    START_RUN is claimed, prior-run refs/digests/approvals bounded and free of
    raw evidence; Q1 currentRunNodeId
  * P6 same-node run takeover: safe-phase gating, active-phase INVALID_TASK_STATE
    ("cancel/stop before takeover"), REV_CONFLICT / RUN_CONFLICT / EPOCH_STALE /
    KEY_REUSED / FORBIDDEN / NODE_FORBIDDEN / INVALID_REQUEST probes, 202 queued
    wording (not complete), refreshed QUEUED state (rev+1, goal unchanged, run/
    epoch/node null, approvals SUPERSEDED, latestHandoff null), exact same-node
    body/key, cached replay, node-claimed run-2/epoch+1 + handoff from the closed
    run; pending-steer case (UI guard CONTROL_IN_PROGRESS, raw server 202 expires
    the steer, new run/handoff)
  * P6 cross-node takeover (N3 -> N4, short online window): P1 node online/lastSeen
    + current-node exclusion, unknown/foreign/offline TARGET_NODE_UNAVAILABLE
    probes + local offline no-POST, targetNodeId-bearing 202 EXPORT_PENDING, Q1
    latestTakeover progress, source EXPORT_WORKSPACE claim (lease-less) /
    APPLIED record-only receipt, bundle upload (source-only) → READY with target
    START_RUN, target-only download + auth denials, target-claimed run-2/epoch+1
    → CLAIMED + handoff from the closed run, archive cleared after receipt,
    historical CLAIMED non-blocking in a safe phase; and a separate export
    REJECTED path → takeover FAILED + task BLOCKED fail-closed with no target
    START_RUN
  * E3 ContextManifest uploads + Q6 audit summaries: newest-first, summary-only
    (no raw evidence refs), pagination, run filter and 404 notice
  * approval workspace preview (A1/A2 and E2/FINAL/A2): bounded summary-only
    decode (files/flags/diff/redactions/truncation), boundFacts no-dump, and
    unchanged decision gating (REQUEST_REVISION / ACCEPT)
  * P4 STEER_RUN soft active-turn steer: 202 queued only, single in-flight,
    record-only APPLIED / REJECTED (F10 stale) / UNSUPPORTED receipts with
    nativeReceipt reasons, task phase/rev/run/epoch unchanged; FORBIDDEN /
    REV_CONFLICT / RUN_CONFLICT / EPOCH_STALE / KEY_REUSED probes; stop/cancel
    remain available while a steer is pending and a late steer receipt never
    overwrites the newer stop control
  * no optimistic approved/cancelled state; stale decisions are rejected
  * auto-refresh tick

No model turns, no external network, no repository state: everything runs in a
temporary directory that is removed on exit. The trusted-mode browser login
(Caddy + oauth2-proxy + OIDC + WebView) is NOT exercised here; it is covered by
hermetic JVM tests only (see README).

Usage:
    python3 native/android/scripts/live_dev_stack.py
    python3 native/android/scripts/live_dev_stack.py --keep-logs
"""

from __future__ import annotations

import argparse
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
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
ANDROID_DIR = REPO_ROOT / "native" / "android"
DEFAULT_TOOLCHAIN = Path.home() / ".agentconsistency-toolchains" / "android"
ACTOR = "actor:U7"
PROJECT = "P9"
NODE_ID = "N3"
CAPABILITY_REF = "K1"
# Cross-node takeover scenario: a second online P9 node (target), a foreign
# project node, and a P9 node that goes offline after the short online window.
SECOND_NODE_ID = "N4"
FOREIGN_NODE_ID = "N5"
OFFLINE_NODE_ID = "N6"
LIVE_NODE_ONLINE_WINDOW_SECONDS = 8
LIVE_TEST = "com.agentconsistency.nodeclient.core.LiveDevStackIntegrationTest"
# Direct opener: loopback services must not be intercepted by a system proxy.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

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


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def toolchain_dir() -> Path:
    configured = os.environ.get("ANDROID_TOOLCHAIN_DIR")
    if configured:
        return Path(configured).expanduser()
    return DEFAULT_TOOLCHAIN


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
    toolchain = toolchain_dir()
    jdk = toolchain / "jdk" / "Contents" / "Home"
    if jdk.is_dir():
        environment.setdefault("JAVA_HOME", str(jdk))
    sdk = toolchain / "sdk"
    if sdk.is_dir():
        environment.setdefault("ANDROID_HOME", str(sdk))
        environment.setdefault("ANDROID_SDK_ROOT", str(sdk))
    environment["PYTHONUNBUFFERED"] = "1"
    environment.update(extra or {})
    return environment


class LiveStack:
    def __init__(
        self,
        work_dir: Path,
        coordinator_port: int,
        web_port: int,
        coordinator_env: dict[str, str] | None = None,
    ):
        self.work_dir = work_dir
        self.coordinator_port = coordinator_port
        self.web_port = web_port
        self.coordinator_env = dict(coordinator_env or {})
        self.processes: list[tuple[str, subprocess.Popen[bytes], object]] = []
        self.coordinator_url = f"http://127.0.0.1:{coordinator_port}"
        self.base_url = f"http://127.0.0.1:{web_port}"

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
                    **self.coordinator_env,
                }
            ),
        )
        wait_http(f"{self.coordinator_url}/v1/health", timeout=25, label="coordinator")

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
        wait_http(f"{self.base_url}/healthz", timeout=25, label="web client")
        wait_http(f"{self.base_url}/identity", timeout=10, label="web identity")

    def stop(self) -> None:
        for _name, process, log in reversed(self.processes):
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


def run_live_test(stack: LiveStack, timeout: float) -> list[str]:
    gradlew = ANDROID_DIR / "gradlew"
    check(gradlew.is_file(), f"Gradle wrapper not found at {gradlew}")
    if not os.access(gradlew, os.X_OK):
        check(False, f"Gradle wrapper is not executable: {gradlew} (run chmod +x)")

    properties = {
        "AC_ANDROID_LIVE_BASE_URL": stack.base_url,
        "AC_ANDROID_LIVE_COORDINATOR_URL": stack.coordinator_url,
        "AC_ANDROID_LIVE_PROJECT": PROJECT,
        "AC_ANDROID_LIVE_ACTOR": ACTOR,
        "AC_ANDROID_LIVE_NODE_ID": NODE_ID,
        "AC_ANDROID_LIVE_CAPABILITY_REF": CAPABILITY_REF,
        "AC_ANDROID_LIVE_TARGET_NODE_ID": SECOND_NODE_ID,
        "AC_ANDROID_LIVE_FOREIGN_NODE_ID": FOREIGN_NODE_ID,
        "AC_ANDROID_LIVE_OFFLINE_NODE_ID": OFFLINE_NODE_ID,
        "AC_ANDROID_LIVE_NODE_ONLINE_WINDOW_SECONDS": str(LIVE_NODE_ONLINE_WINDOW_SECONDS),
    }
    command = [
        str(gradlew),
        ":core:test",
        "--tests",
        LIVE_TEST,
        "--rerun",
        "--console=plain",
        *[f"-P{name}={value}" for name, value in properties.items()],
    ]
    environment = child_environment(properties)
    print(f"==> {' '.join(command[:5])} ...")
    process = subprocess.Popen(
        command,
        cwd=str(ANDROID_DIR),
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    lines: list[str] = []
    deadline = time.monotonic() + timeout
    try:
        while True:
            if time.monotonic() > deadline:
                process.kill()
                raise VerificationError(f"live test did not finish within {timeout:.0f}s")
            line = process.stdout.readline() if process.stdout else ""
            if line:
                stripped = line.rstrip("\n")
                lines.append(stripped)
                normalized = stripped.strip()
                if (
                    normalized.startswith("PASS live")
                    or "FAILED" in normalized
                    or normalized.startswith("BUILD ")
                    or "liveDevStackScenario" in normalized
                ):
                    print(stripped)
            elif process.poll() is not None:
                break
            else:
                time.sleep(0.05)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
    leftover = process.stdout.read() if process.stdout else ""
    if leftover:
        for line in leftover.splitlines():
            lines.append(line)
            normalized = line.strip()
            if normalized.startswith("PASS live") or "FAILED" in normalized or normalized.startswith("BUILD "):
                print(line)

    passed = [line.strip() for line in lines if line.strip().startswith("PASS live")]
    build_ok = any("BUILD SUCCESSFUL" in line for line in lines)
    test_ok = any("liveDevStackScenario" in line and "PASSED" in line for line in lines)
    if process.returncode != 0 or not build_ok or not test_ok:
        raise VerificationError(
            "live test failed\n"
            f"exit code: {process.returncode}\n"
            "--- gradle output tail ---\n"
            + "\n".join(lines[-60:])
            + "\n--- coordinator log tail ---\n"
            + stack.tail("coordinator")
            + "\n--- web log tail ---\n"
            + stack.tail("web")
        )
    check(len(passed) >= 24, f"expected at least 24 PASS lines from the live scenario, got {len(passed)}")
    return passed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--coordinator-port", type=int, default=None, help="loopback port for the coordinator (default: random free port)")
    parser.add_argument("--web-port", type=int, default=None, help="loopback port for the web client (default: random free port)")
    parser.add_argument("--timeout", type=float, default=420.0, help="timeout in seconds for the Gradle live test (default: 420)")
    parser.add_argument("--keep-logs", action="store_true", help="keep the temporary stack directory and logs")
    args = parser.parse_args()

    work_dir = Path(tempfile.mkdtemp(prefix="ac-android-live-"))
    coordinator_port = args.coordinator_port or find_free_port()
    web_port = args.web_port or find_free_port()
    while web_port == coordinator_port:
        web_port = find_free_port()
    stack = LiveStack(
        work_dir,
        coordinator_port,
        web_port,
        coordinator_env={"AC_NODE_ONLINE_WINDOW_SECONDS": str(LIVE_NODE_ONLINE_WINDOW_SECONDS)},
    )
    exit_code = 0
    try:
        print(f"==> starting disposable dev stack in {work_dir}")
        stack.start()
        print(f"    coordinator={stack.coordinator_url} web={stack.base_url}")
        passed = run_live_test(stack, args.timeout)
        print(f"==> live dev-stack verification passed ({len(passed)} checks)")
        for line in passed:
            print(f"    {line}")
    except VerificationError as error:
        print(f"FAIL: {error}", file=sys.stderr)
        exit_code = 1
    finally:
        stack.stop()
        if args.keep_logs or exit_code != 0:
            print(f"    logs and coordinator DB kept at {work_dir}")
        else:
            shutil.rmtree(work_dir, ignore_errors=True)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
