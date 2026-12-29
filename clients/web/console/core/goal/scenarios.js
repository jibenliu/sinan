/*
 * Scenario-pack policy resolution and scenario-scoped Goal recompilation:
 * template approval policy, authoritative template allow/deny clauses and
 * dropping compiler candidates outside the pack's allow scope.
 */

import { GOAL_KEYS, MAX_SOURCE_REFS } from "./constants.js";
import {
  clampRequiredApprovals,
  cloneJson,
  isPlainObject,
} from "./normalize.js";
import { classifyObjectRef } from "./validation.js";

export function scenarioPolicy(pack) {
  if (!pack || typeof pack !== "object" || !isPlainObject(pack.approvalPolicy)) {
    return {
      correction: "required",
      final: "required",
      makerChecker: false,
      requiredApprovals: 1,
    };
  }
  const policy = pack.approvalPolicy;
  return {
    correction: typeof policy.correction === "string" ? policy.correction : "required",
    final: typeof policy.final === "string" ? policy.final : "required",
    makerChecker: policy.makerChecker === true,
    requiredApprovals:
      policy.makerChecker === true
        ? clampRequiredApprovals(policy.requiredApprovals)
        : 1,
  };
}

function goalObjectKey(objectRef) {
  const classified = classifyObjectRef(objectRef);
  if (
    classified.kind === "path" ||
    classified.kind === "namespaced" ||
    classified.kind === "wildcard"
  ) {
    return classified.normalized;
  }
  return typeof objectRef === "string" ? objectRef.trim() : "";
}

function ensureScopedClauseId(clause, usedIds, side) {
  let id =
    typeof clause.clauseId === "string" && clause.clauseId
      ? clause.clauseId
      : `C-${side === "allow" ? "ALLOW" : "DENY"}-${usedIds.size + 1}`;
  if (usedIds.has(id)) {
    let suffix = 1;
    while (usedIds.has(`${id}-scoped-${suffix}`)) suffix += 1;
    id = `${id}-scoped-${suffix}`;
  }
  clause.clauseId = id;
  usedIds.add(id);
  return clause;
}

function scopedSourceRefs(...lists) {
  const out = [];
  const seen = new Set();
  for (const list of lists) {
    for (const item of Array.isArray(list) ? list : []) {
      if (typeof item !== "string" && !isPlainObject(item)) continue;
      const key = JSON.stringify(item);
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(cloneJson(item));
    }
  }
  return out.slice(0, MAX_SOURCE_REFS);
}

/**
 * Recompile result for a scenario-pack draft: the pack's template allow/deny
 * clauses stay authoritative and compiler candidates outside the template's
 * allow scope are dropped (reported in `dropped`) instead of creating
 * out-of-scope preflight blockers. In-scope manual edits/additions on the
 * previous draft are preserved; deny clauses that would conflict with the
 * template's allow paths are dropped so the pack stays valid.
 */
