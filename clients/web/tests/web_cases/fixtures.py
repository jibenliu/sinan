"""Shared HTTP fixtures and coordinator request builders."""

import http.client
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

from services.coordinator.service import Principal
from services.coordinator.tests.helpers import (
    create_task as coordinator_create_task,
    correction_bound_facts,
)


ROOT = Path(__file__).resolve().parents[4]
DIRECT_OPENER = build_opener(ProxyHandler({}))


def create_issue_task(
    service,
    *,
    repo="octo/demo",
    issue_number=7,
    title="Fix <script>login</script> page",
    author="alice",
    project_id="P9",
    node_id="N3",
    scenario_pack_id="dual-approval",
    scenario_pack_version="1.0.0",
):
    """Create an issue-origin task through the coordinator's internal path.

    Web owns no webhook route; these tests exercise the coordinator-created
    `issue_tasks` row and the web proxy's read-only pass-through of
    `issueOrigin` in Q1/Q2/Q8.
    """
    creator = f"github:{repo}#{issue_number}"
    result = coordinator_create_task(
        service,
        project_id=project_id,
        node_id=node_id,
        creator=creator,
        client_task_id=creator,
        idempotency_key=f"github-intake:{repo}#{issue_number}",
        scenario_pack_id=scenario_pack_id,
        scenario_pack_version=scenario_pack_version,
        issue_origin={
            "provider": "github",
            "repo": repo,
            "issueNumber": issue_number,
            "issueUrl": f"https://github.com/{repo}/issues/{issue_number}",
            "title": title,
            "author": author,
            "deliveryId": "delivery-1",
        },
        principal=Principal(
            subject=creator,
            authorized_projects=frozenset({project_id}),
        ),
    )
    if hasattr(result, "response"):
        return result.response
    return result.to_wire()


def prepare_issue_correction_approval(
    service,
    *,
    task_id,
    command_id,
    approval_key,
    repo="octo/demo",
    issue_number=7,
    project_id="P9",
    expires_at="2026-12-22T09:15:00Z",
):
    """Drive an issue task to a pending CORRECTION approval for proxy tests."""
    creator = f"github:{repo}#{issue_number}"
    principal = Principal(
        subject=creator,
        authorized_projects=frozenset({project_id}),
    )
    claimed = service.claim_command(
        command_id, node_id="N3", capability_ref="K1"
    )
    service.submit_receipt(
        command_id,
        run_id=claimed.run_id,
        epoch=claimed.epoch,
        receipt_seq="1",
        status="APPLIED",
    )
    service.hold_task(
        task_id,
        expected_rev=3,
        reason="manual policy hold",
        actor=creator,
        principal=principal,
        idempotency_key=f"ui-hold:{task_id}:3",
    )
    return service.open_approval(
        run_id=claimed.run_id,
        kind="CORRECTION",
        decision_ref="D1",
        expected_task_rev=4,
        bound_facts=correction_bound_facts(
            claimed.run_id, task_id=task_id, expires_at=expires_at
        ),
        choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
        expires_at=expires_at,
        idempotency_key=approval_key,
    )


def context_manifest_v1(
    *,
    goal_version="1",
    p0_digest="sha256:p0-one",
    plan_ref="S1",
    token_value=128,
    included=None,
    omitted=None,
    summary_sources=None,
    renderer=("context-renderer", "1.0.0"),
    created_at="2026-12-23T04:00:00Z",
):
    return {
        "goalVersion": goal_version,
        "planRef": plan_ref,
        "p0Digest": p0_digest,
        "includedEvidence": (
            included
            if included is not None
            else [
                {"kind": "GOAL", "ref": "goal:0"},
                {"kind": "CONSTRAINT", "ref": "constraint:0", "digest": "sha256:c0"},
                {"kind": "EVIDENCE", "ref": "evidence:0", "digest": "sha256:e0"},
            ]
        ),
        "omittedEntries": (
            omitted
            if omitted is not None
            else [{"ref": "cookie:session", "reason": "UNSAFE"}]
        ),
        "summarySources": (
            summary_sources
            if summary_sources is not None
            else [{"ref": "summary:0", "digest": "sha256:s0"}]
        ),
        "renderer": {"name": renderer[0], "version": renderer[1]},
        "tokenEstimate": {"method": "heuristic", "value": token_value},
        "createdAt": created_at,
    }


def http_request(base_url, method, path, *, body=None, headers=None, raw_headers=None):
    """Issue a request and return ``(status, lowercased_headers, body)``.

    ``raw_headers`` accepts ``(name, value)`` pairs so tests can send the same
    header twice (for example a client-supplied spoofed identity header next to
    the one injected by an upstream proxy).
    """

    parsed = urlsplit(base_url)
    connection = http.client.HTTPConnection(
        parsed.hostname,
        parsed.port,
        timeout=10,
    )
    try:
        connection.putrequest(method, path)
        for name, value in (headers or {}).items():
            connection.putheader(name, value)
        for name, value in raw_headers or ():
            connection.putheader(name, value)
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            connection.putheader("Content-Length", str(len(data)))
        connection.endheaders(data)
        response = connection.getresponse()
        payload = response.read()
        response_headers = {
            name.lower(): value for name, value in response.getheaders()
        }
        return response.status, response_headers, payload
    finally:
        connection.close()


class RecordingCoordinator(BaseHTTPRequestHandler):
    """Minimal upstream that records exactly what the web proxy forwarded."""

    def do_GET(self):
        self._record()

    def do_POST(self):
        self._record()

    def do_PUT(self):
        self._record()

    def _record(self):
        length = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(length) if length else b""
        header_pairs = list(self.headers.items())
        self.server.records.append(
            {
                "method": self.command,
                "path": self.path,
                "headers": {
                    name.lower(): value for name, value in header_pairs
                },
                "header_pairs": [
                    (name.lower(), value) for name, value in header_pairs
                ],
                "body": body.decode("utf-8"),
            }
        )
        status, payload = self.server.response
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for name, value in getattr(self.server, "response_headers", {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format, *args):
        return


class RecordingServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, response=(200, {"ok": True}), response_headers=None):
        super().__init__(address, RecordingCoordinator)
        self.records = []
        self.response = response
        self.response_headers = dict(response_headers or {})
