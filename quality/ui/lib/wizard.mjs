/*
 * Stage 1B natural-language create wizard helpers (task-121).
 *
 * Selector/query contract pinned by clients/web/console/wizard.js + main.js:
 *   ?view=create[&scenario=<packId>][&step=1..4]
 *   #consoleWizard, [data-wizard-step], [data-wizard-panel], #wizardRequirement,
 *   #wizardCompileButton/#wizardCompileStatus, #wizardNext1..3,
 *   [data-clause-group], [data-clause-card], [data-action="wizard-edit-clause"],
 *   [data-clause-field], [data-action="wizard-save-clause"], #wizardQuestions,
 *   #wizardPreflight, #wizardNodes [data-node-id], #wizardPolicyBox,
 *   #wizardConfirmCreate, #wizardCreateButton, #wizardAdvancedJson,
 *   #wizardGoalJson, #wizardSummary, #wizardClientTaskId.
 *
 * No app code is modified; this module only drives the UI like a user.
 */

export const WIZARD_REQUIREMENTS = Object.freeze({
  en: "Only modify web/index.html; do not modify ac/store.py; verify with AC01.",
  zh: "只修改 web/index.html，不要修改 ac/store.py；通过 AC01 验证。",
});

export const WIZARD_QUESTION_REQUIREMENT =
  "Update the dashboard and allow query writeback; verify with AC01.";

export const WIZ = Object.freeze({
  root: "#consoleWizard",
  step: (n) => `#consoleWizard [data-wizard-step="${n}"]`,
  currentStep: '#consoleWizard [data-wizard-step][aria-current="step"]',
  panel: (n) => `[data-wizard-panel="${n}"]`,
  requirement: "#wizardRequirement",
  requirementCount: "#wizardRequirementCount",
  examples: "#wizardExamples",
  scenarioCards: "#wizardScenarioCards",
  scenarioCard: (packId) =>
    `#wizardScenarioCards [data-action="wizard-select-scenario"][data-pack-id="${packId}"]`,
  compileButton: "#wizardCompileButton",
  compileStatus: "#wizardCompileStatus",
  next1: "#wizardNext1",
  next2: "#wizardNext2",
  next3: "#wizardNext3",
  back2: "#wizardBack2",
  back3: "#wizardBack3",
  back4: "#wizardBack4",
  recompile: "#wizardRecompileButton",
  clauseCards: "[data-clause-card]",
  clauseCard: (id) => `[data-clause-card][data-clause-id="${id}"]`,
  clauseGroup: (side) => `[data-clause-group="${side}"]`,
  editClause: (id) => `[data-action="wizard-edit-clause"][data-clause-target="${id}"]`,
  deleteClause: (id) => `[data-action="wizard-delete-clause"][data-clause-target="${id}"]`,
  clauseEditor: "[data-clause-editor]",
  clauseField: (name) => `[data-clause-field="${name}"]`,
  saveClause: '[data-action="wizard-save-clause"]',
  cancelEdit: '[data-action="wizard-cancel-edit"]',
  addAllow: '[data-action="wizard-add-allow"]',
  addDeny: '[data-action="wizard-add-deny"]',
  addRequirement: '[data-action="wizard-add-requirement"]',
  addAcceptanceInput: "#wizardAddAcceptanceInput",
  addAcceptance: '[data-action="wizard-add-acceptance"]',
  questions: "#wizardQuestions",
  questionCards: "[data-question-id]",
  preflight: "#wizardPreflight",
  preflightErrors: '[data-preflight-item="error"]',
  preflightWarnings: '[data-preflight-item="warning"]',
  nodes: "#wizardNodes",
  node: (id) => `#wizardNodes [data-node-id="${id}"]`,
  selectNode: (id) => `#wizardNodes [data-action="wizard-select-node"][data-node-choice="${id}"]`,
  selectedNode: '#wizardNodes [data-node-selected="true"]',
  harness: (name) => (name === "claude" ? "#wizardHarnessClaude" : "#wizardHarnessCodex"),
  harnessOption: (name) => `[data-harness-option="${name === "claude" ? "claude" : "codex"}"]`,
  harnessRequired: "#wizardHarnessRequired",
  nodeNone: "#wizardNodeNone",
  nodeNoneGuidance: "#wizardNodeNoneGuidance",
  policy: "#wizardPolicyBox",
  makerChecker: "#wizardMakerChecker",
  requiredApprovals: "#wizardRequiredApprovals",
  advancedExecution: "#wizardAdvancedExecution",
  summary: "#wizardSummary",
  confirmCreate: "#wizardConfirmCreate",
  createButton: "#wizardCreateButton",
  createError: "#wizardCreateError",
  clientTaskId: "#wizardClientTaskId",
  keyPreview: "#wizardKeyPreview",
  advancedJson: "#wizardAdvancedJson",
  goalJson: "#wizardGoalJson",
  jsonError: "#wizardJsonError",
  jsonNotice: "#wizardJsonNotice",
  importJson: '[data-action="wizard-import-json"]',
  exportJson: '[data-action="wizard-export-json"]',
  newClientTaskId: '[data-action="wizard-new-client-task-id"]',
  discardDraft: '[data-action="wizard-discard-draft"]',
});

