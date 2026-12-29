// Render the current workbench and dispatch its delegated actions.

import { STAGE3B_ACTIONS } from "../actions/dispatch.js";
import { byId } from "../core/dom.js";
import { approvalGovernance, upperCode } from "../core/workbench.js";
import { wbFocusNode } from "../panels/common.js";
import { t } from "./language.js";

export function createWorkbench({
  readWorkspace, getWorkbench, workbenchTask, renderWorkbenchStage3b, updateWorkspaceTabs,
  renderWorkbenchOverview, renderWorkbenchApprovals, renderWorkbenchActivity,
  renderWorkbenchContext, renderWorkbenchHandoff, renderOverviewHandoffSummary,
  renderWorkbenchHold, maybeSelectDefaultApproval, handleStage3bAction, openHoldConfirm,
  wbCurrentApprovalDetail, selectWorkbenchApproval, openDecisionVetoConfirm,
  reviewDecisionBatchFor, submitWorkbenchDecision, loadWorkbenchActivity,
  loadWorkbenchContextAudit,
}) {
  function legacyControlsVisible() {
    const state = readWorkspace();
    if (
      !state.workspace ||
      state.createMode ||
      state.workspace.invalid ||
      state.workspace.error
    ) {
      return false;
    }
    const wrapper = byId("consoleLegacyControls");
    let wrapperDisplayNone = false;
    try {
      wrapperDisplayNone = Boolean(wrapper && window.getComputedStyle(wrapper).display === "none");
    } catch {
      wrapperDisplayNone = Boolean(wrapper && wrapper.hidden);
    }
    for (const id of ["goalRevisionCard", "taskControlCard", "takeoverCard", "steerCard"]) {
      const card = byId(id);
      if (!card || card.hidden) continue;
      if (card.closest && card.closest("[hidden]")) {
        let ancestor = card.closest("[hidden]");
        while (ancestor && ancestor !== wrapper) {
          if (ancestor.hidden) break;
          ancestor = ancestor.parentElement ? ancestor.parentElement.closest("[hidden]") : null;
        }
        if (ancestor && ancestor !== wrapper) continue;
      }
      try {
        const style = window.getComputedStyle(card);
        if (style.display === "none" || style.visibility === "hidden") continue;
      } catch {
        // Non-browser test environments: hidden attrs are sufficient.
      }
      if (!wrapperDisplayNone && typeof card.getBoundingClientRect === "function") {
        const rect = card.getBoundingClientRect();
        if (rect.width === 0 && rect.height === 0) continue;
      }
      return true;
    }
    return false;
  }

  function updateLegacyControlsVisibility() {
    const wb = getWorkbench();
    const wrapper = byId("consoleLegacyControls");
    if (!wrapper) return;
    // Stage 3B retires legacy control cards from the native default. They are
    // shown only when the explicit legacy-cards fallback is enabled (or in the
    // ?legacy=1 page, which does not boot the console).
    const fallback = Boolean(wb && wb.legacyCards);
    const empty = !fallback || !legacyControlsVisible();
    wrapper.hidden = empty;
    wrapper.dataset.empty = empty ? "true" : "false";
  }

  function updateLegacyCardsToggle() {
    const state = readWorkspace();
    const wb = getWorkbench();
    updateLegacyControlsVisibility();
    try {
      const button = byId("consoleLegacyCardsToggle");
      const active = Boolean(
        wb.legacyCards && state.workspace && !state.createMode && !state.workspace.invalid && !state.workspace.error
      );
      if (button) {
        const label = t(active ? "wbLegacyCardsHide" : "wbLegacyCardsShow");
        if (button.textContent !== label) button.textContent = label;
        button.setAttribute("aria-pressed", active ? "true" : "false");
      }
      document.body.classList.toggle("console-legacy-cards", active);
    } catch {
      // Best-effort body class.
    }
  }

  function renderWorkbench() {
    const state = readWorkspace();
    const wb = getWorkbench();
    const task = workbenchTask();
    const valid = Boolean(
      task &&
        state.workspace &&
        !state.workspace.invalid &&
        !state.workspace.error &&
        !state.createMode
    );
    const sections = [
      ["consoleWorkbenchOverview", "overview"],
      ["consoleApprovals", "approvals"],
      ["consoleActivity", "activity"],
      ["consoleContextAudit", "context"],
      ["consoleHandoff", "handoff"],
    ];
    if (!valid) {
      for (const [id, key] of sections) {
        const node = byId(id);
        if (!node) continue;
        node.hidden = true;
        if (node.childElementCount) node.replaceChildren();
        wb.sectionKeys[key] = "";
      }
      renderWorkbenchStage3b();
      updateWorkspaceTabs(false);
      const compat = byId("consoleOverviewCompat");
      if (compat) compat.replaceChildren();
      updateLegacyCardsToggle();
      return;
    }
    renderWorkbenchOverview(task);
    renderWorkbenchApprovals(task);
    renderWorkbenchActivity(task);
    renderWorkbenchContext(task);
    renderWorkbenchHandoff(task);
    renderOverviewHandoffSummary(task);
    renderWorkbenchHold(task);
    renderWorkbenchStage3b();
    updateWorkspaceTabs(true);
    maybeSelectDefaultApproval();
    updateLegacyCardsToggle();
  }

  function toggleLegacyCards() {
    const state = readWorkspace();
    const wb = getWorkbench();
    if (!state.workspace || state.createMode) return;
    wb.legacyCards = !wb.legacyCards;
    updateLegacyCardsToggle();
  }

  function handleWorkbenchAction(actionEl) {
    const state = readWorkspace();
    const wb = getWorkbench();
    if (!actionEl) return;
    const action = actionEl.getAttribute("data-wb-action");
    if (STAGE3B_ACTIONS.has(action)) {
      handleStage3bAction(actionEl);
      return;
    }
    if (action === "toggle-legacy-cards") {
      toggleLegacyCards();
      return;
    }
    if (action === "hold") {
      void openHoldConfirm(workbenchTask());
      return;
    }
    if (action === "toggle-review-changes") {
      const task = workbenchTask();
      const raw = wbCurrentApprovalDetail(task);
      if (!task || !raw) return;
      const gov = approvalGovernance(raw, { task, actor: state.actor, now: Date.now() });
      if (!gov) return;
      const id = gov.approvalId;
      if (!wb.disclosures || typeof wb.disclosures !== "object") wb.disclosures = {};
      const key = `${id}:review-changes`;
      const next = !wb.disclosures[key];
      wb.disclosures[key] = next;
      if (next && wb.disclosures[`${id}:preview`] === undefined) {
        wb.disclosures[`${id}:preview`] = true;
      }
      renderWorkbench();
      if (next) wbFocusNode("consoleApprovalPreviewSummary");
      else wbFocusNode("consoleReviewChangesToggle");
      return;
    }
    if (action === "select-approval" || action === "retry-approval") {
      selectWorkbenchApproval(actionEl.getAttribute("data-approval-id"));
      return;
    }
    if (action === "decide") {
      const choice = upperCode(actionEl.getAttribute("data-choice"), 32);
      if (actionEl.getAttribute("data-confirm") === "true") {
        const task = workbenchTask();
        const raw = wbCurrentApprovalDetail(task);
        const gov = raw ? approvalGovernance(raw, { task, actor: state.actor, now: Date.now() }) : null;
        if (task && raw && gov && gov.canDecide && !wb.decision.inFlight) {
          void openDecisionVetoConfirm(task, gov, raw, choice);
        }
        return;
      }
      // Stage 7B: positive direct submit sends the review-note batch (note +
      // refs + unresolved in-memory comments) as the decision reason when it is
      // non-empty; an empty batch keeps the exact 4-field body.
      const directTask = workbenchTask();
      const directApproval = wbCurrentApprovalDetail(directTask);
      const directReason = directApproval
        ? reviewDecisionBatchFor(directTask, directApproval.approvalId)
        : "";
      void submitWorkbenchDecision(choice, { reason: directReason });
      return;
    }
    if (action === "refresh-activity" || action === "retry-activity") {
      loadWorkbenchActivity({ force: true }).then(() => wbFocusNode("consoleActivity"));
      return;
    }
    if (action === "refresh-context" || action === "retry-context") {
      loadWorkbenchContextAudit({ force: true }).then(() => wbFocusNode("consoleContextAudit"));
      return;
    }
  }

  return { updateLegacyCardsToggle, renderWorkbench, handleWorkbenchAction };
}
