/*
 * Stage 3B P3 Goal revision model: editable goal normalization, source refs,
 * clause draft helpers, deterministic diff, preflight validation, request
 * body/idempotency key parity, compiler request and error mapping.
 *
 * Pure (no DOM/network/storage); moved verbatim from stage3b.js.
 */

import {
  GOAL_KEYS,
  compileBaseGoal,
  isPlainObject,
  normalizeMultilineText,
} from "../goal.js";
import {
  GOAL_INSTRUCTION_MAX,
  GOAL_MAX_CLAUSES,
  GOAL_MAX_REFS,
  REVISION_PHASES,
} from "./constants.js";
import {
  MULTILINE_CONTROL_CHARS,
  SOURCE_REF_KEYS,
  clone,
  hashText,
  text,
  upper,
} from "./utils.js";

/* ---------------------------------------------------------------- P3 Goal */

export function goalRevisionEligibility(task) {
  const phase = upper(task && task.phase, 32) || "UNKNOWN";
  return {
    available: Boolean(task && REVISION_PHASES.has(phase)),
    phase,
    code: REVISION_PHASES.has(phase) ? "" : "PHASE_NOT_ALLOWED",
  };
}

export function correctionRevisionContext(task) {
  const corrections = (Array.isArray(task && task.approvals) ? task.approvals : []).filter(
    (approval) => approval && upper(approval.kind) === "CORRECTION"
  );
  const latest = corrections[0] || null;
  if (!latest) return null;
  if (upper(latest.state) === "PENDING") {
    return { kind: "pending", approval: latest };
  }
  const choice = upper(latest.choice);
  if (upper(latest.state) === "DECIDED" && (choice === "REPLAN" || choice === "REQUEST_REVISION")) {
    return { kind: choice, approval: latest };
  }
  return null;
}

export function suggestedRevisionReason(task) {
  const context = correctionRevisionContext(task);
  if (context && context.kind === "REPLAN") return "Replan requested via correction approval";
  if (context && context.kind === "REQUEST_REVISION") return "Revision requested via correction approval";
  return "";
}

/** Task goal without the derived digest (the editable P3 goal). */
export function editableGoalFromTask(task) {
  const goal = task && task.goal;
  if (!isPlainObject(goal)) return null;
  const editable = clone(goal);
  if (!isPlainObject(editable)) return null;
  delete editable.digest;
  // Rebuild the internal plan receipt from the revised instruction on confirmation.
  if (task.requirementReview && Array.isArray(editable.sourceRefs)) {
    editable.sourceRefs = editable.sourceRefs.filter((s) => s?.ref !== "requirement-checks:" + task.requirementReview.digest);
  }
  return editable;
}

export function goalSummary(task) {
  const goal = editableGoalFromTask(task) || {};
  const allow = Array.isArray(goal.allow) ? goal.allow : [];
  const deny = Array.isArray(goal.deny) ? goal.deny : [];
  return {
    goalVersion: text(task && task.goalVersion, 32) || "—",
    instructionRef: typeof goal.instructionRef === "string" ? goal.instructionRef : "",
    allow,
    deny,
    acceptanceRefs: Array.isArray(goal.acceptanceRefs) ? goal.acceptanceRefs : [],
    sourceRefs: Array.isArray(goal.sourceRefs) ? goal.sourceRefs : [],
    sopRef: typeof goal.sopRef === "string" ? goal.sopRef : "",
    extras: Object.keys(goal).filter((key) => !GOAL_KEYS.includes(key)),
  };
}

export function normalizeSourceRef(value) {
  if (typeof value === "string") {
    const ref = text(value, 256);
    return ref ? { ref, locator: "" } : null;
  }
  if (isPlainObject(value)) {
    const ref = text(value.ref, 256);
    const locator = text(value.locator, 256);
    if (!ref) return null;
    const out = { ref };
    if (locator) out.locator = locator;
    for (const [key, item] of Object.entries(value)) {
      if (!SOURCE_REF_KEYS.has(key)) out[key] = clone(item);
    }
    return out;
  }
  return null;
}

