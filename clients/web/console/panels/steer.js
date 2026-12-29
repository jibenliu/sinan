import { byId, el } from "../core/dom.js";
import { normalizeMultilineText } from "../core/goal.js";
import {
  steerEligibility, steerReceipt, taskEpoch, STEER_KIND, STEER_MAX_LENGTH, steerBody,
  latestHardControl, latestSteerControl, STEER_PHASES, controlEligibility,
} from "../core/stage3b.js";
import { uiField, uiButton } from "../core/ui.js";
import { upperCode, singleLine as wbSingleLine } from "../core/workbench.js";
import { wbBadge, wbPhaseText, stage3bNoticeBox, stage3bNoticeText, stage3bErrorBox } from "./common.js";
import { controlKindLabelNative, controlReceiptStatusText } from "./control.js";
import { capturePanelsSnapshot, restorePanelsSnapshot } from "./focus.js";
import { phaseTone, appendClean, replaceChildrenClean } from "../shell/dom.js";
import { t, locale } from "../shell/language.js";

/* legacy wrappers removed in Stage 6B: inline control confirm replaced by the shared dialog */

/* ------------------------------------------------------------------ Steer */

function steerReceiptStatusText(receipt) {
  const code = upperCode(receipt && receipt.status, 32) || "UNKNOWN";
  const detail = receipt && receipt.detail ? ` (${receipt.detail})` : "";
  const map = {
    PENDING: "wbSteerStatusPENDING",
    DELIVERED: "wbSteerStatusDELIVERED",
    ACCEPTED: "wbSteerStatusACCEPTED",
    APPLIED: "wbSteerStatusAPPLIED",
    REJECTED: "wbSteerStatusREJECTED",
    UNSUPPORTED: "wbSteerStatusUNSUPPORTED",
    UNKNOWN: "wbSteerStatusUNKNOWN",
  };
  const key = map[code] || "wbSteerStatusUNKNOWN";
  return key === "wbSteerStatusPENDING" || key === "wbSteerStatusDELIVERED" || key === "wbSteerStatusACCEPTED"
    ? t(key)
    : t(key, { detail });
}

function steerValidationInfo(task, raw) {
  const validation = steerBody(task, raw);
  if (!validation.error) return { error: "" };
  const code = validation.error;
  if (code === "EMPTY") return { code, key: "wbSteerValidationEmpty", params: {} };
  if (code === "NUL") return { code, key: "wbSteerValidationNul", params: {} };
  if (code === "TOO_LONG") return { code, key: "wbSteerValidationLong", params: { count: normalizeMultilineText(raw).trim().length, max: STEER_MAX_LENGTH } };
  if (code === "HARD_BUSY" || code === "STEER_BUSY") {
    const busy = code === "HARD_BUSY" ? latestHardControl(task) : latestSteerControl(task);
    return {
      code,
      key: "wbSteerBusy",
      params: { kind: controlKindLabelNative(busy ? busy.kind || STEER_KIND : STEER_KIND), commandId: (busy && busy.commandId) || "—", status: controlReceiptStatusText((busy && busy.status) || "UNKNOWN") },
    };
  }
  return { code, key: "wbSteerUnavailable", params: { phase: wbPhaseText(task.phase) } };
}

export { steerValidationInfo };

