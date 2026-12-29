"""Signed audit push: URL/settings, headers, delivery, retry, DLQ and state.

Contains the optional SIEM/archive webhook path: URL validation, signing
headers, single-attempt delivery, bounded retry policy, atomic private
state/DLQ/summary files and the locked state helpers used by the CLI.
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import math
import os
import socket
import ssl
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from .bundle import compute_bundle_digest
from .common import (
    DEFAULT_PUSH_MAX_ATTEMPTS,
    DEFAULT_PUSH_RETRY_BASE_MS,
    DEFAULT_PUSH_RETRY_MAX_MS,
    DEFAULT_PUSH_TIMEOUT,
    MAX_PUSH_MAX_ATTEMPTS,
    MAX_PUSH_RETRY_WINDOW_MS,
    MAX_PUSH_TIMEOUT,
    MAX_RETRY_AFTER_SECONDS,
    MIN_PUSH_TIMEOUT,
    PUSH_DLQ_SCHEMA,
    PUSH_EVENT,
    PUSH_MAX_RESPONSE_BYTES,
    PUSH_SECRET_ENV,
    PUSH_STATE_SCHEMA,
    PUSH_SUMMARY_SCHEMA,
    PUSH_URL_ENV,
    PUSH_USER_AGENT,
    AuditPushError,
    AuditPushSettings,
    AuditToolError,
    format_datetime,
    normalize_datetime,
)


def validate_push_url(url: str) -> str:
    """Validate a SIEM push target URL without ever echoing it in errors."""
    if not isinstance(url, str):
        raise AuditToolError("push URL must be a string")
    candidate = url.strip()
    if not candidate:
        raise AuditToolError("push URL must not be empty")
    if len(candidate) > 4096:
        raise AuditToolError("push URL is too long")
    if any(
        ord(ch) < 32 or ord(ch) == 127 or ch in " \t\r\n"
        for ch in candidate
    ):
        raise AuditToolError("push URL contains invalid whitespace/control characters")
    try:
        parsed = urlsplit(candidate)
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError as error:
        raise AuditToolError("push URL is malformed") from error
    if parsed.scheme.lower() not in {"http", "https"}:
        raise AuditToolError("push URL must use http or https")
    if parsed.username is not None or parsed.password is not None:
        raise AuditToolError(
            "push URL must not contain embedded credentials"
        )
    if "@" in parsed.netloc:
        raise AuditToolError(
            "push URL must not contain embedded credentials"
        )
    if not hostname:
        raise AuditToolError("push URL must include a host")
    return candidate


def resolve_push_settings(
    *,
    url: str | None = None,
    secret: str | None = None,
    timeout: str | float | int | None = None,
    env: Mapping[str, str] | None = None,
) -> AuditPushSettings | None:
    """Resolve CLI/env push settings.

    ``None`` means "not supplied" (fall back to env); an explicit empty CLI
    URL disables push even if the env URL is set. Secret/timeout without a URL
    are ignored. URL without a secret, invalid URL and out-of-range timeout
    raise ``AuditToolError`` (operator/config error, exit 2). Messages never
    include the URL or secret.
    """
    source = os.environ if env is None else env
    raw_url = url if url is not None else source.get(PUSH_URL_ENV, "")
    if raw_url is None:
        raw_url = ""
    if not isinstance(raw_url, str):
        raise AuditToolError("push URL must be a string")
    candidate_url = raw_url.strip()
    if not candidate_url:
        return None
    raw_secret = secret if secret is not None else source.get(PUSH_SECRET_ENV, "")
    if raw_secret is None:
        raw_secret = ""
    if not isinstance(raw_secret, str) or raw_secret == "":
        raise AuditToolError(
            "push secret is required when a push URL is configured"
        )
    validated_url = validate_push_url(candidate_url)
    timeout_value = DEFAULT_PUSH_TIMEOUT
    if timeout is not None and not (
        isinstance(timeout, str) and timeout.strip() == ""
    ):
        if isinstance(timeout, bool):
            raise AuditToolError(
                "push timeout must be between 1 and 120 seconds"
            )
        try:
            timeout_value = float(timeout)
        except (TypeError, ValueError) as error:
            raise AuditToolError(
                "push timeout must be between 1 and 120 seconds"
            ) from error
        if (
            not math.isfinite(timeout_value)
            or timeout_value < MIN_PUSH_TIMEOUT
            or timeout_value > MAX_PUSH_TIMEOUT
        ):
            raise AuditToolError(
                "push timeout must be between 1 and 120 seconds"
            )
    return AuditPushSettings(
        url=validated_url,
        secret=raw_secret,
        timeout=timeout_value,
    )


def build_push_headers(
    payload: bytes,
    *,
    bundle_digest: str,
    task_count: int,
    fmt: str,
    secret: str,
) -> dict[str, str]:
    """Build exact signed SIEM push headers over the raw payload bytes."""
    if fmt == "json":
        content_type = "application/json"
    elif fmt == "jsonl":
        content_type = "application/x-ndjson"
    else:
        raise AuditToolError(f"unsupported output format: {fmt!r}")
    signature = hmac.new(
        secret.encode("utf-8"),
        payload,
        hashlib.sha256,
    ).hexdigest()
    return {
        "Content-Type": content_type,
        "User-Agent": PUSH_USER_AGENT,
        "X-AgentConsistency-Event": PUSH_EVENT,
        "X-AgentConsistency-Bundle-Digest": bundle_digest,
        "X-AgentConsistency-Task-Count": str(int(task_count)),
        "X-AgentConsistency-Signature": f"sha256={signature}",
    }


def _push_target(settings: AuditPushSettings) -> tuple[str, str, int, bool]:
    """Return (scheme, host, port, use_tls) from a validated push URL."""
    parsed = urlsplit(settings.url)
    scheme = parsed.scheme.lower()
    host = parsed.hostname or ""
    port = parsed.port or (443 if scheme == "https" else 80)
    return scheme, host, port, scheme == "https"


def push_audit_payload(
    payload: bytes,
    *,
    bundle_digest: str,
    task_count: int,
    fmt: str,
    settings: AuditPushSettings,
) -> int:
    """POST one signed audit bundle; return 2xx status or raise AuditPushError.

    No redirects are followed, the response body is read at most 4096 bytes
    and discarded, and error messages contain only fixed text/HTTP status/
    timeout seconds (never URL, secret or body text).
    """
    if not isinstance(payload, (bytes, bytearray)):
        raise AuditToolError("audit push payload must be bytes")
    payload = bytes(payload)
    headers = build_push_headers(
        payload,
        bundle_digest=bundle_digest,
        task_count=task_count,
        fmt=fmt,
        secret=settings.secret,
    )
    scheme, host, port, use_tls = _push_target(settings)
    parsed = urlsplit(settings.url)
    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query
    connection: http.client.HTTPConnection
    try:
        if use_tls:
            connection = http.client.HTTPSConnection(
                host,
                port,
                timeout=settings.timeout,
                context=ssl.create_default_context(),
            )
        else:
            connection = http.client.HTTPConnection(
                host,
                port,
                timeout=settings.timeout,
            )
    except (OSError, ValueError):
        raise AuditPushError("network error", retryable=True) from None
    retry_after_header: str | None = None
    try:
        try:
            connection.request(
                "POST",
                target,
                body=payload,
                headers=headers,
            )
            response = connection.getresponse()
            status = int(response.status)
            retry_after_header = response.getheader("Retry-After")
            if isinstance(retry_after_header, str) and len(retry_after_header) > 256:
                retry_after_header = retry_after_header[:256]
            try:
                response.read(PUSH_MAX_RESPONSE_BYTES)
            except (OSError, http.client.HTTPException):
                pass
            finally:
                response.close()
        except (TimeoutError, socket.timeout):
            raise AuditPushError(
                f"request timed out after {settings.timeout:g}s",
                retryable=True,
            ) from None
        except ssl.SSLError:
            raise AuditPushError("TLS error", retryable=False) from None
        except http.client.HTTPException:
            raise AuditPushError("HTTP protocol error", retryable=True) from None
        except OSError:
            raise AuditPushError("network error", retryable=True) from None
    finally:
        try:
            connection.close()
        except OSError:
            pass
    if 300 <= status < 400:
        raise AuditPushError(
            f"HTTP status {status} (redirects are not followed)",
            status=status,
            retryable=False,
            retry_after=_parse_retry_after(retry_after_header),
        )
    if not 200 <= status < 300:
        retryable = status == 429 or 500 <= status < 600
        raise AuditPushError(
            f"HTTP status {status}",
            status=status,
            retryable=retryable,
            retry_after=(
                _parse_retry_after(retry_after_header)
                if retryable
                else None
            ),
        )
    return status


def push_export_text(
    text: str,
    *,
    bundle: Mapping[str, Any],
    fmt: str,
    settings: AuditPushSettings,
) -> int:
    """Push an already-encoded export text with its bundle digest/count."""
    digest = bundle.get("bundleDigest")
    if not isinstance(digest, str) or not digest.startswith("sha256:"):
        digest = compute_bundle_digest(bundle)
    tasks = bundle.get("tasks")
    task_count = len(tasks) if isinstance(tasks, list) else 0
    return push_audit_payload(
        text.encode("utf-8"),
        bundle_digest=digest,
        task_count=task_count,
        fmt=fmt,
        settings=settings,
    )


# ---------------------------------------------------------------------------
# Stage 21A: optional durable push state, bounded retry, DLQ/replay, summary


@dataclass(frozen=True)
class AuditPushPolicy:
    max_attempts: int = DEFAULT_PUSH_MAX_ATTEMPTS
    retry_base_ms: int = DEFAULT_PUSH_RETRY_BASE_MS
    retry_max_ms: int = DEFAULT_PUSH_RETRY_MAX_MS


def push_target_hash(url: str) -> str:
    """Stable target key: sha256 of the validated push URL, no URL plaintext."""
    return "sha256:" + hashlib.sha256(url.encode("utf-8")).hexdigest()


def _parse_retry_after(value: str | None) -> float | None:
    """Parse Retry-After (delta-seconds or HTTP-date), bounded and safe."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    seconds: float | None = None
    try:
        if all(ch.isdigit() or ch == "." for ch in text):
            seconds = float(text)
        else:
            parsed = parsedate_to_datetime(text)
            if parsed is None:
                return None
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            seconds = (parsed - datetime.now(timezone.utc)).total_seconds()
    except (TypeError, ValueError, OverflowError):
        return None
    if seconds is None or not math.isfinite(seconds) or seconds < 0:
        return None
    return min(seconds, MAX_RETRY_AFTER_SECONDS)


