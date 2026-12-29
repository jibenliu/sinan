from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import ProxyHandler, Request, build_opener


NODE_TOKEN_ENV = "AC_NODE_TOKEN"
NODE_TOKEN_HEADER = "X-Node-Token"
NODE_TOKEN_FILE_ENV = "AC_NODE_TOKEN_FILE"
NODE_ID_HEADER = "X-Node-Id"


def _normalize_node_token(value: str, *, label: str) -> str:
    token = value.strip()
    if not token:
        raise ValueError(f"{label} must not be empty")
    if "\r" in token or "\n" in token:
        raise ValueError(f"{label} must not contain CR or LF")
    return token


def _read_node_token_file(path: str | os.PathLike[str]) -> str:
    file_path = Path(path).expanduser()
    try:
        raw = file_path.read_text(encoding="utf-8")
    except OSError as error:
        raise ValueError(
            f"cannot read node token file {file_path}: {error}"
        ) from error
    return _normalize_node_token(raw, label="node token file")


def resolve_node_token(
    explicit: str | None,
    *,
    token_file: str | os.PathLike[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve the node's own protocol token.

    Precedence: explicit value > explicit file > ``AC_NODE_TOKEN`` >
    ``AC_NODE_TOKEN_FILE``. An explicit empty value/file is invalid. An
    empty/whitespace-only environment value is treated as unset so local/dev
    setups can leave it blank without configuring authentication.
    """

    env = os.environ if environ is None else environ
    if explicit is not None:
        return _normalize_node_token(explicit, label="node token")
    if token_file is not None:
        return _read_node_token_file(token_file)
    raw = env.get(NODE_TOKEN_ENV)
    if raw is not None and raw.strip():
        return _normalize_node_token(raw, label=NODE_TOKEN_ENV)
    file_raw = env.get(NODE_TOKEN_FILE_ENV)
    if file_raw is not None and file_raw.strip():
        return _read_node_token_file(file_raw.strip())
    return None


class CoordinatorHttpError(Exception):
    def __init__(
        self,
        status: int,
        *,
        code: str | None = None,
        message: str = "",
        details: Any = None,
    ) -> None:
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.code = code
        self.message = message
        self.details = details


class CoordinatorHttpClient:
    """Synchronous HTTP adapter for the coordinator API.

    The node runtime uses the protocol methods. The additional user methods
    are reusable by desktop/mobile clients and the T42 walkthrough.

    Coordinator transport is direct: ambient ``HTTP_PROXY``/``HTTPS_PROXY``
    environment variables and macOS system proxy settings are bypassed for
    these internal calls so a desktop proxy cannot intercept loopback or
    service-network coordinator traffic. This client never makes arbitrary
    external web requests.

    When a node protocol token is configured (constructor ``node_token`` or
    ``node_token_file``, or ``AC_NODE_TOKEN``/``AC_NODE_TOKEN_FILE``), it is
    sent as ``X-Node-Token`` on node-facing protocol calls and on node-origin
    shared read/hold calls. ``X-Node-Id`` is likewise sent only on those
    node-facing/shared calls when this client has ``node_id``. User-facing
    helper methods send neither header and never use the node token as user
    identity.
    """

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 30.0,
        bundle_timeout: float = 120.0,
        node_id: str | None = None,
        node_token: str | None = None,
        node_token_file: str | os.PathLike[str] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.bundle_timeout = max(1.0, float(bundle_timeout))
        self.node_id = node_id
        self.node_token = resolve_node_token(
            node_token,
            token_file=node_token_file,
        )
        # Empty ProxyHandler mapping disables ambient proxy resolution for
        # this direct coordinator transport only.
        self._opener = build_opener(ProxyHandler({}))

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        actor: str | None = None,
        query: dict[str, Any] | None = None,
        node_protocol: bool = False,
        node_read: bool = False,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        url = self.base_url + path
        if query:
            filtered = {key: value for key, value in query.items() if value is not None}
            if filtered:
                url += "?" + urlencode(filtered)
        headers: dict[str, str] = {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        if actor is not None:
            headers["X-Actor"] = actor
        node_facing = node_protocol or node_read
        if node_facing and self.node_id is not None:
            headers[NODE_ID_HEADER] = self.node_id
        if node_facing and self.node_token is not None:
            # The token identifies this node; on node-marked shared calls the
            # coordinator can derive the node from the token when X-Node-Id is
            # not configured on the client.
            headers[NODE_TOKEN_HEADER] = self.node_token
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = Request(url, data=data, method=method, headers=headers)
        try:
            with self._opener.open(
                request,
                timeout=self.timeout if timeout is None else timeout,
            ) as response:
                raw = response.read()
                return json.loads(raw) if raw else {}
        except HTTPError as error:
            try:
                raw = error.read()
            finally:
                error.close()
            try:
                payload = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                payload = {"message": raw.decode("utf-8", errors="replace")}
            raise CoordinatorHttpError(
                error.code,
                code=payload.get("code"),
                message=str(payload.get("message", error.reason)),
                details=payload.get("details"),
            ) from error
        except URLError as error:
            raise CoordinatorHttpError(0, message=str(error.reason)) from error

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/v1/health")

    def create_task(
        self,
        payload: dict[str, Any],
        *,
        actor: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/v1/tasks",
            body=payload,
            actor=actor,
            idempotency_key=idempotency_key,
        )

    def get_task(self, task_id: str) -> dict[str, Any]:
        return self._request(
            "GET",
            f"/v1/tasks/{quote(task_id, safe='')}",
            node_read=True,
        )

    def latest_run_bundle(self, task_id: str, run_id: str) -> str | None:
        result = self._request(
            "GET", f"/v1/tasks/{quote(task_id, safe='')}/evidence-bundles",
            query={"runId": run_id, "limit": 1}, node_read=True,
        )
        bundles = result.get("bundles") or []
        return bundles[0].get("bundleId") if bundles else None

    def upload_takeover_bundle(
        self,
        takeover_id: str,
        *,
        format: str,
        digest: str,
        size: int,
        archive_base64: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Upload a source-node workspace bundle (node-marked protocol)."""

        if not isinstance(takeover_id, str) or not takeover_id:
            raise ValueError("takeover_id is required")
        return self._request(
            "POST",
            f"/v1/takeovers/{quote(takeover_id, safe='')}/workspace-bundle",
            body={
                "format": format,
                "digest": digest,
                "size": size,
                "archiveBase64": archive_base64,
            },
            idempotency_key=idempotency_key,
            node_protocol=True,
            timeout=self.bundle_timeout,
        )

    def download_takeover_bundle(
        self,
        takeover_id: str,
    ) -> dict[str, Any]:
        """Download a workspace bundle (target-node-only protocol)."""

        if not isinstance(takeover_id, str) or not takeover_id:
            raise ValueError("takeover_id is required")
        return self._request(
            "GET",
            f"/v1/takeovers/{quote(takeover_id, safe='')}/workspace-bundle",
            node_protocol=True,
            timeout=self.bundle_timeout,
        )

    def list_tasks(
        self,
        *,
        project_id: str | None = None,
        creator: str | None = None,
        after_cursor: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            "/v1/tasks",
            query={
                "projectId": project_id,
                "creator": creator,
                "afterCursor": after_cursor,
                "limit": limit,
            },
        )

    def list_context_manifests(
        self,
        task_id: str,
        *,
        run_id: str | None = None,
        after_cursor: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            f"/v1/tasks/{quote(task_id, safe='')}/context-manifests",
            query={
                "runId": run_id,
                "afterCursor": after_cursor,
                "limit": limit,
            },
            node_read=True,
        )

    def hold_task(
        self,
        task_id: str,
        *,
        expected_task_rev: int,
        reason: str | None = None,
        actor: str | None = None,
        idempotency_key: str,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "expectedTaskRev": str(expected_task_rev),
        }
        if reason is not None:
            body["reason"] = reason
        return self._request(
            "POST",
            f"/v1/tasks/{quote(task_id, safe='')}/hold",
            body=body,
            actor=actor,
            idempotency_key=idempotency_key,
            node_read=True,
        )

    def revise_goal(
        self,
        task_id: str,
        payload: dict[str, Any],
        *,
        actor: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/v1/tasks/{quote(task_id, safe='')}/goals",
            body=payload,
            actor=actor,
            idempotency_key=idempotency_key,
        )

    def list_nodes(
        self,
        project_id: str,
        *,
        harness: str | None = None,
        required_mode: str | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            f"/v1/projects/{quote(project_id, safe='')}/nodes",
            query={"harness": harness, "requiredMode": required_mode},
        )

    def register_project(
        self,
        node_id: str,
        *,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Register/reconcile a Host-owned project binding (node protocol)."""
        return self._request(
            "POST",
            f"/v1/nodes/{quote(node_id, safe='')}/projects",
            body=payload,
            idempotency_key=idempotency_key,
            node_protocol=True,
        )

    def remove_project(
        self,
        node_id: str,
        project_id: str,
        *,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Retire a Host-owned project binding (node protocol)."""
        return self._request(
            "DELETE",
            f"/v1/nodes/{quote(node_id, safe='')}/projects/"
            f"{quote(project_id, safe='')}",
            idempotency_key=idempotency_key,
            node_protocol=True,
        )

    def heartbeat(
        self,
        node_id: str,
        *,
        device_version: str,
        capabilities: list[dict[str, Any]],
        current_lease: dict[str, Any],
        last_cursor: str,
        project_id: str | None = None,
        harness: str | None = None,
        capability_ref: str | None = None,
        acceptance_facts: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "deviceVersion": device_version,
            "capabilities": capabilities,
            "currentLease": current_lease,
            "lastCursor": last_cursor,
        }
        if acceptance_facts is not None:
            body["acceptanceFacts"] = acceptance_facts
        if project_id is not None:
            body["projectId"] = project_id
        if harness is not None:
            body["harness"] = harness
        if capability_ref is not None:
            body["capabilityRef"] = capability_ref
        return self._request(
            "PUT",
            f"/v1/nodes/{quote(node_id, safe='')}/heartbeat",
            body=body,
            idempotency_key=f"heartbeat:{node_id}:{last_cursor}",
            node_protocol=True,
        )

    def pull_commands(
        self,
        node_id: str,
        *,
        after_cursor: str = "0",
        wait_seconds: int = 0,
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            f"/v1/nodes/{quote(node_id, safe='')}/commands",
            query={
                "afterCursor": after_cursor,
                "waitSeconds": wait_seconds,
            },
            node_protocol=True,
        )

    def report_output_receipt(
        self, node_id: str, run_id: str, payload: dict[str, Any],
    ) -> dict[str, Any]:
        return self._request(
            "PUT",
            f"/v1/nodes/{quote(node_id, safe='')}/output-receipts/{quote(run_id, safe='')}",
            body=payload, idempotency_key=f"output:{run_id}",
            node_protocol=True, timeout=min(self.timeout, 3.0),
        )

    def report_output_apply(
        self, node_id: str, run_id: str, payload: dict[str, Any],
    ) -> dict[str, Any]:
        attempt = payload.get("attempt")
        return self._request(
            "PUT",
            f"/v1/nodes/{quote(node_id, safe='')}/output-apply/{quote(run_id, safe='')}",
            body=payload,
            idempotency_key=f"output-apply:{run_id}:{attempt}",
            node_protocol=True, timeout=min(self.timeout, 3.0),
        )

    def read_output_task(self, task_id: str) -> dict[str, Any]:
        return self._request(
            "GET", f"/v1/tasks/{quote(task_id, safe='')}",
            node_read=True, timeout=min(self.timeout, 3.0),
        )

    def report_development_session(
        self,
        node_id: str,
        *,
        session_id: str,
        task_id: str,
        run_id: str,
        branch: str,
        state: str,
        base_ref: str | None = None,
        base_commit: str | None = None,
        head_commit: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Report a finalized development session state (node protocol)."""
        for name, value in {
            "node_id": node_id,
            "session_id": session_id,
            "task_id": task_id,
            "run_id": run_id,
            "branch": branch,
            "state": state,
        }.items():
            if not isinstance(value, str) or not value:
                raise ValueError(f"{name} is required")
        body: dict[str, Any] = {
            "sessionId": session_id,
            "taskId": task_id,
            "runId": run_id,
            "branch": branch,
            "state": state,
        }
        if base_ref is not None:
            body["baseRef"] = base_ref
        if base_commit is not None:
            body["baseCommit"] = base_commit
        if head_commit is not None:
            body["headCommit"] = head_commit
        if idempotency_key is None:
            idempotency_key = (
                f"session-report:{node_id}:{run_id}:{state}:"
                f"{head_commit or 'none'}"
            )
        return self._request(
            "POST",
            f"/v1/nodes/{quote(node_id, safe='')}/development-sessions/reports",
            body=body,
            idempotency_key=idempotency_key,
            node_protocol=True,
        )

    def claim_command(
        self,
        command_id: str,
        *,
        node_id: str,
        capability_ref: str,
        expected_epoch: int | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "nodeId": node_id,
            "capabilityRef": capability_ref,
        }
        if expected_epoch is not None:
            body["expectedEpoch"] = str(expected_epoch)
        return self._request(
            "POST",
            f"/v1/commands/{quote(command_id, safe='')}/claim",
            body=body,
            idempotency_key=f"claim:{command_id}:{node_id}",
            node_protocol=True,
        )

    def get_command(self, command_id: str) -> dict[str, Any]:
        return self._request(
            "GET",
            f"/v1/commands/{quote(command_id, safe='')}",
            node_read=True,
        )

    def request_command(
        self,
        task_id: str,
        *,
        expected_task_rev: int,
        run_id: str,
        epoch: int,
        kind: str,
        reason: str,
        actor: str | None = None,
        idempotency_key: str,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/v1/tasks/{quote(task_id, safe='')}/commands",
            body={
                "expectedTaskRev": str(expected_task_rev),
                "runId": run_id,
                "epoch": str(epoch),
                "kind": kind,
                "reason": reason,
            },
            actor=actor,
            idempotency_key=idempotency_key,
        )

    def submit_receipt(
        self,
        command_id: str,
        *,
        run_id: str,
        epoch: int,
        receipt_seq: str,
        status: str,
        native_ref: str | None = None,
        observed_at: str | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "runId": run_id,
            "epoch": str(epoch),
            "receiptSeq": receipt_seq,
            "status": status,
        }
        if native_ref is not None:
            body["nativeRef"] = native_ref
        if observed_at is not None:
            body["observedAt"] = observed_at
        if reason is not None:
            body["reason"] = reason
        return self._request(
            "POST",
            f"/v1/commands/{quote(command_id, safe='')}/receipts",
            body=body,
            idempotency_key=(
                f"receipt:{command_id}:{run_id}:{epoch}:{receipt_seq}:{status}"
            ),
            node_protocol=True,
        )

    def consume_command(
        self,
        command_id: str,
        *,
        run_id: str,
        epoch: int,
        observed_workspace_rev: str,
        bound_digest: str,
        capability_ref: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/v1/commands/{quote(command_id, safe='')}/consume",
            body={
                "runId": run_id,
                "epoch": str(epoch),
                "observedWorkspaceRev": observed_workspace_rev,
                "boundDigest": bound_digest,
                "capabilityRef": capability_ref,
            },
            idempotency_key=idempotency_key,
            node_protocol=True,
        )

    def open_approval(
        self,
        *,
        run_id: str,
        kind: str,
        decision_ref: str,
        expected_task_rev: int,
        bound_facts: dict[str, Any],
        choices: list[str],
        expires_at: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/v1/runs/{quote(run_id, safe='')}/approvals",
            body={
                "kind": kind,
                "decisionRef": decision_ref,
                "expectedTaskRev": str(expected_task_rev),
                "boundFacts": bound_facts,
                "choices": choices,
                "expiresAt": expires_at,
            },
            idempotency_key=idempotency_key,
            node_protocol=True,
        )

    def get_approval(self, approval_id: str) -> dict[str, Any]:
        return self._request(
            "GET",
            f"/v1/approvals/{quote(approval_id, safe='')}",
            node_read=True,
        )

    def decide_approval(
        self,
        approval_id: str,
        *,
        choice: str,
        expected_task_rev: int,
        expected_approval_rev: int,
        bound_digest: str,
        actor: str,
        reason: str | None = None,
        idempotency_key: str,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "choice": choice,
            "expectedTaskRev": str(expected_task_rev),
            "expectedApprovalRev": str(expected_approval_rev),
            "boundDigest": bound_digest,
        }
        if reason is not None:
            body["reason"] = reason
        return self._request(
            "POST",
            f"/v1/approvals/{quote(approval_id, safe='')}/decisions",
            body=body,
            actor=actor,
            idempotency_key=idempotency_key,
        )

    def ingest_events(
        self,
        run_id: str,
        *,
        epoch: str,
        stream_id: str,
        events: list[dict[str, Any]],
        idempotency_key: str,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/v1/runs/{quote(run_id, safe='')}/events",
            body={
                "epoch": epoch,
                "streamId": stream_id,
                "events": events,
            },
            idempotency_key=idempotency_key,
            node_protocol=True,
        )

    def register_attempt(
        self, run_id: str, *, body: dict[str, Any], idempotency_key: str,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/v1/acceptance/runs/{quote(run_id, safe='')}/attempts",
            body=body,
            idempotency_key=idempotency_key,
            node_protocol=True,
        )

    def submit_bundle(
        self,
        run_id: str,
        *,
        workspace_rev: str,
        goal_version: str,
        plan_ref: str,
        bundle_ref: str,
        assertion_results: list[dict[str, Any]],
        artifact_ref: str,
        idempotency_key: str,
        workspace_preview: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "workspaceRev": workspace_rev,
            "goalVersion": goal_version,
            "planRef": plan_ref,
            "bundleRef": bundle_ref,
            "assertionResults": assertion_results,
            "artifactRef": artifact_ref,
        }
        if workspace_preview is not None:
            body["workspacePreview"] = workspace_preview
        return self._request(
            "POST",
            f"/v1/runs/{quote(run_id, safe='')}/bundles",
            body=body,
            idempotency_key=idempotency_key,
            node_protocol=True,
        )

    def store_context_manifest(
        self,
        run_id: str,
        *,
        manifest: dict[str, Any],
        command_id: str | None = None,
        idempotency_key: str,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"manifest": manifest}
        if command_id is not None:
            body["commandId"] = command_id
        return self._request(
            "POST",
            f"/v1/runs/{quote(run_id, safe='')}/context-manifests",
            body=body,
            idempotency_key=idempotency_key,
            node_protocol=True,
        )

    def create_pairing(
        self,
        *,
        project_id: str,
        desktop_identity: str,
        expires_in: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/v1/pairings",
            body={
                "projectId": project_id,
                "desktopIdentity": desktop_identity,
                "expiresIn": expires_in,
            },
            idempotency_key=idempotency_key,
        )

    def confirm_pairing(
        self,
        pairing_id: str,
        *,
        ticket: str,
        mobile_identity: str,
        confirmation: dict[str, Any],
        idempotency_key: str,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/v1/pairings/{quote(pairing_id, safe='')}/confirm",
            body={
                "ticket": ticket,
                "mobileIdentity": mobile_identity,
                "confirmation": confirmation,
            },
            idempotency_key=idempotency_key,
        )

    def revoke_device(
        self,
        device_id: str,
        *,
        expected_device_rev: str,
        reason: str,
        actor: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/v1/devices/{quote(device_id, safe='')}/revoke",
            body={
                "expectedDeviceRev": expected_device_rev,
                "reason": reason,
            },
            actor=actor,
            idempotency_key=idempotency_key,
        )
