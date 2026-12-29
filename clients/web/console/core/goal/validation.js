/*
 * Deterministic Goal draft preflight and objectRef classification: blocking
 * contract errors, allow/deny conflicts, duplicate/out-of-scope paths,
 * acceptance/source ref checks and non-blocking warnings.
 */

import {
  CLAUSE_KEYS,
  CONTROL_CHARS,
  GOAL_KEYS,
  GOAL_SUBJECTS,
  MAX_ACCEPTANCE_REFS,
  MAX_CLAUSES_PER_SIDE,
  MAX_CONDITIONS,
  MAX_REF_CHARS,
  MAX_REQUIREMENTS,
  MAX_SOURCE_REFS,
  MAX_TEXT,
  MULTILINE_CONTROL_CHARS,
  REQUIREMENT_MAX_CHARS,
  SOURCE_REF_KEYS,
} from "./constants.js";
import {
  isPlainObject,
  normalizeMultilineText,
} from "./normalize.js";

export function addError(errors, code, fix, params = {}) {
  errors.push({ code, fix, params });
}

export function validateStringField(value, { max = MAX_TEXT, required = false } = {}) {
  if (value === undefined || value === null || value === "") {
    return required ? "required" : "ok";
  }
  if (typeof value !== "string") return "type";
  if (!value.trim()) return required ? "required" : "ok";
  if (CONTROL_CHARS.test(value)) return "control";
  if (value.length > max) return "too-long";
  return "ok";
}

