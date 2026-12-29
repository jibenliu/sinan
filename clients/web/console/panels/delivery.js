// Delivery export and takeover guidance. Buttons emit intents for the shell.

import { deliveryExportCommand } from "../core/defaultview.js";
import { el } from "../core/dom.js";
import { formatTime } from "../core/format.js";
import { SELECTORS } from "../core/selectors.js";
import { takeoverBlockedGuidance } from "../core/stage3b.js";
import { t } from "../shell/language.js";

function safeRelativePath(value) {
  return typeof value === "string" && value.length > 0 && value.length <= 200 &&
    value === value.trim() && !value.startsWith("/") && !value.includes("\\") &&
    !/[\u0000-\u001f\u007f]/.test(value) &&
    value.split("/").every((part) => part && part !== "." && part !== "..");
}

function outputApplyDetails(task) {
  const a = task.outputApply;
  if (!a || typeof a !== "object" || Array.isArray(a)) return null;
  if (a.taskId !== task.taskId || a.projectId !== task.projectId ||
      a.runId !== task.currentRunId || a.nodeId !== task.currentRunNodeId ||
      !Number.isFinite(Date.parse(a.recordedAt)) ||
      !Number.isInteger(a.attempt) || a.attempt < 0 || a.attempt > 10000 ||
      !Number.isInteger(a.conflictCount) || a.conflictCount < 0 ||
      a.conflictCount > 1000000 || !Array.isArray(a.conflictPaths) ||
      a.conflictPaths.length > 20 || !a.conflictPaths.every(safeRelativePath)) return null;
  const paths = a.conflictPaths;
  if (new Set(paths).size !== paths.length) return null;
  const failed = a.status === "FAILED";
  const applied = (a.status === "APPLIED" && a.reasonCode === "APPLIED") ||
    (a.status === "SKIPPED" && a.reasonCode === "NO_CHANGES");
  const conflict = failed && a.reasonCode === "APPLY_CONFLICT";
  const otherFailure = failed && a.reasonCode === "APPLY_FAILED";
  if (!applied && !conflict && !otherFailure) return null;
  if (conflict) {
    if (a.conflictCount < 1 || paths.length < 1 || paths.length > a.conflictCount) return null;
  } else if (a.conflictCount !== 0 || paths.length !== 0) return null;
  return a;
}

function outputApplyRetry(task) {
  const command = task.latestOutputApplyRetry;
  if (!command || typeof command !== "object" || Array.isArray(command)) return null;
  if (command.kind !== "RETRY_OUTPUT_APPLY" || typeof command.commandId !== "string" ||
      !command.commandId || command.runId !== task.currentRunId ||
      command.targetNodeId !== task.currentRunNodeId || command.expectedPhase !== "DONE") return null;
  const status = typeof command.status === "string" ? command.status : "";
  if (!["PENDING", "DELIVERED", "ACCEPTED", "APPLIED", "REJECTED", "UNKNOWN", "UNSUPPORTED"].includes(status)) return null;
  return { ...command, busy: ["PENDING", "DELIVERED", "ACCEPTED"].includes(status) };
}

