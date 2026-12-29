/*
 * Lossless Goal draft lifecycle: creation, scenario-pack prefill, compiler
 * fallback, summary, serialization and strict restore. Pure data transforms;
 * no DOM, storage or network.
 */

import {
  CLIENT_TASK_ID_PATTERN,
  REQUIREMENT_MAX_CHARS,
  WIZARD_STEPS,
} from "./constants.js";
import {
  clampRequiredApprovals,
  clampText,
  cloneJson,
  inferAcceptanceRefs,
  inferSourceRefs,
  isPlainObject,
  normalizeMultilineText,
} from "./normalize.js";
import { scenarioPolicy } from "./scenarios.js";

export function createEmptyDraft({
  projectId = "P9",
  clientTaskId = "",
  actor = "",
  defaults = {},
} = {}) {
  return {
    version: 1,
    step: 1,
    requirement: "",
    projectId: typeof projectId === "string" ? projectId : "P9",
    actor: typeof actor === "string" ? actor : "",
    scenarioPackId: "",
    scenarioPackVersion: "",
    scenarioName: "",
    goal: {
      instructionRef: "",
      allow: [],
      deny: [],
      acceptanceRefs: [],
      sourceRefs: [],
    },
    requirements: [],
    acceptanceCandidates: [],
    compilerCandidates: [],
    questions: [],
    warnings: [],
    compiler: {
      attempted: false,
      ok: false,
      source: "none",
      compilerVersion: "",
      generatedAt: "",
      inputDigest: "",
      policy: "",
      error: "",
      fallback: false,
      lastRequirement: "",
    },
    execution: {
      // Explicit harness selection is required: new tasks start with no
      // harness and no node. Only an explicitly saved session choice may be
      // restored (see restoreDraft); never fall back to codex or a node list.
      nodeId: "",
      harness: "",
      harnessExplicit: false,
      harnessSource: "",
      mode: typeof defaults.mode === "string" && defaults.mode ? defaults.mode : "MANAGED_WRITE",
      capabilityRef:
        typeof defaults.capabilityRef === "string" && defaults.capabilityRef
          ? defaults.capabilityRef
          : "K1",
      sopRef:
        typeof defaults.sopRef === "string" && defaults.sopRef
          ? defaults.sopRef
          : "issue-intake@1",
    },
    selectedNodeId: "",
    customMakerChecker: defaults.customMakerChecker === true,
    requiredApprovals: clampRequiredApprovals(defaults.requiredApprovals),
    clientTaskId,
    confirmCreate: false,
    fallback: false,
    compiledRequirement: "",
    // Restored drafts are unverified until recompiled (or a compiler/fallback
    // attempt runs in this session); preflight blocks create until then.
    needsRecompile: false,
  };
}

export function draftFromScenarioPack(pack, { defaults = {} } = {}) {
  if (!isPlainObject(pack) || typeof pack.id !== "string" || !pack.id) {
    return null;
  }
  const template = isPlainObject(pack.goalTemplate) ? pack.goalTemplate : {};
  const instructionRef =
    typeof template.instructionRef === "string" && template.instructionRef
      ? template.instructionRef
      : typeof pack.defaultInstruction === "string"
        ? pack.defaultInstruction
        : "";
  const goal = {
    instructionRef,
    allow: Array.isArray(template.allow) ? cloneJson(template.allow) : [],
    deny: Array.isArray(template.deny) ? cloneJson(template.deny) : [],
    acceptanceRefs: Array.isArray(template.acceptanceRefs)
      ? cloneJson(template.acceptanceRefs)
      : [],
    sourceRefs: Array.isArray(template.sourceRefs)
      ? cloneJson(template.sourceRefs)
      : inferSourceRefs(instructionRef),
  };
  if (typeof template.sopRef === "string" && template.sopRef) {
    goal.sopRef = template.sopRef;
  }
  for (const key of Object.keys(template)) {
    if (!(key in goal) && !["instructionRef", "allow", "deny", "acceptanceRefs", "sourceRefs", "sopRef"].includes(key)) {
      goal[key] = cloneJson(template[key]);
    }
  }
  const draft = createEmptyDraft({ defaults });
  draft.scenarioPackId = pack.id;
  draft.scenarioPackVersion = typeof pack.version === "string" ? pack.version : "";
  draft.scenarioName = typeof pack.name === "string" ? pack.name : "";
  draft.requirement = instructionRef;
  draft.goal = goal;
  draft.compiler = {
    ...draft.compiler,
    attempted: false,
    ok: true,
    source: "scenario",
    fallback: false,
  };
  draft.compiledRequirement = instructionRef;
  return draft;
}