def _deterministic_jitter(seed: str, attempt: int) -> float:
    """Deterministic 0.8..1.2 jitter factor (bounded, no global RNG)."""
    material = f"{seed}:{attempt}".encode("utf-8", errors="replace")
    raw = int.from_bytes(hashlib.sha256(material).digest()[:8], "big")
    fraction = raw / float(0xFFFFFFFFFFFFFFFF)
    return 0.8 + 0.4 * fraction


def _retry_delay_seconds(
    *,
    attempt: int,
    base_ms: int,
    max_ms: int,
    retry_after: float | None,
    seed: str,
) -> float:
    """Capped exponential backoff with jitter, or capped Retry-After."""
    if max_ms <= 0:
        return 0.0
    if retry_after is not None:
        return max(0.0, min(float(retry_after), max_ms / 1000.0))
    if base_ms <= 0:
        return 0.0
    exponential = base_ms * (2 ** max(0, attempt - 1))
    capped = min(float(exponential), float(max_ms))
    return max(0.0, min(float(max_ms), capped * _deterministic_jitter(seed, attempt)) / 1000.0)


def _sleep(seconds: float) -> None:
    """Patchable sleep used only by the optional retry policy."""
    time.sleep(seconds)


_DEFAULT_SLEEP = _sleep


def _sleep_for_retry(seconds: float) -> None:
    """Sleep via the facade's patchable ``_sleep`` (monkeypatch target).

    ``services.coordinator.tests.test_audit_push`` patches
    ``services.coordinator.audit_export._sleep``; resolving the facade at
    call time keeps that patch effective while the retry loop lives here.
    """
    facade = sys.modules.get("services.coordinator.audit_export")
    facade_sleep = (
        getattr(facade, "_sleep", None) if facade is not None else None
    )
    if callable(facade_sleep) and facade_sleep is not _DEFAULT_SLEEP:
        facade_sleep(seconds)
        return
    current = globals().get("_sleep")
    if callable(current):
        current(seconds)
        return
    _DEFAULT_SLEEP(seconds)


