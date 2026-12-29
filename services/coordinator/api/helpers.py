"""Request/response types, validation and error helpers for the coordinator API."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import parse_qs, unquote, urlsplit

from ..acceptance.boundary import BoundaryError, loads as acceptance_json
from ..service import ServiceError, ValidationError


Headers = Mapping[str, str]
MAX_GOAL_COMPILE_REQUEST_BYTES = 128 * 1024


@dataclass(frozen=True)
class EvidenceContentResponse:
    """Raw HTTP body for a content-addressed evidence artifact."""

    status: int
    body: bytes
    media_type: str
    headers: tuple[tuple[str, str], ...] = ()


def _path_parts(path: str) -> list[str]:
    parts = [unquote(part) for part in urlsplit(path).path.split("/") if part]
    if parts and parts[0] == "v1":
        parts = parts[1:]
    return parts


def _query_value(path: str, name: str, default: str | None = None) -> str | None:
    values = parse_qs(urlsplit(path).query).get(name)
    return values[0] if values else default


def _client_version_gate_exempt(method: str, parts: list[str]) -> bool:
    """Paths that must remain reachable without client-version headers.

    Node-protocol and accepted node-marked requests are exempted separately
    by ``CoordinatorApp.handle`` after node authentication. This helper only
    covers non-client callers and probes: OPTIONS, the health probe and the
    GitHub intake webhook (HMAC-authenticated machine caller, not a UI/native
    client). Everything else is fail-closed while the gate is enabled.
    """
    if method == "OPTIONS":
        return True
    if parts == ["health"]:
        return True
    if (
        len(parts) == 3
        and parts[0] == "integrations"
        and parts[1] == "github"
        and parts[2] == "issues"
    ):
        return True
    return False


def _require_idempotency(headers: dict[str, str]) -> str:
    value = headers.get("idempotency-key")
    if not value:
        raise ValidationError("Idempotency-Key header is required")
    return value


def _default_actor(headers: dict[str, str]) -> str:
    actor = headers.get("x-actor")
    if not actor:
        raise ServiceError(
            "UNAUTHENTICATED",
            "verified external identity is required",
            status=401,
        )
    return actor


def _json_object(body: bytes) -> dict[str, Any]:
    if not body:
        return {}
    value = json.loads(body.decode("utf-8"))
    if not isinstance(value, dict):
        raise ValidationError("request body must be a JSON object")
    return value


def _try_json_object(body: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _require_fields(payload: dict[str, Any], fields: tuple[str, ...]) -> None:
    for field in fields:
        if field not in payload or payload[field] is None:
            raise ValidationError(f"{field} is required")


def _optional_string(payload: dict[str, Any], name: str) -> str | None:
    value = payload.get(name)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ValidationError(f"{name} must be a non-empty string")
    return value


def _as_int(value: Any, name: str) -> int:
    if isinstance(value, bool):
        raise ValidationError(f"{name} must be an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as error:
        raise ValidationError(f"{name} must be an integer") from error
    if parsed < 0:
        raise ValidationError(f"{name} must be non-negative")
    return parsed


def _acceptance_body(body: bytes, limit: int = 128) -> dict[str, Any]:
    if len(body) > limit * 1024:
        raise ServiceError("PAYLOAD_TOO_LARGE", f"请求超过 {limit} KiB", status=413)
    try:
        data = acceptance_json(body.decode("utf-8"))
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except BoundaryError:
        raise
    except (ValueError, RecursionError) as exc:
        raise ServiceError("INVALID_JSON", "request body must be UTF-8 JSON") from exc
    if not isinstance(data, dict):
        raise ValidationError("request body must be an object")
    return data


def _error(status: int, code: str, message: str) -> tuple[int, dict[str, Any]]:
    return status, _error_body(code, message)


def _error_body(
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {"code": code, "message": message}
    if details:
        body["details"] = details
    return body
