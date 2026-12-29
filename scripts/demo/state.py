"""Demo state directory ownership, inspection, preparation and reset."""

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


def resolve_state_dir(
    raw: str | None,
    repo_root: Path,
    *,
    cwd: Path | None = None,
) -> tuple[Path, bool]:
    """Resolve the demo state directory and whether it is the default path."""

    repo_root = repo_root.resolve()
    default_path = (repo_root / DEFAULT_STATE_REL).resolve()
    if raw is None:
        candidate = repo_root / DEFAULT_STATE_REL
    else:
        if not str(raw).strip():
            raise ConfigError("--state-dir must not be empty")
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            base = Path.cwd() if cwd is None else Path(cwd)
            candidate = base / candidate
    if candidate.is_symlink():
        raise ConfigError(
            f"refusing to use a symlink as the demo state dir: {candidate}"
        )
    resolved = candidate.resolve()
    return resolved, resolved == default_path


def assert_safe_state_dir(
    state_dir: Path,
    repo_root: Path,
    *,
    cwd: Path | None = None,
) -> None:
    """Refuse state directories whose removal could hit user/repository data."""

    state_dir = state_dir.resolve()
    repo_root = repo_root.resolve()
    cwd_path = (Path.cwd() if cwd is None else Path(cwd)).resolve()
    home = Path.home().resolve()
    if state_dir == Path(state_dir.anchor):
        raise ConfigError(
            f"refusing to use the filesystem root as the demo state dir: "
            f"{state_dir}"
        )
    protected: tuple[tuple[str, Path], ...] = (
        ("repository root", repo_root),
        ("home directory", home),
        ("current working directory", cwd_path),
    )
    for label, protected_path in protected:
        if state_dir == protected_path or _is_relative_to(
            protected_path,
            state_dir,
        ):
            raise ConfigError(
                f"refusing to use the {label} or one of its parents as the "
                f"demo state dir: {state_dir}"
            )
    if state_dir.exists() and not state_dir.is_dir():
        raise ConfigError(f"demo state path is not a directory: {state_dir}")


def resolve_output_dir(
    raw: str | None,
    repo_root: Path,
    *,
    cwd: Path | None = None,
) -> Path:
    """Resolve the directory that receives accepted task outputs."""

    repo_root = repo_root.resolve()
    if raw is None:
        candidate = repo_root / DEFAULT_OUTPUT_REL
    else:
        if not str(raw).strip():
            raise ConfigError("--output-dir must not be empty")
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            base = Path.cwd() if cwd is None else Path(cwd)
            candidate = base / candidate
    return candidate.resolve()


def assert_safe_output_dir(
    output_dir: Path,
    repo_root: Path,
    *,
    source: Path,
    state_dir: Path,
) -> None:
    """Reject output directories that would overlap source, state or home."""

    output_dir = output_dir.resolve()
    repo_root = repo_root.resolve()
    source = source.resolve()
    state_dir = state_dir.resolve()
    home = Path.home().resolve()
    if output_dir == Path(output_dir.anchor):
        raise ConfigError(
            f"refusing to use the filesystem root as the demo output dir: {output_dir}"
        )
    if output_dir == repo_root:
        raise ConfigError(
            f"refusing to use the repository root as the demo output dir: {output_dir}"
        )
    if output_dir.is_relative_to(repo_root / ".git"):
        raise ConfigError(
            f"refusing to write demo output inside .git: {output_dir}"
        )
    protected: tuple[tuple[str, Path], ...] = (
        ("baseline source", source),
        ("demo state dir", state_dir),
    )
    for label, path in protected:
        if output_dir == path or _is_relative_to(output_dir, path) or _is_relative_to(path, output_dir):
            raise ConfigError(
                f"refusing to use the {label} or one of its parents/children as "
                f"the demo output dir: {output_dir}"
            )
    if output_dir == home or _is_relative_to(home, output_dir):
        raise ConfigError(
            f"refusing to use the home directory or one of its parents as "
            f"the demo output dir: {output_dir}"
        )
    if output_dir == repo_root or _is_relative_to(repo_root, output_dir):
        raise ConfigError(
            f"refusing to use the repository root or one of its parents as "
            f"the demo output dir: {output_dir}"
        )
    if output_dir.exists() and not output_dir.is_dir():
        raise ConfigError(f"demo output path is not a directory: {output_dir}")


@dataclass(frozen=True)
class StateInfo:
    path: Path
    is_default: bool
    exists: bool
    owned: bool
    empty: bool
    marker_present: bool
    marker_valid: bool
    marker_repo_root: str | None
    entries: tuple[str, ...]


def _read_state_marker(marker_path: Path) -> tuple[bool, dict[str, Any] | None]:
    if not marker_path.exists():
        return False, None
    if marker_path.is_symlink() or not marker_path.is_file():
        return True, None
    try:
        data = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return True, None
    return True, data if isinstance(data, dict) else None


