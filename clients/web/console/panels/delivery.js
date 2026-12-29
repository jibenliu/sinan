// Delivery export and takeover guidance. Buttons emit intents for the shell.

import { deliveryExportCommand } from "../core/defaultview.js";
import { el } from "../core/dom.js";
import { SELECTORS } from "../core/selectors.js";
import { takeoverBlockedGuidance } from "../core/stage3b.js";
import { t } from "../shell/language.js";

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

export { renderTakeoverBlockedGuidance, renderDeliveryGuidance };