// Creation opens in simple mode, including fresh loads of step and scenario URLs.
// Exercise the same user action on every visit, including draft restoration.
export async function showAdvancedWizard(page) {
  const wizard = page.locator(WIZ.root);
  await wizard.locator('[data-wizard-panel="simple"]').waitFor({ state: "visible" });
  await wizard.locator("#wizardSwitchAdvanced").click();
  await wizard.locator('[data-wizard-step][aria-current="step"]').waitFor({ state: "visible" });
}

export async function waitWizardCompiled(page, { timeout = 15000 } = {}) {
  await page.waitForFunction(
    () => {
      const status = document.querySelector("#wizardCompileStatus");
      const text = status ? status.innerText || "" : "";
      const next = document.querySelector("#wizardNext1");
      const compiled = /Compiled:|已编译：/.test(text);
      return compiled && next && !next.disabled;
    },
    { timeout }
  );
}

export async function waitWizardStep1Ready(page, { timeout = 15000 } = {}) {
  await page.waitForFunction(
    () => {
      const req = document.querySelector("#wizardRequirement");
      const next = document.querySelector("#wizardNext1");
      const status = document.querySelector("#wizardCompileStatus");
      return Boolean(
        req &&
          req.value.trim().length > 0 &&
          next &&
          !next.disabled &&
          status &&
          (status.innerText || "").trim().length > 0
      );
    },
    { timeout }
  );
}

export async function fillRequirementAndCompile(page, lang) {
  const text = WIZARD_REQUIREMENTS[lang] || WIZARD_REQUIREMENTS.en;
  const input = page.locator(WIZ.requirement);
  await input.fill(text);
  await waitWizardCompiled(page);
  return text;
}

export async function waitWizardPanel(page, panel, { timeout = 20000, minClauses = 0 } = {}) {
  await page.waitForFunction(
    ({ p, minCards }) => {
      const el = document.querySelector(`[data-wizard-panel="${p}"]`);
      if (!el || el.hidden || getComputedStyle(el).display === "none") return false;
      const current = document.querySelector('#consoleWizard [data-wizard-step][aria-current="step"]');
      if (!current || current.getAttribute("data-wizard-step") !== String(p)) return false;
      if (minCards > 0) {
        const cards = el.querySelectorAll("[data-clause-card]");
        if (cards.length < minCards) return false;
      }
      return true;
    },
    { p: panel, minCards: minClauses },
    { timeout }
  );
}

export async function wizardStepNumber(page) {
  return page.evaluate(() => {
    const current = document.querySelector('#consoleWizard [data-wizard-step][aria-current="step"]');
    return current ? current.getAttribute("data-wizard-step") : null;
  });
}

export async function openAdvancedJson(page) {
  const details = page.locator(WIZ.advancedJson);
  await details.evaluate((el) => {
    el.open = true;
    el.scrollIntoView({ block: "center" });
  });
  await page.waitForFunction(
    () => {
      const el = document.querySelector("#wizardAdvancedJson");
      const ta = document.querySelector("#wizardGoalJson");
      return Boolean(el && el.open && ta && ta.getBoundingClientRect().height > 0);
    },
    { timeout: 10000 }
  );
  await page.waitForTimeout(250);
}

export async function scrollToTop(page) {
  await page.evaluate(() => window.scrollTo(0, 0));
}

/**
 * Explicit-harness adaptation (task-169): Step 3 no longer fetches nodes until
 * the user explicitly selects a harness. Regressions that exercise the wizard
 * choose Codex explicitly (the pre-change default) and then the expected node
 * (N10) before continuing; assertions are unchanged.
 */
