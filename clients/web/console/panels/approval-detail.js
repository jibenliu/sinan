import { positiveChoiceForKind, buildDecisionPreflight } from "../core/control.js";
import { el } from "../core/dom.js";
import { persistedAnnotationEntries } from "../core/review.js";
import { uiButton } from "../core/ui.js";
import {
  approvalGovernance, normalizeApprovalPreview, singleLine as wbSingleLine, upperCode,
  isLongDecisionReason,
} from "../core/workbench.js";
import { wbChoiceText, wbPhaseText, wbStateText, wbField, wbFormatTime, wbKindText } from "./common.js";
import { t } from "../shell/language.js";

function wbApprovalRawList(task) {
  return (Array.isArray(task && task.approvals) ? task.approvals : []).filter(
    (item) => item && typeof item === "object" && !Array.isArray(item)
  );
}

function wbApprovalPreviewFor(raw) {
  const boundFacts =
    raw && typeof raw.boundFacts === "object" && raw.boundFacts
      ? raw.boundFacts
      : {};
  const hasPreview =
    Object.prototype.hasOwnProperty.call(boundFacts, "preview") &&
    boundFacts.preview !== undefined &&
    boundFacts.preview !== null;
  if (!hasPreview) return { hasPreview: false, normalized: null };
  return {
    hasPreview: true,
    normalized: normalizeApprovalPreview(boundFacts.preview, boundFacts),
  };
}

function wbDecisionErrorText(error) {
  if (!error) return "";
  return t(error.key || "wbErrorGeneric", error.params || {});
}

function wbDecisionNoticeText(notice) {
  if (!notice) return "";
  const params = { ...(notice.params || {}) };
  if (params.choiceRaw) {
    params.choice = wbChoiceText(params.choiceRaw);
    delete params.choiceRaw;
  }
  if (params.phase) params.phase = wbPhaseText(params.phase);
  return t(notice.key || "wbDecisionAccepted", params);
}

function wbDecisionDenialText(gov, choiceRaw, inFlight) {
  if (inFlight) {
    return t("wbDecisionSubmitting", { choice: wbChoiceText(choiceRaw) });
  }
  if (!gov) return t("wbErrorGeneric", { message: "" });
  if (gov.selfApproval) return t("wbErrorSelfApproval");
  if (gov.actorAlreadyDecided) return t("wbErrorAlreadyDecided");
  if (!gov.executable || gov.effectiveState !== "PENDING") {
    return t("wbErrorNotExecutable", {
      state: wbStateText(gov.effectiveState),
      executable: String(gov.executable),
    });
  }
  return "";
}

function wbPreviewField(labelKey, value, attrs = {}) {
  return wbField(labelKey, value, attrs);
}

function gvkIsFinal(kind) {
  return String(kind || "").trim().toUpperCase() === "FINAL";
}

function approvalLatestDecision(gov, raw) {
  const decisions = Array.isArray(gov && gov.decisions) ? gov.decisions : [];
  let latest = decisions.length ? decisions[decisions.length - 1] : null;
  if (!latest && raw && (raw.actor || raw.choice)) {
    latest = {
      actor: raw.actor || "",
      choice: raw.choice || "",
      decidedAt: raw.decidedAt || raw.updatedAt || "",
      reason: raw.decisionReason || "",
    };
  }
  if (!latest) return null;
  return {
    actor: wbSingleLine(latest.actor, 128) || "—",
    choice: wbChoiceText(latest.choice),
    choiceRaw: upperCode(latest.choice, 32) || "",
  };
}

function approvalDefaultChoiceButton(choice, { gov, activeDecision }) {
  const label = wbChoiceText(choice);
  const positiveChoice = positiveChoiceForKind(gov.kind);
  const isPositive = Boolean(positiveChoice && choice === positiveChoice);
  const destructive = choice === "CANCEL" || choice === "RETURN";
  const denied = !gov.canDecide || activeDecision.inFlight;
  const denialText = denied ? wbDecisionDenialText(gov, choice, activeDecision.inFlight) : "";
  return uiButton({
    label,
    variant: isPositive ? "primary" : destructive ? "danger" : "secondary",
    size: "md",
    disabled: denied,
    disabledReason: denied ? denialText : "",
    attrs: {
      "data-wb-action": "decide",
      "data-choice": choice,
      "data-approval-id": gov.approvalId,
      "data-focus-key": `choice:${choice}`,
      "data-denial": activeDecision.inFlight ? "IN_FLIGHT" : gov.denialCode || "",
      "data-positive-choice": isPositive ? "true" : "false",
      "data-confirm": isPositive ? "false" : "true",
      "data-destructive": destructive ? "true" : "false",
      "aria-label": denied ? `${label} — ${denialText}` : label,
      title: denied ? denialText : label,
    },
  });
}