def _resolve_push_policy(
    *,
    max_attempts: int | None,
    retry_base_ms: int | None,
    retry_max_ms: int | None,
) -> AuditPushPolicy:
    attempts = (
        DEFAULT_PUSH_MAX_ATTEMPTS
        if max_attempts is None
        else max_attempts
    )
    if (
        isinstance(attempts, bool)
        or not isinstance(attempts, int)
        or not 1 <= attempts <= MAX_PUSH_MAX_ATTEMPTS
    ):
        raise AuditToolError(
            f"max attempts must be between 1 and {MAX_PUSH_MAX_ATTEMPTS}"
        )
    base = (
        DEFAULT_PUSH_RETRY_BASE_MS
        if retry_base_ms is None
        else retry_base_ms
    )
    maximum = (
        DEFAULT_PUSH_RETRY_MAX_MS
        if retry_max_ms is None
        else retry_max_ms
    )
    for label, value in (("retry base ms", base), ("retry max ms", maximum)):
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not 0 <= value <= MAX_PUSH_RETRY_WINDOW_MS
        ):
            raise AuditToolError(
                f"{label} must be between 0 and {MAX_PUSH_RETRY_WINDOW_MS}"
            )
    if base > maximum:
        raise AuditToolError("retry base ms must not exceed retry max ms")
    return AuditPushPolicy(
        max_attempts=attempts,
        retry_base_ms=base,
        retry_max_ms=maximum,
    )


