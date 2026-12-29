/*
 * Stage 7A pure review helpers: unified-diff parsing/folding, whitespace and
 * mode helpers, in-memory line/file-anchored comments, viewed progress, batch
 * composition, and pending-approval queue helpers. No DOM, no network, no
 * storage; server remains authoritative and comments are session-only.
 */

import { composeReviewNote, flattenReviewNote } from "./control.js";

export const REVIEW_COMMENT_MAX_CHARS = 500;
export const REVIEW_COMMENTS_MAX = 12;
export const REVIEW_COMMENT_TOTAL_MAX_CHARS = 6000;
export const REVIEW_COMMENT_MAX_ROWS = 400;
export const UNCHANGED_FOLD_THRESHOLD = 4;
export const DIFF_NARROW_MAX = 700;

/* --------------------------------------------------------- unified diff */

function stripDiffPrefixes(path) {
  return String(path || "").replace(/^[ab]\//, "");
}

function parseHunkHeader(line) {
  const match = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$/.exec(line);
  if (!match) return null;
  return {
    oldStart: Number(match[1]),
    oldLines: match[2] === undefined ? 1 : Number(match[2]),
    newStart: Number(match[3]),
    newLines: match[4] === undefined ? 1 : Number(match[4]),
    section: String(match[5] || "").trim(),
  };
}

/**
 * Parse one file's bounded unified diffText into hunks/rows. Never throws;
 * malformed or non-hunk text is reported honestly via `malformed`/`unparsed`.
 */
export function parseFileDiff(diffText) {
  const text = typeof diffText === "string" ? diffText : "";
  const rawLines = text.split(/\r?\n/);
  if (rawLines.length && rawLines[rawLines.length - 1] === "" && /\n$/.test(text)) rawLines.pop();
  const hunks = [];
  const unparsed = [];
  let current = null;
  let oldLine = 0;
  let newLine = 0;
  let additions = 0;
  let deletions = 0;
  let malformed = false;
  let rowCount = 0;
  let truncatedRows = false;
  const headerMeta = { oldPath: "", newPath: "", renameFrom: "", renameTo: "", binaryHint: false };

  const pushUnparsed = (line, kind = "raw") => {
    if (unparsed.length < 80) unparsed.push({ type: kind, text: String(line).slice(0, 400) });
    malformed = true;
  };

  for (const line of rawLines) {
    if (/^diff --git /.test(line)) {
      current = null;
      continue;
    }
    if (line.startsWith("--- ")) {
      headerMeta.oldPath = stripDiffPrefixes(line.slice(4).trim().split(/\t/)[0]);
      current = null;
      continue;
    }
    if (line.startsWith("+++ ")) {
      headerMeta.newPath = stripDiffPrefixes(line.slice(4).trim().split(/\t/)[0]);
      current = null;
      continue;
    }
    if (/^(index |new file mode |deleted file mode |old mode |new mode |similarity index |dissimilarity index |rename from |rename to |copy from |copy to )/.test(line)) {
      if (/^rename from /.test(line)) headerMeta.renameFrom = line.slice(12).trim();
      if (line.startsWith("rename to ")) headerMeta.renameTo = line.slice(10).trim();
      current = null;
      continue;
    }
    if (/^(Binary files |GIT binary patch)/.test(line)) {
      headerMeta.binaryHint = true;
      if (unparsed.length < 80) unparsed.push({ type: "binary", text: line.slice(0, 400) });
      current = null;
      continue;
    }
    const header = parseHunkHeader(line);
    if (header) {
      current = {
        index: hunks.length,
        header: line.slice(0, 400),
        oldStart: header.oldStart,
        oldLines: header.oldLines,
        newStart: header.newStart,
        newLines: header.newLines,
        section: header.section.slice(0, 200),
        rows: [],
      };
      hunks.push(current);
      oldLine = header.oldStart;
      newLine = header.newStart;
      continue;
    }
    if (!current) {
      if (line.trim() === "") continue;
      pushUnparsed(line);
      continue;
    }
    if (line.startsWith("\\ No newline at end of file")) {
      const prev = current.rows[current.rows.length - 1];
      if (prev) prev.noNewline = true;
      else pushUnparsed(line);
      continue;
    }
    const marker = line[0];
    if (marker === " " || marker === "+" || marker === "-") {
      if (rowCount >= REVIEW_COMMENT_MAX_ROWS) {
        truncatedRows = true;
        continue;
      }
      const type = marker === "+" ? "add" : marker === "-" ? "del" : "context";
      const row = {
        type,
        text: line.slice(1).slice(0, 2000),
        oldLine: type === "add" ? null : oldLine++,
        newLine: type === "del" ? null : newLine++,
        noNewline: false,
        hunkIndex: current.index,
        rowIndex: current.rows.length,
      };
      current.rows.push(row);
      rowCount += 1;
      if (type === "add") additions += 1;
      else if (type === "del") deletions += 1;
      continue;
    }
    pushUnparsed(line);
  }

  // If hunks had declared longer ranges than rows found (truncated body), mark
  // truncated so the UI can show an honest notice.
  for (const hunk of hunks) {
    const oldSeen = hunk.rows.filter((r) => r.oldLine !== null).length;
    const newSeen = hunk.rows.filter((r) => r.newLine !== null).length;
    if (oldSeen < hunk.oldLines || newSeen < hunk.newLines) hunk.truncated = true;
  }
  const binary = headerMeta.binaryHint;
  const hasHunks = hunks.length > 0;
  if (text.trim() && !hasHunks && !binary) malformed = true;
  return {
    text,
    hunks,
    unparsed,
    additions,
    deletions,
    hunkCount: hunks.length,
    binary,
    malformed,
    hasHunks,
    truncatedRows,
    headerMeta,
  };
}

/** Primary line number for an anchor/selection: new line when present, else old. */
export function rowPrimaryLine(row) {
  if (!row) return 0;
  return row.newLine !== null && row.newLine !== undefined ? row.newLine : row.oldLine !== null && row.oldLine !== undefined ? row.oldLine : 0;
}

/** Anchor label for a path + inclusive line range (or file-level path). */
export function formatCommentAnchor(path, startLine, endLine) {
  const clean = String(path || "").trim();
  if (!clean) return "";
  const start = Number.isInteger(startLine) && startLine > 0 ? startLine : 0;
  const end = Number.isInteger(endLine) && endLine > 0 ? endLine : start;
  if (!start) return clean;
  if (start === end) return `${clean}:L${start}`;
  return `${clean}:L${Math.min(start, end)}-L${Math.max(start, end)}`;
}

/** Changes (add/del rows) in file/hunk order, for F7/Shift+F7 navigation. */
export function collectChanges(parsedFiles) {
  const out = [];
  for (const entry of Array.isArray(parsedFiles) ? parsedFiles : []) {
    if (!entry || !entry.parsed || !Array.isArray(entry.parsed.hunks)) continue;
    for (const hunk of entry.parsed.hunks) {
      for (const row of hunk.rows) {
        if (row.type === "add" || row.type === "del") {
          out.push({
            fileIndex: entry.fileIndex,
            path: entry.path,
            hunkIndex: hunk.index,
            rowIndex: row.rowIndex,
            type: row.type,
            line: rowPrimaryLine(row),
            key: `${entry.fileIndex}:${hunk.index}:${row.rowIndex}`,
          });
        }
      }
    }
  }
  return out;
}

export function changeIndexFor(change, changes) {
  const list = Array.isArray(changes) ? changes : [];
  const key = change && change.key ? change.key : "";
  const found = list.findIndex((item) => item.key === key);
  return found >= 0 ? found : -1;
}

/** Next/previous change with wrap-around; dir = 1 (F7) or -1 (Shift+F7). */
export function stepChangeIndex(currentIndex, total, dir = 1) {
  const count = Number.isInteger(total) && total > 0 ? total : 0;
  if (!count) return -1;
  const cur = Number.isInteger(currentIndex) ? currentIndex : -1;
  if (cur < 0 || cur >= count) return dir < 0 ? count - 1 : 0;
  return (cur + dir + count) % count;
}

/**
 * Fold long unchanged (context) runs inside each hunk. Changes are never
 * folded; hidden context rows carry their original rowIndex for expansion.
 * Returns [{hunkIndex, rows:[...displayRows]}] where displayRows are original
 * rows plus `type:"fold"` entries {foldKey, count, hiddenRows}.
 */
export function foldHunkRows(hunk, { threshold = UNCHANGED_FOLD_THRESHOLD, expanded = null } = {}) {
  const expandedSet = expanded instanceof Set ? expanded : new Set(Array.isArray(expanded) ? expanded : []);
  const rows = Array.isArray(hunk && hunk.rows) ? hunk.rows : [];
  const out = [];
  let i = 0;
  while (i < rows.length) {
    const row = rows[i];
    if (row.type !== "context") {
      out.push(row);
      i += 1;
      continue;
    }
    let j = i;
    while (j < rows.length && rows[j].type === "context") j += 1;
    const run = rows.slice(i, j);
    const foldKey = `${hunk.index}:${run[0].rowIndex}`;
    if (run.length > threshold && !expandedSet.has(foldKey)) {
      // Keep one boundary context row on each side so changes stay readable.
      out.push(run[0]);
      const hidden = run.slice(1, -1);
      out.push({
        type: "fold",
        foldKey,
        hunkIndex: hunk.index,
        count: hidden.length,
        hiddenRows: hidden,
        beforeRowIndex: run[0].rowIndex,
      });
      out.push(run[run.length - 1]);
    } else {
      out.push(...run);
    }
    i = j;
  }
  return { hunkIndex: hunk.index, rows: out };
}

/** Fold every hunk of every parsed file; returns per-file display hunks. */
export function foldFileHunks(parsed, { threshold = UNCHANGED_FOLD_THRESHOLD, expanded = null } = {}) {
  const hunks = parsed && Array.isArray(parsed.hunks) ? parsed.hunks : [];
  return hunks.map((hunk) => {
    const folded = foldHunkRows(hunk, { threshold, expanded });
    return { hunkIndex: hunk.index, header: hunk.header, section: hunk.section, rows: folded.rows, truncated: Boolean(hunk.truncated) };
  });
}

/** Visualize whitespace for the whitespace toggle (spaces → ·, tabs → →). */
export function visualizeWhitespace(text) {
  return String(text == null ? "" : text).replace(/\t/g, "→").replace(/ /g, "·");
}

/** Narrow screens force unified; split is only honored above DIFF_NARROW_MAX. */
export function effectiveDiffMode(requested, viewportWidth, narrowMax = DIFF_NARROW_MAX) {
  const width = Number(viewportWidth);
  const narrow = Number.isFinite(width) && width > 0 && width <= narrowMax;
  if (narrow) return "unified";
  return requested === "split" ? "split" : "unified";
}

/* ------------------------------------------------------------- comments */

function cleanCommentBlock(value) {
  let text = value === null || value === undefined ? "" : String(value);
  text = text.replace(/\r\n?/g, "\n");
  text = text.replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g, "");
  text = text.replace(/[ \t]+$/gm, "").replace(/\n{3,}/g, "\n\n").replace(/^\s+|\s+$/g, "");
  return text;
}