export function classifyObjectRef(objectRef) {
  if (typeof objectRef !== "string" || !objectRef.trim()) {
    return { kind: "unmapped", raw: "", normalized: "" };
  }
  const raw = objectRef.trim();
  if (raw === "*" || raw.endsWith(":*") || raw.includes("*")) {
    if (raw.startsWith("path:")) {
      const inner = raw.slice(5).replace(/^\.\//, "");
      if (!inner || inner === "*") {
        return { kind: "wildcard", raw, normalized: raw, scheme: "path", inner };
      }
      return {
        kind: "wildcard",
        raw,
        normalized: `path:${inner.replace(/\/+/g, "/")}`,
        scheme: "path",
        inner,
      };
    }
    return { kind: "ambiguous", raw, normalized: raw };
  }
  if (raw.startsWith("path:")) {
    const innerRaw = raw.slice(5);
    if (!innerRaw || !innerRaw.trim()) {
      return { kind: "unmapped", raw, normalized: "" };
    }
    if (innerRaw.includes("\\")) return { kind: "unsafe", raw, normalized: "" };
    if (innerRaw.startsWith("/") || /^[A-Za-z]:/.test(innerRaw)) {
      return { kind: "absolute", raw, normalized: "" };
    }
    // The execution guard's directory allow syntax is a single trailing "/":
    // "path:src/pages/x/" allows files below it, while "path:src/pages/x" is
    // an exact-file allow. Preserve the slash in the normalized objectRef.
    const directory = innerRaw.endsWith("/");
    const pathBody = directory ? innerRaw.slice(0, -1) : innerRaw;
    if (!pathBody || pathBody.endsWith("/")) {
      return { kind: "ambiguous", raw, normalized: "" };
    }
    const segments = pathBody.split("/");
    if (segments.some((segment) => segment === "..")) {
      return { kind: "traversal", raw, normalized: "" };
    }
    if (segments.some((segment) => segment === "")) {
      return { kind: "ambiguous", raw, normalized: "" };
    }
    const normalizedSegments = segments.filter((segment) => segment !== ".");
    if (!normalizedSegments.length) {
      return { kind: "unmapped", raw, normalized: "" };
    }
    return {
      kind: "path",
      directory,
      raw,
      inner: normalizedSegments.join("/") + (directory ? "/" : ""),
      normalized: `path:${normalizedSegments.join("/")}${directory ? "/" : ""}`,
    };
  }
  if (raw.includes(":")) {
    const [scheme, ...rest] = raw.split(":");
    if (!scheme || !rest.join(":").trim()) {
      return { kind: "unmapped", raw, normalized: "" };
    }
    return {
      kind: "namespaced",
      raw,
      scheme,
      normalized: `${scheme}:${rest.join(":").trim()}`,
    };
  }
  return { kind: "ambiguous", raw, normalized: raw, suggestion: `path:${raw}` };
}

function packAllowPathSet(pack) {
  const set = new Set();
  if (!isPlainObject(pack) || !isPlainObject(pack.goalTemplate)) return set;
  const allow = Array.isArray(pack.goalTemplate.allow) ? pack.goalTemplate.allow : [];
  for (const clause of allow) {
    if (!isPlainObject(clause) || typeof clause.objectRef !== "string") continue;
    const classified = classifyObjectRef(clause.objectRef);
    if (classified.kind === "path") set.add(classified.normalized);
  }
  return set;
}

export function preflight(draft, { scenarioPack = null } = {}) {
  const errors = [];
  const warnings = [];
  if (!isPlainObject(draft)) {
    addError(errors, "DRAFT_INVALID", { step: 1, target: "requirement" });
    return { errors, warnings, ok: false };
  }
  const requirement = normalizeMultilineText(
    typeof draft.requirement === "string" ? draft.requirement : ""
  );
  if (!requirement.trim()) {
    addError(errors, "REQUIREMENT_REQUIRED", { step: 1, target: "requirement" });
  } else if (requirement.trim().length > REQUIREMENT_MAX_CHARS) {
    addError(errors, "REQUIREMENT_TOO_LONG", { step: 1, target: "requirement" }, {
      max: REQUIREMENT_MAX_CHARS,
    });
  } else if (MULTILINE_CONTROL_CHARS.test(requirement)) {
    addError(errors, "REQUIREMENT_CONTROL_CHARS", { step: 1, target: "requirement" });
  }
  if (
    draft.needsRecompile === true &&
    requirement.trim() &&
    requirement.trim().length <= REQUIREMENT_MAX_CHARS
  ) {
    addError(errors, "RECOMPILE_REQUIRED", { step: 2, target: "recompile" });
  }
  const goal = draft.goal;
  if (!isPlainObject(goal)) {
    addError(errors, "GOAL_MISSING", { step: 2, target: "clauses" });
    return { errors, warnings, ok: false };
  }
  for (const key of Object.keys(goal)) {
    if (!GOAL_KEYS.includes(key)) {
      if (key === "digest") {
        addError(errors, "UNSUPPORTED_GOAL_FIELD", { step: 4, target: "advanced-json" }, { field: key });
      } else {
        addError(errors, "UNKNOWN_GOAL_FIELD", { step: 4, target: "advanced-json" }, { field: key });
      }
    }
  }
  const instructionRef = normalizeMultilineText(
    typeof goal.instructionRef === "string" ? goal.instructionRef : ""
  );
  if (typeof goal.instructionRef !== "string" || !instructionRef.trim()) {
    addError(errors, "INSTRUCTION_REQUIRED", { step: 2, target: "advanced-json" });
  } else {
    if (instructionRef.length > REQUIREMENT_MAX_CHARS) {
      addError(errors, "INSTRUCTION_TOO_LONG", { step: 4, target: "advanced-json" }, {
        max: REQUIREMENT_MAX_CHARS,
      });
    }
    if (MULTILINE_CONTROL_CHARS.test(instructionRef)) {
      addError(errors, "INSTRUCTION_CONTROL_CHARS", { step: 4, target: "advanced-json" });
    }
  }
  if (typeof goal.sopRef !== "undefined") {
    const sopState = validateStringField(goal.sopRef, { max: 300, required: true });
    if (sopState !== "ok") {
      addError(errors, "INVALID_SOP_REF", { step: 4, target: "advanced-json" });
    }
  }
  const clauseIds = new Set();
  const seenBySide = { allow: new Map(), deny: new Map() };
  const analyzed = { allow: [], deny: [] };
  for (const side of ["allow", "deny"]) {
    const list = goal[side];
    if (!Array.isArray(list)) {
      addError(errors, "CLAUSES_NOT_ARRAY", { step: 2, target: "clauses" }, { side });
      continue;
    }
    if (list.length > MAX_CLAUSES_PER_SIDE) {
      addError(errors, "TOO_MANY_CLAUSES", { step: 2, target: "clauses" }, {
        side,
        max: MAX_CLAUSES_PER_SIDE,
      });
    }
    const expectedPolarity = side === "allow" ? "ALLOW" : "DENY";
    for (const [index, clause] of list.entries()) {
      const clauseLabel = isPlainObject(clause) && typeof clause.clauseId === "string" && clause.clauseId
        ? clause.clauseId
        : `${side}[${index}]`;
      if (!isPlainObject(clause)) {
        addError(errors, "CLAUSE_INVALID", { step: 2, target: "clauses", clauseId: clauseLabel });
        continue;
      }
      for (const key of Object.keys(clause)) {
        if (!CLAUSE_KEYS.includes(key)) {
          addError(errors, "UNKNOWN_CLAUSE_FIELD", { step: 4, target: "advanced-json", clauseId: clauseLabel }, {
            field: key,
            clauseId: clauseLabel,
          });
        }
      }
      for (const field of ["clauseId", "sourceRef", "objectRef", "action"]) {
        const stateField = validateStringField(clause[field], { max: MAX_TEXT, required: true });
        if (stateField !== "ok") {
          addError(errors, "CLAUSE_FIELD_INVALID", { step: 2, target: "clauses", clauseId: clauseLabel }, {
            field,
            reason: stateField,
            clauseId: clauseLabel,
            side,
          });
        }
      }
      if (!GOAL_SUBJECTS.includes(clause.subject)) {
        addError(errors, "CLAUSE_SUBJECT_INVALID", { step: 2, target: "clauses", clauseId: clauseLabel }, {
          clauseId: clauseLabel,
          side,
        });
      }
      if (clause.polarity !== expectedPolarity) {
        addError(errors, "CLAUSE_POLARITY_INVALID", { step: 2, target: "clauses", clauseId: clauseLabel }, {
          clauseId: clauseLabel,
          side,
          expected: expectedPolarity,
        });
      }
      for (const field of ["phase", "confirmedBy", "verification"]) {
        if (clause[field] !== undefined) {
          const stateField = validateStringField(clause[field], { max: 200, required: true });
          if (stateField !== "ok") {
            addError(errors, "CLAUSE_FIELD_INVALID", { step: 2, target: "clauses", clauseId: clauseLabel }, {
              field,
              reason: stateField,
              clauseId: clauseLabel,
              side,
            });
          }
        }
      }
      for (const field of ["conditions", "exceptions"]) {
        if (clause[field] === undefined) continue;
        if (!Array.isArray(clause[field]) || clause[field].length > MAX_CONDITIONS) {
          addError(errors, "CLAUSE_LIST_INVALID", { step: 2, target: "clauses", clauseId: clauseLabel }, {
            field,
            clauseId: clauseLabel,
            side,
          });
          continue;
        }
        for (const item of clause[field]) {
          if (
            typeof item !== "string" ||
            !item.trim() ||
            item.length > 200 ||
            CONTROL_CHARS.test(item)
          ) {
            addError(errors, "CLAUSE_LIST_ITEM_INVALID", { step: 2, target: "clauses", clauseId: clauseLabel }, {
              field,
              clauseId: clauseLabel,
              side,
            });
            break;
          }
        }
      }
      if (typeof clause.clauseId === "string" && clause.clauseId.trim()) {
        if (clauseIds.has(clause.clauseId)) {
          addError(errors, "DUPLICATE_CLAUSE_ID", { step: 2, target: "clauses", clauseId: clause.clauseId }, {
            clauseId: clause.clauseId,
          });
        }
        clauseIds.add(clause.clauseId);
      }
      const classified = classifyObjectRef(clause.objectRef);
      const info = {
        side,
        clauseId: clauseLabel,
        objectRef: clause.objectRef,
        classified,
      };
      analyzed[side].push(info);
      if (classified.kind === "unmapped") {
        addError(errors, "UNMAPPED_OBJECT", { step: 2, target: "clauses", clauseId: clauseLabel }, {
          clauseId: clauseLabel,
          side,
        });
      } else if (classified.kind === "ambiguous") {
        addError(errors, "AMBIGUOUS_OBJECT", { step: 2, target: "clauses", clauseId: clauseLabel }, {
          clauseId: clauseLabel,
          side,
          objectRef: classified.raw,
          suggestion: classified.suggestion || "",
        });
      } else if (classified.kind === "absolute") {
        addError(errors, "ABSOLUTE_PATH", { step: 2, target: "clauses", clauseId: clauseLabel }, {
          clauseId: clauseLabel,
          side,
          objectRef: classified.raw,
        });
      } else if (classified.kind === "traversal") {
        addError(errors, "PATH_TRAVERSAL", { step: 2, target: "clauses", clauseId: clauseLabel }, {
          clauseId: clauseLabel,
          side,
          objectRef: classified.raw,
        });
      } else if (classified.kind === "unsafe") {
        addError(errors, "UNSAFE_PATH", { step: 2, target: "clauses", clauseId: clauseLabel }, {
          clauseId: clauseLabel,
          side,
          objectRef: classified.raw,
        });
      } else if (classified.kind === "wildcard" && side === "allow") {
        addError(errors, "AMBIGUOUS_OBJECT", { step: 2, target: "clauses", clauseId: clauseLabel }, {
          clauseId: clauseLabel,
          side,
          objectRef: classified.raw,
          suggestion: "name explicit paths",
        });
      }
      const key =
        classified.kind === "path" || classified.kind === "namespaced"
          ? classified.normalized
          : classified.kind === "wildcard"
            ? classified.normalized
            : "";
      if (key) {
        if (!seenBySide[side].has(key)) seenBySide[side].set(key, []);
        seenBySide[side].get(key).push(clauseLabel);
        if (seenBySide[side].get(key).length > 1) {
          addError(errors, "DUPLICATE_OBJECT", { step: 2, target: "clauses", clauseId: clauseLabel }, {
            side,
            objectRef: key,
            clauseIds: seenBySide[side].get(key).slice(),
          });
        }
      }
    }
  }
  // Allow+deny conflicts (same normalized object).
  for (const [key, allowIds] of seenBySide.allow.entries()) {
    if (!seenBySide.deny.has(key)) continue;
    addError(errors, "ALLOW_DENY_CONFLICT", { step: 2, target: "clauses" }, {
      objectRef: key,
      allowClauseIds: allowIds.slice(),
      denyClauseIds: seenBySide.deny.get(key).slice(),
    });
  }
  // Scenario allow scope: allow clauses must stay inside the pack's allowed paths.
  if (scenarioPack) {
    const packAllow = packAllowPathSet(scenarioPack);
    for (const info of analyzed.allow) {
      if (info.classified.kind !== "path") continue;
      if (!packAllow.has(info.classified.normalized)) {
        addError(errors, "OUT_OF_SCOPE_PATH", { step: 2, target: "clauses", clauseId: info.clauseId }, {
          clauseId: info.clauseId,
          objectRef: info.classified.normalized,
          packId: scenarioPack.id,
        });
      }
    }
  }
  // acceptance refs
  const acceptanceRefs = goal.acceptanceRefs;
  if (!Array.isArray(acceptanceRefs) || acceptanceRefs.length === 0) {
    addError(errors, "MISSING_ACCEPTANCE", { step: 2, target: "acceptance" });
  } else {
    if (acceptanceRefs.length > MAX_ACCEPTANCE_REFS) {
      addError(errors, "ACCEPTANCE_TOO_MANY", { step: 2, target: "acceptance" }, {
        max: MAX_ACCEPTANCE_REFS,
      });
    }
    const seen = new Set();
    for (const item of acceptanceRefs) {
      const stateItem = validateStringField(item, { max: MAX_REF_CHARS, required: true });
      if (stateItem !== "ok") {
        addError(errors, "ACCEPTANCE_INVALID", { step: 2, target: "acceptance" });
        continue;
      }
      if (seen.has(item)) {
        addError(errors, "ACCEPTANCE_DUPLICATE", { step: 2, target: "acceptance" }, { ref: item });
      }
      seen.add(item);
    }
  }
  // sourceRefs
  const sourceRefs = goal.sourceRefs;
  if (!Array.isArray(sourceRefs) || sourceRefs.length === 0) {
    addError(errors, "MISSING_SOURCE_REFS", { step: 2, target: "sourceRefs" });
  } else {
    if (sourceRefs.length > MAX_SOURCE_REFS) {
      addError(errors, "SOURCE_REFS_TOO_MANY", { step: 2, target: "sourceRefs" });
    }
    for (const item of sourceRefs) {
      if (typeof item === "string") {
        if (validateStringField(item, { max: MAX_REF_CHARS, required: true }) !== "ok") {
          addError(errors, "SOURCE_REF_INVALID", { step: 2, target: "sourceRefs" });
        }
        continue;
      }
      if (!isPlainObject(item)) {
        addError(errors, "SOURCE_REF_INVALID", { step: 2, target: "sourceRefs" });
        continue;
      }
      for (const key of Object.keys(item)) {
        if (!SOURCE_REF_KEYS.includes(key)) {
          addError(errors, "UNKNOWN_SOURCE_REF_FIELD", { step: 4, target: "advanced-json" }, {
            field: key,
          });
        }
      }
      if (validateStringField(item.ref, { max: MAX_REF_CHARS, required: true }) !== "ok") {
        addError(errors, "SOURCE_REF_INVALID", { step: 2, target: "sourceRefs" });
      }
      if (item.locator !== undefined) {
        if (validateStringField(item.locator, { max: MAX_REF_CHARS, required: true }) !== "ok") {
          addError(errors, "SOURCE_REF_INVALID", { step: 2, target: "sourceRefs" });
        }
      }
    }
  }
  // Requirements are guidance only; they do not enter the strict Goal.
  const requirementList = Array.isArray(draft.requirements) ? draft.requirements : [];
  if (requirementList.length > MAX_REQUIREMENTS) {
    addError(errors, "TOO_MANY_REQUIREMENTS", { step: 2, target: "requirements" }, {
      max: MAX_REQUIREMENTS,
    });
  }
  for (const item of requirementList) {
    if (!isPlainObject(item) || typeof item.statement !== "string" || !item.statement.trim()) {
      addError(errors, "REQUIREMENT_CLAUSE_INVALID", { step: 2, target: "requirements" });
      break;
    }
  }
  // At least one meaningful clause/requirement.
  const hasPermission =
    (Array.isArray(goal.allow) && goal.allow.length > 0) ||
    (Array.isArray(goal.deny) && goal.deny.length > 0);
  if (!hasPermission && requirementList.length === 0) {
    addError(errors, "NO_CLAUSES", { step: 2, target: "clauses" });
  }
  // Non-blocking warnings.
  if (Array.isArray(draft.questions) && draft.questions.length) {
    warnings.push({
      code: "UNRESOLVED_QUESTIONS",
      fix: { step: 2, target: "questions" },
      params: { count: draft.questions.length },
    });
  }
  if (draft.fallback === true) {
    warnings.push({
      code: "COMPILER_FALLBACK",
      fix: { step: 2, target: "clauses" },
    });
  }
  if (requirementList.length) {
    warnings.push({
      code: "REQUIREMENTS_GUIDANCE_ONLY",
      fix: { step: 2, target: "requirements" },
      params: { count: requirementList.length },
    });
  }
  if (scenarioPack) {
    warnings.push({
      code: "SCENARIO_POLICY_AUTHORITATIVE",
      fix: { step: 3, target: "policy" },
      params: { packId: scenarioPack.id },
    });
  }
  return { errors, warnings, ok: errors.length === 0 };
}

export function draftNeedsAcceptance(goal) {
  return !isPlainObject(goal) ||
    !Array.isArray(goal.acceptanceRefs) ||
    goal.acceptanceRefs.length === 0;
}
