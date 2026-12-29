import { el, byId } from "../core/dom.js";
import {
  normalizeHandoffForTask, handoffSignature, singleLine as wbSingleLine,
} from "../core/workbench.js";
import { wbFormatTime, wbField, wbKindText, wbStateText, wbChoiceText } from "./common.js";
import { capturePanelsSnapshot, restorePanelsSnapshot } from "./focus.js";
import { locale, t } from "../shell/language.js";

function handoffRenderSignature(task) {
  const normalized = normalizeHandoffForTask(task ? task.latestHandoff : null, task);
  return JSON.stringify({
    locale: locale,
    taskId: task.taskId,
    handoff: handoffSignature(normalized),
  });
}

function wbHandoffBlock(id, titleKey, children) {
  const block = el("div", { className: "ac-wb-handoff-block", id });
  block.append(el("h3", { text: t(titleKey) }));
  for (const child of children) {
    if (child) block.append(child);
  }
  return block;
}

function wbBoolText(value) {
  if (value === true) return t("wbBoolTrue");
  if (value === false) return t("wbBoolFalse");
  return "—";
}

function wbBoolAttr(value) {
  return value === true ? "true" : value === false ? "false" : "unknown";
}

function wbMissingText(value) {
  return value === null || value === undefined || value === "" ? "—" : String(value);
}

function wbHandoffTimeText(value) {
  return value ? wbFormatTime(value) : "—";
}

