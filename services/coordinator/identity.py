"""Trusted-proxy identity boundary for the coordinator.

The coordinator only trusts identity headers when it is deployed behind the
trusted identity proxy (``AC_IDENTITY_MODE=trusted-header``). The proxy must
strip any client-supplied copy of the configured subject and project-claims
headers, authenticate the external session, and inject a single normalized
value for each header.
"""

from __future__ import annotations

import json
import re
from typing import Callable, Mapping

from .service import (
    APPROVER_SUBJECTS_ENV,
    Principal,
    ServiceError,
    parse_approver_subjects,
)


Headers = Mapping[str, str]
ActorResolver = Callable[[Headers], str | Principal]
PrincipalResolver = Callable[[Headers], Principal]

DEFAULT_IDENTITY_HEADER = "X-Authenticated-Subject"
DEFAULT_PROJECT_CLAIMS_HEADER = "X-Authenticated-Projects"
DEFAULT_ROLES_HEADER = "X-Authenticated-Roles"
MAX_ROLES_TOKENS = 64
MAX_ROLE_CHARS = 64
MAX_ROLES_HEADER_CHARS = 4096
_ROLE_CHARS_RE = re.compile(r"^[A-Za-z0-9_.:@|+/=-]+$")


def parse_project_claims_header(value: str | None) -> frozenset[str] | None:
    """Parse the trusted project-claims header into a set of project ids.

    Contract:
    - ``None`` (header absent) returns ``None``: no trusted project-claims
      context was supplied, so the existing device-binding fallback applies.
    - A present header returns a ``frozenset``. An empty/whitespace-only
      header or an empty list returns an empty set, which authorizes no
      projects (fail closed) rather than falling back to device bindings.
    - Values are either comma-separated project ids (``P9,P10``) or a JSON
      array of strings (``["P9","P10"]``). Tokens are trimmed, empty entries
      are ignored and duplicates are removed.
    - ``*`` wildcards and control characters are rejected. Malformed JSON
      arrays and non-string array entries are rejected.

    The header is only read by the trusted-header resolver; callers must not
    parse it in dev mode or from untrusted browser input.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise ServiceError(
            "INVALID_PROJECT_CLAIMS",
            "project claims header must be a string",
            status=400,
        )
    raw = value.strip()
    if raw.startswith(("[", "{")):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ServiceError(
                "INVALID_PROJECT_CLAIMS",
                "project claims must be comma-separated project ids or a "
                "JSON array of project ids",
                status=400,
            ) from error
        if not isinstance(parsed, list) or not all(
            isinstance(item, str) for item in parsed
        ):
            raise ServiceError(
                "INVALID_PROJECT_CLAIMS",
                "project claims JSON must be an array of project id strings",
                status=400,
            )
        tokens: list[str] = parsed
    else:
        tokens = raw.split(",")

    claims: set[str] = set()
    for token in tokens:
        project_id = token.strip()
        if not project_id:
            continue
        if project_id == "*":
            raise ServiceError(
                "INVALID_PROJECT_CLAIMS",
                "wildcard project claims are not supported",
                status=400,
            )
        if any(ord(char) < 32 or ord(char) == 127 for char in project_id):
            raise ServiceError(
                "INVALID_PROJECT_CLAIMS",
                "project claims must not contain control characters",
                status=400,
            )
        claims.add(project_id)
    return frozenset(claims)


def parse_roles_header(value: str | None) -> frozenset[str] | None:
    """Parse the trusted roles header into a set of role tokens.

    Contract (Commercialization Round 2):

    - ``None`` (header absent) returns ``None``: no trusted roles context was
      supplied (the ``AC_APPROVER_SUBJECTS`` deployment fallback may still
      authorize approvers).
    - A present header returns a ``frozenset``. An empty/whitespace-only
      header returns an empty set: the trusted roles context exists but
      grants no roles (fail closed for role-based authority).
    - Values are either comma-separated role tokens (``approver,P9:approver``)
      or a JSON array of strings (``["approver","P9:approver"]``). Tokens are
      trimmed, empty entries are ignored and duplicates are removed.
    - Each token is 1..64 characters using safe characters
      ``[A-Za-z0-9_.:@-]`` (e.g. ``approver``, ``P9:approver``). Wildcards
      (``*``), whitespace inside tokens and control characters are rejected.
      At most 64 tokens are allowed.
    - Malformed input raises ``400 INVALID_ROLES``.

    The header is only read by the trusted-header resolver; dev mode never
    parses or trusts it.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise ServiceError(
            "INVALID_ROLES",
            "roles header must be a string",
            status=400,
        )
    if len(value) > MAX_ROLES_HEADER_CHARS:
        raise ServiceError(
            "INVALID_ROLES",
            f"roles header must be at most {MAX_ROLES_HEADER_CHARS} characters",
            status=400,
        )
    raw = value.strip()
    if not raw:
        return frozenset()
    if raw.startswith(("[", "{")):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ServiceError(
                "INVALID_ROLES",
                "roles must be comma-separated role tokens or a JSON array "
                "of role strings",
                status=400,
            ) from error
        if not isinstance(parsed, list) or not all(
            isinstance(item, str) for item in parsed
        ):
            raise ServiceError(
                "INVALID_ROLES",
                "roles JSON must be an array of role strings",
                status=400,
            )
        tokens: list[str] = parsed
    else:
        tokens = raw.split(",")

    roles: set[str] = set()
    token_count = 0
    for token in tokens:
        role = token.strip()
        if not role:
            continue
        token_count += 1
        if token_count > MAX_ROLES_TOKENS:
            raise ServiceError(
                "INVALID_ROLES",
                f"at most {MAX_ROLES_TOKENS} role tokens are allowed",
                status=400,
            )
        if any(ord(char) < 32 or ord(char) == 127 for char in role):
            raise ServiceError(
                "INVALID_ROLES",
                "role tokens must not contain control characters",
                status=400,
            )
        if "*" in role:
            raise ServiceError(
                "INVALID_ROLES",
                "wildcard roles are not supported",
                status=400,
            )
        if len(role) > MAX_ROLE_CHARS:
            raise ServiceError(
                "INVALID_ROLES",
                f"role tokens must be at most {MAX_ROLE_CHARS} characters",
                status=400,
            )
        if not _ROLE_CHARS_RE.match(role):
            raise ServiceError(
                "INVALID_ROLES",
                "role tokens contain unsupported characters",
                status=400,
            )
        roles.add(role)
    return frozenset(roles)


