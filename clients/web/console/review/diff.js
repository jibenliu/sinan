import { el, byId } from "../core/dom.js";
import {
  effectiveDiffMode, DIFF_NARROW_MAX, changeIndexFor, selectionAnchorLabel,
  normalizeSelection, isFileViewed, selectionContains, rowPrimaryLine,
  visualizeWhitespace, formatCommentAnchor, commentAnchorLabel, foldFileHunks,
  collectChanges, viewedProgress, unresolvedReviewComments,
} from "../core/review.js";
import { uiButton } from "../core/ui.js";
import {
  singleLine as wbSingleLine, PREVIEW_MAX_DIFF_LINES, PREVIEW_MAX_DIFF_CHARS,
} from "../core/workbench.js";
import { wbApprovalPreviewFor, wbPreviewField } from "../panels/approval-detail.js";
import { wbBadge, wbFormatTime } from "../panels/common.js";
import { renderReviewCommentCard, renderReviewComposerNode } from "./comments.js";
import {
  reviewIsNarrow, reviewComposerMatchesFile, reviewExpandedFoldsFor,
  reviewComposerMatchesLine, reviewParsedFiles,
} from "./context.js";
import { t } from "../shell/language.js";

function renderReviewDiffToolbar(entryState) {
  const { mem, preview, parsedFiles, changes } = entryState;
  const narrow = reviewIsNarrow();
  const mode = effectiveDiffMode(mem.mode, narrow ? DIFF_NARROW_MAX : 1440);
  const total = changes.length;
  const currentIndex = changeIndexFor({ key: mem.changeCursor }, changes);
  const posText = total
    ? currentIndex >= 0
      ? t("reviewDiffChangePosition", { index: String(currentIndex + 1), total: String(total) })
      : t("reviewDiffChangeAvailable", { total: String(total) })
    : t("reviewDiffChangeNone");
  const groups = [];
  // Stage 8: ≤700 never renders F7 prev/next controls, the F7 hint, the
  // unified/split mode switch, or the narrow hint. Unified is the only mode.
  if (!narrow) {
    groups.push(
      el("div", { className: "ac-diff-toolbar-group" }, [
        uiButton({
          id: "consoleDiffPrevChange",
          label: t("reviewDiffPrevChange"),
          variant: "ghost",
          size: "sm",
          disabled: total === 0,
          attrs: {
            "data-review-action": "diff-prev-change",
            "data-focus-key": "diff-prev-change",
            "aria-label": t("reviewDiffPrevChange"),
            title: t("reviewDiffF7Hint"),
          },
        }),
        uiButton({
          id: "consoleDiffNextChange",
          label: t("reviewDiffNextChange"),
          variant: "ghost",
          size: "sm",
          disabled: total === 0,
          attrs: {
            "data-review-action": "diff-next-change",
            "data-focus-key": "diff-next-change",
            "aria-label": t("reviewDiffNextChange"),
            title: t("reviewDiffF7Hint"),
          },
        }),
        el("span", {
          className: "ac-diff-change-position",
          id: "consoleDiffChangePosition",
          attrs: { role: "status", "aria-live": "polite" },
          text: posText,
        }),
      ])
    );
  }
  groups.push(
    el("div", { className: "ac-diff-toolbar-group" }, [
      uiButton({
        id: "consoleDiffWrapToggle",
        label: t("reviewDiffWrap"),
        variant: mem.wrap ? "secondary" : "ghost",
        size: "sm",
        attrs: {
          "data-review-action": "diff-wrap",
          "data-focus-key": "diff-wrap",
          "aria-pressed": mem.wrap ? "true" : "false",
        },
      }),
      uiButton({
        id: "consoleDiffWhitespaceToggle",
        label: t("reviewDiffWhitespace"),
        variant: mem.whitespace ? "secondary" : "ghost",
        size: "sm",
        attrs: {
          "data-review-action": "diff-whitespace",
          "data-focus-key": "diff-whitespace",
          "aria-pressed": mem.whitespace ? "true" : "false",
        },
      }),
    ])
  );
  if (!narrow) {
    groups.push(
      el("div", { className: "ac-diff-toolbar-group", attrs: { role: "group", "aria-label": "Diff mode" } }, [
        uiButton({
          id: "consoleDiffModeUnified",
          label: t("reviewDiffModeUnified"),
          variant: mode === "unified" ? "secondary" : "ghost",
          size: "sm",
          attrs: {
            "data-review-action": "diff-mode-unified",
            "data-focus-key": "diff-mode-unified",
            "aria-pressed": mode === "unified" ? "true" : "false",
          },
        }),
        uiButton({
          id: "consoleDiffModeSplit",
          label: t("reviewDiffModeSplit"),
          variant: mode === "split" ? "secondary" : "ghost",
          size: "sm",
          attrs: {
            "data-review-action": "diff-mode-split",
            "data-focus-key": "diff-mode-split",
            "aria-pressed": mode === "split" ? "true" : "false",
          },
        }),
      ])
    );
  }
  groups.push(
    el("div", { className: "ac-diff-toolbar-group" }, [
      uiButton({
        id: "consoleDiffExpandAll",
        label: t("reviewDiffExpandAll"),
        variant: "ghost",
        size: "sm",
        attrs: { "data-review-action": "diff-expand-all", "data-focus-key": "diff-expand-all" },
      }),
      uiButton({
        id: "consoleDiffCollapseAll",
        label: t("reviewDiffCollapseAll"),
        variant: "ghost",
        size: "sm",
        attrs: { "data-review-action": "diff-collapse-all", "data-focus-key": "diff-collapse-all" },
      }),
    ])
  );
  if (!narrow) {
    groups.push(el("p", { className: "ac-wb-hint", id: "consoleDiffF7Hint", text: t("reviewDiffF7Hint") }));
  }
  return el(
    "div",
    {
      className: "ac-diff-toolbar",
      id: "consoleReviewDiffToolbar",
      attrs: { role: "toolbar", "aria-label": t("reviewDiffToolbarLabel"), "data-diff-mode": mode },
    },
    groups
  );
}

