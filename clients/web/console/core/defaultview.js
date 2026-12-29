/*
 * Stage 8 approver default-view pure helpers (no DOM, network or storage).
 *
 * The default layer is "decide, not operate": human titles/status, one human
 * countdown format, a complete but partitioned choice plan (primary / direct
 * secondary / Other choices), plain blocked reasons, and compact change
 * summaries. Raw enums, ids, digests and schema fields stay in technical
 * details / data-* attributes / confirm text (never fabricated).
 */

export const POSITIVE_CHOICE_BY_KIND = Object.freeze({
  CORRECTION: "CORRECT",
  FINAL: "ACCEPT",
});

export const DEFAULT_CHOICE_ORDER = Object.freeze([
  "CORRECT",
  "ACCEPT",
  "RETURN",
  "REPLAN",
  "REQUEST_REVISION",
  "CANCEL",
]);

/** Human-facing default labels (data-choice/API values are unchanged). */
export const DEFAULT_CHOICE_LABEL_KEYS = Object.freeze({
  CORRECT: "wbChoiceCorrect",
  ACCEPT: "wbChoiceAccept",
  RETURN: "wbChoiceReturn",
  REPLAN: "wbChoiceReplan",
  REQUEST_REVISION: "wbChoiceRequestRevision",
  CANCEL: "wbChoiceCancel",
});

export function defaultChoiceLabelKey(choice) {
  const code = typeof choice === "string" ? choice.trim().toUpperCase() : "";
  return DEFAULT_CHOICE_LABEL_KEYS[code] || "";
}

/**
 * Normalize a remaining-seconds value into a human countdown part:
 *   { kind: "expired" | "ltmin" | "minutes" | "hours", count }
 * Durations: <60s → less than 1 minute; 60..3599s → rounded minutes (min 1);
 * >=3600s → rounded hours (min 1). Never renders raw seconds.
 */
export function humanCountdownParts(totalSeconds) {
  const seconds = Number(totalSeconds);
  if (!Number.isFinite(seconds) || seconds <= 0) return { kind: "expired", count: 0 };
  if (seconds < 60) return { kind: "ltmin", count: 0 };
  if (seconds < 3600) return { kind: "minutes", count: Math.max(1, Math.round(seconds / 60)) };
  return { kind: "hours", count: Math.max(1, Math.round(seconds / 3600)) };
}

/** Countdown from an absolute deadline in ms. */
export function humanCountdownPartsFromDeadline(deadlineMs, now = Date.now()) {
  const deadline = Number(deadlineMs);
  if (!Number.isFinite(deadline) || deadline <= 0) return { kind: "none", count: 0 };
  return humanCountdownParts(Math.max(0, Math.ceil((deadline - Number(now)) / 1000)));
}

/**
 * Partition server-provided choices for the default decision card:
 * - primary: the positive choice (CORRECT for CORRECTION, ACCEPT for FINAL);
 * - secondary: FINAL's RETURN is the one directly visible secondary;
 * - other: everything else behind "Other choices" (CORRECTION's REPLAN,
 *   REQUEST_REVISION, CANCEL).
 * All server choices remain reachable; no choice is invented or removed.
 * When the actor cannot decide, all buckets are empty.
 */
export function partitionApprovalChoices(serverChoices, kind, { canDecide = true } = {}) {
  const list = [...new Set((Array.isArray(serverChoices) ? serverChoices : [])
    .map((item) => String(item || "").trim().toUpperCase())
    .filter(Boolean))];
  const all = list;
  if (!canDecide) return { all, primary: [], secondary: [], other: [] };
  const positive = POSITIVE_CHOICE_BY_KIND[String(kind || "").trim().toUpperCase()] || "";
  const primary = positive && list.includes(positive) ? [positive] : [];
  const secondary = kind === "FINAL" && list.includes("RETURN") ? ["RETURN"] : [];
  const other = list.filter((choice) => !primary.includes(choice) && !secondary.includes(choice));
  return { all, primary, secondary, other };
}

/** Human title/status keys for the selected approval (never raw enums). */
export function approvalDefaultHeading({ kind, effectiveState } = {}) {
  const state = String(effectiveState || "").trim().toUpperCase();
  const k = String(kind || "").trim().toUpperCase();
  if (state === "DECIDED") return { titleKey: "wbApprovalTitleDecided", statusKey: "wbApprovalStatusDecided", tone: "done" };
  if (state === "EXPIRED") return { titleKey: "wbApprovalTitleExpired", statusKey: "wbApprovalStatusExpired", tone: "blocked" };
  if (state && state !== "PENDING") {
    return { titleKey: "wbApprovalTitleOther", statusKey: "wbApprovalStatusOther", tone: "idle" };
  }
  if (k === "FINAL") return { titleKey: "wbApprovalTitleFinal", statusKey: "wbApprovalStatusWaiting", tone: "waiting" };
  if (k === "CORRECTION") return { titleKey: "wbApprovalTitleCorrection", statusKey: "wbApprovalStatusWaiting", tone: "waiting" };
  return { titleKey: "wbApprovalTitleOther", statusKey: "wbApprovalStatusWaiting", tone: "waiting" };
}

