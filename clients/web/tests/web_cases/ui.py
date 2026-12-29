"""Ui for WebClientTests."""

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
    web_server_source,
)


class UiCases:
    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_ui_behavior_script(self):
        script = TEST_DIR / "ui_behavior.mjs"
        result = subprocess.run(
            ["node", str(script)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("Stage 6A UI behaviour checks passed", result.stdout)

    def test_stage6a_static_contract(self):
        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        main_js = console_source()
        ui_js = (console_dir / "core" / "ui.js").read_text()
        control_js = (console_dir / "core" / "control.js").read_text()
        i18n = i18n_source()
        css = console_css_source()
        server_py = web_server_source()
        sw_js = (web_dir / "sw.js").read_text()
        readme = (web_dir / "README.md").read_text()

        # New shared primitive module is routed/precached/imported; cache stays v4.
        self.assertIn('"/console/core/ui.js"', server_py)
        self.assertIn('"/console/core/ui.js"', sw_js)
        self.assertRegex(sw_js, r"const CACHE_NAME = .*v4")
        self.assertNotIn("ac-web-shell-v4", sw_js)
        self.assertIn('from "./core/ui.js"', main_js)
        self.assertTrue((web_dir / "tests" / "ui_behavior.mjs").exists())
        for token in (
            "export const TAB_IDS = Object.freeze([\"overview\", \"approvals\", \"evidence\", \"goal\"]);",
            "export function normalizeTab",
            "export function resolveInitialTab",
            "export function tabUrlValue",
            "export function nextTabKey",
            "export function tabsDomState",
            "export function buttonClasses",
            "export function fieldIds",
            "export function fieldDescribedBy",
            "export function fieldState",
            "export function noticeModel",
            "export function uiButton",
            "export function uiField",
            "export function uiStateView",
            "export function uiNotice",
            "export function validateConfirmInput",
            "export function normalizeConfirmOptions",
            "export function confirmStateReducer",
            "export function trapFocusIndex",
            "export function createOverlayController",
            "export function primaryBudget",
        ):
            self.assertIn(token, ui_js, token)

        # Tabs: DOM, roles, keyboard, URL, focus heading, default selection.
        for token in (
            'id: "consoleWorkspaceTabs"',
            'role: "tablist"',
            "data-workspace-tabs",
            '"data-tab": tab.id',
            "consoleTabHeading-",
            "WORKBENCH_TABS",
            "function setWorkspaceTab",
            "function applyWorkspaceTabDom",
            "function updateWorkspaceTabs",
            "function focusTabHeading",
            "function focusWorkbenchSection",
            "function maybeSelectDefaultApproval",
            "nextTabKey",
            "resolveInitialTab",
            "tabUrlValue",
            "updateWorkspaceTabUrl",
        ):
            self.assertIn(token, main_js, token)
        self.assertIn("nextTabKey(tabEl.getAttribute(\"data-tab\"), event.key)", main_js)
        self.assertIn('"tab",', main_js)
        self.assertIn("params.delete(\"tab\")", main_js)
        self.assertIn('params.set("tab", value)', main_js)
        # Old inline 11-item section nav is removed.
        self.assertNotIn('id: "consoleWorkbenchNav"', main_js)
        self.assertNotIn("data-wb-section-nav", main_js)
        self.assertNotIn("function buildWorkbenchNav", main_js)
        # Panels contain the preserved section IDs.
        for panel_id in (
            "consoleTabPanel-overview",
            "consoleTabPanel-approvals",
            "consoleTabPanel-evidence",
            "consoleTabPanel-goal",
        ):
            self.assertIn(panel_id, control_js, panel_id)
        self.assertIn("id: tab.panelId", main_js)
        self.assertIn('"data-tab-panel": tab.id', main_js)
        for inner_id in (
            "consoleWorkbenchOverview",
            "consoleApprovals",
            "consoleSopPanel",
            "consoleEvidencePanel",
            "consoleActivity",
            "consoleContextAudit",
            "consoleHandoff",
            "consoleGoalRevision",
            "consoleControls",
            "consoleSteer",
            "consoleTakeover",
            "consoleHoldMount",
        ):
            self.assertIn(inner_id, main_js, inner_id)

        # Overview: compact cards, single primary action matrix, no literal null.
        overview_fn = function_source(main_js, "renderWorkbenchOverview")
        self.assertIn('id: "consoleOverviewCurrent"', overview_fn)
        self.assertIn('id: "consoleOverviewWaiting"', overview_fn)
        self.assertIn('id: "consoleOverviewNext"', overview_fn)
        self.assertIn('id: "consoleOverviewSopCard"', overview_fn)
        self.assertIn('id: "consoleOverviewEvidenceCard"', overview_fn)
        self.assertIn('id: "consoleOverviewPrimaryAction"', overview_fn)
        self.assertIn('id: "consoleOverviewNoPrimary"', overview_fn)
        self.assertEqual(overview_fn.count('variant: "primary"'), 1, "Overview must have exactly one primary action")
        self.assertIn("function overviewPrimaryAction", main_js)
        for kind in ('"review-approval"', '"open-evidence"', '"revise-goal"', '"guide"'):
            self.assertIn(kind, main_js, kind)
        self.assertIn("function handleOverviewAction", main_js)
        self.assertIn("function renderOverviewCards", main_js)
        self.assertIn("function renderOverviewHandoffSummary", main_js)
        self.assertIn("function renderWorkbenchHold", main_js)
        self.assertIn('id: "consoleOverviewHandoffDetails"', main_js)
        self.assertIn('id: "consoleOverviewHandoffSummary"', main_js)
        self.assertIn("renderWorkbenchHold(task);", main_js)
        # Evidence card must not repeat "No evidence bundle yet" twice.
        cards_fn = function_source(main_js, "renderOverviewCards")
        self.assertEqual(cards_fn.count('t("wbOverviewEvidenceNone")'), 1)
        # No old 12-field grid on Overview, and no visible duplicate of the
        # shared header's title/status/meta row.
        self.assertNotIn("wbFieldTitle", overview_fn)
        self.assertNotIn("consoleWorkbenchHandoffSummary", overview_fn)
        self.assertNotIn("consoleWorkbenchOverviewTitle", overview_fn)
        self.assertNotIn("consoleOverviewMeta", overview_fn)
        self.assertNotIn("ac-wb-title", overview_fn)
        self.assertNotIn('"data-wb-overview": "title"', overview_fn)
        self.assertNotIn('"data-wb-overview": "phase"', overview_fn)
        self.assertNotIn('"data-wb-overview": "goalVersion"', overview_fn)
        self.assertNotIn('"data-wb-overview": "runId"', overview_fn)
        self.assertNotIn('"data-wb-overview": "scenario"', overview_fn)
        self.assertIn("renderOverviewCompat(task, insight, sopData);", overview_fn)
        self.assertIn("function renderOverviewCompat", main_js)
        compat_fn = function_source(main_js, "renderOverviewCompat")
        for key in (
            "title", "phase", "phaseBadge", "goalVersion", "runId", "epoch",
            "node", "scenario", "issue", "creator", "updatedAt", "sopState",
            "sopStateBadge",
        ):
            self.assertIn(f'["{key}"', compat_fn, key)
        self.assertIn('"data-wb-overview": key', compat_fn)
        self.assertIn('id: "consoleOverviewCompat"', main_js)
        self.assertIn('attrs: { hidden: true, "data-overview-compat": "true" }', main_js)
        self.assertIn('if (compat) compat.replaceChildren();', main_js)

        # Shared header compact pass: single visible source of identity/state.
        header_fn = function_source(main_js, "renderTaskWorkspaceDetails")
        for token in (
            'id: "consoleWorkspaceTitle"',
            'id: "consoleWorkspaceBadges"',
            "phaseBadge(task.phase)",
            'className: "ac-workspace-title-row"',
            'className: "ac-workspace-approval"',
            'id: "consoleWorkspaceApproval"',
            "workspaceApprovalBadge",
            '"data-approval-ref": "workspace"',
            'id: "consoleWorkspaceMeta"',
            '"data-wb-meta": "run"',
            '"data-wb-meta": "task"',
            '"data-wb-meta": "updated"',
            'workspaceDeepLinkNotice',
            'workspaceNotExecutable',
            "noteBits.length === 0",
            'attrs: { hidden: true, "data-overview-compat": "true" }',
        ):
            if token == 'attrs: { hidden: true, "data-overview-compat": "true" }':
                continue
            self.assertIn(token, header_fn, token)
        # Removed from the header: stale intro, "No approval loaded", old pill set,
        # goal/maker/pending pills, approval ID in the meta line.
        for token in (
            "workspaceLegacyNote",
            "workspaceApprovalNone",
            "workspaceApprovalPending",
            "workspaceApprovalDecided",
            "workspaceGoalVersion",
            "makerCheckerBadgeText",
            'workspaceApprovalLabel',
        ):
            self.assertNotIn(token, header_fn, token)
        self.assertNotIn('data-wb-overview": "title"', header_fn)
        self.assertIn('className: "ac-workspace-title"', header_fn)
        # Header note is contextual only + deep-link flag retained for S1.
        self.assertIn('"data-deep-link": deepLink ? "true" : "false"', header_fn)
        self.assertIn("const noteBits = [];", header_fn)
        self.assertIn('const deepLinkKind = state.workspace && state.workspace.approvalId ? "approval" : "task";', header_fn)
        # Stage 8: deep-link source is a one-time dismissible toast (not the
        # permanent workspace note); header note keeps only non-exec warnings.
        self.assertIn("const deepLinkNotice =", header_fn)
        self.assertIn('id: "consoleDeepLinkNotice"', header_fn)
        self.assertIn('id: "consoleDeepLinkDismiss"', header_fn)
        self.assertIn('"data-deep-link-kind": deepLinkKind', header_fn)
        self.assertIn('state.deepLinkNoticeDismissed = true;', main_js)
        self.assertIn("hidden: noteBits.length === 0", header_fn)
        self.assertIn("onStage6DisclosureToggle", main_js)
        self.assertNotIn("onStage6DisclosureToggle", header_fn)

        # Overview hidden compat title + handoff-none hidden behavior.
        self.assertIn('id: "consoleWorkbenchOverviewTitle"', main_js)
        self.assertIn('attrs: { "data-i18n": "wbOverviewTitle", hidden: true }', main_js)
        handoff_summary_fn = function_source(main_js, "renderOverviewHandoffSummary")
        self.assertIn('summary.setAttribute("data-wb-handoff-state", info.state);', handoff_summary_fn)
        self.assertIn('if (info.state === "none") {', handoff_summary_fn)
        self.assertIn("details.hidden = true;", handoff_summary_fn)
        self.assertIn("details.hidden = false;", handoff_summary_fn)
        focus_fn = function_source(main_js, "focusWorkbenchSection")
        self.assertIn('if (details.hidden) {', focus_fn)
        self.assertIn('details.open = true;', focus_fn)
        self.assertIn("const summary = byId(\"consoleOverviewHandoffSummary\");", focus_fn)
        # Confirm subtitle does not double "approval".
        self.assertIn('"confirmVetoSummary": "{summary} · {kind}"', i18n)
        self.assertNotIn('"confirmVetoSummary": "Approval {approvalId}', i18n)
        self.assertIn('"confirmVetoSummary": "{summary} · {kind}"', i18n[i18n.find("\n  zh: {"):])

        # Header wrap-safety + mobile compaction CSS; compact Legacy actions.
        for token in (
            ".ac-workspace-title-row {",
            ".ac-workspace-approval {",
            "flex-wrap: wrap;",
            "overflow-wrap: anywhere;",
            ".ac-workspace-approval .ac-badge {",
            "white-space: normal;",
            ".ac-workspace-meta > .ac-workspace-meta-item",
            ".ac-workspace-actions .ac-workspace-action {",
            ".ac-workspace-note[hidden]",
            "ac-workspace-actions #consoleBackButton [data-i18n] { display: none; }",
            ".ac-workspace-actions #consoleBackButton {",
            "min-width: 44px;",
            "min-height: 44px;",
        ):
            self.assertIn(token, css, token)
        self.assertIn('className: "ac-btn ac-btn-ghost ac-btn-sm ac-workspace-action"', main_js)
        for token in ('workspaceOpenLegacy: "Legacy console"', '"wbLegacyCardsShow": "Legacy cards"', 'workspaceOpenLegacy: "旧版控制台"', '"wbLegacyCardsShow": "旧版卡片"'):
            self.assertIn(token, i18n, token)
        self.assertIn('"aria-label": t("backToTasks")', main_js)

        # Approvals: compact selector, default selection, disclosures, choice split.
        for token in (
            "ac-approval-selector",
            "ac-approval-row-compact",
            "maybeSelectDefaultApproval",
            "wb.selectedApprovalId",
            'id: "consoleApprovalPreviewDetails"',
            'id: "consoleApprovalPreviewSummary"',
            'id: "consoleReviewNoteDetails"',
            'id: "consoleReviewNoteSummary"',
            "data-wb-disclosure",
            'id: "consoleApprovalPreflight"',
            'id: "consoleApprovalChoices"',
            'id: "consoleApprovalChoicesHint"',
            "positiveChoiceForKind",
            '"data-positive-choice": isPositive ? "true" : "false"',
            '"data-confirm": isPositive ? "false" : "true"',
            '"data-destructive": destructive ? "true" : "false"',
            'variant: isPositive ? "primary" : destructive ? "danger" : "secondary"',
            "function openDecisionVetoConfirm",
            "function openConfirmDialog",
            "function handleConfirmSubmit",
            "function cancelConfirmDialog",
            "function onStage6DisclosureToggle",
            "wb.disclosures",
        ):
            self.assertIn(token, main_js, token)
        # Review note actions are secondary (one primary per Approvals panel = positive choice).
        review_actions_start = main_js.find('const actions = el("div", { className: "ac-wb-review-actions" }')
        review_actions_end = main_js.find("section.append(actions);", review_actions_start)
        self.assertGreater(review_actions_end, review_actions_start)
        review_actions = main_js[review_actions_start:review_actions_end]
        self.assertNotIn('variant: "primary"', review_actions)
        self.assertEqual(review_actions.count('variant: "secondary"'), 3)

        # Confirm dialog DOM/contract + veto no-reason body unchanged.
        for token in (
            'id: "consoleConfirmDialog"',
            'role: "alertdialog"',
            '"aria-describedby": "consoleConfirmSummary consoleConfirmConsequences"',
            'id: "consoleConfirmBackdrop"',
            'id: "consoleConfirmPanel"',
            'id: "consoleConfirmTitle"',
            'id: "consoleConfirmSummary"',
            'id: "consoleConfirmConsequences"',
            'id: "consoleConfirmFields"',
            'id: "consoleConfirmReason"',
            'id: "consoleConfirmTarget"',
            'id: "consoleConfirmToggle"',
            'id: "consoleConfirmError"',
            'id: "consoleConfirmCancel"',
            'id: "consoleConfirmSubmit"',
            'id: "consoleConfirmClose"',
            '"data-confirm-kind": "approval-veto"',
            '"data-confirm-verb"',
            '"data-confirm-consequence": "true"',
            'tabindex: "-1"',
            "confirmErrorStale",
            "confirmErrorRefreshHint",
            "confirmSubmitting",
            "data-confirm-action",
            '"data-choice": choice',
            '"data-destructive": destructive ? "true" : "false"',
        ):
            self.assertIn(token, main_js, token)
        veto_fn = function_source(main_js, "openDecisionVetoConfirm")
        self.assertIn("const destructive = choice === \"CANCEL\" || choice === \"RETURN\";", veto_fn)
        self.assertIn('initialFocus: "auto"', veto_fn)
        # Stage 7B-UI adds an optional, prefilled reviewer reason to the veto
        # confirmation; it is not required and the legacy 4-field body remains
        # valid when empty.
        self.assertIn("confirmDecisionReasonLabel", veto_fn)
        self.assertIn("required: false", veto_fn)
        self.assertIn("submitAttrs", veto_fn)
        # Decisions body/key parity kept; reason is appended only when non-empty.
        self.assertIn("decisionRequestBody(approval, choice, reasonNormalized.text, annotationPlan.annotations)", main_js)
        self.assertIn("decisionIdempotencyKey(approval, choice)", main_js)
        self.assertIn("submitWorkbenchDecision(choice, {", main_js)
        self.assertIn('reason: (values && values.reason) || "",', main_js)
        self.assertIn("const quiet = options.quiet === true;", main_js)

        # Overlay controller used for all dialogs; no bespoke trap in keydown.
        for token in (
            "overlayController()",
            'ctrl.register("palette"',
            'ctrl.register("dock"',
            'ctrl.register("shortcuts"',
            'ctrl.register("confirm"',
            "ctrl.handleEscape(event)",
            "ctrl.trapTab(event)",
            "ctrl.handleBackdrop(event)",
            "canClose: () => !confirmBusy",
            "onRequestClose: () => cancelConfirmDialog()",
            'overlayController().open("palette"',
            'overlayController().open("dock"',
            'overlayController().open("shortcuts"',
            'overlayController().open("confirm"',
        ):
            self.assertIn(token, main_js, token)
        self.assertNotIn('trapFocusWithin(byId("consolePalettePanel"), event)', main_js)
        self.assertNotIn('trapFocusWithin(byId("consoleNeedsDockPanel"), event)', main_js)
        self.assertNotIn('trapFocusWithin(byId("consoleShortcutsPanel"), event)', main_js)
        self.assertIn("function createOverlayController", ui_js)
        self.assertIn("function handleEscape(event)", ui_js)
        self.assertIn("function trapTab(event)", ui_js)
        self.assertIn("function handleBackdrop(event)", ui_js)

        # Shared primitives in use: buttons/fields/states/notices CSS + i18n.
        for token in (
            ".ac-btn {",
            ".ac-btn-primary",
            ".ac-btn-danger",
            ".ac-field {",
            ".ac-state {",
            ".ac-notice {",
            ".ac-tabs {",
            ".ac-tab[aria-selected=\"true\"]",
            ".ac-disclosure",
            ".ac-confirm-panel",
            ".ac-overview-summary",
            ".ac-approval-row-compact",
        ):
            self.assertIn(token, css, token)
        split_at = i18n.find("\n  zh: {")
        self.assertGreater(split_at, 0)
        for key in (
            "wbTabOverview", "wbTabApprovals", "wbTabEvidence", "wbTabGoal",
            "workspaceTabsLabel", "wbOverviewCurrent", "wbOverviewWaiting", "wbOverviewNext",
            "wbOverviewPrimaryReview", "wbOverviewPrimaryEvidence", "wbOverviewPrimaryReviseGoal",
            "wbOverviewPrimaryGuide", "wbOverviewLiveHint",
            "wbOverviewNoPrimary", "wbPreviewDisclosureSummary", "wbReviewNoteDisclosureSummary",
            "confirmVetoTitle", "confirmVetoSummary", "confirmVetoConsequence1",
            "confirmVetoConsequence2", "confirmVetoConsequence3", "confirmVetoConsequenceFinal",
            "confirmVetoConsequenceCorrection", "confirmVerbRecord", "confirmSubmitting",
            "confirmCancel", "confirmClose", "confirmErrorStale", "confirmErrorRefreshHint",
            "confirmErrorGeneric", "confirmErrorReasonRequired", "confirmErrorReasonTooLong",
            "confirmErrorTargetRequired", "confirmErrorToggleRequired", "wbApprovalVetoDirectHint",
        ):
            self.assertIn(f'"{key}":', i18n[:split_at], key)
            self.assertIn(f'"{key}":', i18n[split_at:], key)
        # Palette tabs/sections mapping in control.js.
        self.assertIn("export const WORKBENCH_TABS", control_js)
        self.assertIn("export const WORKBENCH_PALETTE_SECTIONS", control_js)
        self.assertIn("export const SECTION_TAB_MAP", control_js)
        self.assertIn("export function tabForSectionTarget", control_js)
        self.assertEqual(control_js.count('kind: "tab"'), 4)
        self.assertEqual(control_js.count('kind: "section"'), 9)

        # README Stage 6A contract/limits + counts; legacy/rename intact.
        for token in (
            "Stage 6A",
            "console/core/ui.js",
            "consoleWorkspaceTabs",
            "consoleTabPanel-overview",
            "consoleConfirmDialog",
            "consoleOverviewPrimaryAction",
            "consoleApprovalPreviewDetails",
            "consoleReviewNoteDetails",
            "consoleOverviewHandoffDetails",
            "ui_behavior.mjs",
            "Stage 6B",
            "approval non-positive/veto choices only",
            "Shared task header",
            "single visible source",
            "consoleOverviewCompat",
            "Shared task header",
            "No approval loaded",
            "approval-28 · Correction required",
            "0 overlapping header children",
            "Legacy cards",
            "uv run python -m unittest clients.web.tests.test_web",
            "node clients/web/tests/control_behavior.mjs",
            "node quality/ui/run_checks.mjs",
        ):
            self.assertIn(token, readme, token)
        self.assertIn("Sinan web client", readme)
        self.assertIn("?legacy=1", readme)
