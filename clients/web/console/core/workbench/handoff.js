/*
 * Advisory run handoff (task.latestHandoff) normalizer.
 *
 * Pure (no DOM/network/storage); moved verbatim from workbench.js.
 */

import {
  HANDOFF_MAX_APPROVALS,
  HANDOFF_MAX_MANIFEST_DIGESTS,
  HANDOFF_MAX_MISSING_ASSERTIONS,
  HANDOFF_MAX_REF_CHARS,
  HANDOFF_MAX_UNRESOLVED_EFFECTS,
  boundedText,
  isPlainObject,
  singleLine,
} from "./model.js";

/* Handoff (task.latestHandoff) ------------------------------------------ */

export function normalizeHandoff(raw) {
  if (raw === undefined || raw === null) return { status: "none", warnings: [] };
  if (!isPlainObject(raw)) {
    return { status: "malformed", reason: "handoff summary is not an object", warnings: [] };
  }
  const warnings = [];
  let displayTruncated = false;
  let cutText = false;
  let missingFields = 0;
  const text = (value, max = 512) => {
    const cleaned = boundedText(value, max);
    if (typeof value === "string" && value.length > max) {
      displayTruncated = true;
      cutText = true;
    }
    return cleaned;
  };
  const requiredText = (value, max = 512) => {
    if (value === null || value === undefined || value === "") missingFields += 1;
    return text(value, max);
  };
  const assertionsSource = isPlainObject(raw.assertions)
    ? raw.assertions
    : isPlainObject(raw.assertionSummary)
      ? raw.assertionSummary
      : null;
  if (!assertionsSource) missingFields += 1;
  const assertions = assertionsSource || {};
  const missingIdsRaw = Array.isArray(assertions.missingAssertionIds) ? assertions.missingAssertionIds : [];
  let missingIdsCapped = false;
  if (missingIdsRaw.length > HANDOFF_MAX_MISSING_ASSERTIONS) {
    missingIdsCapped = true;
    displayTruncated = true;
  }
  const missingIds = missingIdsRaw.slice(0, HANDOFF_MAX_MISSING_ASSERTIONS).map((item) => text(item, HANDOFF_MAX_REF_CHARS));
  // Missing numeric fields stay null and render as "—" (never a fabricated
  // 0); the normalizer counts them for the missing-fields warning.
  const handoffNumber = (value) => {
    if (value === null || value === undefined || value === "") return null;
    const number = Number(value);
    return Number.isFinite(number) && number >= 0 ? Math.floor(number) : null;
  };
  let assertionsSourcePresent = Boolean(assertionsSource);
  const assertionSummary = {
    total: handoffNumber(assertions.total),
    pass: handoffNumber(assertions.PASS ?? assertions.pass),
    fail: handoffNumber(assertions.FAIL ?? assertions.fail),
    unknown: handoffNumber(assertions.UNKNOWN ?? assertions.unknown),
    missing: handoffNumber(assertions.missing),
    missingAssertionIds: missingIds,
  };
  if (assertionsSourcePresent) {
    if (assertionSummary.total === null) missingFields += 1;
    if (assertionSummary.pass === null) missingFields += 1;
    if (assertionSummary.fail === null) missingFields += 1;
    if (assertionSummary.unknown === null) missingFields += 1;
    if (assertionSummary.missing === null) missingFields += 1;
  }
  const approvalsRaw = Array.isArray(raw.priorApprovals) ? raw.priorApprovals : [];
  if (raw.priorApprovals !== undefined && !Array.isArray(raw.priorApprovals)) {
    warnings.push({ key: "wbHandoffWarnApprovalsType", params: {} });
  }
  let approvalsCapped = false;
  if (approvalsRaw.length > HANDOFF_MAX_APPROVALS) {
    approvalsCapped = true;
    displayTruncated = true;
  }
  let malformedApprovals = 0;
  const priorApprovals = [];
  for (const item of approvalsRaw.slice(0, HANDOFF_MAX_APPROVALS)) {
    if (!isPlainObject(item)) {
      malformedApprovals += 1;
      continue;
    }
    priorApprovals.push({
      approvalId: requiredText(item.approvalId, 128),
      kind: requiredText(item.kind, 64),
      state: requiredText(item.state, 64),
      choice: text(item.choice, 128),
      decisionRef: text(item.decisionRef, 128),
      approvalRev: requiredText(item.approvalRev, 32),
      createdAt: text(item.createdAt, 64),
      updatedAt: text(item.updatedAt, 64),
    });
  }
  if (malformedApprovals) warnings.push({ key: "wbHandoffWarnMalformedApprovals", params: { count: malformedApprovals } });
  if (
    raw.priorBundleEligible === null ||
    raw.priorBundleEligible === undefined ||
    typeof raw.priorBundleEligible !== "boolean"
  ) {
    missingFields += 1;
  }
  let priorApprovalCount = handoffNumber(raw.priorApprovalCount);
  if (priorApprovalCount === null) {
    missingFields += 1;
  } else {
    priorApprovalCount = Math.max(priorApprovalCount, priorApprovals.length);
  }
  const priorApprovalCountForLogic =
    priorApprovalCount === null ? priorApprovals.length : priorApprovalCount;
  if (priorApprovalCount !== null && priorApprovalCount > priorApprovals.length) {
    displayTruncated = true;
    warnings.push({ key: "wbHandoffWarnApprovalsCount", params: { shown: priorApprovals.length, total: priorApprovalCount } });
  }
  const manifestsSource = isPlainObject(raw.priorManifests) ? raw.priorManifests : {};
  const digestSource = Array.isArray(manifestsSource.digests)
    ? manifestsSource.digests
    : Array.isArray(raw.priorManifestDigests)
      ? raw.priorManifestDigests
      : [];
  if (raw.priorManifests !== undefined && !isPlainObject(raw.priorManifests)) {
    warnings.push({ key: "wbHandoffWarnManifestsType", params: {} });
  }
  let digestsCapped = false;
  if (digestSource.length > HANDOFF_MAX_MANIFEST_DIGESTS) {
    digestsCapped = true;
    displayTruncated = true;
  }
  const manifestDigests = digestSource.slice(0, HANDOFF_MAX_MANIFEST_DIGESTS).map((item) => text(item, 128));
  let manifestCount = handoffNumber(
    manifestsSource.count !== undefined ? manifestsSource.count : raw.priorManifestCount
  );
  if (manifestCount === null) {
    missingFields += 1;
  } else {
    manifestCount = Math.max(manifestCount, manifestDigests.length);
  }
  const manifestCountForLogic =
    manifestCount === null ? manifestDigests.length : manifestCount;
  const manifestTruncated =
    Boolean(manifestsSource.truncated) || manifestCountForLogic > manifestDigests.length || digestsCapped;
  if (manifestTruncated) displayTruncated = true;
  if (manifestCount !== null && manifestCount > manifestDigests.length) {
    warnings.push({ key: "wbHandoffWarnManifestsCount", params: { shown: manifestDigests.length, total: manifestCount } });
  }
  const instructionSource = isPlainObject(raw.instructionRefs) ? raw.instructionRefs : {};
  if (raw.instructionRefs !== undefined && !isPlainObject(raw.instructionRefs)) {
    warnings.push({ key: "wbHandoffWarnInstructionRefsType", params: {} });
  }
  const instructionRefs = {
    prior: text(instructionSource.prior, HANDOFF_MAX_REF_CHARS),
    new: text(instructionSource.new, HANDOFF_MAX_REF_CHARS),
  };
  const effectsKnown = Array.isArray(raw.unresolvedEffects);
  const effectsRaw = effectsKnown ? raw.unresolvedEffects : [];
  if (raw.unresolvedEffects !== undefined && !Array.isArray(raw.unresolvedEffects)) {
    warnings.push({ key: "wbHandoffWarnEffectsType", params: {} });
  }
  if (!effectsKnown) missingFields += 1;
  let effectsCapped = false;
  if (effectsRaw.length > HANDOFF_MAX_UNRESOLVED_EFFECTS) {
    effectsCapped = true;
    displayTruncated = true;
  }
  const unresolvedEffects = effectsRaw.slice(0, HANDOFF_MAX_UNRESOLVED_EFFECTS).map((item) => text(item, HANDOFF_MAX_REF_CHARS));
  if (effectsCapped) warnings.push({ key: "wbHandoffWarnEffectsCapped", params: { shown: HANDOFF_MAX_UNRESOLVED_EFFECTS, total: effectsRaw.length } });
  if (missingIdsCapped) warnings.push({ key: "wbHandoffWarnMissingCapped", params: { shown: HANDOFF_MAX_MISSING_ASSERTIONS, total: missingIdsRaw.length } });
  if (approvalsCapped) warnings.push({ key: "wbHandoffWarnApprovalsCapped", params: { max: HANDOFF_MAX_APPROVALS } });
  if (digestsCapped) warnings.push({ key: "wbHandoffWarnDigestsCapped", params: { max: HANDOFF_MAX_MANIFEST_DIGESTS } });
  if (cutText) warnings.push({ key: "wbHandoffWarnTextCut", params: {} });
  if (missingFields) warnings.push({ key: "wbHandoffWarnMissingFields", params: { count: missingFields } });
  if (raw.truncated === true) {
    displayTruncated = true;
    warnings.push({ key: "wbHandoffWarnTruncated", params: {} });
  }
  if (manifestTruncated && manifestsSource.truncated) {
    warnings.push({ key: "wbHandoffWarnManifestsTruncated", params: {} });
  }
  const preview = {
    handoffId: requiredText(raw.handoffId, 128),
    fromRunId: requiredText(raw.fromRunId, 128),
    fromEpoch: requiredText(raw.fromEpoch, 32),
    fromGoalVersion: requiredText(raw.fromGoalVersion, 32),
    toRunId: requiredText(raw.toRunId, 128),
    toEpoch: requiredText(raw.toEpoch, 32),
    toGoalVersion: requiredText(raw.toGoalVersion, 32),
    priorWorkspaceRev: text(raw.priorWorkspaceRev, 128),
    priorBundleId: text(raw.priorBundleId, 128),
    priorBundleRef: text(raw.priorBundleRef, 128),
    priorArtifactRef: text(raw.priorArtifactRef, 128),
    priorBundleEligible:
      typeof raw.priorBundleEligible === "boolean" ? raw.priorBundleEligible : null,
    priorBundleDigest: text(raw.priorBundleDigest, 128),
    assertions: assertionSummary,
    priorApprovals,
    priorApprovalCount,
    manifestCount,
    manifestDigests,
    manifestTruncated,
    instructionRefs,
    unresolvedEffects,
    unresolvedEffectsKnown: effectsKnown,
    priorBundleEligibleKnown: typeof raw.priorBundleEligible === "boolean",
    truncatedKnown: typeof raw.truncated === "boolean" || displayTruncated,
    handoffDigest: requiredText(raw.handoffDigest, 128),
    createdAt: requiredText(raw.createdAt, 64),
    truncated: displayTruncated,
  };
  return { status: "ok", preview, warnings };
}

export function normalizeHandoffForTask(raw, task = null) {
  const normalized = normalizeHandoff(raw);
  if (
    normalized.status === "ok" &&
    isPlainObject(task) &&
    typeof task.currentRunId === "string" &&
    task.currentRunId &&
    normalized.preview.toRunId !== "—" &&
    normalized.preview.toRunId !== task.currentRunId
  ) {
    normalized.warnings.push({
      key: "wbHandoffWarnRunMismatch",
      params: { toRunId: normalized.preview.toRunId, currentRunId: singleLine(task.currentRunId, 128) },
    });
  }
  return normalized;
}

export function handoffSignature(normalized) {
  if (!isPlainObject(normalized)) return "";
  return JSON.stringify({
    status: normalized.status || "",
    reason: normalized.reason || "",
    preview: normalized.preview || null,
    warnings: normalized.warnings || [],
  });
}