/**
 * Compact "what is changing" summary parts from a normalized approval preview
 * ({ status: "ok", preview: { files, additions, deletions } } or preview object).
 * No fabricated counts: unavailable/malformed previews report hasPreview=false.
 */
export function changeSummaryParts(previewInfo) {
  const info = previewInfo && typeof previewInfo === "object" ? previewInfo : {};
  // Accept either wbApprovalPreviewFor()/normalizeApprovalPreview() output
  // ({ normalized, hasPreview }) or a bare normalized/preview object.
  let normalized = info;
  if (info.normalized && typeof info.normalized === "object") normalized = info.normalized;
  else if (info.preview && typeof info.preview === "object" && info.status === undefined) normalized = info;
  else if (info.preview && typeof info.preview === "object") normalized = { ...info, preview: info.preview };
  if (info.hasPreview === false || !normalized) {
    return { hasPreview: false, malformed: false, files: 0, additions: 0, deletions: 0 };
  }
  const status = normalized.status || "ok";
  const preview = normalized.preview || (Array.isArray(normalized.files) ? normalized : null);
  if (status !== "ok" || !preview || !Array.isArray(preview.files)) {
    return { hasPreview: false, malformed: status === "malformed", files: 0, additions: 0, deletions: 0 };
  }
  const num = (value) => (Number.isFinite(Number(value)) ? Math.max(0, Math.trunc(Number(value))) : 0);
  let additions = num(preview.additions);
  let deletions = num(preview.deletions);
  if (!Number.isFinite(Number(preview.additions)) || !Number.isFinite(Number(preview.deletions))) {
    additions = 0;
    deletions = 0;
    for (const file of preview.files) {
      additions += num(file && file.additions);
      deletions += num(file && file.deletions);
    }
  }
  return {
    hasPreview: true,
    malformed: false,
    files: preview.files.length,
    additions,
    deletions,
  };
}

/** One-line blocked/unavailable reason key (null when the actor can decide). */
export function defaultBlockedReasonKey(gov) {
  if (!gov || typeof gov !== "object") return "wbDefaultBlockedUnavailable";
  if (gov.canDecide === true) return "";
  const state = String(gov.effectiveState || "").trim().toUpperCase();
  if (state === "DECIDED") return "wbDefaultBlockedDecided";
  if (state === "EXPIRED") return "wbDefaultBlockedExpired";
  if (gov.selfApproval) return "wbDefaultBlockedSelf";
  if (gov.actorAlreadyDecided) return "wbDefaultBlockedAlready";
  if (gov.executable === false) return "wbDefaultBlockedNotExecutable";
  return "wbDefaultBlockedNotEligible";
}

export function isNonEmptyChoiceSet(plan) {
  return Boolean(plan && (plan.primary.length || plan.secondary.length || plan.other.length));
}

/** Human "who" sentence keys: creator + reviewer position. */
export function approverPositionKey(gov, { actor, creator } = {}) {
  if (!gov) return "";
  const self = gov.selfApproval === true || (Boolean(creator) && Boolean(actor) && creator === actor && gov.makerChecker === true);
  if (self) return "wbDefaultWhoCreator";
  if (gov.canDecide) return gov.makerChecker ? "wbDefaultWhoApprover" : "wbDefaultWhoCanDecide";
  return "wbDefaultWhoUnavailable";
}

/** True when the selected approval should expose an explicit Review changes entry. */
export function hasReviewableChanges(previewInfo) {
  const parts = changeSummaryParts(previewInfo);
  return parts.hasPreview && parts.files > 0;
}

/* --------------------------- Stage 8 Overview hero ----------------------- */

