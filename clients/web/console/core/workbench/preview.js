/*
 * Approval workspace preview normalization: bounded diff/file rows, advisory
 * warnings and a stable display signature.
 *
 * Pure (no DOM/network/storage); moved verbatim from workbench.js.
 */

import {
  PREVIEW_MAX_DIFF_CHARS,
  PREVIEW_MAX_DIFF_LINES,
  PREVIEW_MAX_FILES,
  PREVIEW_MAX_TOTAL_DIFF_CHARS,
  isPlainObject,
} from "./model.js";

/* Approval preview (advisory, bounded, textContent only) ---------------- */

export function truncatePreviewField(value, max = 512) {
  if (typeof value !== "string") return value;
  return value.length > max ? `${value.slice(0, max - 3)}…` : value;
}

export function previewRedactionCount(value) {
  if (typeof value === "number" && Number.isFinite(value) && value >= 0) {
    return Math.floor(value);
  }
  if (typeof value === "string" && value.trim()) {
    const parsed = Number(value);
    if (Number.isFinite(parsed) && parsed >= 0) return Math.floor(parsed);
  }
  if (Array.isArray(value)) return value.length;
  if (isPlainObject(value)) {
    if (typeof value.count === "number" && Number.isFinite(value.count) && value.count >= 0) {
      return Math.floor(value.count);
    }
    if (Array.isArray(value.patterns)) return value.patterns.length;
    return Object.keys(value).length;
  }
  return 0;
}

export function boundPreviewDiff(diff) {
  const source = typeof diff === "string" ? diff : "";
  const hardLimit = PREVIEW_MAX_DIFF_CHARS * 2;
  const hardTruncated = source.length > hardLimit;
  const safeSource = hardTruncated ? source.slice(0, hardLimit) : source;
  const lines = safeSource.split(/\r?\n/);
  let truncated = hardTruncated || lines.length > PREVIEW_MAX_DIFF_LINES;
  let shown = lines.slice(0, PREVIEW_MAX_DIFF_LINES).join("\n");
  if (shown.length > PREVIEW_MAX_DIFF_CHARS) {
    shown = shown.slice(0, PREVIEW_MAX_DIFF_CHARS);
    truncated = true;
  }
  return { text: shown, truncated };
}

export function normalizePreviewFile(entry) {
  if (!isPlainObject(entry)) return null;
  let issues = 0;
  let path = "(missing path)";
  if (typeof entry.path === "string" && entry.path) {
    path = truncatePreviewField(entry.path);
  } else {
    issues += 1;
  }
  let status = "UNKNOWN";
  if (typeof entry.status === "string" && entry.status.trim()) {
    status = truncatePreviewField(entry.status.trim(), 64);
  } else {
    issues += 1;
  }
  let additions = 0;
  if (typeof entry.additions === "number" && Number.isFinite(entry.additions) && entry.additions >= 0) {
    additions = Math.floor(entry.additions);
  } else {
    issues += 1;
  }
  let deletions = 0;
  if (typeof entry.deletions === "number" && Number.isFinite(entry.deletions) && entry.deletions >= 0) {
    deletions = Math.floor(entry.deletions);
  } else {
    issues += 1;
  }
  let diff = "";
  if (typeof entry.diff === "string") {
    diff = entry.diff;
  } else if (entry.diff !== undefined && entry.diff !== null) {
    issues += 1;
  }
  const bounded = boundPreviewDiff(diff);
  return {
    path,
    status,
    additions,
    deletions,
    binary: Boolean(entry.binary),
    protected: Boolean(entry.protected),
    outsideAllow: Boolean(entry.outsideAllow),
    truncated: Boolean(entry.truncated),
    diffText: bounded.text,
    diffTruncated: bounded.truncated,
    diffBudgetOmitted: false,
    issues,
  };
}

