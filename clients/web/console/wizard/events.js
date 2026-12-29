import { clampRequiredApprovals } from "../core/goal.js";

// One delegated listener per event type on the wizard root.
export function createWizardEvents({
  ui, store, navigation, compiler, fields, agent, simple, actions, nodes, editor,
  submission, checks, review, acceptance, onCancel,
}) {
  const { render } = ui;

  let composing = false;

  async function handleAction(action, target) {
    if (acceptance.active && action !== "wizard-cancel") {
      await acceptance.act(action);
      return;
    }
    switch (action) {
      case "wizard-cancel":
        if (typeof onCancel === "function") onCancel();
        break;
      case "wizard-back":
        navigation.backStep();
        break;
      case "wizard-next":
        await navigation.nextStep();
        break;
      case "wizard-compile":
        await compiler.runCompile({ auto: false });
        if (compiler.compileState.error) {
          render();
          fields.focusElement("#wizardCompileStatus");
        }
        break;
      case "wizard-agent-draft":
        await agent.runAgentDraft(target.getAttribute("data-harness") || "");
        break;
      case "wizard-switch-advanced":
        simple.switchToAdvanced();
        break;
      case "wizard-switch-simple":
        simple.switchToSimple();
        break;
      case "wizard-simple-edit":
        simple.editSimpleRequirement();
        break;
      case "wizard-simple-run":
        await simple.runSimpleCreate();
        break;
      case "wizard-simple-acceptance-use-matching":
        simple.useMatchingAcceptance();
        break;
      case "wizard-recompile":
        await compiler.runCompile({ auto: false });
        break;
      case "wizard-example":
        actions.applyExample(target.getAttribute("data-example"));
        break;
      case "wizard-select-scenario":
        actions.selectScenario(target.getAttribute("data-pack-id") || "");
        break;
      case "wizard-select-node":
        nodes.selectNode(target.getAttribute("data-node-choice") || target.getAttribute("data-node-id") || "");
        break;
      case "wizard-retry-nodes":
        await nodes.retryNodes();
        break;
      case "wizard-edit-clause":
        editor.startEditClause(target.getAttribute("data-group") || "allow", Number(target.getAttribute("data-index")));
        break;
      case "wizard-delete-clause":
        editor.deleteClause(target.getAttribute("data-group") || "allow", Number(target.getAttribute("data-index")));
        break;
      case "wizard-add-allow":
        editor.startAddClause("allow");
        break;
      case "wizard-add-deny":
        editor.startAddClause("deny");
        break;
      case "wizard-add-requirement":
        editor.startAddRequirement();
        break;
      case "wizard-edit-requirement":
        if (target.closest("#wizardQuestions")) {
          navigation.goStep(1, { validate: false, force: true });
          fields.focusElement("#wizardRequirement");
        } else {
          editor.startEditRequirement(Number(target.getAttribute("data-index")));
        }
        break;
      case "wizard-delete-requirement":
        editor.deleteRequirement(Number(target.getAttribute("data-index")));
        break;
      case "wizard-save-clause":
        editor.saveEditor();
        break;
      case "wizard-cancel-edit":
        editor.cancelEdit();
        ui.stepError = "";
        render();
        break;
      case "wizard-add-acceptance":
        editor.addAcceptanceFromDom();
        break;
      case "wizard-remove-acceptance":
        editor.removeAcceptance(Number(target.getAttribute("data-index")));
        break;
      case "wizard-fix":
        navigation.fixFromButton(target);
        break;
      case "wizard-new-client-task-id":
        submission.rotateClientTaskId();
        break;
      case "wizard-create-task":
        await submission.submitCreate();
        break;
      case "wizard-import-json":
        editor.importGoalJson();
        break;
      case "wizard-export-json":
        editor.exportGoalJson();
        break;
      case "wizard-discard-draft":
        actions.discardDraft();
        break;
      default:
        break;
    }
  }

  function onRootClick(event) {
    const stepButton = event.target.closest ? event.target.closest("[data-wizard-step]") : null;
    if (stepButton && ui.root.contains(stepButton)) {
      event.preventDefault();
      event.stopPropagation();
      navigation.goStep(Number(stepButton.getAttribute("data-wizard-step")));
      return;
    }
    const actionEl = event.target.closest ? event.target.closest("[data-action]") : null;
    if (!actionEl || !ui.root.contains(actionEl)) return;
    const action = actionEl.getAttribute("data-action") || "";
    if (!action.startsWith("wizard-")) return;
    event.preventDefault();
    event.stopPropagation();
    if (actionEl.disabled) return;
    handleAction(action, actionEl);
  }

  function onRootInput(event) {
    const { draft } = store;
    const target = event.target;
    if (!target) return;
    if (acceptance.active) acceptance.input(target);
    if (event.isComposing || composing) {
      if (target.id === "wizardRequirement") {
        draft.requirement = target.value;
        draft.goal.instructionRef = target.value;
        compiler.refreshStep1Status();
        return;
      }
    }
    if (target.id === "wizardRequirement") {
      compiler.handleRequirementInput(target.value, simple);
      return;
    }
    if (target.id === "wizardAddAcceptanceInput") {
      editor.setAcceptanceInput(target.value);
      return;
    }
    if (target.id === "wizardSimpleAcceptance") {
      simple.updateSimpleAcceptance(target.value);
      return;
    }
    if (target.id === "wizardSimpleAnalysisPath") {
      simple.updateAnalysisPath(target.value);
      return;
    }
    if (target.id === "wizardSimpleDevelopmentSession") {
      simple.updateDevelopmentSession(target.value);
      return;
    }
    if (target.id === "wizardSimpleMaterials") {
      simple.updateMaterialsText(target.value);
      return;
    }
    if (target.id === "wizardClientTaskId") {
      draft.clientTaskId = target.value;
      store.scheduleSave();
      review.updateStep4Key();
      return;
    }
    if (target.getAttribute && target.getAttribute("data-clause-field")) {
      editor.updateEditorField(target);
      return;
    }
  }

  function onRootChange(event) {
    const { draft } = store;
    const target = event.target;
    if (!target) return;
    if (acceptance.active) {
      acceptance.change(target);
      return;
    }
    if (target.getAttribute && target.getAttribute("data-simple-acceptance-choice")) {
      simple.selectSimpleAcceptance();
      return;
    }
    if (target.id === "wizardSimpleDelivery") {
      simple.setDelivery(target.value);
      return;
    }
    if (target.id === "wizardSimpleDevelopmentSessionSelect") {
      simple.updateDevelopmentSession(target.value);
      simple.renderSimple();
      return;
    }
    if (target.id === "wizardSimpleAuto") {
      simple.setSimpleAuto(target.checked === true);
      return;
    }
    if (target.id === "wizardConfirmCreate") {
      draft.confirmCreate = target.checked === true;
      store.scheduleSave();
      review.updateCreateButton();
      return;
    }
    if (target.id === "wizardMakerChecker") {
      draft.customMakerChecker = target.checked === true;
      if (draft.customMakerChecker) {
        draft.requiredApprovals = clampRequiredApprovals(draft.requiredApprovals);
      }
      checks.markChanged();
      store.saveNow();
      render();
      return;
    }
    if (target.id === "wizardRequiredApprovals") {
      draft.requiredApprovals = clampRequiredApprovals(target.value);
      checks.markChanged();
      store.saveNow();
      render();
      return;
    }
    if (target.getAttribute && target.getAttribute("data-harness-radio") === "true") {
      if (target.checked === true && target.value) {
        nodes.updateExecutionField("harness", target.value);
      }
      return;
    }
    if (target.id === "wizardHarness" || target.id === "wizardMode") {
      nodes.updateExecutionField(target.getAttribute("data-execution-field") || (target.id === "wizardHarness" ? "harness" : "mode"), target.value.trim());
      return;
    }
    if (target.id === "wizardCapability" || target.id === "wizardSop") {
      nodes.updateExecutionField(target.getAttribute("data-execution-field") || (target.id === "wizardCapability" ? "capabilityRef" : "sopRef"), target.value.trim());
      return;
    }
    if (target.id === "wizardClientTaskId") {
      draft.clientTaskId = target.value.trim();
      checks.markChanged();
      store.saveNow();
      render();
      return;
    }
    if (target.getAttribute && target.getAttribute("data-clause-field")) {
      editor.updateEditorField(target);
    }
  }

  function onRootKeydown(event) {
    const { simpleMode } = simple;
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      if (event.target && event.target.id === "wizardRequirement") {
        event.preventDefault();
        if (!simpleMode) compiler.runCompile({ auto: false });
      }
    }
  }

  function onToggleCapture(event) {
    if (event.target && event.target.id === "wizardAdvancedJson") {
      editor.setJsonOpen(event.target.open === true);
    }
    if (event.target && event.target.id === "wizardAdvancedExecution") {
      ui.advancedExecutionOpen = event.target.open === true;
    }
  }

  function onCompositionStart(event) {
    if (event.target && event.target.id === "wizardRequirement") {
      composing = true;
      compiler.cancelCompileTimer();
    }
  }

  function onCompositionEnd(event) {
    if (event.target && event.target.id === "wizardRequirement") {
      composing = false;
      compiler.handleRequirementInput(event.target.value, simple);
    }
  }

  function bindRoot() {
    if (!ui.root) return;
    ui.root.addEventListener("click", onRootClick);
    ui.root.addEventListener("input", onRootInput);
    ui.root.addEventListener("change", onRootChange);
    ui.root.addEventListener("keydown", onRootKeydown);
    ui.root.addEventListener("compositionstart", onCompositionStart, true);
    ui.root.addEventListener("compositionend", onCompositionEnd, true);
    ui.root.addEventListener("toggle", onToggleCapture, true);
  }

  return { bindRoot };
}
