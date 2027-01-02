/*
 * Simple-mode create wizard controller. Owns the simple-mode state machine
 * (requirement -> agent plan -> acceptance -> start), delivery profile and
 * development-session loading, material resolution, acceptance selection and
 * the create submission handoff. Pure catalog/acceptance/material/session
 * helpers live in `simple/`; DOM rendering lives in `simple/view.js`.
 *
 * The session picker owns version selection. No HTML sinks, direct fetch
 * or storage access.
 */

import { planReceipt } from "../core/requirement-review.js";
import { scenarioPolicy } from "../core/goal/scenarios.js";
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
  CODE_CHECK,
  deliveryAcceptanceCatalog,
  codeStarterScope,
  sameCodeScope,
  hasGeneralCode,
  hasAnalysisChecks,
  hasDocumentStarter,
  validCodePath,
  analysisCovered,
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
import { createSessionPicker } from "./simple/sessions.js";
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
  const { harnessSelected, loadNodes, nodeSelectionReady } = nodes;
  const { focusElement } = fields;
  const { markChanged, rebuildPreflight } = checks;
  const { cancelCompilation } = compiler;

  // Stage 26 simple mode (default): request → agent plan → acceptance → start.
  // The full contract wizard stays available behind "高级模式".
  let simpleMode = true;
  let simpleAuto = false;
  let refreshing = false;
  let simpleAutoAcceptFinal = false;
  let finalReviewTarget = "";
  let simpleError = "";
  let simpleAcceptanceText = null;
  let simpleOriginalRequirement = "";
  let simpleAcceptanceAutoNote = "";
  let simpleAcceptanceTouched = false;
  // Analysis-doc delivery profile + optional material snapshots (links/local files).
  let simpleDelivery = "code";
  let simpleCodeMode = "";
  // User-authored fallback scope for general code tasks.
  let simpleCodeScopeText = "";
  let documentStarter = false;
  // Only an untouched field follows project discovery. Empty and previously
  // saved inputs must be validated, never widened to a new default.
  let simpleCodePath = null;
  let plannedCodeScope = null;
  let requirementPlan = null;
  let simpleAnalysisPath = DELIVERY_FALLBACK_OUTPUT_PATH;
  let simpleAnalysisPathTouched = false;
  let deliveryProfileState = { status: "idle", profiles: {}, error: "" };
  const sessions = createSessionPicker({ ui, store, nodes });
  const { loadDevelopmentSessions } = sessions;
  let simpleMaterialText = "";
  let simpleMaterials = [];
  let simpleMaterialErrors = [];
  let simpleMaterialStatus = "";

  // Read-only state bridge for the pure DOM view. Getters keep rendering in
  // sync with the closures above without exposing mutable state to the view.
  const viewState = {
    get refreshing() { return refreshing; },
    get documentStarter() { return documentStarter; },
    get codeStarter() { return Boolean(codeScope()); },
    get codeStarterOnly() { return codeStarterOnly(); },
    get codeTestsAvailable() { return codeTestsAvailable(); },
    get generalCodeAvailable() { return generalCodeAvailable(); },
    get analysisChecksAvailable() { return analysisChecksAvailable(); },
    get codeMode() { return codeTaskMode(); },
    get codeTestsMode() { return codeTestsModeActive(); },
    get codeScope() { return codeScope(); },
    get codePlan() { return codePlan(); },
    get codeScopeText() { return simpleCodeScopeText; },
    get simpleCodePath() { return codePath(); },
    get plannedCodeScope() { return plannedCodeScope; },
    get requirementPlan() { return requirementPlan; },
    get originalRequirement() { return simpleOriginalRequirement; },
    get simpleError() { return simpleError; },
    get simpleAuto() { return simpleAuto && !requiresOtherReviewer(); },
    get simpleAutoAcceptFinal() {
      return canAutoAccept();
    },
    get simpleAcceptanceText() { return simpleAcceptanceText; },
    get simpleAcceptanceAutoNote() { return simpleAcceptanceAutoNote; },
    get simpleDelivery() { return simpleDelivery; },
    get simpleAnalysisPath() { return simpleAnalysisPath; },
    get deliveryProfileState() { return deliveryProfileState; },
    sessions,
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

  function codeScope() {
    return store.draft.scenarioPackId ? null : codeStarterScope(nodes.projectNodes);
  }

  function codeTestsAvailable() {
    return Boolean(codeScope());
  }

  function generalCodeAvailable() {
    return !store.draft.scenarioPackId && hasGeneralCode(nodes.projectNodes);
  }

  function analysisChecksAvailable() {
    return !store.draft.scenarioPackId && hasAnalysisChecks(nodes.projectNodes);
  }

  function codeStarterOnly() {
    return codeTestsAvailable() && !generalCodeAvailable() && !analysisChecksAvailable();
  }

  function codeTaskMode() {
    if (!codeTestsAvailable()) return "agent";
    if (!generalCodeAvailable()) return "tests";
    return simpleCodeMode === "agent" ? "agent" : "tests";
  }

  function codeTestsModeActive() {
    return simpleDelivery === "code" && codeTaskMode() === "tests" && codeTestsAvailable();
  }

  function codePath() {
    return simpleCodePath ?? codeScope()?.source ?? "";
  }

  // Keep a reviewed code plan pinned even if a subsequent heartbeat removes
  // the project checks. It must never fall back to generic acceptance.
  function codePlan() {
    return codeTestsModeActive() && store.draft.compiler?.source === "project-profile";
  }

  function deliveryDirective(profile, path) {
    const fallbackText = T("wizardSimpleAnalysisDirective", { path });
    return renderDeliveryDirective(profile, {
      path,
      locale: activeLocale(),
      fallbackText,
    });
  }

  function restoreDelivery() {
    const saved = store.draft.deliveryPreferences;
    // A restored code plan without a reliable path needs a fresh choice.
    if (saved?.type !== "analysis" && store.draft.goal?.acceptanceRefs?.includes(CODE_CHECK)) {
      simpleCodePath = "";
    }
    if (!saved) return;
    simpleCodeMode = saved.codeMode === "agent" ? "agent" : saved.codeMode === "tests" ? "tests" : "";
    simpleCodeScopeText = typeof saved.codeScope === "string" ? saved.codeScope.slice(0, 512) : "";
    simpleDelivery = saved.type;
    sessions.select(saved.session, true);
    // Older drafts may retain the last Markdown path even in code mode.
    // Keep a code scope distinct, including an unfinished empty input.
    if (saved.type === "code" && saved.path?.startsWith("path:")) {
      simpleCodePath = saved.path.slice(5);
    } else if (saved.path) {
      simpleAnalysisPath = saved.path;
      simpleAnalysisPathTouched = true;
    }
    if (saved.needsMaterials) simpleMaterialStatus = T("wizardSimpleMaterialsReselect");
  }

  function saveDelivery() {
    const path = simpleDelivery === "code" && (codeScope() || simpleCodePath !== null)
      ? "path:" + codePath() : simpleAnalysisPathTouched ? simpleAnalysisPath : "";
    store.draft.deliveryPreferences = {
      type: simpleDelivery, codeMode: simpleCodeMode, path, codeScope: simpleCodeScopeText,
      session: sessions.id, needsMaterials: Boolean(simpleMaterialText.trim()),
    };
    store.scheduleSave?.();
  }

  function draftContext() {
    return JSON.stringify([simpleMode, simpleDelivery, simpleCodeMode, simpleCodeScopeText, simpleAnalysisPath, simpleCodePath, codeScope(), sessions.id,
      simpleMaterialText, store.draft.requirement, store.draft.scenarioPackId,
      store.draft.execution?.harness, store.currentScope?.()]);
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

  function requiresOtherReviewer() {
    const pack = store.currentPack();
    return pack ? scenarioPolicy(pack).makerChecker : store.draft.customMakerChecker === true;
  }

  function targetSnapshot() {
    return JSON.stringify([
      store.draft.projectId, store.draft.selectedNodeId, store.draft.execution, nodes.selectedNodeView?.()?.node?.host,
      store.draft.scenarioPackId, store.draft.scenarioPackVersion,
      store.draft.customMakerChecker, store.draft.requiredApprovals,
      draftContext(), store.draft.goal,
      simpleAcceptanceCatalog(), simpleAcceptanceValue(), simpleExecutionMeta(),
    ]);
  }

  async function runSimpleCreate() {
    if (createState.submitting || refreshing || ui.destroyed || !simpleReviewReady()) return;
    simpleError = "";
    if (!harnessSelected()) {
      simpleError = T("wizardSimpleNoNode");
      render();
      return;
    }
    // The user confirmed a particular target and checks. A new recommendation
    // during the refresh requires another review, never a silent redirect.
    const reviewed = targetSnapshot();
    const draft = store.draft;
    refreshing = true;
    render();
    try {
      await loadNodes({ force: true });
    } finally {
      refreshing = false;
    }
    if (ui.destroyed || store.draft !== draft || !simpleReviewReady()) return;
    if (!nodeSelectionReady()) {
      simpleError = T("wizardSimpleNoNode");
      render();
      return;
    }
    if (targetSnapshot() !== reviewed) {
      simpleAutoAcceptFinal = false;
      simpleAcceptanceTouched = false;
      autoSelectSimpleAcceptance();
      simpleError = T("wizardSimpleTargetChanged");
      render();
      return;
    }
    if (simpleDelivery === "code" && sessions.blocked) {
      simpleError = T("wizardSessionReselect");
      render();
      return;
    }
    if (store.policyUnavailable()) {
      simpleError = T("wizardSimplePolicyUnavailable");
      render();
      return;
    }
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
    if (!deliveryCovered(acceptanceFacts)) {
      simpleError = codePlan() ? T("wizardCodeChanged")
        : T("wizardSimpleAnalysisIncomplete", { path: simpleAnalysisOutputPath() });
      render();
      return;
    }
    const parsed = parseSimpleAcceptance(simpleAcceptanceValue());
    if (!parsed.ok) {
      simpleError = T("wizardSimpleAcceptanceInvalid");
      render();
      focusElement("#wizardSimpleReview");
      return;
    }
    store.draft.goal.acceptanceRefs = parsed.refs;
    simpleAcceptanceText = parsed.refs.join(", ");
    // Keep the selected template and custom approval policy intact.
    store.draft.step = 2;
    markChanged();
    store.draft.confirmCreate = true;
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
      ["agent-draft", "project-profile"].includes(draft.compiler.source)
    );
  }

  function simpleAcceptanceValue() {
    const { draft } = store;
    if (simpleAcceptanceText !== null) return simpleAcceptanceText;
    return (Array.isArray(draft.goal && draft.goal.acceptanceRefs) ? draft.goal.acceptanceRefs : []).join(", ");
  }

  function simpleAcceptanceCatalog() {
    if (codePlan() && !sameCodeScope(plannedCodeScope, codeScope())) return [];
    return deliveryAcceptanceCatalog(
      acceptanceCatalog(nodes.nodesState, store.draft.selectedNodeId),
      simpleDelivery,
      codeTaskMode(),
    );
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
    if (codePlan()) return;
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

  function matchesCodeClause(clauses, path) {
    const clause = clauses?.[0];
    return clauses?.length === 1 && clause?.objectRef === "path:" + path &&
      clause.subject === "DEVELOPMENT" && clause.phase === "IMPLEMENT" && clause.action === "write" &&
      clause.conditions?.length === 0 && clause.exceptions?.length === 0;
  }

  function deliveryCovered(facts) {
    if (simpleDelivery === "code" && codeTestsModeActive()) {
      if (!codePlan()) return false;
      const { draft } = store;
      const { goal, execution } = draft;
      const scope = store.currentScope();
      const node = nodes.selectedNodeView()?.node;
      const modes = node?.workspace?.allowedModes;
      return sameCodeScope(plannedCodeScope, codeScope()) &&
        (!plannedCodeScope.requirementChecks || (requirementPlan &&
          goal.sourceRefs?.some((item) => item.ref === planReceipt(requirementPlan).ref) &&
          goal.instructionRef === draft.compiledRequirement)) &&
        scope.project === draft.projectId && scope.actor === draft.actor &&
        !sessions.id && execution.mode === "MANAGED_WRITE" &&
        Array.isArray(node?.availableActions) && node.availableActions.includes("write") &&
        (modes === undefined || (Array.isArray(modes) && modes.includes("isolated_copy"))) &&
        validCodePath(simpleCodePath, plannedCodeScope.source) &&
        matchesCodeClause(goal.allow, simpleCodePath) && matchesCodeClause(goal.deny, plannedCodeScope.tests) &&
        goal.acceptanceRefs?.length === 1 && goal.acceptanceRefs[0] === CODE_CHECK &&
        facts.selected.length === 1 && facts.selected[0] === CODE_CHECK &&
        facts.matching.length === 1 && facts.matching[0].acceptanceId === CODE_CHECK;
    }
    if (simpleDelivery === "code") {
      return store.draft.compiler?.source === "agent-draft";
    }
    return analysisCovered(facts, simpleAnalysisOutputPath(), analysisDeliveryProfile());
  }

  function simpleAnalysisOutputPath() {
    return isValidDeliveryOutputPath(simpleAnalysisPath, analysisDeliveryProfile());
  }

  function validateDelivery() {
    const scope = codeScope();
    if (simpleDelivery === "code") {
      if (codeTestsModeActive()) {
        if (!scope) return { ok: false, message: T("wizardSimpleChecksUnavailable") };
        if (sessions.id) return { ok: false, message: T("wizardCodeSession") };
        if (!validCodePath(codePath(), scope.source)) return { ok: false, message: T("wizardCodePathInvalid", scope) };
        if (store.policyUnavailable()) return { ok: false, message: T("wizardSimplePolicyUnavailable") };
      }
      return { ok: true };
    }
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
    if (codePlan()) return { ...meta, workspaceMode: "isolated_copy" };
    const selected = sessions.selected;
    if (simpleDelivery === "code" && selected) {
      meta.developmentSession = selected.sessionId;
      meta.expectedSessionVersion = selected.version;
    }
    return meta;
  }

  function simpleMaterialRequest() {
    return materialRequest(simpleMaterialText, store.draft && store.draft.projectId);
  }

  async function prepareMaterials() {
    simpleMaterialErrors = [];
    simpleMaterialStatus = "";
    const context = draftContext();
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
      if (ui.destroyed || context !== draftContext()) return { ok: false };
      simpleMaterials = Array.isArray(result && result.materials) ? result.materials : [];
      simpleMaterialErrors = Array.isArray(result && result.errors) ? result.errors : [];
    } catch (error) {
      if (ui.destroyed || context !== draftContext()) return { ok: false };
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

  function applyDelivery(instruction, fromProfile = false, plan = null) {
    requirementPlan = plan;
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
    const profile = activeDeliveryProfile("code");
    if (fromProfile) {
      const sourceRef = deliveryProfileSourceRef(profile);
      const clause = (polarity, path) => ({
        clauseId: "C-" + polarity + "-CODE", sourceRef, subject: "DEVELOPMENT",
        polarity, objectRef: "path:" + path, action: "write", phase: "IMPLEMENT",
        conditions: [], exceptions: [],
      });
      plannedCodeScope = codeScope();
      simpleCodePath = codePath();
      draft.goal.allow = [clause("ALLOW", simpleCodePath)];
      draft.goal.deny = [clause("DENY", plannedCodeScope.tests)];
      draft.goal.acceptanceRefs = [CODE_CHECK];
      draft.goal.sourceRefs = [{ ref: sourceRef, locator: "code" }];
      if (plan) draft.goal.sourceRefs.push(planReceipt(plan));
    }
    draft.goal.sourceRefs = mergeMaterialSourceRefs(draft.goal.sourceRefs);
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
    if (simpleDelivery === "code" && sessions.id) {
      simpleError = T("wizardSessionSwitch");
      render();
      return;
    }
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
    simpleAutoAcceptFinal = false;
    simpleOriginalRequirement = requirement;
    saveDelivery();
    simpleAcceptanceText = null;
    simpleAcceptanceAutoNote = "";
    simpleAcceptanceTouched = false;
    simpleError = "";
  }

  function clearSimpleReview() {
    simpleAutoAcceptFinal = false;
    simpleAcceptanceText = null;
    simpleError = "";
  }

  function selectSimpleAcceptance() {
    if (codePlan()) return;
    simpleAutoAcceptFinal = false;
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
    render();
  }

  function useMatchingAcceptance() {
    if (codePlan()) return;
    const facts = simpleAcceptanceFacts();
    if (!facts.matching.length) return;
    simpleAutoAcceptFinal = false;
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
    if (!simpleAuto) simpleAutoAcceptFinal = false;
  }

  function canAutoAccept() {
    return simpleAuto && simpleAutoAcceptFinal && !requiresOtherReviewer() && !codePlan() &&
      !store.currentPack() && finalReviewTarget === targetSnapshot();
  }

  function setSimpleAutoAcceptFinal(value) {
    simpleAutoAcceptFinal = simpleAuto && value === true && !requiresOtherReviewer() && !codePlan() && !store.currentPack();
    finalReviewTarget = simpleAutoAcceptFinal ? targetSnapshot() : "";
  }

  function setDelivery(value) {
    simpleDelivery = value === "analysis" ? "analysis" : "code";
    if (simpleDelivery === "analysis") sessions.select("");
    saveDelivery();
    if (simpleDelivery === "analysis" && !String(simpleAnalysisPath || "").trim()) {
      simpleAnalysisPath = analysisDefaultPath();
      simpleAnalysisPathTouched = false;
    }
    simpleError = "";
    render();
  }

  function invalidateSimplePlan() {
    const { draft } = store;
    if (simpleOriginalRequirement) {
      draft.requirement = simpleOriginalRequirement;
      draft.goal.instructionRef = simpleOriginalRequirement;
      draft.compiledRequirement = simpleOriginalRequirement;
    }
    draft.step = 1;
    draft.confirmCreate = false;
    draft.compiler = null;
    draft.acceptanceCandidates = [];
    draft.questions = [];
    draft.requirements = [];
    requirementPlan = null;
    plannedCodeScope = null;
    simpleAcceptanceText = null;
    simpleAcceptanceTouched = false;
    simpleAcceptanceAutoNote = "";
    simpleAutoAcceptFinal = false;
    cancelCompilation();
  }

  function setCodeMode(value) {
    const next = value === "agent" ? "agent" : "tests";
    if (next === codeTaskMode()) return;
    if (simpleReviewReady()) invalidateSimplePlan();
    simpleCodeMode = next;
    simpleError = "";
    saveDelivery();
    render();
  }

  function updateAnalysisPath(value) {
    simpleAnalysisPath = String(value || "");
    simpleAnalysisPathTouched = true;
    saveDelivery();
  }

  function updateCodePath(value) {
    simpleCodePath = String(value || "");
    saveDelivery();
  }

  function updateCodeScope(value) {
    simpleCodeScopeText = String(value || "").slice(0, 512);
    saveDelivery();
  }

  function updateMaterialsText(value) {
    simpleMaterialText = String(value || "");
    simpleMaterials = [];
    saveDelivery();
    simpleMaterialStatus = "";
    simpleMaterialErrors = [];
  }

  function updateDevelopmentSession(value, needsSelection = false) {
    sessions.select(value, needsSelection);
    createState.error = null;
    ui.stepError = "";
    saveDelivery();
    simpleError = "";
  }

  async function lookupDevelopmentSession(id) {
    const lookup = String(id || "").trim();
    if (!lookup) return;
    // A lookup must not carry an earlier selection into the next create.
    updateDevelopmentSession(lookup, true);
    await loadDevelopmentSessions({ lookup });
  }

  function clearSimpleError() {
    simpleError = "";
  }

  const view = createSimpleView({
    ui, store, nodes, fields, checks, createState, readAgentDraft,
    state: viewState,
    api: {
      simpleReviewReady,
      simpleAcceptanceFacts,
      deliveryCovered,
      autoSelectSimpleAcceptance,
      loadDeliveryProfiles,
      loadDevelopmentSessions,
      analysisDefaultPath,
      simpleAnalysisOutputPath,
    },
  });

  return {
    restoreDelivery,
    offerProjectDelivery(items) {
      documentStarter = !store.draft.scenarioPackId && hasDocumentStarter(items);
      if (documentStarter && simpleMode && store.draft.step === 1 && !store.draft.deliveryPreferences &&
          !sessions.id && !simpleAnalysisPathTouched) {
        simpleDelivery = "analysis";
        simpleAnalysisPath = "docs/analysis.md";
      }
    },
    draftContext,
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
    setCodeMode,
    updateCodeScope,
    updateAnalysisPath,
    updateCodePath,
    updateMaterialsText,
    updateDevelopmentSession,
    lookupDevelopmentSession,
    switchToAdvanced,
    switchToSimple,
    editSimpleRequirement,
    runSimpleCreate,
    clearSimpleError,
    selectSimpleAcceptance,
    setSimpleAuto,
    setSimpleAutoAcceptFinal,
    renderSimple: view.renderSimple,
    get simpleMode() { return simpleMode; },
    get codeStarter() { return Boolean(codeScope()); },
    get codeStarterOnly() { return codeStarterOnly(); },
    get codeTestsAvailable() { return codeTestsAvailable(); },
    get generalCodeAvailable() { return generalCodeAvailable(); },
    get analysisChecksAvailable() { return analysisChecksAvailable(); },
    get codeMode() { return codeTaskMode(); },
    get codeTestsMode() { return codeTestsModeActive(); },
    get codeScope() { return codeScope(); },
    get codeScopeText() { return simpleCodeScopeText; },
    get simpleAuto() { return simpleAuto && !requiresOtherReviewer(); },
    get simpleAutoAcceptFinal() {
      return canAutoAccept();
    },
    get simpleDelivery() { return simpleDelivery; },
    get simpleSessions() { return sessions.list.items; },
    get simpleSessionsState() { return sessions.list; },
    get versionBlocked() { return simpleDelivery === "code" && sessions.blocked; },
    invalidateVersion: sessions.invalidate,
  };
}
