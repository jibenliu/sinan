import { detailLoadErrorCode } from "./approval.js";
import {
  ACTIVITY_LIMIT, normalizeActivityPage, CONTEXT_LIMIT, normalizeContextAuditPage,
} from "../core/workbench.js";
import { safeErrorText } from "../shell/dom.js";
import { t } from "../shell/language.js";

export function createWorkbenchRefresh({
  readWorkspace, bridge, workbenchTask, getWorkbench, renderWorkbench,
  refreshStateFromBridge, invalidateWorkspace, loadWorkspacePanels, updateChrome,
  updateWorkspace, loadStage3bNodes,
}) {
  /* Workbench data loading ------------------------------------------------- */

  async function loadWorkbenchActivity({ force = false } = {}) {
    const { workspace, createMode } = readWorkspace();
    if (!bridge || !workspace || createMode) return;
    const task = workbenchTask();
    if (!task) return;
    const taskId = task.taskId;
    const current = getWorkbench().activity;
    if (!force && current.inFlight && current.taskId === taskId) return;
    const previous = current.taskId === taskId ? current.data : null;
    const seq = current.requestSeq + 1;
    getWorkbench().activity = {
      taskId,
      status: "loading",
      data: previous,
      error: "",
      loadedRev: String(task.rev || ""),
      requestSeq: seq,
      inFlight: true,
    };
    renderWorkbench();
    let raw;
    try {
      raw = await bridge.api(
        `/v1/tasks/${encodeURIComponent(taskId)}/events?limit=${ACTIVITY_LIMIT}`
      );
    } catch (error) {
      if (seq !== getWorkbench().activity.requestSeq) return;
      getWorkbench().activity = {
        ...getWorkbench().activity,
        status: "error",
        error: safeErrorText(error, "wbActivityError"),
        inFlight: false,
      };
      renderWorkbench();
      return;
    }
    if (seq !== getWorkbench().activity.requestSeq || !workbenchTask() || workbenchTask().taskId !== taskId) return;
    const normalized = normalizeActivityPage(raw);
    if (!normalized.ok) {
      getWorkbench().activity = {
        ...getWorkbench().activity,
        status: "error",
        error: normalized.error || t("wbActivityError"),
        inFlight: false,
      };
      renderWorkbench();
      return;
    }
    getWorkbench().activity = {
      taskId,
      status: "ok",
      data: normalized.data,
      error: "",
      loadedRev: String(task.rev || ""),
      requestSeq: seq,
      inFlight: false,
    };
    renderWorkbench();
  }

  async function loadWorkbenchContextAudit({ force = false } = {}) {
    const { workspace, createMode } = readWorkspace();
    if (!bridge || !workspace || createMode) return;
    const task = workbenchTask();
    if (!task) return;
    const taskId = task.taskId;
    const current = getWorkbench().context;
    if (!force && current.inFlight && current.taskId === taskId) return;
    const previous = current.taskId === taskId ? current.data : null;
    const seq = current.requestSeq + 1;
    getWorkbench().context = {
      taskId,
      status: "loading",
      data: previous,
      error: "",
      loadedRev: String(task.rev || ""),
      requestSeq: seq,
      inFlight: true,
    };
    renderWorkbench();
    let raw;
    try {
      raw = await bridge.api(
        `/v1/tasks/${encodeURIComponent(taskId)}/context-manifests?limit=${CONTEXT_LIMIT}`
      );
    } catch (error) {
      if (seq !== getWorkbench().context.requestSeq) return;
      getWorkbench().context = {
        ...getWorkbench().context,
        status: "error",
        error: safeErrorText(error, "wbContextError"),
        inFlight: false,
      };
      renderWorkbench();
      return;
    }
    if (seq !== getWorkbench().context.requestSeq || !workbenchTask() || workbenchTask().taskId !== taskId) return;
    const normalized = normalizeContextAuditPage(raw);
    if (!normalized.ok) {
      getWorkbench().context = {
        ...getWorkbench().context,
        status: "error",
        error: normalized.error || t("wbContextError"),
        inFlight: false,
      };
      renderWorkbench();
      return;
    }
    getWorkbench().context = {
      taskId,
      status: "ok",
      data: normalized.data,
      error: "",
      loadedRev: String(task.rev || ""),
      requestSeq: seq,
      inFlight: false,
    };
    renderWorkbench();
  }

  async function ensureWorkbenchExtras({ force = false, manual = false } = {}) {
    const { workspace, createMode } = readWorkspace();
    if (!bridge || !workspace || createMode) return;
    if (readWorkspace().workspace.invalid || readWorkspace().workspace.error) return;
    const task = workbenchTask();
    if (!task) return;
    const rev = String(task.rev || "");
    const activity = getWorkbench().activity;
    const context = getWorkbench().context;
    const activityStale =
      activity.taskId !== task.taskId || activity.status === "idle" || activity.loadedRev !== rev;
    const contextStale =
      context.taskId !== task.taskId || context.status === "idle" || context.loadedRev !== rev;
    const tasks = [];
    if (force || manual || activityStale) tasks.push(loadWorkbenchActivity({ force: force || manual }));
    if (force || manual || contextStale) tasks.push(loadWorkbenchContextAudit({ force: force || manual }));
    if (tasks.length) await Promise.all(tasks);
  }

  /* Workbench actions ----------------------------------------------------- */

  async function refreshWorkbenchAfterMutation({ approvalId = "", forceExtras = true } = {}) {
    try {
      await bridge.refreshAll();
    } catch {
      // The 5s refresh will retry; mutation result still drives the native UI.
    }
    if (approvalId) {
      try {
        const approvalResult = await bridge.openApproval(approvalId);
        if (approvalResult && approvalResult.ok === false) {
          // Post-mutation detail refresh failed: keep the accepted notice/error
          // visible alongside a detail error + Retry for the pending approval.
          getWorkbench().selectedApprovalId = approvalId;
          getWorkbench().approvalSelectError = {
            targetId: approvalId,
            code: detailLoadErrorCode(approvalResult),
            message: approvalResult.error || t("wbApprovalDetailError"),
          };
        } else {
          getWorkbench().selectedApprovalId = approvalId;
          getWorkbench().approvalSelectError = null;
        }
      } catch (error) {
        getWorkbench().selectedApprovalId = approvalId;
        getWorkbench().approvalSelectError = {
          targetId: approvalId,
          code: "LOAD_FAILED",
          message: safeErrorText(error, "wbApprovalDetailError"),
        };
      }
    }
    refreshStateFromBridge();
    if (readWorkspace().workspace && !readWorkspace().createMode) {
      invalidateWorkspace();
      try {
        await loadWorkspacePanels({ force: true });
        await ensureWorkbenchExtras({ force: forceExtras, manual: forceExtras });
      } catch {
        // Best-effort refresh; server remains authoritative.
      }
      updateChrome();
      updateWorkspace({ force: true });
    }
  }

  async function refreshStage3bAfterMutation({ reloadExtras = false, refreshNodes = false } = {}) {
    try {
      await bridge.refreshAll();
    } catch {
      // Best-effort; the 5s refresh will retry.
    }
    refreshStateFromBridge();
    if (readWorkspace().workspace && !readWorkspace().createMode) {
      invalidateWorkspace();
      try {
        await loadWorkspacePanels({ force: true });
      } catch {
        // Panels stay isolated.
      }
      if (reloadExtras) {
        try {
          await ensureWorkbenchExtras({ force: true });
        } catch {
          // Activity/Q6 stay isolated.
        }
      }
      updateChrome();
      updateWorkspace({ force: true });
      if (refreshNodes) {
        const task = workbenchTask();
        if (task) await loadStage3bNodes(task, { force: true });
      }
    }
  }

  return {
    refreshWorkbenchAfterMutation, loadWorkbenchActivity, loadWorkbenchContextAudit,
    refreshStage3bAfterMutation, ensureWorkbenchExtras,
  };
}
