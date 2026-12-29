"""Static invariants for the deploy/ stack.

These checks run without Docker. They pin security-relevant configuration
(pinned images, internal networks, no published node/coordinator ports, header
stripping, API allowlist parity with the web client) and fail if a future
change weakens the documented boundary.
"""

from __future__ import annotations

import importlib
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
SCRIPTS = DEPLOY / "scripts"
TESTS = DEPLOY / "tests"

ALLOWED_API = (
    ("GET", "/api/v1/health"),
    ("GET", "/api/v1/delivery-profiles"),
    ("GET", "/api/v1/projects"),
    ("GET", "/api/v1/projects/P9"),
    ("GET", "/api/v1/projects/P9/nodes"),
    ("GET", "/api/v1/projects/P9/overview"),
    ("GET", "/api/v1/projects/P9/development-sessions"),
    ("GET", "/api/v1/projects/P9/development-sessions/iter-1"),
    ("GET", "/api/v1/tasks"),
    ("POST", "/api/v1/tasks"),
    ("GET", "/api/v1/tasks/T1"),
    ("GET", "/api/v1/tasks/T1/events"),
    ("GET", "/api/v1/tasks/T1/context-manifests"),
    ("GET", "/api/v1/sops"),
    ("GET", "/api/v1/sops/timeline-change/versions/1"),
    ("GET", "/api/v1/tasks/T1/sop"),
    ("GET", "/api/v1/tasks/T1/evidence-bundles"),
    ("GET", "/api/v1/tasks/T1/evidence-artifacts/" + "a" * 64),
    ("GET", "/api/v1/scenario-packs"),
    ("GET", "/api/v1/scenario-packs/frontend-change"),
    ("POST", "/api/v1/tasks/T1/hold"),
    ("POST", "/api/v1/tasks/T1/commands"),
    ("POST", "/api/v1/tasks/T1/goals"),
    ("POST", "/api/v1/tasks/T1/takeover"),
    ("POST", "/api/v1/goals/compile"),
    ("POST", "/api/v1/requirement-checks"),
    ("POST", "/api/v1/acceptance/preview"),
    ("POST", "/api/v1/acceptance/tasks"),
    ("POST", "/api/v1/acceptance/approvals/A1/decisions"),
    ("GET", "/api/v1/tasks/T1/acceptance"),
    ("GET", "/api/v1/tasks/T1/acceptance/evidence/va-1:1"),
    ("POST", "/api/v1/tasks/T1/acceptance/actions"),
    ("GET", "/api/v1/approvals/A1"),
    ("POST", "/api/v1/approvals/A1/decisions"),
)
BLOCKED_API = (
    "/api/v1/requirement-checks/",
    "/api/v1/requirement-checks/extra",
    "/api/v1/acceptance/runs/R1/attempts",
    "/api/v1/acceptance/runs/R1/attempts/va-1",
    "/api/v1/acceptance/runs/R1/bundles",
    "/api/v1/tasks/T1/acceptance/evidence/raw",
    "/api/v1/acceptance/approvals/A1/decisions/extra",
    "/api/v1/nodes/N3/heartbeat",
    "/api/v1/nodes/N3/commands",
    "/api/v1/nodes/N3/development-sessions/reports",
    "/api/v1/commands/C1",
    "/api/v1/commands/C1/claim",
    "/api/v1/commands/C1/receipts",
    "/api/v1/commands/C1/consume",
    "/api/v1/runs/R1/events",
    "/api/v1/runs/R1/bundles",
    "/api/v1/runs/R1/approvals",
    "/api/v1/runs/R1/context-manifests",
    "/api/v1/tasks/T1/goals/extra",
    "/api/v1/tasks/T1/takeover/extra",
    "/api/v1/goals/compile/extra",
    "/api/v1/goals/compile%2Fextra",
    "/api/v1/tasks/T1/goals/compile",
    "/api/v1/goals/other",
    "/api/v1/scenario-packs/frontend-change/extra",
    "/api/v1/scenario-packs/frontend-change%2Fextra",
    "/api/v1/tasks/T1/scenario-packs",
    "/api/v1/tasks/T1/context-manifests/extra",
    "/api/v1/sops/",
    "/api/v1/sops/timeline-change",
    "/api/v1/sops/timeline-change/versions/1/extra",
    "/api/v1/sops/timeline-change/versions/1/",
    "/api/v1/sops/Timeline-Change/versions/1",
    "/api/v1/sops/timeline_change/versions/1",
    "/api/v1/sops/timeline-change/versions/1%2F2",
    "/api/v1/sops/../versions/1",
    "/api/v1/sops/%2e%2e/versions/1",
    "/api/v1/tasks/T1/sop/extra",
    "/api/v1/tasks/T1/evidence-bundles/extra",
    "/api/v1/tasks/T1/evidence-bundles%2Fextra",
    "/api/v1/tasks/T1/sop/",
    "/api/v1/tasks/T1/evidence-bundles/",
    "/api/v1/tasks/T1/evidence-artifacts/",
    "/api/v1/tasks/T1/evidence-artifacts/" + "A" * 64,
    "/api/v1/tasks/T1/evidence-artifacts/" + "a" * 63,
    "/api/v1/tasks/T1/evidence-artifacts/" + "a" * 64 + "/extra",
    "/api/v1/tasks/T1/evidence-artifacts/" + "a" * 64 + "?x=1",
    "/api/v1/tasks/T1/evidence-artifacts/%61" + "a" * 63,
    "/api/v1/runs/R1/evidence-artifacts/" + "a" * 64,
    "/api/v1/runs/R1/sops",
    "/api/v1/runs/R1/evidence-bundles",
    "/api/v1/tasks//sop",
    "/api/v1/tasks/T1/artifacts/ref",
    "/api/v1/tasks/T1/unknown",
    "/api/v1/pairings",
    "/api/v1/pairings/PA1/confirm",
    "/api/v1/devices/D1/revoke",
    "/api/v1/projects/P9/nodes/N3/commands",
    "/api/v1/projects/P9/overview/extra",
    "/api/v1/projects/P9/overview/",
    "/api/v1/projects/P9/development-sessions/",
    "/api/v1/projects/P9/development-sessions/iter-1/extra",
    "/api/v1/projects/P9/development-sessions/bad%2Fid",
    "/api/v1/projects/P9/overview%2Fextra",
    "/api/v1/projects/P9%2Foverview",
    "/api/v1/projects/%2e%2e/overview",
    "/api/v1/projects/P9/nodes/overview",
    "/api/v1/unknown",
    "/api/v2/tasks",
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class EnvAndIgnoreTests(unittest.TestCase):
    def test_env_example_is_complete_and_secret_free(self) -> None:
        text = _read(DEPLOY / ".env.example")
        keys = {
            line.split("=", 1)[0].strip()
            for line in text.splitlines()
            if "=" in line and not line.strip().startswith("#")
        }
        for required in (
            "AC_PUBLIC_HOST",
            "AC_PUBLIC_URL",
            "AC_TLS_CERT_DIR",
            "AC_OIDC_ISSUER_URL",
            "AC_OIDC_CLIENT_ID",
            "AC_OIDC_EMAIL_DOMAINS",
            "AC_OIDC_GROUPS_CLAIM",
            "AC_IDENTITY_ROLES_HEADER",
            "AC_WEB_IDENTITY_ROLES_HEADER",
            "AC_APPROVER_SUBJECTS",
            "AC_CADDY_IMAGE",
            "AC_OAUTH2_PROXY_IMAGE",
            "AC_ENFORCE_DEVICE_SCOPE",
            "AC_ENFORCE_PAIRING_IDENTITY",
            "AC_NODE_SOURCE_HOST_PATH",
            "AC_NODE_ASSERTIONS_HOST_PATH",
            "AC_NODE_ASSERTION_PACKS",
            "AC_NODE_HARNESS",
            "AC_NODE_ENV_FILE",
            "AC_NOTIFY_WEBHOOK_URL",
            "AC_NOTIFY_SECRET",
            "AC_NOTIFY_FORMAT",
            "AC_NOTIFY_EVENTS",
            "AC_NOTIFY_PUBLIC_URL",
            "AC_NOTIFY_TIMEOUT_SECONDS",
            "AC_NOTIFY_MAX_ATTEMPTS",
            "AC_NOTIFY_BACKOFF_SECONDS",
            "AC_NOTIFY_POLL_SECONDS",
            "AC_NOTIFY_BACKFILL",
            "AC_NOTIFY_DB",
            "AC_COORDINATOR_UPSTREAM",
            "AC_GITHUB_WEBHOOK_SECRET",
            "AC_GITHUB_REPOS",
            "AC_GITHUB_DEFAULT_SCENARIO",
            "AC_GITHUB_HARNESS",
            "AC_GITHUB_MODE",
            "AC_GITHUB_CAPABILITY_REF",
            "AC_GITHUB_SOP_REF",
            "AC_GITHUB_MAX_BODY_CHARS",
            "AC_GITHUB_MAX_REQUEST_BYTES",
            "AC_WEB_GROUP_ROLE_PREFIX",
            "AC_AUDIT_PUSH_URL",
            "AC_AUDIT_PUSH_SECRET",
        ):
            self.assertIn(required, keys, required)
        self.assertNotIn("AC_OIDC_CLIENT_SECRET", text)
        self.assertNotIn("AC_OAUTH2_COOKIE_SECRET", text)
        self.assertNotIn("OPENAI_API_KEY=", text)
        self.assertNotIn("ANTHROPIC_API_KEY=", text)
        self.assertRegex(text, r"AC_ENFORCE_DEVICE_SCOPE=1")
        self.assertRegex(text, r"AC_ENFORCE_PAIRING_IDENTITY=1")
        self.assertRegex(text, r"(?m)^AC_IDENTITY_ROLES_HEADER=X-Authenticated-Roles$")
        self.assertRegex(text, r"(?m)^AC_WEB_IDENTITY_ROLES_HEADER=X-Authenticated-Roles$")
        # Approver allowlist must ship empty; real pilot subjects belong only
        # in the gitignored deploy/.env, never in the example file.
        self.assertRegex(text, r"(?m)^AC_APPROVER_SUBJECTS=\s*$")
        approver_line = next(
            line for line in text.splitlines() if line.startswith("AC_APPROVER_SUBJECTS=")
        )
        self.assertEqual(approver_line.strip(), "AC_APPROVER_SUBJECTS=")
        # Notifier webhook URL and HMAC secret are secrets: empty in the
        # template, no real Slack/Teams/Feishu/DingTalk URLs, safe defaults.
        for empty_secret in (
            "AC_NOTIFY_WEBHOOK_URL",
            "AC_NOTIFY_SECRET",
            "AC_NOTIFY_PUBLIC_URL",
        ):
            self.assertRegex(text, rf"(?m)^{empty_secret}=\s*$")
        for url_marker in (
            "hooks.slack.com",
            "open.feishu.cn",
            "oapi.dingtalk.com",
            "outlook.office.com",
            "webhook.office.com",
        ):
            self.assertNotIn(url_marker, text)
        self.assertRegex(text, r"(?m)^AC_NOTIFY_FORMAT=generic$")
        self.assertRegex(
            text, r"(?m)^AC_NOTIFY_EVENTS=ApprovalOpened,ApprovalDecided$"
        )
        # Round 5 quorum event is optional and documented; default unchanged.
        self.assertIn("ApprovalDecisionRecorded", text)
        self.assertRegex(
            text,
            r"(?m)^# .*ApprovalDecisionRecorded",
        )
        # Round 6 GitHub Issue webhook intake: disabled by default; no secret,
        # repo mapping or default scenario in the example; safe defaults and
        # the exact public webhook URL documented. Caddy-only internal upstream
        # stays on the backend network.
        for empty_setting in (
            "AC_GITHUB_WEBHOOK_SECRET",
            "AC_GITHUB_REPOS",
            "AC_GITHUB_DEFAULT_SCENARIO",
        ):
            self.assertRegex(text, rf"(?m)^{empty_setting}=\s*$")
        self.assertRegex(text, r"(?m)^AC_COORDINATOR_UPSTREAM=coordinator:8080$")
        # Harness values are explicit operator choices: no implicit codex
        # default in the example env file.
        self.assertRegex(text, r"(?m)^AC_GITHUB_HARNESS=\s*$")
        self.assertRegex(text, r"(?m)^AC_NODE_HARNESS=\s*$")
        self.assertNotRegex(text, r"(?m)^AC_(NODE|GITHUB)_HARNESS=codex\s*$")
        self.assertRegex(text, r"(?m)^AC_GITHUB_MODE=MANAGED_WRITE$")
        self.assertRegex(text, r"(?m)^AC_GITHUB_CAPABILITY_REF=K1$")
        self.assertRegex(text, r"(?m)^AC_GITHUB_SOP_REF=issue-intake@1$")
        self.assertRegex(text, r"(?m)^AC_GITHUB_MAX_BODY_CHARS=4000$")
        self.assertRegex(text, r"(?m)^AC_GITHUB_MAX_REQUEST_BYTES=1048576$")
        self.assertIn("https://<AC_PUBLIC_HOST>/integrations/github/issues", text)
        # Placeholder repo mapping only; no real GitHub credentials or tokens.
        self.assertIn("octo/demo=P9:N3", text)
        for marker in ("ghp_", "github_pat_", "X-GitHub-Signature"):
            self.assertNotIn(marker, text)
        # Round 7: OIDC group-to-roles prefix (default role:) and audit-push
        # secrets are documented, empty/safe by default, and never given real
        # values in the template. Audit push is cron/export-runner env only.
        self.assertRegex(text, r"(?m)^AC_WEB_GROUP_ROLE_PREFIX=role:$")
        self.assertRegex(text, r"(?m)^AC_AUDIT_PUSH_URL=\s*$")
        self.assertRegex(text, r"(?m)^AC_AUDIT_PUSH_SECRET=\s*$")
        self.assertIn("role:approver", text)
        self.assertIn("role:<project>:approver", text)
        self.assertIn("role:P9:approver", text)
        self.assertIn("cron/export-runner only", text)
        self.assertNotIn("AC_AUDIT_PUSH_URL=https://", text)
        self.assertRegex(text, r"(?m)^AC_NOTIFY_TIMEOUT_SECONDS=5$")
        self.assertRegex(text, r"(?m)^AC_NOTIFY_MAX_ATTEMPTS=5$")
        self.assertRegex(text, r"(?m)^AC_NOTIFY_BACKOFF_SECONDS=5$")
        self.assertRegex(text, r"(?m)^AC_NOTIFY_POLL_SECONDS=10$")
        self.assertRegex(text, r"(?m)^AC_NOTIFY_BACKFILL=0$")
        self.assertRegex(
            text,
            r"(?m)^AC_NOTIFY_DB=/var/lib/agentconsistency/coordinator/coordinator\.sqlite3$",
        )

    def test_gitignore_covers_local_secrets_and_state(self) -> None:
        text = _read(DEPLOY / ".gitignore")
        for pattern in (".env", "secrets/*", "certs/*", "backups/*", ".smoke/"):
            self.assertIn(pattern, text)
        self.assertIn("!.env.example", text)
        self.assertIn("!secrets/*.example", text)

    def test_readme_documents_scope_and_limits(self) -> None:
        text = _read(DEPLOY / "README.md")
        for needle in (
            "OIDC",
            "TLS",
            "backup",
            "restore",
            "X-Node-Id",
            "X-Node-Token",
            "node-token",
            "X-Authenticated-Subject",
            "trusted-header",
            "native iOS",
            "Android",
            "AC_ENFORCE_DEVICE_SCOPE",
            "smoke",
            "live OIDC",
            "P3",
            "goals",
            "P4",
            "CANCEL_RUN",
            "STOPPING",
            "UNSUPPORTED",
            "opt-in",
            "real Codex",
            "bubblewrap",
            "CAP_SYS_ADMIN",
            "auth.json",
            "Q6",
            "context-manifests",
            "host-node",
            "production posture",
            "CAP_SETFCAP",
            "Claude Code",
            "userns",
            "node-tokens",
            "per-node",
            "shared-node-token.yaml",
            "rotation list",
            "NODE_FORBIDDEN",
            "Keycloak",
            "--idp keycloak",
            "keycloak-realm.template.json",
            "compose.keycloak-smoke.yaml",
            "corporate IdP",
            "MFA",
            "subject mapping",
            "X-Authenticated-Roles",
            "AC_IDENTITY_ROLES_HEADER",
            "AC_WEB_IDENTITY_ROLES_HEADER",
            "AC_CADDY_ROLES_HEADER",
            "AC_APPROVER_SUBJECTS",
            "maker-checker",
            "approvalPolicy",
            "SELF_APPROVAL_FORBIDDEN",
            "APPROVER_NOT_AUTHORIZED",
            "--profile notify",
            "AC_NOTIFY_WEBHOOK_URL",
            "AC_NOTIFY_SECRET",
            "AC_NOTIFY_PUBLIC_URL",
            "AC_NOTIFY_FORMAT",
            "AC_NOTIFY_EVENTS",
            "AC_NOTIFY_POLL_SECONDS",
            "AC_NOTIFY_BACKFILL",
            "ApprovalOpened",
            "ApprovalDecided",
            "ApprovalDecisionRecorded",
            "X-AgentConsistency-Signature",
            "migration 016",
            "notifier",
            "deep link",
            "notify-egress",
            "run_notifier_smoke.py",
            "notify-receiver",
            "dual-approval",
            "requiredApprovals",
            "decisionCount",
            "approvalsRemaining",
            "partiallyApproved",
            "decisions.recorded",
            "APPROVAL_ALREADY_DECIDED",
            "quorum",
            "veto",
            "integrations/github/issues",
            "X-Hub-Signature-256",
            "AC_GITHUB_WEBHOOK_SECRET",
            "AC_GITHUB_REPOS",
            "AC_GITHUB_DEFAULT_SCENARIO",
            "AC_GITHUB_MAX_REQUEST_BYTES",
            "AC_COORDINATOR_UPSTREAM",
            "ac:dual-approval",
            "issueOrigin",
            "issueLinked",
            "INVALID_SIGNATURE",
            "REPO_NOT_CONFIGURED",
            "SCENARIO_POLICY_UNSUPPORTED",
            "PAYLOAD_TOO_LARGE",
            "INTEGRATION_DISABLED",
            "GitHub Issue",
            "role:approver",
            "role:P9:approver",
            "role:<project>:approver",
            "AC_WEB_GROUP_ROLE_PREFIX",
            "rolesSource",
            "groupRolePrefix",
            "AC_AUDIT_PUSH_URL",
            "AC_AUDIT_PUSH_SECRET",
            "X-AgentConsistency-Bundle-Digest",
            "X-AgentConsistency-Task-Count",
            "X-AgentConsistency-Signature",
            "--push-url",
            "--push-secret",
            "--push-timeout",
            "Audit export push to SIEM/archive",
            "pushed audit bundle",
        ):
            self.assertIn(needle, text, f"deploy/README.md should mention {needle!r}")


class ComposeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = _read(DEPLOY / "compose.yaml")

    def test_only_caddy_publishes_ports(self) -> None:
        self.assertEqual(self.text.count("ports:"), 1)
        self.assertNotRegex(self.text, r"(?m)^\s+ports:\s*$[\s\S]{0,40}coordinator")
        blocks = self.text.split("  # ---")
        self.assertEqual(len([b for b in blocks if "ports:" in b]), 1)

    def test_network_boundaries(self) -> None:
        self.assertIn("internal: true", self.text)
        self.assertIn("node-egress:", self.text)
        self.assertIn("notify-egress:\n    driver: bridge", self.text)
        self.assertRegex(self.text, r"backend:\n\s+driver: bridge\n\s+internal: true")
        self.assertIn("ipam:", self.text)
        # Node and coordinator join only backend[/node-egress]; not edge.
        caddy_block = self._service_block("caddy")
        self.assertIn("- edge", caddy_block)
        self.assertIn("- backend", caddy_block)
        coordinator_block = self._service_block("coordinator")
        self.assertNotIn("- edge", coordinator_block)
        self.assertIn("- backend", coordinator_block)
        node_block = self._service_block("node-runner")
        self.assertNotIn("- edge", node_block)
        self.assertIn("- backend", node_block)
        self.assertIn("- node-egress", node_block)
        self.assertEqual(self.text.count("- notify-egress"), 1)

    def _service_block(self, name: str) -> str:
        match = re.search(
            rf"(?ms)^  {re.escape(name)}:\n(.*?)(?=^  [a-zA-Z0-9_-]+:\n|\Z)",
            self.text,
        )
        self.assertIsNotNone(match, f"service {name} not found in compose.yaml")
        return match.group(1)

    def test_project_and_acceptance_settings_require_explicit_selection(self) -> None:
        template = _read(DEPLOY / ".env.example")
        node = self._service_block("node-runner")
        for key in (
            "AC_NODE_SOURCE_HOST_PATH",
            "AC_NODE_ASSERTIONS_HOST_PATH",
            "AC_NODE_ASSERTION_PACKS",
        ):
            self.assertIn(key + "=", template.splitlines())
            self.assertIn("${" + key + ":?", node)
        for text in (template, node, _read(DEPLOY / "node/entrypoint.sh")):
            self.assertNotIn("examples/demo", text)
            self.assertNotIn("ac01.json", text)

    def test_github_intake_edge_and_env_configuration(self) -> None:
        coordinator = self._service_block("coordinator")
        caddy = self._service_block("caddy")
        web = self._service_block("web")
        node = self._service_block("node-runner")
        # Coordinator owns the webhook secret and all intake limits/policy
        # settings; every setting has a safe default (secret/repos/default
        # scenario empty = integration disabled).
        for expected in (
            "AC_GITHUB_WEBHOOK_SECRET: ${AC_GITHUB_WEBHOOK_SECRET:-}",
            "AC_GITHUB_REPOS: ${AC_GITHUB_REPOS:-}",
            "AC_GITHUB_DEFAULT_SCENARIO: ${AC_GITHUB_DEFAULT_SCENARIO:-}",
            "AC_GITHUB_HARNESS: ${AC_GITHUB_HARNESS:-}",
            "AC_GITHUB_MODE: ${AC_GITHUB_MODE:-MANAGED_WRITE}",
            "AC_GITHUB_CAPABILITY_REF: ${AC_GITHUB_CAPABILITY_REF:-K1}",
            "AC_GITHUB_SOP_REF: ${AC_GITHUB_SOP_REF:-issue-intake@1}",
            "AC_GITHUB_MAX_BODY_CHARS: ${AC_GITHUB_MAX_BODY_CHARS:-4000}",
            "AC_GITHUB_MAX_REQUEST_BYTES: ${AC_GITHUB_MAX_REQUEST_BYTES:-1048576}",
        ):
            self.assertIn(expected, coordinator, expected)
        # Node harness is required explicitly and compose fails closed without
        # it; neither compose nor env example defaults to codex.
        self.assertIn(
            "AC_NODE_HARNESS: ${AC_NODE_HARNESS:?AC_NODE_HARNESS must be set explicitly to codex or claude}",
            node,
        )
        self.assertNotIn(":-codex", self.text)
        # Caddy gets only the internal upstream and the body-size cap; it must
        # never receive the webhook secret (HMAC is verified by the coordinator).
        self.assertIn(
            "AC_COORDINATOR_UPSTREAM: ${AC_COORDINATOR_UPSTREAM:-coordinator:8080}",
            caddy,
        )
        self.assertIn(
            "AC_GITHUB_MAX_REQUEST_BYTES: ${AC_GITHUB_MAX_REQUEST_BYTES:-1048576}",
            caddy,
        )
        for service_name, block in (
            ("caddy", caddy),
            ("web", web),
            ("node-runner", node),
        ):
            self.assertNotIn(
                "AC_GITHUB_WEBHOOK_SECRET",
                block,
                f"{service_name} must not receive the GitHub webhook secret",
            )
        for block in (web, node):
            self.assertNotIn("AC_COORDINATOR_UPSTREAM", block)
            self.assertNotIn("AC_GITHUB_", block)
        # No GitHub webhook secret is added to the compose secrets/volumes;
        # it is a plain env secret in git-ignored deploy/.env (like notifier).
        secrets = re.search(r"(?ms)^secrets:\n(.*?)(?=^services:)", self.text)
        self.assertIsNotNone(secrets)
        self.assertNotIn("github", secrets.group(1).lower())
        # Caddy remains the only edge-published service and reaches the
        # coordinator only over the internal backend network.
        self.assertIn("- backend", caddy)
        self.assertNotIn("- edge", coordinator)

    def test_group_role_prefix_and_audit_push_configuration(self) -> None:
        web = self._service_block("web")
        coordinator = self._service_block("coordinator")
        caddy = self._service_block("caddy")
        node = self._service_block("node-runner")
        notifier = self._service_block("notifier")
        # Round 7: the web partitions Caddy-forwarded OIDC groups into roles
        # with AC_WEB_GROUP_ROLE_PREFIX (default role:; empty disables). Caddy
        # still forwards groups as X-Authenticated-Projects and strips client
        # identity/roles headers; no custom proxy or secret is required.
        self.assertIn(
            'AC_WEB_GROUP_ROLE_PREFIX: "${AC_WEB_GROUP_ROLE_PREFIX:-role:}"',
            web,
        )
        self.assertIn(
            "AC_WEB_IDENTITY_ROLES_HEADER: ${AC_WEB_IDENTITY_ROLES_HEADER:-X-Authenticated-Roles}",
            web,
        )
        self.assertIn(
            "AC_WEB_PROJECT_CLAIMS_HEADER: X-Authenticated-Projects",
            web,
        )
        for name, block in (
            ("coordinator", coordinator),
            ("caddy", caddy),
            ("node-runner", node),
            ("notifier", notifier),
        ):
            self.assertNotRegex(
                block,
                r"(?m)^\s+AC_WEB_GROUP_ROLE_PREFIX:",
                f"{name} must not need the web group-role prefix",
            )
        # Caddy keeps stripping client copies of roles/groups headers and
        # forwarding the verified groups/projects header (existing boundary).
        caddyfile = _read(DEPLOY / "caddy" / "Caddyfile")
        self.assertIn("request_header -X-Authenticated-Roles", caddyfile)
        self.assertIn("request_header -X-Auth-Request-Groups", caddyfile)
        self.assertIn(
            "header_up X-Authenticated-Projects {http.request.header.X-Auth-Request-Groups}",
            caddyfile,
        )
        # Audit-export push env is cron/export-runner only: never a compose
        # service env, no secret mount, and no service receives it.
        for service_name, block in (
            ("coordinator", coordinator),
            ("web", web),
            ("caddy", caddy),
            ("node-runner", node),
            ("notifier", notifier),
        ):
            self.assertNotIn(
                "AC_AUDIT_PUSH",
                block,
                f"audit-push env must not be passed to {service_name}",
            )
        self.assertNotIn("AC_AUDIT_PUSH", self.text)

    def test_identity_configuration(self) -> None:
        self.assertIn("AC_IDENTITY_MODE: trusted-header", self.text)
        self.assertIn("AC_IDENTITY_HEADER: X-Authenticated-Subject", self.text)
        self.assertIn("AC_WEB_IDENTITY_MODE: trusted-header", self.text)
        self.assertIn("AC_WEB_IDENTITY_HEADER: X-Authenticated-Subject", self.text)
        self.assertIn("AC_WEB_PROJECT_CLAIMS_HEADER: X-Authenticated-Projects", self.text)
        self.assertIn("AC_IDENTITY_PROJECTS_HEADER: X-Authenticated-Projects", self.text)
        self.assertIn("OAUTH2_PROXY_OIDC_GROUPS_CLAIM: ${AC_OIDC_GROUPS_CLAIM:-groups}", self.text)
        self.assertIn("AC_ENFORCE_DEVICE_SCOPE: ${AC_ENFORCE_DEVICE_SCOPE:-1}", self.text)
        self.assertIn("AC_ENFORCE_PAIRING_IDENTITY: ${AC_ENFORCE_PAIRING_IDENTITY:-1}", self.text)
        # Maker-checker roles/approver wiring (Round 2): Caddy strips the
        # configured roles header (derived from AC_IDENTITY_ROLES_HEADER, with a
        # safe default when empty), web reads/forwards AC_WEB_IDENTITY_ROLES_HEADER,
        # and the coordinator accepts AC_IDENTITY_ROLES_HEADER (empty disables
        # roles parsing, so `-` rather than `:-` preserves an explicit empty
        # value) plus the AC_APPROVER_SUBJECTS allowlist (empty default).
        self.assertIn(
            "AC_CADDY_ROLES_HEADER: ${AC_IDENTITY_ROLES_HEADER:-X-Authenticated-Roles}",
            self.text,
        )
        self.assertIn(
            "AC_WEB_IDENTITY_ROLES_HEADER: ${AC_WEB_IDENTITY_ROLES_HEADER:-X-Authenticated-Roles}",
            self.text,
        )
        self.assertIn(
            "AC_IDENTITY_ROLES_HEADER: ${AC_IDENTITY_ROLES_HEADER-X-Authenticated-Roles}",
            self.text,
        )
        self.assertIn("AC_APPROVER_SUBJECTS: ${AC_APPROVER_SUBJECTS:-}", self.text)
        caddy_block = self._service_block("caddy")
        self.assertIn("AC_CADDY_ROLES_HEADER:", caddy_block)
        web_block = self._service_block("web")
        self.assertIn("AC_WEB_IDENTITY_ROLES_HEADER:", web_block)
        coordinator_block = self._service_block("coordinator")
        self.assertIn("AC_IDENTITY_ROLES_HEADER:", coordinator_block)
        self.assertIn("AC_APPROVER_SUBJECTS:", coordinator_block)
        self.assertNotIn("AC_IDENTITY_MODE: dev", self.text)
        self.assertNotIn("AC_WEB_IDENTITY_MODE: dev", self.text)

    def test_images_are_pinned_and_caddy_is_patched(self) -> None:
        self.assertNotIn(":latest", self.text)
        caddy = re.search(r"AC_CADDY_IMAGE:-caddy:([0-9.]+)-alpine", self.text)
        self.assertIsNotNone(caddy)
        version = tuple(int(part) for part in caddy.group(1).split("."))
        self.assertGreaterEqual(version, (2, 11, 2), "Caddy must include CVE-2026-30851 fix")
        self.assertRegex(self.text, r"oauth2-proxy/oauth2-proxy:v7\.15\.6-alpine")
        self.assertIn("read_only: true", self.text)
        self.assertIn("no-new-privileges:true", self.text)
        self.assertIn("cap_drop:", self.text)

    def test_healthchecks_logging_restart_and_volumes(self) -> None:
        # 5 default services + the profiled notifier service (`--profile notify`).
        self.assertEqual(self.text.count("healthcheck:"), 6)
        self.assertEqual(self.text.count("restart: unless-stopped"), 6)
        self.assertEqual(self.text.count("logging: *default-logging"), 6)
        for volume in ("coordinator_data:", "node_data:", "node_workspaces:"):
            self.assertIn(volume, self.text)
        self.assertIn("max-size:", self.text)
        self.assertIn("max-file:", self.text)
        self.assertIn("secrets:", self.text)
        self.assertIn("oauth2_client_secret:", self.text)
        self.assertIn("oauth2_cookie_secret:", self.text)
        self.assertIn("node_token:", self.text)
        self.assertIn("node_tokens:", self.text)

    def test_optional_notifier_profile_is_internal_and_disabled_by_default(self) -> None:
        notifier = self._service_block("notifier")
        self.assertIn('profiles: ["notify"]', notifier)
        self.assertIn(
            "image: ${AC_COORDINATOR_IMAGE:-agentconsistency/coordinator:1.0.0-pilot}",
            notifier,
        )
        self.assertIn(
            'command: ["python", "-m", "services.coordinator.notifier", "--loop"]',
            notifier,
        )
        self.assertIn("restart: unless-stopped", notifier)
        self.assertIn("depends_on:", notifier)
        self.assertIn("condition: service_healthy", notifier)
        self.assertIn("coordinator_data:/var/lib/agentconsistency/coordinator", notifier)
        self.assertIn("read_only: true", notifier)
        self.assertIn("cap_drop:", notifier)
        self.assertIn("- ALL", notifier)
        self.assertIn("no-new-privileges:true", notifier)
        self.assertIn("tmpfs:", notifier)
        self.assertIn("logging: *default-logging", notifier)
        self.assertIn("healthcheck:", notifier)
        self.assertIn(
            'test: ["CMD", "python", "-m", "services.coordinator.notifier", "--status"]',
            notifier,
        )
        # No published ports; backend for the shared DB + dedicated outbound
        # notify-egress for webhook delivery; no edge/node-egress; no node secrets.
        self.assertNotIn("ports:", notifier)
        self.assertNotIn("expose:", notifier)
        self.assertIn("networks:\n      - backend\n      # Outbound webhook egress only", notifier)
        self.assertIn("- notify-egress", notifier)
        self.assertNotIn("- edge", notifier)
        self.assertNotIn("- node-egress", notifier)
        self.assertNotIn("secrets:", notifier)
        self.assertNotIn("node_token", notifier)
        # Shared coordinator DB; AC_NOTIFY_DB wins over AC_COORDINATOR_DB.
        db_path = "/var/lib/agentconsistency/coordinator/coordinator.sqlite3"
        self.assertIn(f"AC_NOTIFY_DB: ${{AC_NOTIFY_DB:-{db_path}}}", notifier)
        self.assertIn(f"AC_COORDINATOR_DB: {db_path}", notifier)
        # Webhook URL / HMAC secret default empty; no hardcoded real URLs.
        self.assertIn("AC_NOTIFY_WEBHOOK_URL: ${AC_NOTIFY_WEBHOOK_URL:-}", notifier)
        self.assertIn("AC_NOTIFY_SECRET: ${AC_NOTIFY_SECRET:-}", notifier)
        for key, value in (
            ("AC_NOTIFY_FORMAT", "generic"),
            ("AC_NOTIFY_EVENTS", "ApprovalOpened,ApprovalDecided"),
            ("AC_NOTIFY_PUBLIC_URL", ""),
            ("AC_NOTIFY_TIMEOUT_SECONDS", "5"),
            ("AC_NOTIFY_MAX_ATTEMPTS", "5"),
            ("AC_NOTIFY_BACKOFF_SECONDS", "5"),
            ("AC_NOTIFY_POLL_SECONDS", "10"),
            ("AC_NOTIFY_BACKFILL", "0"),
        ):
            default = (
                "${" + key + ":-" + value + "}" if value else "${" + key + ":-}"
            )
            self.assertIn(f"{key}: {default}", notifier, (key, default))
        for url_marker in ("hooks.slack.com", "open.feishu.cn", "oapi.dingtalk.com"):
            self.assertNotIn(url_marker, notifier)
        # Exactly one profiled service in the production compose file; the
        # default stack is checked to exclude it by validate.sh.
        self.assertEqual(self.text.count("profiles:"), 1)

    def test_notifier_smoke_assets_are_test_only(self) -> None:
        override = _read(TESTS / "smoke" / "compose.notifier-smoke.yaml")
        self.assertIn("Test-only", override)
        self.assertIn("notify-receiver:", override)
        self.assertIn("notify_receiver.py", override)
        self.assertIn("- backend", override)
        self.assertIn("- notify-egress", override)
        code = "\n".join(
            line for line in override.splitlines() if not line.lstrip().startswith("#")
        )
        self.assertNotIn("ports:", code)
        self.assertNotIn("- edge", code)
        # Production compose, host-node override and validate never load the
        # test-only receiver/override or expose a receiver service.
        for path in (
            DEPLOY / "compose.yaml",
            DEPLOY / "compose.host-node.yaml",
            DEPLOY / "scripts" / "validate.sh",
        ):
            text = _read(path)
            self.assertNotIn("notify-receiver", text, str(path))
            self.assertNotIn("notify_receiver.py", text, str(path))
            self.assertNotIn("compose.notifier-smoke.yaml", text, str(path))
        run = _read(TESTS / "smoke" / "run_notifier_smoke.py")
        for needle in (
            "Test-only",
            "--profile",
            "--once",
            "--backfill",
            "--status",
            "ApprovalOpened",
            "ApprovalDecided",
            "hmac.new",
            "deepLink",
            "AC_NOTIFY_WEBHOOK_URL=",
        ):
            self.assertIn(needle, run, needle)
        receiver = _read(TESTS / "smoke" / "notify_receiver.py")
        self.assertIn("Test-only", receiver)
        self.assertIn("AC_RECEIVER_OUT", receiver)

    def test_quorum_auth_stub_smoke_assets(self) -> None:
        run = _read(TESTS / "smoke" / "run_smoke.sh")
        for needle in (
            "dual-approval",
            "P9:carol@example.com,P9:erin@example.com",
            "COOKIE_ERIN_P9",
            "APPROVAL_ALREADY_DECIDED",
            "SELF_APPROVAL_FORBIDDEN",
            "APPROVER_NOT_AUTHORIZED",
            'item["requiredApprovals"]',
            'item["decisionCount"]',
            'item["approvalsRemaining"]',
            'a["partiallyApproved"]',
            'a["decisions"]["recorded"]',
            "CORRECTION:REPLAN",
        ):
            self.assertIn(needle, run, needle)
        # Quorum smoke stays on the default auth-stub stack (no notifier
        # profile) and must not change the default notifier event list.
        self.assertNotIn("--profile notify", run)
        env = _read(DEPLOY / ".env.example")
        self.assertRegex(
            env, r"(?m)^AC_NOTIFY_EVENTS=ApprovalOpened,ApprovalDecided$"
        )

    def test_github_webhook_smoke_assets(self) -> None:
        run = _read(TESTS / "smoke" / "run_smoke.sh")
        for needle in (
            "/integrations/github/issues",
            "ac:dual-approval",
            "X-Hub-Signature-256",
            "INVALID_SIGNATURE",
            "REPO_NOT_CONFIGURED",
            "SCENARIO_POLICY_UNSUPPORTED",
            "X-GitHub-Event",
            "X-GitHub-Delivery",
            "MARKER-GH-TITLE-6f3a",
            "MARKER-GH-BODY-6f3a",
            'd["issueOrigin"]',
            'd["tasks"]["issueLinked"]',
            'item["issueOrigin"]',
            "acceptanceEligible",
            "smoke-gh-delivery",
            "smoke-gh-final-carol",
            "smoke-gh-final-erin",
            "AC_GITHUB_WEBHOOK_SECRET",
            "AC_GITHUB_REPOS",
        ):
            self.assertIn(needle, run, needle)
        # The smoke config keeps the GitHub integration behind an ephemeral
        # secret (no real value) and does not enable the notifier profile.
        self.assertIn("GITHUB_WEBHOOK_SECRET=\"$(openssl rand -hex 32)\"", run)
        self.assertNotIn("ghp_", run)
        self.assertNotIn("github_pat_", run)

    def test_node_protocol_token_is_a_secret_only_for_coordinator_and_node(self) -> None:
        secrets = re.search(
            r"(?ms)^secrets:\n(.*?)(?=^services:)", self.text
        )
        self.assertIsNotNone(secrets)
        self.assertIn("node_token:", secrets.group(1))
        self.assertIn("${AC_SECRETS_DIR:-./secrets}/node-token", secrets.group(1))
        self.assertIn("node_tokens:", secrets.group(1))
        self.assertIn("${AC_SECRETS_DIR:-./secrets}/node-tokens", secrets.group(1))
        coordinator = self._service_block("coordinator")
        node = self._service_block("node-runner")
        notifier = self._service_block("notifier")
        coordinator_secrets = re.search(
            r"(?ms)^    secrets:\n((?:      - \S+\n)+)", coordinator
        )
        self.assertIsNotNone(coordinator_secrets)
        self.assertEqual(
            [line.strip()[2:] for line in coordinator_secrets.group(1).splitlines()],
            ["node_tokens"],
        )
        self.assertIn("AC_NODE_AUTH_MODE: ${AC_NODE_AUTH_MODE:-per-node}", coordinator)
        self.assertNotIn("- node_token\n", coordinator)
        self.assertNotIn("AC_NODE_TOKEN:", coordinator)
        self.assertNotIn("secrets:", notifier)
        self.assertNotIn("AC_NODE_TOKEN", notifier)
        node_secrets = re.search(
            r"(?ms)^    secrets:\n((?:      - \S+\n)+)", node
        )
        self.assertIsNotNone(node_secrets)
        self.assertEqual(
            [line.strip()[2:] for line in node_secrets.group(1).splitlines()],
            ["node_token"],
        )
        self.assertNotIn("AC_NODE_TOKEN:", node)
        self.assertNotIn("node_tokens", node)
        for name in ("caddy", "oauth2-proxy", "web"):
            block = self._service_block(name)
            self.assertNotIn("node_token", block, f"{name} must not receive node token secrets")
            self.assertNotIn("node_tokens", block, f"{name} must not receive the node token map")
        # No token value is hardcoded anywhere.
        self.assertNotRegex(self.text, r"AC_NODE_TOKEN:\s*\S+")
        # Legacy shared mode is an explicit opt-in override, never the default.
        shared = _read(DEPLOY / "compose.shared-node-token.yaml")
        self.assertIn("AC_NODE_AUTH_MODE: shared", shared)
        self.assertIn("- node_token", shared)
        self.assertIn("migration", shared.lower())
        self.assertIn("LEGACY", shared)
        for name in (
            "run_smoke.sh",
            "run_oidc_smoke.sh",
            "run_real_model_smoke.sh",
            "run_host_node_codex_smoke.sh",
            "compose.smoke.yaml",
            "compose.oidc-smoke.yaml",
            "compose.real-model.yaml",
            "compose.real-model-claude.yaml",
        ):
            self.assertNotIn(
                "compose.shared-node-token.yaml",
                _read(DEPLOY / "tests" / "smoke" / name),
                name,
            )

    def test_no_hardcoded_secret_values(self) -> None:
        self.assertNotRegex(
            self.text,
            r"OAUTH2_PROXY_(CLIENT_SECRET|COOKIE_SECRET):\s*[^\s$]",
        )
        self.assertNotRegex(self.text, r"(?i)(password|api[_-]?key)\s*[:=]\s*['\"]?[A-Za-z0-9_-]{8,}")
        self.assertNotIn("BEGIN PRIVATE KEY", self.text)


class CaddyfileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = _read(DEPLOY / "caddy" / "Caddyfile")
        self.read_api = self._regex("public_api_read")
        self.write_api = self._regex("public_api_write")

    def _regex(self, name: str) -> re.Pattern[str]:
        match = re.search(rf"path_regexp\s+{name}\s+(\S+)", self.text)
        self.assertIsNotNone(match, f"{name} path_regexp missing")
        return re.compile(match.group(1))

    def _caddy_matches(self, method: str, path: str) -> bool:
        if method == "GET":
            return self.read_api.match(path) is not None
        if method == "POST":
            return self.write_api.match(path) is not None
        return False

    def test_github_webhook_route_is_exact_post_only_direct_to_coordinator(self) -> None:
        # Exact public webhook path, outside the browser /api/* allowlist and
        # with no OIDC/forward_auth; it rewrites to the coordinator endpoint.
        self.assertIn(
            "@github_webhook_path path /integrations/github/issues", self.text
        )
        self.assertNotIn("path /integrations/*", self.text)
        self.assertNotIn("/api/v1/integrations", self.text)
        self.assertIsNone(self.read_api.match("/integrations/github/issues"))
        self.assertIsNone(self.write_api.match("/integrations/github/issues"))
        self.assertNotIn("integrations", self.read_api.pattern)
        self.assertNotIn("integrations", self.write_api.pattern)
        self.assertNotIn("AC_GITHUB_WEBHOOK_SECRET", self.text)

        webhook_start = self.text.index("@github_webhook_path")
        oauth_start = self.text.index("handle /oauth2/*")
        self.assertLess(webhook_start, oauth_start)
        webhook = self.text[webhook_start:oauth_start]
        # No browser authentication on this one route; direct coordinator proxy.
        self.assertNotIn("forward_auth", webhook)
        self.assertNotIn("import auth_and_proxy", webhook)
        self.assertNotIn("AC_WEB_UPSTREAM", webhook)
        self.assertNotIn("AC_OAUTH2_UPSTREAM", webhook)
        self.assertNotIn("copy_headers", webhook)
        self.assertNotIn("header_up X-Authenticated", webhook)
        for expected in (
            "@github_webhook_post method POST",
            '@github_webhook_query expression {http.request.uri.query} != ""',
            'respond `{"code":"INVALID_REQUEST","message":"webhook query parameters are not allowed"}` 400',
            'respond `{"code":"METHOD_NOT_ALLOWED","message":"method not allowed"}` 405',
            "request_body {",
            "max_size {$AC_GITHUB_MAX_REQUEST_BYTES:1048576}",
            "rewrite * /v1/integrations/github/issues",
            "reverse_proxy {$AC_COORDINATOR_UPSTREAM:coordinator:8080}",
        ):
            self.assertIn(expected, webhook, expected)
        # Client identity/node/auth/cookie/forwarded headers are stripped on
        # the webhook route before it reaches the coordinator.
        for header in (
            "Cookie",
            "Authorization",
            "X-Authenticated-Subject",
            "X-Authenticated-Projects",
            "X-Authenticated-Roles",
            "X-Auth-Request-User",
            "X-Auth-Request-Email",
            "X-Auth-Request-Groups",
            "X-Auth-Request-Roles",
            "X-Auth-Request-Preferred-Username",
            "X-Forwarded-User",
            "X-Forwarded-Email",
            "X-Forwarded-Groups",
            "X-Forwarded-For",
            "X-Actor",
            "X-Node-Id",
            "X-Node-Token",
        ):
            self.assertIn(f"request_header -{header}", webhook, header)
        for header in (
            "Cookie",
            "Authorization",
            "X-Authenticated-Subject",
            "X-Auth-Request-User",
            "X-Auth-Request-Email",
            "X-Auth-Request-Groups",
            "X-Auth-Request-Roles",
            "X-Forwarded-User",
            "X-Forwarded-Email",
            "X-Forwarded-Groups",
            "X-Actor",
            "X-Node-Id",
            "X-Node-Token",
        ):
            self.assertIn(f"header_up -{header}", webhook, header)
        # GitHub webhook headers are forwarded unchanged (never stripped).
        for header in (
            "X-Hub-Signature-256",
            "X-GitHub-Event",
            "X-GitHub-Delivery",
            "Content-Type",
        ):
            self.assertNotIn(f"header_up -{header}", webhook, header)
            self.assertNotIn(f"request_header -{header}", webhook, header)
        # Other /integrations/* paths keep the normal OIDC/web catch-all (no
        # broad webhook matcher and no silent coordinator proxy).
        self.assertIn("handle /oauth2/*", self.text)
        self.assertIn(
            "handle {\n\t\t\timport auth_and_proxy",
            self.text,
        )

    def test_public_api_allowlist_matches_web_client(self) -> None:
        sys.path.insert(0, str(ROOT))
        try:
            web = importlib.import_module("clients.web.server")
        finally:
            sys.path.pop(0)
        self.assertIn(
            "handle @public_api_read {\n\t\t\t\timport auth_and_proxy\n\t\t\t}",
            self.text,
        )
        self.assertIn(
            "handle @public_api_write {\n\t\t\t\timport auth_and_proxy\n\t\t\t}",
            self.text,
        )
        read_block = self.text.split("@public_api_read {", 1)[1].split("}", 1)[0]
        write_block = self.text.split("@public_api_write {", 1)[1].split("}", 1)[0]
        self.assertIn("method GET", read_block)
        self.assertIn("method POST", write_block)
        self.assertNotIn("method GET POST", self.text)
        for method in ("GET", "PUT", "PATCH", "DELETE"):
            self.assertFalse(web._api_path_allowed("/api/v1/requirement-checks", method))
            self.assertFalse(self._caddy_matches(method, "/api/v1/requirement-checks"))
        for method, path in ALLOWED_API:
            self.assertTrue(
                web._api_path_allowed(path, method),
                f"web client should allow {method} {path}",
            )
            self.assertTrue(
                self._caddy_matches(method, path),
                f"Caddy allowlist should allow {method} {path}",
            )
        for path in BLOCKED_API:
            for method in ("GET", "POST"):
                self.assertFalse(
                    web._api_path_allowed(path, method),
                    f"web client must block {method} {path}",
                )
                self.assertFalse(
                    self._caddy_matches(method, path),
                    f"Caddy allowlist must block {method} {path}",
                )
            self.assertIsNone(
                self.read_api.match(path),
                f"Caddy allowlist must block {path}",
            )

    def test_goal_revision_is_post_only_at_the_edge(self) -> None:
        sys.path.insert(0, str(ROOT))
        try:
            web = importlib.import_module("clients.web.server")
        finally:
            sys.path.pop(0)
        goals = "/api/v1/tasks/T1/goals"
        # POST is allowed by both the web proxy allowlist and the Caddy write
        # matcher; GET stays blocked by both layers.
        self.assertTrue(web._api_path_allowed(goals, "POST"))
        self.assertTrue(self._caddy_matches("POST", goals))
        self.assertFalse(web._api_path_allowed(goals, "GET"))
        self.assertFalse(self._caddy_matches("GET", goals))
        self.assertIsNone(self.read_api.match(goals))
        # Other methods never reach the proxy (Caddy only matches GET/POST).
        for method in ("PUT", "PATCH", "DELETE"):
            self.assertFalse(self._caddy_matches(method, goals))
            self.assertFalse(web._api_path_allowed(goals, method))
        # Method/path mismatches stay blocked in both layers.
        for method, path in (
            ("GET", "/api/v1/tasks/T1/hold"),
            ("GET", "/api/v1/tasks/T1/commands"),
            ("POST", "/api/v1/tasks/T1/events"),
        ):
            self.assertFalse(web._api_path_allowed(path, method))
            self.assertFalse(self._caddy_matches(method, path))

    def test_project_overview_is_get_only_at_the_edge(self) -> None:
        sys.path.insert(0, str(ROOT))
        try:
            web = importlib.import_module("clients.web.server")
        finally:
            sys.path.pop(0)
        overview = "/api/v1/projects/P9/overview"
        # GET is allowed by both the web proxy allowlist and the Caddy read
        # matcher; writes never match either layer.
        self.assertTrue(web._api_path_allowed(overview, "GET"))
        self.assertTrue(self._caddy_matches("GET", overview))
        self.assertIsNotNone(self.read_api.match(overview))
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            self.assertFalse(web._api_path_allowed(overview, method))
            self.assertFalse(self._caddy_matches(method, overview))
            self.assertIsNone(self.write_api.match(overview))
        # Extra segments, encoded/traversal variants, trailing slashes and
        # unsafe project ids stay blocked in both layers.
        for path in (
            "/api/v1/projects/P9/overview/extra",
            "/api/v1/projects/P9/overview%2Fextra",
            "/api/v1/projects/P9%2Foverview",
            "/api/v1/projects/%2e%2e/overview",
            "/api/v1/projects/P9/overview%20",
            "/api/v1/projects/P9/overview/",
            "/api/v1/projects/P9/nodes/overview",
            "/api/v1/projects//overview",
        ):
            with self.subTest(path=path):
                self.assertFalse(web._api_path_allowed(path, "GET"))
                self.assertFalse(self._caddy_matches("GET", path))
                self.assertIsNone(self.read_api.match(path))
        # The project-id slug shape accepts safe ids only; nodes and overview
        # share the same project matcher.
        for path in (
            "/api/v1/projects/P9/nodes",
            "/api/v1/projects/proj-1.2_x:y/overview",
        ):
            with self.subTest(path=path):
                self.assertTrue(self._caddy_matches("GET", path))
        for path in (
            "/api/v1/projects/-bad/overview",
            "/api/v1/projects/P9%2Fother/overview",
            "/api/v1/projects/P9%20x/overview",
        ):
            with self.subTest(path=path):
                self.assertFalse(self._caddy_matches("GET", path))
        # Blocked families remain blocked for every method.
        for path in (
            "/api/v1/nodes/N3/heartbeat",
            "/api/v1/nodes/N3/commands",
            "/api/v1/commands/C1/claim",
            "/api/v1/runs/R1/events",
            "/api/v1/pairings",
            "/api/v1/devices/D1/revoke",
        ):
            for method in ("GET", "POST"):
                self.assertFalse(self._caddy_matches(method, path), f"{method} {path}")

    def test_project_registry_is_read_only_at_the_edge(self) -> None:
        sys.path.insert(0, str(ROOT))
        try:
            web = importlib.import_module("clients.web.server")
        finally:
            sys.path.pop(0)
        for path in ("/api/v1/projects", "/api/v1/projects/P9"):
            self.assertTrue(web._api_path_allowed(path, "GET"))
            self.assertTrue(self._caddy_matches("GET", path))
            self.assertIsNotNone(self.read_api.match(path))
            self.assertIsNone(self.write_api.match(path))
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            self.assertFalse(web._api_path_allowed("/api/v1/projects", method))
            self.assertFalse(self._caddy_matches(method, "/api/v1/projects"))
            self.assertFalse(web._api_path_allowed("/api/v1/projects/P9", method))
            self.assertFalse(self._caddy_matches(method, "/api/v1/projects/P9"))
        for path in (
            "/api/v1/projects/",
            "/api/v1/projects/P9/",
            "/api/v1/projects/P9?x=1",
            "/api/v1/projects/P9%2Fother",
            "/api/v1/projects/%2e%2e",
            "/api/v1/projects/-bad",
            "/api/v1/projects/P9/extra",
        ):
            with self.subTest(path=path):
                self.assertFalse(web._api_path_allowed(path, "GET"))
                self.assertFalse(self._caddy_matches("GET", path))
        # Host-local project onboarding is loopback-only and never exposed at
        # the public edge (including its capabilities probe).
        for path in (
            "/api/v1/host/capabilities",
            "/api/v1/host/projects",
            "/api/v1/host/projects/preview",
            "/api/v1/host/fs/directories",
            "/api/v1/host/status",
            "/api/v1/host/projects/P9",
        ):
            for method in ("GET", "POST", "DELETE"):
                self.assertFalse(web._api_path_allowed(path, method), f"{method} {path}")
                self.assertFalse(self._caddy_matches(method, path), f"{method} {path}")

    def test_p4_task_control_is_post_only_at_the_edge(self) -> None:
        sys.path.insert(0, str(ROOT))
        try:
            web = importlib.import_module("clients.web.server")
        finally:
            sys.path.pop(0)
        commands = "/api/v1/tasks/T1/commands"
        # No new Caddy route was needed for P4: POST /tasks/{id}/commands is in
        # the write matcher (with hold/goals) and the web proxy allows it.
        self.assertIn("/commands", self.write_api.pattern)
        self.assertTrue(web._api_path_allowed(commands, "POST"))
        self.assertTrue(self._caddy_matches("POST", commands))
        for method in ("GET", "PUT", "PATCH", "DELETE"):
            self.assertFalse(web._api_path_allowed(commands, method))
            self.assertFalse(self._caddy_matches(method, commands))
        for method, path in (
            ("GET", "/api/v1/commands/C1"),
            ("POST", "/api/v1/commands/C1/claim"),
            ("POST", "/api/v1/commands/C1/receipts"),
            ("GET", "/api/v1/nodes/N3/commands"),
            ("GET", "/api/v1/runs/R1/events"),
            ("POST", "/api/v1/runs/R1/bundles"),
        ):
            self.assertFalse(
                web._api_path_allowed(path, method),
                f"web client must block {method} {path}",
            )
            self.assertFalse(
                self._caddy_matches(method, path),
                f"Caddy allowlist must block {method} {path}",
            )

    def test_takeover_is_post_only_at_the_edge(self) -> None:
        sys.path.insert(0, str(ROOT))
        try:
            web = importlib.import_module("clients.web.server")
        finally:
            sys.path.pop(0)
        takeover = "/api/v1/tasks/T1/takeover"
        # Explicit same-node takeover is POST-only in both layers; no GET
        # route is exposed and no target-node parameter reaches the edge.
        self.assertIn("/takeover", self.write_api.pattern)
        self.assertNotIn("takeover", self.read_api.pattern)
        self.assertTrue(web._api_path_allowed(takeover, "POST"))
        self.assertTrue(self._caddy_matches("POST", takeover))
        self.assertTrue(web._api_path_allowed(takeover + "?dryRun=1", "POST"))
        for method in ("GET", "PUT", "PATCH", "DELETE"):
            self.assertFalse(web._api_path_allowed(takeover, method), method)
            self.assertFalse(self._caddy_matches(method, takeover), method)
            self.assertIsNone(self.read_api.match(takeover), method)
        for method, path in (
            ("GET", "/api/v1/tasks/T1/takeover"),
            ("GET", "/api/v1/tasks/T1/takeover/extra"),
            ("POST", "/api/v1/tasks/T1/takeover/extra"),
            ("GET", "/api/v1/tasks/T1/takeover%2Fextra"),
            ("POST", "/api/v1/tasks/T1/takeover%2Fextra"),
            ("POST", "/api/v1/runs/R1/takeover"),
        ):
            self.assertFalse(
                web._api_path_allowed(path, method),
                f"web client must block {method} {path}",
            )
            if "%2F" not in path:
                self.assertFalse(
                    self._caddy_matches(method, path),
                    f"Caddy allowlist must block {method} {path}",
                )

    def test_goal_compiler_compile_is_post_only_at_the_edge(self) -> None:
        sys.path.insert(0, str(ROOT))
        try:
            web = importlib.import_module("clients.web.server")
        finally:
            sys.path.pop(0)
        compile_path = "/api/v1/goals/compile"
        # Stateless GoalCompiler candidate helper: POST-only in both layers;
        # GET/PUT and task-prefixed/extra-segment variants stay blocked.
        self.assertIn("goals/compile", self.write_api.pattern)
        self.assertNotIn("compile", self.read_api.pattern)
        self.assertTrue(web._api_path_allowed(compile_path, "POST"))
        self.assertTrue(self._caddy_matches("POST", compile_path))
        self.assertTrue(
            web._api_path_allowed(compile_path + "?dryRun=1", "POST")
        )
        for method in ("GET", "PUT", "PATCH", "DELETE"):
            self.assertFalse(web._api_path_allowed(compile_path, method), method)
            self.assertFalse(self._caddy_matches(method, compile_path), method)
            self.assertIsNone(self.read_api.match(compile_path), method)
        for method, path in (
            ("GET", "/api/v1/goals/compile"),
            ("GET", "/api/v1/goals/compile/extra"),
            ("POST", "/api/v1/goals/compile/extra"),
            ("GET", "/api/v1/goals/compile%2Fextra"),
            ("POST", "/api/v1/goals/compile%2Fextra"),
            ("POST", "/api/v1/tasks/T1/goals/compile"),
            ("POST", "/api/v1/goals"),
        ):
            self.assertFalse(
                web._api_path_allowed(path, method),
                f"web client must block {method} {path}",
            )
            if "%2F" not in path:
                self.assertFalse(
                    self._caddy_matches(method, path),
                    f"Caddy allowlist must block {method} {path}",
                )

    def test_scenario_packs_are_get_only_at_the_edge(self) -> None:
        sys.path.insert(0, str(ROOT))
        try:
            web = importlib.import_module("clients.web.server")
        finally:
            sys.path.pop(0)
        paths = (
            "/api/v1/scenario-packs",
            "/api/v1/scenario-packs/frontend-change",
        )
        # The built-in Scenario Pack catalog is read-only at the public edge
        # and web proxy; it is not exposed on the node gateway or writable.
        self.assertIn("scenario-packs", self.read_api.pattern)
        self.assertNotIn("scenario-packs", self.write_api.pattern)
        for path in paths:
            with self.subTest(path=path):
                self.assertTrue(web._api_path_allowed(path, "GET"))
                self.assertTrue(self._caddy_matches("GET", path))
                self.assertIsNotNone(self.read_api.match(path))
                self.assertFalse(self._caddy_matches("POST", path))
                for method in ("POST", "PUT", "PATCH", "DELETE"):
                    self.assertFalse(web._api_path_allowed(path, method), method)
                    self.assertFalse(self._caddy_matches(method, path), method)
                self.assertTrue(
                    web._api_path_allowed(path + "?refresh=1", "GET")
                )
        for method, path in (
            ("GET", "/api/v1/scenario-packs/frontend-change/extra"),
            ("POST", "/api/v1/scenario-packs/frontend-change/extra"),
            ("GET", "/api/v1/scenario-packs/frontend-change%2Fextra"),
            ("POST", "/api/v1/scenario-packs/frontend-change%2Fextra"),
            ("GET", "/api/v1/tasks/T1/scenario-packs"),
            ("POST", "/api/v1/tasks/T1/scenario-packs"),
            ("POST", "/api/v1/scenario-packs"),
            ("POST", "/api/v1/scenario-packs/frontend-change"),
            ("PUT", "/api/v1/scenario-packs/frontend-change"),
            ("DELETE", "/api/v1/scenario-packs/frontend-change"),
        ):
            self.assertFalse(
                web._api_path_allowed(path, method),
                f"web client must block {method} {path}",
            )
            if "%2F" not in path:
                self.assertFalse(
                    self._caddy_matches(method, path),
                    f"Caddy allowlist must block {method} {path}",
                )

    def test_q6_context_manifest_audit_is_get_only_at_the_edge(self) -> None:
        sys.path.insert(0, str(ROOT))
        try:
            web = importlib.import_module("clients.web.server")
        finally:
            sys.path.pop(0)
        q6 = "/api/v1/tasks/T1/context-manifests"
        # Read-only Q6 audit list: GET allowed by both the web proxy allowlist
        # and the Caddy read matcher; query strings are forwarded untouched by
        # the web proxy and do not affect Caddy's path matcher.
        self.assertTrue(web._api_path_allowed(q6, "GET"))
        self.assertTrue(self._caddy_matches("GET", q6))
        self.assertTrue(web._api_path_allowed(q6 + "?runId=run-1&limit=1", "GET"))
        self.assertIn("context-manifests", self.read_api.pattern)
        self.assertNotIn("context-manifests", self.write_api.pattern)
        # No write methods on the task audit route, and no edge access to the
        # node-only E3 upload route or extra subpaths.
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            self.assertFalse(web._api_path_allowed(q6, method), method)
            self.assertFalse(self._caddy_matches(method, q6), method)
        for method, path in (
            ("POST", "/api/v1/runs/R1/context-manifests"),
            ("GET", "/api/v1/runs/R1/context-manifests"),
            ("GET", "/api/v1/tasks/T1/context-manifests/extra"),
            ("POST", "/api/v1/tasks/T1/context-manifests/extra"),
            ("GET", "/api/v1/tasks/T1/context-manifests%2Fextra"),
        ):
            self.assertFalse(
                web._api_path_allowed(path, method),
                f"web client must block {method} {path}",
            )
            if "%2F" not in path:
                self.assertFalse(
                    self._caddy_matches(method, path),
                    f"Caddy allowlist must block {method} {path}",
                )

    def test_stage2_sop_and_evidence_routes_are_get_only_at_the_edge(self) -> None:
        sys.path.insert(0, str(ROOT))
        try:
            web = importlib.import_module("clients.web.server")
        finally:
            sys.path.pop(0)

        # Read-only Stage 2 projection: catalog, SOP detail, task SOP (Q9),
        # task evidence bundles (Q10). GET only, OIDC user routes, safe IDs.
        allowed = (
            "/api/v1/sops",
            "/api/v1/sops/timeline-change/versions/1",
            "/api/v1/sops/timeline-change/versions/1.0.0",
            "/api/v1/tasks/T1/sop",
            "/api/v1/tasks/T1/evidence-bundles",
            "/api/v1/tasks/task-1/sop",
            "/api/v1/tasks/task-1/evidence-bundles",
        )
        for path in allowed:
            with self.subTest(path=path):
                self.assertTrue(web._api_path_allowed(path, "GET"), path)
                self.assertTrue(self._caddy_matches("GET", path), path)
                self.assertIsNotNone(self.read_api.match(path), path)
                self.assertIsNone(self.write_api.match(path), path)
        self.assertIn("sops", self.read_api.pattern)
        self.assertIn("evidence-bundles", self.read_api.pattern)
        self.assertNotIn("sops", self.write_api.pattern)
        self.assertNotIn("evidence-bundles", self.write_api.pattern)

        # Query strings are forwarded untouched by the web proxy and do not
        # affect Caddy's path matcher (coordinator validates runId/limit).
        for path in (
            "/api/v1/tasks/T1/sop?runId=run-1",
            "/api/v1/tasks/T1/evidence-bundles?runId=run-1&limit=10",
            "/api/v1/tasks/T1/evidence-bundles?limit=20",
        ):
            with self.subTest(query_path=path):
                self.assertTrue(web._api_path_allowed(path, "GET"), path)
                base_path = path.split("?", 1)[0]
                self.assertTrue(self._caddy_matches("GET", base_path), base_path)

        # No write methods on any new route; writes never reach the coordinator.
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            for path in (
                "/api/v1/sops",
                "/api/v1/sops/timeline-change/versions/1",
                "/api/v1/tasks/T1/sop",
                "/api/v1/tasks/T1/evidence-bundles",
            ):
                with self.subTest(method=method, path=path):
                    self.assertFalse(web._api_path_allowed(path, method), f"{method} {path}")
                    self.assertFalse(self._caddy_matches(method, path), f"{method} {path}")
                    self.assertIsNone(self.write_api.match(path), f"{method} {path}")

        # Unsafe IDs, traversal, extra segments, trailing slashes and run/node
        # routes are blocked by the new matcher and the web allowlist.
        for path in (
            "/api/v1/sops/",
            "/api/v1/sops/timeline-change",
            "/api/v1/sops/timeline-change/versions",
            "/api/v1/sops/timeline-change/versions/1/extra",
            "/api/v1/sops/timeline-change/versions/1/",
            "/api/v1/sops/timeline-change/versions/",
            "/api/v1/sops/Timeline-Change/versions/1",
            "/api/v1/sops/timeline_change/versions/1",
            "/api/v1/sops/-timeline/versions/1",
            "/api/v1/sops/timeline-/versions/1",
            "/api/v1/sops/timeline-change/versions/1%2F2",
            "/api/v1/sops/timeline-change/versions/1.0.0/",
            "/api/v1/sops/../versions/1",
            "/api/v1/sops/%2e%2e/versions/1",
            "/api/v1/sops//versions/1",
            "/api/v1/tasks/T1/sop/extra",
            "/api/v1/tasks/T1/evidence-bundles/extra",
            "/api/v1/tasks/T1/evidence-bundles%2Fextra",
            "/api/v1/tasks/T1/sop/",
            "/api/v1/tasks/T1/evidence-bundles/",
            "/api/v1/tasks//sop",
            "/api/v1/tasks//evidence-bundles",
            "/api/v1/tasks/T1%2Fevidence-bundles/extra",
            "/api/v1/runs/R1/sops",
            "/api/v1/runs/R1/evidence-bundles",
            "/api/v1/runs/R1/evidence-bundles/",
        ):
            with self.subTest(blocked=path):
                self.assertFalse(web._api_path_allowed(path, "GET"), path)
                self.assertIsNone(self.read_api.match(path), path)

        # Percent-encoded / traversal task ids may still match the legacy
        # generic task-read route at Caddy, but the web proxy rejects them
        # (unquote + safe-part checks) and the edge tests assert 403.
        for path in (
            "/api/v1/tasks/T1%2Fsop",
            "/api/v1/tasks/T1%2Fevidence-bundles",
            "/api/v1/tasks/..%2Fsop",
            "/api/v1/tasks/%2e%2e/evidence-bundles",
            "/api/v1/tasks/T1%2Fsop/extra",
        ):
            with self.subTest(encoded=path):
                self.assertFalse(web._api_path_allowed(path, "GET"), path)

        # Boundary lengths mirror the coordinator shape: sopId 1..64 lowercase
        # slug, version 1..32, taskId 1..128.
        sop64 = "a" * 64
        version32 = "v" * 32
        task128 = "T" * 128
        for path in (
            "/api/v1/sops/a/versions/1",
            f"/api/v1/sops/{sop64}/versions/{version32}",
            f"/api/v1/tasks/{task128}/sop",
            f"/api/v1/tasks/{task128}/evidence-bundles",
        ):
            with self.subTest(boundary_ok=path):
                self.assertTrue(web._api_path_allowed(path, "GET"), path)
                self.assertIsNotNone(self.read_api.match(path), path)
        for path in (
            f"/api/v1/sops/{'a' * 65}/versions/1",
            f"/api/v1/sops/timeline-change/versions/{'v' * 33}",
            f"/api/v1/tasks/{'T' * 129}/sop",
            f"/api/v1/tasks/{'T' * 129}/evidence-bundles",
        ):
            with self.subTest(boundary_bad=path):
                self.assertFalse(web._api_path_allowed(path, "GET"), path)
                self.assertIsNone(self.read_api.match(path), path)

    def test_spoofable_identity_headers_are_stripped(self) -> None:
        for header in (
            "X-Authenticated-Subject",
            "X-Authenticated-Projects",
            "X-Authenticated-Roles",
            "X-Auth-Request-User",
            "X-Auth-Request-Email",
            "X-Auth-Request-Groups",
            "X-Auth-Request-Roles",
            "X-Forwarded-User",
            "X-Forwarded-Email",
            "X-Actor",
            "X-Node-Id",
            "X-Node-Token",
        ):
            self.assertIn(
                f"request_header -{header}",
                self.text,
                f"Caddyfile must strip {header} before auth/upstream",
            )

    def test_identity_header_is_injected_only_from_auth_response(self) -> None:
        self.assertIn(
            "copy_headers X-Auth-Request-User X-Auth-Request-Email X-Auth-Request-Groups",
            self.text,
        )
        self.assertIn(
            "header_up X-Authenticated-Subject {http.request.header.X-Auth-Request-User}",
            self.text,
        )
        self.assertIn(
            "header_up X-Authenticated-Projects {http.request.header.X-Auth-Request-Groups}",
            self.text,
        )
        self.assertIn("header_up -X-Auth-Request-User", self.text)
        self.assertIn("header_up -X-Auth-Request-Groups", self.text)
        self.assertIn("header_up -X-Actor", self.text)
        self.assertIn("header_up -X-Node-Id", self.text)
        self.assertIn("header_up -X-Node-Token", self.text)
        # The injected header must never be set from an unauthenticated route.
        injections = [
            line for line in self.text.splitlines() if "header_up X-Authenticated-Subject" in line
        ]
        self.assertEqual(len(injections), 2)
        for line in injections:
            self.assertIn("X-Auth-Request-User", line)
        # Project claims are injected only when the verified groups claim is
        # non-empty and are omitted otherwise (device-binding fallback).
        self.assertIn(
            '@has_projects expression {http.request.header.X-Auth-Request-Groups} != ""',
            self.text,
        )
        project_injections = [
            line
            for line in self.text.splitlines()
            if "header_up X-Authenticated-Projects" in line
        ]
        # Only the @has_projects branch injects the project header; the
        # fallback branch omits it so the coordinator uses device binding.
        self.assertEqual(len(project_injections), 1)
        for line in project_injections:
            self.assertIn("X-Auth-Request-Groups", line)
        self.assertEqual(self.text.count("handle @has_projects {"), 1)
        # Caddy applies header_up deletes after sets for the same field, so a
        # `header_up -X-Authenticated-Projects` directive would erase the
        # injection. Comments may mention it; only non-comment lines count.
        code = "\n".join(
            line for line in self.text.splitlines() if not line.lstrip().startswith("#")
        )
        self.assertNotIn("header_up -X-Authenticated-Projects", code)
        self.assertIn("request_header -X-Authenticated-Projects", self.text)

    def test_roles_header_boundary_is_trusted_upstream_only(self) -> None:
        # Client-supplied roles headers (default and configured) are stripped
        # before forward_auth; intermediate X-Auth-Request-* copies never reach
        # web. Only a custom trusted auth proxy may return the configured roles
        # header from /oauth2/auth, and Caddy forwards that value unchanged.
        self.assertIn(
            "request_header -{$AC_CADDY_ROLES_HEADER:X-Authenticated-Roles}",
            self.text,
        )
        self.assertIn(
            "copy_headers X-Auth-Request-User X-Auth-Request-Email X-Auth-Request-Groups "
            "{$AC_CADDY_ROLES_HEADER:X-Authenticated-Roles}",
            self.text,
        )
        code = "\n".join(
            line for line in self.text.splitlines() if not line.lstrip().startswith("#")
        )
        # Never synthesize roles from OIDC groups / project claims or from any
        # other request header.
        self.assertNotIn("header_up X-Authenticated-Roles", code)
        self.assertNotIn("X-Authenticated-Roles {http.request.header.", code)
        self.assertNotIn("X-Authenticated-Roles {http.request.header.X-Auth-Request-Groups}", code)
        # Do NOT delete the trusted roles header in reverse_proxy (that would
        # erase the copy_headers value, same pitfall as project claims).
        self.assertNotIn("header_up -X-Authenticated-Roles", code)
        # The intermediate auth-response role header is stripped on both proxy
        # branches (with/without projects).
        self.assertGreaterEqual(self.text.count("header_up -X-Auth-Request-Roles"), 2)
        # Stripping happens at the top of the public route, before auth/proxy.
        route_start = self.text.index("\troute {")
        route_text = self.text[route_start:]
        self.assertLess(
            route_text.index("request_header -X-Authenticated-Roles"),
            route_text.index("import auth_and_proxy"),
        )
        self.assertLess(
            route_text.index("request_header -{$AC_CADDY_ROLES_HEADER:X-Authenticated-Roles}"),
            route_text.index("import auth_and_proxy"),
        )
        self.assertIn("request_header -X-Auth-Request-Roles", route_text)

    def test_auth_gate_and_reject_fallback(self) -> None:
        self.assertIn("forward_auth {$AC_OAUTH2_UPSTREAM}", self.text)
        self.assertIn("uri /oauth2/auth", self.text)
        self.assertIn("handle /oauth2/*", self.text)
        self.assertIn("respond `{\"code\":\"FORBIDDEN\"", self.text)
        self.assertIn("status 401", self.text)
        self.assertIn("redir * /oauth2/sign_in?rd=", self.text)

    def test_logging_redacts_sensitive_headers(self) -> None:
        self.assertIn("request>headers>Cookie delete", self.text)
        self.assertIn("request>headers>Authorization delete", self.text)
        self.assertIn("request>headers>X-Authenticated-Subject delete", self.text)
        self.assertIn("request>headers>X-Authenticated-Projects delete", self.text)
        self.assertGreaterEqual(
            self.text.count("request>headers>X-Authenticated-Roles delete"), 2
        )
        self.assertIn("request>headers>X-Auth-Request-Groups delete", self.text)
        self.assertGreaterEqual(
            self.text.count("request>headers>X-Auth-Request-Roles delete"), 2
        )
        self.assertIn("request>headers>X-Node-Token delete", self.text)
        # Round 6: GitHub HMAC signature headers are redacted from both the
        # default (error) logger and the site access log; no request body is
        # logged by Caddy.
        self.assertGreaterEqual(
            self.text.count("request>headers>X-Hub-Signature-256 delete"), 2
        )
        self.assertGreaterEqual(
            self.text.count("request>headers>X-Hub-Signature delete"), 2
        )
        self.assertNotIn("request>body", self.text)
        self.assertIn("request>uri query {", self.text)
        self.assertIn("delete code", self.text)
        self.assertIn("delete state", self.text)
        self.assertIn("delete session_state", self.text)
        self.assertIn("delete iss", self.text)
        self.assertIn("resp_headers>Set-Cookie delete", self.text)

    def test_node_token_is_never_injected_by_caddy(self) -> None:
        # The edge only strips X-Node-Token; it never sets it toward web.
        self.assertNotIn("header_up X-Node-Token", self.text)
        self.assertNotIn("copy_headers X-Node-Token", self.text)
        self.assertNotIn("X-Auth-Request-Token", self.text)
        self.assertGreaterEqual(self.text.count("header_up -X-Node-Token"), 2)

    def test_tls_configuration(self) -> None:
        self.assertIn("tls {$AC_TLS_CERT_FILE} {$AC_TLS_KEY_FILE}", self.text)
        self.assertIn("protocols tls1.2 tls1.3", self.text)
        self.assertIn("X-Content-Type-Options nosniff", self.text)


class DockerfileAndScriptTests(unittest.TestCase):
    def test_dockerfiles_are_non_root_and_secret_free(self) -> None:
        for name in ("coordinator", "web", "node"):
            text = _read(DEPLOY / name / "Dockerfile")
            self.assertIn("FROM ${", text, name)
            self.assertIn("USER ac", text, name)
            self.assertIn("HEALTHCHECK", text, name)
            self.assertNotIn(":latest", text, name)
            self.assertNotIn("BEGIN PRIVATE KEY", text, name)
            self.assertNotRegex(text, r"(?i)(password|api[_-]?key|secret)\s*=\s*['\"][^'\"$]+")
            self.assertNotRegex(text, r"COPY[^\n]*(\.env|secrets/|certs/)", name)

    def test_node_image_pins_harness_cli_versions(self) -> None:
        text = _read(DEPLOY / "node" / "Dockerfile")
        self.assertIn("CODEX_CLI_VERSION=0.179.0", text)
        self.assertIn("CLAUDE_CODE_VERSION=2.1.355", text)
        self.assertIn("@openai/codex@", text)
        self.assertIn("@anthropic-ai/claude-code@", text)
        self.assertIn("ENTRYPOINT [\"/usr/local/bin/entrypoint.sh\"]", text)
        self.assertIn("python3", text)

    def test_node_image_includes_adapter_manifest_schema(self) -> None:
        schema = "contracts/harness/v1/capability-manifest.schema.json"
        self.assertTrue((ROOT / schema).is_file())
        self.assertIn("!" + schema, _read(ROOT / ".dockerignore").splitlines())
        self.assertIn(
            f"COPY --chown=ac:ac {schema} /app/contracts/harness/v1/",
            _read(DEPLOY / "node" / "Dockerfile"),
        )

    def test_web_and_node_images_include_delivery_profiles(self) -> None:
        self.assertTrue((ROOT / "contracts/delivery_profiles/v1.json").is_file())
        self.assertIn(
            "!contracts/delivery_profiles/**",
            _read(ROOT / ".dockerignore").splitlines(),
        )
        for name in ("coordinator", "web", "node"):
            with self.subTest(image=name):
                self.assertIn(
                    "COPY --chown=ac:ac contracts/delivery_profiles "
                    "/app/contracts/delivery_profiles",
                    _read(DEPLOY / name / "Dockerfile"),
                )

    def test_web_image_includes_portable_requirement_planner(self) -> None:
        text = _read(DEPLOY / "web" / "Dockerfile")
        self.assertIn("COPY --chown=ac:ac node/core/domain /app/node/core/domain", text)
        self.assertTrue((ROOT / "node/core/domain/requirement_plan.py").is_file())

    def test_web_image_includes_optional_material_store(self) -> None:
        text = _read(DEPLOY / "web" / "Dockerfile")
        self.assertIn("COPY --chown=ac:ac node/materials.py /app/node/materials.py", text)
        self.assertIn("COPY --chown=ac:ac node/__init__.py /app/node/__init__.py", text)

    def test_coordinator_image_includes_acceptance_schemas(self) -> None:
        dockerfile = _read(DEPLOY / "coordinator" / "Dockerfile")
        context = _read(ROOT / ".dockerignore").splitlines()
        for schema in (
            "contracts/acceptance/v1/boundary.schema.json",
            "contracts/policy/v1/goal.schema.json",
        ):
            with self.subTest(schema=schema):
                self.assertTrue((ROOT / schema).is_file())
                self.assertIn("!" + schema, context)
                self.assertIn(
                    f"COPY --chown=ac:ac {schema} /app/{Path(schema).parent}/",
                    dockerfile,
                )

    def test_coordinator_entrypoint_binds_container_network_only(self) -> None:
        entrypoint = _read(DEPLOY / "coordinator" / "entrypoint.py")
        self.assertIn('os.environ.get("AC_COORDINATOR_HOST") or "0.0.0.0"', entrypoint)
        self.assertIn("api.create_server", entrypoint)
        self.assertIn("/run/secrets/node_token", entrypoint)
        self.assertIn("/run/secrets/node_tokens", entrypoint)
        self.assertIn("AC_NODE_AUTH_MODE", entrypoint)
        self.assertIn("resolve_node_auth_mode", entrypoint)
        self.assertIn("load_node_tokens_config", entrypoint)
        self.assertIn("load_node_token", entrypoint)
        self.assertIn("per-node node protocol authentication enabled", entrypoint)
        dockerfile = _read(DEPLOY / "coordinator" / "Dockerfile")
        self.assertIn("coordinator-entrypoint.py", dockerfile)
        self.assertIn('CMD ["python", "/usr/local/bin/coordinator-entrypoint.py"]', dockerfile)

    def test_coordinator_image_includes_builtin_sop_contracts(self) -> None:
        # Stage 2 loads the built-in SOP from contracts/sop/v1 at startup
        # (sops.py resolves /app/contracts/sop/v1 from parents[2]); the image
        # fails closed if the directory is absent, so the Dockerfile must copy
        # the immutable SOP contracts into the image.
        dockerfile = _read(DEPLOY / "coordinator" / "Dockerfile")
        self.assertIn(
            "COPY --chown=ac:ac contracts/sop /app/contracts/sop",
            dockerfile,
        )
        # Stage 2 contract artifacts exist in the build context.
        self.assertTrue((ROOT / "contracts" / "sop" / "v1" / "timeline-change@1.json").is_file())
        self.assertTrue((ROOT / "contracts" / "sop" / "v1" / "sop.schema.json").is_file())
        self.assertIn("contracts/sop", _read(DEPLOY / "README.md"))

    def test_node_entrypoint_loads_token_without_printing_or_argv(self) -> None:
        text = _read(DEPLOY / "node" / "entrypoint.sh")
        self.assertIn("AC_NODE_TOKEN_FILE", text)
        self.assertIn("/run/secrets/node_token", text)
        self.assertIn("export AC_NODE_TOKEN", text)
        self.assertIn("value not printed", text)
        self.assertNotIn("--node-token", text)
        # Never echo the token value itself.
        self.assertNotRegex(text, r"log [^\n]*\$AC_NODE_TOKEN")

    def test_per_node_token_smoke_coverage(self) -> None:
        smoke = _read(DEPLOY / "tests" / "smoke" / "run_smoke.sh")
        for needle in (
            'json.dump({"N3": n3_token, "N10": [n10_old, n10_token]}, handle)',
            "LEGACY_SHARED_TOKEN",
            "N10_OLD_TOKEN",
            "AC_SMOKE_LEGACY_SHARED_NODE_TOKEN",
            "per-node node protocol authentication enabled",
            "legacy shared-only tokens are rejected",
            "cross-node tokens are rejected for heartbeats",
            "cross-node task access",
            "no per-node or legacy-shared token values appear",
        ):
            self.assertIn(needle, smoke, needle)
        smoke_override = _read(DEPLOY / "tests" / "smoke" / "compose.smoke.yaml")
        self.assertIn("AC_SMOKE_LEGACY_SHARED_NODE_TOKEN", smoke_override)
        self.assertIn("403 NODE_FORBIDDEN", smoke_override)
        oidc = _read(DEPLOY / "tests" / "smoke" / "run_oidc_smoke.sh")
        for needle in (
            'json.dump({"N3": n3_token, "N10": [n10_old, n10_token]}, handle)',
            "N10_TOKEN",
            "per-node node protocol authentication enabled",
            "per-node aliases: N10 heartbeat missing 401",
            "per-node token values never appear",
        ):
            self.assertIn(needle, oidc, needle)
        # node-runner remains the only service receiving the node's own token.
        host_node = _read(DEPLOY / "tests" / "smoke" / "run_host_node_codex_smoke.sh")
        self.assertIn('json.dump({"N3": n3_token, "N10": n10_token}, handle)', host_node)
        real_model = _read(DEPLOY / "tests" / "smoke" / "run_real_model_smoke.sh")
        self.assertIn('json.dump({"N3": n3_token}, handle)', real_model)

    def test_oidc_live_smoke_is_test_only(self) -> None:
        production = _read(DEPLOY / "compose.yaml")
        self.assertNotIn("oidc-idp", production)
        self.assertNotIn("oidc_stub", production)
        override = _read(DEPLOY / "tests" / "smoke" / "compose.oidc-smoke.yaml")
        self.assertIn("oidc-idp:", override)
        self.assertIn("oidc_stub.py", override)
        self.assertIn("OAUTH2_PROXY_OIDC_ISSUER_URL", override)
        self.assertIn("TEST-ONLY", override)
        stub = _read(DEPLOY / "tests" / "smoke" / "oidc_stub.py")
        self.assertIn("jwks_uri", stub)
        self.assertIn("test-only", stub.lower())
        self.assertIn("RS256", stub)
        # Round 7 OIDC stub role-group users (same identities as the Keycloak
        # realm): project-role carol, global-role grace, role-only frank and
        # malformed-role badrole.
        for needle in (
            "carol@smoke.test",
            "grace@smoke.test",
            "frank@smoke.test",
            "badrole@smoke.test",
            "role:P9:approver",
            "role:approver",
            "role:bad role",
        ):
            self.assertIn(needle, stub, needle)

    def test_real_keycloak_oidc_smoke_is_opt_in_and_test_only(self) -> None:
        production = _read(DEPLOY / "compose.yaml")
        for token in (
            "keycloak",
            "compose.keycloak-smoke",
            "keycloak-realm.template",
            "AC_KEYCLOAK",
        ):
            self.assertNotIn(token, production, token)
        override = _read(
            DEPLOY / "tests" / "smoke" / "compose.keycloak-smoke.yaml"
        )
        for needle in (
            "TEST-ONLY",
            "quay.io/keycloak/keycloak:26.0",
            "KC_HEALTH_ENABLED",
            "start-dev",
            "--import-realm",
            "/opt/keycloak/data/import:ro",
            "exec 3<>/dev/tcp/127.0.0.1/9000",
            "OAUTH2_PROXY_OIDC_ISSUER_URL: http://keycloak:8080/realms/sinan",
            "OAUTH2_PROXY_SCOPE: openid email profile groups",
            "OAUTH2_PROXY_OIDC_GROUPS_CLAIM: groups",
            "OAUTH2_PROXY_OIDC_EMAIL_CLAIM: email",
            "condition: service_healthy",
            "JAVA_OPTS_APPEND",
            "-Xmx384m",
        ):
            self.assertIn(needle, override, needle)
        self.assertNotIn("ports:", override)
        self.assertNotIn("secrets:", override)

        template = _read(
            DEPLOY / "tests" / "smoke" / "keycloak-realm.template.json"
        )
        realm = json.loads(template)
        self.assertEqual(realm["realm"], "sinan")
        self.assertEqual(realm["sslRequired"], "none")
        self.assertEqual(
            sorted(group["name"] for group in realm["groups"]),
            ["P10", "P9", "role:P9:approver", "role:approver", "role:bad role"],
        )
        client = realm["clients"][0]
        self.assertEqual(client["clientId"], "sinan-smoke")
        self.assertEqual(client["secret"], "__CLIENT_SECRET__")
        self.assertEqual(
            client["redirectUris"], ["__PUBLIC_URL__/oauth2/callback"]
        )
        self.assertIn("groups", client["defaultClientScopes"])
        self.assertIn("email", client["defaultClientScopes"])
        groups_scope = next(
            scope for scope in realm["clientScopes"] if scope["name"] == "groups"
        )
        groups_mapper = groups_scope["protocolMappers"][0]
        self.assertEqual(
            groups_mapper["protocolMapper"], "oidc-group-membership-mapper"
        )
        self.assertEqual(groups_mapper["config"]["claim.name"], "groups")
        self.assertEqual(groups_mapper["config"]["full.path"], "false")
        self.assertEqual(groups_mapper["config"]["multivalued"], "true")
        users = {user["username"]: user for user in realm["users"]}
        self.assertEqual(
            sorted(users),
            ["alice", "badrole", "bob", "carol", "dave", "frank", "grace"],
        )
        self.assertEqual(users["alice"]["id"], "alice@smoke.test")
        self.assertEqual(users["alice"]["email"], "alice@smoke.test")
        self.assertEqual(users["alice"]["groups"], ["/P9"])
        self.assertEqual(users["bob"]["groups"], [])
        self.assertEqual(users["dave"]["groups"], ["/P10"])
        self.assertEqual(users["alice"]["credentials"][0]["value"], "__ALICE_PASSWORD__")
        # Round 7 OIDC group-to-roles users: carol (P9 + project role group),
        # grace (P9 + global role group), frank (role-only -> fail-closed
        # projects), badrole (malformed role group -> 400 INVALID_ROLES).
        self.assertEqual(
            users["carol"]["groups"], ["/P9", "/role:P9:approver"]
        )
        self.assertEqual(
            users["grace"]["groups"], ["/P9", "/role:approver"]
        )
        self.assertEqual(users["frank"]["groups"], ["/role:P9:approver"])
        self.assertEqual(
            users["badrole"]["groups"], ["/P9", "/role:bad role"]
        )
        for username, placeholder in (
            ("carol", "__CAROL_PASSWORD__"),
            ("grace", "__GRACE_PASSWORD__"),
            ("frank", "__FRANK_PASSWORD__"),
            ("badrole", "__BADROLE_PASSWORD__"),
        ):
            self.assertEqual(
                users[username]["credentials"][0]["value"], placeholder
            )
        # No real credentials/private material committed in the template.
        self.assertNotIn("eyJ", template)
        self.assertNotRegex(template, r"sk-[A-Za-z0-9_-]{20,}")
        self.assertNotIn("BEGIN PRIVATE KEY", template)

        script = _read(DEPLOY / "tests" / "smoke" / "run_oidc_smoke.sh")
        for needle in (
            "--idp",
            "compose.keycloak-smoke.yaml",
            "keycloak-realm.template.json",
            "keycloak_login",
            "kc-form-login",
            "login-actions/authenticate",
            "Realm 'sinan' imported",
            "keycloak-discovery.json",
            "Keycloak served a real sign-in form",
            "Keycloak test passwords/client secret",
            "real external IdP: Keycloak",
            "ALICE_PASSWORD=\"$(openssl rand -hex 12)\"",
            "CLIENT_SECRET=\"$(openssl rand -hex 16)\"",
            "CAROL_PASSWORD=\"$(openssl rand -hex 12)\"",
            "GRACE_PASSWORD=\"$(openssl rand -hex 12)\"",
            "FRANK_PASSWORD=\"$(openssl rand -hex 12)\"",
            "BADROLE_PASSWORD=\"$(openssl rand -hex 12)\"",
            "OIDC group-to-roles mapping and role-group maker-checker/quorum",
            "rolesSource",
            "groupRolePrefix",
            "INVALID_ROLES",
            "SELF_APPROVAL_FORBIDDEN",
            "APPROVER_NOT_AUTHORIZED",
            "scenarioPackId\"] = \"dual-approval\"",
            "acceptanceEligible",
        ):
            self.assertIn(needle, script, needle)
        self.assertNotIn("AC_APPROVER_SUBJECTS=", script)
        self.assertNotRegex(script, r"CAROL_PASSWORD='?[0-9a-f]{16,}")
        # No hardcoded real IdP passwords; only template placeholders.
        self.assertNotRegex(script, r"ALICE_PASSWORD='?[0-9a-f]{16,}")
        validate = _read(SCRIPTS / "validate.sh")
        self.assertIn("compose.keycloak-smoke.yaml", validate)
        self.assertIn("Keycloak external-IdP smoke override", validate)
        readme = _read(DEPLOY / "README.md")
        for needle in (
            "--idp keycloak",
            "Keycloak",
            "keycloak-realm.template.json",
            "compose.keycloak-smoke.yaml",
            "corporate IdP",
            "MFA",
            "subject mapping",
        ):
            self.assertIn(needle, readme, needle)

    def test_real_model_smoke_is_opt_in_and_test_only(self) -> None:
        production = _read(DEPLOY / "compose.yaml")
        self.assertNotIn("codex_auth", production)
        self.assertNotIn("real-model-entrypoint", production)
        self.assertNotIn("cap_add", production)
        self.assertNotIn("seccomp=unconfined", production)
        self.assertNotIn("run_real_model_smoke", production)
        node_dockerfile = _read(DEPLOY / "node" / "Dockerfile")
        self.assertIn("USER ac", node_dockerfile)

        override = _read(DEPLOY / "tests" / "smoke" / "compose.real-model.yaml")
        self.assertIn("TEST-ONLY", override)
        self.assertIn("codex_auth:", override)
        self.assertIn("real-model-entrypoint.sh", override)
        self.assertIn('user: "0:0"', override)
        self.assertIn("SYS_ADMIN", override)
        self.assertIn("seccomp=unconfined", override)
        self.assertIn("apparmor=unconfined", override)
        self.assertIn("no-new-privileges:true", override)
        self.assertIn("production compose.yaml is unchanged", override.lower())
        self.assertIn("NOT disabled", override)

        script = _read(DEPLOY / "tests" / "smoke" / "run_real_model_smoke.sh")
        self.assertIn("AC_RUN_REAL_MODEL", script)
        self.assertIn('"${AC_RUN_REAL_MODEL:-}" != "1"', script)
        self.assertIn("refusing to run without explicit opt-in", script)
        self.assertIn('mktemp -d "$DEPLOY_DIR/.smoke/real-auth.XXXXXX"', script)
        self.assertIn('rm -rf "$AUTH_TMP"', script)
        self.assertIn("down --volumes --remove-orphans", script)
        self.assertIn("credential_strings_checked=", script)
        self.assertIn('text.count("eyJ")', script)
        self.assertIn("tests/smoke/compose.real-model.yaml", script)
        self.assertNotIn('cat "$AUTH_FILE"', script)
        self.assertNotIn('cat "$AUTH_TMP/auth.json"', script)
        self.assertIn("contents not printed", script)
        self.assertIn("workspace-write", script)
        self.assertIn("allPass=True eligible=True", script)
        self.assertIn("ContextManifest", script)
        # The wrapper copies the secret with mode 600 and never echoes it.
        wrapper = _read(DEPLOY / "tests" / "smoke" / "real_model_entrypoint.sh")
        self.assertIn("install -m 600", wrapper)
        self.assertIn("contents not printed", wrapper)
        self.assertIn("exec /usr/local/bin/entrypoint.sh", wrapper)
        self.assertNotIn("cat ", wrapper)
        self.assertNotIn("set -x", wrapper)
        # validate.sh syntax-checks and config-renders the opt-in smoke assets.
        validate = _read(SCRIPTS / "validate.sh")
        self.assertIn("run_real_model_smoke.sh", validate)
        self.assertIn("real_model_entrypoint.sh", validate)
        self.assertIn("compose.real-model.yaml", validate)
        self.assertIn("codex-auth.json", validate)

    def test_real_model_override_is_not_used_by_other_smokes(self) -> None:
        for name in (
            "run_smoke.sh",
            "run_oidc_smoke.sh",
            "compose.smoke.yaml",
            "compose.oidc-smoke.yaml",
        ):
            text = _read(DEPLOY / "tests" / "smoke" / name)
            self.assertNotIn("compose.real-model.yaml", text, name)
            self.assertNotIn("codex_auth", text, name)

    def test_claude_real_model_smoke_uses_production_posture(self) -> None:
        production = _read(DEPLOY / "compose.yaml")
        for token in (
            "claude_auth",
            "compose.real-model-claude",
            "cap_add",
            "seccomp=unconfined",
            "apparmor=unconfined",
            "SYS_ADMIN",
        ):
            self.assertNotIn(token, production, token)

        override = _read(DEPLOY / "tests" / "smoke" / "compose.real-model-claude.yaml")
        self.assertIn("TEST-ONLY", override)
        self.assertIn("claude_auth:", override)
        self.assertIn("real-model-entrypoint.sh", override)
        self.assertIn("does NOT change the", override)
        self.assertIn("production node-runner posture", override)
        # The Claude override must not relax container isolation.
        code = "\n".join(
            line for line in override.splitlines() if not line.lstrip().startswith("#")
        )
        for forbidden in (
            "user:",
            "cap_add:",
            "seccomp=unconfined",
            "apparmor=unconfined",
            "SYS_ADMIN",
            "privileged",
        ):
            self.assertNotIn(forbidden, code, forbidden)

        script = _read(DEPLOY / "tests" / "smoke" / "run_real_model_smoke.sh")
        self.assertIn("--harness", script)
        self.assertIn("--claude-auth-file", script)
        self.assertIn("compose.real-model-claude.yaml", script)
        # No implicit codex default in the opt-in real-model smoke either:
        # --harness must be explicit.
        self.assertIn('HARNESS=""', script)
        self.assertIn("--harness is required (explicit choice, no default)", script)
        self.assertIn("--harness claude", script)
        self.assertIn("Claude ran in the unmodified production posture", script)
        self.assertIn("uid=10001", script)
        self.assertIn("no_new_privs=1", script)
        self.assertIn("seccomp=2", script)
        self.assertIn("apparmor=docker-default", script)
        self.assertIn("cap_eff=0", script)
        self.assertIn("claude_permission=acceptEdits", script)
        self.assertIn("ANTHROPIC_AUTH_TOKEN", script)
        self.assertIn("CLAUDE_CODE_OAUTH_TOKEN", script)
        self.assertNotIn("cat \"$AUTH_TMP/claude-auth.env\"", script)
        self.assertIn("mktemp -d \"$DEPLOY_DIR/.smoke/real-auth.XXXXXX\"", script)

        wrapper = _read(DEPLOY / "tests" / "smoke" / "real_model_entrypoint.sh")
        self.assertIn("/run/secrets/claude_auth", wrapper)
        self.assertIn('export "$key=$value"', wrapper)
        self.assertIn("ANTHROPIC_AUTH_TOKEN", wrapper)
        self.assertIn("CLAUDE_CODE_OAUTH_TOKEN", wrapper)
        self.assertIn("values not printed", wrapper)
        self.assertNotIn("echo \"$value\"", wrapper)
        # Node entrypoint recognizes ANTHROPIC_AUTH_TOKEN (Claude gateway auth).
        entrypoint = _read(DEPLOY / "node" / "entrypoint.sh")
        self.assertIn("ANTHROPIC_AUTH_TOKEN", entrypoint)

    def test_host_node_gateway_profile_is_supported_and_isolated(self) -> None:
        production = _read(DEPLOY / "compose.yaml")
        for token in (
            "compose.host-node",
            "host-node-gateway",
            "AC_HOST_NODE_GATEWAY_PORT",
            "AC_HOST_NODE_COORDINATOR_PORT",
        ):
            self.assertNotIn(token, production, token)
        production_caddy = _read(DEPLOY / "caddy" / "Caddyfile")
        self.assertNotIn("host-node gateway", production_caddy.lower())
        self.assertNotIn("18087", production_caddy)

        override = _read(DEPLOY / "compose.host-node.yaml")
        self.assertIn("SUPPORTED OPTIONAL PROFILE", override)
        self.assertIn("127.0.0.1:${AC_HOST_NODE_GATEWAY_PORT:-18087}:8080", override)
        self.assertIn("host-node-gateway:", override)
        self.assertIn("host-node-gateway.Caddyfile", override)
        self.assertIn("read_only: true", override)
        self.assertIn("cap_drop:", override)
        self.assertIn("no-new-privileges:true", override)
        self.assertIn('user: "65534:65534"', override)
        self.assertIn("entrypoint: [\"caddy\"]", override)
        self.assertIn("condition: service_healthy", override)
        self.assertIn(
            "AC_CADDY_ROLES_HEADER: ${AC_IDENTITY_ROLES_HEADER:-X-Authenticated-Roles}",
            override,
        )
        code = "\n".join(
            line for line in override.splitlines() if not line.lstrip().startswith("#")
        )
        self.assertNotRegex(code, r"(?m)^  coordinator:")
        self.assertNotIn("0.0.0.0", code)
        self.assertNotRegex(code, r"(?m)^\s+secrets:\s*$")
        # Only the loopback gateway is published by this override; no
        # coordinator port and no edge network for the coordinator.
        self.assertEqual(code.count("ports:"), 1)
        self.assertIn("services:", code)
        self.assertEqual(code.count("\n  host-node-gateway:"), 1)

        gateway = _read(DEPLOY / "caddy" / "host-node-gateway.Caddyfile")
        self.assertIn("admin off", gateway)
        self.assertIn("auto_https off", gateway)
        self.assertIn("bind 127.0.0.1", gateway)
        self.assertIn("host-node gateway: path or method not allowed", gateway)
        self.assertIn("request_header -X-Node-Id", gateway)
        self.assertIn("request_header -X-Node-Token", gateway)
        self.assertIn("request_header -X-Authenticated-Subject", gateway)
        self.assertIn("request_header -X-Authenticated-Projects", gateway)
        self.assertIn("request_header -X-Authenticated-Roles", gateway)
        self.assertIn("request_header -X-Auth-Request-Roles", gateway)
        self.assertIn(
            "request_header -{$AC_CADDY_ROLES_HEADER:X-Authenticated-Roles}",
            gateway,
        )
        self.assertIn("request_header -X-Actor", gateway)
        self.assertIn("request_header -Cookie", gateway)
        self.assertIn("request_header -Authorization", gateway)
        self.assertIn("request>headers>X-Node-Token delete", gateway)
        self.assertIn("request>headers>X-Node-Id delete", gateway)
        self.assertIn("request>headers>X-Authenticated-Roles delete", gateway)
        self.assertIn("request>headers>X-Auth-Request-Roles delete", gateway)
        self.assertIn("request>headers>Cookie delete", gateway)
        # No OIDC/forward_auth, no trusted identity injection.
        self.assertNotIn("forward_auth", gateway)
        self.assertNotIn("oauth2-proxy", gateway)
        self.assertNotIn("header_up X-Authenticated", gateway)
        # Defense in depth: roles header is also deleted toward the coordinator
        # (never forwarded to node-only routes), including the configured name.
        self.assertIn("header_up -X-Authenticated-Roles", gateway)
        self.assertIn("header_up -X-Auth-Request-Roles", gateway)
        self.assertIn(
            "header_up -{$AC_CADDY_ROLES_HEADER:X-Authenticated-Roles}", gateway
        )
        self.assertNotIn("copy_headers", gateway)
        # Host-node gateway stays node-protocol-only: no GitHub webhook route.
        self.assertNotIn("integrations/github", gateway)
        self.assertNotIn("X-Hub-Signature", gateway)
        # Node protocol allowlist (exact method+path regexes).
        for needle in (
            "method PUT",
            "method GET",
            "method POST",
            "path_regexp heartbeat ^/v1/nodes/[^/]+/heartbeat$",
            "path_regexp command_pull ^/v1/nodes/[^/]+/commands$",
            "path_regexp command_actions ^/v1/commands/[^/]+/(claim|receipts|consume)$",
            "path_regexp command_read ^/v1/commands/[^/]+$",
            "path_regexp approval_read ^/v1/approvals/[^/]+$",
            "path_regexp run_actions ^/v1/runs/[^/]+/(approvals|events|bundles|context-manifests)$",
            "path_regexp verification_read ^/v1/acceptance/runs/",
            "path_regexp verification_write ^/v1/acceptance/runs/",
            "request>headers>X-Verifier-Token delete",
            "path_regexp task_read ^/v1/tasks/[^/]+$",
            "path_regexp task_events ^/v1/tasks/[^/]+/events$",
            "path_regexp task_hold ^/v1/tasks/[^/]+/hold$",
        ):
            self.assertIn(needle, gateway, needle)
        allowlist = gateway[
            gateway.index("# D1 heartbeat") : gateway.index("# Everything else")
        ]
        for blocked in (
            "v1/health",
            "projects",
            "/goals",
            "tasks/[^/]+/commands",
            "approvals/[^/]+/decisions",
            "pairings",
            "devices",
            "tasks/[^/]+/context-manifests",
            "context-manifests$",  # user Q6 GET; only POST run manifests are allowed
            "takeover",  # browser-only takeover POST must not be exposed on the node gateway
            "goals/compile",  # user-only GoalCompiler helper must not be exposed on the node gateway
            "scenario-packs",  # user-only Scenario Pack catalog must not be exposed on the node gateway
            "sops",  # user-only Stage 2 SOP catalog/detail must not be exposed on the node gateway
            "evidence-bundles",  # browser Q10 read route must not be exposed on the node gateway
            "tasks/[^/]+/sop",  # browser Q9 read route must not be exposed on the node gateway
        ):
            self.assertNotIn(blocked, allowlist, blocked)

        for name in (
            "run_smoke.sh",
            "run_oidc_smoke.sh",
            "run_real_model_smoke.sh",
            "compose.smoke.yaml",
            "compose.oidc-smoke.yaml",
            "compose.real-model.yaml",
            "compose.real-model-claude.yaml",
        ):
            text = _read(DEPLOY / "tests" / "smoke" / name)
            self.assertNotIn("compose.host-node.yaml", text, name)
        self.assertFalse((DEPLOY / "tests" / "smoke" / "compose.host-node.yaml").exists())

        script = _read(DEPLOY / "tests" / "smoke" / "run_host_node_codex_smoke.sh")
        for needle in (
            "AC_RUN_REAL_MODEL",
            'compose.host-node.yaml',
            "preflight.py --host-node",
            "host-node-gateway",
            "host_node_gateway_probe.py",
            "--gateway-url",
            "http://127.0.0.1:$GATEWAY_PORT",
            '--codex-sandbox",\n    "workspace-write"',
            '--codex-approval-policy",\n    "never"',
            "host Codex CLI auth used in place, no credential copy",
            "allPass=True eligible=True",
            "kill -TERM -\"$HOST_NODE_PID\"",
            "down --volumes --remove-orphans",
            "spoof_marker_leaks",
            "host Codex auth material",
        ):
            self.assertIn(needle, script, needle)
        self.assertNotIn("HOST_NODE_COORDINATOR_PORT", script)
        self.assertNotIn("18086", script)
        self.assertNotIn('cp "$AUTH_FILE"', script)
        probe = _read(DEPLOY / "tests" / "smoke" / "host_node_gateway_probe.py")
        for needle in (
            "/v1/health",
            "/v1/projects/P9/nodes",
            "/v1/tasks/T1/goals",
            "/v1/tasks/T1/commands",
            "/v1/approvals/A1/decisions",
            "/v1/pairings",
            "/v1/devices/D1/revoke",
            "context-manifests",
            "NODE_UNAUTHENTICATED",
            "NODE_FORBIDDEN",
            "X-Node-Id",
            "X-Authenticated-Subject",
        ):
            self.assertIn(needle, probe, needle)
        v = _read(DEPLOY / "scripts" / "validate.sh")
        for needle in (
            "compose.host-node.yaml",
            "host-node gateway invariants",
            "host-node-gateway.Caddyfile",
            "preflight.py --host-node",
        ):
            self.assertIn(needle, v, needle)
        readme = _read(DEPLOY / "README.md")
        for needle in (
            "Host-node Codex profile",
            "host-node-gateway",
            "compose.host-node.yaml",
            "run_host_node_codex_smoke.sh",
            "--host-node",
            "loopback",
            "user API",
            "firewall",
            "migration",
        ):
            self.assertIn(needle, readme, needle)

    def test_q6_manifest_fixture_matches_context_manifest_schema(self) -> None:
        fixture_text = _read(TESTS / "smoke" / "context-manifest-fixture.json")
        fixture = json.loads(fixture_text)
        schema = json.loads(
            _read(ROOT / "contracts" / "context" / "v1" / "manifest.schema.json")
        )
        for key in schema["required"]:
            self.assertIn(key, fixture, f"fixture missing {key}")
        self.assertEqual(set(fixture) - set(schema["properties"]), set())
        self.assertTrue(fixture["p0Digest"])
        self.assertGreaterEqual(len(fixture["includedEvidence"]), 1)
        self.assertEqual(fixture["goalVersion"], "1")
        # Test-only audit summary fixture: no credentials or raw evidence.
        self.assertNotIn("eyJ", fixture_text)
        self.assertNotRegex(fixture_text, r"sk-[A-Za-z0-9_-]{20,}")
        self.assertNotIn("BEGIN PRIVATE KEY", fixture_text)

    def test_shell_scripts_parse(self) -> None:
        for path in sorted(SCRIPTS.glob("*.sh")) + list(DEPLOY.glob("node/*.sh")):
            result = subprocess.run(
                ["bash", "-n", str(path)], capture_output=True, text=True, check=False
            )
            self.assertEqual(result.returncode, 0, f"{path}: {result.stderr}")

    def test_backup_and_restore_scope_constants(self) -> None:
        sys.path.insert(0, str(SCRIPTS))
        try:
            common = importlib.import_module("deploy_common")
        finally:
            sys.path.pop(0)
        self.assertEqual(
            [(spec.key, spec.service, spec.container_path, spec.filename) for spec in common.VOLUME_SPECS],
            [
                (
                    "coordinator_data",
                    "coordinator",
                    "/var/lib/agentconsistency/coordinator",
                    "coordinator-data.tar.gz",
                ),
                (
                    "node_data",
                    "node-runner",
                    "/var/lib/agentconsistency/node",
                    "node-data.tar.gz",
                ),
                (
                    "node_workspaces",
                    "node-runner",
                    "/var/lib/agentconsistency/workspaces",
                    "node-workspaces.tar.gz",
                ),
            ],
        )
        self.assertEqual(common.QUIESCE_SERVICES, ("coordinator", "node-runner"))
        self.assertEqual(common.RESTART_ORDER, ("coordinator", "node-runner"))
        restore_text = _read(SCRIPTS / "restore.py")
        self.assertIn("--yes", restore_text)
        self.assertIn("strict_links=True", restore_text)

    def test_entrypoint_requires_clean_config_and_never_echoes_secrets(self) -> None:
        text = _read(DEPLOY / "node" / "entrypoint.sh")
        self.assertIn("set -euo pipefail", text)
        self.assertIn("exec python3", text)
        self.assertIn("AC_NODE_ASSERTION_PACKS is required", text)
        self.assertIn("AC_NODE_HARNESS", text)
        self.assertNotIn("AC_NODE_HARNESS:=codex", text)
        self.assertIn("AC_NODE_HARNESS is required", text)
        self.assertNotRegex(text, r"echo[^\n]*(OPENAI_API_KEY|ANTHROPIC_API_KEY)[^\n]*\$")

    def test_no_hardcoded_credentials_outside_tests(self) -> None:
        patterns = (
            re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
            re.compile(r"BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY"),
            re.compile(r"(?i)(client_secret|api_key|password)\s*[:=]\s*['\"][A-Za-z0-9_\-]{8,}"),
        )
        for path in DEPLOY.rglob("*"):
            if not path.is_file():
                continue
            relative = path.relative_to(DEPLOY)
            if any(part in {"tests", ".smoke", "backups", "certs", "secrets"} for part in relative.parts):
                continue
            if path.name == ".gitignore":
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for pattern in patterns:
                self.assertIsNone(
                    pattern.search(text),
                    f"possible hardcoded credential in {relative}: {pattern.pattern}",
                )


if __name__ == "__main__":
    unittest.main()
