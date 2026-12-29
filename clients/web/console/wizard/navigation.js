import { REQUIREMENT_MAX_CHARS } from "../core/goal.js";

// Validate step transitions and route preflight fixes to the relevant controls.
export function createStepNavigation({ ui, store, nodes, fields, editor, compiler, checks }) {
  const { T, render } = ui;
  const { scheduleSave, syncUrlStep } = store;
  const {
    harnessSelected, harnessRequiredError, nodeSelectionReady, nodeNoneError, loadNodes,
    resetNodeSelection,
  } = nodes;
  const { focusElement, focusStepPanel } = fields;
  const { cancelEdit, setJsonOpen } = editor;
  const { ensureCompiledForNext } = compiler;
  const { markChanged, rebuildPreflight } = checks;

  function step1Valid() {
    const { draft } = store;
    return Boolean(draft.requirement.trim()) &&
      draft.requirement.trim().length <= REQUIREMENT_MAX_CHARS &&
      draft.goal &&
      draft.goal.instructionRef === draft.requirement;
  }

  function step3Valid() {
    const { nodesState } = nodes;
    const { draft } = store;
    if (!harnessSelected()) {
      ui.stepError = harnessRequiredError();
      return false;
    }
    if (nodesState.status !== "ok" || !nodeSelectionReady()) {
      ui.stepError = nodeNoneError();
      return false;
    }
    const execution = draft.execution || {};
    for (const field of ["mode", "capabilityRef", "sopRef"]) {
      if (typeof execution[field] !== "string" || !execution[field].trim()) {
        ui.stepError = T("wizardErrExecutionField", { field });
        return false;
      }
    }
    return true;
  }

  function goStep(step, { validate = true, force = false } = {}) {
    const target = Math.max(1, Math.min(4, Number(step) || 1));
    if (!force) {
      if (target >= 2 && !store.draft.requirement.trim()) {
        ui.stepError = T("wizardErrRequirementRequired");
        store.draft.step = 1;
        render();
        focusElement("#wizardRequirement");
        return false;
      }
    }
    ui.stepError = "";
    cancelEdit();
    store.draft.step = target;
    store.draft.confirmCreate = false;
    scheduleSave();
    syncUrlStep();
    render();
    focusStepPanel(target);
    if (target >= 3) {
      if (harnessSelected()) loadNodes();
      else resetNodeSelection();
    }
    return true;
  }

  async function nextStep() {
    ui.stepError = "";
    if (store.draft.step === 1) {
      const ok = await ensureCompiledForNext();
      if (!ok) return;
      if (!store.draft.requirement.trim()) return;
      if (!store.draft.goal.instructionRef) store.draft.goal.instructionRef = store.draft.requirement;
      markChanged();
      goStep(2, { validate: false });
      return;
    }
    if (store.draft.step === 2) {
      rebuildPreflight();
      if (!checks.preflightResult.ok) {
        ui.stepError = T("wizardPreflightBlocked", {
          count: checks.preflightResult.errors.length,
        });
        render();
        focusElement("#wizardPreflight");
        return;
      }
      goStep(3, { validate: false });
      return;
    }
    if (store.draft.step === 3) {
      if (!step3Valid()) {
        render();
        const errorNode = ui.root.querySelector(
          '[data-wizard-panel]:not([hidden]) [data-step-error], [data-wizard-panel]:not([hidden]) [data-node-readiness="blocked"]'
        );
        if (errorNode && typeof errorNode.focus === "function") {
          errorNode.focus({ preventScroll: true });
        } else {
          focusStepPanel(3);
        }
        return;
      }
      goStep(4, { validate: false });
      return;
    }
  }

  function backStep() {
    const { draft } = store;
    if (draft.step > 1) goStep(draft.step - 1, { validate: false });
  }

  function fixFromButton(button) {
    const step = Number(button.getAttribute("data-step") || "2");
    const target = button.getAttribute("data-target") || "";
    const clauseId = button.getAttribute("data-clause-id") || "";
    if (step === 4 && target === "advanced-json") {
      setJsonOpen(true);
    }
    goStep(step, { validate: false, force: true });
    if (target === "advanced-json") {
      const details = ui.root.querySelector("#wizardAdvancedJson");
      if (details) details.open = true;
      focusElement("#wizardGoalJson");
      return;
    }
    if (target === "requirement") {
      focusElement("#wizardRequirement");
      return;
    }
    if (target === "recompile") {
      goStep(2, { validate: false, force: true });
      const recompile = ui.root.querySelector("#wizardRecompileButton");
      if (recompile && typeof recompile.focus === "function") {
        recompile.focus({ preventScroll: true });
      } else {
        focusStepPanel(2);
      }
      return;
    }
    if (target === "acceptance") {
      focusElement("#wizardAddAcceptanceInput");
      return;
    }
    if (target === "client-task-id") {
      focusElement("#wizardClientTaskId");
      return;
    }
    if (target === "nodes" || target === "node") {
      focusElement("#wizardNodes");
      return;
    }
    if (target === "policy") {
      focusElement("#wizardPolicyBox");
      return;
    }
    if (target === "clauses" && clauseId) {
      focusElement(`[data-clause-id="${clauseId}"]`);
      return;
    }
    focusElement("#wizardPreflight");
  }

  return { backStep, nextStep, goStep, fixFromButton };
}