export function normalizeReviewCommentText(raw) {
  const cleaned = cleanCommentBlock(raw);
  const tooLong = cleaned.length > REVIEW_COMMENT_MAX_CHARS;
  const text = tooLong ? cleaned.slice(0, REVIEW_COMMENT_MAX_CHARS) : cleaned;
  return { text, error: tooLong ? "TOO_LONG" : cleaned ? "" : "EMPTY", length: text.length, inputLength: cleaned.length };
}

/** Session memory key: task + approval + boundDigest + previewDigest/paths. */
export function reviewMemoryKey(taskId, approvalId, boundDigest, previewDigest = "", filePaths = []) {
  const paths = Array.isArray(filePaths) ? filePaths.join("|") : "";
  const preview = previewDigest || (paths ? `paths:${paths}` : "none");
  return `${String(taskId || "")}::${String(approvalId || "")}::${String(boundDigest || "")}::${preview}`;
}

export function createReviewMemory(key = "") {
  return { key, comments: [], viewed: [], nextId: 1, selection: null, composer: null, batchOpen: false };
}

export function totalCommentChars(comments) {
  return (Array.isArray(comments) ? comments : []).reduce((sum, c) => sum + String((c && c.text) || "").length, 0);
}

export function commentAnchorLabel(comment) {
  if (!comment) return "";
  if (comment.kind === "file") return String(comment.path || "");
  return formatCommentAnchor(comment.path, comment.startLine, comment.endLine);
}

