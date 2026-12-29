"""Diff for WebClientTests."""

import json
import re
import shutil
import subprocess
import unittest

from .sources import (
    TEST_DIR,
    WEB_DIR,
    console_css_source,
    console_modules,
    console_source,
    function_source,
    i18n_source,
    workbench_source,
    web_server_source,
)


class DiffCases:
    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_stage7a_behavior_script(self):
        script = TEST_DIR / "stage7a_behavior.mjs"
        result = subprocess.run(
            ["node", str(script)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("Stage 7A behaviour checks passed", result.stdout)

    def test_stage7a_static_contract(self):
        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        main_js = console_source()
        review_js = (console_dir / "core" / "review.js").read_text()
        i18n = i18n_source()
        css = console_css_source()
        readme = (web_dir / "README.md").read_text()
        sw_js = (web_dir / "sw.js").read_text()
        server_py = web_server_source()

        # ---------------- Pure module
        self.assertIn('export function parseFileDiff(diffText)', review_js)
        self.assertIn("export const REVIEW_COMMENT_MAX_CHARS = 500;", review_js)
        self.assertIn("export const REVIEW_COMMENTS_MAX = 12;", review_js)
        self.assertIn('export const DIFF_NARROW_MAX = 700;', review_js)
        for token in (
            "export function foldHunkRows(", "export function foldFileHunks(", "export function collectChanges(",
            "export function stepChangeIndex(", "export function visualizeWhitespace(", "export function effectiveDiffMode(",
            "export function formatCommentAnchor(", "export function commentAnchorLabel(",
            "export function reviewMemoryKey(", "export function addReviewComment(",
            "export function updateReviewComment(", "export function deleteReviewComment(",
            "export function setReviewCommentResolved(", "export function selectRow(",
            "export function extendSelection(", "export function toggleViewed(",
            "export function viewedProgress(", "export function composeReviewBatch(",
            "export function pendingApprovalSummary(", "export function normalizeReviewCommentText(",
        ):
            self.assertIn(token, review_js, token)
        # Pure module stays DOM/network/storage-free.
        for forbidden in ("document.", "window.", "fetch(", "localStorage", "sessionStorage", "XMLHttpRequest", "bridge."):
            self.assertNotIn(forbidden, review_js, forbidden)

        # ---------------- Viewer in main.js
        for token in (
            'id: "consoleReviewDiff"',
            'id: "consoleReviewDiffSummary"',
            'id: "consoleReviewViewedProgress"',
            'id: "consoleReviewCommentCount"',
            'id: "consoleReviewProgressNote"',
            'id: "consoleReviewDiffToolbar"',
            'id: "consoleDiffPrevChange"', 'id: "consoleDiffNextChange"', 'id: "consoleDiffChangePosition"',
            'id: "consoleDiffWrapToggle"', 'id: "consoleDiffWhitespaceToggle"',
            'id: "consoleDiffModeUnified"', 'id: "consoleDiffModeSplit"', 'id: "consoleDiffF7Hint"',
            'id: "consoleDiffExpandAll"', 'id: "consoleDiffCollapseAll"',
            'id: "consoleReviewFileList"', 'id: "consoleReviewNextUnviewed"', 'id: "consoleReviewViewedReset"',
            'id: "consoleReviewSelectionBar"', 'id: "consoleReviewCommentSelected"',
            'id: "consoleReviewExtendUp"', 'id: "consoleReviewExtendDown"', 'id: "consoleReviewClearSelection"',
            'id: "consoleReviewStatus"', 'id: `consoleReviewFileBody-${fileIndex}`',
            'data-review-viewed', 'data-review-file-row', 'data-review-action": "diff-row-comment"',
            'data-review-action": "diff-file-comment"', 'data-review-action": "diff-line-select"',
            'data-review-action": "diff-fold-expand"', 'data-review-action": "diff-file-toggle"',
            'data-review-action": "diff-mode-split"', 'data-review-action": "diff-wrap"',
            'data-review-action": "diff-whitespace"',
            'data-preview-file": "true"', 'data-wb-diff-text": "true"',
            'id: "consoleApprovalPreviewFiles"', 'id: "consoleApprovalPreviewNote"',
            'id: "consoleApprovalPreviewWarnings"', 'id: "consoleApprovalPreviewMalformed"',
            'data-diff-malformed-fallback": "true"', 'data-diff-no-newline": "true"',
            'data-diff-fold": "true"', 'data-diff-expand-fold": "true"', 'data-diff-hunk": "true", "data-hunk-index"',
            'data-review-comment": "true"', 'data-review-comment-anchor": "true"',
            'data-review-comment-text": "true"', 'data-review-comment-resolved": "true"',
            'data-review-action": "comment-edit"', 'data-review-action": "comment-delete"',
            'resolved ? "comment-reopen" : "comment-resolve"',
            'data-review-action": "comment-save"', 'data-review-action": "comment-cancel"',
        ):
            self.assertIn(token, main_js, token)

        # ---------------- Comments/composer/sheet/batch/queue
        for token in (
            'id: "consoleReviewCommentComposer"', 'id: "consoleReviewCommentInput"',
            'counter: "consoleReviewCommentCounter"', 'error: "consoleReviewCommentError"',
            'id: "consoleReviewCommentSave"', 'id: "consoleReviewCommentCancel"',
            'id: "consoleReviewCommentSheetDialog"', 'id: "consoleReviewCommentSheetBackdrop"',
            'id: "consoleReviewCommentSheetPanel"', 'id: "consoleReviewCommentSheetInput"',
            'counter: "consoleReviewCommentSheetCounter"', 'error: "consoleReviewCommentSheetError"',
            'id: "consoleReviewCommentSheetSave"', 'id: "consoleReviewCommentSheetCancel"',
            'ctrl.register("reviewComment"', 'cancelReviewComposer({ fromOverlay: true, restoreFocus: restoreFocus !== false })',
            'maxlength: String(REVIEW_COMMENT_MAX_CHARS)',
            "REVIEW_COMMENTS_MAX",
            'function openReviewComposer(', 'function saveReviewComposer(', 'function handleReviewCommentAction(',
            'function updateReviewComposerDom(', 'function renderReviewCommentSheet(',
            'id: "consoleReviewBatch"', 'id: "consoleReviewBatchSummary"',
            'id: "consoleReviewBatchSend"', 'id: "consoleReviewBatchPreview"',
            'id: "consoleReviewBatchCopy"', 'id: "consoleReviewBatchUseGoal"', 'id: "consoleReviewBatchUseSteer"',
            'id: "consoleReviewBatchNote"', 'id: "consoleReviewNoteHonest"',
            'id: "consoleReviewNoteCopy"', 'id: "consoleReviewNoteUseGoal"', 'id: "consoleReviewNoteUseSteer"',
            'id: "consoleReviewNoteInput"', 'id: "consoleReviewNoteFiles"', 'id: "consoleReviewNoteRefs"',
            'id: "consoleReviewNoteFileSelect"', 'id: "consoleReviewNoteLine"', 'id: "consoleReviewNoteAddRef"',
            'composeReviewBatch({', 'function reviewNoteComposedFor(st, approvalId = "")',
            'function applyReviewBatchDom(', 'function handleReviewBatchSend(',
            'id: "consoleReviewQueue"', 'id: "consoleReviewQueueSummary"',
            'id: "consoleNextPendingApproval"', 'data-next-approval-id',
            'renderReviewQueue(', 'pendingApprovalSummary(', 'if (summary.pendingCount < 2) return null;',
            'nextVisibleRow,', 'function reviewVisibleRowIndexes(', 'function reviewFoldKeyForRow(',
            'function reviewEnsureRowVisible(', 'data-review-composer-fallback": "true"',
            'reviewEnsureRowVisible(mem, entry, composer.hunkIndex, composer.endRow)',
            'const target = nextVisibleRow(visible, dir > 0 ? sel.endRow : sel.startRow, dir);',
            'const next = selectRow(',
            'function reviewCanUseShortcut()', 'function openReviewCommentForShortcut()',
            'function navigateReviewChange(', 'key === "F7"',
            'key.toLowerCase() === "c" && reviewCanUseShortcut()',
            'effectiveDiffMode(mem.mode',
            'wb.review = createReviewMemory("")',
        ):
            self.assertIn(token, main_js, token)

        # Fold-boundary selection regression: Extend/Shift-click never land on a
        # folded (hidden) row; upward Shift-click yields the full range.
        self.assertIn("nextVisibleRow", review_js)
        self.assertIn("anchorRow", review_js)
        self.assertIn("if (rowIndex > anchorRow) {", review_js)
        self.assertIn("const anchorRow = prev.anchorRow;", review_js)
        script7a = (web_dir / "tests" / "stage7a_behavior.mjs").read_text()
        for token in ("Shift-click UPWARD", "nextVisibleRow", "folded context: visible-row stepping", "L8-L21", "L21-L26"):
            self.assertIn(token, script7a, token)

        # Overlay controller registration + sheet in stage4 backdrop list.
        self.assertIn('for (const dialog of [palette, dock, shortcuts, confirm, reviewSheet])', main_js)
        self.assertIn('return [offline, palette, dock, shortcuts, confirm, reviewSheet, hint];', main_js)
        # Memory-only: comments/viewed never written to browser storage or server.
        self.assertNotIn("localStorage", main_js)
        self.assertNotIn("sessionStorage", main_js)
        self.assertNotIn("indexedDB", main_js)
        # Existing Stage 5A review-note block remains read-only (no API/storage).
        review_block = console_modules("review/notes.js", "review/note-actions.js")
        for forbidden in ("bridge.api(", "fetch(", "XMLHttpRequest", "localStorage", "sessionStorage", "indexedDB", "/decisions", "/commands", "/goals", ".post(", "sendDecision(", "sendSteer(", "decisionRequestBody", "decisionIdempotencyKey", "location.assign", "window.open"):
            self.assertNotIn(forbidden, review_block, f"Stage 5A review block must not contain {forbidden}")
        # Batch is unresolved-only and appends comments; resolved excluded.
        self.assertIn("const unresolved = (Array.isArray(comments) ? comments : []).filter((c) => c && !c.resolved", review_js)
        self.assertIn("resolvedReviewComments", main_js)
        # HTML/Markdown is never rendered: comments use textContent (el text), no innerHTML.
        self.assertNotIn("innerHTML", review_js)
        self.assertNotIn("dangerouslySetInnerHTML", main_js)
        # F7/c only when non-input & no overlay; Escape cancels composer/selection.
        self.assertIn("if (key === \"F7\" && !event.ctrlKey && !event.metaKey && !event.altKey)", main_js)
        self.assertIn("reviewCanUseShortcut()", main_js)
        self.assertIn("cancelReviewComposer();", main_js)

        # ---------------- i18n en+zh
        split_at = i18n.find("\n  zh: {")
        self.assertGreater(split_at, 0)
        en_part, zh_part = i18n[:split_at], i18n[split_at:]
        keys = [
            "reviewDiffSummary", "reviewDiffViewedProgress", "reviewDiffCommentCount", "reviewDiffCommentCountOne",
            "reviewDiffSessionNote", "reviewDiffPrevChange", "reviewDiffNextChange", "reviewDiffWrap",
            "reviewDiffWhitespace", "reviewDiffModeUnified", "reviewDiffModeSplit", "reviewDiffNarrowHint",
            "reviewDiffFold", "reviewDiffRaw", "reviewDiffMalformed", "reviewCommentTitle",
            "reviewCommentSessionOnly", "reviewCommentOn", "reviewCommentSave", "reviewCommentCancel",
            "reviewCommentEdit", "reviewCommentDelete", "reviewCommentResolve", "reviewCommentReopen",
            "reviewCommentResolved", "reviewCommentEmpty", "reviewCommentTooLong", "reviewCommentLimit",
            "reviewCommentOnSelection", "reviewCommentExtendUp", "reviewCommentExtendDown",
            "reviewCommentClearSelection", "reviewCommentSheetTitle", "reviewCommentSheetHint",
            "reviewCommentSheetSave", "reviewCommentSheetCancel", "reviewBatchTitle", "reviewBatchHonest",
            "reviewBatchSummary", "reviewBatchSend", "reviewBatchSendOne", "reviewBatchCopy",
            "reviewBatchUseGoal", "reviewBatchUseSteer", "reviewBatchDecisionHint", "reviewBatchPreviewTitle",
            "reviewQueueSummary", "reviewQueueEarliest", "reviewQueueNext", "reviewQueueNextHint",
            "reviewNoteHonest",
        ]
        for key in keys:
            self.assertIn(f'"{key}":', en_part, key)
            self.assertIn(f'"{key}":', zh_part, key)
        self.assertIn('"reviewCommentSessionOnly": ' + json.dumps("Session draft — not saved yet. Unresolved non-empty line comments are saved as structured annotations when you record a decision, and become visible to other approvers in approval history. Resolved comments, file-level comments, and comments you don't submit stay in this browser session only. If the note batch is sent as the decision reason, that text is stored with the decision and delivered to the node as untrusted guidance.", ensure_ascii=False) + ',', en_part)
        self.assertIn('"reviewCommentSessionOnly": ' + json.dumps('会话草稿——尚未保存。记录决定时，未解决且非空的行级批注会随决定保存为结构化批注，并在审批历史中对其他审批人可见。已解决批注、文件级批注以及未提交的批注仅保存在本浏览器会话中。若备注批次作为决策原因提交，该文本会随决定保存并作为不可信指导投递给节点。', ensure_ascii=False) + ',', zh_part)
        for part in (en_part, zh_part):
            self.assertIn("reviewBatchHonest", part)
        # Outdated 7A-incompatible claims removed from current honest copy.
        m = re.search(r'"reviewNoteHonest":\s*"([^"]*)"', en_part)
        self.assertIsNotNone(m)
        self.assertNotIn("A3 reason visibility/delivery is not enabled", m.group(1))
        self.assertNotIn("not enabled yet", m.group(1))
        self.assertNotIn("are not stored on the server and are not attached", m.group(1))
        self.assertIn("decision reason", m.group(1))
        self.assertIn("untrusted guidance", m.group(1))
        self.assertIn("never changes permissions or approval authority", m.group(1))
        self.assertIn("not saved until you record a decision", m.group(1))
        self.assertIn("visible to other approvers", m.group(1))
        self.assertIn("session-only", m.group(1))

        # ---------------- CSS
        for token in (
            ".ac-review-diff", ".ac-diff-summary-bar", ".ac-diff-toolbar", ".ac-diff-selection-bar",
            ".ac-diff-tree", ".ac-diff-row", ".ac-diff-row-split", ".ac-diff-line-main",
            '.ac-diff-row[data-selected="true"]', ".ac-diff-comment-btn", ".ac-diff-comment {",
            ".ac-diff-comment-resolved", ".ac-diff-composer", ".ac-review-batch",
            ".ac-review-queue", ".ac-review-sheet", ".ac-review-sheet-panel",
            "#consoleReviewDiff[data-diff-wrap=\"true\"] .ac-diff-code",
            ".ac-diff-row { min-height: 44px; }", ".ac-diff-line-main { min-height: 44px;",
            ".ac-diff-comment-btn {\n    min-height: 44px; min-width: 44px;",
            ".ac-review-sheet-panel { width: 100vw;",
        ):
            self.assertIn(token, css, token)

        # ---------------- Routing / SW / tests / README
        self.assertIn('"/console/core/review.js": (', server_py)
        self.assertIn('"/console/core/review.js",', sw_js)
        self.assertTrue((web_dir / "tests" / "stage7a_behavior.mjs").exists())
        for token in (
            "### Stage 7A: Orca-style review workbench",
            "console/core/review.js",
            "stage7a_behavior.mjs",
            "test_stage7a_static_contract",
            "consoleReviewDiff",
            "consoleReviewCommentComposer",
            "consoleReviewCommentSheetDialog",
            "consoleReviewBatchSend",
            "consoleNextPendingApproval",
            "not saved as structured annotations",
            "Stage 7B-UI",
            "node clients/web/tests/stage7a_behavior.mjs",
            "node quality/ui/run_stage8_checks.mjs",
            "Stage 5B",
            "?legacy=1",
        ):
            self.assertIn(token, readme, token)


    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_stage7b_behavior_and_static_contract(self):
        script = TEST_DIR / "stage7b_behavior.mjs"
        result = subprocess.run(
            ["node", str(script)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("Stage 7B behaviour checks passed", result.stdout)

        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        main_js = console_source()
        workbench_js = workbench_source()
        i18n = i18n_source()
        css = console_css_source()
        readme = (web_dir / "README.md").read_text()
        review_script = (web_dir / "tests" / "review_behavior.mjs").read_text()

        # ---------------- Pure decision-reason helpers
        self.assertIn("export const DECISION_REASON_MAX = 2000;", workbench_js)
        self.assertIn("export function normalizeDecisionReason(raw, max = DECISION_REASON_MAX)", workbench_js)
        self.assertIn("export function decisionRequestBody(approval, choice, reason = \"\", annotations = null)", workbench_js)
        self.assertIn("export function isLongDecisionReason(reason", workbench_js)
        self.assertIn("if (normalized.tooLong) return null;", workbench_js)
        # Stage 15: optional annotations extend the same body builder; empty
        # annotations keep the exact old 4/5-field shape (reason only when set).
        self.assertIn("const body = { ...base };", workbench_js)
        self.assertIn("if (normalized.text) body.reason = normalized.text;", workbench_js)
        self.assertIn("if (list.length) body.annotations = list;", workbench_js)
        self.assertIn("return body;", workbench_js)
        self.assertIn("ui-decision:${singleLine(approval.approvalId, 128)}:${wanted}", workbench_js)
        # approvalQuorum carries reasons; legacy/synthesized rows have none.
        self.assertIn("reason:\n        typeof item.reason === \"string\" && item.reason.trim()", workbench_js)
        self.assertIn("decidedAt: singleLine(approval.decidedAt || approval.updatedAt, 64),\n      reason: \"\",", workbench_js)
        # 422 VALIDATION_ERROR mapped with server message; 409 keeps refresh/no-replay.
        self.assertIn('if (status === 422 || code === "VALIDATION_ERROR") {', workbench_js)
        self.assertIn('key: "wbErrorValidation"', workbench_js)
        self.assertNotIn("localStorage", workbench_js)

        # ---------------- Main wiring: direct positive batch reason, veto reason, history
        for token in (
            "function reviewDecisionBatchFor(task, approvalId) {",
            "const directReason = directApproval",
            "? reviewDecisionBatchFor(directTask, directApproval.approvalId)",
            "void submitWorkbenchDecision(choice, { reason: directReason });",
            "const reasonNormalized = normalizeDecisionReason(options.reason === undefined ? \"\" : options.reason);",
            "if (reasonNormalized.tooLong) {",
            'code: "REASON_TOO_LONG",',
            'key: "wbErrorReasonTooLong",',
            "const body = decisionRequestBody(approval, choice, reasonNormalized.text, annotationPlan.annotations);",
            "const idempotencyKey = decisionIdempotencyKey(approval, choice);",
            "const batchReason = reviewDecisionBatchFor(task, gov.approvalId);",
            'label: t("confirmDecisionReasonLabel", { max: String(DECISION_REASON_MAX) }),',
            'hint: t("confirmDecisionReasonHint"),',
            "required: false,",
            "maxLength: DECISION_REASON_MAX,",
            "value: batchReason,",
            'placeholder: t("confirmDecisionReasonPlaceholder"),',
            '"data-reason-max": String(DECISION_REASON_MAX),',
            "reason: (values && values.reason) || \"\",",
            "const reasonText = typeof decision.reason === \"string\" ? decision.reason : \"\";",
            '"data-has-reason": reasonText ? "true" : "false",',
            '"data-decision-reason": "true"',
            '"data-decision-reason-long": "true"',
            '"data-decision-reason-label": "true"',
            '"data-decision-reason-text": "true"',
            '"data-decision-reason-summary": "true"',
            "isLongDecisionReason(reasonText)",
            't("wbDecisionReasonLongSummary", {',
            "const over = length > max;",
            'if (over) counter.dataset.over = "true";',
        ):
            self.assertIn(token, main_js, token)
        # Veto dialog: optional (not required) reason; no truncation of prefill.
        veto_fn = function_source(main_js, "openDecisionVetoConfirm")
        self.assertIn('"data-confirm-kind": "approval-veto"', veto_fn)
        self.assertIn("required: false", veto_fn)
        self.assertIn("maxLength: DECISION_REASON_MAX", veto_fn)
        self.assertIn("value: batchReason", veto_fn)
        self.assertIn("reason: (values && values.reason) || \"\"", veto_fn)
        # Positive direct path still submits directly (no confirm) with the batch reason.
        decide_start = main_js.find('if (action === "decide") {')
        decide_end = main_js.find('if (action === "refresh-activity"', decide_start)
        decide_fn = main_js[decide_start:decide_end]
        self.assertIn("reviewDecisionBatchFor(directTask, directApproval.approvalId)", decide_fn)
        self.assertIn("void submitWorkbenchDecision(choice, { reason: directReason });", decide_fn)
        # Existing exact-4-field guard in pure review tests remains (empty note).
        self.assertIn("assert.match(beforeKey, /^ui-decision:approval-27:ACCEPT:3:7$/);", review_script)

        # ---------------- i18n: new keys + accurate honest copy in en+zh
        split_at = i18n.find("\n  zh: {")
        self.assertGreater(split_at, 0)
        en_part, zh_part = i18n[:split_at], i18n[split_at:]
        keys = [
            "wbDecisionReasonLabel", "wbDecisionReasonLongSummary", "wbErrorReasonTooLong",
            "wbErrorValidation", "confirmDecisionReasonLabel", "confirmDecisionReasonHint",
            "confirmDecisionReasonPlaceholder",
        ]
        for key in keys:
            self.assertIn(f'"{key}":', en_part, key)
            self.assertIn(f'"{key}":', zh_part, key)
        for part, label in ((en_part, "en"), (zh_part, "zh")):
            for key in ("reviewNoteHonest", "reviewBatchHonest", "reviewBatchNote", "reviewBatchDecisionHint", "confirmVetoConsequence3", "wbApprovalVetoDirectHint"):
                m = re.search(rf'"{key}":\s*"([^"]*)"', part)
                self.assertIsNotNone(m, f"{label} {key}")
                value = m.group(1)
                if label == "en":
                    for stale in ("submits decisions without a reason", "not enabled yet", "A3 reason visibility", "not attached to approval decisions", "submitted without a reason", "review notes are not attached"):
                        self.assertNotIn(stale, value, f"{key} still has stale copy: {stale}")
            _note = re.search(r'"reviewNoteHonest":\s*"([^"]*)"', part).group(1)
            self.assertIn("对其他审批人可见" if label == "zh" else "visible to other approvers", _note)
            self.assertIn("本会话" if label == "zh" else "session-only", _note)
        en_note = re.search(r'"reviewNoteHonest":\s*"([^"]*)"', en_part).group(1)
        for phrase in ("decision reason", "untrusted guidance", "never changes permissions or approval authority", "not saved until you record a decision", "visible to other approvers", "session-only"):
            self.assertIn(phrase, en_note, phrase)
        zh_note = re.search(r'"reviewNoteHonest":\s*"([^"]*)"', zh_part).group(1)
        for phrase in ("决策原因", "不可信指导", "不会改变权限或审批权威", "记录决定前不会保存", "对其他审批人可见", "本会话"):
            self.assertIn(phrase, zh_note, phrase)
        en_veto3 = re.search(r'"confirmVetoConsequence3":\s*"([^"]*)"', en_part).group(1)
        self.assertIn("untrusted guidance", en_veto3)
        self.assertIn("never changes permissions", en_veto3)
        en_hint = re.search(r'"wbApprovalVetoDirectHint":\s*"([^"]*)"', en_part).group(1)
        self.assertIn("decision reason", en_hint)
        self.assertIn("untrusted guidance", en_hint)

        # ---------------- CSS
        for token in (
            ".ac-wb-decision-reason {", ".ac-wb-decision-reason-label {", ".ac-wb-decision-reason-text {",
            "white-space: pre-wrap;", ".ac-wb-decision-reason-details > summary {",
            '.ac-field-counter[data-over="true"]', ".ac-wb-decision-reason-details > summary { min-height: 44px; }",
        ):
            self.assertIn(token, css, token)

        # ---------------- README / tests
        self.assertTrue((web_dir / "tests" / "stage7b_behavior.mjs").exists())
        for token in (
            "### Stage 7B-UI: reviewer decision reasons — send/display\n",
            "stage7b_behavior.mjs",
            "test_stage7b_behavior_and_static_contract",
            "4-field** body",
            "5-field** body",
            "REASON_TOO_LONG",
            "confirmDecisionReasonLabel",
            "data-decision-reason",
            "data-has-reason",
            "wbDecisionReasonLongSummary",
            "untrusted guidance",
            "Stage 5B",
            "stage8_behavior.mjs",
        ):
            self.assertIn(token, readme, token)
        for stale in (
            "A3 reason visibility/delivery is not enabled",
        ):
            self.assertNotIn(stale, readme, stale)
