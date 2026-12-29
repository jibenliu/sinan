import { overviewHeroStatusKey, overviewNextStepKey } from "../core/defaultview.js";
import { codeCheckRecovery } from "../core/workbench/insight.js";
import { byId, el } from "../core/dom.js";
import { requirementReview } from "../core/requirement-review.js";
import { issueOriginOf } from "../core/format.js";
import { stageStateLabelKey, sopStateLabelKey } from "../core/sop.js";
import { goalRevisionEligibility, STEER_PHASES } from "../core/stage3b.js";
import { uiButton } from "../core/ui.js";
import {
  singleLine as wbSingleLine, normalizeHandoffForTask, deriveWorkbenchInsight,
  approvalDeadlineMs, upperCode,
} from "../core/workbench.js";
import { wbKindText, wbPhaseText, wbFormatTime, wbField, wbCountdownNode } from "./common.js";
import { renderTakeoverBlockedGuidance, renderDeliveryGuidance, renderAcceptedResult } from "./delivery.js";
import { capturePanelsSnapshot, restorePanelsSnapshot } from "./focus.js";
import { t, locale } from "../shell/language.js";

function wbInsightTexts(insight) {
  const kindList = (kinds) =>
    (Array.isArray(kinds) ? kinds : [])
      .map((kind) => wbKindText(kind))
      .join(" / ") || "—";
  let where = "";
  if (insight.whereNow.kind === "sop-stage") {
    where = t("wbWhereSopStage", {
      stageId: wbSingleLine(insight.whereNow.stageId, 64) || "—",
      title: wbSingleLine(insight.whereNow.title, 200) || "—",
      state: t(stageStateLabelKey(insight.whereNow.state)),
      sopState: t(sopStateLabelKey(insight.whereNow.sopState)),
    });
  } else if (insight.sopState) {
    where = t("wbWherePhase", {
      phase: wbPhaseText(insight.whereNow.phase),
      sopState: t(sopStateLabelKey(insight.sopState)),
    });
  } else {
    where = t("wbWherePhaseNoSop", { phase: wbPhaseText(insight.whereNow.phase) });
  }
  let waiting = "";
  let waitingTone = "idle";
  const waitingFor = insight.waitingFor;
  const blockedSuffix = waitingFor.message ? ` — ${wbSingleLine(waitingFor.message, 300)}` : "";
  switch (waitingFor.kind) {
    case "you":
      waiting = t("wbWaitingYou", { count: waitingFor.count, kinds: kindList(waitingFor.kinds) });
      waitingTone = "running";
      break;
    case "other-approver-self":
      waiting = t("wbWaitingOtherSelf", { kinds: kindList(waitingFor.kinds) });
      waitingTone = "waiting";
      break;
    case "other-approvers-after-you":
      waiting = t("wbWaitingOtherAfterYou", { kinds: kindList(waitingFor.kinds) });
      waitingTone = "waiting";
      break;
    case "approval-not-executable":
      waiting = t("wbWaitingNotExecutable", { kinds: kindList(waitingFor.kinds) });
      waitingTone = "warning";
      break;
    case "approval-expired":
      waiting = t("wbWaitingExpired", { kinds: kindList(waitingFor.kinds) });
      waitingTone = "warning";
      break;
    case "other-approver":
      waiting = t("wbWaitingOther", { kinds: kindList(waitingFor.kinds) });
      waitingTone = "waiting";
      break;
    case "blocked":
      waiting = t("wbWaitingBlocked", {
        code: wbSingleLine(waitingFor.code, 96),
        messageSuffix: blockedSuffix,
      });
      waitingTone = "blocked";
      break;
    case "terminal":
      waiting = t("wbWaitingTerminal", { phase: wbPhaseText(waitingFor.phase) });
      break;
    case "holding":
      waiting = t("wbWaitingHolding");
      break;
    case "node-run":
      waiting = t("wbWaitingNode", { phase: wbPhaseText(waitingFor.phase) });
      break;
    case "no-pending-approval":
      waiting = t("wbWaitingNoPending", { phase: wbPhaseText(waitingFor.phase) });
      break;
    default:
      waiting = t("wbWaitingNone");
  }
  if (insight.blockedCode && waitingTone !== "blocked") waitingTone = "blocked";
  let next = "";
  let nextTone = "idle";
  const nextStep = insight.nextStep;
  switch (nextStep.kind) {
    case "review-decide":
      next = t("wbNextReviewDecide");
      nextTone = "running";
      break;
    case "wait-for-approvers":
      next = t("wbNextWaitApprovers");
      nextTone = "waiting";
      break;
    case "resolve-blocked":
      next = t("wbNextResolveBlocked", { code: wbSingleLine(nextStep.code, 96) });
      nextTone = "blocked";
      break;
    case "allowed-actions":
      next = t("wbNextAllowedActions", {
        actions: nextStep.actions.map((id) => wbSingleLine(id, 64)).join(", "),
      });
      break;
    case "done":
      next = t("wbNextDone");
      nextTone = "done";
      break;
    case "terminal":
      next = t("wbNextTerminal", { phase: wbPhaseText(nextStep.phase) });
      break;
    case "holding":
      next = t("wbNextHolding");
      break;
    case "evidence-ineligible":
      next = t("wbNextEvidenceIneligible");
      nextTone = "warning";
      break;
    case "await-run":
      next = t("wbNextAwaitRun");
      break;
    case "check-approval-state":
      next = t("wbNextCheckApprovalState");
      break;
    default:
      next = t("wbNextNone");
  }
  return { where, waiting, waitingTone, next, nextTone };
}

