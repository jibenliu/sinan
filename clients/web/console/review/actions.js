import { byId } from "../core/dom.js";
import {
  commentAnchorLabel, normalizeSelection, normalizeReviewCommentText, updateReviewComment,
  addReviewComment, deleteReviewComment, setReviewCommentResolved, selectionContains,
  selectRow, nextVisibleRow, rowPrimaryLine, viewedProgress, collectChanges,
  changeIndexFor, stepChangeIndex,
} from "../core/review.js";
import { renderReviewCommentSheet } from "./comments.js";
import {
  reviewCommentForId, reviewParsedFiles, reviewEnsureRowVisible, reviewIsNarrow,
  reviewAnchorFromComment, reviewAnchorFromSelection, reviewFindRow,
  reviewSelectionForRows, reviewVisibleRowIndexes,
} from "./context.js";
import { t } from "../shell/language.js";

function reviewComposerErrorKey(error) {
  switch (error) {
    case "EMPTY":
      return "reviewCommentEmpty";
    case "TOO_LONG":
      return "reviewCommentTooLong";
    case "TOO_MANY":
      return "reviewCommentLimit";
    default:
      return "reviewCommentSaveError";
  }
}

function reviewKeyToken(elm, event) {
  return Boolean(elm && elm.closest && elm.closest("#consoleApprovalPreview"));
}

