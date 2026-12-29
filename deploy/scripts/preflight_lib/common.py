"""Shared constants, env parsing, path and permission helpers for preflight.

Extracted from ``deploy/scripts/preflight.py``; every historical name is
re-exported there for compatibility.
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from ..deploy_common import (
    ComposeContext,
    DeployError,
    canonical,
    deploy_dir,
)


PLACEHOLDER_PATTERN = re.compile(
    r"(example\.(com|org|net)|change[_-]?me|replace[_-]?me|your[-_.]?domain|"
    r"idp\.example|pilot\.invalid)",
    re.IGNORECASE,
)
HOST_PATTERN = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$")
REQUIRED_KEYS = (
    "AC_PUBLIC_HOST",
    "AC_PUBLIC_URL",
    "AC_OIDC_ISSUER_URL",
    "AC_OIDC_CLIENT_ID",
    "AC_OIDC_EMAIL_DOMAINS",
    "AC_TLS_CERT_DIR",
    "AC_TLS_CERT_FILE",
    "AC_TLS_KEY_FILE",
    "AC_SECRETS_DIR",
    "AC_NODE_SOURCE_HOST_PATH",
    "AC_NODE_ASSERTIONS_HOST_PATH",
    "AC_NODE_ASSERTION_PACKS",
    "AC_NODE_HARNESS",
)
CONTAINER_CERT_PREFIX = "/etc/caddy/certs/"
CONTAINER_ASSERTION_PREFIX = "/srv/source/assertions/"


@dataclass(frozen=True)
class Check:
    level: str  # PASS | WARN | FAIL
    name: str
    detail: str


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for lineno, raw_line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            raise DeployError(f"{path}:{lineno}: expected KEY=VALUE")
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if not key:
            raise DeployError(f"{path}:{lineno}: empty key")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        values[key] = value
    return values


class Env:
    def __init__(self, file_values: Mapping[str, str], source: Path):
        self._file_values = dict(file_values)
        self._source = source

    def get(self, key: str, default: str | None = None) -> str | None:
        if key in os.environ:
            return os.environ[key]
        if key in self._file_values:
            return self._file_values[key]
        return default

    def __getitem__(self, key: str) -> str:
        value = self.get(key)
        if value is None:
            raise KeyError(key)
        return value


def resolve_deploy_path(raw: str) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = deploy_dir() / path
    return path.resolve()


def _mode_warning(path: Path, expected_max: int = 0o600) -> str | None:
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return None
    if mode & 0o077:
        return f"mode {mode:o} allows group/other access; consider chmod {expected_max:o}"
    return None