export async function selectWizardHarness(page, harness = "codex", { nodeId = "N10", timeout = 18000 } = {}) {
  // Direct step=3 URLs / slow mounts: wait until the wizard has rendered its
  // harness radios (or nodes, if a harness is already selected) before clicking.
  await page.waitForFunction(
    () => Boolean(document.querySelector("[data-harness-radio]") || document.querySelector("#wizardNodes [data-node-id]")),
    null,
    { timeout: 15000 }
  );
  const radio = page.locator(WIZ.harness(harness));
  if (await radio.count()) {
    const checked = await radio.isChecked().catch(() => false);
    if (!checked) {
      const label = page.locator(WIZ.harnessOption(harness));
      if (await label.count()) await label.click();
      else await radio.check({ force: true });
    }
  }
  await page.waitForSelector(`${WIZ.nodes} [data-node-id]`, { timeout });
  if (nodeId) {
    const selected = await page.evaluate(
      () => document.querySelector('#wizardNodes [data-node-selected="true"]')?.getAttribute("data-node-id") || ""
    );
    if (selected !== nodeId) {
      const button = page.locator(WIZ.selectNode(nodeId));
      if (await button.isVisible().catch(() => false)) await button.click();
    }
    await page.waitForFunction(
      (wanted) => document.querySelector('#wizardNodes [data-node-selected="true"]')?.getAttribute("data-node-id") === wanted,
      nodeId,
      { timeout: 12000 }
    );
  }
  await page.waitForFunction(
    () => {
      const button = document.querySelector("#wizardNext3");
      return Boolean(button && !button.disabled);
    },
    null,
    { timeout: 12000 }
  );
}

/**
 * Ensure the wizard is on Step 4. With explicit harness selection, a create URL
 * or scenario draft at step>=3 without an explicit harness choice now resets to
 * Step 3; this selects Codex+N10, advances, and waits for Step 4.
 */
export async function ensureWizardStep4(page, { harness = "codex", nodeId = "N10", timeout = 20000 } = {}) {
  const onStep4 = await page.evaluate(() => {
    const panel = document.querySelector('[data-wizard-panel="4"]');
    return Boolean(panel && !panel.hidden && panel.getClientRects().length > 0);
  });
  if (onStep4) return;
  await page.waitForSelector(`${WIZ.nodes} [data-node-id], ${WIZ.harness(harness)}`, { timeout: 15000 });
  await selectWizardHarness(page, harness, { nodeId });
  await page.locator(WIZ.next3).click();
  await waitWizardPanel(page, 4, { timeout });
}

export async function prepareWizardScreen(page, screen, { lang = "en" } = {}) {
  switch (screen.prepare) {
    case "fill-requirement": {
      await fillRequirementAndCompile(page, lang);
      break;
    }
    case "custom-to-step2": {
      await fillRequirementAndCompile(page, lang);
      await page.locator(WIZ.next1).click();
      break;
    }
    case "custom-question-to-step2": {
      await page.locator(WIZ.requirement).fill(WIZARD_QUESTION_REQUIREMENT);
      await waitWizardCompiled(page);
      await page.locator(WIZ.next1).click();
      await page.waitForFunction(
        () => document.querySelectorAll("#wizardQuestions [data-question-id]").length >= 1,
        { timeout: 15000 }
      );
      break;
    }
    case "select-node": {
      // Explicit harness selection is required before nodes load (task-169).
      await selectWizardHarness(page, "codex", { nodeId: "N10" });
      break;
    }
    case "confirm-create": {
      await ensureWizardStep4(page);
      await waitWizardPanel(page, 4);
      await page.waitForTimeout(500);
      const confirm = page.locator(WIZ.confirmCreate);
      await confirm.waitFor({ state: "visible", timeout: 18000 });
      if (!(await confirm.isChecked())) await confirm.check();
      await page.waitForFunction(
        () => {
          const checkbox = document.querySelector("#wizardConfirmCreate");
          const button = document.querySelector("#wizardCreateButton");
          return Boolean(checkbox && checkbox.checked && button && !button.disabled);
        },
        { timeout: 10000 }
      );
      break;
    }
    case "open-advanced": {
      await ensureWizardStep4(page);
      await waitWizardPanel(page, 4);
      await page.waitForTimeout(500);
      const confirm = page.locator(WIZ.confirmCreate);
      await confirm.waitFor({ state: "visible", timeout: 18000 });
      if (!(await confirm.isChecked())) await confirm.check();
      await page.waitForFunction(
        () => {
          const checkbox = document.querySelector("#wizardConfirmCreate");
          const button = document.querySelector("#wizardCreateButton");
          return Boolean(checkbox && checkbox.checked && button && !button.disabled);
        },
        { timeout: 10000 }
      );
      await page.waitForTimeout(350);
      await openAdvancedJson(page);
      await page.waitForTimeout(350);
      const stillOpen = await page.evaluate(
        () => Boolean(document.querySelector("#wizardAdvancedJson")?.open)
      );
      if (!stillOpen) await openAdvancedJson(page);
      break;
    }
    case "none":
    case undefined:
      break;
    default:
      throw new Error(`unknown wizard prepare hook: ${screen.prepare}`);
  }
}
