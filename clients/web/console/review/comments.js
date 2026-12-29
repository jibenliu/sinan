import { el, byId } from "../core/dom.js";
import { commentAnchorLabel, REVIEW_COMMENT_MAX_CHARS, pendingApprovalSummary } from "../core/review.js";
import { uiButton, uiField } from "../core/ui.js";
import { approvalDeadlineMs } from "../core/workbench.js";
import { wbBadge } from "../panels/common.js";
import { reviewIsNarrow, reviewCommentErrorText } from "./context.js";
import { t } from "../shell/language.js";

function renderReviewCommentCard(comment, mem) {
  const anchor = commentAnchorLabel(comment);
  const resolved = comment.resolved === true;
  const actions = [];
  if (!resolved) {
    actions.push(
      uiButton({
        id: `consoleReviewCommentEdit-${comment.id}`,
        label: t("reviewCommentEdit"),
        variant: "ghost",
        size: "sm",
        attrs: {
          "data-review-action": "comment-edit",
          "data-comment-id": comment.id,
          "data-focus-key": `comment-edit:${comment.id}`,
          "aria-label": `${t("reviewCommentEdit")} — ${anchor}`,
        },
      })
    );
  }
  actions.push(
    uiButton({
      id: `consoleReviewCommentResolve-${comment.id}`,
      label: resolved ? t("reviewCommentReopen") : t("reviewCommentResolve"),
      variant: "ghost",
      size: "sm",
      attrs: {
        "data-review-action": resolved ? "comment-reopen" : "comment-resolve",
        "data-comment-id": comment.id,
        "data-focus-key": `comment-resolve:${comment.id}`,
        "aria-label": `${resolved ? t("reviewCommentReopen") : t("reviewCommentResolve")} — ${anchor}`,
      },
    })
  );
  actions.push(
    uiButton({
      id: `consoleReviewCommentDelete-${comment.id}`,
      label: t("reviewCommentDelete"),
      variant: "ghost",
      size: "sm",
      attrs: {
        "data-review-action": "comment-delete",
        "data-comment-id": comment.id,
        "data-focus-key": `comment-delete:${comment.id}`,
        "aria-label": `${t("reviewCommentDelete")} — ${anchor}`,
      },
    })
  );
  const card = el(
    "article",
    {
      className: `ac-diff-comment${resolved ? " is-resolved" : ""}`,
      id: `consoleReviewComment-${comment.id}`,
      attrs: {
        "data-review-comment": "true",
        "data-comment-id": comment.id,
        "data-kind": comment.kind,
        "data-anchor": anchor,
        "data-resolved": resolved ? "true" : "false",
        "data-focus-key": `comment:${comment.id}`,
        tabindex: "-1",
      },
    },
    [
      el("div", { className: "ac-diff-comment-head" }, [
        el("span", {
          className: "ac-diff-comment-anchor ac-wb-mono",
          attrs: { "data-review-comment-anchor": "true" },
          text: anchor,
        }),
        wbBadge(resolved ? t("reviewCommentResolved") : t("reviewDiffCommentButton"), resolved ? "done" : "waiting"),
        el("span", { className: "ac-diff-comment-actions" }, actions),
      ]),
      el("p", {
        className: "ac-diff-comment-text",
        attrs: { "data-review-comment-text": "true" },
        text: comment.text,
      }),
      el("p", { className: "ac-wb-hint", text: t("reviewCommentSessionOnly") }),
    ]
  );
  return card;
}

function renderReviewComposerNode(mem) {
  if (!mem.composer || reviewIsNarrow()) return null;
  const c = mem.composer;
  const anchor = c.anchorLabel || "";
  const errKey = c.errorKey || "";
  const errText = reviewCommentErrorText(errKey);
  const isEdit = Boolean(c.editingId);
  return el(
    "div",
    {
      className: "ac-diff-composer",
      id: "consoleReviewCommentComposer",
      attrs: {
        "data-review-composer": "true",
        "data-kind": c.kind || "line",
        "data-anchor": anchor,
        "data-editing-id": c.editingId || "",
      },
    },
    [
      el("h4", {
        className: "ac-wb-subtitle",
        id: "consoleReviewCommentComposerLabel",
        text: isEdit ? t("reviewCommentEditTitle") : t("reviewCommentOn", { anchor }),
      }),
      uiField({
        id: "consoleReviewCommentInput",
        ids: {
          control: "consoleReviewCommentInput",
          label: "consoleReviewCommentLabel",
          hint: "consoleReviewCommentHint",
          error: "consoleReviewCommentError",
          counter: "consoleReviewCommentCounter",
        },
        label: t("reviewCommentInputLabel", { max: String(REVIEW_COMMENT_MAX_CHARS) }),
        required: true,
        hint: t("reviewCommentSessionOnly"),
        error: errText,
        errorCode: errKey,
        counter: t("reviewCommentCount", { count: String(String(c.text || "").length), max: String(REVIEW_COMMENT_MAX_CHARS) }),
        control: el("textarea", {
          className: "ac-wb-textarea",
          id: "consoleReviewCommentInput",
          attrs: {
            rows: "3",
            maxlength: String(REVIEW_COMMENT_MAX_CHARS),
            placeholder: t("reviewCommentPlaceholder"),
            "data-focus-key": "review-comment-input",
            "aria-required": "true",
          },
          value: c.text || "",
        }),
      }),
      el("div", { className: "ac-wb-actions" }, [
        uiButton({
          id: "consoleReviewCommentSave",
          label: t("reviewCommentSave"),
          variant: "primary",
          size: "md",
          attrs: { "data-review-action": "comment-save", "data-focus-key": "review-comment-save" },
        }),
        uiButton({
          id: "consoleReviewCommentCancel",
          label: t("reviewCommentCancel"),
          variant: "secondary",
          size: "md",
          attrs: { "data-review-action": "comment-cancel", "data-focus-key": "review-comment-cancel" },
        }),
      ]),
    ]
  );
}

