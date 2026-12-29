import { safeMessage } from "./text.js";
import { buildCreateRequest, nextClientTaskId } from "../core/goal.js";
import * as prefs from "../core/prefs.js";

export function createSubmissionState() {
  return {
    submitting: false,
    error: null,
    code: "",
    keyReused: false,
    lastRequest: null,
  };
}

export function resetCreateState(state) {
  Object.assign(state, createSubmissionState());
}

export function clearCreateError(state) {
  state.error = null;
  state.code = "";
  state.keyReused = false;
}

// Validate the current draft and submit once using its existing client task ID.
export function createTaskSubmission({
  ui, store, checks, nodes, fields, simple, createState, onCreated,
}) {
  const { T, bridge, render } = ui;
  const { rebuildPreflight } = checks;
  const {
    harnessSelected, harnessRequiredError, nodeSelectionReady, loadNodes, nodeNoneError,
  } = nodes;
  const { syncUrlStep, currentPack, saveNow, currentScope, cancelSave } = store;
  const { focusElement } = fields;

  function createErrorMessage(error) {
    const code = (error && error.code) || "";
    const status = error && error.status;
    const message = safeMessage(error, T("errorGeneric"));
    if (code === "KEY_REUSED" || (status === 409 && /KEY_REUSED/i.test(message))) {
      return { code: "KEY_REUSED", key: "wizardCreateErrorKeyReused", params: {} };
    }
    if (code === "APPROVAL_POLICY_CONFLICT") {
      return {
        code,
        key: "wizardCreateErrorPolicyConflict",
        params: { message },
      };
    }
    if (code === "INVALID_REQUEST" || status === 400) {
      return { code: code || "INVALID_REQUEST", key: "wizardCreateErrorInvalid", params: { message } };
    }
    if (code === "FORBIDDEN" || status === 403) {
      return { code: code || "FORBIDDEN", key: "wizardCreateErrorForbidden", params: { message } };
    }
    if (code === "UNAUTHENTICATED" || status === 401) {
      return { code: code || "UNAUTHENTICATED", key: "wizardCreateErrorUnauthenticated", params: { message } };
    }
    if (!status) {
      return { code: code || "NETWORK", key: "wizardCreateErrorNetwork", params: { message } };
    }
    return { code, key: "wizardCreateErrorGeneric", params: { message } };
  }

  async function submitCreate() {
    if (createState.submitting || ui.destroyed) return;
    rebuildPreflight();
    if (!harnessSelected()) {
      // Explicit harness required: never auto-select a harness or POST.
      ui.stepError = harnessRequiredError();
      store.draft.step = 3;
      store.draft.confirmCreate = false;
      syncUrlStep();
      render();
      focusElement("#wizardHarnessSection");
      return;
    }
    if (nodes.nodesState.status !== "ok" || !nodeSelectionReady()) {
      await loadNodes({ force: true });
    }
    if (!nodeSelectionReady()) {
      ui.stepError = nodeNoneError();
      render();
      focusElement("#wizardNodes");
      return;
    }
    if (ui.destroyed || createState.submitting) return;
    if (simple?.simpleMode && simple.versionBlocked) {
      ui.stepError = T("wizardSessionReselect");
      render();
      return;
    }
    if (store.policyUnavailable()) {
      ui.stepError = T("wizardSimplePolicyUnavailable");
      render();
      return;
    }
    const tool = nodes.projectTools.find((item) => item.value === store.draft.execution.harness);
    if (tool?.readOnly && (store.draft.execution.mode !== "READ_ONLY" || store.draft.goal.allow.length)) {
      ui.stepError = T("wizardToolNoWrite");
      render();
      return;
    }
    const pack = currentPack();
    const request = buildCreateRequest(store.draft, {
      scenarioPack: pack,
      defaults: (bridge.getCreateDefaults && bridge.getCreateDefaults()) || {},
      clientTaskId: store.draft.clientTaskId,
      executionMeta: simple && simple.simpleMode
        ? (
          typeof simple.simpleExecutionMeta === "function"
            ? simple.simpleExecutionMeta()
            : { deliveryType: simple.simpleDelivery }
        )
        : {},
    });
    if (!checks.preflightResult.ok || !request.ok) {
      ui.stepError = T("wizardPreflightBlocked", {
        count: (request.errors || checks.preflightResult.errors || []).length,
      });
      store.draft.step = 2;
      syncUrlStep();
      render();
      focusElement("#wizardPreflight");
      return;
    }
    if (store.draft.confirmCreate !== true) return;
    createState.submitting = true;
    clearCreateError(createState);
    ui.stepError = "";
    render();
    const auto = simple.simpleMode && simple.simpleAuto;
    const acceptFinal = auto && simple.simpleAutoAcceptFinal;
    const requestKey = request.idempotencyKey;
    let result;
    let error = null;
    try {
      result = await bridge.api("/v1/tasks", {
        method: "POST",
        body: request.body,
        idempotencyKey: requestKey,
      });
    } catch (caught) {
      error = caught;
    }
    if (ui.destroyed) return;
    createState.submitting = false;
    if (error) {
      const mapped = createErrorMessage(error);
      const sessionError = request.body.expectedSessionVersion && ({
        DEVELOPMENT_SESSION_VERSION_MISMATCH: "wizardSessionConflict",
        DEVELOPMENT_SESSION_BUSY: "wizardSessionConflictBusy",
        DEVELOPMENT_SESSION_NEEDS_SYNC: "wizardSessionConflictSync",
        DEVELOPMENT_SESSION_CLOSED: "wizardSessionConflict",
        DEVELOPMENT_SESSION_NODE_MISMATCH: "wizardSessionConflictNode",
        DEVELOPMENT_SESSION_PROJECT_MISMATCH: "wizardSessionConflictNode",
        WORKSPACE_SESSION_UNAVAILABLE: "wizardSessionConflictNode",
      })[mapped.code];
      if (sessionError) simple.invalidateVersion();
      createState.error = sessionError ? T(sessionError) : T(mapped.key, mapped.params);
      createState.code = mapped.code;
      createState.keyReused = mapped.code === "KEY_REUSED";
      createState.lastRequest = request;
      saveNow();
      render();
      focusElement("#wizardCreateError");
      return;
    }
    await completeCreate(result, request, auto, acceptFinal);
  }

  async function completeCreate(result, request, simpleAuto = false, simpleAutoAcceptFinal = false) {
    const scope = currentScope();
    try {
      prefs.removePref(scope.actor, scope.project, "draft");
    } catch {
      // Draft cleanup is best-effort after a successful create.
    }
    cancelSave();
    const nextId = nextClientTaskId(store.draft.clientTaskId);
    if (typeof onCreated === "function") {
      await onCreated(result, {
        request,
        nextClientTaskId: nextId,
        simpleMode: simple.simpleMode,
        simpleAuto,
        simpleAutoAcceptFinal: simpleAutoAcceptFinal === true,
      });
    }
  }

  function rotateClientTaskId() {
    const { draft } = store;
    draft.clientTaskId = (bridge.nextClientTaskId
      ? bridge.nextClientTaskId(draft.clientTaskId || "")
      : nextClientTaskId(draft.clientTaskId || ""));
    draft.confirmCreate = false;
    clearCreateError(createState);
    ui.stepError = "";
    rebuildPreflight();
    saveNow();
    render();
    focusElement("#wizardClientTaskId");
  }

  return { submitCreate, rotateClientTaskId, completeCreate };
}