function persistedAnnotationAnchorText(entry) {
  if (entry.anchorMissing) {
    return entry.path
      ? `${entry.path} · ${t("wbPersistedAnnotationLineUnavailable")}`
      : t("wbPersistedAnnotationAnchorUnavailable");
  }
  return entry.anchorText || t("wbPersistedAnnotationAnchorUnavailable");
}

function persistedAnnotationRow(entry, { rowId = "" } = {}) {
  const headChildren = [
    el("strong", {
      className: "ac-persisted-annotation-actor",
      attrs: { "data-persisted-annotation-actor": "true" },
      text: entry.actor || "—",
    }),
    el("span", {
      className: "ac-persisted-annotation-anchor ac-wb-mono",
      attrs: { "data-persisted-annotation-anchor": "true" },
      text: persistedAnnotationAnchorText(entry),
    }),
  ];
  if (entry.side === "old" || entry.side === "new") {
    headChildren.push(
      el("span", {
        className: "ac-persisted-annotation-side",
        attrs: { "data-persisted-annotation-side": "true" },
        text: t(entry.side === "old" ? "wbPersistedAnnotationSideOld" : "wbPersistedAnnotationSideNew"),
      })
    );
  }
  if (entry.hunk) {
    headChildren.push(
      el("span", {
        className: "ac-persisted-annotation-hunk ac-wb-mono",
        attrs: { "data-persisted-annotation-hunk": "true" },
        text: entry.hunk,
      })
    );
  }
  const rowProps = {
    className: "ac-persisted-annotation",
    attrs: {
      "data-persisted-annotation": "true",
      "data-decision-id": entry.decisionId || "",
      "data-decision-index": String(entry.decisionIndex),
      "data-annotation-index": String(entry.annotationIndex),
      "data-actor": entry.actor || "",
      "data-path": entry.path || "",
      "data-side": entry.side || "",
      "data-line": String(entry.line || 0),
      "data-end-line": String(entry.endLine || entry.line || 0),
      "data-hunk": entry.hunk || "",
      "data-preview-digest": entry.previewDigest || "",
      "data-anchor-missing": entry.anchorMissing ? "true" : "false",
    },
  };
  if (rowId) rowProps.id = rowId;
  return el("li", rowProps, [
    el("div", { className: "ac-persisted-annotation-head" }, headChildren),
    el("p", {
      className: "ac-persisted-annotation-body",
      attrs: { "data-persisted-annotation-body": "true" },
      text: entry.body || "—",
    }),
  ]);
}

function persistedAnnotationsBlock(entries, {
  id = "",
  headingKey = "wbPersistedAnnotationsHeading",
  context = "decision-history",
  rowIdPrefix = "consolePersistedAnnotation",
} = {}) {
  const list = el("ul", { className: "ac-persisted-annotation-list", attrs: { "data-persisted-annotation-list": "true" } });
  entries.forEach((entry) => {
    list.append(persistedAnnotationRow(entry, { rowId: `${rowIdPrefix}-${entry.decisionIndex}-${entry.annotationIndex}` }));
  });
  const blockProps = {
    className: "ac-persisted-annotations",
    attrs: { "data-persisted-annotations": "true", "data-context": context, "data-count": String(entries.length) },
  };
  if (id) blockProps.id = id;
  return el("section", blockProps, [
    el("div", { className: "ac-persisted-annotations-head" }, [
      el("p", {
        className: "ac-persisted-annotations-title",
        attrs: { "data-persisted-annotations-title": "true" },
        text: t(headingKey, { count: String(entries.length) }),
      }),
      el("p", {
        className: "ac-wb-hint ac-persisted-annotations-note",
        attrs: { "data-persisted-annotations-note": "true" },
        text: t("wbPersistedAnnotationReadOnly"),
      }),
    ]),
    list,
  ]);
}

