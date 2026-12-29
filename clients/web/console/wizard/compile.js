import {
  normalizeMultilineText, REQUIREMENT_MAX_CHARS, compileBaseGoal, fallbackDraft,
  applyCompilerResult, scopeGoalToScenario, mergeManualRequirements,
} from "../core/goal.js";
import { safeMessage } from "./text.js";
import { clearCreateError } from "./submit.js";

const DEBOUNCE_COMPILE_MS = 700;
const COMPILE_TIMEOUT_MS = 15000;

// Rule compilation, stale response handling and in-place requirement status.
export function createRuleCompiler({ ui, store, editor, checks, fields, createState }) {
  const { T, bridge, render } = ui;
  const { currentPack, currentScope, scheduleSave } = store;
  const { markChanged, rebuildPreflight } = checks;
  const { focusElement } = fields;

  let compileState = {
    timer: null,
    seq: 0,
    inFlight: false,
    promise: null,
    error: "",
    stale: false,
    message: "",
  };

  function compileNeeded() {
    const { draft } = store;
    if (!draft.requirement.trim()) return false;
    if (draft.needsRecompile === true) return true;
    if (draft.compiler && draft.compiler.attempted && draft.compiledRequirement === draft.requirement) {
      return false;
    }
    const pack = currentPack();
    if (
      pack &&
      draft.compiler &&
      draft.compiler.source === "scenario" &&
      draft.requirement.trim() === (pack.defaultInstruction || "").trim()
    ) {
      return false;
    }
    return true;
  }

  function handleRequirementInput(value, { simpleMode, clearSimpleError }) {
    const { draft } = store;
    const normalized = normalizeMultilineText(value);
    draft.requirement = normalized;
    delete draft.simpleInput;
    draft.goal.instructionRef = normalized;
    draft.confirmCreate = false;
    ui.stepError = "";
    compileState.error = compileState.error && normalized.trim() ? "" : compileState.error;
    clearCreateError(createState);
    compileState.stale = compileNeeded();
    rebuildPreflight();
    scheduleSave();
    if (simpleMode) {
      compileState.stale = false;
      clearSimpleError();
    } else {
      scheduleAutoCompile();
    }
    refreshStep1Status();
  }

  function scheduleAutoCompile() {
    const { editing } = editor;
    cancelCompileTimer();
    if (editing) return;
    if (!compileNeeded()) {
      compileState.stale = false;
      refreshStep1Status();
      return;
    }
    compileState.timer = setTimeout(() => {
      compileState.timer = null;
      runCompile({ auto: true });
    }, DEBOUNCE_COMPILE_MS);
  }

  function setCompileBusy(busy) {
    compileState.inFlight = busy;
    refreshStep1Status();
    const button = ui.root && ui.root.querySelector("#wizardCompileButton");
    if (button) {
      button.disabled = busy;
      button.textContent = busy ? T("wizardCompiling") : T("wizardCompileButton");
    }
  }

  function compileErrorText() {
    if (!compileState.error) return "";
    return `${T("wizardCompileErrorTitle")}: ${compileState.error}`;
  }

  async function runCompile({ auto = false } = {}) {
    if (ui.destroyed) return { ok: false };
    cancelCompileTimer();
    const requirement = normalizeMultilineText(store.draft.requirement);
    if (requirement !== store.draft.requirement) store.draft.requirement = requirement;
    if (!requirement.trim()) {
      compileState.error = T("wizardErrRequirementRequired");
      refreshStep1Status();
      return { ok: false };
    }
    if (requirement.trim().length > REQUIREMENT_MAX_CHARS) {
      compileState.error = T("wizardErrRequirementTooLong", { max: REQUIREMENT_MAX_CHARS });
      refreshStep1Status();
      return { ok: false };
    }
    const seq = ++compileState.seq;
    const base = compileBaseGoal(store.draft);
    const body = { requirement };
    let baseGoalSent = false;
    if (base.ok) {
      // baseGoal carries sourceRefs as {ref, locator} objects. The compile API's
      // top-level sourceRefs is a string list only, so never copy the Goal
      // objects there; baseGoal preserves them losslessly.
      body.baseGoal = base.goal;
      baseGoalSent = true;
      if (Array.isArray(base.goal.acceptanceRefs) && base.goal.acceptanceRefs.length) {
        body.acceptanceRefs = base.goal.acceptanceRefs;
      }
    } else if (store.draft.goal && Array.isArray(store.draft.goal.acceptanceRefs) && store.draft.goal.acceptanceRefs.length) {
      body.acceptanceRefs = store.draft.goal.acceptanceRefs;
    }
    setCompileBusy(true);
    compileState.error = "";
    const timer = setTimeout(() => {
      if (seq === compileState.seq) {
        compileState.error = "timeout";
        setCompileBusy(false);
      }
    }, COMPILE_TIMEOUT_MS);
    let raw;
    try {
      raw = await bridge.api("/v1/goals/compile", {
        method: "POST",
        body,
      });
    } catch (error) {
      clearTimeout(timer);
      if (seq !== compileState.seq || ui.destroyed) return { ok: false };
      compileState.inFlight = false;
      compileState.error = safeMessage(error, "compile request failed");
      const fallback = fallbackDraft(store.draft, {
        error: compileState.error,
        requirement,
      });
      store.draft = {
        ...store.draft,
        ...fallback,
        step: store.draft.step,
        projectId: store.draft.projectId,
        actor: store.draft.actor,
        clientTaskId: store.draft.clientTaskId,
        scenarioPackId: fallback.scenarioPackId || "",
        scenarioPackVersion: fallback.scenarioPackVersion || "",
        scenarioName: fallback.scenarioName || "",
        execution: store.draft.execution,
        selectedNodeId: store.draft.selectedNodeId || store.draft.execution.nodeId,
        customMakerChecker: store.draft.customMakerChecker,
        requiredApprovals: store.draft.requiredApprovals,
      };
      store.draft.compiledRequirement = requirement;
      store.draft.questions = [];
      store.draft.warnings = [];
      store.draft.compilerCandidates = [];
      store.draft.fallback = true;
      store.draft.needsRecompile = false;
      if (store.draft.compiler) store.draft.compiler.unverified = false;
      markChanged({ resetCreate: true });
      render();
      return { ok: false };
    }
    clearTimeout(timer);
    if (seq !== compileState.seq || ui.destroyed) return { ok: false };
    if (store.draft.requirement !== requirement) {
      compileState.inFlight = false;
      compileState.stale = true;
      refreshStep1Status();
      scheduleAutoCompile();
      return { ok: false };
    }
    let mapped;
    try {
      mapped = applyCompilerResult(raw, {
        requirement,
        acceptanceRefs: Array.isArray(store.draft.goal.acceptanceRefs)
          ? store.draft.goal.acceptanceRefs
          : [],
        sourceRefs: Array.isArray(store.draft.goal.sourceRefs) ? store.draft.goal.sourceRefs : [],
        previousGoal: store.draft.goal,
        baseGoalSent,
        actor: currentScope().actor,
      });
    } catch (error) {
      mapped = { ok: false, error: "malformed", message: safeMessage(error) };
    }
    compileState.inFlight = false;
    if (!mapped || !mapped.ok) {
      compileState.error = (mapped && mapped.message) || "malformed compiler response";
      const fallback = fallbackDraft(store.draft, {
        error: compileState.error,
        requirement,
      });
      store.draft = {
        ...store.draft,
        ...fallback,
        step: store.draft.step,
        projectId: store.draft.projectId,
        actor: store.draft.actor,
        clientTaskId: store.draft.clientTaskId,
        scenarioPackId: fallback.scenarioPackId || "",
        scenarioPackVersion: fallback.scenarioPackVersion || "",
        scenarioName: fallback.scenarioName || "",
        execution: store.draft.execution,
        selectedNodeId: store.draft.selectedNodeId || store.draft.execution.nodeId,
        customMakerChecker: store.draft.customMakerChecker,
        requiredApprovals: store.draft.requiredApprovals,
      };
      store.draft.compiledRequirement = requirement;
      store.draft.fallback = true;
      store.draft.needsRecompile = false;
      if (store.draft.compiler) store.draft.compiler.unverified = false;
      markChanged({ resetCreate: true });
      if (!editor.editing) render();
      return { ok: false };
    }
    compileState.error = "";
    compileState.stale = false;
    // Scenario-pack drafts keep the template's allow/deny scope authoritative:
    // compiler candidates outside the pack's allow paths are filtered out (and
    // reported as a warning) instead of producing out-of-scope blockers.
    const activePack = currentPack();
    const scopeWarnings = [];
    let scopedGoal = mapped.goal;
    if (activePack) {
      const scoped = scopeGoalToScenario(mapped.goal, activePack, {
        previousGoal: store.draft.goal,
        requirement,
      });
      scopedGoal = scoped.goal;
      if (scoped.dropped.length) {
        const refs = scoped.dropped
          .map((item) => `${item.side}:${item.objectRef}`)
          .join(", ");
        scopeWarnings.push(
          `SCENARIO_SCOPE_FILTER: dropped out-of-scope compiler clause(s) ${refs}; kept ${activePack.id}@${activePack.version} template scope.`
        );
      }
    }
    store.draft.goal = scopedGoal;
    if (!store.draft.goal.instructionRef) store.draft.goal.instructionRef = requirement;
    // Recompile refreshes compiler candidates but preserves manually added
    // must-satisfy guidance clauses from this session.
    store.draft.requirements = mergeManualRequirements(
      mapped.requirements,
      store.draft.requirements
    );
    store.draft.acceptanceCandidates = mapped.acceptanceCandidates;
    store.draft.compilerCandidates = mapped.compilerCandidates;
    store.draft.questions = mapped.questions;
    store.draft.warnings = [...(mapped.warnings || []), ...scopeWarnings];
    store.draft.compiler = { ...mapped.compiler, unverified: false };
    store.draft.fallback = false;
    store.draft.needsRecompile = false;
    store.draft.compiledRequirement = requirement;
    store.draft.confirmCreate = false;
    clearCreateError(createState);
    markChanged();
    // Preserve the in-progress editor until its next user action renders it.
    if (editor.editing) return { ok: true };
    if (
      store.draft.step === 1 &&
      globalThis.document &&
      globalThis.document.activeElement &&
      globalThis.document.activeElement.id === "wizardRequirement"
    ) {
      // Keep textarea focus/cursor: update only the status/counter/buttons.
      refreshStep1Status();
      rebuildPreflight();
    } else {
      render();
    }
    return { ok: true };
  }

  async function ensureCompiledForNext() {
    if (!store.draft.requirement.trim()) {
      ui.stepError = T("wizardErrRequirementRequired");
      render();
      focusElement("#wizardRequirement");
      return false;
    }
    if (compileState.inFlight) {
      const started = Date.now();
      while (
        compileState.inFlight &&
        !ui.destroyed &&
        Date.now() - started < COMPILE_TIMEOUT_MS + 1000
      ) {
        await new Promise((resolve) => setTimeout(resolve, 60));
      }
    }
    if (!store.draft.requirement.trim()) {
      ui.stepError = T("wizardErrRequirementRequired");
      render();
      return false;
    }
    if (compileNeeded()) {
      await runCompile({ auto: false });
    }
    return true;
  }

  function compileStatusContent() {
    const { draft } = store;
    if (compileState.error) {
      return {
        tone: "error",
        text: `${T("wizardCompileErrorTitle")}: ${compileState.error}. ${T("wizardCompileErrorBody")}`,
      };
    }
    if (compileState.inFlight) {
      return { tone: "", text: T("wizardCompiling") };
    }
    if (!draft.requirement.trim()) {
      return { tone: "", text: T("wizardCompileHint") };
    }
    if (
      draft.needsRecompile === true ||
      (draft.compiler && draft.compiler.unverified === true) ||
      (draft.compiler && draft.compiler.source === "restored")
    ) {
      return { tone: "warning", text: T("wizardDraftUnverified") };
    }
    if (draft.fallback === true || (draft.compiler && draft.compiler.fallback === true)) {
      return { tone: "warning", text: T("wizardCompileFailed") };
    }
    if (compileNeeded()) {
      return { tone: "", text: T("wizardCompileStale") };
    }
    if (draft.compiler && draft.compiler.ok) {
      const clauseCount =
        (draft.goal.allow || []).length +
        (draft.goal.deny || []).length +
        (draft.requirements || []).length;
      if (draft.compiler.source === "scenario" && draft.scenarioPackId) {
        return {
          tone: "ok",
          text: T("wizardScenarioPrefilled", {
            pack: draft.scenarioPackId,
            clauses: clauseCount,
            acceptance: (draft.goal.acceptanceRefs || []).length,
          }),
        };
      }
      return {
        tone: "ok",
        text: T("wizardCompileOk", {
          clauses: clauseCount,
          questions: (draft.questions || []).length,
          warnings: (draft.warnings || []).length,
        }),
      };
    }
    return { tone: "", text: T("wizardCompileHint") };
  }

  function refreshStep1Status() {
    const { draft } = store;
    if (!ui.root) return;
    const counter = ui.root.querySelector("#wizardRequirementCount");
    if (counter) {
      const count = draft.requirement.length;
      counter.textContent = T("wizardCharCount", {
        count,
        max: REQUIREMENT_MAX_CHARS,
      });
      counter.dataset.over = count > REQUIREMENT_MAX_CHARS ? "true" : "false";
    }
    const status = ui.root.querySelector("#wizardCompileStatus");
    if (status) {
      const content = compileStatusContent();
      status.textContent = content.text;
      status.dataset.tone = content.tone;
    }
    const button = ui.root.querySelector("#wizardCompileButton");
    if (button) {
      button.disabled = compileState.inFlight === true;
      button.textContent = compileState.inFlight ? T("wizardCompiling") : T("wizardCompileButton");
    }
    const next = ui.root.querySelector("#wizardNext1");
    if (next) {
      next.disabled = !draft.requirement.trim() || draft.requirement.length > REQUIREMENT_MAX_CHARS;
    }
    const notice = ui.root.querySelector("#wizardDraftStatus");
    if (notice) notice.textContent = store.draftStatus ? T(store.draftStatus) : "";
  }

  function resetCompiler() {
    compileState = {
      timer: null,
      seq: compileState.seq + 1,
      inFlight: false,
      promise: null,
      error: "",
      stale: false,
      message: "",
    };
  }

  function cancelCompilation() {
    cancelCompileTimer();
    invalidateCompile();
    compileState.inFlight = false;
  }

  function invalidateCompile() {
    compileState.seq += 1;
  }

  function setCompileStatus({ error = "", stale = compileState.stale }) {
    compileState.error = error;
    compileState.stale = stale;
  }

  function cancelCompileTimer() {
    if (compileState.timer) {
      clearTimeout(compileState.timer);
      compileState.timer = null;
    }
  }

  return {
    resetCompiler,
    scheduleAutoCompile,
    cancelCompilation,
    ensureCompiledForNext,
    compileStatusContent,
    runCompile,
    handleRequirementInput,
    refreshStep1Status,
    cancelCompileTimer,
    invalidateCompile,
    setCompileStatus,
    get compileState() { return compileState; },
  };
}
