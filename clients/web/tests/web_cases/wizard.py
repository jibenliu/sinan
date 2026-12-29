"""Wizard for WebClientTests."""

from .sources import (
    WEB_DIR,
    classic_source,
    console_css_source,
    console_source,
    goal_source,
    i18n_source,
    wizard_source,
)


class WizardCases:
    def test_console_wizard_stage1b_contract_and_entry(self):
        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        main_js = console_source()
        wizard_js = wizard_source()
        goal_js = goal_source()
        i18n_text = i18n_source()
        css = console_css_source()
        readme = (web_dir / "README.md").read_text()

        # Entry: ?view=create opens the wizard inside the console shell (not
        # the Stage 1A legacy-create workspace body class).
        self.assertIn("create: \"wizardTitle\"", main_js)
        self.assertIn("create: \"wizardSubtitle\"", main_js)
        self.assertIn("if (view === \"create\")", main_js)
        self.assertIn("ensureWizard(container)", main_js)
        self.assertIn("import { createWizard } from \"../wizard.js\";", main_js)
        self.assertNotIn('document.body.classList.add("console-active", "console-create")', main_js)
        self.assertIn('params.delete("step")', main_js)
        self.assertIn('params.delete("scenario")', main_js)

        # Pinned wizard selectors used by the 1B harness / golden path.
        for selector in (
            'id: "consoleWizard"',
            'data-wizard-panel',
            'data-wizard-step',
            'id: "wizardRequirement"',
            'id: "wizardRequirementCount"',
            'id: "wizardCompileButton"',
            'id: "wizardNext1"',
            'id: "wizardNext2"',
            'id: "wizardNext3"',
            'id: "wizardBack2"',
            'id: "wizardBack3"',
            'id: "wizardBack4"',
            'id: "wizardRecompileButton"',
            'data-clause-group',
            'data-clause-card',
            'data-clause-id',
            'data-clause-editor',
            'data-action": "wizard-edit-clause"',
            'data-action": "wizard-delete-clause"',
            '"wizard-add-allow"',
            '"wizard-add-deny"',
            'data-action": "wizard-add-requirement"',
            'data-action": "wizard-add-acceptance"',
            'id: "wizardQuestions"',
            'data-question-id',
            '"wizardPreflight"',
            'data-preflight-item',
            'data-action": "wizard-fix"',
            'id: "wizardNodes"',
            'data-node-id',
            'data-node-choice',
            'data-node-online',
            'data-node-compatible',
            'data-node-reason',
            'id: "wizardPolicyBox"',
            'id: "wizardMakerChecker"',
            'id: "wizardRequiredApprovals"',
            'id: "wizardAdvancedExecution"',
            'id: "wizardHarnessSection"',
            'id: "wizardHarnessCodex"',
            'id: "wizardHarnessClaude"',
            'data-harness-radio',
            'id: "wizardHarnessRequired"',
            'id: "wizardNodeNone"',
            'id: "wizardNextBlocked"',
            '"wizardMode"',
            '"wizardCapability"',
            '"wizardSop"',
            'id: "wizardSummary"',
            'id: "wizardClientTaskId"',
            'id: "wizardKeyPreview"',
            'id: "wizardConfirmCreate"',
            'id: "wizardCreateButton"',
            'id: "wizardCreateError"',
            'data-action": "wizard-new-client-task-id"',
            'id: "wizardAdvancedJson"',
            'id: "wizardGoalJson"',
            'data-action": "wizard-import-json"',
            'data-action": "wizard-export-json"',
            'data-action": "wizard-select-scenario"',
            'data-scenario-pack',
            'data-compiler-fallback',
            'data-action": "wizard-discard-draft"',
        ):
            self.assertIn(selector, wizard_js, selector)

        # Explicit harness selection (task-169): harness lives in Step 3, no
        # implicit codex default, no node fetch/auto-select before selection.
        index_html = (web_dir / "index.html").read_text()
        app_js = classic_source()
        for forbidden in ('|| "codex"', "value=\"codex\""):
            self.assertNotIn(forbidden, wizard_js, forbidden)
            self.assertNotIn(forbidden, goal_js, forbidden)
            self.assertNotIn(forbidden, app_js, forbidden)
            self.assertNotIn(forbidden, index_html, forbidden)
        self.assertIn('harness: ""', goal_js)
        self.assertIn("harnessExplicit", goal_js)
        self.assertIn("harnessSource", goal_js)
        self.assertIn('addError(errors, "HARNESS_REQUIRED", { step: 3, target: "harness" });', goal_js)
        self.assertIn('HARNESS_REQUIRED: "wizardErrHarnessRequired"', wizard_js)
        self.assertIn("function harnessSelected()", wizard_js)
        self.assertIn("function harnessOptions()", wizard_js)
        self.assertIn("function harnessGuidanceText()", wizard_js)
        self.assertIn("wizardHarnessRunnerGuidance", wizard_js)
        self.assertIn("harnessExplicit", wizard_js)
        self.assertIn('draft.execution.harnessExplicit = Boolean(nextValue);', wizard_js)
        self.assertIn('draft.execution.harnessSource = nextValue ? "explicit" : "";', wizard_js)
        self.assertIn("if (!harnessSelected()) {", wizard_js)
        self.assertIn("Select a harness first to see matching nodes.", i18n_text)
        self.assertIn("Select a harness first to see matching nodes.", readme)
        self.assertIn("wizardHarnessRunnerGuidance", readme)
        self.assertIn("--harness <selected>", readme)
        self.assertIn('id="harnessRequiredHint"', index_html)
        self.assertIn('id="nodeHarness" placeholder="all harnesses"', index_html)
        self.assertIn('id="harness" placeholder="e.g. codex or claude"', index_html)
        self.assertIn('harness: ($("harness") && $("harness").value.trim()) || "",', app_js)
        self.assertIn("function syncLegacyHarnessState()", app_js)
        self.assertIn("HARNESS_REQUIRED", app_js)
        self.assertIn("Nothing was submitted; the form was preserved.", app_js)
        self.assertIn("const harnessFilter = $(\"nodeHarness\").value.trim();", app_js)
        self.assertIn("if (harnessFilter) {", app_js)
        self.assertIn("wizardHarnessRunnerGuidance", i18n_text)
        self.assertIn("wizardErrHarnessRequired", i18n_text)
        # Explicit harness initial draft cannot auto-select a node/harness.
        self.assertIn("draft.selectedNodeId = \"\";", wizard_js)
        self.assertIn("if (draft.step >= 3 && !harnessSelected()) {", wizard_js)
        self.assertIn('if (target.getAttribute && target.getAttribute("data-harness-radio") === "true") {', wizard_js)
        # README: harness documented as explicit, old default wording removed.
        self.assertNotIn("harness/mode/capability/SOP defaults come from the current legacy", readme)
        self.assertIn("### Explicit harness selection — no implicit codex default", readme)
        self.assertIn("wizard_behavior.mjs` (now **17 checks**)", readme)
        self.assertIn("client_behavior.cjs` (now **85 checks**)", readme)
        self.assertIn("no `|| \"codex\"` or", readme)

        # Compile path: direct POST /v1/goals/compile, no currentTask/baseGoal
        # dependency, debounced >=600ms and stale-response guard.
        self.assertIn('bridge.api("/v1/goals/compile"', wizard_js)
        self.assertNotIn("compileGoalCandidates", wizard_js)
        self.assertNotIn("currentTask", wizard_js)
        self.assertIn("DEBOUNCE_COMPILE_MS = 700", wizard_js)
        self.assertIn("compileState.seq", wizard_js)
        self.assertIn("COMPILE_TIMEOUT_MS", wizard_js)
        # Top-level compile sourceRefs must never be the Goal object array.
        self.assertNotIn("body.sourceRefs = base.goal.sourceRefs", wizard_js)
        self.assertIn("body.baseGoal = base.goal", wizard_js)
        # Creation only via explicit submitCreate; no auto-create.
        self.assertIn('bridge.api("/v1/tasks"', wizard_js)
        self.assertIn("async function submitCreate()", wizard_js)
        self.assertIn("draft.confirmCreate !== true", wizard_js)
        self.assertIn('id: "wizardConfirmCreate"', wizard_js)
        # Advanced JSON is only in a collapsed drawer by default.
        self.assertIn('id: "wizardAdvancedJson"', wizard_js)
        self.assertIn("open: jsonOpen ?", wizard_js)
        # Key matrix + body builder live in the pure goal module.
        self.assertIn("ui-task:${id}:maker-checker:required", goal_js)
        self.assertIn("ui-task:${id}:${scenario.id}:${scenario.version}", goal_js)
        self.assertIn("approvals:${required}", goal_js)
        self.assertIn("body.approvalPolicy", goal_js)
        self.assertIn("scenarioPackId", goal_js)
        self.assertIn("OUT_OF_SCOPE_PATH", goal_js)
        self.assertIn("ALLOW_DENY_CONFLICT", goal_js)
        self.assertIn("MISSING_ACCEPTANCE", goal_js)
        self.assertIn("UNKNOWN_GOAL_FIELD", goal_js)
        self.assertIn("nextClientTaskId", goal_js)
        # Wizard styles honour tokens, touch targets and mobile layout.
        self.assertIn(".ac-wizard", css)
        self.assertIn(".ac-wizard-json", css)
        self.assertIn(".ac-node-card", css)
        self.assertIn("min-height: var(--ac-touch);", css)
        # Closed <details> must override the author display rule (Goal JSON is
        # not rendered visibly while the Advanced drawer is collapsed).
        self.assertIn(".ac-wizard-json:not([open]) > .ac-wizard-json-body", css)
        self.assertIn("display: none !important;", css)
        self.assertIn("nodeSelectionReady", wizard_js)
        self.assertIn("data-node-readiness", wizard_js)
        self.assertIn("data-node-summary", wizard_js)
        self.assertNotIn("!preflightResult.ok || draft.confirmCreate !== true || createState.submitting\n", wizard_js)
        # README documents Stage 1B and its limits.
        self.assertIn("Stage 1B", readme)
        self.assertIn("Goal JSON", readme)
        self.assertIn("wizard", readme.lower())

    def test_review_fixes_static_guards(self):
        web_dir = WEB_DIR
        console_dir = web_dir / "console"
        main_js = console_source()
        wizard_js = wizard_source()
        goal_js = goal_source()
        prefs_js = (console_dir / "core/prefs.js").read_text()
        format_js = (console_dir / "core/format.js").read_text()
        app_js = classic_source()
        css = console_css_source()
        i18n = i18n_source()
        html = (web_dir / "index.html").read_text()
        readme = (web_dir / "README.md").read_text()

        # P1-1 multiline requirements: only C0 controls other than tab/LF/CR are
        # rejected; CRLF is normalized; the error key is not the empty-requirement one.
        self.assertIn("MULTILINE_CONTROL_CHARS", goal_js)
        self.assertIn("normalizeMultilineText", goal_js)
        self.assertIn("wizardErrRequirementControlChars", wizard_js)
        self.assertNotIn('REQUIREMENT_CONTROL_CHARS: "wizardErrRequirementRequired"', wizard_js)
        self.assertIn("wizardErrRequirementControlChars", i18n)

        # P1-2 stale approval/task context: bridge validation, mismatch codes,
        # selection clearing, workspace scoping and actionable error/retry UI.
        for token in (
            "APPROVAL_TASK_MISMATCH",
            "clearSelection()",
            "updateCountdowns()",
            "approval does not belong to the loaded task",
            "approval has no valid task id",
        ):
            self.assertIn(token, app_js, token)
        self.assertIn('action === "retry-workspace"', main_js)
        self.assertIn("retry-workspace", main_js)
        self.assertIn("consoleWorkspaceError", main_js)
        self.assertIn("data-workspace-error", main_js)
        self.assertIn("showWorkspaceInvalidLink", main_js)
        self.assertIn("workspaceInvalidDeepLink", i18n)
        self.assertIn(".ac-workspace-error", css)
        self.assertIn("clearBridgeSelection", main_js)

        # P1-3 auto-refresh: volatile signature fields excluded, DOM re-render
        # skipped for unchanged approval card/rows/alerts, countdowns tick in
        # place, and focus/scroll are captured/restored on rebuilds.
        for token in (
            "VOLATILE_SIGNATURE_KEYS",
            "stableSignatureValue",
            "updateCountdownsInPlace",
            "syncCountdownDeadlines",
            "captureFocusSnapshot",
            "restoreFocusAndScroll",
            "data-countdown",
        ):
            self.assertIn(token, main_js, token)
        for token in (
            "approvalCardSignature",
            "approvalRowsSignature",
            "updateRenderedApprovalCountdown",
            "updateRenderedApprovalRows",
            "data-approval-countdown",
            "renderApprovalAlert",
        ):
            self.assertIn(token, app_js, token)

        # P1-4 restored drafts are unverified and require recompile; fallback
        # never claims "Compiled: 0"; manual requirements survive recompile.
        for token in (
            "RECOMPILE_REQUIRED",
            "needsRecompile",
            "source: hasRestorableContent ? \"restored\" : \"none\"",
            "mergeManualRequirements",
        ):
            self.assertIn(token, goal_js, token)
        self.assertIn("wizardErrRecompileRequired", wizard_js)
        self.assertIn("wizardDraftUnverified", i18n)
        # Scenario-pack recompile keeps template scope authoritative and warns
        # instead of introducing out-of-scope preflight blockers.
        self.assertIn("scopeGoalToScenario", goal_js)
        self.assertIn("scopeGoalToScenario", wizard_js)
        self.assertIn("SCENARIO_SCOPE_FILTER", wizard_js)
        self.assertIn("scopeGoalToScenario", readme)
        self.assertIn("RECOMPILE_REQUIRED", wizard_js)
        self.assertIn("mergeManualRequirements(", wizard_js)
        self.assertIn('target === "recompile"', wizard_js)

        # P1-5 focus/notice/skip/IME/language/accessible-name fixes.
        for token in (
            'tabindex: "-1"',
            "focusStepPanel",
            "isFocusableTarget",
            "data-wizard-panel][hidden]",
            "wizardPanel1",
            "wizardStepHeading4",
        ):
            self.assertIn(token, wizard_js, token)
        for token in (
            "consoleSkipLink",
            "consoleWorkspace",
            'role: "status"',
            '"aria-live": "polite"',
            "isEditableTarget",
            "event.isComposing",
            'data-i18n-aria": "newTask"',
            "legacyLinkAria",
            "document.documentElement.lang = state.locale",
            "actorUnknownHint",
        ):
            self.assertIn(token, main_js, token)
        self.assertIn("legacyLinkAria", i18n)
        self.assertIn("actorUnknownHint", i18n)

        # P2 fixes: hidden option, legacy surface label, URL allowlist, UTC
        # labels, draft extension allowlist, stale Needs notes.
        self.assertIn("options.hidden", (console_dir / "core/dom.js").read_text())
        self.assertIn('id="consoleLegacySurfaceLabel"', html)
        self.assertIn("workspaceLegacySurfaceLabel", i18n)
        self.assertIn(".ac-legacy-surface-label", css)
        self.assertIn("body.console-workspace .ac-legacy-surface-label", css)
        self.assertIn("URL_ALLOWED_PARAMS", main_js)
        self.assertIn("sanitizeUrlParams", main_js)
        self.assertIn("sanitizeCurrentUrl();", main_js)
        self.assertIn("UTC", format_js)
        self.assertIn("DRAFT_TOP_LEVEL_KEYS", prefs_js)
        self.assertIn("containsForbiddenDraftKey", prefs_js)
        self.assertIn("evidenceRefs", readme)
        self.assertIn("needsQueueTruncated", main_js)
        self.assertIn("needsStaleData", main_js)
        self.assertIn("data-needs-truncated", main_js)
        self.assertIn("data-needs-stale", main_js)
        # Stale Stage 1A tooltip/copy is gone from the live i18n dictionary.
        self.assertNotIn("Stage 1A: opens the legacy create form", i18n)
        self.assertNotIn("The guided wizard arrives in Stage 1B", i18n)
        self.assertNotIn("for Stage 1A", i18n)
        # README documents the review fixes and deferral debt.
        self.assertIn("restored draft", readme.lower())
        self.assertIn("UTC", readme)
        self.assertIn("legacy operation cards", readme.lower())
        self.assertIn("URL parameters", readme)
