import { el, byId } from "../core/dom.js";
import {
  taskEpoch, takeoverEligibility, normalizeTakeoverProgress, takeoverNodesFor,
  takeoverSourceNodeId,
} from "../core/stage3b.js";
import { uiButton } from "../core/ui.js";
import { upperCode, singleLine as wbSingleLine } from "../core/workbench.js";
import {
  wbPhaseText, wbBadge, wbField, stage3bNoticeBox, stage3bNoticeText, stage3bErrorBox,
} from "./common.js";
import { controlKindLabelNative, controlReceiptStatusText } from "./control.js";
import { capturePanelsSnapshot, restorePanelsSnapshot } from "./focus.js";
import { phaseTone, replaceChildrenClean } from "../shell/dom.js";
import { t, locale } from "../shell/language.js";

/* --------------------------------------------------------------- Takeover */

function takeoverStateText(state, preview) {
  const code = upperCode(state, 32) || "UNKNOWN";
  const map = {
    EXPORT_PENDING: "wbTakeoverStateEXPORT_PENDING",
    READY: "wbTakeoverStateREADY",
    CLAIMED: "wbTakeoverStateCLAIMED",
    FAILED: "wbTakeoverStateFAILED",
    QUEUED: "wbTakeoverStateQUEUED",
  };
  return map[code] ? t(map[code]) : t("wbTakeoverStateUNKNOWN", { state: code });
}

function takeoverDenialText(elig) {
  const code = upperCode(elig.denial, 40);
  const ctrl = elig.anyBusy;
  const map = {
    PHASE_NOT_ALLOWED: "wbTakeoverReasonPHASE_NOT_ALLOWED",
    NO_ACTIVE_RUN: "wbTakeoverReasonNO_ACTIVE_RUN",
    NO_EPOCH: "wbTakeoverReasonNO_EPOCH",
    CONTROL_BUSY: "wbTakeoverReasonCONTROL_BUSY",
    CONTROL_IN_FLIGHT: "wbTakeoverReasonCONTROL_IN_FLIGHT",
    TAKEOVER_IN_FLIGHT: "wbTakeoverReasonTAKEOVER_IN_FLIGHT",
    TAKEOVER_PENDING: "wbTakeoverReasonTAKEOVER_PENDING",
    TAKEOVER_IN_PROGRESS: "wbTakeoverReasonTAKEOVER_IN_PROGRESS",
  };
  const key = map[code] || "wbTakeoverReasonPHASE_NOT_ALLOWED";
  return t(key, {
    phase: wbPhaseText(elig.phase),
    kind: ctrl ? controlKindLabelNative(ctrl.kind) : "—",
    commandId: ctrl ? ctrl.commandId || "—" : "—",
    status: ctrl ? controlReceiptStatusText(ctrl.status) : controlReceiptStatusText("UNKNOWN"),
    state: elig.progressState ? takeoverStateText(elig.progressState, null) : "—",
  });
}

function takeoverTargetSummaryNode(task, nodes, otherNodes) {
  if (nodes.status === "loading") {
    return el("p", { className: "ac-wb-hint", id: "consoleTakeoverNodesLoading", text: t("wbTakeoverNodesLoading") });
  }
  if (nodes.status === "error") {
    return el("div", { className: "ac-wb-alert ac-notice", id: "consoleTakeoverNodesError", attrs: { role: "alert", "data-tone": "warning" } }, [
      el("span", { text: t("wbTakeoverNodesError", { message: nodes.error || "request failed" }) }),
    ]);
  }
  if (!otherNodes.length) {
    return el("p", { className: "ac-wb-hint", id: "consoleTakeoverNoTargets", text: t("wbTakeoverNoTargets") });
  }
  const names = otherNodes.map((node) => `${node.nodeId}${node.online === true ? "" : node.online === false ? " (offline)" : ""}`).join(", ");
  return el("p", {
    className: "ac-wb-hint",
    id: "consoleTakeoverTargets",
    attrs: { "data-target-count": String(otherNodes.length) },
    text: t("wbTakeoverTargetsAvailable", { count: String(otherNodes.length), nodes: wbSingleLine(names, 200) }),
  });
}

