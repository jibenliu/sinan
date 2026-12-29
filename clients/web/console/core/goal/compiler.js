/*
 * GoalCompiler response normalization and candidate -> Goal mapping: base-goal
 * validation, compiler candidate/question normalization, clause synthesis,
 * extension merging and applyCompilerResult. Pure data transforms; no DOM,
 * storage or network.
 */

import {
  CLAUSE_KEYS,
  GOAL_KEYS,
  GOAL_SUBJECTS,
  MAX_ACCEPTANCE_REFS,
  MAX_CONDITIONS,
  MAX_SOURCE_REFS,
  MAX_STATEMENT,
} from "./constants.js";
import {
  clampText,
  cloneJson,
  inferAcceptanceRefs,
  inferSourceRefs,
  isPlainObject,
} from "./normalize.js";

export function compileBaseGoal(draft) {
  if (!draft || !isPlainObject(draft.goal)) return { ok: false, reason: "goal-missing" };
  const goal = draft.goal;
  const unknownTop = Object.keys(goal).filter((key) => !GOAL_KEYS.includes(key));
  if (unknownTop.length) return { ok: false, reason: "unknown-goal-fields" };
  for (const side of ["allow", "deny"]) {
    const list = goal[side];
    if (!Array.isArray(list)) return { ok: false, reason: "invalid-clauses" };
    for (const clause of list) {
      if (!isPlainObject(clause)) return { ok: false, reason: "invalid-clauses" };
      if (Object.keys(clause).some((key) => !CLAUSE_KEYS.includes(key))) {
        return { ok: false, reason: "unknown-clause-fields" };
      }
    }
  }
  if (typeof goal.instructionRef !== "string" || !goal.instructionRef.trim()) {
    return { ok: false, reason: "instruction-missing" };
  }
  if (
    !Array.isArray(goal.acceptanceRefs) ||
    !goal.acceptanceRefs.length ||
    !Array.isArray(goal.sourceRefs) ||
    !goal.sourceRefs.length
  ) {
    return { ok: false, reason: "refs-missing" };
  }
  const cleaned = {
    instructionRef: goal.instructionRef,
    allow: cloneJson(goal.allow),
    deny: cloneJson(goal.deny),
    acceptanceRefs: cloneJson(goal.acceptanceRefs),
    sourceRefs: cloneJson(goal.sourceRefs),
  };
  if (typeof goal.sopRef === "string" && goal.sopRef) cleaned.sopRef = goal.sopRef;
  return { ok: true, goal: cleaned };
}

function candidateSource(clause) {
  const source = isPlainObject(clause.source) ? clause.source : null;
  const kindRaw = source ? source.kind : clause.sourceKind;
  const kind = String(kindRaw || "UNKNOWN").toUpperCase();
  const quote = source
    ? source.quote
    : clause.quote;
  const start = source ? source.start : clause.start;
  const end = source ? source.end : clause.end;
  const derived = source ? source.derivedFrom : clause.derivedFrom;
  return {
    kind: ["EXPLICIT", "IMPLIED"].includes(kind) ? kind : "UNKNOWN",
    quote: typeof quote === "string" ? quote : "",
    start: Number.isFinite(Number(start)) ? Number(start) : null,
    end: Number.isFinite(Number(end)) ? Number(end) : null,
    derivedFrom: Array.isArray(derived)
      ? derived.filter((item) => typeof item === "string").slice(0, 16)
      : [],
  };
}

