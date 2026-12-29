/*
 * Stage 3B P4 task-control and soft-steer model: run epochs, latest control
 * projection, eligibility/retry gating, request bodies/idempotency keys,
 * receipts and error mapping.
 *
 * Pure (no DOM/network/storage); moved verbatim from stage3b.js.
 */

import {
  isPlainObject,
  normalizeMultilineText,
} from "../goal.js";
import {
  CONTROL_ACTIVE_STATUSES,
  CONTROL_DEGRADED_STATUSES,
  CONTROL_REPLAN_PHASES,
  CONTROL_REASONS,
  CONTROL_STOP_PHASES,
  HARD_CONTROL_KINDS,
  STEER_KIND,
  STEER_MAX_LENGTH,
  STEER_PHASES,
  STEER_REASON,
} from "./constants.js";
import {
  clone,
  hashText,
  text,
  upper,
} from "./utils.js";

/* --------------------------------------------------------------- P4/steer */

export function taskEpoch(task) {
  if (!task || !task.currentRunId) return "";
  if (typeof task.currentRunEpoch === "string" && task.currentRunEpoch.trim()) return task.currentRunEpoch.trim();
  if (task.currentRunEpoch !== null && task.currentRunEpoch !== undefined && String(task.currentRunEpoch).trim()) {
    return String(task.currentRunEpoch).trim();
  }
  for (const approval of Array.isArray(task.approvals) ? task.approvals : []) {
    const facts = approval && approval.boundFacts;
    if (facts && facts.runId === task.currentRunId && facts.epoch !== null && facts.epoch !== undefined && String(facts.epoch).trim()) {
      return String(facts.epoch).trim();
    }
  }
  return "";
}

export function latestHardControl(task) {
  if (!task) return null;
  let control = null;
  if (isPlainObject(task.latestControlCommand) && upper(task.latestControlCommand.kind) !== STEER_KIND) {
    control = task.latestControlCommand;
  }
  if (!control && isPlainObject(task.latestHardControlCommand)) control = task.latestHardControlCommand;
  if (!control && isPlainObject(task.latestStopControlCommand)) control = task.latestStopControlCommand;
  return control;
}

export function latestSteerControl(task) {
  if (!task) return null;
  if (isPlainObject(task.latestSteerCommand)) return task.latestSteerCommand;
  if (isPlainObject(task.latestSteerControlCommand)) return task.latestSteerControlCommand;
  if (isPlainObject(task.latestControlCommand) && upper(task.latestControlCommand.kind) === STEER_KIND) {
    return task.latestControlCommand;
  }
  return null;
}

export function latestAnyControl(task) {
  const hard = latestHardControl(task);
  const steer = latestSteerControl(task);
  if (!hard) return steer;
  if (!steer) return hard;
  const hardAt = String(hard.updatedAt || hard.createdAt || "");
  const steerAt = String(steer.updatedAt || steer.createdAt || "");
  return steerAt > hardAt ? steer : hard;
}

export function controlBusy(control) {
  return control && CONTROL_ACTIVE_STATUSES.has(upper(control.status)) ? control : null;
}

export function controlEligibility(task, kind) {
  const safeKind = upper(kind, 32);
  const phase = upper(task && task.phase, 32) || "UNKNOWN";
  const runId = task && task.currentRunId ? String(task.currentRunId) : "";
  const epoch = taskEpoch(task);
  const hard = latestHardControl(task);
  const busy = controlBusy(hard);
  let denial = "";
  if (!HARD_CONTROL_KINDS.has(safeKind)) denial = "INVALID_KIND";
  else if (!runId) denial = "NO_ACTIVE_RUN";
  else if (!epoch) denial = "NO_EPOCH";
  else if (safeKind === "REQUEST_REPLAN") {
    if (!CONTROL_REPLAN_PHASES.has(phase)) denial = "PHASE_NOT_ALLOWED";
  } else if (!CONTROL_STOP_PHASES.has(phase)) denial = "PHASE_NOT_ALLOWED";
  if (!denial && busy) denial = "BUSY";
  if (!denial && phase === "STOPPING" && (safeKind === "REQUEST_STOP" || safeKind === "CANCEL_RUN")) {
    // Normal stop/cancel is only for running phases; degraded STOPPING uses retry.
    denial = "RETRY_REQUIRED";
  }
  return {
    kind: safeKind,
    phase,
    runId,
    epoch,
    eligible: denial === "",
    denial,
    busy,
    retryable: retryableStopping(task),
  };
}

