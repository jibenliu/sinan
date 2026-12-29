/*
 * Browser Back/Forward (popstate) handling for deep links and list entries.
 * Keeps the existing history-entry contract and tab/approval sync.
 */

import { byId } from "../core/dom.js";
import { safeDeepLinkId } from "../core/format.js";
import { resolveInitialTab } from "../core/ui.js";
import {
  isLegacyMode, queryTabValue, queryViewValue, replaceUrl, safeParams,
} from "../shell/url.js";

export function createHistory({
  state, peekStage4, hasOpenStage4Overlay, closeStage4Overlays, showWorkspaceInvalidLink,
  openWorkspace, destroyWizard, resetWorkspacePanels, resetWorkbenchState,
  clearBridgeSelection, invalidateView, applyWorkspaceTabDom, updateWorkspaceTabs,
  updateChrome, renderView, loadNodes, pollNow, bumpWorkspaceOpenSeq, workspaceUrl,
}) {
  async function onPopState() {
    if (isLegacyMode()) return;
    if (peekStage4() && hasOpenStage4Overlay()) {
      closeStage4Overlays({ restoreFocus: false });
    }
    const params = safeParams();
    const rawTask = (params.get("task") || "").trim();
    const rawApproval = (params.get("approval") || "").trim();
    const qTask = rawTask ? safeDeepLinkId(rawTask) : "";
    const qApproval = rawApproval ? safeDeepLinkId(rawApproval) : "";
    if ((rawTask && !qTask) || (rawApproval && !qApproval)) {
      showWorkspaceInvalidLink();
      return;
    }
    if (qTask || qApproval) {
      const sameTask =
        state.view === "workspace" &&
        state.workspace &&
        state.workspace.taskId === qTask &&
        String(state.workspace.approvalId || "") === String(qApproval || "");
      if (sameTask) {
        // Tab/approval only history entry: sync the tab from the URL.
        state.workspaceTab = resolveInitialTab({ tab: queryTabValue(), approval: qApproval });
        applyWorkspaceTabDom({ focusHeading: false });
        updateWorkspaceTabs(true);
        replaceUrl(workspaceUrl(qTask, qApproval, state.workspaceTab));
        return;
      }
      await openWorkspace({ taskId: qTask, approvalId: qApproval, deepLink: true, fromHistory: true });
      return;
    }
    // Back to a list/dashboard entry: leave the workspace without adding history.
    if (state.workspace || state.createMode) {
      bumpWorkspaceOpenSeq();
      if (state.createMode) destroyWizard({ flush: true });
      state.workspace = null;
      state.createMode = false;
      resetWorkspacePanels("");
      resetWorkbenchState();
      state.currentTask = null;
      state.currentApproval = null;
      clearBridgeSelection();
      state.lastWorkspaceKey = "";
      invalidateView();
      state.returnView = "needs";
      try {
        document.body.classList.remove("console-workspace", "console-create");
      } catch {
        // Ignore.
      }
    }
    const qView = queryViewValue();
    const allowed = ["needs", "progress", "done", "tasks", "overview", "nodes", "settings", "advanced"];
    state.view = qView && allowed.includes(qView) ? qView : "needs";
    invalidateView();
    updateChrome();
    renderView({ force: true });
    if (state.view === "nodes") loadNodes();
    try {
      pollNow();
    } catch {
      // Best-effort refresh.
    }
    const titleEl = byId("consoleViewTitle");
    if (titleEl && typeof titleEl.focus === "function") {
      try {
        titleEl.focus({ preventScroll: true });
      } catch {
        // Best-effort.
      }
    }
  }

  return { onPopState };
}
