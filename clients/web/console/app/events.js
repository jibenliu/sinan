/*
 * Global browser event wiring and the single console refresh scheduler
 * (visibility, online/offline, resize, delegated profile-menu click, system
 * theme watcher, 500ms poll and 5s auto-refresh cadence).
 */

import { byId } from "../core/dom.js";
import { watchSystemTheme } from "../core/theme.js";
import { reviewIsNarrow } from "../review/context.js";
import { isHidden } from "../shell/session.js";
import { isBooted } from "./state.js";

export function createGlobalEvents({
  state, pollNow, refreshCycle, updateChrome, onStage4Keydown, stage4State,
  renderNeedsDock, updateStage4OfflineBanner, getWorkbench, workbenchTask,
  currentWorkspaceTab, rerenderReviewView, applyTheme,
}) {
  let pollTimer = null;
  let refreshTimer = null;
  let systemWatcher = null;

  function bindGlobalEvents() {
    if (bindGlobalEvents.bound) return;
    bindGlobalEvents.bound = true;
    try {
      document.addEventListener("visibilitychange", () => {
        configureScheduler();
        if (!isHidden()) {
          pollNow();
          if (state.autoRefresh) refreshCycle({ silent: true });
        }
      });
      globalThis.addEventListener("online", () => {
        state.connection = "online";
        updateChrome();
        refreshCycle({ silent: true });
      });
      globalThis.addEventListener("offline", () => {
        state.connection = "offline";
        updateChrome();
      });
      document.addEventListener("keydown", onStage4Keydown, true);
      document.addEventListener("click", (event) => {
        const menu = byId("consoleProfileMenu");
        if (menu && menu.open && event.target && !menu.contains(event.target)) menu.open = false;
      }, true);
      globalThis.addEventListener("resize", () => {
        if (stage4State().dock.open) renderNeedsDock();
        updateStage4OfflineBanner();
        // Stage 7A: narrow screens force the unified diff; re-render on crossing.
        const wb = getWorkbench();
        if (wb && wb.review && wb.review.key) {
          const narrowNow = reviewIsNarrow();
          if (wb.review.narrow !== narrowNow) {
            const task = workbenchTask();
            if (task && currentWorkspaceTab() === "approvals" && byId("consoleApprovalPreviewDetails")?.open) {
              rerenderReviewView();
            } else {
              wb.review.narrow = narrowNow;
            }
          }
        }
      });
      systemWatcher = watchSystemTheme((value) => {
        state.systemTheme = value;
        if (state.themePref === "system") {
          applyTheme();
          updateChrome();
        }
      });
    } catch {
      // Global listeners are best-effort (e.g. non-browser test harnesses).
    }
  }

  function configureScheduler() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
    if (refreshTimer) {
      clearInterval(refreshTimer);
      refreshTimer = null;
    }
    if (!isBooted() || isHidden()) return;
    pollTimer = setInterval(() => {
      pollNow();
    }, 500);
    if (state.autoRefresh) {
      refreshTimer = setInterval(() => {
        refreshCycle({ silent: true });
      }, 5000);
    }
  }

  return { bindGlobalEvents, configureScheduler };
}