/** Plain-language status key for the Overview hero (no raw phase/enums). */
export function overviewHeroStatusKey({ phase, pendingKinds = [], canDecideAny = false, blockedCode = "", check = null } = {}) {
  const p = String(phase || "").trim().toUpperCase();
  // Stage 16: a blocked/expired task must never show a stale "in progress /
  // waiting for a decision" hero. The blocked fact wins over phase/pending.
  const blocked = String(blockedCode || "").trim().toUpperCase();
  // A cancelled task is terminal even though its SOP projection carries a
  // TASK_CANCELLED blockedReason; never present it as "task blocked".
  if (p === "CANCELLED") return "wbDefaultStatusCancelled";
  if (blocked === "LEASE_EXPIRED") return "wbDefaultStatusLeaseExpired";
  if (blocked === "APPROVAL_EXPIRED") return "wbDefaultStatusApprovalExpired";
  if (blocked) return "wbDefaultStatusBlocked";
  if (p === "DONE") return "wbDefaultStatusDone";
  if (p === "FAILED") return "wbDefaultStatusFailed";
  if (p === "BLOCKED") return "wbDefaultStatusBlocked";
  if (p === "CANCELLED") return "wbDefaultStatusCancelled";
  const kinds = (Array.isArray(pendingKinds) ? pendingKinds : []).map((k) => String(k || "").trim().toUpperCase());
  if (kinds.length) {
    const finalOnly = kinds.includes("FINAL") && !kinds.includes("CORRECTION");
    if (finalOnly) return canDecideAny ? "wbDefaultStatusFinalWaiting" : "wbDefaultStatusFinalWaitingOther";
    return canDecideAny ? "wbDefaultStatusCorrectionWaiting" : "wbDefaultStatusCorrectionWaitingOther";
  }
  if (p === "VERIFYING" && check) return check.failed ? "codeTestsFailed" : "codeTestsUnknown";
  if (p === "HOLDING") return "wbDefaultStatusHolding";
  if (["PREPARING", "RUNNING", "CORRECTING", "VERIFYING", "STOPPING"].includes(p)) return "wbDefaultStatusRunning";
  if (p === "QUEUED") return "wbDefaultStatusQueued";
  if (["WAITING_DECISION", "AWAITING_ACCEPTANCE"].includes(p)) return "wbDefaultStatusAwaiting";
  return "wbDefaultStatusUnknown";
}

/** Plain-language "what happens next" key paired with the status key. */
export function overviewNextStepKey(statusKey) {
  switch (statusKey) {
    case "codeTestsFailed": return "codeTestsFix";
    case "codeTestsUnknown": return "codeTestsInvestigate";
    case "wbDefaultStatusCorrectionWaiting":
    case "wbDefaultStatusFinalWaiting":
      return "wbDefaultNextReview";
    case "wbDefaultStatusCorrectionWaitingOther":
    case "wbDefaultStatusFinalWaitingOther":
      return "wbDefaultNextWait";
    case "wbDefaultStatusHolding":
      return "wbDefaultNextReviseGoal";
    case "wbDefaultStatusRunning":
      return "wbDefaultNextRunning";
    case "wbDefaultStatusQueued":
      return "wbDefaultNextQueued";
    case "wbDefaultStatusDone":
      return "wbDefaultNextDone";
    case "wbDefaultStatusBlocked":
    case "wbDefaultStatusFailed":
    case "wbDefaultStatusLeaseExpired":
    case "wbDefaultStatusApprovalExpired":
      return "wbDefaultNextBlocked";
    case "wbDefaultStatusCancelled":
      return "wbDefaultNextCancelled";
    default:
      return "wbDefaultNextAwaiting";
  }
}


/* -------------------- Stage 19: DONE delivery guidance -------------------- */

/**
 * Node-local accepted-result export command for a DONE task. Returns "" for
 * non-DONE tasks (guidance is DONE-only). The task id is placed verbatim only
 * when shell-safe; otherwise a <TASK_ID> placeholder is used. Every ambiguous
 * value is a clearly-marked quoted placeholder; no URL/secret is invented.
 */
export function deliveryExportCommand(task = {}) {
  const phase = String((task && task.phase) || "").trim().toUpperCase();
  if (phase !== "DONE") return "";
  const rawId = String((task && task.taskId) || "").trim();
  const taskToken = /^[A-Za-z0-9._:@-]+$/.test(rawId) ? rawId : "<TASK_ID>";
  return [
    "uv run python -m node.export_result \\",
    `  --task ${taskToken} \\`,
    '  --coordinator "<COORDINATOR_URL>" \\',
    '  --store "<NODE_STORE_PATH>" \\',
    '  --workspace-root "<NODE_WORKSPACE_ROOT>" \\',
    '  --source "<BASELINE_SOURCE_DIR>" \\',
    '  --node-id "<NODE_ID>" \\',
    '  --out "<NEW_EXPORT_DIR>" --json',
  ].join("\n");
}