function wbHandoffSummaryInfo(task) {
  const normalized = normalizeHandoffForTask(task ? task.latestHandoff : null, task);
  if (normalized.status === "none") {
    return { state: "none", text: t("wbHandoffSummaryNone"), truncated: false, normalized };
  }
  if (normalized.status === "malformed") {
    return { state: "malformed", text: t("wbHandoffSummaryMalformed"), truncated: false, normalized };
  }
  const p = normalized.preview;
  const base = t("wbHandoffSummaryLine", {
    from: p.fromRunId === "—" ? "—" : p.fromRunId,
    to: p.toRunId === "—" ? "—" : p.toRunId,
  });
  return {
    state: "ok",
    text: `${base}${p.truncated ? ` · ${t("wbHandoffSummaryTruncated")}` : ""}`,
    truncated: p.truncated,
    normalized,
  };
}

function overviewPrimaryAction(task, insight) {
  if (insight.blockedCode) {
    return { kind: "open-evidence", label: t("wbOverviewPrimaryEvidence") };
  }
  if (insight.pendingApprovals.length) {
    return {
      kind: "review-approval",
      label: insight.pendingApprovals.length > 1 ? t("wbOverviewPrimaryReviewPlural") : t("wbOverviewPrimaryReview"),
    };
  }
  if (STEER_PHASES.has(upperCode(task.phase, 32))) {
    return { kind: "guide", label: t("wbOverviewPrimaryGuide") };
  }
  if (goalRevisionEligibility(task).available) {
    return { kind: "revise-goal", label: t("wbOverviewPrimaryReviseGoal") };
  }
  if (insight.evidenceEligible === "not-eligible" || insight.allowedActions.length) {
    return { kind: "open-evidence", label: t("wbOverviewPrimaryEvidence") };
  }
  return null;
}

