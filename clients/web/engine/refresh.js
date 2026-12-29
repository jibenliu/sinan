// Serialize refreshes and keep at most one polling timer for both consoles.
const createEngineRefresh = ({ overview, selection, tasks, common }) => {
  const { getOverviewState, pageIsHidden, loadOverview } = overview;
  const { loadTask, loadApproval } = selection;
  const { loadTasks } = tasks;
  const { $ } = common;

  const AUTO_REFRESH_MS = 2000;
  let taskRefreshHandle = null;
  let refreshInFlight = false;

  function stopTaskRefresh() {
    if (taskRefreshHandle !== null) {
      clearInterval(taskRefreshHandle);
      taskRefreshHandle = null;
    }
  }

  async function refreshTaskView({ silent = true } = {}) {
    if (refreshInFlight) return;
    refreshInFlight = true;
    try {
      const overviewPromise =
        getOverviewState().attempted && !pageIsHidden()
          ? loadOverview({ silent: true })
          : Promise.resolve();
      await Promise.all([
        loadTask({ silent }),
        loadTasks({ silent }),
        overviewPromise,
      ]);
      if (!$("taskId").value.trim() && $("approvalId").value.trim()) {
        await loadApproval({ silent: true });
      }
    } finally {
      refreshInFlight = false;
    }
  }

  function syncTaskRefresh() {
    stopTaskRefresh();
    if ($("autoRefresh").checked) {
      taskRefreshHandle = setInterval(() => {
        refreshTaskView({ silent: true });
      }, AUTO_REFRESH_MS);
      refreshTaskView({ silent: true });
    }
  }

  return { syncTaskRefresh, refreshTaskView };
};
