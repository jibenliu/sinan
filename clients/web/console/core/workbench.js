/*
 * Stage 3A native task workbench model: approval governance/gating,
 * decision/hold request parity, error mapping, preview normalizer,
 * Q2 activity, Q6 context audit, handoff, and deterministic derived insight.
 *
 * Pure (no DOM/network/storage). Server facts only; no optimistic state, no
 * fabricated activity/context/handoff, no raw manifest/artifact payloads.
 */

/*
 * Implementation is split by responsibility into the core/workbench/ modules
 * (model, decisions, preview, feeds, handoff, insight). This facade keeps the
 * public import surface stable for every consumer.
 */

export {
  APPROVAL_KINDS,
  APPROVAL_STATES,
  APPROVAL_CHOICES,
  TERMINAL_PHASES,
  PREVIEW_MAX_FILES,
  PREVIEW_MAX_DIFF_LINES,
  PREVIEW_MAX_DIFF_CHARS,
  PREVIEW_MAX_TOTAL_DIFF_CHARS,
  HANDOFF_MAX_APPROVALS,
  HANDOFF_MAX_MANIFEST_DIGESTS,
  HANDOFF_MAX_MISSING_ASSERTIONS,
  HANDOFF_MAX_UNRESOLVED_EFFECTS,
  HANDOFF_MAX_REF_CHARS,
  ACTIVITY_LIMIT,
  CONTEXT_LIMIT,
  isPlainObject,
  boundedText,
  singleLine,
  upperCode,
  approvalKindLabelKey,
  approvalStateLabelKey,
  approvalChoiceLabelKey,
} from "./workbench/model.js";

export {
  DECISION_REASON_MAX,
  DECISION_REASON_LONG_CHARS,
  DECISION_REASON_LONG_LINES,
  normalizeDecisionReason,
  isLongDecisionReason,
  DECISION_ANNOTATION_PATH_MAX,
  DECISION_ANNOTATION_BODY_MAX,
  DECISION_ANNOTATION_HUNK_MAX,
  DECISION_ANNOTATION_TOTAL_MAX_BYTES,
  normalizeDecisionAnnotations,
  approvalDeadlineMs,
  approvalQuorum,
  approvalEffectiveState,
  approvalGovernance,
  isServerChoice,
  decisionRequestBody,
  decisionIdempotencyKey,
  holdRequestBody,
  holdIdempotencyKey,
  holdEligibility,
  mapDecisionError,
  mapHoldError,
} from "./workbench/decisions.js";

export {
  truncatePreviewField,
  previewRedactionCount,
  boundPreviewDiff,
  normalizePreviewFile,
  normalizeApprovalPreview,
  previewSignature,
} from "./workbench/preview.js";

export {
  normalizeActivityPage,
  activitySignature,
  contextKindLabelKey,
  summarizeContextManifest,
  normalizeContextAuditPage,
  contextSignature,
} from "./workbench/feeds.js";

export {
  normalizeHandoff,
  normalizeHandoffForTask,
  handoffSignature,
} from "./workbench/handoff.js";

export { deriveWorkbenchInsight } from "./workbench/insight.js";