export function retryableStopping(task) {
  if (!task || upper(task.phase) !== "STOPPING") return null;
  if (!task.currentRunId) return null;
  const epoch = taskEpoch(task);
  if (!epoch) return null;
  const control = latestHardControl(task);
  if (controlBusy(control)) return null;
  if (control && !CONTROL_DEGRADED_STATUSES.has(upper(control.status))) return null;
  return { control: control || null, epoch, runId: String(task.currentRunId) };
}

export function retryReason(kind, control) {
  const action = upper(kind) === "CANCEL_RUN" ? "cancel run" : "request stop";
  const status = control && control.status ? ` after ${upper(control.status, 32)}` : "";
  return `web client: retry ${action}${status}`;
}

export function controlIdempotencyKey(taskId, kind, expectedTaskRev, runId, epoch) {
  return `ui-control:${taskId}:${kind}:${expectedTaskRev}:${runId}:${epoch}`;
}

export function retryIdempotencyKey(taskId, kind, expectedTaskRev, runId, epoch, control) {
  const token = control && control.commandId ? control.commandId : "none";
  return `ui-control-retry:${taskId}:${kind}:${expectedTaskRev}:${runId}:${epoch}:${token}`;
}

export function controlSubmitSpec(task, kind, reason = "", { retry = false } = {}) {
  if (!task) return { body: null, key: "", reason: "", error: "NO_TASK" };
  const safeKind = upper(kind, 32);
  if (retry) {
    const ctx = retryableStopping(task);
    if (!ctx || safeKind === "REQUEST_REPLAN") {
      return { body: null, key: "", reason: "", error: "NOT_RETRYABLE" };
    }
    const expectedTaskRev = text(task.rev, 32);
    const resolvedReason = normalizeMultilineText(String(reason || "")).trim() || retryReason(safeKind, ctx.control);
    return {
      body: {
        expectedTaskRev,
        runId: ctx.runId,
        epoch: ctx.epoch,
        kind: safeKind,
        reason: resolvedReason,
      },
      key: retryIdempotencyKey(
        String(task.taskId || ""),
        safeKind,
        expectedTaskRev,
        ctx.runId,
        ctx.epoch,
        ctx.control
      ),
      reason: resolvedReason,
      error: "",
    };
  }
  const elig = controlEligibility(task, safeKind);
  if (!elig.eligible) return { body: null, key: "", reason: "", error: elig.denial };
  const expectedTaskRev = text(task.rev, 32);
  const resolvedReason =
    normalizeMultilineText(String(reason || "")).trim() || CONTROL_REASONS[safeKind] || "";
  if (resolvedReason.includes("\u0000")) return { body: null, key: "", reason: "", error: "REASON_CONTROL_CHARS" };
  return {
    body: {
      expectedTaskRev,
      runId: elig.runId,
      epoch: elig.epoch,
      kind: safeKind,
      reason: resolvedReason,
    },
    key: controlIdempotencyKey(String(task.taskId || ""), safeKind, expectedTaskRev, elig.runId, elig.epoch),
    reason: resolvedReason,
    error: "",
  };
}

