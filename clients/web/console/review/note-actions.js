import {
  addReviewRef, normalizeReviewNoteText, formatReviewFileRef, removeReviewRef,
  appendReviewNote, REVIEW_GOAL_REASON_MAX, REVIEW_STEER_MAX,
} from "../core/control.js";
import { byId } from "../core/dom.js";
import { unresolvedReviewComments } from "../core/review.js";
import { goalRevisionEligibility, steerEligibility, STEER_MAX_LENGTH } from "../core/stage3b.js";
import { reviewNoteAvailability } from "./notes.js";
import { t } from "../shell/language.js";

async function copyReviewNoteText(textValue) {
  try {
    if (
      typeof navigator !== "undefined" &&
      navigator.clipboard &&
      typeof navigator.clipboard.writeText === "function"
    ) {
      await navigator.clipboard.writeText(textValue);
      return true;
    }
  } catch {
    // Fall through to the selection fallback.
  }
  try {
    if (typeof document === "undefined" || !document.body) return false;
    const area = document.createElement("textarea");
    area.value = textValue;
    area.setAttribute("readonly", "true");
    area.setAttribute("aria-hidden", "true");
    area.style.position = "fixed";
    area.style.top = "-1000px";
    area.style.opacity = "0";
    document.body.append(area);
    area.select();
    const ok =
      typeof document.execCommand === "function" ? Boolean(document.execCommand("copy")) : false;
    area.remove();
    return ok;
  } catch {
    return false;
  }
}

function focusReviewGoalReason() {
  const reason = byId("consoleGoalReason");
  if (!reason) return;
  try {
    reason.scrollIntoView({ block: "center", inline: "nearest" });
  } catch {
    // Ignore.
  }
  if (typeof reason.focus === "function") reason.focus({ preventScroll: true });
}

function focusReviewSteerInput() {
  const input = byId("consoleSteerInput");
  if (!input) return;
  try {
    input.scrollIntoView({ block: "center", inline: "nearest" });
  } catch {
    // Ignore.
  }
  if (typeof input.focus === "function") input.focus({ preventScroll: true });
}

const LEGACY_REVIEW_NOTE_ACTIONS = new Set(["add-file", "add-ref", "remove-ref", "copy", "use-goal", "use-steer"]);

export { copyReviewNoteText };

