#!/usr/bin/env python3
"""One-command local Sinan demo launcher (formerly AgentConsistency).

Starts the coordinator in explicit dev identity mode, the browser client and
the node runner against the demo source repository and assertion pack. The
launcher only uses the Python standard library and only manages its own demo
state directory.

See ``examples/demo/README.md`` for the workflow.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence, TextIO
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener

if __package__ in (None, ""):
    _REPO_ROOT = Path(__file__).resolve().parents[1]
    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))


_DIRECT_OPENER = build_opener(ProxyHandler({}))


from scripts.demo.config import (
    ADD_PROJECT_TIMEOUT,
    COORDINATOR_DB_NAME,
    COORDINATOR_PORT,
    ConfigError,
    DEFAULT_CAPABILITY_REF,
    DEFAULT_HOST_PORT,
    DEFAULT_NODE_ID,
    DEFAULT_OUTPUT_REL,
    DEFAULT_PROJECT_ID,
    DEFAULT_STATE_REL,
    DEFAULT_WEB_PORT,
    DEMO_ACCEPTANCE_REF,
    DEMO_PACK_REL,
    DEMO_PROFILE_REL,
    DEMO_SOURCE_REL,
    DemoAssets,
    DemoConfig,
    DemoError,
    HARNESS_CHOICES,
    HOST,
    HOST_DATA_DIR_NAME,
    HOST_ID,
    HOST_LABEL,
    HOST_PROFILE_NAME,
    HOST_TOKEN_NAME,
    HTTP_TIMEOUT,
    KILL_GRACE_SECONDS,
    LOGS_DIR_NAME,
    NODE_STORE_NAME,
    POLL_SECONDS,
    PORT_RELEASE_TIMEOUT,
    PortChecker,
    REQUIRED_REPO_FILES,
    RUNNER_REGISTRATION_TIMEOUT,
    ReadinessCheck,
    SOURCE_REQUIRED_ASSERTION_KINDS,
    STARTUP_TIMEOUT,
    STATE_MARKER_NAME,
    STATE_MARKER_SCHEMA,
    STOP_GRACE_SECONDS,
    StartupError,
    WORKSPACES_DIR_NAME,
    Which,
    build_config,
    build_parser,
    locate_repo_root,
    validate_demo_assets,
    _format_command,
    _is_relative_to,
    _port_number,
    _utc_now,
)
from scripts.demo.state import (
    StateInfo,
    assert_safe_output_dir,
    assert_safe_state_dir,
    inspect_state_dir,
    prepare_state_dir,
    reset_state_dir,
    resolve_output_dir,
    resolve_state_dir,
    _ensure_directory,
    _read_state_marker,
)
from scripts.demo.processes import (
    ManagedProcess,
    ProcessSpec,
    build_process_specs,
    wait_for_ready,
    _OUTPUT_LOCK,
    _base_child_env,
    _close_reader,
    _group_alive,
    _log_tail,
    _pump_output,
    _python_command_prefix,
    _signal_group,
    _start_process,
    _tail_lines,
    _terminate_process,
)
from scripts.demo.checks import (
    CheckResult,
    collect_checks,
    port_is_free,
    run_check,
    _state_dir_summary,
)

def _http_get(url: str, timeout: float = HTTP_TIMEOUT) -> tuple[int, bytes] | None:
    try:
        with _DIRECT_OPENER.open(url, timeout=timeout) as response:
            return int(response.status), response.read()
    except HTTPError as error:
        try:
            body = error.read()
        except Exception:
            body = b""
        return int(error.code), body
    except (URLError, OSError, TimeoutError, ValueError):
        return None
    except Exception:
        # Probe failures (bad status line, reset connection) mean "not ready".
        return None


def coordinator_healthy(coordinator_url: str) -> bool:
    response = _http_get(coordinator_url.rstrip("/") + "/v1/health")
    if response is None:
        return False
    status, body = response
    if status != 200:
        return False
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False
    return isinstance(payload, dict) and payload.get("status") == "ok"


def web_ready(web_url: str) -> bool:
    response = _http_get(web_url.rstrip("/") + "/")
    if response is None:
        return False
    status, body = response
    # Accept the renamed brand and the historical AgentConsistency title/fixture
    # text (examples/demo keeps the literal "Hello from AgentConsistency").
    return status == 200 and (b"Sinan" in body or b"AgentConsistency" in body)


def host_ready(config: DemoConfig) -> bool:
    response = _http_get(config.host_admin_url.rstrip("/") + "/v1/health")
    if response is None or response[0] != 200:
        return False
    try:
        payload = json.loads(response[1].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False
    return isinstance(payload, dict) and payload.get("ok") is True


def add_demo_project(config: DemoConfig) -> dict[str, Any]:
    """Register the demo project through the Host Admin API (not node CLI)."""

    try:
        token = config.host_token_file.read_text(encoding="utf-8").strip()
    except OSError as error:
        raise StartupError(
            f"cannot read Host Admin token {config.host_token_file}: {error}"
        ) from error
    if not token:
        raise StartupError(f"Host Admin token file is empty: {config.host_token_file}")
    payload = {
        "path": str(config.source),
        "profilePath": str(config.host_profile_path),
        "projectId": config.project_id,
        "displayName": "Demo page",
        "nodeId": DEFAULT_NODE_ID,
    }
    request = Request(
        config.host_admin_url.rstrip("/") + "/v1/projects",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
    )
    try:
        with _DIRECT_OPENER.open(request, timeout=ADD_PROJECT_TIMEOUT) as response:
            raw = response.read()
    except HTTPError as error:
        try:
            body = error.read().decode("utf-8", errors="replace")
        finally:
            error.close()
        raise StartupError(
            f"Host rejected demo project registration (HTTP {error.code}): {body}"
        ) from error
    except (URLError, OSError, TimeoutError) as error:
        raise StartupError(f"cannot reach the local Host Admin API: {error}") from error
    try:
        result = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise StartupError("local Host returned an invalid project response") from error
    project = result.get("project") if isinstance(result, dict) else None
    if not isinstance(project, dict) or project.get("projectId") != config.project_id:
        raise StartupError("local Host did not register the demo project")
    return project


def _fetch_project_nodes(
    config: DemoConfig,
) -> list[dict[str, Any]] | None:
    project = quote(config.project_id, safe="")
    response = _http_get(
        f"{config.coordinator_url}/v1/projects/{project}/nodes"
    )
    if response is None or response[0] != 200:
        return None
    try:
        payload = json.loads(response[1].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    nodes = payload.get("nodes")
    if not isinstance(nodes, list):
        return None
    return [node for node in nodes if isinstance(node, dict)]


def wait_for_runner_status(
    config: DemoConfig,
    managed: ManagedProcess,
    timeout: float,
    *,
    poll: float = POLL_SECONDS,
) -> str:
    """Return a Host/worker status line; fail if the Host exits during startup."""

    deadline = time.monotonic() + timeout
    while True:
        code = managed.process.poll()
        if code is not None:
            raise StartupError(
                f"local Host exited during startup (exit code {code})\n"
                f"{_log_tail(managed.spec.log_path)}"
            )
        nodes = _fetch_project_nodes(config)
        if nodes and any(
            node.get("nodeId") == DEFAULT_NODE_ID for node in nodes
        ):
            return (
                f"running (pid {managed.process.pid}); project "
                f"{config.project_id} worker node {DEFAULT_NODE_ID} is online"
            )
        if time.monotonic() >= deadline:
            return (
                f"running (pid {managed.process.pid}); project "
                f"{config.project_id} worker node {DEFAULT_NODE_ID} is not yet "
                f"online (log: "
                f"{managed.spec.log_path})"
            )
        time.sleep(poll)


# ---------------------------------------------------------------------------
# Launcher
# ---------------------------------------------------------------------------


class DemoLauncher:
    def __init__(
        self,
        config: DemoConfig,
        *,
        which: Which = shutil.which,
        port_checker: PortChecker = port_is_free,
    ) -> None:
        self.config = config
        self.which = which
        self.port_checker = port_checker
        self.processes: dict[str, ManagedProcess] = {}
        self._specs: dict[str, ProcessSpec] = {}
        self._shutdown_done = False

    def run(self) -> int:
        exit_code = 0
        try:
            self._preflight()
            if self.config.reset:
                self._reset()
            prepare_state_dir(self.config)
            self._print_banner()
            self._start_stack()
            self._print_ready()
            self._monitor()
        except KeyboardInterrupt:
            print("\nStopping demo...", flush=True)
            exit_code = 130
        except (ConfigError, StartupError) as error:
            print(f"error: {error}", file=sys.stderr, flush=True)
            exit_code = 1
        finally:
            cleanup_ok = self._shutdown()
        if not cleanup_ok and exit_code == 0:
            exit_code = 1
        return exit_code

    def _preflight(self) -> None:
        checks = collect_checks(
            self.config,
            which=self.which,
            port_checker=self.port_checker,
        )
        failed = [
            check for check in checks if check.required and not check.ok
        ]
        if not failed:
            return
        lines = "\n".join(
            f"  - {check.name}: {check.detail}" for check in failed
        )
        raise StartupError(
            "preflight checks failed:\n"
            f"{lines}\n"
            "Run with --check for the full report."
        )

    def _reset(self) -> None:
        removed = reset_state_dir(self.config)
        if removed:
            print(
                f"reset: removed demo state at {self.config.state_dir}",
                flush=True,
            )
        else:
            print(
                f"reset: no demo state to remove at {self.config.state_dir}",
                flush=True,
            )

    def _print_banner(self) -> None:
        lines = [
            "",
            "Sinan demo",
            f"  repo:        {self.config.repo_root}",
            f"  state dir:   {self.config.state_dir}",
            f"  coordinator: {self.config.coordinator_url} "
            "(AC_IDENTITY_MODE=dev)",
            f"  web client:  {self.config.web_url}",
        ]
        if self.config.runner_enabled:
            lines.append(
                f"  local Host:  {self.config.host_admin_url} (hostId {HOST_ID})"
            )
            lines.append(
                f"  demo project: {self.config.project_id} (worker node "
                f"{DEFAULT_NODE_ID}, capability {DEFAULT_CAPABILITY_REF}, "
                f"harness {self.config.harness})"
            )
            lines.append(f"  output dir:  {self.config.output_dir}")
        else:
            lines.append("  local Host:  disabled (--no-runner)")
        lines.append(f"  logs:        {self.config.logs_dir}")
        print("\n".join(lines), flush=True)

    def _spec_for(self, name: str) -> ProcessSpec:
        if not self._specs:
            self._specs = {
                spec.name: spec for spec in build_process_specs(self.config)
            }
        try:
            return self._specs[name]
        except KeyError as error:
            raise StartupError(f"no process spec configured for {name}") from error

    def _start_process(self, name: str) -> ManagedProcess:
        managed = _start_process(self.config, self._spec_for(name))
        self.processes[name] = managed
        return managed

    def _start_stack(self) -> None:
        print("starting coordinator (AC_IDENTITY_MODE=dev)...", flush=True)
        coordinator = self._start_process("coordinator")
        wait_for_ready(
            "coordinator",
            lambda: coordinator_healthy(self.config.coordinator_url),
            coordinator,
            STARTUP_TIMEOUT,
        )
        print(
            f"coordinator ready: {self.config.coordinator_url}/v1/health",
            flush=True,
        )
        if self.config.runner_enabled:
            print("starting local Host...", flush=True)
            host = self._start_process("host")
            wait_for_ready(
                "local Host",
                lambda: host_ready(self.config),
                host,
                STARTUP_TIMEOUT,
            )
            print(
                f"local Host ready: {self.config.host_admin_url}",
                flush=True,
            )
        print("starting web client...", flush=True)
        web = self._start_process("web")
        wait_for_ready(
            "web client",
            lambda: web_ready(self.config.web_url),
            web,
            STARTUP_TIMEOUT,
        )
        print(f"web client ready: {self.config.web_url}", flush=True)
        if self.config.runner_enabled:
            project = add_demo_project(self.config)
            host = self.processes["host"]
            status = wait_for_runner_status(
                self.config,
                host,
                RUNNER_REGISTRATION_TIMEOUT,
            )
            print(
                f"demo project {project.get('displayName', self.config.project_id)}: "
                f"{status} (Host log: {host.spec.log_path})",
                flush=True,
            )
        else:
            print("local Host: disabled (--no-runner)", flush=True)

    def _print_ready(self) -> None:
        print("", flush=True)
        print("Sinan demo is ready.", flush=True)
        print(f"  Open in browser: {self.config.web_url}", flush=True)
        if self.config.runner_enabled:
            print(
                f"  The generic project switcher lists {self.config.project_id} "
                f"(worker {DEFAULT_NODE_ID}); add more project directories from "
                "the switcher's Add project dialog or with "
                "`python -m node.host project add`.",
                flush=True,
            )
            print(
                f"  Create a task -> CORRECT -> FINAL approval. Worker "
                f"{DEFAULT_NODE_ID} ({self.config.harness}) runs the model turn.",
                flush=True,
            )
            print(
                f"  Accepted outputs: {self.config.output_dir}/<task-id>/ "
                f"(latest: {self.config.output_dir}/latest)",
                flush=True,
            )
        else:
            print(
                "  Browser-only mode: tasks are not executed until a node "
                "runner is running.",
                flush=True,
            )
        print(
            "  Press Ctrl-C to stop the demo, terminate children and release "
            "ports.",
            flush=True,
        )
        print("", flush=True)

    def _monitor(self) -> None:
        while True:
            for name in ("coordinator", "web", "host"):
                managed = self.processes.get(name)
                if managed is None:
                    continue
                code = managed.process.poll()
                if code is not None:
                    raise StartupError(
                        f"{name} exited unexpectedly (exit code {code})\n"
                        f"{_log_tail(managed.spec.log_path)}"
                    )
            time.sleep(POLL_SECONDS)

    def _shutdown(self) -> bool:
        if self._shutdown_done:
            return True
        self._shutdown_done = True
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM):
                try:
                    signal.signal(sig, signal.SIG_IGN)
                except (ValueError, OSError):
                    pass
        if not self.processes:
            return True
        for name in ("host", "web", "coordinator"):
            managed = self.processes.get(name)
            if managed is None:
                continue
            alive = (
                managed.process.poll() is None
                or _group_alive(managed.process.pid)
            )
            if alive:
                print(
                    f"stopping {name} (pid {managed.process.pid})...",
                    flush=True,
                )
            _terminate_process(managed)
            _close_reader(managed)
        ports = [
            ("coordinator", HOST, COORDINATOR_PORT),
            ("web client", HOST, self.config.web_port),
        ]
        if self.config.runner_enabled:
            ports.append(("local Host", HOST, self.config.host_port))
        pending = list(ports)
        deadline = time.monotonic() + PORT_RELEASE_TIMEOUT
        while pending and time.monotonic() < deadline:
            pending = [
                (name, host, port)
                for name, host, port in pending
                if not self.port_checker(host, port)
            ]
            if pending:
                time.sleep(0.2)
        if pending:
            for name, host, port in pending:
                print(
                    f"warning: {name} port {host}:{port} is still in use",
                    file=sys.stderr,
                    flush=True,
                )
            return False
        print(
            "demo stopped; coordinator, web and Host ports released.",
            flush=True,
        )
        return True


def _install_stop_handlers() -> dict[int, Any]:
    previous: dict[int, Any] = {}
    if threading.current_thread() is not threading.main_thread():
        return previous

    def handle_stop(signum: int, frame: Any) -> None:
        raise KeyboardInterrupt

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            previous[sig] = signal.getsignal(sig)
            signal.signal(sig, handle_stop)
        except (ValueError, OSError, AttributeError):
            previous.pop(sig, None)
    return previous


def _restore_handlers(previous: Mapping[int, Any]) -> None:
    if threading.current_thread() is not threading.main_thread():
        return
    for sig, handler in previous.items():
        try:
            signal.signal(sig, handler)
        except (ValueError, OSError):
            pass


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = build_config(args)
    except ConfigError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if config.check_only:
        try:
            return run_check(config)
        except ConfigError as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
    launcher = DemoLauncher(config)
    previous = _install_stop_handlers()
    try:
        return launcher.run()
    finally:
        _restore_handlers(previous)


if __name__ == "__main__":
    sys.exit(main())
