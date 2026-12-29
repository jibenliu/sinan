// Sole owner of selected task and approval, deep-link pinning and load generations.
const createEngineSelection = ({
  common, links, notices, approval, client, taskDetails, steer, takeover, revision,
  controls, handoff, audit, overview, renderRunControls, onSelectionChanged,
}) => {
  const { $, pickPendingApproval, clearSilentError, log, logOnce, isPlainObject } = common;
  const { clearCopyFeedback, parseDeepLinkFromLocation, safeDeepLinkId } = links;
  const { clearTaskNotice, syncTaskNotice } = notices;
  const { clearApprovalDecisionError, clearApprovalDecisionNotice, renderApproval } = approval;
  const { api } = client;
  const {
    taskRenderSignature, renderTaskStatus, renderApprovalAlert, renderTaskApprovals,
    refreshLegacyCountdownDeadlines,
  } = taskDetails;
  const { resetSteerForTask } = steer;
  const { resetTakeoverForTask, resetTakeoverNodes, loadTakeoverNodes } = takeover;
  const { resetRevisionForTask, renderGoalRevision } = revision;
  const { syncTrackedControls, loadControlContext } = controls;
  const { renderHandoff } = handoff;
  const { syncContextAudit } = audit;
  const { getOverviewState } = overview;

  let currentApproval = null;
  let currentTask = null;
  let lastTaskRenderSignature = "";
  let taskLoadSeq = 0;

  // Generation tokens for bridge openTask/openApproval: a superseded call that
  // settles late must never clear the newer task's auto-discovered approval or
  // approval inputs (console task-switch race).
  let taskOpenSeq = 0;
  let approvalOpenSeq = 0;
  let approvalLoadSeq = 0;
  let lastDiscoveredApprovalId = null;
  let deepLinkApprovalPin = "";
  let deepLinkInitializing = false;

  async function loadTask({ silent = false } = {}) {
    const taskId = $("taskId").value.trim();
    if (!taskId) return { ok: false, error: "task id is required" };
    if (!silent) {
      if (!deepLinkInitializing) deepLinkApprovalPin = "";
      clearCopyFeedback("all");
      clearTaskNotice();
      clearApprovalDecisionError();
      clearApprovalDecisionNotice();
    }
    const seq = ++taskLoadSeq;
    try {
      const task = await api(`/v1/tasks/${encodeURIComponent(taskId)}`);
      if (seq !== taskLoadSeq) return { ok: false, error: "stale task load" };
      const previousTaskId = currentTask?.taskId || null;
      const signature = taskRenderSignature(task);
      const approvals = task.approvals || [];
      const pendingNow = pickPendingApproval(approvals);
      const approvalIdInput = $("approvalId").value.trim();
      const pinnedForTask = Boolean(
        deepLinkApprovalPin && approvalIdInput === deepLinkApprovalPin
      );
      const approvalResolved = Boolean(
        currentApproval &&
          currentApproval.taskId === task.taskId &&
          approvalIdInput &&
          currentApproval.approvalId === approvalIdInput
      );
      const approvalsConsistent = approvalIdInput
        ? approvalResolved || (deepLinkInitializing && pinnedForTask)
        : !pendingNow ||
          Boolean(
            currentApproval &&
              currentApproval.taskId === task.taskId &&
              currentApproval.approvalId === pendingNow.approvalId
          );
      currentTask = task;
      if (previousTaskId !== task.taskId) {
        resetSteerForTask();
        resetTakeoverForTask();
        resetRevisionForTask();
        resetTakeoverNodes();
        if (!pinnedForTask) {
          // Switching tasks without an explicitly requested approval must drop
          // the previous approval input and card; a stale approval from another
          // task must never remain actionable here.
          $("approvalId").value = "";
          if (currentApproval && currentApproval.taskId !== task.taskId) {
            currentApproval = null;
            renderApproval(null);
            clearApprovalDecisionError();
            clearApprovalDecisionNotice();
          }
        } else if (
          currentApproval &&
          currentApproval.taskId &&
          currentApproval.taskId !== task.taskId
        ) {
          // A pinned approval for the new task is loaded right after this call;
          // clear the old task's approval card and decision state meanwhile.
          currentApproval = null;
          renderApproval(null);
          clearApprovalDecisionError();
          clearApprovalDecisionNotice();
        }
      }
      if (
        currentApproval &&
        currentApproval.taskId &&
        currentApproval.taskId !== task.taskId
      ) {
        currentApproval = null;
        renderApproval(null);
        clearApprovalDecisionError();
        clearApprovalDecisionNotice();
      }
      syncTrackedControls(task);
      $("taskOutput").textContent = JSON.stringify(task, null, 2);
      renderTaskStatus(task, approvals);
      renderApprovalAlert(approvals);
      renderTaskApprovals(approvals);
      renderGoalRevision(task);
      syncTaskNotice(task);
      renderRunControls(task);
      renderHandoff(task);
      syncContextAudit(task, silent);
      clearSilentError("task");
      if (!silent) {
        log(`Loaded task ${task.taskId}: ${task.phase} rev ${task.rev}.`);
      }
      lastTaskRenderSignature = signature;
      await Promise.all([
        syncApprovalFromTask(task, { silent }),
        loadControlContext(task),
        loadTakeoverNodes(task),
      ]);
      return { ok: true, task };
    } catch (error) {
      if (seq !== taskLoadSeq) return { ok: false, error: "stale task load" };
      if (silent) {
        logOnce("task", `Task refresh failed: ${error.message}`);
      } else {
        $("taskOutput").textContent = `Load failed: ${error.message}`;
        log(`Load task failed: ${error.message}`);
      }
      return { ok: false, error: error.message || "task load failed" };
    }
  }

  async function syncApprovalFromTask(task, { silent = false } = {}) {
    if (!task || !task.taskId) return;
    const taskId = task.taskId;
    const approvals = Array.isArray(task.approvals) ? task.approvals : [];
    // Never keep an approval that belongs to a different task actionable here.
    if (currentApproval && currentApproval.taskId && currentApproval.taskId !== taskId) {
      currentApproval = null;
      renderApproval(null);
      clearApprovalDecisionError();
      clearApprovalDecisionNotice();
    }
    const approvalIdInputRaw = $("approvalId").value.trim();
    const pinned =
      Boolean(deepLinkApprovalPin) && approvalIdInputRaw === deepLinkApprovalPin;
    if (pinned) {
      // Keep the deep-linked approval open instead of auto-switching to another
      // discovered pending approval for the same task.
      if (deepLinkInitializing) return;
      if (!approvalIdInputRaw) return;
      const known = approvals.find(
        (approval) => approval.approvalId === approvalIdInputRaw
      );
      if (!known) {
        if (
          currentApproval &&
          currentApproval.approvalId === approvalIdInputRaw &&
          currentApproval.taskId !== taskId
        ) {
          currentApproval = null;
          renderApproval(null);
          clearApprovalDecisionError();
          clearApprovalDecisionNotice();
        }
        return;
      }
      const currentMatches = currentApproval?.approvalId === approvalIdInputRaw;
      const stale =
        !currentMatches ||
        currentApproval.taskId !== taskId ||
        currentApproval.state !== known.state ||
        currentApproval.taskRev !== known.taskRev ||
        currentApproval.approvalRev !== known.approvalRev;
      if (silent || stale || !currentMatches) {
        // Silent refreshes still fetch the approval (existing contract/tests),
        // but renderApproval skips DOM replacement when its signature is
        // unchanged so a focused decision button survives.
        await loadApproval({ silent: true });
      } else {
        refreshLegacyCountdownDeadlines(approvals);
      }
      return;
    }
    let approvalIdInput = approvalIdInputRaw;
    // A non-pinned approval id that is not part of this task is stale input from
    // another task (e.g. manual Load task switch) — drop it and its card.
    if (approvalIdInput && !approvals.some((approval) => approval.approvalId === approvalIdInput)) {
      $("approvalId").value = "";
      approvalIdInput = "";
      deepLinkApprovalPin = "";
      if (currentApproval) {
        currentApproval = null;
        renderApproval(null);
        clearApprovalDecisionError();
        clearApprovalDecisionNotice();
      }
    }
    const pending = pickPendingApproval(approvals);
    const currentForTask =
      currentApproval && currentApproval.taskId === taskId ? currentApproval : null;
    if (
      pending &&
      (!currentForTask || currentForTask.approvalId !== pending.approvalId)
    ) {
      $("approvalId").value = pending.approvalId;
      if (lastDiscoveredApprovalId !== pending.approvalId) {
        lastDiscoveredApprovalId = pending.approvalId;
        log(
          `Pending ${pending.kind} approval ${pending.approvalId} discovered; review and decide.`
        );
      }
      await loadApproval({ silent: true });
      return;
    }
    const approvalId = $("approvalId").value.trim();
    if (!approvalId) {
      if (currentApproval) {
        currentApproval = null;
        renderApproval(null);
        clearApprovalDecisionError();
        clearApprovalDecisionNotice();
      }
      return;
    }
    const known = approvals.find((approval) => approval.approvalId === approvalId);
    if (!known) return;
    const stale =
      !currentForTask ||
      currentForTask.approvalId !== approvalId ||
      currentForTask.state !== known.state ||
      currentForTask.taskRev !== known.taskRev ||
      currentForTask.approvalRev !== known.approvalRev;
    if (silent || stale) {
      await loadApproval({ silent: true });
    } else {
      refreshLegacyCountdownDeadlines(approvals);
    }
  }

  async function loadTaskEvents() {
    const taskId = $("taskId").value.trim();
    if (!taskId) return;
    try {
      const page = await api(
        `/v1/tasks/${encodeURIComponent(taskId)}/events?limit=50`
      );
      $("taskEvents").textContent = JSON.stringify(page, null, 2);
    } catch (error) {
      $("taskEvents").textContent = `Load events failed: ${error.message}`;
    }
  }

  async function loadApproval({ silent = false } = {}) {
    const approvalId = $("approvalId").value.trim();
    if (!approvalId) return { ok: false, error: "approval id is required" };
    if (!silent) {
      if (!deepLinkInitializing) deepLinkApprovalPin = "";
      clearCopyFeedback("approval");
      clearApprovalDecisionError();
      clearApprovalDecisionNotice();
    }
    const seq = ++approvalLoadSeq;
    try {
      const approval = await api(
        `/v1/approvals/${encodeURIComponent(approvalId)}`
      );
      if (seq !== approvalLoadSeq) return { ok: false, error: "stale approval load" };
      currentApproval = approval;
      renderApproval(approval);
      if (!$("taskId").value && approval.taskId) {
        $("taskId").value = approval.taskId;
      }
      clearSilentError("approval");
      if (!silent) log(`Loaded approval ${approvalId}: ${approval.state}.`);
      return { ok: true, approval };
    } catch (error) {
      if (seq !== approvalLoadSeq) return { ok: false, error: "stale approval load" };
      if (silent) {
        logOnce("approval", `Approval refresh failed: ${error.message}`);
      } else {
        currentApproval = null;
        renderApproval(null);
        log(`Load approval failed: ${error.message}`);
      }
      return { ok: false, error: error.message || "approval load failed" };
    }
  }

  function applyDeepLinkPrefill() {
    const deep = parseDeepLinkFromLocation();
    if (deep.project) $("projectId").value = deep.project;
    if (deep.taskId) $("taskId").value = deep.taskId;
    if (deep.approvalId) {
      $("approvalId").value = deep.approvalId;
      deepLinkApprovalPin = deep.approvalId;
    }
    const notice = $("deepLinkNotice");
    if (deep.warnings.length) {
      if (notice) {
        notice.hidden = false;
        notice.className = "alert warning";
        notice.textContent = `Deep link ignored part of the URL: ${deep.warnings.join(
          "; "
        )}. Standard load behavior is unchanged.`;
      }
      for (const warning of deep.warnings) log(`Deep link: ${warning}.`);
    } else if (notice) {
      notice.hidden = true;
      notice.className = "alert warning";
      notice.textContent = "";
    }
    return deep;
  }

  function onDeepLinkInputChanged() {
    deepLinkApprovalPin = "";
  }

  async function openOverviewQueueItem(entry, { withApproval = true } = {}) {
    if (!isPlainObject(entry)) return;
    const taskId = safeDeepLinkId(entry.taskId);
    const approvalId = withApproval ? safeDeepLinkId(entry.approvalId) : "";
    if (!taskId) {
      log("Overview queue: item has no safe task id; not opened.");
      return;
    }
    if (getOverviewState().data && getOverviewState().data.projectId) {
      $("projectId").value = getOverviewState().data.projectId;
    }
    $("taskId").value = taskId;
    if (withApproval && approvalId) {
      $("approvalId").value = approvalId;
      deepLinkApprovalPin = approvalId;
    } else {
      deepLinkApprovalPin = "";
      if (withApproval) $("approvalId").value = "";
    }
    const previous = deepLinkInitializing;
    deepLinkInitializing = true;
    try {
      await loadTask();
      if (withApproval && approvalId) await loadApproval();
    } finally {
      deepLinkInitializing = previous;
    }
    log(
      withApproval && approvalId
        ? `Overview queue: loaded task ${taskId} and approval ${approvalId} for review; no decision was made.`
        : `Overview queue: loaded task ${taskId} for review; no decision was made.`
    );
  }

  function clearSelection() {
    // Console "New task" / leaving a workspace: drop legacy task/approval
    // selection so no old approval card, input or decision state can leak.
    deepLinkApprovalPin = "";
    deepLinkInitializing = false;
    taskLoadSeq += 1;
    approvalLoadSeq += 1;
    taskOpenSeq += 1;
    approvalOpenSeq += 1;
    currentTask = null;
    currentApproval = null;
    lastTaskRenderSignature = "";
    if ($("taskId")) $("taskId").value = "";
    if ($("approvalId")) $("approvalId").value = "";
    if ($("approvalId")) $("approvalId").value = "";
    renderApproval(null);
    renderTaskApprovals([]);
    renderApprovalAlert([]);
    clearApprovalDecisionError();
    clearApprovalDecisionNotice();
    clearTaskNotice();
    onSelectionChanged();
    return { ok: true };
  }

  async function openTask(taskId, approvalId = "") {
    const safeTask = safeDeepLinkId(String(taskId || ""));
    const safeApproval = approvalId
      ? safeDeepLinkId(String(approvalId))
      : "";
    if (!safeTask) return { ok: false, error: "invalid task id" };
    if (approvalId && !safeApproval) {
      return { ok: false, error: "invalid approval id" };
    }
    const openToken = ++taskOpenSeq;
    // Drop any previous task/approval context up front so stale cards or
    // decision state from the last workspace can never appear for this task.
    if (currentTask && currentTask.taskId !== safeTask) {
      currentTask = null;
      lastTaskRenderSignature = "";
    }
    if (
      currentApproval &&
      (!safeApproval ||
        currentApproval.taskId !== safeTask ||
        currentApproval.approvalId !== safeApproval)
    ) {
      currentApproval = null;
      renderApproval(null);
      clearApprovalDecisionError();
      clearApprovalDecisionNotice();
    }
    $("taskId").value = safeTask;
    $("approvalId").value = safeApproval;
    deepLinkApprovalPin = safeApproval || "";
    const previous = deepLinkInitializing;
    deepLinkInitializing = true;
    let taskResult;
    let approvalResult;
    try {
      taskResult = await loadTask();
      const taskInputAfterLoad = (($("taskId") && $("taskId").value) || "").trim();
      if (openToken !== taskOpenSeq || taskInputAfterLoad !== safeTask) {
        // Superseded by a newer openTask/clearSelection: return stale without
        // mutating the current task's approval/input/render state.
        return {
          ok: false,
          error: "stale task load",
          task: currentTask,
          approval: currentApproval,
        };
      }
      if (
        !taskResult ||
        taskResult.ok === false ||
        !currentTask ||
        currentTask.taskId !== safeTask
      ) {
        currentApproval = null;
        deepLinkApprovalPin = "";
        if ($("approvalId")) $("approvalId").value = "";
        renderApproval(null);
        clearApprovalDecisionError();
        clearApprovalDecisionNotice();
        return {
          ok: false,
          error: (taskResult && taskResult.error) || "task load failed",
          task: currentTask,
          approval: null,
        };
      }
      if (safeApproval) {
        approvalResult = await loadApproval();
        const taskInputAfterApproval = (($("taskId") && $("taskId").value) || "").trim();
        if (openToken !== taskOpenSeq || taskInputAfterApproval !== safeTask) {
          return {
            ok: false,
            error: "stale task load",
            task: currentTask,
            approval: currentApproval,
          };
        }
        const approval = currentApproval;
        if (
          !approvalResult ||
          approvalResult.ok === false ||
          !approval ||
          approval.approvalId !== safeApproval
        ) {
          currentApproval = null;
          deepLinkApprovalPin = "";
          $("approvalId").value = "";
          renderApproval(null);
          clearApprovalDecisionError();
          clearApprovalDecisionNotice();
          return {
            ok: false,
            error:
              (approvalResult && approvalResult.error) ||
              "approval load failed",
            task: currentTask,
            approval: null,
          };
        }
        if (approval.taskId && approval.taskId !== safeTask) {
          currentApproval = null;
          deepLinkApprovalPin = "";
          $("approvalId").value = "";
          renderApproval(null);
          clearApprovalDecisionError();
          clearApprovalDecisionNotice();
          return {
            ok: false,
            code: "APPROVAL_TASK_MISMATCH",
            error: `approval ${safeApproval} belongs to task ${approval.taskId}, not ${safeTask}`,
            task: currentTask,
            approval: null,
          };
        }
      } else if (
        currentApproval &&
        currentApproval.taskId &&
        currentApproval.taskId !== safeTask
      ) {
        currentApproval = null;
        renderApproval(null);
        clearApprovalDecisionError();
        clearApprovalDecisionNotice();
      }
    } finally {
      if (openToken === taskOpenSeq) deepLinkInitializing = previous;
    }
    onSelectionChanged();
    return { ok: true, task: currentTask, approval: currentApproval };
  }

  async function openApproval(approvalId) {
    const safeApproval = safeDeepLinkId(String(approvalId || ""));
    if (!safeApproval) return { ok: false, error: "invalid approval id" };
    const openToken = ++approvalOpenSeq;
    $("approvalId").value = safeApproval;
    deepLinkApprovalPin = safeApproval;
    const previous = deepLinkInitializing;
    deepLinkInitializing = true;
    let approvalResult;
    try {
      approvalResult = await loadApproval();
      const approvalInputAfterLoad = (($("approvalId") && $("approvalId").value) || "").trim();
      if (openToken !== approvalOpenSeq || approvalInputAfterLoad !== safeApproval) {
        return {
          ok: false,
          error: "stale approval load",
          task: currentTask,
          approval: currentApproval,
        };
      }
      if (
        !approvalResult ||
        approvalResult.ok === false ||
        !currentApproval ||
        currentApproval.approvalId !== safeApproval
      ) {
        currentApproval = null;
        deepLinkApprovalPin = "";
        $("approvalId").value = "";
        renderApproval(null);
        clearApprovalDecisionError();
        clearApprovalDecisionNotice();
        return {
          ok: false,
          error:
            (approvalResult && approvalResult.error) ||
            "approval load failed",
          task: currentTask,
          approval: null,
        };
      }
      const targetTask = safeDeepLinkId(String(currentApproval.taskId || ""));
      if (!targetTask) {
        currentApproval = null;
        deepLinkApprovalPin = "";
        $("approvalId").value = "";
        renderApproval(null);
        clearApprovalDecisionError();
        clearApprovalDecisionNotice();
        return {
          ok: false,
          error: "approval has no valid task id",
          task: currentTask,
          approval: null,
        };
      }
      if (!currentTask || currentTask.taskId !== targetTask) {
        if (currentTask && currentTask.taskId !== targetTask) {
          currentTask = null;
          lastTaskRenderSignature = "";
        }
        $("taskId").value = targetTask;
        const taskResult = await loadTask();
        if (openToken !== approvalOpenSeq) {
          return {
            ok: false,
            error: "stale approval load",
            task: currentTask,
            approval: currentApproval,
          };
        }
        if (
          !taskResult ||
          taskResult.ok === false ||
          !currentTask ||
          currentTask.taskId !== targetTask
        ) {
          currentApproval = null;
          deepLinkApprovalPin = "";
          $("approvalId").value = "";
          renderApproval(null);
          clearApprovalDecisionError();
          clearApprovalDecisionNotice();
          return {
            ok: false,
            error: (taskResult && taskResult.error) || "task load failed",
            task: currentTask,
            approval: null,
          };
        }
      }
      if (currentTask.taskId !== currentApproval.taskId) {
        currentApproval = null;
        deepLinkApprovalPin = "";
        $("approvalId").value = "";
        renderApproval(null);
        clearApprovalDecisionError();
        clearApprovalDecisionNotice();
        return {
          ok: false,
          code: "APPROVAL_TASK_MISMATCH",
          error: "approval does not belong to the loaded task",
          task: currentTask,
          approval: null,
        };
      }
    } finally {
      if (openToken === approvalOpenSeq) deepLinkInitializing = previous;
    }
    onSelectionChanged();
    return { ok: true, task: currentTask, approval: currentApproval };
  }

  async function refreshTask(taskId) {
    const safeTask = safeDeepLinkId(String(taskId || ""));
    if (!safeTask) return { ok: false, error: "invalid task id" };
    if ($("taskId")) $("taskId").value = safeTask;
    const result = await loadTask({ silent: true });
    if (!result || result.ok === false) {
      return { ok: false, error: (result && result.error) || "task load failed" };
    }
    return { ok: true, task: currentTask };
  }

  async function loadDeepLink(deepLink) {
    if (deepLink.taskId || deepLink.approvalId) {
      deepLinkInitializing = true;
      try {
        if (deepLink.taskId) await loadTask();
        if (deepLink.approvalId) await loadApproval();
        if (
          !deepLink.taskId &&
          deepLink.approvalId &&
          currentApproval &&
          currentApproval.taskId &&
          $("taskId").value.trim() === currentApproval.taskId
        ) {
          // Approval-only deep link: load the owning task too so maker-checker
          // gating and task detail have full context (the linked approval stays
          // pinned; no auto-decision).
          await loadTask();
        }
      } finally {
        deepLinkInitializing = false;
      }
    }
  }

  function getCurrentTask() {
    return currentTask;
  }

  function getCurrentApproval() {
    return currentApproval;
  }

  return {
    getCurrentApproval, getCurrentTask, loadTask, loadApproval, openOverviewQueueItem,
    loadTaskEvents, onDeepLinkInputChanged, applyDeepLinkPrefill, loadDeepLink,
    clearSelection, openTask, openApproval, refreshTask,
  };
};