/**
 * Add a line/file-anchored comment. `input`: {kind, path, startLine, endLine,
 * hunkIndex, startRow, endRow, text}. Enforces plain-text ≤500, 12 comments and
 * bounded total characters.
 */
export function addReviewComment(memory, input, { now = Date.now() } = {}) {
  const state = memory && typeof memory === "object" ? memory : createReviewMemory();
  if (!Array.isArray(state.comments)) state.comments = [];
  if (!Number.isInteger(state.nextId) || state.nextId < 1) state.nextId = state.comments.length + 1;
  const comment = input && typeof input === "object" ? input : {};
  const path = String(comment.path || "").trim().slice(0, 512);
  if (!path) return { ok: false, error: "PATH_EMPTY", comment: null };
  const kind = comment.kind === "file" ? "file" : "line";
  let startLine = 0;
  let endLine = 0;
  let startRow = -1;
  let endRow = -1;
  let hunkIndex = -1;
  if (kind === "line") {
    if (comment.startLine !== undefined && comment.endLine !== undefined) {
      startLine = Number(comment.startLine);
      endLine = Number(comment.endLine);
      if (!Number.isFinite(startLine) || !Number.isFinite(endLine) || startLine < 1 || endLine < 1) {
        return { ok: false, error: "RANGE_INVALID", comment: null };
      }
      if (startLine > endLine) [startLine, endLine] = [endLine, startLine];
      startRow = Number.isInteger(comment.startRow) ? comment.startRow : -1;
      endRow = Number.isInteger(comment.endRow) ? comment.endRow : -1;
      hunkIndex = Number.isInteger(comment.hunkIndex) ? comment.hunkIndex : -1;
    } else {
      return { ok: false, error: "RANGE_INVALID", comment: null };
    }
  }
  const normalized = normalizeReviewCommentText(comment.text);
  if (normalized.error === "EMPTY") return { ok: false, error: "EMPTY", comment: null };
  if (normalized.error === "TOO_LONG") return { ok: false, error: "TOO_LONG", comment: null };
  if (state.comments.length >= REVIEW_COMMENTS_MAX) return { ok: false, error: "TOO_MANY", comment: null };
  if (totalCommentChars(state.comments) + normalized.text.length > REVIEW_COMMENT_TOTAL_MAX_CHARS) {
    return { ok: false, error: "TOO_LONG", comment: null };
  }
  const entry = {
    id: `c${state.nextId}`,
    kind,
    path,
    fileIndex: Number.isInteger(comment.fileIndex) ? comment.fileIndex : -1,
    startLine: kind === "line" ? startLine : 0,
    endLine: kind === "line" ? endLine : 0,
    startRow: kind === "line" ? startRow : -1,
    endRow: kind === "line" ? endRow : -1,
    hunkIndex: kind === "line" ? hunkIndex : -1,
    text: normalized.text,
    resolved: false,
    createdAt: now,
    editedAt: 0,
  };
  state.nextId += 1;
  state.comments.push(entry);
  return { ok: true, error: "", comment: entry };
}