function renderOverviewCards(task, insight, sopData, evidenceData) {
  const sopCard = byId("consoleOverviewSopCard");
  if (sopCard) {
    const stage = insight.currentStage
      ? `${wbSingleLine(insight.currentStage.stageId, 64) || "—"} ${wbSingleLine(insight.currentStage.title, 200) || "—"} · ${t(stageStateLabelKey(insight.currentStage.state))}`
      : t("wbFieldNone");
    sopCard.dataset.sopState = insight.sopState || "";
    sopCard.replaceChildren(
      el("h3", { className: "ac-overview-card-title", text: t("wbOverviewSopCard") }),
      el("p", { className: "ac-overview-card-value", attrs: { "data-wb-overview": "currentStage" }, text: stage }),
      el("p", { className: "ac-wb-hint", text: insight.sopState ? t(sopStateLabelKey(insight.sopState)) : t("wbFieldUnknown") })
    );
  }
  const evidenceCard = byId("consoleOverviewEvidenceCard");
  if (evidenceCard) {
    const latest = evidenceData && Array.isArray(evidenceData.bundles) ? evidenceData.bundles[0] : null;
    const eligibility =
      insight.evidenceEligible === "eligible"
        ? t("evidenceEligible")
        : insight.evidenceEligible === "not-eligible"
          ? t("evidenceNotEligible")
          : insight.evidenceEligible === "unknown"
            ? t("wbOverviewEvidenceUnknown")
            : t("wbOverviewEvidenceNone");
    evidenceCard.dataset.eligibility = insight.evidenceEligible;
    evidenceCard.replaceChildren(
      ...[
        el("h3", { className: "ac-overview-card-title", text: t("wbOverviewEvidenceCard") }),
        el("p", { className: "ac-overview-card-value", attrs: { "data-wb-overview": "evidenceEligible" }, text: eligibility }),
        latest
          ? el("p", {
              className: "ac-wb-hint",
              text: `${wbSingleLine(latest.bundleId || latest.evidenceBundleId || "—", 64)} · ${latest.createdAt ? wbFormatTime(latest.createdAt) : "—"}`,
            })
          : null,
      ].filter(Boolean)
    );
  }
}

function overviewQuorumText(gov) {
  if (!gov) return "";
  if (gov.required > 1 || gov.count > 0) {
    return gov.required > 0 && gov.count >= gov.required
      ? t("wbDefaultQuorumComplete", { required: String(gov.required) })
      : t("wbDefaultQuorum", { required: String(gov.required), recorded: String(gov.count), remaining: String(gov.remaining) });
  }
  if (gov.required === 1) return t("wbDefaultQuorumOne");
  return "";
}

export { wbHandoffSummaryInfo };

