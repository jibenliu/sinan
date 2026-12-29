import { byId, el } from "../core/dom.js";
import {
  latestHardControl, controlReceipt, retryableStopping, taskEpoch, controlEligibility,
} from "../core/stage3b.js";
import { uiButton } from "../core/ui.js";
import { upperCode, singleLine as wbSingleLine } from "../core/workbench.js";
import { wbPhaseText, wbBadge, stage3bNoticeBox, stage3bNoticeText, stage3bErrorBox } from "./common.js";
import { capturePanelsSnapshot, restorePanelsSnapshot } from "./focus.js";
import { phaseTone, appendClean, replaceChildrenClean } from "../shell/dom.js";
import { t, locale } from "../shell/language.js";

/* --------------------------------------------------------------- Controls */

function controlKindLabelNative(kind) {
  const code = upperCode(kind, 32);
  if (code === "REQUEST_STOP") return t("wbControlStop");
  if (code === "CANCEL_RUN") return t("wbControlCancel");
  if (code === "REQUEST_REPLAN") return t("wbControlReplan");
  return code || "—";
}

function controlReceiptStatusText(status) {
  const code = upperCode(status, 32);
  const key = `wbControlStatus${code}`;
  const map = {
    PENDING: "wbControlStatusPENDING",
    DELIVERED: "wbControlStatusDELIVERED",
    ACCEPTED: "wbControlStatusACCEPTED",
    APPLIED: "wbControlStatusAPPLIED",
    REJECTED: "wbControlStatusREJECTED",
    UNSUPPORTED: "wbControlStatusUNSUPPORTED",
    UNKNOWN: "wbControlStatusUNKNOWN",
    EXPIRED: "wbControlStatusEXPIRED",
  };
  return map[code] ? t(map[code]) : t("wbControlStatusUNKNOWN");
}

function controlStateInfoNative(task) {
  const phase = upperCode(task && task.phase, 32) || "UNKNOWN";
  const hard = latestHardControl(task);
  const receipt = controlReceipt(task);
  const retry = retryableStopping(task);
  if (phase === "STOPPING") {
    if (receipt && receipt.degraded) {
      return { tone: receipt.status === "REJECTED" ? "error" : "warning", text: t("wbControlStateSTOPPING_DEGRADED", { status: controlReceiptStatusText(receipt.status) }), retry };
    }
    return { tone: "waiting", text: t("wbControlStateSTOPPING"), retry };
  }
  if (phase === "CANCELLED") return { tone: "done", text: t("wbControlStateCANCELLED") };
  if (phase === "BLOCKED") return { tone: "blocked", text: t("wbControlStateBLOCKED") };
  if (phase === "DONE") return { tone: "done", text: t("wbControlStateDONE") };
  if (phase === "QUEUED") return { tone: "idle", text: t("wbControlStateQUEUED") };
  if (retry) {
    return { tone: "waiting", text: t("wbControlStateSTOPPING"), retry };
  }
  if (hard && hard.kind === "REQUEST_REPLAN" && hard.status && ["PENDING", "DELIVERED", "ACCEPTED"].includes(upperCode(hard.status, 32))) {
    return { tone: "waiting", text: t("wbControlStateWAITING_REPLAN") };
  }
  const epoch = taskEpoch(task);
  if (task && task.currentRunId && epoch) {
    return { tone: "idle", text: t("wbControlStatePhase", { phase: wbPhaseText(phase), runId: task.currentRunId, epoch }) };
  }
  return { tone: "idle", text: t("wbControlStateNoRun", { phase: wbPhaseText(phase) }) };
}

function controlDenialText(denial) {
  const code = upperCode(denial, 40);
  const map = {
    PHASE_NOT_ALLOWED: "wbControlDenialPHASE_NOT_ALLOWED",
    NO_ACTIVE_RUN: "wbControlDenialNO_ACTIVE_RUN",
    NO_EPOCH: "wbControlDenialNO_EPOCH",
    BUSY: "wbControlDenialBUSY",
    IN_FLIGHT: "wbControlDenialIN_FLIGHT",
    RETRY_REQUIRED: "wbControlDenialRETRY_REQUIRED",
  };
  return map[code] ? t(map[code]) : code;
}

function controlPendingStale(task, pending) {
  if (!task || !pending) return true;
  if (pending.taskId !== task.taskId) return true;
  if (pending.expectedTaskRev !== String(task.rev || "")) return true;
  if (pending.retry) {
    const ctx = retryableStopping(task);
    if (!ctx) return true;
    if (pending.runId !== ctx.runId || pending.epoch !== ctx.epoch) return true;
    if ((pending.controlCommandId || null) !== (ctx.control ? ctx.control.commandId || null : null)) return true;
    return false;
  }
  const elig = controlEligibility(task, pending.kind);
  return !elig.eligible || pending.runId !== elig.runId || pending.epoch !== elig.epoch;
}