export function fallbackDraft(draft, { error = "", requirement = "" } = {}) {
  const text =
    typeof requirement === "string" && requirement.trim()
      ? requirement
      : draft.requirement;
  const base = createEmptyDraft({
    projectId: draft.projectId,
    clientTaskId: draft.clientTaskId,
    actor: draft.actor,
    defaults: draft.execution,
  });
  const previousGoal = isPlainObject(draft.goal) ? cloneJson(draft.goal) : null;
  const priorAcceptance =
    previousGoal && isPlainObject(previousGoal) && Array.isArray(previousGoal.acceptanceRefs) && previousGoal.acceptanceRefs.length
      ? cloneJson(previousGoal.acceptanceRefs)
      : inferAcceptanceRefs(text);
  const priorSources =
    previousGoal && isPlainObject(previousGoal) && Array.isArray(previousGoal.sourceRefs) && previousGoal.sourceRefs.length
      ? cloneJson(previousGoal.sourceRefs)
      : inferSourceRefs(text);
  const goal =
    previousGoal && isPlainObject(previousGoal)
      ? {
          ...previousGoal,
          instructionRef: previousGoal.instructionRef || text,
          allow: Array.isArray(previousGoal.allow) ? previousGoal.allow : [],
          deny: Array.isArray(previousGoal.deny) ? previousGoal.deny : [],
          acceptanceRefs: priorAcceptance,
          sourceRefs: priorSources,
        }
      : {
          instructionRef: text,
          allow: [],
          deny: [],
          acceptanceRefs: priorAcceptance,
          sourceRefs: priorSources,
        };
  return {
    ...base,
    ...draft,
    step: draft.step || 1,
    requirement: text,
    goal,
    customMakerChecker: draft.customMakerChecker === true,
    requiredApprovals: clampRequiredApprovals(draft.requiredApprovals),
    selectedNodeId: draft.selectedNodeId || draft.execution.nodeId || "",
    execution: { ...draft.execution },
    requirements: Array.isArray(draft.requirements) ? cloneJson(draft.requirements) : [],
    acceptanceCandidates: [],
    compilerCandidates: [],
    questions: [],
    warnings: [],
    compiler: {
      ...base.compiler,
      attempted: true,
      ok: false,
      source: "fallback",
      error: clampText(error, 300),
      fallback: true,
    },
    fallback: true,
    confirmCreate: false,
    needsRecompile: false,
  };
}

export function emptyGoalForManual({ requirement = "", sourceRefs = [] } = {}) {
  return {
    instructionRef: requirement,
    allow: [],
    deny: [],
    acceptanceRefs: inferAcceptanceRefs(requirement),
    sourceRefs: sourceRefs.length ? cloneJson(sourceRefs) : inferSourceRefs(requirement),
  };
}

export function summarizeDraft(draft, { scenarioPack = null } = {}) {
  const goal = isPlainObject(draft.goal) ? draft.goal : {};
  const execution = isPlainObject(draft.execution) ? draft.execution : {};
  const policy = scenarioPack
    ? { ...scenarioPolicy(scenarioPack), source: "scenario" }
    : {
        correction: "required",
        final: "required",
        makerChecker: draft.customMakerChecker === true,
        requiredApprovals: clampRequiredApprovals(draft.requiredApprovals),
        source: draft.customMakerChecker === true ? "custom" : "standard",
      };
  const objectLabels = (list) =>
    (Array.isArray(list) ? list : [])
      .map((clause) => (isPlainObject(clause) ? clause.objectRef : ""))
      .filter((value) => typeof value === "string" && value);
  return {
    projectId: typeof draft.projectId === "string" ? draft.projectId : "",
    requirement: typeof draft.requirement === "string" ? draft.requirement : "",
    instructionRef:
      typeof goal.instructionRef === "string" ? goal.instructionRef : "",
    allowed: objectLabels(goal.allow),
    denied: objectLabels(goal.deny),
    requirements: (Array.isArray(draft.requirements) ? draft.requirements : [])
      .map((item) => (isPlainObject(item) ? item.statement : ""))
      .filter(Boolean),
    acceptanceRefs: Array.isArray(goal.acceptanceRefs)
      ? goal.acceptanceRefs.filter((item) => typeof item === "string")
      : [],
    sourceRefs: Array.isArray(goal.sourceRefs) ? goal.sourceRefs.length : 0,
    nodeId:
      typeof draft.selectedNodeId === "string" && draft.selectedNodeId
        ? draft.selectedNodeId
        : typeof execution.nodeId === "string"
          ? execution.nodeId
          : "",
    harness: execution.harness || "",
    mode: execution.mode || "",
    capabilityRef: execution.capabilityRef || "",
    sopRef: execution.sopRef || "",
    scenarioPackId: draft.scenarioPackId || "",
    scenarioPackVersion: draft.scenarioPackVersion || "",
    scenarioName: scenarioPack ? scenarioPack.name || scenarioPack.id : "",
    policy,
    clientTaskId: draft.clientTaskId || "",
    questionsCount: Array.isArray(draft.questions) ? draft.questions.length : 0,
    warningsCount: Array.isArray(draft.warnings) ? draft.warnings.length : 0,
  };
}