export function createOverviewPanel({
  bridge, canRecheck = () => false,
  readWorkspace, getWorkbench, readProjections, resolveRowTitle, scenarioLabelFor,
  handleOverviewAction, rememberPanel, wbTaskListRow,
}) {
  const rechecks = new Map();

  function recheckAction(task, bundle) {
    const key = JSON.stringify([task.taskId, bundle.runId, bundle.bundleId]);
    const status = el("span", { className: "ac-hint", attrs: { role: "status" } });
    const button = el("button", {
      id: "consoleRecheckTests", className: "ac-button", attrs: { type: "button" },
      text: t("codeTestsRecheck"),
      on: { click: async () => {
        if (rechecks.has(key)) return;
        rechecks.set(key, "codeTestsSending");
        update();
        try {
          const result = await bridge.api("/v1/host/projects/recheck", { method: "POST", body: {
            projectId: task.projectId, taskId: task.taskId, runId: bundle.runId, bundleId: bundle.bundleId,
            confirmTestRun: true,
          } });
          if (!result?.queued || result.bundleId !== bundle.bundleId) throw new Error("unknown result");
          rechecks.set(key, "codeTestsQueued");
        } catch {
          rechecks.set(key, "codeTestsRefresh");
        }
        update();
      } },
    });
    function update() {
      button.disabled = rechecks.has(key);
      status.textContent = t(rechecks.get(key) || "codeTestsPermissions");
    }
    update();
    return el("div", { className: "ac-recheck-controls" }, [button, status]);
  }

  function overviewRenderSignature(task) {
    const state = readWorkspace();
    const wb = getWorkbench();
    const { sop, evidence } = readProjections();
    const now = Date.now();
    const sopData = sop.taskId === task.taskId ? sop.data : null;
    const evidenceData = evidence.taskId === task.taskId ? evidence.data : null;
    const insight = deriveWorkbenchInsight({ task, sop: sopData, evidence: evidenceData, actor: state.actor, now });
    const handoff = wbHandoffSummaryInfo(task);
    return JSON.stringify({
      locale: locale,
      actor: state.actor,
      disclosures: wb.disclosures || {},
      task: {
        taskId: task.taskId,
        rev: task.rev,
        phase: task.phase,
        goalVersion: task.goalVersion,
        currentRunId: task.currentRunId || "",
        currentRunEpoch: task.currentRunEpoch || "",
        currentRunNodeId: task.currentRunNodeId || "",
        scenarioPack: task.scenarioPack || null,
        issueOrigin: task.issueOrigin || null,
        creator: task.creator || "",
        approvalPolicy: task.approvalPolicy || null,
        updatedAt: task.updatedAt || "",
        latestTakeover: task.latestTakeover || null,
        outputReceipt: task.outputReceipt || null,
        expectedSessionVersion: task.expectedSessionVersion || null,
      },
      approvals: insight.approvals.map((gov) => [
        gov.approvalId,
        gov.kind,
        gov.effectiveState,
        gov.executable,
        gov.selfApproval,
        gov.actorAlreadyDecided,
        gov.canDecide,
        gov.required,
        gov.count,
        gov.approvalRev,
        gov.taskRev,
      ]),
      sop: sopData
        ? {
            sopState: sopData.sopState,
            currentStage: sopData.currentStage || null,
            blockedReason: sopData.blockedReason || null,
            allowedActions: sopData.allowedActions || [],
          }
        : null,
      evidence: evidenceData
        ? {
            eligibility: insight.evidenceEligible,
            stale: Boolean(evidence.stale), status: evidence.status, local: canRecheck(),
            bundleId: (evidenceData.bundles && evidenceData.bundles[0] && evidenceData.bundles[0].bundleId) || "",
          }
        : null,
      handoff: handoff.state === "ok" ? [handoff.normalized.preview.fromRunId, handoff.normalized.preview.toRunId, handoff.truncated] : [handoff.state],
      hold: {
        inFlight: wb.hold.inFlight,
        reasonTouched: wb.hold.reasonTouched,
        reason: wb.hold.reason,
        error: wb.hold.error,
        notice: wb.hold.notice,
      },
    });
  }

  function renderOverviewTechnicalDetails(task, insight, sopData, evidenceData) {
    const box = el("div", { className: "ac8-tech", id: "consoleOverviewTechnical", attrs: { "data-technical-details": "true" } });
    const grid = el("dl", { className: "ac-wb-grid ac8-tech-grid", id: "consoleOverviewTechnicalGrid" });
    const add = (labelKey, value, attrs = {}) => {
      grid.append(wbField(labelKey, value === undefined || value === null || value === "" ? "—" : String(value), attrs));
    };
    add("wbTechTaskId", task.taskId, { "data-tech": "taskId", "data-wb-meta": "task" });
    add("wbTechTaskTitle", resolveRowTitle(task).title || "—", { "data-tech": "taskTitle" });
    add("wbTechInstructionRef", task.instructionRef || (task.goal && task.goal.instructionRef) || "—", { "data-tech": "instructionRef" });
    add("wbTechTaskRev", task.rev, { "data-tech": "taskRev" });
    add("wbTechTaskPhase", task.phase, { "data-tech": "phase" });
    add("wbTechGoalVersion", task.goalVersion ? `v${wbSingleLine(task.goalVersion, 32)}` : "—", { "data-tech": "goalVersion" });
    add("wbTechRun", task.currentRunId || "—", { "data-tech": "runId" });
    add("wbTechEpoch", task.currentRunEpoch !== undefined ? String(task.currentRunEpoch) : "—", { "data-tech": "epoch" });
    add("wbTechNode", task.currentRunNodeId || "—", { "data-tech": "nodeId" });
    add("wbTechCreator", task.creator || "—", { "data-tech": "creator" });
    add("wbTechScenario", scenarioLabelFor(task) || "—", { "data-tech": "scenario" });
    if (task.deliveryType) {
      add("wbTechDeliveryType", task.deliveryType, { "data-tech": "deliveryType" });
    }
    if (task.workspaceMode) {
      add("wbTechWorkspaceMode", task.workspaceMode, { "data-tech": "workspaceMode" });
    }
    if (task.developmentSession) {
      add("wbTechDevelopmentSession", task.developmentSession, { "data-tech": "developmentSession" });
    }
    add("wbTechUpdated", task.updatedAt ? wbFormatTime(task.updatedAt) : "—", { "data-tech": "updatedAt" });
    add("wbTechSopState", insight.sopState || "—", { "data-tech": "sopState" });
    add("wbTechStage", insight.currentStage ? `${insight.currentStage.stageId || "—"} ${insight.currentStage.title || ""}` : "—", { "data-tech": "currentStage" });
    add("wbTechEvidence", insight.evidenceEligible || "—", { "data-tech": "evidenceEligible" });
    add("wbTechBlocked", insight.blockedCode || "—", { "data-tech": "blockedCode" });
    box.append(grid);
    const payload = {
      task: {
        taskId: task.taskId, rev: task.rev, phase: task.phase, goalVersion: task.goalVersion,
        creator: task.creator, scenario: scenarioLabelFor(task) || "",
        currentRunId: task.currentRunId || "", currentRunEpoch: task.currentRunEpoch ?? "", currentRunNodeId: task.currentRunNodeId || "",
        updatedAt: task.updatedAt || "", approvals: Array.isArray(task.approvals) ? task.approvals : [],
      },
      sop: sopData || null,
      evidence: evidenceData || null,
      insight: {
        phase: insight.phase, sopState: insight.sopState || "", currentStage: insight.currentStage || null,
        evidenceEligible: insight.evidenceEligible || "", blockedCode: insight.blockedCode || "",
        blockedMessage: insight.blockedMessage || "", allowedActions: insight.allowedActions || [],
      },
    };
    let jsonText = "";
    try { jsonText = JSON.stringify(payload, null, 2); } catch { jsonText = "{}"; }
    box.append(
      el("h4", { className: "ac-wb-subtitle", text: t("wbTechTechnicalJson") }),
      el("div", { className: "ac8-tech-copy" }, [
        el("button", {
          className: "ac-btn ac-btn-secondary ac-btn-sm",
          id: "consoleOverviewTechnicalCopy",
          attrs: { type: "button", "data-action": "copy-technical-details", "data-copy-target": "consoleOverviewTechnicalJson" },
          text: t("wbDefaultTechnicalCopy"),
        }),
        el("span", { className: "ac-wb-hint", id: "consoleOverviewTechnicalCopyStatus", attrs: { role: "status", "aria-live": "polite" } }),
      ]),
      el("pre", { className: "ac8-tech-json", id: "consoleOverviewTechnicalJson", attrs: { tabindex: "0" }, text: jsonText })
    );
    return box;
  }

  function renderWorkbenchOverview(task) {
    const state = readWorkspace();
    const wb = getWorkbench();
    const { sop, evidence } = readProjections();
    const container = byId("consoleWorkbenchOverview");
    if (!container) return;
    const signature = overviewRenderSignature(task) + JSON.stringify(task.requirementReview || null);
    if (container.childElementCount && wb.sectionKeys.overview === signature) {
      container.hidden = false;
      return;
    }
    const snapshot = capturePanelsSnapshot(container);
    const now = Date.now();
    const sopData = sop.taskId === task.taskId ? sop.data : null;
    const evidenceData = evidence.taskId === task.taskId ? evidence.data : null;
    const insight = deriveWorkbenchInsight({ task, sop: sopData, evidence: evidenceData, actor: state.actor, now });
    const pending = Array.isArray(insight.pendingApprovals) ? insight.pendingApprovals : [];
    const pendingKinds = pending.map((g) => g.kind);
    const check = !insight.blockedCode && !pending.length && !evidence.stale && evidence.status !== "error"
      ? codeCheckRecovery(task, evidenceData?.bundles?.[0]) : null;
    const statusKey = overviewHeroStatusKey({
      check,
      phase: task.phase,
      pendingKinds,
      canDecideAny: insight.canDecideAny === true,
      blockedCode: insight.blockedCode || "",
    });
    const nextKey = overviewNextStepKey(statusKey);
    const mainPending = pending.find((g) => g.executable === true) || pending[0] || null;
    const rawPending = mainPending && Array.isArray(task.approvals)
      ? task.approvals.find((a) => a && a.approvalId === mainPending.approvalId) || null
      : null;
    const deadline = mainPending ? approvalDeadlineMs(rawPending, now) : 0;
    const quorumText = mainPending ? overviewQuorumText(mainPending) : "";
    let waitingText = "";
    const taskCancelled = upperCode(task.phase, 32) === "CANCELLED";
    const waitingBlockedCode = taskCancelled ? "" : insight.blockedCode || "";
    const blockedWaitingKey =
      waitingBlockedCode === "LEASE_EXPIRED"
        ? "wbDefaultWaitingLeaseExpired"
        : waitingBlockedCode === "APPROVAL_EXPIRED"
          ? "wbDefaultWaitingApprovalExpired"
          : waitingBlockedCode
            ? "wbDefaultWaitingBlocked"
            : "";
    if (check) waitingText = t("codeTestsUnverified");
    else if (blockedWaitingKey) waitingText = t(blockedWaitingKey);
    else if (quorumText) waitingText = quorumText;
    else if (statusKey === "wbDefaultStatusRunning") waitingText = t("wbDefaultWaitingRunning");
    else if (statusKey === "wbDefaultStatusHolding") waitingText = t("wbDefaultWaitingHolding");
    else if (statusKey === "wbDefaultStatusDone") waitingText = t("wbDefaultWaitingDone");
    else waitingText = t("wbDefaultWaitingNone");

    const body = [];
    const hero = el("section", { className: "ac8-hero", id: "consoleOverviewHero" }, [
      el("div", { className: "ac8-hero-summary", id: "consoleOverviewSummary" }, [
        el("div", { className: "ac8-card-title-row" }, [
          el("h3", { className: "ac8-card-title", id: "consoleOverviewCurrent", attrs: { "data-wb-overview": "currentStage", "data-wb-derived": "where" } }, [
            el("span", { id: "consoleWorkbenchWhereNow", text: t(statusKey) }),
          ]),
          deadline > 0 && mainPending
            ? el("span", { className: "ac8-countdown", id: "consoleOverviewCountdown" }, [
                wbCountdownNode("overview", deadline, mainPending.approvalId),
              ])
            : null,
        ].filter(Boolean)),
        el("p", { className: "ac8-summary", id: "consoleOverviewWaiting", attrs: { "data-wb-derived": "waiting" } }, [
          el("span", { id: "consoleWorkbenchWaitingFor", attrs: { "data-wb-overview": "waiting" }, text: waitingText }),
        ]),
        el("p", { className: "ac8-who-line ac8-hero-next", id: "consoleOverviewNext", attrs: { "data-wb-derived": "next" } }, [
          el("span", { id: "consoleWorkbenchNextStep", attrs: { "data-wb-overview": "next" }, text: t(nextKey) }),
        ]),
      ]),
    ]);
    if (insight.blockedCode && !taskCancelled) {
      hero.append(
        el("div", {
          className: "ac8-blocked",
          id: "consoleWorkbenchBlockedReason",
          attrs: { role: "status", "data-tone": "warning", "data-blocked-code": insight.blockedCode, "data-wb-overview": "blockedReason" },
          text: `${t("wbDefaultStatusBlocked")}${insight.blockedMessage ? ` — ${wbSingleLine(insight.blockedMessage, 260)}` : ""}`,
        })
      );
    }
    if (check?.preview) {
      hero.append(el("details", { className: "ac-disclosure", id: "consoleUnverifiedReview" }, [
        el("summary", { className: "ac-disclosure-summary", text: t("codeReviewPrevious") }),
        el("div", { className: "ac-disclosure-body" }, [
          el("p", { className: "ac-hint", text: t("codeReviewLimits") }),
          ...check.preview.files.map((file) => el("div", {}, [
            el("strong", { text: file.path }),
            el("pre", { className: "ac-review-previous-diff", text: file.diffText || t("codeReviewUnavailable") }),
          ])),
        ]),
      ]));
    }
    if (check && !check.failed && canRecheck()) {
      hero.append(recheckAction(task, evidenceData.bundles[0]));
    }
    const primary = overviewPrimaryAction(task, insight);
    const actionBox = el("div", { className: "ac-overview-primary ac8-hero-primary", id: "consoleOverviewPrimary" });
    if (primary) {
      actionBox.append(
        uiButton({
          id: "consoleOverviewPrimaryAction",
          label: primary.label,
          variant: "primary",
          size: "md",
          attrs: { "data-overview-action": primary.kind, "data-focus-key": "overview-primary" },
          onClick: () => handleOverviewAction(primary.kind),
        })
      );
    } else {
      actionBox.append(el("p", { className: "ac-wb-hint", id: "consoleOverviewNoPrimary", text: t("wbOverviewNoPrimary") }));
    }
    hero.append(actionBox);
    if (STEER_PHASES.has(upperCode(task.phase, 32))) {
      hero.append(el("p", {
        className: "ac-wb-hint",
        id: "consoleOverviewLiveHint",
        text: t("wbOverviewLiveHint"),
      }));
    }
    hero.append(el("p", { className: "ac8-advisory", id: "consoleOverviewAdvisory", attrs: { "data-advisory": "true" }, text: t("wbDefaultAdvisory") }));
    body.push(hero);
    if (task.requirementReview) {
      body.push(requirementReview(t, task.requirementReview, task.goal?.instructionRef, false));
    }
    // Stage 21: UI-only guidance for takeover FAILED → task BLOCKED sits right
    // after the blocked Overview hero; absent for every other task state.
    const takeoverBlockedNode = renderTakeoverBlockedGuidance(task);
    if (takeoverBlockedNode) body.push(takeoverBlockedNode);

    // Disclosures: all default closed; default carries only the Next-step hero.
    body.push(
      el("details", { className: "ac-disclosure ac8-overview-progress", id: "consoleOverviewProgressDetails", attrs: { "data-wb-disclosure": "overview-progress" } }, [
        el("summary", { className: "ac-disclosure-summary", id: "consoleOverviewProgressSummary", text: t("wbDefaultProgressHistory") }),
        el("div", { className: "ac-disclosure-body" }, [
          el("section", { className: "ac-overview-card", id: "consoleOverviewSopCard", attrs: { "data-overview-card": "sop" } }),
          el("p", { className: "ac-wb-hint", id: "consoleWorkbenchDerivedNote", text: t("wbOverviewDerivedNote") }),
        ]),
      ])
    );
    body.push(
      el("details", { className: "ac-disclosure ac8-overview-evidence", id: "consoleOverviewEvidenceDetails", attrs: { "data-wb-disclosure": "overview-evidence" } }, [
        el("summary", { className: "ac-disclosure-summary", id: "consoleOverviewEvidenceSummary", text: t("wbDefaultEvidenceSop") }),
        el("div", { className: "ac-disclosure-body" }, [
          el("section", { className: "ac-overview-card", id: "consoleOverviewEvidenceCard", attrs: { "data-overview-card": "evidence" } }),
        ]),
      ])
    );
    // Stage 16: the "Run handoff" disclosure lives inside Technical details (no
    // persistent bottom-of-Overview label); its real content/IDs are unchanged.
    // The palette consoleHandoff target opens Technical details + this disclosure.
    const overviewHandoffDetails = el("details", {
      className: "ac-disclosure ac-overview-handoff",
      id: "consoleOverviewHandoffDetails",
      attrs: { "data-handoff-disclosure": "true", "data-wb-disclosure": "handoff" },
      hidden: true,
    }, [
      el("summary", { className: "ac-disclosure-summary", id: "consoleOverviewHandoffSummary" }),
      el("div", { className: "ac-disclosure-body", id: "consoleOverviewHandoffBody" }, [
        el("section", {
          className: "ac-wb-section ac-wb-handoff-section",
          id: "consoleHandoff",
          attrs: {
            "data-wb-section": "handoff",
            "aria-labelledby": "consoleHandoffTitle",
            tabindex: "-1",
          },
          hidden: true,
        }),
      ]),
    ]);
    const accepted = renderAcceptedResult(task, insight);
    if (accepted) body.unshift(accepted);
    if (task.phase === "BLOCKED" && task.expectedSessionVersion) {
      body.push(el("p", { className: "ac-inline-note", text: t("resultVersionBlocked") }));
    }
    body.push(
      el("details", { className: "ac-disclosure ac8-technical-details", id: "consoleOverviewTechnicalDetails", attrs: { "data-wb-disclosure": "overview-technical" } }, [
        el("summary", { className: "ac-disclosure-summary", id: "consoleOverviewTechnicalDetailsSummary", text: t("wbDefaultTechnicalDetails") }),
        el("div", { className: "ac-disclosure-body" }, [renderOverviewTechnicalDetails(task, insight, sopData, evidenceData), overviewHandoffDetails, renderDeliveryGuidance(task)].filter(Boolean)),
      ])
    );
    container.hidden = false;
    container.replaceChildren(...body);
    renderOverviewCards(task, insight, sopData, evidenceData);
    renderOverviewCompat(task, insight, sopData);
    rememberPanel("overview", signature);
    restorePanelsSnapshot(container, snapshot);
  }

  function renderOverviewCompat(task, insight, sopData) {
    const host = byId("consoleOverviewCompat");
    if (!host) return;
    const row = wbTaskListRow(task.taskId);
    const title = resolveRowTitle(task).title || task.taskId;
    const issue = issueOriginOf(task.issueOrigin);
    const scenario = scenarioLabelFor(task) || "";
    const updated = task.updatedAt || (row && row.updatedAt) || task.createdAt || (row && row.createdAt) || "";
    const runId = task.currentRunId || (sopData && sopData.run && sopData.run.runId) || "";
    const epoch = task.currentRunEpoch || (sopData && sopData.run && sopData.run.epoch) || "";
    const nodeId = task.currentRunNodeId || "";
    const fields = [
      ["title", wbSingleLine(title, 200)],
      ["phase", wbPhaseText(insight.phase)],
      ["phaseBadge", wbPhaseText(insight.phase)],
      ["goalVersion", task.goalVersion ? `v${wbSingleLine(task.goalVersion, 32)}` : "—"],
      ["runId", runId ? `run ${wbSingleLine(runId, 64)}` : "—"],
      ["epoch", epoch ? `epoch ${wbSingleLine(epoch, 32)}` : "—"],
      ["node", nodeId ? `node ${wbSingleLine(nodeId, 64)}` : "—"],
      ["scenario", wbSingleLine(scenario, 96)],
      ["issue", issue ? issue.title || `${issue.repo}#${issue.numberText}` : "—"],
      ["creator", task.creator ? wbSingleLine(task.creator, 128) : "—"],
      ["updatedAt", updated ? wbFormatTime(updated) : "—"],
      ["sopState", insight.sopState || "—"],
      ["sopStateBadge", insight.sopState ? t(sopStateLabelKey(insight.sopState)) : "—"],
    ];
    host.replaceChildren(
      ...fields.map(([key, text]) => el("span", { attrs: { "data-wb-overview": key }, text }))
    );
  }

  function renderOverviewHandoffSummary(task) {
    const wb = getWorkbench();
    const details = byId("consoleOverviewHandoffDetails");
    if (!details) return;
    const info = wbHandoffSummaryInfo(task);
    const summary = byId("consoleOverviewHandoffSummary");
    if (summary) {
      // Stage 8: default-layer summary is human-only; run/epoch details and the
      // advisory wording stay inside the closed handoff disclosure body.
      summary.textContent = t("wbHandoffTitle");
      summary.setAttribute("data-wb-handoff-state", info.state);
    }
    details.dataset.handoffState = info.state;
    if (info.state === "none") {
      // No handoff: collapse the disclosure entirely. It is only revealed on
      // demand (palette consoleHandoff target), showing the compact "No handoff"
      // line without occupying the default Overview.
      details.hidden = true;
      details.open = false;
      return;
    }
    details.hidden = false;
    details.open = Boolean(wb.disclosures && wb.disclosures.handoff);
  }

  return { renderWorkbenchOverview, renderOverviewHandoffSummary };
}
