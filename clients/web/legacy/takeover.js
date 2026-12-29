// Render the takeover panel. Only the panel's transient form state is shared with its controller.
const createLegacyTakeoverView = ({ common, takeover, controls }) => {
  const { summaryItem, $, isPlainObject } = common;
  const {
    panel, takeoverAvailability, takeoverProject, takeoverSourceNodeId,
    normalizeTakeoverProgress, trackedTakeoverProgress,
  } = takeover;
  const { controlKindLabel } = controls;

  const TAKEOVER_HINT =
    "Explicit same-node takeover closes the current run and queues a new run/thread on the same node. The workspace is preserved via the node's fork/handoff, the goal version stays unchanged, pending approvals are superseded and in-flight controls are expired. Only the task creator (same subject) may take over; there is no target-node picker. Takeover is available only in HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE — stop or cancel an active turn first. Cross-node takeover is optional: select another online node in the same project as the target; the source node exports the workspace as a bundle, relays it through the coordinator, and the target node imports it before starting the new run/thread. The task stays QUEUED while progress moves EXPORT_PENDING → READY → CLAIMED, and failures block the task fail-closed; bundle bytes are never shown.";

  function takeoverNodeStatusLabel(online) {
    if (online === true) return "online";
    if (online === false) return "offline";
    return "online status unknown";
  }

  function takeoverProgressText(task, data) {
    const phase = task.phase || "UNKNOWN";
    const id = data.takeoverId || "—";
    const source = data.sourceNodeId || "—";
    const target = data.targetNodeId || "—";
    const exportId = data.exportCommandId || "—";
    const startId = data.startCommandId || "—";
    const toRun = data.toRunId || "—";
    const digest = data.bundleDigest || "—";
    const size = data.bundleSizeText || "—";
    const state = data.state || "UNKNOWN";
    if (state === "EXPORT_PENDING") {
      return `Takeover ${id}: EXPORT_PENDING — exporting workspace from source node ${source} to target node ${target}${
        exportId !== "—" ? ` (export command ${exportId})` : ""
      }. Task is ${phase}; this is not complete yet. Awaiting workspace export/relay and the target node's new START_RUN.`;
    }
    if (state === "READY") {
      return `Takeover ${id}: READY — workspace bundle is ready (digest ${digest}, size ${size}) and awaiting target node ${target} to claim new START_RUN ${startId}. Task is ${phase}; this is not complete yet.`;
    }
    if (state === "CLAIMED") {
      return `Takeover ${id}: CLAIMED — target node ${target} claimed new run ${toRun} from source node ${source}${
        startId !== "—" ? ` (start command ${startId})` : ""
      }. Task is ${phase}; see the run handoff card for prior-run context. Target claim is not task completion or approval.`;
    }
    if (state === "FAILED") {
      const error =
        data.error && data.error !== "—"
          ? data.error
          : "error detail was not provided";
      return `Takeover ${id}: FAILED — ${error}. Task is ${phase}${
        phase === "BLOCKED" ? " (BLOCKED, fail-closed)" : ""
      }; no new run was started and the workspace bundle relay did not complete.`;
    }
    return `Takeover ${id}: state ${state} — progress is not recognized; task is ${phase}; no completion is assumed.`;
  }

  function renderTakeoverProgressSummary(container, data) {
    if (!container) return;
    container.replaceChildren();
    container.append(
      summaryItem("takeoverId", data.takeoverId || "—"),
      summaryItem("state", data.state || "—"),
      summaryItem("sourceNodeId", data.sourceNodeId || "—"),
      summaryItem("targetNodeId", data.targetNodeId || "—"),
      summaryItem("fromRunId", data.fromRunId || "—"),
      summaryItem("fromEpoch", data.fromEpoch || "—"),
      summaryItem("fromGoalVersion", data.fromGoalVersion || "—"),
      summaryItem("exportCommandId", data.exportCommandId || "—"),
      summaryItem("startCommandId", data.startCommandId || "—"),
      summaryItem("toRunId", data.toRunId || "—"),
      summaryItem("bundleDigest", data.bundleDigest || "—"),
      summaryItem("bundleSize", data.bundleSizeText || "—"),
      summaryItem("error", data.error || "—"),
      summaryItem("reason", data.reason || "—"),
      summaryItem("createdAt", data.createdAt || "—"),
      summaryItem("updatedAt", data.updatedAt || "—")
    );
  }

  function takeoverConfirmText(task, pending) {
    if (pending.targetNodeId) {
      const source = pending.sourceNodeId || "the current node";
      const target = pending.targetNodeId;
      const targetNote = pending.targetNode
        ? ` (${takeoverNodeStatusLabel(pending.targetNode.online)}, last seen ${
            pending.targetNode.lastSeen
          })`
        : " (not in the loaded project node list; the coordinator will validate availability)";
      return (
        `Take over run ${pending.runId} (epoch ${pending.epoch}) from source node ${source} to target node ${target}${targetNote}?\n\n` +
        `This closes the current run and queues a CROSS-NODE takeover (F25 same-subject binding): source node ${source} exports the workspace as a bundle, uploads it to the coordinator relay, and target node ${target} imports it before starting a NEW run/thread. The workspace is preserved via this bundle relay (not a same-node fork). The goal version stays v${
          task.goalVersion || "?"
        } unchanged; pending approvals are superseded and in-flight controls are expired; only the task creator (same subject) may take over. Bundle bytes and archives are never shown in the browser.\n\n` +
        `Takeover is not complete until target node ${target} claims the new START_RUN — the task becomes QUEUED and progress is reported as EXPORT_PENDING → READY → CLAIMED; if export, upload/import or claim fails the task becomes BLOCKED fail-closed. This is not done, cancelled or approved.\n\n` +
        "Confirm with the checkbox and a reason to queue the cross-node takeover."
      );
    }
    return (
      `Take over run ${pending.runId} (epoch ${pending.epoch}) on the same node?\n\n` +
      "This closes the current run and queues a NEW run/thread on the same node as a fork of the current workspace (no workspace bundle export; the default same-node path needs no target-node picker). The workspace is preserved via the node's fork/handoff; the goal version stays " +
      `v${task.goalVersion || "?"} unchanged; pending approvals are superseded and in-flight controls are expired. Only the task creator (same subject) may take over (F25); cross-node takeover is available by selecting another online target node above. Takeover is not complete until the node claims the new START_RUN — the task becomes QUEUED, not done, cancelled or approved.\n\n` +
      "Confirm with the checkbox and a reason to queue the takeover."
    );
  }

  function renderTakeover(task) {
    const card = $("takeoverCard");
    if (!card) return;
    const hintEl = $("takeoverHint");
    const stateEl = $("takeoverState");
    const button = $("takeoverButton");
    const confirmEl = $("takeoverConfirm");
    const confirmTextEl = $("takeoverConfirmText");
    const checkbox = $("takeoverConfirmCheckbox");
    const reasonInput = $("takeoverReason");
    const confirmButton = $("takeoverConfirmButton");
    const cancelButton = $("takeoverCancelButton");
    const alertEl = $("takeoverAlert");
    const outcomeEl = $("takeoverOutcome");
    const targetSelect = $("takeoverTargetNode");
    const refreshNodesButton = $("takeoverRefreshNodesButton");
    const targetInfoEl = $("takeoverTargetInfo");
    const nodesAlertEl = $("takeoverNodesAlert");
    const progressEl = $("takeoverProgress");
    const progressSummaryEl = $("takeoverProgressSummary");
    const progressWarningsEl = $("takeoverProgressWarnings");
    if (!task) {
      panel.trackedTakeover = null;
      panel.confirmOpen = false;
      panel.pending = null;
      card.hidden = true;
      if (button) button.disabled = true;
      if (stateEl) stateEl.hidden = true;
      if (confirmEl) confirmEl.hidden = true;
      if (alertEl) alertEl.hidden = true;
      if (outcomeEl) {
        outcomeEl.hidden = true;
        outcomeEl.textContent = "";
      }
      if (progressEl) progressEl.hidden = true;
      if (progressSummaryEl) progressSummaryEl.replaceChildren();
      if (progressWarningsEl) progressWarningsEl.hidden = true;
      if (targetSelect) targetSelect.disabled = true;
      if (refreshNodesButton) refreshNodesButton.disabled = true;
      if (targetInfoEl) targetInfoEl.textContent = "";
      if (nodesAlertEl) nodesAlertEl.hidden = true;
      return;
    }
    if (panel.trackedTakeover) {
      if (panel.trackedTakeover.taskId !== task.taskId) {
        panel.trackedTakeover = null;
        panel.targetChoice = "";
      } else if (
        task.currentRunId &&
        task.currentRunId !== panel.trackedTakeover.fromRunId
      ) {
        // The new run has been created/claimed; the handoff card takes over.
        panel.trackedTakeover = null;
        panel.targetChoice = "";
      }
    }
    const availability = takeoverAvailability(task);
    const phase = task.phase || "UNKNOWN";
    const {
      safePhase,
      hasRun,
      epoch,
      anyBusy,
      controlRequestBusy,
      trackedPending,
      visible,
      available,
      latestRaw,
    } = availability;
    card.hidden = !visible;
    if (!visible) {
      panel.confirmOpen = false;
      panel.pending = null;
      if (button) button.disabled = true;
      if (stateEl) stateEl.hidden = true;
      if (confirmEl) confirmEl.hidden = true;
      if (alertEl) alertEl.hidden = true;
      if (outcomeEl) {
        outcomeEl.hidden = true;
        outcomeEl.textContent = "";
      }
      if (progressEl) progressEl.hidden = true;
      if (progressSummaryEl) progressSummaryEl.replaceChildren();
      if (progressWarningsEl) progressWarningsEl.hidden = true;
      if (targetSelect) targetSelect.disabled = true;
      if (refreshNodesButton) refreshNodesButton.disabled = true;
      if (targetInfoEl) targetInfoEl.textContent = "";
      if (nodesAlertEl) nodesAlertEl.hidden = true;
      return;
    }
    if (hintEl) hintEl.textContent = TAKEOVER_HINT;

    const project = takeoverProject(task);
    const projectNodes =
      panel.nodes.projectId === project ? panel.nodes.nodes : [];
    const sourceNodeId =
      takeoverSourceNodeId(task) || panel.trackedTakeover?.sourceNodeId || "";
    const otherNodes = projectNodes.filter(
      (node) => node.nodeId !== sourceNodeId
    );
    if (targetSelect) {
      targetSelect.replaceChildren();
      const sameOption = document.createElement("option");
      sameOption.value = "";
      sameOption.textContent = "Same node — fork workspace";
      targetSelect.appendChild(sameOption);
      for (const node of otherNodes) {
        const option = document.createElement("option");
        option.value = node.nodeId;
        option.textContent = `Target node ${node.nodeId} — workspace bundle transfer · ${takeoverNodeStatusLabel(
          node.online
        )} · last seen ${node.lastSeen}`;
        if (node.online === false) option.disabled = true;
        option.dataset.nodeId = node.nodeId;
        option.dataset.online = String(node.online);
        targetSelect.appendChild(option);
      }
      let desired = "";
      if (
        panel.targetChoice &&
        otherNodes.some(
          (node) =>
            node.nodeId === panel.targetChoice && node.online !== false
        )
      ) {
        desired = panel.targetChoice;
      } else if (safePhase) {
        panel.targetChoice = "";
      }
      const progressTarget = panel.trackedTakeover?.targetNodeId
        ? panel.trackedTakeover.targetNodeId
        : isPlainObject(latestRaw) && typeof latestRaw.targetNodeId === "string"
          ? latestRaw.targetNodeId
          : "";
      if (
        !safePhase &&
        progressTarget &&
        otherNodes.some((node) => node.nodeId === progressTarget)
      ) {
        desired = progressTarget;
      }
      targetSelect.value = desired;
      targetSelect.disabled =
        !safePhase ||
        !hasRun ||
        anyBusy ||
        controlRequestBusy ||
        panel.inFlight ||
        trackedPending ||
        availability.takeoverInProgress ||
        panel.confirmOpen;
    }
    const selectedTargetValue = targetSelect ? targetSelect.value : "";
    const selectedTargetNode = otherNodes.find(
      (node) => node.nodeId === selectedTargetValue
    );
    if (refreshNodesButton) {
      refreshNodesButton.disabled =
        !safePhase ||
        panel.nodes.loading ||
        panel.inFlight ||
        panel.confirmOpen;
    }
    if (nodesAlertEl) {
      if (panel.nodes.error && safePhase) {
        nodesAlertEl.hidden = false;
        nodesAlertEl.textContent = `Project nodes could not be loaded (${panel.nodes.error}); same-node takeover is still available. Use Refresh nodes to retry.`;
      } else {
        nodesAlertEl.hidden = true;
        nodesAlertEl.textContent = "";
      }
    }
    if (targetInfoEl) {
      const loadingHint = panel.nodes.loading
        ? " Loading project nodes…"
        : "";
      if (safePhase) {
        if (selectedTargetValue) {
          targetInfoEl.textContent =
            `Cross-node takeover selected: source node ${
              sourceNodeId || "unknown"
            } exports the workspace as a bundle → coordinator relay → target node ${selectedTargetValue} imports it before starting the new run/thread.` +
            (selectedTargetNode
              ? ` Target status: ${takeoverNodeStatusLabel(
                  selectedTargetNode.online
                )}; last seen ${selectedTargetNode.lastSeen}.`
              : ` Target node ${selectedTargetValue} is not in the loaded project node list; refresh nodes (the coordinator validates availability).`) +
            loadingHint;
        } else {
          let extra = loadingHint;
          if (!loadingHint) {
            if (panel.nodes.error) {
              extra =
                " Project nodes unavailable; only same-node is offered until Refresh nodes succeeds.";
            } else if (!otherNodes.length) {
              extra = sourceNodeId
                ? ` No other project nodes are available for cross-node takeover (current node: ${sourceNodeId}).`
                : " No project nodes are available for cross-node takeover.";
            } else {
              extra = ` ${otherNodes.length} other project node(s) available for cross-node takeover.`;
            }
          }
          targetInfoEl.textContent =
            `Same-node takeover selected: node ${
              sourceNodeId || "unknown"
            } forks the workspace via handoff (no bundle relay).` + extra;
        }
      } else {
        const progressTarget = panel.trackedTakeover?.targetNodeId
          ? panel.trackedTakeover.targetNodeId
          : isPlainObject(latestRaw) &&
              typeof latestRaw.targetNodeId === "string"
            ? latestRaw.targetNodeId
            : "—";
        targetInfoEl.textContent = `Source node: ${
          sourceNodeId || "—"
        } · target node: ${progressTarget}.`;
      }
    }

    const q1 =
      latestRaw !== null ? normalizeTakeoverProgress(latestRaw) : null;
    let progress = null;
    if (panel.trackedTakeover && !panel.trackedTakeover.crossNode) {
      progress = null;
    } else if (panel.trackedTakeover && panel.trackedTakeover.crossNode) {
      if (
        q1 &&
        q1.status === "ok" &&
        panel.trackedTakeover.takeoverId &&
        q1.preview.takeoverId === panel.trackedTakeover.takeoverId
      ) {
        progress = {
          sourceKind: "q1",
          data: q1.preview,
          warnings: [...q1.warnings],
          state: q1.preview.state,
        };
      } else if (q1 && q1.status === "malformed") {
        progress = {
          sourceKind: "malformed",
          normalized: q1,
          warnings: [],
          state: "",
        };
      } else {
        const trackedData = trackedTakeoverProgress(panel.trackedTakeover);
        progress = {
          sourceKind: "tracked",
          data: trackedData,
          warnings: [],
          state: trackedData.state,
        };
      }
    } else if (q1) {
      progress =
        q1.status === "ok"
          ? {
              sourceKind: "q1",
              data: q1.preview,
              warnings: [...q1.warnings],
              state: q1.preview.state,
            }
          : {
              sourceKind: "malformed",
              normalized: q1,
              warnings: [],
              state: "",
            };
    }

    if (panel.confirmOpen && panel.pending) {
      const stillValid =
        panel.pending.taskId === task.taskId &&
        panel.pending.expectedTaskRev === String(task.rev || "") &&
        panel.pending.runId === task.currentRunId &&
        panel.pending.epoch === epoch &&
        safePhase &&
        !anyBusy &&
        !controlRequestBusy &&
        !trackedPending &&
        !availability.takeoverInProgress;
      if (!stillValid) {
        panel.confirmOpen = false;
        panel.pending = null;
      }
    }
    if (button) {
      button.disabled =
        !available ||
        panel.confirmOpen ||
        panel.inFlight;
    }

    const progressState = progress ? progress.state : "";
    let stateText = "";
    let stateClass = "neutral";
    if (progress && progress.sourceKind !== "malformed") {
      const pData = progress.data;
      const inProgressPhase =
        task.phase === "QUEUED" || !safePhase || trackedPending;
      if (progressState === "EXPORT_PENDING" && inProgressPhase) {
        stateText = `Takeover in progress (EXPORT_PENDING) — exporting workspace from node ${
          pData.sourceNodeId || "—"
        } to node ${
          pData.targetNodeId || "—"
        }; task is ${phase}. This is not complete yet; the run handoff card appears after the target node claims the new run.`;
        stateClass = "pending";
      } else if (progressState === "READY" && inProgressPhase) {
        stateText = `Takeover in progress (READY) — workspace bundle ready and awaiting target node ${
          pData.targetNodeId || "—"
        } to claim the new START_RUN. Task is ${phase}; this is not complete yet; the run handoff card appears after the new run starts.`;
        stateClass = "pending";
      } else if (progressState === "CLAIMED" && !(safePhase && available)) {
        stateText = `Latest takeover CLAIMED by target node ${
          pData.targetNodeId || "—"
        } — new run ${
          pData.toRunId || "—"
        } is ${phase}. This is takeover progress, not task completion or approval; see the handoff card.`;
        stateClass = "pending";
      } else if (progressState === "FAILED" && !(safePhase && available)) {
        stateText = `Latest takeover FAILED — task is ${phase}${
          phase === "BLOCKED" ? " (BLOCKED, fail-closed)" : ""
        }; action is unavailable. See failure details below.`;
        stateClass = "error";
      } else if (safePhase && available) {
        stateText = `Active phase ${phase} — same-node takeover is available. It queues a new run/thread on the current node; goal v${
          task.goalVersion || "?"
        } stays unchanged; pending approvals will be superseded. Choose an online target node for cross-node bundle relay, or keep the same-node fork.`;
        stateClass = "neutral";
      }
    }
    if (!stateText) {
      if (trackedPending) {
        stateText = `Takeover queued — awaiting new START_RUN${
          panel.trackedTakeover.targetNodeId
            ? ` on node ${panel.trackedTakeover.targetNodeId}`
            : ""
        }. This is not complete yet; the run handoff card appears after the node claims it.`;
        stateClass = "pending";
      } else if (controlRequestBusy) {
        stateText =
          "Takeover is disabled while a control request is in flight; stop/cancel/P3/P4 remain usable.";
        stateClass = "pending";
      } else if (anyBusy) {
        stateText = `Takeover is disabled while ${controlKindLabel(
          anyBusy.kind
        )} command ${anyBusy.commandId} (${
          anyBusy.status
        }) is in flight; stop/cancel/P3/P4 remain usable.`;
        stateClass = "pending";
      } else if (progress && progress.sourceKind === "malformed") {
        stateText = `Takeover progress unavailable (malformed latestTakeover data); task is ${phase}; no completion is assumed.`;
        stateClass = "warning";
      } else if (!hasRun) {
        stateText =
          "Takeover unavailable: current run or epoch is not known yet; auto-refresh will enable it when known.";
        stateClass = "warning";
      } else if (safePhase) {
        stateText = `Active phase ${phase} — same-node takeover is available. It queues a new run/thread on the current node; goal v${
          task.goalVersion || "?"
        } stays unchanged; pending approvals will be superseded. Choose an online target node for cross-node bundle relay, or keep the same-node fork.`;
        stateClass = "neutral";
      } else {
        stateText = `Takeover is only available in HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE (current phase ${phase}).`;
      }
    }
    if (stateEl) {
      stateEl.hidden = false;
      stateEl.className = `callout ${stateClass}`;
      stateEl.textContent = stateText;
    }
    if (confirmEl) {
      if (panel.confirmOpen && panel.pending) {
        confirmEl.hidden = false;
        if (confirmTextEl) {
          confirmTextEl.textContent = takeoverConfirmText(task, panel.pending);
        }
        if (checkbox) checkbox.disabled = panel.inFlight;
        if (reasonInput) reasonInput.disabled = panel.inFlight;
        if (confirmButton) confirmButton.disabled = panel.inFlight;
        if (cancelButton) cancelButton.disabled = panel.inFlight;
      } else {
        confirmEl.hidden = true;
      }
    }

    const clearOutcome = () => {
      if (!outcomeEl) return;
      outcomeEl.hidden = true;
      outcomeEl.className = "alert pending";
      outcomeEl.textContent = "";
      for (const key of [
        "fromRunId",
        "targetNodeId",
        "commandId",
        "status",
        "taskPhase",
        "taskRev",
        "goalVersion",
        "takeoverId",
        "sourceNodeId",
        "startCommandId",
        "toRunId",
        "bundleDigest",
        "bundleSize",
      ]) {
        outcomeEl.dataset[key] = "";
      }
    };
    const clearProgress = () => {
      if (progressEl) progressEl.hidden = true;
      if (progressSummaryEl) progressSummaryEl.replaceChildren();
      if (progressWarningsEl) {
        progressWarningsEl.hidden = true;
        progressWarningsEl.replaceChildren();
      }
      if (progressEl) {
        delete progressEl.dataset.state;
        delete progressEl.dataset.takeoverId;
      }
    };

    if (progress && progress.sourceKind === "malformed") {
      clearOutcome();
      if (progressEl) progressEl.hidden = false;
      if (progressSummaryEl) progressSummaryEl.replaceChildren();
      if (progressWarningsEl) {
        progressWarningsEl.hidden = false;
        progressWarningsEl.textContent = `Takeover progress unavailable: malformed takeover data (${progress.normalized.reason}). No takeover fields are shown; task and handoff controls are unaffected.`;
      }
    } else if (progress) {
      const data = progress.data;
      const warnings = [...progress.warnings];
      if (
        data.taskId &&
        data.taskId !== "—" &&
        task.taskId &&
        data.taskId !== task.taskId
      ) {
        warnings.push(
          `Takeover taskId ${data.taskId} differs from current task ${task.taskId}; shown as advisory takeover progress only.`
        );
      }
      if (progressEl) {
        progressEl.hidden = false;
        progressEl.dataset.state = data.state || "";
        progressEl.dataset.takeoverId = data.takeoverId || "";
      }
      renderTakeoverProgressSummary(progressSummaryEl, data);
      if (progressWarningsEl) {
        if (warnings.length) {
          progressWarningsEl.hidden = false;
          progressWarningsEl.replaceChildren();
          const title = document.createElement("strong");
          title.textContent = "Takeover progress notices";
          const list = document.createElement("ul");
          for (const warning of warnings) {
            const item = document.createElement("li");
            item.textContent = warning;
            list.appendChild(item);
          }
          progressWarningsEl.append(title, list);
        } else {
          progressWarningsEl.hidden = true;
          progressWarningsEl.replaceChildren();
        }
      }
      if (outcomeEl) {
        outcomeEl.hidden = false;
        outcomeEl.className =
          data.state === "FAILED" ? "alert error" : "alert pending";
        outcomeEl.textContent = takeoverProgressText(task, data);
        outcomeEl.dataset.fromRunId = data.fromRunId || "";
        outcomeEl.dataset.targetNodeId = data.targetNodeId || "";
        outcomeEl.dataset.commandId =
          data.exportCommandId && data.exportCommandId !== "—"
            ? data.exportCommandId
            : data.startCommandId && data.startCommandId !== "—"
              ? data.startCommandId
              : "";
        outcomeEl.dataset.status = data.state || "";
        outcomeEl.dataset.taskPhase = phase;
        outcomeEl.dataset.taskRev = String(task.rev || "");
        outcomeEl.dataset.goalVersion = String(task.goalVersion || "");
        outcomeEl.dataset.takeoverId = data.takeoverId || "";
        outcomeEl.dataset.sourceNodeId = data.sourceNodeId || "";
        outcomeEl.dataset.startCommandId = data.startCommandId || "";
        outcomeEl.dataset.toRunId = data.toRunId || "";
        outcomeEl.dataset.bundleDigest = data.bundleDigest || "";
        outcomeEl.dataset.bundleSize =
          data.bundleSize === null ? "" : String(data.bundleSize);
      }
    } else if (panel.trackedTakeover) {
      clearProgress();
      if (outcomeEl) {
        outcomeEl.hidden = false;
        outcomeEl.className = "alert pending";
        outcomeEl.textContent = `Takeover queued — task is ${
          panel.trackedTakeover.phase || "QUEUED"
        } at rev ${panel.trackedTakeover.taskRev}; goal v${
          panel.trackedTakeover.goalVersion
        } unchanged. Awaiting new START_RUN on node ${
          panel.trackedTakeover.targetNodeId
        } (new run/thread from ${
          panel.trackedTakeover.fromRunId
        }; command ${panel.trackedTakeover.commandId}). This is not complete; the run handoff card appears after the node claims the new run.`;
        outcomeEl.dataset.fromRunId = panel.trackedTakeover.fromRunId;
        outcomeEl.dataset.targetNodeId = panel.trackedTakeover.targetNodeId;
        outcomeEl.dataset.commandId = panel.trackedTakeover.commandId;
        outcomeEl.dataset.status = "QUEUED";
        outcomeEl.dataset.taskPhase = panel.trackedTakeover.phase || "QUEUED";
        outcomeEl.dataset.taskRev = panel.trackedTakeover.taskRev;
        outcomeEl.dataset.goalVersion = panel.trackedTakeover.goalVersion;
        for (const key of [
          "takeoverId",
          "sourceNodeId",
          "startCommandId",
          "toRunId",
          "bundleDigest",
          "bundleSize",
        ]) {
          outcomeEl.dataset[key] = "";
        }
      }
    } else {
      clearOutcome();
      clearProgress();
    }
  }

  return { renderTakeover };
};