function updateReviewComposerDom(mem) {
  const composer = mem && mem.composer;
  if (!composer) return;
  const len = String(composer.text || "").length;
  for (const id of ["consoleReviewCommentCounter", "consoleReviewCommentSheetCounter"]) {
    const node = byId(id);
    if (node) {
      node.textContent = t("reviewCommentCount", { count: String(len), max: String(REVIEW_COMMENT_MAX_CHARS) });
      node.setAttribute("data-review-comment-counter", "true");
    }
  }
  const errText = reviewCommentErrorText(composer.errorKey || "");
  for (const id of ["consoleReviewCommentError", "consoleReviewCommentSheetError"]) {
    const node = byId(id);
    if (!node) continue;
    node.textContent = errText;
    node.hidden = !errText;
    if (errText) node.dataset.code = composer.errorKey || "ERROR";
    else delete node.dataset.code;
  }
}

function renderReviewCommentSheet(mem) {
  const panel = byId("consoleReviewCommentSheetPanel");
  if (!panel || !mem || !mem.composer) return;
  const c = mem.composer;
  const anchor = c.anchorLabel || "";
  const isEdit = Boolean(c.editingId);
  const errKey = c.errorKey || "";
  const errText = reviewCommentErrorText(errKey);
  panel.replaceChildren(
    el("div", { className: "ac-sheet-head" }, [
      el("h2", {
        className: "ac-overlay-title",
        id: "consoleReviewCommentSheetTitle",
        text: isEdit ? t("reviewCommentSheetEditTitle") : t("reviewCommentSheetTitle"),
      }),
    ]),
    el("p", {
      className: "ac-wb-hint",
      id: "consoleReviewCommentSheetLabel",
      text: t("reviewCommentOn", { anchor }),
    }),
    el("p", { className: "ac-wb-hint", id: "consoleReviewCommentSheetHint", text: t("reviewCommentSheetHint") }),
    uiField({
      id: "consoleReviewCommentSheetInput",
      ids: {
        control: "consoleReviewCommentSheetInput",
        label: "consoleReviewCommentSheetFieldLabel",
        hint: "consoleReviewCommentSheetFieldHint",
        error: "consoleReviewCommentSheetError",
        counter: "consoleReviewCommentSheetCounter",
      },
      label: t("reviewCommentInputLabel", { max: String(REVIEW_COMMENT_MAX_CHARS) }),
      required: true,
      hint: "",
      error: errText,
      errorCode: errKey,
      counter: t("reviewCommentCount", { count: String(String(c.text || "").length), max: String(REVIEW_COMMENT_MAX_CHARS) }),
      control: el("textarea", {
        className: "ac-wb-textarea",
        id: "consoleReviewCommentSheetInput",
        attrs: {
          rows: "4",
          maxlength: String(REVIEW_COMMENT_MAX_CHARS),
          placeholder: t("reviewCommentPlaceholder"),
          "data-focus-key": "review-comment-sheet-input",
          "aria-required": "true",
        },
        value: c.text || "",
      }),
    }),
    el("div", { className: "ac-wb-actions ac-review-sheet-actions" }, [
      uiButton({
        id: "consoleReviewCommentSheetSave",
        label: t("reviewCommentSheetSave"),
        variant: "primary",
        size: "md",
        attrs: { "data-review-action": "comment-save", "data-focus-key": "review-comment-sheet-save" },
      }),
      uiButton({
        id: "consoleReviewCommentSheetCancel",
        label: t("reviewCommentSheetCancel"),
        variant: "secondary",
        size: "md",
        attrs: { "data-review-action": "comment-cancel", "data-focus-key": "review-comment-sheet-cancel" },
      }),
    ])
  );
  const sheetCounter = byId("consoleReviewCommentSheetCounter");
  if (sheetCounter) sheetCounter.setAttribute("data-review-comment-counter", "true");
}

function renderReviewQueue(entries, now, selectedId) {
  const pending = entries.map(({ raw, gov }) => ({
    approvalId: gov.approvalId,
    kind: gov.kind,
    effectiveState: gov.effectiveState,
    deadlineMs: approvalDeadlineMs(raw, now),
  }));
  const summary = pendingApprovalSummary(pending, { now, selectedId });
  // Stage 8: only for >1 pending; a single compact human line + Next pending.
  // The page's single countdown lives in the decision card (no queue countdown).
  if (summary.pendingCount < 2) return null;
  const box = el("div", {
    className: "ac-review-queue ac8-queue",
    id: "consoleReviewQueue",
    attrs: { "data-pending-count": String(summary.pendingCount), "data-next-approval-id": summary.nextId || "" },
  });
  box.append(
    el("span", {
      className: "ac-review-queue-line",
      id: "consoleReviewQueueSummary",
      attrs: { "data-review-queue": "summary" },
      text: t("reviewQueueSummary", { count: String(summary.pendingCount), kinds: "" }),
    })
  );
  if (summary.pendingCount > 1 && summary.nextId) {
    box.append(
      uiButton({
        id: "consoleNextPendingApproval",
        label: t("reviewQueueNext"),
        variant: "secondary",
        size: "sm",
        attrs: {
          "data-review-action": "queue-next",
          "data-next-approval-id": summary.nextId,
          "data-focus-key": "next-pending-approval",
        },
      })
    );
  }
  return box;
}

export {
  renderReviewCommentSheet, renderReviewCommentCard, renderReviewComposerNode,
  renderReviewQueue, updateReviewComposerDom,
};