function renderOutputApply(output) {
  const apply = output.apply;
  if (!apply || apply.status !== "FAILED") return [];
  const nodes = [
    el("p", {
      id: "consoleOutputApplyStatus",
      attrs: { role: "status", "data-apply-status": apply.reasonCode },
      text: t(apply.reasonCode === "APPLY_CONFLICT" ? "resultApplyConflict" : "resultApplyFailed"),
    }),
  ];
  if (apply.reasonCode === "APPLY_CONFLICT" && apply.conflictPaths.length) {
    nodes.push(el("p", {
      className: "ac-hint",
      id: "consoleOutputApplyConflictPaths",
      text: t("resultApplyConflictPaths", { paths: apply.conflictPaths.join(", ") }),
    }));
    if (apply.conflictCount > apply.conflictPaths.length) {
      nodes.push(el("p", {
        className: "ac-hint",
        text: t("resultApplyConflictMore", { count: apply.conflictCount - apply.conflictPaths.length }),
      }));
    }
  }
  const retry = output.retry;
  if (retry && retry.busy) {
    nodes.push(el("p", {
      className: "ac-hint",
      id: "consoleOutputApplyRetryState",
      text: t("resultApplyRetryInFlight"),
    }));
  } else if (retry && retry.status === "APPLIED") {
    nodes.push(el("p", {
      className: "ac-hint",
      id: "consoleOutputApplyRetryState",
      text: t("resultApplyRetryApplied"),
    }));
  } else if (retry && retry.status === "REJECTED") {
    nodes.push(el("p", {
      className: "ac-hint",
      id: "consoleOutputApplyRetryState",
      text: t("resultApplyRetryRejected"),
    }));
  }
  nodes.push(el("button", {
    className: "ac-btn ac-btn-secondary",
    id: "consoleRetryOutputApply",
    text: t(retry && retry.busy ? "resultApplyRetryBusy" : "resultApplyRetry"),
    attrs: {
      type: "button",
      "data-action": "retry-output-apply",
      "data-task-id": apply.taskId,
      "data-attempt": apply.attempt,
      disabled: retry && retry.busy ? "disabled" : undefined,
    },
  }));
  nodes.push(el("span", {
    id: "consoleOutputApplyRetryNotice",
    attrs: { role: "status" },
  }));
  return nodes;
}

// An approval alone says nothing about the local mirror or a later merge.
function outputDetails(task) {
  const r = task.outputReceipt;
  const unknown = { text: t("resultDelivery"), status: "unknown" };
  const apply = outputApplyDetails(task);
  const retry = apply && apply.status === "FAILED" ? outputApplyRetry(task) : null;
  if (!r || !task.currentRunId || !task.currentRunNodeId ||
      r.taskId !== task.taskId || r.runId !== task.currentRunId ||
      r.projectId !== task.projectId || r.nodeId !== task.currentRunNodeId ||
      !Number.isFinite(Date.parse(r.recordedAt))) return unknown;
  const hash = (s) => typeof s === "string" && /^sha256:[a-f0-9]{64}$/.test(s);
  const snapshot = hash(r.manifestDigest) && hash(r.baselineDigest);
  if (r.appliedToSource !== undefined && r.appliedToSource !== true) return unknown;
  if (r.status === "EXPORTED") {
    if (r.reasonCode !== "EXPORTED" || r.directoryName !== task.taskId ||
        !/^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(r.directoryName) ||
        !snapshot || !hash(r.markerDigest) || r.manifestDigest === r.baselineDigest ||
        !Number.isInteger(r.fileCount) || r.fileCount < 0 || r.fileCount > 2048 ||
        !Number.isInteger(r.deletedCount) || r.deletedCount < 0 || r.deletedCount > 1000000 ||
        r.fileCount + r.deletedCount === 0) return unknown;
    const applied = apply ? apply.status === "APPLIED" : r.appliedToSource === true;
    const text = t(applied ? "resultExportedApplied" : "resultExported",
      { files: r.fileCount, deleted: r.deletedCount });
    const command = `python -m node.verify_output "<OUTPUT_ROOT>/${r.directoryName}" --marker-digest ${r.markerDigest}`;
    return {
      text, status: "exported", apply, retry, taskId: task.taskId,
      details: el("details", { className: "ac-disclosure", id: "consoleOutputProof" }, [
        el("summary", { text: t("resultVerify") }),
        el("p", { text: t("resultLocation", { machine: r.nodeId, at: formatTime(r.recordedAt) }) }),
        el("pre", { className: "ac8-delivery-command", text: r.directoryName + "/.sinan-output.json" }),
        el("p", { text: t("resultVerifyHelp") }),
        el("pre", { className: "ac8-delivery-command", attrs: { tabindex: "0" }, text: command }),
      ]),
    };
  }
  const messages = {
    FAILED: { PERMISSION_DENIED: "resultDenied", SNAPSHOT_MISMATCH: "resultMismatch",
      OUTPUT_INVALID: "resultInvalid", EXPORT_FAILED: "resultFailed",
      APPLY_CONFLICT: "resultApplyConflict", APPLY_FAILED: "resultApplyFailed" },
    SKIPPED: { WORKSPACE_MISSING: "resultMissing", NOT_CONFIGURED: "resultDisabled",
      QUARANTINED: "resultIsolated", NO_CHANGES: "resultUnchanged" },
  };
  const reasons = Object.hasOwn(messages, r.status) && messages[r.status];
  if (!reasons || !Object.hasOwn(reasons, r.reasonCode)) return unknown;
  if (r.reasonCode === "NO_CHANGES" && (!snapshot || r.manifestDigest !== r.baselineDigest ||
      r.fileCount !== 0 || r.deletedCount !== 0)) return unknown;
  return { text: t(reasons[r.reasonCode]), status: r.status.toLowerCase(), apply, retry, taskId: task.taskId };
}

