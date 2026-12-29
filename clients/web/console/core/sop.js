/*
 * Stage 2 read-only SOP projection (Q9) and evidence bundles (Q10) model.
 *
 * Pure normalizers + display helpers (no DOM/storage/network). The console only
 * renders allowlisted fields from the pinned coordinator contract; raw artifact
 * bytes, manifests, previews, instructions and unknown fields are dropped here.
 * Truthfulness rules: UNVERIFIED / NOT_OBSERVABLE / NOT_STARTED / UNKNOWN are
 * never mapped to PASS/done, no stage names/percentages/ETAs are invented, and
 * Q9/Q10 payloads are bounded defensively.
 */

export const SOP_STATES = Object.freeze([
  "ACTIVE",
  "LEGACY_UNAVAILABLE",
  "UNSUPPORTED_SOP_REF",
  "CONFLICT",
  "BLOCKED",
  "DONE",
]);
export const STAGE_STATES = Object.freeze([
  "PASSED",
  "ACTIVE",
  "WAITING",
  "UNVERIFIED",
  "NOT_STARTED",
  "BLOCKED",
  "NOT_OBSERVABLE",
]);
export const GATE_STATUSES = Object.freeze([
  "PASS",
  "WAITING",
  "FAIL",
  "UNKNOWN",
  "CONFLICT",
  "NOT_APPLICABLE",
]);
export const EXIT_EVIDENCE_STATUSES = Object.freeze([
  "PASS",
  "FAIL",
  "UNVERIFIED",
  "NOT_OBSERVABLE",
  "WAITING",
  "NOT_STARTED",
]);
export const EVIDENCE_REF_STATUSES = Object.freeze([
  "PASS",
  "WAITING",
  "FAIL",
  "UNKNOWN",
  "UNVERIFIED",
]);
export const ASSERTION_STATUSES = Object.freeze(["PASS", "FAIL", "UNKNOWN"]);
export const EVIDENCE_ASSERTION_GROUPS = Object.freeze(["PASS", "FAIL", "UNKNOWN"]);
export const DEGRADED_SOP_STATES = Object.freeze([
  "LEGACY_UNAVAILABLE",
  "UNSUPPORTED_SOP_REF",
]);
export const UNKNOWN_STATE = "UNKNOWN";

export const MAX_STAGES = 64;
export const MAX_GATES = 64;
export const MAX_ACTIONS = 32;
export const MAX_EVIDENCE_REFS = 64;
export const MAX_EXIT_EVIDENCE = 16;
export const MAX_GATE_REFS = 8;
export const MAX_EVIDENCE_BUNDLES = 20;
export const MAX_ASSERTIONS = 500;
export const MAX_EVIDENCE_ITEMS = 32;
export const MAX_TEXT = 500;
export const EVIDENCE_TEXT_LIMIT = 500;

const STAGE_TONES = Object.freeze({
  PASSED: "done",
  ACTIVE: "running",
  WAITING: "waiting",
  UNVERIFIED: "warning",
  NOT_STARTED: "idle",
  BLOCKED: "blocked",
  NOT_OBSERVABLE: "idle",
  [UNKNOWN_STATE]: "warning",
});

const GATE_TONES = Object.freeze({
  PASS: "done",
  WAITING: "waiting",
  FAIL: "blocked",
  UNKNOWN: "warning",
  CONFLICT: "blocked",
  NOT_APPLICABLE: "idle",
  [UNKNOWN_STATE]: "warning",
});

const EXIT_TONES = Object.freeze({
  PASS: "done",
  FAIL: "blocked",
  UNVERIFIED: "warning",
  NOT_OBSERVABLE: "idle",
  WAITING: "waiting",
  NOT_STARTED: "idle",
  [UNKNOWN_STATE]: "warning",
});

const EVIDENCE_REF_TONES = Object.freeze({
  PASS: "done",
  WAITING: "waiting",
  FAIL: "blocked",
  UNKNOWN: "warning",
  UNVERIFIED: "warning",
  [UNKNOWN_STATE]: "warning",
});