function normalizeCompilerCandidate(clause, index) {
  if (!isPlainObject(clause)) return null;
  const known = new Set([
    "candidateId",
    "kind",
    "polarity",
    "subject",
    "statement",
    "objectRef",
    "conditions",
    "source",
    "sourceKind",
    "quote",
    "start",
    "end",
    "derivedFrom",
    "confidence",
    "requiresConfirmation",
    "rationale",
  ]);
  const extras = {};
  for (const [key, value] of Object.entries(clause)) {
    if (!known.has(key)) extras[key] = cloneJson(value);
  }
  const source = candidateSource(clause);
  return {
    candidateId:
      typeof clause.candidateId === "string" && clause.candidateId
        ? clause.candidateId
        : `cand-${index + 1}`,
    kind: String(clause.kind || "UNKNOWN").toUpperCase(),
    polarity: String(clause.polarity || "").toUpperCase(),
    subject: String(clause.subject || "UNKNOWN").toUpperCase(),
    statement: typeof clause.statement === "string" ? clause.statement : "",
    objectRef:
      typeof clause.objectRef === "string" && clause.objectRef
        ? clause.objectRef
        : null,
    conditions: Array.isArray(clause.conditions)
      ? clause.conditions.filter((item) => typeof item === "string").slice(0, MAX_CONDITIONS)
      : [],
    source,
    confidence: typeof clause.confidence === "string" ? clause.confidence : "",
    requiresConfirmation: clause.requiresConfirmation !== false,
    rationale: typeof clause.rationale === "string" ? clause.rationale : "",
    extras,
  };
}

function normalizeQuestion(item, index) {
  if (typeof item === "string") {
    return {
      questionId: `q-${index + 1}`,
      question: clampText(item, 512),
      reason: "",
      relatedCandidateIds: [],
    };
  }
  if (!isPlainObject(item)) return null;
  return {
    questionId:
      typeof item.questionId === "string" && item.questionId
        ? item.questionId
        : `q-${index + 1}`,
    question: clampText(item.question, 512),
    reason: clampText(item.reason, 512),
    relatedCandidateIds: Array.isArray(item.relatedCandidateIds)
      ? item.relatedCandidateIds.filter((v) => typeof v === "string").slice(0, 8)
      : [],
  };
}

export function normalizeCompilerResponse(raw) {
  if (!isPlainObject(raw)) {
    return { ok: false, error: "malformed", message: "compiler response was not a JSON object" };
  }
  const payload = isPlainObject(raw.preview) ? raw.preview : raw;
  if (raw.status && raw.status !== "ok" && !payload.clauses) {
    return { ok: false, error: "malformed", message: "compiler response was malformed" };
  }
  const clausesRaw = Array.isArray(payload.clauses) ? payload.clauses : [];
  const clauses = [];
  for (const [index, item] of clausesRaw.entries()) {
    const normalized = normalizeCompilerCandidate(item, index);
    if (normalized) clauses.push(normalized);
  }
  const questions = [];
  for (const [index, item] of (Array.isArray(payload.unresolvedQuestions)
    ? payload.unresolvedQuestions
    : []
  ).entries()) {
    const normalized = normalizeQuestion(item, index);
    if (normalized) questions.push(normalized);
  }
  const warnings = (Array.isArray(payload.warnings) ? payload.warnings : [])
    .filter((item) => typeof item === "string")
    .slice(0, 32)
    .map((item) => clampText(item, 512));
  const suggestedGoal = isPlainObject(payload.suggestedGoal)
    ? cloneJson(payload.suggestedGoal)
    : null;
  return {
    ok: true,
    clauses,
    questions,
    warnings,
    suggestedGoal,
    compilerVersion: clampText(payload.compilerVersion, 64),
    generatedAt: clampText(payload.generatedAt, 64),
    inputDigest: clampText(payload.inputDigest, 128),
    policy: clampText(payload.policy, 128),
    schemaVersion: clampText(payload.schemaVersion, 32) || "1",
  };
}

function clauseFromCandidate(candidate, side, ordinal) {
  const objectRef =
    typeof candidate.objectRef === "string" ? candidate.objectRef.trim() : "";
  if (!objectRef) return null;
  const subject = GOAL_SUBJECTS.includes(candidate.subject)
    ? candidate.subject
    : "DEVELOPMENT";
  const start = candidate.source.start;
  const end = candidate.source.end;
  const sourceRef =
    start !== null && end !== null
      ? `requirement#chars:${start}-${end}`
      : "requirement#chars:0-0";
  const phase =
    candidate.subject === "QUERY" || subject === "RUNTIME" ? "RUNTIME" : "IMPLEMENT";
  let conditions = candidate.conditions.slice(0, MAX_CONDITIONS);
  if (side === "allow" && subject === "DEVELOPMENT" && !conditions.length) {
    conditions = ["only inside the isolated workspace"];
  }
  if (candidate.subject === "QUERY" && side === "deny") {
    conditions = [
      "no query writeback; queries must not write back business data or sorting fields",
    ];
  }
  return {
    clauseId: `C-${side === "allow" ? "ALLOW" : "DENY"}-${ordinal}`,
    sourceRef,
    subject,
    polarity: side === "allow" ? "ALLOW" : "DENY",
    objectRef,
    action: "write",
    phase,
    conditions,
    exceptions: [],
  };
}

