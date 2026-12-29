import { el, byId } from "../core/dom.js";
import {
  takeoverEligibility, taskEpoch, takeoverNodesFor, takeoverSourceNodeId,
  TAKEOVER_MAX_REASON, validateTakeoverReason, takeoverBody, prepareTakeoverAttempt,
  takeoverErrorInfo,
} from "../core/stage3b.js";
import { wbFocusNode } from "../panels/common.js";
import { takeoverDenialText } from "../panels/takeover.js";
import { t } from "../shell/language.js";

function takeoverConfirmModeText(targetNodeId) {
  return targetNodeId ? t("confirmTakeoverModeCross") : t("confirmTakeoverModeSame");
}

export function createTakeoverActions({
  stage3bTaskState, renderWorkbenchTakeover, stage3bTaskProject, getDraftState,
  openConfirmDialog, workbenchTask, refreshStage3bAfterMutation, bridge,
  renderWorkbenchHandoff, stageOverlayActive, cancelConfirmDialog,
}) {
  function invalidateStaleTakeoverConfirmation(task) {
    const per = stage3bTaskState(task).takeover;
    if (!per.pending && !per.confirmOpen) return;
    const pending = per.pending;
    const elig = takeoverEligibility(task, { controlRequestBusy: false, takeoverRequestInFlight: per.inFlight, trackedPending: false });
    const mismatch =
      !pending ||
      pending.taskId !== task.taskId ||
      pending.expectedTaskRev !== String(task.rev || "") ||
      pending.runId !== (task.currentRunId ? String(task.currentRunId) : "") ||
      pending.epoch !== taskEpoch(task) ||
      (pending.targetNodeId || "") !== (per.target || "") ||
      !elig.available;
    if (mismatch && !per.inFlight) {
      per.pending = null;
      per.confirmOpen = false;
      per.checkbox = false;
      per.error = { code: "STALE_CONFIRM", key: "wbTakeoverConfirmStale", params: {} };
    }
  }

  function openTakeoverConfirm(task) {
    if (!task) return Promise.resolve({ confirmed: false });
    const per = stage3bTaskState(task).takeover;
    if (per.inFlight) return Promise.resolve({ confirmed: false });
    const elig = takeoverEligibility(task, { controlRequestBusy: false, takeoverRequestInFlight: per.inFlight, trackedPending: false });
    if (!elig.available) {
      per.error = { code: elig.denial || "NOT_AVAILABLE", key: "wbTakeoverErrorState", params: { message: takeoverDenialText(elig) } };
      renderWorkbenchTakeover(task);
      wbFocusNode("consoleTakeoverError");
      return Promise.resolve({ confirmed: false });
    }
    const project = stage3bTaskProject(task);
    const nodes = getDraftState().nodes && getDraftState().nodes.projectId === project ? getDraftState().nodes : { status: "idle", projectId: project, items: [], error: "" };
    const { otherNodes } = takeoverNodesFor(task, nodes.items || [], nodes.status === "ok");
    const targetOptions = [
      { value: "", label: t("confirmTakeoverSameOption"), nodeId: takeoverSourceNodeId(task) || "", online: true, lastSeen: "" },
      ...otherNodes.map((node) => ({
        value: node.nodeId,
        label: t("wbTakeoverTargetOption", { nodeId: node.nodeId, status: node.online === true ? "online" : node.online === false ? "offline" : "unknown", lastSeen: node.lastSeen || "—" }),
        nodeId: node.nodeId,
        online: node.online,
        lastSeen: node.lastSeen || "",
        disabled: !node.selectable,
      })),
    ];
    const initialTarget = targetOptions.some((opt) => opt.value === (per.target || "") && !opt.disabled) ? per.target || "" : "";
    const sourceNodeId = takeoverSourceNodeId(task) || "";
    const captured = {
      taskId: task.taskId,
      rev: String(task.rev || ""),
      runId: String(task.currentRunId || ""),
      epoch: String(taskEpoch(task) || ""),
      sourceNodeId,
    };
    const targetForText = (targetNodeId) => (targetNodeId ? targetNodeId : t("wbTakeoverSameNodeShort"));
    const defaultReason = per.reason || "manual takeover";
    const modeNode = el("p", { className: "ac-wb-hint", id: "consoleConfirmTakeoverText", attrs: { "data-target-node": initialTarget }, text: takeoverConfirmModeText(initialTarget) });
    const promise = openConfirmDialog(
      {
        title: t("confirmTakeoverTitle"),
        summary: t("confirmTakeoverSummary", { taskId: task.taskId, runId: captured.runId || "—", epoch: captured.epoch || "—" }),
        consequences: [
          t("confirmTakeoverConsequence1", { target: targetForText(initialTarget) }),
          t("confirmTakeoverConsequence2"),
          t("confirmTakeoverConsequence3", { goalVersion: String(task.goalVersion || "?") }),
          t("confirmTakeoverConsequence4"),
        ],
        confirmLabel: t("confirmTakeoverVerb"),
        cancelLabel: t("confirmCancel"),
        danger: false,
        target: {
          label: t("confirmTakeoverTargetLabel"),
          hint: t("confirmTakeoverTargetHint"),
          required: true,
          value: initialTarget,
          options: targetOptions,
        },
        reason: {
          label: t("confirmTakeoverReasonLabel", { max: TAKEOVER_MAX_REASON }),
          hint: t("confirmTakeoverReasonHint"),
          required: true,
          maxLength: TAKEOVER_MAX_REASON,
          value: defaultReason,
          placeholder: t("wbTakeoverReasonPlaceholder"),
        },
        initialFocus: "target",
        contentNodes: [modeNode],
        submitAttrs: {
          "data-confirm-kind": "takeover",
          "data-destructive": "false",
          "data-confirm-verb": t("confirmTakeoverVerb"),
        },
      },
      {
        fallbackFocus: "consoleTakeoverReview",
        isStale: () => {
          const now = workbenchTask();
          if (!now) return true;
          const nowElig = takeoverEligibility(now, { controlRequestBusy: false, takeoverRequestInFlight: false, trackedPending: false });
          return (
            String(now.taskId || "") !== captured.taskId ||
            String(now.rev || "") !== captured.rev ||
            String(now.currentRunId || "") !== captured.runId ||
            String(taskEpoch(now) || "") !== captured.epoch ||
            (takeoverSourceNodeId(now) || "") !== captured.sourceNodeId ||
            !nowElig.available
          );
        },
        staleRefresh: async () => {
          await refreshStage3bAfterMutation({ reloadExtras: false });
        },
        onConfirm: async (values) => {
          const outcome = await executeTakeoverCommand(task, values.target || "", values.reason || "");
          if (outcome && outcome.ok) return { ok: true, notice: outcome.notice };
          if (outcome && outcome.stale) return { ok: false, stale: true, error: outcome.error || t("confirmErrorStale") };
          return { ok: false, error: (outcome && outcome.error) || t("confirmErrorGeneric") };
        },
        afterClose: () => {
          const target = byId("consoleTakeoverNotice") || byId("consoleTakeoverReview") || byId("consoleTakeoverTitle");
          if (target && typeof target.focus === "function") {
            try {
              target.focus({ preventScroll: true });
            } catch {
              // Best-effort.
            }
          }
        },
      }
    );
    // Keep the mode summary + first consequence in sync with the target select.
    const select = byId("consoleConfirmTarget");
    if (select) {
      select.addEventListener("change", () => {
        const value = String(select.value || "");
        modeNode.textContent = takeoverConfirmModeText(value);
        modeNode.dataset.targetNode = value;
        const firstConsequence = document.querySelector("#consoleConfirmConsequences [data-confirm-consequence]");
        if (firstConsequence) firstConsequence.textContent = t("confirmTakeoverConsequence1", { target: targetForText(value) });
      });
    }
    return promise;
  }

  async function executeTakeoverCommand(task, targetNodeId, rawReason) {
    const per = stage3bTaskState(task).takeover;
    if (per.inFlight) return { ok: false, error: t("confirmErrorGeneric"), stale: false };
    const validation = validateTakeoverReason(rawReason);
    if (validation.error) {
      const key = validation.error === "EMPTY" ? "wbTakeoverReasonRequired" : validation.error === "TOO_LONG" ? "wbTakeoverReasonTooLong" : "wbTakeoverReasonControl";
      return { ok: false, error: t(key, { max: TAKEOVER_MAX_REASON }), stale: false };
    }
    const elig = takeoverEligibility(task, { controlRequestBusy: false, takeoverRequestInFlight: per.inFlight, trackedPending: false });
    if (!elig.available) {
      return { ok: false, error: t("wbTakeoverUnavailable", { reason: takeoverDenialText(elig) }), stale: true };
    }
    const project = stage3bTaskProject(task);
    const nodes = getDraftState().nodes && getDraftState().nodes.projectId === project ? getDraftState().nodes : { status: "idle", projectId: project, items: [], error: "" };
    const { otherNodes } = takeoverNodesFor(task, nodes.items || [], nodes.status === "ok");
    const validTargets = new Set(otherNodes.filter((node) => node.selectable).map((node) => node.nodeId));
    const targetId = String(targetNodeId || "");
    if (targetId && !validTargets.has(targetId)) {
      return { ok: false, error: t("wbTakeoverErrorState", { message: "target node is no longer selectable" }), stale: false };
    }
    const spec = takeoverBody(task, rawReason, targetId);
    if (!spec.body) return { ok: false, error: t("wbTakeoverErrorState", { message: spec.error || "invalid takeover request" }), stale: false };
    const { attempt, serial } = prepareTakeoverAttempt(per.attempt, task, rawReason, targetId, per.serial);
    per.attempt = attempt;
    per.serial = serial;
    per.reason = rawReason;
    per.target = targetId;
    per.touched = true;
    const seq = per.requestSeq + 1;
    per.requestSeq = seq;
    per.inFlight = true;
    per.error = null;
    per.notice = null;
    renderWorkbenchTakeover(task);
    let result;
    try {
      result = await bridge.api(`/v1/tasks/${encodeURIComponent(task.taskId)}/takeover`, {
        method: "POST",
        body: spec.body,
        idempotencyKey: attempt.key,
      });
    } catch (error) {
      if (seq !== per.requestSeq || !workbenchTask() || workbenchTask().taskId !== task.taskId) return { ok: false, error: t("confirmErrorStale"), stale: true };
      const mapped = takeoverErrorInfo(error);
      const errorObj = { code: mapped.code, key: mapped.key, params: mapped.params };
      per.inFlight = false;
      per.error = errorObj;
      if (mapped.refresh) {
        per.attempt = null;
        if (mapped.refreshNodes) {
          per.target = "";
          per.reason = "";
          per.touched = false;
        }
        renderWorkbenchTakeover(task);
        await refreshStage3bAfterMutation({ reloadExtras: false, refreshNodes: mapped.refreshNodes });
        if (seq === per.requestSeq) renderWorkbenchTakeover(task);
      } else {
        renderWorkbenchTakeover(task);
      }
      return { ok: false, code: mapped.code, message: t(errorObj.key, errorObj.params), stale: Boolean(mapped.refresh) };
    }
    if (seq !== per.requestSeq || !workbenchTask() || workbenchTask().taskId !== task.taskId) return { ok: false, error: t("confirmErrorStale"), stale: true };
    attempt.accepted = true;
    const response = result && typeof result === "object" ? result : {};
    const targetNode = response.targetNodeId || targetId || "unknown";
    const sourceNodeId = takeoverSourceNodeId(task) || "unknown";
    const commandId = response.commandId || "unknown";
    const phase = response.phase || "QUEUED";
    const taskRev = response.taskRev !== undefined && response.taskRev !== null ? String(response.taskRev) : String(task.rev || "");
    const goalVersion = response.goalVersion !== undefined && response.goalVersion !== null ? String(response.goalVersion) : String(task.goalVersion || "");
    const crossNode = Boolean(targetId || response.takeoverId || response.state === "EXPORT_PENDING");
    const noticeSpec = crossNode
      ? {
          key: "wbTakeoverNoticeCross",
          params: {
            taskRev,
            state: response.state || "EXPORT_PENDING",
            sourceNodeId,
            targetNodeId: targetNode,
            takeoverId: response.takeoverId || "—",
            commandId,
          },
          phaseRaw: phase,
        }
      : {
          key: "wbTakeoverNoticeSame",
          params: {
            taskRev,
            goalVersion,
            targetNodeId: targetNode === "unknown" ? takeoverSourceNodeId(task) || "—" : targetNode,
            commandId,
          },
          phaseRaw: phase,
        };
    await refreshStage3bAfterMutation({ reloadExtras: true });
    if (seq !== per.requestSeq) return { ok: false, error: t("confirmErrorStale"), stale: true };
    per.inFlight = false;
    per.pending = null;
    per.confirmOpen = false;
    per.checkbox = false;
    per.reason = "";
    per.touched = false;
    per.target = "";
    per.error = null;
    per.notice = noticeSpec;
    const active = workbenchTask();
    if (active) {
      renderWorkbenchTakeover(active);
      renderWorkbenchHandoff(active);
    }
    return { ok: true, notice: noticeSpec };
  }

  function startTakeoverReview(task) {
    return openTakeoverConfirm(task);
  }

  function cancelTakeoverConfirm() {
    if (stageOverlayActive() === "confirm") cancelConfirmDialog();
  }

  async function submitTakeoverConfirm(task) {
    return openTakeoverConfirm(task);
  }

  return { openTakeoverConfirm };
}
