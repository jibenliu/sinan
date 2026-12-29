"""Node/verifier protocol handlers: heartbeats, commands, runs and acceptance workers."""

from __future__ import annotations

from typing import Any

from ..acceptance import attempts
from .helpers import (
    _acceptance_body,
    _as_int,
    _error,
    _json_object,
    _optional_string,
    _query_value,
    _require_fields,
    _require_idempotency,
)
from .node_auth import (
    NODE_ID_HEADER,
    NODE_TOKEN_HEADER,
    _node_token_matches,
)
from ..service import ServiceError, ValidationError


class NodeProtocolMixin:
    """Node protocol receipts, pulls, events, bundles, manifests and takeover bundles."""

    def _verification_route(self, method, parts, headers, body):
        run_id = parts[2]
        routes = self.service.acceptance
        node, verifier = None, None
        if "x-verifier-token" in headers:
            token = headers["x-verifier-token"]
            verifier = next((name for name, secrets in self.verifier_tokens.items()
                             if _node_token_matches(token, secrets)), None)
            if not verifier or NODE_TOKEN_HEADER in headers:
                raise ServiceError("VERIFIER_FORBIDDEN", "invalid verifier identity", status=403)
        else:
            node = self._authenticate_per_node(
                headers, [headers[NODE_ID_HEADER]] if headers.get(NODE_ID_HEADER) else [], self._run_node(run_id),
            )
        if method == "GET" and len(parts) == 5 and parts[3] == "attempts":
            return 200, attempts.read_attempt(routes, run_id, parts[4], node=node, verifier=verifier)
        if method == "POST" and len(parts) == 4:
            key = _require_idempotency(headers)
            if parts[3] == "attempts" and node:
                return 201, attempts.register(routes, node, run_id, _acceptance_body(body), key)
            if parts[3] == "bundles" and verifier:
                return 201, attempts.settle(routes, verifier, run_id, _acceptance_body(body, 512), key)
            raise ServiceError("WORKER_FORBIDDEN", "worker role does not allow this operation", status=403)
        return _error(404, "NOT_FOUND", "route not found")

    def _heartbeat(
        self,
        node_id: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        _require_idempotency(headers)
        payload = _json_object(body)
        _require_fields(
            payload,
            ("deviceVersion", "capabilities", "currentLease", "lastCursor"),
        )
        result = self.service.heartbeat(
            node_id,
            device_version=payload["deviceVersion"],
            capabilities=payload["capabilities"],
            current_lease=payload["currentLease"],
            last_cursor=payload["lastCursor"],
            project_id=_optional_string(payload, "projectId"),
            harness=_optional_string(payload, "harness"),
            capability_ref=_optional_string(payload, "capabilityRef"),
            acceptance_facts=payload.get("acceptanceFacts"),
        )
        return 200, result

    def _pull_commands(
        self,
        node_id: str,
        path: str,
    ) -> tuple[int, dict[str, Any]]:
        after_cursor = _query_value(path, "afterCursor", "0") or "0"
        wait_seconds = _as_int(
            _query_value(path, "waitSeconds", "0") or "0",
            "waitSeconds",
        )
        result = self.service.pull_commands(
            node_id,
            after_cursor=after_cursor,
            wait_seconds=wait_seconds,
        )
        return 200, result

    def _record_output_receipt(
        self, node_id: str, run_id: str, headers: dict[str, str], body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        if _require_idempotency(headers) != f"output:{run_id}":
            raise ValidationError("Idempotency-Key must be output:<runId>")
        return 200, self.service.record_output_receipt(node_id, run_id, _json_object(body))

    def _record_output_apply(
        self, node_id: str, run_id: str, headers: dict[str, str], body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        payload = _json_object(body)
        _require_fields(
            payload,
            (
                "taskId", "projectId", "status", "reasonCode",
                "attempt", "conflictCount", "conflictPaths",
            ),
        )
        attempt = payload.get("attempt")
        if type(attempt) is not int:
            raise ValidationError("attempt must be an integer")
        if _require_idempotency(headers) != f"output-apply:{run_id}:{attempt}":
            raise ValidationError("Idempotency-Key must be output-apply:<runId>:<attempt>")
        return 200, self.service.record_output_apply(node_id, run_id, payload)

    def _report_development_session(
        self,
        node_id: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        idempotency_key = _require_idempotency(headers)
        payload = _json_object(body)
        _require_fields(
            payload,
            ("sessionId", "taskId", "runId", "branch", "state"),
        )
        result = self.service.report_development_session(
            node_id,
            session_id=payload["sessionId"],
            task_id=payload["taskId"],
            run_id=payload["runId"],
            branch=payload["branch"],
            state=payload["state"],
            base_ref=payload.get("baseRef"),
            base_commit=payload.get("baseCommit"),
            head_commit=payload.get("headCommit"),
            idempotency_key=idempotency_key,
        )
        return 200, result

    def _open_approval(
        self,
        run_id: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        idempotency_key = _require_idempotency(headers)
        payload = _json_object(body)
        _require_fields(
            payload,
            (
                "kind",
                "decisionRef",
                "expectedTaskRev",
                "boundFacts",
                "choices",
                "expiresAt",
            ),
        )
        result = self.service.open_approval(
            run_id=run_id,
            kind=payload["kind"],
            decision_ref=payload["decisionRef"],
            expected_task_rev=_as_int(payload["expectedTaskRev"], "expectedTaskRev"),
            bound_facts=payload["boundFacts"],
            choices=payload["choices"],
            expires_at=payload["expiresAt"],
            idempotency_key=idempotency_key,
        )
        return 201, result

    def _ingest_events(
        self,
        run_id: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        idempotency_key = _require_idempotency(headers)
        payload = _json_object(body)
        _require_fields(payload, ("epoch", "streamId", "events"))
        result = self.service.ingest_events(
            run_id,
            epoch=payload["epoch"],
            stream_id=payload["streamId"],
            events=payload["events"],
            idempotency_key=idempotency_key,
        )
        return 200, result

    def _submit_bundle(
        self,
        run_id: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        idempotency_key = _require_idempotency(headers)
        payload = _json_object(body)
        _require_fields(
            payload,
            (
                "workspaceRev",
                "goalVersion",
                "planRef",
                "bundleRef",
                "assertionResults",
                "artifactRef",
            ),
        )
        result = self.service.submit_bundle(
            run_id,
            workspace_rev=payload["workspaceRev"],
            goal_version=payload["goalVersion"],
            plan_ref=payload["planRef"],
            bundle_ref=payload["bundleRef"],
            assertion_results=payload["assertionResults"],
            artifact_ref=payload["artifactRef"],
            idempotency_key=idempotency_key,
            workspace_preview=payload.get("workspacePreview"),
        )
        return 201, result

    def _store_context_manifest(
        self,
        run_id: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        idempotency_key = _require_idempotency(headers)
        payload = _json_object(body)
        _require_fields(payload, ("manifest",))
        command_id = payload.get("commandId")
        if command_id is not None and (
            not isinstance(command_id, str) or not command_id.strip()
        ):
            raise ValidationError("commandId must be a non-empty string")
        result = self.service.store_context_manifest(
            run_id,
            manifest=payload["manifest"],
            command_id=command_id,
            idempotency_key=idempotency_key,
        )
        return 201, result

    def _claim_command(
        self,
        command_id: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        _require_idempotency(headers)
        payload = _json_object(body)
        _require_fields(payload, ("nodeId", "capabilityRef"))
        expected_epoch = payload.get("expectedEpoch")
        if expected_epoch is not None:
            expected_epoch = _as_int(expected_epoch, "expectedEpoch")
        result = self.service.claim_command(
            command_id,
            node_id=payload["nodeId"],
            capability_ref=payload["capabilityRef"],
            expected_epoch=expected_epoch,
        )
        return 200, result.to_wire()

    def _submit_receipt(
        self,
        command_id: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        _require_idempotency(headers)
        payload = _json_object(body)
        _require_fields(payload, ("runId", "epoch", "receiptSeq", "status"))
        result = self.service.submit_receipt(
            command_id,
            run_id=payload["runId"],
            epoch=_as_int(payload["epoch"], "epoch"),
            receipt_seq=str(payload["receiptSeq"]),
            status=payload["status"],
            native_ref=payload.get("nativeRef"),
            observed_at=payload.get("observedAt"),
            reason=payload.get("reason"),
        )
        return 200, result.to_wire()

    def _consume_command(
        self,
        command_id: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        idempotency_key = _require_idempotency(headers)
        payload = _json_object(body)
        _require_fields(
            payload,
            (
                "runId",
                "epoch",
                "observedWorkspaceRev",
                "boundDigest",
                "capabilityRef",
            ),
        )
        result = self.service.consume_command(
            command_id,
            run_id=payload["runId"],
            epoch=_as_int(payload["epoch"], "epoch"),
            observed_workspace_rev=payload["observedWorkspaceRev"],
            bound_digest=payload["boundDigest"],
            capability_ref=payload["capabilityRef"],
            idempotency_key=idempotency_key,
        )
        return 200, result

    def _takeover_node_identity(self, headers: dict[str, str]) -> str:
        node_id = headers.get(NODE_ID_HEADER, "").strip()
        if not node_id:
            raise ServiceError(
                "NODE_UNAUTHENTICATED",
                "node identity is required for takeover bundle endpoints",
                status=401,
            )
        return node_id

    def _upload_takeover_bundle(
        self,
        takeover_id: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        node_id = self._takeover_node_identity(headers)
        payload = _json_object(body)
        allowed_fields = {"format", "digest", "size", "archiveBase64"}
        unknown = sorted(set(payload) - allowed_fields)
        if unknown:
            raise ValidationError(
                "unknown field(s): " + ", ".join(unknown)
            )
        _require_fields(
            payload,
            ("format", "digest", "size", "archiveBase64"),
        )
        size = _as_int(payload["size"], "size")
        result = self.service.upload_takeover_bundle(
            takeover_id,
            format=payload["format"],
            digest=payload["digest"],
            size=size,
            archive_base64=payload["archiveBase64"],
            node_id=node_id,
        )
        return 200, result

    def _download_takeover_bundle(
        self,
        takeover_id: str,
        headers: dict[str, str],
    ) -> tuple[int, dict[str, Any]]:
        node_id = self._takeover_node_identity(headers)
        return 200, self.service.download_takeover_bundle(
            takeover_id,
            node_id=node_id,
        )
