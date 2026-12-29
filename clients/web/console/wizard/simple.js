/*
 * Simple-mode create wizard controller. Owns the simple-mode state machine
 * (requirement -> agent plan -> acceptance -> start), delivery profile and
 * development-session loading, material resolution, acceptance selection and
 * the create submission handoff. Pure catalog/acceptance/material/session
 * helpers live in `simple/`; DOM rendering lives in `simple/view.js`.
 *
 * The module keeps the original public API, DOM ids/classes, i18n keys and
 * request payloads unchanged. No HTML sinks, no direct fetch, no storage.
 */

import { activeLocale } from "../core/i18n.js";
import { normalizeMultilineText } from "../core/goal.js";
import {
  DELIVERY_FALLBACK_OUTPUT_PATH,
  DELIVERY_PROFILES_ENDPOINT,
  deliveryMaterialPolicy,
  deliveryProfileFor,
  deliveryProfileSourceRef,
  isValidDeliveryOutputPath,
  normalizeDeliveryProfiles,
  renderDeliveryDirective,
} from "./simple/delivery.js";
import {
  acceptanceCatalog,
  acceptanceFacts,
  parseSimpleAcceptance,
  simpleAllowList as simpleAllowListFor,
} from "./simple/acceptance.js";
import {
  materialAppendix,
  materialRequest,
  materialSourceRefs,
  mergeMaterialSourceRefs as mergeMaterialRefs,
  promptMaterials,
} from "./simple/materials.js";
import { normalizeDevelopmentSession } from "./simple/sessions.js";
import { createSimpleView } from "./simple/view.js";

export {
  normalizeDeliveryProfiles,
  deliveryProfileFor,
  deliveryMaterialPolicy,
  isValidDeliveryOutputPath,
  renderDeliveryDirective,
  deliveryProfileSourceRef,
};

