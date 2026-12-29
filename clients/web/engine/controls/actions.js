// Control actions: confirmation/retry requests, P4 command POST, idempotency
// keys, queued-command tracking and error mapping. Classic defer script loaded
// before engine/controls.js.
const createEngineControlActions = ({
  client, navigation, common, notices, tasks, renderRunControls, specs, model, view, state,
}) => {
  const { api } = client;
  const { getCurrentTask, loadTask } = navigation;
  const { log } = common;
  const { showTaskNotice, clearTaskNotice } = notices;
  const { loadTasks } = tasks;
  const {
    CONTROL_STOP_PHASES,
    CONTROL_REPLAN_PHASES,
    CONTROL_ACTION_SPECS,
    CONTROL_RETRY_SPECS,
  } = specs;
  const {
    runEpochFor,
    latestHardControlFor,
    controlCommandBusy,
    retryableStoppingContext,
    retryReason,
    retryIdempotencyKey,
  } = model;

  function requestTaskControl(kind) {
    const spec = CONTROL_ACTION_SPECS[kind];
    if (!spec || state.controlRequestInFlight) return;
    if (!getCurrentTask()) {
      showTaskNotice("error", "Load a task before sending a control command.");
      return;
    }
    const task = getCurrentTask();
    const runId = task.currentRunId;
    const epoch = runEpochFor(task);
    const phaseAllowed =
      kind === "REQUEST_REPLAN"
        ? CONTROL_REPLAN_PHASES.has(task.phase)
        : CONTROL_STOP_PHASES.has(task.phase);
    if (!runId || !epoch || !phaseAllowed) {
      const message = `Cannot send ${spec.label}: the task phase (${task.phase}) or run epoch is not eligible for this control action. Refresh the task and retry.`;
      showTaskNotice("error", message);
      log(`Control ${spec.label} unavailable: ${message}`);
      return;
    }
    const busy = controlCommandBusy(latestHardControlFor(task));
    if (busy) {
      const message = `Cannot send ${spec.label}: control command ${busy.commandId} is already ${busy.status}; wait for the node receipt.`;
      showTaskNotice("error", message);
      log(`Control ${spec.label} blocked: ${message}`);
      return;
    }
    state.pendingControl = {
      taskId: task.taskId,
      kind,
      runId,
      epoch,
      expectedTaskRev: String(task.rev || ""),
    };
    view.renderTaskControl(task);
  }

  function requestRetryControl(kind) {
    const spec = CONTROL_RETRY_SPECS[kind];
    if (!spec || state.controlRequestInFlight) return;
    if (!getCurrentTask()) {
      showTaskNotice("error", "Load a task before sending a control command.");
      return;
    }
    const task = getCurrentTask();
    const retryContext = retryableStoppingContext(task);
    if (!retryContext) {
      const message = `Cannot ${spec.label.toLowerCase()}: retry requires phase STOPPING, no in-flight control, and a degraded (or absent) latest control command. Refresh the task and retry.`;
      showTaskNotice("error", message);
      log(`Control ${spec.label} unavailable: ${message}`);
      return;
    }
    state.pendingControl = {
      taskId: task.taskId,
      kind,
      runId: task.currentRunId,
      epoch: retryContext.epoch,
      expectedTaskRev: String(task.rev || ""),
      retry: true,
      controlCommandId: retryContext.control?.commandId || null,
    };
    view.renderTaskControl(task);
  }

  function cancelPendingControl() {
    if (!state.pendingControl) return;
    const spec = state.pendingControl.retry
      ? CONTROL_RETRY_SPECS[state.pendingControl.kind]
      : CONTROL_ACTION_SPECS[state.pendingControl.kind];
    state.pendingControl = null;
    if (spec) log(`${spec.label} not sent (confirmation cancelled).`);
    if (getCurrentTask()) view.renderTaskControl(getCurrentTask());
  }

  async function confirmPendingControl() {
    if (!state.pendingControl || state.controlRequestInFlight) return;
    const { kind, retry } = state.pendingControl;
    state.pendingControl = null;
    await sendTaskControl(kind, { retry: Boolean(retry) });
  }

  async function sendTaskControl(kind, { retry = false } = {}) {
    const spec = retry ? CONTROL_RETRY_SPECS[kind] : CONTROL_ACTION_SPECS[kind];
    if (!spec || state.controlRequestInFlight) return;
    if (!getCurrentTask()) {
      showTaskNotice("error", "Load a task before sending a control command.");
      return;
    }
    const task = getCurrentTask();
    const taskId = task.taskId;
    const runId = task.currentRunId;
    const epoch = runEpochFor(task);
    const expectedTaskRev = String(task.rev || "");
    const existing = latestHardControlFor(task);
    const busy = controlCommandBusy(existing);
    let reason;
    let idempotencyKey;
    if (retry) {
      if (kind === "REQUEST_REPLAN" || task.phase !== "STOPPING") {
        const message = `Cannot ${spec.label.toLowerCase()}: retry is only available for stop/cancel while the task is STOPPING. Refresh the task and retry.`;
        showTaskNotice("error", message);
        log(`Control ${spec.label} unavailable: ${message}`);
        return;
      }
      const retryContext = retryableStoppingContext(task);
      if (!retryContext || !runId || !epoch) {
        const message = `Cannot ${spec.label.toLowerCase()}: retry requires phase STOPPING, no in-flight control, and a degraded (or absent) latest control command. Refresh the task and retry.`;
        showTaskNotice("error", message);
        log(`Control ${spec.label} unavailable: ${message}`);
        return;
      }
      reason = retryReason(kind, retryContext.control);
      idempotencyKey = retryIdempotencyKey(
        task,
        kind,
        expectedTaskRev,
        runId,
        epoch,
        retryContext.control
      );
    } else {
      const phaseAllowed =
        kind === "REQUEST_REPLAN"
          ? CONTROL_REPLAN_PHASES.has(task.phase)
          : CONTROL_STOP_PHASES.has(task.phase);
      if (!runId || !epoch || !phaseAllowed) {
        const message = `Cannot send ${spec.label}: the task phase (${task.phase}) or run epoch is not eligible for this control action. Refresh the task and retry.`;
        showTaskNotice("error", message);
        log(`Control ${spec.label} unavailable: ${message}`);
        return;
      }
      if (busy) {
        const message = `Cannot send ${spec.label}: control command ${busy.commandId} is already ${busy.status}; wait for the node receipt.`;
        showTaskNotice("error", message);
        log(`Control ${spec.label} blocked: ${message}`);
        return;
      }
      reason = spec.reason;
      idempotencyKey = `ui-control:${taskId}:${kind}:${expectedTaskRev}:${runId}:${epoch}`;
    }

    state.pendingControl = null;
    state.controlRequestInFlight = true;
    if (!retry) state.retryQueued = null;
    clearTaskNotice();
    renderRunControls(getCurrentTask());
    try {
      const result = await api(
        `/v1/tasks/${encodeURIComponent(taskId)}/commands`,
        {
          method: "POST",
          body: {
            expectedTaskRev,
            runId,
            epoch,
            kind,
            reason,
          },
          idempotencyKey,
        }
      );
      const expectedPhase =
        result.phase ||
        (kind === "REQUEST_REPLAN" ? "WAITING_DECISION" : "STOPPING");
      state.trackedControl = {
        taskId,
        runId,
        epoch,
        baselineCommandId: task.latestControlCommand?.commandId || null,
        expected: {
          commandId: result.commandId,
          kind: result.kind || kind,
          status: result.status || "PENDING",
          runId,
          epoch,
          expectedPhase,
          targetNodeId: null,
          claimedBy: null,
          nativeReceipt: null,
          createdAt: null,
          updatedAt: null,
        },
      };
      if (retry) {
        state.retryQueued = { taskId, commandId: result.commandId };
        log(
          `${spec.label} queued: command ${result.commandId} (${
            result.status || "PENDING"
          }); task remains STOPPING — awaiting node confirmation, not cancelled yet.`
        );
      } else if (kind === "REQUEST_REPLAN") {
        log(
          `Replan requested: command ${result.commandId} queued (${
            result.status || "PENDING"
          }); task remains WAITING_DECISION — revise the goal (P3) to queue a new run.`
        );
      } else {
        log(
          `${spec.label} requested: command ${result.commandId} queued (${
            result.status || "PENDING"
          }); task is ${expectedPhase} — awaiting node confirmation, not cancelled yet.`
        );
      }
      renderRunControls(getCurrentTask());
      await loadTask({ silent: true });
      await loadTasks({ silent: true });
    } catch (error) {
      const code = error.code || "";
      let message;
      if (code === "REV_CONFLICT") {
        message =
          "Conflict (REV_CONFLICT): the task revision changed. The task has been refreshed; check its phase and retry.";
      } else if (code === "INVALID_TASK_STATE") {
        message = retry
          ? "Retry is not allowed for the current task state (INVALID_TASK_STATE). The task has been refreshed."
          : "Control action is not allowed in the current task phase (INVALID_TASK_STATE). The task has been refreshed.";
      } else if (code === "CONTROL_IN_PROGRESS") {
        message =
          "Control already in progress (CONTROL_IN_PROGRESS): another control command is PENDING/ACCEPTED. The task has been refreshed; wait for the node receipt.";
      } else if (code === "CONTROL_NOT_RETRYABLE") {
        message =
          "Control not retryable (CONTROL_NOT_RETRYABLE): the latest control command is not in a degraded terminal state. The task has been refreshed.";
      } else if (code === "NO_ACTIVE_RUN") {
        message =
          "Control action failed: the task has no active run (NO_ACTIVE_RUN).";
      } else if (code === "RUN_CONFLICT") {
        message =
          "Control action failed: runId does not match the current run (RUN_CONFLICT). The task has been refreshed; retry.";
      } else if (code === "EPOCH_STALE") {
        message =
          "Control action failed: the run epoch is stale (EPOCH_STALE). The task has been refreshed; retry.";
      } else if (code === "KEY_REUSED") {
        message =
          "Conflict (KEY_REUSED): the control idempotency key was reused with a different payload. The task has been refreshed; retry.";
      } else if (code === "FORBIDDEN") {
        message = `Not authorized for task control (FORBIDDEN): ${error.message}`;
      } else {
        message = `${spec.label} failed: ${error.message}`;
      }
      showTaskNotice("error", message);
      log(`Control ${spec.label} failed: ${message}`);
      if (
        [
          "REV_CONFLICT",
          "INVALID_TASK_STATE",
          "CONTROL_IN_PROGRESS",
          "CONTROL_NOT_RETRYABLE",
          "NO_ACTIVE_RUN",
          "RUN_CONFLICT",
          "EPOCH_STALE",
          "KEY_REUSED",
        ].includes(code)
      ) {
        await loadTask({ silent: true });
        await loadTasks({ silent: true });
      }
    } finally {
      state.controlRequestInFlight = false;
      if (getCurrentTask()) {
        renderRunControls(getCurrentTask());
      }
    }
  }

  return {
    requestTaskControl,
    requestRetryControl,
    confirmPendingControl,
    cancelPendingControl,
  };
};
