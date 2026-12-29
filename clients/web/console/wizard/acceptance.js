import { isPlainObject, REQUIREMENT_MAX_CHARS } from "../core/goal.js";
import { safeMessage } from "./text.js";
import { renderAcceptance } from "./acceptance-view.js";

const PREVIEW_STATES = ["EXPLORING", "NEEDS_INPUT", "PLAN_ONLY", "READY"];
const MAX_POLLS = 60;
const STARTUP_RETRIES = [500, 1000, 2000, 3500];

// A stale or incomplete preview must never turn into a P2 task.
function confirmedRequest(input, preview, clientTaskId) {
  if (preview.previewState !== "READY" || preview.canCreate !== true ||
      !Array.isArray(preview.unresolved) || preview.unresolved.length) return null;
  const { creationDefaults, contract, goal, methodProposal, requirementRef, previewDigest } = preview;
  if (!creationDefaults?.mode || !creationDefaults.capabilityRef || !creationDefaults.sopRef ||
      !isPlainObject(goal) || !isPlainObject(methodProposal) || !isPlainObject(preview.effectivePolicy) ||
      !requirementRef || !previewDigest || contract?.schemaVersion !== "acceptance/v1" ||
      contract.requirementRef !== requirementRef || !Array.isArray(contract.criteria) ||
      !contract.criteria.some((item) => item?.required === true)) {
    return null;
  }
  const { projectId, nodeId, harness, requestedPolicy } = input;
  const { mode, capabilityRef, sopRef } = creationDefaults;
  return {
    idempotencyKey: `ui-acceptance:${clientTaskId}`,
    body: {
      projectId, nodeId, harness, requirementRef, clientTaskId, mode, capabilityRef, sopRef,
      goal, requestedPolicy, contract, previewDigest, methodProposal,
    },
  };
}

