// Refresh bridge snapshots and reconcile the active view without rebuilding stable DOM.

import { byId } from "../core/dom.js";
import { formatTime, cleanText, buildNeedsYou } from "../core/format.js";
import { wbHumanDeadlineText } from "../panels/common.js";
import {
  countdownSecondsFrom, countdownDeadlineAttr, safeErrorText, stableSignatureValue,
} from "./dom.js";
import { t } from "./language.js";
import { isHidden } from "./session.js";

export function createRefreshController({
  bridge, state, renderView, updateChrome, setNotice, resolveRowTitle, isBooted,
  updateWorkbenchCountdownsInPlace, updateWorkspace, workspacePanelTaskId,
  panelRefreshKey, lastPanelKey, loadWorkspacePanels, scheduleTitlesForView,
  ensureWorkbenchExtras,
}) {
  function updateCountdownsInPlace() {
    try {
      for (const node of document.querySelectorAll(
        '[data-countdown="needs"], [data-countdown="workspace"]'
      )) {
        const deadline = node.getAttribute("data-deadline") || "";
        if (!deadline) continue;
        const text = wbHumanDeadlineText(countdownSecondsFrom(deadline));
        if (node.textContent !== text) node.textContent = text;
      }
    } catch {
      // Countdown text is best-effort.
    }
    try {
      if (bridge && typeof bridge.updateCountdowns === "function") {
        bridge.updateCountdowns();
      }
    } catch {
      // Legacy countdown updates are best-effort.
    }
  }

  function syncCountdownDeadlines() {
    try {
      for (const row of state.needsRows) {
        if (!row || !row.approvalId) continue;
        const node = document.querySelector(
          `#consoleNeedsList [data-countdown="needs"][data-approval-id="${CSS.escape(String(row.approvalId))}"]`
        );
        if (node) {
          const nextRemaining = String(row.remainingSeconds ?? "");
          if (node.getAttribute("data-remaining-seconds") !== nextRemaining) {
            const deadline = countdownDeadlineAttr(row.remainingSeconds);
            if (deadline) node.setAttribute("data-deadline", deadline);
            node.setAttribute("data-remaining-seconds", nextRemaining);
          }
        }
      }
      const workspaceNode = document.querySelector(
        '#consoleWorkspaceApproval [data-countdown="workspace"]'
      );
      if (workspaceNode && state.currentApproval) {
        const nextRemaining = String(state.currentApproval.remainingSeconds ?? "");
        if (workspaceNode.getAttribute("data-remaining-seconds") !== nextRemaining) {
          const deadline = countdownDeadlineAttr(state.currentApproval.remainingSeconds);
          if (deadline) workspaceNode.setAttribute("data-deadline", deadline);
          workspaceNode.setAttribute("data-remaining-seconds", nextRemaining);
        }
      }
    } catch {
      // Best-effort.
    }
  }

  function updateGeneratedAtLabel() {
    try {
      const node = byId("consoleOverviewGeneratedAt");
      if (!node) return;
      const data =
        state.overview &&
        state.overview.data &&
        state.overview.data.projectId === state.project
          ? state.overview.data
          : null;
      if (!data) return;
      const text = `${t("overviewGeneratedAt", {
        time: formatTime(data.generatedAt) || t("statusUnknown"),
      })} · ${cleanText(data.projectId || state.project, 64)}`;
      if (node.textContent !== text) node.textContent = text;
    } catch {
      // Best-effort.
    }
  }

  /* Data operations -------------------------------------------------------- */

  function refreshStateFromBridge() {
    if (!bridge) return;
    try {
      state.identity = bridge.getIdentity() || state.identity;
      state.actor = bridge.getActor() || state.actor;
      state.project = bridge.getProject() || state.project;
      state.tasks = bridge.getTaskList() || [];
      state.tasksPage = bridge.getTaskListPage ? bridge.getTaskListPage() : { nextCursor: "", hasMore: false };
      state.overview = bridge.getOverview() || state.overview;
      let currentTask = bridge.getCurrentTask();
      let currentApproval = bridge.getCurrentApproval();
      // Console workspace context is strictly task/approval-scoped: ignore any
      // stale bridge object that belongs to another task or is not the workspace's
      // explicitly requested approval (e.g. after Back -> Done -> Review task-4).
      const workspace = state.workspace;
      if (workspace) {
        if (
          workspace.taskId &&
          currentTask &&
          currentTask.taskId !== workspace.taskId
        ) {
          currentTask = null;
        }
        if (workspace.approvalId) {
          if (!currentApproval || currentApproval.approvalId !== workspace.approvalId) {
            currentApproval = null;
          } else if (
            workspace.taskId &&
            currentApproval.taskId &&
            currentApproval.taskId !== workspace.taskId
          ) {
            currentApproval = null;
          }
        } else if (
          currentApproval &&
          workspace.taskId &&
          currentApproval.taskId &&
          currentApproval.taskId !== workspace.taskId
        ) {
          currentApproval = null;
        }
        if (!workspace.taskId && !workspace.approvalId) {
          currentTask = null;
          currentApproval = null;
        }
      }
      state.currentTask = currentTask;
      state.currentApproval = currentApproval;
    } catch {
      return;
    }
    const overviewForProject =
      state.overview &&
      state.overview.data &&
      state.overview.data.projectId === state.project
        ? state.overview.data
        : null;
    state.needsRows = buildNeedsYou(overviewForProject, state.tasks, {
      generatedAt: overviewForProject ? overviewForProject.generatedAt || "" : "",
    });
    state.loadingTasks = false;
    state.loadingOverview = Boolean(
      state.overview && (state.overview.loading === true || state.overview.attempted !== true)
    );
    syncCountdownDeadlines();
  }

  async function loadNodes({ silent = false } = {}) {
    if (!bridge) return;
    const project = state.project;
    if (!project) {
      state.nodes = { status: "ok", project: "", items: [], error: "", loadedAt: Date.now() };
      if (state.view === "nodes") renderView({ force: true });
      return;
    }
    if (!silent) {
      state.nodes = { ...state.nodes, status: "loading", error: "", project };
      renderView({ force: true });
    }
    try {
      const items = await bridge.loadNodes();
      if (state.project !== project) return;
      state.nodes = {
        status: "ok",
        project,
        items: Array.isArray(items) ? items : [],
        error: "",
        loadedAt: Date.now(),
      };
    } catch (error) {
      if (state.project !== project) return;
      state.nodes = {
        status: "error",
        project,
        items: [],
        error: safeErrorText(error),
        loadedAt: 0,
      };
    }
    if (state.view === "nodes") renderView({ force: true });
  }

  async function loadMoreTasks() {
    if (!bridge || state.loadingMore || state.projectSwitching) return;
    state.loadingMore = true;
    renderView({ force: true });
    let result;
    try {
      result = await bridge.loadMoreTasks();
    } catch (error) {
      result = { ok: false, reason: safeErrorText(error) };
    }
    state.loadingMore = false;
    refreshStateFromBridge();
    updateChrome();
    renderView({ force: true });
    if (!result.ok && result.reason === "no-more") {
      setNotice(t("loadMoreUnavailable"));
    }
  }

  function snapshotKey() {
    try {
      return JSON.stringify({
        identity: state.identity,
        actor: state.actor,
        project: state.project,
        tasks: state.tasks.map((task) => ({
          id: task.taskId,
          rev: task.rev,
          phase: task.phase,
          pending: task.pendingApprovalCount,
          executable: task.pendingApprovalExecutable,
          maker: task.makerCheckerRequired,
          required: task.requiredApprovals,
          scenario: task.scenarioPackId,
          scenarioVersion: task.scenarioPackVersion,
          issue: task.issueOrigin || null,
          updatedAt: task.updatedAt || "",
          title: resolveRowTitle(task).title,
          source: resolveRowTitle(task).source,
        })),
        page: state.tasksPage,
        overview: stableSignatureValue(state.overview),
        needs: state.needsRows.map((row) => [
          row.taskId,
          row.approvalId,
          row.kind,
          row.phase,
          row.state,
          row.requiredApprovals,
          row.decisionCount,
          row.makerCheckerRequired,
          row.issueOrigin || null,
          row.taskRev,
          row.approvalRev,
        ]),
        currentTaskId: state.currentTask && state.currentTask.taskId,
        currentTaskRev: state.currentTask && state.currentTask.rev,
        currentTaskPhase: state.currentTask && state.currentTask.phase,
        currentApprovalId: state.currentApproval && state.currentApproval.approvalId,
        currentApprovalState: state.currentApproval && state.currentApproval.state,
        currentApprovalRev: state.currentApproval && state.currentApproval.approvalRev,
        loadingMore: state.loadingMore === true,
        workspace: state.workspace,
        createMode: state.createMode,
        view: state.view,
      });
    } catch {
      return String(Date.now());
    }
  }

  function pollNow() {
    if (!isBooted() || isHidden() || state.projectSwitching) return;
    refreshStateFromBridge();
    // Countdowns tick in place on every poll tick; they are excluded from view
    // signatures so lists/approval cards are not rebuilt every 500ms/5s.
    updateCountdownsInPlace();
    const key = snapshotKey();
    if (key === state.lastSnapshotKey) {
      if (updateWorkbenchCountdownsInPlace()) updateWorkspace({ force: true });
      return;
    }
    state.lastSnapshotKey = key;
    updateChrome();
    if (state.workspace || state.createMode) {
      updateWorkspace();
      if (state.workspace && !state.createMode && workspacePanelTaskId()) {
        const panelKey = panelRefreshKey(workspacePanelTaskId());
        // Task/approval/phase-relevant change: refresh panels promptly (force
        // bypasses the 1.2s refresh throttle; seq guards drop stale responses).
        if (panelKey !== lastPanelKey()) loadWorkspacePanels({ force: true });
      }
    } else {
      renderView();
    }
    syncCountdownDeadlines();
    updateGeneratedAtLabel();
    if (updateWorkbenchCountdownsInPlace()) updateWorkspace({ force: true });
    scheduleTitlesForView();
  }

  async function refreshCycle({ silent = false } = {}) {
    if (!bridge || state.refreshing || isHidden() || state.projectSwitching) return;
    state.refreshing = true;
    updateChrome();
    try {
      try {
        await bridge.api("/v1/health");
        state.connection = "online";
      } catch {
        state.connection = "offline";
      }
      await bridge.refreshAll();
    } catch {
      state.connection = "offline";
    } finally {
      state.refreshing = false;
      refreshStateFromBridge();
      updateChrome();
      updateGeneratedAtLabel();
      if (state.workspace || state.createMode) updateWorkspace();
      else renderView();
      if (state.workspace && !state.createMode) {
        // One coalesced Q9 + Q10 pair per workspace refresh cycle (5s); the
        // loader dedupes in-flight requests and skips when hidden/throttled.
        await loadWorkspacePanels();
        // Activity/Q6 only load on open/manual/rev change (never every 5s unless
        // the task revision actually changed).
        await ensureWorkbenchExtras({ manual: !silent });
      }
      syncCountdownDeadlines();
      updateCountdownsInPlace();
      if (updateWorkbenchCountdownsInPlace()) updateWorkspace({ force: true });
      updateGeneratedAtLabel();
      state.lastSnapshotKey = snapshotKey();
      if (state.view === "nodes" && !state.workspace && !state.createMode) {
        loadNodes({ silent: true });
      }
      if (!silent && state.connection === "offline") {
        setNotice(t("offlineBanner"), "warning");
      }
    }
  }

  async function manualRefresh() {
    if (state.refreshing) return;
    state.connection = "checking";
    setNotice("");
    await refreshCycle();
  }

  async function refreshOverviewManual() {
    if (!bridge) return;
    updateChrome();
    try {
      await bridge.loadOverview({ silent: false });
    } catch (error) {
      setNotice(safeErrorText(error), "error");
    }
    refreshStateFromBridge();
    updateChrome();
    renderView({ force: true });
  }

  return {
    syncCountdownDeadlines, updateCountdownsInPlace, updateGeneratedAtLabel, loadNodes,
    refreshStateFromBridge, manualRefresh, refreshCycle, refreshOverviewManual,
    loadMoreTasks, pollNow,
  };
}
