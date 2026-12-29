import {
  normalizeMultilineText, REQUIREMENT_MAX_CHARS, applyCompilerResult,
  scopeGoalToScenario, mergeManualRequirements, classifyObjectRef,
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
    const codeTests = simple.simpleMode && simple.codeTestsMode;
    const profileAllowed = simple.simpleMode && simple.simpleDelivery === profile && !store.draft.scenarioPackId &&
      (profile === "code" ? codeTests && tool?.canWrite : profile === "analysis" && !codeTests && !tool?.readOnly);
    const harness = profile ? profileAllowed && tool?.value
      : !codeTests && ["claude", "codex"].includes(harnessRaw) ? harnessRaw : "";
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

  function localScopePaths() {
    const raw = String(simple.codeScopeText || "");
    const items = raw.split(/[\r\n,]+/).map((item) => item.trim()).filter(Boolean);
    if (!items.length) return { ok: false, error: T("wizardLocalPlanNeedPaths") };
    if (items.length > 32) return { ok: false, error: T("wizardLocalPlanTooManyPaths") };
    const refs = [];
    for (const item of items) {
      const value = item.startsWith("path:") ? item.slice(5) : item;
      if (!value || value.length > 240 || /[\u0000-\u001f\u007f\\]/.test(value)) {
        return { ok: false, error: T("wizardLocalPlanPathInvalid", { path: item }) };
      }
      const classified = classifyObjectRef("path:" + value);
      if (classified.kind !== "path") {
        return { ok: false, error: T("wizardLocalPlanPathInvalid", { path: item }) };
      }
      if (!refs.includes(classified.normalized)) refs.push(classified.normalized);
    }
    return { ok: true, refs };
  }

  async function runLocalScopePlan(harnessRaw) {
    if (ui.destroyed || agentDraftState.inFlight) return { ok: false };
    const tool = nodes.projectTools?.find((item) => item.value === harnessRaw);
    if (!simple.simpleMode || simple.simpleDelivery !== "code" || simple.codeMode !== "agent" ||
        simple.codeTestsMode || !tool?.value || tool.readOnly || !tool.canWrite) {
      agentDraftState = { inFlight: false, harness: tool?.value || "",
        error: T("wizardLocalPlanUnavailable"), message: "" };
      render();
      return { ok: false };
    }
    const harness = tool.value;
    const requirement = normalizeMultilineText(store.draft.requirement);
    if (requirement !== store.draft.requirement) store.draft.requirement = requirement;
    if (!requirement.trim()) {
      agentDraftState = { inFlight: false, harness,
        error: T("wizardErrRequirementRequired"), message: "" };
      render();
      return { ok: false };
    }
    if (requirement.trim().length > REQUIREMENT_MAX_CHARS) {
      agentDraftState = { inFlight: false, harness,
        error: T("wizardAgentDraftError", { message: T("wizardErrRequirementTooLong", { max: REQUIREMENT_MAX_CHARS }) }),
        message: "" };
      render();
      return { ok: false };
    }
    const scope = localScopePaths();
    if (!scope.ok) {
      agentDraftState = { inFlight: false, harness, error: scope.error, message: "" };
      render();
      return { ok: false };
    }
    const draft = store.draft;
    let context = simple.draftContext();
    beginSimpleDraft(requirement);
    const delivery = simple.validateDelivery();
    if (!delivery.ok) {
      agentDraftState = { inFlight: false, harness,
        error: delivery.message || T("wizardSimplePolicyUnavailable"), message: "" };
      render();
      return { ok: false };
    }
    agentDraftState = { inFlight: true, harness, error: "", message: "" };
    context = simple.draftContext();
    render();
    const materialResult = await simple.prepareMaterials();
    if (ui.destroyed) return { ok: false };
    if (draft !== store.draft || context !== simple.draftContext()) {
      agentDraftState = { inFlight: false, harness, error: T("wizardSimpleDraftChanged"), message: "" };
      render();
      return { ok: false };
    }
    if (!materialResult.ok) {
      agentDraftState = { inFlight: false, harness,
        error: materialResult.message || T("wizardSimpleMaterialsFailed", { message: "material resolution failed" }),
        message: "" };
      render();
      return { ok: false };
    }
    const loading = updateExecutionField("harness", harness);
    draft.goal = {
      instructionRef: requirement,
      allow: scope.refs.map((objectRef, index) => ({
        clauseId: `C-ALLOW-LOCAL-${index + 1}`,
        sourceRef: "requirement#chars:0-0",
        subject: "DEVELOPMENT",
        polarity: "ALLOW",
        objectRef,
        action: "write",
        phase: "IMPLEMENT",
        conditions: ["only inside the isolated workspace"],
        exceptions: [],
      })),
      deny: [],
      acceptanceRefs: [],
      sourceRefs: [{ ref: "requirement", locator: "chars:0-0" }],
    };
    draft.requirements = [];
    draft.questions = [];
    draft.acceptanceCandidates = [];
    draft.compilerCandidates = [];
    draft.warnings = [];
    draft.compiler = {
      source: "agent-draft", attempted: true, ok: true, fallback: false, unverified: false, local: true,
    };
    return showPlan(
      requirement, requirement, harness, false, loading, null,
      T("wizardLocalPlanDone"),
    );
  }

  async function showPlan(
    requirement, instruction, harness, fromProfile, loading, plan, message = "",
  ) {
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
      message: message || (fromProfile ? "" : T("wizardAgentDraftDone", { harness: harness === "claude" ? "Claude" : "Codex" })),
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
    runLocalScopePlan,
    get agentDraftState() { return agentDraftState; },
  };
}
