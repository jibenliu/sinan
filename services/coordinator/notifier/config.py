"""Environment parsing, URL validation and configuration loading.

Extracted from :mod:`services.coordinator.notifier`. The webhook URL and
signing secret are treated as secrets: validation errors never include
either value, and only the derived sha256 target key is persisted by the
worker.
"""

from __future__ import annotations

import hashlib
import math
import os
import urllib.parse
from dataclasses import dataclass, field
from typing import Mapping

from .common import (
    ALLOWED_EVENTS,
    APPROVAL_EVENTS,
    DEFAULT_BACKOFF_SECONDS,
    DEFAULT_DB_PATH,
    DEFAULT_EVENTS,
    DEFAULT_FORMAT,
    DEFAULT_MAX_ATTEMPTS,
    DEFAULT_POLL_SECONDS,
    DEFAULT_TIMEOUT_SECONDS,
    FORMATS,
    MAX_MAX_ATTEMPTS,
    MAX_PUBLIC_URL_CHARS,
    MAX_SECRET_CHARS,
    MAX_WEBHOOK_URL_CHARS,
    NotificationConfigError,
)


@dataclass(frozen=True)
class NotifierConfig:
    db_path: str
    webhook_url: str | None = field(default=None, repr=False)
    secret: str | None = field(default=None, repr=False)
    format: str = DEFAULT_FORMAT
    events: tuple[str, ...] = DEFAULT_EVENTS
    public_url: str | None = None
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    backoff_seconds: float = DEFAULT_BACKOFF_SECONDS
    poll_seconds: float = DEFAULT_POLL_SECONDS
    backfill: bool = False

    @property
    def enabled(self) -> bool:
        return bool(self.webhook_url)

    @property
    def target_key(self) -> str | None:
        """Stable sha256 target key; the URL itself is never persisted."""
        if not self.webhook_url:
            return None
        return (
            "sha256:"
            + hashlib.sha256(self.webhook_url.encode("utf-8")).hexdigest()
        )

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        db: str | None = None,
        backfill: bool | None = None,
    ) -> "NotifierConfig":
        return load_config(env, db=db, backfill=backfill)


def _raw_env(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name)
    return value if isinstance(value, str) else None


