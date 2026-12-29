// Delegate shell events to the owning feature. Listeners are installed once by mountShell.

import { REVIEW_NOTE_MAX_CHARS } from "../core/control.js";
import { byId } from "../core/dom.js";
import { safeDeepLinkId } from "../core/format.js";
import { toggleViewed } from "../core/review.js";
import { SELECTORS } from "../core/selectors.js";
import { nextTabKey } from "../core/ui.js";
import { wbFocusNode } from "../panels/common.js";
import { updateReviewComposerDom } from "../review/comments.js";
import { copyReviewNoteText } from "../review/note-actions.js";
import { closeProfileMenu } from "./chrome.js";
import { isEditableTarget } from "./dom.js";
import { t } from "./language.js";
import { VIEW_ALIASES } from "./url.js";

export function createRootHandlers({
  openWorkspace, readView, renderView, switchView, handleReviewUiAction,
  handleWorkbenchAction, setWorkspaceTab, setLanguage, setThemePreference,
  dismissDeepLinkNotice, renderTaskWorkspaceDetails, peekStage4, stage4State,
  closeNeedsDock, leaveWorkspace, enterCreate, openNeedsDock, fetchSopProjection,
  fetchEvidenceBundles, manualRefresh, refreshOverviewManual, loadNodes, toggleLanguage,
  toggleTheme, loadMoreTasks, toggleApproverQueue, applyDevActor, clearPreferences,
  onStage3bInput, reviewUiState, workbenchTask, reviewNoteApprovalState,
  applyReviewNoteControls, onStage3bChange, rerenderReviewView, applyProjectInput,
  setAutoRefresh, setApproverQueue, hasOpenStage4Overlay, cancelOpenStage3bConfirmations,
  bridge, refreshStage3bAfterMutation,
}) {
  const outputRetryInFlight = new Set();
  function handleReview(button) {
    if (!button) return;
    const row = button.closest ? button.closest("[data-task-id]") : null;
    const taskId = safeDeepLinkId(
      String(button.getAttribute("data-task-id") || (row && row.getAttribute("data-task-id")) || "")
    );
    const approvalId = safeDeepLinkId(
      String(button.getAttribute("data-approval-id") || (row && row.getAttribute("data-approval-id")) || "")
    );
    openWorkspace({ taskId, approvalId, deepLink: false });
  }

  function handleNavClick(view) {
    const state = readView();
    if (!view) return;
    const normalized = VIEW_ALIASES[view] || view;
    if (normalized === state.view && !state.workspace && !state.createMode) {
      renderView({ force: true });
      return;
    }
    switchView(view);
  }

  /* Events ----------------------------------------------------------------- */

  function onRootClick(event) {
    const state = readView();
    const target = event.target;
    if (!target || typeof target.closest !== "function") return;
    const topbarAction = target.closest("[data-topbar-action]");
    if (topbarAction) {
      event.preventDefault();
      const action = topbarAction.getAttribute("data-topbar-action");
      closeProfileMenu();
      if (action === "brand" || action === "tasks") handleNavClick("tasks");
      else if (action === "needs") handleNavClick("needs-you");
      else if (action === "advanced") handleNavClick("advanced");
      else if (action === "settings") handleNavClick("settings");
      return;
    }
    const reviewAction = target.closest("[data-review-action]");
    if (reviewAction) {
      event.preventDefault();
      handleReviewUiAction(reviewAction, event);
      return;
    }
    const wbAction = target.closest("[data-wb-action]");
    if (wbAction) {
      event.preventDefault();
      handleWorkbenchAction(wbAction);
      return;
    }
    const tabButton = target.closest('[role="tab"][data-tab]');
    if (tabButton) {
      event.preventDefault();
      setWorkspaceTab(tabButton.getAttribute("data-tab"), { focusHeading: true, updateUrl: true, userInitiated: true });
      return;
    }
    const nav = target.closest("[data-nav]");
    if (nav) {
      event.preventDefault();
      handleNavClick(nav.getAttribute("data-nav"));
      return;
    }
    const langChoice = target.closest("[data-lang-choice]");
    if (langChoice) {
      event.preventDefault();
      setLanguage(langChoice.getAttribute("data-lang-choice"));
      closeProfileMenu();
      return;
    }
    const themeChoice = target.closest("[data-theme-choice]");
    if (themeChoice) {
      event.preventDefault();
      setThemePreference(themeChoice.getAttribute("data-theme-choice"));
      closeProfileMenu();
      return;
    }
    const actionEl = target.closest("[data-action]");
    if (!actionEl) return;
    const action = actionEl.getAttribute("data-action");
    if (action === "open-legacy-link") return;
    event.preventDefault();
    if (action === "dismiss-deep-link") {
      dismissDeepLinkNotice();
      if (state.workspace && state.currentTask) renderTaskWorkspaceDetails(byId("consoleWorkspaceDetails"));
      wbFocusNode("consoleWorkspaceTitle");
      return;
    }
    if (action === "copy-takeover-blocked-note") {
      const pre = byId(SELECTORS.takeoverBlockedOperatorNote);
      const text = pre ? pre.textContent || "" : "";
      if (text) {
        copyReviewNoteText(text).then((ok) => {
          const status = byId(SELECTORS.takeoverBlockedCopyStatus);
          if (status) status.textContent = ok ? t("takeoverBlockedCopied") : t("takeoverBlockedCopyFailed");
        });
      }
      return;
    }
    if (action === "result-export") {
      const details = byId("consoleOverviewTechnicalDetails");
      if (details) details.open = true;
      byId(SELECTORS.deliveryCommand)?.focus();
      return;
    }
    if (action === "copy-continuation" || action === "continue-task") {
      const task = workbenchTask();
      const text = byId("consoleContinuation")?.textContent;
      if (!text || task?.phase !== "DONE" || task.taskId !== state.workspace?.taskId) return;
      if (action === "copy-continuation") {
        copyReviewNoteText(text).then((ok) => {
          const status = byId("consoleContinuationStatus");
          if (status) status.textContent = t(ok ? "resultCopied" : "resultCopyFailed");
        });
      } else if (task.taskId === actionEl.getAttribute("data-task-id") &&
                 (!task.projectId || task.projectId === state.project)) {
        enterCreate({ actor: state.actor, project: state.project, text });
      }
      return;
    }
    if (action === "copy-delivery-command") {
      const pre = byId(SELECTORS.deliveryCommand);
      const text = pre ? pre.textContent || "" : "";
      if (text) {
        copyReviewNoteText(text).then((ok) => {
          const status = byId(SELECTORS.deliveryCommandCopyStatus);
          if (status) status.textContent = ok ? t("deliveryCommandCopied") : t("deliveryCommandCopyFailed");
        });
      }
      return;
    }
    if (action === "copy-technical-details") {
      const target = actionEl.getAttribute("data-copy-target") || "consoleTechnicalJson";
      const pre = byId(target);
      const text = pre ? pre.textContent || "" : "";
      if (text) copyReviewNoteText(text).then((ok) => {
        const status = byId(target === "consoleOverviewTechnicalJson" ? "consoleOverviewTechnicalCopyStatus" : "consoleTechnicalCopyStatus");
        if (status) status.textContent = ok ? t("wbDefaultTechnicalCopied") : "";
      });
      return;
    }
    if (action === "retry-output-apply") {
      const task = workbenchTask();
      if (!task || task.phase !== "DONE" || !task.taskId ||
          !task.currentRunId || !task.currentRunNodeId || !task.currentRunEpoch) return;
      const apply = task.outputApply;
      if (!apply || apply.status !== "FAILED" || apply.runId !== task.currentRunId ||
          apply.nodeId !== task.currentRunNodeId || outputRetryInFlight.has(task.taskId)) return;
      const retry = task.latestOutputApplyRetry;
      if (retry && retry.runId === task.currentRunId &&
          ["PENDING", "DELIVERED", "ACCEPTED"].includes(retry.status)) return;
      const statusEl = byId("consoleOutputApplyStatus");
      const notice = byId("consoleOutputApplyRetryNotice");
      actionEl.setAttribute("disabled", "disabled");
      if (notice) notice.textContent = t("resultApplyRetryRequested");
      outputRetryInFlight.add(task.taskId);
      const key = `output-apply-retry:${task.taskId}:${task.currentRunId}:${retry?.commandId || "initial"}`;
      (async () => {
        try {
          await bridge.api(`/v1/tasks/${encodeURIComponent(task.taskId)}/commands`, {
            method: "POST",
            body: {
              expectedTaskRev: String(task.rev),
              runId: task.currentRunId,
              epoch: task.currentRunEpoch,
              kind: "RETRY_OUTPUT_APPLY",
              reason: "Retry applying the accepted result to the project.",
            },
            idempotencyKey: key,
          });
          await refreshStage3bAfterMutation({ reloadExtras: true });
        } catch (error) {
          const code = error && error.code ? String(error.code) : "";
          if (notice) {
            notice.textContent = t(code === "OUTPUT_APPLY_IN_PROGRESS"
              ? "resultApplyRetryInFlight"
              : code && code.includes("RETRYABLE")
                ? "resultApplyRetryUnavailable"
                : "resultApplyRetryFailedSubmit");
          }
          await refreshStage3bAfterMutation({ reloadExtras: true });
        } finally {
          outputRetryInFlight.delete(task.taskId);
        }
      })();
      if (statusEl) statusEl.focus?.();
      return;
    }
    if (action === "review") {
      if (peekStage4() && stage4State().dock.open) closeNeedsDock({ restoreFocus: false });
      handleReview(actionEl);
      return;
    }
    if (action === "back") {
      leaveWorkspace();
      return;
    }
    if (action === "new-task") {
      enterCreate();
      return;
    }
    if (action === "open-needs-dock") {
      openNeedsDock();
      return;
    }
    if (action === "retry-sop") {
      fetchSopProjection({ force: true }).then(() => {
        const node = byId("consoleSopError") || byId("consoleSopPanel");
        if (node && typeof node.focus === "function") node.focus({ preventScroll: true });
      });
      return;
    }
    if (action === "retry-evidence") {
      fetchEvidenceBundles({ force: true }).then(() => {
        const node = byId("consoleEvidenceError") || byId("consoleEvidencePanel");
        if (node && typeof node.focus === "function") node.focus({ preventScroll: true });
      });
      return;
    }
    if (action === "refresh" || action === "retry") {
      manualRefresh();
      return;
    }
    if (action === "refresh-overview") {
      refreshOverviewManual();
      return;
    }
    if (action === "retry-workspace") {
      if (state.workspace && !state.workspace.invalid) {
        openWorkspace({
          taskId: state.workspace.taskId,
          approvalId: state.workspace.approvalId,
          deepLink: false,
          tab: state.workspaceTab,
        });
      }
      return;
    }
    if (action === "refresh-nodes") {
      loadNodes();
      return;
    }
    if (action === "toggle-lang") {
      toggleLanguage();
      return;
    }
    if (action === "toggle-theme") {
      toggleTheme();
      return;
    }
    if (action === "load-more") {
      loadMoreTasks();
      return;
    }
    if (action === "toggle-approver-queue") {
      toggleApproverQueue();
      return;
    }
    if (action === "apply-actor") {
      applyDevActor();
      return;
    }
    if (action === "clear-prefs") {
      clearPreferences();
    }
  }

  function onRootInput(event) {
    if (onStage3bInput(event)) return;
    const target = event.target;
    if (target && (target.id === "consoleReviewCommentInput" || target.id === "consoleReviewCommentSheetInput")) {
      const mem = reviewUiState();
      if (mem.composer) {
        mem.composer.text = String(target.value || "");
        mem.composer.errorKey = "";
        updateReviewComposerDom(mem);
      }
      return;
    }
    if (target && (target.id === "consoleReviewNoteInput" || target.id === "consoleReviewNoteLine")) {
      const section = byId("consoleReviewNote");
      const reviewTask = workbenchTask();
      if (section && reviewTask) {
        const st = reviewNoteApprovalState(reviewTask, section.dataset.approvalId || "");
        if (target.id === "consoleReviewNoteInput") {
          st.text = String(target.value || "");
          st.errorCode = String(target.value || "").length > REVIEW_NOTE_MAX_CHARS ? "TOO_LONG" : "";
          st.statusKey = "";
          st.copyState = "";
        } else {
          st.line = String(target.value || "");
          st.errorCode = "";
          st.statusKey = "";
          st.copyState = "";
        }
        applyReviewNoteControls();
      }
      return;
    }
  }

  function onRootChange(event) {
    onStage3bChange(event);
    const target = event.target;
    if (!target) return;
    if (target.matches && target.matches("[data-review-viewed]")) {
      const mem = reviewUiState();
      const path = target.getAttribute("data-path") || "";
      if (path) {
        toggleViewed(mem, path);
        mem.status = "reviewCommentSaved";
        mem.statusParams = null;
        rerenderReviewView({ focus: `consoleReviewViewed-${target.getAttribute("data-file-index") || "0"}` });
      }
      return;
    }
    if (target.id === "consoleReviewNoteFileSelect") {
      const section = byId("consoleReviewNote");
      const reviewTask = workbenchTask();
      if (section && reviewTask) {
        const st = reviewNoteApprovalState(reviewTask, section.dataset.approvalId || "");
        st.file = String(target.value || "");
        st.errorCode = "";
        applyReviewNoteControls();
      }
      return;
    }
    if (target.id === "consoleProject" || target.getAttribute("data-setting") === "project") {
      applyProjectInput(target.value);
      return;
    }
    if (target.id === "consoleSettingsAutoRefresh" || target.getAttribute("data-setting") === "auto-refresh") {
      setAutoRefresh(target.checked === true);
      return;
    }
    if (target.id === "consoleSettingsApproverQueue" || target.getAttribute("data-setting") === "approver-queue") {
      setApproverQueue(target.checked === true);
    }
  }

  function onRootKeydown(event) {
    const state = readView();
    const target = event.target;
    if (!target) return;
    const tabEl = target.closest ? target.closest('[role="tab"][data-tab]') : null;
    if (tabEl && ["ArrowRight", "ArrowLeft", "ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) {
      event.preventDefault();
      event.stopPropagation();
      const next = nextTabKey(tabEl.getAttribute("data-tab"), event.key);
      setWorkspaceTab(next, { focusHeading: true, updateUrl: true, userInitiated: true });
      return;
    }
    if (event.key === "Escape" && hasOpenStage4Overlay()) {
      return;
    }
    if (event.isComposing || event.keyCode === 229) {
      // IME composition: never submit/apply project or close the workspace.
      return;
    }
    if (
      event.key === "Enter" &&
      (target.id === "consoleProject" || target.getAttribute("data-setting") === "project")
    ) {
      event.preventDefault();
      applyProjectInput(target.value);
      return;
    }
    if (
      event.key === "Escape" &&
      (state.workspace || state.createMode) &&
      !(target.closest && target.closest("#legacyShell"))
    ) {
      if (cancelOpenStage3bConfirmations()) {
        event.preventDefault();
        return;
      }
    }
    if (
      event.key === "Escape" &&
      (state.workspace || state.createMode) &&
      !(target.closest && target.closest("#legacyShell")) &&
      !isEditableTarget(target)
    ) {
      event.preventDefault();
      leaveWorkspace();
    }
  }

  return { onRootClick, onRootInput, onRootChange, onRootKeydown };
}
