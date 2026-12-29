// Tie review memory, anchors and decision annotations to one approval revision.

import {
  createReviewMemory, DIFF_NARROW_MAX, reviewMemoryKey, annotationsFromReviewComments,
  REVIEW_ANNOTATION_TOTAL_MAX_BYTES, REVIEW_ANNOTATION_MAX_COUNT, parseFileDiff,
  foldFileHunks, normalizeSelection, rowPrimaryLine, formatCommentAnchor,
  commentAnchorLabel, REVIEW_COMMENTS_MAX,
} from "../core/review.js";
import { approvalGovernance } from "../core/workbench.js";
import { wbApprovalPreviewFor } from "../panels/approval-detail.js";
import { t } from "../shell/language.js";

function reviewIsNarrow() {
  try {
    return Number(globalThis.innerWidth) > 0 && Number(globalThis.innerWidth) <= DIFF_NARROW_MAX;
  } catch {
    return false;
  }
}

function reviewAnnotationError(error) {
  const code = error && error.code;
  if (code === "TOO_LARGE") {
    return {
      code: "ANNOTATIONS_TOO_LARGE",
      key: "wbErrorAnnotationsTooLarge",
      params: { bytes: String(error.bytes || 0), max: String(REVIEW_ANNOTATION_TOTAL_MAX_BYTES) },
    };
  }
  if (code === "TOO_MANY") {
    return {
      code: "ANNOTATIONS_TOO_MANY",
      key: "wbErrorAnnotationsTooMany",
      params: { max: String(REVIEW_ANNOTATION_MAX_COUNT) },
    };
  }
  if (code === "BODY_TOO_LONG") {
    return { code: "ANNOTATIONS_BODY_TOO_LONG", key: "wbErrorAnnotationsBodyTooLong", params: { max: "500" } };
  }
  return { code: "ANNOTATIONS_INVALID", key: "wbErrorAnnotationsAnchor", params: {} };
}

function reviewParsedFiles(preview) {
  const files = preview && Array.isArray(preview.files) ? preview.files : [];
  return files.map((file, fileIndex) => ({
    fileIndex,
    file,
    path: String(file.path || ""),
    parsed: parseFileDiff(file.diffText || ""),
  }));
}

/** Fold key hiding `rowIndex` in a hunk, or "" when the row is visible. */
function reviewFoldKeyForRow(entry, hunkIndex, rowIndex) {
  if (!entry || !Number.isInteger(hunkIndex) || !Number.isInteger(rowIndex)) return "";
  const hunk = entry.parsed.hunks.find((h) => h.index === hunkIndex);
  if (!hunk) return "";
  let i = 0;
  while (i < hunk.rows.length) {
    if (hunk.rows[i].type !== "context") {
      i += 1;
      continue;
    }
    let j = i;
    while (j < hunk.rows.length && hunk.rows[j].type === "context") j += 1;
    const run = hunk.rows.slice(i, j);
    if (run.length > 4) {
      const hidden = run.slice(1, -1);
      if (rowIndex >= hidden[0].rowIndex && rowIndex <= hidden[hidden.length - 1].rowIndex) {
        return `${hunk.index}:${run[0].rowIndex}`;
      }
    }
    i = j;
  }
  return "";
}

/** Ordered visible row indexes for a hunk under the current fold state. */
function reviewVisibleRowIndexes(entry, hunkIndex, mem) {
  if (!entry) return [];
  const expanded = reviewExpandedFoldsFor(entry, mem);
  const folded = foldFileHunks(entry.parsed, { expanded });
  const hunk = folded.find((h) => h.hunkIndex === hunkIndex);
  return hunk ? hunk.rows.filter((r) => r.type !== "fold").map((r) => r.rowIndex) : [];
}

/** Ensure folds hiding a selection anchor/composer endpoint are expanded. */
function reviewEnsureRowVisible(mem, entry, hunkIndex, rowIndex) {
  const key = reviewFoldKeyForRow(entry, hunkIndex, rowIndex);
  if (!key) return;
  if (!Array.isArray(mem.expandedFolds)) mem.expandedFolds = [];
  if (!mem.expandedFolds.includes(key)) mem.expandedFolds.push(key);
}

