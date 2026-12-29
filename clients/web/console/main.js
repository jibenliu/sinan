/*
 * Sinan Console (formerly AgentConsistency) — Stage 1A/1B shell + create wizard entry.
 *
 * Native ES module, no build step. The console only renders snapshots read
 * from the legacy operation engine through globalThis.ACBridge; all API calls,
 * approval gating and task/approval state remain owned by app.js. Legacy cards
 * stay in index.html for the explicit legacy fallback and the ?legacy=1 page.
 *
 * `main.js` remains the entry module: it owns the workspace/create/list
 * navigation lifecycle and wires the app modules in `console/app/`:
 * `state.js` (state + readers), `controllers.js` (shell/panel/action assembly),
 * `events.js` (global listeners + scheduler), `project-switch.js` (project
 * scope switching), `history.js` (popstate) and `boot.js` (startup sequence).
 */

import { createBoot } from "./app/boot.js";
import { createConsoleControllers } from "./app/controllers.js";
import { createGlobalEvents } from "./app/events.js";
import { createHistory } from "./app/history.js";
import { createProjectSwitch } from "./app/project-switch.js";
import {
  activateWorkspaceTab, bridge, dismissDeepLinkNotice, invalidateWorkspace,
  isBooted, readConnection, readTaskList, readView, readWorkspace,
  selectWorkspaceApproval, state,
} from "./app/state.js";
import { byId } from "./core/dom.js";
import { safeDeepLinkId } from "./core/format.js";
import { resolveInitialTab } from "./core/ui.js";
import { captureFocusSnapshot, restoreFocusAndScroll, safeErrorText } from "./shell/dom.js";
import { applyTranslations, t } from "./shell/language.js";
import { panelStateKey } from "./shell/projections.js";
import {
  VIEW_ALIASES, buildUrl, currentUrlParts, queryTabValue, replaceUrl,
  sanitizeUrlParams, setQueryValues,
} from "./shell/url.js";

function updateWorkspace({ force = false } = {}) {
  const { sop, evidence } = readProjections();
  const container = byId("consoleWorkspaceDetails");
  if (!container) return;
  const task = state.currentTask;
  const approval = state.currentApproval;
  const key = JSON.stringify({
    create: state.createMode,
    workspace: state.workspace,
    taskId: task && task.taskId,
    rev: task && task.rev,
    phase: task && task.phase,
    updatedAt: task && task.updatedAt,
    goalVersion: task && task.goalVersion,
    issue: task && task.issueOrigin,
    scenario: task && scenarioLabelFor(task),
    approvalId: approval && approval.approvalId,
    approvalState: approval && approval.state,
    approvalRev: approval && approval.approvalRev,
    decisionCount: approval && approval.decisionCount,
    locale: state.locale,
    project: state.project,
    actor: state.actor,
    loading: Boolean(state.workspace && state.workspace.loading),
    error: (state.workspace && state.workspace.error) || "",
    errorCode: (state.workspace && state.workspace.errorCode) || "",
    invalid: Boolean(state.workspace && state.workspace.invalid),
    sop: panelStateKey(sop),
    evidence: panelStateKey(evidence),
  });
  if (!force && key === state.lastWorkspaceKey) return;
  state.lastWorkspaceKey = key;
  // Capture focus across the whole workspace shell so retries/panels keep focus
  // through re-renders, not just the header details block.
  const workspaceRoot = byId("consoleWorkspace") || container;
  const snapshot = captureFocusSnapshot(workspaceRoot, "workspace");
  if (state.createMode) renderCreateWorkspaceDetails(container);
  else renderTaskWorkspaceDetails(container);
  renderWorkspacePanels();
  renderWorkbench();
  applyTranslations(container);
  restoreFocusAndScroll(workspaceRoot, snapshot, "workspace");
  syncCountdownDeadlines();
  updateCountdownsInPlace();
  const legacyLink = byId("consoleWorkspaceLegacyLink");
  if (legacyLink) legacyLink.setAttribute("href", bridge.legacyUrl());
}

function clearBridgeSelection() {
  try {
    if (bridge && typeof bridge.clearSelection === "function") {
      bridge.clearSelection();
    }
  } catch {
    // Best-effort: console state is reset regardless.
  }
}