export function sourceRefKey(value) {
  if (typeof value === "string") return `s:${text(value, 256)}`;
  if (isPlainObject(value)) return `o:${text(value.ref, 256)}|${text(value.locator, 256)}`;
  return "";
}

export function sourceRefLabel(value) {
  if (typeof value === "string") return text(value, 256);
  if (isPlainObject(value)) {
    const ref = text(value.ref, 256);
    const locator = text(value.locator, 256);
    return locator ? `${ref} (${locator})` : ref;
  }
  return "";
}

export function normalizeGoalDraft(raw) {
  if (!isPlainObject(raw)) return null;
  const goal = clone(raw);
  if (!isPlainObject(goal)) return null;
  delete goal.digest;
  goal.instructionRef = typeof goal.instructionRef === "string" ? goal.instructionRef : "";
  goal.allow = Array.isArray(goal.allow) ? goal.allow.filter(isPlainObject) : [];
  goal.deny = Array.isArray(goal.deny) ? goal.deny.filter(isPlainObject) : [];
  goal.acceptanceRefs = Array.isArray(goal.acceptanceRefs)
    ? goal.acceptanceRefs.filter((item) => typeof item === "string")
    : [];
  // Preserve empty source-ref rows while editing so an added row/cleared ref
  // does not disappear mid-typing; preflight blocks empties and submit filters
  // them out of the payload.
  goal.sourceRefs = Array.isArray(goal.sourceRefs)
    ? goal.sourceRefs.map((item) => normalizeSourceRef(item) || { ref: "", locator: "" })
    : [];
  return goal;
}

export function newClause(side, ordinal = 1) {
  const allow = side === "allow";
  return {
    clauseId: `C-${allow ? "ALLOW" : "DENY"}-${ordinal + 1}`,
    sourceRef: "",
    subject: "DEVELOPMENT",
    polarity: allow ? "ALLOW" : "DENY",
    objectRef: "",
    action: "write",
    phase: "IMPLEMENT",
    conditions: [],
    exceptions: [],
    verification: "",
  };
}

export function clauseKey(clause) {
  if (!isPlainObject(clause)) return "";
  if (typeof clause.clauseId === "string" && clause.clauseId.trim()) {
    return `id:${clause.clauseId.trim()}`;
  }
  return `k:${text(clause.subject)}|${text(clause.objectRef)}|${text(clause.action)}|${text(clause.phase)}`;
}

export function clauseLabel(clause) {
  if (!isPlainObject(clause)) return "—";
  const objectRef = text(clause.objectRef, 200) || "(missing objectRef)";
  const action = text(clause.action, 32) || "?";
  const phase = text(clause.phase, 32) || "?";
  const subject = text(clause.subject, 32) || "?";
  return `${subject} · ${action} · ${objectRef} · ${phase}`;
}

export function clauseDiffFields(before, after) {
  const fields = [];
  const keys = new Set([...Object.keys(before || {}), ...Object.keys(after || {})]);
  for (const key of keys) {
    if (key === "digest") continue;
    const left = JSON.stringify(before ? before[key] : undefined);
    const right = JSON.stringify(after ? after[key] : undefined);
    if (left !== right) fields.push(key);
  }
  return fields;
}

