"""Panels for WebClientTests."""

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
    stage3b_source,
)


class PanelCases:
    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_stage6b_behavior_script(self):
        script = TEST_DIR / "stage6b_behavior.mjs"
        result = subprocess.run(
            ["node", str(script)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("Stage 6B behaviour checks passed", result.stdout)

    def test_stage6b_static_contract(self):
        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        main_js = console_source()
        ui_js = (console_dir / "core" / "ui.js").read_text()
        control_js = (console_dir / "core" / "control.js").read_text()
        stage3b_js = stage3b_source()
        i18n = i18n_source()
        css = console_css_source()
        readme = (web_dir / "README.md").read_text()

        # ---------------- All writes through shared confirm; no inline confirm
        for token in (
            "function openGoalConfirm(task)",
            "function openControlConfirmDialog(task, kind, { retry = false } = {})",
            "function openSteerConfirm(task)",
            "function openTakeoverConfirm(task)",
            "function openHoldConfirm(task)",
            "function executeGoalRevision(task, plan)",
            "function executeControlCommand(task, pending, reason)",
            "function executeSteerCommand(task, raw)",
            "function executeTakeoverCommand(task, targetNodeId, rawReason)",
            "function executeWorkbenchHold(task, rawReason)",
            'openConfirmDialog(',
            '"data-confirm-kind": "goal-revision"',
            '"data-confirm-kind": "control-command"',
            '"data-confirm-kind": "steer"',
            '"data-confirm-kind": "takeover"',
            '"data-confirm-kind": "hold"',
            '"data-confirm-kind": "approval-veto"',
            '"data-confirm-action": "confirm"',
            '"data-confirm-action": "cancel"',
            "consoleConfirmContent",
            "consoleConfirmConsequences",
            "consoleConfirmFields",
            "consoleConfirmError",
            "consoleConfirmCancel",
            "consoleConfirmSubmit",
        ):
            self.assertIn(token, main_js, token)
        for removed in (
            "consoleControlConfirm",
            "consoleControlConfirmReason",
            "consoleControlConfirmSubmit",
            "consoleControlConfirmCancel",
            "consoleTakeoverConfirm",
            "consoleTakeoverCheckbox",
            "consoleTakeoverConfirmSubmit",
            "consoleTakeoverConfirmCancel",
            "consoleHoldForm",
            "consoleHoldReason",
            "submitWorkbenchHold()",
        ):
            self.assertNotIn(removed, main_js, removed)
        # Single overlay controller owns the dialog.
        self.assertIn('ctrl.register("confirm"', main_js)
        self.assertIn("onRequestClose: () => cancelConfirmDialog()", main_js)
        self.assertIn("canClose: () => !confirmBusy", main_js)

        # ---------------- Shared confirm contract / content / fields
        for token in (
            "function controlConfirmLabel(pending)",
            "function controlConfirmText(task, pending)",
            "function controlPendingStale(task, pending)",
            "function goalConfirmDiffNode(task, draft)",
            "function takeoverConfirmModeText(targetNodeId)",
            "function steerValidationInfo(task, raw)",
            "CONFIRM_REASON_MAX_LIMIT = 4000",
            "confirmControlReasonLabel",
            "confirmControlConsequenceShared",
            "confirmSteerInstructionLabel",
            "confirmTakeoverConsequence1",
            "consoleConfirmGoalDiff",
            "consoleConfirmGoalReasonEcho",
            "consoleConfirmSteerText",
            "consoleConfirmTakeoverText",
        ):
            self.assertIn(token, main_js if token != "CONFIRM_REASON_MAX_LIMIT = 4000" else ui_js, token)
        # Steer: input maxlength/required, confirm reason required 4000, counter.
        self.assertIn('maxlength: String(STEER_MAX_LENGTH)', main_js)
        self.assertIn('label: t("confirmSteerInstructionLabel", { max: STEER_MAX_LENGTH })', main_js)
        self.assertIn("required: true,\n          maxLength: STEER_MAX_LENGTH,", main_js)
        self.assertIn("function openSteerConfirm", main_js)
        # Takeover: target metadata + required prefilled reason + consequences.
        self.assertIn('const defaultReason = per.reason || "manual takeover";', main_js)
        self.assertIn("targetOptions", main_js)
        self.assertIn('optionAttrs["data-node-id"] = item.nodeId', main_js)
        self.assertIn('optionAttrs["data-online"] = String(item.online)', main_js)
        self.assertIn('el("option", { attrs: optionAttrs, text: item.label })', main_js)
        self.assertIn('consequences: [\n          t("confirmTakeoverConsequence1", { target: targetForText(initialTarget) }),', main_js)
        self.assertIn('const firstConsequence = document.querySelector("#consoleConfirmConsequences [data-confirm-consequence]");', main_js)
        self.assertIn('label: t("confirmTakeoverReasonLabel", { max: TAKEOVER_MAX_REASON })', main_js)
        self.assertIn("required: true,\n          maxLength: TAKEOVER_MAX_REASON,", main_js)
        self.assertIn('initialFocus: "target"', main_js)
        # Stage 6C: P4 confirm no longer renders a duplicated content paragraph.
        self.assertNotIn("consoleConfirmControlText", main_js)
        # P4 optional reason + fallback; hold optional reason; goal reason required echoed.
        self.assertIn('label: t("confirmControlReasonLabel")', main_js)
        self.assertIn("const reason = values.reason || pending.reason || defaultReason;", main_js)
        self.assertIn('label: t("confirmHoldReasonLabel")', main_js)
        self.assertIn("value: defaultReason,", main_js)
        self.assertIn('t("confirmGoalReasonEcho", { reason: wbSingleLine(draft.reason, 240) })', main_js)
        # uiField no longer duplicates "(required)" via sr-only text.
        self.assertNotIn('text: " (required)"', ui_js)
        # Goal button aria-disabled is cleared when valid (recovery from empty reason).
        self.assertIn('submit.setAttribute("aria-disabled", submitDisabled ? "true" : "false");', main_js)
        self.assertIn('applyCandidate.setAttribute("aria-disabled", applyDisabled ? "true" : "false");', main_js)
        # Shared bodies/keys unchanged.
        for token in (
            "goalSubmitSpec(task, draft.goal, draft.reason)",
            "controlSubmitSpec(task, pending.kind, reason, { retry: Boolean(pending.retry) })",
            "prepareSteerAttempt(per.attempt, task, raw, per.serial)",
            "steerBody(task, raw)",
            "takeoverBody(task, rawReason, targetId)",
            "prepareTakeoverAttempt(per.attempt, task, rawReason, targetId, per.serial)",
            "holdRequestBody(task, rawReason)",
            "holdIdempotencyKey(task)",
            "decisionRequestBody(approval, choice, reasonNormalized.text, annotationPlan.annotations)",
            "decisionIdempotencyKey(approval, choice)",
        ):
            self.assertIn(token, main_js, token)

        # ---------------- Error mapping hardening (409/412 stale even without code)
        for token in (
            "const conflictStatus = status === 409 || status === 412;",
            "refreshCodes.has(code) || conflictStatus",
            "status === 409 || status === 412",
        ):
            self.assertIn(token, stage3b_js, token)

        # ---------------- Evidence / SOP simplification
        for token in (
            "function sopStageItemNode(stage, index, currentStage)",
            "function sopGateItemNode(gate, gateIndex)",
            "function evidenceAssertionGroupNode(status, rows, taskId)",
            "function renderSopPanel(entry, task)",
            "function renderEvidencePanel(entry)",
            'id: "consoleSopHero"',
            'id: "consoleSopCurrentStage"',
            'id: "consoleSopStages"',
            'id: "consoleSopStageExitsDetails"',
            'id: "consoleSopGateSummary"',
            'id: "consoleSopGatesSummaryNone"',
            'id: "consoleSopGatesDetails"',
            'id: "consoleSopGates"',
            'id: "consoleSopContextDetails"',
            'id: "consoleSopRefsDetails"',
            'id: "consoleSopActionsDetails"',
            'id: "consoleEvidenceLatest"',
            'id: "consoleEvidenceAssertionCounts"',
            'id: "consoleEvidencePassDetails"',
            'id: "consoleEvidencePassSummary"',
            'id: "consoleEvidencePassAssertions"',
            'id: "consoleEvidenceAllClear"',
            'id: "consoleEvidenceContextNote"',
            "const attentionStatuses = [\"FAIL\", \"UNKNOWN\"];",
            "const passRows = grouped.groups.PASS || [];",
            "ac-evidence-summary-bar",
        ):
            self.assertIn(token, main_js, token)
        self.assertIn('const attentionStatuses = ["FAIL", "UNKNOWN"];', main_js)
        self.assertIn("const passRows = grouped.groups.PASS || [];", main_js)
        # Gate summary is inline; full gates behind disclosure; exit evidence outside rail.
        sop_fn = function_source(main_js, "renderSopPanel")
        self.assertIn('id: "consoleSopGateSummary"', sop_fn)
        self.assertIn('id: "consoleSopGatesDetails"', sop_fn)
        self.assertIn('id: "consoleSopStageExitsDetails"', sop_fn)
        self.assertIn("ac-sop-stage ac-sop-tone-", function_source(main_js, "sopStageItemNode"))
        # Evidence: PASS group not in the inline attention block; evidence panel has 5 states + retry.
        ev_fn = function_source(main_js, "renderEvidencePanel")
        self.assertIn('id: "consoleEvidencePassDetails"', ev_fn)
        self.assertIn('id: "consoleEvidenceError"', ev_fn)
        self.assertIn('id: "consoleEvidenceEmpty"', ev_fn)
        self.assertIn("renderPanelLoading", ev_fn)
        self.assertIn(
            'evidenceAssertionGroupNode("PASS", passRows, data.taskId)',
            ev_fn,
        )
        self.assertIn('data-assertion-content-ref', main_js)
        self.assertIn('data-bundle-content-ref', main_js)

        # ---------------- Activity / context latest-N + disclosure
        act_fn = function_source(main_js, "renderWorkbenchActivity")
        for token in ("const latest = items.slice(0, 5);", "const earlier = items.slice(5);", 'id: "consoleActivityAllDetails"', 'id: "consoleActivityAllSummary"', 'id: "consoleActivityAllList"', "activityShowAll", "consoleActivityLoading", "consoleActivityError", "consoleActivityEmpty"):
            self.assertIn(token, act_fn, token)
        ctx_fn = function_source(main_js, "renderWorkbenchContext")
        for token in ("const latestItems = items.slice(0, 1);", "const earlierItems = items.slice(1);", 'id: "consoleContextAllDetails"', 'id: "consoleContextAllSummary"', 'id: "consoleContextAllList"', "contextShowAll", "consoleContextAuditLoading", "consoleContextAuditError", "consoleContextAuditEmpty"):
            self.assertIn(token, ctx_fn, token)

        # ---------------- Goal NL-first + advanced disclosures + ineligible no-form
        goal_fn = function_source(main_js, "renderWorkbenchGoal") + function_source(
            main_js, "goalCurrentSummaryNode"
        )
        for token in (
            'id: "consoleGoalRevisionUnavailable"',
            'id: "consoleGoalCurrent"',
            'id: "consoleGoalEditor"',
            'id: "consoleGoalComposerTitle"',
            'id: "consoleGoalInstruction"',
            'id: "consoleGoalRequirement"',
            'id: "consoleGoalCompileButton"',
            'id: "consoleGoalCandidate"',
            'id: "consoleGoalDiff"',
            'id: "consoleGoalReason"',
            'id: "consoleGoalPreflight"',
            'id: "consoleGoalSubmit"',
            'id: "consoleGoalSubmitHint"',
            'id: "consoleGoalAdvancedClauses"',
            'id: "consoleGoalJsonDrawer"',
            "function goalCurrentSummaryNode",
            "if (!elig.available) {",
            "goalCurrentSummaryNode(task, summary, scenario, issue)",
            'variant: "primary"',
        ):
            self.assertIn(token, goal_fn, token)
        # Ineligible branch returns before any editor/form node is created.
        inelig_pos = goal_fn.find("if (!elig.available) {")
        editor_pos = goal_fn.find('const editor = el("div", { className: "ac-wb-goal-editor ac-goal-composer"')
        self.assertGreater(editor_pos, inelig_pos)
        inelig_block = goal_fn[inelig_pos:goal_fn.find('body.push(el("p", { className: "ac-wb-hint", id: "consoleGoalNote"', inelig_pos)]
        self.assertNotIn("consoleGoalEditor", inelig_block)
        self.assertNotIn("consoleGoalInstruction", inelig_block)
        self.assertNotIn("consoleGoalSubmit", inelig_block)
        self.assertNotIn("consoleGoalReason", inelig_block)
        # Exactly one primary in the Goal tab (goal submit); other tabs' actions secondary/danger.
        self.assertEqual(goal_fn.count('variant: "primary"'), 1)
        self.assertNotIn('variant: "primary"', function_source(main_js, "renderWorkbenchControls"))
        self.assertNotIn('variant: "primary"', function_source(main_js, "renderWorkbenchSteer"))
        self.assertNotIn('variant: "primary"', function_source(main_js, "renderWorkbenchTakeover"))
        self.assertNotIn('variant: "primary"', function_source(main_js, "renderWorkbenchHold"))
        # Advanced clauses + JSON default collapsed; draft flags persisted via toggle handler.
        self.assertIn('...(draft.clausesOpen ? { open: "open" } : {})', goal_fn)
        self.assertIn('...(draft.jsonOpen ? { open: "open" } : {})', goal_fn)
        self.assertIn('target.id === "consoleGoalAdvancedClauses"', main_js)
        self.assertIn("draft.clausesOpen = Boolean(target.open);", main_js)

        # ---------------- Controls / steer / takeover / hold eligible-only
        ctl_fn = function_source(main_js, "renderWorkbenchControls")
        for token in (
            "const eligibleKinds = kinds.filter((kind) => controlEligibility(task, kind).eligible);",
            "if (!anyAvailable) {",
            'id: "consoleControlsUnavailable"',
            't("wbControlsNone")',
            'id: "consoleControlRetryStop"',
            'id: "consoleControlRetryCancel"',
            'id: "consoleControlReceipt"',
            'variant: kind === "CANCEL_RUN" ? "danger" : "secondary"',
        ):
            self.assertIn(token, ctl_fn, token)
        self.assertNotIn('controlEligibility(task, kind).eligible ? undefined : "disabled"', ctl_fn)
        self.assertNotIn("consoleControlConfirm", ctl_fn)
        steer_fn = function_source(main_js, "renderWorkbenchSteer")
        for token in (
            "const canEdit = elig.eligible && !per.inFlight;",
            "if (!canEdit) {",
            'id: "consoleSteerUnavailable"',
            'id: "consoleSteerForm"',
            'id: "consoleSteerInput"',
            'id: "consoleSteerSend"',
            'variant: "secondary"',
        ):
            self.assertIn(token, steer_fn, token)
        self.assertNotIn("consoleSteerInput", steer_fn.split("if (!canEdit) {")[1].split("} else {")[0])
        tk_fn = function_source(main_js, "renderWorkbenchTakeover")
        for token in (
            "if (!elig.visible) {",
            "if (elig.takeoverInProgress) {",
            "else if (!elig.available) {",
            'id: "consoleTakeoverUnavailable"',
            'id: "consoleTakeoverForm"',
            'id: "consoleTakeoverReview"',
            'id: "consoleTakeoverProgress"',
            'id: "consoleTakeoverProgressDetails"',
            "consoleTakeoverNoProgress",
            'variant: "secondary"',
        ):
            self.assertIn(token, tk_fn, token)
        for removed in ("consoleTakeoverTarget", "consoleTakeoverReason", "consoleTakeoverCheckbox", "consoleTakeoverConfirm"):
            self.assertNotIn(removed, tk_fn, removed)
        hold_fn = function_source(main_js, "renderWorkbenchHold")
        for token in ('id: "consoleHoldButton"', 'id: "consoleHoldUnavailable"', 'variant: "secondary"', 'id: "consoleHoldNotice"', 'id: "consoleHoldError"'):
            self.assertIn(token, hold_fn, token)
        self.assertNotIn("consoleHoldForm", hold_fn)
        self.assertNotIn("consoleHoldReason", hold_fn)
        # Hold mount is in the Goal panel (moved out of Overview in 6A).
        self.assertIn('id: "consoleHoldMount"', main_js)

        # ---------------- Header actions, Back/history, deep-link split, approvals empty
        self.assertIn('className: "ac-btn ac-btn-ghost ac-btn-sm ac-workspace-action"', main_js)
        self.assertNotIn("ac-button ac-subtle ac-workspace-action", main_js)
        self.assertIn('globalThis.history.pushState({ consoleHistory: "list-entry" }, "", pushTarget);', main_js)
        self.assertIn('globalThis.addEventListener("popstate"', main_js)
        self.assertIn("async function onPopState()", main_js)
        self.assertIn("fromHistory: true", main_js)
        self.assertIn('"data-deep-link-kind": deepLinkKind', main_js)
        self.assertIn('id: "consoleDeepLinkDismiss"', main_js)
        self.assertIn('t("workspaceDeepLinkTaskNotice")', main_js)
        self.assertIn('t("workspaceDeepLinkNotice")', main_js)
        self.assertIn("state.deepLinkNoticeDismissed = true;", main_js)
        self.assertIn('workspaceDeepLinkTaskNotice: "Opened from a task deep link."', i18n)
        self.assertIn('workspaceDeepLinkNotice: "Opened from an approval deep link;', i18n)
        # Approvals empty: single human message + Next step; no detail placeholder.
        self.assertIn('id: "consoleApprovalsEmpty"', main_js)
        self.assertIn("wbApprovalsEmptyHuman", main_js)
        self.assertIn('id: "consoleApprovalsEmptyTasks"', main_js)
        self.assertIn("if (entries.length) body.push(detailBox);", main_js)

        # ---------------- Palette: 13 items / 31 cap / distinct labels / handoff
        self.assertIn("export const PALETTE_MAX_RESULTS = 31;", control_js)
        self.assertIn("export const PALETTE_MAX_SECTIONS = 13;", control_js)
        self.assertIn("const minimums = { actions: 6, navigation: 8, sections: 13, tasks: 2, needs: 2 };", control_js)
        self.assertEqual(control_js.count('kind: "tab"'), 4)
        self.assertEqual(control_js.count('kind: "section"'), 9)
        self.assertIn('{ kind: "section", target: "consoleHandoff", tab: "overview", labelKey: "wbNavHandoff"', control_js)
        self.assertIn('labelKey: "wbNavSop"', control_js)
        self.assertIn('labelKey: "wbNavEvidence"', control_js)
        self.assertIn("labelKey: \"wbNavGoal\"", control_js)
        # Distinct palette i18n labels: tabs vs sub-targets.
        for token in ('"wbTabEvidence": "Evidence & SOP"', '"wbNavSop": "SOP"', '"wbNavEvidence": "Evidence"', '"wbNavHandoff": "Handoff"', '"wbTabEvidence": "证据与 SOP"', '"wbNavSop": "SOP"', '"wbNavEvidence": "证据"', '"wbNavHandoff": "运行交接"'):
            self.assertIn(token, i18n, token)

        # ---------------- Plain copy: no internal codes in default notes/titles
        code_re = re.compile(r"\b(P3|P4|P6|A1|A2|A3|Q2|Q6|Q9|Q10)\b")
        for key in (
            "wbGoalTitle", "wbGoalNote", "wbControlsTitle", "wbControlsNote", "wbSteerTitle",
            "wbSteerNote", "wbSteerInterrupt", "wbSteerInterruptHint", "wbTakeoverTitle",
            "wbTakeoverNote", "wbHoldLegend", "wbHoldNote",
            "wbActivityNote", "wbContextNote", "goalUnavailablePhase", "goalComposerHint",
        ):
            for part in (i18n[:i18n.find("\n  zh: {")], i18n[i18n.find("\n  zh: {"):]):
                m = re.search(rf'"?{re.escape(key)}"?:\s*"((?:[^"\\]|\\.)*)"', part)
                self.assertIsNotNone(m, f"{key} missing")
                self.assertIsNone(code_re.search(m.group(1)), f"{key} leaks internal code: {m.group(1)}")

        # ---------------- CSS for 6B compact/disclosure/confirm surfaces
        for token in (
            "ol.ac-sop-rail",
            ".ac-sop-hero",
            "ol.ac-sop-rail > li.ac-sop-stage {",
            ".ac-sop-gates-inline",
            ".ac-evidence-summary-bar",
            ".ac-evidence-panel-compact",
            ".ac-goal-composer",
            ".ac-wb-goal-current",
            ".ac-receipt-compact",
            ".ac-wb-empty.ac-state-unavailable",
            ".ac-confirm-content",
            ".ac-confirm-diff",
        ):
            self.assertIn(token, css, token)
        # 44px mobile targets stay present; header actions migrated off .ac-button.
        self.assertIn("min-height: 44px;", css)

        # ---------------- README Stage 6B contract/limits/counts
        for token in (
            "### Stage 6B: simplified Evidence & SOP",
            "stage6b_behavior.mjs",
            "test_stage6b_static_contract",
            "consoleConfirmGoalDiff",
            "consoleConfirmTakeoverText",
            "consoleEvidencePassDetails",
            "consoleActivityAllDetails",
            "consoleContextAllDetails",
            "consoleGoalAdvancedClauses",
            "consoleGoalRevisionUnavailable",
            "consoleSopStageExitsDetails",
            "data-confirm-kind",
            "browser Back",
            "workspaceDeepLinkTaskNotice",
            "4 tabs + 9 sub-targets",
            "PALETTE_MAX_RESULTS=31",
            "uv run python -m unittest clients.web.tests.test_web",
            "node quality/ui/run_checks.mjs",
        ):
            self.assertIn(token, readme, token)
        self.assertIn("Stage 6A", readme)
        self.assertIn("?legacy=1", readme)