function deliveryPreferences(value) {
  if (!isPlainObject(value)) return null;
  return {
    type: value.type === "analysis" ? "analysis" : "code",
    codeMode: value.codeMode === "agent" ? "agent" : value.codeMode === "tests" ? "tests" : "",
    codeScope: typeof value.codeScope === "string" ? value.codeScope.slice(0, 512) : "",
    path: typeof value.path === "string" ? value.path.slice(0, 512) : "",
    session: typeof value.session === "string" ? value.session.slice(0, 64) : "",
    needsMaterials: value.needsMaterials === true,
  };
}

export function serializeDraft(draft) {
  if (!isPlainObject(draft)) return null;
  const preferences = deliveryPreferences(draft.deliveryPreferences);
  // Rebuild a plan after reload. Generated instructions can contain excerpts
  // from local files and must not be saved in the browser as the user's input.
  const original = preferences && typeof draft.simpleInput === "string" ? draft.simpleInput : null;
  const goal = isPlainObject(draft.goal) ? cloneJson(draft.goal) : emptyGoalForManual();
  if (original !== null) {
    goal.instructionRef = original;
    goal.sourceRefs = (goal.sourceRefs || []).filter((source) =>
      !String(source?.ref || source).startsWith("material:"));
  }
  return {
    version: 1,
    deliveryPreferences: preferences,
    step: WIZARD_STEPS.includes(draft.step) ? draft.step : 1,
    requirement: original ?? (typeof draft.requirement === "string" ? draft.requirement : ""),
    scenarioPackId: typeof draft.scenarioPackId === "string" ? draft.scenarioPackId : "",
    scenarioPackVersion:
      typeof draft.scenarioPackVersion === "string" ? draft.scenarioPackVersion : "",
    scenarioName: typeof draft.scenarioName === "string" ? draft.scenarioName : "",
    goal,
    requirements: Array.isArray(draft.requirements) ? cloneJson(draft.requirements) : [],
    execution: isPlainObject(draft.execution) ? cloneJson(draft.execution) : {},
    selectedNodeId: typeof draft.selectedNodeId === "string" ? draft.selectedNodeId : "",
    customMakerChecker: draft.customMakerChecker === true,
    requiredApprovals: clampRequiredApprovals(draft.requiredApprovals),
    clientTaskId: typeof draft.clientTaskId === "string" ? draft.clientTaskId : "",
    confirmCreate: false,
    fallback: draft.fallback === true,
  };
}