function renderAcceptedResult(task, insight) {
  if (task?.phase !== "DONE" || !task.taskId) return null;
  const goal = task.goal || {};
  const paths = (Array.isArray(goal.allow) ? goal.allow : [])
    .map((item) => String(item?.objectRef || ""))
    .filter((path) => path.startsWith("path:"))
    .map((path) => path.slice(5, 165)).slice(0, 6);
  const line = String(goal.instructionRef || task.instructionRef || "").split(/[\r\n]/, 1)[0].trim();
  const title = line.length > 240 ? line.slice(0, 239) + "…" : line;
  const checks = insight.evidenceEligible === "eligible" ? t("resultVerified") : t("resultReviewEvidence");
  const protectedTask = Boolean(task.scenarioPack || task.approvalPolicy?.makerChecker ||
    task.approvalPolicy?.requiredApprovals > 1 || task.acceptanceMode === "ACCEPTANCE_V1");
  const scope = paths.length ? t("resultScope", { paths: paths.join(", ") }) : "";
  const output = outputDetails(task);
  const summary = [
    t("resultSource", { project: task.projectId || "—", task: task.taskId, version: task.goalVersion || "—" }),
    title && t("resultGoal", { title }), scope, checks, output.text,
    task.developmentSession ? t("resultSession", { session: task.developmentSession }) : "",
    protectedTask ? t("resultProtected") : "", t("resultNext"),
  ].filter(Boolean).join("\n");
  return el("section", { className: "ac-wb-section", id: "consoleAcceptedResult" }, [
    el("h3", { text: t("resultAccepted") }),
    el("p", { text: checks }),
    ...(scope ? [el("p", { text: scope })] : []),
    el("p", { text: output.text, id: "consoleOutputStatus", attrs: { "data-result": output.status } }),
    output.details,
    ...renderOutputApply(output),
    el("button", { className: "ac-btn ac-btn-secondary",
      attrs: { type: "button", "data-action": "result-export" }, text: t("resultHow") }),
    el("details", { className: "ac-disclosure" }, [
      el("summary", { text: t("resultContinue") }),
      el("pre", { className: "ac8-delivery-command", id: "consoleContinuation", text: summary }),
      el("button", { className: "ac-btn ac-btn-secondary",
        attrs: { type: "button", "data-action": "copy-continuation" }, text: t("resultCopy") }),
      ...(!protectedTask ? [el("button", { className: "ac-btn ac-btn-primary",
        attrs: { type: "button", "data-action": "continue-task", "data-task-id": task.taskId },
        text: t("resultNewTask") })] : []),
      el("span", { id: "consoleContinuationStatus", attrs: { role: "status" } }),
    ]),
  ]);
}

/**
 * Stage 19: DONE-only delivery guidance (read-only, node-local export CLI).
 * Rendered only inside Overview Technical details for a task whose phase is
 * exactly DONE; non-DONE tasks have no node at all. This is guidance + copy
 * only: it never runs an export, downloads files, or shows an "exported" state.
 */
