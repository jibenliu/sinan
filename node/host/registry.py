"""Single-instance Host state, lock and Admin token management."""

from __future__ import annotations

import json
import os
import secrets
import socket
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from node.workspace.manifest import read_json, write_json_atomic

from .discovery import HOST_ID_RE, PROJECT_ID_RE
from .errors import HostError

SCHEMA_VERSION = "1"
STATE_FILE = "host.json"
LOCK_FILE = "host.lock"
TOKEN_FILE = "host.token"
TOKEN_ENV = "AC_HOST_TOKEN"


def utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def resolve_host_label(value: str | None) -> str:
    raw = value if isinstance(value, str) and value.strip() else socket.gethostname()
    cleaned = "".join(
        char for char in raw.strip() if ord(char) >= 32 and ord(char) != 127
    )
    return (cleaned or "local-host")[:64]


def _validate_record(record: Any) -> dict[str, Any]:
    if not isinstance(record, dict):
        raise HostError(
            "HOST_STATE_INVALID",
            "project entry must be an object",
            status=500,
        )
    project_id = record.get("projectId")
    if not isinstance(project_id, str) or not PROJECT_ID_RE.fullmatch(project_id):
        raise HostError(
            "HOST_STATE_INVALID",
            "stored projectId is invalid",
            status=500,
        )
    for key in (
        "displayName",
        "kind",
        "sourcePath",
        "profilePath",
        "sourceLabel",
        "sourceFingerprint",
        "workerNodeId",
    ):
        if not isinstance(record.get(key), str) or not record[key]:
            raise HostError(
                "HOST_STATE_INVALID",
                f"stored project field {key} is invalid",
                status=500,
            )
    if not Path(record["sourcePath"]).is_absolute() or not Path(
        record["profilePath"]
    ).is_absolute():
        raise HostError(
            "HOST_STATE_INVALID",
            "stored project paths must be absolute",
            status=500,
        )
    if record["kind"] not in {"git", "folder"}:
        raise HostError("HOST_STATE_INVALID", "stored project kind is invalid", status=500)
    return record


def load_or_create_state(
    data_dir: Path,
    *,
    host_id: str | None = None,
    host_label: str | None = None,
) -> dict[str, Any]:
    data_dir = data_dir.resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / STATE_FILE
    if path.exists():
        try:
            state = read_json(path)
        except (OSError, ValueError) as error:
            raise HostError(
                "HOST_STATE_INVALID",
                f"cannot read Host state: {error}",
                status=500,
            ) from error
        if not isinstance(state, dict) or state.get("schemaVersion") != SCHEMA_VERSION:
            raise HostError(
                "HOST_STATE_INVALID",
                "unsupported Host state schemaVersion",
                status=500,
            )
        existing_id = state.get("hostId")
        if not isinstance(existing_id, str) or not HOST_ID_RE.fullmatch(existing_id):
            raise HostError("HOST_STATE_INVALID", "stored hostId is invalid", status=500)
        if host_id is not None and host_id != existing_id:
            raise HostError(
                "HOST_ID_MISMATCH",
                f"Host state belongs to {existing_id}, not {host_id}",
                status=409,
            )
        if host_label is not None and host_label.strip():
            state["hostLabel"] = resolve_host_label(host_label)
        if not isinstance(state.get("projects"), list):
            raise HostError("HOST_STATE_INVALID", "stored projects must be a list", status=500)
        state["projects"] = [_validate_record(item) for item in state["projects"]]
        return state
    resolved_id = host_id or f"host-{secrets.token_hex(6)}"
    if not HOST_ID_RE.fullmatch(resolved_id):
        raise HostError("INVALID_HOST_ID", "hostId is invalid", status=422)
    now = utc_now()
    state = {
        "schemaVersion": SCHEMA_VERSION,
        "hostId": resolved_id,
        "hostLabel": resolve_host_label(host_label),
        "createdAt": now,
        "updatedAt": now,
        "projects": [],
    }
    save_state(data_dir, state)
    return state


def save_state(data_dir: Path, state: dict[str, Any]) -> None:
    data_dir = Path(data_dir).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    state["updatedAt"] = utc_now()
    state["projects"] = sorted(
        state.get("projects", []),
        key=lambda item: item.get("projectId", ""),
    )
    write_json_atomic(data_dir / STATE_FILE, state)


def ensure_admin_token(data_dir: Path, provided: str | None = None) -> str:
    """Resolve and persist the Host Admin bearer token (never logged)."""

    data_dir = Path(data_dir).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    token = provided.strip() if isinstance(provided, str) else ""
    if not token:
        env = os.environ.get(TOKEN_ENV)
        if isinstance(env, str) and env.strip():
            token = env.strip()
    token_path = data_dir / TOKEN_FILE
    if not token and token_path.is_file():
        try:
            token = token_path.read_text(encoding="utf-8").strip()
        except OSError as error:
            raise HostError(
                "HOST_TOKEN_UNREADABLE",
                f"cannot read Host Admin token: {error}",
                status=500,
            ) from error
    if not token:
        token = secrets.token_urlsafe(32)
    if (
        len(token) < 8
        or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in token)
    ):
        raise HostError(
            "INVALID_HOST_TOKEN",
            "Host Admin token must be at least 8 non-whitespace characters",
            status=422,
        )
    try:
        token_path.write_text(token + "\n", encoding="utf-8")
        os.chmod(token_path, 0o600)
    except OSError as error:
        raise HostError(
            "HOST_TOKEN_UNWRITABLE",
            f"cannot persist Host Admin token: {error}",
            status=500,
        ) from error
    return token


class HostLock:
    """Exclusive per-data-dir lock preventing two Hosts sharing state."""

    def __init__(self, data_dir: Path) -> None:
        self.path = Path(data_dir).resolve() / LOCK_FILE
        self._handle: Any = None
        self._lock_module: Any = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+", encoding="utf-8")
        try:
            try:
                import fcntl

                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as error:
                    raise HostError(
                        "HOST_ALREADY_RUNNING",
                        "another Host is already using this data directory",
                        status=409,
                    ) from error
                self._lock_module = fcntl
            except ImportError:
                try:
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    self._lock_module = msvcrt
                except Exception as error:
                    raise HostError(
                        "HOST_LOCK_UNAVAILABLE",
                        f"cannot lock Host data directory: {error}",
                        status=500,
                    ) from error
        except Exception:
            handle.close()
            raise
        self._handle = handle

    def release(self) -> None:
        handle, module = self._handle, self._lock_module
        self._handle = None
        self._lock_module = None
        if handle is None:
            return
        try:
            if module is not None and hasattr(module, "flock"):
                module.flock(handle.fileno(), module.LOCK_UN)
            elif module is not None and hasattr(module, "locking"):
                handle.seek(0)
                module.locking(handle.fileno(), module.LK_UNLCK, 1)
        except OSError:
            pass
        try:
            handle.close()
        except OSError:
            pass