export function restoreDraft(raw, { defaults = {}, projectId = "P9", actor = "" } = {}) {
  const base = createEmptyDraft({ projectId, actor, defaults });
  if (!isPlainObject(raw)) return base;
  const restored = {
    ...base,
    step: WIZARD_STEPS.includes(raw.step) ? raw.step : 1,
    requirement: typeof raw.requirement === "string" ? raw.requirement.slice(0, REQUIREMENT_MAX_CHARS) : "",
    deliveryPreferences: deliveryPreferences(raw.deliveryPreferences),
    scenarioPackId: typeof raw.scenarioPackId === "string" ? raw.scenarioPackId : "",
    scenarioPackVersion:
      typeof raw.scenarioPackVersion === "string" ? raw.scenarioPackVersion : "",
    scenarioName: typeof raw.scenarioName === "string" ? raw.scenarioName : "",
    clientTaskId:
      typeof raw.clientTaskId === "string" && CLIENT_TASK_ID_PATTERN.test(raw.clientTaskId)
        ? raw.clientTaskId
        : base.clientTaskId,
    customMakerChecker: raw.customMakerChecker === true,
    requiredApprovals: clampRequiredApprovals(raw.requiredApprovals),
    selectedNodeId: "",
    fallback: raw.fallback === true,
    confirmCreate: false,
  };
  if (isPlainObject(raw.execution)) {
    const rawHarness =
      typeof raw.execution.harness === "string" ? raw.execution.harness.trim().slice(0, 64) : "";
    // Old drafts (pre-explicit-harness) lack a reliable explicit marker and
    // must not inherit codex or a previously auto-selected node.
    const harnessExplicit =
      Boolean(rawHarness) &&
      (raw.execution.harnessExplicit === true || raw.execution.harnessSource === "explicit");
    restored.execution = {
      ...base.execution,
      nodeId:
        harnessExplicit && typeof raw.execution.nodeId === "string" && raw.execution.nodeId
          ? raw.execution.nodeId.slice(0, 128)
          : "",
      harness: harnessExplicit ? rawHarness : "",
      harnessExplicit,
      harnessSource: harnessExplicit ? "explicit" : "",
      mode:
        typeof raw.execution.mode === "string" && raw.execution.mode
          ? raw.execution.mode.slice(0, 64)
          : base.execution.mode,
      capabilityRef:
        typeof raw.execution.capabilityRef === "string" && raw.execution.capabilityRef
          ? raw.execution.capabilityRef.slice(0, 64)
          : base.execution.capabilityRef,
      sopRef:
        typeof raw.execution.sopRef === "string" && raw.execution.sopRef
          ? raw.execution.sopRef.slice(0, 128)
          : base.execution.sopRef,
    };
  }
  if (restored.execution && restored.execution.harnessExplicit === true) {
    restored.selectedNodeId =
      typeof raw.selectedNodeId === "string" && raw.selectedNodeId
        ? raw.selectedNodeId.slice(0, 128)
        : restored.execution.nodeId || "";
  } else {
    restored.selectedNodeId = "";
    if (restored.execution) restored.execution.nodeId = "";
  }
  if (isPlainObject(raw.goal)) {
    restored.goal = {
      ...cloneJson(raw.goal),
      instructionRef:
        typeof raw.goal.instructionRef === "string"
          ? raw.goal.instructionRef
          : restored.requirement,
      allow: Array.isArray(raw.goal.allow) ? cloneJson(raw.goal.allow) : [],
      deny: Array.isArray(raw.goal.deny) ? cloneJson(raw.goal.deny) : [],
      acceptanceRefs: Array.isArray(raw.goal.acceptanceRefs)
        ? cloneJson(raw.goal.acceptanceRefs)
        : [],
      sourceRefs: Array.isArray(raw.goal.sourceRefs)
        ? cloneJson(raw.goal.sourceRefs)
        : [],
    };
    if (raw.goal.sopRef !== undefined) restored.goal.sopRef = raw.goal.sopRef;
  } else {
    restored.goal = emptyGoalForManual({ requirement: restored.requirement });
  }
  if (Array.isArray(raw.requirements)) {
    restored.requirements = cloneJson(raw.requirements).filter(
      (item) => isPlainObject(item) && typeof item.statement === "string"
    );
  }
  if (restored.requirement.trim() && !restored.goal.instructionRef) {
    restored.goal.instructionRef = restored.requirement;
  }
  // Derived state re-populated by the wizard after restore. A restored draft
  // is NOT a verified compile: questions/warnings are not persisted, so the
  // restored compiler starts unverified and preflight requires a fresh
  // compile (or fallback attempt) before creation.
  restored.requirement = normalizeMultilineText(restored.requirement);
  restored.goal.instructionRef = normalizeMultilineText(restored.goal.instructionRef);
  restored.questions = [];
  restored.warnings = [];
  restored.compilerCandidates = [];
  restored.compiledRequirement = "";
  const hasGoalContent =
    (Array.isArray(restored.goal.allow) && restored.goal.allow.length > 0) ||
    (Array.isArray(restored.goal.deny) && restored.goal.deny.length > 0);
  const hasRestorableContent = Boolean(
    restored.requirement.trim() || hasGoalContent || restored.requirements.length
  );
  restored.compiler = {
    ...base.compiler,
    attempted: hasRestorableContent,
    ok: false,
    source: hasRestorableContent ? "restored" : "none",
    unverified: hasRestorableContent,
    fallback: raw.fallback === true,
    error: "",
  };
  restored.fallback = raw.fallback === true;
  restored.needsRecompile = hasRestorableContent && raw.fallback !== true;
  if (raw.fallback === true && hasRestorableContent) {
    // Restored fallback draft: still requires a compile attempt before create,
    // but the manual-editor fallback remains available if it fails again.
    restored.needsRecompile = true;
  }
  return restored;
}