function renderReviewSelectionBar(mem) {
  const bar = el("div", {
    className: "ac-diff-selection-bar",
    id: "consoleReviewSelectionBar",
    attrs: { role: "region", "aria-label": t("reviewCommentSelected", { anchor: selectionAnchorLabel(mem.selection) || "" }) },
    hidden: !mem.selection,
  });
  const sel = normalizeSelection(mem.selection);
  if (!sel) return bar;
  const anchor = selectionAnchorLabel(sel);
  bar.append(
    el("span", {
      className: "ac-diff-selection-label",
      id: "consoleReviewSelectionLabel",
      attrs: { "data-anchor": anchor },
      text: t("reviewCommentSelected", { anchor }),
    }),
    uiButton({
      id: "consoleReviewCommentSelected",
      label: t("reviewCommentOnSelection"),
      variant: "primary",
      size: "sm",
      attrs: {
        "data-review-action": "diff-selection-comment",
        "data-focus-key": "selection-comment",
        "aria-label": `${t("reviewCommentOnSelection")} — ${anchor}`,
      },
    }),
    uiButton({
      id: "consoleReviewExtendUp",
      label: "↑",
      variant: "ghost",
      size: "sm",
      attrs: {
        "data-review-action": "diff-extend-up",
        "data-focus-key": "selection-extend-up",
        "aria-label": t("reviewCommentExtendUp"),
        title: t("reviewCommentExtendUp"),
      },
    }),
    uiButton({
      id: "consoleReviewExtendDown",
      label: "↓",
      variant: "ghost",
      size: "sm",
      attrs: {
        "data-review-action": "diff-extend-down",
        "data-focus-key": "selection-extend-down",
        "aria-label": t("reviewCommentExtendDown"),
        title: t("reviewCommentExtendDown"),
      },
    }),
    uiButton({
      id: "consoleReviewClearSelection",
      label: t("reviewCommentClearSelection"),
      variant: "ghost",
      size: "sm",
      attrs: { "data-review-action": "diff-clear-selection", "data-focus-key": "selection-clear" },
    })
  );
  return bar;
}

function reviewFileMarkers(file) {
  return [
    wbBadge(wbSingleLine(file.status, 64), file.status === "ADDED" ? "done" : file.status === "DELETED" ? "warning" : "idle"),
    wbBadge(`+${file.additions}`, "idle"),
    wbBadge(`-${file.deletions}`, "idle"),
    file.binary ? wbBadge(t("wbPreviewFileBinary"), "idle") : null,
    file.protected ? wbBadge(t("wbPreviewFileProtected"), "warning") : null,
    file.outsideAllow ? wbBadge(t("wbPreviewFileOutside"), "warning") : null,
    file.truncated || file.diffTruncated ? wbBadge(t("wbPreviewFileTruncated"), "waiting") : null,
  ].filter(Boolean);
}

