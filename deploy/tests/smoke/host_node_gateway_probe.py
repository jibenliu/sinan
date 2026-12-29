#!/usr/bin/env python3
"""Loopback probe for the supported host-node gateway (deploy/caddy/host-node-gateway.Caddyfile).

Used by deploy/tests/smoke/run_host_node_codex_smoke.sh (opt-in real model
smoke) to prove, from the host side, that:

* the loopback gateway exposes node protocol paths to the coordinator;
* per-node tokens are enforced (missing 401, wrong/foreign 403);
* client-supplied node identity (X-Node-Id), trusted identity headers and
  cookies are stripped/ignored (coordinator derives identity from the token);
* user API, health, user Q6 and non-allowlisted methods/paths are blocked by
  the gateway itself (403) and never proxied.

Token values are read from files and never printed or passed on the command
line. Output contains only labels and HTTP statuses.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
import urllib.error
import urllib.request
from typing import Any

HEARTBEAT_BODY = {
    "deviceVersion": "host-node-gateway-probe",
    "capabilities": [],
    "currentLease": {},
    "lastCursor": "0",
    "projectId": "P9",
    "harness": "codex",
    "capabilityRef": "K1",
}


class Probe:
    def __init__(self, base_url: str, n3_token: str, n10_token: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.n3_token = n3_token
        self.n10_token = n10_token
        self.failures: list[str] = []
        self.passed = 0

    def request(
        self,
        method: str,
        path: str,
        *,
        token: str | None = None,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, str]:
        request_headers = dict(headers or {})
        if token is not None:
            request_headers["X-Node-Token"] = token
        if body is not None:
            request_headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.base_url + path,
            data=body,
            method=method,
            headers=request_headers,
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return response.status, response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode("utf-8", "replace")

    def check(
        self,
        label: str,
        method: str,
        path: str,
        *,
        token: str | None = None,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        want: int,
        expect_code: str | None = None,
        expect_gateway_block: bool = False,
        expect_substring: str | None = None,
    ) -> None:
        status, text = self.request(
            method, path, token=token, body=body, headers=headers
        )
        ok = status == want
        if expect_code is not None:
            try:
                payload: Any = json.loads(text)
            except json.JSONDecodeError:
                payload = {}
            ok = ok and isinstance(payload, dict) and payload.get("code") == expect_code
        if expect_gateway_block:
            ok = ok and "host-node gateway" in text
        if expect_substring is not None:
            ok = ok and expect_substring in text
        print(f"    {'PASS' if ok else 'FAIL'} [{status} want {want}] {label}")
        if ok:
            self.passed += 1
        else:
            self.failures.append(label)
            print(f"      response: {text[:160]}")

    def run_pre(self) -> None:
        # Node path works through the gateway; missing/wrong/foreign tokens are
        # rejected by the coordinator's per-node check.
        self.check(
            "PUT /v1/nodes/N3/heartbeat with N3 token -> 200",
            "PUT",
            "/v1/nodes/N3/heartbeat",
            token=self.n3_token,
            body=json.dumps(HEARTBEAT_BODY).encode(),
            headers={"Idempotency-Key": "gateway-probe-hb-n3"},
            want=200,
        )
        self.check(
            "GET /v1/nodes/N3/commands missing token -> 401 NODE_UNAUTHENTICATED",
            "GET",
            "/v1/nodes/N3/commands?afterCursor=0&waitSeconds=0",
            want=401,
            expect_code="NODE_UNAUTHENTICATED",
        )
        self.check(
            "GET /v1/nodes/N3/commands wrong token -> 403 NODE_FORBIDDEN",
            "GET",
            "/v1/nodes/N3/commands?afterCursor=0&waitSeconds=0",
            token="wrong-token",
            want=403,
            expect_code="NODE_FORBIDDEN",
        )
        self.check(
            "GET /v1/nodes/N3/commands with N10 token -> 403 NODE_FORBIDDEN",
            "GET",
            "/v1/nodes/N3/commands?afterCursor=0&waitSeconds=0",
            token=self.n10_token,
            want=403,
            expect_code="NODE_FORBIDDEN",
        )
        # X-Node-Id is stripped by the gateway: identity comes from the token.
        self.check(
            "N10 heartbeat with N10 token + spoofed X-Node-Id N3/identity -> 200",
            "PUT",
            "/v1/nodes/N10/heartbeat",
            token=self.n10_token,
            body=json.dumps(HEARTBEAT_BODY).encode(),
            headers={
                "Idempotency-Key": "gateway-probe-hb-n10-spoof-ignored",
                "X-Node-Id": "N3",
                "X-Authenticated-Subject": "spoofed-host-node@evil.test",
                "X-Authenticated-Projects": "P99",
                "X-Actor": "spoofed-host-node",
            },
            want=200,
        )
        self.check(
            "N10 heartbeat with N3 token + spoofed X-Node-Id N10 -> 403",
            "PUT",
            "/v1/nodes/N10/heartbeat",
            token=self.n3_token,
            body=json.dumps(HEARTBEAT_BODY).encode(),
            headers={
                "Idempotency-Key": "gateway-probe-hb-n10-spoof-rejected",
                "X-Node-Id": "N10",
            },
            want=403,
            expect_code="NODE_FORBIDDEN",
        )
        # User API / health / Q6 / management endpoints must never be reachable.
        blocked = [
            ("GET", "/v1/health"),
            ("GET", "/v1/projects/P9/nodes"),
            ("GET", "/v1/tasks"),
            ("POST", "/v1/tasks"),
            ("GET", "/v1/tasks/T1/context-manifests"),
            ("POST", "/v1/tasks/T1/goals"),
            ("POST", "/v1/tasks/T1/commands"),
            ("POST", "/v1/approvals/A1/decisions"),
            ("POST", "/v1/pairings"),
            ("POST", "/v1/devices/D1/revoke"),
            ("GET", "/v1/unknown"),
            ("GET", "/v1/nodes/N3/heartbeat"),  # wrong method
        ]
        for method, path in blocked:
            self.check(
                f"{method} {path} blocked by gateway -> 403",
                method,
                path,
                token=self.n3_token if method == "POST" and path in {"/v1/tasks", "/v1/tasks/T1/goals", "/v1/tasks/T1/commands", "/v1/approvals/A1/decisions", "/v1/pairings", "/v1/devices/D1/revoke"} else None,
                body=b"{}" if method in {"POST", "PUT"} else None,
                headers={
                    "Cookie": "sinan_smoke=carol@example.com; sinan_smoke_groups=P9",
                    "X-Authenticated-Subject": "spoofed-host-node@evil.test",
                    "X-Authenticated-Projects": "P9",
                    "X-Actor": "spoofed-host-node",
                },
                want=403,
                expect_gateway_block=True,
            )

    def run_task(self, task_id: str) -> None:
        # Node-marked task read: valid N3 token works even with spoofed
        # X-Node-Id/identity headers (gateway strips them; coordinator derives
        # N3 from the token and checks task assignment).
        status, text = self.request(
            "GET",
            f"/v1/tasks/{task_id}",
            token=self.n3_token,
            headers={
                "X-Node-Id": "N99",
                "X-Authenticated-Subject": "spoofed-host-node@evil.test",
                "X-Authenticated-Projects": "P99",
                "Cookie": "sinan_smoke=carol@example.com",
            },
        )
        ok = status == 200
        if ok:
            try:
                payload = json.loads(text)
                ok = payload.get("taskId") == task_id and payload.get("creator") == "carol@example.com"
            except json.JSONDecodeError:
                ok = False
        print(f"    {'PASS' if ok else 'FAIL'} [{status} want 200] node-marked GET task with N3 token + spoofed headers")
        if ok:
            self.passed += 1
        else:
            self.failures.append("node-marked task read")
            print(f"      response: {text[:160]}")

        self.check(
            "node-marked GET task with N10 token + spoofed X-Node-Id N3 -> 403",
            "GET",
            f"/v1/tasks/{task_id}",
            token=self.n10_token,
            headers={"X-Node-Id": "N3"},
            want=403,
            expect_code="NODE_FORBIDDEN",
        )
        self.check(
            "GET task with no node token + spoofed identity/cookie -> 401/403 (never user auth)",
            "GET",
            f"/v1/tasks/{task_id}",
            headers={
                "X-Node-Id": "N3",
                "X-Authenticated-Subject": "carol@example.com",
                "X-Authenticated-Projects": "P9",
                "Cookie": "sinan_smoke=carol@example.com",
            },
            want=401,
            expect_code="UNAUTHENTICATED",
        )
        self.check(
            "user Q6 GET task context-manifests blocked by gateway even with N3 token -> 403",
            "GET",
            f"/v1/tasks/{task_id}/context-manifests",
            token=self.n3_token,
            headers={"X-Node-Id": "N3"},
            want=403,
            expect_gateway_block=True,
        )

    def finish(self) -> int:
        if self.failures:
            print(f"  gateway probe FAILED: {len(self.failures)} check(s): {', '.join(self.failures)}")
            return 1
        print(f"  gateway probe: {self.passed} check(s) passed")
        return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gateway-url", required=True)
    parser.add_argument("--n3-token-file", required=True)
    parser.add_argument("--n10-token-file", required=True)
    parser.add_argument("--phase", choices=["pre", "task"], required=True)
    parser.add_argument("--task-id", default="")
    args = parser.parse_args()
    n3 = pathlib.Path(args.n3_token_file).read_text(encoding="utf-8").strip()
    n10 = pathlib.Path(args.n10_token_file).read_text(encoding="utf-8").strip()
    probe = Probe(args.gateway_url, n3, n10)
    if args.phase == "pre":
        probe.run_pre()
    else:
        if not args.task_id:
            parser.error("--task-id is required for --phase task")
        probe.run_task(args.task_id)
    return probe.finish()


if __name__ == "__main__":
    raise SystemExit(main())