export function scopeGoalToScenario(
  goal,
  scenarioPack,
  { previousGoal = null, requirement = "" } = {}
) {
  const mapped = isPlainObject(goal) ? goal : {};
  if (!isPlainObject(scenarioPack) || !isPlainObject(scenarioPack.goalTemplate)) {
    return { goal: cloneJson(mapped) || {}, dropped: [] };
  }
  const template = scenarioPack.goalTemplate;
  const current = isPlainObject(previousGoal) ? previousGoal : {};
  const templateAllow = (Array.isArray(template.allow) ? template.allow : []).filter(isPlainObject);
  const templateDeny = (Array.isArray(template.deny) ? template.deny : []).filter(isPlainObject);
  const packAllowPaths = new Set();
  const templateAllowKeys = new Map();
  for (const clause of templateAllow) {
    const key = goalObjectKey(clause.objectRef);
    if (!key) continue;
    templateAllowKeys.set(key, clause);
    if (key.startsWith("path:")) packAllowPaths.add(key);
  }
  const dropped = [];
  const usedIds = new Set();
  const allowByKey = new Map();
  const denyByKey = new Map();
  const indexByKey = (list, side) => {
    const map = new Map();
    for (const clause of Array.isArray(list) ? list : []) {
      if (!isPlainObject(clause)) continue;
      const key = goalObjectKey(clause.objectRef);
      if (key && !map.has(key)) map.set(key, clause);
    }
    return map;
  };
  const previousAllow = indexByKey(current.allow);
  const previousDeny = indexByKey(current.deny);
  const mappedAllow = indexByKey(mapped.allow);
  const mappedDeny = indexByKey(mapped.deny);

  // Authoritative template allows, preferring a user's in-scope edit of the
  // same object from the draft.
  for (const clause of templateAllow) {
    const key = goalObjectKey(clause.objectRef);
    if (!key) continue;
    const chosen = previousAllow.has(key) ? cloneJson(previousAllow.get(key)) : cloneJson(clause);
    ensureScopedClauseId(chosen, usedIds, "allow");
    allowByKey.set(key, chosen);
  }
  // Previous draft allows: keep only in-scope/template objects.
  for (const clause of Array.isArray(current.allow) ? current.allow : []) {
    if (!isPlainObject(clause)) continue;
    const key = goalObjectKey(clause.objectRef);
    if (!key || allowByKey.has(key)) continue;
    if (packAllowPaths.has(key) || templateAllowKeys.has(key)) {
      const chosen = cloneJson(clause);
      ensureScopedClauseId(chosen, usedIds, "allow");
      allowByKey.set(key, chosen);
    } else {
      dropped.push({ side: "allow", objectRef: String(clause.objectRef || ""), reason: "out-of-scope" });
    }
  }
  // Compiler allows: only objects inside the pack's allow path scope.
  for (const clause of Array.isArray(mapped.allow) ? mapped.allow : []) {
    if (!isPlainObject(clause)) continue;
    const key = goalObjectKey(clause.objectRef);
    if (!key || allowByKey.has(key)) continue;
    if (packAllowPaths.has(key)) {
      const chosen = cloneJson(clause);
      ensureScopedClauseId(chosen, usedIds, "allow");
      allowByKey.set(key, chosen);
    } else {
      dropped.push({ side: "allow", objectRef: String(clause.objectRef || ""), reason: "out-of-scope" });
    }
  }
  // Authoritative template denies (prefer in-scope user edits for same object).
  for (const clause of templateDeny) {
    const key = goalObjectKey(clause.objectRef);
    if (!key) continue;
    const chosen = previousDeny.has(key) ? cloneJson(previousDeny.get(key)) : cloneJson(clause);
    ensureScopedClauseId(chosen, usedIds, "deny");
    denyByKey.set(key, chosen);
  }
  const addDeny = (clause, source) => {
    if (!isPlainObject(clause)) return;
    const key = goalObjectKey(clause.objectRef);
    if (!key || denyByKey.has(key)) return;
    if (packAllowPaths.has(key)) {
      dropped.push({ side: "deny", objectRef: String(clause.objectRef || ""), reason: `conflicts-with-${source}-allow` });
      return;
    }
    const chosen = cloneJson(clause);
    ensureScopedClauseId(chosen, usedIds, "deny");
    denyByKey.set(key, chosen);
  };
  for (const clause of Array.isArray(current.deny) ? current.deny : []) addDeny(clause, "template");
  for (const clause of Array.isArray(mapped.deny) ? mapped.deny : []) addDeny(clause, "template");

  const out = {
    instructionRef:
      typeof requirement === "string" && requirement
        ? requirement
        : typeof mapped.instructionRef === "string" && mapped.instructionRef
          ? mapped.instructionRef
          : typeof template.instructionRef === "string"
            ? template.instructionRef
            : "",
    allow: [...allowByKey.values()],
    deny: [...denyByKey.values()],
    acceptanceRefs:
      Array.isArray(template.acceptanceRefs) && template.acceptanceRefs.length
        ? cloneJson(template.acceptanceRefs)
        : Array.isArray(mapped.acceptanceRefs) && mapped.acceptanceRefs.length
          ? cloneJson(mapped.acceptanceRefs)
          : Array.isArray(current.acceptanceRefs)
            ? cloneJson(current.acceptanceRefs)
            : [],
    sourceRefs: scopedSourceRefs(template.sourceRefs, current.sourceRefs, mapped.sourceRefs),
  };
  for (const source of [template, current, mapped]) {
    if (typeof source.sopRef === "string" && source.sopRef && !out.sopRef) {
      out.sopRef = source.sopRef;
    }
  }
  for (const source of [template, current, mapped]) {
    for (const [key, value] of Object.entries(source)) {
      if (!GOAL_KEYS.includes(key) && !(key in out)) out[key] = cloneJson(value);
    }
  }
  return { goal: out, dropped };
}
