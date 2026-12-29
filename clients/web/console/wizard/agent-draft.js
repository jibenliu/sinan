import {
  normalizeMultilineText, REQUIREMENT_MAX_CHARS, applyCompilerResult,
  scopeGoalToScenario, mergeManualRequirements,
} from "../core/goal.js";
import { previewRequirements, previewErrorKey } from "../core/requirement-review.js";
import { safeMessage } from "./text.js";
import { clearCreateError } from "./submit.js";

// Map a model draft to the shared goal and start the optional acceptance lookup.
export function createAgentDraft({ ui, store, simple, nodes, checks, createState }) {
  const { T, bridge, render } = ui;
  const { currentScope, currentPack } = store;
  const {
    beginSimpleDraft, clearSimpleReview, simpleReviewReady, autoSelectSimpleAcceptance,
  } = simple;
  const { updateExecutionField, loadNodes } = nodes;
  const { markChanged } = checks;

  let agentDraftState = {
    inFlight: false,
    harness: "",
    error: "",
    message: "",
  };

  async function runAgentDraft(harnessRaw, profile = "") {
    if (ui.destroyed || agentDraftState.inFlight) return { ok: false };
    const tool = nodes.projectTools?.find((item) => item.value === harnessRaw);
    const codeStarter = simple.simpleMode && simple.codeStarter;
    const profileAllowed = simple.simpleMode && simple.simpleDelivery === profile && !store.draft.scenarioPackId &&
      (profile === "code" ? codeStarter && tool?.canWrite : profile === "analysis" && !codeStarter && !tool?.readOnly);
    const harness = profile ? profileAllowed && tool?.value
      : !codeStarter && ["claude", "codex"].includes(harnessRaw) ? harnessRaw : "";
    if (!harness) {
      agentDraftState = { inFlight: false, harness: "", error: T("wizardSimpleNoNode"), message: "" };
      render();
      return { ok: false };
    }
    const requirement = normalizeMultilineText(store.draft.requirement);
    if (requirement !== store.draft.requirement) store.draft.requirement = requirement;
    if (!requirement.trim()) {
      agentDraftState = { inFlight: false, harness,
        error: T(profile ? "wizardErrRequirementRequired" : "wizardAgentDraftNeedRequirement"), message: "" };
      render();
      return { ok: false };
    }
    if (requirement.trim().length > REQUIREMENT_MAX_CHARS) {
      agentDraftState = {
        inFlight: false,
        harness,
        error: T("wizardAgentDraftError", { message: T("wizardErrRequirementTooLong", { max: REQUIREMENT_MAX_CHARS }) }),
        message: "",
      };
      render();
      return { ok: false };
    }
    const draft = store.draft;
    let context = simple.draftContext();
    function stale() {
      if (ui.destroyed) return true;
      if (draft === store.draft && context === simple.draftContext()) return false;
      agentDraftState = { inFlight: false, harness, error: T("wizardSimpleDraftChanged"), message: "" };
      render();
      return true;
    }
    if (simple.simpleMode) {
      beginSimpleDraft(requirement);
      const delivery = simple.validateDelivery();
      if (!delivery.ok) {
        agentDraftState = {
          inFlight: false,
          harness,
          error: delivery.message || T("wizardSimpleAnalysisPathInvalid"),
          message: "",
        };
        render();
        return { ok: false };
      }
      agentDraftState = { inFlight: true, harness, error: "", message: "" };
      context = simple.draftContext();
      render();
      const materialResult = await simple.prepareMaterials();
      if (stale()) return { ok: false };
      if (!materialResult.ok) {
        agentDraftState = {
          inFlight: false,
          harness,
          error: materialResult.message || T("wizardSimpleMaterialsFailed", { message: "material resolution failed" }),
          message: "",
        };
        render();
        return { ok: false };
      }
    }
    // A project template already defines the full write scope. The worker
    // is only invoked after explicit confirmation. No provider call is needed.
    if (profile) {
      let plan;
      const checks = profile === "code" && simple.codeScope?.requirementChecks;
      if (checks) {
        try {
          plan = await previewRequirements(bridge, requirement, checks);
        } catch (error) {
          if (stale()) return { ok: false };
          agentDraftState = { inFlight: false, harness, error: T(previewErrorKey(error)), message: "" };
          render();
          return { ok: false };
        }
        if (stale()) return { ok: false };
      }
      const loading = updateExecutionField("harness", harness);
      store.draft.goal = { instructionRef: requirement, sourceRefs: [], allow: [], deny: [], acceptanceRefs: [] };
      store.draft.requirements = [];
      store.draft.questions = [];
      store.draft.acceptanceCandidates = [];
      store.draft.compilerCandidates = [];
      store.draft.warnings = [];
      return showPlan(requirement, requirement, harness, true, loading, plan);
    }
    // Choosing the drafting agent is also the explicit harness choice for the task.
    updateExecutionField("harness", harness);
    context = simple.draftContext();
    agentDraftState = { inFlight: true, harness, error: "", message: "" };
    render();
    const draftBody = {
      requirement,
      harness,
      acceptanceRefs: Array.isArray(store.draft.goal && store.draft.goal.acceptanceRefs)
        ? store.draft.goal.acceptanceRefs.slice(0, 12)
        : [],
    };
    if (simple.simpleMode) {
      const materials = simple.materialsForPrompt();
      if (materials.length) draftBody.materials = materials;
    }
    let raw;
    try {
      raw = await bridge.api("/v1/goal-drafts", {
        method: "POST",
        body: draftBody,
      });
    } catch (error) {
      if (stale()) return { ok: false };
      agentDraftState = {
        inFlight: false,
        harness,
        error: T("wizardAgentDraftError", { message: safeMessage(error, "agent draft request failed") }),
        message: "",
      };
      render();
      return { ok: false };
    }
    if (stale()) return { ok: false };
    let mapped;
    try {
      mapped = applyCompilerResult(raw, {
        requirement,
        acceptanceRefs: [],
        sourceRefs: Array.isArray(store.draft.goal && store.draft.goal.sourceRefs) ? store.draft.goal.sourceRefs : [],
        previousGoal: null,
        baseGoalSent: false,
        actor: currentScope().actor,
      });
    } catch (error) {
      mapped = { ok: false, message: safeMessage(error) };
    }
    if (!mapped || !mapped.ok) {
      agentDraftState = {
        inFlight: false,
        harness,
        error: T("wizardAgentDraftError", { message: (mapped && mapped.message) || "malformed agent draft response" }),
        message: "",
      };
      render();
      return { ok: false };
    }
    const instruction = mapped.goal && mapped.goal.instructionRef ? mapped.goal.instructionRef : requirement;
    store.draft.requirement = instruction;
    store.draft.goal = mapped.goal;
    if (!store.draft.goal.instructionRef) store.draft.goal.instructionRef = instruction;
    const activePack = currentPack();
    const scopeWarnings = [];
    let scopedGoal = mapped.goal;
    if (activePack) {
      const scoped = scopeGoalToScenario(mapped.goal, activePack, {
        previousGoal: store.draft.goal,
        requirement: instruction,
      });
      scopedGoal = scoped.goal;
      if (scoped.dropped.length) {
        const refs = scoped.dropped.map((item) => `${item.side}:${item.objectRef}`).join(", ");
        scopeWarnings.push(
          `SCENARIO_SCOPE_FILTER: dropped out-of-scope agent draft clause(s) ${refs}; kept ${activePack.id}@${activePack.version} template scope.`
        );
      }
    }
    store.draft.goal = scopedGoal;
    store.draft.requirements = mergeManualRequirements(mapped.requirements, store.draft.requirements);
    store.draft.acceptanceCandidates = mapped.acceptanceCandidates;
    store.draft.compilerCandidates = mapped.compilerCandidates;
    store.draft.questions = mapped.questions;
    store.draft.warnings = [...(mapped.warnings || []), ...scopeWarnings];
    store.draft.compiler = { ...mapped.compiler, source: "agent-draft", unverified: false };
    return showPlan(requirement, instruction, harness, false);
  }

  async function showPlan(requirement, instruction, harness, fromProfile, loading, plan) {
    if (simple.simpleMode) {
      store.draft.simpleInput = requirement;
      simple.applyDelivery(instruction, fromProfile, plan);
      if (fromProfile) {
        store.draft.compiler = { source: "project-profile", attempted: true, ok: true, unverified: false, fallback: false };
      }
    }
    store.draft.fallback = false;
    store.draft.needsRecompile = false;
    store.draft.compiledRequirement = store.draft.requirement || instruction;
    store.draft.confirmCreate = false;
    clearCreateError(createState);
    agentDraftState = {
      inFlight: false,
      harness,
      error: "",
      message: fromProfile ? "" : T("wizardAgentDraftDone", { harness: harness === "claude" ? "Claude" : "Codex" }),
    };
    if (simple.simpleMode) {
      clearSimpleReview();
    }
    markChanged();
    store.draft.step = 2;
    render();
    if (simple.simpleMode) {
      // A local plan is ready immediately, so reuse the lookup started by
      // choosing the tool. A drafted plan needs fresh data after the wait.
      await (loading || loadNodes({ force: true }));
      if (!ui.destroyed && simpleReviewReady()) {
        autoSelectSimpleAcceptance();
        render();
      }
    }
    return { ok: true };
  }

  return {
    runAgentDraft,
    get agentDraftState() { return agentDraftState; },
  };
}
