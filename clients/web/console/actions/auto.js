// One automatic start-up loop per simple-mode task.

import {
  upperCode, isServerChoice, decisionRequestBody, decisionIdempotencyKey,
} from "../core/workbench.js";
import { safeErrorText } from "../shell/dom.js";
import { t } from "../shell/language.js";

function simpleAutoSleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// The caller checks task policy before selecting an explicitly delegated action.
export function autoDecisionForApproval(pending, { acceptFinal = false } = {}) {
  const kind = upperCode(pending && pending.kind, 32);
  if (kind === "CORRECTION") return "CORRECT";
  if (kind === "FINAL" && acceptFinal === true) return "ACCEPT";
  return "";
}

export function createSimpleAutoAdvance({ bridge, setNotice }) {
  const simpleAutoRuns = new Set();

  // Each action is opt-in. The default loop stops after one intermediate
  // confirmation. A new goal or a new round requires another review.
  // Both explicit actions use the same approval API, body, idempotency and
  // authority checks as the workbench buttons; no server rule is bypassed.
  async function autoAdvanceSimpleTask(taskId, { acceptFinal = false } = {}) {
    if (!taskId || simpleAutoRuns.has(taskId)) return;
    simpleAutoRuns.add(taskId);
    const submitted = new Set();
    const deadline = Date.now() + 20 * 60 * 1000;
    try {
      while (Date.now() < deadline) {
        let task;
        try {
          task = await bridge.api(`/v1/tasks/${encodeURIComponent(taskId)}`);
        } catch {
          await simpleAutoSleep(1500);
          continue;
        }
        // Only legacy simple tasks can use this decision loop.
        if (task?.acceptanceMode && task.acceptanceMode !== "LEGACY") return;
        if (task?.approvalPolicy?.makerChecker || task?.approvalPolicy?.requiredApprovals > 1) return;
        // The coordinator omits acceptanceMode for legacy tasks.
        if (task?.approvalPolicy?.makerChecker !== false ||
            task.approvalPolicy?.requiredApprovals !== 1 || task.approvalPolicy?.allowAutoFinal === false ||
            task.requirementReview || task.goal?.acceptanceRefs?.includes("CODEUNIT") ||
            task.contractDigest || task.scenarioPack || task.scenarioPackId) {
          acceptFinal = false;
        }
        if (task?.goalVersion != null && String(task.goalVersion) !== "1") return;
        const phase = upperCode(task && task.phase, 32);
        if (phase === "DONE") {
          setNotice(t("wizardSimpleAutoDone"), "info");
          try { await bridge.refreshAll(); } catch { /* refresh is best effort */ }
          return;
        }
        if (["BLOCKED", "CANCELLED", "FAILED", "STOPPING"].includes(phase)) {
          setNotice(t("wizardSimpleAutoStopped", { phase: phase || "?" }), "warning");
          try { await bridge.refreshAll(); } catch { /* refresh is best effort */ }
          return;
        }
        const approvals = Array.isArray(task && task.approvals) ? task.approvals : [];
        const pending = approvals.find((approval) => {
          const state = upperCode(approval && approval.state, 32);
          const kind = upperCode(approval && approval.kind, 32);
          return state === "PENDING" && (kind === "CORRECTION" || kind === "FINAL");
        });
        if (!pending) {
          await simpleAutoSleep(1200);
          continue;
        }
        if (pending.boundFacts?.attemptId || pending.boundFacts?.contractDigest) return;
        const kind = upperCode(pending.kind, 32);
        const choice = autoDecisionForApproval(pending, { acceptFinal });
        if (!choice) {
          if (kind === "FINAL") {
            setNotice(t("wizardSimpleFinalWaiting"), "info");
            try { await bridge.refreshAll(); } catch { /* refresh is best effort */ }
            return;
          }
          await simpleAutoSleep(1200);
          continue;
        }
        if (!isServerChoice(pending, choice)) {
          setNotice(t("wizardSimpleAutoError", { message: `choice ${choice} unavailable` }), "warning");
          return;
        }
        const body = decisionRequestBody(pending, choice);
        if (!body) {
          setNotice(t("wizardSimpleAutoError", { message: "invalid approval binding" }), "warning");
          return;
        }
        if (submitted.has(kind)) return;
        submitted.add(kind);
        try {
          await bridge.api(`/v1/approvals/${encodeURIComponent(pending.approvalId)}/decisions`, {
            method: "POST",
            body,
            idempotencyKey: decisionIdempotencyKey(pending, choice),
          });
        } catch (error) {
          // Never retry an ambiguous decision.
          setNotice(t("wizardSimpleAutoError", { message: safeErrorText(error) }), "warning");
          try { await bridge.refreshAll(); } catch { /* refresh is best effort */ }
          return;
        }
        try { await bridge.refreshAll(); } catch { /* refresh is best effort */ }
        if (kind === "CORRECTION" && !acceptFinal) {
          setNotice(t("wizardSimpleAutoStarted"), "info");
          return;
        }
        await simpleAutoSleep(800);
      }
      setNotice(t("wizardSimpleAutoStopped", { phase: "TIMEOUT" }), "warning");
    } finally {
      simpleAutoRuns.delete(taskId);
    }
  }

  return { autoAdvanceSimpleTask };
}
