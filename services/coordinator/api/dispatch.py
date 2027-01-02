"""Route dispatch for :class:`services.coordinator.api.CoordinatorApp`.

``DispatchMixin.handle`` keeps the original single-dispatcher route order and
error mapping. Family-specific handlers live in the sibling submodules
(``tasks``, ``projects``, ``platform``, ``sop`` and ``github``).
"""

from __future__ import annotations

import json
import logging
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from ..acceptance import actions as verification_actions, review as acceptance_review
from ..acceptance.boundary import BoundaryError
from .helpers import (
    EvidenceContentResponse,
    Headers,
    _acceptance_body,
    _client_version_gate_exempt,
    _error,
    _error_body,
    _path_parts,
    _query_value,
    _require_idempotency,
)
from .node_auth import (
    NODE_ID_HEADER,
    _has_node_id_header,
    _has_node_marker,
    _is_node_marked_route,
    _is_node_protocol_route,
)
from ..client_version import ClientVersionUnsupported
from ..service import ServiceError


class DispatchMixin:
    """HTTP method/path dispatcher shared by :class:`CoordinatorApp`."""

    def handle(
        self,
        method: str,
        path: str,
        headers: Headers,
        body: bytes = b"",
    ) -> tuple[int, dict[str, Any]] | EvidenceContentResponse:
        normalized_headers = {key.lower(): value for key, value in headers.items()}
        parts = []
        try:
            parts = _path_parts(path)
            if len(parts) >= 4 and parts[:2] == ["acceptance", "runs"]:
                return self._verification_route(method, parts, normalized_headers, body)
            node_protocol = _is_node_protocol_route(method, parts)
            node_marked = _is_node_marked_route(
                method,
                parts,
            ) and _has_node_marker(normalized_headers)
            # P4 stays a user endpoint without node headers, but in per-node
            # mode a node-marked P4 call (X-Node-Id present) must authenticate
            # as that node instead of trusting the header alone.
            p4_node_marked = (
                bool(self.node_token_map)
                and method == "POST"
                and len(parts) == 3
                and parts[0] == "tasks"
                and parts[2] == "commands"
                and _has_node_id_header(normalized_headers)
            )
            if self.node_token_map and (
                node_protocol or node_marked or p4_node_marked
            ):
                context = self._node_auth_context(
                    method,
                    parts,
                    normalized_headers,
                    body,
                    p4_node_marked=p4_node_marked,
                )
                node_identity = self._authenticate_per_node(
                    normalized_headers,
                    context["claims"],
                    context["resource_node"],
                )
                if context["task_id"] is not None:
                    self._check_node_task_assignment(
                        context["task_id"],
                        node_identity,
                    )
                if (
                    node_marked or p4_node_marked
                ) and not _has_node_id_header(normalized_headers):
                    normalized_headers[NODE_ID_HEADER] = node_identity
            elif self.node_tokens and (node_protocol or node_marked):
                self._require_node_token(normalized_headers)
            # Opt-in client minimum-version gate v0. Runs after node
            # authentication (so a spoofed node header cannot bypass node
            # token checks and then skip the gate), before any handler, body
            # parsing or mutation. Node-protocol routes and accepted
            # node-marked routes are unaffected; health / GitHub webhook /
            # OPTIONS are explicit exemptions.
            if (
                self.client_version_gate.enabled
                and not node_protocol
                and not node_marked
                and not p4_node_marked
                and not _client_version_gate_exempt(method, parts)
            ):
                try:
                    self.client_version_gate.check(normalized_headers)
                except ClientVersionUnsupported as error:
                    return error.status, _error_body(
                        error.code,
                        error.message,
                    )
            if (
                len(parts) == 3
                and parts[0] == "integrations"
                and parts[1] == "github"
                and parts[2] == "issues"
            ):
                if urlsplit(path).path != "/v1/integrations/github/issues":
                    return _error(404, "NOT_FOUND", "route not found")
                return self._github_issue(
                    method,
                    path,
                    normalized_headers,
                    body,
                )
            is_sops_family = bool(parts) and parts[0] == "sops"
            is_task_sop_family = bool(parts) and parts[0] == "tasks" and (
                (
                    len(parts) >= 3
                    and parts[2] in {"sop", "evidence-bundles", "evidence-artifacts"}
                )
                or (
                    len(parts) >= 2
                    and parts[-1] in {"sop", "evidence-bundles", "evidence-artifacts"}
                )
            )
            if is_sops_family or is_task_sop_family:
                return self._sop_route(
                    method,
                    path,
                    parts,
                    normalized_headers,
                )
            if method == "GET" and parts == ["health"]:
                return self._health(path, normalized_headers)
            if method == "GET" and parts == ["scenario-packs"]:
                return self._list_scenario_packs(normalized_headers)
            if (
                method == "GET"
                and len(parts) == 2
                and parts[0] == "scenario-packs"
            ):
                return self._get_scenario_pack(parts[1], normalized_headers)
            if method == "POST" and parts == ["goals", "compile"]:
                return self._compile_goal(normalized_headers, body)
            if method == "POST" and parts == ["pairings"]:
                return self._create_pairing(normalized_headers, body)
            if (
                method == "POST"
                and len(parts) == 3
                and parts[0] == "pairings"
                and parts[2] == "confirm"
            ):
                return self._confirm_pairing(
                    parts[1],
                    normalized_headers,
                    body,
                )
            if (
                method == "POST"
                and len(parts) == 3
                and parts[0] == "devices"
                and parts[2] == "revoke"
            ):
                return self._revoke_device(
                    parts[1],
                    normalized_headers,
                    body,
                )
            if len(parts) >= 3 and parts[0] == "tasks" and parts[2] == "acceptance":
                principal = self._principal(normalized_headers)
                routes = self.service.acceptance
                if method == "GET" and len(parts) == 3:
                    return 200, acceptance_review.read(
                        routes, principal, parts[1], version=_query_value(path, "goalVersion"),
                        attempt_id=_query_value(path, "attemptId"), cursor=_query_value(path, "cursor"),
                        limit=_query_value(path, "limit"),
                    )
                if method == "GET" and len(parts) == 5 and parts[3] == "evidence":
                    return 200, acceptance_review.evidence(routes, principal, parts[1], parts[4])
                if method == "POST" and parts[3:] == ["actions"]:
                    return 202, verification_actions.request(
                        routes, principal, parts[1], _acceptance_body(body, 64), _require_idempotency(normalized_headers),
                    )
            if (method == "POST" and len(parts) == 4 and parts[:2] == ["acceptance", "approvals"]
                    and parts[3] == "decisions"):
                return 200, acceptance_review.decide(
                    self.service.acceptance, self._principal(normalized_headers), parts[2],
                    _acceptance_body(body, 64), _require_idempotency(normalized_headers),
                )
            if method == "POST" and parts in (["acceptance", "preview"], ["acceptance", "tasks"]):
                principal = self._principal(normalized_headers)
                data = _acceptance_body(body)
                if parts[1] == "preview":
                    return 200, self.service.acceptance.preview(principal, data)
                return 201, self.service.acceptance.create(
                    principal, data, _require_idempotency(normalized_headers),
                )
            if method == "POST" and parts == ["tasks"]:
                return self._create_task(normalized_headers, body)
            if method == "GET" and parts == ["tasks"]:
                return self._list_tasks(path, normalized_headers)
            if method == "GET" and len(parts) == 2 and parts[0] == "tasks":
                return self._get_task(parts[1], normalized_headers)
            if (
                method == "GET"
                and len(parts) == 3
                and parts[0] == "tasks"
                and parts[2] == "events"
            ):
                return self._get_task_events(
                    parts[1],
                    path,
                    normalized_headers,
                )
            if (
                method == "GET"
                and len(parts) == 3
                and parts[0] == "tasks"
                and parts[2] == "context-manifests"
            ):
                return self._list_context_manifests(
                    parts[1],
                    path,
                    normalized_headers,
                )
            if (
                method == "GET"
                and len(parts) == 3
                and parts[0] == "runs"
                and parts[2] == "handoff"
            ):
                return self._get_run_handoff(parts[1], normalized_headers)
            if (
                method == "GET"
                and len(parts) == 3
                and parts[0] == "projects"
                and parts[2] == "overview"
            ):
                return self._project_overview(
                    parts[1],
                    normalized_headers,
                )
            if method == "GET" and parts == ["projects"]:
                return self._list_projects(normalized_headers)
            if (
                method == "GET"
                and len(parts) == 2
                and parts[0] == "projects"
            ):
                return self._get_project(parts[1], normalized_headers)
            if (
                method == "GET"
                and len(parts) in (3, 4)
                and parts[0] == "projects"
                and parts[2] == "development-sessions"
            ):
                if len(parts) == 3:
                    return self._list_development_sessions(
                        parts[1],
                        path,
                        normalized_headers,
                    )
                return self._get_development_session(
                    parts[1],
                    parts[3],
                    normalized_headers,
                )
            if (
                method == "GET"
                and len(parts) == 3
                and parts[0] == "projects"
                and parts[2] == "nodes"
            ):
                if self.service.acceptance.enabled(parts[1]):
                    self.service.acceptance.authorize_nodes(parts[1], self._principal(normalized_headers))
                nodes = self.service.list_nodes(
                    parts[1],
                    harness=_query_value(path, "harness"),
                    required_mode=_query_value(path, "requiredMode"),
                )
                directory: dict[str, Any] = {"nodes": nodes}
                project_metadata = self.service.project_directory_metadata(
                    parts[1]
                )
                if project_metadata is not None:
                    # Additive: lets legacy supervisors detect a Host-managed
                    # project even when its worker is offline. No local paths.
                    directory["project"] = project_metadata
                return 200, directory
            if (
                method == "POST"
                and len(parts) == 3
                and parts[0] == "nodes"
                and parts[2] == "projects"
            ):
                return self._register_node_project(
                    parts[1],
                    normalized_headers,
                    body,
                )
            if (
                method == "DELETE"
                and len(parts) == 4
                and parts[0] == "nodes"
                and parts[2] == "projects"
            ):
                return self._remove_node_project(
                    parts[1],
                    parts[3],
                    normalized_headers,
                )
            if (
                method == "PUT" and len(parts) == 4
                and parts[0] == "nodes" and parts[2] == "output-receipts"
            ):
                return self._record_output_receipt(parts[1], parts[3], normalized_headers, body)
            if (
                method == "PUT" and len(parts) == 4
                and parts[0] == "nodes" and parts[2] == "output-apply"
            ):
                return self._record_output_apply(parts[1], parts[3], normalized_headers, body)
            if (
                method == "PUT"
                and len(parts) == 3
                and parts[0] == "nodes"
                and parts[2] == "heartbeat"
            ):
                return self._heartbeat(parts[1], normalized_headers, body)
            if (
                method == "GET"
                and len(parts) == 3
                and parts[0] == "nodes"
                and parts[2] == "commands"
            ):
                return self._pull_commands(parts[1], path)
            if (
                method == "POST"
                and len(parts) == 4
                and parts[0] == "nodes"
                and parts[2] == "development-sessions"
                and parts[3] == "reports"
            ):
                return self._report_development_session(
                    parts[1],
                    normalized_headers,
                    body,
                )
            if (
                method == "POST"
                and len(parts) == 3
                and parts[0] == "tasks"
                and parts[2] == "goals"
            ):
                return self._revise_goal(parts[1], normalized_headers, body)
            if (
                method == "POST"
                and len(parts) == 3
                and parts[0] == "tasks"
                and parts[2] == "hold"
            ):
                return self._hold_task(parts[1], normalized_headers, body)
            if (
                method == "POST"
                and len(parts) == 3
                and parts[0] == "tasks"
                and parts[2] == "takeover"
            ):
                return self._takeover_task(
                    parts[1],
                    normalized_headers,
                    body,
                )
            if (
                method == "POST"
                and len(parts) == 3
                and parts[0] == "tasks"
                and parts[2] == "commands"
            ):
                return self._request_command(
                    parts[1],
                    normalized_headers,
                    body,
                )
            if (
                method == "POST"
                and len(parts) == 3
                and parts[0] == "takeovers"
                and parts[2] == "workspace-bundle"
            ):
                return self._upload_takeover_bundle(
                    parts[1],
                    normalized_headers,
                    body,
                )
            if (
                method == "GET"
                and len(parts) == 3
                and parts[0] == "takeovers"
                and parts[2] == "workspace-bundle"
            ):
                return self._download_takeover_bundle(
                    parts[1],
                    normalized_headers,
                )
            if method == "GET" and len(parts) == 2 and parts[0] == "commands":
                return 200, self.service.get_command(parts[1])
            if (
                method == "POST"
                and len(parts) == 3
                and parts[0] == "runs"
                and parts[2] == "approvals"
            ):
                return self._open_approval(parts[1], normalized_headers, body)
            if (
                method == "POST"
                and len(parts) == 3
                and parts[0] == "runs"
                and parts[2] == "events"
            ):
                return self._ingest_events(parts[1], normalized_headers, body)
            if (
                method == "POST"
                and len(parts) == 3
                and parts[0] == "runs"
                and parts[2] == "bundles"
            ):
                return self._submit_bundle(parts[1], normalized_headers, body)
            if (
                method == "POST"
                and len(parts) == 3
                and parts[0] == "runs"
                and parts[2] == "context-manifests"
            ):
                return self._store_context_manifest(
                    parts[1],
                    normalized_headers,
                    body,
                )
            if method == "GET" and len(parts) == 2 and parts[0] == "approvals":
                return 200, self.service.get_approval(parts[1])
            if (
                method == "POST"
                and len(parts) == 3
                and parts[0] == "approvals"
                and parts[2] == "decisions"
            ):
                return self._decide_approval(parts[1], normalized_headers, body)
            if (
                method == "POST"
                and len(parts) == 3
                and parts[0] == "commands"
                and parts[2] == "claim"
            ):
                return self._claim_command(parts[1], normalized_headers, body)
            if (
                method == "POST"
                and len(parts) == 3
                and parts[0] == "commands"
                and parts[2] == "receipts"
            ):
                return self._submit_receipt(parts[1], normalized_headers, body)
            if (
                method == "POST"
                and len(parts) == 3
                and parts[0] == "commands"
                and parts[2] == "consume"
            ):
                return self._consume_command(parts[1], normalized_headers, body)
            if (
                parts in (["tasks"], ["commands"], ["goals", "compile"])
                or (
                    parts
                    and parts[0] == "scenario-packs"
                    and method != "GET"
                )
                or (
                    len(parts) == 3
                    and parts[0] == "projects"
                    and parts[2] == "overview"
                    and method != "GET"
                )
                or (
                    len(parts) in (3, 4)
                    and parts[0] == "projects"
                    and parts[2] == "development-sessions"
                    and method != "GET"
                )
                or (parts == ["projects"] and method != "GET")
                or (
                    len(parts) == 2
                    and parts[0] == "projects"
                    and method != "GET"
                )
            ):
                return _error(405, "METHOD_NOT_ALLOWED", "method not allowed")
            return _error(404, "NOT_FOUND", "route not found")
        except BoundaryError as error:
            return 400, {**_error_body(error.code, error.location), "traceId": uuid4().hex}
        except ServiceError as error:
            payload = _error_body(error.code, error.message, error.details)
            if "acceptance" in parts:
                payload["traceId"] = uuid4().hex
            return error.status, payload
        except (json.JSONDecodeError, UnicodeDecodeError):
            return 400, _error_body("INVALID_JSON", "request body must be UTF-8 JSON")
        except Exception:
            logging.exception("unhandled coordinator API error")
            return 500, _error_body("INTERNAL", "internal error")
