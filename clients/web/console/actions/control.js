import { byId } from "../core/dom.js";
import {
  retryableStopping, controlEligibility, retryReason, CONTROL_REASONS, controlSubmitSpec,
  controlErrorInfo,
} from "../core/stage3b.js";
import { upperCode } from "../core/workbench.js";
import { wbFocusNode } from "../panels/common.js";
import { controlConfirmLabel, controlPendingStale } from "../panels/control.js";
import { t } from "../shell/language.js";

function buildControlPending(task, kind, { retry = false } = {}) {
  const safeKind = upperCode(kind, 32);
  if (retry) {
    const ctx = retryableStopping(task);
    if (!ctx || !["REQUEST_STOP", "CANCEL_RUN"].includes(safeKind)) return { error: { code: "NOT_RETRYABLE", key: "wbControlErrorNotRetryable", params: {} } };
    return {
      pending: {
        taskId: task.taskId,
        kind: safeKind,
        retry: true,
        expectedTaskRev: String(task.rev || ""),
        runId: ctx.runId,
        epoch: ctx.epoch,
        controlCommandId: ctx.control ? ctx.control.commandId || null : null,
        control: ctx.control || null,
        reason: retryReason(safeKind, ctx.control),
      },
    };
  }
  const elig = controlEligibility(task, safeKind);
  if (!elig.eligible) return { error: { code: elig.denial, key: "wbControlErrorState", params: {} } };
  return {
    pending: {
      taskId: task.taskId,
      kind: safeKind,
      retry: false,
      expectedTaskRev: String(task.rev || ""),
      runId: elig.runId,
      epoch: elig.epoch,
      controlCommandId: null,
      control: null,
      reason: CONTROL_REASONS[safeKind] || "",
    },
  };
}