def inspect_state_dir(
    state_dir: Path,
    repo_root: Path,
    is_default: bool,
) -> StateInfo:
    """Inspect a state directory and enforce demo-state ownership rules.

    A custom directory is only managed when it is missing/empty or contains a
    valid marker written by this launcher for the same repository root. This is
    what keeps ``--reset`` from deleting arbitrary user directories.
    """

    state_dir = state_dir.resolve()
    repo_root = repo_root.resolve()
    if not state_dir.exists():
        return StateInfo(
            path=state_dir,
            is_default=is_default,
            exists=False,
            owned=False,
            empty=True,
            marker_present=False,
            marker_valid=False,
            marker_repo_root=None,
            entries=(),
        )
    if not state_dir.is_dir():
        raise ConfigError(f"demo state path is not a directory: {state_dir}")
    entries = tuple(sorted(entry.name for entry in state_dir.iterdir()))
    marker_present, marker = _read_state_marker(
        state_dir / STATE_MARKER_NAME
    )
    marker_valid = False
    marker_repo_root: str | None = None
    if marker is not None:
        candidate_root = marker.get("repoRoot")
        if isinstance(candidate_root, str):
            marker_repo_root = candidate_root
        marker_valid = (
            marker.get("schema") == STATE_MARKER_SCHEMA
            and marker_repo_root == str(repo_root)
        )
    if is_default:
        owned = True
    elif marker_valid:
        owned = True
    elif marker_present:
        raise ConfigError(
            f"demo state dir {state_dir} has an unrecognized or stale "
            f"{STATE_MARKER_NAME} marker; expected schema "
            f"{STATE_MARKER_SCHEMA!r} for repository root {str(repo_root)!r}. "
            "Remove it manually or choose a fresh --state-dir"
        )
    elif entries:
        raise ConfigError(
            f"refusing to use non-empty directory without a demo marker as "
            f"demo state: {state_dir}. Choose a fresh --state-dir or remove "
            "it manually"
        )
    else:
        owned = False
    return StateInfo(
        path=state_dir,
        is_default=is_default,
        exists=True,
        owned=owned,
        empty=not entries,
        marker_present=marker_present,
        marker_valid=marker_valid,
        marker_repo_root=marker_repo_root,
        entries=entries,
    )


def _ensure_directory(path: Path, label: str) -> None:
    if path.is_symlink():
        raise ConfigError(f"refusing to use a symlink for {label}: {path}")
    if path.exists() and not path.is_dir():
        raise ConfigError(f"{label} is not a directory: {path}")
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise ConfigError(f"cannot create {label} {path}: {error}") from error


def prepare_state_dir(config: "DemoConfig") -> StateInfo:
    """Create the demo state layout and ownership marker (never deletes)."""

    info = inspect_state_dir(
        config.state_dir,
        config.repo_root,
        config.state_dir_is_default,
    )
    assert_safe_state_dir(config.state_dir, config.repo_root)
    _ensure_directory(config.state_dir, "demo state dir")
    _ensure_directory(config.logs_dir, "demo log dir")
    _ensure_directory(config.workspaces_dir, "demo workspace dir")
    if config.runner_enabled:
        _ensure_directory(config.output_dir, "demo output dir")
        profile = {
            "schemaVersion": "1",
            "projectId": config.project_id,
            "source": str(config.source),
            "workspace": {
                "defaultMode": "auto",
                "allowedModes": ["isolated_copy"],
            },
            "outputDir": str(config.output_dir),
            "assertionPacks": [str(config.assertion_pack)],
        }
        try:
            config.host_profile_path.write_text(
                json.dumps(profile, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
        except OSError as error:
            raise ConfigError(
                f"cannot write Host project profile {config.host_profile_path}: {error}"
            ) from error
    if not info.marker_valid:
        if config.marker_path.is_symlink():
            raise ConfigError(
                f"refusing to write through symlinked demo marker: "
                f"{config.marker_path}"
            )
        if config.marker_path.exists() and not config.marker_path.is_file():
            raise ConfigError(
                f"demo marker path is not a file: {config.marker_path}"
            )
        marker = {
            "schema": STATE_MARKER_SCHEMA,
            "repoRoot": str(config.repo_root),
            "stateDir": str(config.state_dir),
            "createdAt": _utc_now(),
            "launcher": "scripts/run_demo.py",
        }
        try:
            config.marker_path.write_text(
                json.dumps(marker, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
        except OSError as error:
            raise ConfigError(
                f"cannot write demo marker {config.marker_path}: {error}"
            ) from error
    return info


def reset_state_dir(config: "DemoConfig") -> bool:
    """Delete only the launcher's own demo state directory.

    Returns True when a directory was removed, False when nothing existed.
    """

    state_dir = config.state_dir
    assert_safe_state_dir(state_dir, config.repo_root)
    info = inspect_state_dir(
        state_dir,
        config.repo_root,
        config.state_dir_is_default,
    )
    if not info.exists:
        return False
    if not (info.owned or info.empty):
        raise ConfigError(
            f"refusing to reset demo state dir that is not owned by the "
            f"launcher: {state_dir}"
        )
    if state_dir.is_symlink():
        raise ConfigError(
            f"refusing to reset symlinked demo state dir: {state_dir}"
        )
    resolved = state_dir.resolve()
    if resolved != state_dir:
        raise ConfigError(
            f"refusing to reset demo state dir whose resolved path changed: "
            f"{state_dir} -> {resolved}"
        )
    try:
        try:
            shutil.rmtree(resolved)
        except OSError:
            # Host worker workspaces may contain read-only copies created by
            # an earlier task. Only the launcher-owned tree is affected; make
            # non-symlink entries writable for the owner and retry.
            for dirpath, dirnames, filenames in os.walk(resolved):
                for name in dirnames + filenames:
                    entry = Path(dirpath) / name
                    if entry.is_symlink():
                        continue
                    try:
                        os.chmod(entry, stat.S_IRWXU)
                    except OSError:
                        pass
                try:
                    os.chmod(dirpath, stat.S_IRWXU)
                except OSError:
                    pass
            shutil.rmtree(resolved)
    except OSError as error:
        raise ConfigError(
            f"failed to remove demo state dir {resolved}: {error}"
        ) from error
    return True


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