export function diffGoals(current, draft) {
  const left = normalizeGoalDraft(current) || { instructionRef: "", allow: [], deny: [], acceptanceRefs: [], sourceRefs: [] };
  const right = normalizeGoalDraft(draft) || { instructionRef: "", allow: [], deny: [], acceptanceRefs: [], sourceRefs: [] };
  const sideDiff = (side) => {
    const before = left[side];
    const after = right[side];
    const beforeById = new Map(before.map((clause) => [clauseKey(clause), clause]));
    const afterById = new Map(after.map((clause) => [clauseKey(clause), clause]));
    const added = [];
    const removed = [];
    const changed = [];
    for (const clause of after) {
      const key = clauseKey(clause);
      if (!beforeById.has(key)) {
        added.push(clause);
      } else {
        const fields = clauseDiffFields(beforeById.get(key), clause);
        if (fields.length) changed.push({ clause, before: beforeById.get(key), fields });
      }
    }
    for (const clause of before) {
      const key = clauseKey(clause);
      if (!afterById.has(key)) removed.push(clause);
    }
    return { added, removed, changed, count: added.length + removed.length + changed.length };
  };
  const refDiff = (valuesLeft, valuesRight, keyFn, labelFn) => {
    const leftMap = new Map((valuesLeft || []).map((item) => [keyFn(item), item]));
    const rightMap = new Map((valuesRight || []).map((item) => [keyFn(item), item]));
    const added = [];
    const removed = [];
    for (const [key, item] of rightMap) if (!leftMap.has(key)) added.push(item);
    for (const [key, item] of leftMap) if (!rightMap.has(key)) removed.push(item);
    return { added, removed, count: added.length + removed.length, label: labelFn };
  };
  const allow = sideDiff("allow");
  const deny = sideDiff("deny");
  const acceptanceRefs = refDiff(left.acceptanceRefs, right.acceptanceRefs, (v) => `s:${v}`, (v) => text(v, 256));
  const nonEmptySource = (list) => (Array.isArray(list) ? list : []).filter((item) => text(item && item.ref, 256));
  const sourceRefs = refDiff(nonEmptySource(left.sourceRefs), nonEmptySource(right.sourceRefs), sourceRefKey, sourceRefLabel);
  const leftExtras = Object.fromEntries(Object.entries(left).filter(([k]) => !GOAL_KEYS.includes(k)));
  const rightExtras = Object.fromEntries(Object.entries(right).filter(([k]) => !GOAL_KEYS.includes(k)));
  const extrasChanged = JSON.stringify(leftExtras) !== JSON.stringify(rightExtras);
  const instructionChanged = left.instructionRef !== right.instructionRef;
  const total =
    (instructionChanged ? 1 : 0) +
    allow.count +
    deny.count +
    acceptanceRefs.count +
    sourceRefs.count +
    (extrasChanged ? 1 : 0);
  const sopChanged = (left.sopRef || "") !== (right.sopRef || "");
  return {
    instructionChanged,
    instructionBefore: left.instructionRef,
    instructionAfter: right.instructionRef,
    allow,
    deny,
    acceptanceRefs,
    sourceRefs,
    extrasChanged,
    sopChanged,
    total,
    unchanged: total === 0,
  };
}