export function createReviewActions({
  getWorkbench, workbenchTask, renderWorkbenchApprovals, reviewContextFor,
  reviewActiveApprovalId, reviewMemoryFor, overlayController, reviewUiState,
  selectWorkbenchApproval, handleReviewBatchSend, handleReviewNoteAction,
  applyReviewNoteControls, currentWorkspaceTab, hasOpenStage4Overlay,
}) {
  function rerenderReviewView({ focus = "" } = {}) {
    const wb = getWorkbench();
    const task = workbenchTask();
    if (!task) return;
    let y = 0;
    try {
      y = Number(globalThis.scrollY) || 0;
    } catch {
      y = 0;
    }
    wb.sectionKeys.approvals = "";
    renderWorkbenchApprovals(task);
    try {
      if (y) globalThis.scrollTo(0, y);
    } catch {
      // Best-effort scroll preservation.
    }
    if (focus) {
      const node = byId(focus);
      if (node && typeof node.focus === "function") {
        try {
          node.focus({ preventScroll: true });
        } catch {
          // Best-effort focus.
        }
      }
    }
  }

  function openReviewComposer(anchor, { editId = "", openerEl = null } = {}) {
    const task = workbenchTask();
    if (!task || !anchor) return;
    const ctx = reviewContextFor(task, reviewActiveApprovalId(task));
    if (!ctx.preview) return;
    const mem = reviewMemoryFor(ctx);
    const composer = {
      kind: anchor.kind === "file" ? "file" : "line",
      path: anchor.path,
      fileIndex: Number.isInteger(anchor.fileIndex) ? anchor.fileIndex : -1,
      hunkIndex: Number.isInteger(anchor.hunkIndex) ? anchor.hunkIndex : -1,
      startRow: Number.isInteger(anchor.startRow) ? anchor.startRow : -1,
      endRow: Number.isInteger(anchor.endRow) ? anchor.endRow : -1,
      startLine: Number.isInteger(anchor.startLine) ? anchor.startLine : 0,
      endLine: Number.isInteger(anchor.endLine) ? anchor.endLine : 0,
      anchorLabel: anchor.anchorLabel || "",
      text: "",
      editingId: editId || "",
      errorKey: "",
      origin: editId ? "edit" : "new",
    };
    if (editId) {
      const comment = reviewCommentForId(mem, editId);
      if (!comment) return;
      composer.text = comment.text;
      composer.kind = comment.kind === "file" ? "file" : "line";
      composer.path = comment.path;
      composer.fileIndex = Number.isInteger(comment.fileIndex) ? comment.fileIndex : -1;
      composer.hunkIndex = comment.hunkIndex;
      composer.startRow = comment.startRow;
      composer.endRow = comment.endRow;
      composer.startLine = comment.startLine;
      composer.endLine = comment.endLine;
      composer.anchorLabel = commentAnchorLabel(comment);
    }
    mem.composer = composer;
    mem.status = "";
    if (composer.kind === "line") {
      // Folded context must never swallow the composer: expand any fold hiding
      // the range endpoint(s), then keep the selection (visible endpoints).
      const parsedFiles = reviewParsedFiles(ctx.preview);
      const entry = parsedFiles.find((e) => e.path === composer.path);
      if (entry) {
        reviewEnsureRowVisible(mem, entry, composer.hunkIndex, composer.endRow);
        reviewEnsureRowVisible(mem, entry, composer.hunkIndex, composer.startRow);
      }
      mem.selection = normalizeSelection({
        path: composer.path,
        hunkIndex: composer.hunkIndex,
        startRow: composer.startRow,
        endRow: composer.endRow,
        startLine: composer.startLine,
        endLine: composer.endLine,
      });
    }
    if (reviewIsNarrow()) {
      renderReviewCommentSheet(mem);
      const sheetCounterNode = byId("consoleReviewCommentSheetCounter");
      if (sheetCounterNode) sheetCounterNode.setAttribute("data-review-comment-counter", "true");
      // Stage 8 P2: remember the real invoking control (row/file Comment, Edit,
      // selection Comment) so Esc/backdrop/Cancel return focus there, not body.
      const active = document.activeElement;
      const activeOpener =
        active && active !== document.body && active !== document.documentElement &&
        (typeof active.getClientRects !== "function" || active.getClientRects().length > 0)
          ? active
          : null;
      const openerNode =
        openerEl ||
        (activeOpener && activeOpener !== byId("consoleReviewCommentSheetPanel") ? activeOpener : null) ||
        byId("consoleReviewCommentSelected") ||
        byId("consoleReviewChangesToggle");
      const opened = overlayController().open("reviewComment", {
        opener: openerNode,
        fallbackFocus: "consoleReviewChangesToggle",
        focusTarget: () => byId("consoleReviewCommentSheetPanel"),
      });
      if (!opened) mem.composer = null;
      return;
    }
    rerenderReviewView({ focus: "consoleReviewCommentInput" });
  }

  function cancelReviewComposer({ fromOverlay = false, restoreFocus = true } = {}) {
    const mem = reviewUiState();
    const composer = mem.composer;
    const had = Boolean(composer);
    const editingId = composer && composer.editingId ? String(composer.editingId) : "";
    const hadSelection = Boolean(normalizeSelection(mem.selection));
    mem.composer = null;
    if (overlayController().getActive() === "reviewComment") {
      overlayController().close("reviewComment", { restoreFocus: restoreFocus !== false });
    }
    if (!had || fromOverlay) return;
    if (reviewIsNarrow()) {
      // The previous selection button may not exist (row/file Comment or edit),
      // so pick a visible control that corresponds to the composer's origin.
      let focusId = "consoleReviewStatus";
      if (editingId && reviewCommentForId(mem, editingId)) {
        focusId = `consoleReviewComment-${editingId}`;
      } else if (hadSelection) {
        focusId = "consoleReviewCommentSelected";
      } else if (composer && composer.kind === "line") {
        focusId = `consoleDiffRow-${composer.path}-${composer.hunkIndex}-${composer.endRow}`.replace(/[^A-Za-z0-9_-]/g, "_");
      } else if (composer && composer.kind === "file" && Number.isInteger(composer.fileIndex) && composer.fileIndex >= 0) {
        focusId = `consoleReviewFileToggle-${composer.fileIndex}`;
      }
      rerenderReviewView({ focus: focusId });
    } else {
      rerenderReviewView({ focus: "consoleReviewCommentCancel" });
    }
  }

  function closeNarrowReviewSheetForSave() {
    if (overlayController().getActive() === "reviewComment") {
      overlayController().close("reviewComment", { restoreFocus: false });
    }
  }

  function saveReviewComposer() {
    const mem = reviewUiState();
    const composer = mem.composer;
    if (!composer) return;
    const input = byId("consoleReviewCommentInput") || byId("consoleReviewCommentSheetInput");
    if (input) composer.text = String(input.value || "");
    const normalized = normalizeReviewCommentText(composer.text);
    if (normalized.error) {
      composer.errorKey = reviewComposerErrorKey(normalized.error);
      composer.errorParams = null;
      if (reviewIsNarrow()) {
        renderReviewCommentSheet(mem);
        const save = byId("consoleReviewCommentSheetSave");
        if (save && typeof save.focus === "function") save.focus({ preventScroll: true });
      } else {
        rerenderReviewView({ focus: "consoleReviewCommentSave" });
      }
      return;
    }
    let result;
    if (composer.editingId) {
      result = updateReviewComment(mem, composer.editingId, normalized.text);
    } else {
      result = addReviewComment(mem, {
        kind: composer.kind,
        path: composer.path,
        fileIndex: composer.fileIndex,
        hunkIndex: composer.hunkIndex,
        startRow: composer.startRow,
        endRow: composer.endRow,
        startLine: composer.startLine,
        endLine: composer.endLine,
        text: normalized.text,
      });
    }
    if (!result || !result.ok) {
      composer.errorKey = reviewComposerErrorKey(result ? result.error : "SAVE_FAILED");
      composer.errorParams = null;
      if (reviewIsNarrow()) {
        renderReviewCommentSheet(mem);
      } else {
        rerenderReviewView({ focus: "consoleReviewCommentSave" });
      }
      return;
    }
    const savedId = result.comment ? result.comment.id : composer.editingId;
    const wasEditing = Boolean(composer.editingId);
    mem.composer = null;
    mem.status = wasEditing ? "reviewCommentSaved" : "reviewCommentSaved";
    mem.statusParams = null;
    if (reviewIsNarrow()) {
      closeNarrowReviewSheetForSave();
      rerenderReviewView({ focus: savedId ? `consoleReviewComment-${savedId}` : "consoleReviewCommentSelected" });
    } else {
      rerenderReviewView({ focus: savedId ? `consoleReviewComment-${savedId}` : "consoleReviewCommentSelected" });
    }
  }

  function handleReviewCommentAction(elm, event = null) {
    const task = workbenchTask();
    if (!task) return;
    const ctx = reviewContextFor(task, reviewActiveApprovalId(task));
    const mem = reviewMemoryFor(ctx);
    const action = elm.getAttribute("data-review-action");
    if (action === "comment-edit") {
      const id = elm.getAttribute("data-comment-id") || "";
      const comment = reviewCommentForId(mem, id);
      if (comment) openReviewComposer(reviewAnchorFromComment(comment), { editId: id, openerEl: elm });
      return;
    }
    if (action === "comment-delete") {
      const id = elm.getAttribute("data-comment-id") || "";
      if (deleteReviewComment(mem, id)) {
        if (mem.composer && mem.composer.editingId === id) mem.composer = null;
        mem.status = "reviewCommentDeleted";
        mem.statusParams = null;
        rerenderReviewView({ focus: "consoleReviewStatus" });
      }
      return;
    }
    if (action === "comment-resolve" || action === "comment-reopen") {
      const id = elm.getAttribute("data-comment-id") || "";
      setReviewCommentResolved(mem, id, action === "comment-resolve");
      mem.status = action === "comment-resolve" ? "reviewCommentResolvedDone" : "reviewCommentReopened";
      mem.statusParams = null;
      rerenderReviewView({ focus: `consoleReviewCommentResolve-${id}` });
      return;
    }
    if (action === "comment-save") {
      saveReviewComposer();
      return;
    }
    if (action === "comment-cancel") {
      cancelReviewComposer();
      return;
    }
    if (action === "diff-row-comment" || action === "diff-file-comment" || action === "diff-selection-comment") {
      const parsedFiles = reviewParsedFiles(ctx.preview);
      if (action === "diff-file-comment") {
        const path = elm.getAttribute("data-path") || "";
        const fileIndex = Number(elm.getAttribute("data-file-index"));
        if (!path) return;
        openReviewComposer({ kind: "file", path, fileIndex: Number.isInteger(fileIndex) ? fileIndex : -1, anchorLabel: path }, { openerEl: elm });
        return;
      }
      if (action === "diff-selection-comment") {
        const anchor = reviewAnchorFromSelection(mem.selection);
        if (anchor) openReviewComposer(anchor, { openerEl: elm });
        return;
      }
      const path = elm.getAttribute("data-path") || "";
      const hunkIndex = Number(elm.getAttribute("data-hunk-index"));
      const rowIndex = Number(elm.getAttribute("data-row-index"));
      const rowHit = reviewFindRow(parsedFiles, path, hunkIndex, rowIndex);
      if (!rowHit) return;
      let selection = mem.selection;
      if (!selectionContains(selection, { path, hunkIndex, rowIndex })) {
        selection = reviewSelectionForRows(parsedFiles, { path, hunkIndex, startRow: rowIndex, endRow: rowIndex });
        mem.selection = selection;
      }
      const anchor = reviewAnchorFromSelection(selection);
      if (anchor) openReviewComposer(anchor, { openerEl: elm });
      return;
    }
    if (action === "diff-line-select") {
      const path = elm.getAttribute("data-path") || "";
      const hunkIndex = Number(elm.getAttribute("data-hunk-index"));
      const rowIndex = Number(elm.getAttribute("data-row-index"));
      const line = Number(elm.getAttribute("data-line")) || 0;
      const parsedFiles = reviewParsedFiles(ctx.preview);
      // Shift-click extends from the remembered anchor in either direction
      // (upward clicks previously collapsed to the anchor row).
      const next = selectRow(
        mem.selection,
        { path, hunkIndex, rowIndex, startLine: line, endLine: line },
        { shift: Boolean(event && event.shiftKey) }
      );
      mem.selection = next;
      mem.status = "";
      rerenderReviewView({ focus: `consoleDiffRow-${path}-${hunkIndex}-${rowIndex}` });
      return;
    }
    if (action === "diff-extend-up" || action === "diff-extend-down") {
      const sel = normalizeSelection(mem.selection);
      if (!sel) return;
      const parsedFiles = reviewParsedFiles(ctx.preview);
      const entry = parsedFiles.find((e) => e.path === sel.path);
      if (!entry) return;
      const dir = action === "diff-extend-down" ? 1 : -1;
      // Step to the next/previous VISIBLE row: folded context rows are skipped,
      // and the endpoint/composer stays on a rendered row (never a hidden one).
      const visible = reviewVisibleRowIndexes(entry, sel.hunkIndex, mem);
      const target = nextVisibleRow(visible, dir > 0 ? sel.endRow : sel.startRow, dir);
      if (target < 0) return;
      const targetHit = reviewFindRow(parsedFiles, sel.path, sel.hunkIndex, target);
      if (!targetHit) return;
      const next = normalizeSelection({
        path: sel.path,
        hunkIndex: sel.hunkIndex,
        startRow: dir > 0 ? sel.startRow : target,
        endRow: dir > 0 ? target : sel.endRow,
        anchorRow: sel.anchorRow,
        startLine: dir > 0 ? sel.startLine : rowPrimaryLine(targetHit.row),
        endLine: dir > 0 ? rowPrimaryLine(targetHit.row) : sel.endLine,
      });
      mem.selection = next;
      mem.status = "";
      rerenderReviewView({ focus: dir > 0 ? "consoleReviewExtendDown" : "consoleReviewExtendUp" });
      return;
    }
    if (action === "diff-clear-selection") {
      mem.selection = null;
      mem.status = "";
      rerenderReviewView({ focus: "consoleApprovalPreview" });
      return;
    }
    if (action === "diff-wrap") {
      mem.wrap = !mem.wrap;
      mem.status = "";
      rerenderReviewView({ focus: "consoleDiffWrapToggle" });
      return;
    }
    if (action === "diff-whitespace") {
      mem.whitespace = !mem.whitespace;
      mem.status = "";
      rerenderReviewView({ focus: "consoleDiffWhitespaceToggle" });
      return;
    }
    if (action === "diff-mode-unified" || action === "diff-mode-split") {
      const want = action === "diff-mode-split" ? "split" : "unified";
      if (want === "split" && reviewIsNarrow()) {
        mem.status = "";
        rerenderReviewView({ focus: "consoleDiffModeUnified" });
        return;
      }
      mem.mode = want;
      mem.status = "";
      rerenderReviewView({ focus: want === "split" ? "consoleDiffModeSplit" : "consoleDiffModeUnified" });
      return;
    }
    if (action === "diff-expand-all") {
      mem.collapsedFiles = [];
      mem.status = "";
      rerenderReviewView({ focus: "consoleDiffExpandAll" });
      return;
    }
    if (action === "diff-collapse-all") {
      mem.collapsedFiles = reviewParsedFiles(ctx.preview).map((e) => e.path);
      mem.status = "";
      rerenderReviewView({ focus: "consoleDiffCollapseAll" });
      return;
    }
    if (action === "diff-file-toggle") {
      const path = elm.getAttribute("data-path") || "";
      if (!path) return;
      if (!Array.isArray(mem.collapsedFiles)) mem.collapsedFiles = [];
      const idx = mem.collapsedFiles.indexOf(path);
      if (idx >= 0) mem.collapsedFiles.splice(idx, 1);
      else mem.collapsedFiles.push(path);
      mem.status = "";
      rerenderReviewView({ focus: `consoleReviewFileToggle-${elm.getAttribute("data-file-index") || "0"}` });
      return;
    }
    if (action === "diff-file-jump") {
      const path = elm.getAttribute("data-path") || "";
      const index = elm.getAttribute("data-file-index") || "0";
      if (path && Array.isArray(mem.collapsedFiles)) {
        mem.collapsedFiles = mem.collapsedFiles.filter((p) => p !== path);
      }
      rerenderReviewView({ focus: `consoleReviewFileToggle-${index}` });
      const section = byId(`consoleApprovalPreviewFile-${index}`) || document.querySelector(`[data-preview-file][data-path="${CSS.escape(path)}"]`);
      if (section && typeof section.scrollIntoView === "function") {
        try {
          section.scrollIntoView({ block: "start", behavior: "auto" });
        } catch {
          // Best-effort scroll.
        }
      }
      return;
    }
    if (action === "diff-fold-expand") {
      const foldKey = elm.getAttribute("data-fold-key") || "";
      if (!foldKey) return;
      if (!Array.isArray(mem.expandedFolds)) mem.expandedFolds = [];
      if (!mem.expandedFolds.includes(foldKey)) mem.expandedFolds.push(foldKey);
      mem.status = "";
      rerenderReviewView();
      return;
    }
    if (action === "viewed-next") {
      const progress = viewedProgress(ctx.preview ? ctx.preview.files : [], mem.viewed);
      if (!progress.nextPath) {
        mem.status = "";
        return;
      }
      const files = reviewParsedFiles(ctx.preview);
      const index = files.findIndex((e) => e.path === progress.nextPath);
      if (Array.isArray(mem.collapsedFiles)) mem.collapsedFiles = mem.collapsedFiles.filter((p) => p !== progress.nextPath);
      rerenderReviewView({ focus: `consoleReviewViewed-${index >= 0 ? index : 0}` });
      const section = byId(`consoleApprovalPreviewFile-${index >= 0 ? index : 0}`);
      if (section && typeof section.scrollIntoView === "function") {
        try {
          section.scrollIntoView({ block: "start", behavior: "auto" });
        } catch {
          // Best-effort.
        }
      }
      return;
    }
    if (action === "viewed-reset") {
      mem.viewed = [];
      mem.status = "";
      rerenderReviewView({ focus: "consoleReviewViewedReset" });
      return;
    }
    if (action === "queue-next") {
      const nextId = elm.getAttribute("data-next-approval-id") || "";
      if (nextId) void selectWorkbenchApproval(nextId);
      return;
    }
    if (action === "diff-prev-change" || action === "diff-next-change") {
      navigateReviewChange(action === "diff-next-change" ? 1 : -1);
      return;
    }
    if (action === "batch-send") {
      handleReviewBatchSend();
      return;
    }
    if (action === "batch-copy" || action === "batch-use-goal" || action === "batch-use-steer") {
      const mapped = action === "batch-copy" ? "copy" : action === "batch-use-goal" ? "use-goal" : "use-steer";
      handleReviewNoteAction({ getAttribute: (name) => (name === "data-review-action" ? mapped : null) }, event);
      applyReviewNoteControls();
      return;
    }
    handleReviewNoteAction(elm, event);
  }

  function navigateReviewChange(dir) {
    const task = workbenchTask();
    if (!task) return false;
    const ctx = reviewContextFor(task, reviewActiveApprovalId(task));
    if (!ctx.preview) return false;
    const previewDetails = byId("consoleApprovalPreviewDetails");
    if (!previewDetails || !previewDetails.open) return false;
    const mem = reviewMemoryFor(ctx);
    const parsedFiles = reviewParsedFiles(ctx.preview);
    const changes = collectChanges(parsedFiles);
    if (!changes.length) return false;
    const currentIndex = changeIndexFor({ key: mem.changeCursor }, changes);
    const nextIndex = stepChangeIndex(currentIndex, changes.length, dir);
    if (nextIndex < 0) return false;
    const target = changes[nextIndex];
    mem.changeCursor = target.key;
    mem.selection = null;
    mem.composer = null;
    mem.status = "";
    if (Array.isArray(mem.collapsedFiles)) mem.collapsedFiles = mem.collapsedFiles.filter((p) => p !== target.path);
    rerenderReviewView();
    const key = target.key;
    const rowEl = document.querySelector(`[data-diff-key="${key}"]`);
    if (rowEl) {
      const focusBtn = rowEl.querySelector(".ac-diff-line-main");
      if (focusBtn && typeof focusBtn.focus === "function") {
        try {
          focusBtn.focus({ preventScroll: true });
        } catch {
          // Best-effort.
        }
      }
      if (typeof rowEl.scrollIntoView === "function") {
        try {
          rowEl.scrollIntoView({ block: "center", behavior: "auto" });
        } catch {
          // Best-effort.
        }
      }
    }
    const pos = byId("consoleDiffChangePosition");
    if (pos) pos.textContent = t("reviewDiffChangePosition", { index: String(nextIndex + 1), total: String(changes.length) });
    return true;
  }

  function reviewCanUseShortcut() {
    if (!workbenchTask()) return false;
    if (currentWorkspaceTab() !== "approvals") return false;
    if (hasOpenStage4Overlay()) return false;
    const details = byId("consoleApprovalPreviewDetails");
    if (!details || !details.open) return false;
    const preview = byId("consoleApprovalPreview");
    return Boolean(preview);
  }

  function openReviewCommentForShortcut() {
    const task = workbenchTask();
    if (!task || !reviewCanUseShortcut()) return false;
    const ctx = reviewContextFor(task, reviewActiveApprovalId(task));
    if (!ctx.preview) return false;
    const mem = reviewMemoryFor(ctx);
    const parsedFiles = reviewParsedFiles(ctx.preview);
    if (!normalizeSelection(mem.selection)) {
      const changes = collectChanges(parsedFiles);
      let target = changes[0] || null;
      if (!target) {
        const first = parsedFiles.find((e) => e.parsed.hunks.some((h) => h.rows.some((r) => r.type !== "fold")));
        if (first) {
          const hunk = first.parsed.hunks.find((h) => h.rows.length);
          const row = hunk ? hunk.rows[0] : null;
          if (row) target = { fileIndex: first.fileIndex, path: first.path, hunkIndex: hunk.index, rowIndex: row.rowIndex };
        }
      }
      if (!target) return false;
      mem.selection = reviewSelectionForRows(parsedFiles, {
        path: target.path,
        hunkIndex: target.hunkIndex,
        startRow: target.rowIndex,
        endRow: target.rowIndex,
      });
    }
    const anchor = reviewAnchorFromSelection(mem.selection);
    if (!anchor) return false;
    openReviewComposer(anchor, { openerEl: document.activeElement });
    return true;
  }

  return {
    cancelReviewComposer, reviewCanUseShortcut, navigateReviewChange, rerenderReviewView,
    openReviewCommentForShortcut, handleReviewCommentAction,
  };
}
