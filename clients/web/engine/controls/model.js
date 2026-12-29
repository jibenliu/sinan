// Control state projection, epoch discovery, gating state and hint/state text.
// Classic defer script loaded before engine/controls.js; shares the mutable
// control state object created by the controls facade.
const createEngineControlModel = ({
  client, navigation, renderRunControls, specs, state,
}) => {
  const { api } = client;
  const { getCurrentTask } = navigation;
  const {
    CONTROL_STOP_PHASES,
    CONTROL_REPLAN_PHASES,
    CONTROL_ACTIVE_STATUSES,
    STEER_KIND,
    STEER_PHASES,
    HARD_CONTROL_KINDS,
    CONTROL_DEGRADED_STATUSES,
    CONTROL_RETRY_LABELS,
    controlKindLabel,
  } = specs;

  function runEpochFor(task) {
    if (!task || !task.currentRunId) return null;
    if (
      typeof task.currentRunEpoch === "string" &&
      task.currentRunEpoch.trim()
    ) {
      return task.currentRunEpoch.trim();
    }
    if (task.currentRunEpoch != null && String(task.currentRunEpoch).trim()) {
      return String(task.currentRunEpoch).trim();
    }
    for (const approval of task.approvals || []) {
      const facts = approval.boundFacts;
      if (
        facts &&
        facts.runId === task.currentRunId &&
        facts.epoch != null &&
        String(facts.epoch).trim()
      ) {
        return String(facts.epoch).trim();
      }
    }
    return state.controlEpochCache.get(`${task.taskId}:${task.currentRunId}`) || null;
  }

  function epochFromEvents(events, runId) {
    for (let index = events.length - 1; index >= 0; index -= 1) {
      const event = events[index];
      if (
        event &&
        event.runId === runId &&
        event.epoch != null &&
        String(event.epoch).trim()
      ) {
        return String(event.epoch).trim();
      }
    }
    return null;
  }

  async function loadControlContext(task) {
    if (!task || !task.currentRunId) return;
    if (!CONTROL_STOP_PHASES.has(task.phase)) return;
    if (runEpochFor(task)) return;
    const key = `${task.taskId}:${task.currentRunId}`;
    if (state.controlEpochCache.has(key)) return;
    try {
      const page = await api(
        `/v1/tasks/${encodeURIComponent(task.taskId)}/events?limit=100`
      );
      const epoch = epochFromEvents(page.items || [], task.currentRunId);
      if (epoch) state.controlEpochCache.set(key, epoch);
    } catch {
      // Epoch discovery is best-effort; controls stay disabled and
      // auto-refresh retries. The coordinator normally exposes currentRunEpoch.
    }
    if (getCurrentTask() && getCurrentTask().taskId === task.taskId) {
      renderRunControls(getCurrentTask());
    }
  }

  function trackedControlFallbackFor(task) {
    if (!task || !state.trackedControl || state.trackedControl.taskId !== task.taskId) {
      return null;
    }
    if (
      state.trackedControl.runId &&
      task.currentRunId &&
      state.trackedControl.runId !== task.currentRunId
    ) {
      return null;
    }
    const baselineId = state.trackedControl.baselineCommandId || null;
    const taskLatestId = task.latestControlCommand?.commandId || null;
    // The task projection still reflects the state before our 202: show the
    // queued command immediately instead of the previous command/control.
    if (
      taskLatestId === baselineId &&
      taskLatestId !== state.trackedControl.expected.commandId
    ) {
      const expected = state.trackedControl.expected;
      let status = expected.status || "PENDING";
      if (
        task.phase === "CANCELLED" &&
        (expected.kind === "REQUEST_STOP" || expected.kind === "CANCEL_RUN")
      ) {
        status = "APPLIED";
      }
      return { ...expected, status };
    }
    return null;
  }

  function latestHardControlFor(task) {
    if (!task) return null;
    let control = null;
    if (
      task.latestControlCommand &&
      typeof task.latestControlCommand === "object" &&
      task.latestControlCommand.kind !== STEER_KIND
    ) {
      control = task.latestControlCommand;
    }
    if (!control && task.latestHardControlCommand && typeof task.latestHardControlCommand === "object") {
      control = task.latestHardControlCommand;
    }
    if (!control && task.latestStopControlCommand && typeof task.latestStopControlCommand === "object") {
      control = task.latestStopControlCommand;
    }
    if (control) return control;
    const tracked = trackedControlFallbackFor(task);
    if (tracked && HARD_CONTROL_KINDS.has(tracked.kind)) return tracked;
    return null;
  }

  function latestSteerControlFor(task) {
    if (!task) return null;
    let control = null;
    if (task.latestSteerCommand && typeof task.latestSteerCommand === "object") {
      control = task.latestSteerCommand;
    } else if (
      task.latestSteerControlCommand &&
      typeof task.latestSteerControlCommand === "object"
    ) {
      control = task.latestSteerControlCommand;
    } else if (task.latestControlCommand?.kind === STEER_KIND) {
      control = task.latestControlCommand;
    }
    if (control) return control;
    const tracked = trackedControlFallbackFor(task);
    if (tracked && tracked.kind === STEER_KIND) return tracked;
    return null;
  }

  function controlCommandBusy(control) {
    if (control && CONTROL_ACTIVE_STATUSES.has(control.status)) return control;
    return null;
  }

  function retryableStoppingContext(task) {
    if (!task || task.phase !== "STOPPING") return null;
    if (!task.currentRunId) return null;
    const epoch = runEpochFor(task);
    if (!epoch) return null;
    const control = latestHardControlFor(task);
    if (controlCommandBusy(control)) return null;
    if (control && !CONTROL_DEGRADED_STATUSES.has(control.status)) return null;
    return { control: control || null, epoch };
  }

  function retryReason(kind, control) {
    const action = kind === "CANCEL_RUN" ? "cancel run" : "request stop";
    const status = control?.status ? ` after ${control.status}` : "";
    return `web client: retry ${action}${status}`;
  }

  function retryIdempotencyKey(task, kind, expectedRev, runId, epoch, control) {
    const attemptToken = control?.commandId || "none";
    return `ui-control-retry:${task.taskId}:${kind}:${expectedRev}:${runId}:${epoch}:${attemptToken}`;
  }

  function controlEffectivePhase(task, control) {
    const phase = task.phase || "UNKNOWN";
    if (
      control &&
      CONTROL_ACTIVE_STATUSES.has(control.status) &&
      control.expectedPhase
    ) {
      if (
        (control.kind === "REQUEST_STOP" || control.kind === "CANCEL_RUN") &&
        control.expectedPhase === "STOPPING" &&
        CONTROL_STOP_PHASES.has(phase)
      ) {
        return "STOPPING";
      }
      if (
        control.kind === "REQUEST_REPLAN" &&
        control.expectedPhase === "WAITING_DECISION" &&
        CONTROL_REPLAN_PHASES.has(phase)
      ) {
        return "WAITING_DECISION";
      }
    }
    return phase;
  }

  function controlReceiptDetails(control) {
    const receipt = control?.nativeReceipt;
    if (!receipt || typeof receipt !== "object") return "";
    const parts = [];
    if (typeof receipt.status === "string" && receipt.status) {
      parts.push(`receipt ${receipt.status}`);
    }
    if (typeof receipt.reason === "string" && receipt.reason.trim()) {
      parts.push(`reason: ${receipt.reason.trim()}`);
    }
    if (typeof receipt.nativeRef === "string" && receipt.nativeRef.trim()) {
      parts.push(`nativeRef: ${receipt.nativeRef.trim()}`);
    }
    return parts.join("; ");
  }


  function controlStateInfo(task, control) {
    const phase = controlEffectivePhase(task, control);
    const epoch = runEpochFor(task);
    const runLabel = task.currentRunId
      ? `run ${task.currentRunId}${
          epoch ? ` (epoch ${epoch})` : ""
        }`
      : "no active run";
    if (phase === "STOPPING") {
      if (
        control &&
        CONTROL_DEGRADED_STATUSES.has(control.status)
      ) {
        return {
          className: control.status === "REJECTED" ? "error" : "warning",
          text: `STOPPING — the node reported ${control.status}; stop is unconfirmed and the task is not cancelled. Retry stop/cancel is available below.`,
        };
      }
      if (retryableStoppingContext(task)) {
        return {
          className: "pending",
          text: "STOPPING — stop/cancel was requested; waiting for the node to confirm. The task is not cancelled yet. Retry stop/cancel is available below.",
        };
      }
      return {
        className: "pending",
        text: "STOPPING — stop/cancel was requested; waiting for the node to confirm. The task is not cancelled yet.",
      };
    }
    if (phase === "CANCELLED") {
      return {
        className: "success",
        text: "CANCELLED — the node confirmed cancellation; no further control actions are available.",
      };
    }
    if (phase === "BLOCKED") {
      return {
        className: "error",
        text: "BLOCKED — the task cannot proceed; control actions are unavailable.",
      };
    }
    if (phase === "FAILED") {
      return {
        className: "error",
        text: "FAILED — the task failed; control actions are unavailable.",
      };
    }
    if (phase === "DONE") {
      return {
        className: "success",
        text: "DONE — control actions are unavailable.",
      };
    }
    if (phase === "QUEUED") {
      return {
        className: "neutral",
        text: "QUEUED — no active run yet; stop/cancel/replan are unavailable.",
      };
    }
    if (
      control &&
      CONTROL_ACTIVE_STATUSES.has(control.status) &&
      control.kind === "REQUEST_REPLAN" &&
      control.expectedPhase === "WAITING_DECISION"
    ) {
      return {
        className: "pending",
        text: "WAITING_DECISION — replan command queued; waiting for the node to confirm. Pending approvals were superseded.",
      };
    }
    if (
      phase === "WAITING_DECISION" &&
      control &&
      control.kind === "REQUEST_REPLAN" &&
      control.status === "APPLIED"
    ) {
      return {
        className: "success",
        text: "WAITING_DECISION — replan command APPLIED; revise the goal (P3) to queue a new run.",
      };
    }
    if (
      phase === "WAITING_DECISION" &&
      control &&
      control.kind === "REQUEST_REPLAN" &&
      ["UNSUPPORTED", "REJECTED", "UNKNOWN", "EXPIRED"].includes(control.status)
    ) {
      return {
        className: control.status === "REJECTED" ? "error" : "warning",
        text: `WAITING_DECISION — replan ${control.status}; the task remains WAITING_DECISION. Revise the goal (P3) or retry Replan.`,
      };
    }
    if (CONTROL_STOP_PHASES.has(phase)) {
      return {
        className: "neutral",
        text: `${phase} — ${runLabel}; control requests are queued for the node and require confirmation.`,
      };
    }
    return {
      className: "neutral",
      text: `Phase ${phase} — no control actions are available.`,
    };
  }

  function controlHintText(
    task,
    control,
    {
      stopAllowed,
      replanAllowed,
      epoch,
      busy,
      retryContext,
      defaultRetryKind,
      steerBusy,
    }
  ) {
    if (state.controlRequestInFlight) return "Submitting control command...";
    const parts = [];
    if (task.phase === "STOPPING") {
      if (retryContext) {
        if (retryContext.control) {
          const degraded = retryContext.control;
          const defaultLabel = defaultRetryKind
            ? CONTROL_RETRY_LABELS[defaultRetryKind]
            : null;
          parts.push(
            `The latest control command ${degraded.commandId} (${controlKindLabel(
              degraded.kind
            )} ${degraded.status}) was not confirmed.${
              defaultLabel
                ? ` Default retry: ${defaultLabel} (matching the latest degraded ${controlKindLabel(
                    degraded.kind
                  )} command).`
                : " Choose Retry stop or Retry cancel."
            }`
          );
        } else {
          parts.push(
            "Stop/cancel is not confirmed and no latest control command details are available; choose Retry stop or Retry cancel."
          );
        }
        parts.push(
          "A retry queues a new P4 stop/cancel command for the same run and epoch, keeps the task in STOPPING, and is not cancelled until the node returns an APPLIED control receipt. A non-native node may report UNSUPPORTED again."
        );
        parts.push(
          "Retry does not extend the node lease; if the lease has expired the node claim fails with LEASE_EXPIRED and there is no automatic retry."
        );
        parts.push(
          "HTTP 202 only queues the command; stop/cancel never cancel immediately."
        );
        return parts.join(" ");
      }
      if (busy) {
        parts.push(
          `Waiting for the node to confirm control command ${busy.commandId} (${controlKindLabel(
            busy.kind
          )} ${busy.status}). Retry is disabled until the control ends in a degraded terminal receipt; HTTP 202 is not cancellation.`
        );
      } else {
        parts.push(
          "STOPPING — no retry is available while the latest control command is not in a degraded terminal state or the run epoch is unavailable."
        );
      }
      return parts.join(" ");
    }
    if (!stopAllowed && !replanAllowed) {
      if (task.phase === "CANCELLED") {
        parts.push("The task is cancelled; no control actions are available.");
      } else if (task.phase === "BLOCKED") {
        parts.push("The task is blocked; no control actions are available.");
      } else {
        parts.push(`No task-control actions are available in phase ${task.phase}.`);
      }
      return parts.join(" ");
    }
    if (busy) {
      parts.push(
        `Control command ${busy.commandId} (${controlKindLabel(
          busy.kind
        )} ${busy.status}) is already in progress; waiting for the node receipt before another control can be sent.${
          STEER_PHASES.has(task.phase)
            ? " Steer is disabled while this control is in flight."
            : ""
        }`
      );
    }
    if (steerBusy && !busy) {
      parts.push(
        `Steer command ${steerBusy.commandId} (${steerBusy.status}) is awaiting node delivery; Request stop / Cancel run remain available independently.`
      );
    }
    if (!epoch) {
      parts.push(
        "Run epoch is not available yet; auto-refresh will enable controls when it is known."
      );
    }
    if (!busy && epoch) {
      if (stopAllowed) {
        parts.push(
          "Request stop asks the node to stop the current turn; Cancel run requests cancellation of the active run. Both queue a command, move the task to STOPPING, and are confirmed only by a node APPLIED receipt (CANCELLED); an UNSUPPORTED/rejected receipt leaves it STOPPING."
        );
      }
      if (replanAllowed) {
        parts.push(
          "Replan keeps the task in WAITING_DECISION and supersedes pending approvals; revise the goal (P3) afterwards to queue a new run."
        );
      }
    }
    parts.push("HTTP 202 only queues the command; stop/cancel never cancel immediately.");
    return parts.join(" ");
  }

  function syncTrackedControls(task) {
    if (state.trackedControl && state.trackedControl.taskId !== task.taskId) {
      state.trackedControl = null;
    }
    if (state.retryQueued && state.retryQueued.taskId !== task.taskId) {
      state.retryQueued = null;
    }
  }

  function trackControl(control) {
    state.trackedControl = control;
  }

  function isControlInFlight() {
    return state.controlRequestInFlight;
  }

  return {
    runEpochFor,
    controlReceiptDetails,
    latestSteerControlFor,
    latestHardControlFor,
    controlCommandBusy,
    isControlInFlight,
    trackControl,
    trackedControlFallbackFor,
    syncTrackedControls,
    loadControlContext,
    controlStateInfo,
    controlHintText,
    retryableStoppingContext,
    retryReason,
    retryIdempotencyKey,
    controlEffectivePhase,
  };
};