function reviewExpandedFoldsFor(entry, mem) {
  const set = new Set(Array.isArray(mem.expandedFolds) ? mem.expandedFolds : []);
  const lineComments = mem.comments.filter((c) => c && c.kind === "line" && c.path === entry.path);
  const composer =
    mem.composer && mem.composer.kind === "line" && mem.composer.path === entry.path ? mem.composer : null;
  const targets = lineComments.map((c) => ({ hunkIndex: c.hunkIndex, rowIndex: c.endRow }));
  if (composer) {
    targets.push({ hunkIndex: composer.hunkIndex, rowIndex: composer.endRow });
    targets.push({ hunkIndex: composer.hunkIndex, rowIndex: composer.startRow });
  }
  for (const target of targets) {
    const key = reviewFoldKeyForRow(entry, target.hunkIndex, target.rowIndex);
    if (key) set.add(key);
  }
  return set;
}

function reviewFindRow(parsedFiles, path, hunkIndex, rowIndex) {
  const entry = parsedFiles.find((e) => e.path === path);
  if (!entry) return null;
  const hunk = entry.parsed.hunks.find((h) => h.index === hunkIndex);
  if (!hunk) return null;
  const row = hunk.rows.find((r) => r.rowIndex === rowIndex);
  return row ? { entry, hunk, row } : null;
}

function reviewSelectionForRows(parsedFiles, { path, hunkIndex, startRow, endRow }) {
  const start = reviewFindRow(parsedFiles, path, hunkIndex, startRow);
  const end = reviewFindRow(parsedFiles, path, hunkIndex, endRow);
  if (!start || !end) return null;
  const a = Math.min(startRow, endRow);
  const b = Math.max(startRow, endRow);
  return normalizeSelection({
    path,
    hunkIndex,
    startRow: a,
    endRow: b,
    startLine: rowPrimaryLine(a === startRow ? start.row : end.row),
    endLine: rowPrimaryLine(b === endRow ? end.row : start.row),
  });
}

function reviewAnchorFromSelection(selection) {
  const sel = normalizeSelection(selection);
  if (!sel) return null;
  return {
    kind: "line",
    path: sel.path,
    hunkIndex: sel.hunkIndex,
    startRow: sel.startRow,
    endRow: sel.endRow,
    startLine: sel.startLine,
    endLine: sel.endLine,
    anchorLabel: formatCommentAnchor(sel.path, sel.startLine, sel.endLine),
  };
}

function reviewAnchorFromComment(comment) {
  return {
    kind: comment.kind === "file" ? "file" : "line",
    path: comment.path,
    fileIndex: Number.isInteger(comment.fileIndex) ? comment.fileIndex : -1,
    hunkIndex: comment.hunkIndex,
    startRow: comment.startRow,
    endRow: comment.endRow,
    startLine: comment.startLine,
    endLine: comment.endLine,
    anchorLabel: commentAnchorLabel(comment),
  };
}

function reviewCommentForId(mem, id) {
  return (mem.comments || []).find((c) => c && c.id === id) || null;
}

function reviewComposerMatchesLine(composer, path, hunkIndex, rowIndex) {
  return Boolean(
    composer && composer.kind === "line" && composer.path === path && composer.hunkIndex === hunkIndex && composer.endRow === rowIndex
  );
}

function reviewComposerMatchesFile(composer, path) {
  return Boolean(composer && composer.kind === "file" && composer.path === path);
}

function reviewCommentErrorText(errorKey, params = {}) {
  if (!errorKey) return "";
  return t(errorKey, { max: String(REVIEW_COMMENTS_MAX), ...params });
}

export {
  reviewIsNarrow, reviewCommentErrorText, reviewCommentForId, reviewParsedFiles,
  reviewEnsureRowVisible, reviewAnchorFromComment, reviewAnchorFromSelection,
  reviewFindRow, reviewSelectionForRows, reviewVisibleRowIndexes,
  reviewComposerMatchesFile, reviewExpandedFoldsFor, reviewComposerMatchesLine,
  reviewAnnotationError,
};

