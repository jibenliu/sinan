"""Configuration, constants, demo assets and CLI parsing for the demo launcher."""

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

HOST = "127.0.0.1"
COORDINATOR_PORT = 8080
DEFAULT_WEB_PORT = 8081
HARNESS_CHOICES = ("codex", "claude")
DEFAULT_NODE_ID = "N3"
DEFAULT_CAPABILITY_REF = "K1"
DEFAULT_PROJECT_ID = "P9"
DEFAULT_HOST_PORT = 8787
HOST_ID = "host-demo"
HOST_LABEL = "Local demo"
HOST_DATA_DIR_NAME = "host"
HOST_PROFILE_NAME = "project-profile.json"
HOST_TOKEN_NAME = "host.token"
DEMO_PROFILE_REL = Path("examples/demo/project-profile.json")
DEMO_ACCEPTANCE_REF = "AC01"
DEMO_SOURCE_REL = Path("examples/demo/repo")
DEMO_PACK_REL = Path("examples/demo/ac01.json")
DEFAULT_STATE_REL = Path(".agentconsistency/demo")
STATE_MARKER_NAME = ".demo-state.json"
STATE_MARKER_SCHEMA = "agentconsistency-demo-state/v1"
COORDINATOR_DB_NAME = "coordinator.sqlite3"
NODE_STORE_NAME = "node.sqlite3"
WORKSPACES_DIR_NAME = "workspaces"
LOGS_DIR_NAME = "logs"
DEFAULT_OUTPUT_REL = Path(".artifacts/output")
REQUIRED_REPO_FILES = (
    Path("services/coordinator/api/__init__.py"),
    Path("clients/web/server/__init__.py"),
    Path("node/runner/__init__.py"),
    DEMO_PACK_REL,
)


def _coordinator_port() -> int:
    """Resolve the coordinator port through the public facade when available.

    ``scripts.run_demo`` historically exposed ``COORDINATOR_PORT`` as a mutable
    module attribute (tests and local tooling override it before calling
    ``main``). The implementation now lives in this module, so honour an
    override on the facade at call time while keeping the default constant.
    """

    for module_name in ("scripts.run_demo", "run_demo"):
        module = sys.modules.get(module_name)
        if module is None:
            continue
        value = getattr(module, "COORDINATOR_PORT", None)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return COORDINATOR_PORT
SOURCE_REQUIRED_ASSERTION_KINDS = frozenset(
    {
        "file_contains",
        "file_not_contains",
        "file_sha256",
        "file_not_modified",
        # file_exists may intentionally name a file the task must create (e.g.
        # demo AC02 index.html); it is allowed to be absent from the source.
    }
)
STARTUP_TIMEOUT = 60.0
RUNNER_REGISTRATION_TIMEOUT = 6.0
HTTP_TIMEOUT = 1.0
ADD_PROJECT_TIMEOUT = 30.0
STOP_GRACE_SECONDS = 6.0
KILL_GRACE_SECONDS = 3.0
PORT_RELEASE_TIMEOUT = 10.0
POLL_SECONDS = 0.25

Which = Callable[[str], str | None]
PortChecker = Callable[[str, int], bool]
ReadinessCheck = Callable[[], bool]


class DemoError(Exception):
    """Base class for expected launcher failures."""


class ConfigError(DemoError):
    """Invalid arguments, repository layout, demo assets or state directory."""


class StartupError(DemoError):
    """A child process or readiness check failed during startup."""


# ---------------------------------------------------------------------------
# Repository, demo assets and state directory
# ---------------------------------------------------------------------------


def _utc_now() -> str:
    value = datetime.now(timezone.utc)
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def locate_repo_root(start: Path | None = None) -> Path:
    """Locate the repository root by walking up from the script location."""

    origin = Path(__file__).resolve().parent if start is None else Path(start)
    origin = origin.resolve()
    if origin.is_file():
        origin = origin.parent
    for candidate in (origin, *origin.parents):
        if all((candidate / rel).is_file() for rel in REQUIRED_REPO_FILES):
            return candidate
    expected = ", ".join(rel.as_posix() for rel in REQUIRED_REPO_FILES)
    raise ConfigError(
        f"could not locate the Sinan (AgentConsistency) repository root from {origin}; "
        f"expected {expected}"
    )


