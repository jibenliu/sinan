"""Workbench for WebClientTests."""

import shutil
import subprocess
import unittest

from .sources import (
    TEST_DIR,
    WEB_DIR,
    classic_source,
    console_css_source,
    console_modules,
    console_source,
    i18n_source,
    stage3b_source,
    workbench_source,
    web_server_source,
)


class WorkbenchCases:
    def test_stage3a_review_fixes_static(self):
        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        main_js = console_source()
        workbench_js = workbench_source()
        i18n = i18n_source()
        css = console_css_source()
        readme = (web_dir / "README.md").read_text()

        # P1-1: selected approval id + error/Retry are retained while the
        # detail is unavailable; failed row-select and retry-while-failing
        # never fall back to "Select an approval…".
        self.assertIn("const retryingSameTarget = Boolean(", main_js)
        self.assertIn("getWorkbench().selectedApprovalId = id;", main_js)
        self.assertNotIn(
            "wb.selectedApprovalId =\n      (state.currentApproval && state.currentApproval.approvalId) || \"\";",
            main_js,
        )
        self.assertIn("const activeDecision = wbActiveDecision(selectedId || wb.decision.approvalId);", main_js)
        self.assertIn("const decision = wbActiveDecision(selectedId || wb.decision.approvalId);", main_js)
        # Decision status/error/notice are rendered outside the detail branch.
        self.assertIn(
            "const reviewNoteSection = renderApprovalReviewNoteSection(raw, gov, task);",
            main_js,
        )
        self.assertIn(
            "// Decision status/error/notice live in the default layer",
            main_js,
        )
        self.assertIn('"data-approval-id": activeDecision.approvalId || ""', main_js)
        self.assertIn('"data-partial": activeDecision.notice.partial ? "true" : "false"', main_js)
        self.assertIn("function detailLoadErrorCode(result)", main_js)
        self.assertIn("code: detailLoadErrorCode(result),", main_js)
        self.assertIn("if (approvalResult && approvalResult.ok === false) {", main_js)
        self.assertIn("Post-mutation detail refresh failed", main_js)
        self.assertIn("reloads the detail while the notice stays", readme)

        # P1-2: Hold gated to RUNNING, unavailable note otherwise, secondary
        # button, no form/button on non-RUNNING, submit guard.
        self.assertIn("export function holdEligibility(task) {", workbench_js)
        self.assertIn("const available = phase === \"RUNNING\";", workbench_js)
        self.assertIn("holdEligibility", main_js)
        self.assertIn("const holdInfo = holdEligibility(task);", main_js)
        self.assertIn('"data-hold-available": holdInfo.available ? "true" : "false"', main_js)
        self.assertIn('"data-hold-phase": holdInfo.phase', main_js)
        self.assertIn('id: "consoleHoldUnavailable"', main_js)
        self.assertIn('id: "consoleHoldButton"', main_js)
        self.assertIn("function openHoldConfirm(task)", main_js)
        self.assertIn('"data-wb-action": "hold"', main_js)
        self.assertIn('"data-confirm-kind": "hold"', main_js)
        self.assertIn("if (!holdEligibility(task).available) return { ok: false", main_js)
        self.assertIn("executeWorkbenchHold(task, values.reason)", main_js)
        self.assertNotIn('id: "consoleHoldForm"', main_js)
        self.assertNotIn('id: "consoleHoldReason"', main_js)
        # Hold button is no longer primary and never rendered outside RUNNING.
        self.assertNotIn(
            "wbPanelButton(\n            hold.inFlight ? t(\"wbHoldSubmitting\") : t(\"wbHoldSubmit\"),\n            \"hold\",\n            {\n              id: \"consoleHoldButton\",\n              \"data-focus-key\": \"hold-submit\",\n              disabled: hold.inFlight ? \"disabled\" : undefined,\n              \"aria-busy\": hold.inFlight ? \"true\" : undefined,\n            },\n            { primary: true }\n          )",
            main_js,
        )
        self.assertIn("if (holdInfo.available) {", main_js)

        # P2-1: maker-checker enabled copy only when canDecide; self warning is
        # merged and the duplicate note is absent for self-blocked creators.
        self.assertIn("if (gov.makerChecker && !gov.selfApproval) {", main_js)
        self.assertIn('"data-can-decide": gov.canDecide ? "true" : "false"', main_js)
        self.assertIn('"data-self-blocked": "false"', main_js)
        self.assertIn("wbApprovalMakerCheckerNoteBlocked", main_js)
        self.assertIn("wbApprovalSelfWarningMerged", main_js)
        self.assertNotIn("wbApprovalSelfBlocked", main_js)
        self.assertIn('"data-self-blocked": "true"', main_js)
        self.assertIn('"data-maker-checker": "true"', main_js)
        self.assertIn("wbApprovalDecisionsDisabled", main_js)

        # P2-2: zh Q6/handoff labels, tokens, booleans; no English literals in
        # the native Q6/handoff renderers.
        for token in (
            '"wbContextHead": "清单 {manifestId} · 目标 v{goalVersion}"',
            '"wbContextIncludedBadge": "已纳入 {count}"',
            '"wbContextOmittedBadge": "已省略 {count}"',
            '"wbContextEvidenceSummary": "已纳入 {included}{breakdown} · 已省略 {omitted} · 摘要来源 {sources}"',
            '"wbContextTokenEstimate": "约 {value} 词元{method}"',
            '"wbContextTokenNotReported": "未报告"',
            '"wbHandoffApprovalMeta": "决定引用 {decisionRef} · 审批版本 {approvalRev} · 创建 {created} · 更新 {updated}"',
            '"wbHandoffAssertionsSummary": "总计 {total} · 通过 {pass} · 失败 {fail} · 未知 {unknown} · 缺失 {missing}"',
            '"wbBoolTrue": "是"',
            '"wbBoolFalse": "否"',
        ):
            self.assertIn(token, i18n, token)
        self.assertIn("function wbContextKindText(kind)", main_js)
        self.assertIn("function wbContextTokenText(summary)", main_js)
        self.assertIn("function wbBoolText(value)", main_js)
        self.assertIn("wbHandoffApprovalMeta", main_js)
        self.assertIn("wbContextEvidenceSummary", main_js)
        self.assertNotIn("goal v${summary.goalVersion}", main_js)
        self.assertNotIn('`included ${summary.includedCount}', main_js)
        self.assertNotIn('`decisionRef ${approval.decisionRef', main_js)
        self.assertIn('"data-token-known": summary.tokenEstimateKnown ? "true" : "false"', main_js)

        # P2-3: stale workspace header note replaced with native workbench +
        # Stage 3B controls wording; create note no longer claims cards below.
        self.assertIn("workspaceLegacyNote", i18n)
        self.assertIn("workspaceCreateNote", i18n)
        self.assertIn("newTaskLegacyNote", main_js)
        self.assertIn('t("workspaceCreateNote")', main_js)
        self.assertNotIn("remain below until Stage 3", i18n)
        self.assertNotIn("remain below until Stage 3", readme)
        self.assertNotIn("保留在下方，直至阶段 3", i18n)
        self.assertIn("native task workbench", i18n)
        self.assertIn("原生任务工作台", i18n)

        # P2-4: empty legacy-controls wrapper hidden (hidden + data-empty),
        # label/note hidden with it; still shown when a legacy control card is
        # visible.
        self.assertIn("function legacyControlsVisible()", main_js)
        self.assertIn("function updateLegacyControlsVisibility()", main_js)
        self.assertIn("wrapper.hidden = empty;", main_js)
        self.assertIn('wrapper.dataset.empty = empty ? "true" : "false";', main_js)
        self.assertIn("updateLegacyControlsVisibility();", main_js)
        self.assertIn("#consoleLegacyControls[hidden]", css)
        self.assertIn("display: none !important;", css)
        self.assertIn('["goalRevisionCard", "taskControlCard", "takeoverCard", "steerCard"]', main_js)

        # P2-5: handoff missing numeric/boolean fields stay null (render —, not
        # 0), booleans localize with data-value, missing sections are explicit.
        self.assertIn("function wbBoolText(value)", main_js)
        self.assertIn("function wbMissingText(value)", main_js)
        self.assertIn('wbField("wbHandoffBundleEligible", wbBoolText(p.priorBundleEligible)', main_js)
        self.assertIn('wbField("wbHandoffPriorApprovalCount", wbMissingText(p.priorApprovalCount)', main_js)
        self.assertIn('wbField("wbHandoffPriorManifestCount", wbMissingText(p.manifestCount)', main_js)
        self.assertIn('wbField("wbHandoffTruncated", wbBoolText(truncatedValue)', main_js)
        self.assertIn("wbHandoffManifestsUnknown", main_js)
        self.assertIn("wbHandoffEffectsUnknown", main_js)
        self.assertIn("priorApprovalCount === null", main_js)
        self.assertIn("assertionSummary.total === null", workbench_js)
        self.assertIn("priorApprovalCount === null", workbench_js)
        self.assertIn("handoffNumber = (value) =>", workbench_js)
        self.assertNotIn('wbField("wbHandoffPriorApprovalCount", String', main_js)
        self.assertNotIn('wbField("wbHandoffPriorManifestCount", String', main_js)
        self.assertNotIn('p.truncated ? "true" : "false"', main_js)

        # 5b: changed-Q9 focus wording aligned with S2-D23.
        self.assertIn("deferred S2-D23", readme)
        self.assertIn("Changed-content", readme)
        self.assertIn("rebuild restoration via `data-focus-key` is best-effort", readme)
        self.assertNotIn("a changed Q9 payload restores focus/selection to the same stage", readme)

        # README documents the review-fix contract + reevaluation scope.
        for token in (
            "holdEligibility(task)",
            "#consoleHoldUnavailable",
            "data-hold-available",
            "retrying",
            "Error retention",
            "reloads the detail while the notice stays",
            "merged self-block warning",
            "wbHandoffManifestsUnknown",
            "empty label/note",
            "Header note",
            "--stage3a",
        ):
            self.assertIn(token, readme, token)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_stage3b_behavior_script(self):
        script = TEST_DIR / "stage3b_behavior.mjs"
        result = subprocess.run(
            ["node", str(script)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("Stage 3B behaviour checks passed", result.stdout)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_solo_experience_behavior_script(self):
        script = TEST_DIR / "solo_experience_behavior.mjs"
        result = subprocess.run(
            ["node", str(script)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("solo experience checks passed", result.stdout)

    def test_stage3b_static_contract(self):
        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        main_js = console_source()
        stage3b_js = stage3b_source()
        i18n = i18n_source()
        css = console_css_source()
        server_py = web_server_source()
        sw_js = (web_dir / "sw.js").read_text()
        readme = (web_dir / "README.md").read_text()

        # Module wiring + static route/precache.
        self.assertIn('from "../core/stage3b.js"', main_js)
        self.assertIn('"/console/core/stage3b.js"', server_py)
        self.assertIn('"/console/core/stage3b.js"', sw_js)
        for token in (
            "goalRevisionEligibility",
            "goalIdempotencyKey",
            "goalSubmitSpec",
            "buildCompilerRequest",
            "diffGoals",
            "validateGoalDraft",
            "controlEligibility",
            "controlSubmitSpec",
            "controlIdempotencyKey",
            "retryIdempotencyKey",
            "retryableStopping",
            "steerEligibility",
            "steerBody",
            "prepareSteerAttempt",
            "takeoverEligibility",
            "takeoverBody",
            "prepareTakeoverAttempt",
            "normalizeTakeoverProgress",
            "takeoverErrorInfo",
            "goalErrorInfo",
            "controlErrorInfo",
            "steerErrorInfo",
        ):
            self.assertIn(token, stage3b_js, token)

        # Native Stage 3B containers/selectors inside #consoleWorkspace.
        for token in (
            'id: "consoleGoalRevision"',
            'id: "consoleControls"',
            'id: "consoleSteer"',
            'id: "consoleTakeover"',
            'data-wb-section": "goal"',
            'data-wb-section": "controls"',
            'data-wb-section": "steer"',
            'data-wb-section": "takeover"',
            "consoleGoalRevisionUnavailable",
            "consoleGoalCurrent",
            "consoleGoalReason",
            "consoleGoalInstruction",
            "consoleGoalAllowRows",
            "consoleGoalDenyRows",
            "consoleGoalAcceptanceRows",
            "consoleGoalSourceRows",
            "consoleGoalRequirement",
            "consoleGoalCompileButton",
            "consoleGoalCandidate",
            "consoleGoalApplyCandidate",
            "consoleGoalDiff",
            "consoleGoalJsonDrawer",
            "consoleGoalJson",
            "consoleGoalApplyJson",
            "consoleGoalPreflight",
            "consoleGoalStale",
            "consoleGoalReset",
            "consoleGoalSubmit",
            "consoleGoalNotice",
            "consoleGoalError",
            "consoleControlsTitle",
            "consoleControlsNote",
            "consoleControlsBusy",
            "consoleControlsUnavailable",
            "consoleControlStop",
            "consoleControlCancel",
            "consoleControlReplan",
            "consoleControlRetry",
            "consoleControlRetryStop",
            "consoleControlRetryCancel",
            "consoleControlSubmitHint",
            "consoleControlReceipt",
            "consoleControlStatus",
            "consoleControlNotice",
            "consoleControlError",
            "consoleSteerTitle",
            "consoleSteerNote",
            "consoleSteerInput",
            "consoleSteerSend",
            "consoleSteerReceipt",
            "consoleSteerNotice",
            "consoleSteerError",
            "consoleTakeoverTitle",
            "consoleTakeoverNote",
            "consoleTakeoverProgress",
            "consoleTakeoverProgressDetails",
            "consoleTakeoverReview",
            "consoleTakeoverSubmitHint",
            "consoleTakeoverSummary",
            "consoleTakeoverTargets",
            "consoleTakeoverNotice",
            "consoleTakeoverError",
            "consoleTakeoverUnavailable",
            "consoleTakeoverRefreshNodes",
            "goal-add-clause",
            "goal-remove-clause",
            "goal-add-ref",
            "goal-remove-ref",
            "goal-compile",
            "goal-apply-candidate",
            "goal-apply-json",
            "goal-reset",
            "goal-submit",
            "control-open",
            "control-retry",
            "steer-send",
            "takeover-review",
            "takeover-refresh-nodes",
            "openGoalConfirm",
            "openControlConfirmDialog",
            "openSteerConfirm",
            "openTakeoverConfirm",
            "openHoldConfirm",
            "consoleGoalAdvancedClauses",
            "consoleGoalComposerTitle",
            "consoleGoalReasonEchoHint",
            "consoleGoalSubmitHint",
            "consoleSteerForm",
            "consoleSteerInterrupt",
            "consoleSteerInterruptHint",
            "wbSteerSubmitHint",
            "consoleTakeoverForm",
            "consoleTakeoverSubmitHint",
            "data-goal-clause",
            "data-goal-field",
            "data-goal-ref",
            "data-wb-takeover",
            "data-goal-preflight",
            "data-goal-diff",
        ):
            self.assertIn(token, main_js, token)

        # P1-1: no nullable nodes may reach append/replaceChildren in the 3B
        # renderers (no literal "null"/"nullnull"/"undefined" text).
        for token in (
            "function compactNodes(items = [])",
            "function appendClean(node, ...items)",
            "function replaceChildrenClean(node, ...items)",
            "function stage3bNoticeText(notice)",
            "replaceChildrenClean(container, ...body)",
            "appendClean(box,",
        ):
            self.assertIn(token, main_js, token)
        stage3b_render = console_modules(
            "panels/control.js", "panels/goal.js", "panels/steer.js", "panels/takeover.js",
        )
        self.assertNotIn("container.replaceChildren(...body)", stage3b_render)
        self.assertGreaterEqual(stage3b_render.count("replaceChildrenClean(container, ...body)"), 6)
        self.assertGreaterEqual(stage3b_render.count("appendClean(box,"), 2)
        # P1-2: absent latestTakeover is "none", not malformed; only real
        # non-null malformed payloads render the malformed alert.
        self.assertIn("if (raw === null || raw === undefined) return { status: \"none\", preview: null, warnings: [] };", stage3b_js)
        self.assertIn('if (latestNorm.status === "malformed") {', main_js)
        self.assertNotIn('if (latestNorm && latestNorm.status === "malformed")', main_js)
        self.assertIn("const latestNorm = normalizeTakeoverProgress(task.latestTakeover);", main_js)
        # P2: steer validation maps the real key/code (not always Empty), and
        # clears the error DOM on input.
        self.assertIn('key: "wbSteerValidationLong"', main_js)
        self.assertIn('key: "wbSteerValidationEmpty"', main_js)
        self.assertIn('key: "wbSteerValidationNul"', main_js)
        self.assertIn("per.error = errorObj;", main_js)
        self.assertIn("per.error = null;", main_js)
        self.assertIn('const errNode = byId("consoleSteerError");', main_js)
        # P2: notices store key+params (+ phaseRaw) so a locale switch re-renders.
        for token in (
            'key: "wbGoalNotice"',
            'key: "wbSteerNotice"',
            'key: "wbTakeoverNoticeCross"',
            'key: "wbTakeoverNoticeSame"',
            "phaseRaw:",
            "stage3bNoticeText(per.notice)",
            'stage3bNoticeBox("consoleGoalNotice", stage3bNoticeText(per.notice))',
            'stage3bNoticeBox("consoleControlNotice", stage3bNoticeText(per.notice))',
            'stage3bNoticeBox("consoleSteerNotice", stage3bNoticeText(per.notice))',
            'stage3bNoticeBox("consoleTakeoverNotice", stage3bNoticeText(per.notice))',
        ):
            self.assertIn(token, main_js, token)
        # P2: empty source-ref rows survive typing, block submit, and are
        # filtered from the submit payload/diff/compiler base.
        self.assertIn('normalizeSourceRef(item) || { ref: "", locator: "" }', stage3b_js)
        self.assertIn("goal.sourceRefs = goal.sourceRefs.filter((item) => text(item && item.ref, 256));", stage3b_js)
        self.assertIn("const nonEmptySource = (list) =>", stage3b_js)
        # Accessibility/mobile guards from the Stage 3B review.
        self.assertIn('"aria-label": t("wbGoalJsonLabel")', main_js)
        self.assertIn("min-height: 44px;", css)
        self.assertIn("#consoleTakeover .ac-wb-select", css)
        # P2: no duplicate i18n keys in either locale dictionary.
        import re as _re
        split_at = i18n.find("\n  zh: {")
        self.assertGreater(split_at, 0)
        for part in (i18n[:split_at], i18n[split_at:]):
            keys = [
                (m.group(1) or m.group(2))
                for m in _re.finditer(r'^    (?:"([^"]+)"|([A-Za-z0-9_]+)):', part, _re.M)
            ]
            duplicates = sorted({k for k in keys if keys.count(k) > 1})
            self.assertEqual(duplicates, [], f"duplicate i18n keys: {duplicates}")

        # Existing APIs only; no new backend routes.
        self.assertIn('bridge.api("/v1/goals/compile"', main_js)
        self.assertIn("/v1/tasks/${encodeURIComponent(task.taskId)}/goals", main_js)
        self.assertIn("/v1/tasks/${encodeURIComponent(task.taskId)}/commands", main_js)
        self.assertIn("/v1/tasks/${encodeURIComponent(task.taskId)}/takeover", main_js)
        self.assertIn("/v1/projects/${encodeURIComponent(project)}/nodes", main_js)
        # Server static allowlist only adds the new console module; no API route changes.
        self.assertNotIn('"/api/v1/goals/compile"', server_py)
        self.assertNotIn('"/api/v1/tasks/{taskId}/goals"', server_py)
        # Body/key parity + server authority: no optimistic mutation, no auto-submit.
        self.assertIn("goalSubmitSpec(task, draft.goal, draft.reason)", main_js)
        self.assertIn("controlSubmitSpec(task, pending.kind, reason, { retry: Boolean(pending.retry) })", main_js)
        self.assertIn("prepareSteerAttempt(per.attempt, task, raw, per.serial)", main_js)
        self.assertIn("prepareTakeoverAttempt(per.attempt, task, rawReason, targetId, per.serial)", main_js)
        self.assertIn("takeoverBody(task, rawReason, targetId)", main_js)
        self.assertIn("steerBody(task, raw)", main_js)
        self.assertIn("goalErrorInfo(error)", main_js)
        self.assertIn("controlErrorInfo(error)", main_js)
        self.assertIn("steerErrorInfo(error)", main_js)
        self.assertIn("takeoverErrorInfo(error)", main_js)
        self.assertNotIn("currentTask.phase =", main_js)
        self.assertNotIn('task.phase = "STOPPING"', main_js)
        self.assertNotIn('task.phase = "QUEUED"', main_js)
        self.assertNotIn("innerHTML =", main_js)
        self.assertNotIn("insertAdjacentHTML", main_js)
        # No auto-submit: submit actions only invoked from explicit handlers.
        self.assertIn('if (action === "goal-submit") return void openGoalConfirm(task);', main_js)
        self.assertIn('if (action === "control-open") return void openControlConfirmDialog(task, actionEl.getAttribute("data-control-kind"), { retry: false });', main_js)
        self.assertIn('if (action === "steer-send") return void openSteerConfirm(task);', main_js)
        self.assertIn('if (action === "takeover-review") return void openTakeoverConfirm(task);', main_js)
        # Stage 6B: inline bespoke confirmations are gone; all writes open the
        # shared #consoleConfirmDialog.
        self.assertNotIn("consoleControlConfirm", main_js)
        self.assertNotIn("consoleTakeoverConfirm", main_js)
        self.assertNotIn("consoleTakeoverCheckbox", main_js)
        self.assertIn('openConfirmDialog(', main_js)

        # Legacy control retirement: native default hides wrapper/cards; fallback
        # toggle + ?legacy=1 keep legacy DOM/JS intact; obsolete copy removed.
        self.assertIn("body.console-workspace:not(.console-legacy-cards) #consoleLegacyControls", css)
        self.assertIn("#consoleLegacyControls[hidden]", css)
        self.assertIn("const fallback = Boolean(wb && wb.legacyCards);", main_js)
        self.assertIn("const empty = !fallback || !legacyControlsVisible();", main_js)
        self.assertIn("wb.legacyCards = !wb.legacyCards;", main_js)
        self.assertIn("legacy-mode", css)
        self.assertIn("?legacy=1", readme)
        self.assertNotIn("Stage 3B migration", i18n)
        self.assertNotIn("旧版控制（Stage 3B 迁移）", i18n)
        self.assertNotIn("remain legacy controls until Stage 3B", i18n)
        self.assertIn("Legacy operation cards (fallback)", i18n)
        self.assertIn("旧版操作卡片（回退）", i18n)
        # Stage 3A cards/sections remain present and untouched.
        for token in (
            'id: "consoleWorkbenchOverview"',
            'id: "consoleApprovals"',
            'id: "consoleActivity"',
            'id: "consoleContextAudit"',
            'id: "consoleHandoff"',
            "consoleWorkbenchWhereNow",
            "consoleHoldButton",
            "consoleApprovalChoices",
            "consoleDecisionNotice",
        ):
            self.assertIn(token, main_js, token)

        # i18n coverage for Stage 3B both locales.
        for key in (
            "wbGoalTitle",
            "wbGoalUnavailable",
            "wbGoalErrorVersion",
            "wbGoalDiffTitle",
            "wbGoalApplyCandidate",
            "wbControlsTitle",
            "wbControlConfirmStop",
            "wbControlConfirmCancelRun",
            "wbControlConfirmReplan",
            "wbControlRetryStop",
            "wbControlErrorNotRetryable",
            "wbControlStateSTOPPING_DEGRADED",
            "wbSteerTitle",
            "wbSteerNote",
            "wbSteerInterrupt",
            "wbSteerInterruptHint",
            "wbSteerStatusAPPLIED",
            "wbSteerErrorInProgress",
            "wbTakeoverTitle",
            "wbTakeoverConfirmCross",
            "wbTakeoverStateEXPORT_PENDING",
            "wbTakeoverErrorTarget",
            "wbTakeoverConfirmStale",
        ):
            self.assertGreaterEqual(i18n.count(f'"{key}":'), 2, key)

        # README documents the Stage 3B contract/limits/retirement/submit rules.
        for token in (
            "Stage 3B: native goal revision, controls, steer and takeover",
            "consoleGoalRevision",
            "consoleControls",
            "consoleSteer",
            "consoleTakeover",
            "ui-goal:",
            "ui-control:",
            "ui-control-retry:",
            "ui-steer:",
            "ui-takeover:",
            "EXPORT_PENDING",
            "STOPPING retry",
            "in-memory per open console session",
            "literal `null`",
            "false malformed",
            "source-ref rows",
            "Legacy operation cards (fallback)",
            "--stage3b",
            "no optimistic",
        ):
            self.assertIn(token, readme, token)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_workbench_behavior_script(self):
        script = TEST_DIR / "workbench_behavior.mjs"
        result = subprocess.run(
            ["node", str(script)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("workbench behaviour checks passed", result.stdout)

    def test_stage3a_static_contract(self):
        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        main_js = console_source()
        workbench_js = workbench_source()
        i18n = i18n_source()
        css = console_css_source()
        html = (web_dir / "index.html").read_text()
        server_py = web_server_source()
        sw_js = (web_dir / "sw.js").read_text()
        readme = (web_dir / "README.md").read_text()

        # Module wiring + static route/precache.
        self.assertIn('from "../core/workbench.js"', main_js)
        self.assertIn('"/console/core/workbench.js"', server_py)
        self.assertIn('"/console/core/workbench.js"', sw_js)
        for token in (
            "approvalGovernance",
            "decisionRequestBody",
            "decisionIdempotencyKey",
            "holdRequestBody",
            "holdIdempotencyKey",
            "normalizeApprovalPreview",
            "normalizeActivityPage",
            "normalizeContextAuditPage",
            "normalizeHandoffForTask",
            "deriveWorkbenchInsight",
            "mapDecisionError",
            "mapHoldError",
            "isServerChoice",
        ):
            self.assertIn(token, workbench_js, token)

        # Native workbench sections and placement inside #consoleWorkspace.
        for token in (
            'id: "consoleWorkbenchOverview"',
            'id: "consoleApprovals"',
            'id: "consoleActivity"',
            'id: "consoleContextAudit"',
            'id: "consoleHandoff"',
            'id: "consoleLegacyCardsToggle"',
            '"data-wb-action": "toggle-legacy-cards"',
            '"data-wb-action": action',
            'action === "hold"',
            'action === "select-approval"',
            'action === "decide"',
            'action === "refresh-activity"',
            'action === "refresh-context"',
            "consoleWorkbenchOverviewTitle",
            "consoleWorkbenchDerivedNote",
            "consoleWorkbenchWhereNow",
            "consoleWorkbenchWaitingFor",
            "consoleWorkbenchNextStep",
            "consoleWorkbenchBlockedReason",
            "consoleOverviewHandoffSummary",
            "consoleHoldButton",
            "consoleHoldNotice",
            "consoleHoldError",
            "consoleApprovalList",
            "consoleApprovalDetail",
            "consoleApprovalDetailTitle",
            "consoleApprovalDetailError",
            "consoleApprovalDetailRetry",
            "consoleApprovalPreview",
            "consoleApprovalPreviewNote",
            "consoleApprovalPreviewMalformed",
            "consoleApprovalPreviewFiles",
            "consoleApprovalSelfWarning",
            "consoleApprovalAlreadyDecided",
            "consoleApprovalNotExecutable",
            "consoleApprovalMakerCheckerNote",
            "consoleApprovalChoices",
            "consoleApprovalChoicesEmpty",
            "consoleDecisionStatus",
            "consoleDecisionError",
            "consoleDecisionNotice",
            "consoleActivityNote",
            "consoleActivityRefresh",
            "consoleActivityList",
            "consoleActivityError",
            "consoleActivityRetry",
            "consoleContextAuditNote",
            "consoleContextAuditRefresh",
            "consoleContextAuditList",
            "consoleContextAuditError",
            "consoleContextAuditRetry",
            "consoleHandoffNote",
            "consoleHandoffBundle",
            "consoleHandoffAssertions",
            "consoleHandoffApprovals",
            "consoleHandoffManifests",
            "consoleHandoffInstructions",
            "consoleHandoffEffects",
            "consoleHandoffWarnings",
            "consoleHandoffMalformed",
            "data-wb-section",
            "data-wb-overview",
            "data-wb-derived",
            "data-wb-approval",
            "data-wb-detail",
            "data-wb-preview",
            "data-preview-file",
            "data-wb-diff-text",
            "data-wb-event",
            "data-wb-context",
            "data-wb-handoff",
            "data-approval-row",
            "data-approval-id",
            "data-choice",
            "data-decision-row",
            "data-preview-state",
            "isolatedApprovalError",
            "wbHoldErrorTitle",
        ):
            self.assertIn(token, main_js, token)

        # Existing APIs only; decision/hold body + idempotency parity, server
        # choices only, no optimistic state mutation in the browser.
        self.assertIn("/v1/approvals/${encodeURIComponent(approvalId)}/decisions", main_js)
        self.assertIn("/v1/tasks/${encodeURIComponent(task.taskId)}/hold", main_js)
        self.assertIn("/v1/tasks/${encodeURIComponent(taskId)}/events?limit=", main_js)
        self.assertIn("/v1/tasks/${encodeURIComponent(taskId)}/context-manifests?limit=", main_js)
        self.assertIn("decisionRequestBody(approval, choice, reasonNormalized.text, annotationPlan.annotations)", main_js)
        self.assertIn("decisionIdempotencyKey(approval, choice)", main_js)
        self.assertIn("holdRequestBody(", main_js)
        self.assertIn("holdIdempotencyKey(task)", main_js)
        self.assertIn("isServerChoice(approval, choice)", main_js)
        self.assertIn("partitionApprovalChoices(serverChoices, gov.kind, { canDecide: gov.canDecide })", main_js)
        self.assertIn("approvalDefaultChoiceButton(choice, { gov, activeDecision })", main_js)
        # Task-switch race guard: a superseded openWorkspace result/error never
        # overwrites a newer workspace (delayed detail settles late).
        self.assertIn("workspaceOpenSeq", main_js)
        self.assertIn("const openSeq = ++workspaceOpenSeq;", main_js)
        self.assertIn("openSeq !== workspaceOpenSeq", main_js)
        self.assertIn("state.workspace.taskId !== safeTask", main_js)
        self.assertIn('(state.workspace.approvalId || "") !== safeApproval', main_js)
        # Bridge-level guard: superseded openTask/openApproval must not clear
        # the newer task's auto-discovered approval/inputs (task-switch race).
        app_js = classic_source()
        self.assertIn("taskOpenSeq", app_js)
        self.assertIn("approvalOpenSeq", app_js)
        self.assertIn('error: "stale task load"', app_js)
        self.assertIn('error: "stale approval load"', app_js)
        self.assertIn("openToken !== taskOpenSeq", app_js)
        self.assertIn("openToken !== approvalOpenSeq", app_js)
        self.assertIn("if (openToken === taskOpenSeq) deepLinkInitializing = previous;", app_js)
        self.assertIn("if (openToken === approvalOpenSeq) deepLinkInitializing = previous;", app_js)
        self.assertNotIn("currentApproval.state =", main_js)
        self.assertNotRegex(main_js, r"\btask\.phase\s*=(?!=)")
        self.assertNotIn("/* optimistic", main_js)
        self.assertIn("no optimistic state", workbench_js)
        self.assertNotIn("innerHTML =", main_js)
        self.assertNotIn("insertAdjacentHTML", main_js)
        self.assertNotIn("document.write", main_js)
        # No raw preview/artifact/manifest or boundFacts serialization sinks.
        self.assertNotIn("JSON.stringify(raw", main_js)
        self.assertNotIn("artifactRef", main_js)
        self.assertNotIn("manifest_json", main_js)
        self.assertNotIn("boundFacts.preview.toString", main_js)

        # Derived insight / no fake AI/ETA/percentages; explicit advisory notes.
        self.assertIn("deriveWorkbenchInsight({ task, sop: sopData, evidence: evidenceData", main_js)
        self.assertIn("wbOverviewDerivedNote", main_js)
        self.assertIn("wbActivityNote", main_js)
        self.assertIn("wbContextNote", main_js)
        self.assertIn("wbHandoffNote", main_js)
        self.assertIn("wbPreviewNote", main_js)
        self.assertIn("Legacy operation cards (fallback)", i18n)
        self.assertIn("wbLegacyControlsLabel", i18n)
        self.assertIn("wbLegacyCardsShow", i18n)
        self.assertIn("wbLegacyCardsHide", i18n)

        # Legacy migration: wrapper around P3/P4/P6/steer, label, migrated cards
        # hidden in native default via CSS but DOM intact, ?legacy=1 full fallback.
        for token in (
            'id="consoleLegacyControls"',
            'id="consoleLegacyControlsLabel"',
            'id="taskControlCard"',
            'id="takeoverCard"',
            'id="steerCard"',
            'id="goalRevisionCard"',
            'id="legacyTaskSection"',
            'id="legacyApprovalSection"',
            'id="legacyLogSection"',
            'id="handoffCard"',
            'id="contextAuditCard"',
        ):
            self.assertIn(token, html, token)
        self.assertIn("body.console-workspace:not(.console-legacy-cards) #legacyTaskSection", css)
        self.assertIn("body.console-workspace:not(.console-legacy-cards) #legacyApprovalSection", css)
        self.assertIn("body.console-workspace:not(.console-legacy-cards) #legacyLogSection", css)
        self.assertIn("body.console-workspace:not(.console-legacy-cards) #handoffCard", css)
        self.assertIn("body.console-workspace:not(.console-legacy-cards) #contextAuditCard", css)
        self.assertIn("body.console-workspace #consoleLegacyControls", css)
        self.assertIn("body.console-create #consoleLegacyControls", css)
        self.assertIn("body.legacy-mode #consoleLegacyControls", css)
        self.assertIn("consoleLegacyCardsToggle", main_js)
        self.assertIn("console-legacy-cards", main_js)
        # Legacy fallback 390 safety: approval/handoff summaries wrap; legacy
        # create-form policy labels wrap at narrow widths.
        self.assertIn("#approvalCard .summary > div", css)
        self.assertIn("#handoffCard .handoff-summary > div", css)
        self.assertIn("#legacyCreateSection label.inline", css)
        self.assertIn("overflow-wrap: anywhere", css)
        self.assertIn('class="ac-legacy-controls"', html)

        # i18n coverage (both locales) for kind/state/choice/notes/errors.
        for key in (
            "wbOverviewTitle",
            "wbKindCorrection",
            "wbKindFinal",
            "wbStatePending",
            "wbStateDecided",
            "wbChoiceAccept",
            "wbChoiceCorrect",
            "wbErrorSelfApproval",
            "wbErrorAlreadyDecided",
            "wbErrorConflict",
            "wbHoldErrorConflict",
            "wbHoldErrorInvalidState",
            "wbPreviewNote",
            "wbPreviewMalformed",
            "wbActivityNote",
            "wbContextNote",
            "wbHandoffNote",
            "wbHandoffUnavailable",
            "wbLegacyControlsLabel",
        ):
            self.assertGreaterEqual(i18n.count(f'"{key}":'), 2, key)

        # README documents the Stage 3A workbench contract/limits/fallback.
        for token in (
            "Stage 3A",
            "consoleWorkbenchOverview",
            "consoleApprovals",
            "consoleActivity",
            "consoleContextAudit",
            "consoleHandoff",
            "consoleLegacyControls",
            "consoleLegacyCardsToggle",
            "legacy cards",
            "Hold",
            "server-provided choices",
            "no optimistic",
            "Q2",
            "Q6",
            "latestHandoff",
            "?legacy=1",
            "Stage 3B",
            "advisory",
        ):
            self.assertIn(token, readme, token)
