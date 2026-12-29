/*
 * Workbench approval governance, decision/hold request parity and error
 * mapping (Stage 7B/15 + P5 hold).
 *
 * Pure (no DOM/network/storage); moved verbatim from workbench.js.
 */

import {
  isPlainObject,
  singleLine,
  upperCode,
} from "./model.js";

/* Stage 7B decision reasons ------------------------------------------------ */

export const DECISION_REASON_MAX = 2000;
export const DECISION_REASON_LONG_CHARS = 280;
export const DECISION_REASON_LONG_LINES = 4;

/**
 * Normalize a decision reason the same way the coordinator does: CRLF/CR → LF,
 * strip C0 controls except newline/tab, trim; never silently truncate. The
 * caller must block over-limit input (tooLong=true) instead of shortening it.
 */
export function normalizeDecisionReason(raw, max = DECISION_REASON_MAX) {
  const limit = Number.isFinite(Number(max)) && Number(max) > 0 ? Math.floor(Number(max)) : DECISION_REASON_MAX;
  let text = raw === null || raw === undefined ? "" : String(raw);
  text = text.replace(/\r\n?/g, "\n");
  text = text.replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g, "");
  text = text.trim();
  const tooLong = text.length > limit;
  return { text, length: text.length, tooLong, max: limit };
}

/** Collapse long reasons behind a disclosure (server text stays verbatim). */
export function isLongDecisionReason(reason, { chars = DECISION_REASON_LONG_CHARS, lines = DECISION_REASON_LONG_LINES } = {}) {
  const text = typeof reason === "string" ? reason : "";
  if (!text) return false;
  if (text.length > chars) return true;
  return text.split("\n").length > lines;
}

/* Approval governance / gating ------------------------------------------ */

export const DECISION_ANNOTATION_PATH_MAX = 512;
export const DECISION_ANNOTATION_BODY_MAX = 500;
export const DECISION_ANNOTATION_HUNK_MAX = 512;
export const DECISION_ANNOTATION_TOTAL_MAX_BYTES = 16384;
const DECISION_ANNOTATION_DIGEST_RE = /^sha256:[0-9a-f]{64}$/;

/**
 * Defensive read model for server-confirmed decision.annotations (5B v0).
 * Old/synthetic decisions have no annotations → []. Never invents an actor,
 * anchor or line: missing fields stay empty so the UI can say "unavailable".
 */
export function normalizeDecisionAnnotations(raw) {
  const list = Array.isArray(raw) ? raw : [];
  const out = [];
  for (const item of list) {
    if (!isPlainObject(item)) continue;
    const path = typeof item.path === "string" ? item.path.trim().slice(0, DECISION_ANNOTATION_PATH_MAX) : "";
    const side = item.side === "old" || item.side === "new" ? item.side : "";
    const line = Number.isInteger(item.line) && item.line >= 1 ? item.line : 0;
    const endLine = Number.isInteger(item.endLine) && item.endLine >= line && line ? item.endLine : line;
    const hunk = typeof item.hunk === "string" && item.hunk.trim() ? item.hunk.slice(0, DECISION_ANNOTATION_HUNK_MAX) : null;
    const body = typeof item.body === "string" ? item.body.slice(0, DECISION_ANNOTATION_BODY_MAX) : "";
    const previewDigest =
      typeof item.previewDigest === "string" && DECISION_ANNOTATION_DIGEST_RE.test(item.previewDigest)
        ? item.previewDigest
        : null;
    out.push({ path, side, line, endLine, hunk, body, previewDigest });
  }
  return out;
}

export function approvalDeadlineMs(approval, now = Date.now()) {
  if (!isPlainObject(approval)) return 0;
  if (typeof approval.expiresAt === "string" && approval.expiresAt) {
    const parsed = Date.parse(approval.expiresAt);
    if (Number.isFinite(parsed)) return parsed;
  }
  if (typeof approval.remainingSeconds === "number" && Number.isFinite(approval.remainingSeconds)) {
    return now + Math.max(0, approval.remainingSeconds) * 1000;
  }
  return 0;
}

