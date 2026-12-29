// One automatic approval loop per simple-mode task.

import {
  upperCode, isServerChoice, decisionRequestBody, decisionIdempotencyKey,
} from "../core/workbench.js";
import { safeErrorText } from "../shell/dom.js";
import { t } from "../shell/language.js";

function simpleAutoSleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export function createSimpleAutoAdvance({ bridge, setNotice }) {
  const simpleAutoRuns = new Set();

  // Stage 26 simple mode: after creating the task, record the ordinary
  // CORRECTION→CORRECT and FINAL→ACCEPT decisions for the creating actor so the
  // user only had to state the request and confirm the acceptance criteria.
  // This uses the same approval API (same body/idempotency/authority checks) as
  // manually clicking the workbench buttons; no server authority is bypassed.
  async function autoAdvanceSimpleTask(taskId) {
    if (!taskId || simpleAutoRuns.has(taskId)) return;
    simpleAutoRuns.add(taskId);
    const deadline = Date.now() + 20 * 60 * 1000;
    let errors = 0;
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
        const choice = kind === "CORRECTION" ? "CORRECT" : "ACCEPT";
        if (!isServerChoice(pending, choice)) {
          setNotice(t("wizardSimpleAutoError", { message: `choice ${choice} unavailable` }), "warning");
          return;
        }
        const body = decisionRequestBody(pending, choice);
        if (!body) {
          setNotice(t("wizardSimpleAutoError", { message: "invalid approval binding" }), "warning");
          return;
        }
        try {
          await bridge.api(`/v1/approvals/${encodeURIComponent(pending.approvalId)}/decisions`, {
            method: "POST",
            body,
            idempotencyKey: decisionIdempotencyKey(pending, choice),
          });
          errors = 0;
          try { await bridge.refreshAll(); } catch { /* refresh is best effort */ }
        } catch (error) {
          errors += 1;
          if (errors >= 4) {
            setNotice(t("wizardSimpleAutoError", { message: safeErrorText(error) }), "warning");
            try { await bridge.refreshAll(); } catch { /* refresh is best effort */ }
            return;
          }
        }
        await simpleAutoSleep(errors ? 2000 : 800);
      }
      setNotice(t("wizardSimpleAutoStopped", { phase: "TIMEOUT" }), "warning");
    } finally {
      simpleAutoRuns.delete(taskId);
    }
  }

  return { autoAdvanceSimpleTask };
}