function handleWizardCancel() {
  workspaceOpenSeq += 1;
  destroyWizard({ flush: true });
  const target = state.returnView || "needs";
  state.workspace = null;
  resetWorkspacePanels("");
  resetWorkbenchState();
  state.createMode = false;
  state.currentTask = null;
  state.currentApproval = null;
  clearBridgeSelection();
  state.returnView = "needs";
  state.view = ["needs", "progress", "done", "tasks", "overview", "nodes", "settings", "advanced"].includes(target)
    ? target
    : "needs";
  invalidateView();
  state.lastWorkspaceKey = "";
  try {
    document.body.classList.remove("console-workspace", "console-create");
  } catch {
    // Ignore.
  }
  replaceUrl(listUrl());
  updateChrome();
  renderView({ force: true });
  const titleEl = byId("consoleViewTitle");
  if (titleEl && typeof titleEl.focus === "function") titleEl.focus();
}

async function handleWizardCreated(result, meta = {}) {
  destroyWizard({ flush: false });
  state.workspace = null;
  state.createMode = false;
  state.currentTask = null;
  state.currentApproval = null;
  state.view = "needs";
  state.returnView = "needs";
  invalidateView();
  state.lastWorkspaceKey = "";
  try {
    await bridge.loadTasks({ silent: true });
  } catch {
    // The workspace can still open the created task directly.
  }
  refreshStateFromBridge();
  updateChrome();
  const taskId = result && typeof result.taskId === "string" ? result.taskId : "";
  if (!taskId) {
    setNotice(t("errorGeneric"), "error");
    renderView({ force: true });
    return;
  }
  await openWorkspace({ taskId, approvalId: "", deepLink: false });
  if (meta && meta.simpleMode === true && meta.simpleAuto === true) {
    void autoAdvanceSimpleTask(taskId, { acceptFinal: meta.simpleAutoAcceptFinal === true });
  }
}

function showWorkspaceInvalidLink() {
  workspaceOpenSeq += 1;
  state.workspace = {
    taskId: "",
    approvalId: "",
    deepLink: true,
    loading: false,
    error: t("workspaceInvalidDeepLink"),
    errorCode: "INVALID_DEEP_LINK",
    invalid: true,
  };
  state.view = "workspace";
  state.returnView = "needs";
  state.currentTask = null;
  state.currentApproval = null;
  state.lastWorkspaceKey = "";
  resetWorkbenchState();
  try {
    document.body.classList.remove("console-create");
    document.body.classList.add("console-active", "console-workspace");
  } catch {
    // Ignore.
  }
  setQueryValues({ task: null, approval: null });
  const viewEl = byId("consoleView");
  if (viewEl) viewEl.dataset.view = "workspace";
  updateChrome();
  updateWorkspace({ force: true });
  const errorNode = byId("consoleWorkspaceError");
  if (errorNode && typeof errorNode.focus === "function") {
    errorNode.focus({ preventScroll: true });
  }
}

let workspaceOpenSeq = 0;

