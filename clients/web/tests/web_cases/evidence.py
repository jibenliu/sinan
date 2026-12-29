"""Evidence for WebClientTests."""

import shutil
import subprocess
import unittest

from .sources import (
    TEST_DIR,
    WEB_DIR,
    classic_source,
    console_css_source,
    console_source,
    i18n_source,
    web_server_source,
)


class EvidenceCases:
    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_stage2_behavior_script(self):
        script = TEST_DIR / "stage2_behavior.mjs"
        result = subprocess.run(
            ["node", str(script)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("stage 2 behaviour checks passed", result.stdout)

    def test_stage2_proxy_allowlist_shapes(self):
        from clients.web.server import _api_path_allowed

        allowed = [
            ("/api/v1/sops", "GET"),
            ("/api/v1/sops/timeline-change/versions/1", "GET"),
            ("/api/v1/sops/timeline-change/versions/1.0.0", "GET"),
            ("/api/v1/tasks/task-7/sop", "GET"),
            ("/api/v1/tasks/task-7/sop?runId=run-1", "GET"),
            ("/api/v1/tasks/task-7/evidence-bundles", "GET"),
            (
                "/api/v1/tasks/task-7/evidence-bundles?runId=run-1&limit=10",
                "GET",
            ),
            (
                "/api/v1/tasks/task-7/evidence-artifacts/" + "a" * 64,
                "GET",
            ),
        ]
        for path, method in allowed:
            self.assertTrue(_api_path_allowed(path, method), f"{method} {path}")
        blocked = [
            # write/other methods are never exposed
            ("/api/v1/sops", "POST"),
            ("/api/v1/sops", "PUT"),
            ("/api/v1/sops", "DELETE"),
            ("/api/v1/sops", "PATCH"),
            ("/api/v1/sops/timeline-change/versions/1", "POST"),
            ("/api/v1/tasks/task-7/sop", "POST"),
            ("/api/v1/tasks/task-7/evidence-bundles", "POST"),
            ("/api/v1/tasks/task-7/sop", "DELETE"),
            # extra/trailing/duplicate segments
            ("/api/v1/sops/", "GET"),
            ("/api/v1/sops/timeline-change", "GET"),
            ("/api/v1/sops/timeline-change/versions", "GET"),
            ("/api/v1/sops/timeline-change/versions/1/extra", "GET"),
            ("/api/v1/tasks/task-7/sop/extra", "GET"),
            ("/api/v1/tasks/task-7/evidence-bundles/extra", "GET"),
            ("/api/v1/tasks/task-7/evidence-artifacts/", "GET"),
            ("/api/v1/tasks/task-7/evidence-artifacts/" + "A" * 64, "GET"),
            ("/api/v1/tasks/task-7/evidence-artifacts/" + "a" * 63, "GET"),
            (
                "/api/v1/tasks/task-7/evidence-artifacts/" + "a" * 64 + "/extra",
                "GET",
            ),
            (
                "/api/v1/tasks/task-7/evidence-artifacts/" + "a" * 64 + "?x=1",
                "GET",
            ),
            (
                "/api/v1/tasks/task-7/evidence-artifacts/%61" + "a" * 63,
                "GET",
            ),
            ("/api/v1/tasks/task-7/sop/", "GET"),
            ("/api/v1/tasks//sop", "GET"),
            ("/api/v1/tasks/task-7/sops", "GET"),
            # coordinator ID rules: sopId lowercase slug <=63; version <=32; taskId safe
            ("/api/v1/sops/Timeline/versions/1", "GET"),
            ("/api/v1/sops/timeline_change/versions/1", "GET"),
            ("/api/v1/sops/timeline-change-/versions/1", "GET"),
            ("/api/v1/sops/timeline-change/versions/1:0", "GET"),
            ("/api/v1/sops/timeline-change/versions/" + "1" * 33, "GET"),
            ("/api/v1/sops/timeline-change/versions/1.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0", "GET"),
            ("/api/v1/tasks/-bad/sop", "GET"),
            ("/api/v1/tasks/" + "t" * 129 + "/sop", "GET"),
            # encoded/traversal forms
            ("/api/v1/tasks/task%2D7/sop", "GET"),
            ("/api/v1/tasks/task-7/sop%2Fextra", "GET"),
            ("/api/v1/tasks/../sop", "GET"),
            ("/api/v1/sops/timeline-change/versions/1%2F0", "GET"),
            ("/api/v1/sops/timeline-change/versions/%2e%2e", "GET"),
            # query allowlists: unknown/duplicate/blank-field keys rejected
            ("/api/v1/sops?x=1", "GET"),
            ("/api/v1/sops/timeline-change/versions/1?x=1", "GET"),
            ("/api/v1/tasks/task-7/sop?other=1", "GET"),
            ("/api/v1/tasks/task-7/sop?runId=a&runId=b", "GET"),
            ("/api/v1/tasks/task-7/sop?runId=a&other=1", "GET"),
            ("/api/v1/tasks/task-7/evidence-bundles?limit=10&foo=1", "GET"),
            ("/api/v1/tasks/task-7/evidence-bundles?runId=a&runId=b", "GET"),
            ("/api/v1/tasks/task-7/evidence-bundles?limit=1&limit=2", "GET"),
            ("/api/v1/tasks/task-7/evidence-bundles?&limit=1", "GET"),
            ("/api/v1/tasks/task-7/sop?runId=a;b", "GET"),
        ]
        for path, method in blocked:
            self.assertFalse(_api_path_allowed(path, method), f"{method} {path}")
        # Existing routes/behaviors remain unchanged.
        for path, method in (
            ("/api/v1/tasks", "GET"),
            ("/api/v1/tasks", "POST"),
            ("/api/v1/tasks/task-1", "GET"),
            ("/api/v1/tasks/task-1/context-manifests", "GET"),
            ("/api/v1/tasks/task-1/goals", "POST"),
            ("/api/v1/scenario-packs", "GET"),
            ("/api/v1/projects/P9/overview", "GET"),
        ):
            self.assertTrue(_api_path_allowed(path, method), f"{method} {path}")
        self.assertFalse(_api_path_allowed("/api/v1/tasks/task-1/goals", "GET"))
        self.assertFalse(_api_path_allowed("/api/v1/runs/run-1/approvals", "POST"))

    def test_stage2_static_contract(self):
        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        main_js = console_source()
        sop_js = (console_dir / "core/sop.js").read_text()
        format_js = (console_dir / "core/format.js").read_text()
        tasks_js = (console_dir / "core/tasks.js").read_text()
        app_js = classic_source()
        i18n = i18n_source()
        css = console_css_source()
        server_py = web_server_source()
        sw_js = (web_dir / "sw.js").read_text()
        readme = (web_dir / "README.md").read_text()

        # Module wiring/precache and proxy routes.
        self.assertIn('from "../core/sop.js"', main_js)
        self.assertIn('"/console/core/sop.js"', server_py)
        self.assertIn('"/console/core/sop.js"', sw_js)
        for token in (
            "_SOP_ID_RE",
            "_SOP_VERSION_RE",
            "_TASK_ID_RE",
            "_EVIDENCE_CONTENT_REF_RE",
            "_stage2_query_allowed",
            "_is_stage2_route",
            "evidence-bundles",
        ):
            self.assertIn(token, server_py, token)

        # Read-only workspace panels: SOP progress + evidence/acceptance.
        for token in (
            'id: "consoleWorkspacePanels"',
            "renderSopPanel",
            "renderEvidencePanel",
            "renderWorkspacePanels",
            "loadWorkspacePanels",
            "fetchSopProjection",
            "fetchEvidenceBundles",
            "/v1/tasks/${encodeURIComponent(taskId)}/sop",
            "/v1/tasks/${encodeURIComponent(taskId)}/evidence-bundles",
            "consoleSopPanel",
            "consoleSopTitle",
            "consoleSopSourceBadge",
            "consoleSopStateBadge",
            "consoleSopCurrentStage",
            "consoleSopStages",
            "consoleSopGates",
            "consoleSopEvidenceRefs",
            "consoleSopActions",
            "consoleSopActionsNote",
            "consoleSopDegraded",
            "consoleSopRetry",
            "consoleSopError",
            "consoleSopStale",
            "consoleEvidencePanel",
            "consoleEvidenceLatest",
            "consoleEvidenceEligibility",
            "consoleEvidenceAssertions",
            "consoleEvidenceAssertionCounts",
            "consoleEvidenceUnresolved",
            "consoleEvidenceMissing",
            "consoleEvidenceEmpty",
            "consoleEvidenceRetry",
            "consoleEvidenceError",
            "consoleEvidenceStale",
            "data-sop-panel",
            "data-sop-state",
            "data-sop-profile",
            "data-sop-degraded",
            "data-stage-id",
            "data-stage-state",
            "data-gate-id",
            "data-gate-status",
            "data-assertion-id",
            "data-assertion-status",
            "data-assertion-group",
            "data-evidence-eligible",
            "data-evidence-bundle-count",
            "data-sop-action",
            "data-evidence-digest",
            "ac-evidence-content-link",
            "data-assertion-content-ref",
            "data-bundle-content-ref",
            "/evidence-artifacts/",
        ):
            self.assertIn(token, main_js, token)
        # Allowed actions are advisory text only: the SOP actions list never
        # creates buttons/forms, and the only write-like affordances are retries.
        self.assertIn("retry-sop", main_js)
        self.assertIn("retry-evidence", main_js)
        self.assertNotIn('data-action": "start-run"', main_js)
        self.assertNotIn('data-action": "record-evidence"', main_js)
        # No raw artifact bytes/manifests/previews are rendered from Q10.
        for forbidden in ("artifactRef", "bundleRef", "rawArtifact", "manifestBytes"):
            self.assertNotIn(forbidden, main_js, forbidden)
        # No hardcoded SOP stage names/IDs or percentage/ETA fabrication.
        self.assertNotIn("S00", main_js)
        self.assertNotIn("S80", main_js)
        self.assertNotIn("S00", sop_js)
        self.assertNotIn("S80", sop_js)
        self.assertNotIn("Goal & plan", main_js)
        self.assertNotIn("Task done", main_js)
        for word in ("percent", "eta"):
            self.assertNotIn(f"data-{word}", main_js, word)

        # Truthful state mapping: UNVERIFIED/NOT_OBSERVABLE/NOT_STARTED/
        # UNKNOWN never get done tone; zero/negative not forced.
        self.assertIn("UNVERIFIED: 'warning'", sop_js.replace('"', "'"))
        self.assertIn("NOT_OBSERVABLE: 'idle'", sop_js.replace('"', "'"))
        self.assertIn("NOT_STARTED: 'idle'", sop_js.replace('"', "'"))
        self.assertIn("[UNKNOWN_STATE]: 'warning'", sop_js.replace('"', "'"))
        self.assertIn("acceptanceEligible: item.acceptanceEligible === true", sop_js)
        self.assertIn("normalizeSopProjection", sop_js)
        self.assertIn("normalizeEvidenceBundles", sop_js)
        # i18n zh/en coverage for the new panels + explicit legacy copy.
        for key in (
            "sopTitle",
            "sopStageUnverified",
            "sopDegradedLegacy",
            "sopDegradedUnsupported",
            "sopGateUnknown",
            "sopStateLegacyUnavailable",
            "evidenceTitle",
            "evidenceEmpty",
            "evidenceEligible",
            "evidenceNotEligible",
            "evidenceAssertionUnknown",
            "evidenceTruncated",
            "sopTruncated",
        ):
            self.assertGreaterEqual(i18n.count(f'"{key}":'), 2, key)
        self.assertIn("SOP 进度不可用（旧版任务）", i18n)
        self.assertIn("No evidence bundles for this task yet.", i18n)
        self.assertIn(".ac-stage2-panel", css)
        self.assertIn(".ac-workspace-panels", css)
        self.assertIn(".ac-stage2-current-card .ac-row-id", css)
        self.assertIn('.ac-sop-stage[data-tone="warning"]', css)
        self.assertIn(".ac-evidence-value", css)

        # TaskSummary list N+1 removal.
        self.assertIn("instructionPreview", format_js)
        self.assertIn('source: "preview"', format_js)
        self.assertIn("instructionPreview", tasks_js)
        self.assertIn('quickTitle === "preview"', tasks_js)
        self.assertIn("data-pending-count", main_js)
        self.assertIn("data-pending-executable", main_js)
        self.assertIn("Stage 2 TaskSummary.pendingApprovalCount", app_js)
        self.assertIn("pendingApprovalExecutable: executable", app_js)
        # Stage 2 review fixes (task-132): content signatures/focus retry keys,
        # localized advisory actions, unknown eligibility, contract-title note.
        for token in (
            "sopContentSignature",
            "evidenceContentSignature",
            "panelRenderSignature",
            "panelsRenderKey",
            "updatePanelVolatileInPlace",
            "capturePanelsSnapshot",
            "restorePanelsSnapshot",
            "data-focus-key",
            "data-sop-action-state",
            "consoleSopTitleNote",
            "sopHasContractCjkTitles",
            "evidenceEligibleAttr",
            "evidenceEligibilityLabelKey",
            "evidenceEligibilityTone",
        ):
            self.assertIn(token, main_js, token)
        self.assertNotIn('action.available ? "available" : "unavailable"', main_js)
        self.assertIn("sopContentSignature", sop_js)
        self.assertIn("evidenceContentSignature", sop_js)
        self.assertIn("evidenceEligibilityState", sop_js)
        self.assertIn("hasCjkText", sop_js)
        self.assertIn("sopHasContractCjkTitles", sop_js)
        for key in (
            "sopActorUser",
            "sopActionAvailable",
            "sopActionUnavailable",
            "sopTitleContractNote",
        ):
            self.assertGreaterEqual(i18n.count(f'"{key}":'), 2, key)

        # README documents the Stage 2 behavior/limits.
        for token in (
            "Stage 2",
            "SOP progress",
            "evidence bundles",
            "instructionPreview",
            "pendingApprovalCount",
            "Q9",
            "Q10",
            "UNVERIFIED",
            "LEGACY_UNAVAILABLE",
            "UNSUPPORTED_SOP_REF",
            "read-only",
        ):
            self.assertIn(token, readme, token)

    def test_stage2_review_fixes_static(self):
        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        main_js = console_source()
        sop_js = (console_dir / "core/sop.js").read_text()
        i18n = i18n_source()
        css = console_css_source()
        readme = (web_dir / "README.md").read_text()

        # P1: unchanged panels skip DOM replacement; volatile fields are
        # excluded from signatures and updated in place; rebuilds restore focus,
        # selection and scroll via data-focus-key; error/stale panels survive
        # refresh retries so Retry focus is not dropped.
        self.assertIn("panelState.panelsRenderKey === signature", main_js)
        self.assertIn("retryingError", main_js)
        self.assertIn("error: previous || retryingError ? panelState.sop.error", main_js)
        self.assertIn("error: previous || retryingError ? panelState.evidence.error", main_js)
        self.assertIn("data-evaluated-at", main_js)
        self.assertIn("data-facts-cursor", main_js)
        self.assertIn('"data-focus-key": "sop-panel"', main_js)
        self.assertIn('"data-focus-key": "evidence-panel"', main_js)
        for focus_key in (
            "sop-retry",
            "sop-retry-inline",
            "evidence-retry",
            "evidence-retry-inline",
            "current-stage",
            "current-stage:title",
        ):
            self.assertIn(f'"{focus_key}"', main_js, focus_key)
        self.assertIn('"data-focus-key": stage.stageId', main_js)
        self.assertIn(":title`", main_js)
        self.assertIn(":expected`", main_js)
        self.assertIn(":actual`", main_js)
        self.assertIn("restorePanelsSnapshot(container, snapshot)", main_js)
        self.assertIn("window.scrollTo(0, snapshot.scrollY)", main_js)
        self.assertIn("sel.addRange(range)", main_js)
        for field in ("evaluatedAt", "factsCursor", "taskRev"):
            # Excluded from the SOP signature object.
            sig_block = sop_js[sop_js.index("export function sopContentSignature") : sop_js.index("export function evidenceContentSignature")]
            self.assertNotIn(field, sig_block, field)
        # P2: advisory action actor/state are localized (raw data-* kept).
        self.assertIn("data-sop-action-state", main_js)
        self.assertIn('action.actor === "USER" ? t("sopActorUser")', main_js)
        self.assertIn('t("sopActionAvailable")', main_js)
        self.assertIn('t("sopActionUnavailable")', main_js)
        self.assertEqual(i18n.count('"sopActorUser":'), 2)
        self.assertEqual(i18n.count('"sopActionAvailable":'), 2)
        self.assertEqual(i18n.count('"sopActionUnavailable":'), 2)
        # P2: unknown eligibility uses Unknown copy/elegibility attr, never the
        # known-not-eligible label for acceptanceEligibleKnown:false.
        self.assertIn("evidenceEligibilityLabelKey(latest)", main_js)
        self.assertIn("evidenceEligibilityTone(latest)", main_js)
        self.assertIn("evidenceEligibleAttr(latest)", main_js)
        self.assertIn("acceptanceEligibleKnown === false", sop_js)
        self.assertIn('return "unknown"', sop_js)
        self.assertIn("evidenceEligibilityUnknown", i18n)
        # P2: stage titles stay contract data; en note explains this and no
        # stage names are hardcoded.
        self.assertIn('id: "consoleSopTitleNote"', main_js)
        self.assertIn('"data-sop-contract-titles": "true"', main_js)
        self.assertIn('locale === "en" && sopHasContractCjkTitles(data)', main_js)
        self.assertIn("sopTitleContractNote", i18n)
        self.assertNotIn("Implement", main_js)
        self.assertNotIn("S00", main_js)
        # P2: Review pending-row auto-discovery is documented; no new API
        # assumptions/pendingApprovalIds synthesis.
        self.assertIn("auto-discovery", readme.lower())
        self.assertIn("?view=tasks", readme)
        self.assertIn("?view=needs", readme)
        self.assertIn("data-approval-id", main_js)
        # README documents review fixes + deferrals/limits.
        for token in (
            "Stage 2 review fixes",
            "sopContentSignature",
            "evaluatedAt",
            "data-focus-key",
            "acceptanceEligibleKnown:false",
            "contract data",
            "sopTitleContractNote",
            "pendingApprovalIds",
            "Q10 additive",
            "FINAL",
            "CONFLICT",
        ):
            self.assertIn(token, readme, token)
