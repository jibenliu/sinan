// Read-only SOP projection and recovery hints.

import { el } from "../core/dom.js";
import { cleanText, formatTime } from "../core/format.js";
import {
  stageStateTone, stageStateLabelKey, gateStatusTone, gateStatusLabelKey,
  isDegradedSopState, sopStateLabelKey, sopStateTone, sopDegradedCopyKey,
  exitEvidenceTone, exitEvidenceStatusLabelKey, sopHasContractCjkTitles, evidenceRefTone,
  evidenceRefStatusLabelKey,
} from "../core/sop.js";
import { controlEligibility } from "../core/stage3b.js";
import { uiButton } from "../core/ui.js";
import { upperCode, singleLine as wbSingleLine } from "../core/workbench.js";
import { renderPanelLoading, panelBadge, panelRetryButton } from "./projection.js";
import { t, locale } from "../shell/language.js";

function sopStageItemNode(stage, index, currentStage) {
  const isCurrent = Boolean(currentStage && currentStage.stageId === stage.stageId);
  const tone = stageStateTone(stage.state);
  const item = el("li", {
    className: `ac-sop-stage ac-sop-tone-${tone}`,
    attrs: {
      "data-stage-id": stage.stageId || "",
      "data-stage-index": String(index),
      "data-stage-state": stage.state || "",
      "data-tone": tone,
      "data-current": isCurrent ? "true" : "false",
      "data-focus-key": stage.stageId ? `stage:${stage.stageId}` : `stage:index:${index}`,
      "aria-current": isCurrent ? "step" : undefined,
      tabindex: "0",
    },
  });
  item.append(
    el("div", { className: "ac-sop-stage-head" }, [
      el("span", { className: "ac-sop-stage-id", text: stage.stageId || `#${index + 1}` }),
      el("strong", {
        className: "ac-sop-stage-title",
        attrs: {
          "data-focus-key": stage.stageId ? `stage:${stage.stageId}:title` : `stage:index:${index}:title`,
        },
        text: stage.title || "—",
      }),
      el("span", {
        className: "ac-badge ac-badge-" + tone,
        attrs: { "data-tone": tone, "data-stage-state-label": "true" },
        text: t(stageStateLabelKey(stage.state)),
      }),
    ])
  );
  if (stage.attempt !== undefined && stage.attempt !== "") {
    item.append(el("span", { className: "ac-stage2-detail", text: t("sopAttempt", { n: String(stage.attempt) }) }));
  }
  return item;
}

function sopGateItemNode(gate, gateIndex) {
  const tone = gateStatusTone(gate.status);
  const refsText = (gate.refs || [])
    .map((ref) => [ref.kind, ref.id].filter(Boolean).join(":"))
    .filter(Boolean)
    .join(", ");
  return el("li", {
    className: `ac-sop-gate ac-sop-tone-${tone}`,
    attrs: {
      "data-gate-id": gate.gateId || "",
      "data-gate-status": gate.status || "",
      "data-gate-kind": gate.kind || "",
      "data-gate-from": gate.from || "",
      "data-gate-to": gate.to || "",
      "data-tone": tone,
      "data-focus-key": gate.gateId ? `gate:${gate.gateId}` : `gate:index:${gateIndex}`,
    },
  }, [
    el("span", { className: "ac-sop-gate-id", text: gate.gateId || "—" }),
    el("span", { className: "ac-sop-gate-edge", text: `${gate.from || "?"} → ${gate.to || "?"}` }),
    el("span", { className: "ac-sop-gate-kind", text: gate.kind || "—" }),
    el("span", {
      className: `ac-badge ac-badge-${tone}`,
      attrs: { "data-gate-status-label": "true" },
      text: t(gateStatusLabelKey(gate.status)),
    }),
    refsText ? el("span", { className: "ac-stage2-detail", text: refsText }) : null,
    gate.reasonCode ? el("span", { className: "ac-stage2-detail", text: gate.reasonCode }) : null,
  ].filter(Boolean));
}

