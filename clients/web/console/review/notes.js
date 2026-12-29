import { REVIEW_NOTE_MAX_CHARS, reviewFileRefs } from "../core/control.js";
import { el, byId } from "../core/dom.js";
import { composeReviewBatch, unresolvedReviewComments, resolvedReviewComments } from "../core/review.js";
import { goalRevisionEligibility, steerEligibility } from "../core/stage3b.js";
import { uiButton } from "../core/ui.js";
import { singleLine as wbSingleLine } from "../core/workbench.js";
import { wbApprovalPreviewFor } from "../panels/approval-detail.js";
import { wbPhaseText } from "../panels/common.js";
import { t } from "../shell/language.js";

/* ====================================================================== *
 * Stage 5A text-first review note helper (approval detail). In-memory only:
 * not stored on the server, never written to browser storage, never submitted;
 * approval decisions keep their existing body/idempotency/choices semantics.
 * ====================================================================== */

const REVIEW_NOTE_ERROR_KEYS = {
  TOO_LONG: "reviewNoteErrorTooLong",
  LINE_INVALID: "reviewNoteErrorLineInvalid",
  REF_EMPTY: "reviewNoteErrorRefEmpty",
  TOO_MANY_REFS: "reviewNoteErrorTooManyRefs",
  EMPTY_NOTE: "reviewNoteErrorEmpty",
  GOAL_UNAVAILABLE: "reviewNoteErrorGoalUnavailable",
  STEER_UNAVAILABLE: "reviewNoteErrorSteerUnavailable",
};

function reviewNoteAvailability(task) {
  const goal = goalRevisionEligibility(task);
  const steer = steerEligibility(task);
  return {
    goal: Boolean(goal.available),
    phase: wbPhaseText(task && task.phase),
    rawPhase: String((task && task.phase) || ""),
    steer: Boolean(steer.eligible),
    steerDenial: steer.denial || "",
  };
}

function reviewNoteSteerDenialText(denial) {
  switch (denial) {
    case "PHASE_NOT_ALLOWED":
      return t("reviewNoteSteerReasonPhase");
    case "NO_ACTIVE_RUN":
      return t("reviewNoteSteerReasonNoRun");
    case "NO_EPOCH":
      return t("reviewNoteSteerReasonNoEpoch");
    case "HARD_BUSY":
    case "STEER_BUSY":
      return t("reviewNoteSteerReasonBusy");
    default:
      return t("reviewNoteSteerReasonPhase");
  }
}

function reviewNoteErrorText(code, avail) {
  if (!code) return "";
  const key = REVIEW_NOTE_ERROR_KEYS[code] || "reviewNoteErrorGeneric";
  if (code === "GOAL_UNAVAILABLE" || code === "STEER_UNAVAILABLE") {
    return t(key, { phase: avail ? avail.phase : "" });
  }
  return t(key);
}

function reviewNoteGoalHintText(avail, hasContent) {
  if (!avail.goal) return t("reviewNoteGoalUnavailable", { phase: avail.phase });
  if (!hasContent) return t("reviewNoteEmptyHint");
  return t("reviewNoteGoalHint");
}

function reviewNoteSteerHintText(avail, hasContent) {
  if (!avail.steer) {
    return t("reviewNoteSteerUnavailable", {
      phase: avail.phase,
      reason: reviewNoteSteerDenialText(avail.steerDenial),
    });
  }
  if (!hasContent) return t("reviewNoteEmptyHint");
  return t("reviewNoteSteerHint");
}

function reviewNoteRefNode(ref, index) {
  const label = wbSingleLine(ref, 96);
  return el("li", {
    className: "ac-wb-review-ref",
    attrs: { "data-review-ref": "true", "data-ref": ref, "data-index": String(index) },
  }, [
    el("span", { className: "ac-wb-mono ac-wb-review-ref-text", attrs: { title: ref }, text: label }),
    el("button", {
      className: "ac-wb-review-ref-remove",
      attrs: {
        type: "button",
        "data-review-action": "remove-ref",
        "data-review-ref-remove": "true",
        "data-ref": ref,
        "aria-label": t("reviewNoteRemoveRef", { ref: label }),
        "data-focus-key": `review-ref-remove:${index}`,
      },
      text: "✕",
    }),
  ]);
}

