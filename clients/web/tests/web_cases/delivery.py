"""Delivery for WebClientTests."""

import re
import shutil
import subprocess
import unittest

from .sources import (
    TEST_DIR,
    WEB_DIR,
    classic_source,
    console_css_source,
    console_source,
    function_source,
    i18n_source,
    stage3b_source,
    web_server_source,
)


class DeliveryCases:
    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_stage19_delivery_guidance_behavior_and_static(self):
        script = TEST_DIR / "stage19_behavior.mjs"
        result = subprocess.run(
            ["node", str(script)], capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("Stage 19 behaviour checks passed", result.stdout)

        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        main_js = console_source()
        default_view = (console_dir / "core" / "defaultview.js").read_text()
        i18n = i18n_source()
        css = console_css_source()
        readme = (web_dir / "README.md").read_text()

        # ---------------- Pure DONE-only command builder
        self.assertIn("export function deliveryExportCommand(task = {})", default_view)
        self.assertIn('if (phase !== "DONE") return "";', default_view)
        self.assertIn("--task ${taskToken}", default_view)
        self.assertIn('--coordinator "<COORDINATOR_URL>"', default_view)
        self.assertIn('--store "<NODE_STORE_PATH>"', default_view)
        self.assertIn('--workspace-root "<NODE_WORKSPACE_ROOT>"', default_view)
        self.assertIn('--source "<BASELINE_SOURCE_DIR>"', default_view)
        self.assertIn('--out "<NEW_EXPORT_DIR>" --json', default_view)
        self.assertIn('import { deliveryExportCommand } from "../core/defaultview.js";', main_js)

        # ---------------- DONE-only delivery section inside Technical details
        fn = function_source(main_js, "renderDeliveryGuidance")
        for token in (
            'id: SELECTORS.deliveryGuidance',
            '"data-delivery-guidance": "true"',
            '"data-readonly": "true"',
            '"data-task-id": String(task.taskId || "")',
            'id: SELECTORS.deliveryGuidanceTitle',
            'id: "consoleDeliveryGuidanceIntro"',
            'id: SELECTORS.deliveryCommand',
            'id: SELECTORS.deliveryCommandCopy',
            'id: SELECTORS.deliveryCommandCopyStatus',
            'id: SELECTORS.deliveryGuidanceLimits',
            'id: SELECTORS.deliveryGuidanceDocs',
            'data-action": "copy-delivery-command"',
            'data-copy-target": "consoleDeliveryCommand"',
            "deliveryGuidanceLimitDone",
            "deliveryGuidanceLimitNode",
            "deliveryGuidanceLimitExport",
            "deliveryGuidanceLimitReadonly",
            "deliveryGuidanceLimitPlaceholders",
            "deliveryGuidanceDocs",
        ):
            self.assertIn(token, fn, token)
        # No export/download/network/optimistic success path in the renderer.
        for forbidden in ("bridge.api(", "fetch(", "XMLHttpRequest", ".download", "window.open", "location.assign", "navigator.clipboard", "exported", "delivered"):
            self.assertNotIn(forbidden, fn, forbidden)
        # Called exactly once: inside Overview Technical details body (not hero/default).
        overview = function_source(main_js, "renderWorkbenchOverview")
        self.assertEqual(main_js.count("renderDeliveryGuidance(task)"), 2)  # declaration + call
        call_at = overview.index("renderDeliveryGuidance(task)")
        self.assertLess(overview.find('id: "consoleOverviewTechnicalDetails"'), call_at)
        self.assertIn("renderOverviewTechnicalDetails(task, insight, sopData, evidenceData), overviewHandoffDetails, renderDeliveryGuidance(task)", main_js)
        self.assertLess(call_at, overview.find("container.hidden = false;", call_at))
        # No delivery section exists in the default hero markup.
        hero_start = overview.find('id: "consoleOverviewHero"')
        hero_end = overview.find("body.push(hero);", hero_start)
        self.assertGreater(hero_end, hero_start)
        self.assertNotIn("consoleDeliveryGuidance", overview[hero_start:hero_end])
        # Copy handler reuses existing copy helper; status is copy-only (no export success state).
        self.assertIn('if (action === "copy-delivery-command") {', main_js)
        copy_start = main_js.find('if (action === "copy-delivery-command") {')
        copy_end = main_js.find('if (action === "copy-technical-details") {', copy_start)
        copy_fn = main_js[copy_start:copy_end]
        self.assertIn("const pre = byId(SELECTORS.deliveryCommand);", copy_fn)
        self.assertIn("copyReviewNoteText(text)", copy_fn)
        self.assertIn("deliveryCommandCopied", copy_fn)
        self.assertIn("deliveryCommandCopyFailed", copy_fn)
        self.assertIn("byId(SELECTORS.deliveryCommandCopyStatus)", copy_fn)
        self.assertNotIn("fetch(", copy_fn)
        self.assertNotIn("bridge.api(", copy_fn)
        self.assertNotIn("Exported", copy_fn)
        self.assertNotIn("Download", copy_fn)

        # ---------------- Honest en+zh copy: DONE gate, node host, snapshot/not merge, copy-only
        split_at = i18n.find("\n  zh: {")
        en_part, zh_part = i18n[:split_at], i18n[split_at:]
        keys = [
            "deliveryGuidanceTitle", "deliveryGuidanceIntro", "deliveryCommandLabel",
            "deliveryCommandCopy", "deliveryCommandCopied", "deliveryCommandCopyFailed",
            "deliveryGuidanceLimitDone", "deliveryGuidanceLimitNode", "deliveryGuidanceLimitExport",
            "deliveryGuidanceLimitReadonly", "deliveryGuidanceLimitPlaceholders", "deliveryGuidanceDocs",
        ]
        for key in keys:
            self.assertIn(f'"{key}":', en_part, key)
            self.assertIn(f'"{key}":', zh_part, key)
        en_intro = re.search(r'"deliveryGuidanceIntro":\s*"([^"]*)"', en_part).group(1)
        for phrase in ("does not run the export", "download", "mark the result as delivered", "DONE"):
            self.assertIn(phrase, en_intro, phrase)
        en_copied = re.search(r'"deliveryCommandCopied":\s*"([^"]*)"', en_part).group(1)
        self.assertIn("Manual export command copied", en_copied)
        self.assertIn("已复制手动导出命令", zh_part)
        self.assertNotIn("nothing is exported yet", en_copied)
        self.assertNotIn("Exported", en_copied)
        self.assertNotIn("Delivered", en_copied)
        en_export = re.search(r'"deliveryGuidanceLimitExport":\s*"([^"]*)"', en_part).group(1)
        for phrase in ("snapshot only", "not a merge", "release", "commit", "push", "GitHub writeback", "coordinator mutation"):
            self.assertIn(phrase, en_export, phrase)
        en_node = re.search(r'"deliveryGuidanceLimitNode":\s*"([^"]*)"', en_part).group(1)
        for phrase in ("node host", "local node store", "workspace root", "baseline source"):
            self.assertIn(phrase, en_node, phrase)
        en_ro = re.search(r'"deliveryGuidanceLimitReadonly":\s*"([^"]*)"', en_part).group(1)
        for phrase in ("reads the node store", "writes only to a new --out directory", "does not download files"):
            self.assertIn(phrase, en_ro, phrase)
        self.assertIn("docs/acceptance.md#export-the-accepted-change", re.search(r'"deliveryGuidanceDocs":\s*"([^"]*)"', en_part).group(1))
        for phrase in ("DONE", "节点主机", "不会运行导出", "已交付"):
            self.assertIn(phrase, re.search(r'"deliveryGuidanceIntro":\s*"([^"]*)"', zh_part).group(1), phrase)
        for phrase in ("快照", "不是合并", "发布", "提交", "推送", "协调端变更"):
            self.assertIn(phrase, re.search(r'"deliveryGuidanceLimitExport":\s*"([^"]*)"', zh_part).group(1), phrase)

        # ---------------- CSS / README / tests
        for token in (
            ".ac8-delivery-guidance {", ".ac8-delivery-command {", ".ac8-delivery-copy-row {",
            ".ac8-delivery-limits {", ".ac8-delivery-guidance .ac-btn { min-height: 44px; }",
            "white-space: pre-wrap;", "overflow-wrap: anywhere;",
        ):
            self.assertIn(token, css, token)
        self.assertTrue((web_dir / "tests" / "stage19_behavior.mjs").exists())
        for token in (
            "### Stage 19: DONE delivery guidance", "stage19_behavior.mjs",
            "test_stage19_delivery_guidance_behavior_and_static", "node clients/web/tests/stage19_behavior.mjs",
            "deliveryExportCommand", "consoleDeliveryGuidance", "consoleDeliveryCommandCopy",
            "docs/acceptance.md#export-the-accepted-change", "export is a snapshot only",
            "DONE-only", "new `--out` directory", "no server download",
        ):
            self.assertIn(token, readme, token)


    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_stage21_takeover_blocked_guidance_behavior_and_static(self):
        script = TEST_DIR / "stage21_behavior.mjs"
        result = subprocess.run(
            ["node", str(script)], capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("Stage 21 behaviour checks passed", result.stdout)

        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        main_js = console_source()
        stage3b_js = stage3b_source()
        i18n = i18n_source()
        css = console_css_source()
        readme = (web_dir / "README.md").read_text()

        # Pure guidance model: BLOCKED + FAILED only, bounded/redacted.
        self.assertIn("export function takeoverBlockedGuidance(task = {})", stage3b_js)
        self.assertIn('if (upper(task.phase, 32) !== "BLOCKED") return null;', stage3b_js)
        self.assertIn('norm.preview.state !== "FAILED"', stage3b_js)
        self.assertIn("export const TAKEOVER_GUIDANCE_ERROR_MAX = 240;", stage3b_js)
        self.assertIn("export const TAKEOVER_GUIDANCE_REASON_MAX = 200;", stage3b_js)
        self.assertIn("\\b(Bearer)\\s+", stage3b_js)
        self.assertIn("(token|secret|password|authorization|api[_-]?key)", stage3b_js)
        self.assertIn('import { takeoverBlockedGuidance } from "../core/stage3b.js";', main_js)

        # Renderer exists and is DONE...BLOCKED-only; placement right after hero.
        fn = function_source(main_js, "renderTakeoverBlockedGuidance")
        for token in (
            'id: SELECTORS.takeoverBlockedGuidance',
            '"data-takeover-blocked-guidance": "true"',
            '"data-takeover-state": "FAILED"',
            '"data-source-node": guidance.sourceNodeId || ""',
            '"data-target-node": guidance.targetNodeId || ""',
            '"data-readonly": "true"',
            'id: SELECTORS.takeoverBlockedGuidanceTitle',
            'id: "consoleTakeoverBlockedGuidanceIntro"',
            'id: SELECTORS.takeoverBlockedError',
            'id: SELECTORS.takeoverBlockedSource',
            'id: SELECTORS.takeoverBlockedTarget',
            'id: SELECTORS.takeoverBlockedNoRetry',
            'id: "consoleTakeoverBlockedNextHeading"',
            'id: SELECTORS.takeoverBlockedNextSteps',
            'id: SELECTORS.takeoverBlockedDocs',
            'id: SELECTORS.takeoverBlockedOperatorNote',
            'id: SELECTORS.takeoverBlockedCopy',
            'id: SELECTORS.takeoverBlockedCopyStatus',
            'data-action": "copy-takeover-blocked-note"',
            'data-copy-target": "consoleTakeoverBlockedOperatorNote"',
            "takeoverBlockedNextAudit",
            "takeoverBlockedNextCap",
            "takeoverBlockedNextRunbook",
            "takeoverBlockedNoRetry",
            "takeoverBlockedUnknownError",
            "takeoverBlockedUnknownNode",
        ):
            self.assertIn(token, fn, token)
        # Only one button (Copy); no retry/cancel/recovery/network/transition path.
        self.assertEqual(fn.count('el("button"'), 1)
        for forbidden in (
            "bridge.api(", "fetch(", "XMLHttpRequest", "window.open", "location.assign",
            "CANCEL_BLOCKED", "retry-takeover", "cancel-takeover", "retry-takeover",
            "data-overview-action", "data-wb-action",
        ):
            self.assertNotIn(forbidden, fn, forbidden)
        self.assertNotIn("CANCEL_BLOCKED", main_js)
        self.assertNotIn("CANCEL_BLOCKED", i18n)
        # Called once and inserted after the Overview blocked hero, before disclosures.
        overview = function_source(main_js, "renderWorkbenchOverview")
        self.assertEqual(main_js.count("renderTakeoverBlockedGuidance(task)"), 2)  # declaration + call
        call_at = overview.index("renderTakeoverBlockedGuidance(task)")
        hero_push = overview.rfind("body.push(hero);", 0, call_at)
        self.assertGreater(hero_push, 0)
        self.assertLess(hero_push, call_at)
        self.assertLess(call_at, overview.find("// Disclosures:", hero_push))
        self.assertIn("const takeoverBlockedNode = renderTakeoverBlockedGuidance(task);", main_js)
        self.assertIn("if (takeoverBlockedNode) body.push(takeoverBlockedNode);", main_js)
        # Stage 8 default Approvals/decision layer untouched: no guidance call there.
        self.assertNotIn("renderTakeoverBlockedGuidance", function_source(main_js, "renderWorkbenchApprovals"))
        # Copy handler reuses existing helper; status is copy-only (task still BLOCKED).
        cstart = main_js.find('if (action === "copy-takeover-blocked-note") {')
        cend = main_js.find('if (action === "copy-delivery-command") {', cstart)
        self.assertGreater(cstart, 0)
        copy_fn = main_js[cstart:cend]
        self.assertIn("const pre = byId(SELECTORS.takeoverBlockedOperatorNote);", copy_fn)
        self.assertIn("copyReviewNoteText(text)", copy_fn)
        self.assertIn("takeoverBlockedCopied", copy_fn)
        self.assertIn("takeoverBlockedCopyFailed", copy_fn)
        self.assertNotIn("bridge.api(", copy_fn)
        self.assertNotIn("fetch(", copy_fn)
        # Overview signature includes latestTakeover so FAILED state rerenders.
        signature = function_source(main_js, "overviewRenderSignature")
        self.assertIn("latestTakeover: task.latestTakeover || null,", signature)

        # Honest en+zh copy: explicit no retry/no cancel-retry, 8MiB cap, operator steps.
        split_at = i18n.find("\n  zh: {")
        en_part, zh_part = i18n[:split_at], i18n[split_at:]
        keys = [
            "takeoverBlockedGuidanceTitle", "takeoverBlockedGuidanceIntro",
            "takeoverBlockedErrorLabel", "takeoverBlockedUnknownError",
            "takeoverBlockedRouteLabel", "takeoverBlockedUnknownNode",
            "takeoverBlockedBundleLabel", "takeoverBlockedBundleSize",
            "takeoverBlockedNoRetry", "takeoverBlockedNextHeading",
            "takeoverBlockedNextAudit", "takeoverBlockedNextCap", "takeoverBlockedNextRunbook",
            "takeoverBlockedNoteLabel", "takeoverBlockedNoteTemplate",
            "takeoverBlockedCopy", "takeoverBlockedCopied", "takeoverBlockedCopyFailed",
            "takeoverBlockedDocs",
        ]
        for key in keys:
            self.assertIn(f'"{key}":', en_part, key)
            self.assertIn(f'"{key}":', zh_part, key)
        en_intro = re.search(r'"takeoverBlockedGuidanceIntro":\s*"([^"]*)"', en_part).group(1)
        for phrase in ("FAILED", "blocked fail-closed", "No new run was started", "does not change the task state"):
            self.assertIn(phrase, en_intro, phrase)
        en_no = re.search(r'"takeoverBlockedNoRetry":\s*"([^"]*)"', en_part).group(1)
        for phrase in ("No automatic retry occurred", "no takeover cancel or retry operation", "BLOCKED"):
            self.assertIn(phrase, en_no, phrase)
        en_cap = re.search(r'"takeoverBlockedNextCap":\s*"([^"]*)"', en_part).group(1)
        for phrase in ("8 MiB", "8,388,608", "file-count", "uncompressed", "fail closed"):
            self.assertIn(phrase, en_cap, phrase)
        en_run = re.search(r'"takeoverBlockedNextRunbook":\s*"([^"]*)"', en_part).group(1)
        for phrase in ("stays BLOCKED", "create a new task", "operator", "runbook"):
            self.assertIn(phrase, en_run, phrase)
        en_note = en_part.split('"takeoverBlockedNoteTemplate":', 1)[1].splitlines()[0]
        zh_note = zh_part.split('"takeoverBlockedNoteTemplate":', 1)[1].splitlines()[0]
        self.assertIn("docs/acceptance.md#blocked-takeover", zh_note)
        for phrase in ("no automatic retry", "no takeover cancel/retry operation", "8 MiB", "8,388,608", "BLOCKED", "does not change state", "docs/acceptance.md#blocked-takeover"):
            self.assertIn(phrase, en_note, phrase)
        en_copied = re.search(r'"takeoverBlockedCopied":\s*"([^"]*)"', en_part).group(1)
        self.assertIn("still BLOCKED", en_copied)
        self.assertIn("nothing was retried", en_copied)
        self.assertIn("8,388,608", re.search(r'"takeoverBlockedNextCap":\s*"([^"]*)"', zh_part).group(1))
        _zh_intro = re.search(r'"takeoverBlockedGuidanceIntro":\s*"([^"]*)"', zh_part).group(1)
        for phrase in ("已 FAILED", "BLOCKED", "不会改变任务状态"):
            self.assertIn(phrase, _zh_intro, phrase)

        # CSS / README / tests list
        for token in (
            ".ac8-takeover-guidance {", ".ac8-takeover-guidance-facts {",
            ".ac8-takeover-guidance-note {", ".ac8-takeover-guidance-copy-row {",
            ".ac8-takeover-guidance .ac-btn { min-height: 44px; }",
            "white-space: pre-wrap;", "overflow-wrap: anywhere;",
        ):
            self.assertIn(token, css, token)
        self.assertTrue((web_dir / "tests" / "stage21_behavior.mjs").exists())
        for token in (
            "### Stage 21: takeover FAILED → BLOCKED guidance", "stage21_behavior.mjs",
            "test_stage21_takeover_blocked_guidance_behavior_and_static",
            "node clients/web/tests/stage21_behavior.mjs", "takeoverBlockedGuidance",
            "consoleTakeoverBlockedGuidance", "consoleTakeoverBlockedCopy",
            "8,388,608", "no takeover cancel or retry operation",
            "docs/acceptance.md#blocked-takeover", "CANCEL_BLOCKED",
            "Stage 21", "UI-only",
        ):
            self.assertIn(token, readme, token)


    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_stage23_selector_registry_behavior_and_static(self):
        script = TEST_DIR / "stage23_behavior.mjs"
        result = subprocess.run(
            ["node", str(script)], capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("Stage 23 behaviour checks passed", result.stdout)

        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        main_js = console_source()
        selectors_js = (console_dir / "core" / "selectors.js").read_text()
        server_py = web_server_source()
        sw_js = (web_dir / "sw.js").read_text()
        readme = (web_dir / "README.md").read_text()

        # New module must be explicitly routed + prescached, or main.js 404s in browsers.
        self.assertIn('"/console/core/selectors.js": (', server_py)
        self.assertIn('"console/core/selectors.js"', server_py)
        self.assertIn('"/console/core/selectors.js",', sw_js)
        self.assertIn("STATIC_ROUTES", readme)
        self.assertIn("SHELL_PATHS", readme)

        # Frozen registry: semantic key -> existing console* DOM id, 40 entries.
        for token in (
            "export const SELECTORS = Object.freeze({",
            "export const SELECTOR_KEYS = Object.freeze(Object.keys(SELECTORS));",
            'deliveryGuidance: "consoleDeliveryGuidance"',
            'deliveryCommand: "consoleDeliveryCommand"',
            'takeoverBlockedGuidance: "consoleTakeoverBlockedGuidance"',
            'takeoverBlockedOperatorNote: "consoleTakeoverBlockedOperatorNote"',
            'overviewHero: "consoleOverviewHero"',
            'overviewTechnicalDetails: "consoleOverviewTechnicalDetails"',
            'overviewTechnicalJson: "consoleOverviewTechnicalJson"',
            'needsCount: "consoleNeedsCount"',
            'topbarNeeds: "consoleTopbarNeeds"',
            'palette: "consolePalette"',
            'paletteTabs: "consolePaletteTabs"',
            'reviewPersistedAnnotations: "consoleReviewPersistedAnnotations"',
            'reviewBatchTitle: "consoleReviewBatchTitle"',
        ):
            self.assertIn(token, selectors_js, token)
        # Registry is data-only (no DOM/network query layer, no behavior).
        for forbidden in ("document.", "window.", "fetch(", "querySelector", "getElementById"):
            self.assertNotIn(forbidden, selectors_js, forbidden)

        # main.js imports + uses SELECTORS for the Stage19/21 render/copy helpers.
        self.assertIn('import { SELECTORS } from "../core/selectors.js";', main_js)
        self.assertEqual(main_js.count("id: SELECTORS."), 18)
        for key in (
            "deliveryGuidance", "deliveryGuidanceTitle", "deliveryCommand",
            "deliveryCommandCopy", "deliveryCommandCopyStatus", "deliveryGuidanceLimits",
            "deliveryGuidanceDocs", "takeoverBlockedGuidance", "takeoverBlockedGuidanceTitle",
            "takeoverBlockedError", "takeoverBlockedSource", "takeoverBlockedTarget",
            "takeoverBlockedNoRetry", "takeoverBlockedNextSteps", "takeoverBlockedDocs",
            "takeoverBlockedOperatorNote", "takeoverBlockedCopy", "takeoverBlockedCopyStatus",
        ):
            self.assertIn(f"id: SELECTORS.{key}", main_js, key)
        for token in (
            "byId(SELECTORS.deliveryCommand)",
            "byId(SELECTORS.deliveryCommandCopyStatus)",
            "byId(SELECTORS.takeoverBlockedOperatorNote)",
            "byId(SELECTORS.takeoverBlockedCopyStatus)",
        ):
            self.assertIn(token, main_js, token)
        # The registered Stage19/21 ids no longer appear as raw literal id defs.
        for value in (
            "consoleDeliveryGuidance", "consoleDeliveryGuidanceTitle", "consoleDeliveryCommand",
            "consoleDeliveryCommandCopy", "consoleDeliveryCommandCopyStatus",
            "consoleDeliveryGuidanceLimits", "consoleDeliveryGuidanceDocs",
            "consoleTakeoverBlockedGuidance", "consoleTakeoverBlockedGuidanceTitle",
            "consoleTakeoverBlockedError", "consoleTakeoverBlockedSource",
            "consoleTakeoverBlockedTarget", "consoleTakeoverBlockedNoRetry",
            "consoleTakeoverBlockedNextSteps", "consoleTakeoverBlockedDocs",
            "consoleTakeoverBlockedOperatorNote", "consoleTakeoverBlockedCopy",
            "consoleTakeoverBlockedCopyStatus",
        ):
            self.assertNotIn(f'id: "{value}"', main_js, value)
        # Existing stable overview/Stage15/16 ids remain literal (no mass refactor).
        for value in (
            "consoleOverviewHero", "consoleOverviewTechnicalDetails",
            "consoleOverviewTechnicalDetailsSummary", "consoleOverviewTechnicalJson",
            "consoleOverviewPrimary", "consoleOverviewAdvisory", "consoleWorkbenchOverview",
            "consoleNeedsCount", "consoleTopbarNeeds", "consoleNeedsQueueGap",
            "consolePalette", "consolePaletteInput", "consolePaletteResults",
            "consolePaletteTabs", "consolePaletteNote", "consolePaletteSeeMore",
            "consolePaletteNewTaskFallback", "consoleReviewNoteTitle",
            "consoleReviewNoteInput", "consoleReviewNoteFiles",
            "consoleReviewPersistedAnnotations", "consoleReviewBatchTitle",
        ):
            self.assertIn(f'id: "{value}"', main_js, value)

        # README B9 code health / selector registry / module boundaries is honest.
        self.assertTrue((web_dir / "tests" / "stage23_behavior.mjs").exists())
        for token in (
            "### Stage 23: B9 code health",
            "selector registry",
            "module boundaries",
            "stage23_behavior.mjs",
            "test_stage23_selector_registry_behavior_and_static",
            "node clients/web/tests/stage23_behavior.mjs",
            "selectors.js",
            "SELECTORS",
            "console/actions/",
            "console/panels/",
            "tests/web_cases/",
            "No build chain",
            "console/review/",
            "quality/ui/run_refactor_checks.mjs",
            "Stage 19",
            "Stage 21",
        ):
            self.assertIn(token, readme, token)


    def test_stage13a_client_version_headers_sent_and_allowlisted(self):
        """The web shell sends X-Client-Kind/X-Client-Version and the proxy
        forwards them to the coordinator for the opt-in gate v0."""
        web_dir = WEB_DIR
        app_js = classic_source()
        server_py = web_server_source()
        self.assertIn('const WEB_CLIENT_KIND = "web";', app_js)
        self.assertIn('const WEB_CLIENT_VERSION = "0.2";', app_js)
        self.assertGreaterEqual(
            app_js.count('"X-Client-Kind": WEB_CLIENT_KIND'), 2
        )
        self.assertGreaterEqual(
            app_js.count('"X-Client-Version": WEB_CLIENT_VERSION'), 2
        )
        self.assertIn('"X-Client-Kind"', server_py)
        self.assertIn('"X-Client-Version"', server_py)
        self.assertIn("AC_MIN_CLIENT_VERSIONS", app_js)
        self.assertIn("AC_MIN_CLIENT_VERSIONS", server_py)


    def test_stage16_behavior_and_static_contract(self):
        script = TEST_DIR / "stage16_behavior.mjs"
        result = subprocess.run(
            ["node", str(script)], capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("Stage 16 behaviour checks passed", result.stdout)

        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        main_js = console_source()
        control_js = (console_dir / "core" / "control.js").read_text()
        default_view = (console_dir / "core" / "defaultview.js").read_text()
        i18n = i18n_source()
        readme = (web_dir / "README.md").read_text()

        # Pure Stage 16 helpers: honest badge state, 7C tabs/order/freeze.
        for token in (
            "export function approvalQueueBadgeState(",
            "export const PALETTE_TABS",
            "export function paletteTabAllowsGroup(",
            "export function applyPaletteFrozenOrder(",
            "export const PALETTE_EXPANDED_MAX_RESULTS",
        ):
            self.assertIn(token, control_js, token)
        for token in (
            "wbDefaultStatusLeaseExpired",
            "wbDefaultStatusApprovalExpired",
            "overviewHeroStatusKey({",
            "blockedCode",
        ):
            self.assertIn(token, default_view, token)

        # main.js wiring: queue badge, palette tabs/quick/See more/frozen/fallback,
        # blocked hero copy, human confirm summary, handoff inside Technical.
        for token in (
            "approvalQueueBadgeState({",
            "consoleNeedsQueueGap",
            "data-count-state",
            "id: \"consolePaletteTabs\"",
            "consolePaletteSeeMore",
            "data-palette-quick",
            "data-palette-tab",
            "consolePaletteNewTaskFallback",
            "blockedWaitingKey",
            "blockedCode: insight.blockedCode || \"\",",
            "const statusKey = overviewHeroStatusKey({",
            "humanSummary",
            "consoleOverviewHandoffDetails",
            "applyPaletteFrozenOrder",
        ):
            self.assertIn(token, main_js, token)
        for key in (
            "wbDefaultStatusLeaseExpired",
            "wbDefaultStatusApprovalExpired",
            "paletteTabAll",
            "paletteTabActions",
            "paletteTabTasks",
            "paletteTabNeeds",
            "paletteTabTabs",
            "paletteQuickTitle",
            "paletteSeeMore",
            "needsQueueGap",
        ):
            self.assertIn(f'"{key}":', i18n, key)
        for token in (
            "### Stage 16: 7C-slim attention palette + approval badge + Stage 8 P2/P3 cleanup",
            "stage16_behavior.mjs",
            "test_stage16_behavior_and_static_contract",
            "node clients/web/tests/stage16_behavior.mjs",
            "Stage 16",
            "approvalQueueBadgeState",
            "consoleNeedsQueueGap",
            "consolePaletteTabs",
            "consolePaletteSeeMore",
            "consoleOverviewHandoffDetails",
        ):
            self.assertIn(token, readme, token)
        # 7C full inbox/unread/notifications/settings search is explicitly not done.
        for token in ("full 7C", "inbox", "notifications"):
            self.assertIn(token, readme.lower() if token == "full 7c" else readme, token)
