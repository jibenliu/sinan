"""Opt-in client minimum-version gate v0 (Stage 13A).

This module is deliberately small and dependency-free. The gate is **OFF by
default** and has no effect unless ``AC_MIN_CLIENT_VERSIONS`` is non-empty.

Configuration (environment)::

    AC_MIN_CLIENT_VERSIONS=web=0.2,ios=0.1.0,android=0.1.0,macos=0.1.0

* comma-separated ``kind=minVersion`` entries; whitespace around entries and
  around ``=`` is ignored;
* known kinds are ``web``, ``ios``, ``macos`` and ``android`` (case-insensitive);
* versions are numeric ``MAJOR[.MINOR[.PATCH]]`` (for example ``0.2`` and
  ``0.2.0`` compare equal); pre-release/build suffixes are not part of v0;
* unset or blank means the gate is OFF; any malformed value (bad kind,
  duplicate kind, empty entry, bad version) is a startup configuration error;
* a known kind with no configured minimum is allowed when it presents a valid
  version; all requests in a non-empty gate must still identify a known kind
  and a parseable version.

Request headers::

    X-Client-Kind: web|ios|macos|android
    X-Client-Version: <numeric version>

The gate is a compatibility gate, not an authentication or security boundary:
it runs after node authentication on user-facing requests and before any
handler/body parsing. Exemptions are decided by the API layer (health, node
protocol / accepted node-marked routes, GitHub webhook and OPTIONS).

The exception carries a stable machine code and HTTP status so the API can map
it without exposing request header values in the response.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Mapping

MIN_CLIENT_VERSIONS_ENV = "AC_MIN_CLIENT_VERSIONS"
CLIENT_KIND_HEADER = "x-client-kind"
CLIENT_VERSION_HEADER = "x-client-version"
CLIENT_KIND_HEADER_NAME = "X-Client-Kind"
CLIENT_VERSION_HEADER_NAME = "X-Client-Version"
SUPPORTED_CLIENT_KINDS = ("web", "ios", "macos", "android")
CLIENT_VERSION_UNSUPPORTED = "CLIENT_VERSION_UNSUPPORTED"
CLIENT_VERSION_UNSUPPORTED_STATUS = 426
CLIENT_VERSION_UNSUPPORTED_MESSAGE = (
    "client version is missing or not supported; upgrade the client"
)

Version = tuple[int, int, int]


class ClientVersionConfigError(ValueError):
    """Raised for malformed AC_MIN_CLIENT_VERSIONS (startup fail-closed)."""


class ClientVersionUnsupported(Exception):
    """Stable 426 error for a missing/unknown/old client version."""

    code = CLIENT_VERSION_UNSUPPORTED
    status = CLIENT_VERSION_UNSUPPORTED_STATUS
    message = CLIENT_VERSION_UNSUPPORTED_MESSAGE

    def __init__(self, reason: str = "") -> None:
        self.reason = reason
        super().__init__(reason or self.message)


def _parse_version_component(part: str) -> int:
    if not part or len(part) > 9 or not part.isascii() or not part.isdigit():
        raise ValueError("version components must be 1-9 ASCII digits")
    if len(part) > 1 and part.startswith("0"):
        raise ValueError("version components must not have leading zeros")
    return int(part)


def parse_client_version(value: Any) -> Version:
    """Parse a numeric 1-3 component client version into a padded tuple.

    Raises ``ValueError`` for non-strings, empty values, extra/empty
    components, leading zeros, pre-release/build suffixes and overlong
    components. ``0.2`` and ``0.2.0`` normalize to the same tuple.
    """
    if not isinstance(value, str):
        raise ValueError("client version must be a string")
    text = value.strip()
    if not text:
        raise ValueError("client version must not be empty")
    parts = text.split(".")
    if not 1 <= len(parts) <= 3:
        raise ValueError("client version must have 1-3 numeric components")
    nums = [_parse_version_component(part) for part in parts]
    while len(nums) < 3:
        nums.append(0)
    return (nums[0], nums[1], nums[2])


def parse_min_client_versions(raw: Any) -> dict[str, Version]:
    """Parse ``AC_MIN_CLIENT_VERSIONS`` into ``{kind: Version}``.

    ``None`` or a blank string means OFF (empty mapping). Anything else must
    be a comma-separated list of ``kind=minVersion`` entries; every error is
    a ``ClientVersionConfigError`` (a ``ValueError``). No value is ever
    echoed in API responses.
    """
    if raw is None:
        return {}
    if not isinstance(raw, str):
        raise ClientVersionConfigError(
            "must be a comma-separated list of kind=version entries"
        )
    text = raw.strip()
    if not text:
        return {}
    result: dict[str, Version] = {}
    for index, entry in enumerate(text.split(","), start=1):
        item = entry.strip()
        if not item:
            raise ClientVersionConfigError(
                f"entry {index} is empty (expected kind=version)"
            )
        if "=" not in item:
            raise ClientVersionConfigError(
                f"entry {index} must be kind=version"
            )
        kind_raw, version_raw = item.split("=", 1)
        kind = kind_raw.strip().lower()
        if not kind:
            raise ClientVersionConfigError(
                f"entry {index} is missing a client kind"
            )
        if kind not in SUPPORTED_CLIENT_KINDS:
            raise ClientVersionConfigError(
                f"entry {index} has unknown client kind {kind!r}; "
                f"supported kinds: {', '.join(SUPPORTED_CLIENT_KINDS)}"
            )
        if kind in result:
            raise ClientVersionConfigError(
                f"duplicate client kind {kind!r}"
            )
        version_text = version_raw.strip()
        if not version_text:
            raise ClientVersionConfigError(
                f"entry {index} ({kind}) is missing a minimum version"
            )
        try:
            version = parse_client_version(version_text)
        except ValueError as error:
            raise ClientVersionConfigError(
                f"entry {index} ({kind}) has invalid minimum version: "
                f"{error}"
            ) from error
        result[kind] = version
    return result


@dataclass(frozen=True)
class ClientVersionGate:
    """Immutable parsed gate configuration (empty mapping = OFF)."""

    minimums: Mapping[str, Version]

    @property
    def enabled(self) -> bool:
        return bool(self.minimums)

    @classmethod
    def from_config(cls, raw: Any) -> "ClientVersionGate":
        return cls(minimums=parse_min_client_versions(raw))

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "ClientVersionGate":
        source = os.environ if environ is None else environ
        return cls.from_config(source.get(MIN_CLIENT_VERSIONS_ENV))

    def check(self, headers: Mapping[str, str]) -> None:
        """Raise ``ClientVersionUnsupported`` when the request is not allowed.

        ``headers`` may have any key casing; values are treated as untrusted.
        The response never reflects the supplied value.
        """
        if not self.enabled:
            return
        kind_value = _header_value(headers, CLIENT_KIND_HEADER)
        if kind_value is None or not kind_value.strip():
            raise ClientVersionUnsupported("missing X-Client-Kind")
        kind = kind_value.strip().lower()
        if kind not in SUPPORTED_CLIENT_KINDS:
            raise ClientVersionUnsupported("unknown X-Client-Kind")
        version_value = _header_value(headers, CLIENT_VERSION_HEADER)
        if version_value is None or not version_value.strip():
            raise ClientVersionUnsupported("missing X-Client-Version")
        try:
            version = parse_client_version(version_value)
        except ValueError as error:
            raise ClientVersionUnsupported("invalid X-Client-Version") from error
        minimum = self.minimums.get(kind)
        if minimum is not None and version < minimum:
            raise ClientVersionUnsupported("client version below minimum")


def _header_value(headers: Mapping[str, str], lower_name: str) -> str | None:
    if not isinstance(headers, Mapping):
        return None
    value = headers.get(lower_name)
    if isinstance(value, str):
        return value
    # Be tolerant for direct callers that pass canonical header casing; the
    # HTTP layer normalizes to lowercase before calling.
    for key, candidate in headers.items():
        if isinstance(key, str) and key.lower() == lower_name:
            return candidate if isinstance(candidate, str) else None
    return None
