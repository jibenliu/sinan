import {
  createEmptyDraft, serializeDraft, nextClientTaskId, restoreDraft,
  draftFromScenarioPack, WIZARD_STEPS, cloneJson,
} from "../core/goal.js";
import * as prefs from "../core/prefs.js";
import { resetCreateState } from "./submit.js";

const AUTOSAVE_MS = 350;

// Own the current draft, scenario catalog, URL and autosave timer for one wizard.
export function createDraftStore({ ui, projectId, actor, getScenarioPacks }) {
  const { bridge } = ui;

  let draft = createEmptyDraft({ projectId, actor });
  let scenarioPacks = [];
  let draftNotice = "";
  let draftStatus = "";
  let saveTimer = null;

  function currentScope() {
    return {
      actor: (bridge.getActor && bridge.getActor()) || actor || "",
      project: (bridge.getProject && bridge.getProject()) || projectId || "P9",
    };
  }

  function packById(id) {
    if (!id) return null;
    return scenarioPacks.find((pack) => pack && pack.id === id) || null;
  }

  function selectedPack() {
    return packById(draft.scenarioPackId);
  }

  function syncPackCatalog() {
    try {
      const result = getScenarioPacks ? getScenarioPacks() : [];
      scenarioPacks = Array.isArray(result) ? result.filter((pack) => pack && pack.id) : [];
    } catch {
      scenarioPacks = [];
    }
    return scenarioPacks;
  }

  function queryParams() {
    try {
      return new URLSearchParams(globalThis.location ? globalThis.location.search || "" : "");
    } catch {
      return new URLSearchParams("");
    }
  }

  function scenarioFromQuery() {
    const raw = (queryParams().get("scenario") || "").trim();
    return raw ? packById(raw) : null;
  }

  function syncUrlStep() {
    try {
      if (!globalThis.history || typeof globalThis.history.replaceState !== "function") return;
      const loc = globalThis.location || {};
      const params = new URLSearchParams(loc.search || "");
      for (const key of [...params.keys()]) {
        if (
          ![
            "task",
            "approval",
            "project",
            "view",
            "step",
            "scenario",
            "lang",
            "theme",
            "legacy",
          ].includes(key)
        ) {
          params.delete(key);
        }
      }
      params.set("view", "create");
      if (draft.step > 1) params.set("step", String(draft.step));
      else params.delete("step");
      const query = params.toString();
      const url = `${loc.pathname || "/"}${query ? `?${query}` : ""}${loc.hash || ""}`;
      globalThis.history.replaceState(null, "", url);
    } catch {
      // URL syncing is best-effort.
    }
  }

  function saveNow() {
    cancelSave();
    try {
      // The shell may already have changed projects when it flushes the old wizard.
      const scope = { actor: draft.actor, project: draft.projectId };
      const payload = serializeDraft(draft);
      if (!payload) return { ok: false };
      const result = prefs.setDraft(scope.actor, scope.project, payload);
      draftStatus = result && result.ok ? "wizardDraftSaved" : "";
      return result || { ok: false };
    } catch {
      draftStatus = "";
      return { ok: false };
    }
  }

  function scheduleSave() {
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = setTimeout(() => {
      saveTimer = null;
      saveNow();
    }, AUTOSAVE_MS);
  }

  function ensureClientTaskId() {
    if (!draft.clientTaskId) {
      draft.clientTaskId = nextClientTaskId(
        (bridge.getCreateDefaults && bridge.getCreateDefaults().clientTaskId) || ""
      );
    }
    return draft.clientTaskId;
  }

  function restoreInitialDraft() {
    syncPackCatalog();
    const scope = currentScope();
    actor = scope.actor;
    projectId = scope.project;
    const defaults = (bridge.getCreateDefaults && bridge.getCreateDefaults()) || {};
    defaults.projectId = projectId;
    let stored = null;
    try {
      stored = prefs.getDraft(scope.actor, scope.project);
    } catch {
      stored = null;
    }
    if (stored && (stored.requirement || (stored.goal && (stored.goal.allow || []).length + (stored.goal.deny || []).length > 0) || (stored.requirements || []).length)) {
      draft = restoreDraft(stored, {
        defaults,
        projectId,
        actor: scope.actor,
      });
      draft.projectId = projectId;
      draft.actor = scope.actor;
      draftNotice = "wizardDraftRestored";
      if (draft.selectedNodeId && !draft.execution.nodeId) {
        draft.execution.nodeId = draft.selectedNodeId;
      }
      ensureClientTaskId();
    } else {
      draft = createEmptyDraft({
        projectId,
        actor: scope.actor,
        defaults,
      });
      ensureClientTaskId();
      const queryScenario = scenarioFromQuery();
      if (queryScenario) {
        const packed = draftFromScenarioPack(queryScenario, { defaults });
        if (packed) {
          draft = {
            ...packed,
            projectId,
            actor: scope.actor,
            clientTaskId: draft.clientTaskId,
            execution: { ...draft.execution, ...packed.execution },
            selectedNodeId: draft.selectedNodeId || packed.selectedNodeId,
          };
          draftNotice = "";
        }
      }
    }
    const queryStep = Number(queryParams().get("step") || "1");
    if (
      WIZARD_STEPS.includes(queryStep) &&
      (queryStep === 1 || draft.requirement.trim())
    ) {
      draft.step = queryStep;
    } else if (!WIZARD_STEPS.includes(draft.step)) {
      draft.step = 1;
    }
  }

  // A saved or linked template may still be loading, missing or superseded.
  // Only explicit template changes may switch a draft to the custom policy.
  function policyUnavailable() {
    const linked = (queryParams().get("scenario") || "").trim();
    if (linked && linked !== draft.scenarioPackId) return true;
    const pack = currentPack();
    return Boolean(draft.scenarioPackId && (!pack ||
      (draft.scenarioPackVersion && draft.scenarioPackVersion !== pack.version)));
  }

  function currentPack() {
    return selectedPack();
  }

  function cancelSave() {
    if (saveTimer) {
      clearTimeout(saveTimer);
      saveTimer = null;
    }
  }

  return {
    scheduleSave,
    selectedPack,
    saveNow,
    currentScope,
    currentPack,
    policyUnavailable,
    cancelSave,
    syncUrlStep,
    packById,
    restoreInitialDraft,
    syncPackCatalog,
    scenarioFromQuery,
    get scenarioPacks() { return scenarioPacks; },
    get draftStatus() { return draftStatus; },
    set draftStatus(value) { draftStatus = value; },
    get draftNotice() { return draftNotice; },
    set draftNotice(value) { draftNotice = value; },
    get draft() { return draft; },
    set draft(value) { draft = value; },
  };
}