export function findReviewComment(memory, id) {
  const list = memory && Array.isArray(memory.comments) ? memory.comments : [];
  return list.find((c) => c && c.id === id) || null;
}

export function updateReviewComment(memory, id, rawText, { now = Date.now() } = {}) {
  const comment = findReviewComment(memory, id);
  if (!comment) return { ok: false, error: "NOT_FOUND", comment: null };
  const normalized = normalizeReviewCommentText(rawText);
  if (normalized.error === "EMPTY") return { ok: false, error: "EMPTY", comment: null };
  if (normalized.error === "TOO_LONG") return { ok: false, error: "TOO_LONG", comment: null };
  const others = (memory.comments || []).filter((c) => c && c.id !== id);
  if (totalCommentChars(others) + normalized.text.length > REVIEW_COMMENT_TOTAL_MAX_CHARS) {
    return { ok: false, error: "TOO_LONG", comment: null };
  }
  comment.text = normalized.text;
  comment.editedAt = now;
  return { ok: true, error: "", comment };
}

export function deleteReviewComment(memory, id) {
  if (!memory || !Array.isArray(memory.comments)) return false;
  const index = memory.comments.findIndex((c) => c && c.id === id);
  if (index < 0) return false;
  memory.comments.splice(index, 1);
  if (memory.selection && memory.selection.path && memory.composer && memory.composer.editingId === id) {
    memory.composer = null;
  }
  return true;
}

export function setReviewCommentResolved(memory, id, resolved) {
  const comment = findReviewComment(memory, id);
  if (!comment) return { ok: false, comment: null };
  comment.resolved = Boolean(resolved);
  return { ok: true, comment };
}

export function unresolvedReviewComments(memory) {
  return (memory && Array.isArray(memory.comments) ? memory.comments : []).filter((c) => c && !c.resolved);
}

export function resolvedReviewComments(memory) {
  return (memory && Array.isArray(memory.comments) ? memory.comments : []).filter((c) => c && c.resolved);
}

export function commentsForAnchor(memory, { path, kind = "line", hunkIndex = -1, endRow = -1 } = {}) {
  const list = memory && Array.isArray(memory.comments) ? memory.comments : [];
  return list.filter((c) => {
    if (!c || c.path !== path || c.kind !== kind) return false;
    if (kind === "file") return true;
    return c.hunkIndex === hunkIndex && c.endRow === endRow;
  });
}

/* --------------------------------------------------------- line selection */

export function normalizeSelection(selection) {
  if (!selection || typeof selection !== "object") return null;
  if (!selection.path || !Number.isInteger(selection.hunkIndex) || !Number.isInteger(selection.startRow) || !Number.isInteger(selection.endRow)) {
    return null;
  }
  const startRow = Math.min(selection.startRow, selection.endRow);
  const endRow = Math.max(selection.startRow, selection.endRow);
  // `anchorRow` remembers the original Shift-click anchor so repeated
  // Shift-clicks extend from that row in either direction (GitHub-style).
  const rawAnchor = Number.isInteger(selection.anchorRow) ? selection.anchorRow : startRow;
  const anchorRow = rawAnchor >= startRow && rawAnchor <= endRow ? rawAnchor : startRow;
  return {
    path: selection.path,
    hunkIndex: selection.hunkIndex,
    startRow,
    endRow,
    anchorRow,
    startLine: Number.isInteger(selection.startLine) ? selection.startLine : 0,
    endLine: Number.isInteger(selection.endLine) ? selection.endLine : 0,
  };
}