function mapCandidatesToGoal(candidates, requirement, { acceptanceRefs = [], sourceRefs = [] } = {}) {
  const allow = [];
  const deny = [];
  let allowOrdinal = 0;
  let denyOrdinal = 0;
  for (const candidate of candidates) {
    if (candidate.kind === "ALLOW") {
      if (candidate.subject === "QUERY") continue;
      const clause = clauseFromCandidate(candidate, "allow", allowOrdinal + 1);
      if (clause) {
        allowOrdinal += 1;
        allow.push(clause);
      }
    } else if (candidate.kind === "DENY") {
      let mapped = candidate;
      if (candidate.subject === "QUERY") {
        mapped = {
          ...candidate,
          objectRef: "datastore:business-rows",
          subject: "RUNTIME",
        };
      } else if (candidate.subject === "AGENT" && !candidate.objectRef) {
        mapped = { ...candidate, objectRef: "path:*" };
      }
      const clause = clauseFromCandidate(mapped, "deny", denyOrdinal + 1);
      if (clause) {
        denyOrdinal += 1;
        deny.push(clause);
      }
    }
  }
  const acceptance = acceptanceRefs.length
    ? acceptanceRefs.slice(0, MAX_ACCEPTANCE_REFS)
    : inferAcceptanceRefs(requirement);
  const sources = sourceRefs.length
    ? sourceRefs.slice(0, MAX_SOURCE_REFS)
    : inferSourceRefs(requirement);
  return {
    instructionRef: requirement,
    allow,
    deny,
    acceptanceRefs: acceptance,
    sourceRefs: sources,
  };
}

function mergeGoalExtensions(newGoal, previousGoal) {
  if (!isPlainObject(previousGoal) || !isPlainObject(newGoal)) return newGoal;
  const merged = cloneJson(newGoal);
  for (const [key, value] of Object.entries(previousGoal)) {
    if (!GOAL_KEYS.includes(key)) merged[key] = cloneJson(value);
  }
  const previousById = new Map();
  for (const side of ["allow", "deny"]) {
    for (const clause of Array.isArray(previousGoal[side]) ? previousGoal[side] : []) {
      if (isPlainObject(clause) && typeof clause.clauseId === "string") {
        previousById.set(`${side}:${clause.clauseId}`, clause);
      }
    }
  }
  for (const side of ["allow", "deny"]) {
    for (const clause of Array.isArray(merged[side]) ? merged[side] : []) {
      if (!isPlainObject(clause)) continue;
      const previous = previousById.get(`${side}:${clause.clauseId}`);
      if (!previous) continue;
      for (const [key, value] of Object.entries(previous)) {
        if (!CLAUSE_KEYS.includes(key)) clause[key] = cloneJson(value);
      }
    }
  }
  return merged;
}

function normalizeRequirementClause(candidate) {
  return {
    candidateId: candidate.candidateId,
    statement: clampText(candidate.statement, MAX_STATEMENT),
    subject: candidate.subject,
    conditions: candidate.conditions.slice(0, MAX_CONDITIONS),
    source: cloneJson(candidate.source),
    confidence: candidate.confidence,
    rationale: clampText(candidate.rationale, 512),
  };
}

function normalizeAcceptanceCandidate(candidate) {
  return {
    candidateId: candidate.candidateId,
    statement: clampText(candidate.statement, MAX_STATEMENT),
    source: cloneJson(candidate.source),
    confidence: candidate.confidence,
    rationale: clampText(candidate.rationale, 512),
  };
}