export function controlErrorInfo(error) {
  const status = Number(error && error.status) || 0;
  const code = upper((error && error.code) || "", 64);
  let message = text((error && error.message) || "request failed", 240);
  message = message.replace(/^HTTP \d{3}(?: \([A-Za-z0-9_]+\))?:\s*/i, "");
  const refreshCodes = new Set([
    "REV_CONFLICT",
    "INVALID_TASK_STATE",
    "CONTROL_IN_PROGRESS",
    "CONTROL_NOT_RETRYABLE",
    "NO_ACTIVE_RUN",
    "RUN_CONFLICT",
    "EPOCH_STALE",
    "KEY_REUSED",
  ]);
  const keys = {
    REV_CONFLICT: "wbControlErrorConflict",
    INVALID_TASK_STATE: "wbControlErrorState",
    CONTROL_IN_PROGRESS: "wbControlErrorInProgress",
    CONTROL_NOT_RETRYABLE: "wbControlErrorNotRetryable",
    NO_ACTIVE_RUN: "wbControlErrorNoRun",
    RUN_CONFLICT: "wbControlErrorRun",
    EPOCH_STALE: "wbControlErrorEpoch",
    KEY_REUSED: "wbControlErrorKey",
    FORBIDDEN: "wbControlErrorForbidden",
    UNAUTHENTICATED: "wbControlErrorUnauth",
  };
  const conflictStatus = status === 409 || status === 412;
  const resolvedCode = code || (conflictStatus ? "REV_CONFLICT" : "");
  const key = keys[code] || (conflictStatus ? "wbControlErrorConflict" : status && status >= 500 ? "wbControlErrorGeneric" : !status && !code ? "wbControlErrorNetwork" : "wbControlErrorGeneric");
  return { code: resolvedCode, key, params: { message, code: resolvedCode }, refresh: refreshCodes.has(code) || conflictStatus };
}

export function controlReceipt(task) {
  const control = latestHardControl(task);
  if (!control) return null;
  const kind = upper(control.kind, 32);
  const status = upper(control.status, 32) || "UNKNOWN";
  return {
    commandId: text(control.commandId, 128),
    kind,
    status,
    expectedPhase: upper(control.expectedPhase, 32),
    reason: text(control.reason, 240),
    createdAt: text(control.createdAt, 64),
    updatedAt: text(control.updatedAt, 64),
    nativeReceipt: isPlainObject(control.nativeReceipt) ? clone(control.nativeReceipt) : null,
    degraded: CONTROL_DEGRADED_STATUSES.has(status),
    active: CONTROL_ACTIVE_STATUSES.has(status),
  };
}

export function normalizeSteerInstruction(raw) {
  const instruction = normalizeMultilineText(String(raw || ""));
  if (!instruction.trim()) return { instruction: "", error: "EMPTY" };
  if (instruction.includes("\u0000")) return { instruction, error: "NUL" };
  if (instruction.trim().length > STEER_MAX_LENGTH) return { instruction: instruction.trim(), error: "TOO_LONG" };
  return { instruction: instruction.trim(), error: "" };
}

export function steerEligibility(task) {
  const phase = upper(task && task.phase, 32) || "UNKNOWN";
  const runId = task && task.currentRunId ? String(task.currentRunId) : "";
  const epoch = taskEpoch(task);
  const hard = latestHardControl(task);
  const hardBusy = controlBusy(hard);
  const steer = latestSteerControl(task);
  const steerBusy = controlBusy(steer);
  let denial = "";
  if (!STEER_PHASES.has(phase)) denial = "PHASE_NOT_ALLOWED";
  else if (!runId) denial = "NO_ACTIVE_RUN";
  else if (!epoch) denial = "NO_EPOCH";
  else if (hardBusy) denial = "HARD_BUSY";
  else if (steerBusy) denial = "STEER_BUSY";
  return {
    phase,
    runId,
    epoch,
    eligible: denial === "",
    denial,
    hardBusy,
    steerBusy,
    steer,
  };
}

export function steerBody(task, instruction) {
  const validation = normalizeSteerInstruction(instruction);
  if (validation.error || !task) return { body: null, error: validation.error || "NO_TASK" };
  const elig = steerEligibility(task);
  if (!elig.eligible) return { body: null, error: elig.denial };
  return {
    body: {
      expectedTaskRev: text(task.rev, 32),
      runId: elig.runId,
      epoch: elig.epoch,
      kind: STEER_KIND,
      instruction: validation.instruction,
      reason: STEER_REASON,
    },
    error: "",
  };
}

