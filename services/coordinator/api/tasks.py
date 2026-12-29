"""User-facing task, approval, device/pairing and task-control handlers."""

from __future__ import annotations

from typing import Any

from .helpers import (
    _as_int,
    _json_object,
    _query_value,
    _require_fields,
    _require_idempotency,
)
from .node_auth import NODE_ID_HEADER, _has_node_marker
from ..service import ServiceError, ValidationError


class TasksMixin:
    """Task lifecycle, controls, approvals, reads, pairing and device revocation."""

    def _create_task(
        self,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        idempotency_key = _require_idempotency(headers)
        principal = self._principal(headers)
        payload = _json_object(body)
        _require_fields(
            payload,
            (
                "clientTaskId",
                "projectId",
                "nodeId",
                "harness",
                "mode",
                "capabilityRef",
                "goal",
                "sopRef",
            ),
        )
        if "approvalPolicy" in payload and payload["approvalPolicy"] is None:
            raise ValidationError("approvalPolicy must be an object")
        if "expectedSessionVersion" in payload and payload["expectedSessionVersion"] is None:
            raise ValidationError("expectedSessionVersion must be an object")
        result = self.service.create_task(
            project_id=payload["projectId"],
            creator=principal.subject,
            client_task_id=payload["clientTaskId"],
            goal=payload["goal"],
            node_id=payload["nodeId"],
            harness=payload["harness"],
            mode=payload["mode"],
            capability_ref=payload["capabilityRef"],
            sop_ref=payload["sopRef"],
            idempotency_key=idempotency_key,
            principal=principal,
            scenario_pack_id=payload.get("scenarioPackId"),
            scenario_pack_version=payload.get("scenarioPackVersion"),
            approval_policy=payload.get("approvalPolicy"),
            delivery_type=payload.get("deliveryType"),
            workspace_mode=payload.get("workspaceMode"),
            development_session=payload.get("developmentSession"),
            expected_session_version=payload.get("expectedSessionVersion"),
        )
        return 201, result.to_wire()

    def _create_pairing(
        self,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        idempotency_key = _require_idempotency(headers)
        payload = _json_object(body)
        _require_fields(
            payload,
            ("projectId", "desktopIdentity", "expiresIn"),
        )
        result = self.service.create_pairing(
            project_id=payload["projectId"],
            desktop_identity=payload["desktopIdentity"],
            expires_in=payload["expiresIn"],
            idempotency_key=idempotency_key,
        )
        return 201, result

    def _confirm_pairing(
        self,
        pairing_id: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        idempotency_key = _require_idempotency(headers)
        payload = _json_object(body)
        _require_fields(
            payload,
            ("ticket", "mobileIdentity", "confirmation"),
        )
        authenticated_subject = (
            self._principal(headers).subject
            if self.service.enforce_pairing_identity
            else None
        )
        result = self.service.confirm_pairing(
            pairing_id,
            ticket=payload["ticket"],
            mobile_identity=payload["mobileIdentity"],
            confirmation=payload["confirmation"],
            idempotency_key=idempotency_key,
            authenticated_subject=authenticated_subject,
        )
        return 200, result

    def _revoke_device(
        self,
        device_id: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        idempotency_key = _require_idempotency(headers)
        actor = self._principal(headers).subject
        payload = _json_object(body)
        _require_fields(
            payload,
            ("expectedDeviceRev", "reason"),
        )
        result = self.service.revoke_device(
            device_id,
            expected_device_rev=payload["expectedDeviceRev"],
            reason=payload["reason"],
            actor=actor,
            idempotency_key=idempotency_key,
        )
        return 200, result

    def _get_task(
        self,
        task_id: str,
        headers: dict[str, str],
    ) -> tuple[int, dict[str, Any]]:
        if self.service.enforce_device_scope:
            node_id = headers.get("x-node-id", "").strip()
            if node_id:
                return 200, self.service.get_task(
                    task_id,
                    node_id=node_id,
                )
            principal = self._principal(headers)
            return 200, self.service.get_task(task_id, principal=principal)
        return 200, self.service.get_task(task_id)

    def _get_run_handoff(
        self,
        run_id: str,
        headers: dict[str, str],
    ) -> tuple[int, dict[str, Any]]:
        if self.service.enforce_device_scope:
            node_id = headers.get(NODE_ID_HEADER, "").strip()
            if node_id:
                result = self.service.get_run_handoff(
                    run_id,
                    node_id=node_id,
                )
            else:
                principal = self._principal(headers)
                result = self.service.get_run_handoff(
                    run_id,
                    principal=principal,
                )
        else:
            result = self.service.get_run_handoff(run_id)
        return 200, result

    def _get_task_events(
        self,
        task_id: str,
        path: str,
        headers: dict[str, str],
    ) -> tuple[int, dict[str, Any]]:
        after_cursor = _query_value(path, "afterCursor")
        limit = _as_int(
            _query_value(path, "limit", "50") or "50",
            "limit",
        )
        kind = _query_value(path, "kind")
        if self.service.enforce_device_scope:
            node_id = headers.get("x-node-id", "").strip()
            if node_id:
                result = self.service.get_task_events(
                    task_id,
                    after_cursor=after_cursor,
                    limit=limit,
                    kind=kind,
                    node_id=node_id,
                )
            else:
                principal = self._principal(headers)
                result = self.service.get_task_events(
                    task_id,
                    after_cursor=after_cursor,
                    limit=limit,
                    kind=kind,
                    principal=principal,
                )
        else:
            result = self.service.get_task_events(
                task_id,
                after_cursor=after_cursor,
                limit=limit,
                kind=kind,
            )
        return 200, result

    def _list_tasks(
        self,
        path: str,
        headers: dict[str, str],
    ) -> tuple[int, dict[str, Any]]:
        principal = (
            self._principal(headers)
            if self.service.enforce_device_scope
            else None
        )
        result = self.service.list_tasks(
            project_id=_query_value(path, "projectId"),
            creator=_query_value(path, "creator"),
            after_cursor=_query_value(path, "afterCursor"),
            limit=_as_int(
                _query_value(path, "limit", "50") or "50",
                "limit",
            ),
            principal=principal,
        )
        return 200, result

    def _hold_task(
        self,
        task_id: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        idempotency_key = _require_idempotency(headers)
        payload = _json_object(body)
        _require_fields(payload, ("expectedTaskRev",))
        expected_rev = _as_int(
            payload["expectedTaskRev"],
            "expectedTaskRev",
        )
        reason = payload.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise ValidationError("reason must be a string")
        node_id = headers.get("x-node-id", "").strip() or None
        principal = None
        if self.service.enforce_device_scope and node_id is None:
            principal = self._principal(headers)
        result = self.service.hold_task(
            task_id,
            expected_rev=expected_rev,
            reason=reason,
            node_id=node_id,
            idempotency_key=idempotency_key,
            principal=principal,
        )
        return 200, result

    def _request_command(
        self,
        task_id: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        idempotency_key = _require_idempotency(headers)
        payload = _json_object(body)
        _require_fields(
            payload,
            ("expectedTaskRev", "runId", "epoch", "kind", "reason"),
        )
        expected_rev = _as_int(
            payload["expectedTaskRev"],
            "expectedTaskRev",
        )
        epoch = _as_int(payload["epoch"], "epoch")
        node_id = headers.get("x-node-id", "").strip() or None
        principal = None
        if self.service.enforce_device_scope and node_id is None:
            principal = self._principal(headers)
        result = self.service.request_command(
            task_id,
            expected_task_rev=expected_rev,
            run_id=payload["runId"],
            epoch=epoch,
            kind=payload["kind"],
            reason=payload["reason"],
            idempotency_key=idempotency_key,
            node_id=node_id,
            principal=principal,
            instruction=payload.get("instruction"),
        )
        return 202, result

    def _takeover_task(
        self,
        task_id: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        # P6 is a user-only endpoint (F25): any node marker/token is rejected
        # before body parsing and never treated as user identity.
        if _has_node_marker(headers):
            raise ServiceError(
                "NODE_FORBIDDEN",
                "run takeover is a user endpoint; node headers/tokens are not accepted",
                status=403,
            )
        idempotency_key = _require_idempotency(headers)
        principal = self._principal(headers)
        payload = _json_object(body)
        allowed_fields = {
            "expectedTaskRev",
            "runId",
            "epoch",
            "reason",
            "targetNodeId",
        }
        unknown = sorted(set(payload) - allowed_fields)
        if unknown:
            raise ValidationError(
                "unknown field(s): " + ", ".join(unknown)
            )
        _require_fields(
            payload,
            ("expectedTaskRev", "runId", "epoch", "reason"),
        )
        expected_rev = _as_int(
            payload["expectedTaskRev"],
            "expectedTaskRev",
        )
        epoch = _as_int(payload["epoch"], "epoch")
        result = self.service.takeover_run(
            task_id,
            expected_task_rev=expected_rev,
            run_id=payload["runId"],
            epoch=epoch,
            reason=payload["reason"],
            idempotency_key=idempotency_key,
            principal=principal,
            target_node_id=payload.get("targetNodeId"),
        )
        return 202, result

    def _revise_goal(
        self,
        task_id: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        idempotency_key = _require_idempotency(headers)
        principal = self._principal(headers)
        payload = _json_object(body)
        _require_fields(
            payload,
            (
                "expectedTaskRev",
                "parentGoalVersion",
                "goal",
                "reason",
            ),
        )
        result = self.service.revise_goal(
            task_id,
            expected_task_rev=_as_int(payload["expectedTaskRev"], "expectedTaskRev"),
            parent_goal_version=payload["parentGoalVersion"],
            goal=payload["goal"],
            reason=payload["reason"],
            principal=principal,
            idempotency_key=idempotency_key,
        )
        return 202, result

    def _list_context_manifests(
        self,
        task_id: str,
        path: str,
        headers: dict[str, str],
    ) -> tuple[int, dict[str, Any]]:
        run_id = _query_value(path, "runId")
        after_cursor = _query_value(path, "afterCursor")
        limit = _as_int(
            _query_value(path, "limit", "50") or "50",
            "limit",
        )
        if self.service.enforce_device_scope:
            node_id = headers.get(NODE_ID_HEADER, "").strip()
            if node_id:
                result = self.service.list_context_manifests(
                    task_id,
                    run_id=run_id,
                    after_cursor=after_cursor,
                    limit=limit,
                    node_id=node_id,
                )
            else:
                principal = self._principal(headers)
                result = self.service.list_context_manifests(
                    task_id,
                    run_id=run_id,
                    after_cursor=after_cursor,
                    limit=limit,
                    principal=principal,
                )
        else:
            result = self.service.list_context_manifests(
                task_id,
                run_id=run_id,
                after_cursor=after_cursor,
                limit=limit,
            )
        return 200, result

    def _decide_approval(
        self,
        approval_id: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        idempotency_key = _require_idempotency(headers)
        principal = self._principal(headers)
        payload = _json_object(body)
        _require_fields(
            payload,
            (
                "choice",
                "expectedTaskRev",
                "expectedApprovalRev",
                "boundDigest",
            ),
        )
        result = self.service.decide_approval(
            approval_id=approval_id,
            choice=payload["choice"],
            expected_task_rev=_as_int(payload["expectedTaskRev"], "expectedTaskRev"),
            expected_approval_rev=_as_int(
                payload["expectedApprovalRev"],
                "expectedApprovalRev",
            ),
            bound_digest=payload["boundDigest"],
            principal=principal,
            reason=payload.get("reason"),
            annotations=payload.get("annotations"),
            idempotency_key=idempotency_key,
        )
        return 200, result
