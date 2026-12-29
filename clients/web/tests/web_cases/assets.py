"""Assets for WebClientTests."""

import json
import re

from clients.web.server import STATIC_ROUTES

from .fixtures import ROOT, http_request
from .sources import (
    WEB_DIR,
    classic_paths,
    classic_source,
    console_css_source,
    console_source,
    module_paths,
    web_server_source,
)


class AssetsCases:
    def test_index_and_static_assets_are_served(self):
        status, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        html = body.decode()
        self.assertIn("<title>Sinan — Minimal Client</title>", html)
        self.assertIn(
            '<meta\n      name="description"\n      content="Sinan — approval-gated managed agent task console."\n    />',
            html,
        )
        self.assertIn('<meta name="apple-mobile-web-app-title" content="Sinan" />', html)
        self.assertIn("<h1>Sinan</h1>", html)
        self.assertIn("Minimal desktop / mobile client", html)
        self.assertNotIn("AgentConsistency", html)

        for element_id in (
            "actor",
            "actorField",
            "identityDisplay",
            "projectDisplay",
            "identityRoles",
            "deepLinkNotice",
            "projectId",
            "loadNodes",
            "nodes",
            "nodeId",
            "clientTaskId",
            "newClientTaskId",
            "createTask",
            "createMakerChecker",
            "createMakerCheckerHint",
            "createRequiredApprovalsRow",
            "createRequiredApprovals",
            "createRequiredApprovalsHint",
            "makerCheckerCustomRow",
            "scenarioPackSelect",
            "refreshScenarioPacksButton",
            "scenarioPackStatus",
            "scenarioPackAlert",
            "scenarioPackDetail",
            "scenarioPackBadges",
            "scenarioPackDescription",
            "scenarioPackRequirement",
            "scenarioPackAcceptance",
            "scenarioPackApproval",
            "scenarioPackTemplateNote",
            "createTaskAlert",
            "taskListSummary",
            "taskList",
            "taskListHint",
            "overviewCard",
            "overviewProjectLabel",
            "refreshOverviewButton",
            "overviewHint",
            "overviewNotice",
            "overviewStatus",
            "overviewContent",
            "overviewGeneratedAt",
            "overviewAccessHint",
            "overviewEmptyNote",
            "overviewTasks",
            "overviewApprovals",
            "overviewQueueSummary",
            "overviewQueue",
            "overviewQueueEmpty",
            "overviewNodes",
            "overviewControls",
            "overviewNotifications",
            "overviewEvidence",
            "loadTasks",
            "loadApproverQueue",
            "taskId",
            "loadTask",
            "holdTask",
            "copyTaskLink",
            "taskCopyStatus",
            "taskCopyFallbackField",
            "taskCopyFallback",
            "autoRefresh",
            "taskPhaseBadge",
            "taskGoalVersionBadge",
            "taskPendingBadge",
            "taskScenarioBadge",
            "taskMakerCheckerBadge",
            "taskIssueOrigin",
            "approvalAlert",
            "approvalCopyStatus",
            "approvalCopyFallbackField",
            "approvalCopyFallback",
            "approvalDecisionAlert",
            "approvalDecisionNotice",
            "taskNotice",
            "goalRevisionCard",
            "taskControlCard",
            "controlState",
            "controlOutcome",
            "controlActions",
            "controlConfirm",
            "controlConfirmText",
            "controlConfirmButton",
            "controlConfirmCancelButton",
            "requestStopButton",
            "cancelRunButton",
            "replanButton",
            "retryStopButton",
            "retryCancelButton",
            "controlHint",
            "contextAuditCard",
            "contextAuditAlert",
            "contextAuditMeta",
            "contextAuditBounded",
            "contextAuditList",
            "refreshContextAuditButton",
            "loadMoreContextAuditButton",
            "contextAuditHint",
            "steerCard",
            "steerInputArea",
            "steerInstruction",
            "sendSteerButton",
            "clearSteerButton",
            "steerCharCount",
            "steerAlert",
            "steerState",
            "steerOutcome",
            "steerLatestInstruction",
            "steerNote",
            "handoffCard",
            "handoffBadges",
            "handoffAlert",
            "handoffSummary",
            "handoffWarnings",
            "handoffBody",
            "handoffBundle",
            "handoffAssertions",
            "handoffApprovals",
            "handoffManifests",
            "handoffInstructions",
            "handoffEffects",
            "handoffNote",
            "takeoverCard",
            "takeoverHint",
            "takeoverState",
            "takeoverButton",
            "takeoverConfirm",
            "takeoverConfirmText",
            "takeoverConfirmCheckbox",
            "takeoverReason",
            "takeoverConfirmButton",
            "takeoverCancelButton",
            "takeoverAlert",
            "takeoverOutcome",
            "takeoverCrossHint",
            "takeoverTargetArea",
            "takeoverTargetNode",
            "takeoverRefreshNodesButton",
            "takeoverTargetInfo",
            "takeoverNodesAlert",
            "takeoverProgress",
            "takeoverProgressSummary",
            "takeoverProgressWarnings",
            "revisionHint",
            "reviseParentGoalVersion",
            "reviseExpectedTaskRev",
            "reviseReason",
            "reviseGoal",
            "resetRevisionForm",
            "reviseGoalButton",
            "goalCompilerPanel",
            "goalCompilerPolicy",
            "goalCompilerRequirement",
            "goalCompilerCharCount",
            "compileGoalButton",
            "goalCompilerAlert",
            "goalCompilerResults",
            "goalCompilerPolicyBanner",
            "goalCompilerBadges",
            "goalCompilerSummary",
            "goalCompilerWarnings",
            "goalCompilerQuestions",
            "goalCompilerClauses",
            "goalCompilerSuggested",
            "goalCompilerSuggestedSummary",
            "applySelectedClausesButton",
            "loadSuggestedGoalButton",
            "goalCompilerApplyNotice",
            "taskOutput",
            "taskApprovals",
            "loadTaskEvents",
            "approvalId",
            "loadApproval",
            "copyApprovalLink",
            "approvalCard",
            "approvalPreviewCard",
            "approvalPreviewBadges",
            "approvalPreviewAlert",
            "approvalPreviewSummary",
            "approvalPreviewWarnings",
            "approvalPreviewFiles",
            "approvalPreviewNote",
            "log",
        ):
            self.assertIn(f'id="{element_id}"', html)
        self.assertIn("Auto refresh", html)
        for label in (
            "Request stop",
            "Cancel run",
            "Replan",
            "Retry stop",
            "Retry cancel",
            "Context manifest audit (Q6)",
            "Refresh context audit",
            "Load more records",
            "Workspace preview (advisory)",
            "Advisory only",
            "not execution proof or approval",
            "A4 revalidates the workspace and approval boundDigest",
            "Decision buttons remain gated by approval state and executability",
            "Steer active turn (soft)",
            "Steer instruction (max 4000 characters)",
            "Send steer",
            "Soft guidance for the active turn only.",
            "cannot expand",
            "permissions or override the goal, hard guard, P0 or deny rules",
            "F10: steers arriving",
            "after the turn ended or changed are rejected",
            "queued 202 is not delivery",
            "Run handoff (advisory)",
            "Advisory prior-run context only: this handoff never grants write",
            "permission, expands allow policy or overrides P0, hard guard or deny",
            "rules. P0 and the current goal remain authoritative; approval and A4",
            "Run takeover (same node)",
            "Take over run (new thread)",
            "Explicit same-node takeover closes the current run and queues a new",
            "The workspace is preserved via the node's",
            "goal version stays unchanged, pending approvals are",
            "superseded and in-flight controls are expired. Only the task creator",
            "(same subject) may take over; there is no target-node picker. Takeover",
            "is available only in HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE",
            "stop or cancel an active turn first.",
            "Takeover reason (required, max 1000 characters)",
            "Confirm takeover",
            "I understand this queues a new run on the same node, supersedes",
            "pending approvals, expires in-flight controls, keeps the goal",
            "START_RUN.",
            "Cross-node takeover (optional): select another online node in the same",
            "project as the target. The source node exports the workspace as a",
            "bundle, relays it through the coordinator, and the target node imports",
            "it before starting the new run/thread; workspace bundle bytes and",
            "archives are never shown. The task stays QUEUED while progress moves",
            "EXPORT_PENDING → READY → CLAIMED; a failed export/import or claim",
            "leaves the task BLOCKED (fail-closed). The default option remains",
            "Same node — fork workspace",
            "Refresh nodes",
            "Takeover progress",
            "Progress is metadata from Q1 latestTakeover only — no workspace",
            "bundle contents, archive bytes or secrets are shown. EXPORT_PENDING",
            "and READY are in progress and not complete; FAILED blocks the task",
            "fail-closed.",
            "Goal compiler (candidate)",
            "Candidate draft only: nothing is applied or submitted until you",
            "confirm and submit P3. The compiler is a deterministic conservative",
            "helper; it never expands permissions, unknown wording abstains, and",
            "unresolved questions are shown for review. Nothing is written until",
            "candidate draft only; nothing is applied or submitted until you confirm and submit P3",
            "Requirement for candidate compilation (max 8000 characters)",
            "Compile candidates",
            "Apply selected ALLOW/DENY clauses",
            "Load suggested draft into P3 editor",
            "Suggested goal draft (advisory)",
            'maxlength="8000"',
            "Scenario template",
            "Custom / none",
            "Refresh templates",
            "Loading scenario templates…",
            "Starting point only: the template pre-fills the Goal JSON for",
            "editing, with instructionRef set from the pack requirement",
            "(defaultInstruction) and the remaining goalTemplate fields preserved;",
            "it is not permission or approval and nothing is submitted until you",
            "click Create task. The task goal remains authoritative and the",
            "scenario origin is advisory.",
            "Require maker-checker approval (different approver must decide)",
            "Required approvals",
            "1 (single approver)",
            "2 approvers",
            "Quorum applies to maker-checker approvals: this many distinct",
            "authorized approvers must record the positive decision (CORRECT or",
            "ACCEPT). Any other choice is an immediate single-approver veto.",
            "Custom tasks only. When off, the task uses the default creator-only",
            "approval flow. When on, a different approver must decide and the",
            "create idempotency key changes.",
            "Your tasks &amp; approver queue",
            "Load approver queue",
            "Load tasks shows your own tasks. Authorized approvers also see",
            "maker-checker tasks in their approver projects; Load approver queue",
            "requests own plus maker-checker tasks without creator or project",
            "filters (the coordinator authorizes the queue).",
            "Copy task link",
            "Copy approval link",
            "Manual copy (task link)",
            "Manual copy (approval link)",
            "Management overview",
            "Refresh overview",
            "Read-only management metrics and your actionable pending-approval",
            "Pending approval queue (actionable, oldest first)",
            "No actionable pending approvals for your actor in this project.",
            "Controls, takeovers &amp; handoffs",
        ):
            self.assertIn(label, html)
        status, body = self.request("GET", "/styles.css")
        self.assertEqual(status, 200)
        css = body.decode()
        for selector in (
            ".badge.pending-action",
            ".badge.phase.attention",
            ".badge.goal",
            ".alert",
            ".alert.error",
            ".alert.success",
            ".callout.pending",
            ".callout.success",
            ".callout.error",
            ".default-action",
            ".audit-list",
            ".audit-row",
            ".audit-fields",
            ".preview-card",
            ".preview-summary",
            ".preview-files",
            ".preview-file",
            ".preview-file.warning-file",
            ".preview-diff",
            ".preview-warnings",
            ".steer-instruction",
            "#steerInputArea textarea:disabled",
            ".handoff-summary",
            ".handoff-section",
            ".handoff-approval",
            ".handoff-digest",
            ".takeover-confirm",
            ".takeover-target",
            ".takeover-progress",
            ".takeover-progress-summary",
            ".goal-compiler",
            ".goal-compiler-section",
            ".goal-compiler-summary",
            ".compiler-clause",
            ".compiler-clause-head",
            ".compiler-clause-fields",
            ".compiler-question",
            ".scenario-picker",
            "#scenarioPackDetail",
            ".roles-display",
            ".policy-option",
            ".badge.policy",
            ".maker-checker-note",
            ".quorum-progress",
            ".quorum-decisions",
            ".quorum-decision-row",
            ".quorum-already-decided",
            ".issue-origin",
            ".issue-origin-link",
            ".issue-source",
            ".issue-badge",
            ".copy-fallback",
            ".overview-grid",
            ".overview-section",
            ".overview-metric",
            ".overview-queue-row",
            ".node.attention",
        ):
            self.assertIn(selector, css)
        status, body = self.request("GET", "/app.js")
        self.assertEqual(status, 200)
        self.assertEqual(body, (WEB_DIR / "app.js").read_bytes())
        self.assertIn("ACBridge", body.decode())
        app_js = classic_source()
        for token in (
            "rotateClientTaskId",
            "refreshTaskView",
            "autoRefresh",
            "loadApproval",
            "pendingApprovalCount",
            "approvalAlert",
            "loadIdentity",
            "identityDisplay",
            "projectDisplay",
            "projectClaimsHeader",
            "rolesHeader",
            "rolesApproverState",
            "hasApproverRole",
            "registerServiceWorker",
            "serviceWorker",
            "REVISION_PHASES",
            "reviseGoal",
            "goalRevisionIdempotencyKey",
            "REV_CONFLICT",
            "GOAL_VERSION_CONFLICT",
            "CONTROL_STOP_PHASES",
            "CONTROL_DEGRADED_STATUSES",
            "requestTaskControl",
            "requestRetryControl",
            "controlConfirm",
            "sendTaskControl",
            "currentRunEpoch",
            "latestControlCommand",
            "ui-control:",
            "ui-control-retry:",
            "CONTROL_IN_PROGRESS",
            "CONTROL_NOT_RETRYABLE",
            "default-action",
            "CONTEXT_AUDIT_MAX_PAGES",
            "loadContextAudit",
            "context-manifests",
            "summarizeContextManifest",
            "includedEvidence",
            "tokenEstimate",
            "p0Digest",
            "manifestDigest",
            "renderer",
            "APPROVAL_PREVIEW_MAX_FILES",
            "APPROVAL_PREVIEW_MAX_DIFF_LINES",
            "APPROVAL_PREVIEW_MAX_TOTAL_DIFF_CHARS",
            "normalizeWorkspacePreview",
            "renderApprovalPreview",
            "No preview available",
            "Preview unavailable: malformed preview data",
            "Advisory only",
            "outsideAllow",
            "previewDigest",
            "STEER_RUN",
            "STEER_PHASES",
            "STEER_MAX_LENGTH",
            "STEER_IN_PROGRESS",
            "ui-steer:",
            "web client: steer active turn",
            "sendSteer",
            "renderSteer",
            "Latest steer instruction",
            "Steer queued",
            "Steer delivered",
            "Steer rejected",
            "Steer unsupported",
            "not delivered yet",
            "F10",
            "HANDOFF_MAX_APPROVALS",
            "HANDOFF_MAX_MANIFEST_DIGESTS",
            "HANDOFF_MAX_MISSING_ASSERTIONS",
            "HANDOFF_MAX_UNRESOLVED_EFFECTS",
            "HANDOFF_NOTE",
            "normalizeHandoff",
            "renderHandoff",
            "latestHandoff",
            "Takeover queued",
            "TAKEOVER_PHASES",
            "TAKEOVER_MAX_REASON",
            "ui-takeover:",
            "openTakeoverConfirm",
            "confirmTakeover",
            "renderTakeover",
            "NODE_FORBIDDEN",
            "NO_ACTIVE_RUN",
            "NO_NODE_TARGET",
            "UNAUTHENTICATED",
            "stop/cancel an active turn before takeover",
            "new run/thread",
            "no target-node picker",
            "not complete until the node claims",
            "latestTakeover",
            "currentRunNodeId",
            "TAKEOVER_PROGRESS_STATES",
            "EXPORT_PENDING",
            "READY",
            "CLAIMED",
            "FAILED",
            "TARGET_NODE_UNAVAILABLE",
            "loadTakeoverNodes",
            "normalizeTakeoverProgress",
            "takeoverTargetNode",
            "panel.targetChoice",
            "onTakeoverTargetChange",
            "CROSS-NODE takeover",
            "EXPORT_PENDING → READY → CLAIMED",
            "workspace bundle transfer",
            "Target node",
            "Same node — fork workspace",
            "Takeover progress",
            "takeoverProgress",
            "GOAL_COMPILER_MAX_REQUIREMENT",
            "GOAL_COMPILER_MAX_CLAUSES",
            "GOAL_COMPILER_MAX_QUESTIONS",
            "GOAL_COMPILER_MAX_WARNINGS",
            "GOAL_COMPILER_POLICY",
            "GOAL_COMPILER_DRAFT_CONDITIONS",
            "CANDIDATES_ONLY_REQUIRES_CONFIRMATION",
            "compileGoalCandidates",
            "normalizeGoalCompilerResponse",
            "renderGoalCompilerResults",
            "applySelectedCompilerClauses",
            "loadSuggestedGoalIntoEditor",
            "normalizeSuggestedGoal",
            "/v1/goals/compile",
            "suggestedGoal",
            "unresolvedQuestions",
            "REQUEST_TOO_LARGE",
            "NOT_FOUND",
            "Candidates only — requires confirmation",
            "nothing is applied or submitted until you confirm and submit P3",
            "candidate draft only",
            "needs path binding",
            "not path-bindable; skipped when applying",
            "requirement#",
            "only inside the isolated workspace",
            "protected files must remain unchanged",
            "Manual contract required",
            "No unresolved questions",
            "Goal compiler returned malformed data",
            "Goal compiler request failed",
            "SCENARIO_RISK_LEVELS",
            "SCENARIO_PACK_MAX_ITEMS",
            "SCENARIO_PACK_TEMPLATE_NOTE",
            "loadScenarioPacks",
            "normalizeScenarioPack",
            "normalizeScenarioPackList",
            "renderScenarioPacks",
            "onScenarioPackChange",
            "selectedScenarioPack",
            "scenarioListBadge",
            "scenarioRiskClass",
            "scenarioPackForOrigin",
            "scenarioPackLoadErrorText",
            "createTaskErrorMessage",
            "/v1/scenario-packs",
            "scenarioPackId",
            "scenarioPackVersion",
            "SCENARIO_PACK_VERSION_MISMATCH",
            "MAKER_CHECKER_REQUIRED_TEXT",
            "APPROVER_NOT_AUTHORIZED_TEXT",
            "SELF_APPROVAL_FORBIDDEN",
            "APPROVER_NOT_AUTHORIZED",
            "APPROVAL_POLICY_CONFLICT",
            "approvalPolicy",
            "makerChecker",
            "makerCheckerRequired",
            ":maker-checker:required",
            "createMakerChecker",
            "taskMakerCheckerBadge",
            "approvalDecisionAlert",
            "approvalGovernance",
            "approvalDecisionErrorMessage",
            "approverQueue",
            "loadApproverQueue",
            "Maker-checker required: another approver must decide; creator cannot self-approve",
            "You are not an authorized approver for this task's project.",
            "ALREADY_DECIDED_TEXT",
            "APPROVAL_ALREADY_DECIDED",
            "approvalQuorum",
            "approvalDecisionNotice",
            "createRequiredApprovals",
            "onRequiredApprovalsChange",
            "clampQuorum",
            "customQuorumValue",
            ":approvals:",
            "approvals required",
            "partially approved",
            "Partially approved",
            "Decision records",
            "approvalsRemaining",
            "decisionCount",
            "quorum-progress",
            "quorum-already-decided",
            "quorum finalized",
            "maker-checker ×",
            "issueOrigin",
            "issueLinked",
            "normalizeIssueOrigin",
            "issueOriginListBadge",
            "issueOriginSourceElement",
            "renderIssueOriginDetail",
            "GITHUB_REPO_PATTERN",
            "noopener noreferrer",
            "Open GitHub issue",
            "GitHub issue ",
            "GitHub #",
            "Issues linked",
            "Source: ",
            "issue-badge",
            "issue-source",
            "issue-origin",
            "parseDeepLinkFromLocation",
            "applyDeepLinkPrefill",
            "safeDeepLinkId",
            "deepLinkApprovalPin",
            "deepLinkOriginPath",
            "buildDeepLinkUrl",
            "copyApprovalLink",
            "copyTaskLink",
            "copyLinkWithFallback",
            "legacyCopyToClipboard",
            "writeText",
            "execCommand",
            "deepLinkNotice",
            "approvalCopyStatus",
            "taskCopyStatus",
            "DEEP_LINK_ID_PATTERN",
            "Copy approval link",
            "Copy task link",
            "loadOverview",
            "normalizeOverviewResponse",
            "overviewQueueRow",
            "openOverviewQueueItem",
            "overviewErrorText",
            "overviewState",
            "overviewSeconds",
            "overviewAccessHint",
            "overviewQueueEmpty",
            "queueTruncated",
            "projectPendingApprovals",
            "canApproveMakerChecker",
            "projectScopedRole",
            "AC_APPROVER_SUBJECTS",
            "/overview",
            "oldest first",
            "Refresh templates",
            "Scenario:",
            "UNSUPPORTED",
            "Task is CANCELLED",
        ):
            self.assertIn(token, app_js)
        # Preview content is rendered through DOM text nodes only; the client
        # must never use HTML sinks, browser storage or cookie reads for it.
        for forbidden in (
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "localStorage",
            "sessionStorage",
            "document.cookie",
            "eval(",
        ):
            self.assertNotIn(forbidden, app_js)

    def test_web_has_no_github_webhook_route_or_hmac_handling(self):
        # The public GitHub webhook is coordinator-only behind Caddy; the web
        # client renders issueOrigin read-only and must never expose or handle
        # the integration path, signatures, secrets or payloads itself.
        web_py = web_server_source()
        app_js = classic_source()
        for source, label in ((web_py, "web server"), (app_js, "app.js")):
            for forbidden in (
                "integrations/github",
                "X-Hub-Signature",
                "AC_GITHUB_",
                "webhook",
                "webhook_secret",
            ):
                self.assertNotIn(forbidden, source, f"{label}: {forbidden}")
        # The web proxy allowlist is still explicit and route-by-route.
        self.assertIn("def _api_path_allowed", web_py)
        self.assertNotIn("/api/v1/integrations", web_py)
        # The UI never submits issue integration calls or comments.
        self.assertNotIn("/v1/integrations", app_js)
        self.assertNotIn("github/issues", app_js)

    def test_deep_link_queries_serve_shell_without_reflection_or_side_effects(self):
        status, root_body = self.request("GET", "/")
        self.assertEqual(status, 200)
        paths = (
            "/?task=task-missing-xyz&approval=approval-missing-xyz&project=P9",
            "/index.html?task=task-missing-xyz&approval=approval-missing-xyz",
            "/?task=%3Cscript%3Ewindow.pwned%3D1%3C%2Fscript%3E&approval=bad%2Fid&project=bad%20id&token=SECRET",
        )
        for path in paths:
            with self.subTest(path=path):
                status, body = self.request("GET", path)
                self.assertEqual(status, 200)
                # Static shell content is identical; query parsing is client-side.
                self.assertEqual(body, root_body)
                html = body.decode()
                for token in (
                    'id="deepLinkNotice"',
                    'id="copyApprovalLink"',
                    'id="copyTaskLink"',
                    'id="approvalCopyStatus"',
                    'id="approvalCopyFallback"',
                    'id="taskCopyStatus"',
                    'id="taskCopyFallback"',
                ):
                    self.assertIn(token, html)
                # Query values are never reflected or executed server-side.
                for secret in (
                    "task-missing-xyz",
                    "approval-missing-xyz",
                    "window.pwned",
                    "SECRET",
                ):
                    self.assertNotIn(secret, html)
        # Deep-link navigation is read-only: the coordinator state stays empty.
        status, payload = self.json_request(
            "GET",
            "/api/v1/tasks?projectId=P9&limit=10",
            headers={"X-Actor": "actor:U7"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["items"], [])

    def test_pwa_manifest_icons_service_worker_and_install_metadata(self):
        status, headers, payload = http_request(
            self.base_url,
            "GET",
            "/manifest.webmanifest",
        )
        self.assertEqual(status, 200)
        self.assertIn("application/manifest+json", headers["content-type"])
        self.assertIn("no-cache", headers["cache-control"])
        manifest = json.loads(payload)
        self.assertEqual(manifest["name"], "Sinan")
        self.assertEqual(manifest["short_name"], "Sinan")
        self.assertEqual(manifest["description"], "Approval-gated managed agent task client.")
        self.assertEqual(manifest["start_url"], "/")
        self.assertEqual(manifest["scope"], "/")
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(manifest["theme_color"], "#1463d6")
        icon_sizes = {icon["sizes"] for icon in manifest["icons"]}
        self.assertIn("192x192", icon_sizes)
        self.assertIn("512x512", icon_sizes)
        self.assertIn("maskable", {icon["purpose"] for icon in manifest["icons"]})
        shortcuts = manifest.get("shortcuts")
        self.assertIsInstance(shortcuts, list)
        self.assertEqual(
            [entry.get("url") for entry in shortcuts],
            ["/?view=needs", "/?view=create"],
        )
        for entry in shortcuts:
            self.assertTrue(entry.get("name"))
            self.assertTrue(entry.get("short_name"))
            self.assertIsInstance(entry.get("icons"), list)
            self.assertTrue(entry["icons"])
        for icon in manifest["icons"]:
            status, headers, icon_payload = http_request(
                self.base_url,
                "GET",
                icon["src"],
            )
            self.assertEqual(status, 200, icon["src"])
            self.assertIn(icon["type"], headers["content-type"])
            self.assertGreater(len(icon_payload), 0)
            self.assertNotIn(b"<html", icon_payload)

        for svg_path in ("/icons/icon.svg", "/icons/icon-maskable.svg"):
            status, headers, svg_payload = http_request(self.base_url, "GET", svg_path)
            self.assertEqual(status, 200, svg_path)
            svg_text = svg_payload.decode()
            self.assertIn('aria-label="Sinan"', svg_text, svg_path)
            self.assertIn("<title>Sinan</title>", svg_text, svg_path)
            self.assertNotIn("AgentConsistency", svg_text, svg_path)

        status, headers, payload = http_request(
            self.base_url,
            "GET",
            "/icons/apple-touch-icon.png",
        )
        self.assertEqual(status, 200)
        self.assertIn("image/png", headers["content-type"])
        self.assertIn("public, max-age=86400", headers["cache-control"])

        status, headers, payload = http_request(
            self.base_url,
            "GET",
            "/sw.js",
        )
        self.assertEqual(status, 200)
        self.assertIn("application/javascript", headers["content-type"])
        self.assertIn("no-cache", headers["cache-control"])
        service_worker = payload.decode()
        self.assertIn("ac-web-shell-", service_worker)
        self.assertIn('request.method !== "GET"', service_worker)
        self.assertIn('url.pathname === "/api"', service_worker)
        self.assertIn('url.pathname === "/identity"', service_worker)
        shell_match = re.search(
            r"const SHELL_PATHS = \[(.*?)\];",
            service_worker,
            re.S,
        )
        self.assertIsNotNone(shell_match)
        shell_paths = re.findall(r'"([^"]+)"', shell_match.group(1))
        self.assertIn("/index.html", shell_paths)
        self.assertIn("/app.js", shell_paths)
        self.assertIn("/manifest.webmanifest", shell_paths)
        self.assertIn("/console/console.css", shell_paths)
        self.assertIn("/console/main.js", shell_paths)
        self.assertIn("/console/core/prefs.js", shell_paths)
        self.assertRegex(service_worker, r"const CACHE_NAME = .*v4")
        self.assertFalse(
            any(
                path.startswith("/api") or path == "/identity"
                for path in shell_paths
            ),
            "service worker must not precache API or identity routes",
        )

        status, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        html = body.decode()
        for marker in (
            'rel="manifest"',
            'href="/manifest.webmanifest"',
            'rel="icon"',
            'rel="apple-touch-icon"',
            'name="theme-color"',
            'name="apple-mobile-web-app-capable"',
            'id="identityDisplay"',
            'id="actorField"',
        ):
            self.assertIn(marker, html)

    def test_console_assets_are_explicitly_routed_precached_and_safe(self):
        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        css_modules = {
            "css/base.css",
            "css/compact.css",
            "css/components.css",
            "css/controls.css",
            "css/default-view.css",
            "css/final.css",
            "css/goal-review.css",
            "css/overlays.css",
            "css/pages.css",
            "css/primitives.css",
            "css/projects.css",
            "css/responsive.css",
            "css/shell.css",
            "css/sop-evidence.css",
            "css/wizard-review.css",
            "css/wizard.css",
            "css/workbench.css",
        }
        expected = {
            "console.css",
            *css_modules,
            "main.js",
            "core/dom.js",
            "core/format.js",
            "core/i18n.js",
            "core/prefs.js",
            "core/tasks.js",
            "core/theme.js",
            "core/goal.js",
            "core/sop.js",
            "core/workbench.js",
            "core/stage3b.js",
            "core/control.js",
            "core/ui.js",
            "core/review.js",
            "core/defaultview.js",
            "core/selectors.js",
            "wizard.js",
        }
        imported = {str(path.relative_to(console_dir)) for path in module_paths("main.js")}
        self.assertTrue({path for path in expected if path.endswith(".js")} <= imported)
        expected.update(imported)
        actual = {
            str(path.relative_to(console_dir))
            for path in console_dir.rglob("*")
            if path.is_file()
        }
        self.assertEqual(actual, expected)
        css_entry = (console_dir / "console.css").read_text()
        css_imports = re.findall(r'^@import "(\./[^"]+\.css)";$', css_entry, re.M)
        self.assertEqual({path[2:] for path in css_imports}, css_modules)
        self.assertLess(
            css_entry.index('@import "./css/base.css";'),
            css_entry.index('@import "./css/final.css";'),
        )
        for relative in sorted(expected):
            route = f"/console/{relative}"
            self.assertIn(route, STATIC_ROUTES)
            status, headers, payload = http_request(self.base_url, "GET", route)
            self.assertEqual(status, 200, route)
            self.assertEqual(
                payload,
                (console_dir / relative).read_bytes(),
                route,
            )
            self.assertIn("no-cache", headers["cache-control"])
            if relative.endswith(".css"):
                self.assertIn("text/css", headers["content-type"])
            else:
                self.assertIn("application/javascript", headers["content-type"])
        # No directory listing or implicit console route.
        for path in ("/console/", "/console/unknown.js", "/console/core/"):
            status, _, _ = http_request(self.base_url, "GET", path)
            self.assertEqual(status, 404, path)

        # Service worker precaches every console asset and bumps the shell cache.
        sw_text = (web_dir / "sw.js").read_text()
        self.assertRegex(sw_text, r"const CACHE_NAME = .*v4")
        shell_match = re.search(
            r"const SHELL_PATHS = \[(.*?)\];", sw_text, re.S
        )
        self.assertIsNotNone(shell_match)
        shell_paths = re.findall(r'"([^"]+)"', shell_match.group(1))
        for relative in expected:
            self.assertIn(f"/console/{relative}", shell_paths)
        self.assertIn("/app.js", shell_paths)
        self.assertIn("/index.html", shell_paths)

        # Console security scan: no HTML sinks, eval, Node/browser storage
        # outside prefs.js, direct network calls, or non-relative imports.
        js_files = sorted(console_dir.rglob("*.js"))
        css_files = sorted(console_dir.rglob("*.css"))
        storage_files = []
        for path in js_files + css_files:
            text = path.read_text()
            label = str(path.relative_to(console_dir))
            if "localStorage" in text:
                storage_files.append(label)
            for forbidden in (
                "innerHTML",
                "outerHTML",
                "insertAdjacentHTML",
                "document.write",
                "eval(",
                "new Function",
                "require(",
                "process.",
                'from "node:',
                "from 'node:",
                "sessionStorage",
                "document.cookie",
                "indexedDB",
                "fetch(",
                "XMLHttpRequest",
                "WebSocket",
                "http://",
            ):
                self.assertNotIn(forbidden, text, f"{label}: {forbidden}")
            if "https://" in text:
                self.assertEqual(
                    label,
                    "core/format.js",
                    f"unexpected external URL in {label}",
                )
        self.assertEqual(storage_files, ["core/prefs.js"])
        # Only prefs.js may mention browser storage, and it stays versioned.
        prefs_text = (console_dir / "core/prefs.js").read_text()
        self.assertIn("ac.ui.v1", prefs_text)
        self.assertIn("localStorage", prefs_text)
        self.assertNotIn("localStorage", classic_source())
        self.assertNotIn("sessionStorage", classic_source())
        self.assertNotIn("document.cookie", classic_source())
        for path in js_files:
            text = path.read_text()
            for match in re.finditer(r'from\s+"([^"]+)"', text):
                self.assertTrue(
                    match.group(1).startswith("./") or match.group(1).startswith("../"),
                    f"{path.name}: non-relative import {match.group(1)}",
                )

        # HTML shell: console root + module entry + all legacy IDs/text kept
        # inside the legacy root (Stage 1A embeds the legacy engine unchanged).
        status, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        html = body.decode()
        for marker in (
            'id="consoleRoot"',
            'id="legacyShell" data-legacy-root="true"',
            'id="consoleLegacyBanner"',
            'href="/console/console.css"',
            'type="module" src="/console/main.js"',
            'src="/app.js" defer',
            'Minimal desktop / mobile client',
            'id="legacyNodesSection"',
            'id="legacyCreateSection"',
            'id="legacyTasksSection"',
            'id="legacyTaskSection"',
            'id="legacyApprovalSection"',
            'id="legacyLogSection"',
            'id="overviewCard"',
            'id="handoffCard"',
            'id="contextAuditCard"',
            'id="taskControlCard"',
            'id="takeoverCard"',
            'id="steerCard"',
            'id="goalRevisionCard"',
            'id="taskIssueOrigin"',
        ):
            self.assertIn(marker, html)
        self.assertNotIn("<script>", html)
        self.assertEqual(html.count("<script"), len(classic_paths()) + 1)
        self.assertLess(html.index('src="/app.js"'), html.index('src="/console/main.js"'))
        console_main = console_source()
        console_css = console_css_source()
        # Regression guards for the Stage 1A workspace/mobile/a11y probe:
        # camelCase dataset keys for approval state, workspace legacy cards
        # directly after the console header, 5 mobile nav targets fitting 390px
        # with 44px touch targets, and one unique sidebar navigation landmark.
        self.assertIn("approvalState:", console_main)
        self.assertNotIn("data-approval-state", console_main)
        self.assertIn(
            "body.console-workspace #consoleRoot",
            console_css,
        )
        self.assertIn("body.console-create #consoleRoot", console_css)
        self.assertIn("width: auto;", console_css)
        self.assertIn("flex: 1 1 0;", console_css)
        self.assertIn("min-height: var(--ac-touch);", console_css)
        # Workspace mobile grid re-assertion, legacy palette scoping and banner
        # href / Q2-timestamp fallback guards from the Stage 1C probe.
        self.assertGreaterEqual(
            console_css.count('"topbar"\n      "workspace"'), 1
        )
        self.assertIn("body.console-workspace .ac-console", console_css)
        self.assertIn(":where(#consoleRoot)", console_css)
        self.assertIn("listRow && listRow.updatedAt", console_main)
        self.assertIn('attrs: { href: backUrl }', console_main)
        self.assertIn('tabindex="0"', html)
        for selector in (
            'id: "consoleMobileNav"',
            'id: "consoleNeedsList"',
            'id: "consoleTaskList"',
            'id: "consoleOverviewMetrics"',
            'id: "consoleNodes"',
            'id: "consoleSettings"',
            'id: "consoleAdvanced"',
            'id: "consoleWorkspaceTitle"',
            'id: "consoleBackButton"',
            'id: "consoleProject"',
            'id: "consoleLangToggle"',
            'id: "consoleThemeToggle"',
            'id: "consoleNewTask"',
        ):
            self.assertIn(selector, console_main)
        # Legacy fallback wiring: app.js bridge tokens present.
        app_js = classic_source()
        for token in (
            "globalThis.ACBridge = ACBridge",
            "getIdentity()",
            "getCurrentTask()",
            "getCurrentApproval()",
            "getTaskList()",
            "getOverview()",
            "getScenarioPacks()",
            "openTask(",
            "openApproval(",
            "setProject(",
            "setActor(",
            "setAutoRefresh(",
            "openLegacy(",
            "buildCreateTaskRequest(",
            "scenarioPrefillDraft(",
            "normalizeGoalCompilerResponse(",
            "loadMoreTasks(",
            "getTaskListPage(",
            "acBridgeReady",
        ):
            self.assertIn(token, app_js)

    def test_classic_chain_is_explicitly_served_and_cached(self):
        chain = classic_paths()
        self.assertEqual(chain[-1], "/app.js")
        self.assertEqual(len(chain), len(set(chain)))
        expected = {"/app.js"} | {
            "/" + str(path.relative_to(WEB_DIR))
            for folder in ("engine", "legacy")
            for path in (WEB_DIR / folder).rglob("*.js")
        }
        self.assertEqual(set(chain), expected)
        sw = (WEB_DIR / "sw.js").read_text()
        shell = re.search(r"const SHELL_PATHS = \[(.*?)\];", sw, re.S)
        self.assertIsNotNone(shell)
        paths = re.findall(r'"([^"]+)"', shell.group(1))
        self.assertEqual(len(paths), len(set(paths)))
        for route in chain:
            with self.subTest(route=route):
                self.assertIn(route, paths)
                self.assertIn(route, STATIC_ROUTES)
                status, headers, payload = http_request(self.base_url, "GET", route)
                self.assertEqual(status, 200)
                self.assertEqual(payload, (WEB_DIR / route[1:]).read_bytes())
                self.assertIn("application/javascript", headers["content-type"])
                self.assertIn("no-cache", headers["cache-control"])
        for route in ("/engine/", "/engine/unknown.js", "/legacy/", "/legacy/../server.py"):
            self.assertEqual(self.request("GET", route)[0], 404, route)
