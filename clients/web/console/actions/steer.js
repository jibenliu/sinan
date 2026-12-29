import { byId, el } from "../core/dom.js";
import {
  steerBody, prepareSteerAttempt, steerErrorInfo, steerEligibility, taskEpoch,
  STEER_MAX_LENGTH,
} from "../core/stage3b.js";
import { upperCode } from "../core/workbench.js";
import { wbPhaseText, wbFocusNode } from "../panels/common.js";
import { steerValidationInfo } from "../panels/steer.js";
import { t } from "../shell/language.js";

export function createSteerActions({
  stage3bTaskState, renderWorkbenchSteer, bridge, workbenchTask,
  refreshStage3bAfterMutation, openConfirmDialog,
}) {
  async function executeSteerCommand(task, raw) {
    const per = stage3bTaskState(task).steer;
    if (per.inFlight) return { ok: false, error: t("confirmErrorGeneric"), stale: false };
    const validation = steerBody(task, raw);
    if (validation.error) {
      const info = steerValidationInfo(task, raw);
      return { ok: false, error: t(info.key, info.params), stale: false };
    }
    const { attempt, serial } = prepareSteerAttempt(per.attempt, task, raw, per.serial);
    per.attempt = attempt;
    per.serial = serial;
    per.touched = true;
    per.instruction = raw;
    per.validationText = "";
    per.error = null;
    per.notice = null;
    const seq = per.requestSeq + 1;
    per.requestSeq = seq;
    per.inFlight = true;
    renderWorkbenchSteer(task);
    let result;
    try {
      result = await bridge.api(`/v1/tasks/${encodeURIComponent(task.taskId)}/commands`, {
        method: "POST",
        body: validation.body,
        idempotencyKey: attempt.key,
      });
    } catch (error) {
      if (seq !== per.requestSeq || !workbenchTask() || workbenchTask().taskId !== task.taskId) return { ok: false, error: t("confirmErrorStale"), stale: true };
      const mapped = steerErrorInfo(error);
      const errorObj = { code: mapped.code, key: mapped.key, params: mapped.params };
      per.inFlight = false;
      per.error = errorObj;
      renderWorkbenchSteer(task);
      if (mapped.refresh) {
        await refreshStage3bAfterMutation({ reloadExtras: false });
        if (seq === per.requestSeq) renderWorkbenchSteer(task);
      }
      return { ok: false, code: mapped.code, message: t(errorObj.key, errorObj.params), stale: Boolean(mapped.refresh) };
    }
    if (seq !== per.requestSeq || !workbenchTask() || workbenchTask().taskId !== task.taskId) return { ok: false, error: t("confirmErrorStale"), stale: true };
    const status = upperCode(result && result.status, 32) || "PENDING";
    const commandId = result && result.commandId ? String(result.commandId) : "—";
    attempt.accepted = true;
    await refreshStage3bAfterMutation({ reloadExtras: true });
    if (seq !== per.requestSeq) return { ok: false, error: t("confirmErrorStale"), stale: true };
    per.inFlight = false;
    per.error = null;
    per.instruction = "";
    per.touched = false;
    per.notice = { key: "wbSteerNotice", params: { commandId, status } };
    const active = workbenchTask();
    if (active) renderWorkbenchSteer(active);
    return { ok: true, notice: per.notice };
  }

  function openSteerConfirm(task) {
    if (!task) return Promise.resolve({ confirmed: false });
    const per = stage3bTaskState(task).steer;
    if (per.inFlight) return Promise.resolve({ confirmed: false });
    const elig = steerEligibility(task);
    if (!elig.eligible) {
      per.error = { code: elig.denial || "NOT_ELIGIBLE", key: "wbSteerUnavailable", params: { phase: wbPhaseText(task.phase) } };
      renderWorkbenchSteer(task);
      wbFocusNode("consoleSteerError");
      return Promise.resolve({ confirmed: false });
    }
    const input = byId("consoleSteerInput");
    const raw = input ? String(input.value || "") : per.instruction || "";
    per.instruction = raw;
    const validation = steerBody(task, raw);
    if (validation.error) {
      const info = steerValidationInfo(task, raw);
      const msg = t(info.key, info.params);
      per.validationText = msg;
      per.error = { code: info.code, key: info.key, params: info.params };
      renderWorkbenchSteer(task);
      const v = byId("consoleSteerValidation");
      if (v) v.textContent = msg;
      wbFocusNode("consoleSteerValidation");
      return Promise.resolve({ confirmed: false });
    }
    const captured = {
      taskId: task.taskId,
      rev: String(task.rev || ""),
      phase: String(task.phase || ""),
      runId: String(task.currentRunId || ""),
      epoch: String(taskEpoch(task) || ""),
    };
    const echoNode = el("p", { className: "ac-wb-hint", id: "consoleConfirmSteerText", text: t("confirmSteerContent") });
    const promise = openConfirmDialog(
      {
        title: t("confirmSteerTitle"),
        summary: t("confirmSteerSummary", { taskId: task.taskId, runId: captured.runId || "—", epoch: captured.epoch || "—" }),
        consequences: [t("confirmSteerConsequence1"), t("confirmSteerConsequence2")],
        confirmLabel: t("confirmSteerVerb"),
        cancelLabel: t("confirmCancel"),
        danger: false,
        reason: {
          label: t("confirmSteerInstructionLabel", { max: STEER_MAX_LENGTH }),
          hint: t("confirmSteerInstructionHint"),
          required: true,
          maxLength: STEER_MAX_LENGTH,
          value: raw,
          placeholder: t("wbSteerPlaceholder"),
        },
        initialFocus: "auto",
        contentNodes: [echoNode],
        submitAttrs: {
          "data-confirm-kind": "steer",
          "data-destructive": "false",
          "data-confirm-verb": t("confirmSteerVerb"),
        },
      },
      {
        fallbackFocus: "consoleSteerSend",
        isStale: () => {
          const now = workbenchTask();
          if (!now) return true;
          return (
            String(now.taskId || "") !== captured.taskId ||
            String(now.rev || "") !== captured.rev ||
            String(now.phase || "") !== captured.phase ||
            String(now.currentRunId || "") !== captured.runId ||
            String(taskEpoch(now) || "") !== captured.epoch ||
            !steerEligibility(now).eligible
          );
        },
        staleRefresh: async () => {
          await refreshStage3bAfterMutation({ reloadExtras: false });
        },
        onConfirm: async (values) => {
          const instruction = values.reason || "";
          const outcome = await executeSteerCommand(task, instruction);
          if (outcome && outcome.ok) return { ok: true, notice: outcome.notice };
          if (outcome && outcome.stale) return { ok: false, stale: true, error: outcome.error || t("confirmErrorStale") };
          return { ok: false, error: (outcome && outcome.error) || t("confirmErrorGeneric") };
        },
        afterClose: () => {
          const target = byId("consoleSteerNotice") || byId("consoleSteerSend") || byId("consoleSteerInput") || byId("consoleSteerTitle");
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
    return promise;
  }

  async function sendSteer(task) {
    return openSteerConfirm(task);
  }

  return { openSteerConfirm };
}