def _atomic_write_private(
    path: str | os.PathLike[str],
    data: bytes,
) -> None:
    """Write bytes via same-directory temp file + fsync + rename, mode 600."""
    target = Path(os.fspath(path)).expanduser()
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    temp_name: str | None = None
    try:
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{target.name}.",
            suffix=".tmp",
            dir=str(parent),
        )
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, target)
            temp_name = None
            os.chmod(target, 0o600)
            try:
                dir_fd = os.open(str(parent), os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
        except BaseException:
            try:
                if temp_name is not None:
                    os.unlink(temp_name)
            except OSError:
                pass
            raise
    except OSError:
        raise


def _write_private_json(
    path: str | os.PathLike[str],
    value: Any,
    *,
    label: str,
) -> None:
    try:
        data = (
            json.dumps(
                value,
                ensure_ascii=False,
                sort_keys=True,
                indent=2,
            )
            + "\n"
        ).encode("utf-8")
        _atomic_write_private(path, data)
    except OSError:
        raise AuditPushError(f"{label} could not be written") from None


def _read_json_object(path: str | os.PathLike[str], *, label: str) -> Any:
    try:
        with open(os.fspath(path), "rb") as handle:
            raw = handle.read()
        parsed = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        raise AuditPushError(f"{label} is unreadable or corrupt") from None
    return parsed


def _empty_push_state() -> dict[str, Any]:
    return {"schema": PUSH_STATE_SCHEMA, "targets": {}}


def _load_push_state(
    path: str | os.PathLike[str],
    target_hash: str,
) -> dict[str, Any]:
    """Load and validate state; missing file is an empty state.

    Any corrupt/unreadable state fails closed (AuditPushError -> exit 3)
    before export/push; no URL or secret is stored or echoed.
    """
    target = Path(os.fspath(path)).expanduser()
    if not target.exists():
        return _empty_push_state()
    parsed = _read_json_object(target, label="push state file")
    if (
        not isinstance(parsed, dict)
        or parsed.get("schema") != PUSH_STATE_SCHEMA
        or not isinstance(parsed.get("targets"), dict)
    ):
        raise AuditPushError("push state file is corrupt")
    targets = parsed["targets"]
    for key, entry in targets.items():
        if not isinstance(key, str) or not isinstance(entry, dict):
            raise AuditPushError("push state file is corrupt")
        try:
            normalize_datetime(
                entry.get("lastSuccessUntil"),
                name="state lastSuccessUntil",
            )
        except AuditToolError:
            raise AuditPushError("push state file is corrupt") from None
        if (
            entry.get("targetHash") != key
            or not isinstance(entry.get("bundleDigest"), str)
            or not isinstance(entry.get("generatedAt"), str)
            or not isinstance(entry.get("updatedAt"), str)
            or isinstance(entry.get("attempts"), bool)
            or not isinstance(entry.get("attempts"), int)
            or entry.get("attempts", -1) < 0
        ):
            raise AuditPushError("push state file is corrupt")
    return {"schema": PUSH_STATE_SCHEMA, "targets": dict(targets)}


def _write_push_state(
    path: str | os.PathLike[str],
    state: Mapping[str, Any],
) -> None:
    _write_private_json(path, state, label="push state file")


def _acquire_push_state_lock(
    state_path: str | os.PathLike[str],
) -> Path:
    """Acquire ``<state>.lock`` (O_EXCL, mode 600); reject concurrency."""
    lock_path = Path(os.fspath(state_path)).expanduser().with_name(
        Path(os.fspath(state_path)).expanduser().name + ".lock"
    )
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(
            str(lock_path),
            os.O_CREAT | os.O_EXCL | os.O_WRONLY,
            0o600,
        )
    except FileExistsError:
        raise AuditPushError(
            "push state lock is held; refusing to send"
        ) from None
    except OSError:
        raise AuditPushError(
            "push state lock could not be created"
        ) from None
    try:
        os.write(fd, f"pid={os.getpid()}\n".encode("ascii"))
    finally:
        os.close(fd)
    return lock_path


def _release_push_state_lock(lock_path: Path | None) -> None:
    if lock_path is None:
        return
    try:
        os.unlink(lock_path)
    except OSError:
        pass


def _load_dlq(path: str | os.PathLike[str]) -> dict[str, Any]:
    parsed = _read_json_object(path, label="DLQ file")
    if (
        not isinstance(parsed, dict)
        or parsed.get("schema") != PUSH_DLQ_SCHEMA
        or not isinstance(parsed.get("payloadText"), str)
        or parsed.get("payloadEncoding") != "utf-8"
        or not isinstance(parsed.get("payloadSha256"), str)
        or not isinstance(parsed.get("bundleDigest"), str)
        or parsed.get("format") not in {"json", "jsonl"}
        or isinstance(parsed.get("taskCount"), bool)
        or not isinstance(parsed.get("taskCount"), int)
        or not isinstance(parsed.get("targetHash"), str)
    ):
        raise AuditPushError("DLQ file is invalid or corrupt")
    payload = parsed["payloadText"].encode("utf-8")
    expected = "sha256:" + hashlib.sha256(payload).hexdigest()
    if parsed["payloadSha256"] != expected:
        raise AuditPushError("DLQ payload digest does not match")
    return parsed


def _mark_dlq_delivered(
    path: str | os.PathLike[str],
    dlq: dict[str, Any],
    *,
    status: int,
    attempts: list[dict[str, Any]],
    when: str,
) -> None:
    updated = dict(dlq)
    updated["deliveredAt"] = when
    updated["deliveredStatus"] = status
    updated["replayAttempts"] = len(attempts)
    _write_private_json(path, updated, label="DLQ file")


def _attempt_record(
    number: int,
    *,
    status: int | None,
    outcome: str,
    error: str | None = None,
    delay_ms: int | None = None,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "attempt": number,
        "status": status,
        "outcome": outcome,
    }
    if error is not None:
        record["error"] = error
    if delay_ms is not None:
        record["delayMs"] = delay_ms
    return record


def deliver_audit_payload(
    payload: bytes,
    *,
    bundle_digest: str,
    task_count: int,
    fmt: str,
    settings: AuditPushSettings,
    policy: AuditPushPolicy,
    seed: str | None = None,
) -> tuple[int, list[dict[str, Any]]]:
    """Deliver the exact same signed bytes with bounded optional retries.

    Only 429/5xx/timeout/network/protocol failures are retried; 3xx and other
    4xx failures are terminal immediately. Each attempt re-signs and resends
    the same ``payload`` bytes (identical digest). Raises AuditPushError with
    ``.attempts`` populated on terminal failure.
    """
    if not isinstance(payload, (bytes, bytearray)):
        raise AuditToolError("audit push payload must be bytes")
    payload = bytes(payload)
    attempts: list[dict[str, Any]] = []
    jitter_seed = seed or bundle_digest
    for number in range(1, policy.max_attempts + 1):
        try:
            status = push_audit_payload(
                payload,
                bundle_digest=bundle_digest,
                task_count=task_count,
                fmt=fmt,
                settings=settings,
            )
            attempts.append(
                _attempt_record(
                    number, status=status, outcome="delivered"
                )
            )
            return status, attempts
        except AuditPushError as error:
            attempts.append(
                _attempt_record(
                    number,
                    status=error.status,
                    outcome="retryable_failure"
                    if error.retryable and number < policy.max_attempts
                    else "failed",
                    error=str(error),
                )
            )
            if number >= policy.max_attempts or not error.retryable:
                error.attempts = attempts
                raise
            delay = _retry_delay_seconds(
                attempt=number,
                base_ms=policy.retry_base_ms,
                max_ms=policy.retry_max_ms,
                retry_after=error.retry_after,
                seed=jitter_seed,
            )
            attempts[-1]["delayMs"] = int(round(delay * 1000))
            _sleep_for_retry(delay)
    raise AuditPushError("push delivery failed")  # pragma: no cover


def _push_summary(
    *,
    outcome: str,
    target_hash: str,
    bundle_digest: str,
    fmt: str,
    task_count: int,
    attempts: list[dict[str, Any]],
    status: int | None,
    last_error: str | None,
    dlq_path: str | os.PathLike[str] | None,
    state_path: str | os.PathLike[str] | None,
    now: datetime,
) -> dict[str, Any]:
    """Bounded operator summary: no secret, URL or annotation/body text."""
    return {
        "schema": PUSH_SUMMARY_SCHEMA,
        "generatedAt": format_datetime(now),
        "outcome": outcome,
        "targetHash": target_hash,
        "bundleDigest": bundle_digest,
        "format": fmt,
        "taskCount": task_count,
        "attempts": len(attempts),
        "attemptDetails": attempts,
        "status": status,
        "nextAttemptAt": None,
        "lastError": last_error,
        "dlq": (
            os.fspath(dlq_path) if dlq_path is not None else None
        ),
        "statePath": (
            os.fspath(state_path) if state_path is not None else None
        ),
    }


def _write_push_summary(
    path: str | os.PathLike[str] | None,
    summary: Mapping[str, Any],
) -> bool:
    if path is None:
        return True
    try:
        _write_private_json(path, dict(summary), label="push summary file")
        return True
    except AuditPushError:
        return False