function renderDeliveryGuidance(task) {
  const command = deliveryExportCommand(task);
  if (!command) return null;
  const limits = [
    "deliveryGuidanceLimitDone",
    "deliveryGuidanceLimitNode",
    "deliveryGuidanceLimitExport",
    "deliveryGuidanceLimitReadonly",
    "deliveryGuidanceLimitPlaceholders",
  ].map((key, index) => el("li", { id: `consoleDeliveryLimit-${index + 1}`, text: t(key) }));
  return el("section", {
    className: "ac8-delivery-guidance",
    id: SELECTORS.deliveryGuidance,
    attrs: {
      "data-delivery-guidance": "true",
      "data-task-id": String(task.taskId || ""),
      "data-readonly": "true",
      "aria-labelledby": "consoleDeliveryGuidanceTitle",
    },
  }, [
    el("h4", { className: "ac8-delivery-title", id: SELECTORS.deliveryGuidanceTitle, text: t("deliveryGuidanceTitle") }),
    el("p", { className: "ac-wb-hint", id: "consoleDeliveryGuidanceIntro", text: t("deliveryGuidanceIntro") }),
    el("pre", {
      className: "ac8-delivery-command",
      id: SELECTORS.deliveryCommand,
      attrs: { tabindex: "0", "aria-label": t("deliveryCommandLabel") },
      text: command,
    }),
    el("div", { className: "ac8-delivery-copy-row" }, [
      el("button", {
        className: "ac-btn ac-btn-secondary ac-btn-sm",
        id: SELECTORS.deliveryCommandCopy,
        attrs: {
          type: "button",
          "data-action": "copy-delivery-command",
          "data-copy-target": "consoleDeliveryCommand",
          "data-focus-key": "delivery-command-copy",
        },
        text: t("deliveryCommandCopy"),
      }),
      el("span", {
        className: "ac-wb-status",
        id: SELECTORS.deliveryCommandCopyStatus,
        attrs: { role: "status", "aria-live": "polite" },
      }),
    ]),
    el("ul", { className: "ac8-delivery-limits", id: SELECTORS.deliveryGuidanceLimits }, limits),
    el("p", { className: "ac-wb-hint", id: SELECTORS.deliveryGuidanceDocs, text: t("deliveryGuidanceDocs") }),
  ]);
}

function takeoverBlockedOperatorNote(guidance) {
  return t("takeoverBlockedNoteTemplate", {
    taskId: guidance.taskId || "—",
    takeoverId: guidance.takeoverId || "—",
    source: guidance.sourceNodeId || t("takeoverBlockedUnknownNode"),
    target: guidance.targetNodeId || t("takeoverBlockedUnknownNode"),
    error: guidance.error || t("takeoverBlockedUnknownError"),
  });
}

/**
 * Stage 21 UI-only guidance: task.phase BLOCKED + latestTakeover FAILED.
 * Low-noise explanation beside the Overview blocked hero. Read-only: no retry,
 * cancel, transition or network call exists here, and nothing is presented as
 * a recovery control. Non-BLOCKED / non-FAILED tasks render nothing.
 */
