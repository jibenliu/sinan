/*
 * Shared limits, strict key allowlists and validation patterns for the pure
 * Stage 1B Goal wizard model. Split out of goal.js so normalization, compiler
 * mapping, preflight, request building and scenario scoping share one contract
 * without a circular import; the public facade remains console/core/goal.js.
 */

export const REQUIREMENT_MAX_CHARS = 8000;
export const MAX_CLAUSES_PER_SIDE = 32;
export const MAX_REQUIREMENTS = 64;
export const MAX_ACCEPTANCE_REFS = 32;
export const MAX_SOURCE_REFS = 32;
export const MAX_TEXT = 300;
export const MAX_STATEMENT = 2000;
export const MAX_CONDITIONS = 16;
export const MAX_REF_CHARS = 256;
export const GOAL_SUBJECTS = Object.freeze([
  "DEVELOPMENT",
  "RUNTIME",
  "AGENT",
  "USER",
]);
export const GOAL_POLARITIES = Object.freeze(["ALLOW", "DENY"]);
export const GOAL_KEYS = Object.freeze([
  "instructionRef",
  "allow",
  "deny",
  "acceptanceRefs",
  "sourceRefs",
  "sopRef",
]);
export const CLAUSE_KEYS = Object.freeze([
  "clauseId",
  "sourceRef",
  "subject",
  "polarity",
  "objectRef",
  "action",
  "phase",
  "conditions",
  "exceptions",
  "confirmedBy",
  "verification",
]);
export const SOURCE_REF_KEYS = Object.freeze(["ref", "locator"]);
export const WIZARD_STEPS = Object.freeze([1, 2, 3, 4]);
export const KNOWN_PACK_IDS = Object.freeze([
  "controlled-fix",
  "dual-approval",
  "frontend-change",
  "read-only-query",
]);

export const CONTROL_CHARS = /[\u0000-\u001f\u007f]/;
// Natural-language requirements/instructions may span lines and contain tabs;
// only other C0 controls and DEL are rejected (CRLF is normalized to LF).
export const MULTILINE_CONTROL_CHARS = /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/;
export const CLIENT_TASK_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/;
export const PROJECT_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$/;