function openWorkspace({ taskId = "", approvalId = "", deepLink = false, tab = "", fromHistory = false } = {}) {
  if (deepLink) state.deepLinkNoticeDismissed = false;
  const rawTask = String(taskId || "").trim();
  const rawApproval = String(approvalId || "").trim();
  const safeTask = rawTask ? safeDeepLinkId(rawTask) : "";
  const safeApproval = rawApproval ? safeDeepLinkId(rawApproval) : "";
  const invalid =
    (!safeTask && !safeApproval) ||
    (rawTask && !safeTask) ||
    (rawApproval && !safeApproval);
  if (invalid) {
    showWorkspaceInvalidLink();
    return Promise.resolve({ ok: false, error: t("workspaceInvalidDeepLink") });
  }
  const openSeq = ++workspaceOpenSeq;
  // Browser Back support: when opening a task from the list/create views, keep
  // the list URL as a real history entry so Back returns to the list. Task
  // switches from a workspace keep the previous task URL as the entry. Deep
  // links/popstate/retries do not push duplicates.
  const sameTaskRetry = state.view === "workspace" && state.workspace && state.workspace.taskId === safeTask;
  if (!deepLink && !fromHistory && !sameTaskRetry) {
    try {
      if (globalThis.history && typeof globalThis.history.pushState === "function") {
        const currentHref = `${globalThis.location.pathname}${globalThis.location.search}${globalThis.location.hash}`;
        const fromList = state.view !== "workspace" && state.view !== "create";
        const pushTarget = fromList || state.view === "workspace" ? currentHref : listUrl();
        globalThis.history.pushState({ consoleHistory: "list-entry" }, "", pushTarget);
      }
    } catch {
      // History is best-effort; navigation still works without it.
    }
  }
  if (!state.workspace && !state.createMode) {
    state.returnView = state.view === "workspace" ? "needs" : state.view;
  }
  state.createMode = false;
  state.currentTask = null;
  state.currentApproval = null;
  state.lastWorkspaceKey = "";
  resetWorkspacePanels(safeTask);
  resetWorkbenchState({ keepStage3bDrafts: true });
  const requestedTab = tab || (deepLink ? queryTabValue() : "");
  state.workspaceTab = resolveInitialTab({ tab: requestedTab, approval: safeApproval });
  state.workspace = {
    taskId: safeTask,
    approvalId: safeApproval,
    deepLink: Boolean(deepLink),
    loading: true,
    error: "",
    errorCode: "",
    invalid: false,
  };
  state.view = "workspace";
  state.lastFocusAction = document.activeElement
    ? {
        action: document.activeElement.getAttribute
          ? document.activeElement.getAttribute("data-action")
          : null,
        taskId: document.activeElement.getAttribute
          ? document.activeElement.getAttribute("data-task-id")
          : null,
        approvalId: document.activeElement.getAttribute
          ? document.activeElement.getAttribute("data-approval-id")
          : null,
      }
    : null;
  try {
    document.body.classList.remove("console-create");
    document.body.classList.add("console-active", "console-workspace");
  } catch {
    // Ignore body class failures in non-browser test environments.
  }
  replaceUrl(workspaceUrl(safeTask, safeApproval, state.workspaceTab));
  const viewEl = byId("consoleView");
  if (viewEl) viewEl.dataset.view = "workspace";
  updateChrome();
  updateWorkspace({ force: true });
  const titleEl = byId("consoleWorkspaceTitle");
  if (titleEl && typeof titleEl.focus === "function") titleEl.focus();
  const run = async () => {
    let result;
    try {
      if (safeTask) {
        result = await bridge.openTask(safeTask, safeApproval);
      } else {
        result = await bridge.openApproval(safeApproval);
      }
    } catch (error) {
      result = { ok: false, error: safeErrorText(error) };
    }
    // A superseded openWorkspace (e.g. Review task-11 -> Back -> Review
    // task-23 while task-11's detail is still in flight) must never apply its
    // late result/error (bridge returns "stale task load") to the newer
    // workspace. Only the latest invocation for the current workspace wins.
    if (
      openSeq !== workspaceOpenSeq ||
      !state.workspace ||
      state.workspace.taskId !== safeTask ||
      (state.workspace.approvalId || "") !== safeApproval
    ) {
      return;
    }
    refreshStateFromBridge();
    // Explicit `?approval=` load failures: keep Stage 2 workspace-error
    // semantics for missing/mismatched approvals, but isolate transient
    // 5xx/network failures into the native approval-detail error+retry when
    // the task itself loaded. The workspace stays usable and the URL is kept.
    let isolatedApprovalError = null;
    if (result && result.ok === false && safeApproval) {
      const taskLoaded = Boolean(
        result.task && safeTask && result.task.taskId === safeTask
      );
      const message = String(result.error || "");
      const notFound = /404|NOT_FOUND|not found/i.test(message);
      const mismatch = result.code === "APPROVAL_TASK_MISMATCH";
      if (taskLoaded && !mismatch && !notFound) {
        isolatedApprovalError = {
          targetId: safeApproval,
          code: result.code || "LOAD_FAILED",
          message: message || t("wbApprovalDetailError"),
        };
      }
    }
    if (state.workspace) {
      state.workspace.loading = false;
      if (isolatedApprovalError) {
        state.workspace.error = "";
        state.workspace.errorCode = "";
        state.workspace.approvalId = safeApproval;
        const wb = getWorkbench();
        wb.selectedApprovalId = safeApproval;
        wb.approvalSelectError = isolatedApprovalError;
      } else if (result && result.ok === false) {
        state.workspace.error = result.error || t("workspaceLoadErrorBody");
        state.workspace.errorCode = result.code || "";
      } else {
        state.workspace.error = "";
        state.workspace.errorCode = "";
      }
    }
    updateChrome();
    updateWorkspace({ force: true });
    const errorNode = byId("consoleWorkspaceError");
    if (state.workspace && state.workspace.error) {
      resetWorkspacePanels(state.workspace.taskId || "");
      resetWorkbenchState();
      renderWorkspacePanels();
      renderWorkbench();
      if (errorNode && typeof errorNode.focus === "function") {
        errorNode.focus({ preventScroll: true });
      }
    } else {
      const heading = byId("consoleWorkspaceTitle");
      if (heading && typeof heading.focus === "function") heading.focus();
      // Q9/Q10 and native activity/context load after task/approval context is
      // resolved; failures stay isolated and never change the workspace result.
      if (workspacePanelTaskId()) {
        resetWorkspacePanels(workspacePanelTaskId());
        await Promise.all([
          loadWorkspacePanels({ force: true }),
          ensureWorkbenchExtras({ force: true }),
        ]);
        if (openSeq !== workspaceOpenSeq) return;
      }
    }
  };
  return run();
}

