/*
 * Stage 3B pure constants: P3 revision phases, P4 control/steer contracts,
 * P6 takeover progress and Goal draft limits.
 *
 * Pure (no DOM/network/storage); moved verbatim from stage3b.js.
 */

export const REVISION_PHASES = new Set(["HOLDING", "WAITING_DECISION"]);
export const CONTROL_STOP_PHASES = new Set([
  "PREPARING",
  "RUNNING",
  "HOLDING",
  "WAITING_DECISION",
  "CORRECTING",
  "VERIFYING",
  "AWAITING_ACCEPTANCE",
  "BLOCKED",
]);
export const CONTROL_REPLAN_PHASES = new Set(["HOLDING", "WAITING_DECISION"]);
export const CONTROL_ACTIVE_STATUSES = new Set(["PENDING", "DELIVERED", "ACCEPTED"]);
export const CONTROL_DEGRADED_STATUSES = new Set(["UNSUPPORTED", "REJECTED", "UNKNOWN", "EXPIRED"]);
export const HARD_CONTROL_KINDS = new Set(["REQUEST_STOP", "CANCEL_RUN", "REQUEST_REPLAN"]);
export const STEER_KIND = "STEER_RUN";
export const STEER_PHASES = new Set(["PREPARING", "CORRECTING", "RUNNING"]);
export const STEER_MAX_LENGTH = 4000;
export const STEER_REASON = "web client: steer active turn";
export const TAKEOVER_PHASES = new Set(["HOLDING", "WAITING_DECISION", "AWAITING_ACCEPTANCE"]);
export const TAKEOVER_MAX_REASON = 1000;
export const TAKEOVER_PROGRESS_STATES = new Set(["EXPORT_PENDING", "READY", "CLAIMED", "FAILED"]);
export const GOAL_INSTRUCTION_MAX = 8000;
export const GOAL_MAX_REFS = 32;
export const GOAL_MAX_CLAUSES = 32;

export const CONTROL_REASONS = Object.freeze({
  REQUEST_STOP: "web client: request stop",
  CANCEL_RUN: "web client: cancel run",
  REQUEST_REPLAN: "web client: replan",
});