function renderReviewFileTree(preview, mem) {
  const files = preview && Array.isArray(preview.files) ? preview.files : [];
  const box = el("div", {
    className: "ac-diff-tree",
    id: "consoleReviewFileList",
    attrs: { "aria-label": t("reviewDiffTreeLabel"), "data-review-file-count": String(files.length) },
  });
  if (!files.length) {
    box.append(el("p", { className: "ac-wb-empty", text: t("reviewDiffNoFiles") }));
    return box;
  }
  const groups = [];
  const indexByDir = new Map();
  files.forEach((file, fileIndex) => {
    const path = String(file.path || "");
    const slash = path.lastIndexOf("/");
    const dir = slash >= 0 ? path.slice(0, slash) : "";
    if (!indexByDir.has(dir)) {
      const group = { dir, items: [] };
      indexByDir.set(dir, group);
      groups.push(group);
    }
    indexByDir.get(dir).items.push({ file, fileIndex, path });
  });
  for (const group of groups) {
    const groupEl = el("div", { className: "ac-diff-tree-group", attrs: { "data-review-dir": group.dir || "." } }, [
      el("div", { className: "ac-diff-tree-dir", text: group.dir ? `${group.dir}/` : "./" }),
    ]);
    for (const item of group.items) {
      const { file, fileIndex, path } = item;
      const viewed = isFileViewed(mem.viewed, path);
      const row = el(
        "div",
        {
          className: "ac-diff-tree-file",
          attrs: {
            "data-review-file-row": "true",
            "data-path": path,
            "data-status": file.status,
            "data-viewed": viewed ? "true" : "false",
          },
        },
        [
          el("button", {
            className: "ac-btn ac-btn-ghost ac-btn-sm ac-diff-tree-jump",
            attrs: {
              type: "button",
              "data-review-action": "diff-file-jump",
              "data-path": path,
              "data-file-index": String(fileIndex),
              "data-focus-key": `file-jump:${fileIndex}`,
              "aria-label": t("reviewDiffFileJump", { path }),
            },
            text: path,
          }),
          el("span", { className: "ac-diff-tree-markers", attrs: { "data-review-file-markers": "true" } }, reviewFileMarkers(file)),
          el("label", { className: "ac-diff-viewed-toggle", attrs: { for: `consoleReviewViewed-${fileIndex}` } }, [
            el("input", {
              attrs: {
                type: "checkbox",
                id: `consoleReviewViewed-${fileIndex}`,
                "data-review-viewed": "true",
                "data-path": path,
                "data-file-index": String(fileIndex),
                "data-focus-key": `viewed:${fileIndex}`,
                "aria-label": t("reviewDiffMarkViewed", { path }),
                ...(viewed ? { checked: "checked" } : {}),
              },
            }),
            el("span", { text: t("reviewDiffViewed") }),
          ]),
          uiButton({
            id: `consoleReviewFileTreeComment-${fileIndex}`,
            label: t("reviewDiffCommentButton"),
            variant: "ghost",
            size: "sm",
            attrs: {
              "data-review-action": "diff-file-comment",
              "data-path": path,
              "data-file-index": String(fileIndex),
              "data-focus-key": `file-comment:${fileIndex}`,
              "aria-label": t("reviewDiffFileCommentAria", { path }),
              title: t("reviewDiffFileComment"),
            },
          }),
        ]
      );
      groupEl.append(row);
    }
    box.append(groupEl);
  }
  return box;
}

function renderReviewUnifiedRow(entry, hunk, row, mem, lineComments) {
  const { path } = entry;
  const hunkIndex = hunk.hunkIndex;
  const rowIndex = row.rowIndex;
  const key = `${entry.fileIndex}:${hunkIndex}:${rowIndex}`;
  const selected = selectionContains(mem.selection, { path, hunkIndex, rowIndex });
  const primary = rowPrimaryLine(row);
  const lineText = mem.whitespace ? visualizeWhitespace(row.text) : row.text;
  const lineBtn = el(
    "button",
    {
      className: "ac-diff-line-main",
      attrs: {
        type: "button",
        "data-review-action": "diff-line-select",
        "data-path": path,
        "data-hunk-index": String(hunkIndex),
        "data-row-index": String(rowIndex),
        "data-line": String(primary),
        "data-focus-key": `diff-row-${path}-${hunkIndex}-${rowIndex}`,
        id: `consoleDiffRow-${path}-${hunkIndex}-${rowIndex}`.replace(/[^A-Za-z0-9_-]/g, "_"),
        "aria-pressed": selected ? "true" : "false",
      },
    },
    [
      el("span", { className: "ac-sr-only", text: `${t("reviewDiffLineSelect", { anchor: formatCommentAnchor(path, primary, primary) })}: ` }),
      el("span", { className: "ac-diff-lineno ac-diff-lineno-old", attrs: { "data-diff-old-line": "true" }, text: row.oldLine === null ? "" : String(row.oldLine) }),
      el("span", { className: "ac-diff-lineno ac-diff-lineno-new", attrs: { "data-diff-new-line": "true" }, text: row.newLine === null ? "" : String(row.newLine) }),
      el("span", { className: `ac-diff-sign ac-diff-sign-${row.type}`, attrs: { "aria-hidden": "true" }, text: row.type === "add" ? "+" : row.type === "del" ? "-" : " " }),
      el("span", { className: "ac-diff-code", text: lineText }),
    ]
  );
  const commentBtn = el("button", {
    className: "ac-btn ac-btn-ghost ac-btn-sm ac-diff-comment-btn",
    attrs: {
      type: "button",
      "data-review-action": "diff-row-comment",
      "data-path": path,
      "data-hunk-index": String(hunkIndex),
      "data-row-index": String(rowIndex),
      "data-line": String(primary),
      "data-focus-key": `diff-comment-${key}`,
      "aria-label": t("reviewDiffLineComment", { anchor: formatCommentAnchor(path, primary, primary) }),
      title: t("reviewDiffLineComment", { anchor: formatCommentAnchor(path, primary, primary) }),
    },
    text: t("reviewDiffCommentButton"),
  });
  const rowEl = el(
    "div",
    {
      className: `ac-diff-row ac-diff-row-${row.type}`,
      attrs: {
        "data-diff-row": "true",
        "data-diff-key": key,
        "data-path": path,
        "data-hunk-index": String(hunkIndex),
        "data-row-index": String(rowIndex),
        "data-row-type": row.type,
        "data-old-line": row.oldLine === null ? "" : String(row.oldLine),
        "data-new-line": row.newLine === null ? "" : String(row.newLine),
        "data-selected": selected ? "true" : "false",
        "data-change": row.type !== "context" ? "true" : "false",
      },
    },
    [lineBtn, commentBtn]
  );
  return { rowEl, key, primary };
}