function renderSopPanel(entry, task) {
  const data = entry.data;
  const loading = entry.status === "loading" && !data;
  const errorNoData = entry.status === "error" && !data;
  const attrs = {
    "data-sop-panel": "true",
    "data-sop-state": (data && data.sopState) || "",
    "data-sop-profile": (data && data.profile) || "",
    "data-sop-degraded": data && (isDegradedSopState(data.sopState) || data.degraded) ? "true" : "false",
    "data-sop-loading": entry.status === "loading" ? "true" : "false",
    "data-sop-error": entry.status === "error" ? "true" : "false",
    "data-sop-stale": entry.stale ? "true" : "false",
  };
  if (loading) {
    return renderPanelLoading("sopTitle", "sopLoading", { ...attrs, "data-sop-loading": "true", "data-sop-error": "false" });
  }
  if (errorNoData) {
    const badge = panelBadge(t("sopSourceUnavailable"), "warning", { source: "sop-error" });
    badge.id = "consoleSopSourceBadge";
    return el("section", { className: "ac-stage2-panel", id: "consoleSopPanel", attrs: { ...attrs, tabindex: "-1", "data-focus-key": "sop-panel" } }, [
      el("div", { className: "ac-stage2-head" }, [
        el("h2", { className: "ac-stage2-title", id: "consoleSopTitle", text: t("sopTitle") }),
        badge,
      ]),
      el("div", {
        className: "ac-state ac-state-error",
        id: "consoleSopError",
        attrs: { role: "alert", tabindex: "-1", "data-sop-error": "true", "data-state": "error" },
      }, [
        el("strong", { className: "ac-state-title", text: t("sopErrorTitle") }),
        el("p", { className: "ac-state-body", text: entry.error || t("sopErrorTitle") }),
        panelRetryButton("retry-sop", "sopRetry", "consoleSopRetry", "sop-retry"),
      ]),
    ]);
  }
  if (!data) {
    return renderPanelLoading("sopTitle", "sopLoading", attrs);
  }
  const degraded = isDegradedSopState(data.sopState) || Boolean(data.degraded);
  const sopTask = task;
  const sopTaskCancelled = upperCode(sopTask && sopTask.phase, 32) === "CANCELLED";
  const panel = el("section", {
    className: "ac-stage2-panel ac-sop-panel-compact",
    id: "consoleSopPanel",
    attrs: { ...attrs, tabindex: "-1", "data-focus-key": "sop-panel" },
  });
  const sourceBadge = panelBadge(degraded ? t("sopSourceUnavailable") : t("sopSourceProjection"), degraded ? "idle" : "running", {
    source: degraded ? "sop-unavailable" : "sop-projection",
  });
  sourceBadge.id = "consoleSopSourceBadge";
  const stateBadge = panelBadge(
    t(sopTaskCancelled ? "sopStateCancelled" : sopStateLabelKey(data.sopState)),
    sopTaskCancelled ? "idle" : sopStateTone(data.sopState),
    { sopState: data.sopState }
  );
  stateBadge.id = "consoleSopStateBadge";
  stateBadge.setAttribute("data-sop-state", data.sopState);
  panel.append(
    el("div", { className: "ac-stage2-head" }, [
      el("h2", { className: "ac-stage2-title", id: "consoleSopTitle", text: t("sopTitle") }),
      sourceBadge,
      stateBadge,
    ])
  );
  if (entry.stale || entry.status === "error") {
    panel.append(
      el("div", {
        className: "ac-inline-note ac-stage2-stale ac-notice",
        id: "consoleSopStale",
        attrs: { "data-tone": "warning", "data-sop-stale": "true" },
      }, [
        el("span", { text: t("sopStale", { error: entry.error || t("sopErrorTitle") }) }),
        panelRetryButton("retry-sop", "sopRetry", undefined, "sop-retry-inline"),
      ])
    );
  }

  // Current stage hero: id / title / state / reason.
  const currentStage = data.currentStage;
  const heroReason = currentStage
    ? currentStage.reason || currentStage.reasonCode || (data.blockedReason && (data.blockedReason.message || data.blockedReason.code)) || ""
    : "";
  panel.append(
    el("div", { className: "ac-sop-hero", id: "consoleSopHero" }, [
      el("h3", { className: "ac-sop-hero-label", text: t("sopCurrentStageLabel") }),
      currentStage
        ? el("div", {
            className: "ac-stage2-current-card ac-sop-hero-card",
            id: "consoleSopCurrentStage",
            attrs: {
              "data-stage-id": currentStage.stageId || "",
              "data-stage-state": currentStage.state || "",
              "data-tone": stageStateTone(currentStage.state),
              "data-focus-key": "current-stage",
            },
          }, [
            el("div", { className: "ac-sop-hero-row" }, [
              el("strong", {
                attrs: { "data-focus-key": "current-stage:title" },
                text: cleanText(currentStage.title || currentStage.stageId || "—", 200),
              }),
              el("span", { className: "ac-row-id", text: currentStage.stageId || "" }),
              panelBadge(t(stageStateLabelKey(currentStage.state)), stageStateTone(currentStage.state), { stageStateLabel: "true" }),
              currentStage.attempt !== undefined && currentStage.attempt !== ""
                ? el("span", { className: "ac-stage2-detail", text: t("sopAttempt", { n: String(currentStage.attempt) }) })
                : null,
            ].filter(Boolean)),
            heroReason ? el("p", { className: "ac-wb-hint", id: "consoleSopCurrentStageReason", text: wbSingleLine(heroReason, 300) }) : null,
          ].filter(Boolean))
        : el("p", { className: "ac-hint", text: t("sopNoCurrentStage") }),
      degraded
        ? el("div", {
            className: "ac-inline-note ac-stage2-degraded ac-notice",
            id: "consoleSopDegraded",
            attrs: { "data-tone": "warning", "data-degraded-code": data.sopState },
          }, [
            el("span", { text: t(sopDegradedCopyKey(data.sopState)) }),
            data.degraded && data.degraded.message && data.degraded.message !== t(sopDegradedCopyKey(data.sopState))
              ? el("span", { className: "ac-stage2-detail", text: data.degraded.message })
              : null,
          ].filter(Boolean))
        : null,
      data.blockedReason && (data.blockedReason.code || data.blockedReason.message)
        ? el("div", {
            className: "ac-inline-note ac-notice",
            id: "consoleSopBlockedReason",
            attrs: {
              "data-tone": upperCode(data.blockedReason.code, 64) === "TASK_CANCELLED" ? "info" : "error",
              "data-blocked-code": data.blockedReason.code || "",
            },
            text:
              upperCode(data.blockedReason.code, 64) === "TASK_CANCELLED"
                ? t("sopBlockedCancelled")
                : t("sopBlockedReason", { message: cleanText(data.blockedReason.message || data.blockedReason.code, 300) || cleanText(data.blockedReason.code, 96) }),
          })
        : null,
    ].filter(Boolean))
  );
  const blockedCode = data.blockedReason ? upperCode(data.blockedReason.code, 64) : "";
  const recoveryTask = task;
  const canCancel = Boolean(
    recoveryTask && controlEligibility(recoveryTask, "CANCEL_RUN").eligible
  );
  if (
    blockedCode === "EVIDENCE_NOT_ELIGIBLE" ||
    blockedCode === "LEASE_EXPIRED" ||
    (blockedCode === "TASK_BLOCKED" && canCancel)
  ) {
    const recoveryHintKey =
      blockedCode === "EVIDENCE_NOT_ELIGIBLE"
        ? "sopBlockedEvidenceRecovery"
        : blockedCode === "TASK_BLOCKED"
          ? "sopBlockedTaskRecovery"
          : "sopBlockedLeaseRecovery";
    panel.append(
      el("div", {
        className: "ac-inline-note ac-notice",
        id: "consoleSopRecovery",
        attrs: { "data-tone": "warning", "data-recovery-code": blockedCode },
      }, [
        el("p", { className: "ac-hint", text: t(recoveryHintKey) }),
        ...(canCancel
          ? [
              uiButton({
                id: "consoleSopCancel",
                label: t("sopBlockedCancelRelease"),
                variant: "danger",
                size: "md",
                attrs: {
                  "data-wb-action": "control-open",
                  "data-control-kind": "CANCEL_RUN",
                  "data-retry": "false",
                  "data-focus-key": "sop-cancel",
                },
              }),
            ]
          : []),
      ])
    );
  }
  if (entry.truncated) {
    panel.append(el("p", { className: "ac-hint", attrs: { "data-sop-truncated": "true" }, text: t("sopTruncated") }));
  }

  // Stage rail (compact rows; exit evidence collapsed per stage).
  const stagesSection = el("div", { className: "ac-stage2-section ac-sop-section" }, [
    el("h3", { className: "ac-stage2-subtitle", text: t("sopStagesTitle") }),
  ]);
  if (!data.stages.length) {
    stagesSection.append(el("p", { className: "ac-hint", text: t("sopNoStages") }));
  } else {
    const list = el("ol", {
      className: "ac-sop-stages ac-sop-rail",
      id: "consoleSopStages",
      attrs: { "aria-label": t("sopStagesTitle"), "data-sop-rail": "true" },
    });
    for (const [index, stage] of data.stages.entries()) list.append(sopStageItemNode(stage, index, currentStage));
    stagesSection.append(list);
    // Stage exit evidence is preserved for audit but moved out of the rail
    // into one collapsed disclosure (keeps the 10-stage rail compact).
    const exitStages = data.stages
      .map((stage) => ({ stage, exits: Array.isArray(stage.exitEvidence) ? stage.exitEvidence : [] }))
      .filter((entry) => entry.exits.length);
    if (exitStages.length) {
      const totalExits = exitStages.reduce((sum, entry) => sum + entry.exits.length, 0);
      const exitBody = el("div", { className: "ac-sop-exit-groups", id: "consoleSopStageExits" });
      for (const { stage, exits } of exitStages) {
        const group = el("div", { className: "ac-sop-exit-group", attrs: { "data-stage-id": stage.stageId || "" } });
        group.append(el("h4", { className: "ac-sop-exit-group-title", text: `${stage.stageId || "—"} · ${stage.title || "—"}` }));
        const exitList = el("ul", { className: "ac-sop-exits" });
        for (const exit of exits) {
          const exitTone = exitEvidenceTone(exit.status);
          exitList.append(el("li", {
            className: `ac-sop-exit ac-sop-tone-${exitTone}`,
            attrs: { "data-exit-evidence": "true", "data-exit-status": exit.status || "", "data-tone": exitTone },
          }, [
            el("span", { text: cleanText(exit.label || "—", 120) }),
            el("span", { className: `ac-badge ac-badge-${exitTone}`, attrs: { "data-exit-status-label": "true" }, text: t(exitEvidenceStatusLabelKey(exit.status)) }),
          ]));
        }
        group.append(exitList);
        exitBody.append(group);
      }
      stagesSection.append(
        el("details", { className: "ac-disclosure ac-sop-more", id: "consoleSopStageExitsDetails", attrs: { "data-wb-disclosure": "sop-stage-exits" } }, [
          el("summary", { className: "ac-disclosure-summary", id: "consoleSopStageExitsSummary", text: t("sopStageExitsSummary", { count: String(totalExits) }) }),
          el("div", { className: "ac-disclosure-body" }, [exitBody]),
        ])
      );
    }
  }
  panel.append(stagesSection);

  // Gate summary inline (failing / conflicting / waiting / current-stage gates);
  // full gate list behind a disclosure.
  const inlineGates = data.gates.filter((gate, index) => {
    const status = upperCode(gate.status, 32);
    if (["FAIL", "CONFLICT", "WAITING"].includes(status)) return true;
    if (currentStage && gate.from === currentStage.stageId) return true;
    if (currentStage && gate.to === currentStage.stageId && status !== "PASS") return true;
    return false;
  });
  const gateSummary = el("div", { className: "ac-stage2-section ac-sop-section", id: "consoleSopGateSummary", attrs: { "data-sop-gate-summary": "true" } }, [
    el("h3", { className: "ac-stage2-subtitle", text: t("sopGatesSummaryTitle") }),
  ]);
  if (!data.gates.length) {
    gateSummary.append(el("p", { className: "ac-hint", text: t("sopNoGates") }));
  } else if (!inlineGates.length) {
    gateSummary.append(el("p", { className: "ac-hint", id: "consoleSopGatesSummaryNone", text: t("sopGatesSummaryNone") }));
  } else {
    const inlineList = el("ul", { className: "ac-sop-gates ac-sop-gates-inline", id: "consoleSopGateSummaryList", attrs: { "aria-label": t("sopGatesSummaryTitle") } });
    for (const [index, gate] of inlineGates.entries()) inlineList.append(sopGateItemNode(gate, index));
    gateSummary.append(inlineList);
  }
  panel.append(gateSummary);
  const gatesSection = el("div", { className: "ac-stage2-section ac-sop-section" });
  if (data.gates.length) {
    const gateList = el("ul", { className: "ac-sop-gates", id: "consoleSopGates", attrs: { "aria-label": t("sopGatesTitle") } });
    for (const [index, gate] of data.gates.entries()) gateList.append(sopGateItemNode(gate, index));
    gatesSection.append(
      el("details", { className: "ac-disclosure ac-sop-more", id: "consoleSopGatesDetails", attrs: { "data-wb-disclosure": "sop-gates" } }, [
        el("summary", { className: "ac-disclosure-summary", id: "consoleSopGatesSummary", text: t("sopGatesAll", { count: String(data.gates.length) }) }),
        el("div", { className: "ac-disclosure-body" }, [gateList]),
      ])
    );
    panel.append(gatesSection);
  }

  // Context / provenance behind a disclosure.
  const ctx = el("div", {
    className: "ac-stage2-context",
    id: "consoleSopContext",
    attrs: {
      "data-sop-profile-value": data.profile || "",
      "data-evaluated-at": data.evaluatedAt || "",
      "data-facts-cursor": data.factsCursor || "",
    },
  });
  const ctxItems = [];
  if (data.profile) {
    ctxItems.push(el("span", { attrs: { "data-sop-profile-value": data.profile }, text: t("sopProfile", { profile: cleanText(data.profile, 96) }) }));
  }
  if (data.sop) {
    ctxItems.push(el("span", {
      attrs: { "data-sop-ref": cleanText(data.sop.sopRef || data.sop.sopId, 96) },
      text: t("sopSopLine", { sopRef: cleanText(data.sop.sopRef || data.sop.sopId || "—", 96), version: cleanText(data.sop.version || "—", 32) }),
    }));
  }
  if (data.plan) {
    ctxItems.push(el("span", {
      attrs: { "data-plan-ref": cleanText(data.plan.planRef || data.plan.planId, 48) },
      text: t("sopPlanLine", { planRef: cleanText(data.plan.planRef || data.plan.planId || "—", 48), version: cleanText(String(data.plan.planVersion ?? "—"), 16), goalVersion: cleanText(String(data.plan.goalVersion ?? "—"), 16) }),
    }));
  }
  if (data.run) {
    ctxItems.push(el("span", {
      attrs: { "data-run-id": cleanText(data.run.runId, 128), "data-run-historical": data.run.historical ? "true" : "false" },
      text: t("sopRunLine", { runId: cleanText(data.run.runId || "—", 128), epoch: cleanText(String(data.run.epoch ?? "—"), 32), state: cleanText(data.run.state || "—", 48) }),
    }));
  }
  if (data.evaluatedAt) {
    ctxItems.push(el("span", { attrs: { "data-evaluated-at": data.evaluatedAt }, text: t("sopEvaluatedAt", { time: formatTime(data.evaluatedAt) || cleanText(data.evaluatedAt, 64) }) }));
  }
  if (data.factsCursor) {
    ctxItems.push(el("span", { attrs: { "data-facts-cursor": data.factsCursor }, text: t("sopFactsCursor", { cursor: cleanText(data.factsCursor, 128) }) }));
  }
  if (ctxItems.length) ctx.append(...ctxItems);
  const titleNote = !degraded && locale === "en" && sopHasContractCjkTitles(data)
    ? el("p", { className: "ac-hint", id: "consoleSopTitleNote", attrs: { "data-sop-contract-titles": "true" }, text: t("sopTitleContractNote") })
    : null;
  panel.append(
    el("details", { className: "ac-disclosure ac-sop-more", id: "consoleSopContextDetails", attrs: { "data-wb-disclosure": "sop-context" } }, [
      el("summary", { className: "ac-disclosure-summary", id: "consoleSopContextSummary", text: t("sopContextSummary") }),
      el("div", { className: "ac-disclosure-body" }, [ctx, titleNote].filter(Boolean)),
    ])
  );

  // Evidence references behind a disclosure.
  const refsBody = [];
  if (!data.evidenceRefs.length) {
    refsBody.push(el("p", { className: "ac-hint", text: t("sopNoEvidenceRefs") }));
  } else {
    const refList = el("ul", { className: "ac-sop-evidence-refs", id: "consoleSopEvidenceRefs", attrs: { "aria-label": t("sopEvidenceRefsTitle") } });
    for (const ref of data.evidenceRefs) {
      const tone = evidenceRefTone(ref.status);
      refList.append(el("li", {
        className: `ac-sop-ref ac-sop-tone-${tone}`,
        attrs: { "data-sop-evidence-ref": "true", "data-evidence-kind": ref.kind || "", "data-evidence-id": ref.id || "", "data-evidence-status": ref.status || "", "data-tone": tone },
      }, [
        el("span", { className: "ac-stage2-detail", text: cleanText(ref.kind || "—", 64) }),
        el("code", { text: cleanText(ref.id || "—", 160) }),
        el("span", { className: `ac-badge ac-badge-${tone}`, text: t(evidenceRefStatusLabelKey(ref.status)) }),
      ]));
    }
    refsBody.push(refList);
  }
  panel.append(
    el("details", { className: "ac-disclosure ac-sop-more", id: "consoleSopRefsDetails", attrs: { "data-wb-disclosure": "sop-refs" } }, [
      el("summary", { className: "ac-disclosure-summary", id: "consoleSopRefsSummary", text: t("sopRefsSummary", { count: String(data.evidenceRefs.length) }) }),
      el("div", { className: "ac-disclosure-body" }, refsBody),
    ])
  );

  // Advisory actions behind a disclosure (non-interactive; advisory only).
  const actionsBody = [];
  if (!data.allowedActions.length) {
    actionsBody.push(el("p", { className: "ac-hint", text: t("sopNoActions") }));
  } else {
    const actionList = el("ul", { className: "ac-sop-actions", id: "consoleSopActions", attrs: { "aria-label": t("sopActionsTitle") } });
    for (const action of data.allowedActions) {
      actionList.append(el("li", {
        className: "ac-sop-action",
        attrs: { "data-sop-action": "true", "data-action-id": action.id, "data-actor": action.actor, "data-available": action.available ? "true" : "false" },
      }, [
        el("code", { text: action.id }),
        el("span", { className: "ac-stage2-detail", attrs: { "data-sop-action-state": "true" }, text: `${action.actor === "USER" ? t("sopActorUser") : cleanText(action.actor, 32)} · ${action.available ? t("sopActionAvailable") : t("sopActionUnavailable")}` }),
      ]));
    }
    actionsBody.push(actionList);
  }
  actionsBody.push(el("p", { className: "ac-hint", id: "consoleSopActionsNote", text: t("sopAdvisoryNote") }));
  panel.append(
    el("details", { className: "ac-disclosure ac-sop-more", id: "consoleSopActionsDetails", attrs: { "data-wb-disclosure": "sop-actions" } }, [
      el("summary", { className: "ac-disclosure-summary", id: "consoleSopActionsSummary", text: t("sopActionsSummary", { count: String(data.allowedActions.length) }) }),
      el("div", { className: "ac-disclosure-body" }, actionsBody),
    ])
  );
  return panel;
}

export { renderSopPanel };
