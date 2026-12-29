"""Decision ui for WebClientTests."""

import re
import shutil
import subprocess
import unittest

from .sources import (
    TEST_DIR,
    WEB_DIR,
    console_css_source,
    console_source,
    function_source,
    i18n_source,
    workbench_source,
    web_server_source,
)


class DecisionUiCases:
    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_stage8_behavior_and_static_contract(self):
        script = TEST_DIR / "stage8_behavior.mjs"
        result = subprocess.run(
            ["node", str(script)], capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("Stage 8 behaviour checks passed", result.stdout)

        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        main_js = console_source()
        css = console_css_source()
        i18n = i18n_source()
        defaultview_js = (console_dir / "core" / "defaultview.js").read_text()
        server_py = web_server_source()
        sw_js = (web_dir / "sw.js").read_text()
        readme = (web_dir / "README.md").read_text()

        # ---------------- Pure defaults module wired/routed/precached
        self.assertIn('"/console/core/defaultview.js": (', server_py)
        self.assertIn('"/console/core/defaultview.js",', sw_js)
        self.assertIn("export function humanCountdownParts", defaultview_js)
        self.assertIn("export function partitionApprovalChoices", defaultview_js)
        self.assertIn("export function approvalDefaultHeading", defaultview_js)
        self.assertIn("export function changeSummaryParts", defaultview_js)
        self.assertIn("export function defaultBlockedReasonKey", defaultview_js)
        self.assertIn("export function overviewHeroStatusKey", defaultview_js)
        self.assertIn("export function overviewNextStepKey", defaultview_js)
        self.assertNotIn("localStorage", defaultview_js)
        self.assertNotIn("document.", defaultview_js)

        # ---------------- Approvals decision card structure (8A)
        for token in (
            "function renderWorkbenchApprovals(task)",
            'id: "consoleApprovalCardHead"',
            'id: "consoleApprovalDetailTitle"',
            'id: "consoleApprovalStatus"',
            'id: "consoleApprovalCountdown"',
            'id: "consoleApprovalChangeSummary"',
            'id: "consoleApprovalWho"',
            'id: "consoleApprovalQuorum"',
            'id: "consoleApprovalBlockedReason"',
            'id: "consoleApprovalOutcome"',
            'id: "consoleApprovalLatestDecision"',
            'id: "consoleApprovalAdvisory"',
            'id: "consoleApprovalActions"',
            'id: "consoleApprovalOtherChoices"',
            'id: "consoleApprovalOtherChoicesSummary"',
            'id: "consoleReviewChangesToggle"',
            'id: "consoleReviewChanges"',
            'id: "consoleApprovalPreviewDetails"',
            'id: "consoleApprovalPreviewSummary"',
            'id: "consoleReviewNoteDetails"',
            'id: "consoleApprovalDetails"',
            'id: "consoleApprovalTechnicalDetails"',
            'id: "consoleApprovalDecisionsDetails"',
            'id: "consoleApprovalDecisionsSummary"',
            'id: "consoleApprovalList"',
            'id: "consoleApprovalPreflight"',
            'id: "consoleTechnicalJson"',
            'id: "consoleTechnicalCopy"',
            'id: "consoleApprovalsEmpty"',
            'id: "consoleApprovalsEmptyTasks"',
            "approvalDefaultHeading(gov)",
            "changeSummaryParts(previewInfo)",
            "partitionApprovalChoices(serverChoices, gov.kind, { canDecide: gov.canDecide })",
            "approvalDefaultChoiceButton(choice, { gov, activeDecision })",
            "approverPositionKey(gov, { actor: state.actor, creator: gov.creator })",
            "defaultBlockedReasonKey(gov)",
            "renderApprovalTechnicalDetails(task, raw, gov)",
            "renderApprovalReviewNoteSection(raw, gov, task)",
            "renderApprovalPreviewSection(raw)",
            '"data-wb-disclosure": "review-changes"',
            '"data-wb-disclosure": "approval-details"',
            '"data-wb-disclosure": "technical-details"',
            '"data-wb-disclosure": "decisions"',
            "hidden: !reviewChangesOpen",
        ):
            self.assertIn(token, main_js, token)
        # Review changes is an on-demand region in DOM (not absent/lazy), with
        # preview nested inside; the note disclosure is a sibling before it.
        rc_start = main_js.find("// --- Review changes on-demand region")
        rc_end = main_js.find("// --- Actions: primary", rc_start)
        self.assertGreater(rc_end, rc_start)
        rc_block = main_js[rc_start:rc_end]
        self.assertIn('id: "consoleApprovalPreviewDetails"', rc_block)
        self.assertIn("renderApprovalPreviewSection(raw)", rc_block)
        self.assertLess(main_js.find('id: "consoleReviewNoteDetails"'), main_js.find("detailBox.append(reviewChangesRegion);"))
        # "Other choices" is a native disclosure inside the choices group; FINAL
        # RETURN is direct secondary via partitionApprovalChoices; all server
        # choices remain reachable; no server choice is invented.
        self.assertIn("if (plan.other.length) {", main_js)
        self.assertIn('for (const choice of plan.primary)', main_js)
        self.assertIn('for (const choice of plan.secondary)', main_js)
        self.assertIn("plan.other.map((choice) => approvalDefaultChoiceButton", main_js)
        self.assertNotIn("for (const rawChoice of serverChoices)", main_js)
        # Default-closed disclosures keep technical/raw data only inside them.
        self.assertIn('className: "ac8-tech-json", id: "consoleTechnicalJson"', main_js)
        for token in ('"wbTechApprovalId"', '"wbTechKindRaw"', '"wbTechStateRaw"', '"wbTechRun"', '"wbTechEpoch"', '"wbTechNode"', '"wbTechTruncated"', '"wbTechSchema"', '"wbTechFlags"'):
            self.assertIn(token, main_js, token)
        # Default-layer feedback stays outside disclosures and decisions auto-open
        # after a successful server-confirmed decision.
        self.assertIn('id: "consoleDecisionError"', main_js)
        self.assertIn('id: "consoleDecisionNotice"', main_js)
        self.assertIn('id: "consoleDecisionStatus"', main_js)
        self.assertIn('getWorkbench().disclosures[`${approvalId}:decisions`] = true;', main_js)
        self.assertIn('if (action === "toggle-review-changes") {', main_js)
        self.assertIn('if (next && wb.disclosures[`${id}:preview`] === undefined) {', main_js)
        # Empty state is a single human message + Next step (no technical detail).
        self.assertIn("wbApprovalsEmptyHuman", main_js)
        # Technical details give all raw metadata back (audit parity), including
        # full digest and preview flags; default layer never renders them.
        self.assertIn('add("wbTechBoundDigest", gov.boundDigest || "—"', main_js)
        self.assertIn('add("wbTechApprovalId", gov.approvalId', main_js)
        self.assertIn("binary", main_js)
        self.assertIn("outsideAllow", main_js)
        self.assertIn('id: "consoleTechnicalPreviewFlags"', main_js)
        # Gate 8 P1/P2: visible consequence sentence; FINAL RETURN confirm is
        # kind-specific (no veto/quorum) while CANCEL keeps veto/quorum;
        # human header (scenario name), raw title/instructionRef in tech;
        # mobile sheet restores its real opener; 44px topbar links.
        for token in (
            'id: "consoleApprovalConsequence"',
            "wbDefaultConsequenceCorrection", "wbDefaultConsequenceFinal",
            "wbDefaultConsequenceCorrection", "data-consequence",
            'confirmReturnTitle', "confirmReturnConsequence1", "finalReturn = kind === \"FINAL\" && choice === \"RETURN\"",
            "scenarioNameForHeader", 'id: "consoleWorkspaceTitle"', '"data-raw-title": titleInfo.title || ""',
            "wbTechTaskTitle", "wbTechInstructionRef",
            "openerEl: elm", "openerEl: document.activeElement",
            "consoleReviewChangesToggle",
        ):
            self.assertIn(token, main_js, token)
        self.assertIn(".ac-topbar-link {", css)
        self.assertIn("min-width: var(--ac-touch); justify-content: center;", css)
        self.assertIn('"confirmReturnTitle": "Send back for revision?"', i18n)
        self.assertIn('"wbDefaultConsequenceCorrection": "Approving records your vote;', i18n)
        self.assertIn('"wbDefaultConsequenceFinal": "Accepting records your vote', i18n)
        # 7B request bodies and veto semantics untouched by the 8A rewrite.
        self.assertIn("decisionRequestBody(approval, choice, reasonNormalized.text, annotationPlan.annotations)", main_js)
        self.assertIn('reason: (values && values.reason) || "",', main_js)
        self.assertIn('control: "consoleConfirmReason"', main_js)
        self.assertIn('counter: "consoleConfirmReasonCount"', main_js)
        self.assertIn("toggle-review-changes", main_js)

        # ---------------- Chrome / profile menu / deep-link / Overview hero
        for token in (
            'id: "consoleTopbarBrand"', 'id: "consoleTopbarNav"', 'id: "consoleTopbarTasks"', 'id: "consoleTopbarNeeds"', 'id: "consoleNeedsCount"',
            'id: "consoleProfileMenu"', 'id: "consoleProfileMenuButton"', 'id: "consoleProfileMenuPanel"',
            'id: "consoleMenuAdvanced"', 'id: "consoleLegacyLink"', 'id: "consoleLegacyCardsToggle"',
            'id: "consoleHelpButton"', 'id: "consoleCommandButton"', 'id: "consoleMenuSettings"', 'id: "consoleMenuAbout"',
            'id: "consoleDeepLinkNotice"', 'id: "consoleDeepLinkDismiss"', "state.deepLinkNoticeDismissed = true;",
            "document.addEventListener(\"click\", (event) => {", 'wbFocusNode("consoleProfileMenuButton")',
            'id: "consoleOpenNeedsDock"',
            "newTaskButton.hidden = !listOnly;",
            "sidebar.hidden = Boolean(state.workspace || state.createMode);",
            'id: "consoleOverviewHero"', 'id: "consoleOverviewCurrent"', 'id: "consoleOverviewWaiting"', 'id: "consoleOverviewNext"',
            'id: "consoleOverviewCountdown"', 'id: "consoleOverviewPrimary"', 'id: "consoleOverviewPrimaryAction"', 'id: "consoleOverviewAdvisory"',
            'id: "consoleOverviewProgressDetails"', 'id: "consoleOverviewEvidenceDetails"', 'id: "consoleOverviewTechnicalDetails"',
            'id: "consoleOverviewSopCard"', 'id: "consoleOverviewEvidenceCard"', 'id: "consoleOverviewTechnicalJson"',
            "const statusKey = overviewHeroStatusKey({",
            "blockedCode: insight.blockedCode || \"\",",
            "overviewNextStepKey(statusKey)",
            "insight.pendingApprovals.length > 1 ? t(\"wbOverviewPrimaryReviewPlural\") : t(\"wbOverviewPrimaryReview\")",
            "summary.textContent = t(\"wbHandoffTitle\");",
        ):
            self.assertIn(token, main_js, token)
        self.assertNotIn('id: "consoleOverviewCards"', main_js)
        self.assertNotIn('id: "consoleOverviewDerivedNote"', main_js)
        # Default chrome/header must not carry legacy/dev/project blocks: the
        # visible workspace header is title + Back; old meta nodes are hidden.
        self.assertIn("badges.hidden = true;", main_js)
        self.assertIn("approvalWrap.hidden = true;", main_js)
        self.assertIn("meta.hidden = true;", main_js)
        # Stage 8 P1: overlay focus return must skip hidden menu openers and use
        # the visible fallback (profile menu trigger); palette/shortcuts opened
        # from the profile menu return there on Esc.
        ui_js = (console_dir / "core" / "ui.js").read_text()
        self.assertIn("function focusableTarget(target)", ui_js)
        self.assertIn("!focusableTarget(target)", ui_js)
        self.assertIn('fallbackFocus: "consoleProfileMenuButton",', main_js)
        self.assertIn("s4.shortcuts.returnFocus = document.activeElement || byId(\"consoleProfileMenuButton\");", main_js)
        # Axe: the visible workspace region is the single main landmark while
        # #consoleMain is display:none in workspace; brand/profile names match
        # their visible text (no mismatched aria-label).
        self.assertIn('role: "main",\n      tabindex: "-1",\n      "aria-label": t("workspaceLabelAria"),', main_js)
        self.assertNotIn('"aria-label": t("menuWorkspace")', main_js)
        self.assertNotIn('"aria-label": `${t("brand")} — ${t("navTasks")}`', main_js)
        self.assertIn('className: "ac-topbar-brand-gap"', main_js)
        self.assertIn(".ac-workspace-badges[hidden], .ac-workspace-meta[hidden]", css)
        self.assertIn("body.console-workspace:not(.console-legacy-cards) #legacyShell", css)
        # Profile menu content cannot show while closed.
        self.assertIn(".ac-profile-menu:not([open]) > .ac-profile-panel { display: none !important; }", css)
        # Mobile: F7 prev/next, F7 hint, split switch and narrow hint not rendered.
        self.assertIn("if (!narrow) {", main_js)
        self.assertIn('id: "consoleDiffF7Hint"', main_js)
        self.assertNotIn("consoleDiffNarrowHint", main_js)
        tb = function_source(main_js, "renderReviewDiffToolbar")
        self.assertIn("const narrow = reviewIsNarrow();", tb)
        self.assertIn("if (!narrow) {", tb)
        self.assertIn('id: "consoleDiffF7Hint"', tb)
        self.assertNotIn('id: "consoleDiffModeSplit"', tb.split("if (!narrow) {")[0])
        self.assertNotIn("consoleDiffNarrowHint", tb)

        # ---------------- Copy/i18n: human countdown + choice labels + P2
        split_at = i18n.find("\n  zh: {")
        en_part, zh_part = i18n[:split_at], i18n[split_at:]
        for key in ("wbDefaultAdvisory", "wbDeadlineLtMin", "wbDeadlineMin", "wbDeadlineHour", "wbDefaultQuorum", "wbDefaultQuorumOne",
                    "wbDefaultOutcome", "wbDefaultLatestDecision", "wbDefaultBlockedDecided", "wbDefaultBlockedExpired", "wbDefaultBlockedSelf",
                    "wbDefaultBlockedAlready", "wbDefaultBlockedNotExecutable", "wbDefaultBlockedNotEligible", "wbDefaultWhoCorrection",
                    "wbDefaultWhoFinal", "wbDefaultWhoApprover", "wbDefaultStatusCorrectionWaiting", "wbDefaultStatusFinalWaiting",
                    "wbDefaultStatusHolding", "wbDefaultStatusRunning", "wbDefaultStatusDone", "wbDefaultNextReview", "wbDefaultNextWait",
                    "wbDefaultNextDone", "wbDefaultNextReviseGoal", "wbDefaultApprovalDetails", "wbDefaultTechnicalDetails", "wbDefaultDecisions",
                    "wbDefaultReviewChanges", "wbDefaultOtherChoices", "wbDefaultProgressHistory", "wbDefaultEvidenceSop",
                    "wbTechApprovalId", "wbTechKindRaw", "wbTechStateRaw", "wbTechBoundDigest", "wbTechTruncated", "wbTechSchema",
                    "wbChoiceCancelBase", "wbChoiceReturnBase", "wbChoiceReplanBase", "wbChoiceRequestRevisionBase"):
            self.assertIn(f'"{key}":', en_part, key)
            self.assertIn(f'"{key}":', zh_part, key)
        for key, en_value in (
            ("wbChoiceCorrect", "Approve correction"), ("wbChoiceAccept", "Accept result"),
            ("wbChoiceReturn", "Send back for revision"), ("wbChoiceReplan", "Ask for a new plan"),
            ("wbChoiceRequestRevision", "Request a revision"), ("wbChoiceCancel", "Cancel task (veto)"),
        ):
            m = re.search(rf'"{key}":\s*"([^"]*)"', en_part)
            self.assertIsNotNone(m, key)
            self.assertEqual(m.group(1), en_value)
        self.assertIn('"confirmVetoTitle": "{choiceBase} as a veto?"', en_part)
        self.assertIn('"confirmVerbRecord": "Confirm"', en_part)
        self.assertIn("choiceBase", main_js)
        # Human countdown contract: one format, no seconds; both locales.
        self.assertIn('"wbDeadlineLtMin": "Expires in <1 min"', en_part)
        self.assertIn('"wbDeadlineLtMin": "不到 1 分钟"', zh_part)
        self.assertIn('"wbDeadlineMin": "Expires in ~{count} min"', en_part)
        self.assertIn('"wbDeadlineMin": "约 {count} 分钟后过期"', zh_part)
        self.assertIn('"wbDefaultAdvisory": "Preview and reviewer guidance are advisory; the server decides."', en_part)
        # P2 honest copy: session-only notes vs batch-as-reason persisted/audit/
        # untrusted guidance; no stale A3/no-reason copy.
        self.assertIn("Session draft — not saved yet.", en_part)
        self.assertIn("saved as structured annotations", en_part)
        self.assertIn("visible to other approvers", en_part)
        self.assertIn("stored with the decision (approval history/audit export)", en_part)
        self.assertIn("untrusted guidance", en_part)
        self.assertNotIn("Stage 5B deferred", en_part)
        self.assertIn("Stage 5B", readme)
        for stale in ("submits decisions without a reason", "not enabled yet", "A3 reason visibility/delivery is not enabled", "not attached to approval decisions", "submitted without a reason"):
            self.assertNotIn(stale, en_part, stale)
            self.assertNotIn(stale, zh_part, stale)
        self.assertIn('"wbHandoffTitle": "Run handoff"', en_part)
        self.assertNotIn('"wbHandoffTitle": "Run handoff (advisory)"', en_part)
        # 7A review-note/batch copy is in disclosures (not default visible).
        self.assertIn("reviewNoteHonest", i18n)
        self.assertIn("reviewCommentSessionOnly", i18n)

        # ---------------- CSS for 8A/8C (default card, mobile, density)
        for token in (
            ".ac8-decision", ".ac8-card-head", ".ac8-summary", ".ac8-who", ".ac8-card-actions",
            ".ac8-other-choices", ".ac8-advisory", ".ac8-review-changes", ".ac8-empty",
            ".ac8-hero", ".ac-profile-menu", ".ac-profile-menu-button", ".ac-profile-panel",
            ".ac-deeplink-notice", ".ac8-tech-json", ".ac8-queue",
        ):
            self.assertIn(token, css, token)

        # ---------------- README / tests
        self.assertTrue((web_dir / "tests" / "stage8_behavior.mjs").exists())
        for token in (
            "### Stage 8: Approver default view redesign", "stage8_behavior.mjs",
            "test_stage8_behavior_and_static_contract", "stage8_behavior.mjs", "node quality/ui/run_stage8_checks.mjs",
            "consoleApprovalStatus", "consoleReviewChanges", "consoleApprovalOtherChoices",
            "consoleApprovalTechnicalDetails", "consoleApprovalDecisionsDetails", "consoleOverviewHero",
            "consoleProfileMenu", "consoleDeepLinkNotice", "wbDeadlineLtMin", "Approve correction",
            "Cancel task (veto)", "not saved as structured annotations", "stored with the decision",
            "Stage 5B", "Stage 8", "Approvals", "Overview",
        ):
            self.assertIn(token, readme, token)
        self.assertNotIn("Approvals default collapsed (reviewA1, 1440) | 1487", readme)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_stage15_behavior_and_static_contract(self):
        script = TEST_DIR / "stage15_behavior.mjs"
        result = subprocess.run(
            ["node", str(script)], capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("Stage 15 behaviour checks passed", result.stdout)

        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        main_js = console_source()
        review_js = (console_dir / "core" / "review.js").read_text()
        workbench_js = workbench_source()
        i18n = i18n_source()
        css = console_css_source()
        readme = (web_dir / "README.md").read_text()

        # ---------------- Pure annotation mapping/canonical/view model
        for token in (
            "export const REVIEW_ANNOTATION_MAX_COUNT = 20;",
            "export const REVIEW_ANNOTATION_TOTAL_MAX_BYTES = 16384;",
            "export function annotationHunkLocator(",
            "export function annotationPathIsValid(",
            "export function canonicalAnnotationBytes(",
            "export function annotationsFromReviewComments(",
            "export function persistedAnnotationAnchor(",
            "export function persistedAnnotationEntries(",
            "export function clearSubmittedReviewComments(",
            "all selected rows old-only",
            "mixed selections use the new-side range",
        ):
            self.assertIn(token, review_js, token)
        # Pure module remains DOM/network/storage-free (same as 7A guard).
        for forbidden in ("document.", "window.", "fetch(", "localStorage", "sessionStorage", "XMLHttpRequest", "bridge."):
            self.assertNotIn(forbidden, review_js, forbidden)

        # ---------------- Workbench: body parity + persisted annotations pass-through
        self.assertIn('export function decisionRequestBody(approval, choice, reason = "", annotations = null)', workbench_js)
        self.assertIn("export function normalizeDecisionAnnotations(raw)", workbench_js)
        self.assertIn("annotations: normalizeDecisionAnnotations(item.annotations),", workbench_js)
        self.assertIn("annotations: [],", workbench_js)
        self.assertIn("if (list.length) body.annotations = list;", workbench_js)
        # Empty annotations keep the exact legacy 4/5-field body (no field).
        self.assertIn("if (normalized.text) body.reason = normalized.text;", workbench_js)
        self.assertIn("const body = { ...base };", workbench_js)
        self.assertIn("if (normalized.text) body.reason = normalized.text;", workbench_js)

        # ---------------- main.js wiring
        for token in (
            "annotationsFromReviewComments",
            "clearSubmittedReviewComments",
            "function reviewDecisionAnnotationsFor(task, approval)",
            "function reviewAnnotationError(error)",
            "const annotationPlan = reviewDecisionAnnotationsFor(task, approval);",
            "if (!annotationPlan || annotationPlan.ok === false) {",
            "decisionRequestBody(approval, choice, reasonNormalized.text, annotationPlan.annotations)",
            "clearSubmittedReviewComments(annotationPlan.memory, annotationPlan.commentIds);",
            "annotationPlan.memory.selection = null;",
            "reviewAnnotationError(annotationPlan)",
            "wbErrorAnnotationsTooLarge",
            "wbErrorAnnotationsAnchor",
            "persistedAnnotationEntries([decision])",
            "persistedAnnotationEntries(gov.decisions)",
            "function persistedAnnotationsBlock(entries,",
            "function persistedAnnotationRow(entry,",
            'id: "consoleReviewPersistedAnnotations"',
            'id: `consoleDecisionAnnotations-${decisionIndex}`',
            '"data-persisted-annotation": "true"',
            '"data-persisted-annotations": "true"',
            '"data-persisted-annotation-actor": "true"',
            '"data-persisted-annotation-anchor": "true"',
            '"data-persisted-annotation-body": "true"',
            '"data-has-annotations": decisionAnnotations.length ? "true" : "false"',
            '"data-anchor-missing": entry.anchorMissing ? "true" : "false"',
            "const persistedReviewEntries = persistedAnnotationEntries(gov.decisions);",
            "const hasPersistedAnnotations = gov.decisions.some(",
            "const decisionsOpen = Boolean(disclosures[`${gov.approvalId}:decisions`]) || hasPersistedAnnotations;",
            "wbPersistedAnnotationLineUnavailable",
            "wbPersistedAnnotationAnchorUnavailable",
            "wbPersistedAnnotationReadOnly",
        ):
            self.assertIn(token, main_js, token)
        # No optimistic annotations: only server decisions are read; no assignment
        # into decisions from session memory.
        self.assertNotIn("decision.annotations =", main_js)
        self.assertNotIn("annotations: annotationPlan", main_js)
        # Pending/failed decisions keep drafts: the submitted comments are removed
        # only after POST success + refresh, never in the error path.
        submit = function_source(main_js, "submitWorkbenchDecision")
        self.assertIn("const annotationPlan = reviewDecisionAnnotationsFor(task, approval);", submit)
        self.assertLess(
            submit.find("if (!annotationPlan || annotationPlan.ok === false)"),
            submit.find("const body = decisionRequestBody(approval, choice, reasonNormalized.text, annotationPlan.annotations)"),
        )
        self.assertLess(
            submit.find("await refreshWorkbenchAfterMutation({ approvalId });"),
            submit.find("clearSubmittedReviewComments(annotationPlan.memory, annotationPlan.commentIds);"),
        )
        self.assertIn("if (Array.isArray(annotationPlan.commentIds) && annotationPlan.commentIds.length)", submit)
        # The review changes region contains saved annotations before the preview
        # and history rows render saved annotations (not drafts).
        rc_start = main_js.find('id: "consoleReviewPersistedAnnotations"')
        rc_end = main_js.find('id: "consoleApprovalPreviewDetails"', rc_start)
        self.assertGreater(rc_end, rc_start)
        self.assertIn("persistedAnnotationsBlock(persistedReviewEntries", main_js)
        self.assertIn("const decisionAnnotations = persistedAnnotationEntries([decision]);", main_js)

        # ---------------- Honest copy: session draft vs saved-with-decision
        split_at = i18n.find("\n  zh: {")
        en_part, zh_part = i18n[:split_at], i18n[split_at:]
        new_keys = [
            "wbPersistedAnnotationsHeading", "wbPersistedAnnotationsReviewHeading",
            "wbPersistedAnnotationReadOnly", "wbPersistedAnnotationSideOld",
            "wbPersistedAnnotationSideNew", "wbPersistedAnnotationAnchorUnavailable",
            "wbPersistedAnnotationLineUnavailable", "wbErrorAnnotationsTooLarge",
            "wbErrorAnnotationsTooMany", "wbErrorAnnotationsBodyTooLong",
            "wbErrorAnnotationsAnchor",
        ]
        for key in new_keys:
            self.assertIn(f'"{key}":', en_part, key)
            self.assertIn(f'"{key}":', zh_part, key)
        for key in ("reviewCommentSessionOnly", "reviewCommentSaved", "reviewCommentSheetHint",
                    "reviewDiffSessionNote", "reviewBatchHonest", "reviewBatchNote",
                    "reviewBatchDecisionHint", "reviewBatchCommentsNote", "reviewNoteHonest",
                    "reviewBatchResolvedExcluded", "wbApprovalVetoDirectHint", "confirmDecisionReasonHint"):
            self.assertIn(f'"{key}":', en_part, key)
            self.assertIn(f'"{key}":', zh_part, key)
        for key in ("reviewCommentSessionOnly", "reviewCommentSheetHint", "reviewBatchHonest",
                    "reviewBatchNote", "reviewBatchDecisionHint", "reviewNoteHonest", "reviewDiffSessionNote"):
            en_val = re.search(rf'"{key}":\s*"([^"]*)"', en_part).group(1)
            zh_val = re.search(rf'"{key}":\s*"([^"]*)"', zh_part).group(1)
            self.assertIn("session", en_val.lower(), key)
            self.assertIn("saved", en_val.lower(), key)
            self.assertIn("其他审批人", zh_val, key)
            self.assertIn("保存", zh_val, key)
        en_note = re.search(r'"reviewNoteHonest":\s*"([^"]*)"', en_part).group(1)
        zh_note = re.search(r'"reviewNoteHonest":\s*"([^"]*)"', zh_part).group(1)
        for phrase in ("not saved until you record a decision", "visible to other approvers",
                       "session-only", "file-level", "resolved", "decision reason",
                       "untrusted guidance", "never changes permissions or approval authority"):
            self.assertIn(phrase, en_note, phrase)
        for phrase in ("记录决定前不会保存", "对其他审批人可见", "文件级", "已解决", "决策原因",
                       "不可信指导", "不会改变权限或审批权威"):
            self.assertIn(phrase, zh_note, phrase)
        en_draft = re.search(r'"reviewCommentSessionOnly":\s*"([^"]*)"', en_part).group(1)
        for phrase in ("Session draft — not saved yet", "saved as structured annotations", "visible to other approvers",
                       "Resolved comments", "file-level", "stay in this browser session only"):
            self.assertIn(phrase, en_draft, phrase)
        zh_draft = re.search(r'"reviewCommentSessionOnly":\s*"([^"]*)"', zh_part).group(1)
        for phrase in ("会话草稿——尚未保存", "结构化批注", "其他审批人可见", "已解决", "文件级", "仅保存在本浏览器会话中"):
            self.assertIn(phrase, zh_draft, phrase)
        en_saved = re.search(r'"reviewCommentSaved":\s*"([^"]*)"', en_part).group(1)
        self.assertIn("not saved to the decision yet", en_saved)
        self.assertIn("记录决定前尚未保存", re.search(r'"reviewCommentSaved":\s*"([^"]*)"', zh_part).group(1))
        # Old deferred claims removed from current strings.
        for stale in ("Stage 5B deferred", "Stage 5B) remain deferred", "Stage 5B structured persistence is still",
                      "Temporary note — kept in this browser session only", "not saved as an annotation."):
            self.assertNotIn(stale, en_part, stale)
            self.assertNotIn(stale, zh_part, stale)
        self.assertIn("structured annotations", en_part)

        # ---------------- CSS / README / test files
        for token in (
            ".ac-persisted-annotations {", ".ac-persisted-annotations-head {",
            ".ac-persisted-annotation {", ".ac-persisted-annotation-list {",
            ".ac-persisted-annotation-anchor {", ".ac-persisted-annotation-body {",
            "white-space: pre-wrap;", "overflow-wrap: anywhere;",
        ):
            self.assertIn(token, css, token)
        self.assertTrue((web_dir / "tests" / "stage15_behavior.mjs").exists())
        for token in (
            "### Stage 15: 5B structured annotation persistence v0\n",
            "stage15_behavior.mjs", "test_stage15_behavior_and_static_contract",
            "node clients/web/tests/stage15_behavior.mjs", "data-persisted-annotation",
            "consoleReviewPersistedAnnotations", "Saved annotations",
            "session drafts", "visible to other approvers",
            "annotationsFromReviewComments", "clearSubmittedReviewComments",
            "4-field** body", "5-field** body", "Stage 15",
        ):
            self.assertIn(token, readme, token)
        for stale in ("5B structured annotation persistence, 7C attention/",):
            self.assertNotIn(stale, readme, stale)