function enterCreate(continuation = null) {
  state.continuation = continuation;
  const prior = state.view;
  if (!state.workspace && prior !== "create") {
    state.returnView = ["needs", "progress", "done", "tasks", "overview", "nodes", "settings", "advanced"].includes(prior)
      ? prior
      : "needs";
  }
  state.workspace = null;
  resetWorkspacePanels("");
  resetWorkbenchState();
  state.createMode = false;
  state.currentTask = null;
  state.currentApproval = null;
  state.view = "create";
  invalidateView();
  state.lastWorkspaceKey = "";
  clearBridgeSelection();
  try {
    document.body.classList.remove("console-workspace", "console-create");
  } catch {
    // Ignore.
  }
  replaceUrl(createUrl());
  updateChrome();
  renderView({ force: true });
  const titleEl = byId("consoleViewTitle");
  if (titleEl && typeof titleEl.focus === "function") titleEl.focus();
  setNotice("");
}

function leaveWorkspace() {
  workspaceOpenSeq += 1;
  const targetView = state.returnView || "needs";
  state.workspace = null;
  resetWorkspacePanels("");
  resetWorkbenchState();
  state.createMode = false;
  state.currentTask = null;
  state.currentApproval = null;
  clearBridgeSelection();
  state.view = ["needs", "progress", "done", "tasks", "overview", "nodes", "settings", "advanced"].includes(targetView)
    ? targetView
    : "needs";
  state.lastWorkspaceKey = "";
  invalidateView();
  try {
    document.body.classList.remove("console-workspace", "console-create");
  } catch {
    // Ignore.
  }
  replaceUrl(listUrl());
  updateChrome();
  renderView({ force: true });
  const titleEl = byId("consoleViewTitle");
  if (titleEl && typeof titleEl.focus === "function") titleEl.focus();
  if (state.lastFocusAction && state.lastFocusAction.action === "review") {
    try {
      const selectorParts = ['[data-action="review"]'];
      if (state.lastFocusAction.taskId) {
        selectorParts.push(
          `[data-task-id="${CSS.escape(state.lastFocusAction.taskId)}"]`
        );
      }
      if (state.lastFocusAction.approvalId) {
        selectorParts.push(
          `[data-approval-id="${CSS.escape(state.lastFocusAction.approvalId)}"]`
        );
      }
      const candidate = document.querySelector(selectorParts.join(""));
      if (candidate && typeof candidate.focus === "function") candidate.focus();
    } catch {
      // Focus restoration is best-effort.
    }
  }
}

function switchView(view) {
  if (peekStage4() && hasOpenStage4Overlay()) closeStage4Overlays({ restoreFocus: false });
  const normalized = VIEW_ALIASES[view] || "needs";
  if (normalized === "workspace") {
    return;
  }
  if (normalized === "create") {
    enterCreate();
    return;
  }
  if (state.view === "create") {
    workspaceOpenSeq += 1;
    destroyWizard({ flush: true });
    state.workspace = null;
    resetWorkspacePanels("");
    resetWorkbenchState();
    state.createMode = false;
    state.returnView = "needs";
    state.view = normalized;
    invalidateView();
    try {
      document.body.classList.remove("console-workspace", "console-create");
    } catch {
      // Ignore.
    }
    const parts = currentUrlParts();
    parts.params.delete("legacy");
    parts.params.delete("task");
    parts.params.delete("approval");
    parts.params.delete("tab");
    parts.params.delete("view");
    parts.params.delete("step");
    parts.params.delete("scenario");
    if (state.project) parts.params.set("project", state.project);
    sanitizeUrlParams(parts.params);
    replaceUrl(buildUrl(parts.params, parts.pathname, parts.hash));
    updateChrome();
    renderView({ force: true });
    const heading = byId("consoleViewTitle");
    if (heading && typeof heading.focus === "function") heading.focus();
    if (normalized === "nodes") loadNodes();
    return;
  }
  if (state.workspace || state.createMode) {
    state.returnView = normalized;
    leaveWorkspace();
    return;
  }
  state.view = normalized;
  invalidateView();
  const { pathname, params, hash } = currentUrlParts();
  params.delete("legacy");
  params.delete("task");
  params.delete("approval");
  params.delete("tab");
  params.delete("view");
  if (state.project) params.set("project", state.project);
  sanitizeUrlParams(params);
  replaceUrl(buildUrl(params, pathname, hash));
  updateChrome();
  renderView({ force: true });
  const titleEl = byId("consoleViewTitle");
  if (titleEl && typeof titleEl.focus === "function") titleEl.focus();
  if (normalized === "nodes") loadNodes();
}