@dataclass(frozen=True)
class DemoAssets:
    source: Path
    assertion_pack: Path
    assertion_ids: tuple[str, ...]


def validate_demo_assets(repo_root: Path) -> DemoAssets:
    """Validate the demo source repository and AC01 assertion pack."""

    repo_root = repo_root.resolve()
    missing = [
        rel.as_posix()
        for rel in REQUIRED_REPO_FILES
        if not (repo_root / rel).is_file()
    ]
    source = repo_root / DEMO_SOURCE_REL
    if not source.is_dir():
        missing.append(DEMO_SOURCE_REL.as_posix() + "/")
    if missing:
        raise ConfigError(
            "repository is missing required demo files: " + ", ".join(missing)
        )
    pack_path = repo_root / DEMO_PACK_REL
    try:
        data = json.loads(pack_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ConfigError(
            f"invalid demo assertion pack {DEMO_PACK_REL.as_posix()}: {error}"
        ) from error
    if not isinstance(data, dict):
        raise ConfigError(
            f"invalid demo assertion pack {DEMO_PACK_REL.as_posix()}: "
            "expected a JSON object"
        )
    acceptance_id = data.get("acceptanceId")
    if acceptance_id != DEMO_ACCEPTANCE_REF:
        raise ConfigError(
            f"invalid demo assertion pack {DEMO_PACK_REL.as_posix()}: "
            f"acceptanceId must be {DEMO_ACCEPTANCE_REF!r} to match the browser "
            f"sample goal, got {acceptance_id!r}"
        )
    raw_assertions = data.get("assertions")
    if not isinstance(raw_assertions, list) or not raw_assertions:
        raise ConfigError(
            f"invalid demo assertion pack {DEMO_PACK_REL.as_posix()}: "
            "assertions must be a non-empty array"
        )
    source_resolved = source.resolve()
    assertion_ids: list[str] = []
    for index, raw in enumerate(raw_assertions):
        where = f"assertions[{index}]"
        if not isinstance(raw, dict):
            raise ConfigError(
                f"invalid demo assertion pack {DEMO_PACK_REL.as_posix()}: "
                f"{where} must be an object"
            )
        assertion_id = raw.get("assertionId")
        kind = raw.get("kind")
        if not isinstance(assertion_id, str) or not assertion_id.strip():
            raise ConfigError(
                f"invalid demo assertion pack {DEMO_PACK_REL.as_posix()}: "
                f"{where}.assertionId is required"
            )
        if not isinstance(kind, str) or not kind.strip():
            raise ConfigError(
                f"invalid demo assertion pack {DEMO_PACK_REL.as_posix()}: "
                f"{where}.kind is required"
            )
        path_value = raw.get("path")
        if path_value is not None:
            if not isinstance(path_value, str) or not path_value.strip():
                raise ConfigError(
                    f"invalid demo assertion pack {DEMO_PACK_REL.as_posix()}: "
                    f"{where}.path must be a non-empty relative path"
                )
            relative = Path(path_value)
            if relative.is_absolute() or ".." in relative.parts:
                raise ConfigError(
                    f"invalid demo assertion pack {DEMO_PACK_REL.as_posix()}: "
                    f"{where}.path must stay inside {DEMO_SOURCE_REL.as_posix()}: "
                    f"{path_value!r}"
                )
            target = (source_resolved / relative).resolve()
            if not _is_relative_to(target, source_resolved):
                raise ConfigError(
                    f"invalid demo assertion pack {DEMO_PACK_REL.as_posix()}: "
                    f"{where}.path escapes {DEMO_SOURCE_REL.as_posix()}: "
                    f"{path_value!r}"
                )
            if (
                kind in SOURCE_REQUIRED_ASSERTION_KINDS
                and not target.is_file()
            ):
                raise ConfigError(
                    f"invalid demo assertion pack {DEMO_PACK_REL.as_posix()}: "
                    f"{where}.path does not exist in "
                    f"{DEMO_SOURCE_REL.as_posix()}: {path_value!r}"
                )
        assertion_ids.append(assertion_id)
    if not any(
        assertion_id.split("-", 1)[0] == DEMO_ACCEPTANCE_REF
        for assertion_id in assertion_ids
    ):
        raise ConfigError(
            f"invalid demo assertion pack {DEMO_PACK_REL.as_posix()}: "
            f"no assertion matches {DEMO_ACCEPTANCE_REF}"
        )
    return DemoAssets(
        source=source_resolved,
        assertion_pack=pack_path.resolve(),
        assertion_ids=tuple(assertion_ids),
    )



def _format_command(command: Sequence[str]) -> str:
    return " ".join(shlex.quote(part) for part in command)


@dataclass(frozen=True)
class DemoConfig:
    repo_root: Path
    state_dir: Path
    state_dir_is_default: bool
    output_dir: Path
    web_port: int
    host_port: int
    harness: str | None
    project_id: str
    runner_enabled: bool
    reset: bool
    check_only: bool
    source: Path
    assertion_pack: Path
    assertion_ids: tuple[str, ...]
    coordinator_url: str
    web_url: str
    uv_path: str | None
    python_path: str

    @property
    def coordinator_db(self) -> Path:
        return self.state_dir / COORDINATOR_DB_NAME

    @property
    def node_store(self) -> Path:
        return self.state_dir / NODE_STORE_NAME

    @property
    def workspaces_dir(self) -> Path:
        return self.state_dir / WORKSPACES_DIR_NAME

    @property
    def host_data_dir(self) -> Path:
        return self.state_dir / HOST_DATA_DIR_NAME

    @property
    def host_token_file(self) -> Path:
        return self.host_data_dir / HOST_TOKEN_NAME

    @property
    def host_profile_path(self) -> Path:
        return self.state_dir / HOST_PROFILE_NAME

    @property
    def host_admin_url(self) -> str:
        return f"http://{HOST}:{self.host_port}"

    @property
    def logs_dir(self) -> Path:
        return self.state_dir / LOGS_DIR_NAME

    @property
    def marker_path(self) -> Path:
        return self.state_dir / STATE_MARKER_NAME


def _port_number(value: str) -> int:
    try:
        port = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            "port must be an integer between 1 and 65535"
        ) from error
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError(
            "port must be an integer between 1 and 65535"
        )
    return port


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run_demo.py",
        description=(
            "Start the local Sinan demo (formerly AgentConsistency): coordinator in explicit "
            "dev identity mode, web client, and node runner."
        ),
    )
    parser.add_argument(
        "--harness",
        choices=HARNESS_CHOICES,
        default=None,
        help=(
            "Node runner harness: 'codex' or 'claude'. Required unless "
            "--no-runner is passed; there is no implicit default."
        ),
    )
    parser.add_argument(
        "--port",
        type=_port_number,
        default=DEFAULT_WEB_PORT,
        metavar="N",
        help=(
            f"Web client port (default: {DEFAULT_WEB_PORT}). The coordinator "
            f"uses fixed port {_coordinator_port()}."
        ),
    )
    parser.add_argument(
        "--host-port",
        type=_port_number,
        default=DEFAULT_HOST_PORT,
        metavar="N",
        help=(
            f"Loopback port for the generic local Host Admin API "
            f"(default: {DEFAULT_HOST_PORT})."
        ),
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help=(
            "Remove only the launcher's own demo state before starting. "
            "Never touches state outside the demo state directory."
        ),
    )
    parser.add_argument(
        "--project-id",
        default=DEFAULT_PROJECT_ID,
        metavar="ID",
        help=(
            f"Project id used by the node runner and node directory "
            f"(default: {DEFAULT_PROJECT_ID}; set the same Project value in "
            "the browser form)."
        ),
    )
    parser.add_argument(
        "--state-dir",
        default=None,
        metavar="PATH",
        help=(
            "Demo state directory (default: "
            f"<repo>/{DEFAULT_STATE_REL.as_posix()})."
        ),
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        metavar="PATH",
        help=(
            "Directory for accepted task outputs (default: "
            f"<repo>/{DEFAULT_OUTPUT_REL.as_posix()}). Accepted tasks are "
            "mirrored to <output-dir>/<task-id>/ with latest/latest.json."
        ),
    )
    parser.add_argument(
        "--no-runner",
        action="store_true",
        help=(
            "Start the coordinator and web client only; no node runner and "
            "no Codex/Claude CLI required."
        ),
    )
    parser.add_argument(
        "--dry-run",
        "--check",
        dest="check_only",
        action="store_true",
        help=(
            "Validate paths, config, prerequisites and ports, print the plan, "
            "and exit without starting processes, writing state or deleting "
            "anything."
        ),
    )
    return parser


