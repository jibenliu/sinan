"""Control ui for WebClientTests."""

import json

from .sources import (
    WEB_DIR,
    console_css_source,
    console_modules,
    console_source,
    i18n_source,
    web_server_source,
)


class ControlUiCases:
    def test_stage4_static_contract(self):
        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        main_js = console_source()
        control_js = (console_dir / "core" / "control.js").read_text()
        i18n = i18n_source()
        css = console_css_source()
        server_py = web_server_source()
        sw_js = (web_dir / "sw.js").read_text()
        manifest = json.loads((web_dir / "manifest.webmanifest").read_text())
        readme = (web_dir / "README.md").read_text()

        # New pure module is served, precached, imported and tested; SW cache v4.
        self.assertIn('"/console/core/control.js"', server_py)
        self.assertIn('"/console/core/control.js"', sw_js)
        self.assertRegex(sw_js, r"const CACHE_NAME = .*v4")
        self.assertIn('from "../core/control.js"', main_js)
        self.assertTrue((web_dir / "tests" / "control_behavior.mjs").exists())
        for token in (
            "export const PALETTE_MAX_RESULTS = 31;",
            "export const PALETTE_MAX_SECTIONS = 13;",
            "export const PALETTE_MAX_TASKS = 12;",
            "export const PALETTE_MAX_NEEDS = 8;",
            "export const SHORTCUT_SEQUENCE_TIMEOUT_MS = 1200;",
            "export function buildPaletteModel",
            "export function shortcutSequenceStep",
            "export function buildDecisionPreflight",
            "export function sectionNavItems",
            "export const G_SHORTCUT_MAP",
            "export const WORKBENCH_SECTIONS",
            "export const POSITIVE_CHOICES = Object.freeze({ CORRECTION: \"CORRECT\", FINAL: \"ACCEPT\" });",
        ):
            self.assertIn(token, control_js, token)
        # Palette honest copy + bounded copy.
        self.assertIn(
            '"paletteNote": "Searches loaded tasks only ({count} loaded) — no server search."',
            i18n,
        )
        self.assertIn("仅搜索已加载的任务（已加载 {count} 个）——不进行服务端搜索。", i18n)
        self.assertIn('Search commands, loaded tasks and Needs you', i18n)
        self.assertIn('id: "consoleCommandButton"', main_js)
        self.assertIn('id: "consoleHelpButton"', main_js)
        self.assertIn('id: "consolePalette"', main_js)
        self.assertIn('id: "consolePaletteInput"', main_js)
        self.assertIn('id: "consolePaletteResults"', main_js)
        self.assertIn('id: "consolePaletteNote"', main_js)
        self.assertIn('role: "combobox"', main_js)
        self.assertIn('"aria-autocomplete": "list"', main_js)
        self.assertIn('"aria-controls": "consolePaletteResults"', main_js)
        self.assertIn('aria-activedescendant', main_js)
        self.assertIn('role: "listbox"', main_js)
        self.assertIn('id: "consolePaletteBackdrop"', main_js)
        self.assertIn('id: "consolePaletteEmpty"', main_js)
        self.assertIn('id: "consolePaletteLimited"', main_js)
        self.assertIn('data-loaded-count', main_js)
        self.assertIn('results.removeAttribute("role");', main_js)
        self.assertIn('results.setAttribute("role", "listbox");', main_js)
        self.assertIn('data-palette-item', main_js)
        self.assertIn('data-palette-group', main_js)
        self.assertIn('data-palette-action', main_js)
        self.assertIn('data-section-target', main_js)
        self.assertIn('data-task-id', main_js)
        self.assertIn('data-approval-id', main_js)
        # Keyboard/focus/IME: Ctrl/Meta+K, arrows/Home/End/Enter/Esc, Tab trap,
        # composition Enter ignored, focus restore and background close.
        for token in (
            'event.ctrlKey || event.metaKey',
            'key.toLowerCase() === "k"',
            'event.isComposing === true || event.keyCode === 229',
            'movePaletteActive("down")',
            'movePaletteActive("up")',
            'movePaletteActive("home")',
            'movePaletteActive("end")',
            'overlayController().open("palette"',
            'overlayController().open("confirm"',
            'ctrl.trapTab(event)',
            'ctrl.handleEscape(event)',
            'ctrl.handleBackdrop(event)',
            'closePalette',
            'closeNeedsDock',
            'closeShortcuts',
            'shortcutSequenceStep',
            'SHORTCUT_SEQUENCE_TIMEOUT_MS',
            'key === "?"',
        ):
            self.assertIn(token, main_js, token)
        # Needs-you dock: indicator semantics preserved, read-only Review only.
        self.assertIn("pendingIndicator", main_js)
        self.assertIn('pendingEl.dataset.count = String(count);', main_js)
        self.assertIn('id: "consolePendingIndicator"', main_js)
        self.assertNotIn('"data-nav": "needs-you"', main_js)
        self.assertIn('"data-stage4-action": "open-needs-dock"', main_js)
        self.assertIn('id: "consoleNeedsDock"', main_js)
        self.assertIn('id: "consoleNeedsDockPanel"', main_js)
        self.assertIn('id: "consoleNeedsDockList"', main_js)
        self.assertIn('id: "consoleNeedsDockViewAll"', main_js)
        self.assertIn('data-needs-dock-row', main_js)
        self.assertIn('data-needs-dock-review', main_js)
        self.assertIn('id: "consoleNeedsDockLoading"', main_js)
        self.assertIn('id: "consoleNeedsDockError"', main_js)
        self.assertIn('id: "consoleNeedsDockEmpty"', main_js)
        self.assertIn('id: "consoleNeedsDockRetry"', main_js)
        self.assertIn('data-needs-backdrop', main_js)
        self.assertIn("const rows = Array.isArray(state.needsRows) ? state.needsRows : [];", main_js)
        # Stage 6A: 11 sections are preserved inside 4 workbench tabs (old
        # inline section nav removed).
        self.assertNotIn('id: "consoleWorkbenchNav"', main_js)
        self.assertNotIn("data-wb-section-nav", main_js)
        for target in (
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
        ):
            self.assertIn(target, control_js, target)
            self.assertIn(target, main_js, target)
        for token in (
            'id: "consoleWorkspaceTabs"',
            "role: \"tablist\"",
            '"data-tab": tab.id',
            "data-tab-panel",
            "consoleTabHeading-",
            "function setWorkspaceTab",
            "function applyWorkspaceTabDom",
            "function focusWorkbenchSection",
            "targetEl.scrollIntoView({ block: \"start\", inline: \"nearest\" })",
        ):
            self.assertIn(token, main_js, token)
        for token in (
            ".ac-tabs {",
            ".ac-tab[aria-selected=\"true\"]",
            ".ac-tab-panel[hidden]",
            "overflow-x: auto;",
            "min-height: 44px;",
        ):
            self.assertIn(token, css, token)
        # Shortcuts/help dialog: rows, g mapping, timeout hint, guards.
        self.assertIn('id: "consoleShortcutsDialog"', main_js)
        self.assertIn('id: "consoleShortcutsList"', main_js)
        self.assertIn("data-shortcut-row", main_js)
        self.assertIn("data-shortcuts-backdrop", main_js)
        self.assertIn('id: "consoleShortcutsClose"', main_js)
        self.assertIn('id: "consoleShortcutsTimeout"', main_js)
        self.assertIn("shortcutsTimeoutHint", i18n)
        self.assertIn("g sequences time out after 1.2 seconds", i18n)
        self.assertIn('id: "consoleShortcutHint"', main_js)
        self.assertIn("shortcutHintG", i18n)
        self.assertIn("isEditableTarget(target)", main_js)
        # Shortcuts ignored while overlays open (except handled keys).
        self.assertIn("if (paletteOpen) {", main_js)
        self.assertIn("if (activeOverlay) {", main_js)
        self.assertIn("const activeOverlay = ctrl.getActive();", main_js)
        self.assertIn("ctrl.handleEscape(event);", main_js)
        # Preflight: advisory, deterministic server facts, no next-state/ETA.
        self.assertIn("renderApprovalPreflightSection(gov, raw, now)", main_js)
        self.assertIn('id: "consoleApprovalPreflight"', main_js)
        self.assertIn("buildDecisionPreflight(gov, raw, { now })", main_js)
        self.assertIn('"data-preflight-state": pre.effectiveState', main_js)
        self.assertIn('"data-positive-choice": pre.decidable ? pre.positiveChoice || "" : ""', main_js)
        self.assertIn('"data-decidable": pre.decidable ? "true" : "false"', main_js)
        self.assertIn('id: "no-decision"', control_js)
        self.assertIn("preflightNoDecision", i18n)
        self.assertIn('"data-eligibility": pre.eligibility', main_js)
        self.assertIn('"data-bound-digest": fullDigest', main_js)
        self.assertIn("data-preflight-item", main_js)
        self.assertIn("POSITIVE_CHOICES", control_js)
        self.assertIn("preflightUnknownKind", i18n)
        self.assertIn("preflightVeto", i18n)
        self.assertIn("preflightRevalidate", i18n)
        self.assertIn("Server revalidates boundDigest/revs on submit", i18n)
        self.assertIn("shortBoundDigest", main_js)
        # Offline banner + PWA manifest shortcuts + safe-area/reflow CSS.
        self.assertIn('id: "consoleOfflineBanner"', main_js)
        self.assertIn('attrs: { role: "status", "aria-live": "polite", "data-offline": "false" }', main_js)
        self.assertIn('"offlineShellBanner": "Offline — cached shell only; server actions unavailable."', i18n)
        self.assertIn("navigator.onLine === false", main_js)
        self.assertIn("updateStage4OfflineBanner", main_js)
        self.assertEqual(
            [entry["url"] for entry in manifest["shortcuts"]],
            ["/?view=needs", "/?view=create"],
        )
        self.assertEqual(manifest["name"], "Sinan")
        self.assertIn("env(safe-area-inset-top", css)
        self.assertIn("env(safe-area-inset-bottom", css)
        self.assertIn("@media (max-width: 640px)", css)
        self.assertIn("@media (max-width: 400px)", css)
        self.assertIn("min-resolution: 2dppx", css)
        self.assertIn("#consolePendingIndicator {", css)
        self.assertIn("min-width: 44px;", css)
        # Stage 4 layer is read-only/navigation/refresh/prefs only: no writes,
        # no extra API calls, no storage, no fake search.
        s4_block = console_modules("shell/palette.js", "shell/shortcuts.js")
        for forbidden in (
            "bridge.api(",
            "/v1/approvals/",
            "/decisions",
            "/commands",
            "/goals",
            "fetch(",
            "XMLHttpRequest",
            "localStorage",
            "sessionStorage",
            "indexedDB",
            "approve",
            "auto-approve",
        ):
            self.assertNotIn(forbidden, s4_block, f"Stage 4 block must not contain {forbidden}")
        self.assertIn("manualRefresh()", s4_block)  # refresh action/retry only (GET refresh)
        self.assertIn("openWorkspace({ taskId: item.taskId, approvalId", s4_block)
        self.assertIn("switchView(item.view)", s4_block)
        self.assertIn("focusWorkbenchSection(item.sectionTarget)", s4_block)
        # Palette preserves open/query/focus across 5s refresh, closes on task switch.
        self.assertIn("paletteDataSignature", main_js)
        self.assertIn("renderPaletteResults({ keepActive: true })", main_js)
        self.assertIn("closeStage4Overlays({ restoreFocus: false });", main_js)
        self.assertIn("overlay.sectionActive = \"\";", main_js)
        # Stage 4 i18n keys exist in both locales (palette/dock/shortcuts/preflight/nav).
        s4_keys = [
            "paletteTitle", "paletteNote", "paletteLimited", "paletteEmpty", "paletteGroupNeeds",
            "paletteActionNewTask", "paletteActionRefresh", "paletteActionToggleTheme",
            "paletteActionToggleLanguage", "paletteActionOpenLegacy", "paletteActionHelp",
            "paletteNavAllTasks", "needsDockTitle", "needsDockNote", "needsDockViewAll",
            "needsDockReview", "needsDockLoading", "needsDockError", "needsDockEmpty",
            "shortcutsTitle", "shortcutsIntro", "shortcutsTimeoutHint", "shortcutGotoNeeds",
            "shortcutGotoNodes", "preflightTitle", "preflightQuorum", "preflightPositive",
            "preflightUnknownKind", "preflightVeto", "preflightEligibilitySelfBlocked",
            "preflightBoundDigest", "preflightRevalidate", "offlineShellBanner",
            "wbNavOverview", "wbNavTakeover",
        ]
        split_at = i18n.find("\n  zh: {")
        self.assertGreater(split_at, 0)
        en_part, zh_part = i18n[:split_at], i18n[split_at:]
        for key in s4_keys:
            self.assertIn(f'"{key}":', en_part, key)
            self.assertIn(f'"{key}":', zh_part, key)
        import re as _re
        for part in (en_part, zh_part):
            keys = [
                (m.group(1) or m.group(2))
                for m in _re.finditer(r'^    (?:"([^"]+)"|([A-Za-z0-9_]+)):', part, _re.M)
            ]
            self.assertEqual(sorted({k for k in keys if keys.count(k) > 1}), [])
        # README contract/limits and test counts.
        for token in (
            "Stage 4",
            "console/core/control.js",
            "consoleCommandButton",
            "consolePaletteInput",
            "consoleNeedsDock",
            "consoleShortcutsDialog",
            "consoleApprovalPreflight",
            "consoleOfflineBanner",
            "ac-web-shell-v4",
            "control_behavior.mjs",
            "(15 checks:",
            "uv run python -m unittest clients.web.tests.test_web",
            "node clients/web/tests/sw_behavior.cjs",
            "node quality/ui/run_checks.mjs",
        ):
            self.assertIn(token, readme, token)
