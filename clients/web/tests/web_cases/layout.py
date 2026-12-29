"""Layout for WebClientTests."""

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
)


class LayoutCases:
    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_stage6c_behavior_script(self):
        script = TEST_DIR / "stage6c_behavior.mjs"
        result = subprocess.run(
            ["node", str(script)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("Stage 6C behaviour checks passed", result.stdout)

    def test_stage6c_static_contract(self):
        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        main_js = console_source()
        i18n = i18n_source()
        css = console_css_source()
        readme = (web_dir / "README.md").read_text()

        # ---------------- P1: Goal Apply updates compileDraftSig / clears applied message
        apply_start = main_js.find('if (action === "goal-apply-candidate") {')
        apply_end = main_js.find('if (action === "goal-apply-json")', apply_start)
        self.assertGreater(apply_end, apply_start)
        apply_fn = main_js[apply_start:apply_end]
        self.assertIn("draft.compileDraftSig = goalDraftSignature(draft.goal);", apply_fn)
        self.assertIn("draft.candidateApplied = true;", apply_fn)
        self.assertIn("draft.jsonText = JSON.stringify(draft.goal, null, 2);", apply_fn)
        self.assertIn("renderWorkbenchGoal(task);", apply_fn)
        self.assertIn("// Stage 6C P1: the applied draft now equals the compiled candidate", apply_fn)
        # Manual edit clears applied message while refresh shows stale/apply state.
        self.assertIn("if (appliedNode && !draft.candidateApplied) appliedNode.remove();", main_js)
        self.assertIn('candidateBox.dataset.wbCompiledStale = derivedCompileStale(task, draft) ? "true" : "false";', main_js)
        self.assertIn('id: "consoleGoalCandidateStale"', main_js)
        self.assertIn('id: "consoleGoalApplyCandidate"', main_js)
        self.assertIn('id: "consoleGoalCandidateApplied"', main_js)
        # The stale node is hidden when fresh and rendered visible when stale.
        self.assertIn("hidden: !(derived.compile && derived.compile.stale)", main_js)
        self.assertIn("if (stale && draft.compileResult) stale.hidden = !derivedCompileStale(task, draft);", main_js)
        self.assertIn("applyCandidate.setAttribute(\"aria-disabled\", applyDisabled ? \"true\" : \"false\");", main_js)
        self.assertIn("submit.setAttribute(\"aria-disabled\", submitDisabled ? \"true\" : \"false\");", main_js)

        # ---------------- P2: domain-aware stale copy
        self.assertIn("function confirmStaleCopy(hooks, outcomeError = \"\") {", main_js)
        self.assertIn("const staleKey = (hooks && hooks.staleErrorKey) || \"confirmErrorStale\";", main_js)
        self.assertIn("const hintKey = (hooks && hooks.refreshHintKey) || \"confirmErrorRefreshHint\";", main_js)
        self.assertIn("error: confirmStaleCopy(hooks),", main_js)
        self.assertIn('confirmStaleCopy(hooks, (outcome && outcome.error) || "")', main_js)
        self.assertIn("const hasRecovery = /refresh|review|retry|reopen|刷新|查看|审阅|重试|重新/i.test(outcomeError);", main_js)
        self.assertIn("return hasRecovery ? outcomeError : `${outcomeError} ${t(hintKey)}`;", main_js)
        self.assertIn('staleErrorKey: "confirmErrorStaleApproval",', main_js)
        self.assertIn('refreshHintKey: "confirmErrorRefreshHintApproval",', main_js)
        self.assertIn('return { ok: false, stale: true, error: outcome.message || t("confirmErrorStaleApproval") };', main_js)
        self.assertNotIn('error: `${t("confirmErrorStale")} ${t("confirmErrorRefreshHint")}`', main_js)
        # Approval hooks appear on the veto flow; non-approval hooks use default task keys.
        veto_fn = function_source(main_js, "openDecisionVetoConfirm")
        self.assertIn("staleErrorKey: \"confirmErrorStaleApproval\"", veto_fn)
        self.assertIn("refreshHintKey: \"confirmErrorRefreshHintApproval\"", veto_fn)
        # Non-approval confirms never pass approval stale keys.
        for fn_name in (
            "openGoalConfirm",
            "openControlConfirmDialog",
            "openSteerConfirm",
            "openTakeoverConfirm",
            "openHoldConfirm",
        ):
            block = function_source(main_js, fn_name)
            self.assertNotIn("confirmErrorStaleApproval", block, fn_name)
            self.assertNotIn("confirmErrorRefreshHintApproval", block, fn_name)
        # i18n: task defaults are approval-free; approval-specific keys keep approval.
        split_at = i18n.find("\n  zh: {")
        en_i18n, zh_i18n = i18n[:split_at], i18n[split_at:]
        self.assertIn('"confirmErrorStale": "The task changed while this dialog was open; close and review the latest task state before trying again."', en_i18n)
        self.assertIn('"confirmErrorRefreshHint": "Data was refreshed.",', en_i18n)
        self.assertIn('"confirmErrorStaleApproval": "This approval changed while the dialog was open; close and review the updated approval."', en_i18n)
        self.assertIn('"confirmErrorRefreshHintApproval": "Data was refreshed.",', en_i18n)
        self.assertIn('"confirmErrorStale": "对话框打开期间任务已发生变化；请关闭并查看最新任务状态后再试。"', zh_i18n)
        self.assertIn('"confirmErrorRefreshHint": "数据已刷新。",', zh_i18n)
        self.assertIn('"confirmErrorStaleApproval": "对话框打开期间该审批已发生变化；请关闭并查看最新审批。"', zh_i18n)
        for key in ("wbControlErrorConflict", "wbGoalErrorConflict", "wbSteerErrorConflict", "wbTakeoverErrorConflict", "wbHoldErrorConflict"):
            for part in (en_i18n, zh_i18n):
                m = re.search(rf'"{key}":\s*"([^"]*)"', part)
                self.assertIsNotNone(m, key)
                self.assertIsNone(re.search(r"approval|审批", m.group(1)), key)

        # ---------------- P2: duplication trimmed
        # P4: no long content paragraph; consequences only + summary/reason.
        self.assertNotIn("consoleConfirmControlText", main_js)
        self.assertNotIn("const content = el(\"div\", { className: \"ac-confirm-content-block\" }", main_js)
        self.assertNotIn("contentNodes: [content]", main_js)
        self.assertIn("consequences: [shortConsequence, t(\"confirmControlConsequenceShared\")],", main_js)
        # Takeover: mode text only (no first-consequence echo).
        self.assertIn('text: takeoverConfirmModeText(initialTarget) });', main_js)
        self.assertNotIn("modeText = (targetNodeId) => `${takeoverConfirmModeText(targetNodeId)} ${t(\"confirmTakeoverConsequence1\"", main_js)
        self.assertIn("modeNode.textContent = takeoverConfirmModeText(value);", main_js)
        self.assertIn('"confirmTakeoverModeSame": "Same-node takeover: workspace fork on this node.",', i18n)
        self.assertIn('"confirmTakeoverModeCross": "Cross-node takeover: workspace bundle relay to the selected node.",', i18n)
        self.assertIn('"confirmTakeoverConsequence2": "The new run starts from the workspace snapshot captured when takeover begins; edits made after that are not included.",', en_i18n)
        self.assertIn('"wbTakeoverSameNodeShort": "Same node",', i18n)
        self.assertIn('"wbTakeoverSameNodeShort": "同节点",', i18n)
        self.assertIn('const targetForText = (targetNodeId) => (targetNodeId ? targetNodeId : t("wbTakeoverSameNodeShort"));', main_js)
        # Steer: no instruction-preview echo/listener.
        self.assertIn('id: "consoleConfirmSteerText", text: t("confirmSteerContent")', main_js)
        self.assertNotIn('confirmSteerEcho', main_js)
        self.assertNotIn('const echo = byId("consoleConfirmSteerText");', main_js)
        self.assertIn('"confirmSteerContent": "Review or edit the instruction below before sending.",', en_i18n)
        self.assertIn('"confirmSteerInstructionHint": "Empty instructions are rejected.",', en_i18n)
        # DONE/unavailable controls: single visible message; phase callout hidden when unavailable.
        self.assertIn('hidden: !anyAvailable', main_js)
        self.assertIn('id: "consoleControlPhase"', main_js)
        self.assertIn('id: "consoleControlsUnavailable"', main_js)
        self.assertIn('"wbControlStateDONE": "Done — no further control actions.",', en_i18n)
        self.assertIn('"wbControlStateBLOCKED": "Blocked — the task cannot proceed.",', en_i18n)
        self.assertIn('"wbControlStateDONE": "已完成——无需进一步控制操作。",', zh_i18n)
        # Approvals heading dedupe: panel heading hidden; tab heading is the visible one.
        self.assertIn('id: "consoleApprovalsTitle"', main_js)
        self.assertIn('className: "ac-wb-title ac-sr-only",', main_js)
        self.assertIn('attrs: { "data-visually-hidden": "true", "data-heading-dedupe": "approvals-tab", hidden: true },', main_js)
        self.assertIn('consoleApprovals: "consoleTabHeading-approvals",', main_js)
        # Goal current summary + full-clauses disclosure.
        self.assertIn('id: "consoleGoalCurrentDetails"', main_js)
        self.assertIn('id: "consoleGoalCurrentDetailsSummary"', main_js)
        self.assertIn('const countNode = (key, value) =>', main_js)
        self.assertIn('attrs: { "data-wb-goal-current": key }, text: String(value)', main_js)
        self.assertIn('countNode("allowCount", summary.allow.length)', main_js)
        self.assertIn('countNode("denyCount", summary.deny.length)', main_js)
        self.assertIn('countNode("acceptanceCount", summary.acceptanceRefs.length)', main_js)
        self.assertIn('countNode("sourceCount", summary.sourceRefs.length)', main_js)
        self.assertIn('attrs: { "data-wb-goal-current": "keyAllow" }', main_js)
        self.assertIn('attrs: { "data-wb-goal-current": "keyDeny" }', main_js)
        self.assertIn('attrs: { "data-wb-goal-current": "allow" }', main_js)
        self.assertIn('attrs: { "data-wb-goal-current": "acceptance" }', main_js)
        self.assertIn('id: "consoleGoalCurrentDetails"', main_js)
        self.assertIn("target.id === \"consoleGoalCurrentDetails\"", main_js)
        for key in ("goalCurrentObjective", "goalCurrentKeyConstraints", "goalCurrentMore", "goalCurrentDetailsSummary"):
            self.assertIn(f'"{key}":', en_i18n, key)
            self.assertIn(f'"{key}":', zh_i18n, key)
        # Advanced editor uses .ac-field/.ac-btn and wrapping CSS, no bespoke wbPanelButton.
        goal_fn = function_source(main_js, "renderWorkbenchGoal")
        self.assertNotIn("wbPanelButton(", goal_fn)
        self.assertIn('className: "ac-field"', main_js)
        self.assertIn("goal-add-clause", goal_fn)
        for token in (
            ".ac-goal-current-details",
            ".ac-wb-goal-ref-row .ac-field",
            ".ac-wb-goal-ref-row > .ac-btn",
            ".ac-wb-goal-advanced-body .ac-wb-goal-clause-grid",
            "#consoleRoot label.ac-field",
            "flex-direction: column",
            "overflow-wrap: normal",
            "word-break: normal",
        ):
            self.assertIn(token, css, token)
        # No mid-word label breaking on advanced/confirm labels.
        self.assertNotIn("overflow-wrap: anywhere; line-height: 1.3;", css[:css.rfind("#consoleRoot label.ac-field")])
        # Humanized unavailable copy.
        self.assertIn('"wbHoldUnavailable": "Hold is only available while the task is running. Current phase: {phase}.",', en_i18n)
        self.assertIn('"wbSteerUnavailable": "Steer is available only while the task is preparing, correcting or running with a known run and epoch. Current phase: {phase}.",', en_i18n)
        self.assertIn('"wbTakeoverReasonPHASE_NOT_ALLOWED": "takeover is available only while the task is holding, waiting for a decision, or awaiting acceptance (current: {phase})",', en_i18n)
        self.assertIn('"wbHoldUnavailable": "仅当任务处于运行中时可暂停。当前阶段：{phase}。",', zh_i18n)
        self.assertIn("controlReceiptStatusText(ctrl.status)", main_js)
        self.assertIn("state: elig.progressState ? takeoverStateText(elig.progressState, null) : \"—\",", main_js)

        # ---------------- Tests/README
        self.assertTrue((web_dir / "tests" / "stage6c_behavior.mjs").exists())
        for token in (
            "### Stage 6C: Gate 6B P1 fix (Goal Apply) + copy/duplication pass",
            "stage6c_behavior.mjs",
            "test_stage6c_static_contract",
            "consoleGoalCurrentDetails",
            "confirmErrorStaleApproval",
            "consoleConfirmControlText",
            "Same-node takeover: workspace fork on this node.",
            "confirmErrorRefreshHint",
            "wbTakeoverSameNodeShort",
            "uv run python -m unittest clients.web.tests.test_web",
            "node quality/ui/run_checks.mjs",
            "Stage 6C",
            "dedupe",
            "mid-word",
        ):
            self.assertIn(token, readme, token)
        self.assertIn("?legacy=1", readme)
