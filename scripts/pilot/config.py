"""Constants, errors, CLI parsing and option resolution for pilot_check.

Wire identifiers (``TOOL``/``USER_AGENT``) and default/limit constants live
here; ``scripts/pilot_check.py`` re-exports them for backwards compatibility.
"""

from __future__ import annotations

import argparse
import math
import os
import re
from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import urlsplit


TOOL = "AgentConsistency-PilotCheck/1.0"
SCHEMA_VERSION = "1"
USER_AGENT = "AgentConsistency-PilotCheck/1.0"
# Stage 13A client minimum-version gate v0: this read-only operator CLI uses
# the current web client contract for its coordinator user GETs. The gate is
# opt-in and OFF by default; these are compatibility metadata, not identity.
PILOT_CLIENT_KIND = "web"
PILOT_CLIENT_VERSION = "0.2"
DEFAULT_COORDINATOR = "http://127.0.0.1:8080"
DEFAULT_PROJECT = "P9"
DEFAULT_TIMEOUT = 5.0
MAX_TIMEOUT = 60.0
PROJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


class ConfigError(ValueError):
    """Invalid CLI/configuration input (never includes tokens/secrets)."""


@dataclass
class Options:
    coordinator: str
    web: str | None
    project: str
    actor: str
    projects: list[str]
    roles: list[str]
    token: str
    dev: bool
    timeout: float
    json_output: bool

    @property
    def mode(self) -> str:
        return "dev" if self.dev else "trusted"

    def identity_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
            "X-Client-Kind": PILOT_CLIENT_KIND,
            "X-Client-Version": PILOT_CLIENT_VERSION,
        }
        if self.dev:
            if self.actor:
                headers["X-Actor"] = self.actor
        else:
            if self.actor:
                headers["X-Authenticated-Subject"] = self.actor
            if self.projects:
                headers["X-Authenticated-Projects"] = ",".join(self.projects)
            if self.roles:
                headers["X-Authenticated-Roles"] = ",".join(self.roles)
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def identity_report(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "actor": self.actor or None,
            "projects": self.projects,
            "roles": self.roles,
            "tokenConfigured": bool(self.token),
        }


def _positive_timeout(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError as error:
        raise argparse.ArgumentTypeError("timeout must be a number") from error
    if not math.isfinite(value) or value <= 0 or value > MAX_TIMEOUT:
        raise argparse.ArgumentTypeError(
            f"timeout must be > 0 and <= {MAX_TIMEOUT:g} seconds"
        )
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pilot_check.py",
        description=(
            "Read-only Sinan pilot readiness check (formerly AgentConsistency). Performs GETs "
            "only; prints no tokens or secrets."
        ),
        epilog=(
            "Identity: trusted-header deployments use --actor, --projects "
            "(defaults to --project) and optional --roles; dev stacks use "
            "--dev --actor (X-Actor). --token is only for an authenticating "
            "front proxy and is never printed. Exit 0 = required checks passed "
            "(warnings allowed); exit 2 = not ready or invalid configuration."
        ),
    )
    parser.add_argument(
        "--coordinator",
        default=None,
        help=(
            "Coordinator base URL (default: AC_PILOT_COORDINATOR or "
            f"{DEFAULT_COORDINATOR}). Use a directly reachable coordinator; "
            "the shipped deploy keeps it off public ingress."
        ),
    )
    parser.add_argument(
        "--web",
        default=None,
        help=(
            "Optional web base URL for reachability (/healthz, fallback /). "
            "No identity/auth headers are sent to this URL."
        ),
    )
    parser.add_argument(
        "--project",
        default=None,
        help=f"Project id to check (default: AC_PILOT_PROJECT or {DEFAULT_PROJECT}).",
    )
    parser.add_argument(
        "--actor",
        default=None,
        help=(
            "Read-only user subject (default: AC_PILOT_ACTOR). Sent as "
            "X-Authenticated-Subject (trusted) or X-Actor (--dev)."
        ),
    )
    parser.add_argument(
        "--projects",
        default=None,
        help=(
            "Trusted project claims, comma-separated (default: AC_PILOT_PROJECTS "
            "or --project). Ignored with --dev."
        ),
    )
    parser.add_argument(
        "--roles",
        default=None,
        help=(
            "Optional trusted roles header, comma-separated (e.g. "
            "approver,P9:approver; default: AC_PILOT_ROLES). Ignored with --dev."
        ),
    )
    parser.add_argument(
        "--token",
        default=None,
        help=(
            "Optional bearer token for an authenticating front proxy "
            "(default: AC_PILOT_TOKEN). Sent as Authorization: Bearer, never "
            "printed. Direct coordinator trusted-header mode uses --actor/"
            "--projects/--roles instead."
        ),
    )
    parser.add_argument(
        "--dev",
        action="store_true",
        help="Dev identity mode: send X-Actor instead of trusted headers.",
    )
    parser.add_argument(
        "--timeout",
        type=_positive_timeout,
        default=DEFAULT_TIMEOUT,
        help=f"Per-request timeout in seconds (default {DEFAULT_TIMEOUT:g}).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit one structured JSON report to stdout (no human checklist).",
    )
    return parser