export { takeoverDenialText };

export function createTakeoverPanel({
  readWorkspace, getDraftState, stage3bTaskState, stage3bTaskProject,
  reconcileTakeoverTarget, rememberTaskPanel, workbenchTask, loadStage3bNodes,
}) {
  function takeoverRenderSignature(task) {
    const state = readWorkspace();
    if (!getDraftState()) return "";
    const per = stage3bTaskState(task).takeover;
    const sb = getDraftState();
    const nodesSig = sb.nodes ? [sb.nodes.status, sb.nodes.projectId, (sb.nodes.items || []).map((n) => [n.nodeId, n.online, n.lastSeen]).join(";"), sb.nodes.error || ""] : [];
    return JSON.stringify({
      locale: locale,
      actor: state.actor,
      taskId: task.taskId,
      rev: task.rev,
      phase: task.phase,
      runId: task.currentRunId || "",
      epoch: taskEpoch(task),
      sourceNodeId: task.currentRunNodeId || "",
      latestTakeover: task.latestTakeover || null,
      nodes: nodesSig,
      state: [per.inFlight, per.target, per.reason, per.confirmOpen, per.checkbox, per.pending ? [per.pending.targetNodeId, per.pending.mode, per.pending.expectedTaskRev, per.pending.runId, per.pending.epoch] : null, per.error, per.notice],
    });
  }

  function renderWorkbenchTakeover(task) {
    const container = byId("consoleTakeover");
    if (!container) return;
    const per = stage3bTaskState(task).takeover;
    const signature = takeoverRenderSignature(task);
    if (container.childElementCount && getDraftState().sectionKeys.takeover === signature) {
      container.hidden = false;
      return;
    }
    const snapshot = capturePanelsSnapshot(container);
    const sb = getDraftState();
    const project = stage3bTaskProject(task);
    const nodes = sb.nodes && sb.nodes.projectId === project ? sb.nodes : { status: "idle", projectId: project, items: [], error: "" };
    const elig = takeoverEligibility(task, {
      controlRequestBusy: false,
      takeoverRequestInFlight: per.inFlight,
      trackedPending: false,
    });
    const latestNorm = normalizeTakeoverProgress(task.latestTakeover);
    const normalizedPreview = elig.normalized;
    const { otherNodes, hasOtherNodes } = takeoverNodesFor(task, nodes.items || [], nodes.status === "ok");
    reconcileTakeoverTarget(task, otherNodes);
    const body = [];
    container.dataset.phase = String(task.phase || "");
    container.dataset.visible = elig.visible ? "true" : "false";
    container.dataset.available = elig.available ? "true" : "false";
    body.push(
      el("div", { className: "ac-wb-head" }, [
        el("h2", { className: "ac-wb-title", id: "consoleTakeoverTitle", text: t("wbTakeoverTitle") }),
        wbBadge(wbPhaseText(task.phase), phaseTone(task.phase)),
        normalizedPreview && normalizedPreview.status === "ok" ? wbBadge(normalizedPreview.preview.state, normalizedPreview.preview.state === "FAILED" ? "blocked" : normalizedPreview.preview.state === "CLAIMED" ? "done" : "waiting") : null,
      ].filter(Boolean))
    );
    body.push(el("p", { className: "ac-wb-hint", id: "consoleTakeoverNote", text: t("wbTakeoverNote") }));

    // Progress: compact summary inline; full coordinator fields behind a disclosure.
    if (latestNorm.status === "malformed") {
      body.push(el("div", { className: "ac-wb-alert ac-notice", id: "consoleTakeoverProgressMalformed", attrs: { role: "status", "data-tone": "warning" }, text: t("wbTakeoverMalformed", { reason: latestNorm.reason || "malformed" }) }));
    } else if (latestNorm.status === "ok") {
      const p = latestNorm.preview;
      const prog = el("div", { className: "ac-wb-takeover-progress ac-receipt-compact", id: "consoleTakeoverProgress", attrs: { "data-state": p.state } });
      prog.append(
        el("p", { className: "ac-receipt-line" }, [
          el("strong", { text: `${t("wbTakeoverProgressTitle")}: ` }),
          el("span", { attrs: { "data-wb-takeover": "state" }, text: takeoverStateText(p.state, p) }),
          el("span", { text: ` · ${p.takeoverId || "—"} · ${p.targetNodeId || "—"} · ${p.fromRunId || "—"} → ${p.toRunId || "—"}` }),
        ])
      );
      if (latestNorm.warnings.length) {
        const warnings = el("div", { className: "ac-wb-warnings", id: "consoleTakeoverProgressWarnings", attrs: { role: "status", "data-tone": "warning" } });
        warnings.append(el("strong", { text: t("wbHandoffNotices") }));
        const list = el("ul");
        for (const w of latestNorm.warnings) list.append(el("li", { attrs: { "data-takeover-warning": w.key || "" }, text: t(w.key, w.params || {}) }));
        warnings.append(list);
        prog.append(warnings);
      }
      const details = el("details", { className: "ac-disclosure ac-receipt-details", id: "consoleTakeoverProgressDetails", attrs: { "data-wb-disclosure": "takeover-progress" } }, [
        el("summary", { className: "ac-disclosure-summary", text: t("wbTakeoverProgressTitle") }),
        el("div", { className: "ac-disclosure-body" }, [
          el("dl", { className: "ac-wb-grid" }, [
            wbField("wbTakeoverId", p.takeoverId || "—", { "data-wb-takeover": "takeoverId" }),
            wbField("wbTakeoverTargetLabel", p.targetNodeId || "—", { "data-wb-takeover": "targetNodeId" }),
            wbField("wbTakeoverSourceNode", p.sourceNodeId || "—", { "data-wb-takeover": "sourceNodeId" }),
            wbField("wbGoalFromGoal", p.fromGoalVersion || "—", { "data-wb-takeover": "fromGoalVersion" }),
            wbField("wbTakeoverFromRun", p.fromRunId || "—", { "data-wb-takeover": "fromRunId" }),
            wbField("wbTakeoverFromEpoch", p.fromEpoch || "—", { "data-wb-takeover": "fromEpoch" }),
            wbField("wbTakeoverToRun", p.toRunId || "—", { "data-wb-takeover": "toRunId" }),
            wbField("wbTakeoverExportCmd", p.exportCommandId || "—", { "data-wb-takeover": "exportCommandId" }),
            wbField("wbTakeoverStartCmd", p.startCommandId || "—", { "data-wb-takeover": "startCommandId" }),
            wbField("wbTakeoverBundleDigest", p.bundleDigest || "—", { "data-wb-takeover": "bundleDigest" }),
            wbField("wbTakeoverBundleSize", p.bundleSizeText || "—", { "data-wb-takeover": "bundleSize" }),
            wbField("wbTakeoverErrorField", p.error || "—", { "data-wb-takeover": "error" }),
            wbField("wbTakeoverReasonField", p.reason || "—", { "data-wb-takeover": "reason" }),
            wbField("wbTakeoverCreatedAt", p.createdAt || "—", { "data-wb-takeover": "createdAt" }),
            wbField("wbTakeoverUpdatedAt", p.updatedAt || "—", { "data-wb-takeover": "updatedAt" }),
          ]),
          el("p", { className: "ac-wb-hint", text: p.state === "CLAIMED" ? t("wbTakeoverStateCLAIMED") : p.state === "FAILED" ? t("wbTakeoverStateFAILED") : "Progress is reported by the coordinator; no completion is assumed before CLAIMED." }),
        ]),
      ]);
      prog.append(details);
      body.push(prog);
    } else {
      body.push(el("p", { className: "ac-wb-hint", id: "consoleTakeoverNoProgress", text: t("wbTakeoverNoProgress") }));
    }

    if (!elig.visible) {
      body.push(el("p", { className: "ac-wb-empty ac-state-unavailable", id: "consoleTakeoverUnavailable", attrs: { "data-phase": String(task.phase || ""), "data-state": "unavailable" }, text: t("wbTakeoverUnavailable", { reason: takeoverDenialText(elig) }) }));
      body.push(el("p", { className: "ac-wb-status", id: "consoleTakeoverStatus", attrs: { role: "status", "aria-live": "polite", tabindex: "-1" }, text: "" }));
      body.push(stage3bNoticeBox("consoleTakeoverNotice", stage3bNoticeText(per.notice)));
      body.push(stage3bErrorBox("consoleTakeoverError", "wbTakeoverErrorTitle", per.error));
      container.hidden = false;
      replaceChildrenClean(container, ...body);
      rememberTaskPanel("takeover", signature);
      restorePanelsSnapshot(container, snapshot);
      return;
    }
    if (elig.safePhase && (nodes.projectId !== project || nodes.status === "idle")) {
      queueMicrotask(() => {
        const active = workbenchTask();
        if (active && active.taskId === task.taskId) void loadStage3bNodes(active);
      });
    }
    if (elig.takeoverInProgress) {
      body.push(el("p", { className: "ac-wb-alert ac-notice", id: "consoleTakeoverInProgress", attrs: { role: "status", "data-tone": "warning" }, text: t("wbTakeoverUnavailable", { reason: takeoverDenialText(elig) }) }));
    } else if (!elig.available) {
      body.push(el("p", { className: "ac-wb-empty ac-state-unavailable", id: "consoleTakeoverUnavailable", attrs: { "data-phase": String(task.phase || ""), "data-state": "unavailable" }, text: t("wbTakeoverUnavailable", { reason: takeoverDenialText(elig) }) }));
    } else {
      // Eligible: compact target/eligibility summary + one action. Target and
      // reason live in the shared confirmation dialog (no inline checkbox/form).
      const form = el("div", { className: "ac-wb-takeover-form", id: "consoleTakeoverForm", attrs: { "data-eligible": "true" } });
      form.append(
        el("p", { className: "ac-wb-hint", id: "consoleTakeoverSummary", text: `${t("wbTakeoverSourceNode")}: ${takeoverSourceNodeId(task) || "—"} · ${t("wbGoalVersion")} v${task.goalVersion || "?"} · ${t("wbTakeoverFromRun")}: ${task.currentRunId || "—"}` }),
        takeoverTargetSummaryNode(task, nodes, otherNodes)
      );
      if (nodes.status === "error" || hasOtherNodes) {
        form.append(el("div", { className: "ac-wb-actions" }, [
          uiButton({
            id: "consoleTakeoverRefreshNodes",
            label: t("wbTakeoverRefreshNodes"),
            variant: "ghost",
            size: "sm",
            disabled: nodes.status === "loading",
            attrs: { "data-wb-action": "takeover-refresh-nodes", "data-focus-key": "takeover-refresh-nodes" },
          }),
        ]));
      }
      form.append(
        el("div", { className: "ac-wb-actions" }, [
          uiButton({
            id: "consoleTakeoverReview",
            label: t("wbTakeoverReview"),
            variant: "secondary",
            size: "md",
            disabled: Boolean(per.inFlight || nodes.status === "loading"),
            attrs: { "data-wb-action": "takeover-review", "data-focus-key": "takeover-review" },
          }),
        ]),
        el("p", { className: "ac-wb-hint", id: "consoleTakeoverSubmitHint", text: t("wbTakeoverSubmitHint") })
      );
      body.push(form);
    }
    body.push(el("p", { className: "ac-wb-status", id: "consoleTakeoverStatus", attrs: { role: "status", "aria-live": "polite", tabindex: "-1" }, text: per.inFlight ? t("confirmTakeoverTitle") : "" }));
    body.push(stage3bNoticeBox("consoleTakeoverNotice", stage3bNoticeText(per.notice)));
    body.push(stage3bErrorBox("consoleTakeoverError", "wbTakeoverErrorTitle", per.error));
    container.hidden = false;
    replaceChildrenClean(container, ...body);
    rememberTaskPanel("takeover", signature);
    restorePanelsSnapshot(container, snapshot);
  }

  return { renderWorkbenchTakeover };
}
