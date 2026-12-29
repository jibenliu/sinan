/*
 * Stage 3B native workbench pure logic: Goal revision (P3) draft/validation/
 * diff/idempotency, controls (P4), steer, and takeover (P6) parity with the
 * legacy app.js engine. No DOM, no network, no storage; server authoritative.
 */

/*
 * Implementation is split by responsibility into the core/stage3b/ modules
 * (constants, utils, goal, controls, takeover). This facade keeps the public
 * import surface stable for every consumer.
 */

export {
  REVISION_PHASES,
  CONTROL_STOP_PHASES,
  CONTROL_REPLAN_PHASES,
  CONTROL_ACTIVE_STATUSES,
  CONTROL_DEGRADED_STATUSES,
  HARD_CONTROL_KINDS,
  STEER_KIND,
  STEER_PHASES,
  STEER_MAX_LENGTH,
  STEER_REASON,
  TAKEOVER_PHASES,
  TAKEOVER_MAX_REASON,
  TAKEOVER_PROGRESS_STATES,
  GOAL_INSTRUCTION_MAX,
  GOAL_MAX_REFS,
  GOAL_MAX_CLAUSES,
  CONTROL_REASONS,
} from "./stage3b/constants.js";

export { hashText } from "./stage3b/utils.js";

export {
  goalRevisionEligibility,
  correctionRevisionContext,
  suggestedRevisionReason,
  editableGoalFromTask,
  goalSummary,
  normalizeSourceRef,
  sourceRefKey,
  sourceRefLabel,
  normalizeGoalDraft,
  newClause,
  clauseKey,
  clauseLabel,
  clauseDiffFields,
  diffGoals,
  validateGoalDraft,
  goalRequestBody,
  goalIdempotencyKey,
  goalSubmitSpec,
  buildCompilerRequest,
  goalErrorInfo,
  goalDraftSignature,
} from "./stage3b/goal.js";

export {
  taskEpoch,
  latestHardControl,
  latestSteerControl,
  latestAnyControl,
  controlBusy,
  controlEligibility,
  retryableStopping,
  retryReason,
  controlIdempotencyKey,
  retryIdempotencyKey,
  controlSubmitSpec,
  controlErrorInfo,
  controlReceipt,
  normalizeSteerInstruction,
  steerEligibility,
  steerBody,
  prepareSteerAttempt,
  steerErrorInfo,
  steerReceipt,
} from "./stage3b/controls.js";

export {
  takeoverSourceNodeId,
  normalizeTakeoverProgress,
  takeoverEligibility,
  takeoverNodesFor,
  validateTakeoverReason,
  takeoverBody,
  prepareTakeoverAttempt,
  takeoverErrorInfo,
  takeoverProgressNode,
  TAKEOVER_GUIDANCE_ERROR_MAX,
  TAKEOVER_GUIDANCE_REASON_MAX,
  takeoverBlockedGuidance,
} from "./stage3b/takeover.js";
