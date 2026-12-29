import { byId } from "../core/dom.js";
import { holdEligibility, holdRequestBody, holdIdempotencyKey, mapHoldError } from "../core/workbench.js";
import { wbPhaseText, wbFocusNode } from "../panels/common.js";
import { t } from "../shell/language.js";

export function createHoldActions({
  getWorkbench, renderWorkbench, bridge, refreshWorkbenchAfterMutation, openConfirmDialog,
  workbenchTask,
}) {
  async function executeWorkbenchHold(task, rawReason) {
    if (!task || getWorkbench().hold.inFlight) return { ok: false, error: t("confirmErrorGeneric"), stale: false };
    if (!holdEligibility(task).available) return { ok: false, error: t("wbHoldUnavailable", { phase: wbPhaseText(task.phase) }), stale: true };
    const body = holdRequestBody(task, rawReason);
    const idempotencyKey = holdIdempotencyKey(task);
    if (!body || !idempotencyKey) return { ok: false, error: t("confirmErrorGeneric"), stale: false };
    const seq = getWorkbench().hold.requestSeq + 1;
    getWorkbench().hold = {
      inFlight: true,
      reason: rawReason,
      reasonTouched: true,
      error: null,
      notice: null,
      requestSeq: seq,
    };
    renderWorkbench();
    let result;
    try {
      result = await bridge.api(`/v1/tasks/${encodeURIComponent(task.taskId)}/hold`, { method: "POST", body, idempotencyKey });
    } catch (error) {
      if (seq !== getWorkbench().hold.requestSeq) return { ok: false, error: t("confirmErrorStale"), stale: true };
      const mapped = mapHoldError(error);
      const errorObj = { code: mapped.code, key: mapped.key, params: mapped.params || {} };
      getWorkbench().hold = { ...getWorkbench().hold, inFlight: false, error: errorObj, notice: null };
      renderWorkbench();
      if (mapped.refresh) {
        await refreshWorkbenchAfterMutation({});
      }
      renderWorkbench();
      return { ok: false, code: mapped.code, message: t(errorObj.key, errorObj.params), stale: Boolean(mapped.refresh) };
    }
    if (seq !== getWorkbench().hold.requestSeq) return { ok: false, error: t("confirmErrorStale"), stale: true };
    await refreshWorkbenchAfterMutation({});
    if (seq !== getWorkbench().hold.requestSeq) return { ok: false, error: t("confirmErrorStale"), stale: true };
    getWorkbench().hold = {
      inFlight: false,
      reason: rawReason,
      reasonTouched: true,
      error: null,
      notice: {
        key: "wbHoldAccepted",
        params: { phase: result && result.phase ? result.phase : "", rev: result && result.rev ? result.rev : "" },
      },
      requestSeq: seq,
    };
    renderWorkbench();
    return { ok: true, notice: getWorkbench().hold.notice };
  }

  function openHoldConfirm(task) {
    if (!task || getWorkbench().hold.inFlight) return Promise.resolve({ confirmed: false });
    const info = holdEligibility(task);
    if (!info.available) {
      getWorkbench().hold.error = { code: "HOLD_REQUIRES_RUNNING", key: "wbHoldUnavailable", params: { phase: wbPhaseText(task.phase) } };
      renderWorkbench();
      wbFocusNode("consoleHoldError");
      return Promise.resolve({ confirmed: false });
    }
    const phase = info.phase || task.phase;
    const captured = { taskId: task.taskId, rev: String(task.rev || ""), phase: String(task.phase || "") };
    const defaultReason = getWorkbench().hold.reasonTouched ? getWorkbench().hold.reason : "manual policy hold";
    return openConfirmDialog(
      {
        title: t("confirmHoldTitle"),
        summary: t("confirmHoldSummary", { taskId: task.taskId, phase: wbPhaseText(phase) }),
        consequences: [t("confirmHoldConsequence1", { phase: wbPhaseText(phase) }), t("confirmHoldConsequence2"), t("confirmHoldConsequence3")],
        confirmLabel: t("confirmHoldVerb"),
        cancelLabel: t("confirmCancel"),
        danger: false,
        reason: {
          label: t("confirmHoldReasonLabel"),
          hint: t("confirmHoldReasonHint"),
          required: false,
          maxLength: 200,
          value: defaultReason,
          placeholder: "manual policy hold",
        },
        initialFocus: "auto",
        submitAttrs: {
          "data-confirm-kind": "hold",
          "data-destructive": "false",
          "data-confirm-verb": t("confirmHoldVerb"),
        },
      },
      {
        fallbackFocus: "consoleHoldButton",
        isStale: () => {
          const now = workbenchTask();
          if (!now) return true;
          const nowInfo = holdEligibility(now);
          return (
            String(now.taskId || "") !== captured.taskId ||
            String(now.rev || "") !== captured.rev ||
            String(now.phase || "") !== captured.phase ||
            !nowInfo.available
          );
        },
        staleRefresh: async () => {
          await refreshWorkbenchAfterMutation({});
        },
        onConfirm: async (values) => {
          const outcome = await executeWorkbenchHold(task, values.reason);
          if (outcome && outcome.ok) return { ok: true, notice: outcome.notice };
          if (outcome && outcome.stale) return { ok: false, stale: true, error: outcome.message || t("confirmErrorStale") };
          return { ok: false, error: (outcome && outcome.message) || t("confirmErrorGeneric") };
        },
        afterClose: () => {
          const target = byId("consoleHoldNotice") || byId("consoleHoldButton") || byId("consoleHoldUnavailable");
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

  return { openHoldConfirm };
}