function renderReviewSplitRow(entry, hunk, row, mem) {
  const { path } = entry;
  const hunkIndex = hunk.hunkIndex;
  const rowIndex = row.rowIndex;
  const key = `${entry.fileIndex}:${hunkIndex}:${rowIndex}`;
  const selected = selectionContains(mem.selection, { path, hunkIndex, rowIndex });
  const primary = rowPrimaryLine(row);
  const lineText = mem.whitespace ? visualizeWhitespace(row.text) : row.text;
  const makeSide = (side) => {
    const isOld = side === "old";
    const lineNo = isOld ? row.oldLine : row.newLine;
    const hasLine = lineNo !== null && lineNo !== undefined;
    if (!hasLine) return el("div", { className: "ac-diff-split-empty", attrs: { "data-diff-side": side, "aria-hidden": "true" } });
    const sign = isOld ? (row.type === "del" ? "-" : " ") : row.type === "add" ? "+" : " ";
    return el(
      "button",
      {
        className: "ac-diff-line-main ac-diff-split-line",
        attrs: {
          type: "button",
          "data-review-action": "diff-line-select",
          "data-side": side,
          "data-path": path,
          "data-hunk-index": String(hunkIndex),
          "data-row-index": String(rowIndex),
          "data-line": String(primary),
          "data-focus-key": `diff-row-${side}-${key}`,
          "aria-pressed": selected ? "true" : "false",
        },
      },
      [
        el("span", { className: "ac-sr-only", text: `${t("reviewDiffLineSelect", { anchor: formatCommentAnchor(path, rowPrimaryLine(row), rowPrimaryLine(row)) })}: ` }),
        el("span", { className: "ac-diff-lineno", text: String(lineNo) }),
        el("span", { className: `ac-diff-sign ac-diff-sign-${row.type}`, attrs: { "aria-hidden": "true" }, text: sign }),
        el("span", { className: "ac-diff-code", text: lineText }),
      ]
    );
  };
  const commentBtn = el("button", {
    className: "ac-btn ac-btn-ghost ac-btn-sm ac-diff-comment-btn",
    attrs: {
      type: "button",
      "data-review-action": "diff-row-comment",
      "data-path": path,
      "data-hunk-index": String(hunkIndex),
      "data-row-index": String(rowIndex),
      "data-line": String(primary),
      "data-focus-key": `diff-comment-${key}`,
      "aria-label": t("reviewDiffLineComment", { anchor: formatCommentAnchor(path, primary, primary) }),
      title: t("reviewDiffLineComment", { anchor: formatCommentAnchor(path, primary, primary) }),
    },
    text: t("reviewDiffCommentButton"),
  });
  return el(
    "div",
    {
      className: `ac-diff-row ac-diff-row-split ac-diff-row-${row.type}`,
      attrs: {
        "data-diff-row": "true",
        "data-diff-key": key,
        "data-path": path,
        "data-hunk-index": String(hunkIndex),
        "data-row-index": String(rowIndex),
        "data-row-type": row.type,
        "data-old-line": row.oldLine === null ? "" : String(row.oldLine),
        "data-new-line": row.newLine === null ? "" : String(row.newLine),
        "data-selected": selected ? "true" : "false",
        "data-change": row.type !== "context" ? "true" : "false",
      },
    },
    [makeSide("old"), makeSide("new"), commentBtn]
  );
}