/** Click/shift-click selection within one hunk (range or single row). */
export function selectRow(selection, { path, hunkIndex, rowIndex, startRow, endRow, startLine, endLine }, { shift = false } = {}) {
  if (!path || !Number.isInteger(hunkIndex) || !Number.isInteger(rowIndex)) return normalizeSelection(selection);
  const prev = normalizeSelection(selection);
  const single = normalizeSelection({ path, hunkIndex, startRow: rowIndex, endRow: rowIndex, startLine, endLine });
  if (!shift || !prev || prev.path !== path || prev.hunkIndex !== hunkIndex) return single;
  // Anchor = remembered original click row (not necessarily startRow after an
  // upward extension); Shift-click extends in EITHER direction from the anchor.
  // Clicking the anchor itself collapses back to the single anchor row.
  const anchorRow = prev.anchorRow;
  if (rowIndex === anchorRow) return single;
  const anchorLine =
    anchorRow === prev.startRow ? prev.startLine : anchorRow === prev.endRow ? prev.endLine : prev.startLine;
  if (rowIndex > anchorRow) {
    return normalizeSelection({
      path,
      hunkIndex,
      startRow: anchorRow,
      endRow: rowIndex,
      anchorRow,
      startLine: anchorLine,
      endLine,
    });
  }
  return normalizeSelection({
    path,
    hunkIndex,
    startRow: rowIndex,
    endRow: anchorRow,
    anchorRow,
    startLine,
    endLine: anchorLine,
  });
}

/**
 * Next/previous VISIBLE row index in a hunk (skips rows hidden inside folded
 * context runs). `rowIndexes` is the ordered visible row list; returns -1 when
 * there is no further visible row in that direction.
 */
export function nextVisibleRow(rowIndexes, currentRow, dir = 1) {
  const list = [...new Set((Array.isArray(rowIndexes) ? rowIndexes : []).filter((n) => Number.isInteger(n)))].sort(
    (a, b) => a - b
  );
  if (!list.length || !Number.isInteger(currentRow)) return -1;
  if (dir > 0) {
    const next = list.find((row) => row > currentRow);
    return next === undefined ? -1 : next;
  }
  let prev = -1;
  for (const row of list) {
    if (row >= currentRow) break;
    prev = row;
  }
  return prev;
}

/** Extend selection by one row within the same hunk (keyboard/touch range). */
export function extendSelection(selection, { rowIndex, line = 0 }, dir = 1, maxRow = Number.MAX_SAFE_INTEGER) {
  const prev = normalizeSelection(selection);
  if (!prev) return null;
  const target = dir > 0 ? prev.endRow + 1 : prev.startRow - 1;
  if (target < 0 || target > maxRow) return prev;
  const a = Math.min(prev.startRow, target);
  const b = Math.max(prev.endRow, target);
  return normalizeSelection({
    path: prev.path,
    hunkIndex: prev.hunkIndex,
    startRow: a,
    endRow: b,
    anchorRow: prev.anchorRow,
    startLine: target < prev.startRow ? line || prev.startLine : prev.startLine,
    endLine: target > prev.endRow ? line || prev.endLine : prev.endLine,
  });
}

export function selectionContains(selection, { path, hunkIndex, rowIndex } = {}) {
  const sel = normalizeSelection(selection);
  if (!sel || sel.path !== path || sel.hunkIndex !== hunkIndex) return false;
  return rowIndex >= sel.startRow && rowIndex <= sel.endRow;
}

export function selectionAnchorLabel(selection) {
  const sel = normalizeSelection(selection);
  if (!sel) return "";
  return formatCommentAnchor(sel.path, sel.startLine || 0, sel.endLine || sel.startLine || 0);
}

/* --------------------------------------------------------------- viewed */

export function toggleViewed(memory, path) {
  const state = memory && typeof memory === "object" ? memory : createReviewMemory();
  if (!Array.isArray(state.viewed)) state.viewed = [];
  const clean = String(path || "");
  if (!clean) return false;
  const index = state.viewed.indexOf(clean);
  if (index >= 0) {
    state.viewed.splice(index, 1);
    return false;
  }
  state.viewed.push(clean);
  return true;
}