export function normalizeApprovalPreview(raw, boundFacts = {}) {
  if (!isPlainObject(raw)) {
    return { status: "malformed", reason: "preview is not an object", warnings: [] };
  }
  if (!Array.isArray(raw.files)) {
    return { status: "malformed", reason: "preview.files is missing or not an array", warnings: [] };
  }
  const warnings = [];
  const fileCountValid =
    typeof raw.fileCount === "number" && Number.isInteger(raw.fileCount) && raw.fileCount >= 0;
  const preview = {
    schemaVersion: typeof raw.schemaVersion === "string" ? truncatePreviewField(raw.schemaVersion, 128) : "",
    workspaceRev: typeof raw.workspaceRev === "string" ? truncatePreviewField(raw.workspaceRev) : "",
    baselineDigest: typeof raw.baselineDigest === "string" ? truncatePreviewField(raw.baselineDigest) : "",
    generatedAt: typeof raw.generatedAt === "string" ? truncatePreviewField(raw.generatedAt) : "",
    previewDigest: typeof raw.previewDigest === "string" ? truncatePreviewField(raw.previewDigest) : "",
    truncated: Boolean(raw.truncated),
    fileCount: fileCountValid ? raw.fileCount : raw.files.length,
    redactions: previewRedactionCount(raw.redactions),
    providedFileEntries: raw.files.length,
    files: [],
    additions: 0,
    deletions: 0,
    malformedFiles: 0,
    fieldIssues: 0,
    filesCapped: raw.files.length > PREVIEW_MAX_FILES,
    diffCappedFiles: 0,
    diffBudgetSkipped: 0,
  };
  if (preview.schemaVersion && preview.schemaVersion !== "1") {
    warnings.push({ key: "wbPreviewWarnSchema", params: { version: preview.schemaVersion } });
  }
  if (!preview.workspaceRev) warnings.push({ key: "wbPreviewWarnNoWorkspaceRev", params: {} });
  if (!preview.generatedAt) warnings.push({ key: "wbPreviewWarnNoGeneratedAt", params: {} });
  if (!fileCountValid) {
    warnings.push({ key: "wbPreviewWarnFileCountInvalid", params: {} });
  } else if (raw.fileCount !== raw.files.length) {
    warnings.push({ key: "wbPreviewWarnFileCountMismatch", params: { count: raw.fileCount, entries: raw.files.length } });
  }
  let totalDiffChars = 0;
  for (const entry of raw.files.slice(0, PREVIEW_MAX_FILES)) {
    const normalized = normalizePreviewFile(entry);
    if (!normalized) {
      preview.malformedFiles += 1;
      continue;
    }
    if (normalized.issues > 0) preview.fieldIssues += normalized.issues;
    if (normalized.diffTruncated) preview.diffCappedFiles += 1;
    if (
      normalized.diffText &&
      totalDiffChars + normalized.diffText.length > PREVIEW_MAX_TOTAL_DIFF_CHARS
    ) {
      normalized.diffText = "";
      normalized.diffTruncated = true;
      normalized.diffBudgetOmitted = true;
      preview.diffBudgetSkipped += 1;
    } else {
      totalDiffChars += normalized.diffText.length;
    }
    preview.files.push(normalized);
    preview.additions += normalized.additions;
    preview.deletions += normalized.deletions;
  }
  if (preview.malformedFiles) warnings.push({ key: "wbPreviewWarnMalformedFiles", params: { count: preview.malformedFiles } });
  if (preview.fieldIssues) warnings.push({ key: "wbPreviewWarnFieldIssues", params: { count: preview.fieldIssues } });
  if (preview.filesCapped) warnings.push({ key: "wbPreviewWarnFilesCapped", params: { shown: PREVIEW_MAX_FILES, total: raw.files.length } });
  if (preview.diffCappedFiles) warnings.push({ key: "wbPreviewWarnDiffCapped", params: { files: preview.diffCappedFiles, lines: PREVIEW_MAX_DIFF_LINES, chars: PREVIEW_MAX_DIFF_CHARS } });
  if (preview.diffBudgetSkipped) warnings.push({ key: "wbPreviewWarnDiffBudget", params: { chars: PREVIEW_MAX_TOTAL_DIFF_CHARS, skipped: preview.diffBudgetSkipped } });
  if (preview.truncated) warnings.push({ key: "wbPreviewWarnTruncated", params: {} });
  const boundWorkspaceRev = isPlainObject(boundFacts) && typeof boundFacts.workspaceRev === "string" ? boundFacts.workspaceRev : "";
  if (preview.workspaceRev && boundWorkspaceRev && preview.workspaceRev !== boundWorkspaceRev) {
    warnings.push({ key: "wbPreviewWarnWorkspaceMismatch", params: { preview: preview.workspaceRev, bound: boundWorkspaceRev } });
  }
  if (preview.redactions > 0) warnings.push({ key: "wbPreviewWarnRedactions", params: { count: preview.redactions } });
  const protectedCount = preview.files.filter((file) => file.protected).length;
  const outsideCount = preview.files.filter((file) => file.outsideAllow).length;
  if (protectedCount || outsideCount) {
    warnings.push({ key: "wbPreviewWarnFlags", params: { protected: protectedCount, outside: outsideCount } });
  }
  return { status: "ok", preview, warnings };
}

export function previewSignature(normalized) {
  if (!isPlainObject(normalized)) return "";
  return JSON.stringify({
    status: normalized.status || "",
    reason: normalized.reason || "",
    preview: normalized.preview || null,
    warnings: normalized.warnings || [],
  });
}
