/*
 * Stage 3B P6 run-takeover model (same-node or cross-node): progress
 * normalization, eligibility/targets, request body/idempotency keys, error
 * mapping, progress node and the Stage 21 FAILED -> BLOCKED guidance.
 *
 * Pure (no DOM/network/storage); moved verbatim from stage3b.js.
 */

import {
  isPlainObject,
  normalizeMultilineText,
} from "../goal.js";
import {
  TAKEOVER_MAX_REASON,
  TAKEOVER_PHASES,
  TAKEOVER_PROGRESS_STATES,
} from "./constants.js";
import {
  controlBusy,
  latestAnyControl,
  taskEpoch,
} from "./controls.js";
import {
  hashText,
  text,
  upper,
} from "./utils.js";

/* ------------------------------------------------------------------- P6 */

export function takeoverSourceNodeId(task) {
  if (!task) return "";
  if (typeof task.currentRunNodeId === "string" && task.currentRunNodeId) return task.currentRunNodeId;
  if (!task.currentRunId && isPlainObject(task.latestTakeover) && typeof task.latestTakeover.sourceNodeId === "string") {
    return task.latestTakeover.sourceNodeId;
  }
  return "";
}

export function normalizeTakeoverProgress(raw) {
  if (raw === null || raw === undefined) return { status: "none", preview: null, warnings: [] };
  if (!isPlainObject(raw)) return { status: "malformed", reason: "takeover progress is not an object", warnings: [] };
  const warnings = [];
  const stateRaw = typeof raw.state === "string" ? raw.state.trim() : "";
  const state = upper(stateRaw, 64) || "UNKNOWN";
  if (stateRaw && !TAKEOVER_PROGRESS_STATES.has(state)) {
    warnings.push({ key: "wbTakeoverWarnUnknownState", params: { state: stateRaw } });
  }
  let bundleSize = null;
  if (typeof raw.bundleSize === "number" && Number.isFinite(raw.bundleSize) && raw.bundleSize >= 0) {
    bundleSize = Math.floor(raw.bundleSize);
  } else if (raw.bundleSize !== null && raw.bundleSize !== undefined) {
    warnings.push({ key: "wbTakeoverWarnBundleSize", params: {} });
  }
  const field = (key, max = 256) => text(raw[key], max);
  const preview = {
    takeoverId: field("takeoverId", 128),
    state,
    stateKnown: TAKEOVER_PROGRESS_STATES.has(state),
    sourceNodeId: field("sourceNodeId", 128),
    targetNodeId: field("targetNodeId", 128),
    fromRunId: field("fromRunId", 128),
    fromEpoch: field("fromEpoch", 32),
    fromGoalVersion: field("fromGoalVersion", 32),
    exportCommandId: field("exportCommandId", 128),
    startCommandId: field("startCommandId", 128),
    toRunId: field("toRunId", 128),
    bundleDigest: field("bundleDigest", 128),
    bundleSize,
    bundleSizeText: bundleSize === null ? "" : `${bundleSize} bytes`,
    error: field("error", 512),
    reason: text(raw.reason, 512),
    createdAt: field("createdAt", 64),
    updatedAt: field("updatedAt", 64),
  };
  return { status: "ok", preview, warnings };
}

export function takeoverEligibility(task, { controlRequestBusy = false, takeoverRequestInFlight = false, trackedPending = false } = {}) {
  const phase = upper(task && task.phase, 32) || "UNKNOWN";
  const safePhase = Boolean(task && TAKEOVER_PHASES.has(phase));
  const epoch = task ? taskEpoch(task) : "";
  const hasRun = Boolean(task && task.currentRunId && epoch);
  const anyControl = latestAnyControl(task);
  const anyBusy = controlBusy(anyControl);
  const latestRaw = task && task.latestTakeover !== undefined && task.latestTakeover !== null ? task.latestTakeover : null;
  const normalized = latestRaw !== null ? normalizeTakeoverProgress(latestRaw) : null;
  const progressState = normalized ? normalized.preview ? normalized.preview.state : "UNKNOWN" : "";
  const takeoverInProgress =
    progressState === "EXPORT_PENDING" ||
    progressState === "READY" ||
    (progressState === "CLAIMED" && !task.currentRunId);
  const visible = Boolean(safePhase || trackedPending || latestRaw !== null);
  let denial = "";
  if (!safePhase) denial = "PHASE_NOT_ALLOWED";
  else if (!hasRun) denial = "NO_ACTIVE_RUN";
  else if (!epoch) denial = "NO_EPOCH";
  else if (anyBusy) denial = "CONTROL_BUSY";
  else if (controlRequestBusy) denial = "CONTROL_IN_FLIGHT";
  else if (takeoverRequestInFlight) denial = "TAKEOVER_IN_FLIGHT";
  else if (trackedPending) denial = "TAKEOVER_PENDING";
  else if (takeoverInProgress) denial = "TAKEOVER_IN_PROGRESS";
  return {
    phase,
    safePhase,
    runId: task && task.currentRunId ? String(task.currentRunId) : "",
    epoch,
    hasRun,
    anyControl,
    anyBusy,
    controlRequestBusy,
    takeoverRequestInFlight,
    trackedPending,
    latestRaw,
    normalized,
    progressState,
    takeoverInProgress,
    visible,
    available: denial === "",
    denial,
    sourceNodeId: takeoverSourceNodeId(task),
  };
}