export function createControlActions({
  stage3bTaskState, renderWorkbenchControls, openConfirmDialog, workbenchTask,
  refreshStage3bAfterMutation, bridge,
}) {
  function invalidateStaleControlConfirmation(task) {
    const per = stage3bTaskState(task).control;
    if (!per.pending) return;
    const pending = per.pending;
    const retry = Boolean(pending.retry);
    let valid = pending.taskId === task.taskId && pending.expectedTaskRev === String(task.rev || "");
    if (valid && retry) {
      const ctx = retryableStopping(task);
      valid = Boolean(ctx) && pending.runId === ctx.runId && pending.epoch === ctx.epoch && (pending.controlCommandId || null) === (ctx.control ? ctx.control.commandId || null : null);
    } else if (valid) {
      const elig = controlEligibility(task, pending.kind);
      valid = elig.eligible && pending.runId === elig.runId && pending.epoch === elig.epoch;
    }
    if (!valid) {
      per.pending = null;
      per.error = { code: "STALE_CONFIRM", key: "wbControlConfirmStale", params: {} };
    }
  }

  function openControlConfirmDialog(task, kind, { retry = false } = {}) {
    const per = stage3bTaskState(task).control;
    if (!task || per.inFlight) return Promise.resolve({ confirmed: false });
    per.error = null;
    per.notice = null;
    const built = buildControlPending(task, kind, { retry });
    if (built.error) {
      per.error = built.error;
      renderWorkbenchControls(task);
      wbFocusNode("consoleControlError");
      return Promise.resolve({ confirmed: false });
    }
    const pending = built.pending;
    const label = controlConfirmLabel(pending);
    const defaultReason = pending.reason || "";
    const destructive = pending.kind === "CANCEL_RUN";
    const shortConsequence = pending.retry
      ? t("confirmControlConsequenceRetry", { runId: pending.runId, epoch: pending.epoch })
      : t(pending.kind === "CANCEL_RUN" ? "confirmControlConsequenceCancel" : pending.kind === "REQUEST_REPLAN" ? "confirmControlConsequenceReplan" : "confirmControlConsequenceStop");
    const captured = { ...pending };
    const originButton = byId(
      retry
        ? pending.kind === "CANCEL_RUN"
          ? "consoleControlRetryCancel"
          : "consoleControlRetryStop"
        : pending.kind === "CANCEL_RUN"
          ? "consoleControlCancel"
          : pending.kind === "REQUEST_REPLAN"
            ? "consoleControlReplan"
            : "consoleControlStop"
    );
    return openConfirmDialog(
      {
        title: t("confirmControlTitle", { action: label }),
        summary: t("confirmControlSummary", { taskId: task.taskId, runId: pending.runId, epoch: pending.epoch }),
        consequences: [shortConsequence, t("confirmControlConsequenceShared")],
        confirmLabel: label,
        cancelLabel: t("confirmCancel"),
        danger: destructive,
        reason: {
          label: t("confirmControlReasonLabel"),
          hint: t("confirmControlReasonDefaultHint", { reason: defaultReason || "—" }),
          required: false,
          maxLength: 240,
          value: defaultReason,
          placeholder: defaultReason || t("confirmControlReasonLabel"),
        },
        initialFocus: "auto",
        submitAttrs: {
          "data-confirm-kind": "control-command",
          "data-control-kind": pending.kind,
          "data-retry": pending.retry ? "true" : "false",
          "data-destructive": destructive ? "true" : "false",
          "data-confirm-verb": label,
        },
      },
      {
        fallbackFocus: originButton ? originButton.id : "consoleControlsTitle",
        isStale: () => {
          const now = workbenchTask();
          return !now || controlPendingStale(now, captured);
        },
        staleRefresh: async () => {
          await refreshStage3bAfterMutation({ reloadExtras: false });
        },
        onConfirm: async (values) => {
          const reason = values.reason || pending.reason || defaultReason;
          const outcome = await executeControlCommand(task, pending, reason);
          if (outcome && outcome.ok) return { ok: true, notice: outcome.notice };
          if (outcome && outcome.stale) return { ok: false, stale: true, error: outcome.error || t("confirmErrorStale") };
          return { ok: false, error: (outcome && outcome.error) || t("confirmErrorGeneric") };
        },
        afterClose: () => {
          const target = byId("consoleControlNotice") || originButton || byId("consoleControlsTitle");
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
  }

  async function executeControlCommand(task, pending, reason) {
    const per = stage3bTaskState(task).control;
    if (per.inFlight || !pending) return { ok: false, error: t("confirmErrorGeneric"), stale: false };
    if (controlPendingStale(task, pending)) return { ok: false, error: t("wbControlConfirmStale"), stale: true };
    const spec = controlSubmitSpec(task, pending.kind, reason, { retry: Boolean(pending.retry) });
    if (!spec.body || !spec.key) {
      return { ok: false, error: t("wbControlErrorState", { message: spec.error || "invalid control request" }), stale: false };
    }
    const seq = per.requestSeq + 1;
    per.requestSeq = seq;
    per.inFlight = true;
    per.error = null;
    per.notice = null;
    per.pending = { ...pending, reason };
    renderWorkbenchControls(task);
    let result;
    try {
      result = await bridge.api(`/v1/tasks/${encodeURIComponent(task.taskId)}/commands`, {
        method: "POST",
        body: spec.body,
        idempotencyKey: spec.key,
      });
    } catch (error) {
      if (seq !== per.requestSeq || !workbenchTask() || workbenchTask().taskId !== task.taskId) return { ok: false, error: t("confirmErrorStale"), stale: true };
      const mapped = controlErrorInfo(error);
      const errorObj = { code: mapped.code, key: mapped.key, params: mapped.params };
      per.inFlight = false;
      per.pending = null;
      per.error = errorObj;
      renderWorkbenchControls(task);
      if (mapped.refresh) {
        await refreshStage3bAfterMutation({ reloadExtras: false });
        if (seq === per.requestSeq) renderWorkbenchControls(task);
      }
      return { ok: false, code: mapped.code, message: t(errorObj.key, errorObj.params), stale: Boolean(mapped.refresh) };
    }
    if (seq !== per.requestSeq || !workbenchTask() || workbenchTask().taskId !== task.taskId) return { ok: false, error: t("confirmErrorStale"), stale: true };
    const status = upperCode(result && result.status, 32) || "PENDING";
    const commandId = result && result.commandId ? String(result.commandId) : "—";
    const noticeKey = pending.retry ? "wbControlQueuedRetry" : pending.kind === "CANCEL_RUN" ? "wbControlQueuedCancel" : pending.kind === "REQUEST_REPLAN" ? "wbControlQueuedReplan" : "wbControlQueuedStop";
    await refreshStage3bAfterMutation({ reloadExtras: true });
    if (seq !== per.requestSeq) return { ok: false, error: t("confirmErrorStale"), stale: true };
    per.inFlight = false;
    per.pending = null;
    per.error = null;
    per.notice = {
      key: noticeKey,
      params: pending.retry ? { status, commandId } : { status },
    };
    const active = workbenchTask();
    if (active) renderWorkbenchControls(active);
    return { ok: true, notice: per.notice };
  }

  return { openControlConfirmDialog };
}