def _optional(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _validate_http_url(
    raw: str,
    name: str,
    *,
    allow_query: bool,
    allow_fragment: bool,
    max_chars: int,
    public_base: bool = False,
) -> str:
    value = raw.strip()
    if not value:
        raise NotificationConfigError(f"{name} must not be empty")
    if len(value) > max_chars:
        raise NotificationConfigError(f"{name} is too long")
    if any(
        ord(char) < 32 or ord(char) == 127 or char.isspace()
        for char in value
    ):
        raise NotificationConfigError(
            f"{name} must not contain whitespace or control characters"
        )
    try:
        parsed = urllib.parse.urlsplit(value)
    except ValueError as error:
        raise NotificationConfigError(f"{name} is not a valid URL") from error
    if parsed.scheme.lower() not in {"http", "https"}:
        raise NotificationConfigError(f"{name} must use http or https")
    if not parsed.netloc or not parsed.hostname:
        raise NotificationConfigError(f"{name} must include a host")
    if not allow_query and parsed.query:
        raise NotificationConfigError(
            f"{name} must not contain a query string"
        )
    if not allow_fragment and parsed.fragment:
        raise NotificationConfigError(
            f"{name} must not contain a fragment"
        )
    if public_base and value.endswith("/"):
        value = value.rstrip("/")
    if public_base and (parsed.query or parsed.fragment):
        raise NotificationConfigError(
            f"{name} must be a base URL without query or fragment"
        )
    if public_base and not value:
        raise NotificationConfigError(f"{name} is not a valid URL")
    return value


def _parse_float_env(
    env: Mapping[str, str],
    name: str,
    default: float,
    *,
    minimum: float,
    exclusive_minimum: bool,
) -> float:
    raw = _optional(_raw_env(env, name))
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError as error:
        raise NotificationConfigError(
            f"{name} must be a number"
        ) from error
    if not math.isfinite(value):
        raise NotificationConfigError(f"{name} must be finite")
    if exclusive_minimum:
        if value <= minimum:
            raise NotificationConfigError(
                f"{name} must be greater than {minimum:g}"
            )
    elif value < minimum:
        raise NotificationConfigError(
            f"{name} must be at least {minimum:g}"
        )
    return value


def _parse_bool(raw: str | None, name: str, default: bool = False) -> bool:
    if raw is None:
        return default
    value = raw.strip().lower()
    if value == "":
        return default
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise NotificationConfigError(
        f"{name} must be 0/1/true/false/yes/no/on/off"
    )


def load_config(
    env: Mapping[str, str] | None = None,
    *,
    db: str | None = None,
    backfill: bool | None = None,
) -> NotifierConfig:
    """Load and validate notifier configuration from environment values.

    Invalid configuration raises :class:`NotificationConfigError` with a
    bounded message that never includes the webhook URL or signing secret.
    Missing/empty ``AC_NOTIFY_WEBHOOK_URL`` yields a disabled config.
    """
    source: Mapping[str, str] = os.environ if env is None else env

    if db is not None:
        if not isinstance(db, str) or not db.strip():
            raise NotificationConfigError("--db must not be empty")
        db_path = db.strip()
    else:
        db_path = (
            _optional(_raw_env(source, "AC_NOTIFY_DB"))
            or _optional(_raw_env(source, "AC_COORDINATOR_DB"))
            or DEFAULT_DB_PATH
        )
    if "\x00" in db_path:
        raise NotificationConfigError("database path must not contain NUL")

    raw_url = _optional(_raw_env(source, "AC_NOTIFY_WEBHOOK_URL"))
    webhook_url: str | None = None
    if raw_url is not None:
        webhook_url = _validate_http_url(
            raw_url,
            "AC_NOTIFY_WEBHOOK_URL",
            allow_query=True,
            allow_fragment=True,
            max_chars=MAX_WEBHOOK_URL_CHARS,
        )

    raw_secret = _raw_env(source, "AC_NOTIFY_SECRET")
    secret: str | None
    if raw_secret is None or raw_secret == "":
        secret = None
    else:
        if len(raw_secret) > MAX_SECRET_CHARS:
            raise NotificationConfigError("AC_NOTIFY_SECRET is too long")
        secret = raw_secret

    raw_format = _optional(_raw_env(source, "AC_NOTIFY_FORMAT"))
    format_name = (raw_format or DEFAULT_FORMAT).lower()
    if format_name not in FORMATS:
        raise NotificationConfigError(
            "AC_NOTIFY_FORMAT must be one of " + ", ".join(FORMATS)
        )

    raw_events = _optional(_raw_env(source, "AC_NOTIFY_EVENTS"))
    if raw_events is None:
        events: tuple[str, ...] = DEFAULT_EVENTS
    else:
        parsed_events: list[str] = []
        for token in raw_events.split(","):
            event = token.strip()
            if not event:
                continue
            if event not in APPROVAL_EVENTS:
                raise NotificationConfigError(
                    "AC_NOTIFY_EVENTS may contain only "
                    + ", ".join(ALLOWED_EVENTS)
                )
            if event not in parsed_events:
                parsed_events.append(event)
        events = tuple(parsed_events) if parsed_events else DEFAULT_EVENTS

    raw_public = _optional(_raw_env(source, "AC_NOTIFY_PUBLIC_URL"))
    public_url: str | None = None
    if raw_public is not None:
        public_url = _validate_http_url(
            raw_public,
            "AC_NOTIFY_PUBLIC_URL",
            allow_query=False,
            allow_fragment=False,
            max_chars=MAX_PUBLIC_URL_CHARS,
            public_base=True,
        )

    timeout_seconds = _parse_float_env(
        source,
        "AC_NOTIFY_TIMEOUT_SECONDS",
        DEFAULT_TIMEOUT_SECONDS,
        minimum=0.0,
        exclusive_minimum=True,
    )
    backoff_seconds = _parse_float_env(
        source,
        "AC_NOTIFY_BACKOFF_SECONDS",
        DEFAULT_BACKOFF_SECONDS,
        minimum=0.0,
        exclusive_minimum=False,
    )
    poll_seconds = _parse_float_env(
        source,
        "AC_NOTIFY_POLL_SECONDS",
        DEFAULT_POLL_SECONDS,
        minimum=0.0,
        exclusive_minimum=True,
    )
    raw_attempts = _optional(_raw_env(source, "AC_NOTIFY_MAX_ATTEMPTS"))
    if raw_attempts is None:
        max_attempts = DEFAULT_MAX_ATTEMPTS
    else:
        try:
            max_attempts = int(raw_attempts)
        except ValueError as error:
            raise NotificationConfigError(
                "AC_NOTIFY_MAX_ATTEMPTS must be an integer >= 1"
            ) from error
        if not 1 <= max_attempts <= MAX_MAX_ATTEMPTS:
            raise NotificationConfigError(
                f"AC_NOTIFY_MAX_ATTEMPTS must be between 1 and {MAX_MAX_ATTEMPTS}"
            )
    env_backfill = _parse_bool(
        _raw_env(source, "AC_NOTIFY_BACKFILL"),
        "AC_NOTIFY_BACKFILL",
        False,
    )
    effective_backfill = env_backfill if backfill is None else bool(backfill)

    return NotifierConfig(
        db_path=db_path,
        webhook_url=webhook_url,
        secret=secret,
        format=format_name,
        events=events,
        public_url=public_url,
        timeout_seconds=timeout_seconds,
        max_attempts=max_attempts,
        backoff_seconds=backoff_seconds,
        poll_seconds=poll_seconds,
        backfill=effective_backfill,
    )