function controlConfirmLabel(pending) {
  if (pending.retry) return pending.kind === "CANCEL_RUN" ? t("confirmControlVerbRetryCancel") : t("confirmControlVerbRetryStop");
  if (pending.kind === "CANCEL_RUN") return t("confirmControlVerbCancel");
  if (pending.kind === "REQUEST_REPLAN") return t("confirmControlVerbReplan");
  return t("confirmControlVerbStop");
}

function controlConfirmText(task, pending) {
  if (pending.retry) {
    return t(pending.kind === "CANCEL_RUN" ? "wbControlConfirmRetryCancel" : "wbControlConfirmRetryStop", {
      taskId: task.taskId,
      runId: pending.runId,
      epoch: pending.epoch,
      commandId: (pending.control && pending.control.commandId) || "—",
      status: (pending.control && pending.control.status) || "UNKNOWN",
    });
  }
  return t(pending.kind === "CANCEL_RUN" ? "wbControlConfirmCancelRun" : pending.kind === "REQUEST_REPLAN" ? "wbControlConfirmReplan" : "wbControlConfirmStop", {
    taskId: task.taskId,
    runId: pending.runId,
    epoch: pending.epoch,
  });
}

export { controlConfirmLabel, controlPendingStale, controlKindLabelNative, controlReceiptStatusText };

