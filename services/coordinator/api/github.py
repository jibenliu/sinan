"""Signed GitHub issue webhook intake."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

from .helpers import _error
from ..github_intake import (
    GitHubPayloadError,
    GitHubScenarioError,
    build_issue_goal,
    build_issue_origin,
    issue_url as github_issue_url,
    parse_issue_action,
    parse_issue_webhook,
    resolve_issue_scenario,
    sanitize_delivery_id,
    verify_github_signature,
)
from ..identity import Principal
from ..service import IssueTaskResult


class GithubMixin:
    """GitHub issue webhook -> controlled maker-checker task intake."""

    def _github_issue(
        self,
        method: str,
        path: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        """Signed GitHub Issue webhook -> controlled maker-checker task."""
        if method != "POST":
            return _error(405, "METHOD_NOT_ALLOWED", "method not allowed")
        if urlsplit(path).query:
            return _error(
                400,
                "INVALID_REQUEST",
                "webhook query parameters are not allowed",
            )
        config = self.github_config
        if not config.enabled:
            return _error(
                404,
                "INTEGRATION_DISABLED",
                "GitHub issue integration is not enabled",
            )
        if len(body) > config.max_request_bytes:
            return _error(
                413,
                "PAYLOAD_TOO_LARGE",
                "request body exceeds the GitHub webhook size limit",
            )
        if not verify_github_signature(
            config.secret,
            body,
            headers.get("x-hub-signature-256"),
        ):
            return _error(
                401,
                "INVALID_SIGNATURE",
                "GitHub webhook signature is missing or invalid",
            )
        event_name = headers.get("x-github-event")
        if not isinstance(event_name, str) or not event_name.strip():
            return _error(
                400,
                "INVALID_PAYLOAD",
                "X-GitHub-Event header is required",
            )
        event_name = event_name.strip().lower()
        if event_name == "ping":
            return 200, {"status": "pong"}
        if event_name != "issues":
            return 202, {
                "status": "ignored",
                "reason": "unsupported event",
            }
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return _error(
                400,
                "INVALID_PAYLOAD",
                "request body must be valid JSON",
            )
        if not isinstance(payload, dict):
            return _error(
                400,
                "INVALID_PAYLOAD",
                "request body must be a JSON object",
            )
        action = parse_issue_action(payload)
        if action is None:
            return _error(
                400,
                "INVALID_PAYLOAD",
                "action is required",
            )
        if action not in {"opened", "labeled"}:
            return 202, {
                "status": "ignored",
                "reason": "unsupported action",
            }
        try:
            event = parse_issue_webhook(payload)
        except GitHubPayloadError as error:
            return _error(400, "INVALID_PAYLOAD", str(error))
        binding = config.binding_for(event.repository)
        if binding is None:
            return _error(
                403,
                "REPO_NOT_CONFIGURED",
                "GitHub repository is not configured for issue intake",
            )
        repo = binding.repo
        issue_number = event.issue_number
        url = github_issue_url(repo, issue_number)
        existing = self.service.find_issue_task_response(
            provider="github",
            repo=repo,
            issue_number=issue_number,
        )
        if existing is not None:
            return 200, existing
        try:
            pack = resolve_issue_scenario(
                event.labels,
                config.default_scenario,
                self.service.scenario_pack_registry,
            )
        except GitHubScenarioError as error:
            return _error(error.status, error.code, error.message)
        if pack is None:
            return 202, {
                "status": "ignored",
                "reason": "no scenario label",
            }
        goal = build_issue_goal(
            pack,
            event,
            repo=repo,
            max_body_chars=config.max_body_chars,
        )
        delivery_id = sanitize_delivery_id(
            headers.get("x-github-delivery")
        )
        issue_record = build_issue_origin(
            repo=repo,
            issue_number=issue_number,
            url=url,
            title=event.title,
            author=event.author,
            delivery_id=delivery_id,
        )
        creator = f"github:{repo}#{issue_number}"
        principal = Principal(
            subject=creator,
            authorized_projects=frozenset({binding.project_id}),
        )
        result = self.service.create_task(
            project_id=binding.project_id,
            creator=creator,
            client_task_id=creator,
            goal=goal,
            node_id=binding.node_id,
            harness=config.harness,
            mode=config.mode,
            capability_ref=config.capability_ref,
            sop_ref=config.sop_ref,
            idempotency_key=f"github-intake:{repo}#{issue_number}",
            principal=principal,
            scenario_pack_id=pack["id"],
            scenario_pack_version=pack["version"],
            issue_origin=issue_record,
        )
        if isinstance(result, IssueTaskResult):
            return (200 if result.duplicate else 201), result.to_wire()
        # Defensive fallback if a stale P2 replay returned TaskCreateResult.
        return 201, {
            "status": "created",
            "taskId": result.task_id,
            "commandId": result.command_id,
            "provider": "github",
            "repo": repo,
            "issueNumber": issue_number,
            "issueUrl": url,
            "creator": creator,
            "projectId": binding.project_id,
            "nodeId": binding.node_id,
            "scenarioPack": {
                "id": pack["id"],
                "version": pack["version"],
                "name": pack["name"],
                "riskLevel": pack["riskLevel"],
                "templateDigest": pack["templateDigest"],
            },
            "approvalPolicy": {
                "correction": "required",
                "final": "required",
                "makerChecker": bool(
                    pack["approvalPolicy"]["makerChecker"]
                ),
                "requiredApprovals": int(
                    pack["approvalPolicy"]["requiredApprovals"]
                ),
            },
        }