export function createReviewContext({
  getWorkbench, workbenchTask, wbCurrentApprovalDetail, wbSelectedApprovalId,
  readWorkspace,
}) {
  /* ====================================================================== *
   * Stage 7A Orca-style review UI: rich diff viewer (parsed from the existing
   * bounded preview.files[].diffText; no new API), in-memory line/file
   * comments, viewed progress, batch apply, and the mobile comment sheet.
   * Comments are session-only; no server/storage persistence; decisions keep
   * their existing body/idempotency semantics (7B reason wiring is deferred).
   * ====================================================================== */

  function reviewUiState() {
    const wb = getWorkbench();
    if (!wb.review || typeof wb.review !== "object") wb.review = createReviewMemory("");
    return wb.review;
  }

  function reviewActiveApprovalId(task = workbenchTask()) {
    if (!task) return "";
    const detail = wbCurrentApprovalDetail(task);
    if (detail && detail.approvalId) return detail.approvalId;
    return wbSelectedApprovalId(task) || "";
  }

  function reviewContextFor(task, approvalId = "", options = {}) {
    const state = readWorkspace();
    const current = task || workbenchTask();
    const id = String(approvalId || reviewActiveApprovalId(current) || "");
    let raw = options.raw || null;
    if (!raw && current) {
      const detail = wbCurrentApprovalDetail(current);
      if (detail && (!id || detail.approvalId === id)) raw = detail;
    }
    const gov = options.gov || (raw && current ? approvalGovernance(raw, { task: current, actor: state.actor, now: Date.now() }) : null);
    const approvalIdClean = (gov && gov.approvalId) || id;
    const previewInfo = raw ? wbApprovalPreviewFor(raw) : null;
    const preview =
      previewInfo && previewInfo.hasPreview && previewInfo.normalized && previewInfo.normalized.status === "ok"
        ? previewInfo.normalized.preview
        : null;
    const boundDigest = (gov && gov.boundDigest) || "";
    const filePaths = preview && Array.isArray(preview.files) ? preview.files.map((f) => f.path) : [];
    const key = reviewMemoryKey(
      current ? current.taskId : "",
      approvalIdClean,
      boundDigest,
      preview ? preview.previewDigest : "",
      filePaths
    );
    return { task: current, approvalId: approvalIdClean, gov, raw, previewInfo, preview, boundDigest, key };
  }

  /**
   * Stage 15 / 5B v0: map the current session's unresolved, non-empty,
   * line-anchored 7A comments to the pinned annotations[] payload. Pure read;
   * nothing is saved until the decision POST succeeds and the server refetch
   * returns the confirmed decision. File-level/resolved comments stay drafts.
   */
  function reviewDecisionAnnotationsFor(task, approval) {
    if (!task || !approval) return { ok: true, annotations: [], count: 0, bytes: 0, skipped: {} };
    const ctx = reviewContextFor(task, approval.approvalId, { raw: approval });
    const mem = reviewMemoryFor(ctx);
    const plan = annotationsFromReviewComments(mem.comments, reviewParsedFiles(ctx.preview), {
      previewDigest: ctx.preview && ctx.preview.previewDigest ? ctx.preview.previewDigest : "",
    });
    // Keep the exact memory object used for mapping so a successful decision can
    // remove only the submitted comments (failed/pending never reaches this).
    return { ...plan, memory: mem };
  }

  function reviewMemoryFor(ctx) {
    const mem = reviewUiState();
    if (!mem.key || mem.key !== ctx.key) {
      const fresh = createReviewMemory(ctx.key);
      Object.assign(mem, fresh, {
        wrap: false,
        whitespace: false,
        mode: "unified",
        collapsedFiles: [],
        expandedFolds: [],
        changeCursor: "",
        narrow: null,
        status: "",
        statusParams: null,
      });
    }
    if (!Array.isArray(mem.comments)) mem.comments = [];
    if (!Array.isArray(mem.viewed)) mem.viewed = [];
    if (!Array.isArray(mem.collapsedFiles)) mem.collapsedFiles = [];
    if (!Array.isArray(mem.expandedFolds)) mem.expandedFolds = [];
    if (typeof mem.wrap !== "boolean") mem.wrap = false;
    if (typeof mem.whitespace !== "boolean") mem.whitespace = false;
    if (mem.mode !== "split" && mem.mode !== "unified") mem.mode = "unified";
    mem.narrow = reviewIsNarrow();
    return mem;
  }

  return {
    reviewMemoryFor, reviewContextFor, reviewUiState, reviewActiveApprovalId,
    reviewDecisionAnnotationsFor,
  };
}