export function viewedProgress(files, viewed) {
  const list = Array.isArray(files) ? files : [];
  const paths = [];
  for (const file of list) {
    const p = String((file && file.path) || "");
    if (p && !paths.includes(p)) paths.push(p);
  }
  const viewedSet = new Set(Array.isArray(viewed) ? viewed : []);
  const viewedPaths = paths.filter((p) => viewedSet.has(p));
  const nextPath = paths.find((p) => !viewedSet.has(p)) || "";
  return { total: paths.length, viewed: viewedPaths.length, nextPath };
}

export function isFileViewed(viewed, path) {
  return Array.isArray(viewed) && viewed.includes(String(path || ""));
}

/* ---------------------------------------------------------------- batch */

/**
 * Compose the sendable review batch: freeform note + refs + unresolved
 * comments (resolved comments are excluded). Plain text; session-only.
 */
export function composeReviewBatch({ text = "", refs = [], comments = [], refsHeading = "References", commentsHeading = "Comments", commentsNote = "" } = {}) {
  const base = composeReviewNote({ text, refs, refsHeading });
  const unresolved = (Array.isArray(comments) ? comments : []).filter((c) => c && !c.resolved && String(c.text || "").trim());
  if (!unresolved.length) return base;
  const lines = [];
  for (const comment of unresolved.slice(0, REVIEW_COMMENTS_MAX)) {
    const anchor = commentAnchorLabel(comment) || "(anchor)";
    const body = String(comment.text || "")
      .split("\n")
      .map((line, index) => (index === 0 ? line : `  ${line}`))
      .join("\n");
    lines.push(`- ${anchor}: ${body}`);
  }
  const heading = `${commentsHeading}${commentsNote ? ` (${commentsNote})` : ""}:`;
  const block = `${heading}\n${lines.join("\n")}`;
  return base ? `${base}\n\n${block}` : block;
}

/** Single-line batch preview for compact summaries (bounded). */
export function flattenBatchSummary(note, comments, max = 160) {
  const parts = [];
  const cleanNote = cleanCommentBlock(note);
  if (cleanNote) parts.push(flattenReviewNote(cleanNote));
  for (const c of Array.isArray(comments) ? comments : []) {
    if (c && !c.resolved) parts.push(`${commentAnchorLabel(c)}: ${flattenReviewNote(c.text)}`);
  }
  const joined = parts.join(" · ");
  return joined.length > max ? `${joined.slice(0, max - 1)}…` : joined;
}

/* ------------------------------------------------------ pending queue */

/**
 * Summarize pending approvals for compact queue copy + next-pending cycling.
 * entries: [{approvalId, kind, state/effectiveState, deadlineMs}].
 */
export function pendingApprovalSummary(entries, { now = Date.now(), selectedId = "" } = {}) {
  const list = Array.isArray(entries) ? entries : [];
  const pending = list.filter((entry) => entry && String(entry.effectiveState || entry.state || "").toUpperCase() === "PENDING");
  const ids = pending.map((entry) => String(entry.approvalId || "")).filter(Boolean);
  const kinds = [];
  for (const entry of pending) {
    const kind = String(entry.kind || "").toUpperCase();
    if (kind && !kinds.includes(kind)) kinds.push(kind);
  }
  let earliestDeadlineMs = 0;
  for (const entry of pending) {
    const ms = Number(entry.deadlineMs);
    if (Number.isFinite(ms) && ms > 0 && (!earliestDeadlineMs || ms < earliestDeadlineMs)) earliestDeadlineMs = ms;
  }
  const currentIndex = ids.indexOf(String(selectedId || ""));
  let nextId = "";
  if (ids.length > 1) {
    nextId = currentIndex >= 0 ? ids[(currentIndex + 1) % ids.length] : ids[0];
    if (nextId === selectedId) nextId = ids.find((id) => id !== selectedId) || "";
  }
  return {
    pendingCount: pending.length,
    ids,
    kinds,
    nextId,
    earliestDeadlineMs,
    remainingMs: earliestDeadlineMs ? Math.max(0, earliestDeadlineMs - Number(now)) : 0,
  };
}

/* ----------------------------------------- Stage 15: decision annotations */

/*
 * Stage 15 / 5B v0: unresolved, non-empty, line-anchored session comments are
 * mapped to the pinned ApprovalDecisionRequest.annotations[] shape when the
 * user records a decision. File-level comments and resolved comments stay
 * session-only (no fake line/anchor); nothing here persists or mutates state.
 */