function approvalDecisionsList(gov) {
  const list = el("ul", { className: "ac-wb-decisions", id: "consoleApprovalDecisions" });
  if (!gov.decisions.length) {
    list.append(el("li", { className: "ac-wb-empty", id: "consoleApprovalDecisionsNone", text: t("wbApprovalDecisionsNone") }));
    return list;
  }
  for (const [decisionIndex, decision] of gov.decisions.slice(0, 10).entries()) {
    const reasonText = typeof decision.reason === "string" ? decision.reason : "";
    // Stage 15 / 5B: persisted annotations come only from server-confirmed
    // decisions (never from session drafts / optimistic data).
    const decisionAnnotations = persistedAnnotationEntries([decision]);
    const reasonLong = Boolean(reasonText) && isLongDecisionReason(reasonText);
    const reasonBody = reasonText
      ? el("p", { className: "ac-wb-decision-reason-text", attrs: { "data-decision-reason-text": "true" }, text: reasonText })
      : null;
    const reasonNode = reasonText
      ? reasonLong
        ? el("div", {
            className: "ac-wb-decision-reason",
            attrs: { "data-decision-reason": "true", "data-reason-length": String(reasonText.length), "data-decision-reason-long": "true" },
          }, [
            el("details", { className: "ac-wb-decision-reason-details", attrs: { "data-decision-reason-details": "true" } }, [
              el("summary", {
                attrs: { "data-decision-reason-summary": "true" },
                text: t("wbDecisionReasonLongSummary", { label: t("wbDecisionReasonLabel"), count: String(reasonText.length) }),
              }),
              el("div", { className: "ac-wb-decision-reason-body" }, [
                el("span", { className: "ac-wb-decision-reason-label", attrs: { "data-decision-reason-label": "true" }, text: t("wbDecisionReasonLabel") }),
                reasonBody,
              ]),
            ]),
          ])
        : el("div", {
            className: "ac-wb-decision-reason",
            attrs: { "data-decision-reason": "true", "data-reason-length": String(reasonText.length), "data-decision-reason-long": "false" },
          }, [
            el("span", { className: "ac-wb-decision-reason-label", attrs: { "data-decision-reason-label": "true" }, text: t("wbDecisionReasonLabel") }),
            reasonBody,
          ])
      : null;
    list.append(
      el("li", {
        className: "ac-wb-decision",
        attrs: {
          "data-decision-row": "true",
          "data-actor": decision.actor,
          "data-choice": decision.choice,
          "data-has-reason": reasonText ? "true" : "false",
          "data-has-annotations": decisionAnnotations.length ? "true" : "false",
        },
      }, [
        el("strong", { text: wbSingleLine(decision.actor, 128) }),
        el("span", { text: wbChoiceText(decision.choice) }),
        el("span", { className: "ac-wb-mono", text: wbFormatTime(decision.decidedAt) }),
        reasonNode,
        decisionAnnotations.length
          ? persistedAnnotationsBlock(decisionAnnotations, {
              id: `consoleDecisionAnnotations-${decisionIndex}`,
              context: "decision-history",
              rowIdPrefix: "consoleDecisionAnnotation",
            })
          : null,
      ].filter(Boolean))
    );
  }
  if (gov.decisions.length > 10) {
    list.append(el("li", { className: "ac-wb-hint", text: t("wbApprovalDecisionsMore", { count: gov.decisions.length - 10 }) }));
  }
  return list;
}

/* ------------------------------------------------- Decision preflight (P4?) */

function preflightItemText(item, pre, raw) {
  const params = { ...(item.params || {}) };
  if (item.id === "state") {
    params.state = wbStateText(pre.effectiveState);
    params.raw = String(pre.rawState || "—");
  } else if (item.id === "positive") {
    params.kind = wbKindText(pre.kind);
    params.choice = pre.positiveChoice;
    params.choiceLabel = pre.positiveLabelKey ? t(pre.positiveLabelKey) : pre.positiveChoice;
  } else if (item.id === "unknown-kind") {
    params.kind = wbKindText(pre.kind);
  } else if (item.id === "eligibility") {
    params.eligibility = t(pre.eligibilityKey || "preflightEligibilityNotEligible");
  } else if (item.id === "no-decision") {
    params.reason = t(pre.eligibilityKey || "preflightEligibilityNotEligible");
  } else if (item.id === "non-executable") {
    params.state = wbStateText(pre.effectiveState);
  } else if (item.id === "bound-digest") {
    params.digest = shortBoundDigest(pre.boundDigest);
  }
  return t(item.key, params);
}