export function approvalQuorum(approval) {
  const rawRequired = Number(approval && approval.requiredApprovals);
  const required =
    Number.isInteger(rawRequired) && rawRequired >= 1 && rawRequired <= 5
      ? rawRequired
      : 1;
  const decisions = (
    Array.isArray(approval && approval.decisions) ? approval.decisions : []
  )
    .filter(
      (item) =>
        isPlainObject(item) &&
        typeof item.actor === "string" &&
        item.actor.trim()
    )
    .map((item) => ({
      decisionId: singleLine(item.decisionId, 128),
      actor: singleLine(item.actor, 128),
      choice: upperCode(item.choice, 32) || "?",
      decidedAt: singleLine(item.decidedAt, 64),
      // Server-confirmed reviewer reason (Stage 7B); legacy/synthesized or null → "".
      reason:
        typeof item.reason === "string" && item.reason.trim()
          ? item.reason.slice(0, DECISION_REASON_MAX)
          : "",
      // Stage 15 / 5B: persisted annotations from server-confirmed decisions.
      // Legacy/synthesized decisions omit the field → [].
      annotations: normalizeDecisionAnnotations(item.annotations),
    }));
  if (
    !decisions.length &&
    approval &&
    upperCode(approval.state) === "DECIDED" &&
    typeof approval.actor === "string" &&
    approval.actor.trim()
  ) {
    decisions.push({
      decisionId: singleLine(approval.decisionId, 128),
      actor: singleLine(approval.actor, 128),
      choice: upperCode(approval.choice, 32) || "?",
      decidedAt: singleLine(approval.decidedAt || approval.updatedAt, 64),
      reason: "",
      annotations: [],
    });
  }
  const rawCount = Number(
    approval && approval.decisionCount !== undefined
      ? approval.decisionCount
      : decisions.length
  );
  let count = Number.isFinite(rawCount) ? Math.max(0, Math.trunc(rawCount)) : 0;
  if (decisions.length > count) count = decisions.length;
  if (count > required) count = required;
  const rawRemaining = Number(approval && approval.approvalsRemaining);
  const state = upperCode(approval && approval.state);
  const remaining = Number.isFinite(rawRemaining)
    ? Math.max(0, Math.trunc(rawRemaining))
    : state === "PENDING"
      ? Math.max(0, required - count)
      : 0;
  return { required, count, remaining, decisions };
}

export function approvalEffectiveState(approval, now = Date.now()) {
  const state = upperCode(approval && approval.state) || "UNKNOWN";
  if (state !== "PENDING") return state;
  const deadline = approvalDeadlineMs(approval, now);
  if (deadline && deadline <= now) return "EXPIRED";
  return "PENDING";
}

export function approvalGovernance(
  approval,
  { task = null, actor = "", now = Date.now() } = {}
) {
  if (!isPlainObject(approval)) return null;
  const quorum = approvalQuorum(approval);
  const currentActor = singleLine(actor, 128);
  const creator = task && typeof task.creator === "string" ? task.creator.trim() : "";
  const makerChecker = Boolean(
    task &&
      ((isPlainObject(task.approvalPolicy) &&
        task.approvalPolicy.makerChecker === true) ||
        task.makerCheckerRequired === true)
  );
  const effectiveState = approvalEffectiveState(approval, now);
  const deadlineMs = approvalDeadlineMs(approval, now);
  const remainingSeconds =
    deadlineMs > 0 ? Math.max(0, Math.floor((deadlineMs - now) / 1000)) : 0;
  const statePending = effectiveState === "PENDING";
  const executable = statePending && approval.executable === true;
  const selfApproval =
    statePending && makerChecker && Boolean(creator) && currentActor === creator;
  const actorAlreadyDecided =
    statePending &&
    Boolean(currentActor) &&
    quorum.decisions.some((decision) => decision.actor === currentActor);
  const choices = (Array.isArray(approval.choices) ? approval.choices : [])
    .map((choice) => upperCode(choice, 32))
    .filter(Boolean);
  let denialCode = "";
  if (!statePending) denialCode = effectiveState;
  else if (!executable) denialCode = "NOT_EXECUTABLE";
  else if (selfApproval) denialCode = "SELF_APPROVAL_FORBIDDEN";
  else if (actorAlreadyDecided) denialCode = "APPROVAL_ALREADY_DECIDED";
  const canDecide =
    statePending &&
    executable &&
    !selfApproval &&
    !actorAlreadyDecided &&
    choices.length > 0;
  return {
    approvalId: singleLine(approval.approvalId, 128),
    taskId: singleLine(approval.taskId, 128),
    kind: upperCode(approval.kind, 64),
    state: upperCode(approval.state, 32),
    effectiveState,
    approvalRev: singleLine(approval.approvalRev, 32),
    taskRev: singleLine(approval.taskRev, 32),
    boundDigest: singleLine(approval.boundDigest, 512),
    executable,
    selfApproval,
    actorAlreadyDecided,
    canDecide,
    denialCode,
    makerChecker,
    creator,
    actor: currentActor,
    required: quorum.required,
    count: quorum.count,
    remaining: quorum.remaining,
    decisions: quorum.decisions,
    choices,
    deadlineMs,
    remainingSeconds,
  };
}

