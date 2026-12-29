/*
 * Project scope switching: validates the requested project id, resets the
 * workspace/task/list state, rolls back on bridge failure and reloads the
 * project-scoped task queue and preferences.
 */

import { byId } from "../core/dom.js";
import { safeDeepLinkId } from "../core/format.js";
import * as prefs from "../core/prefs.js";
import { t } from "../shell/language.js";
import { roleApprover } from "../shell/session.js";
import { replaceUrl, setQueryValues } from "../shell/url.js";

export function createProjectSwitch({
  state, bridge, getProjectManager, bumpWorkspaceOpenSeq, setNotice, destroyWizard,
  resetWorkspacePanels, resetWorkbenchState, clearBridgeSelection, invalidateView,
  listUrl, refreshStateFromBridge, updateChrome, renderView, loadPreferencesForScope,
  loadNodes, scheduleTitlesForView,
}) {
  function syncListUrl() {
    // listUrl() strips transient workspace/create parameters and any explicit
    // view; restore the view that is actually rendered so a reload (for
    // example after switching project on Overview) stays on the same list view.
    replaceUrl(listUrl());
    if (state.view && state.view !== "needs") {
      setQueryValues({ view: state.view });
    }
  }

  async function applyProjectInput(value) {
    const projectManager = typeof getProjectManager === "function" ? getProjectManager() : null;
    const raw = typeof value === "string" ? value.trim() : "";
    const project = safeDeepLinkId(raw, { project: true });
    const syncInputs = () => {
      const projectInput = byId("consoleProject");
      if (projectInput && projectInput.value !== state.project) {
        projectInput.value = state.project;
      }
      const settingsInput = byId("consoleSettingsProject");
      if (settingsInput && settingsInput.value !== state.project) {
        settingsInput.value = state.project;
      }
    };
    if (!project) {
      setNotice(t("errorGeneric"), "error");
      syncInputs();
      return;
    }
    if (project === state.project) {
      syncInputs();
      if (projectManager) projectManager.sync();
      return;
    }
    if (state.projectSwitching) return;
    const previousProject = state.project;
    if (state.view === "create") {
      destroyWizard({ flush: true });
      setQueryValues({ step: null, scenario: null });
    }
    bumpWorkspaceOpenSeq();
    state.project = project;
    state.projectSwitching = true;
    state.workspace = null;
    resetWorkspacePanels("");
    resetWorkbenchState();
    state.createMode = false;
    state.currentTask = null;
    state.currentApproval = null;
    clearBridgeSelection();
    state.nodes = { status: "idle", project: "", items: [], error: "", loadedAt: 0 };
    state.tasks = [];
    state.tasksPage = { nextCursor: "", hasMore: false };
    state.overview = {
      data: null,
      error: null,
      loading: true,
      attempted: false,
      projectId: project,
    };
    state.needsRows = [];
    state.loadingTasks = true;
    state.loadingOverview = true;
    state.loadingMore = false;
    state.lastSnapshotKey = "";
    invalidateView();
    state.lastWorkspaceKey = "";
    try {
      document.body.classList.remove("console-workspace", "console-create");
    } catch {
      // Ignore.
    }
    const priorView = state.view;
    const wasWorkspaceOrCreate = priorView === "workspace" || priorView === "create";
    state.view = wasWorkspaceOrCreate
      ? ["needs", "progress", "done", "tasks", "overview", "nodes", "settings", "advanced"].includes(
          state.returnView
        )
        ? state.returnView
        : "needs"
      : ["needs", "progress", "done", "tasks", "overview", "nodes", "settings", "advanced"].includes(
            priorView
          )
        ? priorView
        : "needs";
    syncListUrl();
    let result = null;
    try {
      result = await bridge.setProject(project);
    } catch (error) {
      result = { ok: false, error };
    }
    if (!result || result.ok === false) {
      state.projectSwitching = false;
      state.project = previousProject;
      if (previousProject) {
        try {
          await bridge.setProject(previousProject);
        } catch {
          // Best-effort rollback to the previous project.
        }
      }
      syncInputs();
      refreshStateFromBridge();
      if (projectManager) projectManager.sync();
      updateChrome();
      renderView({ force: true });
      setNotice(t("errorGeneric"), "error");
      return;
    }
    try {
      prefs.setActorPref(state.actor, "defaultProject", project);
    } catch {
      // Best-effort preference.
    }
    loadPreferencesForScope();
    const storedQueue = prefs.getPref(state.actor, state.project, "approverQueue");
    const isRoleApprover = roleApprover(state.identity);
    state.approverQueue = storedQueue === null ? isRoleApprover : storedQueue === true;
    try {
      if (state.approverQueue) await bridge.loadApproverQueue(state.project);
      else await bridge.loadMyTasks();
    } catch {
      // The task list view will show its own error state.
    }
    state.projectSwitching = false;
    syncListUrl();
    refreshStateFromBridge();
    if (projectManager) projectManager.sync();
    updateChrome();
    renderView({ force: true });
    if (state.view === "nodes") loadNodes();
    scheduleTitlesForView();
  }

  return { applyProjectInput };
}