/**
 * Legacy prepareSteerAttempt parity. `previous` is the previous attempt object
 * (with signature/accepted/serial); `serial` is the last serial counter.
 * Same task/rev/run/epoch/instruction attempt is reused until accepted.
 */
export function prepareSteerAttempt(previous, task, instruction, serial = 0) {
  const safeInstruction = normalizeMultilineText(String(instruction || "")).trim();
  const epoch = taskEpoch(task);
  const signature = [task.taskId, task.rev, task.currentRunId, epoch, safeInstruction].join("|");
  if (previous && previous.signature === signature && !previous.accepted) {
    return { attempt: { ...previous }, serial };
  }
  const nextSerial = (Number(serial) || 0) + 1;
  return {
    attempt: {
      signature,
      serial: nextSerial,
      accepted: false,
      taskId: task.taskId,
      instruction: safeInstruction,
      key: `ui-steer:${task.taskId}:${String(task.rev ?? "")}:${task.currentRunId}:${epoch}:${safeInstruction.length}:${hashText(safeInstruction)}:${nextSerial}`,
    },
    serial: nextSerial,
  };
}

export function steerErrorInfo(error) {
  const status = Number(error && error.status) || 0;
  const code = upper((error && error.code) || "", 64);
  let message = text((error && error.message) || "request failed", 240);
  message = message.replace(/^HTTP \d{3}(?: \([A-Za-z0-9_]+\))?:\s*/i, "");
  const keys = {
    STEER_IN_PROGRESS: "wbSteerErrorInProgress",
    CONTROL_IN_PROGRESS: "wbSteerErrorControlInProgress",
    REV_CONFLICT: "wbSteerErrorConflict",
    FORBIDDEN: "wbSteerErrorForbidden",
    INVALID_TASK_STATE: "wbSteerErrorState",
    KEY_REUSED: "wbSteerErrorKey",
    UNAUTHENTICATED: "wbSteerErrorUnauth",
    RUN_CONFLICT: "wbSteerErrorRun",
    EPOCH_STALE: "wbSteerErrorEpoch",
    NO_ACTIVE_RUN: "wbSteerErrorNoRun",
  };
  const conflictStatus = status === 409 || status === 412;
  const resolvedCode = code || (conflictStatus ? "REV_CONFLICT" : "");
  const refresh = ["STEER_IN_PROGRESS", "CONTROL_IN_PROGRESS", "REV_CONFLICT", "INVALID_TASK_STATE", "KEY_REUSED", "RUN_CONFLICT", "EPOCH_STALE", "NO_ACTIVE_RUN"].includes(code) || conflictStatus;
  const resolvedKey = keys[code] || (conflictStatus ? "wbSteerErrorConflict" : status >= 500 ? "wbSteerErrorGeneric" : !status && !code ? "wbSteerErrorNetwork" : "wbSteerErrorGeneric");
  return { code: resolvedCode, key: resolvedKey, params: { message, code: resolvedCode }, refresh };
}

export function steerReceipt(task) {
  const control = latestSteerControl(task);
  if (!control) return null;
  const receipt = isPlainObject(control.nativeReceipt) ? control.nativeReceipt : null;
  const status = upper(control.status, 32) || "UNKNOWN";
  return {
    commandId: text(control.commandId, 128),
    status,
    reason: text(control.reason, 240),
    instruction: text(control.instruction, 400),
    detail: receipt
      ? [receipt.status ? `receipt ${text(receipt.status, 32)}` : "", receipt.reason ? `reason: ${text(receipt.reason, 160)}` : "", receipt.nativeRef ? `nativeRef: ${text(receipt.nativeRef, 128)}` : ""]
          .filter(Boolean)
          .join("; ")
      : "",
    createdAt: text(control.createdAt, 64),
    updatedAt: text(control.updatedAt, 64),
  };
}
