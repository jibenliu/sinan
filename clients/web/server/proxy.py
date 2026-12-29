"""Trusted-identity extraction and coordinator API proxying.

The proxy forwards only allowlisted browser API routes, strips browser identity
and project claims unless running in local ``dev`` mode, and validates
acceptance request framing before forwarding.  Identity header parsing and
role/group extraction live here so the HTTP dispatch layer stays small.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import unquote
from urllib.request import ProxyHandler, Request, build_opener

from .identity import GROUP_ROLES_MAX, ROLE_TOKEN_PATTERN
from .routes import (
    ACCEPTANCE_MAX_BODY_BYTES,
    ACCEPTANCE_PATHS,
    ACCEPTANCE_PREVIEW_PATH,
    FORWARDED_REQUEST_HEADERS,
    REQUIREMENT_CHECKS_PATH,
    _api_path_allowed,
)

# The coordinator is an internal service reached directly. Bypass ambient
# system/HTTP_PROXY settings so a desktop proxy cannot intercept 127.0.0.1 or
# the compose service hostname.
_DIRECT_OPENER = build_opener(ProxyHandler({}))


class ProxyMixin:
    """Request-handler mixin for trusted identity extraction and API proxy."""

    def _extract_trusted_identity(self) -> tuple[str | None, str | None]:
        """Return ``(identity, error_message)`` from the configured header.

        Exactly one non-empty occurrence is accepted. Multiple occurrences
        are treated as ambiguous (a client copy may have survived the edge
        proxy) and rejected rather than resolving to the first value.
        """

        header_name = self.server.identity_header
        values = self.headers.get_all(header_name) or []
        if not values:
            return None, f"trusted identity header {header_name} is missing"
        if len(values) != 1:
            return None, f"trusted identity header {header_name} is ambiguous"
        value = values[0].strip()
        if not value:
            return None, f"trusted identity header {header_name} is empty"
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            return None, (
                f"trusted identity header {header_name} contains invalid characters"
            )
        return value, None

    def _extract_project_claims(
        self,
    ) -> tuple[list[str], str | None, list[str], str | None, str | None]:
        """Return ``(projects, forwarded_value, group_roles, error_code, error_message)``.

        The project-claims header is optional. Missing, empty or comma-only
        values mean ``no claims`` and are not forwarded. A present value is
        normalized to a unique comma-separated list preserving order. A JSON
        string array is also accepted from the upstream proxy and normalized
        to a compact JSON array so project ids containing commas stay intact.
        Duplicate header lines are ambiguous and rejected rather than resolved
        to one value; the upstream auth proxy must strip client copies.

        In trusted mode, when a group-role prefix is configured (default
        ``role:``), tokens starting with that prefix (case-sensitive) are
        extracted as roles (suffix validated against the coordinator role
        syntax) and are never forwarded as projects. Remaining tokens are
        projects; a present header whose tokens are all role groups forwards a
        whitespace value so the coordinator treats claims as present-but-empty
        (fail closed) instead of falling back to device scope. The prefix is
        only applied in trusted-header mode.
        """

        header_name = self.server.project_claims_header
        if not header_name:
            return [], None, [], None, None
        values = self.headers.get_all(header_name) or []
        if not values:
            return [], None, [], None, None
        if len(values) != 1:
            return (
                [],
                None,
                [],
                "INVALID_PROJECT_CLAIMS",
                f"trusted project claims header {header_name} is ambiguous",
            )
        raw = values[0].strip()
        if not raw:
            return [], None, [], None, None
        if any(ord(char) < 32 or ord(char) == 127 for char in raw):
            return (
                [],
                None,
                [],
                "INVALID_PROJECT_CLAIMS",
                f"trusted project claims header {header_name} contains invalid characters",
            )
        json_array = raw.startswith(("[", "{"))
        if json_array:
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                return (
                    [],
                    None,
                    [],
                    "INVALID_PROJECT_CLAIMS",
                    f"trusted project claims header {header_name} must be "
                    "comma-separated project ids or a JSON array of project ids",
                )
            if not isinstance(parsed, list) or any(
                not isinstance(item, str) for item in parsed
            ):
                return (
                    [],
                    None,
                    [],
                    "INVALID_PROJECT_CLAIMS",
                    f"trusted project claims header {header_name} JSON must be "
                    "an array of project id strings",
                )
            items = parsed
        else:
            items = raw.split(",")
        prefix = self.server.group_role_prefix or ""
        projects: list[str] = []
        group_roles: list[str] = []
        for item in items:
            project = item.strip()
            if not project:
                continue
            if any(ord(char) < 32 or ord(char) == 127 for char in project):
                return (
                    [],
                    None,
                    [],
                    "INVALID_PROJECT_CLAIMS",
                    f"trusted project claims header {header_name} contains "
                    "invalid characters",
                )
            if prefix and project.startswith(prefix):
                role = project[len(prefix) :]
                if not ROLE_TOKEN_PATTERN.fullmatch(role):
                    return (
                        [],
                        None,
                        [],
                        "INVALID_ROLES",
                        f"role group tokens in trusted project claims header "
                        f"{header_name} must contain a valid role after the "
                        f"group-role prefix {prefix!r} (1..64 characters from "
                        "[A-Za-z0-9_.:@|+/=-])",
                    )
                if role not in group_roles:
                    group_roles.append(role)
                if len(group_roles) > GROUP_ROLES_MAX:
                    return (
                        [],
                        None,
                        [],
                        "INVALID_ROLES",
                        f"too many role group tokens in trusted project claims "
                        f"header {header_name} (max {GROUP_ROLES_MAX})",
                    )
                continue
            if project == "*":
                return (
                    [],
                    None,
                    [],
                    "INVALID_PROJECT_CLAIMS",
                    f"trusted project claims header {header_name} must not "
                    "contain wildcards",
                )
            if project not in projects:
                projects.append(project)
        if projects:
            forwarded = (
                json.dumps(projects, separators=(",", ":"))
                if json_array
                else ",".join(projects)
            )
        elif group_roles:
            # Role-only groups: keep claims present-but-empty so the
            # coordinator fails closed instead of using device fallback.
            forwarded = " "
        else:
            forwarded = None
        return projects, forwarded, group_roles, None, None

    def _extract_trusted_roles_raw(
        self,
    ) -> tuple[str | None, str | None, bool]:
        """Return ``(raw_roles_header_value, error_message, present)``.

        The roles header is optional. The web proxy forwards a present value
        unchanged so the coordinator stays authoritative for role syntax and
        authorization (``400 INVALID_ROLES``). Duplicate header lines are
        ambiguous and rejected rather than resolved to one value; the upstream
        auth proxy must strip client copies. Absent values are not forwarded
        (the coordinator may apply ``AC_APPROVER_SUBJECTS``; group-extracted
        roles may be substituted by the caller); a present-but-empty value is
        forwarded as whitespace so the coordinator records an empty roles
        context (fail closed) instead of falling back to the allowlist.
        """

        header_name = self.server.identity_roles_header
        if not header_name:
            return None, None, False
        values = self.headers.get_all(header_name) or []
        if len(values) > 1:
            return (
                None,
                f"trusted roles header {header_name} is ambiguous",
                True,
            )
        if not values:
            return None, None, False
        raw = values[0].strip()
        if not raw:
            # Present-but-empty is distinct from absent: forward a whitespace
            # value so the coordinator records an empty roles context (fail
            # closed) instead of falling back to AC_APPROVER_SUBJECTS.
            return " ", None, True
        if any(ord(char) < 32 or ord(char) == 127 for char in raw):
            return (
                None,
                f"trusted roles header {header_name} contains invalid characters",
                True,
            )
        return raw, None, True

    def _check_acceptance_request(self, path: str) -> bool:
        limit = ACCEPTANCE_MAX_BODY_BYTES if path in ACCEPTANCE_PATHS else 64 * 1024
        lengths = self.headers.get_all("Content-Length", [])
        keys = self.headers.get_all("Idempotency-Key", [])
        if (
            self.headers.get("Transfer-Encoding") is not None
            or len(lengths) != 1
            or not re.fullmatch(r"[0-9]{1,19}", lengths[0])
        ):
            status, message = 400, "A single Content-Length is required"
        elif int(lengths[0]) > limit:
            status, message = 413, f"Acceptance request exceeds {limit // 1024} KiB"
        elif path not in {ACCEPTANCE_PREVIEW_PATH, REQUIREMENT_CHECKS_PATH} and (
            len(keys) != 1 or not keys[0].strip()
        ):
            status, message = 400, "A single Idempotency-Key is required"
        else:
            return True
        self._send_json(
            status,
            {
                "code": "PAYLOAD_TOO_LARGE" if status == 413 else "INVALID_REQUEST",
                "message": message,
            },
            cache_control="no-store",
        )
        return False

    def _proxy(self, parsed: Any) -> None:
        trusted = self.server.identity_mode == "trusted-header"
        identity_value: str | None = None
        project_value: str | None = None
        roles_value: str | None = None
        if trusted:
            identity_value, error_message = self._extract_trusted_identity()
            if identity_value is None:
                self._send_json(
                    401,
                    {"code": "UNAUTHENTICATED", "message": error_message},
                    cache_control="no-store",
                )
                return
            (
                _projects,
                project_value,
                group_roles,
                project_error_code,
                project_error,
            ) = self._extract_project_claims()
            if project_error is not None:
                self._send_json(
                    400,
                    {
                        "code": project_error_code or "INVALID_PROJECT_CLAIMS",
                        "message": project_error,
                    },
                    cache_control="no-store",
                )
                return
            raw_roles, roles_error, roles_present = (
                self._extract_trusted_roles_raw()
            )
            if roles_error is not None:
                self._send_json(
                    400,
                    {
                        "code": "INVALID_ROLES",
                        "message": roles_error,
                    },
                    cache_control="no-store",
                )
                return
            if roles_present:
                # A direct trusted roles header is authoritative (including
                # present-but-empty fail-closed); group roles are never merged.
                roles_value = raw_roles
            elif group_roles and self.server.identity_roles_header:
                roles_value = ",".join(group_roles)
            else:
                roles_value = None

        # Do not expose node or verifier endpoints through either browser mode.
        acceptance = re.match(
            r"^/api/v1/(?:tasks/[^/]+/)?acceptance(?:/|$)", unquote(parsed.path)
        )
        if trusted or acceptance:
            request_target = parsed.path + (
                f"?{parsed.query}" if parsed.query else ""
            )
            if not _api_path_allowed(request_target, self.command):
                self._send_json(
                    403,
                    {
                        "code": "FORBIDDEN",
                        "message": "API route is not exposed by the web client proxy",
                    },
                    cache_control="no-store",
                )
                return

        if acceptance and self.command == "POST" and not self._check_acceptance_request(parsed.path):
            return

        target = (
            self.server.coordinator_url
            + parsed.path[len("/api") :]
            + (("?" + parsed.query) if parsed.query else "")
        )
        length = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(length) if length else None
        headers: dict[str, str] = {}
        for name in FORWARDED_REQUEST_HEADERS:
            value = self.headers.get(name)
            if value:
                headers[name] = value
        if trusted:
            headers[self.server.identity_header] = identity_value
            if project_value:
                headers[self.server.project_claims_header] = project_value
            if roles_value is not None:
                headers[self.server.identity_roles_header] = roles_value
        else:
            actor = self.headers.get("X-Actor")
            if actor:
                headers["X-Actor"] = actor
        request = Request(
            target,
            data=body,
            method=self.command,
            headers=headers,
        )
        try:
            with _DIRECT_OPENER.open(request, timeout=30) as response:
                payload = response.read()
                extra_headers = {
                    name: response.headers.get(name)
                    for name in (
                        "ETag",
                        "X-Content-Digest",
                        "X-Content-Kind",
                    )
                    if response.headers.get(name)
                }
                self._send_bytes(
                    response.status,
                    payload,
                    response.headers.get("Content-Type", "application/json"),
                    cache_control="no-store",
                    extra_headers=extra_headers or None,
                )
        except HTTPError as error:
            try:
                payload = error.read()
                content_type = error.headers.get(
                    "Content-Type",
                    "application/json",
                )
                error_headers = {
                    name: error.headers.get(name)
                    for name in (
                        "ETag",
                        "X-Content-Digest",
                        "X-Content-Kind",
                    )
                    if error.headers.get(name)
                }
            finally:
                error.close()
            self._send_bytes(
                error.code,
                payload,
                content_type,
                cache_control="no-store",
                extra_headers=error_headers or None,
            )
        except URLError as error:
            self._send_json(
                502,
                {
                    "code": "COORDINATOR_UNAVAILABLE",
                    "message": str(error.reason),
                },
                cache_control="no-store",
            )