export const REVIEW_ANNOTATION_MAX_COUNT = 20; // server hard cap; UI allows 12
export const REVIEW_ANNOTATION_PATH_MAX = 512;
export const REVIEW_ANNOTATION_HUNK_MAX = 512;
export const REVIEW_ANNOTATION_BODY_MAX = 500;
export const REVIEW_ANNOTATION_LINE_MAX = 1000000;
export const REVIEW_ANNOTATION_TOTAL_MAX_BYTES = 16384;
export const REVIEW_ANNOTATION_PREVIEW_DIGEST_RE = /^sha256:[0-9a-f]{64}$/;

/** Same text normalization as the coordinator for annotation path/body/hunk. */
function annotationTextNormalized(raw) {
  let text = String(raw === null || raw === undefined ? "" : raw).replace(/\r\n?/g, "\n");
  text = text.replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F-\u009F]/g, "");
  return text.trim();
}

/** Truthful optional hunk locator: only the `@@ -a,b +c,d @@` prefix. */
export function annotationHunkLocator(header) {
  const text = String((header && typeof header === "object" ? header.header : header) || "");
  const match = /^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@/.exec(text);
  return match ? match[0] : "";
}

/** Pinned repo-relative path rules (no control chars, no \ or .,.. segments). */
export function annotationPathIsValid(path) {
  const value = typeof path === "string" ? path.trim() : "";
  if (!value || value.length > REVIEW_ANNOTATION_PATH_MAX) return false;
  if (/[\u0000-\u001F\u007F-\u009F]/.test(value)) return false;
  if (value.startsWith("/") || value.includes("\\")) return false;
  return value.split("/").every((part) => part && part !== "." && part !== "..");
}

/** Canonical UTF-8 byte size (same rule as the coordinator contract). */
export function canonicalAnnotationBytes(annotations) {
  const list = (Array.isArray(annotations) ? annotations : []).map((a) => ({
    body: String((a && a.body) || ""),
    endLine: Number.isInteger(a && a.endLine) ? a.endLine : Number.isInteger(a && a.line) ? a.line : 0,
    hunk: a && typeof a.hunk === "string" ? a.hunk : null,
    line: Number.isInteger(a && a.line) ? a.line : 0,
    path: String((a && a.path) || ""),
    previewDigest: a && typeof a.previewDigest === "string" ? a.previewDigest : null,
    side: String((a && a.side) || ""),
  }));
  return new TextEncoder().encode(JSON.stringify(list)).length;
}

/**
 * Build the pinned annotations[] payload from current 7A comments and the
 * parsed preview rows. Mapping: all selected rows old-only → old side; else
 * new side (mixed selections use the new-side range); inclusive min/max lines.
 * Returns {ok, annotations, count, bytes, skipped} or {ok:false, code, ...}.
 * Codes: INVALID_PATH, INVALID_ANCHOR, BODY_TOO_LONG, TOO_MANY, TOO_LARGE.
 */
export function annotationsFromReviewComments(comments, parsedFiles, { previewDigest = "" } = {}) {
  const list = Array.isArray(comments) ? comments : [];
  const files = Array.isArray(parsedFiles) ? parsedFiles : [];
  const digest =
    typeof previewDigest === "string" && REVIEW_ANNOTATION_PREVIEW_DIGEST_RE.test(previewDigest) ? previewDigest : null;
  const annotations = [];
  const commentIds = [];
  const skipped = { fileLevel: 0, resolved: 0, empty: 0 };
  for (let index = 0; index < list.length; index += 1) {
    const comment = list[index];
    if (!comment || typeof comment !== "object") continue;
    if (comment.kind === "file") {
      skipped.fileLevel += 1;
      continue;
    }
    if (comment.resolved) {
      skipped.resolved += 1;
      continue;
    }
    const body = annotationTextNormalized(comment.text);
    if (!body) {
      skipped.empty += 1;
      continue;
    }
    if (body.length > REVIEW_ANNOTATION_BODY_MAX) return { ok: false, code: "BODY_TOO_LONG", index };
    const path = String(comment.path || "").trim();
    if (!annotationPathIsValid(path)) return { ok: false, code: "INVALID_PATH", index };
    const entry = files.find((item) => item && String(item.path || "") === path);
    const parsed = entry ? entry.parsed || entry : null;
    const hunks = parsed && Array.isArray(parsed.hunks) ? parsed.hunks : [];
    const hunk = hunks.find((item) => item && item.index === comment.hunkIndex);
    if (!hunk || !Array.isArray(hunk.rows) || hunk.rows.length === 0) {
      return { ok: false, code: "INVALID_ANCHOR", index };
    }
    const a = Math.min(comment.startRow, comment.endRow);
    const b = Math.max(comment.startRow, comment.endRow);
    if (!Number.isInteger(a) || !Number.isInteger(b) || a < 0) return { ok: false, code: "INVALID_ANCHOR", index };
    const rows = hunk.rows.filter((row) => row && row.rowIndex >= a && row.rowIndex <= b);
    if (!rows.length) return { ok: false, code: "INVALID_ANCHOR", index };
    const oldLines = rows.map((row) => row.oldLine).filter((n) => Number.isInteger(n) && n >= 1);
    const newLines = rows.map((row) => row.newLine).filter((n) => Number.isInteger(n) && n >= 1);
    let side = "";
    let picked = [];
    if (oldLines.length === rows.length && newLines.length === 0) {
      side = "old";
      picked = oldLines;
    } else if (newLines.length > 0) {
      side = "new";
      picked = newLines;
    } else if (oldLines.length > 0) {
      side = "old";
      picked = oldLines;
    } else {
      return { ok: false, code: "INVALID_ANCHOR", index };
    }
    const line = Math.min(...picked);
    const endLine = Math.max(...picked);
    if (line < 1 || endLine > REVIEW_ANNOTATION_LINE_MAX) return { ok: false, code: "INVALID_ANCHOR", index };
    annotations.push({
      path,
      side,
      line,
      endLine,
      hunk: annotationHunkLocator(hunk.header) || null,
      body,
      previewDigest: digest,
    });
    if (comment.id !== undefined && comment.id !== null && String(comment.id)) commentIds.push(String(comment.id));
  }
  if (annotations.length > REVIEW_ANNOTATION_MAX_COUNT) {
    return { ok: false, code: "TOO_MANY", count: annotations.length };
  }
  const bytes = canonicalAnnotationBytes(annotations);
  if (bytes > REVIEW_ANNOTATION_TOTAL_MAX_BYTES) {
    return { ok: false, code: "TOO_LARGE", bytes, count: annotations.length };
  }
  return { ok: true, annotations, count: annotations.length, bytes, skipped, commentIds };
}

