"""Identity, trusted-header and role configuration for the Sinan web proxy.

The web client runs either in ``dev`` mode (the browser chooses its subject
with ``X-Actor``) or ``trusted-header`` mode behind an authenticating reverse
proxy.  This module owns every header/role name and value validation rule plus
CLI/environment resolution so the HTTP handler and routing tables stay free of
identity policy.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Mapping

# Identity mode/header defaults (CLI flags and AC_WEB_* env vars mirror these).
DEFAULT_IDENTITY_MODE = "dev"
DEFAULT_IDENTITY_HEADER = "X-Authenticated-Subject"
DEFAULT_PROJECT_CLAIMS_HEADER = "X-Authenticated-Projects"
DEFAULT_IDENTITY_ROLES_HEADER = "X-Authenticated-Roles"
DEFAULT_GROUP_ROLE_PREFIX = "role:"
DISABLED_HEADER_VALUE = "-"

# Reserved header names for each trusted boundary and role token syntax.
RESERVED_GENERIC_HEADERS = frozenset(
    {
        "x-actor",
        "x-node-id",
        "content-type",
        "content-length",
        "idempotency-key",
        "accept",
        "host",
        "cookie",
        "authorization",
        "origin",
        "referer",
        "forwarded",
        "x-forwarded-for",
        "x-forwarded-host",
        "x-forwarded-proto",
        "x-real-ip",
    }
)
RESERVED_IDENTITY_HEADERS = RESERVED_GENERIC_HEADERS | frozenset(
    {"x-authenticated-projects", "x-authenticated-roles"}
)
RESERVED_PROJECT_CLAIMS_HEADERS = RESERVED_GENERIC_HEADERS | frozenset(
    {"x-authenticated-subject", "x-authenticated-roles"}
)
RESERVED_ROLES_HEADERS = RESERVED_GENERIC_HEADERS | frozenset(
    {"x-authenticated-subject", "x-authenticated-projects"}
)
HEADER_NAME_PATTERN = re.compile(r"^[A-Za-z0-9!#$%&'*+\-.^_`|~]+$")
ROLE_TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_.:@|+/=-]{1,64}$")
GROUP_ROLE_PREFIX_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{1,32}$")
ROLES_MAX_TOKENS = 64
GROUP_ROLES_MAX = 64


@dataclass(frozen=True)
class IdentityConfig:
    """Validated web-proxy identity settings."""

    mode: str
    identity_header: str | None
    project_claims_header: str | None = None
    roles_header: str | None = None
    group_role_prefix: str = DEFAULT_GROUP_ROLE_PREFIX


def normalize_identity_mode(value: str) -> str:
    """Normalize an identity mode value to ``dev`` or ``trusted-header``.

    ``trusted`` and ``trusted_header`` are accepted aliases so deployment
    configuration and the coordinator's ``AC_IDENTITY_MODE=trusted-header``
    can use the same terminology.
    """

    if not isinstance(value, str) or not value.strip():
        raise ValueError("identity mode must not be empty")
    normalized = value.strip().lower().replace("_", "-")
    if normalized == "dev":
        return "dev"
    if normalized in {"trusted", "trusted-header"}:
        return "trusted-header"
    raise ValueError(
        f"unsupported identity mode {value!r}; expected 'dev' or 'trusted-header'"
    )


def _validate_header_name(
    value: str,
    *,
    reserved: frozenset[str],
    label: str,
    suggestion: str,
) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} name must not be empty")
    header = value.strip()
    if not HEADER_NAME_PATTERN.fullmatch(header):
        raise ValueError(f"invalid {label} name {value!r}")
    if header.lower() in reserved:
        raise ValueError(
            f"{label} {header!r} is reserved; use a dedicated upstream "
            f"{label} such as {suggestion}"
        )
    return header


def validate_identity_header(value: str) -> str:
    """Validate a configured upstream trusted identity header name."""

    return _validate_header_name(
        value,
        reserved=RESERVED_IDENTITY_HEADERS,
        label="identity header",
        suggestion=DEFAULT_IDENTITY_HEADER,
    )


def validate_project_claims_header(value: str) -> str:
    """Validate a configured upstream trusted project-claims header name."""

    return _validate_header_name(
        value,
        reserved=RESERVED_PROJECT_CLAIMS_HEADERS,
        label="project claims header",
        suggestion=DEFAULT_PROJECT_CLAIMS_HEADER,
    )


def validate_roles_header(value: str) -> str:
    """Validate a configured upstream trusted roles header name."""

    return _validate_header_name(
        value,
        reserved=RESERVED_ROLES_HEADERS,
        label="roles header",
        suggestion=DEFAULT_IDENTITY_ROLES_HEADER,
    )


def validate_group_role_prefix(value: str) -> str:
    """Validate ``AC_WEB_GROUP_ROLE_PREFIX``/``--group-role-prefix``.

    The empty string explicitly disables group-role extraction. Any other
    value must be 1..32 safe characters (letters, digits, ``_ . : -``); no
    whitespace, comma, brackets or control characters.
    """

    if not isinstance(value, str):
        raise ValueError("group-role prefix must be a string")
    if value == "":
        return ""
    if not GROUP_ROLE_PREFIX_PATTERN.fullmatch(value):
        raise ValueError(
            "invalid group-role prefix: must be 1..32 characters from "
            "[A-Za-z0-9_.:-] (no whitespace, comma, brackets or control "
            "characters), or empty to disable group-role extraction"
        )
    return value


def _resolve_group_role_prefix(
    cli_value: str | None,
    env_present: bool,
    env_value: str | None,
) -> str:
    """Resolve the group-role prefix from CLI/env (default ``role:``)."""

    def normalize(value: str | None, source: str) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError(f"{source} must be a string")
        try:
            return validate_group_role_prefix(value)
        except ValueError as error:
            raise ValueError(f"{source}: {error}") from None

    cli = normalize(cli_value, "--group-role-prefix")
    env = normalize(env_value, "AC_WEB_GROUP_ROLE_PREFIX") if env_present else None
    if cli is not None and env is not None and cli != env:
        cli_label = cli if cli else '""'
        env_label = env if env else '""'
        raise ValueError(
            "conflicting group-role prefix configuration: "
            f"--group-role-prefix={cli_label} but "
            f"AC_WEB_GROUP_ROLE_PREFIX={env_label}"
        )
    if cli is not None:
        return cli
    if env is not None:
        return env
    return DEFAULT_GROUP_ROLE_PREFIX


def _resolve_optional_roles_header(
    cli_value: str | None,
    env_value: str | None,
) -> tuple[str | None, str | None, str | None]:
    """Resolve the roles header from CLI/env, supporting ``-``/empty to disable.

    Returns ``(resolved, cli_normalized, env_normalized)`` where ``None`` means
    unset, ``""`` means explicitly disabled, and any other string is a
    validated header name.
    """

    def normalize(value: str | None, source: str) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError(f"{source} must be a string")
        stripped = value.strip()
        if stripped in {"", DISABLED_HEADER_VALUE}:
            return ""
        return validate_roles_header(stripped)

    cli = normalize(cli_value, "--identity-roles-header")
    env = normalize(env_value, "AC_WEB_IDENTITY_ROLES_HEADER")
    if cli is not None and env is not None and cli.lower() != env.lower():
        cli_label = cli if cli else DISABLED_HEADER_VALUE
        env_label = env if env else DISABLED_HEADER_VALUE
        raise ValueError(
            "conflicting roles header configuration: "
            f"--identity-roles-header={cli_label} but "
            f"AC_WEB_IDENTITY_ROLES_HEADER={env_label}"
        )
    resolved = cli if cli is not None else env
    return resolved, cli, env


def parse_roles_for_display(raw: str | None) -> list[str]:
    """Permissively parse a trusted roles header for UI display only.

    The coordinator remains authoritative for API authorization and returns
    ``400 INVALID_ROLES`` for malformed role headers. This helper mirrors the
    documented syntax (comma-separated or JSON array of tokens matching
    ``[A-Za-z0-9_.:@|+/=-]{1,64}``; max 64 raw tokens with duplicates counted
    toward the limit, then deduplicated) and returns ``[]`` for absent, empty or
    malformed values so ``/identity`` never blocks on display.
    """

    if not isinstance(raw, str) or not raw.strip():
        return []
    text = raw.strip()
    items: list[str]
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return []
        if not isinstance(parsed, list) or any(
            not isinstance(item, str) for item in parsed
        ):
            return []
        items = parsed
    else:
        items = text.split(",")
    tokens: list[str] = []
    for item in items:
        token = item.strip()
        if not token:
            continue
        tokens.append(token)
    # The coordinator counts duplicate tokens toward the 64-token limit.
    if len(tokens) > ROLES_MAX_TOKENS:
        return []
    roles: list[str] = []
    for token in tokens:
        if not ROLE_TOKEN_PATTERN.fullmatch(token):
            return []
        if token not in roles:
            roles.append(token)
    return roles


def resolve_identity_config(
    mode: str | None = None,
    header: str | None = None,
    env: Mapping[str, str] | None = None,
    *,
    default_mode: str = DEFAULT_IDENTITY_MODE,
    project_claims_header: str | None = None,
    roles_header: str | None = None,
    group_role_prefix: str | None = None,
) -> IdentityConfig:
    """Resolve and validate identity configuration from CLI and environment.

    CLI values and environment values must agree when both are present;
    conflicting or incomplete combinations are rejected instead of guessing.
    In dev mode no identity header may be configured. In trusted-header mode
    the identity header defaults to ``X-Authenticated-Subject`` and the
    optional project-claims header defaults to ``X-Authenticated-Projects``.
    ``AC_WEB_GROUP_ROLE_PREFIX``/``--group-role-prefix`` defaults to ``role:``
    and is validated in every mode; it is only applied for group-role
    extraction in trusted-header mode (the empty string disables extraction).
    """

    environment = os.environ if env is None else env
    env_mode_raw = environment.get("AC_WEB_IDENTITY_MODE")
    env_header_raw = environment.get("AC_WEB_IDENTITY_HEADER")
    env_project_claims_raw = environment.get("AC_WEB_PROJECT_CLAIMS_HEADER")
    env_roles_raw = environment.get("AC_WEB_IDENTITY_ROLES_HEADER")
    env_group_role_present = "AC_WEB_GROUP_ROLE_PREFIX" in environment
    env_group_role_raw = environment.get("AC_WEB_GROUP_ROLE_PREFIX")

    cli_mode = normalize_identity_mode(mode) if mode is not None else None
    env_mode = (
        normalize_identity_mode(env_mode_raw) if env_mode_raw is not None else None
    )
    if cli_mode is not None and env_mode is not None and cli_mode != env_mode:
        raise ValueError(
            "conflicting identity mode configuration: "
            f"--identity-mode={cli_mode} but AC_WEB_IDENTITY_MODE={env_mode}"
        )
    resolved_mode = cli_mode or env_mode or normalize_identity_mode(default_mode)

    cli_header = validate_identity_header(header) if header is not None else None
    env_header = (
        validate_identity_header(env_header_raw) if env_header_raw is not None else None
    )
    if (
        cli_header is not None
        and env_header is not None
        and cli_header.lower() != env_header.lower()
    ):
        raise ValueError(
            "conflicting identity header configuration: "
            f"--identity-header={cli_header} but "
            f"AC_WEB_IDENTITY_HEADER={env_header}"
        )
    resolved_header = cli_header or env_header

    cli_project_claims = (
        validate_project_claims_header(project_claims_header)
        if project_claims_header is not None
        else None
    )
    env_project_claims = (
        validate_project_claims_header(env_project_claims_raw)
        if env_project_claims_raw is not None
        else None
    )
    if (
        cli_project_claims is not None
        and env_project_claims is not None
        and cli_project_claims.lower() != env_project_claims.lower()
    ):
        raise ValueError(
            "conflicting project claims header configuration: "
            f"--project-claims-header={cli_project_claims} but "
            f"AC_WEB_PROJECT_CLAIMS_HEADER={env_project_claims}"
        )
    resolved_project_claims = cli_project_claims or env_project_claims
    env_roles_present = "AC_WEB_IDENTITY_ROLES_HEADER" in environment
    resolved_roles, _cli_roles, _env_roles = _resolve_optional_roles_header(
        roles_header,
        env_roles_raw if env_roles_present else None,
    )
    resolved_group_role_prefix = _resolve_group_role_prefix(
        group_role_prefix,
        env_group_role_present,
        env_group_role_raw,
    )

    if resolved_mode == "dev":
        if resolved_header is not None:
            raise ValueError(
                "identity header configuration requires trusted-header mode; "
                "dev mode forwards the browser-supplied X-Actor header"
            )
        if resolved_project_claims is not None:
            raise ValueError(
                "project claims header configuration requires trusted-header "
                "mode; dev mode does not accept trusted project claims"
            )
        if resolved_roles not in {None, ""}:
            raise ValueError(
                "roles header configuration requires trusted-header mode; "
                "dev mode never trusts roles"
            )
        return IdentityConfig(
            mode="dev",
            identity_header=None,
            project_claims_header=None,
            roles_header=None,
            group_role_prefix=resolved_group_role_prefix,
        )

    if resolved_header is None:
        resolved_header = DEFAULT_IDENTITY_HEADER
    if resolved_project_claims is None:
        resolved_project_claims = DEFAULT_PROJECT_CLAIMS_HEADER
    if resolved_roles is None:
        resolved_roles = DEFAULT_IDENTITY_ROLES_HEADER
    if resolved_roles == "":
        resolved_roles = None
    if resolved_header.lower() == resolved_project_claims.lower():
        raise ValueError(
            "identity header and project claims header must be different headers"
        )
    if (
        resolved_roles is not None
        and resolved_header.lower() == resolved_roles.lower()
    ):
        raise ValueError(
            "identity header and roles header must be different headers"
        )
    if (
        resolved_roles is not None
        and resolved_project_claims.lower() == resolved_roles.lower()
    ):
        raise ValueError(
            "project claims header and roles header must be different headers"
        )
    return IdentityConfig(
        mode="trusted-header",
        identity_header=resolved_header,
        project_claims_header=resolved_project_claims,
        roles_header=resolved_roles,
        group_role_prefix=resolved_group_role_prefix,
    )