// Restore, discard or replace the draft after the dependent controllers are ready.
export function createDraftActions({
  ui, store, compiler, editor, checks, fields, nodes, createState,
}) {
  const { T, bridge, render } = ui;
  const {
    currentScope, cancelSave, saveNow, syncUrlStep, packById, scheduleSave,
    restoreInitialDraft,
  } = store;
  const { resetCompiler, scheduleAutoCompile } = compiler;
  const { cancelEdit } = editor;
  const { rebuildPreflight } = checks;
  const { focusElement } = fields;
  const { harnessSelected, loadNodes } = nodes;

  let customSnapshot = null;

  function discardDraft() {
    const scope = currentScope();
    try {
      prefs.removePref(scope.actor, scope.project, "draft");
    } catch {
      // Ignore.
    }
    cancelSave();
    store.draft = createEmptyDraft({ projectId: scope.project, actor: scope.actor });
    store.draft.clientTaskId = nextClientTaskId("");
    store.draft.step = 1;
    resetCompiler();
    resetCreateState(createState);
    cancelEdit();
    store.draftNotice = "";
    store.draftStatus = "wizardDraftCleared";
    ui.stepError = "";
    rebuildPreflight();
    render();
  }

  function selectScenario(packId) {
    if (packId && !store.packById(packId)) return;
    const url = new URL(globalThis.location.href);
    if (url.searchParams.has("scenario")) {
      if (packId) url.searchParams.set("scenario", packId);
      else url.searchParams.delete("scenario");
      globalThis.history.replaceState(globalThis.history.state, "", url);
    }
    const current = currentScope();
    const defaults = {
      ...((bridge.getCreateDefaults && bridge.getCreateDefaults()) || {}),
      projectId: current.project,
    };
    if (!packId) {
      if (store.draft.scenarioPackId && customSnapshot) {
        const restored = customSnapshot;
        customSnapshot = null;
        store.draft = {
          ...restored,
          projectId: store.draft.projectId,
          actor: store.draft.actor,
          clientTaskId: store.draft.clientTaskId,
          execution: { ...store.draft.execution },
          selectedNodeId: store.draft.selectedNodeId,
          step: 1,
          confirmCreate: false,
        };
      } else {
        store.draft.scenarioPackId = "";
        store.draft.scenarioPackVersion = "";
        store.draft.scenarioName = "";
        store.draft.step = 1;
        store.draft.confirmCreate = false;
      }
      store.draftNotice = "";
      ui.stepError = "";
      compiler.setCompileStatus({ error: "" });
      rebuildPreflight();
      saveNow();
      syncUrlStep();
      render();
      return;
    }
    const pack = packById(packId);
    if (!pack) return;
    if (!store.draft.scenarioPackId) {
      customSnapshot = cloneJson({
        version: 1,
        step: store.draft.step,
        requirement: store.draft.requirement,
        scenarioPackId: "",
        scenarioPackVersion: "",
        scenarioName: "",
        goal: store.draft.goal,
        requirements: store.draft.requirements,
        execution: store.draft.execution,
        selectedNodeId: store.draft.selectedNodeId,
        customMakerChecker: store.draft.customMakerChecker,
        requiredApprovals: store.draft.requiredApprovals,
        clientTaskId: store.draft.clientTaskId,
        fallback: store.draft.fallback,
      });
    }
    const packed = draftFromScenarioPack(pack, { defaults });
    store.draft = {
      ...packed,
      projectId: current.project,
      actor: current.actor,
      clientTaskId: store.draft.clientTaskId,
      execution: { ...store.draft.execution },
      selectedNodeId: store.draft.selectedNodeId || store.draft.execution.nodeId,
      customMakerChecker: store.draft.customMakerChecker,
      requiredApprovals: store.draft.requiredApprovals,
      step: 1,
      confirmCreate: false,
    };
    store.draftNotice = "";
    ui.stepError = "";
    compiler.setCompileStatus({ stale: false });
    rebuildPreflight();
    saveNow();
    syncUrlStep();
    render();
  }

  function applyExample(index) {
    const { draft } = store;
    const key = `wizardExample${Number(index)}`;
    const text = T(key);
    if (!text || text.startsWith("wizardExample")) return;
    draft.requirement = text;
    draft.goal.instructionRef = text;
    draft.compiledRequirement = "";
    draft.compiler = { ...draft.compiler, attempted: false, ok: false, source: "none", fallback: false };
    draft.questions = [];
    draft.warnings = [];
    draft.fallback = false;
    draft.needsRecompile = false;
    compiler.setCompileStatus({ stale: true });
    rebuildPreflight();
    scheduleSave();
    scheduleAutoCompile();
    render();
    focusElement("#wizardRequirement");
  }

  function initDraft() {
    restoreInitialDraft();
    const { draft } = store;
    compiler.setCompileStatus({ error: draft.compiler?.error || "" });
    // Old/restored drafts without an explicit harness marker must reselect:
    // clear node and return to the execution step before nodes/create.
    if (draft.step >= 3 && !harnessSelected()) {
      draft.step = 3;
      draft.selectedNodeId = "";
      if (draft.execution) draft.execution.nodeId = "";
      if (draft.requirement.trim()) store.draftNotice = "wizardHarnessReselect";
    }
    rebuildPreflight();
    syncUrlStep();
    if (draft.step >= 3 && harnessSelected()) {
      loadNodes();
    }
  }

  return { applyExample, selectScenario, discardDraft, initDraft };
}
