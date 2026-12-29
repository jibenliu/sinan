import {
  normalizeMultilineText, REQUIREMENT_MAX_CHARS, applyCompilerResult,
  scopeGoalToScenario, mergeManualRequirements,
} from "../core/goal.js";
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

  async function runAgentDraft(harnessRaw) {
    if (ui.destroyed || agentDraftState.inFlight) return { ok: false };
    const harness = harnessRaw === "claude" ? "claude" : harnessRaw === "codex" ? "codex" : "";
    if (!harness) {
      agentDraftState = { inFlight: false, harness: "", error: T("wizardAgentDraftNeedHarness"), message: "" };
      render();
      return { ok: false };
    }
    const requirement = normalizeMultilineText(store.draft.requirement);
    if (requirement !== store.draft.requirement) store.draft.requirement = requirement;
    if (!requirement.trim()) {
      agentDraftState = { inFlight: false, harness, error: T("wizardAgentDraftNeedRequirement"), message: "" };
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
      const materialResult = await simple.prepareMaterials();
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
    // Choosing the drafting agent is also the explicit harness choice for the task.
    updateExecutionField("harness", harness);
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
      if (ui.destroyed) return { ok: false };
      agentDraftState = {
        inFlight: false,
        harness,
        error: T("wizardAgentDraftError", { message: safeMessage(error, "agent draft request failed") }),
        message: "",
      };
      render();
      return { ok: false };
    }
    if (ui.destroyed) return { ok: false };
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
    if (simple.simpleMode) simple.applyDelivery(instruction);
    store.draft.fallback = false;
    store.draft.needsRecompile = false;
    store.draft.compiledRequirement = store.draft.requirement || instruction;
    store.draft.confirmCreate = false;
    clearCreateError(createState);
    agentDraftState = {
      inFlight: false,
      harness,
      error: "",
      message: T("wizardAgentDraftDone", { harness: harness === "claude" ? "Claude" : "Codex" }),
    };
    if (simple.simpleMode) {
      clearSimpleReview();
    }
    markChanged();
    store.draft.step = 2;
    render();
    if (simple.simpleMode) {
      void loadNodes({ force: true }).then(() => {
        if (!ui.destroyed && simple.simpleMode && simpleReviewReady()) {
          autoSelectSimpleAcceptance();
          render();
        }
      });
    }
    return { ok: true };
  }

  return {
    runAgentDraft,
    get agentDraftState() { return agentDraftState; },
  };
}