function renderTakeoverBlockedGuidance(task) {
  const guidance = takeoverBlockedGuidance(task);
  if (!guidance) return null;
  const source = guidance.sourceNodeId || t("takeoverBlockedUnknownNode");
  const target = guidance.targetNodeId || t("takeoverBlockedUnknownNode");
  const errorText = `${guidance.error || t("takeoverBlockedUnknownError")}${guidance.errorTruncated ? "…" : ""}`;
  const noteText = takeoverBlockedOperatorNote(guidance);
  const facts = [
    el("div", { className: "ac8-takeover-guidance-fact" }, [
      el("dt", { text: t("takeoverBlockedErrorLabel") }),
      el("dd", { id: SELECTORS.takeoverBlockedError, attrs: { "data-takeover-blocked": "error" }, text: errorText }),
    ]),
    el("div", { className: "ac8-takeover-guidance-fact" }, [
      el("dt", { text: t("takeoverBlockedRouteLabel") }),
      el("dd", { attrs: { "data-takeover-blocked": "route" } }, [
        el("span", { id: SELECTORS.takeoverBlockedSource, text: source }),
        el("span", { attrs: { "aria-hidden": "true" }, text: " → " }),
        el("span", { id: SELECTORS.takeoverBlockedTarget, text: target }),
      ]),
    ]),
  ];
  if (guidance.bundleSize !== null) {
    facts.push(
      el("div", { className: "ac8-takeover-guidance-fact" }, [
        el("dt", { text: t("takeoverBlockedBundleLabel") }),
        el("dd", { id: "consoleTakeoverBlockedBundle", attrs: { "data-takeover-blocked": "bundle-size" }, text: t("takeoverBlockedBundleSize", { bytes: String(guidance.bundleSize) }) }),
      ])
    );
  }
  return el("section", {
    className: "ac8-takeover-guidance",
    id: SELECTORS.takeoverBlockedGuidance,
    attrs: {
      "data-takeover-blocked-guidance": "true",
      "data-takeover-state": "FAILED",
      "data-source-node": guidance.sourceNodeId || "",
      "data-target-node": guidance.targetNodeId || "",
      "data-readonly": "true",
      "aria-labelledby": "consoleTakeoverBlockedGuidanceTitle",
    },
  }, [
    el("h4", { className: "ac8-takeover-guidance-title", id: SELECTORS.takeoverBlockedGuidanceTitle, text: t("takeoverBlockedGuidanceTitle") }),
    el("p", { className: "ac-wb-hint", id: "consoleTakeoverBlockedGuidanceIntro", text: t("takeoverBlockedGuidanceIntro") }),
    el("dl", { className: "ac8-takeover-guidance-facts" }, facts),
    el("p", { className: "ac-wb-hint", id: SELECTORS.takeoverBlockedNoRetry, attrs: { "data-takeover-blocked": "no-retry" }, text: t("takeoverBlockedNoRetry") }),
    el("h5", { className: "ac8-takeover-guidance-subtitle", id: "consoleTakeoverBlockedNextHeading", text: t("takeoverBlockedNextHeading") }),
    el("ul", { className: "ac8-takeover-guidance-steps", id: SELECTORS.takeoverBlockedNextSteps }, [
      ["audit", "takeoverBlockedNextAudit"],
      ["cap", "takeoverBlockedNextCap"],
      ["runbook", "takeoverBlockedNextRunbook"],
    ].map(([key, labelKey], index) => el("li", { id: `consoleTakeoverBlockedStep-${index + 1}`, attrs: { "data-takeover-blocked-step": key }, text: t(labelKey) }))),
    el("p", { className: "ac-wb-hint", id: SELECTORS.takeoverBlockedDocs, text: t("takeoverBlockedDocs") }),
    el("p", { className: "ac8-takeover-guidance-note-label", id: "consoleTakeoverBlockedNoteLabel", text: t("takeoverBlockedNoteLabel") }),
    el("pre", { className: "ac8-takeover-guidance-note", id: SELECTORS.takeoverBlockedOperatorNote, attrs: { tabindex: "0", "aria-labelledby": "consoleTakeoverBlockedNoteLabel" }, text: noteText }),
    el("div", { className: "ac8-takeover-guidance-copy-row" }, [
      el("button", {
        className: "ac-btn ac-btn-secondary ac-btn-sm",
        id: SELECTORS.takeoverBlockedCopy,
        attrs: { type: "button", "data-action": "copy-takeover-blocked-note", "data-copy-target": "consoleTakeoverBlockedOperatorNote", "data-focus-key": "takeover-blocked-copy" },
        text: t("takeoverBlockedCopy"),
      }),
      el("span", { className: "ac-wb-status", id: SELECTORS.takeoverBlockedCopyStatus, attrs: { role: "status", "aria-live": "polite" } }),
    ]),
  ]);
}

export { renderTakeoverBlockedGuidance, renderDeliveryGuidance, renderAcceptedResult };