const ASSERTION_TONES = Object.freeze({
  PASS: "done",
  FAIL: "blocked",
  UNKNOWN: "warning",
  [UNKNOWN_STATE]: "warning",
});

const SOP_TONES = Object.freeze({
  ACTIVE: "running",
  LEGACY_UNAVAILABLE: "idle",
  UNSUPPORTED_SOP_REF: "idle",
  CONFLICT: "blocked",
  BLOCKED: "blocked",
  DONE: "done",
  [UNKNOWN_STATE]: "warning",
});

export function isPlainObject(value) {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

export function normalizeEnum(value, allowed, fallback = UNKNOWN_STATE) {
  const code = typeof value === "string" ? value.trim().toUpperCase() : "";
  return allowed.includes(code) ? code : fallback;
}

export function cleanSingleLine(value, limit = 200) {
  if (value === undefined || value === null) return "";
  const raw = typeof value === "string" ? value : String(value);
  const cleaned = raw
    .replace(/[\u0000-\u001f\u007f]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  if (!cleaned) return "";
  return cleaned.length <= limit ? cleaned : `${cleaned.slice(0, Math.max(0, limit - 1))}…`;
}

/** Bound multi-line evidence text safely (preserve LF/tab, cap length). */
export function boundedEvidenceText(value, limit = EVIDENCE_TEXT_LIMIT) {
  if (value === undefined || value === null) return "";
  const raw = typeof value === "string" ? value : String(value);
  const cleaned = raw
    .replace(/\r\n?/g, "\n")
    .replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, " ");
  if (cleaned.length <= limit) return cleaned;
  return `${cleaned.slice(0, Math.max(0, limit - 1))}…`;
}

export function shortDigest(digest, limit = 20) {
  const text = cleanSingleLine(digest, 300);
  if (!text) return "";
  if (text.length <= limit) return text;
  return `${text.slice(0, Math.max(0, limit - 1))}…`;
}

export function evidenceItemText(item) {
  if (typeof item === "string") return boundedEvidenceText(item, 300);
  if (isPlainObject(item)) {
    for (const key of [
      "label",
      "description",
      "effect",
      "message",
      "name",
      "assertionId",
      "code",
      "id",
    ]) {
      if (typeof item[key] === "string" && item[key].trim()) {
        return boundedEvidenceText(item[key], 300);
      }
    }
    return "";
  }
  if (typeof item === "number" || typeof item === "boolean") {
    return String(item);
  }
  return "";
}

export function sopStateLabelKey(state) {
  const code = normalizeEnum(state, SOP_STATES);
  const map = {
    ACTIVE: "sopStateActive",
    LEGACY_UNAVAILABLE: "sopStateLegacyUnavailable",
    UNSUPPORTED_SOP_REF: "sopStateUnsupportedSopRef",
    CONFLICT: "sopStateConflict",
    BLOCKED: "sopStateBlocked",
    DONE: "sopStateDone",
    [UNKNOWN_STATE]: "sopStateUnknown",
  };
  return map[code] || "sopStateUnknown";
}

export function stageStateLabelKey(state) {
  const code = normalizeEnum(state, STAGE_STATES);
  const map = {
    PASSED: "sopStagePassed",
    ACTIVE: "sopStageActive",
    WAITING: "sopStageWaiting",
    UNVERIFIED: "sopStageUnverified",
    NOT_STARTED: "sopStageNotStarted",
    BLOCKED: "sopStageBlocked",
    NOT_OBSERVABLE: "sopStageNotObservable",
    [UNKNOWN_STATE]: "sopStageUnknown",
  };
  return map[code] || "sopStageUnknown";
}

export function gateStatusLabelKey(status) {
  const code = normalizeEnum(status, GATE_STATUSES);
  const map = {
    PASS: "sopGatePass",
    WAITING: "sopGateWaiting",
    FAIL: "sopGateFail",
    UNKNOWN: "sopGateUnknown",
    CONFLICT: "sopGateConflict",
    NOT_APPLICABLE: "sopGateNotApplicable",
    [UNKNOWN_STATE]: "sopGateUnknown",
  };
  return map[code] || "sopGateUnknown";
}

export function exitEvidenceStatusLabelKey(status) {
  const code = normalizeEnum(status, EXIT_EVIDENCE_STATUSES);
  const map = {
    PASS: "sopExitPass",
    FAIL: "sopExitFail",
    UNVERIFIED: "sopExitUnverified",
    NOT_OBSERVABLE: "sopExitNotObservable",
    WAITING: "sopExitWaiting",
    NOT_STARTED: "sopExitNotStarted",
    [UNKNOWN_STATE]: "sopExitUnknown",
  };
  return map[code] || "sopExitUnknown";
}

export function evidenceRefStatusLabelKey(status) {
  const code = normalizeEnum(status, EVIDENCE_REF_STATUSES);
  const map = {
    PASS: "sopEvidenceRefPass",
    WAITING: "sopEvidenceRefWaiting",
    FAIL: "sopEvidenceRefFail",
    UNKNOWN: "sopEvidenceRefUnknown",
    UNVERIFIED: "sopEvidenceRefUnverified",
    [UNKNOWN_STATE]: "sopEvidenceRefUnknown",
  };
  return map[code] || "sopEvidenceRefUnknown";
}

export function assertionStatusLabelKey(status) {
  const code = normalizeEnum(status, ASSERTION_STATUSES);
  const map = {
    PASS: "evidenceAssertionPass",
    FAIL: "evidenceAssertionFail",
    UNKNOWN: "evidenceAssertionUnknown",
    [UNKNOWN_STATE]: "evidenceAssertionUnknown",
  };
  return map[code] || "evidenceAssertionUnknown";
}

export function sopStateTone(state) {
  return SOP_TONES[normalizeEnum(state, SOP_STATES)] || "warning";
}

export function stageStateTone(state) {
  const code = normalizeEnum(state, STAGE_STATES);
  return STAGE_TONES[code] || "warning";
}

export function gateStatusTone(status) {
  return GATE_TONES[normalizeEnum(status, GATE_STATUSES)] || "warning";
}

export function exitEvidenceTone(status) {
  return EXIT_TONES[normalizeEnum(status, EXIT_EVIDENCE_STATUSES)] || "warning";
}

export function evidenceRefTone(status) {
  return EVIDENCE_REF_TONES[normalizeEnum(status, EVIDENCE_REF_STATUSES)] || "warning";
}

export function assertionTone(status) {
  return ASSERTION_TONES[normalizeEnum(status, ASSERTION_STATUSES)] || "warning";
}

export function isDegradedSopState(state) {
  return DEGRADED_SOP_STATES.includes(normalizeEnum(state, SOP_STATES));
}

export function sopDegradedCopyKey(state) {
  const code = normalizeEnum(state, SOP_STATES);
  if (code === "LEGACY_UNAVAILABLE") return "sopDegradedLegacy";
  if (code === "UNSUPPORTED_SOP_REF") return "sopDegradedUnsupported";
  return "sopDegradedGeneric";
}

function normalizeRef(raw, limit = 200) {
  if (!isPlainObject(raw)) return null;
  const kind = cleanSingleLine(raw.kind, 64);
  const id = cleanSingleLine(raw.id, limit);
  if (!kind && !id) return null;
  return { kind, id };
}

function normalizeReason(raw) {
  if (!isPlainObject(raw)) return null;
  const code = cleanSingleLine(raw.code, 64);
  const message = cleanSingleLine(raw.message, 300);
  if (!code && !message) return null;
  return { code, message };
}

function normalizeStage(raw, { withExit = true } = {}) {
  if (!isPlainObject(raw)) return null;
  const stageId = cleanSingleLine(raw.stageId, 64);
  const title = cleanSingleLine(raw.title, 200);
  if (!stageId && !title) return null;
  const state = normalizeEnum(raw.state, STAGE_STATES);
  const attempt =
    typeof raw.attempt === "number" && Number.isFinite(raw.attempt)
      ? Math.max(0, Math.trunc(raw.attempt))
      : cleanSingleLine(raw.attempt, 32);
  const stage = { stageId, title, state };
  if (attempt !== "" && attempt !== undefined) stage.attempt = attempt;
  if (withExit) {
    const exitRaw = Array.isArray(raw.exitEvidence) ? raw.exitEvidence : [];
    stage.exitEvidence = exitRaw
      .slice(0, MAX_EXIT_EVIDENCE)
      .map((item) => {
        if (!isPlainObject(item)) return null;
        return {
          label: cleanSingleLine(item.label, 120),
          status: normalizeEnum(item.status, EXIT_EVIDENCE_STATUSES),
          ref: normalizeRef(item.ref, 160),
        };
      })
      .filter(Boolean);
    if (exitRaw.length > MAX_EXIT_EVIDENCE) stage.exitEvidenceTruncated = true;
  }
  return stage;
}

export function normalizeSopProjection(raw) {
  if (!isPlainObject(raw)) {
    return { ok: false, error: "malformed SOP projection" };
  }
  const sopState = normalizeEnum(raw.sopState, SOP_STATES, "");
  if (!sopState) {
    return { ok: false, error: "malformed SOP projection: invalid sopState" };
  }
  let truncated = false;
  const stagesRaw = Array.isArray(raw.stages) ? raw.stages : [];
  const stages = stagesRaw
    .slice(0, MAX_STAGES)
    .map((item) => normalizeStage(item, { withExit: true }))
    .filter(Boolean);
  if (stagesRaw.length > MAX_STAGES) truncated = true;
  const gatesRaw = Array.isArray(raw.gates) ? raw.gates : [];
  const gates = gatesRaw
    .slice(0, MAX_GATES)
    .map((item) => {
      if (!isPlainObject(item)) return null;
      const refsRaw = Array.isArray(item.refs) ? item.refs : [];
      return {
        gateId: cleanSingleLine(item.gateId, 64),
        from: cleanSingleLine(item.from, 16),
        to: cleanSingleLine(item.to, 16),
        kind: cleanSingleLine(item.kind, 48),
        status: normalizeEnum(item.status, GATE_STATUSES),
        refs: refsRaw
          .slice(0, MAX_GATE_REFS)
          .map((ref) => normalizeRef(ref, 160))
          .filter(Boolean),
        reasonCode: cleanSingleLine(item.reasonCode, 96),
      };
    })
    .filter((gate) => gate && (gate.gateId || gate.from || gate.to));
  if (gatesRaw.length > MAX_GATES) truncated = true;
  const actionsRaw = Array.isArray(raw.allowedActions) ? raw.allowedActions : [];
  const actions = actionsRaw
    .slice(0, MAX_ACTIONS)
    .map((item) => {
      if (!isPlainObject(item)) return null;
      const id = cleanSingleLine(item.id, 96);
      if (!id) return null;
      return {
        id,
        actor: cleanSingleLine(item.actor, 32) || "USER",
        available: item.available === true,
      };
    })
    .filter(Boolean);
  if (actionsRaw.length > MAX_ACTIONS) truncated = true;
  const evidenceRaw = Array.isArray(raw.evidenceRefs) ? raw.evidenceRefs : [];
  const evidenceRefs = evidenceRaw
    .slice(0, MAX_EVIDENCE_REFS)
    .map((item) => {
      if (!isPlainObject(item)) return null;
      const kind = cleanSingleLine(item.kind, 64);
      const id = cleanSingleLine(item.id, 160);
      if (!kind && !id) return null;
      return {
        kind,
        id,
        status: normalizeEnum(item.status, EVIDENCE_REF_STATUSES),
      };
    })
    .filter(Boolean);
  if (evidenceRaw.length > MAX_EVIDENCE_REFS) truncated = true;

  const sopRaw = isPlainObject(raw.sop) ? raw.sop : null;
  const planRaw = isPlainObject(raw.plan) ? raw.plan : null;
  const runRaw = isPlainObject(raw.run) ? raw.run : null;
  const currentRaw = isPlainObject(raw.currentStage) ? raw.currentStage : null;
  const degraded = raw.degraded === null || raw.degraded === undefined ? null : normalizeReason(raw.degraded);
  const blockedReason =
    raw.blockedReason === null || raw.blockedReason === undefined
      ? null
      : normalizeReason(raw.blockedReason);
  const data = {
    schemaVersion: cleanSingleLine(raw.schemaVersion, 16) || "1",
    taskId: cleanSingleLine(raw.taskId, 128),
    taskRev: cleanSingleLine(raw.taskRev, 64),
    evaluatedAt: cleanSingleLine(raw.evaluatedAt, 64),
    factsCursor: cleanSingleLine(raw.factsCursor, 128),
    profile: cleanSingleLine(raw.profile, 96),
    sopState,
    degraded,
    sop: sopRaw
      ? {
          sopId: cleanSingleLine(sopRaw.sopId ?? sopRaw.id, 64),
          version: cleanSingleLine(sopRaw.version, 32),
          sopRef: cleanSingleLine(sopRaw.sopRef, 96),
          name: cleanSingleLine(sopRaw.name, 200),
          workflowDigest: cleanSingleLine(sopRaw.workflowDigest, 160),
        }
      : null,
    plan: planRaw
      ? {
          planId: cleanSingleLine(planRaw.planId, 96),
          planRef: cleanSingleLine(planRaw.planRef, 32),
          planVersion: Number.isFinite(Number(planRaw.planVersion))
            ? Math.trunc(Number(planRaw.planVersion))
            : 1,
          goalVersion: cleanSingleLine(planRaw.goalVersion, 32),
          sopRef: cleanSingleLine(planRaw.sopRef, 96),
          planDigest: cleanSingleLine(planRaw.planDigest, 160),
          pinnedAt: cleanSingleLine(planRaw.pinnedAt, 64),
        }
      : null,
    run: runRaw
      ? {
          runId: cleanSingleLine(runRaw.runId, 128),
          epoch: Number.isFinite(Number(runRaw.epoch))
            ? Math.trunc(Number(runRaw.epoch))
            : cleanSingleLine(runRaw.epoch, 32),
          state: cleanSingleLine(runRaw.state, 48),
          planRef: cleanSingleLine(runRaw.planRef, 32),
          historical: runRaw.historical === true,
        }
      : null,
    currentStage: currentRaw ? normalizeStage(currentRaw, { withExit: false }) : null,
    stages,
    gates,
    allowedActions: actions,
    evidenceRefs,
    blockedReason,
  };
  return { ok: true, data, truncated };
}

const EVIDENCE_CONTENT_REF_RE = /^[0-9a-f]{64}$/;

function normalizeEvidenceContent(item) {
  if (!isPlainObject(item)) {
    return {
      contentRef: "",
      contentDigest: "",
      contentSizeBytes: null,
      contentKind: "",
      contentMediaType: "",
    };
  }
  const ref =
    typeof item.contentRef === "string" && EVIDENCE_CONTENT_REF_RE.test(item.contentRef)
      ? item.contentRef
      : "";
  return {
    contentRef: ref,
    contentDigest: ref ? cleanSingleLine(item.contentDigest, 80) : "",
    contentSizeBytes:
      Number.isInteger(item.contentSizeBytes) && item.contentSizeBytes >= 0
        ? item.contentSizeBytes
        : null,
    contentKind: ref ? cleanSingleLine(item.contentKind, 64) : "",
    contentMediaType: ref ? cleanSingleLine(item.contentMediaType, 128) : "",
  };
}

export function normalizeEvidenceAssertions(raw, { limit = MAX_ASSERTIONS } = {}) {
  const list = Array.isArray(raw) ? raw : [];
  let trimmed = false;
  const assertions = [];
  for (const item of list) {
    if (assertions.length >= limit) {
      trimmed = true;
      break;
    }
    if (!isPlainObject(item)) continue;
    const assertionId = cleanSingleLine(item.assertionId, EVIDENCE_TEXT_LIMIT);
    if (!assertionId) continue;
    assertions.push({
      assertionId,
      status: normalizeEnum(item.status, ASSERTION_STATUSES),
      expected: boundedEvidenceText(item.expected, EVIDENCE_TEXT_LIMIT),
      actual: boundedEvidenceText(item.actual, EVIDENCE_TEXT_LIMIT),
      source: boundedEvidenceText(item.source, EVIDENCE_TEXT_LIMIT),
      evidenceRef: boundedEvidenceText(item.evidenceRef, EVIDENCE_TEXT_LIMIT),
      verifierVersion: boundedEvidenceText(item.verifierVersion, EVIDENCE_TEXT_LIMIT),
      ...normalizeEvidenceContent(item),
    });
  }
  return { assertions, trimmed };
}

export function normalizeEvidenceBundles(raw) {
  if (!isPlainObject(raw)) {
    return { ok: false, error: "malformed evidence response" };
  }
  const bundlesRaw = Array.isArray(raw.bundles) ? raw.bundles : [];
  let truncated = raw.truncated === true;
  if (bundlesRaw.length > MAX_EVIDENCE_BUNDLES) truncated = true;
  const bundles = [];
  for (const item of bundlesRaw.slice(0, MAX_EVIDENCE_BUNDLES)) {
    if (!isPlainObject(item)) continue;
    const bundleId = cleanSingleLine(item.bundleId, 128);
    if (!bundleId) continue;
    const { assertions, trimmed } = normalizeEvidenceAssertions(item.assertions);
    if (trimmed) truncated = true;
    const unresolved = (Array.isArray(item.unresolvedEffects) ? item.unresolvedEffects : [])
      .slice(0, MAX_EVIDENCE_ITEMS)
      .map(evidenceItemText)
      .filter(Boolean);
    const missing = (Array.isArray(item.missingAssertions) ? item.missingAssertions : [])
      .slice(0, MAX_EVIDENCE_ITEMS)
      .map(evidenceItemText)
      .filter(Boolean);
    if (
      (Array.isArray(item.unresolvedEffects) ? item.unresolvedEffects.length : 0) >
        MAX_EVIDENCE_ITEMS ||
      (Array.isArray(item.missingAssertions) ? item.missingAssertions.length : 0) >
        MAX_EVIDENCE_ITEMS
    ) {
      truncated = true;
    }
    bundles.push({
      bundleId,
      runId: cleanSingleLine(item.runId, 128),
      goalVersion: cleanSingleLine(item.goalVersion, 32),
      planRef: cleanSingleLine(item.planRef, 32),
      workspaceRev: cleanSingleLine(item.workspaceRev, 64),
      bundleRef: cleanSingleLine(item.bundleRef, 160),
      acceptanceEligible: item.acceptanceEligible === true,
      acceptanceEligibleKnown: typeof item.acceptanceEligible === "boolean",
      digest: cleanSingleLine(item.digest, 200),
      createdAt: cleanSingleLine(item.createdAt, 64),
      assertions,
      unresolvedEffects: unresolved,
      missingAssertions: missing,
      ...normalizeEvidenceContent(item),
    });
  }
  return {
    ok: true,
    data: {
      schemaVersion: cleanSingleLine(raw.schemaVersion, 16) || "1",
      taskId: cleanSingleLine(raw.taskId, 128),
      taskRev: cleanSingleLine(raw.taskRev, 64),
      runId: cleanSingleLine(raw.runId, 128) || null,
      bundles,
      truncated,
    },
  };
}

export function groupAssertions(bundle) {
  const groups = { PASS: [], FAIL: [], UNKNOWN: [] };
  const list = bundle && Array.isArray(bundle.assertions) ? bundle.assertions : [];
  for (const assertion of list) {
    const status = normalizeEnum(assertion.status, ASSERTION_STATUSES);
    (groups[status] || groups.UNKNOWN).push(assertion);
  }
  return {
    groups,
    counts: {
      PASS: groups.PASS.length,
      FAIL: groups.FAIL.length,
      UNKNOWN: groups.UNKNOWN.length,
      total: list.length,
    },
  };
}

/**
 * Stable semantic signature for the SOP panel. `evaluatedAt`, `factsCursor`
 * and `taskRev` are intentionally excluded: they change on every Q9 evaluation
 * without changing what the panel displays, and the UI updates those volatile
 * fields in place instead of rebuilding the panel (preserving focus,
 * selection and scroll across the 5s auto-refresh). Everything visible in the
 * panel (states, stages, gates, refs, actions, degraded/blocked reasons) is
 * included.
 */
export function sopContentSignature(data, { truncated = false } = {}) {
  if (!isPlainObject(data)) return "";
  return JSON.stringify({
    taskId: data.taskId || "",
    profile: data.profile || "",
    sopState: data.sopState || "",
    degraded: data.degraded || null,
    sop: data.sop || null,
    plan: data.plan || null,
    run: data.run || null,
    currentStage: data.currentStage || null,
    stages: Array.isArray(data.stages) ? data.stages : [],
    gates: Array.isArray(data.gates) ? data.gates : [],
    allowedActions: Array.isArray(data.allowedActions) ? data.allowedActions : [],
    evidenceRefs: Array.isArray(data.evidenceRefs) ? data.evidenceRefs : [],
    blockedReason: data.blockedReason || null,
    truncated: Boolean(truncated),
  });
}

/** Stable semantic signature for the evidence panel (all displayed fields). */
export function evidenceContentSignature(data) {
  if (!isPlainObject(data)) return "";
  return JSON.stringify({
    taskId: data.taskId || "",
    runId: data.runId || null,
    bundles: Array.isArray(data.bundles) ? data.bundles : [],
    truncated: data.truncated === true,
  });
}

/**
 * Acceptance eligibility view state. A missing/non-boolean
 * `acceptanceEligible` (normalized as `acceptanceEligibleKnown:false`) is
 * Unknown — never "Not acceptance eligible".
 */
export function evidenceEligibilityState(bundle) {
  if (!isPlainObject(bundle)) return "unknown";
  if (bundle.acceptanceEligibleKnown === false) return "unknown";
  if (bundle.acceptanceEligible === true) return "eligible";
  if (bundle.acceptanceEligible === false) return "not-eligible";
  return "unknown";
}

export function evidenceEligibilityLabelKey(bundle) {
  const stateValue = evidenceEligibilityState(bundle);
  if (stateValue === "eligible") return "evidenceEligible";
  if (stateValue === "not-eligible") return "evidenceNotEligible";
  return "evidenceEligibilityUnknown";
}

export function evidenceEligibilityTone(bundle) {
  const stateValue = evidenceEligibilityState(bundle);
  if (stateValue === "eligible") return "done";
  if (stateValue === "not-eligible") return "warning";
  return "idle";
}

export function evidenceEligibleAttr(bundle) {
  const stateValue = evidenceEligibilityState(bundle);
  if (stateValue === "eligible") return "true";
  if (stateValue === "not-eligible") return "false";
  return "unknown";
}

/** True when a string contains CJK ideographs (contract-data titles). */
export function hasCjkText(value) {
  return /[\u3400-\u9fff]/.test(typeof value === "string" ? value : "");
}

/** True when Q9 stage/current titles contain CJK contract data. */
export function sopHasContractCjkTitles(data) {
  if (!isPlainObject(data)) return false;
  if (data.currentStage && hasCjkText(data.currentStage.title)) return true;
  return (Array.isArray(data.stages) ? data.stages : []).some((stage) =>
    hasCjkText(stage && stage.title)
  );
}

export function latestEvidenceBundle(data) {
  if (!data || !Array.isArray(data.bundles) || !data.bundles.length) return null;
  return data.bundles[0];
}