/**
 * Reconcile after a server-confirmed decision: remove exactly the comments
 * that were submitted as annotations from session memory. File-level, resolved
 * and unsubmitted comments remain session-only drafts. Returns removed count.
 */
export function clearSubmittedReviewComments(memory, commentIds) {
  if (!memory || !Array.isArray(memory.comments)) return 0;
  const ids = new Set((Array.isArray(commentIds) ? commentIds : []).filter(Boolean).map(String));
  if (!ids.size) return 0;
  const before = memory.comments.length;
  memory.comments = memory.comments.filter((c) => !(c && ids.has(String(c.id))));
  if (memory.composer && ids.has(String(memory.composer.editingId))) memory.composer = null;
  return before - memory.comments.length;
}

/** Honest anchor for a persisted annotation; never invents a missing line. */
export function persistedAnnotationAnchor(annotation) {
  const a = annotation && typeof annotation === "object" ? annotation : {};
  const path = String(a.path || "").trim();
  const line = Number.isInteger(a.line) && a.line >= 1 ? a.line : 0;
  const endLine = Number.isInteger(a.endLine) && a.endLine >= line && line ? a.endLine : line;
  if (path && line) {
    return { text: formatCommentAnchor(path, line, endLine), missing: false, path, line, endLine };
  }
  if (path) return { text: path, missing: true, path, line: 0, endLine: 0 };
  return { text: "", missing: true, path: "", line: 0, endLine: 0 };
}

/**
 * Read-only view model for persisted annotations from server-confirmed
 * decisions (all decisions; order preserved). Used by both decision history
 * and the Review-changes area. No actor/id is invented per annotation.
 */
export function persistedAnnotationEntries(decisions) {
  const out = [];
  const list = Array.isArray(decisions) ? decisions : [];
  for (let decisionIndex = 0; decisionIndex < list.length; decisionIndex += 1) {
    const decision = list[decisionIndex];
    if (!decision || typeof decision !== "object") continue;
    const annotations = Array.isArray(decision.annotations) ? decision.annotations : [];
    for (let annotationIndex = 0; annotationIndex < annotations.length; annotationIndex += 1) {
      const a = annotations[annotationIndex];
      if (!a || typeof a !== "object") continue;
      const anchor = persistedAnnotationAnchor(a);
      out.push({
        decisionId: String(decision.decisionId || ""),
        decisionIndex,
        annotationIndex,
        actor: String(decision.actor || ""),
        choice: String(decision.choice || ""),
        path: String(a.path || ""),
        side: a.side === "old" || a.side === "new" ? a.side : "",
        line: anchor.line,
        endLine: anchor.endLine,
        hunk: typeof a.hunk === "string" ? a.hunk : "",
        body: typeof a.body === "string" ? a.body : "",
        previewDigest: typeof a.previewDigest === "string" ? a.previewDigest : "",
        anchorText: anchor.text,
        anchorMissing: anchor.missing,
      });
    }
  }
  return out;
}
