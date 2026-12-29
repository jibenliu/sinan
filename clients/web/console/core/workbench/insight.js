/*
 * Deterministic derived workbench overview insight (where now / waiting for /
 * next step), strictly from server facts and advisory projections.
 *
 * Pure (no DOM/network/storage); moved verbatim from workbench.js.
 */

import {
  isPlainObject,
  singleLine,
  upperCode,
} from "./model.js";
import { approvalGovernance } from "./decisions.js";

/* Derived overview insight ---------------------------------------------- */

const SOP_ACTIVE_BLOCKED_STATES = new Set(["BLOCKED", "CONFLICT"]);

export function deriveWorkbenchInsight(
  { task = null, sop = null, evidence = null, actor = "", now = Date.now() } = {}
) {
  const safeTask = isPlainObject(task) ? task : {};
  const phase = upperCode(safeTask.phase, 32) || "UNKNOWN";
  const sopData = isPlainObject(sop) && !isPlainObject(sop.data) ? sop : isPlainObject(sop && sop.data) ? sop.data : null;
  const evidenceData = isPlainObject(evidence) && !isPlainObject(evidence.data) ? evidence : isPlainObject(evidence && evidence.data) ? evidence.data : null;
  const approvalsRaw = Array.isArray(safeTask.approvals) ? safeTask.approvals : [];
  const approvals = approvalsRaw
    .map((approval) => approvalGovernance(approval, { task: safeTask, actor, now }))
    .filter(Boolean);
  const pending = approvals.filter(
    (item, index) => {
      const raw = approvalsRaw[index];
      return raw && item.effectiveState === "PENDING" && item.remaining > 0;
    }
  );
  const blocked = isPlainObject(sopData && sopData.blockedReason)
    ? sopData.blockedReason
    : null;
  const blockedCode = blocked ? upperCode(blocked.code, 96) : "";
  const sopState = upperCode(sopData && sopData.sopState, 32);
  const currentStage = isPlainObject(sopData && sopData.currentStage) ? sopData.currentStage : null;
  const allowedActions = (Array.isArray(sopData && sopData.allowedActions) ? sopData.allowedActions : [])
    .map((item) => (isPlainObject(item) ? singleLine(item.id, 96) : ""))
    .filter(Boolean);
  const latestBundle = isPlainObject(evidenceData) && Array.isArray(evidenceData.bundles) ? evidenceData.bundles[0] : null;
  const evidenceEligible = latestBundle
    ? latestBundle.acceptanceEligibleKnown === false
      ? "unknown"
      : latestBundle.acceptanceEligible === true
        ? "eligible"
        : "not-eligible"
    : "none";
  const pendingKinds = [...new Set(pending.map((item) => item.kind))];
  const canDecideAny = pending.some((item) => item.canDecide);
  const selfOnly = pending.length > 0 && pending.every((item) => item.selfApproval);
  const alreadyOnly =
    pending.length > 0 &&
    pending.every((item) => item.actorAlreadyDecided || item.selfApproval) &&
    pending.some((item) => item.actorAlreadyDecided);
  const allNotExecutable = pending.length > 0 && pending.every((item) => !item.executable);
  const anyExpired = approvals.some((item) => item.effectiveState === "EXPIRED");

  // Where now: Q9 current stage only; else honest phase fallback (no derived SOP).
  let whereNow;
  if (sopData && currentStage) {
    whereNow = {
      kind: "sop-stage",
      stageId: singleLine(currentStage.stageId, 64),
      title: singleLine(currentStage.title, 200),
      state: upperCode(currentStage.state, 32) || "UNKNOWN",
      sopState,
    };
  } else {
    whereNow = { kind: "phase", phase, sopState };
  }

  // Waiting for: blocked > pending approvals > run/holding/terminal/none.
  let waitingFor;
  if (blockedCode) {
    waitingFor = {
      kind: "blocked",
      code: blockedCode,
      message: singleLine(blocked.message, 300),
      phase,
    };
  } else if (pending.length) {
    if (canDecideAny) {
      waitingFor = { kind: "you", kinds: pendingKinds, count: pending.length };
    } else if (selfOnly) {
      waitingFor = { kind: "other-approver-self", kinds: pendingKinds, count: pending.length };
    } else if (alreadyOnly) {
      waitingFor = { kind: "other-approvers-after-you", kinds: pendingKinds, count: pending.length };
    } else if (allNotExecutable) {
      waitingFor = { kind: "approval-not-executable", kinds: pendingKinds, count: pending.length };
    } else if (anyExpired) {
      waitingFor = { kind: "approval-expired", kinds: pendingKinds, count: pending.length };
    } else {
      waitingFor = { kind: "other-approver", kinds: pendingKinds, count: pending.length };
    }
  } else if (["DONE", "CANCELLED", "FAILED", "BLOCKED", "STOPPING"].includes(phase)) {
    waitingFor = { kind: "terminal", phase };
  } else if (phase === "HOLDING") {
    waitingFor = { kind: "holding", phase };
  } else if (["RUNNING", "PREPARING", "QUEUED", "CORRECTING", "VERIFYING"].includes(phase)) {
    waitingFor = { kind: "node-run", phase };
  } else if (["WAITING_DECISION", "AWAITING_ACCEPTANCE"].includes(phase)) {
    waitingFor = { kind: "no-pending-approval", phase, anyExpired };
  } else {
    waitingFor = { kind: "none", phase };
  }

  // Next step: strictly derived from the above server facts + Q9 advisory
  // actions + Q10 eligibility; never invents actions/ETA/AI/percentages.
  let nextStep;
  if (blockedCode) {
    nextStep = { kind: "resolve-blocked", code: blockedCode };
  } else if (pending.length && canDecideAny) {
    nextStep = { kind: "review-decide", kinds: pendingKinds, count: pending.length };
  } else if (pending.length) {
    nextStep = { kind: "wait-for-approvers", waiting: waitingFor.kind, kinds: pendingKinds };
  } else if (allowedActions.length) {
    nextStep = { kind: "allowed-actions", actions: allowedActions };
  } else if (phase === "DONE") {
    nextStep = { kind: "done", phase };
  } else if (["CANCELLED", "FAILED", "BLOCKED", "STOPPING"].includes(phase)) {
    nextStep = { kind: "terminal", phase };
  } else if (phase === "HOLDING") {
    nextStep = { kind: "holding", phase };
  } else if (evidenceEligible === "not-eligible") {
    nextStep = { kind: "evidence-ineligible" };
  } else if (["RUNNING", "PREPARING", "QUEUED", "CORRECTING", "VERIFYING"].includes(phase)) {
    nextStep = { kind: "await-run", phase };
  } else if (["WAITING_DECISION", "AWAITING_ACCEPTANCE"].includes(phase)) {
    nextStep = { kind: "check-approval-state", phase };
  } else {
    nextStep = { kind: "none", phase };
  }

  return {
    derived: true,
    phase,
    sopState,
    blockedCode,
    blockedMessage: blocked ? singleLine(blocked.message, 300) : "",
    currentStage: currentStage
      ? {
          stageId: singleLine(currentStage.stageId, 64),
          title: singleLine(currentStage.title, 200),
          state: upperCode(currentStage.state, 32) || "UNKNOWN",
        }
      : null,
    whereNow,
    waitingFor,
    nextStep,
    pendingApprovals: pending.map((item) => ({
      approvalId: item.approvalId,
      kind: item.kind,
      required: item.required,
      count: item.count,
      remaining: item.remaining,
      executable: item.executable,
      selfApproval: item.selfApproval,
      actorAlreadyDecided: item.actorAlreadyDecided,
      canDecide: item.canDecide,
      effectiveState: item.effectiveState,
    })),
    canDecideAny,
    allowedActions,
    evidenceEligible,
    approvals,
  };
}