def build_config(
    args: argparse.Namespace,
    *,
    repo_root: Path | None = None,
    cwd: Path | None = None,
    which: Which = shutil.which,
) -> DemoConfig:
    from .state import (
        assert_safe_output_dir,
        assert_safe_state_dir,
        inspect_state_dir,
        resolve_output_dir,
        resolve_state_dir,
    )

    root = (
        locate_repo_root()
        if repo_root is None
        else Path(repo_root).resolve()
    )
    assets = validate_demo_assets(root)
    port = int(args.port)
    coordinator_port = _coordinator_port()
    if not 1 <= port <= 65535:
        raise ConfigError("--port must be between 1 and 65535")
    if port == coordinator_port:
        raise ConfigError(
            f"--port {port} conflicts with the coordinator's fixed port "
            f"{coordinator_port}; choose another web port"
        )
    host_port = int(getattr(args, "host_port", DEFAULT_HOST_PORT))
    if not 1 <= host_port <= 65535:
        raise ConfigError("--host-port must be between 1 and 65535")
    if host_port in {coordinator_port, port}:
        raise ConfigError(
            f"--host-port {host_port} conflicts with the coordinator or web port"
        )
    runner_enabled = not bool(getattr(args, "no_runner", False))
    raw_harness = getattr(args, "harness", None)
    harness: str | None = None
    if isinstance(raw_harness, str) and raw_harness.strip():
        harness = raw_harness.strip()
    if harness is not None and harness not in HARNESS_CHOICES:
        raise ConfigError(
            f"unsupported harness {harness!r}; expected one of "
            f"{', '.join(HARNESS_CHOICES)}"
        )
    if runner_enabled and harness is None:
        raise ConfigError(
            "--harness is required when the node runner is enabled; pass "
            "--harness codex or --harness claude, or pass --no-runner to "
            "start the coordinator and web client only"
        )
    project_id = str(getattr(args, "project_id", DEFAULT_PROJECT_ID)).strip()
    if not project_id:
        raise ConfigError("--project-id must not be empty")
    cwd_path = Path.cwd() if cwd is None else Path(cwd)
    state_dir, is_default = resolve_state_dir(
        getattr(args, "state_dir", None),
        root,
        cwd=cwd_path,
    )
    assert_safe_state_dir(state_dir, root, cwd=cwd_path)
    # Enforce ownership/adoption rules at config time so both --check and a
    # real run fail before any reset or launch can happen.
    inspect_state_dir(state_dir, root, is_default)
    output_dir = resolve_output_dir(
        getattr(args, "output_dir", None),
        root,
        cwd=cwd_path,
    )
    assert_safe_output_dir(
        output_dir,
        root,
        source=assets.source,
        state_dir=state_dir,
    )
    return DemoConfig(
        repo_root=root,
        state_dir=state_dir,
        state_dir_is_default=is_default,
        output_dir=output_dir,
        web_port=port,
        host_port=host_port,
        harness=harness,
        project_id=project_id,
        runner_enabled=runner_enabled,
        reset=bool(getattr(args, "reset", False)),
        check_only=bool(getattr(args, "check_only", False)),
        source=assets.source,
        assertion_pack=assets.assertion_pack,
        assertion_ids=assets.assertion_ids,
        coordinator_url=f"http://{HOST}:{_coordinator_port()}",
        web_url=f"http://{HOST}:{port}",
        uv_path=which("uv"),
        python_path=sys.executable,
    )


# ---------------------------------------------------------------------------
# Preflight checks
# ---------------------------------------------------------------------------