export function validateGoalDraft(draft, { task = null, reason = "", baseline = null } = {}) {
  const errors = [];
  const warnings = [];
  const add = (kind, code, details = {}) => {
    const entry = { kind, code, ...details };
    if (kind === "error") errors.push(entry);
    else warnings.push(entry);
  };
  const goal = normalizeGoalDraft(draft);
  const reasonText = normalizeMultilineText(String(reason || "")).trim();
  if (!goal) {
    add("error", "GOAL_MISSING");
    return { ok: false, errors, warnings };
  }
  if (!reasonText) add("error", "REASON_REQUIRED");
  else if (reasonText.includes("\u0000")) add("error", "REASON_CONTROL_CHARS");
  const instruction = normalizeMultilineText(String(goal.instructionRef || ""));
  if (!instruction.trim()) add("error", "INSTRUCTION_REQUIRED");
  else if (instruction.trim().length > GOAL_INSTRUCTION_MAX) add("error", "INSTRUCTION_TOO_LONG", { max: GOAL_INSTRUCTION_MAX });
  else if (MULTILINE_CONTROL_CHARS.test(instruction)) add("error", "INSTRUCTION_CONTROL_CHARS");
  const totalClauses = goal.allow.length + goal.deny.length;
  if (goal.allow.length > GOAL_MAX_CLAUSES || goal.deny.length > GOAL_MAX_CLAUSES) {
    add("error", "TOO_MANY_CLAUSES", { max: GOAL_MAX_CLAUSES });
  }
  if (!goal.allow.length && !goal.deny.length) add("error", "CLAUSES_REQUIRED");
  const seenClauseIds = new Set();
  for (const side of ["allow", "deny"]) {
    for (const [index, clause] of goal[side].entries()) {
      const label = `${side}[${index}]`;
      const clauseId = text(clause.clauseId, 128);
      if (clauseId) {
        if (seenClauseIds.has(clauseId)) add("error", "DUPLICATE_CLAUSE_ID", { clauseId, label });
        seenClauseIds.add(clauseId);
      }
      if (!text(clause.objectRef, 512)) add("error", "CLAUSE_OBJECT_REF_REQUIRED", { side, index, label });
      if (!text(clause.action, 64)) add("error", "CLAUSE_ACTION_REQUIRED", { side, index, label });
      if (!text(clause.subject, 64)) add("error", "CLAUSE_SUBJECT_REQUIRED", { side, index, label });
      if (clause.polarity && upper(clause.polarity) !== (side === "allow" ? "ALLOW" : "DENY")) {
        add("warning", "CLAUSE_POLARITY_MISMATCH", { side, index, label });
      }
      if (clause.conditions !== undefined && !Array.isArray(clause.conditions)) {
        add("error", "CLAUSE_CONDITIONS_INVALID", { side, index, label });
      }
      if (clause.exceptions !== undefined && !Array.isArray(clause.exceptions)) {
        add("error", "CLAUSE_EXCEPTIONS_INVALID", { side, index, label });
      }
    }
  }
  // allow/deny conflict: same subject/objectRef/action/phase with no conditions.
  const denyKeys = new Set(
    goal.deny.map((clause) =>
      `${upper(clause.subject)}|${text(clause.objectRef, 512)}|${upper(clause.action)}|${upper(clause.phase)}`
    )
  );
  for (const clause of goal.allow) {
    const key = `${upper(clause.subject)}|${text(clause.objectRef, 512)}|${upper(clause.action)}|${upper(clause.phase)}`;
    if (denyKeys.has(key)) add("error", "ALLOW_DENY_CONFLICT", { key: text(clause.objectRef, 200) });
  }
  if (!goal.acceptanceRefs.length) add("error", "ACCEPTANCE_REFS_REQUIRED");
  else {
    if (goal.acceptanceRefs.length > GOAL_MAX_REFS) add("error", "TOO_MANY_ACCEPTANCE_REFS", { max: GOAL_MAX_REFS });
    for (const [index, ref] of goal.acceptanceRefs.entries()) {
      if (!text(ref, 256)) add("error", "ACCEPTANCE_REF_EMPTY", { index });
      if (text(ref, 256).includes("\u0000")) add("error", "ACCEPTANCE_REF_CONTROL_CHARS", { index });
    }
  }
  if (!goal.sourceRefs.length) add("error", "SOURCE_REFS_REQUIRED");
  else {
    if (goal.sourceRefs.length > GOAL_MAX_REFS) add("error", "TOO_MANY_SOURCE_REFS", { max: GOAL_MAX_REFS });
    for (const [index, ref] of goal.sourceRefs.entries()) {
      if (!ref || !text(ref.ref, 256)) add("error", "SOURCE_REF_EMPTY", { index });
    }
  }
  if (task && baseline) {
    const baselineVersion = text(baseline.goalVersion, 32);
    const currentVersion = text(task.goalVersion, 32);
    if (baselineVersion && currentVersion && baselineVersion !== currentVersion) {
      add("error", "GOAL_BASE_STALE", { baseline: baselineVersion, current: currentVersion });
    }
  }
  if (task && typeof task.goalVersion === "string" && task.goalVersion && goal.allow.length + goal.deny.length > 0) {
    // advisory only: server recomputes the goal digest/validation.
    warnings.push({ kind: "warning", code: "SERVER_RECOMPUTES", details: {} });
  }
  return { ok: errors.length === 0, errors, warnings };
}