export function isServerChoice(approval, choice) {
  const wanted = upperCode(choice, 32);
  if (!wanted || !isPlainObject(approval)) return false;
  return (Array.isArray(approval.choices) ? approval.choices : []).some(
    (item) => upperCode(item, 32) === wanted
  );
}

/**
 * Decision POST body parity: exactly 4 fields when the reason is empty/absent;
 * 5 fields ({...4, reason}) when a normalized non-empty reason is supplied.
 * Stage 15 / 5B: a non-empty annotations[] adds the pinned `annotations` field
 * (validated/mapped by the caller); empty/absent keeps the old 4/5-field body
 * byte-for-byte. Over-limit reasons return null (never truncate).
 */
export function decisionRequestBody(approval, choice, reason = "", annotations = null) {
  if (!isPlainObject(approval)) return null;
  const wanted = upperCode(choice, 32);
  if (!wanted || !isServerChoice(approval, wanted)) return null;
  const base = {
    choice: wanted,
    expectedTaskRev: singleLine(approval.taskRev, 32),
    expectedApprovalRev: singleLine(approval.approvalRev, 32),
    boundDigest: singleLine(approval.boundDigest, 512),
  };
  const normalized = normalizeDecisionReason(reason);
  if (normalized.tooLong) return null;
  const list = Array.isArray(annotations) ? annotations.filter((item) => isPlainObject(item)) : [];
  const body = { ...base };
  if (normalized.text) body.reason = normalized.text;
  if (list.length) body.annotations = list;
  return body;
}

/** Decision idempotency key parity with the legacy approval card. */
export function decisionIdempotencyKey(approval, choice) {
  if (!isPlainObject(approval)) return "";
  const wanted = upperCode(choice, 32);
  if (!wanted) return "";
  return `ui-decision:${singleLine(approval.approvalId, 128)}:${wanted}:${singleLine(
    approval.approvalRev,
    32
  )}:${singleLine(approval.taskRev, 32)}`;
}

export function holdRequestBody(task, reason = "") {
  if (!isPlainObject(task)) return null;
  const cleaned = singleLine(reason, 200);
  return {
    expectedTaskRev: singleLine(task.rev, 32),
    reason: cleaned || "manual policy hold",
  };
}

export function holdIdempotencyKey(task) {
  if (!isPlainObject(task)) return "";
  return `ui-hold:${singleLine(task.taskId, 128)}:${singleLine(task.rev, 32)}`;
}

/**
 * P5 Hold is only legal from RUNNING -> HOLDING on the coordinator. The native
 * workbench gates the Hold legend/note/form/button on this eligibility so it
 * never offers an action the server will reject for phase reasons.
 */
export function holdEligibility(task) {
  const phase = isPlainObject(task) ? upperCode(task.phase, 32) : "";
  const available = phase === "RUNNING";
  return {
    available,
    phase: phase || "UNKNOWN",
    code: available ? "" : "HOLD_REQUIRES_RUNNING",
  };
}

/* Error mapping (localized keys; server message kept bounded) ------------ */

function errorParts(error) {
  const status = Number(error && error.status);
  const code = upperCode((error && error.code) || "", 64);
  let message = singleLine((error && error.message) || "request failed", 240);
  // The localized error templates already carry the code/status; strip a
  // leading transport prefix like "HTTP 409 (APPROVAL_FINAL): " to avoid
  // rendering "conflict (CODE): HTTP 409 (CODE): ..." twice.
  message = message.replace(/^HTTP \d{3}(?: \([A-Za-z0-9_]+\))?:\s*/i, "");
  return { status: Number.isFinite(status) ? status : 0, code, message };
}