export function takeoverNodesFor(task, nodes = [], projectNodesLoaded = true) {
  const source = takeoverSourceNodeId(task);
  const otherNodes = (Array.isArray(nodes) ? nodes : [])
    .filter((node) => isPlainObject(node) && typeof node.nodeId === "string" && node.nodeId && node.nodeId !== source)
    .map((node) => ({
      nodeId: text(node.nodeId, 128),
      capabilityRef: text(node.capabilityRef, 128),
      lastSeen: text(node.lastSeen, 64) || "—",
      online: node.online === true ? true : node.online === false ? false : null,
      selectable: node.online !== false,
    }));
  return { sourceNodeId: source, otherNodes, hasOtherNodes: otherNodes.length > 0, projectNodesLoaded };
}

export function validateTakeoverReason(raw) {
  const reason = normalizeMultilineText(String(raw || "")).trim();
  if (!reason) return { reason, error: "EMPTY" };
  if (reason.includes("\u0000")) return { reason, error: "NUL" };
  if (reason.length > TAKEOVER_MAX_REASON) return { reason, error: "TOO_LONG" };
  return { reason, error: "" };
}

export function takeoverBody(task, reason, targetNodeId = "") {
  if (!task) return { body: null, error: "NO_TASK" };
  const validation = validateTakeoverReason(reason);
  if (validation.error) return { body: null, error: validation.error };
  const epoch = taskEpoch(task);
  if (!task.currentRunId || !epoch) return { body: null, error: "NO_ACTIVE_RUN" };
  const body = {
    expectedTaskRev: text(task.rev, 32),
    runId: String(task.currentRunId),
    epoch,
    reason: validation.reason,
  };
  const target = text(targetNodeId, 128);
  if (target) body.targetNodeId = target;
  return { body, error: "" };
}

export function prepareTakeoverAttempt(previous, task, reason, targetNodeId, serial = 0) {
  const expectedTaskRev = text(task.rev, 32);
  const runId = task.currentRunId ? String(task.currentRunId) : "";
  const epoch = taskEpoch(task);
  const target = text(targetNodeId, 128);
  const reasonText = normalizeMultilineText(String(reason || "")).trim();
  const signature = [task.taskId, expectedTaskRev, runId, epoch, target, reasonText].join("|");
  if (previous && previous.signature === signature && !previous.accepted) {
    return { attempt: { ...previous }, serial };
  }
  const nextSerial = (Number(serial) || 0) + 1;
  const targetSegment = target ? `:${target}` : "";
  return {
    attempt: {
      signature,
      serial: nextSerial,
      accepted: false,
      taskId: task.taskId,
      targetNodeId: target,
      key: `ui-takeover:${task.taskId}:${expectedTaskRev}:${runId}:${epoch}${targetSegment}:${reasonText.length}:${hashText(reasonText)}:${nextSerial}`,
    },
    serial: nextSerial,
  };
}

