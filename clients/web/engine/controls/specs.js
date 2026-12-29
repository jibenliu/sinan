// Pure control constants, action/retry specs and labels shared by the engine
// controls modules. Classic defer script loaded before engine/controls.js.
const createEngineControlSpecs = () => {
  const CONTROL_STOP_PHASES = new Set([
    "PREPARING",
    "RUNNING",
    "HOLDING",
    "WAITING_DECISION",
    "CORRECTING",
    "VERIFYING",
    "AWAITING_ACCEPTANCE",
  ]);
  const CONTROL_REPLAN_PHASES = new Set(["HOLDING", "WAITING_DECISION"]);
  const CONTROL_VISIBLE_PHASES = new Set([
    ...CONTROL_STOP_PHASES,
    "STOPPING",
    "CANCELLED",
    "BLOCKED",
  ]);
  const CONTROL_ACTIVE_STATUSES = new Set([
    "PENDING",
    "DELIVERED",
    "ACCEPTED",
  ]);
  const STEER_KIND = "STEER_RUN";
  const STEER_PHASES = new Set(["PREPARING", "CORRECTING", "RUNNING"]);
  const HARD_CONTROL_KINDS = new Set([
    "REQUEST_STOP",
    "CANCEL_RUN",
    "REQUEST_REPLAN",
  ]);
  const CONTROL_DEGRADED_STATUSES = new Set([
    "UNSUPPORTED",
    "REJECTED",
    "UNKNOWN",
    "EXPIRED",
  ]);
  const CONTROL_KIND_LABELS = {
    REQUEST_STOP: "Request stop",
    CANCEL_RUN: "Cancel run",
    REQUEST_REPLAN: "Replan",
    STEER_RUN: "Steer active turn",
  };
  const CONTROL_RETRY_LABELS = {
    REQUEST_STOP: "Retry stop",
    CANCEL_RUN: "Retry cancel",
  };
  const CONTROL_ACTION_SPECS = {
    REQUEST_STOP: {
      label: "Request stop",
      reason: "web client: request stop",
      confirm: (task, runId, epoch) =>
        `Request stop for task ${task.taskId}?\n\n` +
        `The task moves to STOPPING and the node is asked to stop the current turn ` +
        `(run ${runId}, epoch ${epoch}). Cancellation is NOT confirmed yet: the task ` +
        "becomes CANCELLED only after the node returns an APPLIED control receipt. " +
        "If the node/harness lacks native cancellation it reports UNSUPPORTED and the " +
        "task remains STOPPING.\n\nSubmit Request stop?",
    },
    CANCEL_RUN: {
      label: "Cancel run",
      reason: "web client: cancel run",
      confirm: (task, runId, epoch) =>
        `Cancel run for task ${task.taskId}?\n\n` +
        `This requests cancellation of the active run (run ${runId}, epoch ${epoch}). ` +
        "The task moves to STOPPING and is NOT cancelled immediately: CANCELLED is shown " +
        "only after the node confirms with an APPLIED control receipt. If native " +
        "cancellation is unavailable the node reports UNSUPPORTED and the task remains " +
        "STOPPING.\n\nSubmit Cancel run?",
    },
    REQUEST_REPLAN: {
      label: "Replan",
      reason: "web client: replan",
      confirm: (task, runId, epoch) =>
        `Request replan for task ${task.taskId}?\n\n` +
        `The task stays in WAITING_DECISION (run ${runId}, epoch ${epoch}), pending ` +
        "approvals are superseded, and the node is asked to process a replan command. " +
        "Revise the goal (P3) afterwards to queue a new run.\n\nSubmit Replan?",
    },
  };
  const CONTROL_RETRY_SPECS = {
    REQUEST_STOP: {
      label: "Retry stop",
      confirm: (task, runId, epoch, control) =>
        `Retry stop for task ${task.taskId}?\n\n` +
        retryControlSummary(control) +
        `A new P4 Request stop command will be queued for run ${runId} (epoch ${epoch}); ` +
        "the task stays STOPPING and is NOT cancelled immediately. CANCELLED appears only " +
        "after the node confirms with an APPLIED control receipt. If the node/harness still " +
        "lacks native cancellation it may report UNSUPPORTED again.\n\nSubmit Retry stop?",
    },
    CANCEL_RUN: {
      label: "Retry cancel",
      confirm: (task, runId, epoch, control) =>
        `Retry cancel for task ${task.taskId}?\n\n` +
        retryControlSummary(control) +
        `A new P4 Cancel run command will be queued for run ${runId} (epoch ${epoch}); ` +
        "the task stays STOPPING and is NOT cancelled immediately. CANCELLED appears only " +
        "after the node confirms with an APPLIED control receipt. If the node/harness still " +
        "lacks native cancellation it may report UNSUPPORTED again.\n\nSubmit Retry cancel?",
    },
  };

  function controlKindLabel(kind) {
    return CONTROL_KIND_LABELS[kind] || kind || "Control";
  }

  function retryControlSummary(control) {
    if (!control) {
      return "No latest control command details are exposed by the task projection. ";
    }
    const kindLabel = controlKindLabel(control.kind);
    return `Latest control command ${control.commandId} (${kindLabel}) is ${
      control.status || "UNKNOWN"
    }. `;
  }

  return {
    CONTROL_STOP_PHASES,
    CONTROL_REPLAN_PHASES,
    CONTROL_VISIBLE_PHASES,
    CONTROL_ACTIVE_STATUSES,
    STEER_KIND,
    STEER_PHASES,
    HARD_CONTROL_KINDS,
    CONTROL_DEGRADED_STATUSES,
    CONTROL_KIND_LABELS,
    CONTROL_RETRY_LABELS,
    CONTROL_ACTION_SPECS,
    CONTROL_RETRY_SPECS,
    controlKindLabel,
  };
};
