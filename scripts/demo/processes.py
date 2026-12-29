"""Managed child processes, process specs and readiness waiting for the demo."""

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


_OUTPUT_LOCK = threading.Lock()


@dataclass(frozen=True)
class ProcessSpec:
    name: str
    command: tuple[str, ...]
    env: Mapping[str, str]
    log_path: Path


def _python_command_prefix(config: DemoConfig) -> list[str]:
    if config.uv_path:
        return [config.uv_path, "run", "python", "-u"]
    return [config.python_path, "-u"]


def _base_child_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    return env


def build_process_specs(config: DemoConfig) -> list[ProcessSpec]:
    prefix = _python_command_prefix(config)
    coordinator_env = _base_child_env()
    coordinator_env.update(
        {
            "AC_IDENTITY_MODE": "dev",
            "AC_COORDINATOR_DB": str(config.coordinator_db),
            # Explicitly disable device scope and pairing binding so a shell
            # that exported them cannot break the local dev-identity demo.
            "AC_ENFORCE_DEVICE_SCOPE": "0",
            "AC_ENFORCE_PAIRING_IDENTITY": "0",
        }
    )
    coordinator_env.setdefault("AC_LOG_LEVEL", "INFO")
    web_command = prefix + [
        "-m",
        "clients.web.server",
        "--host",
        HOST,
        "--port",
        str(config.web_port),
        "--coordinator",
        config.coordinator_url,
    ]
    if config.runner_enabled:
        web_command += [
            "--host-bridge",
            config.host_admin_url,
            "--host-bridge-token-file",
            str(config.host_token_file),
        ]
    specs = [
        ProcessSpec(
            name="coordinator",
            command=tuple(prefix + ["-m", "services.coordinator.api"]),
            env=coordinator_env,
            log_path=config.logs_dir / "coordinator.log",
        ),
        ProcessSpec(
            name="web",
            command=tuple(web_command),
            env=_base_child_env(),
            log_path=config.logs_dir / "web.log",
        ),
    ]
    if not config.runner_enabled:
        return specs
    if not config.harness:
        raise ConfigError(
            "--harness is required when the node runner is enabled; pass "
            "--harness codex or --harness claude"
        )
    if config.harness not in HARNESS_CHOICES:
        raise ConfigError(
            f"unsupported harness {config.harness!r}; expected one of "
            f"{', '.join(HARNESS_CHOICES)}"
        )
    host_command = prefix + [
        "-m",
        "node.host",
        "run",
        "--coordinator",
        config.coordinator_url,
        "--data-dir",
        str(config.host_data_dir),
        "--host-id",
        HOST_ID,
        "--host-label",
        HOST_LABEL,
        "--port",
        str(config.host_port),
        "--capability-ref",
        DEFAULT_CAPABILITY_REF,
        "--harness",
        config.harness,
    ]
    if config.harness == "codex":
        host_command += [
            "--codex-approval-policy",
            "never",
            "--codex-sandbox",
            "workspace-write",
        ]
    elif config.harness == "claude":
        host_command += [
            "--claude-permission-mode",
            "acceptEdits",
        ]
    specs.append(
        ProcessSpec(
            name="host",
            command=tuple(host_command),
            env=_base_child_env(),
            log_path=config.logs_dir / "host.log",
        )
    )
    return specs


# ---------------------------------------------------------------------------
# HTTP readiness probes
# ---------------------------------------------------------------------------




@dataclass
class ManagedProcess:
    spec: ProcessSpec
    process: subprocess.Popen[str]
    log_file: TextIO
    reader: threading.Thread | None = None

    @property
    def name(self) -> str:
        return self.spec.name


def _tail_lines(path: Path, count: int = 20) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return [line for line in text.splitlines() if line.strip()][-count:]


def _log_tail(path: Path, count: int = 15) -> str:
    lines = _tail_lines(path, count)
    if not lines:
        return f"(no output captured; log: {path})"
    return f"last lines of {path}:\n  " + "\n  ".join(lines)


