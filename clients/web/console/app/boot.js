/*
 * Console boot sequence: URL/locale/theme normalisation, legacy fallback,
 * shell mount, project discovery/preference selection, deep-link entry,
 * single scheduler ownership, popstate binding and first refresh.
 */

import { byId } from "../core/dom.js";
import { safeDeepLinkId } from "../core/format.js";
import { normalizeLocale, resolveLocale } from "../core/i18n.js";
import * as prefs from "../core/prefs.js";
import {
  detectSystemTheme, normalizeTheme, resolveThemePreference,
} from "../core/theme.js";
import { resolveInitialTab } from "../core/ui.js";
import { renderLegacyBanner } from "../shell/chrome.js";
import {
  applyDocumentLanguage, applyTranslations, useLocale,
} from "../shell/language.js";
import { roleApprover } from "../shell/session.js";
import {
  isLegacyMode, queryApprovalValue, queryProjectValue, queryTabValue, queryTaskValue,
  queryViewValue, replaceUrl, safeParams, sanitizeCurrentUrl,
} from "../shell/url.js";
import { bridge, markBooted, state } from "./state.js";

export function createBoot({
  projectManager, initializeTitleCache, mountShell, updateChrome, renderView,
  applyTheme, loadPreferencesForScope, refreshStateFromBridge,
  showWorkspaceInvalidLink, openWorkspace, enterCreate, updateWorkspace,
  loadWorkspacePanels, ensureWorkbenchExtras, loadNodes, configureScheduler,
  pollNow, scheduleTitlesForView, onPopState, workspaceUrl,
}) {
  let initialDeepLink = false;

  async function boot() {
    if (!bridge) return;
    const params = safeParams();
    state.langOverride = normalizeLocale(params.get("lang") || "");
    state.themeOverride = normalizeTheme(params.get("theme") || "");
    state.systemTheme = detectSystemTheme();
    sanitizeCurrentUrl();
    if (isLegacyMode()) {
      state.locale = resolveLocale({
        query: state.langOverride,
        browser: (globalThis.navigator && globalThis.navigator.language) || "",
      });
      useLocale(state.locale);
      try {
        document.body.classList.add("legacy-mode");
        // Legacy fallback honors ?lang= for the document language (cards keep
        // their original English text until Stage 3).
        document.documentElement.lang = state.locale;
      } catch {
        // Ignore.
      }
      renderLegacyBanner();
      return;
    }
    state.locale = resolveLocale({
      query: state.langOverride,
      browser: (globalThis.navigator && globalThis.navigator.language) || "",
    });
    state.themePref = resolveThemePreference({ query: state.themeOverride });
    useLocale(state.locale);
    applyDocumentLanguage();
    applyTheme();
    initializeTitleCache();
    const qView = queryViewValue();
    state.project = queryProjectValue() || "";
    state.view =
      qView && qView !== "workspace" && qView !== "create" ? qView : "needs";
    state.returnView = "needs";
    try {
      document.body.classList.add("console-active");
    } catch {
      // Ignore.
    }
    mountShell();
    applyTranslations(document);
    updateChrome();
    renderView({ force: true });
    try {
      await Promise.race([
        bridge.ready(),
        new Promise((resolve) => setTimeout(resolve, 7000)),
      ]);
    } catch {
      // Proceed with whatever the bridge exposes.
    }
    if (projectManager) {
      try {
        await projectManager.refresh();
      } catch {
        // The legacy project input remains available if project discovery fails.
      }
    }
    refreshStateFromBridge();
    const queryProject = queryProjectValue();
    const deepLink = Boolean(queryTaskValue() || queryApprovalValue());
    let project = queryProject || "";
    let storedProject = "";
    const knownProjects = projectManager ? projectManager.getProjects() : [];
    if (!queryProject && !deepLink) {
      try {
        storedProject = prefs.getActorPref(state.actor, "defaultProject") || "";
      } catch {
        storedProject = "";
      }
      const storedIsKnown =
        !knownProjects.length ||
        knownProjects.some((item) => item.projectId === storedProject);
      if (
        storedProject &&
        storedIsKnown &&
        safeDeepLinkId(storedProject, { project: true })
      ) {
        project = storedProject;
      }
    }
    if (!project && knownProjects.length) {
      const preferred =
        knownProjects.find((item) => item.workerOnline || item.onlineNodeCount > 0) ||
        knownProjects[0];
      project = preferred.projectId;
    }
    if (!project) {
      const legacyProject = safeDeepLinkId(
        (bridge.getProject && bridge.getProject && bridge.getProject()) || "",
        { project: true }
      );
      if (legacyProject) project = legacyProject;
    }
    state.project = project;
    if (project && bridge.getProject() !== project) {
      try {
        await bridge.setProject(project);
      } catch {
        // Keep current project; the list/overview will show the legacy error.
      }
    }
    if (projectManager) projectManager.sync();
    loadPreferencesForScope();
    state.storageAvailable = prefs.storageAvailable
      ? prefs.storageAvailable()
      : true;
    try {
      bridge.setAutoRefresh(false);
    } catch {
      // Single scheduler owner: legacy timer stays off in console mode.
    }
    const storedQueue = prefs.getPref(state.actor, state.project, "approverQueue");
    const isRoleApprover = roleApprover(state.identity);
    state.approverQueue = storedQueue === null ? isRoleApprover : storedQueue === true;
    if (state.approverQueue && !isRoleApprover) {
      try {
        await bridge.loadApproverQueue(state.project);
      } catch {
        // The list view will show the legacy error state.
      }
    } else if (!state.approverQueue && isRoleApprover) {
      try {
        await bridge.loadMyTasks();
      } catch {
        // Keep legacy data; next refresh retries.
      }
    }
    refreshStateFromBridge();
    if (projectManager) projectManager.sync();
    applyTranslations(document);
    applyTheme();
    applyDocumentLanguage();
    updateChrome();
    const rawTaskParam = (safeParams().get("task") || "").trim();
    const rawApprovalParam = (safeParams().get("approval") || "").trim();
    const qTask = queryTaskValue();
    const qApproval = queryApprovalValue();
    const invalidDeepLink = Boolean(
      (rawTaskParam && !qTask) || (rawApprovalParam && !qApproval)
    );
    if (invalidDeepLink) {
      initialDeepLink = true;
      showWorkspaceInvalidLink();
    } else if (qTask || qApproval) {
      initialDeepLink = true;
      state.workspace = {
        taskId: qTask,
        approvalId: qApproval,
        deepLink: true,
        loading: true,
        error: "",
        errorCode: "",
        invalid: false,
      };
      state.view = "workspace";
      state.returnView = "needs";
      try {
        document.body.classList.add("console-workspace");
      } catch {
        // Ignore.
      }
      const bootViewEl = byId("consoleView");
      if (bootViewEl) bootViewEl.dataset.view = "workspace";
      // Sanitize the preloaded legacy task/approval against the deep link: an
      // approval that belongs to another task is ignored and re-validated.
      refreshStateFromBridge();
      const taskMatches =
        !qTask || (state.currentTask && state.currentTask.taskId === qTask);
      const approvalMatches =
        !qApproval ||
        (state.currentApproval &&
          state.currentApproval.approvalId === qApproval &&
          (!qTask ||
            !state.currentApproval.taskId ||
            state.currentApproval.taskId === qTask));
      if (taskMatches && approvalMatches && (!qApproval || state.currentApproval)) {
        state.workspaceTab = resolveInitialTab({ tab: queryTabValue(), approval: qApproval });
        // Normalize invalid / explicit default ?tab= in the boot URL.
        replaceUrl(workspaceUrl(qTask, qApproval, state.workspaceTab));
        state.workspace.loading = false;
        updateWorkspace({ force: true });
        await Promise.all([
          loadWorkspacePanels({ force: true }),
          ensureWorkbenchExtras({ force: true }),
        ]);
      } else {
        await openWorkspace({ taskId: qTask, approvalId: qApproval, deepLink: true });
      }
    } else if (qView === "create") {
      enterCreate();
    } else {
      state.view = ["needs", "progress", "done", "tasks", "overview", "nodes", "settings", "advanced"].includes(qView)
        ? qView
        : "needs";
      updateChrome();
      renderView({ force: true });
      if (state.view === "nodes") loadNodes();
    }
    markBooted();
    if (globalThis.addEventListener && !globalThis.__consolePopStateBound) {
      globalThis.addEventListener("popstate", () => {
        void onPopState();
      });
      globalThis.__consolePopStateBound = true;
    }
    try {
      state.connection =
        globalThis.navigator && globalThis.navigator.onLine === false
          ? "offline"
          : "online";
    } catch {
      state.connection = "online";
    }
    updateChrome();
    configureScheduler();
    pollNow();
    scheduleTitlesForView();
  }

  return boot;
}