export function goalRequestBody(task, draft, reason) {
  const goal = normalizeGoalDraft(draft);
  if (!task || !goal) return null;
  const reasonText = normalizeMultilineText(String(reason || "")).trim();
  goal.sourceRefs = goal.sourceRefs.filter((item) => text(item && item.ref, 256));
  return {
    expectedTaskRev: text(task.rev, 32),
    parentGoalVersion: text(task.goalVersion, 32),
    goal,
    reason: reasonText,
  };
}

export function goalIdempotencyKey(taskId, expectedTaskRev, parentGoalVersion, reason, goal) {
  const payload = JSON.stringify({
    expectedTaskRev,
    parentGoalVersion,
    reason,
    goal,
  });
  return `ui-goal:${taskId}:${expectedTaskRev}:${parentGoalVersion}:${payload.length}:${hashText(payload)}`;
}

export function goalSubmitSpec(task, draft, reason) {
  const body = goalRequestBody(task, draft, reason);
  if (!body || !task) return { body: null, key: "" };
  const key = goalIdempotencyKey(
    String(task.taskId || ""),
    body.expectedTaskRev,
    body.parentGoalVersion,
    body.reason,
    body.goal
  );
  return { body, key };
}

export function buildCompilerRequest(draft, requirement, acceptanceRefs = []) {
  const req = normalizeMultilineText(String(requirement || ""));
  const body = { requirement: req };
  const normalizedDraft = normalizeGoalDraft(draft);
  if (normalizedDraft) {
    normalizedDraft.sourceRefs = normalizedDraft.sourceRefs.filter((item) => text(item && item.ref, 256));
  }
  const base = compileBaseGoal({ goal: normalizedDraft });
  if (base.ok) {
    body.baseGoal = base.goal;
    if (Array.isArray(base.goal.acceptanceRefs) && base.goal.acceptanceRefs.length) {
      body.acceptanceRefs = base.goal.acceptanceRefs;
    }
  } else if (Array.isArray(acceptanceRefs) && acceptanceRefs.length) {
    body.acceptanceRefs = acceptanceRefs;
  }
  return body;
}

export function goalErrorInfo(error) {
  const status = Number(error && error.status) || 0;
  const code = upper((error && error.code) || "", 64);
  let message = text((error && error.message) || "request failed", 240);
  message = message.replace(/^HTTP \d{3}(?: \([A-Za-z0-9_]+\))?:\s*/i, "");
  const map = {
    REV_CONFLICT: { key: "wbGoalErrorConflict", refresh: true },
    GOAL_VERSION_CONFLICT: { key: "wbGoalErrorVersion", refresh: true },
    INVALID_TASK_STATE: { key: "wbGoalErrorState", refresh: true },
    KEY_REUSED: { key: "wbGoalErrorKey", refresh: false },
    FORBIDDEN: { key: "wbGoalErrorForbidden", refresh: false },
    UNAUTHENTICATED: { key: "wbGoalErrorUnauth", refresh: false },
    INVALID_REQUEST: { key: "wbGoalErrorInvalid", refresh: false },
  };
  const entry = map[code] || null;
  if (entry) return { code, key: entry.key, params: { message, code }, refresh: entry.refresh };
  if (status === 409 || status === 412) return { code: code || "REV_CONFLICT", key: "wbGoalErrorConflict", params: { message, code: code || "REV_CONFLICT" }, refresh: true };
  if (status === 403) return { code: code || "FORBIDDEN", key: "wbGoalErrorForbidden", params: { message, code: code || "FORBIDDEN" }, refresh: false };
  if (!status && !code) return { code: "", key: "wbGoalErrorNetwork", params: { message, code: "" }, refresh: false };
  return { code, key: "wbGoalErrorGeneric", params: { message, code }, refresh: false };
}

export function goalDraftSignature(draft) {
  try {
    return JSON.stringify(normalizeGoalDraft(draft) || {});
  } catch {
    return "";
  }
}