// Simple mode owns review and acceptance input. Submission uses the same path as advanced mode.
export function createSimpleMode({
  ui, store, nodes, fields, checks, compiler, createState, submitCreate, readAgentDraft,
}) {
  const { T, render, bridge } = ui;
  const { harnessSelected, loadNodes, nodeSelectionReady, selectedNodeView } = nodes;
  const { focusElement, agentAssumptionsBlock } = fields;
  const { markChanged, rebuildPreflight } = checks;
  const { cancelCompilation } = compiler;

  // Stage 26 simple mode (default): request → agent plan → acceptance → start.
  // The full contract wizard stays available behind "高级模式".
  let simpleMode = true;
  let simpleAuto = true;
  let simpleError = "";
  let simpleAcceptanceText = null;
  let simpleOriginalRequirement = "";
  let simpleAcceptanceAutoNote = "";
  let simpleAcceptanceTouched = false;
  // Analysis-doc delivery profile + optional material snapshots (links/local files).
  let simpleDelivery = "code";
  let simpleAnalysisPath = DELIVERY_FALLBACK_OUTPUT_PATH;
  let simpleAnalysisPathTouched = false;
  let deliveryProfileState = { status: "idle", profiles: {}, error: "" };
  let simpleDevelopmentSession = "";
  let simpleSessions = [];
  let simpleSessionsState = { status: "idle", error: "" };
  let simpleMaterialText = "";
  let simpleMaterials = [];
  let simpleMaterialErrors = [];
  let simpleMaterialStatus = "";

  // Read-only state bridge for the pure DOM view. Getters keep rendering in
  // sync with the closures above without exposing mutable state to the view.
  const viewState = {
    get simpleError() { return simpleError; },
    get simpleAuto() { return simpleAuto; },
    get simpleAcceptanceText() { return simpleAcceptanceText; },
    get simpleAcceptanceAutoNote() { return simpleAcceptanceAutoNote; },
    get simpleDelivery() { return simpleDelivery; },
    get simpleAnalysisPath() { return simpleAnalysisPath; },
    get deliveryProfileState() { return deliveryProfileState; },
    get simpleDevelopmentSession() { return simpleDevelopmentSession; },
    get simpleSessions() { return simpleSessions; },
    get simpleSessionsState() { return simpleSessionsState; },
    get simpleMaterialText() { return simpleMaterialText; },
    get simpleMaterials() { return simpleMaterials; },
    get simpleMaterialErrors() { return simpleMaterialErrors; },
    get simpleMaterialStatus() { return simpleMaterialStatus; },
    get simpleMode() { return simpleMode; },
  };


  function activeDeliveryProfile(deliveryType = simpleDelivery) {
    return deliveryProfileFor(deliveryProfileState.profiles, deliveryType);
  }

  function analysisDeliveryProfile() {
    return deliveryProfileFor(deliveryProfileState.profiles, "analysis");
  }

  function analysisDefaultPath() {
    const profile = analysisDeliveryProfile();
    return profile.defaultOutputPath || DELIVERY_FALLBACK_OUTPUT_PATH;
  }

  function deliveryDirective(profile, path) {
    const fallbackText = T("wizardSimpleAnalysisDirective", { path });
    return renderDeliveryDirective(profile, {
      path,
      locale: activeLocale(),
      fallbackText,
    });
  }

  async function loadDeliveryProfiles() {
    if (deliveryProfileState.status === "loading" || deliveryProfileState.status === "ready") {
      return deliveryProfileState;
    }
    if (!bridge || typeof bridge.api !== "function") {
      deliveryProfileState = { status: "fallback", profiles: {}, error: "api unavailable" };
      return deliveryProfileState;
    }
    deliveryProfileState = { status: "loading", profiles: {}, error: "" };
    try {
      const raw = await bridge.api(DELIVERY_PROFILES_ENDPOINT);
      const normalized = normalizeDeliveryProfiles(raw);
      if (!normalized.ok) {
        deliveryProfileState = {
          status: "fallback",
          profiles: {},
          error: normalized.error || "invalid delivery profiles",
        };
        return deliveryProfileState;
      }
      deliveryProfileState = { status: "ready", profiles: normalized.profiles, error: "" };
      const analysis = normalized.profiles.analysis;
      if (analysis && !simpleAnalysisPathTouched) {
        simpleAnalysisPath = analysis.defaultOutputPath || DELIVERY_FALLBACK_OUTPUT_PATH;
      }
    } catch (error) {
      deliveryProfileState = {
        status: "fallback",
        profiles: {},
        error: (error && error.message) || "delivery profiles unavailable",
      };
    }
    return deliveryProfileState;
  }

  async function loadDevelopmentSessions({ force = false } = {}) {
    if (
      !force &&
      (simpleSessionsState.status === "loading" || simpleSessionsState.status === "ready")
    ) {
      return simpleSessionsState;
    }
    const project = String((store.draft && store.draft.projectId) || "").trim();
    if (!project || !bridge || typeof bridge.api !== "function") {
      simpleSessionsState = { status: "unavailable", error: "" };
      return simpleSessionsState;
    }
    simpleSessionsState = { status: "loading", error: "" };
    try {
      const raw = await bridge.api(
        `/v1/projects/${encodeURIComponent(project)}/development-sessions?limit=20`
      );
      const items = Array.isArray(raw && raw.items) ? raw.items : [];
      simpleSessions = items
        .map(normalizeDevelopmentSession)
        .filter(Boolean)
        .slice(0, 20);
      simpleSessionsState = { status: "ready", error: "" };
    } catch (error) {
      simpleSessions = [];
      simpleSessionsState = {
        status: "unavailable",
        error: (error && error.message) || "development sessions unavailable",
      };
    }
    return simpleSessionsState;
  }

  async function runSimpleCreate() {
    if (createState.submitting || ui.destroyed) return;
    simpleError = "";
    if (!harnessSelected()) {
      simpleError = T("wizardAgentDraftNeedHarness");
      render();
      return;
    }
    // The catalog can still be loading if the user clicks Start immediately
    // after the draft appears. Always ensure it is present, then apply the
    // same path-matching auto-selection/pruning before reading the refs.
    if (!simpleAcceptanceCatalog().length) {
      await loadNodes({ force: false });
      if (ui.destroyed) return;
    }
    autoSelectSimpleAcceptance();
    const acceptanceFacts = simpleAcceptanceFacts();
    if (acceptanceFacts.catalog.length) {
      if (acceptanceFacts.unknown.length) {
        simpleError = T("wizardSimpleAcceptanceUnknown", {
          ids: acceptanceFacts.unknown.join(", "),
        });
        render();
        return;
      }
      if (acceptanceFacts.mismatched.length) {
        simpleError = T("wizardSimpleAcceptanceMismatchBlocked");
        render();
        return;
      }
      if (!acceptanceFacts.selected.length) {
        simpleError = T("wizardSimpleAcceptanceNoSelection");
        render();
        return;
      }
    }
    const parsed = parseSimpleAcceptance(simpleAcceptanceValue());
    if (!parsed.ok) {
      simpleError = T("wizardSimpleAcceptanceInvalid");
      render();
      focusElement("#wizardSimpleAcceptance");
      return;
    }
    store.draft.goal.acceptanceRefs = parsed.refs;
    simpleAcceptanceText = parsed.refs.join(", ");
    // Simple mode always uses single-approver custom policy and the node
    // default execution values; the advanced wizard remains for contract
    // editing / policy tuning.
    store.draft.scenarioPackId = "";
    store.draft.scenarioPackVersion = "";
    store.draft.scenarioName = "";
    store.draft.customMakerChecker = false;
    store.draft.requiredApprovals = 1;
    store.draft.confirmCreate = true;
    store.draft.step = 2;
    markChanged();
    store.draft.confirmCreate = true;
    if (!harnessSelected()) {
      simpleError = T("wizardAgentDraftNeedHarness");
      render();
      return;
    }
    await loadNodes({ force: true });
    if (!nodeSelectionReady()) {
      simpleError = T("wizardSimpleNoNode");
      render();
      return;
    }
    rebuildPreflight();
    if (!checks.preflightResult.ok) {
      simpleError = T("wizardSimplePreflightBlocked");
      render();
      return;
    }
    if (!Array.isArray(store.draft.goal.allow) || store.draft.goal.allow.length === 0) {
      simpleError = T("wizardSimpleNoAllow");
      render();
      return;
    }
    await submitCreate();
  }

  function simpleReviewReady() {
    const { draft } = store;
    return Boolean(
      simpleMode &&
      draft.step >= 2 &&
      draft.goal &&
      draft.compiler &&
      draft.compiler.source === "agent-draft"
    );
  }

  function simpleAcceptanceValue() {
    const { draft } = store;
    if (simpleAcceptanceText !== null) return simpleAcceptanceText;
    return (Array.isArray(draft.goal && draft.goal.acceptanceRefs) ? draft.goal.acceptanceRefs : []).join(", ");
  }

  function simpleAcceptanceCatalog() {
    return acceptanceCatalog(nodes.nodesState);
  }

  function simpleAllowList() {
    return simpleAllowListFor(store.draft);
  }

  function simpleAcceptanceFacts() {
    return acceptanceFacts({
      catalog: simpleAcceptanceCatalog(),
      allowList: simpleAllowList(),
      value: simpleAcceptanceValue(),
    });
  }


  function autoSelectSimpleAcceptance() {
    const { draft } = store;
    const facts = simpleAcceptanceFacts();
    if (!facts.catalog.length || !facts.matching.length) return;
    const matchingIds = facts.matching.map((check) => check.acceptanceId);
    const selectedMatching = facts.selected.filter((id) => matchingIds.includes(id));
    const mismatchedIds = facts.mismatched.map((check) => check.acceptanceId);
    if (selectedMatching.length && mismatchedIds.length) {
      simpleAcceptanceText = selectedMatching.join(", ");
      draft.goal.acceptanceRefs = selectedMatching.slice();
      simpleAcceptanceAutoNote = T("wizardSimpleAcceptanceAutoRemoved", {
        ids: mismatchedIds.join(", "),
      });
      simpleError = "";
      rebuildPreflight();
      return;
    }
    if (simpleAcceptanceTouched) return;
    const selectedAllMatch =
      facts.selected.length > 0 &&
      facts.mismatched.length === 0 &&
      facts.unknown.length === 0;
    if (selectedAllMatch) return;
    simpleAcceptanceText = matchingIds.join(", ");
    draft.goal.acceptanceRefs = matchingIds.slice();
    simpleAcceptanceAutoNote = T("wizardSimpleAcceptanceAutoSelected", {
      ids: matchingIds.join(", "),
    });
    simpleError = "";
    rebuildPreflight();
  }

  function simpleAnalysisOutputPath() {
    return isValidDeliveryOutputPath(simpleAnalysisPath, analysisDeliveryProfile());
  }

  function validateDelivery() {
    if (simpleDelivery === "code") {
      const session = String(simpleDevelopmentSession || "").trim();
      if (session && !/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(session)) {
        return { ok: false, message: T("wizardSimpleDevelopmentSessionInvalid") };
      }
    }
    if (simpleDelivery !== "analysis") return { ok: true };
    if (!String(simpleAnalysisPath || "").trim()) {
      simpleAnalysisPath = analysisDefaultPath();
      simpleAnalysisPathTouched = false;
      return { ok: true };
    }
    if (!simpleAnalysisOutputPath()) {
      return { ok: false, message: T("wizardSimpleAnalysisPathInvalid") };
    }
    return { ok: true };
  }

  function simpleExecutionMeta() {
    const meta = { deliveryType: simpleDelivery };
    if (simpleDelivery === "code") {
      const session = String(simpleDevelopmentSession || "").trim();
      if (/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(session)) {
        meta.developmentSession = session;
      }
    }
    return meta;
  }

  function simpleMaterialRequest() {
    return materialRequest(simpleMaterialText);
  }

  async function prepareMaterials() {
    simpleMaterialErrors = [];
    simpleMaterialStatus = "";
    const request = simpleMaterialRequest();
    if (!request.links.length && !request.paths.length) {
      simpleMaterials = [];
      return { ok: true };
    }
    const materialPolicy = deliveryMaterialPolicy(activeDeliveryProfile(simpleDelivery));
    if (request.links.length + request.paths.length > materialPolicy.maxMaterials) {
      simpleMaterialStatus = T("wizardSimpleMaterialsTooMany");
      return { ok: false, message: simpleMaterialStatus };
    }
    simpleMaterialStatus = T("wizardSimpleMaterialsResolving");
    try {
      const result = await bridge.api("/v1/materials/resolve", {
        method: "POST",
        body: request,
      });
      simpleMaterials = Array.isArray(result && result.materials) ? result.materials : [];
      simpleMaterialErrors = Array.isArray(result && result.errors) ? result.errors : [];
    } catch (error) {
      simpleMaterials = [];
      simpleMaterialErrors = [];
      const message = error && error.message ? String(error.message) : String(error || "material request failed");
      simpleMaterialStatus = T("wizardSimpleMaterialsFailed", { message: message.slice(0, 300) });
      return { ok: false, message: simpleMaterialStatus };
    }
    if (simpleMaterialErrors.length) {
      const detail = simpleMaterialErrors
        .map((item) => `${item.source || "?"}: ${item.message || item.code || "failed"}`)
        .join("; ");
      simpleMaterialStatus = T("wizardSimpleMaterialsErrors", {
        count: simpleMaterialErrors.length,
        detail: detail.slice(0, 400),
      });
      return { ok: false, message: simpleMaterialStatus };
    }
    simpleMaterialStatus = T("wizardSimpleMaterialsDone", { count: simpleMaterials.length });
    return { ok: true };
  }

  function materialsForPrompt() {
    return promptMaterials(simpleMaterials);
  }

  function simpleMaterialSourceRefs() {
    return materialSourceRefs(simpleMaterials);
  }

  function mergeMaterialSourceRefs(sourceRefs) {
    return mergeMaterialRefs(sourceRefs, simpleMaterialSourceRefs());
  }

  function simpleMaterialAppendix(limit = 7400, excerptMaxChars = 500) {
    return materialAppendix(simpleMaterials, limit, excerptMaxChars);
  }

  function applyDelivery(instruction) {
    const { draft } = store;
    if (simpleDelivery === "analysis") {
      const profile = analysisDeliveryProfile();
      const policy = deliveryMaterialPolicy(profile);
      const target = simpleAnalysisOutputPath() || analysisDefaultPath();
      const base = normalizeMultilineText(simpleOriginalRequirement || draft.requirement || "") || String(instruction || "");
      const directive = deliveryDirective(profile, target);
      const appendix = policy.attachResolvedMaterials
        ? simpleMaterialAppendix(
            Math.min(
              policy.appendixLimitChars,
              Math.max(0, policy.promptBudgetChars - base.length - directive.length)
            ),
            policy.excerptMaxChars
          )
        : "";
      let text = `${base}\n\n${directive}${appendix}`.trim();
      if (text.length > policy.instructionMaxChars) text = text.slice(0, policy.instructionMaxChars);
      const sourceRef = deliveryProfileSourceRef(profile);
      draft.requirement = text;
      draft.goal.instructionRef = text;
      draft.goal.allow = [
        {
          clauseId: "C-ALLOW-ANALYSIS",
          sourceRef,
          subject: "DEVELOPMENT",
          polarity: "ALLOW",
          objectRef: "path:" + target,
          action: "write",
          phase: "IMPLEMENT",
          conditions: ["only inside the isolated workspace", "only the requested analysis markdown file"],
          exceptions: [],
        },
      ];
      draft.goal.deny = [];
      draft.goal.acceptanceRefs = [];
      draft.acceptanceCandidates = [];
      draft.questions = [];
      draft.requirements = [];
      const mergedSources = mergeMaterialSourceRefs(draft.goal.sourceRefs);
      draft.goal.sourceRefs = mergedSources.length
        ? mergedSources
        : [{ ref: sourceRef, locator: "analysis" }];
      draft.compiledRequirement = text;
      draft.compiler = { ...(draft.compiler || {}), source: "agent-draft", unverified: false };
      simpleAcceptanceText = null;
      simpleAcceptanceTouched = false;
      simpleAcceptanceAutoNote = "";
      simpleError = "";
      return;
    }
    draft.goal.sourceRefs = mergeMaterialSourceRefs(draft.goal.sourceRefs);
    const profile = activeDeliveryProfile("code");
    const policy = deliveryMaterialPolicy(profile);
    const currentInstruction = String((draft.goal && draft.goal.instructionRef) || instruction || "");
    const appendix = policy.attachResolvedMaterials
      ? simpleMaterialAppendix(
          Math.min(
            policy.appendixLimitChars,
            Math.max(0, policy.promptBudgetChars - currentInstruction.length)
          ),
          policy.excerptMaxChars
        )
      : "";
    if (!appendix) return;
    const text = `${(draft.goal && draft.goal.instructionRef) || instruction}${appendix}`.slice(
      0,
      policy.instructionMaxChars
    );
    draft.requirement = text;
    draft.goal.instructionRef = text;
    draft.compiledRequirement = text;
  }

  function switchToAdvanced() {
    simpleMode = false;
    simpleError = "";
    render();
  }

  function editSimpleRequirement() {
    const { draft } = store;
    if (simpleOriginalRequirement) {
      draft.requirement = simpleOriginalRequirement;
      draft.goal.instructionRef = simpleOriginalRequirement;
    }
    draft.step = 1;
    draft.confirmCreate = false;
    simpleError = "";
    ui.stepError = "";
    createState.error = null;
    simpleAcceptanceText = null;
    simpleAcceptanceTouched = false;
    simpleAcceptanceAutoNote = "";
    render();
    focusElement("#wizardRequirement");
  }

  function switchToSimple() {
    const { draft } = store;
    simpleMode = true;
    simpleError = "";
    simpleAcceptanceText = null;
    simpleAcceptanceTouched = false;
    simpleAcceptanceAutoNote = "";
    cancelCompilation();
    if (draft.step > 2) draft.step = 2;
    autoSelectSimpleAcceptance();
    render();
  }

  function beginSimpleDraft(requirement) {
    simpleOriginalRequirement = requirement;
    simpleAcceptanceText = null;
    simpleAcceptanceAutoNote = "";
    simpleAcceptanceTouched = false;
    simpleError = "";
  }

  function clearSimpleReview() {
    simpleAcceptanceText = null;
    simpleError = "";
  }

  function updateSimpleAcceptance(value) {
    simpleAcceptanceTouched = true;
    simpleAcceptanceText = value;
    simpleError = "";
  }

  function selectSimpleAcceptance() {
    simpleAcceptanceTouched = true;
    let chosen = Array.from(
      ui.root.querySelectorAll("input[data-simple-acceptance-choice]:checked")
    )
      .map((box) => box.getAttribute("data-simple-acceptance-choice") || "")
      .filter(Boolean);
    const facts = simpleAcceptanceFacts();
    const catalogIds = new Set(facts.catalog.map((check) => check.acceptanceId));
    const matchingIds = new Set(facts.matching.map((check) => check.acceptanceId));
    const selectedMatching = chosen.filter((id) => matchingIds.has(id));
    const mismatched = chosen.filter((id) => catalogIds.has(id) && !matchingIds.has(id));
    if (selectedMatching.length && mismatched.length) {
      // Checking a matching check while an incompatible default is still
      // ticked should visibly correct the combination instead of saving both.
      chosen = selectedMatching;
      simpleAcceptanceAutoNote = T("wizardSimpleAcceptanceAutoRemoved", {
        ids: mismatched.join(", "),
      });
    } else {
      simpleAcceptanceAutoNote = "";
    }
    simpleAcceptanceText = chosen.join(", ");
    simpleError = "";
    const manual = ui.root.querySelector("#wizardSimpleAcceptance");
    if (manual) manual.value = chosen.join(", ");
    render();
  }

  function useMatchingAcceptance() {
    const facts = simpleAcceptanceFacts();
    if (!facts.matching.length) return;
    simpleAcceptanceTouched = true;
    const ids = facts.matching.map((check) => check.acceptanceId);
    simpleAcceptanceText = ids.join(", ");
    store.draft.goal.acceptanceRefs = ids.slice();
    simpleAcceptanceAutoNote = "";
    simpleError = "";
    rebuildPreflight();
    render();
  }

  function setSimpleAuto(value) {
    simpleAuto = value;
  }

  function setDelivery(value) {
    simpleDelivery = value === "analysis" ? "analysis" : "code";
    if (simpleDelivery === "analysis" && !String(simpleAnalysisPath || "").trim()) {
      simpleAnalysisPath = analysisDefaultPath();
      simpleAnalysisPathTouched = false;
    }
    simpleError = "";
    render();
  }

  function updateAnalysisPath(value) {
    simpleAnalysisPath = String(value || "");
    simpleAnalysisPathTouched = true;
  }

  function updateMaterialsText(value) {
    simpleMaterialText = String(value || "");
    simpleMaterialStatus = "";
    simpleMaterialErrors = [];
  }

  function updateDevelopmentSession(value) {
    simpleDevelopmentSession = String(value || "");
    simpleError = "";
  }

  function clearSimpleError() {
    simpleError = "";
  }

  const view = createSimpleView({
    ui, store, nodes, fields, checks, createState, readAgentDraft,
    state: viewState,
    api: {
      simpleReviewReady,
      simpleAcceptanceValue,
      simpleAcceptanceCatalog,
      simpleAcceptanceFacts,
      autoSelectSimpleAcceptance,
      loadDeliveryProfiles,
      loadDevelopmentSessions,
      analysisDefaultPath,
      simpleAnalysisOutputPath,
    },
  });

  return {
    beginSimpleDraft,
    clearSimpleReview,
    simpleReviewReady,
    autoSelectSimpleAcceptance,
    useMatchingAcceptance,
    prepareMaterials,
    materialsForPrompt,
    simpleExecutionMeta,
    loadDeliveryProfiles,
    loadDevelopmentSessions,
    validateDelivery,
    applyDelivery,
    setDelivery,
    updateAnalysisPath,
    updateMaterialsText,
    updateDevelopmentSession,
    switchToAdvanced,
    switchToSimple,
    editSimpleRequirement,
    runSimpleCreate,
    clearSimpleError,
    updateSimpleAcceptance,
    selectSimpleAcceptance,
    setSimpleAuto,
    renderSimple: view.renderSimple,
    get simpleMode() { return simpleMode; },
    get simpleAuto() { return simpleAuto; },
    get simpleDelivery() { return simpleDelivery; },
    get simpleSessions() { return simpleSessions; },
    get simpleSessionsState() { return simpleSessionsState; },
  };
}