export function applyCompilerResult(raw, context = {}) {
  const parsed = normalizeCompilerResponse(raw);
  if (!parsed.ok) {
    return { ok: false, error: parsed.error, message: parsed.message };
  }
  const {
    requirement = "",
    acceptanceRefs = [],
    sourceRefs = [],
    previousGoal = null,
    baseGoalSent = false,
    actor = "",
  } = context;
  const candidates = parsed.clauses;
  const requirements = candidates
    .filter((item) => item.kind === "REQUIREMENT")
    .map(normalizeRequirementClause);
  const acceptanceCandidates = candidates
    .filter((item) => item.kind === "ACCEPTANCE_REF")
    .map(normalizeAcceptanceCandidate);
  let goal;
  let usedSuggestion = false;
  if (parsed.suggestedGoal) {
    usedSuggestion = true;
    const suggested = parsed.suggestedGoal;
    const fallbackMap = mapCandidatesToGoal(candidates, requirement, {
      acceptanceRefs,
      sourceRefs,
    });
    goal = {
      instructionRef:
        typeof suggested.instructionRef === "string" && suggested.instructionRef
          ? suggested.instructionRef
          : requirement,
      allow: Array.isArray(suggested.allow)
        ? cloneJson(suggested.allow)
        : fallbackMap.allow,
      deny: Array.isArray(suggested.deny)
        ? cloneJson(suggested.deny)
        : fallbackMap.deny,
      acceptanceRefs: Array.isArray(suggested.acceptanceRefs) && suggested.acceptanceRefs.length
        ? cloneJson(suggested.acceptanceRefs)
        : fallbackMap.acceptanceRefs,
      sourceRefs: Array.isArray(suggested.sourceRefs) && suggested.sourceRefs.length
        ? cloneJson(suggested.sourceRefs)
        : fallbackMap.sourceRefs,
    };
    if (typeof suggested.sopRef === "string" && suggested.sopRef) {
      goal.sopRef = suggested.sopRef;
    }
    for (const [key, value] of Object.entries(suggested)) {
      if (!(key in goal) && !GOAL_KEYS.includes(key)) goal[key] = cloneJson(value);
    }
    goal = mergeGoalExtensions(goal, previousGoal);
  } else if (
    previousGoal &&
    isPlainObject(previousGoal) &&
    (baseGoalSent || hasPermissionClauses(previousGoal))
  ) {
    goal = {
      ...cloneJson(previousGoal),
      instructionRef:
        typeof requirement === "string" && requirement.trim()
          ? requirement
          : previousGoal.instructionRef,
    };
    if (!Array.isArray(goal.acceptanceRefs) || !goal.acceptanceRefs.length) {
      goal.acceptanceRefs = acceptanceRefs.length
        ? acceptanceRefs.slice(0, MAX_ACCEPTANCE_REFS)
        : inferAcceptanceRefs(requirement);
    }
    if (!Array.isArray(goal.sourceRefs) || !goal.sourceRefs.length) {
      goal.sourceRefs = sourceRefs.length
        ? sourceRefs.slice(0, MAX_SOURCE_REFS)
        : inferSourceRefs(requirement);
    }
  } else {
    goal = mapCandidatesToGoal(candidates, requirement, {
      acceptanceRefs,
      sourceRefs,
    });
    goal = mergeGoalExtensions(goal, previousGoal);
  }
  if (actor && typeof actor === "string") {
    for (const side of ["allow", "deny"]) {
      for (const clause of goal[side]) {
        if (isPlainObject(clause) && !clause.confirmedBy) {
          clause.confirmedBy = actor;
        }
      }
    }
  }
  return {
    ok: true,
    goal,
    requirements,
    acceptanceCandidates,
    compilerCandidates: candidates,
    questions: parsed.questions,
    warnings: parsed.warnings,
    compiler: {
      attempted: true,
      ok: true,
      source: "compiler",
      compilerVersion: parsed.compilerVersion,
      generatedAt: parsed.generatedAt,
      inputDigest: parsed.inputDigest,
      policy: parsed.policy,
      error: "",
      fallback: false,
      usedSuggestion,
    },
  };
}

export function hasPermissionClauses(goal) {
  if (!isPlainObject(goal)) return false;
  return (
    (Array.isArray(goal.allow) && goal.allow.length > 0) ||
    (Array.isArray(goal.deny) && goal.deny.length > 0)
  );
}