// This lifecycle is scoped to the wizard. Store only the existing draft in prefs,
// never project facts, preview references, manual JSON or the submitted payload.
export function createAcceptanceWizard({ ui, store, simple, compiler, submission, createState, nodes }) {
  const { bridge, render, T } = ui;
  const state = {
    mode: "", loading: true, nodes: [], nodeId: "", error: "", manual: false,
    criteria: "", methodProposal: "", preview: null, reading: false,
    request: null, uncertain: false, completed: false,
  };
  let generation = 0;
  let pollTimer, startupTimer;
  let scope;

  function current() {
    const now = store.currentScope();
    return !ui.destroyed && now.actor === scope.actor && now.project === scope.project;
  }

  function invalidate() {
    ++generation;
    clearTimeout(pollTimer);
    clearTimeout(startupTimer);
    state.reading = false;
    state.preview = null;
    state.request = null;
    state.error = "";
  }

  function waitingForTools() {
    return state.mode === "LEGACY" && simple.simpleMode && store.draft.step === 1 &&
      !nodes.projectTools.length && !simple.simpleReviewReady() && !locked();
  }

  async function discover(attempt = 0) {
    clearTimeout(startupTimer);
    scope = store.currentScope();
    state.loading = !attempt;
    state.error = "";
    const ticket = ++generation;
    try {
      const result = await bridge.api(`/v1/projects/${encodeURIComponent(scope.project)}/nodes`);
      if (!current() || generation !== ticket) return;
      if (attempt && !waitingForTools()) return;
      if (!Array.isArray(result?.nodes)) throw new Error(T("acceptanceUnavailable"));
      nodes.recordProjectTools(result.nodes);
      simple.offerProjectDelivery?.(result.nodes);
      const capable = result.nodes.filter((node) =>
        ["OPTIONAL", "REQUIRED"].includes(node?.acceptanceCapabilities?.mode));
      if (capable.some((node) => node.acceptanceCapabilities.mode === "REQUIRED")) {
        state.mode = "REQUIRED";
      } else if (capable.length) {
        state.mode = "OPTIONAL";
      } else if (!state.mode) {
        state.mode = "LEGACY";
      }
      state.nodes = capable.filter((node) => node.online && node.nodeId).map((node) => ({
        nodeId: node.nodeId,
        harness: node.environment?.harness || node.harness,
      })).filter((node) => ["codex", "claude"].includes(node.harness));
      const selected = state.nodeId || store.draft.selectedNodeId;
      state.nodeId = state.nodes.find((node) => node.nodeId === selected)?.nodeId ||
        state.nodes[0]?.nodeId || "";
    } catch (error) {
      if (!current() || generation !== ticket) return;
      state.error = safeMessage(error, T("acceptanceUnavailable"));
    }
    state.loading = false;
    // The Host may have just registered the project. Only refresh discovery,
    // never replay a draft, validation, preview or task submission.
    if (attempt < STARTUP_RETRIES.length && waitingForTools()) {
      startupTimer = setTimeout(() => {
        if (current() && generation === ticket && waitingForTools()) void discover(attempt + 1);
      }, STARTUP_RETRIES[attempt]);
      startupTimer.unref?.();
    }
    if (!attempt || !waitingForTools()) render();
  }

  function previewBody() {
    if (store.policyUnavailable() || store.draft.scenarioPackId || store.draft.customMakerChecker) {
      // Independent preview has no legacy template or custom-quorum field.
      throw new Error(T("wizardIndependentPolicy"));
    }
    const requirement = store.draft.requirement;
    if (!requirement.trim()) throw new Error(T("wizardErrRequirementRequired"));
    const { nodeId, harness } = state.nodes.find((node) => node.nodeId === state.nodeId);
    const body = { projectId: scope.project, nodeId, harness, requirement, requestedPolicy: {} };
    for (const field of ["criteria", "methodProposal"]) {
      if (!state[field].trim()) continue;
      try {
        body[field] = JSON.parse(state[field]);
      } catch {
        throw new Error(T("acceptanceInvalid", { field }));
      }
      if (!(field === "criteria" ? Array.isArray(body[field]) : isPlainObject(body[field]))) {
        throw new Error(T("acceptanceInvalid", { field }));
      }
    }
    return body;
  }

  async function readPreview(body, ticket, count = 0) {
    if (!current() || generation !== ticket) return;
    try {
      const result = await bridge.api("/v1/acceptance/preview", { method: "POST", body });
      if (!current() || generation !== ticket) return;
      if (!PREVIEW_STATES.includes(result?.previewState)) {
        throw new Error(T("acceptanceUnavailable"));
      }
      state.preview = result;
      if (result.previewState === "EXPLORING") {
        if (!result.contextRef || count >= MAX_POLLS) throw new Error(T("acceptanceTimeout"));
        const next = { ...body, contextRef: result.contextRef };
        pollTimer = setTimeout(() => readPreview(next, ticket, count + 1), 1000);
      } else {
        state.reading = false;
        state.request = confirmedRequest(body, result, store.draft.clientTaskId);
        if (result.previewState === "READY" && !state.request) {
          state.error = T("acceptanceIncomplete");
        }
      }
    } catch (error) {
      if (!current() || generation !== ticket) return;
      state.reading = false;
      state.preview = null;
      state.error = safeMessage(error, T("acceptanceUnavailable"));
    }
    render();
  }

  function preview() {
    if (state.reading || !state.nodeId) return;
    invalidate();
    let body;
    try {
      body = previewBody();
    } catch (error) {
      state.error = error.message;
      render();
      return;
    }
    state.reading = true;
    render();
    return readPreview(body, generation);
  }

  // Look up the original intent before allowing an explicit retry after a lost
  // response. A second POST, if needed, uses exactly the same key and body.
  async function findCreated(request) {
    const params = new URLSearchParams({ projectId: scope.project, creator: scope.actor });
    const page = await bridge.api(`/v1/tasks?${params}`);
    const found = page.items.find((item) => item.projectId === scope.project &&
      item.creator === scope.actor && item.clientTaskId === request.body.clientTaskId);
    if (!found || !current()) return null;
    const task = await bridge.api(`/v1/tasks/${encodeURIComponent(found.taskId)}`);
    if (task.acceptanceMode !== "ACCEPTANCE_V1") throw new Error(T("acceptanceIncomplete"));
    return task;
  }

  async function submit() {
    const { request } = state;
    if (!request || createState.submitting || state.completed) return;
    createState.submitting = true;
    state.error = "";
    store.saveNow();
    render();
    let result;
    let checking = state.uncertain;
    try {
      if (checking) result = await findCreated(request);
      if (!current()) return;
      checking = false;
      if (!result) {
        result = await bridge.api("/v1/acceptance/tasks", { method: "POST", ...request });
        if (!result?.taskId || result.mode !== "ACCEPTANCE_V1") throw new Error();
      }
    } catch (error) {
      if (!current()) return;
      state.uncertain = checking || !error.status || error.status >= 500 || error.status === 408;
      if (state.uncertain) {
        state.error = T("acceptanceUnknown");
      } else {
        invalidate();
        state.error = `${T("acceptanceReviewAgain")} ${safeMessage(error)}`;
      }
    } finally {
      createState.submitting = false;
    }
    if (!current()) return;
    if (!result || state.error) {
      render();
      return;
    }
    state.completed = true;
    await submission.completeCreate(result, request);
  }

  function locked() {
    return createState.submitting || state.uncertain || state.completed;
  }

  async function act(action) {
    if (!current() || state.completed || createState.submitting) return;
    if (action === "wizard-acceptance-create") return submit();
    if (locked() || state.loading) return;
    switch (action) {
      case "wizard-acceptance-preview":
        return preview();
      case "wizard-acceptance-nodes":
        invalidate();
        return discover();
      case "wizard-acceptance-manual":
        state.manual = !state.manual;
        render();
        break;
      case "wizard-acceptance-copy":
        if (!state.preview) return;
        state.criteria = JSON.stringify(state.preview.contract?.criteria, null, 2) || "";
        state.methodProposal = JSON.stringify(state.preview.methodProposal, null, 2) || "";
        invalidate();
        render();
        break;
      case "wizard-switch-advanced":
        if (state.mode !== "OPTIONAL") return;
        invalidate();
        simple.switchToAdvanced();
        break;
    }
  }

  function input(target) {
    if (locked() || state.loading) return;
    if (target.id === "wizardAcceptanceCriteria") state.criteria = target.value;
    else if (target.id === "wizardAcceptanceMethod") state.methodProposal = target.value;
    else if (target.id !== "wizardRequirement") return;
    invalidate();
    // Clear only the result so that editing, caret position and IME survive.
    ui.root.querySelector("#wizardAcceptanceResult")?.replaceChildren();
    const button = ui.root.querySelector("#wizardAcceptancePreview");
    if (button) button.disabled = !state.nodeId;
  }

  function change(target) {
    if (locked() || state.loading) return;
    if (target.id === "wizardAcceptanceNode") {
      state.nodeId = target.value;
    } else if (target.id === "wizardAcceptanceTemplate") {
      const pack = store.packById(target.value);
      if (!pack?.defaultInstruction || pack.approvalPolicy?.makerChecker) return;
      const currentText = store.draft.requirement;
      const example = pack.defaultInstruction.replace(/通过 AC\d+(?:、AC\d+)* 验证/g, "通过项目检查");
      const text = currentText.trim() ? currentText + "\n" + example : example;
      if (text.length > REQUIREMENT_MAX_CHARS) {
        invalidate();
        state.error = T("wizardErrRequirementTooLong", { max: REQUIREMENT_MAX_CHARS });
        render();
        return;
      }
      compiler.handleRequirementInput(text, simple);
    } else {
      return;
    }
    invalidate();
    render();
  }

  return {
    discover, invalidate, input, change, act,
    panel: () => renderAcceptance({ T, store, state, locked: locked(), submitting: createState.submitting }),
    get active() { return simple.simpleMode && state.mode !== "LEGACY"; },
  };
}
