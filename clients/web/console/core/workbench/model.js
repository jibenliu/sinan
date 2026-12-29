/*
 * Workbench model primitives: approval enums, bounded text helpers, label keys
 * and the shared size limits used by the other workbench-*.js modules.
 *
 * Pure (no DOM/network/storage); moved verbatim from workbench.js.
 */

export const APPROVAL_KINDS = Object.freeze(["CORRECTION", "FINAL"]);
export const APPROVAL_STATES = Object.freeze([
  "PENDING",
  "DECIDED",
  "EXPIRED",
  "REVOKED",
  "SUPERSEDED",
  "CANCELLED",
]);
export const APPROVAL_CHOICES = Object.freeze([
  "ACCEPT",
  "RETURN",
  "CORRECT",
  "REPLAN",
  "REQUEST_REVISION",
  "CANCEL",
  "REJECT",
]);
export const TERMINAL_PHASES = Object.freeze([
  "DONE",
  "CANCELLED",
  "FAILED",
  "BLOCKED",
  "STOPPING",
]);

export const PREVIEW_MAX_FILES = 24;
export const PREVIEW_MAX_DIFF_LINES = 60;
export const PREVIEW_MAX_DIFF_CHARS = 12000;
export const PREVIEW_MAX_TOTAL_DIFF_CHARS = 48000;
export const HANDOFF_MAX_APPROVALS = 16;
export const HANDOFF_MAX_MANIFEST_DIGESTS = 32;
export const HANDOFF_MAX_MISSING_ASSERTIONS = 16;
export const HANDOFF_MAX_UNRESOLVED_EFFECTS = 32;
export const HANDOFF_MAX_REF_CHARS = 256;
export const ACTIVITY_LIMIT = 100;
export const CONTEXT_LIMIT = 100;

const KIND_KEYS = Object.freeze({
  CORRECTION: "wbKindCorrection",
  FINAL: "wbKindFinal",
});
const STATE_KEYS = Object.freeze({
  PENDING: "wbStatePending",
  DECIDED: "wbStateDecided",
  EXPIRED: "wbStateExpired",
  REVOKED: "wbStateRevoked",
  SUPERSEDED: "wbStateSuperseded",
  CANCELLED: "wbStateCancelled",
});
const CHOICE_KEYS = Object.freeze({
  ACCEPT: "wbChoiceAccept",
  RETURN: "wbChoiceReturn",
  CORRECT: "wbChoiceCorrect",
  REPLAN: "wbChoiceReplan",
  REQUEST_REVISION: "wbChoiceRequestRevision",
  CANCEL: "wbChoiceCancel",
  REJECT: "wbChoiceReject",
});

export function isPlainObject(value) {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

export function boundedText(value, limit = 512) {
  if (value === undefined || value === null) return "";
  const raw = typeof value === "string" ? value : String(value);
  const cleaned = raw
    .replace(/\r\n?/g, "\n")
    .replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, " ");
  if (cleaned.length <= limit) return cleaned;
  return `${cleaned.slice(0, Math.max(0, limit - 1))}…`;
}

export function singleLine(value, limit = 256) {
  if (value === undefined || value === null) return "";
  const raw = typeof value === "string" ? value : String(value);
  const cleaned = raw
    .replace(/[\u0000-\u001f\u007f]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  if (!cleaned) return "";
  if (cleaned.length <= limit) return cleaned;
  return `${cleaned.slice(0, Math.max(0, limit - 1))}…`;
}

export function upperCode(value, limit = 64) {
  return singleLine(value, limit).toUpperCase();
}

export function approvalKindLabelKey(kind) {
  return KIND_KEYS[upperCode(kind)] || "";
}
export function approvalStateLabelKey(state) {
  return STATE_KEYS[upperCode(state)] || "";
}
export function approvalChoiceLabelKey(choice) {
  return CHOICE_KEYS[upperCode(choice)] || "";
}