export function createSteerPanel({ readWorkspace, getDraftState, stage3bTaskState, rememberTaskPanel }) {
  function steerRenderSignature(task) {
    const state = readWorkspace();
    if (!getDraftState()) return "";
    const per = stage3bTaskState(task).steer;
    const elig = steerEligibility(task);
    const receipt = steerReceipt(task);
    return JSON.stringify({
      locale: locale,
      actor: state.actor,
      taskId: task.taskId,
      rev: task.rev,
      phase: task.phase,
      runId: task.currentRunId || "",
      epoch: taskEpoch(task),
      elig: [elig.eligible, elig.denial, elig.hardBusy ? elig.hardBusy.commandId : "", elig.hardBusy ? elig.hardBusy.status : "", elig.steerBusy ? elig.steerBusy.commandId : "", elig.steerBusy ? elig.steerBusy.status : ""],
      receipt: receipt ? [receipt.commandId, receipt.status, receipt.detail, receipt.updatedAt || ""] : null,
      state: [per.inFlight, per.error, per.notice],
    });
  }

  function renderWorkbenchSteer(task) {
    const container = byId("consoleSteer");
    if (!container) return;
    const per = stage3bTaskState(task).steer;
    const signature = steerRenderSignature(task);
    if (container.childElementCount && getDraftState().sectionKeys.steer === signature) {
      container.hidden = false;
      return;
    }
    const snapshot = capturePanelsSnapshot(container);
    const elig = steerEligibility(task);
    const receipt = steerReceipt(task);
    const canEdit = elig.eligible && !per.inFlight;
    const busy = elig.hardBusy || elig.steerBusy;
    const body = [];
    container.dataset.phase = String(task.phase || "");
    container.dataset.available = elig.eligible ? "true" : "false";
    body.push(
      el("div", { className: "ac-wb-head" }, [
        el("h2", { className: "ac-wb-title", id: "consoleSteerTitle", text: t("wbSteerTitle") }),
        wbBadge(wbPhaseText(task.phase), phaseTone(task.phase)),
        receipt ? wbBadge(receipt.status, receipt.status === "APPLIED" ? "done" : ["REJECTED"].includes(receipt.status) ? "blocked" : "waiting") : null,
      ].filter(Boolean))
    );
    body.push(el("p", { className: "ac-wb-hint", id: "consoleSteerNote", text: t("wbSteerNote") }));
    if (busy) {
      const busyNode = elig.hardBusy || elig.steerBusy;
      body.push(el("p", { className: "ac-wb-alert ac-notice", id: "consoleSteerBusy", attrs: { role: "status", "data-busy": "true", "data-tone": "warning" }, text: t("wbSteerBusy", { kind: controlKindLabelNative(busyNode.kind || STEER_KIND), commandId: busyNode.commandId || "—", status: controlReceiptStatusText(busyNode.status || "UNKNOWN") }) }));
    }
    if (!canEdit) {
      // Stage 6B: one-line unavailable/busy state; no textarea or send button.
      body.push(el("p", {
        className: "ac-wb-empty ac-state-unavailable",
        id: "consoleSteerUnavailable",
        attrs: { "data-phase": String(task.phase || ""), "data-state": "unavailable" },
        text: busy ? t("wbSteerBusy", { kind: controlKindLabelNative((elig.hardBusy || elig.steerBusy).kind || STEER_KIND), commandId: (elig.hardBusy || elig.steerBusy).commandId || "—", status: controlReceiptStatusText((elig.hardBusy || elig.steerBusy).status || "UNKNOWN") }) : t("wbSteerUnavailable", { phase: wbPhaseText(task.phase) }),
      }));
    } else {
      const area = el("div", { className: "ac-wb-steer-form", id: "consoleSteerForm", attrs: { "data-eligible": "true" } });
      const control = el("textarea", {
        className: "ac-wb-textarea",
        id: "consoleSteerInput",
        attrs: {
          rows: "3",
          maxlength: String(STEER_MAX_LENGTH),
          "data-focus-key": "steer-input",
          placeholder: t("wbSteerPlaceholder"),
          "aria-describedby": "consoleSteerCharCount consoleSteerValidation",
        },
        value: per.instruction || "",
      });
      area.append(
        uiField({
          id: "consoleSteerInput",
          ids: {
            control: "consoleSteerInput",
            label: "consoleSteerInputLabel",
            hint: "consoleSteerInputHint",
            error: "consoleSteerInputError",
            counter: "consoleSteerCharCount",
          },
          label: t("wbSteerInputLabel"),
          required: true,
          hint: t("wbSteerSubmitHint"),
          counter: t("wbSteerCharCount", { count: String(per.instruction || "").length, max: STEER_MAX_LENGTH }),
          control,
        }),
        el("p", { className: "ac-wb-hint", id: "consoleSteerValidation", attrs: { role: "status" }, text: per.validationText || "" }),
        el("div", { className: "ac-wb-actions" }, [
          uiButton({
            id: "consoleSteerSend",
            label: t("wbSteerSend"),
            variant: "secondary",
            size: "md",
            attrs: { "data-wb-action": "steer-send", "data-focus-key": "steer-send" },
          }),
        ])
      );
      body.push(area);
    }
    if (
      STEER_PHASES.has(upperCode(task.phase, 32))
      && controlEligibility(task, "REQUEST_STOP").eligible
    ) {
      body.push(el("div", { className: "ac-wb-live-interrupt", id: "consoleSteerInterruptArea" }, [
        el("p", { className: "ac-wb-hint", id: "consoleSteerInterruptHint", text: t("wbSteerInterruptHint") }),
        uiButton({
          id: "consoleSteerInterrupt",
          label: t("wbSteerInterrupt"),
          variant: "secondary",
          size: "md",
          attrs: {
            "data-wb-action": "control-open",
            "data-control-kind": "REQUEST_STOP",
            "data-retry": "false",
            "data-focus-key": "steer-interrupt",
          },
        }),
      ]));
    }
    if (receipt) {
      const box = el("div", {
        className: "ac-wb-control-receipt ac-receipt-compact",
        id: "consoleSteerReceipt",
        attrs: { "data-status": receipt.status, "data-command-id": receipt.commandId },
      });
      appendClean(box,
        el("p", { className: "ac-receipt-line" }, [
          el("strong", { text: `${t("wbSteerReceiptTitle")}: ` }),
          el("span", { attrs: { "data-wb-steer-receipt": "status" }, text: steerReceiptStatusText(receipt) }),
          el("span", { text: ` · ${receipt.commandId || "—"} · ${receipt.updatedAt || receipt.createdAt || "—"}` }),
        ]),
        receipt.instruction
          ? el("p", { className: "ac-wb-hint", text: `instruction: ${wbSingleLine(receipt.instruction, 240)}` })
          : null
      );
      body.push(box);
    } else {
      body.push(el("p", { className: "ac-wb-hint", id: "consoleSteerReceiptNone", text: t("wbSteerReceiptNone") }));
    }
    body.push(el("p", { className: "ac-wb-status", id: "consoleSteerStatus", attrs: { role: "status", "aria-live": "polite", tabindex: "-1" }, text: per.inFlight ? t("wbSteerSending") : "" }));
    body.push(stage3bNoticeBox("consoleSteerNotice", stage3bNoticeText(per.notice)));
    body.push(stage3bErrorBox("consoleSteerError", "wbSteerErrorTitle", per.error));
    container.hidden = false;
    replaceChildrenClean(container, ...body);
    rememberTaskPanel("steer", signature);
    restorePanelsSnapshot(container, snapshot);
  }

  return { renderWorkbenchSteer };
}