export function takeoverErrorInfo(error) {
  const status = Number(error && error.status) || 0;
  const code = upper((error && error.code) || "", 64);
  let message = text((error && error.message) || "request failed", 240);
  message = message.replace(/^HTTP \d{3}(?: \([A-Za-z0-9_]+\))?:\s*/i, "");
  const refreshCodes = new Set([
    "REV_CONFLICT",
    "RUN_CONFLICT",
    "EPOCH_STALE",
    "INVALID_TASK_STATE",
    "TARGET_NODE_UNAVAILABLE",
    "KEY_REUSED",
    "NO_ACTIVE_RUN",
    "NO_NODE_TARGET",
  ]);
  const keys = {
    REV_CONFLICT: "wbTakeoverErrorConflict",
    RUN_CONFLICT: "wbTakeoverErrorRun",
    EPOCH_STALE: "wbTakeoverErrorEpoch",
    INVALID_TASK_STATE: "wbTakeoverErrorState",
    TARGET_NODE_UNAVAILABLE: "wbTakeoverErrorTarget",
    KEY_REUSED: "wbTakeoverErrorKey",
    FORBIDDEN: "wbTakeoverErrorForbidden",
    UNAUTHENTICATED: "wbTakeoverErrorUnauth",
    NODE_FORBIDDEN: "wbTakeoverErrorNodeForbidden",
    NO_ACTIVE_RUN: "wbTakeoverErrorNoRun",
    NO_NODE_TARGET: "wbTakeoverErrorNoTarget",
  };
  const conflictStatus = status === 409 || status === 412;
  const resolvedCode = code || (conflictStatus ? "REV_CONFLICT" : "");
  const key = keys[code] || (conflictStatus ? "wbTakeoverErrorConflict" : !status && !code ? "wbTakeoverErrorNetwork" : "wbTakeoverErrorGeneric");
  return {
    code: resolvedCode,
    key,
    params: { message, code: resolvedCode },
    refresh: refreshCodes.has(code) || conflictStatus,
    refreshNodes: code === "TARGET_NODE_UNAVAILABLE",
    resetAttempt: Boolean(error && error.status),
  };
}

export function takeoverProgressNode(runId, epoch, goalVersion, targetNodeId) {
  if (!targetNodeId) {
    return {
      state: "QUEUED",
      crossNode: false,
      targetNodeId: targetNodeId || "",
      taskRev: "",
      goalVersion: text(goalVersion, 32),
      fromRunId: text(runId, 128),
      fromEpoch: text(epoch, 32),
    };
  }
  return {
    state: "EXPORT_PENDING",
    crossNode: true,
    targetNodeId: text(targetNodeId, 128),
    taskRev: "",
    goalVersion: text(goalVersion, 32),
    fromRunId: text(runId, 128),
    fromEpoch: text(epoch, 32),
  };
}

/* -------------------- Stage 21: takeover FAILED → BLOCKED guidance ------ */

export const TAKEOVER_GUIDANCE_ERROR_MAX = 240;
export const TAKEOVER_GUIDANCE_REASON_MAX = 200;

function guidancePublicText(value, max) {
  let textValue = String(value === null || value === undefined ? "" : value)
    .replace(/\r\n?/g, " ")
    .replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  // Guidance is rendered/copied publicly: redact obvious credential-shaped
  // fragments from operator/error text (defense in depth; never add secrets).
  textValue = textValue
    .replace(/\b(Bearer)\s+[A-Za-z0-9._~+/=-]+/gi, "$1 [redacted]")
    .replace(/\b(token|secret|password|authorization|api[_-]?key)\b(\s*[:=]\s*)[^\s,;]+/gi, "$1$2[redacted]");
  const truncated = textValue.length > max;
  return { text: truncated ? textValue.slice(0, max).trimEnd() : textValue, truncated };
}

/**
 * Stage 21 UI-only guidance: only when task.phase === BLOCKED AND the latest
 * takeover is FAILED. Returns bounded, redacted display data or null. It never
 * represents a recovery operation (no retry/cancel exists) and never changes
 * state.
 */
export function takeoverBlockedGuidance(task = {}) {
  if (!isPlainObject(task)) return null;
  if (upper(task.phase, 32) !== "BLOCKED") return null;
  if (!isPlainObject(task.latestTakeover)) return null;
  const norm = normalizeTakeoverProgress(task.latestTakeover);
  if (norm.status !== "ok" || !norm.preview || norm.preview.state !== "FAILED") return null;
  const p = norm.preview;
  const error = guidancePublicText(p.error || p.reason || "", TAKEOVER_GUIDANCE_ERROR_MAX);
  const reason = guidancePublicText(p.reason || "", TAKEOVER_GUIDANCE_REASON_MAX);
  return {
    taskId: text(task.taskId, 128),
    takeoverId: text(p.takeoverId, 128),
    sourceNodeId: text(p.sourceNodeId, 128),
    targetNodeId: text(p.targetNodeId, 128),
    error: error.text,
    errorTruncated: error.truncated,
    reason: reason.text,
    reasonTruncated: reason.truncated,
    bundleSize: Number.isInteger(p.bundleSize) && p.bundleSize >= 0 ? p.bundleSize : null,
    state: "FAILED",
    phase: "BLOCKED",
  };
}