function renderReviewCommentBlocks(comments, mem) {
  const nodes = [];
  for (const comment of comments) {
    if (comment.resolved) {
      nodes.push(
        el("details", { className: "ac-diff-comment-resolved", attrs: { "data-review-comment-resolved": "true", "data-comment-id": comment.id } }, [
          el("summary", { text: t("reviewCommentResolvedSummary", { anchor: commentAnchorLabel(comment) }) }),
          renderReviewCommentCard(comment, mem),
        ])
      );
    } else {
      nodes.push(renderReviewCommentCard(comment, mem));
    }
  }
  return nodes;
}

function renderReviewFileSection(entry, mem, lineComments, narrow) {
  const { file, fileIndex, path, parsed } = entry;
  const collapsed = Array.isArray(mem.collapsedFiles) && mem.collapsedFiles.includes(path);
  const viewed = isFileViewed(mem.viewed, path);
  const section = el("section", {
    className: `ac-wb-preview-file ac-diff-file${collapsed ? " is-collapsed" : ""}`,
    id: `consoleApprovalPreviewFile-${fileIndex}`,
    attrs: {
      "data-preview-file": "true",
      "data-review-file-index": String(fileIndex),
      "data-path": file.path,
      "data-status": file.status,
      "data-truncated": file.truncated || file.diffTruncated ? "true" : "false",
      "data-protected": file.protected ? "true" : "false",
      "data-outside-allow": file.outsideAllow ? "true" : "false",
      "data-binary": file.binary ? "true" : "false",
      "data-collapsed": collapsed ? "true" : "false",
      "data-viewed": viewed ? "true" : "false",
    },
  });
  const head = el("div", { className: "ac-wb-preview-file-head ac-diff-file-head" }, [
    el("button", {
      className: "ac-btn ac-btn-ghost ac-btn-sm ac-diff-file-toggle",
      id: `consoleReviewFileToggle-${fileIndex}`,
      attrs: {
        type: "button",
        "data-review-action": "diff-file-toggle",
        "data-path": path,
        "data-file-index": String(fileIndex),
        "data-focus-key": `file-toggle:${fileIndex}`,
        "aria-expanded": collapsed ? "false" : "true",
        "aria-controls": `consoleReviewFileBody-${fileIndex}`,
        "aria-label": collapsed ? t("reviewDiffFileExpanded") : t("reviewDiffFileCollapsed"),
        title: collapsed ? t("reviewDiffFileExpanded") : t("reviewDiffFileCollapsed"),
      },
      text: collapsed ? "▸" : "▾",
    }),
    el("strong", { className: "ac-diff-file-path", text: wbSingleLine(file.path, 512) }),
    ...reviewFileMarkers(file),
    isFileViewed(mem.viewed, path) ? wbBadge(t("reviewDiffViewed"), "done") : null,
  ].filter(Boolean));
  section.append(head);
  if (collapsed) {
    section.append(el("p", { className: "ac-wb-hint ac-diff-collapsed-hint", text: t("reviewDiffFileCollapsed") }));
    return section;
  }
  const body = el("div", { className: "ac-diff-file-body", id: `consoleReviewFileBody-${fileIndex}` });
  // File-level comments + composer (above the diff).
  const fileComments = (mem.comments || []).filter((c) => c.kind === "file" && c.path === path);
  if (fileComments.length || reviewComposerMatchesFile(mem.composer, path)) {
    body.append(el("div", { className: "ac-diff-file-comments", attrs: { "data-review-file-comments": "true" } }));
    const host = body.lastChild;
    host.append(...renderReviewCommentBlocks(fileComments, mem));
    if (reviewComposerMatchesFile(mem.composer, path)) host.append(renderReviewComposerNode(mem));
  }
  if (file.binary) {
    body.append(el("p", { className: "ac-wb-hint", text: t("wbPreviewDiffBinary") }));
  } else if (!file.diffText) {
    body.append(
      el("p", {
        className: "ac-wb-hint",
        text: file.diffBudgetOmitted
          ? t("wbPreviewDiffOmittedBudget")
          : file.truncated
            ? t("wbPreviewDiffOmittedTruncated")
            : t("wbPreviewDiffOmittedNone"),
      })
    );
  } else {
    if (parsed.malformed) {
      body.append(
        el("p", {
          className: "ac-wb-alert ac-diff-malformed",
          id: `consoleReviewMalformed-${fileIndex}`,
          attrs: { role: "status", "data-tone": "warning" },
          text: t("reviewDiffMalformed"),
        })
      );
    }
    if (parsed.hasHunks) {
      const expanded = reviewExpandedFoldsFor(entry, mem);
      const displayHunks = foldFileHunks(parsed, { expanded });
      const hunkBox = el("div", { className: "ac-diff-hunks" });
      for (const hunk of displayHunks) {
        const hunkEl = el("div", {
          className: "ac-diff-hunk",
          attrs: { "data-diff-hunk": "true", "data-hunk-index": String(hunk.hunkIndex) },
        });
        const rawHunk = parsed.hunks[hunk.hunkIndex];
        const range = rawHunk
          ? `@@ -${rawHunk.oldStart},${rawHunk.oldLines} +${rawHunk.newStart},${rawHunk.newLines} @@`
          : hunk.header || "";
        hunkEl.append(
          el("div", { className: "ac-diff-hunk-head", attrs: { "data-diff-hunk-head": "true" } }, [
            el("span", { className: "ac-diff-hunk-range ac-wb-mono", text: range }),
            hunk.section ? el("span", { className: "ac-diff-hunk-section", text: hunk.section }) : null,
            hunk.truncated ? el("span", { className: "ac-diff-hunk-note", text: t("reviewDiffTruncatedRows") }) : null,
          ].filter(Boolean))
        );
        for (const row of hunk.rows) {
          if (row.type === "fold") {
            hunkEl.append(
              el("div", { className: "ac-diff-fold", attrs: { "data-diff-fold": "true", "data-fold-key": row.foldKey, "data-fold-count": String(row.count) } }, [
                el("button", {
                  className: "ac-btn ac-btn-ghost ac-btn-sm ac-diff-fold-btn",
                  attrs: {
                    type: "button",
                    "data-review-action": "diff-fold-expand",
                    "data-diff-expand-fold": "true",
                    "data-fold-key": row.foldKey,
                    "data-focus-key": `fold:${row.foldKey}`,
                    title: t("reviewDiffFoldShow", { count: String(row.count) }),
                  },
                  text: t("reviewDiffFold", { count: String(row.count) }),
                }),
              ])
            );
            continue;
          }
          if (narrow || effectiveDiffMode(mem.mode, 1440) === "unified") {
            const { rowEl, key } = renderReviewUnifiedRow(entry, hunk, row, mem, lineComments);
            hunkEl.append(rowEl);
            if (row.noNewline) {
              hunkEl.append(el("div", { className: "ac-diff-nonl", attrs: { "data-diff-no-newline": "true", "data-diff-key": `${key}:nonl` }, text: t("reviewDiffNoNewline") }));
            }
          } else {
            const rowEl = renderReviewSplitRow(entry, hunk, row, mem);
            hunkEl.append(rowEl);
            if (row.noNewline) {
              hunkEl.append(el("div", { className: "ac-diff-nonl", attrs: { "data-diff-no-newline": "true" }, text: t("reviewDiffNoNewline") }));
            }
          }
          const anchored = lineComments.get(`${path}|${hunk.hunkIndex}:${row.rowIndex}`) || [];
          const composerHere = reviewComposerMatchesLine(mem.composer, path, hunk.hunkIndex, row.rowIndex);
          if (anchored.length || composerHere) {
            const host = el("div", { className: "ac-diff-comments", attrs: { "data-review-row-comments": "true", "data-hunk-index": String(hunk.hunkIndex), "data-row-index": String(row.rowIndex) } });
            host.append(...renderReviewCommentBlocks(anchored, mem));
            if (composerHere) host.append(renderReviewComposerNode(mem));
            hunkEl.append(host);
          }
        }
        hunkBox.append(hunkEl);
      }
      body.append(hunkBox);
      if (parsed.truncatedRows) {
        body.append(el("p", { className: "ac-wb-hint", text: t("reviewDiffTruncatedRows") }));
      }
      if (parsed.unparsed.filter((u) => u.type === "raw").length) {
        body.append(
          el("p", {
            className: "ac-wb-hint",
            text: t("reviewDiffUnparsed", { count: String(parsed.unparsed.filter((u) => u.type === "raw").length) }),
          })
        );
      }
      body.append(
        el("details", { className: "ac-diff-raw", attrs: { "data-wb-raw-diff": "true" } }, [
          el("summary", { text: t("reviewDiffRawSummary") }),
          el("pre", { className: "ac-wb-diff-text", attrs: { "data-wb-diff-text": "true", tabindex: "0" }, text: file.diffText }),
        ])
      );
    } else {
      body.append(el("pre", { className: "ac-wb-diff-text ac-diff-raw-fallback", attrs: { "data-wb-diff-text": "true", "data-diff-malformed-fallback": "true", tabindex: "0" }, text: file.diffText }));
    }
    if (file.diffTruncated && !file.diffBudgetOmitted) {
      body.append(
        el("p", {
          className: "ac-wb-hint",
          text: t("wbPreviewDiffTruncated", {
            lines: PREVIEW_MAX_DIFF_LINES,
            chars: PREVIEW_MAX_DIFF_CHARS,
          }),
        })
      );
    } else if (file.truncated) {
      body.append(el("p", { className: "ac-wb-hint", text: t("wbPreviewDiffNodeTruncated") }));
    }
  }
  // Safety net: a line-anchored composer must always be visible (e.g. if an
  // endpoint ever lands on a non-rendered row); folds/selection should already
  // have made it visible, but never silently drop the composer input.
  if (
    mem.composer &&
    mem.composer.kind === "line" &&
    mem.composer.path === path &&
    !body.querySelector("#consoleReviewCommentComposer")
  ) {
    const fallbackComposer = renderReviewComposerNode(mem);
    if (fallbackComposer) {
      body.append(
        el("div", {
          className: "ac-diff-comments",
          attrs: { "data-review-row-comments": "true", "data-review-composer-fallback": "true" },
        }, [fallbackComposer])
      );
    }
  }
  section.append(body);
  return section;
}