function shortBoundDigest(digest) {
  const value = String(digest || "");
  if (!value) return "—";
  if (value.length <= 24) return value;
  return `${value.slice(0, 16)}…${value.slice(-6)}`;
}

function renderApprovalPreflightSection(gov, raw, now) {
  const pre = buildDecisionPreflight(gov, raw, { now });
  if (!pre) return null;
  const fullDigest = pre.boundDigest || "";
  const section = el("section", {
    className: "ac-wb-preflight",
    id: "consoleApprovalPreflight",
    attrs: {
      "aria-labelledby": "consoleApprovalPreflightTitle",
      "data-preflight-state": pre.effectiveState,
      "data-decidable": pre.decidable ? "true" : "false",
      "data-positive-choice": pre.decidable ? pre.positiveChoice || "" : "",
      "data-eligibility": pre.eligibility,
      "data-bound-digest": fullDigest,
    },
  });
  section.append(
    el("h4", { className: "ac-wb-subtitle", id: "consoleApprovalPreflightTitle", text: t("preflightTitle") }),
    el("p", { className: "ac-wb-hint", id: "consoleApprovalPreflightAdvisory", text: t("preflightAdvisory") })
  );
  const list = el("ul", { className: "ac-wb-preflight-list", id: "consoleApprovalPreflightList" });
  for (const item of pre.items) {
    const attrs = { "data-preflight-item": item.id };
    if (item.id === "bound-digest") {
      attrs["data-bound-digest"] = fullDigest;
      attrs.title = fullDigest || "—";
    }
    if (item.id === "positive") {
      attrs["data-positive-choice"] = pre.positiveChoice || "";
    }
    if (item.id === "eligibility") {
      attrs["data-eligibility"] = pre.eligibility;
    }
    list.append(el("li", { attrs, text: preflightItemText(item, pre, raw) }));
  }
  section.append(list);
  return section;
}

export {
  wbApprovalPreviewFor, wbPreviewField, gvkIsFinal, approvalLatestDecision,
  persistedAnnotationsBlock, approvalDefaultChoiceButton, wbDecisionDenialText,
  renderApprovalPreflightSection, approvalDecisionsList, wbDecisionErrorText,
  wbDecisionNoticeText, wbApprovalRawList,
};

