// Control card rendering: state/outcome/hint text, action availability, retry
// buttons and confirmation dialog. Classic defer script loaded before
// engine/controls.js.
const createEngineControlView = ({ common, specs, model, state }) => {
  const { $ } = common;
  const {
    CONTROL_STOP_PHASES,
    CONTROL_REPLAN_PHASES,
    CONTROL_VISIBLE_PHASES,
    CONTROL_ACTIVE_STATUSES,
    CONTROL_DEGRADED_STATUSES,
    CONTROL_ACTION_SPECS,
    CONTROL_RETRY_SPECS,
    controlKindLabel,
  } = specs;
  const {
    runEpochFor,
    controlReceiptDetails,
    latestHardControlFor,
    latestSteerControlFor,
    controlCommandBusy,
    retryableStoppingContext,
    controlEffectivePhase,
    controlStateInfo,
    controlHintText,
  } = model;

  function renderControlOutcome(task, control) {
    const outcome = $("controlOutcome");
    if (!outcome) return;
    outcome.replaceChildren();
    outcome.dataset.commandId = "";
    outcome.dataset.status = "";
    outcome.dataset.kind = "";
    outcome.dataset.taskPhase = "";
    outcome.dataset.retryQueued = "";
    if (!control) {
      outcome.hidden = true;
      outcome.className = "alert";
      outcome.textContent = "";
      return;
    }
    const commandId = control.commandId || "unknown";
    const kind = control.kind || "";
    const kindLabel = controlKindLabel(kind);
    const status = control.status || "UNKNOWN";
    const phase = controlEffectivePhase(task, control);
    const receipt = controlReceiptDetails(control);
    const detail = receipt ? ` (${receipt})` : "";
    const pending = CONTROL_ACTIVE_STATUSES.has(status);
    const degraded = CONTROL_DEGRADED_STATUSES.has(status);
    let message;
    let className = "warning";
    if (phase === "CANCELLED" && (kind === "REQUEST_STOP" || kind === "CANCEL_RUN")) {
      if (status === "APPLIED") {
        message = `Command ${commandId} (${kindLabel}): APPLIED${detail} — the node confirmed cancellation. Task is CANCELLED.`;
        className = "success";
      } else {
        message = `Command ${commandId} (${kindLabel}): ${status}${detail} — task is CANCELLED.`;
        className = status === "APPLIED" ? "success" : "warning";
      }
    } else if (phase === "STOPPING") {
      if (pending) {
        message = `Command ${commandId} (${kindLabel}): ${status} — awaiting node confirmation. Task is STOPPING; cancellation is not confirmed yet.`;
        className = "pending";
      } else if (status === "APPLIED") {
        message = `Command ${commandId} (${kindLabel}): APPLIED${detail} — awaiting task refresh to confirm CANCELLED.`;
        className = "pending";
      } else if (status === "UNSUPPORTED") {
        message = `Command ${commandId} (${kindLabel}): UNSUPPORTED${detail} — stop unconfirmed/degraded. Task remains STOPPING; cancellation is not confirmed. Retry stop/cancel is available below.`;
        className = "warning";
      } else if (status === "REJECTED") {
        message = `Command ${commandId} (${kindLabel}): REJECTED${detail} — stop rejected by the node. Task remains STOPPING; cancellation is not confirmed. Retry stop/cancel is available below.`;
        className = "error";
      } else if (status === "UNKNOWN") {
        message = `Command ${commandId} (${kindLabel}): UNKNOWN${detail} — stop outcome unconfirmed. Task remains STOPPING; cancellation is not confirmed. Retry stop/cancel is available below.`;
        className = "warning";
      } else if (status === "EXPIRED") {
        message = `Command ${commandId} (${kindLabel}): EXPIRED${detail} — the command expired before node confirmation. Task remains STOPPING. Retry stop/cancel is available below.`;
        className = "warning";
      } else {
        message = `Command ${commandId} (${kindLabel}): ${status}${detail} — task remains STOPPING; cancellation is not confirmed.`;
      }
    } else if (phase === "WAITING_DECISION" && kind === "REQUEST_REPLAN") {
      if (pending) {
        message = `Command ${commandId} (${kindLabel}): ${status} — awaiting node confirmation. Task remains WAITING_DECISION; pending approvals were superseded.`;
        className = "pending";
      } else if (status === "APPLIED") {
        message = `Command ${commandId} (${kindLabel}): APPLIED${detail} — the node processed the replan request. Task remains WAITING_DECISION; revise the goal (P3) to queue a new run.`;
        className = "success";
      } else if (degraded) {
        message = `Command ${commandId} (${kindLabel}): ${status}${detail} — replan not confirmed. Task remains WAITING_DECISION; you can revise the goal (P3) or retry Replan.`;
        className = status === "REJECTED" ? "error" : "warning";
      } else {
        message = `Command ${commandId} (${kindLabel}): ${status}${detail} — task remains WAITING_DECISION.`;
      }
    } else if (phase === "BLOCKED") {
      message = `Command ${commandId} (${kindLabel}): ${status}${detail} — task is BLOCKED; control actions are unavailable.`;
      className = "error";
    } else if (pending) {
      message = `Command ${commandId} (${kindLabel}): ${status} — queued for the node; awaiting confirmation (task phase ${task.phase || "UNKNOWN"}).`;
      className = "pending";
    } else {
      message = `Command ${commandId} (${kindLabel}): ${status}${detail} (task phase ${task.phase || "UNKNOWN"}).`;
      className =
        status === "APPLIED" ? "success" : degraded ? "warning" : "pending";
    }
    const isRetryQueued =
      Boolean(state.retryQueued) &&
      state.retryQueued.taskId === task.taskId &&
      state.retryQueued.commandId === control.commandId;
    if (isRetryQueued) message = `Retry queued — ${message}`;
    outcome.hidden = false;
    outcome.className = `alert ${className}`;
    outcome.textContent = message;
    outcome.dataset.commandId = commandId;
    outcome.dataset.status = status;
    outcome.dataset.kind = kind;
    outcome.dataset.taskPhase = phase;
    outcome.dataset.retryQueued = isRetryQueued ? "true" : "";
  }

  function renderTaskControl(task) {
    const card = $("taskControlCard");
    if (!card) return;
    const stateEl = $("controlState");
    const outcomeEl = $("controlOutcome");
    const actionsEl = $("controlActions");
    const hintEl = $("controlHint");
    const confirmEl = $("controlConfirm");
    const confirmTextEl = $("controlConfirmText");
    const confirmButton = $("controlConfirmButton");
    const confirmCancelButton = $("controlConfirmCancelButton");
    const stopButton = $("requestStopButton");
    const cancelButton = $("cancelRunButton");
    const replanButton = $("replanButton");
    const retryStopButton = $("retryStopButton");
    const retryCancelButton = $("retryCancelButton");
    if (!task) {
      state.pendingControl = null;
      state.retryQueued = null;
      card.hidden = true;
      if (stateEl) stateEl.hidden = true;
      if (outcomeEl) outcomeEl.hidden = true;
      if (actionsEl) actionsEl.hidden = true;
      if (confirmEl) confirmEl.hidden = true;
      return;
    }
    if (state.pendingControl && state.pendingControl.taskId !== task.taskId) {
      state.pendingControl = null;
    }
    if (state.retryQueued && state.retryQueued.taskId !== task.taskId) {
      state.retryQueued = null;
    }
    if (state.trackedControl && state.trackedControl.taskId === task.taskId) {
      const taskLatestId = task.latestControlCommand?.commandId || null;
      const baselineId = state.trackedControl.baselineCommandId || null;
      if (taskLatestId === state.trackedControl.expected.commandId || taskLatestId !== baselineId) {
        state.trackedControl = null;
      }
    }
    const control = latestHardControlFor(task);
    const steerControl = latestSteerControlFor(task);
    const visible = Boolean(control) || CONTROL_VISIBLE_PHASES.has(task.phase);
    card.hidden = !visible;
    if (!visible) {
      state.pendingControl = null;
      if (stateEl) stateEl.hidden = true;
      if (outcomeEl) outcomeEl.hidden = true;
      if (actionsEl) actionsEl.hidden = true;
      if (confirmEl) confirmEl.hidden = true;
      return;
    }
    const stopAllowed =
      Boolean(task.currentRunId) && CONTROL_STOP_PHASES.has(task.phase);
    const replanAllowed =
      Boolean(task.currentRunId) && CONTROL_REPLAN_PHASES.has(task.phase);
    const epoch = runEpochFor(task);
    const busy = controlCommandBusy(control);
    const steerBusy = controlCommandBusy(steerControl);
    const retryContext = retryableStoppingContext(task);
    const retryAvailable = Boolean(retryContext);
    const defaultRetryKind =
      retryContext &&
      retryContext.control &&
      (retryContext.control.kind === "REQUEST_STOP" ||
        retryContext.control.kind === "CANCEL_RUN")
        ? retryContext.control.kind
        : null;
    if (state.pendingControl) {
      const spec = state.pendingControl.retry
        ? CONTROL_RETRY_SPECS[state.pendingControl.kind]
        : CONTROL_ACTION_SPECS[state.pendingControl.kind];
      let stillValid =
        Boolean(spec) &&
        state.pendingControl.taskId === task.taskId &&
        !busy &&
        Boolean(epoch) &&
        state.pendingControl.expectedTaskRev === String(task.rev || "");
      if (stillValid) {
        if (state.pendingControl.retry) {
          const retryNow = retryableStoppingContext(task);
          stillValid =
            Boolean(retryNow) &&
            (state.pendingControl.controlCommandId || null) ===
              (retryNow.control?.commandId || null);
        } else {
          stillValid =
            state.pendingControl.kind === "REQUEST_REPLAN"
              ? replanAllowed
              : stopAllowed;
        }
      }
      if (!stillValid) state.pendingControl = null;
    }
    const controlState = controlStateInfo(task, control);
    if (stateEl) {
      stateEl.hidden = false;
      stateEl.className = `callout ${controlState.className}`;
      stateEl.textContent = controlState.text;
    }
    renderControlOutcome(task, control);
    const anyAllowed = stopAllowed || replanAllowed;
    if (actionsEl) actionsEl.hidden = !(anyAllowed || retryAvailable);
    if (stopButton) stopButton.hidden = !stopAllowed;
    if (cancelButton) cancelButton.hidden = !stopAllowed;
    if (replanButton) replanButton.hidden = !replanAllowed;
    const disabled = state.controlRequestInFlight || !epoch || Boolean(busy);
    if (stopButton) stopButton.disabled = disabled;
    if (cancelButton) cancelButton.disabled = disabled;
    if (replanButton) replanButton.disabled = disabled;
    if (retryStopButton) {
      retryStopButton.hidden = !retryAvailable;
      retryStopButton.disabled = state.controlRequestInFlight || !retryAvailable;
      retryStopButton.className =
        defaultRetryKind === "REQUEST_STOP" ? "primary default-action" : "";
    }
    if (retryCancelButton) {
      retryCancelButton.hidden = !retryAvailable;
      retryCancelButton.disabled = state.controlRequestInFlight || !retryAvailable;
      retryCancelButton.className =
        defaultRetryKind === "CANCEL_RUN" ? "danger default-action" : "danger";
    }
    if (confirmEl) {
      if (state.pendingControl) {
        const spec = state.pendingControl.retry
          ? CONTROL_RETRY_SPECS[state.pendingControl.kind]
          : CONTROL_ACTION_SPECS[state.pendingControl.kind];
        confirmEl.hidden = false;
        if (confirmTextEl) {
          confirmTextEl.textContent = state.pendingControl.retry
            ? spec.confirm(task, state.pendingControl.runId, state.pendingControl.epoch, control)
            : spec.confirm(task, state.pendingControl.runId, state.pendingControl.epoch);
        }
        if (confirmButton) confirmButton.textContent = `Confirm ${spec.label}`;
        if (confirmCancelButton) confirmCancelButton.textContent = "Cancel";
      } else {
        confirmEl.hidden = true;
        if (confirmTextEl) confirmTextEl.textContent = "";
      }
    }
    if (hintEl) {
      let hint = controlHintText(task, control, {
        stopAllowed,
        replanAllowed,
        epoch,
        busy,
        retryContext,
        defaultRetryKind,
        steerBusy,
      });
      if (state.pendingControl) {
        const spec = state.pendingControl.retry
          ? CONTROL_RETRY_SPECS[state.pendingControl.kind]
          : CONTROL_ACTION_SPECS[state.pendingControl.kind];
        hint = `Confirmation required for ${spec.label}; no command has been sent yet. ${hint}`;
      }
      hintEl.textContent = hint;
    }
  }

  return { renderControlOutcome, renderTaskControl };
};
