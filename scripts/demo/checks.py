"""Preflight environment checks and check-mode reporting for the demo."""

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

from .config import (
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
    _coordinator_port,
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
from .state import (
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
from .processes import (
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


def port_is_free(host: str, port: int, *, timeout: float = 0.5) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.settimeout(timeout)
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    detail: str
    required: bool = True

    @property
    def status(self) -> str:
        if self.ok:
            return "ok"
        return "fail" if self.required else "warn"


def collect_checks(
    config: DemoConfig,
    *,
    which: Which = shutil.which,
    port_checker: PortChecker = port_is_free,
) -> list[CheckResult]:
    checks: list[CheckResult] = []
    if config.uv_path:
        checks.append(
            CheckResult(
                "uv",
                True,
                f"{config.uv_path} (child processes run via 'uv run python')",
            )
        )
    else:
        checks.append(
            CheckResult(
                "uv",
                False,
                "not found on PATH; child processes will use "
                f"{config.python_path} instead",
                required=False,
            )
        )
    if not config.runner_enabled:
        checks.append(
            CheckResult(
                "harness CLI",
                True,
                "not checked (--no-runner)",
            )
        )
    else:
        harness = config.harness
        if not harness:
            checks.append(
                CheckResult(
                    "harness CLI",
                    False,
                    "missing harness; pass --harness codex or "
                    "--harness claude",
                )
            )
        elif (executable := which(harness)):
            checks.append(
                CheckResult(
                    f"harness CLI ({harness})",
                    True,
                    executable,
                )
            )
        else:
            hint = (
                "install the Codex CLI"
                if harness == "codex"
                else "install the Claude Code CLI"
            )
            checks.append(
                CheckResult(
                    f"harness CLI ({harness})",
                    False,
                    f"{harness} not found on PATH; {hint} or pass "
                    "--no-runner",
                )
            )
    info = inspect_state_dir(
        config.state_dir,
        config.repo_root,
        config.state_dir_is_default,
    )
    if not info.exists:
        detail = f"{config.state_dir} (does not exist; will be created)"
    elif info.owned:
        origin = "default location" if info.is_default else "demo marker"
        detail = f"{config.state_dir} (reusable demo state, owned via {origin})"
    else:
        detail = f"{config.state_dir} (empty; will be adopted)"
    if config.reset:
        if not info.exists:
            detail += "; --reset: nothing to remove"
        elif config.check_only:
            detail += "; --reset: would remove it before launch"
        else:
            detail += "; --reset: will be removed before launch"
    checks.append(CheckResult("state dir", True, detail))
    coordinator_port = _coordinator_port()
    coordinator_free = port_checker(HOST, coordinator_port)
    checks.append(
        CheckResult(
            f"coordinator port {coordinator_port}",
            coordinator_free,
            "free"
            if coordinator_free
            else "already in use; stop the existing coordinator or demo instance",
        )
    )
    web_free = port_checker(HOST, config.web_port)
    checks.append(
        CheckResult(
            f"web port {config.web_port}",
            web_free,
            "free"
            if web_free
            else "already in use; stop the existing web client or pass --port",
        )
    )
    if config.runner_enabled:
        host_free = port_checker(HOST, config.host_port)
        checks.append(
            CheckResult(
                f"local Host Admin port {config.host_port}",
                host_free,
                "free"
                if host_free
                else "already in use; stop the existing Host or pass --host-port",
            )
        )
    return checks



def _state_dir_summary(config: DemoConfig, info: StateInfo) -> str:
    kind = "default" if config.state_dir_is_default else "custom"
    if not info.exists:
        return f"{config.state_dir} ({kind}; does not exist yet)"
    ownership = "owned" if info.owned else "empty"
    return f"{config.state_dir} ({kind}; {ownership})"


def run_check(
    config: DemoConfig,
    *,
    which: Which = shutil.which,
    port_checker: PortChecker = port_is_free,
) -> int:
    """Print the validated plan and environment checks without side effects."""

    info = inspect_state_dir(
        config.state_dir,
        config.repo_root,
        config.state_dir_is_default,
    )
    print("Sinan demo - check mode")
    print("No processes will be started, no state written, nothing deleted.")
    print("")
    print("Configuration")
    print(f"  repo root:      {config.repo_root}")
    print(
        f"  coordinator:    {config.coordinator_url} "
        "(services.coordinator.api, AC_IDENTITY_MODE=dev)"
    )
    print(f"  web client:     {config.web_url} (clients.web.server)")
    if config.runner_enabled:
        print(
            f"  local Host:     {config.host_admin_url} (node.host run, "
            f"hostId {HOST_ID})"
        )
        print(
            f"  demo project:   {config.project_id} worker node "
            f"{DEFAULT_NODE_ID}, capability {DEFAULT_CAPABILITY_REF}, "
            f"harness {config.harness}"
        )
        print(f"  demo source:    {DEMO_SOURCE_REL.as_posix()}")
        print(
            f"  assertion pack: {DEMO_PACK_REL.as_posix()} "
            f"({len(config.assertion_ids)} assertion(s): "
            f"{', '.join(config.assertion_ids)})"
        )
        print(f"  output dir:     {config.output_dir}")
    else:
        print("  local Host:     disabled (--no-runner)")
    print(f"  state dir:      {_state_dir_summary(config, info)}")
    print(f"  logs:           {config.logs_dir}")
    if config.reset:
        print(f"  reset:          requested for {config.state_dir}")
    print("")
    print("Planned commands (not executed)")
    for spec in build_process_specs(config):
        print(f"  {spec.name}: {_format_command(spec.command)}")
    print("")
    print("Checks")
    checks = collect_checks(config, which=which, port_checker=port_checker)
    for check in checks:
        print(f"  [{check.status}] {check.name}: {check.detail}")
    failed = [check for check in checks if check.required and not check.ok]
    print("")
    if failed:
        print(f"Check failed: {len(failed)} required check(s) did not pass.")
        return 1
    print("Checks passed.")
    if config.runner_enabled:
        print(
            "Start the demo with "
            f"'uv run python scripts/run_demo.py --harness {config.harness}' "
            f"(or python3 scripts/run_demo.py --harness {config.harness}); "
            f"then open {config.web_url}."
        )
    else:
        print(
            "Start the browser-only demo with "
            "'uv run python scripts/run_demo.py --no-runner'."
        )
    return 0
