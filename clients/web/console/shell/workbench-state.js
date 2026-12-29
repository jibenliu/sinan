// Reset task-local UI and advance request sequences on navigation. Async handlers must re-read the current state after each await.

import { newStage3bState } from "../actions/drafts.js";
import { createReviewMemory } from "../core/review.js";

export function createWorkbenchState({
  peekStage4, closeStage4Overlays, getDraftState, updateLegacyCardsToggle,
}) {
  let activeWorkbench = {
    selectedApprovalId: "",
    review: createReviewMemory(""),
    approvalLoading: "",
    approvalSelectError: null,
    decision: {
      approvalId: "",
      choice: "",
      inFlight: false,
      error: null,
      notice: null,
      requestSeq: 0,
    },
    hold: {
      inFlight: false,
      reason: "",
      reasonTouched: false,
      error: null,
      notice: null,
      requestSeq: 0,
    },
    activity: {
      taskId: "",
      status: "idle",
      data: null,
      error: "",
      loadedRev: "",
      requestSeq: 0,
      inFlight: false,
    },
    context: {
      taskId: "",
      status: "idle",
      data: null,
      error: "",
      loadedRev: "",
      requestSeq: 0,
      inFlight: false,
    },
    sectionKeys: {
      overview: "",
      approvals: "",
      activity: "",
      context: "",
      handoff: "",
    },
    disclosures: {},
    legacyCards: false,
    stage3b: null,
  };

  function getWorkbench() {
    return activeWorkbench;
  }

  function rememberPanel(section, signature) {
    activeWorkbench.sectionKeys[section] = signature;
  }

  function resetWorkbenchState({ keepStage3bDrafts = false } = {}) {
    const overlay = peekStage4();
    if (overlay) {
      closeStage4Overlays({ restoreFocus: false });
      overlay.sectionActive = "";
      overlay.reviewNotes = {};
    }
    const prev = activeWorkbench || {};
    const prevStage3b = getDraftState() || null;
    activeWorkbench = {
      selectedApprovalId: "",
      review: createReviewMemory(""),
      approvalLoading: "",
      approvalSelectError: null,
      decision: {
        approvalId: "",
        choice: "",
        inFlight: false,
        error: null,
        notice: null,
        requestSeq: (prev.decision ? prev.decision.requestSeq : 0) + 1,
      },
      hold: {
        inFlight: false,
        reason: "",
        reasonTouched: false,
        error: null,
        notice: null,
        requestSeq: (prev.hold ? prev.hold.requestSeq : 0) + 1,
      },
      activity: {
        taskId: "",
        status: "idle",
        data: null,
        error: "",
        loadedRev: "",
        requestSeq: (prev.activity ? prev.activity.requestSeq : 0) + 1,
        inFlight: false,
      },
      context: {
        taskId: "",
        status: "idle",
        data: null,
        error: "",
        loadedRev: "",
        requestSeq: (prev.context ? prev.context.requestSeq : 0) + 1,
        inFlight: false,
      },
      sectionKeys: { overview: "", approvals: "", activity: "", context: "", handoff: "" },
      disclosures: {},
      legacyCards: false,
      stage3b: newStage3bState(prevStage3b, { keepDrafts: keepStage3bDrafts }),
    };
    try {
      document.body.classList.remove("console-legacy-cards");
    } catch {
      // Ignore.
    }
    updateLegacyCardsToggle();
  }

  return { getWorkbench, rememberPanel, resetWorkbenchState };
}
