// Track soft guidance attempts and reconcile their receipts with run controls.
const createEngineSteer = ({ common, controls, preview, navigation, notices, client, tasks }) => {
  const { $, hashText, log } = common;
  const {
    runEpochFor, controlReceiptDetails, STEER_PHASES, latestSteerControlFor,
    latestHardControlFor, controlCommandBusy, isControlInFlight, controlKindLabel,
    STEER_KIND, renderTaskControl, trackControl,
  } = controls;
  const { truncatePreviewField } = preview;
  const { getCurrentTask, loadTask } = navigation;
  const { clearTaskNotice, showTaskNotice } = notices;
  const { api } = client;
  const { loadTasks } = tasks;

  const STEER_MAX_LENGTH = 4000;
  const STEER_REASON = "web client: steer active turn";
  const STEER_NOTE =
    "Soft guidance for the active turn only. Steer cannot expand permissions or override the goal, hard guard, P0 or deny rules; the node may reject a stale or unsupported steer (F10: steers arriving after the turn ended or changed are rejected). Delivery is shown only after an APPLIED control receipt — a queued 202 is not delivery.";
  let steerRequestInFlight = false;
  let steerAttempt = null;
  let steerAttemptSerial = 0;

  function steerInstructionValue() {
    const input = $("steerInstruction");
    return input ? input.value : "";
  }

  function updateSteerCharCount() {
    const count = $("steerCharCount");
    if (!count) return;
    count.textContent = `${steerInstructionValue().length} / ${STEER_MAX_LENGTH}`;
  }

  function setSteerError(message, kind = "error") {
    const alertEl = $("steerAlert");
    if (!alertEl) return;
    alertEl.hidden = false;
    alertEl.className = `alert ${kind === "validation" ? "warning" : "error"}`;
    alertEl.textContent = message;
    alertEl.dataset.kind = kind;
  }

  function clearSteerError() {
    const alertEl = $("steerAlert");
    if (!alertEl) return;
    alertEl.hidden = true;
    alertEl.className = "alert error";
    alertEl.textContent = "";
    alertEl.dataset.kind = "";
  }

  function validateSteerInstruction(raw) {
    const instruction = String(raw || "").trim();
    if (!instruction) {
      return {
        instruction,
        error:
          "Enter a non-empty steer instruction; whitespace-only instructions are not sent.",
      };
    }
    if (instruction.includes("\u0000")) {
      return {
        instruction,
        error: "Steer instruction must not contain NUL characters.",
      };
    }
    if (instruction.length > STEER_MAX_LENGTH) {
      return {
        instruction,
        error: `Steer instruction is too long: ${instruction.length} characters after trimming (max ${STEER_MAX_LENGTH}).`,
      };
    }
    return { instruction, error: "" };
  }

  function prepareSteerAttempt(task, instruction) {
    const epoch = runEpochFor(task);
    const signature = [
      task.taskId,
      task.rev,
      task.currentRunId,
      epoch,
      instruction,
    ].join("|");
    if (
      steerAttempt &&
      steerAttempt.signature === signature &&
      !steerAttempt.accepted
    ) {
      return steerAttempt;
    }
    steerAttemptSerial += 1;
    const serial = steerAttemptSerial;
    steerAttempt = {
      signature,
      serial,
      accepted: false,
      taskId: task.taskId,
      instruction,
      key: `ui-steer:${task.taskId}:${String(task.rev || "")}:${task.currentRunId}:${epoch}:${instruction.length}:${hashText(instruction)}:${serial}`,
    };
    return steerAttempt;
  }

  function steerReceiptDetail(control) {
    const detail = controlReceiptDetails(control);
    if (detail) return ` (${detail})`;
    const reason =
      typeof control?.reason === "string" && control.reason.trim()
        ? control.reason.trim()
        : "";
    return reason ? ` (reason: ${reason})` : "";
  }

  function steerOutcomeInfo(control) {
    const status = control?.status || "UNKNOWN";
    const commandId = control?.commandId || "unknown";
    const detail = steerReceiptDetail(control);
    let className = "warning";
    let message;
    if (status === "PENDING") {
      message = `Steer queued — command ${commandId} is PENDING; awaiting node delivery. It is NOT delivered yet.`;
      className = "pending";
    } else if (status === "DELIVERED" || status === "ACCEPTED") {
      message = `Steer command ${commandId} is ${status} — awaiting node receipt; delivery is not confirmed yet.`;
      className = "pending";
    } else if (status === "APPLIED") {
      message = `Steer delivered — command ${commandId} APPLIED${detail}. The node delivered the soft instruction to the active turn; this is not goal approval or execution proof.`;
      className = "success";
    } else if (status === "REJECTED") {
      message = `Steer rejected — command ${commandId} REJECTED${detail}. The instruction was not applied to the active turn (stale/ended/changed turn or F10 guard).`;
      className = "error";
    } else if (status === "UNSUPPORTED") {
      message = `Steer unsupported — command ${commandId} UNSUPPORTED${detail}. This node/harness does not support native active-turn steering; no instruction was delivered.`;
      className = "warning";
    } else if (status === "UNKNOWN") {
      message = `Steer outcome unknown — command ${commandId} UNKNOWN${detail}; delivery is not confirmed.`;
      className = "warning";
    } else if (status === "EXPIRED") {
      message = `Steer expired — command ${commandId} EXPIRED${detail}; delivery is not confirmed.`;
      className = "warning";
    } else {
      message = `Steer command ${commandId}: ${status}${detail}.`;
    }
    if (typeof control?.createdAt === "string" && control.createdAt) {
      message = `${message} Queued at ${control.createdAt}.`;
    }
    return { message, className, status, commandId };
  }

  function renderSteer(task) {
    const card = $("steerCard");
    if (!card) return;
    const noteEl = $("steerNote");
    const inputArea = $("steerInputArea");
    const input = $("steerInstruction");
    const sendButton = $("sendSteerButton");
    const clearButton = $("clearSteerButton");
    const alertEl = $("steerAlert");
    const stateEl = $("steerState");
    const outcomeEl = $("steerOutcome");
    const instructionEl = $("steerLatestInstruction");
    if (!task) {
      card.hidden = true;
      if (inputArea) inputArea.hidden = true;
      if (input) input.disabled = true;
      if (sendButton) sendButton.disabled = true;
      if (clearButton) clearButton.disabled = true;
      if (stateEl) stateEl.hidden = true;
      if (outcomeEl) outcomeEl.hidden = true;
      if (instructionEl) instructionEl.hidden = true;
      if (alertEl) alertEl.hidden = true;
      return;
    }
    const phase = task.phase || "UNKNOWN";
    const activePhase = STEER_PHASES.has(phase);
    const epoch = runEpochFor(task);
    const hasRun = Boolean(task.currentRunId) && Boolean(epoch);
    const steerControl = latestSteerControlFor(task);
    const hardControl = latestHardControlFor(task);
    const hardBusy = controlCommandBusy(hardControl);
    const steerBusy = controlCommandBusy(steerControl);
    const visible = Boolean(steerControl) || activePhase;
    card.hidden = !visible;
    if (!visible) {
      if (inputArea) inputArea.hidden = true;
      if (input) input.disabled = true;
      if (sendButton) sendButton.disabled = true;
      if (clearButton) clearButton.disabled = true;
      if (stateEl) stateEl.hidden = true;
      if (outcomeEl) outcomeEl.hidden = true;
      if (instructionEl) instructionEl.hidden = true;
      if (alertEl) alertEl.hidden = true;
      return;
    }
    if (noteEl) noteEl.textContent = STEER_NOTE;
    if (inputArea) inputArea.hidden = !activePhase;
    const inputAvailable =
      activePhase &&
      hasRun &&
      !hardBusy &&
      !steerBusy &&
      !steerRequestInFlight &&
      !isControlInFlight();
    if (input) input.disabled = !inputAvailable;
    if (sendButton) sendButton.disabled = !inputAvailable;
    if (clearButton) {
      clearButton.disabled =
        !activePhase || steerRequestInFlight || isControlInFlight();
    }
    updateSteerCharCount();

    let stateText;
    let stateClass = "neutral";
    if (!activePhase) {
      stateText = `Task is ${phase}; steer is only available during PREPARING, CORRECTING or RUNNING. Showing the latest steer outcome.`;
    } else if (!hasRun) {
      stateText =
        "Steer unavailable: current run or epoch is not known yet; auto-refresh will enable it when available.";
      stateClass = "warning";
    } else if (steerBusy) {
      stateText = `Steer command ${steerBusy.commandId} is ${steerBusy.status} — awaiting node confirmation; steer input is disabled until a terminal steer receipt.${
        hardBusy ? "" : " Request stop / Cancel run remain available."
      }`;
      stateClass = "pending";
    } else if (isControlInFlight()) {
      stateText =
        "Steer is disabled while a task control request is in flight.";
      stateClass = "pending";
    } else if (hardBusy) {
      stateText = `Steer is disabled while ${controlKindLabel(
        hardBusy.kind
      )} command ${hardBusy.commandId} (${hardBusy.status}) is in flight.`;
      stateClass = "pending";
    } else {
      stateText = `Active turn (${phase}) — steer is available as soft guidance. Request stop / Cancel run remain available independently.`;
    }
    if (stateEl) {
      stateEl.hidden = false;
      stateEl.className = `callout ${stateClass}`;
      stateEl.textContent = stateText;
    }

    if (outcomeEl) {
      if (steerControl) {
        const outcome = steerOutcomeInfo(steerControl);
        outcomeEl.hidden = false;
        outcomeEl.className = `alert ${outcome.className}`;
        outcomeEl.textContent = outcome.message;
        outcomeEl.dataset.commandId = outcome.commandId;
        outcomeEl.dataset.status = outcome.status;
        outcomeEl.dataset.kind = STEER_KIND;
        outcomeEl.dataset.taskPhase = phase;
      } else {
        outcomeEl.hidden = true;
        outcomeEl.className = "alert";
        outcomeEl.textContent = "";
        outcomeEl.dataset.commandId = "";
        outcomeEl.dataset.status = "";
        outcomeEl.dataset.kind = "";
        outcomeEl.dataset.taskPhase = "";
      }
    }
    if (instructionEl) {
      const rawInstruction =
        steerControl && typeof steerControl.instruction === "string"
          ? steerControl.instruction
          : "";
      if (rawInstruction) {
        const bounded = truncatePreviewField(rawInstruction, 1000);
        const boundNote =
          rawInstruction.length > 1000
            ? ` (${rawInstruction.length} characters total; display bounded)`
            : "";
        instructionEl.hidden = false;
        instructionEl.textContent = `Latest steer instruction: ${bounded}${boundNote}`;
        instructionEl.dataset.instructionLength = String(rawInstruction.length);
      } else {
        instructionEl.hidden = true;
        instructionEl.textContent = "";
        instructionEl.dataset.instructionLength = "";
      }
    }
  }

  function onSteerInput() {
    updateSteerCharCount();
    const alertEl = $("steerAlert");
    if (alertEl && alertEl.dataset.kind === "validation") {
      clearSteerError();
    }
  }

  function clearSteerForm({ logClear = false } = {}) {
    const input = $("steerInstruction");
    if (input) input.value = "";
    steerAttempt = null;
    updateSteerCharCount();
    clearSteerError();
    if (logClear) log("Cleared steer instruction.");
    if (getCurrentTask()) renderSteer(getCurrentTask());
  }

  async function sendSteer() {
    if (steerRequestInFlight) return;
    if (!getCurrentTask()) {
      setSteerError("Load a task before sending a steer instruction.");
      return;
    }
    const task = getCurrentTask();
    const taskId = task.taskId;
    if (isControlInFlight()) {
      setSteerError(
        "Steer is disabled while a task control request is in flight."
      );
      renderSteer(task);
      return;
    }
    const { instruction, error: validationError } = validateSteerInstruction(
      steerInstructionValue()
    );
    if (validationError) {
      setSteerError(validationError, "validation");
      renderSteer(task);
      return;
    }
    const runId = task.currentRunId;
    const epoch = runEpochFor(task);
    const activePhase = STEER_PHASES.has(task.phase);
    const hardControl = latestHardControlFor(task);
    const hardBusy = controlCommandBusy(hardControl);
    const steerControl = latestSteerControlFor(task);
    const steerBusy = controlCommandBusy(steerControl);
    if (!activePhase || !runId || !epoch) {
      setSteerError(
        "Steer is only available while the task is PREPARING, CORRECTING or RUNNING with a known run and epoch. Refresh the task and retry."
      );
      renderSteer(task);
      return;
    }
    if (hardBusy) {
      setSteerError(
        `Steer is disabled while ${controlKindLabel(
          hardBusy.kind
        )} command ${hardBusy.commandId} is ${hardBusy.status}.`
      );
      renderSteer(task);
      return;
    }
    if (steerBusy) {
      setSteerError(
        `Steer command ${steerBusy.commandId} is already ${steerBusy.status}; wait for its terminal receipt before sending another steer.`
      );
      renderSteer(task);
      return;
    }
    const attempt = prepareSteerAttempt(task, instruction);
    const baselineCommandId = task.latestControlCommand?.commandId || null;
    steerRequestInFlight = true;
    clearTaskNotice();
    clearSteerError();
    renderSteer(task);
    renderTaskControl(task);
    try {
      const result = await api(
        `/v1/tasks/${encodeURIComponent(taskId)}/commands`,
        {
          method: "POST",
          body: {
            expectedTaskRev: String(task.rev || ""),
            runId,
            epoch,
            kind: STEER_KIND,
            instruction,
            reason: STEER_REASON,
          },
          idempotencyKey: attempt.key,
        }
      );
      if (!getCurrentTask() || getCurrentTask().taskId !== taskId) return;
      attempt.accepted = true;
      trackControl({
        taskId,
        runId,
        epoch,
        baselineCommandId,
        expected: {
          commandId: result.commandId,
          kind: STEER_KIND,
          status: result.status || "PENDING",
          runId,
          epoch,
          expectedPhase: result.phase || task.phase,
          targetNodeId: null,
          claimedBy: null,
          nativeReceipt: null,
          createdAt: null,
          updatedAt: null,
          instruction,
        },
      });
      const input = $("steerInstruction");
      if (input) input.value = "";
      updateSteerCharCount();
      log(
        `Steer queued: command ${result.commandId} (${
          result.status || "PENDING"
        }); awaiting node delivery — not delivered yet.`
      );
      renderSteer(getCurrentTask());
      renderTaskControl(getCurrentTask());
      await loadTask({ silent: true });
      await loadTasks({ silent: true });
    } catch (error) {
      if (!getCurrentTask() || getCurrentTask().taskId !== taskId) return;
      const code = error.code || "";
      let message;
      if (code === "STEER_IN_PROGRESS") {
        message =
          "Steer not sent (STEER_IN_PROGRESS): another steer command is already in flight for this run. The task has been refreshed; wait for its terminal receipt.";
      } else if (code === "CONTROL_IN_PROGRESS") {
        message =
          "Steer not sent (CONTROL_IN_PROGRESS): another control command is already in flight. The task has been refreshed; wait for its terminal receipt.";
      } else if (code === "INVALID_TASK_STATE") {
        message =
          "Steer is not allowed in the current task state (INVALID_TASK_STATE). Steer is only available in PREPARING, CORRECTING or RUNNING. The task has been refreshed.";
      } else if (code === "REV_CONFLICT") {
        message =
          "Conflict (REV_CONFLICT): the task revision changed. The task has been refreshed; review the instruction/state and retry.";
      } else if (code === "RUN_CONFLICT") {
        message =
          "Steer failed: runId does not match the current run (RUN_CONFLICT). The task has been refreshed; retry.";
      } else if (code === "EPOCH_STALE") {
        message =
          "Steer failed: the run epoch is stale (EPOCH_STALE). The task has been refreshed; retry.";
      } else if (code === "KEY_REUSED") {
        steerAttempt = null;
        message =
          "Conflict (KEY_REUSED): the steer idempotency key was reused with a different payload. The task has been refreshed; retry.";
      } else if (code === "FORBIDDEN") {
        message = `Not authorized to steer this task (FORBIDDEN): ${error.message}`;
      } else if (code === "NO_ACTIVE_RUN") {
        message =
          "Steer failed: the task has no active run (NO_ACTIVE_RUN). The task has been refreshed.";
      } else {
        message = `Steer failed: ${error.message}`;
      }
      setSteerError(message);
      showTaskNotice("error", message);
      log(`Steer failed: ${message}`);
      // A definitive 4xx response concludes this attempt; a transient/network
      // failure keeps the key so the same attempt can replay safely.
      if (error.status) steerAttempt = null;
      if (
        [
          "STEER_IN_PROGRESS",
          "CONTROL_IN_PROGRESS",
          "INVALID_TASK_STATE",
          "REV_CONFLICT",
          "RUN_CONFLICT",
          "EPOCH_STALE",
          "KEY_REUSED",
          "NO_ACTIVE_RUN",
        ].includes(code)
      ) {
        await loadTask({ silent: true });
        await loadTasks({ silent: true });
      }
    } finally {
      steerRequestInFlight = false;
      if (getCurrentTask()) {
        renderSteer(getCurrentTask());
        renderTaskControl(getCurrentTask());
      }
    }
  }

  function resetSteerForTask() {
    steerAttempt = null;
    steerRequestInFlight = false;
    const steerInput = $("steerInstruction");
    if (steerInput) steerInput.value = "";
    updateSteerCharCount();
    clearSteerError();
  }

  return { resetSteerForTask, sendSteer, clearSteerForm, onSteerInput, renderSteer };
};