export function createApprovalDetail({
  readWorkspace, getWorkbench, wbTaskListRow, resolveRowTitle, scenarioLabelFor,
}) {
  function wbApprovalEntries(task, now) {
    const state = readWorkspace();
    return wbApprovalRawList(task)
      .map((raw) => ({
        raw,
        gov: approvalGovernance(raw, { task, actor: state.actor, now }),
      }))
      .filter((entry) => entry.gov);
  }

  function wbCurrentApprovalDetail(task) {
    const state = readWorkspace();
    const approval = state.currentApproval;
    if (!approval || !approval.approvalId) return null;
    if (task && approval.taskId && approval.taskId !== task.taskId) return null;
    return approval;
  }

  function wbSelectedApprovalId(task) {
    const wb = getWorkbench();
    if (wb.approvalLoading) return wb.approvalLoading;
    if (wb.selectedApprovalId) return wb.selectedApprovalId;
    const detail = wbCurrentApprovalDetail(task);
    return detail ? detail.approvalId : "";
  }

  function wbActiveDecision(approvalId) {
    const wb = getWorkbench();
    const decision = wb.decision;
    if (decision && decision.approvalId === approvalId) {
      return {
        approvalId: decision.approvalId,
        choice: decision.choice || "",
        inFlight: decision.inFlight === true,
        error: decision.error || null,
        notice: decision.notice || null,
      };
    }
    return { approvalId: "", choice: "", inFlight: false, error: null, notice: null };
  }

  /** Stage 8 Technical details: every raw audit field/ID/digest stays reachable
   *  inside this default-closed disclosure (also JSON selectable/copyable). */
  function renderApprovalTechnicalDetails(task, raw, gov) {
    const info = wbApprovalPreviewFor(raw);
    const normalized = info.normalized || null;
    const preview = info.hasPreview && normalized && normalized.status === "ok" ? normalized.preview : null;
    const box = el("div", { className: "ac8-tech", id: "consoleApprovalTechnical", attrs: { "data-technical-details": "true" } });
    const grid = el("dl", { className: "ac-wb-grid ac8-tech-grid", id: "consoleApprovalTechnicalGrid" });
    const add = (labelKey, value, attrs = {}) => {
      grid.append(wbField(labelKey, value === undefined || value === null || value === "" ? "—" : String(value), attrs));
    };
    add("wbTechApprovalId", gov.approvalId, { "data-tech": "approvalId", "data-wb-detail": "approvalId" });
    add("wbTechKindRaw", gov.kind, { "data-tech": "kind", "data-wb-detail": "kind", "data-kind": gov.kind });
    add("wbTechStateRaw", gov.state || gov.effectiveState, { "data-tech": "state", "data-wb-detail": "state", "data-state": gov.state || gov.effectiveState });
    add("wbTechApprovalRev", gov.approvalRev, { "data-tech": "approvalRev", "data-wb-detail": "approvalRev" });
    add("wbTechTaskRev", gov.taskRev, { "data-tech": "taskRev", "data-wb-detail": "taskRev" });
    add("wbTechRequired", String(gov.required), { "data-tech": "required", "data-wb-detail": "required" });
    add("wbTechBoundDigest", gov.boundDigest || "—", { "data-tech": "boundDigest", "data-wb-detail": "boundDigest" });
    add("wbTechExecutable", gov.executable ? "true" : "false", { "data-tech": "executable", "data-wb-detail": "executable", "data-executable": gov.executable ? "true" : "false" });
    add("wbTechDecisionCount", String(gov.count), { "data-tech": "decisionCount" });
    const taskRow = wbTaskListRow(task && task.taskId ? task.taskId : "");
    add("wbTechTaskId", task ? task.taskId : "—", { "data-tech": "taskId", "data-wb-meta": "task" });
    add("wbTechTaskTitle", task ? (resolveRowTitle(task).title || "—") : "—", { "data-tech": "taskTitle" });
    add("wbTechInstructionRef", task ? (task.instructionRef || (task.goal && task.goal.instructionRef) || "—") : "—", { "data-tech": "instructionRef" });
    add("wbTechTaskRev", task ? task.rev : "—", { "data-tech": "taskRev" });
    add("wbTechTaskPhase", task ? task.phase : "—", { "data-tech": "phase" });
    add("wbTechGoalVersion", task && task.goalVersion ? `v${wbSingleLine(task.goalVersion, 32)}` : "—", { "data-tech": "goalVersion" });
    add("wbTechRun", task && task.currentRunId ? task.currentRunId : "—", { "data-tech": "runId" });
    add("wbTechEpoch", task && task.currentRunEpoch !== undefined ? String(task.currentRunEpoch) : "—", { "data-tech": "epoch" });
    add("wbTechNode", task && task.currentRunNodeId ? task.currentRunNodeId : "—", { "data-tech": "nodeId" });
    add("wbTechCreator", task && task.creator ? task.creator : "—", { "data-tech": "creator" });
    add("wbTechScenario", scenarioLabelFor(task) || "—", { "data-tech": "scenario" });
    add("wbTechUpdated", task && (task.updatedAt || (taskRow && taskRow.updatedAt)) ? wbFormatTime(task.updatedAt || taskRow.updatedAt) : "—", { "data-tech": "updatedAt" });
    if (preview) {
      add("wbTechPreviewFiles", `${preview.files.length} (fileCount ${preview.fileCount})`, { "data-tech": "previewFileCount" });
      add("wbTechAdditions", String(preview.additions), { "data-tech": "additions" });
      add("wbTechDeletions", String(preview.deletions), { "data-tech": "deletions" });
      add("wbTechGenerated", preview.generatedAt ? `${preview.generatedAt} · ${wbFormatTime(preview.generatedAt)}` : "—", { "data-tech": "generatedAt" });
      add("wbTechWorkspaceRev", preview.workspaceRev || "—", { "data-tech": "workspaceRev" });
      add("wbTechPreviewDigest", preview.previewDigest || "—", { "data-tech": "previewDigest" });
      add("wbTechBaselineDigest", preview.baselineDigest || "—", { "data-tech": "baselineDigest" });
      add("wbTechTruncated", preview.truncated ? "true" : "false", { "data-tech": "truncated" });
      add("wbTechRedactions", String(preview.redactions), { "data-tech": "redactions" });
      add("wbTechSchema", preview.schemaVersion || "—", { "data-tech": "schemaVersion" });
    } else {
      add("wbTechPreview", info.hasPreview ? `malformed: ${normalized && normalized.reason ? normalized.reason : "unknown"}` : "none", { "data-tech": "previewState" });
    }
    box.append(grid);
    // Raw preview file flags (binary / protected / outsideAllow / truncated).
    const flagsList = el("ul", { className: "ac8-tech-flags", id: "consoleTechnicalPreviewFlags", attrs: { "data-tech-flags": "true" } });
    if (preview) {
      for (const file of preview.files) {
        const bits = [];
        for (const key of ["binary", "protected", "outsideAllow", "truncated", "omitted"]) {
          if (file && file[key] === true) bits.push(key);
        }
        if (bits.length) {
          flagsList.append(el("li", { text: `${wbSingleLine(file.path, 200)} — ${bits.join(", ")}` }));
        }
      }
    }
    if (!flagsList.childElementCount) flagsList.append(el("li", { text: "—" }));
    box.append(el("h4", { className: "ac-wb-subtitle", text: t("wbTechFlags") }), flagsList);
    // Full technical JSON (selectable/copyable; clipboard copy is best-effort).
    const payload = {
      task: task
        ? {
            taskId: task.taskId,
            rev: task.rev,
            phase: task.phase,
            goalVersion: task.goalVersion,
            creator: task.creator,
            currentRunId: task.currentRunId || "",
            currentRunEpoch: task.currentRunEpoch ?? "",
            currentRunNodeId: task.currentRunNodeId || "",
            updatedAt: task.updatedAt || "",
            scenario: scenarioLabelFor(task) || "",
          }
        : null,
      approval: {
        approvalId: gov.approvalId,
        kind: gov.kind,
        state: gov.state || gov.effectiveState,
        effectiveState: gov.effectiveState,
        taskRev: gov.taskRev,
        approvalRev: gov.approvalRev,
        requiredApprovals: gov.required,
        boundDigest: gov.boundDigest,
        executable: gov.executable,
        choices: Array.isArray(raw.choices) ? raw.choices : [],
        approvalsRemaining: gov.remaining,
        decisionCount: gov.count,
        decisions: gov.decisions,
        decisionReason: raw.decisionReason ?? null,
      },
      preview: preview
        ? {
            schemaVersion: preview.schemaVersion,
            generatedAt: preview.generatedAt,
            workspaceRev: preview.workspaceRev,
            previewDigest: preview.previewDigest,
            baselineDigest: preview.baselineDigest,
            fileCount: preview.fileCount,
            additions: preview.additions,
            deletions: preview.deletions,
            truncated: preview.truncated,
            redactions: preview.redactions,
            files: preview.files,
          }
        : null,
    };
    let jsonText = "";
    try { jsonText = JSON.stringify(payload, null, 2); } catch { jsonText = "{}"; }
    box.append(
      el("h4", { className: "ac-wb-subtitle", text: t("wbTechTechnicalJson") }),
      el("div", { className: "ac8-tech-copy" }, [
        el("button", {
          className: "ac-btn ac-btn-secondary ac-btn-sm",
          id: "consoleTechnicalCopy",
          attrs: { type: "button", "data-action": "copy-technical-details" },
          text: t("wbDefaultTechnicalCopy"),
        }),
        el("span", { className: "ac-wb-hint", id: "consoleTechnicalCopyStatus", attrs: { role: "status", "aria-live": "polite" } }),
      ]),
      el("pre", { className: "ac8-tech-json", id: "consoleTechnicalJson", attrs: { tabindex: "0" }, text: jsonText })
    );
    return box;
  }

  return {
    wbApprovalEntries, wbCurrentApprovalDetail, wbSelectedApprovalId, wbActiveDecision,
    renderApprovalTechnicalDetails,
  };
}