def trusted_header_actor_resolver(
    header_name: str = DEFAULT_IDENTITY_HEADER,
    *,
    projects_header_name: str | None = DEFAULT_PROJECT_CLAIMS_HEADER,
    roles_header_name: str | None = DEFAULT_ROLES_HEADER,
) -> ActorResolver:
    """Resolve a trusted-proxy request into a :class:`Principal`.

    This adapter is a deployment boundary, not authentication by itself. The
    coordinator must only be reachable through the trusted proxy, which must
    strip any client-supplied copy of the subject and project-claims headers
    and populate them after verifying the external session.

    ``projects_header_name`` defaults to ``X-Authenticated-Projects``. Pass
    ``None`` to disable project-claims parsing and keep device-binding-only
    authorization. When the header is absent the returned principal has
    ``authorized_projects=None`` and existing device-binding fallback applies.

    ``roles_header_name`` defaults to ``X-Authenticated-Roles``. Pass
    ``None`` (or configure an empty ``AC_IDENTITY_ROLES_HEADER``) to disable
    trusted roles parsing; the returned principal then has ``roles=None``.
    """
    key = header_name.lower()
    if not key:
        raise ValueError("header_name is required")
    projects_key: str | None = None
    if projects_header_name is not None:
        projects_key = projects_header_name.lower()
        if not projects_key:
            raise ValueError("projects_header_name must not be empty")
    roles_key: str | None = None
    if roles_header_name is not None:
        roles_key = roles_header_name.lower()
        if not roles_key:
            raise ValueError("roles_header_name must not be empty")

    def resolve(headers: Headers) -> Principal:
        value = headers.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ServiceError(
                "UNAUTHENTICATED",
                "trusted identity header is missing",
                status=401,
            )
        subject = value.strip()
        projects = (
            parse_project_claims_header(headers.get(projects_key))
            if projects_key is not None
            else None
        )
        roles = (
            parse_roles_header(headers.get(roles_key))
            if roles_key is not None
            else None
        )
        return Principal(
            subject=subject,
            authorized_projects=projects,
            roles=roles,
        )

    return resolve


def trusted_header_principal_resolver(
    header_name: str = DEFAULT_IDENTITY_HEADER,
    *,
    projects_header_name: str | None = DEFAULT_PROJECT_CLAIMS_HEADER,
    roles_header_name: str | None = DEFAULT_ROLES_HEADER,
) -> PrincipalResolver:
    """Typed alias for callers that want a resolved ``Principal``."""
    resolver = trusted_header_actor_resolver(
        header_name,
        projects_header_name=projects_header_name,
        roles_header_name=roles_header_name,
    )

    def resolve(headers: Headers) -> Principal:
        principal = resolver(headers)
        assert isinstance(principal, Principal)
        return principal

    return resolve


__all__ = [
    "ActorResolver",
    "APPROVER_SUBJECTS_ENV",
    "DEFAULT_IDENTITY_HEADER",
    "DEFAULT_PROJECT_CLAIMS_HEADER",
    "DEFAULT_ROLES_HEADER",
    "Headers",
    "MAX_ROLE_CHARS",
    "MAX_ROLES_HEADER_CHARS",
    "MAX_ROLES_TOKENS",
    "Principal",
    "PrincipalResolver",
    "parse_project_claims_header",
    "parse_approver_subjects",
    "parse_roles_header",
    "trusted_header_actor_resolver",
    "trusted_header_principal_resolver",
]