def _pump_output(managed: ManagedProcess) -> None:
    stream = managed.process.stdout
    if stream is None:
        return
    try:
        for raw_line in stream:
            line = raw_line.rstrip("\r\n")
            with _OUTPUT_LOCK:
                try:
                    print(f"[{managed.name}] {line}", flush=True)
                except (BrokenPipeError, OSError):
                    pass
                try:
                    managed.log_file.write(line + "\n")
                    managed.log_file.flush()
                except (ValueError, OSError):
                    pass
    except (ValueError, OSError):
        pass
    finally:
        try:
            stream.close()
        except (ValueError, OSError):
            pass


def _start_process(config: DemoConfig, spec: ProcessSpec) -> ManagedProcess:
    _ensure_directory(spec.log_path.parent, "demo log dir")
    try:
        log_file = spec.log_path.open("w", encoding="utf-8")
    except OSError as error:
        raise StartupError(
            f"cannot open log file {spec.log_path}: {error}"
        ) from error
    log_file.write(
        f"# {spec.name}: {_format_command(spec.command)}\n"
        f"# cwd: {config.repo_root}\n"
    )
    log_file.flush()
    kwargs: dict[str, Any] = {
        "cwd": str(config.repo_root),
        "env": dict(spec.env),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
    }
    if os.name == "posix":
        kwargs["start_new_session"] = True
    try:
        process = subprocess.Popen(list(spec.command), **kwargs)
    except OSError as error:
        log_file.write(f"# failed to start: {error}\n")
        log_file.close()
        raise StartupError(
            f"failed to start {spec.name}: {error}"
        ) from error
    managed = ManagedProcess(spec=spec, process=process, log_file=log_file)
    reader = threading.Thread(
        target=_pump_output,
        args=(managed,),
        name=f"demo-log-{spec.name}",
        daemon=True,
    )
    managed.reader = reader
    reader.start()
    return managed


def _group_alive(pgid: int) -> bool:
    if os.name != "posix":
        return False
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _signal_group(pgid: int, sig: int) -> None:
    if os.name != "posix":
        return
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _terminate_process(managed: ManagedProcess) -> None:
    """Terminate a child and every process in its POSIX process group."""

    process = managed.process
    if os.name != "posix":
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=STOP_GRACE_SECONDS)
            except subprocess.TimeoutExpired:
                process.kill()
                try:
                    process.wait(timeout=KILL_GRACE_SECONDS)
                except subprocess.TimeoutExpired:
                    pass
        return
    pgid = process.pid
    _signal_group(pgid, signal.SIGTERM)
    deadline = time.monotonic() + STOP_GRACE_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None and not _group_alive(pgid):
            break
        time.sleep(0.1)
    if process.poll() is None or _group_alive(pgid):
        _signal_group(pgid, signal.SIGKILL)
        deadline = time.monotonic() + KILL_GRACE_SECONDS
        while time.monotonic() < deadline:
            if process.poll() is not None and not _group_alive(pgid):
                break
            time.sleep(0.1)
    try:
        process.wait(timeout=KILL_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        pass


def _close_reader(managed: ManagedProcess) -> None:
    if managed.reader is not None:
        managed.reader.join(timeout=2.0)
    try:
        managed.log_file.close()
    except (ValueError, OSError):
        pass



def wait_for_ready(
    name: str,
    check: ReadinessCheck,
    managed: ManagedProcess,
    timeout: float,
    *,
    poll: float = POLL_SECONDS,
) -> None:
    deadline = time.monotonic() + timeout
    while True:
        if check():
            return
        code = managed.process.poll()
        if code is not None:
            raise StartupError(
                f"{name} exited before becoming ready (exit code {code})\n"
                f"{_log_tail(managed.spec.log_path)}"
            )
        if time.monotonic() >= deadline:
            raise StartupError(
                f"timed out after {timeout:.0f}s waiting for {name} to "
                f"become ready\n{_log_tail(managed.spec.log_path)}"
            )
        time.sleep(poll)
