#!/usr/bin/env python3
"""Provision an ACTIVE device binding for one OIDC subject (operator tool).

Phase-1 trusted-header mode enforces device scope: a browser user must own an
ACTIVE device binding for the project before creating tasks, holding policy,
requesting controls or deciding approvals. The web client does not expose the
P0a/P0b pairing UI yet, so this operator tool performs the one-time pairing
flow over the internal coordinator network:

1. ``POST /v1/pairings`` (P0a) with a short-lived ticket;
2. ``POST /v1/pairings/{id}/confirm`` (P0b) as the authenticated subject,
   binding the device to ``--project`` with an optional action allowlist.

It runs inside the internal network (normally via
``deploy/scripts/bootstrap-device.sh``), uses the trusted identity header that
Caddy would inject for the same user, never prints the pairing ticket and never
talks to the public edge. Pairing and device endpoints are intentionally not
exposed through Caddy or the web proxy.

Examples (normally invoked through bootstrap-device.sh):

    bootstrap_device.py --subject alice@example.com --project P9
    bootstrap_device.py --subject alice@example.com --project P9 \\
        --actions create_task,read_task,hold_task,approval,request_command,revise_goal
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import uuid
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

DEFAULT_COORDINATOR_URL = "http://coordinator:8080"
DEFAULT_IDENTITY_HEADER = "X-Authenticated-Subject"
DEFAULT_DESKTOP_IDENTITY = "pilot-browser"
EXPIRES_PATTERN = re.compile(r"^[1-9][0-9]*[smhd]$")
# Actions checked by the services/coordinator/service package when device scope is on.
KNOWN_SCOPE_ACTIONS = (
    "create_task",
    "read_task",
    "hold_task",
    "approval",
    "request_command",
    "revise_goal",
)


class BootstrapError(RuntimeError):
    """Expected bootstrap failure with a user-actionable message."""


# The coordinator is on the internal Docker network / loopback. Never route
# these requests through an ambient HTTP(S)_PROXY configured for the operator's
# desktop or CI environment.
_OPENER = build_opener(ProxyHandler({}))


def _request_json(
    method: str,
    url: str,
    *,
    payload: dict | None,
    headers: dict[str, str],
    timeout: float,
) -> tuple[int, dict]:
    data = None
    request_headers = {"Accept": "application/json", **headers}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    request = Request(url, data=data, method=method, headers=request_headers)
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            raw = response.read()
            status = int(response.status)
    except HTTPError as error:
        raw = error.read()
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            body = {"code": "HTTP_ERROR", "message": raw[:200].decode("utf-8", "replace")}
        code = body.get("code") if isinstance(body, dict) else None
        message = body.get("message") if isinstance(body, dict) else None
        raise BootstrapError(
            f"{method} {url} failed with HTTP {error.code}"
            f"{f' ({code})' if code else ''}: {message or 'no error body'}"
        ) from error
    except URLError as error:
        raise BootstrapError(
            f"{method} {url} failed: {error.reason} (is the coordinator reachable "
            "from this container?)"
        ) from error
    except OSError as error:
        raise BootstrapError(f"{method} {url} failed: {error}") from error
    try:
        parsed = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise BootstrapError(
            f"{method} {url} returned a non-JSON response"
        ) from error
    if not isinstance(parsed, dict):
        raise BootstrapError(f"{method} {url} returned a non-object JSON response")
    return status, parsed


def _normalize_actions(raw: str | None) -> list[str] | None:
    if raw is None or not raw.strip():
        return None
    actions = [item.strip() for item in raw.replace(" ", ",").split(",") if item.strip()]
    if not actions:
        return None
    unknown = [action for action in actions if action not in KNOWN_SCOPE_ACTIONS]
    if unknown:
        raise BootstrapError(
            f"unknown scope action(s): {', '.join(unknown)}; "
            f"expected a subset of: {', '.join(KNOWN_SCOPE_ACTIONS)}"
        )
    return actions


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Bind an ACTIVE device to an OIDC subject for the pilot project.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--subject",
        required=True,
        help="Authenticated subject (the value Caddy injects as X-Authenticated-Subject, "
        "for example the user's email from the IdP).",
    )
    parser.add_argument(
        "--project",
        required=True,
        help="Project id the device binding grants access to (for example P9).",
    )
    parser.add_argument(
        "--coordinator-url",
        default=os.environ.get("AC_COORDINATOR_URL", DEFAULT_COORDINATOR_URL),
        help=f"Coordinator base URL (default: {DEFAULT_COORDINATOR_URL}).",
    )
    parser.add_argument(
        "--identity-header",
        default=os.environ.get("AC_IDENTITY_HEADER", DEFAULT_IDENTITY_HEADER),
        help="Trusted identity header expected by the coordinator.",
    )
    parser.add_argument(
        "--desktop-identity",
        default=DEFAULT_DESKTOP_IDENTITY,
        help=f"Desktop identity recorded on the pairing (default: {DEFAULT_DESKTOP_IDENTITY}).",
    )
    parser.add_argument(
        "--expires-in",
        default="10m",
        help="Pairing ticket lifetime, e.g. 10m or 1h (default: 10m).",
    )
    parser.add_argument(
        "--actions",
        default=None,
        help="Optional comma-separated action allowlist for the binding "
        f"(subset of: {', '.join(KNOWN_SCOPE_ACTIONS)}). Default: all project actions.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=15.0,
        help="HTTP timeout in seconds (default: 15).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the planned calls without contacting the coordinator.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        subject = args.subject.strip()
        project = args.project.strip()
        if not subject:
            raise BootstrapError("--subject must not be empty")
        if not project:
            raise BootstrapError("--project must not be empty")
        if any(ord(char) < 32 or ord(char) == 127 for char in subject):
            raise BootstrapError("--subject contains control characters")
        if not EXPIRES_PATTERN.match(args.expires_in):
            raise BootstrapError("--expires-in must look like 10m or 1h")
        desktop_identity = args.desktop_identity.strip()
        if not desktop_identity:
            raise BootstrapError("--desktop-identity must not be empty")
        actions = _normalize_actions(args.actions)
        scope: dict = {"projectId": project}
        if actions:
            scope["actions"] = actions
        base_url = args.coordinator_url.rstrip("/")
        if not base_url:
            raise BootstrapError("--coordinator-url must not be empty")
        identity_header = args.identity_header.strip()
        if not identity_header:
            raise BootstrapError("--identity-header must not be empty")

        if args.dry_run:
            print("bootstrap-device dry-run (no requests sent)")
            print(f"  coordinator : {base_url}")
            print(f"  subject     : {subject}")
            print(f"  project     : {project}")
            print(f"  scope       : {json.dumps(scope, sort_keys=True)}")
            print(f"  expiresIn   : {args.expires_in}")
            return 0

        pairing_idempotency = f"bootstrap-pair-{uuid.uuid4().hex}"
        _, pairing = _request_json(
            "POST",
            f"{base_url}/v1/pairings",
            payload={
                "projectId": project,
                "desktopIdentity": desktop_identity,
                "expiresIn": args.expires_in,
            },
            headers={"Idempotency-Key": pairing_idempotency},
            timeout=args.timeout,
        )
        pairing_id = pairing.get("pairingId")
        ticket = pairing.get("ticket")
        if not isinstance(pairing_id, str) or not pairing_id:
            raise BootstrapError("coordinator response did not include pairingId")
        if not isinstance(ticket, str) or not ticket:
            raise BootstrapError("coordinator response did not include a pairing ticket")

        confirm_idempotency = f"bootstrap-confirm-{uuid.uuid4().hex}"
        _, device = _request_json(
            "POST",
            f"{base_url}/v1/pairings/{pairing_id}/confirm",
            payload={
                "ticket": ticket,
                "mobileIdentity": subject,
                "confirmation": {"scope": scope},
            },
            headers={
                "Idempotency-Key": confirm_idempotency,
                identity_header: subject,
            },
            timeout=args.timeout,
        )
        safe = {
            key: device.get(key)
            for key in ("deviceId", "pairingId", "projectId", "owner", "status", "scope", "bindingRev")
            if key in device
        }
        print("device binding created")
        print(json.dumps(safe, indent=2, sort_keys=True))
        print(
            "note: the pairing ticket is intentionally not printed; the binding is "
            "now usable by the OIDC subject through the public edge"
        )
        return 0
    except BootstrapError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("error: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