export function createControlPanel({ readWorkspace, getDraftState, stage3bTaskState, rememberTaskPanel }) {
  function controlRenderSignature(task) {
    const state = readWorkspace();
    if (!getDraftState()) return "";
    const per = stage3bTaskState(task).control;
    const hard = latestHardControl(task);
    const retry = retryableStopping(task);
    return JSON.stringify({
      locale: locale,
      actor: state.actor,
      taskId: task.taskId,
      rev: task.rev,
      phase: task.phase,
      runId: task.currentRunId || "",
      epoch: taskEpoch(task),
      control: hard ? [hard.commandId, hard.kind, hard.status, hard.expectedPhase, hard.reason, hard.updatedAt || "", hard.nativeReceipt || null] : null,
      retry: retry ? [retry.control ? retry.control.commandId : "", retry.epoch, retry.runId] : null,
      state: [per.inFlight, per.pending ? [per.pending.kind, per.pending.retry, per.pending.reason, per.pending.expectedTaskRev, per.pending.runId, per.pending.epoch] : null, per.error, per.notice],
    });
  }

  function renderWorkbenchControls(task) {
    const container = byId("consoleControls");
    if (!container) return;
    const per = stage3bTaskState(task).control;
    const signature = controlRenderSignature(task);
    if (container.childElementCount && getDraftState().sectionKeys.controls === signature) {
      container.hidden = false;
      return;
    }
    const snapshot = capturePanelsSnapshot(container);
    const phase = upperCode(task.phase, 32) || "UNKNOWN";
    const hard = latestHardControl(task);
    const receipt = controlReceipt(task);
    const retry = retryableStopping(task);
    const stateInfo = controlStateInfoNative(task);
    const kinds = ["REQUEST_STOP", "CANCEL_RUN", "REQUEST_REPLAN"];
    const eligibleKinds = kinds.filter((kind) => controlEligibility(task, kind).eligible);
    const anyAvailable = eligibleKinds.length > 0 || Boolean(retry);
    const busy = hard && ["PENDING", "DELIVERED", "ACCEPTED"].includes(upperCode(hard.status, 32)) ? hard : null;
    const body = [];
    container.dataset.phase = phase;
    container.dataset.available = anyAvailable ? "true" : "false";
    body.push(
      el("div", { className: "ac-wb-head" }, [
        el("h2", { className: "ac-wb-title", id: "consoleControlsTitle", text: t("wbControlsTitle") }),
        wbBadge(wbPhaseText(phase), phaseTone(phase)),
        receipt ? wbBadge(receipt.status, receipt.status === "APPLIED" ? "done" : receipt.degraded ? "warning" : "waiting") : null,
      ].filter(Boolean))
    );
    body.push(el("p", { className: "ac-wb-hint", id: "consoleControlsNote", text: t("wbControlsNote") }));
    body.push(el("p", {
      className: `ac-wb-callout ac-wb-callout-${stateInfo.tone}`,
      id: "consoleControlPhase",
      // When no action is available, #consoleControlsUnavailable is the single
      // visible message; the phase callout stays in the DOM (data-phase for
      // readers) but hidden so DONE/BLOCKED do not repeat "unavailable".
      attrs: { role: "status", "data-phase": phase, "data-tone": stateInfo.tone, hidden: !anyAvailable },
      text: stateInfo.text,
    }));
    if (busy) {
      body.push(el("p", { className: "ac-wb-alert ac-notice", id: "consoleControlsBusy", attrs: { role: "status", "data-busy": "true", "data-command-id": busy.commandId || "", "data-tone": "warning" }, text: t("wbControlsBusy", { commandId: busy.commandId || "—", kind: controlKindLabelNative(busy.kind), status: controlReceiptStatusText(busy.status || "UNKNOWN") }) }));
    }
    if (!anyAvailable) {
      // Stage 6B: no disabled/ineligible controls and no form fields remain.
      body.push(el("p", {
        className: "ac-wb-empty ac-state-unavailable",
        id: "consoleControlsUnavailable",
        attrs: { "data-phase": phase, "data-state": "unavailable" },
        text: t("wbControlsNone"),
      }));
    } else {
      if (eligibleKinds.length) {
        const actionRow = el("div", { className: "ac-wb-actions ac-wb-control-actions", id: "consoleControlActions" });
        for (const kind of eligibleKinds) {
          const label = kind === "REQUEST_STOP" ? t("wbControlStop") : kind === "CANCEL_RUN" ? t("wbControlCancel") : t("wbControlReplan");
          const id = kind === "REQUEST_STOP" ? "consoleControlStop" : kind === "CANCEL_RUN" ? "consoleControlCancel" : "consoleControlReplan";
          actionRow.append(
            uiButton({
              id,
              label,
              variant: kind === "CANCEL_RUN" ? "danger" : "secondary",
              size: "md",
              disabled: Boolean(per.inFlight),
              attrs: {
                "data-wb-action": "control-open",
                "data-control-kind": kind,
                "data-retry": "false",
                "data-focus-key": `control-open:${kind}`,
              },
            })
          );
        }
        body.push(actionRow);
      }
      if (retry) {
        const retryRow = el("div", { className: "ac-wb-control-retry", id: "consoleControlRetry", attrs: { "data-retryable": "true" } });
        retryRow.append(
          el("p", { className: "ac-wb-hint", text: t("wbControlRetryHint") }),
          el("div", { className: "ac-wb-actions" }, [
            uiButton({
              id: "consoleControlRetryStop",
              label: t("wbControlRetryStop"),
              variant: "secondary",
              size: "md",
              disabled: Boolean(per.inFlight),
              attrs: {
                "data-wb-action": "control-retry",
                "data-control-kind": "REQUEST_STOP",
                "data-retry": "true",
                "data-focus-key": "control-retry:REQUEST_STOP",
              },
            }),
            uiButton({
              id: "consoleControlRetryCancel",
              label: t("wbControlRetryCancel"),
              variant: "danger",
              size: "md",
              disabled: Boolean(per.inFlight),
              attrs: {
                "data-wb-action": "control-retry",
                "data-control-kind": "CANCEL_RUN",
                "data-retry": "true",
                "data-focus-key": "control-retry:CANCEL_RUN",
              },
            }),
          ])
        );
        body.push(retryRow);
      }
      body.push(el("p", { className: "ac-wb-hint", id: "consoleControlSubmitHint", text: t("wbControlSubmitHint") }));
    }
    // Latest receipt, compact (details collapsed when extra fields exist).
    if (receipt) {
      const box = el("div", {
        className: "ac-wb-control-receipt ac-receipt-compact",
        id: "consoleControlReceipt",
        attrs: { "data-status": receipt.status, "data-kind": receipt.kind, "data-command-id": receipt.commandId },
      });
      appendClean(box,
        el("p", { className: "ac-receipt-line" }, [
          el("strong", { text: `${t("wbControlReceiptTitle")}: ` }),
          el("span", { attrs: { "data-wb-control-receipt": "status" }, text: controlReceiptStatusText(receipt.status) }),
          el("span", { text: ` · ${controlKindLabelNative(receipt.kind)} · ${receipt.commandId || "—"} · ${receipt.expectedPhase || "—"} · ${receipt.updatedAt || receipt.createdAt || "—"}` }),
        ])
      );
      if (receipt.reason || receipt.nativeReceipt) {
        box.append(
          el("details", { className: "ac-disclosure ac-receipt-details", attrs: { "data-wb-disclosure": "control-receipt" } }, [
            el("summary", { className: "ac-disclosure-summary", text: t("wbControlReceiptTitle") }),
            el("div", { className: "ac-disclosure-body" }, [
              receipt.reason ? el("p", { className: "ac-wb-hint", text: `reason: ${wbSingleLine(receipt.reason, 240)}` }) : null,
              receipt.nativeReceipt ? el("p", { className: "ac-wb-hint", text: `receipt: ${wbSingleLine(JSON.stringify(receipt.nativeReceipt), 240)}` }) : null,
            ].filter(Boolean)),
          ])
        );
      }
      body.push(box);
    }
    body.push(el("p", { className: "ac-wb-status", id: "consoleControlStatus", attrs: { role: "status", "aria-live": "polite", tabindex: "-1" }, text: per.inFlight ? t("wbControlConfirmSubmit", { action: per.pending ? controlKindLabelNative(per.pending.kind) : "" }) + "…" : "" }));
    body.push(stage3bNoticeBox("consoleControlNotice", stage3bNoticeText(per.notice)));
    body.push(stage3bErrorBox("consoleControlError", "wbControlErrorTitle", per.error));
    container.hidden = false;
    replaceChildrenClean(container, ...body);
    rememberTaskPanel("controls", signature);
    restorePanelsSnapshot(container, snapshot);
  }

  return { renderWorkbenchControls };
}