export { reviewNoteAvailability };

export function createReviewNotes({
  stage4State, reviewContextFor, reviewMemoryFor, workbenchTask, reviewActiveApprovalId,
}) {
  function reviewNoteApprovalState(task, approvalId) {
    const s4 = stage4State();
    const key = `${task && task.taskId ? task.taskId : ""}::${approvalId || ""}`;
    if (!s4.reviewNotes || typeof s4.reviewNotes !== "object") s4.reviewNotes = {};
    if (!s4.reviewNotes[key]) {
      s4.reviewNotes[key] = {
        text: "",
        refs: [],
        line: "",
        file: "",
        errorCode: "",
        statusKey: "",
        statusParams: null,
        copyState: "",
        batchOpen: false,
        batchStatusKey: "",
        batchStatusParams: null,
      };
    }
    return s4.reviewNotes[key];
  }

  function reviewNoteCommentsFor(task, approvalId) {
    if (!task || !approvalId) return [];
    const ctx = reviewContextFor(task, approvalId);
    if (!ctx.preview) return [];
    const mem = reviewMemoryFor(ctx);
    return Array.isArray(mem.comments) ? mem.comments : [];
  }

  function reviewDecisionBatchFor(task, approvalId) {
    if (!task || !approvalId) return "";
    const st = reviewNoteApprovalState(task, approvalId);
    return reviewNoteComposedFor(st, approvalId);
  }

  function reviewNoteComposedFor(st, approvalId = "") {
    const task = workbenchTask();
    const id = approvalId || reviewActiveApprovalId(task);
    const comments = reviewNoteCommentsFor(task, id);
    return composeReviewBatch({
      text: st && st.text ? st.text : "",
      refs: st && Array.isArray(st.refs) ? st.refs : [],
      comments,
      refsHeading: t("reviewNoteRefsHeading"),
      commentsHeading: t("reviewBatchCommentsHeading"),
      commentsNote: t("reviewBatchCommentsNote"),
    });
  }

  function renderReviewNoteRefs() {
    const section = byId("consoleReviewNote");
    const list = byId("consoleReviewNoteRefs");
    const empty = byId("consoleReviewNoteRefsEmpty");
    if (!section || !list) return;
    const task = workbenchTask();
    const approvalId = section.dataset.approvalId || "";
    if (!task || !approvalId) return;
    const st = reviewNoteApprovalState(task, approvalId);
    const refs = Array.isArray(st.refs) ? st.refs : [];
    list.replaceChildren(...refs.map((ref, index) => reviewNoteRefNode(ref, index)));
    if (empty) empty.hidden = refs.length > 0;
  }

  function applyReviewNoteControls() {
    const section = byId("consoleReviewNote");
    if (!section) return;
    const task = workbenchTask();
    const approvalId = section.dataset.approvalId || "";
    if (!task || !approvalId) return;
    const st = reviewNoteApprovalState(task, approvalId);
    const avail = reviewNoteAvailability(task);
    const composed = reviewNoteComposedFor(st, approvalId);
    const hasContent = Boolean(composed);
    section.dataset.goalAvailable = avail.goal ? "true" : "false";
    section.dataset.steerAvailable = avail.steer ? "true" : "false";
    const count = byId("consoleReviewNoteCount");
    if (count) {
      const length = String(st.text || "").length;
      count.textContent = t("reviewNoteCount", { count: String(length), max: String(REVIEW_NOTE_MAX_CHARS) });
    }
    const errNode = byId("consoleReviewNoteError");
    if (errNode) {
      const message = reviewNoteErrorText(st.errorCode, avail);
      errNode.textContent = message;
      errNode.hidden = !message;
      if (message) errNode.dataset.code = st.errorCode;
      else delete errNode.dataset.code;
    }
    const statusNode = byId("consoleReviewNoteStatus");
    if (statusNode) {
      statusNode.textContent = st.statusKey ? t(st.statusKey, st.statusParams || {}) : "";
      statusNode.dataset.copyState = st.copyState || "";
    }
    const copy = byId("consoleReviewNoteCopy");
    if (copy) {
      copy.dataset.available = hasContent ? "true" : "false";
      copy.dataset.hasContent = hasContent ? "true" : "false";
    }
    const goal = byId("consoleReviewNoteUseGoal");
    if (goal) {
      const disabled = !avail.goal || !hasContent;
      goal.disabled = disabled;
      goal.dataset.available = avail.goal ? "true" : "false";
      goal.setAttribute("aria-disabled", disabled ? "true" : "false");
    }
    const goalHint = byId("consoleReviewNoteGoalHint");
    if (goalHint) {
      goalHint.dataset.available = avail.goal ? "true" : "false";
      goalHint.textContent = reviewNoteGoalHintText(avail, hasContent);
    }
    const steer = byId("consoleReviewNoteUseSteer");
    if (steer) {
      const disabled = !avail.steer || !hasContent;
      steer.disabled = disabled;
      steer.dataset.available = avail.steer ? "true" : "false";
      steer.dataset.denial = avail.steer ? "" : avail.steerDenial;
      steer.setAttribute("aria-disabled", disabled ? "true" : "false");
    }
    const steerHint = byId("consoleReviewNoteSteerHint");
    if (steerHint) {
      steerHint.dataset.available = avail.steer ? "true" : "false";
      steerHint.textContent = reviewNoteSteerHintText(avail, hasContent);
    }
    section.dataset.composedLength = String(composed.length);
    applyReviewBatchDom(task, approvalId, st, composed);
  }

  function applyReviewBatchDom(task, approvalId, st, composedText = "") {
    const box = byId("consoleReviewBatch");
    if (!box || !st) return;
    const comments = reviewNoteCommentsFor(task, approvalId);
    const unresolved = unresolvedReviewComments({ comments }).length;
    const resolved = resolvedReviewComments({ comments }).length;
    const composed = composedText || reviewNoteComposedFor(st, approvalId);
    box.dataset.unresolved = String(unresolved);
    box.dataset.open = st.batchOpen ? "true" : "false";
    const summary = byId("consoleReviewBatchSummary");
    if (summary) {
      summary.textContent = t("reviewBatchSummary", { unresolved: String(unresolved), resolved: String(resolved) });
    }
    const send = byId("consoleReviewBatchSend");
    if (send) {
      send.textContent = unresolved === 1 ? t("reviewBatchSendOne", { count: String(unresolved) }) : t("reviewBatchSend", { count: String(unresolved) });
      const disabled = unresolved === 0;
      send.disabled = disabled;
      send.setAttribute("aria-disabled", disabled ? "true" : "false");
      send.dataset.available = disabled ? "false" : "true";
    }
    const hint = byId("consoleReviewBatchHint");
    if (hint) {
      hint.textContent = unresolved === 0 ? t("reviewBatchNoComments") : t("reviewBatchSendHint");
      hint.dataset.available = unresolved > 0 ? "true" : "false";
    }
    const previewBox = byId("consoleReviewBatchPreviewBox");
    const preview = byId("consoleReviewBatchPreview");
    const hasBatch = Boolean(st.batchOpen && composed);
    if (previewBox) previewBox.hidden = !hasBatch;
    if (preview) preview.textContent = hasBatch ? composed : "";
    const actions = byId("consoleReviewBatchActions");
    if (actions) actions.hidden = !hasBatch;
    const empty = byId("consoleReviewBatchEmpty");
    if (empty) empty.hidden = Boolean(composed);
    const status = byId("consoleReviewBatchStatus");
    if (status) {
      status.textContent = st.batchStatusKey ? t(st.batchStatusKey, st.batchStatusParams || {}) : "";
      status.hidden = !st.batchStatusKey;
    }
    const note = byId("consoleReviewBatchNote");
    if (note) note.hidden = !st.batchOpen;
  }

  function renderApprovalReviewNoteSection(raw, gov, task) {
    const approvalId = gov && gov.approvalId ? gov.approvalId : "";
    if (!task || !approvalId) return null;
    const st = reviewNoteApprovalState(task, approvalId);
    const avail = reviewNoteAvailability(task);
    const info = wbApprovalPreviewFor(raw);
    const preview =
      info.hasPreview && info.normalized && info.normalized.status === "ok" ? info.normalized.preview : null;
    const previewFiles = preview && Array.isArray(preview.files) ? preview.files : [];
    const fileRefs = reviewFileRefs(previewFiles);
    if (!st.file && fileRefs.length) st.file = fileRefs[0];
    const composed = reviewNoteComposedFor(st, approvalId);
    const hasContent = Boolean(composed);
    const errMessage = reviewNoteErrorText(st.errorCode, avail);
    const statusMessage = st.statusKey ? t(st.statusKey, st.statusParams || {}) : "";
    const section = el("section", {
      className: "ac-wb-review-note",
      id: "consoleReviewNote",
      attrs: {
        "aria-labelledby": "consoleReviewNoteTitle",
        "data-review-note": "true",
        "data-approval-id": approvalId,
        "data-task-id": String(task.taskId || ""),
        "data-goal-available": avail.goal ? "true" : "false",
        "data-steer-available": avail.steer ? "true" : "false",
        "data-composed-length": String(composed.length),
      },
    });
    section.append(
      el("div", { className: "ac-wb-review-note-head" }, [
        el("h3", { className: "ac-wb-subtitle", id: "consoleReviewNoteTitle", text: t("reviewNoteTitle") }),
      ]),
      el("p", { className: "ac-wb-hint", id: "consoleReviewNoteHonest", text: t("reviewNoteHonest") })
    );
    // Note body.
    section.append(
      el("label", { className: "ac-wb-goal-field" }, [
        document.createTextNode(t("reviewNoteInputLabel")),
        el("textarea", {
          className: "ac-wb-textarea",
          id: "consoleReviewNoteInput",
          attrs: {
            rows: "3",
            maxlength: String(REVIEW_NOTE_MAX_CHARS),
            placeholder: t("reviewNotePlaceholder"),
            "data-focus-key": "review-note-input",
            "aria-describedby": "consoleReviewNoteCount consoleReviewNoteHonest consoleReviewNoteError consoleReviewNoteStatus",
          },
          value: st.text || "",
        }),
        el("span", {
          className: "ac-wb-hint",
          id: "consoleReviewNoteCount",
          attrs: { "data-review-count": "true" },
          text: t("reviewNoteCount", { count: String(String(st.text || "").length), max: String(REVIEW_NOTE_MAX_CHARS) }),
        }),
      ])
    );
    section.append(
      el("p", {
        className: "ac-wb-alert ac-wb-review-error",
        id: "consoleReviewNoteError",
        attrs: { role: "alert", "data-tone": "warning", hidden: !errMessage },
        text: errMessage,
      }),
      el("p", {
        className: "ac-wb-hint ac-wb-review-status",
        id: "consoleReviewNoteStatus",
        attrs: { role: "status", "aria-live": "polite", "data-copy-state": st.copyState || "" },
        text: statusMessage,
      })
    );
    // File refs.
    const filesBox = el("div", { className: "ac-wb-review-files" });
    filesBox.append(el("h4", { className: "ac-wb-subtitle", text: t("reviewNoteFilesLabel") }));
    if (!fileRefs.length) {
      filesBox.append(
        el("p", { className: "ac-wb-hint", id: "consoleReviewNoteNoFiles", text: t("reviewNoteNoFiles") })
      );
    } else {
      const chips = el("div", { className: "ac-wb-review-file-list", id: "consoleReviewNoteFiles", attrs: { role: "group", "aria-label": t("reviewNoteFilesLabel") } });
      fileRefs.forEach((path, index) => {
        const label = wbSingleLine(path, 96);
        chips.append(
          el("button", {
            className: "ac-wb-review-file",
            attrs: {
              type: "button",
              "data-review-action": "add-file",
              "data-review-file": path,
              "data-path": path,
              title: `${t("reviewNoteFilesLabel")} — ${path}`,
              "data-focus-key": `review-file:${index}`,
            },
            text: `＋ ${label}`,
          })
        );
      });
      filesBox.append(chips);
    }
    section.append(filesBox);
    // Line ref + refs list.
    const lineBox = el("div", { className: "ac-wb-review-line" });
    if (fileRefs.length) {
      const select = el("select", {
        className: "ac-wb-select",
        id: "consoleReviewNoteFileSelect",
        attrs: {
          "aria-label": t("reviewNoteFileSelectLabel"),
          "data-focus-key": "review-note-file",
        },
      });
      for (const path of fileRefs) {
        const option = el("option", { attrs: { value: path }, text: wbSingleLine(path, 96) });
        if (path === (st.file || fileRefs[0])) option.selected = true;
        select.append(option);
      }
      lineBox.append(select);
    }
    lineBox.append(
      el("input", {
        className: "ac-wb-input",
        id: "consoleReviewNoteLine",
        attrs: {
          type: "text",
          inputmode: "numeric",
          maxlength: "7",
          autocomplete: "off",
          placeholder: t("reviewNoteLinePlaceholder"),
          "aria-label": t("reviewNoteLineLabel"),
          "data-focus-key": "review-note-line",
        },
        value: st.line || "",
      }),
      uiButton({
        id: "consoleReviewNoteAddRef",
        label: t("reviewNoteAddRef"),
        variant: "secondary",
        size: "sm",
        disabled: !fileRefs.length,
        disabledReason: t("reviewNoteNoFiles"),
        attrs: {
          "data-review-action": "add-ref",
          "data-focus-key": "review-note-add-ref",
          title: fileRefs.length ? t("reviewNoteAddRef") : t("reviewNoteNoFiles"),
        },
      })
    );
    section.append(lineBox);
    const refsBlock = el("div", { className: "ac-wb-review-refs-block" });
    refsBlock.append(
      el("h4", { className: "ac-wb-subtitle", text: t("reviewNoteRefsLabel") }),
      el("p", {
        className: "ac-wb-empty",
        id: "consoleReviewNoteRefsEmpty",
        hidden: Array.isArray(st.refs) && st.refs.length > 0,
        text: t("reviewNoteRefsEmpty"),
      })
    );
    const refsList = el("ul", {
      className: "ac-wb-review-refs",
      id: "consoleReviewNoteRefs",
      attrs: { "aria-label": t("reviewNoteRefsLabel") },
    });
    (Array.isArray(st.refs) ? st.refs : []).forEach((ref, index) => refsList.append(reviewNoteRefNode(ref, index)));
    refsBlock.append(refsList);
    section.append(refsBlock);
    // Actions.
    const actions = el("div", { className: "ac-wb-review-actions" }, [
      uiButton({
        id: "consoleReviewNoteCopy",
        label: t("reviewNoteCopy"),
        variant: "secondary",
        size: "md",
        attrs: {
          "data-review-action": "copy",
          "data-available": hasContent ? "true" : "false",
          "data-has-content": hasContent ? "true" : "false",
          "data-focus-key": "review-note-copy",
        },
      }),
      uiButton({
        id: "consoleReviewNoteUseGoal",
        label: t("reviewNoteUseGoal"),
        variant: "secondary",
        size: "md",
        disabled: !avail.goal || !hasContent,
        attrs: {
          "data-review-action": "use-goal",
          "data-available": avail.goal ? "true" : "false",
          "data-focus-key": "review-note-use-goal",
          "aria-describedby": "consoleReviewNoteGoalHint",
        },
      }),
      uiButton({
        id: "consoleReviewNoteUseSteer",
        label: t("reviewNoteUseSteer"),
        variant: "secondary",
        size: "md",
        disabled: !avail.steer || !hasContent,
        attrs: {
          "data-review-action": "use-steer",
          "data-available": avail.steer ? "true" : "false",
          "data-denial": avail.steer ? "" : avail.steerDenial,
          "data-focus-key": "review-note-use-steer",
          "aria-describedby": "consoleReviewNoteSteerHint",
        },
      }),
    ]);
    section.append(actions);
    section.append(
      el("p", {
        className: "ac-wb-hint",
        id: "consoleReviewNoteGoalHint",
        attrs: { "data-available": avail.goal ? "true" : "false" },
        text: reviewNoteGoalHintText(avail, hasContent),
      }),
      el("p", {
        className: "ac-wb-hint",
        id: "consoleReviewNoteSteerHint",
        attrs: { "data-available": avail.steer ? "true" : "false" },
        text: reviewNoteSteerHintText(avail, hasContent),
      })
    );
    // Stage 7A: batch of freeform note + references + unresolved in-memory comments.
    const batchComments = reviewNoteCommentsFor(task, approvalId);
    const unresolvedCount = unresolvedReviewComments({ comments: batchComments }).length;
    const resolvedCount = resolvedReviewComments({ comments: batchComments }).length;
    const batch = el("section", {
      className: "ac-review-batch",
      id: "consoleReviewBatch",
      attrs: {
        "aria-labelledby": "consoleReviewBatchTitle",
        "data-review-batch": "true",
        "data-unresolved": String(unresolvedCount),
        "data-resolved": String(resolvedCount),
        "data-open": st.batchOpen ? "true" : "false",
      },
    }, [
      el("h4", { className: "ac-wb-subtitle", id: "consoleReviewBatchTitle", text: t("reviewBatchTitle") }),
      el("p", { className: "ac-wb-hint", id: "consoleReviewBatchHonest", text: t("reviewBatchHonest") }),
      el("p", { className: "ac-wb-hint", id: "consoleReviewBatchSummary", text: t("reviewBatchSummary", { unresolved: String(unresolvedCount), resolved: String(resolvedCount) }) }),
      uiButton({
        id: "consoleReviewBatchSend",
        label: unresolvedCount === 1 ? t("reviewBatchSendOne", { count: String(unresolvedCount) }) : t("reviewBatchSend", { count: String(unresolvedCount) }),
        variant: "secondary",
        size: "md",
        disabled: unresolvedCount === 0,
        attrs: {
          "data-review-action": "batch-send",
          "data-focus-key": "review-batch-send",
          "aria-describedby": "consoleReviewBatchHint",
          "data-available": unresolvedCount > 0 ? "true" : "false",
        },
      }),
      el("p", {
        className: "ac-wb-hint",
        id: "consoleReviewBatchHint",
        attrs: { "data-available": unresolvedCount > 0 ? "true" : "false" },
        text: unresolvedCount > 0 ? t("reviewBatchSendHint") : t("reviewBatchNoComments"),
      }),
      el("p", { className: "ac-wb-empty", id: "consoleReviewBatchEmpty", hidden: Boolean(composed), text: t("reviewBatchPreviewEmpty") }),
      el("div", { className: "ac-review-batch-preview", id: "consoleReviewBatchPreviewBox", hidden: !(st.batchOpen && composed) }, [
        el("h5", { className: "ac-wb-subtitle", text: t("reviewBatchPreviewTitle") }),
        el("pre", {
          className: "ac-review-batch-pre",
          id: "consoleReviewBatchPreview",
          attrs: { tabindex: "0", "data-review-batch-preview": "true" },
          text: st.batchOpen && composed ? composed : "",
        }),
      ]),
      el("div", { className: "ac-wb-actions ac-review-batch-actions", id: "consoleReviewBatchActions", hidden: !(st.batchOpen && composed) }, [
        uiButton({
          id: "consoleReviewBatchCopy",
          label: t("reviewBatchCopy"),
          variant: "secondary",
          size: "md",
          attrs: { "data-review-action": "batch-copy", "data-focus-key": "review-batch-copy" },
        }),
        uiButton({
          id: "consoleReviewBatchUseGoal",
          label: t("reviewBatchUseGoal"),
          variant: "secondary",
          size: "md",
          disabled: !avail.goal || !composed,
          attrs: { "data-review-action": "batch-use-goal", "data-focus-key": "review-batch-use-goal" },
        }),
        uiButton({
          id: "consoleReviewBatchUseSteer",
          label: t("reviewBatchUseSteer"),
          variant: "secondary",
          size: "md",
          disabled: !avail.steer || !composed,
          attrs: { "data-review-action": "batch-use-steer", "data-focus-key": "review-batch-use-steer" },
        }),
      ]),
      el("p", { className: "ac-wb-hint", id: "consoleReviewBatchNote", hidden: !st.batchOpen, text: t("reviewBatchDecisionHint") }),
      el("p", { className: "ac-wb-status", id: "consoleReviewBatchStatus", attrs: { role: "status", "aria-live": "polite" }, hidden: !st.batchStatusKey, text: st.batchStatusKey ? t(st.batchStatusKey, st.batchStatusParams || {}) : "" }),
    ]);
    section.append(batch);
    return section;
  }

  return {
    applyReviewNoteControls, renderApprovalReviewNoteSection, reviewDecisionBatchFor,
    reviewNoteApprovalState, reviewNoteCommentsFor, renderReviewNoteRefs,
    reviewNoteComposedFor,
  };
}
