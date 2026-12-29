"""Review for WebClientTests."""

import json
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
    workbench_source,
    web_server_source,
)


class ReviewCases:
    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_review_behavior_script(self):
        script = TEST_DIR / "review_behavior.mjs"
        result = subprocess.run(
            ["node", str(script)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("Stage 5A review behaviour checks passed", result.stdout)

    def test_stage5a_static_contract(self):
        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        main_js = console_source()
        control_js = (console_dir / "core" / "control.js").read_text()
        workbench_js = workbench_source()
        i18n = i18n_source()
        css = console_css_source()
        readme = (web_dir / "README.md").read_text()
        review_script = web_dir / "tests" / "review_behavior.mjs"
        self.assertTrue(review_script.exists())

        # Pure review-note helpers/constants live in control.js.
        for token in (
            "export const REVIEW_NOTE_MAX_CHARS = 500;",
            "export const REVIEW_NOTE_MAX_REFS = 12;",
            "export const REVIEW_NOTE_REF_MAX = 512;",
            "export const REVIEW_NOTE_LINE_MAX = 999999;",
            "export const REVIEW_GOAL_REASON_MAX = 512;",
            "export const REVIEW_STEER_MAX = 4000;",
            "export function normalizeReviewNoteText",
            "export function normalizeReviewRefPath",
            "export function formatReviewFileRef",
            "export function addReviewRef",
            "export function removeReviewRef",
            "export function reviewFileRefs",
            "export function composeReviewNote",
            "export function flattenReviewNote",
            "export function appendReviewNote",
        ):
            self.assertIn(token, control_js, token)
        self.assertIn("REVIEW_GOAL_REASON_MAX,", main_js)
        self.assertIn("formatReviewFileRef", main_js)
        self.assertIn("appendReviewNote(draft.reason, composed", main_js)
        self.assertIn("singleLine: true", main_js)
        self.assertIn("appendReviewNote(per.instruction, composed", main_js)
        self.assertIn("max: REVIEW_STEER_MAX", main_js)

        # Review-note section contract in main.js.
        for token in (
            'id: "consoleReviewNote"',
            'id: "consoleReviewNoteTitle"',
            'id: "consoleReviewNoteHonest"',
            'id: "consoleReviewNoteInput"',
            'id: "consoleReviewNoteCount"',
            'id: "consoleReviewNoteError"',
            'id: "consoleReviewNoteStatus"',
            'id: "consoleReviewNoteFiles"',
            'id: "consoleReviewNoteNoFiles"',
            'id: "consoleReviewNoteFileSelect"',
            'id: "consoleReviewNoteLine"',
            'id: "consoleReviewNoteAddRef"',
            'id: "consoleReviewNoteRefs"',
            'id: "consoleReviewNoteRefsEmpty"',
            'id: "consoleReviewNoteCopy"',
            'id: "consoleReviewNoteUseGoal"',
            'id: "consoleReviewNoteUseSteer"',
            'id: "consoleReviewNoteGoalHint"',
            'id: "consoleReviewNoteSteerHint"',
            "data-review-note",
            "data-review-file",
            "data-review-ref",
            "data-review-ref-remove",
            "data-review-action",
            '"data-review-action": "add-file"',
            '"data-review-action": "add-ref"',
            '"data-review-action": "remove-ref"',
            '"data-review-action": "copy"',
            '"data-review-action": "use-goal"',
            '"data-review-action": "use-steer"',
            'data-copy-state',
            "consoleReviewNoteInput",
            "consoleReviewNoteLine",
            "consoleReviewNoteFileSelect",
            "handleReviewNoteAction",
            "applyReviewNoteControls",
            "renderReviewNoteRefs",
            "copyReviewNoteText",
            "focusReviewGoalReason",
            "focusReviewSteerInput",
            "maxlength: String(REVIEW_NOTE_MAX_CHARS)",
            "max: REVIEW_GOAL_REASON_MAX",
            "data-focus-key",
            "review-note-input",
            "review-note-line",
            "review-note-use-goal",
            "review-note-use-steer",
            "reviewNoteCopyDone",
            "reviewNoteCopyFailed",
            "reviewNoteCopyEmpty",
            "reviewNoteUseGoalDone",
            "reviewNoteUseSteerDone",
        ):
            self.assertIn(token, main_js, token)
        self.assertIn("list.length >= REVIEW_NOTE_MAX_REFS", control_js)
        # Inserted right after preview and before decision status; rendered on detail load.
        self.assertIn("renderApprovalPreviewSection(raw)", main_js)
        self.assertIn("renderApprovalReviewNoteSection(raw, gov, task)", main_js)
        self.assertIn('id: "consoleReviewNoteDetails"', main_js)
        self.assertIn("reviewNoteSection,", main_js)
        self.assertIn("reviewNoteApprovalState(task, approvalId)", main_js)
        self.assertIn("reviewNotes: {}", main_js)
        self.assertIn("overlay.reviewNotes = {};", main_js)
        self.assertIn("reviewAvailability", main_js)
        # Goal use focuses reason; steer use focuses steer input (Stage 6A: switches
        # to the Goal & Controls tab first so the target is visible).
        self.assertIn('byId("consoleGoalReason")', main_js)
        self.assertIn('byId("consoleSteerInput")', main_js)
        self.assertIn('setWorkspaceTab("goal", { focusHeading: false, updateUrl: true });', main_js)
        # 5s refresh: detail signature includes availability; note state is read
        # back on re-render and inputs carry focus keys.
        self.assertIn("goalRevisionEligibility(task).available", main_js)
        self.assertIn("steerEligibility(task).eligible", main_js)

        # Honest copy (both locales) and i18n keys.
        self.assertIn(
            '"reviewNoteHonest": "The note and any unresolved session notes form the batch. Session drafts are not saved until you record a decision; then unresolved non-empty line comments are saved with it as structured annotations and visible to other approvers (resolved, file-level and unsubmitted comments stay session-only). The batch sent as a decision reason is stored with the decision (approval history/audit export) and delivered to the node as untrusted guidance. It never changes permissions or approval authority.",',
            i18n,
        )
        self.assertIn(
            '"reviewNoteHonest": "备注与未解决的会话内备注组成批次。会话草稿在记录决定前不会保存；记录后，未解决且非空的行级批注随决定保存为结构化批注，并对其他审批人可见（已解决、文件级及未提交批注仍仅在本会话中）。作为决策原因发送的批次会随决定保存（审批历史/审计导出）并作为不可信指导投递给节点，不会改变权限或审批权威。",',
            i18n,
        )
        for old_phrase in (
            "approval decisions in this API do not accept a reason/annotations",
            "本 API 的审批决定不接受原因/批注",
            "accept a reason/annotations",
        ):
            self.assertNotIn(old_phrase, i18n, old_phrase)
            self.assertNotIn(old_phrase, main_js, old_phrase)
            self.assertNotIn(old_phrase, readme, old_phrase)
        review_keys = [
            "reviewNoteTitle", "reviewNoteHonest", "reviewNoteInputLabel",
            "reviewNotePlaceholder", "reviewNoteCount", "reviewNoteFilesLabel",
            "reviewNoteNoFiles", "reviewNoteRefsHeading", "reviewNoteLineLabel",
            "reviewNoteLinePlaceholder", "reviewNoteFileSelectLabel", "reviewNoteAddRef",
            "reviewNoteRefsLabel", "reviewNoteRefsEmpty", "reviewNoteRemoveRef",
            "reviewNoteCopy", "reviewNoteCopyDone", "reviewNoteCopyFailed",
            "reviewNoteCopyEmpty", "reviewNoteUseGoal", "reviewNoteUseSteer",
            "reviewNoteGoalHint", "reviewNoteGoalUnavailable", "reviewNoteSteerHint",
            "reviewNoteSteerUnavailable", "reviewNoteEmptyHint", "reviewNoteUseGoalDone",
            "reviewNoteUseSteerDone", "reviewNoteErrorTooLong", "reviewNoteErrorLineInvalid",
            "reviewNoteErrorRefEmpty", "reviewNoteErrorTooManyRefs", "reviewNoteErrorEmpty",
            "reviewNoteErrorGoalUnavailable", "reviewNoteErrorSteerUnavailable",
            "reviewNoteSteerReasonPhase", "reviewNoteSteerReasonNoRun",
            "reviewNoteSteerReasonNoEpoch", "reviewNoteSteerReasonBusy",
        ]
        split_at = i18n.find("\n  zh: {")
        self.assertGreater(split_at, 0)
        en_part, zh_part = i18n[:split_at], i18n[split_at:]
        for key in review_keys:
            self.assertIn(f'"{key}":', en_part, key)
            self.assertIn(f'"{key}":', zh_part, key)

        # Stage 5A block is in-memory/read-only: no API/POST/storage/submit/send.
        review_block = console_modules("review/notes.js", "review/note-actions.js")
        for forbidden in (
            "bridge.api(",
            "fetch(",
            "XMLHttpRequest",
            "localStorage",
            "sessionStorage",
            "indexedDB",
            "/decisions",
            "/commands",
            "/goals",
            ".post(",
            "sendDecision(",
            "sendSteer(",
            "consoleGoalSubmit",
            "consoleSteerSend",
            "decisionRequestBody",
            "decisionIdempotencyKey",
            "location.assign",
            "window.open",
        ):
            self.assertNotIn(forbidden, review_block, f"Stage 5A review block must not contain {forbidden}")
        # Copy uses clipboard + hidden textarea execCommand fallback only; no external URL.
        self.assertIn("navigator.clipboard", review_block)
        self.assertIn('execCommand("copy")', review_block)
        self.assertIn("navigator.clipboard.writeText", main_js)
        self.assertNotIn("http://", review_block)
        self.assertNotIn("https://", review_block)

        # Decision semantics unchanged: body fields/key parity kept; review block
        # does not touch decision helpers or request paths.
        self.assertIn('choice: wanted,', workbench_js)
        self.assertIn("expectedTaskRev: singleLine(approval.taskRev, 32),", workbench_js)
        self.assertIn("expectedApprovalRev: singleLine(approval.approvalRev, 32),", workbench_js)
        self.assertIn("boundDigest: singleLine(approval.boundDigest, 512),", workbench_js)
        self.assertIn("return `ui-decision:", workbench_js)
        self.assertIn("assert.match(beforeKey, /^ui-decision:approval-27:ACCEPT:3:7$/);", review_script.read_text())

        # Stage 4 P2 fixes: indicator unavailable, modifier gating, Esc pending
        # g stops, blocked preflight hides positive/veto + no-decision.
        self.assertIn('"pendingIndicatorUnavailable": "Queue unavailable"', i18n)
        self.assertIn('"pendingIndicatorUnavailable": "队列不可用"', i18n)
        self.assertIn("overviewUnavailable", main_js)
        self.assertIn('pendingEl.dataset.unavailable = overviewUnavailable ? "true" : "false";', main_js)
        self.assertIn("event.ctrlKey || event.metaKey || event.altKey", main_js)
        self.assertIn("s4.shortcutPrefix === \"g\"", main_js)
        self.assertIn("if (s4.shortcutPrefix === \"g\") {", main_js)
        self.assertIn('"preflightNoDecision": "No decision can be recorded now: {reason}."', i18n)
        self.assertIn("const decidable = Boolean(", control_js)
        self.assertIn('items.push({ id: "no-decision", key: "preflightNoDecision", params: { reason: "" } });', control_js)
        self.assertIn('"data-preflight-item": item.id', main_js)

        # CSS: 44px review controls + stacked label override.
        for token in (
            ".ac-wb-review-note {",
            ".ac-wb-review-file {",
            ".ac-wb-review-ref-remove {",
            ".ac-wb-review-actions .ac-button { min-height: 44px; }",
            "#consoleRoot .ac-wb-review-note label.ac-wb-goal-field",
            "min-height: 44px;",
        ):
            self.assertIn(token, css, token)

        # README Stage 5A contract/limits/deferrals + updated counts.
        for token in (
            "Stage 5A",
            "consoleReviewNoteInput",
            "consoleReviewNoteCopy",
            "consoleReviewNoteUseGoal",
            "consoleReviewNoteUseSteer",
            "Queue unavailable",
            "data-decidable",
            "No decision can be recorded now",
            "review_behavior.mjs",
            "Stage 5B",
            "untrusted guidance",
            "uv run python -m unittest clients.web.tests.test_web",
            "node quality/ui/run_checks.mjs",
            "node clients/web/tests/control_behavior.mjs",
            "node clients/web/tests/review_behavior.mjs",
        ):
            self.assertIn(token, readme, token)


    def test_sinan_rename_and_stage5a_p2_static(self):
        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        main_js = console_source()
        control_js = (console_dir / "core" / "control.js").read_text()
        i18n = i18n_source()
        index_html = (web_dir / "index.html").read_text()
        manifest = json.loads((web_dir / "manifest.webmanifest").read_text())
        icon_svg = (web_dir / "icons" / "icon.svg").read_text()
        icon_maskable = (web_dir / "icons" / "icon-maskable.svg").read_text()
        app_js = classic_source()
        server_py = web_server_source()
        sw_js = (web_dir / "sw.js").read_text()
        readme = (web_dir / "README.md").read_text()
        client_behavior = (web_dir / "tests" / "client_behavior.cjs").read_text()

        # --- Rename: user-facing brand is Sinan; legacy display gone.
        self.assertIn("<title>Sinan — Minimal Client</title>", index_html)
        self.assertIn("Sinan — approval-gated managed agent task console.", index_html)
        self.assertIn('name="apple-mobile-web-app-title" content="Sinan"', index_html)
        self.assertIn("<h1>Sinan</h1>", index_html)
        self.assertIn("Minimal desktop / mobile client", index_html)
        self.assertNotIn("AgentConsistency", index_html)
        self.assertEqual(manifest["name"], "Sinan")
        self.assertEqual(manifest["short_name"], "Sinan")
        self.assertEqual(manifest["description"], "Approval-gated managed agent task client.")
        self.assertEqual([s["url"] for s in manifest["shortcuts"]], ["/?view=needs", "/?view=create"])
        self.assertEqual([s["name"] for s in manifest["shortcuts"]], ["Needs you", "New task"])
        self.assertEqual(manifest["theme_color"], "#1463d6")
        self.assertEqual(manifest["display"], "standalone")
        for svg in (icon_svg, icon_maskable):
            self.assertIn('aria-label="Sinan"', svg)
            self.assertIn("<title>Sinan</title>", svg)
            self.assertNotIn("AgentConsistency", svg)
        # Console brand + mark + localized titles.
        self.assertIn('    brand: "Sinan",', i18n)
        self.assertIn('    consoleTitle: "Sinan Console",', i18n)
        self.assertIn('    consoleTitle: "Sinan 控制台",', i18n)
        self.assertIn('text: "SN"', main_js)
        self.assertNotIn('text: "AC"', main_js)
        self.assertIn('"ac-brand-mark"', main_js)
        self.assertIn('t("brand")', main_js)
        self.assertNotIn("AgentConsistency Console", i18n)
        self.assertNotIn("AgentConsistency 控制台", i18n)
        # Legacy sample goal + DOM check updated.
        self.assertIn("Hello from Sinan. Only modify web/index.html.", app_js)
        self.assertNotIn("Hello from AgentConsistency", app_js)
        self.assertIn("Hello from Sinan. Only modify web/index.html.", client_behavior)
        self.assertNotIn("Hello from AgentConsistency", client_behavior)
        # Server CLI/docstrings say Sinan, technical identifiers unchanged.
        self.assertIn("Serve the Sinan browser client and API proxy.", server_py)
        self.assertIn('server_version = "AgentConsistencyWebClient/0.2"', server_py)
        self.assertIn("AC_IDENTITY_MODE", server_py)
        self.assertIn("const CACHE_PREFIX = \"ac-web-shell-\";", sw_js)
        self.assertIn("const CACHE_NAME = `${CACHE_PREFIX}v4`;", sw_js)
        self.assertNotIn("ac-web-shell-v4", sw_js)
        self.assertIn('PREFIX = "ac.ui.v1"', (console_dir / "core" / "prefs.js").read_text())
        # No rendered user-facing old brand in console modules / wizard / html.
        # main.js is composed from console/app/ modules, so scan the full graph.
        for name, text in (
            ("main.js", console_source()),
            ("wizard.js", (console_dir / "wizard.js").read_text()),
            ("core/i18n.js", i18n_source()),
        ):
            for needle in ("AgentConsistency Console", "AgentConsistency 控制台"):
                self.assertNotIn(needle, text, name)
        # README: title/phrase once + rename/P2 docs; old user-facing copy gone.
        self.assertTrue(readme.startswith("# Sinan web client\n"))
        self.assertEqual(readme.count("Sinan (formerly AgentConsistency)"), 1)
        for token in (
            "Sinan naming compatibility",
            "Sinan Console",
            "Sinan 控制台",
            "#consoleNeedsSectionError",
            "#consoleNeedsSectionRetry",
            "data-needs-state",
            "untrusted guidance",
            "P2-1",
            "P2-2",
            "test_sinan_rename_and_stage5a_p2_static",
            "uv run python -m unittest clients.web.tests.test_web",
            "node clients/web/tests/control_behavior.mjs",
            "node quality/ui/run_checks.mjs",
        ):
            self.assertIn(token, readme, token)
        self.assertNotIn("approval decisions in this API do not accept a reason/annotations", readme)
        self.assertNotIn("The app name stays `AgentConsistency`", readme)
        self.assertNotIn("app name remains AgentConsistency", readme)

        # --- P2-1 accurate A3 reason copy (both locales; old phrase absent).
        en_copy = "The note and any unresolved session notes form the batch. Session drafts are not saved until you record a decision; then unresolved non-empty line comments are saved with it as structured annotations and visible to other approvers (resolved, file-level and unsubmitted comments stay session-only). The batch sent as a decision reason is stored with the decision (approval history/audit export) and delivered to the node as untrusted guidance. It never changes permissions or approval authority."
        zh_copy = "备注与未解决的会话内备注组成批次。会话草稿在记录决定前不会保存；记录后，未解决且非空的行级批注随决定保存为结构化批注，并对其他审批人可见（已解决、文件级及未提交批注仍仅在本会话中）。作为决策原因发送的批次会随决定保存（审批历史/审计导出）并作为不可信指导投递给节点，不会改变权限或审批权威。"
        self.assertIn(en_copy, i18n)
        self.assertIn(zh_copy, i18n)
        self.assertIn('"reviewNoteHonest"', main_js)
        self.assertNotIn("do not accept a reason/annotations", i18n)
        self.assertNotIn("do not accept a reason/annotations", main_js)
        # Decision body/key semantics untouched (review_behavior guards 4 fields/key).
        self.assertIn("assert.match(beforeKey, /^ui-decision:approval-27:ACCEPT:3:7$/);", (web_dir / "tests" / "review_behavior.mjs").read_text())

        # --- P2-2 Needs-you main section unavailable state.
        self.assertIn("export function overviewQueueState", control_js)
        self.assertIn('return "unavailable";', control_js)
        self.assertIn("overviewQueueState({", main_js)
        for token in (
            "function needsUnavailableBlock()",
            'id: "consoleNeedsSectionError"',
            '"data-needs-error": "unavailable"',
            '"data-code": "QUEUE_UNAVAILABLE"',
            'id: "consoleNeedsSectionRetry"',
            '"data-action": "refresh"',
            '"data-needs-retry": "true"',
            '"data-needs-state": queueState',
            '"data-unavailable": unavailable ? "true" : "false"',
            '"data-needs-count": "true"',
            'const needsBadge = approvalQueueBadgeState({',
            'const hasBadgeCount = ["ok", "empty", "stale"].includes(needsBadge.state);',
            'text: needsCountText,',
            '"data-count-state": needsBadge.state,',
            'id: "consoleNeedsQueueGap"',
            'if (queueState === "unavailable")',
            'if (queueState === "empty")',
            "needsQueueUnavailable",
            "needsQueueUnavailableBody",
        ):
            self.assertIn(token, main_js, token)
        # Unavailable branch must be checked before the normal empty block and
        # must not emit the empty state / "No approvals are waiting" copy.
        unavailable_at = main_js.find('if (queueState === "unavailable") {')
        empty_at = main_js.find('if (queueState === "empty") {')
        self.assertGreater(unavailable_at, 0)
        self.assertGreater(empty_at, unavailable_at)
        self.assertIn('"needsQueueUnavailable": "Queue unavailable"', i18n)
        self.assertIn('"needsQueueUnavailable": "队列不可用"', i18n)
        self.assertIn(
            '"needsQueueUnavailableBody": "The Needs-you queue could not be loaded from the server: {message}. No stale approvals are shown; retry when the coordinator is reachable."',
            i18n,
        )
        self.assertIn("无法从服务端加载待你处理队列：{message}。不会显示过期审批；请在协调器可用时重试。", i18n)
        # Topbar indicator + dock error/Retry stay intact.
        self.assertIn("overviewUnavailable", main_js)
        self.assertIn("needsDockError", i18n)
        self.assertIn("needsDockRetry", i18n)
        self.assertIn('"pendingIndicatorUnavailable": "Queue unavailable"', i18n)
        self.assertIn('"pendingIndicatorUnavailable": "队列不可用"', i18n)
        # CSS keeps the needs error block usable on narrow screens.
        self.assertIn(".ac-needs-error", console_css_source())