// Assemble once. Deferred callbacks target controllers wired later in this module.

const controllers = createConsoleControllers({
  bridge, state, readWorkspace, readView, readTaskList, readConnection, isBooted,
  dismissDeepLinkNotice, invalidateWorkspace, selectWorkspaceApproval, activateWorkspaceTab,
  updateWorkspace, openWorkspace, enterCreate, leaveWorkspace, switchView,
  applyProjectInput: (value) => projectSwitch.applyProjectInput(value),
  handleWizardCreated, handleWizardCancel,
  bindGlobalEvents: () => events.bindGlobalEvents(),
  configureScheduler: () => events.configureScheduler(),
});

const {
  applyTheme, applyWorkspaceTabDom, autoAdvanceSimpleTask, closeStage4Overlays, createUrl,
  currentWorkspaceTab, destroyWizard, ensureWorkbenchExtras, getWorkbench,
  hasOpenStage4Overlay, initializeTitleCache, invalidateView, listUrl, loadNodes,
  loadPreferencesForScope, loadWorkspacePanels, mountShell, onStage4Keydown, peekStage4,
  pollNow, projectManager, readProjections, refreshCycle, refreshStateFromBridge,
  renderCreateWorkspaceDetails, renderNeedsDock, renderTaskWorkspaceDetails, renderView,
  renderWorkbench, renderWorkspacePanels, rerenderReviewView, resetWorkbenchState,
  resetWorkspacePanels, scenarioLabelFor, scheduleTitlesForView, setNotice, stage4State,
  syncCountdownDeadlines, updateChrome, updateCountdownsInPlace, updateStage4OfflineBanner,
  updateWorkspaceTabs, workbenchTask, workspacePanelTaskId, workspaceUrl,
} = controllers;

const events = createGlobalEvents({
  state, pollNow, refreshCycle, updateChrome, onStage4Keydown, stage4State,
  renderNeedsDock, updateStage4OfflineBanner, getWorkbench, workbenchTask,
  currentWorkspaceTab, rerenderReviewView, applyTheme,
});

const projectSwitch = createProjectSwitch({
  state, bridge, getProjectManager: () => projectManager,
  bumpWorkspaceOpenSeq: () => {
    workspaceOpenSeq += 1;
  },
  setNotice, destroyWizard, resetWorkspacePanels, resetWorkbenchState,
  clearBridgeSelection, invalidateView, listUrl, refreshStateFromBridge,
  updateChrome, renderView, loadPreferencesForScope, loadNodes, scheduleTitlesForView,
});

const history = createHistory({
  state, peekStage4, hasOpenStage4Overlay, closeStage4Overlays,
  showWorkspaceInvalidLink, openWorkspace, destroyWizard, resetWorkspacePanels,
  resetWorkbenchState, clearBridgeSelection, invalidateView, applyWorkspaceTabDom,
  updateWorkspaceTabs, updateChrome, renderView, loadNodes, pollNow, workspaceUrl,
  bumpWorkspaceOpenSeq: () => {
    workspaceOpenSeq += 1;
  },
});

const boot = createBoot({
  projectManager, initializeTitleCache, mountShell, updateChrome, renderView,
  applyTheme, loadPreferencesForScope, refreshStateFromBridge,
  showWorkspaceInvalidLink, openWorkspace, enterCreate, updateWorkspace,
  loadWorkspacePanels, ensureWorkbenchExtras, loadNodes,
  configureScheduler: events.configureScheduler, pollNow, scheduleTitlesForView,
  onPopState: history.onPopState, workspaceUrl,
});

/* Start ------------------------------------------------------------------ */

if (bridge) {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => {
      boot().catch(() => {
        // Keep the legacy shell visible if the console cannot boot.
      });
    });
  } else {
    boot().catch(() => {
      // Keep the legacy shell visible if the console cannot boot.
    });
  }
}