export function mapDecisionError(error) {
  const { status, code, message } = errorParts(error);
  const params = { message };
  if (
    code === "SELF_APPROVAL_FORBIDDEN" ||
    (status === 403 && /self-approv|creator cannot decide|another approver/i.test(message))
  ) {
    return { code: code || "SELF_APPROVAL_FORBIDDEN", key: "wbErrorSelfApproval", params, refresh: true };
  }
  if (code === "APPROVER_NOT_AUTHORIZED") {
    return { code, key: "wbErrorApproverNotAuthorized", params: { ...params, code }, refresh: true };
  }
  if (code === "FORBIDDEN" || status === 403) {
    const resolved = code || "FORBIDDEN";
    return { code: resolved, key: "wbErrorForbidden", params: { ...params, code: resolved }, refresh: true };
  }
  if (
    code === "APPROVAL_ALREADY_DECIDED" ||
    (status === 409 && /already recorded a decision/i.test(message))
  ) {
    const resolved = code || "APPROVAL_ALREADY_DECIDED";
    return { code: resolved, key: "wbErrorAlreadyDecided", params: { ...params, code: resolved }, refresh: true };
  }
  if (
    status === 409 ||
    status === 412 ||
    ["REV_CONFLICT", "APPROVAL_STALE", "BOUND_DIGEST_MISMATCH", "APPROVAL_FINAL", "EXPIRED", "PRECONDITION_FAILED"].includes(code) ||
    /CONFLICT|STALE/.test(code)
  ) {
    const resolved = code || "CONFLICT";
    return { code: resolved, key: "wbErrorConflict", params: { ...params, code: resolved }, refresh: true };
  }
  if (status === 404 || code === "NOT_FOUND") {
    const resolved = code || "NOT_FOUND";
    return { code: resolved, key: "wbErrorNotFound", params: { ...params, code: resolved }, refresh: true };
  }
  if (code === "INVALID_REQUEST" || status === 400) {
    const resolved = code || "INVALID_REQUEST";
    return { code: resolved, key: "wbErrorInvalidRequest", params: { ...params, code: resolved }, refresh: false };
  }
  if (code === "UNAUTHENTICATED" || status === 401) {
    const resolved = code || "UNAUTHENTICATED";
    return { code: resolved, key: "wbErrorUnauthenticated", params: { ...params, code: resolved }, refresh: false };
  }
  // Stage 7B: 422 VALIDATION_ERROR (e.g. reason >2000/non-string) shows the
  // server message; nothing is recorded and no refresh is needed.
  if (status === 422 || code === "VALIDATION_ERROR") {
    const resolved = code || "VALIDATION_ERROR";
    return { code: resolved, key: "wbErrorValidation", params: { ...params, code: resolved }, refresh: false };
  }
  if (!status && !code) {
    return { code: "", key: "wbErrorNetwork", params, refresh: false };
  }
  return { code, key: "wbErrorGeneric", params: { ...params, code }, refresh: false };
}

export function mapHoldError(error) {
  const { status, code, message } = errorParts(error);
  const params = { message, code };
  if (code === "INVALID_TASK_STATE") {
    return { code, key: "wbHoldErrorInvalidState", params: { ...params, code }, refresh: true };
  }
  if (status === 409 || status === 412 || ["REV_CONFLICT", "PRECONDITION_FAILED"].includes(code)) {
    const resolved = code || "REV_CONFLICT";
    return { code: resolved, key: "wbHoldErrorConflict", params: { ...params, code: resolved }, refresh: true };
  }
  if (code === "FORBIDDEN" || code === "APPROVER_NOT_AUTHORIZED" || status === 403) {
    const resolved = code || "FORBIDDEN";
    return { code: resolved, key: "wbHoldErrorForbidden", params: { ...params, code: resolved }, refresh: true };
  }
  if (status === 404 || code === "NOT_FOUND") {
    const resolved = code || "NOT_FOUND";
    return { code: resolved, key: "wbHoldErrorNotFound", params: { ...params, code: resolved }, refresh: true };
  }
  if (status === 400 || code === "INVALID_REQUEST") {
    const resolved = code || "INVALID_REQUEST";
    return { code: resolved, key: "wbHoldErrorInvalidRequest", params: { ...params, code: resolved }, refresh: false };
  }
  if (status === 401 || code === "UNAUTHENTICATED") {
    const resolved = code || "UNAUTHENTICATED";
    return { code: resolved, key: "wbHoldErrorUnauthenticated", params: { ...params, code: resolved }, refresh: false };
  }
  return { code, key: "wbHoldErrorGeneric", params, refresh: false };
}