def _env_truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def _normalize_base_url(raw: str, label: str) -> str:
    text = (raw or "").strip()
    if not text:
        raise ConfigError(f"{label} URL is required")
    try:
        parts = urlsplit(text)
    except ValueError as error:
        raise ConfigError(f"{label} URL is invalid") from error
    if parts.scheme not in {"http", "https"}:
        raise ConfigError(f"{label} URL must use http:// or https://")
    if not parts.netloc or not parts.hostname:
        raise ConfigError(f"{label} URL must include a host")
    if parts.username is not None or parts.password is not None:
        raise ConfigError(
            f"{label} URL must not embed credentials; use --token/--actor"
        )
    if parts.query or parts.fragment:
        raise ConfigError(f"{label} URL must not contain a query or fragment")
    return text.rstrip("/")


def _split_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [part.strip() for part in raw.split(",") if part.strip()]


def resolve_options(
    args: argparse.Namespace,
    env: Mapping[str, str] | None = None,
) -> Options:
    source = os.environ if env is None else env
    coordinator = _normalize_base_url(
        args.coordinator
        if args.coordinator is not None
        else source.get("AC_PILOT_COORDINATOR", DEFAULT_COORDINATOR),
        "coordinator",
    )
    web_raw = args.web if args.web is not None else source.get("AC_PILOT_WEB")
    web = _normalize_base_url(web_raw, "web") if web_raw else None
    project_raw = (
        args.project
        if args.project is not None
        else source.get("AC_PILOT_PROJECT", DEFAULT_PROJECT)
    )
    project = (project_raw or "").strip()
    if not PROJECT_RE.match(project):
        raise ConfigError(
            "project id must match [A-Za-z0-9][A-Za-z0-9._:-]{0,127}"
        )
    actor = args.actor if args.actor is not None else source.get("AC_PILOT_ACTOR", "")
    projects_raw = (
        args.projects
        if args.projects is not None
        else source.get("AC_PILOT_PROJECTS", project)
    )
    roles_raw = (
        args.roles if args.roles is not None else source.get("AC_PILOT_ROLES", "")
    )
    token = args.token if args.token is not None else source.get("AC_PILOT_TOKEN", "")
    dev = bool(args.dev) or _env_truthy(source.get("AC_PILOT_DEV"))
    timeout = float(args.timeout)
    if not math.isfinite(timeout) or timeout <= 0 or timeout > MAX_TIMEOUT:
        raise ConfigError(
            f"timeout must be > 0 and <= {MAX_TIMEOUT:g} seconds"
        )
    return Options(
        coordinator=coordinator,
        web=web,
        project=project,
        actor=(actor or "").strip(),
        projects=_split_list(projects_raw),
        roles=_split_list(roles_raw),
        token=(token or "").strip(),
        dev=dev,
        timeout=timeout,
        json_output=bool(args.json),
    )