export function createHandoffPanel({ getWorkbench, rememberPanel }) {
  function renderWorkbenchHandoff(task) {
    const wb = getWorkbench();
    const container = byId("consoleHandoff");
    if (!container) return;
    const normalized = normalizeHandoffForTask(task ? task.latestHandoff : null, task);
    const signature = handoffRenderSignature(task);
    if (normalized.status === "none") {
      container.hidden = true;
      if (container.childElementCount) container.replaceChildren();
      container.dataset.handoffState = "none";
      rememberPanel("handoff", signature);
      return;
    }
    if (container.childElementCount && wb.sectionKeys.handoff === signature) {
      container.hidden = false;
      return;
    }
    const snapshot = capturePanelsSnapshot(container);
    const body = [];
    body.push(
      el("div", { className: "ac-wb-head" }, [
        el("h2", { className: "ac-wb-title", id: "consoleHandoffTitle", text: t("wbHandoffTitle") }),
      ])
    );
    body.push(el("p", { className: "ac-wb-hint", id: "consoleHandoffNote", text: t("wbHandoffNote") }));
    if (normalized.status !== "ok") {
      body.push(
        el("div", {
          className: "ac-wb-alert",
          id: "consoleHandoffMalformed",
          attrs: { role: "status", "data-tone": "warning", "data-wb-handoff-state": "malformed" },
          text: t("wbHandoffUnavailable", { reason: wbSingleLine(normalized.reason, 200) }),
        })
      );
      container.hidden = false;
      container.dataset.handoffState = "malformed";
      container.replaceChildren(...body);
      rememberPanel("handoff", signature);
      restorePanelsSnapshot(container, snapshot);
      return;
    }
    const p = normalized.preview;
    const grid = el("dl", { className: "ac-wb-grid" });
    const truncatedValue = p.truncatedKnown ? p.truncated : null;
    grid.append(
      wbField("wbHandoffHandoffId", p.handoffId || "—", { "data-wb-handoff": "handoffId" }),
      wbField("wbHandoffFromRun", p.fromRunId || "—", { "data-wb-handoff": "fromRunId" }),
      wbField("wbHandoffFromEpoch", p.fromEpoch || "—", { "data-wb-handoff": "fromEpoch" }),
      wbField("wbHandoffFromGoal", p.fromGoalVersion || "—", { "data-wb-handoff": "fromGoalVersion" }),
      wbField("wbHandoffToRun", p.toRunId || "—", { "data-wb-handoff": "toRunId" }),
      wbField("wbHandoffToEpoch", p.toEpoch || "—", { "data-wb-handoff": "toEpoch" }),
      wbField("wbHandoffToGoal", p.toGoalVersion || "—", { "data-wb-handoff": "toGoalVersion" }),
      wbField("wbHandoffPriorWorkspace", p.priorWorkspaceRev || "—", { "data-wb-handoff": "priorWorkspaceRev" }),
      wbField("wbHandoffBundleEligible", wbBoolText(p.priorBundleEligible), {
        "data-wb-handoff": "priorBundleEligible",
        "data-value": wbBoolAttr(p.priorBundleEligible),
      }),
      wbField("wbHandoffPriorApprovalCount", wbMissingText(p.priorApprovalCount), {
        "data-wb-handoff": "priorApprovalCount",
        "data-value": p.priorApprovalCount === null ? "unknown" : String(p.priorApprovalCount),
      }),
      wbField("wbHandoffPriorManifestCount", wbMissingText(p.manifestCount), {
        "data-wb-handoff": "manifestCount",
        "data-value": p.manifestCount === null ? "unknown" : String(p.manifestCount),
      }),
      wbField(
        "wbHandoffUnresolvedCount",
        p.unresolvedEffectsKnown ? String(p.unresolvedEffects.length) : "—",
        {
          "data-wb-handoff": "unresolvedEffects",
          "data-value": p.unresolvedEffectsKnown ? String(p.unresolvedEffects.length) : "unknown",
        }
      ),
      wbField("wbHandoffDigest", p.handoffDigest || "—", { "data-wb-handoff": "handoffDigest" }),
      wbField("wbHandoffCreatedAt", wbHandoffTimeText(p.createdAt), { "data-wb-handoff": "createdAt" }),
      wbField("wbHandoffTruncated", wbBoolText(truncatedValue), {
        "data-wb-handoff": "truncated",
        "data-value": wbBoolAttr(truncatedValue),
      })
    );
    body.push(grid);
    if (normalized.warnings.length) {
      const warnings = el("div", {
        className: "ac-wb-warnings",
        id: "consoleHandoffWarnings",
        attrs: { role: "status", "data-tone": "warning" },
      });
      warnings.append(el("strong", { text: t("wbHandoffNotices") }));
      const list = el("ul");
      for (const warning of normalized.warnings) {
        list.append(el("li", { attrs: { "data-handoff-warning": warning.key || "" }, text: t(warning.key, warning.params || {}) }));
      }
      warnings.append(list);
      body.push(warnings);
    }
    // Bundle
    const bundleNodes = [];
    if (p.priorBundleId === "—" && p.priorBundleRef === "—") {
      bundleNodes.push(el("p", { className: "ac-wb-hint", text: t("wbHandoffNoBundle") }));
    }
    const bundleGrid = el("dl", { className: "ac-wb-grid" });
    bundleGrid.append(
      wbField("wbHandoffPriorBundleId", p.priorBundleId, { "data-wb-handoff": "priorBundleId" }),
      wbField("wbHandoffPriorBundleRef", p.priorBundleRef, { "data-wb-handoff": "priorBundleRef" }),
      wbField("wbHandoffPriorArtifactRef", p.priorArtifactRef, { "data-wb-handoff": "priorArtifactRef" }),
      wbField("wbHandoffPriorBundleDigest", p.priorBundleDigest, { "data-wb-handoff": "priorBundleDigest" }),
      wbField("wbHandoffPriorWorkspace", p.priorWorkspaceRev || "—", { "data-wb-handoff": "priorWorkspaceRev" })
    );
    bundleNodes.push(bundleGrid);
    body.push(wbHandoffBlock("consoleHandoffBundle", "wbHandoffBundle", bundleNodes));
    // Assertions
    const a = p.assertions;
    const assertionNodes = [
      el("p", {
        className: "ac-wb-hint",
        attrs: {
          "data-wb-handoff": "assertions",
          "data-known": [a.total, a.pass, a.fail, a.unknown, a.missing].every((v) => v !== null) ? "true" : "false",
        },
        text: t("wbHandoffAssertionsSummary", {
          total: wbMissingText(a.total),
          pass: wbMissingText(a.pass),
          fail: wbMissingText(a.fail),
          unknown: wbMissingText(a.unknown),
          missing: wbMissingText(a.missing),
        }),
      }),
    ];
    if (a.missingAssertionIds.length) {
      const list = el("ul");
      for (const id of a.missingAssertionIds) {
        list.append(el("li", {}, [el("code", { text: id })]));
      }
      assertionNodes.push(list);
    }
    body.push(wbHandoffBlock("consoleHandoffAssertions", "wbHandoffAssertions", assertionNodes));
    // Approvals
    const approvalNodes = [];
    if (!p.priorApprovals.length) {
      approvalNodes.push(el("p", { className: "ac-wb-hint", text: t("wbHandoffNoApprovals") }));
    } else {
      const list = el("ul", { className: "ac-wb-list" });
      for (const approval of p.priorApprovals) {
        list.append(
          el("li", {
            className: "ac-wb-handoff-approval",
            attrs: {
              "data-handoff-approval": "true",
              "data-approval-id": approval.approvalId,
              "data-kind": approval.kind,
              "data-state": approval.state,
              "data-choice": approval.choice,
            },
          }, [
            el("strong", {
              text: `${wbKindText(approval.kind)} · ${wbStateText(approval.state)} · ${wbChoiceText(approval.choice)} · ${approval.approvalId}`,
            }),
            el("span", {
              className: "ac-wb-hint",
              attrs: { "data-handoff-approval-meta": "true" },
              text: t("wbHandoffApprovalMeta", {
                decisionRef: approval.decisionRef || "—",
                approvalRev: approval.approvalRev || "—",
                created: wbHandoffTimeText(approval.createdAt),
                updated: wbHandoffTimeText(approval.updatedAt),
              }),
            }),
          ])
        );
      }
      approvalNodes.push(list);
    }
    body.push(wbHandoffBlock("consoleHandoffApprovals", "wbHandoffApprovals", approvalNodes));
    // Manifests
    const manifestNodes = [];
    if (!p.manifestDigests.length) {
      manifestNodes.push(
        el("p", {
          className: "ac-wb-hint",
          text:
            p.manifestCount === null
              ? t("wbHandoffManifestsUnknown")
              : p.manifestCount
                ? t("wbHandoffNoDigests", { count: p.manifestCount })
                : t("wbHandoffNoManifests"),
        })
      );
    } else {
      const list = el("ul");
      for (const digest of p.manifestDigests) {
        list.append(el("li", { attrs: { "data-handoff-digest": "true" } }, [el("code", { text: digest })]));
      }
      manifestNodes.push(list);
      if (p.manifestTruncated) {
        manifestNodes.push(
          el("p", {
            className: "ac-wb-hint",
            text: t("wbHandoffDigestsShown", {
              shown: p.manifestDigests.length,
              total: wbMissingText(p.manifestCount),
            }),
          })
        );
      }
    }
    body.push(wbHandoffBlock("consoleHandoffManifests", "wbHandoffManifests", manifestNodes));
    // Instructions
    const instructionGrid = el("dl", { className: "ac-wb-grid" });
    instructionGrid.append(
      wbField("wbHandoffPrior", p.instructionRefs.prior || "—", { "data-wb-handoff": "instructionPrior" }),
      wbField("wbHandoffNew", p.instructionRefs.new || "—", { "data-wb-handoff": "instructionNew" })
    );
    body.push(wbHandoffBlock("consoleHandoffInstructions", "wbHandoffInstructions", [instructionGrid]));
    // Unresolved effects
    const effectNodes = [];
    if (!p.unresolvedEffectsKnown) {
      effectNodes.push(el("p", { className: "ac-wb-hint", text: t("wbHandoffEffectsUnknown") }));
    } else if (!p.unresolvedEffects.length) {
      effectNodes.push(el("p", { className: "ac-wb-hint", text: t("wbHandoffNoEffects") }));
    } else {
      const list = el("ul");
      for (const effect of p.unresolvedEffects) {
        list.append(el("li", { attrs: { "data-handoff-effect": "true" } }, [el("code", { text: effect })]));
      }
      effectNodes.push(list);
    }
    body.push(wbHandoffBlock("consoleHandoffEffects", "wbHandoffEffects", effectNodes));
    container.hidden = false;
    container.dataset.handoffState = "ok";
    container.replaceChildren(...body);
    rememberPanel("handoff", signature);
    restorePanelsSnapshot(container, snapshot);
  }

  return { renderWorkbenchHandoff };
}