export function createDiffPanel({
  workbenchTask, reviewActiveApprovalId, reviewContextFor, reviewMemoryFor,
}) {
  function renderApprovalPreviewSection(raw) {
    const info = wbApprovalPreviewFor(raw);
    const normalized = info.normalized;
    const container = el("div", {
      className: "ac-wb-preview",
      id: "consoleApprovalPreview",
      attrs: {
        "data-preview-state": !info.hasPreview
          ? "none"
          : normalized.status === "ok"
            ? "ok"
            : "malformed",
      },
    });
    container.append(
      el("div", { className: "ac-wb-preview-head" }, [
        el("h3", { text: t("wbPreviewTitle") }),
        wbBadge(
          !info.hasPreview
            ? t("wbPreviewStateNone")
            : normalized.status === "ok"
              ? t("wbPreviewStateOk")
              : t("wbPreviewStateMalformed"),
          !info.hasPreview ? "idle" : normalized.status === "ok" ? "running" : "warning"
        ),
      ]),
      el("p", { className: "ac-wb-hint", id: "consoleApprovalPreviewNote", text: t("wbPreviewNote") })
    );
    if (!info.hasPreview) {
      container.append(el("p", { className: "ac-wb-empty", id: "consoleApprovalPreviewNone", text: t("wbPreviewNone") }));
      return container;
    }
    if (normalized.status !== "ok") {
      container.append(
        el("div", {
          className: "ac-wb-alert",
          id: "consoleApprovalPreviewMalformed",
          attrs: { role: "status", "data-tone": "warning" },
          text: t("wbPreviewMalformed", { reason: wbSingleLine(normalized.reason, 200) }),
        })
      );
      return container;
    }
    const preview = normalized.preview;
    const task = workbenchTask();
    const approvalId = raw && raw.approvalId ? raw.approvalId : reviewActiveApprovalId(task);
    const ctx = reviewContextFor(task, approvalId, { raw });
    const mem = reviewMemoryFor(ctx);
    const parsedFiles = reviewParsedFiles(preview);
    const changes = collectChanges(parsedFiles);
    const narrow = reviewIsNarrow();
    const lineComments = new Map();
    for (const comment of mem.comments || []) {
      if (comment.kind !== "line") continue;
      const key = `${comment.path}|${comment.hunkIndex}:${comment.endRow}`;
      if (!lineComments.has(key)) lineComments.set(key, []);
      lineComments.get(key).push(comment);
    }
    const progress = viewedProgress(preview.files, mem.viewed);
    const unresolved = unresolvedReviewComments(mem).length;
    const totalComments = (mem.comments || []).length;
    const statusText = mem.status ? t(mem.status, mem.statusParams || {}) : "";
    const summaryBar = el("div", { className: "ac-diff-summary-bar", id: "consoleReviewDiffSummary" }, [
      el("span", { className: "ac-diff-summary-count", attrs: { "data-diff-summary": "true" }, text: t("reviewDiffSummary", { files: String(preview.files.length), additions: String(preview.additions), deletions: String(preview.deletions) }) }),
      el("span", { className: "ac-diff-progress", id: "consoleReviewViewedProgress", attrs: { "data-viewed": String(progress.viewed), "data-total": String(progress.total) }, text: t("reviewDiffViewedProgress", { viewed: String(progress.viewed), total: String(progress.total) }) }),
      el("span", { className: "ac-diff-comment-count", id: "consoleReviewCommentCount", attrs: { "data-comments": String(totalComments), "data-unresolved": String(unresolved) }, text: totalComments === 1 ? t("reviewDiffCommentCountOne", { count: String(totalComments), unresolved: String(unresolved) }) : t("reviewDiffCommentCount", { count: String(totalComments), unresolved: String(unresolved) }) }),
    ]);
    const progressNote = el("p", { className: "ac-wb-hint", id: "consoleReviewProgressNote", text: t("reviewDiffSessionNote") });
    const statusNode = el("p", {
      className: "ac-wb-status",
      id: "consoleReviewStatus",
      attrs: { role: "status", "aria-live": "polite", tabindex: "-1" },
      text: statusText,
    });
    const diffRoot = el("div", {
      className: "ac-review-diff",
      id: "consoleReviewDiff",
      attrs: {
        "data-diff-mode": effectiveDiffMode(mem.mode, narrow ? DIFF_NARROW_MAX : 1440),
        "data-diff-wrap": mem.wrap ? "true" : "false",
        "data-diff-whitespace": mem.whitespace ? "true" : "false",
        "data-narrow-forced": narrow ? "true" : "false",
      },
    });
    diffRoot.append(
      summaryBar,
      progressNote,
      statusNode,
      renderReviewDiffToolbar({ mem, preview, parsedFiles, changes }),
      renderReviewSelectionBar(mem),
      el("div", { className: "ac-diff-tree-head" }, [
        el("h4", { className: "ac-wb-subtitle", text: t("reviewDiffFilesLabel") }),
        uiButton({
          id: "consoleReviewNextUnviewed",
          label: t("reviewDiffNextUnviewed"),
          variant: "secondary",
          size: "sm",
          disabled: progress.total === 0 || progress.viewed >= progress.total,
          attrs: { "data-review-action": "viewed-next", "data-focus-key": "viewed-next", "aria-label": t("reviewDiffNextUnviewed") },
        }),
        uiButton({
          id: "consoleReviewViewedReset",
          label: t("reviewDiffViewedReset"),
          variant: "ghost",
          size: "sm",
          disabled: progress.viewed === 0,
          attrs: { "data-review-action": "viewed-reset", "data-focus-key": "viewed-reset" },
        }),
      ]),
      renderReviewFileTree(preview, mem)
    );
    // Keep the preview grid/warnings (existing IDs and fields) before the viewer.
    const grid = el("dl", { className: "ac-wb-grid" });
    grid.append(
      wbPreviewField("wbPreviewWorkspaceRev", preview.workspaceRev || "—", { "data-wb-preview": "workspaceRev" }),
      wbPreviewField("wbPreviewBaselineDigest", preview.baselineDigest || "—", { "data-wb-preview": "baselineDigest" }),
      wbPreviewField("wbPreviewGeneratedAt", preview.generatedAt ? wbFormatTime(preview.generatedAt) : "—", { "data-wb-preview": "generatedAt" }),
      wbPreviewField("wbPreviewDigest", preview.previewDigest || "—", { "data-wb-preview": "previewDigest" }),
      wbPreviewField(
        "wbPreviewFileCount",
        preview.fileCount === preview.files.length ? String(preview.fileCount) : `${preview.fileCount} (${preview.files.length})`,
        { "data-wb-preview": "fileCount" }
      ),
      wbPreviewField("wbPreviewAdditions", String(preview.additions), { "data-wb-preview": "additions" }),
      wbPreviewField("wbPreviewDeletions", String(preview.deletions), { "data-wb-preview": "deletions" }),
      wbPreviewField("wbPreviewTruncated", preview.truncated ? "true" : "false", { "data-wb-preview": "truncated" }),
      wbPreviewField("wbPreviewRedactions", String(preview.redactions), { "data-wb-preview": "redactions" }),
      preview.schemaVersion ? wbPreviewField("wbPreviewSchema", preview.schemaVersion, { "data-wb-preview": "schemaVersion" }) : null
    );
    container.append(grid);
    if (normalized.warnings.length) {
      const warnings = el("div", {
        className: "ac-wb-warnings",
        id: "consoleApprovalPreviewWarnings",
        attrs: { role: "status", "data-tone": "warning" },
      });
      warnings.append(el("strong", { text: t("wbPreviewWarnings") }));
      const list = el("ul");
      for (const warning of normalized.warnings) {
        list.append(el("li", { attrs: { "data-preview-warning": warning.key || "" }, text: t(warning.key, warning.params || {}) }));
      }
      warnings.append(list);
      container.append(warnings);
    }
    const filesBox = el("div", {
      className: "ac-wb-list ac-diff-files",
      id: "consoleApprovalPreviewFiles",
      attrs: { "aria-label": t("wbPreviewFilesTitle") },
    });
    if (!preview.files.length) {
      filesBox.append(el("p", { className: "ac-wb-empty", id: "consoleApprovalPreviewNoFiles", text: t("wbPreviewNoFiles") }));
    }
    for (const entry of parsedFiles) {
      filesBox.append(renderReviewFileSection(entry, mem, lineComments, narrow));
    }
    diffRoot.append(filesBox);
    container.append(diffRoot);
    const inlineCounter = byId("consoleReviewCommentCounter");
    if (inlineCounter) inlineCounter.setAttribute("data-review-comment-counter", "true");
    const summaryCount = byId("consoleReviewCommentCount");
    if (summaryCount) summaryCount.setAttribute("data-review-summary-count", "true");
    return container;
  }

  return { renderApprovalPreviewSection };
}