export function createNoteActions({
  workbenchTask, reviewNoteApprovalState, reviewNoteCommentsFor, applyReviewNoteControls,
  handleReviewCommentAction, renderReviewNoteRefs, reviewNoteComposedFor, goalDraftFor,
  setWorkspaceTab, renderWorkbenchGoal, stage3bTaskState, renderWorkbenchSteer,
}) {
  function handleReviewBatchSend() {
    const section = byId("consoleReviewNote");
    const task = workbenchTask();
    if (!section || !task) return;
    const approvalId = section.dataset.approvalId || "";
    if (!approvalId) return;
    const st = reviewNoteApprovalState(task, approvalId);
    const comments = reviewNoteCommentsFor(task, approvalId);
    const unresolved = unresolvedReviewComments({ comments }).length;
    if (!unresolved) {
      st.batchOpen = false;
      st.batchStatusKey = "reviewBatchNoComments";
      st.batchStatusParams = null;
      applyReviewNoteControls();
      return;
    }
    st.batchOpen = true;
    st.batchStatusKey = "";
    st.batchStatusParams = null;
    st.errorCode = "";
    applyReviewNoteControls();
    const preview = byId("consoleReviewBatchPreview");
    if (preview && typeof preview.focus === "function") {
      try {
        preview.focus({ preventScroll: true });
        preview.scrollIntoView({ block: "nearest", inline: "nearest" });
      } catch {
        // Best-effort focus.
      }
    }
  }

  function handleReviewUiAction(elm, event = null) {
    if (!elm) return;
    const action = elm.getAttribute("data-review-action") || "";
    if (LEGACY_REVIEW_NOTE_ACTIONS.has(action)) {
      handleReviewNoteAction(elm, event);
      return;
    }
    handleReviewCommentAction(elm, event);
  }

  function handleReviewNoteAction(elm, event = null) {
    if (!elm) return;
    const section = byId("consoleReviewNote");
    const task = workbenchTask();
    if (!section || !task) return;
    const approvalId = section.dataset.approvalId || "";
    if (!approvalId) return;
    const st = reviewNoteApprovalState(task, approvalId);
    const action = elm.getAttribute("data-review-action");
    if (action === "add-file") {
      const path = elm.getAttribute("data-path") || "";
      const res = addReviewRef(st.refs, path);
      if (res.error) {
        st.errorCode = res.error;
      } else {
        st.refs = res.refs;
        st.file = normalizeReviewNoteText(path).text ? path : st.file;
        st.errorCode = "";
        st.statusKey = "";
        st.copyState = "";
      }
      renderReviewNoteRefs();
      applyReviewNoteControls();
      return;
    }
    if (action === "add-ref") {
      const select = byId("consoleReviewNoteFileSelect");
      const lineInput = byId("consoleReviewNoteLine");
      st.line = lineInput ? String(lineInput.value || "") : st.line || "";
      const file = select && select.value ? select.value : st.file || "";
      const formatted = formatReviewFileRef(file, st.line);
      if (formatted.error) {
        st.errorCode = formatted.error;
        applyReviewNoteControls();
        if (lineInput && typeof lineInput.focus === "function") lineInput.focus({ preventScroll: true });
        return;
      }
      const res = addReviewRef(st.refs, formatted.ref);
      if (res.error) {
        st.errorCode = res.error;
      } else {
        st.refs = res.refs;
        st.file = formatted.path;
        st.line = "";
        if (lineInput) lineInput.value = "";
        st.errorCode = "";
        st.statusKey = "";
        st.copyState = "";
      }
      renderReviewNoteRefs();
      applyReviewNoteControls();
      if (!res.error && lineInput && typeof lineInput.focus === "function") {
        lineInput.focus({ preventScroll: true });
      }
      return;
    }
    if (action === "remove-ref") {
      const ref = elm.getAttribute("data-ref") || "";
      st.refs = removeReviewRef(st.refs, ref);
      st.errorCode = "";
      renderReviewNoteRefs();
      applyReviewNoteControls();
      const fallback = byId("consoleReviewNoteAddRef") || byId("consoleReviewNoteInput");
      if (fallback && typeof fallback.focus === "function") fallback.focus({ preventScroll: true });
      return;
    }
    if (action === "copy") {
      const composed = reviewNoteComposedFor(st, approvalId);
      if (!composed) {
        st.errorCode = "";
        st.statusKey = "reviewNoteCopyEmpty";
        st.statusParams = {};
        st.copyState = "empty";
        applyReviewNoteControls();
        return;
      }
      void copyReviewNoteText(composed).then((ok) => {
        st.errorCode = "";
        st.statusKey = ok ? "reviewNoteCopyDone" : "reviewNoteCopyFailed";
        st.statusParams = {};
        st.copyState = ok ? "copied" : "failed";
        if (st.batchOpen) {
          st.batchStatusKey = ok ? "reviewBatchCopyDone" : "reviewBatchCopyFailed";
          st.batchStatusParams = null;
        }
        applyReviewNoteControls();
      });
      return;
    }
    if (action === "use-goal") {
      const avail = reviewNoteAvailability(task);
      const composed = reviewNoteComposedFor(st, approvalId);
      if (!avail.goal || !goalRevisionEligibility(task).available) {
        st.errorCode = "GOAL_UNAVAILABLE";
        st.statusKey = "";
        st.copyState = "";
        applyReviewNoteControls();
        return;
      }
      if (!composed) {
        st.errorCode = "EMPTY_NOTE";
        st.statusKey = "";
        st.copyState = "";
        applyReviewNoteControls();
        return;
      }
      const draft = goalDraftFor(task);
      draft.reason = appendReviewNote(draft.reason, composed, {
        max: REVIEW_GOAL_REASON_MAX,
        singleLine: true,
      });
      draft.reasonTouched = true;
      st.errorCode = "";
      st.statusKey = "reviewNoteUseGoalDone";
      st.statusParams = {};
      st.copyState = "";
      setWorkspaceTab("goal", { focusHeading: false, updateUrl: true });
      renderWorkbenchGoal(task);
      const reasonNode = byId("consoleGoalReason");
      if (reasonNode && reasonNode.value !== draft.reason) reasonNode.value = draft.reason;
      focusReviewGoalReason();
      applyReviewNoteControls();
      return;
    }
    if (action === "use-steer") {
      const elig = steerEligibility(task);
      const composed = reviewNoteComposedFor(st, approvalId);
      if (!elig.eligible) {
        st.errorCode = "STEER_UNAVAILABLE";
        st.statusKey = "";
        st.copyState = "";
        applyReviewNoteControls();
        return;
      }
      if (!composed) {
        st.errorCode = "EMPTY_NOTE";
        st.statusKey = "";
        st.copyState = "";
        applyReviewNoteControls();
        return;
      }
      const per = stage3bTaskState(task).steer;
      per.instruction = appendReviewNote(per.instruction, composed, { max: REVIEW_STEER_MAX });
      per.touched = true;
      per.validationText = "";
      per.error = null;
      st.errorCode = "";
      st.statusKey = "reviewNoteUseSteerDone";
      st.statusParams = {};
      st.copyState = "";
      setWorkspaceTab("goal", { focusHeading: false, updateUrl: true });
      renderWorkbenchSteer(task);
      // steerRenderSignature does not include the draft instruction, so sync the
      // controlled textarea/counter explicitly even when the render was skipped.
      const steerInput = byId("consoleSteerInput");
      if (steerInput && steerInput.value !== per.instruction) steerInput.value = per.instruction;
      const steerCount = byId("consoleSteerCharCount");
      if (steerCount) {
        steerCount.textContent = t("wbSteerCharCount", {
          count: String(String(per.instruction || "").length),
          max: STEER_MAX_LENGTH,
        });
      }
      const steerValidation = byId("consoleSteerValidation");
      if (steerValidation) steerValidation.textContent = "";
      focusReviewSteerInput();
      applyReviewNoteControls();
    }
  }

  return { handleReviewBatchSend, handleReviewNoteAction, handleReviewUiAction };
}
