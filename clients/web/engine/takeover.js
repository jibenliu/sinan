// Own node discovery, takeover attempts, confirmation and command receipts.
const createEngineTakeover = ({
  controls, common, navigation, client, preview, handoff, notices, tasks,
}) => {
  const {
    trackedControlFallbackFor, runEpochFor, controlCommandBusy, isControlInFlight,
    controlKindLabel, renderTaskControl,
  } = controls;
  const { $, isPlainObject, hashText, log } = common;
  const { getCurrentTask, loadTask } = navigation;
  const { api } = client;
  const { truncatePreviewField } = preview;
  const { boundHandoffText } = handoff;
  const { clearTaskNotice, showTaskNotice } = notices;
  const { loadTasks } = tasks;

  const panel = {
    trackedTakeover: null,
    confirmOpen: false,
    pending: null,
    targetChoice: "",
    nodes: {
      projectId: null,
      nodes: [],
      loading: false,
      error: null,
      loadedAt: 0,
    },
    inFlight: false,
  };

  const TAKEOVER_PHASES = new Set([
    "HOLDING",
    "WAITING_DECISION",
    "AWAITING_ACCEPTANCE",
  ]);
  const TAKEOVER_MAX_REASON = 1000;
  const TAKEOVER_PROGRESS_STATES = new Set([
    "EXPORT_PENDING",
    "READY",
    "CLAIMED",
    "FAILED",
  ]);
  let takeoverAttempt = null;
  let takeoverAttemptSerial = 0;
  let takeoverNodeLoadSeq = 0;
  let takeoverNodesPromise = null;

  const { renderTakeover } = createLegacyTakeoverView({
    common,
    controls,
    takeover: {
      panel, takeoverAvailability, takeoverProject, takeoverSourceNodeId,
      normalizeTakeoverProgress, trackedTakeoverProgress,
    },
  });

  function latestAnyControlFor(task) {
    if (!task) return null;
    if (
      task.latestControlCommand &&
      typeof task.latestControlCommand === "object"
    ) {
      return task.latestControlCommand;
    }
    return trackedControlFallbackFor(task);
  }

  function takeoverSourceNodeId(task) {
    if (!task) return "";
    if (
      typeof task.currentRunNodeId === "string" &&
      task.currentRunNodeId
    ) {
      return task.currentRunNodeId;
    }
    if (
      !task.currentRunId &&
      task.latestTakeover &&
      typeof task.latestTakeover === "object" &&
      typeof task.latestTakeover.sourceNodeId === "string" &&
      task.latestTakeover.sourceNodeId
    ) {
      return task.latestTakeover.sourceNodeId;
    }
    return "";
  }

  function takeoverProject(task) {
    return (
      (task && typeof task.projectId === "string" && task.projectId) ||
      $("projectId")?.value?.trim() ||
      "P9"
    );
  }

  async function loadTakeoverNodes(task, { force = false } = {}) {
    if (!task || !TAKEOVER_PHASES.has(task.phase)) return;
    const project = takeoverProject(task);
    if (
      panel.nodes.loading &&
      panel.nodes.projectId === project &&
      takeoverNodesPromise &&
      !force
    ) {
      return takeoverNodesPromise;
    }
    if (force && panel.nodes.loading && takeoverNodesPromise) {
      await takeoverNodesPromise;
    }
    const seq = ++takeoverNodeLoadSeq;
    panel.nodes = {
      ...panel.nodes,
      projectId: project,
      loading: true,
      error: null,
    };
    if (getCurrentTask() && getCurrentTask().taskId === task.taskId) {
      renderTakeover(getCurrentTask());
    }
    const promise = (async () => {
      try {
        const result = await api(
          `/v1/projects/${encodeURIComponent(project)}/nodes`
        );
        if (seq !== takeoverNodeLoadSeq) return;
        const raw = Array.isArray(result?.nodes) ? result.nodes : [];
        const seen = new Set();
        const nodes = [];
        for (const item of raw) {
          if (!isPlainObject(item)) continue;
          const rawId =
            typeof item.nodeId === "string" ? item.nodeId.trim() : "";
          if (!rawId || seen.has(rawId)) continue;
          seen.add(rawId);
          nodes.push({
            nodeId: truncatePreviewField(rawId, 128),
            capabilityRef:
              typeof item.capabilityRef === "string"
                ? truncatePreviewField(item.capabilityRef, 128)
                : "",
            lastSeen:
              typeof item.lastSeen === "string" && item.lastSeen
                ? truncatePreviewField(item.lastSeen, 64)
                : "—",
            online:
              item.online === true ? true : item.online === false ? false : null,
          });
        }
        panel.nodes = {
          projectId: project,
          nodes,
          loading: false,
          error: null,
          loadedAt: Date.now(),
        };
      } catch (error) {
        if (seq !== takeoverNodeLoadSeq) return;
        panel.nodes = {
          projectId: project,
          nodes: [],
          loading: false,
          error: error.message || "request failed",
          loadedAt: Date.now(),
        };
      } finally {
        if (seq === takeoverNodeLoadSeq) {
          panel.nodes.loading = false;
          if (getCurrentTask()) renderTakeover(getCurrentTask());
        }
      }
    })();
    takeoverNodesPromise = promise;
    await promise;
    if (takeoverNodesPromise === promise) takeoverNodesPromise = null;
  }

  function normalizeTakeoverProgress(raw) {
    if (!isPlainObject(raw)) {
      return {
        status: "malformed",
        reason: "takeover progress is not an object",
      };
    }
    const warnings = [];
    let cut = false;
    let missing = 0;
    const text = (value, max = 512) => {
      const bounded = boundHandoffText(value, max);
      if (bounded.cut) cut = true;
      return bounded.text;
    };
    const required = (value, max = 512) => {
      if (value === null || value === undefined || value === "") missing += 1;
      return text(value, max);
    };
    const stateRaw = typeof raw.state === "string" ? raw.state.trim() : "";
    if (!stateRaw) missing += 1;
    const state = stateRaw || "UNKNOWN";
    const stateKnown = TAKEOVER_PROGRESS_STATES.has(state);
    if (stateRaw && !stateKnown) {
      warnings.push(
        `Unknown takeover state "${truncatePreviewField(
          stateRaw,
          64
        )}"; showing progress best-effort without assuming completion.`
      );
    }
    let bundleSize = null;
    if (
      typeof raw.bundleSize === "number" &&
      Number.isFinite(raw.bundleSize) &&
      raw.bundleSize >= 0
    ) {
      bundleSize = Math.floor(raw.bundleSize);
    } else if (raw.bundleSize !== null && raw.bundleSize !== undefined) {
      warnings.push("bundleSize was not a non-negative number and was omitted.");
    }
    const preview = {
      takeoverId: required(raw.takeoverId, 128),
      taskId: text(raw.taskId, 128),
      state,
      stateKnown,
      fromRunId: text(raw.fromRunId, 128),
      fromEpoch: text(raw.fromEpoch, 32),
      fromGoalVersion: text(raw.fromGoalVersion, 32),
      sourceNodeId: required(raw.sourceNodeId, 128),
      targetNodeId: required(raw.targetNodeId, 128),
      exportCommandId: text(raw.exportCommandId, 128),
      startCommandId: text(raw.startCommandId, 128),
      toRunId: text(raw.toRunId, 128),
      bundleDigest: text(raw.bundleDigest, 128),
      bundleSize,
      bundleSizeText: bundleSize === null ? "—" : `${bundleSize} bytes`,
      error: text(raw.error, 512),
      reason: text(raw.reason, 512),
      createdAt: required(raw.createdAt, 64),
      updatedAt: text(raw.updatedAt, 64),
    };
    if (cut) {
      warnings.push("Long takeover text fields were truncated for display.");
    }
    if (missing) {
      warnings.push(
        `${missing} takeover field(s) were missing or malformed and displayed as —.`
      );
    }
    return { status: "ok", preview, warnings };
  }

  function trackedTakeoverProgress(tracked) {
    return {
      takeoverId: tracked.takeoverId || "—",
      taskId: tracked.taskId || "—",
      state: tracked.state || "EXPORT_PENDING",
      stateKnown: true,
      fromRunId: tracked.fromRunId || "—",
      fromEpoch: tracked.fromEpoch || "—",
      fromGoalVersion: tracked.goalVersion || "—",
      sourceNodeId: tracked.sourceNodeId || "—",
      targetNodeId: tracked.targetNodeId || "—",
      exportCommandId: tracked.exportCommandId || tracked.commandId || "—",
      startCommandId: "—",
      toRunId: "—",
      bundleDigest: "—",
      bundleSize: null,
      bundleSizeText: "—",
      error: "—",
      reason: tracked.reason || "—",
      createdAt: tracked.createdAt || "—",
      updatedAt: "—",
    };
  }

  function takeoverAvailability(task) {
    const safePhase = Boolean(task && TAKEOVER_PHASES.has(task.phase));
    const epoch = task ? runEpochFor(task) : null;
    const hasRun = Boolean(task && task.currentRunId && epoch);
    const anyControl = latestAnyControlFor(task);
    const anyBusy = controlCommandBusy(anyControl);
    const controlRequestBusy = Boolean(isControlInFlight());
    const trackedPending = Boolean(
      task && panel.trackedTakeover && panel.trackedTakeover.taskId === task.taskId
    );
    const latestRaw =
      task && task.latestTakeover !== undefined && task.latestTakeover !== null
        ? task.latestTakeover
        : null;
    const hasLatestTakeover = latestRaw !== null;
    let progressState = "";
    if (hasLatestTakeover) {
      if (isPlainObject(latestRaw) && typeof latestRaw.state === "string") {
        progressState = latestRaw.state.trim();
      } else if (isPlainObject(latestRaw)) {
        progressState = "UNKNOWN";
      } else {
        progressState = "MALFORMED";
      }
    }
    const takeoverInProgress =
      progressState === "EXPORT_PENDING" ||
      progressState === "READY" ||
      (progressState === "CLAIMED" && !task.currentRunId);
    const visible = Boolean(safePhase || trackedPending || hasLatestTakeover);
    const available =
      safePhase &&
      hasRun &&
      !anyBusy &&
      !controlRequestBusy &&
      !panel.inFlight &&
      !trackedPending &&
      !takeoverInProgress;
    return {
      safePhase,
      hasRun,
      epoch,
      anyControl,
      anyBusy,
      controlRequestBusy,
      trackedPending,
      visible,
      available,
      latestRaw,
      hasLatestTakeover,
      progressState,
      takeoverInProgress,
    };
  }

  function setTakeoverError(message, kind = "error") {
    const alertEl = $("takeoverAlert");
    if (!alertEl) return;
    alertEl.hidden = false;
    alertEl.className = `alert ${kind === "validation" ? "warning" : "error"}`;
    alertEl.textContent = message;
    alertEl.dataset.kind = kind;
  }

  function clearTakeoverError() {
    const alertEl = $("takeoverAlert");
    if (!alertEl) return;
    alertEl.hidden = true;
    alertEl.className = "alert error";
    alertEl.textContent = "";
    alertEl.dataset.kind = "";
  }

  function resetTakeoverForm() {
    panel.confirmOpen = false;
    panel.pending = null;
    takeoverAttempt = null;
    const checkbox = $("takeoverConfirmCheckbox");
    if (checkbox) checkbox.checked = false;
    const reason = $("takeoverReason");
    if (reason) reason.value = "";
    clearTakeoverError();
  }

  function prepareTakeoverAttempt(task, reason, targetNodeId) {
    const expectedTaskRev = String(task.rev || "");
    const runId = task.currentRunId;
    const epoch = runEpochFor(task);
    const target = targetNodeId || "";
    const signature = [
      task.taskId,
      expectedTaskRev,
      runId,
      epoch,
      target,
      reason,
    ].join("|");
    if (
      takeoverAttempt &&
      takeoverAttempt.signature === signature &&
      !takeoverAttempt.accepted
    ) {
      return takeoverAttempt;
    }
    takeoverAttemptSerial += 1;
    const serial = takeoverAttemptSerial;
    const targetSegment = target ? `:${target}` : "";
    takeoverAttempt = {
      signature,
      serial,
      accepted: false,
      taskId: task.taskId,
      targetNodeId: target,
      key: `ui-takeover:${task.taskId}:${expectedTaskRev}:${runId}:${epoch}${targetSegment}:${reason.length}:${hashText(reason)}:${serial}`,
    };
    return takeoverAttempt;
  }

  function validateTakeoverReason(raw) {
    const reason = String(raw || "").trim();
    if (!reason) {
      return {
        reason,
        error:
          "Enter a non-empty takeover reason; whitespace-only reasons are not sent.",
      };
    }
    if (reason.includes("\u0000")) {
      return { reason, error: "Takeover reason must not contain NUL characters." };
    }
    if (reason.length > TAKEOVER_MAX_REASON) {
      return {
        reason,
        error: `Takeover reason is too long: ${reason.length} characters after trimming (max ${TAKEOVER_MAX_REASON}).`,
      };
    }
    return { reason, error: "" };
  }

  function openTakeoverConfirm() {
    if (panel.inFlight || panel.confirmOpen) return;
    if (!getCurrentTask()) {
      setTakeoverError("Load a task before starting a takeover.");
      return;
    }
    const task = getCurrentTask();
    const availability = takeoverAvailability(task);
    if (!availability.available) {
      let message =
        "Takeover is not available in the current task state. It requires HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE with a known run and epoch, no in-flight control, and no already-queued takeover.";
      if (availability.anyBusy) {
        message = `Takeover is disabled while ${controlKindLabel(
          availability.anyBusy.kind
        )} command ${availability.anyBusy.commandId} (${
          availability.anyBusy.status
        }) is in flight.`;
      } else if (availability.controlRequestBusy) {
        message =
          "Takeover is disabled while a control request is in flight.";
      } else if (availability.trackedPending) {
        message =
          "A takeover is already queued and awaiting the new START_RUN; wait for the task to refresh.";
      } else if (availability.takeoverInProgress) {
        message =
          "A cross-node takeover is already in progress; wait for the task to reach READY/CLAIMED or FAILED.";
      }
      setTakeoverError(message);
      renderTakeover(task);
      return;
    }
    if (
      panel.nodes.projectId !== takeoverProject(task) ||
      (!panel.nodes.loading &&
        (!panel.nodes.loadedAt || panel.nodes.error))
    ) {
      void loadTakeoverNodes(task, { force: Boolean(panel.nodes.error) });
    }
    const select = $("takeoverTargetNode");
    let targetNodeId = select ? String(select.value || "") : "";
    const sourceNodeId = takeoverSourceNodeId(task);
    if (targetNodeId && sourceNodeId && targetNodeId === sourceNodeId) {
      targetNodeId = "";
    }
    const targetNode = targetNodeId
      ? projectNodeById(task, targetNodeId)
      : null;
    panel.confirmOpen = true;
    panel.pending = {
      taskId: task.taskId,
      expectedTaskRev: String(task.rev || ""),
      runId: task.currentRunId,
      epoch: availability.epoch,
      targetNodeId: targetNodeId || null,
      sourceNodeId,
      targetNode,
      mode: targetNodeId ? "cross" : "same",
    };
    panel.targetChoice = targetNodeId || "";
    const checkbox = $("takeoverConfirmCheckbox");
    if (checkbox) checkbox.checked = false;
    const reasonInput = $("takeoverReason");
    if (reasonInput) reasonInput.value = "";
    clearTakeoverError();
    renderTakeover(task);
  }

  function projectNodeById(task, nodeId) {
    if (!task || !nodeId) return null;
    const project = takeoverProject(task);
    if (panel.nodes.projectId !== project) return null;
    return (
      panel.nodes.nodes.find((node) => node.nodeId === nodeId) || null
    );
  }

  function onTakeoverTargetChange() {
    const select = $("takeoverTargetNode");
    if (!select) return;
    panel.targetChoice = String(select.value || "");
    const alertEl = $("takeoverAlert");
    if (alertEl && alertEl.dataset.kind === "validation") {
      clearTakeoverError();
    }
    if (getCurrentTask()) renderTakeover(getCurrentTask());
  }

  async function refreshTakeoverNodes() {
    if (!getCurrentTask()) return;
    const alertEl = $("takeoverAlert");
    if (alertEl && alertEl.dataset.kind === "validation") clearTakeoverError();
    await loadTakeoverNodes(getCurrentTask(), { force: true });
  }

  function cancelTakeoverConfirm() {
    if (panel.inFlight) return;
    if (!panel.confirmOpen) return;
    panel.confirmOpen = false;
    panel.pending = null;
    const checkbox = $("takeoverConfirmCheckbox");
    if (checkbox) checkbox.checked = false;
    const reasonInput = $("takeoverReason");
    if (reasonInput) reasonInput.value = "";
    clearTakeoverError();
    log("Takeover not sent (confirmation cancelled).");
    if (getCurrentTask()) renderTakeover(getCurrentTask());
  }

  async function confirmTakeover() {
    if (panel.inFlight) return;
    if (!getCurrentTask()) {
      setTakeoverError("Load a task before starting a takeover.");
      return;
    }
    const task = getCurrentTask();
    const taskId = task.taskId;
    const checkbox = $("takeoverConfirmCheckbox");
    if (!checkbox || !checkbox.checked) {
      setTakeoverError(
        "Confirm the takeover checkbox before sending; no takeover was queued.",
        "validation"
      );
      renderTakeover(task);
      return;
    }
    const { reason, error: reasonError } = validateTakeoverReason(
      $("takeoverReason")?.value || ""
    );
    if (reasonError) {
      setTakeoverError(reasonError, "validation");
      renderTakeover(task);
      return;
    }
    const availability = takeoverAvailability(task);
    if (!availability.available) {
      let message =
        "Takeover is not available in the current task state; stop/cancel an active turn first or wait for controls to finish.";
      if (availability.anyBusy) {
        message = `Takeover is disabled while ${controlKindLabel(
          availability.anyBusy.kind
        )} command ${availability.anyBusy.commandId} (${
          availability.anyBusy.status
        }) is in flight.`;
      } else if (availability.controlRequestBusy) {
        message =
          "Takeover is disabled while a control request is in flight.";
      } else if (availability.takeoverInProgress) {
        message =
          "A cross-node takeover is already in progress; wait for the task to reach READY/CLAIMED or FAILED.";
      }
      setTakeoverError(message);
      renderTakeover(task);
      return;
    }
    if (
      !panel.confirmOpen ||
      !panel.pending ||
      panel.pending.taskId !== taskId ||
      panel.pending.expectedTaskRev !== String(task.rev || "") ||
      panel.pending.runId !== task.currentRunId ||
      panel.pending.epoch !== availability.epoch
    ) {
      panel.confirmOpen = false;
      panel.pending = null;
      setTakeoverError(
        "The task state changed while the takeover confirmation was open. Reopen takeover and retry."
      );
      renderTakeover(task);
      return;
    }
    const expectedTaskRev = String(task.rev || "");
    const runId = task.currentRunId;
    const epoch = availability.epoch;
    const targetNodeId = panel.pending.targetNodeId || null;
    const attempt = prepareTakeoverAttempt(task, reason, targetNodeId);
    panel.inFlight = true;
    clearTaskNotice();
    clearTakeoverError();
    renderTakeover(task);
    try {
      const body = {
        expectedTaskRev,
        runId,
        epoch,
        reason,
      };
      if (targetNodeId) body.targetNodeId = targetNodeId;
      const result = await api(
        `/v1/tasks/${encodeURIComponent(taskId)}/takeover`,
        {
          method: "POST",
          body,
          idempotencyKey: attempt.key,
        }
      );
      if (!getCurrentTask() || getCurrentTask().taskId !== taskId) return;
      attempt.accepted = true;
      const response = isPlainObject(result) ? result : {};
      const fromRunId =
        typeof response.fromRunId === "string" && response.fromRunId
          ? response.fromRunId
          : runId;
      const targetNode =
        typeof response.targetNodeId === "string" && response.targetNodeId
          ? response.targetNodeId
          : targetNodeId || "unknown";
      const commandId =
        typeof response.commandId === "string" && response.commandId
          ? response.commandId
          : "unknown";
      const phase =
        typeof response.phase === "string" && response.phase
          ? response.phase
          : "QUEUED";
      const queuedTaskRev =
        response.taskRev !== undefined && response.taskRev !== null
          ? String(response.taskRev)
          : String(task.rev || "");
      const goalVersion =
        response.goalVersion !== undefined && response.goalVersion !== null
          ? String(response.goalVersion)
          : String(task.goalVersion || "");
      const responseTakeoverId =
        typeof response.takeoverId === "string" && response.takeoverId
          ? response.takeoverId
          : "";
      const responseState =
        typeof response.state === "string" && response.state
          ? response.state
          : "";
      const crossNode = Boolean(
        targetNodeId || responseTakeoverId || responseState === "EXPORT_PENDING"
      );
      const sourceNodeId = takeoverSourceNodeId(task) || "unknown";
      panel.trackedTakeover = {
        taskId,
        fromRunId,
        fromEpoch: String(epoch),
        sourceNodeId,
        targetNodeId: targetNode,
        commandId,
        exportCommandId: crossNode ? commandId : "",
        takeoverId: responseTakeoverId,
        state: responseState || (crossNode ? "EXPORT_PENDING" : "QUEUED"),
        crossNode,
        phase,
        taskRev: queuedTaskRev,
        goalVersion,
        reason,
        createdAt: new Date().toISOString(),
      };
      panel.confirmOpen = false;
      panel.pending = null;
      const checkboxEl = $("takeoverConfirmCheckbox");
      if (checkboxEl) checkboxEl.checked = false;
      const reasonEl = $("takeoverReason");
      if (reasonEl) reasonEl.value = "";
      let message;
      if (crossNode) {
        message = `Takeover queued: task ${phase} rev ${queuedTaskRev}; cross-node ${
          panel.trackedTakeover.state
        } from node ${sourceNodeId} to target node ${targetNode} (takeover ${
          responseTakeoverId || "pending"
        }, export command ${commandId}). Not complete yet; awaiting workspace export/relay and target node claim.`;
      } else {
        message = `Takeover queued: task ${phase} rev ${queuedTaskRev}; goal v${goalVersion} unchanged; awaiting new START_RUN on node ${targetNode} (from ${fromRunId}, command ${commandId}). Not complete yet.`;
      }
      showTaskNotice("success", message);
      log(message);
      renderTakeover(getCurrentTask());
      renderTaskControl(getCurrentTask());
      await loadTask({ silent: true });
      await loadTasks({ silent: true });
    } catch (error) {
      if (!getCurrentTask() || getCurrentTask().taskId !== taskId) return;
      const code = error.code || "";
      let message;
      if (code === "REV_CONFLICT") {
        message =
          "Conflict (REV_CONFLICT): the task revision changed. The task has been refreshed; reopen takeover and retry.";
      } else if (code === "RUN_CONFLICT") {
        message =
          "Takeover failed: runId does not match the current run (RUN_CONFLICT). The task has been refreshed; retry.";
      } else if (code === "EPOCH_STALE") {
        message =
          "Takeover failed: the run epoch is stale (EPOCH_STALE). The task has been refreshed; retry.";
      } else if (code === "INVALID_TASK_STATE") {
        message =
          "Takeover is not allowed in the current task state (INVALID_TASK_STATE). Takeover requires HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE; stop/cancel an active turn before takeover. The task has been refreshed.";
      } else if (code === "TARGET_NODE_UNAVAILABLE") {
        message = `Target node unavailable (TARGET_NODE_UNAVAILABLE): ${error.message}. Choose an online target node in the same project or same-node takeover. The task and node list have been refreshed; reopen takeover and retry.`;
      } else if (code === "FORBIDDEN") {
        message = `Not authorized for run takeover (FORBIDDEN): ${error.message}. Only the task creator (same subject) may take over; no target-node selection is allowed.`;
      } else if (code === "UNAUTHENTICATED") {
        message = `Not authenticated for run takeover (UNAUTHENTICATED): ${error.message}`;
      } else if (code === "NODE_FORBIDDEN") {
        message = `Run takeover rejects node credentials (NODE_FORBIDDEN): ${error.message}`;
      } else if (code === "KEY_REUSED") {
        takeoverAttempt = null;
        message =
          "Conflict (KEY_REUSED): the takeover idempotency key was reused with a different payload. The task has been refreshed; reopen takeover and retry.";
      } else if (code === "NO_ACTIVE_RUN") {
        message =
          "Takeover failed: the task has no active run (NO_ACTIVE_RUN). The task has been refreshed.";
      } else if (code === "NO_NODE_TARGET") {
        message =
          "Takeover failed: the current run has no target node (NO_NODE_TARGET). The task has been refreshed.";
      } else {
        message = `Takeover failed: ${error.message}`;
      }
      setTakeoverError(message);
      showTaskNotice("error", message);
      log(`Takeover failed: ${message}`);
      if (error.status) takeoverAttempt = null;
      const refreshCodes = [
        "REV_CONFLICT",
        "RUN_CONFLICT",
        "EPOCH_STALE",
        "INVALID_TASK_STATE",
        "TARGET_NODE_UNAVAILABLE",
        "KEY_REUSED",
        "NO_ACTIVE_RUN",
        "NO_NODE_TARGET",
      ];
      if (refreshCodes.includes(code)) {
        if (code === "TARGET_NODE_UNAVAILABLE") {
          panel.confirmOpen = false;
          panel.pending = null;
          panel.targetChoice = "";
          const checkboxEl = $("takeoverConfirmCheckbox");
          if (checkboxEl) checkboxEl.checked = false;
        }
        await loadTask({ silent: true });
        await loadTasks({ silent: true });
        if (code === "TARGET_NODE_UNAVAILABLE" && getCurrentTask()) {
          await loadTakeoverNodes(getCurrentTask(), { force: true });
        }
      }
    } finally {
      panel.inFlight = false;
      if (getCurrentTask()) {
        renderTakeover(getCurrentTask());
        renderTaskControl(getCurrentTask());
      }
    }
  }

  function resetTakeoverForTask() {
    panel.trackedTakeover = null;
    panel.inFlight = false;
    resetTakeoverForm();
  }

  function resetTakeoverNodes() {
    panel.targetChoice = "";
    takeoverNodeLoadSeq += 1;
    takeoverNodesPromise = null;
    panel.nodes = {
      projectId: null,
      nodes: [],
      loading: false,
      error: null,
      loadedAt: 0,
    };
  }

  return {
    resetTakeoverForTask, resetTakeoverNodes, loadTakeoverNodes, openTakeoverConfirm,
    confirmTakeover, cancelTakeoverConfirm, onTakeoverTargetChange,
    refreshTakeoverNodes, clearTakeoverError, renderTakeover,
  };
};
