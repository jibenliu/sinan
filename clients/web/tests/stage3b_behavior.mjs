/* Stage 3B pure checks: P3 goal draft/diff/validation/idempotency, P4 control
 * eligibility/retry/body/keys, steer gating/attempt/key, P6 takeover
 * eligibility/body/key/progress, and error-map/i18n guards. */

import assert from "node:assert/strict";
import { STRINGS, createTranslator } from "../console/core/i18n.js";
import {
  CONTROL_REASONS,
  STEER_KIND,
  STEER_MAX_LENGTH,
  STEER_REASON,
  TAKEOVER_MAX_REASON,
  buildCompilerRequest,
  clauseLabel,
  controlBusy,
  controlEligibility,
  controlErrorInfo,
  controlIdempotencyKey,
  controlReceipt,
  controlSubmitSpec,
  correctionRevisionContext,
  diffGoals,
  editableGoalFromTask,
  goalDraftSignature,
  goalErrorInfo,
  goalIdempotencyKey,
  goalRevisionEligibility,
  goalSubmitSpec,
  goalSummary,
  hashText,
  latestHardControl,
  latestSteerControl,
  normalizeGoalDraft,
  normalizeSteerInstruction,
  normalizeTakeoverProgress,
  prepareSteerAttempt,
  prepareTakeoverAttempt,
  retryIdempotencyKey,
  retryableStopping,
  retryReason,
  steerBody,
  steerEligibility,
  steerErrorInfo,
  steerReceipt,
  suggestedRevisionReason,
  takeoverBody,
  takeoverEligibility,
  takeoverErrorInfo,
  takeoverNodesFor,
  takeoverSourceNodeId,
  taskEpoch,
  validateGoalDraft,
  validateTakeoverReason,
} from "../console/core/stage3b.js";

const tests = [];
let failures = 0;
function test(name, fn) {
  tests.push(name);
  try { fn(); } catch (e) { failures += 1; process.stderr.write(`not ok - ${name}\n${e.stack || e}\n`); }
}

function fnvIndependent(input) {
  let h = 0x811c9dc5;
  for (let i = 0; i < input.length; i += 1) {
    h ^= input.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return (h >>> 0).toString(16).padStart(8, "0");
}
const clause = (over = {}) => ({
  clauseId: "C-ALLOW-1",
  subject: "DEVELOPMENT",
  polarity: "ALLOW",
  objectRef: "path:ac/timeline_query.py",
  action: "write",
  phase: "IMPLEMENT",
  conditions: ["only inside the isolated workspace"],
  exceptions: [],
  verification: "AC01",
  ...over,
});
const goal = (over = {}) => ({
  instructionRef: "fix timeline query",
  allow: [clause()],
  deny: [clause({ clauseId: "C-DENY-1", polarity: "DENY", objectRef: "path:ac/store.py" })],
  acceptanceRefs: ["AC01"],
  sourceRefs: [{ ref: "requirement#chars:0-1" }],
  digest: "server-only",
  ...over,
});
const task = (over = {}) => ({
  taskId: "task-24",
  rev: "10",
  phase: "HOLDING",
  goalVersion: "2",
  currentRunId: "run-24",
  currentRunEpoch: "2",
  currentRunNodeId: "N10",
  projectId: "P9",
  creator: "alice@example.com",
  approvals: [],
  goal: goal(),
  ...over,
});

test("P3 eligibility, context, suggested reason, and editable goal summary", () => {
  assert.equal(goalRevisionEligibility(task()).available, true);
  assert.equal(goalRevisionEligibility(task({ phase: "WAITING_DECISION" })).available, true);
  for (const phase of ["RUNNING", "QUEUED", "DONE", "AWAITING_ACCEPTANCE", "STOPPING"]) {
    const elig = goalRevisionEligibility(task({ phase }));
    assert.equal(elig.available, false, phase);
    assert.equal(elig.code, "PHASE_NOT_ALLOWED");
  }
  const replan = task({ approvals: [{ approvalId: "approval-19", kind: "CORRECTION", state: "DECIDED", choice: "REPLAN" }] });
  assert.equal(correctionRevisionContext(replan).kind, "REPLAN");
  assert.equal(suggestedRevisionReason(replan), "Replan requested via correction approval");
  const revision = task({ approvals: [{ approvalId: "approval-21", kind: "CORRECTION", state: "DECIDED", choice: "REQUEST_REVISION" }] });
  assert.equal(suggestedRevisionReason(revision), "Revision requested via correction approval");
  assert.equal(suggestedRevisionReason(task()), "");
  const pending = task({ approvals: [{ approvalId: "approval-20", kind: "CORRECTION", state: "PENDING" }] });
  assert.equal(correctionRevisionContext(pending).kind, "pending");
  const editable = editableGoalFromTask(task());
  assert.equal("digest" in editable, false);
  assert.equal(editable.allow.length, 1);
  const summary = goalSummary(task());
  assert.equal(summary.goalVersion, "2");
  assert.equal(summary.sourceRefs.length, 1);
  assert.equal(clauseLabel(editable.allow[0]).includes("path:ac/timeline_query.py"), true);
});

test("P3 diff is structured: instruction, clauses, refs, extensions", () => {
  const current = goal();
  const draft = goal({
    instructionRef: "fix timeline query v3",
    allow: [clause({ objectRef: "path:ac/timeline_query_v3.py" }), clause({ clauseId: "C-ALLOW-2", objectRef: "path:web/index.html" })],
    deny: [],
    acceptanceRefs: ["AC01", "AC02"],
    sourceRefs: [{ ref: "requirement#chars:0-1" }, { ref: "issue#1" }],
    customExtension: { keep: true },
  });
  const diff = diffGoals(current, draft);
  assert.equal(diff.instructionChanged, true);
  assert.equal(diff.allow.changed.length, 1);
  assert.equal(diff.allow.added.length, 1);
  assert.equal(diff.allow.changed[0].fields.includes("objectRef"), true);
  assert.equal(diff.deny.removed.length, 1);
  assert.deepEqual(diff.acceptanceRefs.added, ["AC02"]);
  assert.equal(diff.sourceRefs.added.length, 1);
  assert.equal(diff.extrasChanged, true);
  assert.equal(diff.total, 7);
  assert.equal(diff.unchanged, false);
  assert.equal(diffGoals(current, normalizeGoalDraft(goal())).unchanged, true);
  assert.equal(goalDraftSignature(draft), goalDraftSignature(normalizeGoalDraft(JSON.parse(JSON.stringify(draft)))));
});

test("P3 preflight: reason, instruction, clauses, conflicts, refs, stale base", () => {
  const t = task();
  const ok = validateGoalDraft(goal(), { task: t, reason: "replan", baseline: { goalVersion: "2" } });
  assert.equal(ok.ok, true);
  assert.equal(ok.errors.length, 0);
  const bad = validateGoalDraft(
    goal({ instructionRef: " ", allow: [clause({ objectRef: "" }), clause({ clauseId: "C-ALLOW-2", objectRef: "path:ac/timeline_query.py" })], deny: [clause({ clauseId: "C-DENY-1", polarity: "DENY", objectRef: "path:ac/timeline_query.py" })], acceptanceRefs: [], sourceRefs: [] }),
    { task: t, reason: "", baseline: { goalVersion: "2" } }
  );
  assert.equal(bad.ok, false);
  const codes = bad.errors.map((e) => e.code);
  for (const code of ["REASON_REQUIRED", "INSTRUCTION_REQUIRED", "CLAUSE_OBJECT_REF_REQUIRED", "ALLOW_DENY_CONFLICT", "ACCEPTANCE_REFS_REQUIRED", "SOURCE_REFS_REQUIRED"]) {
    assert.ok(codes.includes(code), `${code} in ${JSON.stringify(codes)}`);
  }
  const stale = validateGoalDraft(goal(), { task: task({ goalVersion: "3" }), reason: "replan", baseline: { goalVersion: "2" } });
  assert.ok(stale.errors.some((e) => e.code === "GOAL_BASE_STALE"));
  const dup = validateGoalDraft(goal({ allow: [clause(), clause()] }), { task: t, reason: "x", baseline: { goalVersion: "2" } });
  assert.ok(dup.errors.some((e) => e.code === "DUPLICATE_CLAUSE_ID"));
  const noClauses = validateGoalDraft(goal({ allow: [], deny: [] }), { task: t, reason: "x", baseline: { goalVersion: "2" } });
  assert.ok(noClauses.errors.some((e) => e.code === "CLAUSES_REQUIRED"));
  const tooLong = validateGoalDraft(goal({ instructionRef: "x".repeat(9000) }), { task: t, reason: "x", baseline: { goalVersion: "2" } });
  assert.ok(tooLong.errors.some((e) => e.code === "INSTRUCTION_TOO_LONG"));
  const nul = validateGoalDraft(goal({ instructionRef: "a\u0000b" }), { task: t, reason: "x", baseline: { goalVersion: "2" } });
  assert.ok(nul.errors.some((e) => e.code === "INSTRUCTION_CONTROL_CHARS"));
});

test("P3 goal body/idempotency key parity with legacy goalRevisionIdempotencyKey", () => {
  const t = task();
  const draft = goal({ customExtension: { keep: true } });
  const spec = goalSubmitSpec(t, draft, "replan reason");
  assert.deepEqual(spec.body, {
    expectedTaskRev: "10",
    parentGoalVersion: "2",
    goal: normalizeGoalDraft(draft),
    reason: "replan reason",
  });
  assert.equal("digest" in spec.body.goal, false);
  const payload = JSON.stringify({ expectedTaskRev: "10", parentGoalVersion: "2", reason: "replan reason", goal: spec.body.goal });
  const expectedKey = `ui-goal:task-24:10:2:${payload.length}:${fnvIndependent(payload)}`;
  assert.equal(spec.key, expectedKey);
  assert.equal(goalIdempotencyKey("task-24", "10", "2", "replan reason", spec.body.goal), expectedKey);
  assert.equal(hashText(payload), fnvIndependent(payload));
  assert.equal(goalSubmitSpec(task({ rev: "" }), draft, "x").body.expectedTaskRev, "");
});

test("P3 compiler request and errors", () => {
  const draft = goal();
  const req = buildCompilerRequest(draft, "revise requirement", draft.acceptanceRefs);
  assert.equal(req.requirement, "revise requirement");
  assert.deepEqual(req.baseGoal, normalizeGoalDraft(draft));
  assert.deepEqual(req.acceptanceRefs, ["AC01"]);
  // Unknown extension fields prevent baseGoal (compileBaseGoal strict), falling back to acceptanceRefs only.
  const extReq = buildCompilerRequest(goal({ customExtension: 1 }), "req", ["AC01"]);
  assert.equal("baseGoal" in extReq, false);
  assert.deepEqual(extReq.acceptanceRefs, ["AC01"]);
  const conflict = goalErrorInfo({ status: 409, code: "GOAL_VERSION_CONFLICT", message: "HTTP 409 (GOAL_VERSION_CONFLICT): stale parent" });
  assert.equal(conflict.key, "wbGoalErrorVersion");
  assert.equal(conflict.refresh, true);
  assert.equal(conflict.params.message, "stale parent");
  assert.equal(goalErrorInfo({ status: 409, code: "REV_CONFLICT", message: "x" }).refresh, true);
  assert.equal(goalErrorInfo({ status: 409, code: "KEY_REUSED", message: "x" }).key, "wbGoalErrorKey");
  assert.equal(goalErrorInfo({ message: "offline" }).key, "wbGoalErrorNetwork");
  assert.equal(goalErrorInfo({ status: 400, code: "INVALID_REQUEST", message: "bad" }).key, "wbGoalErrorInvalid");
});

test("P4 control eligibility and busy/retry gating", () => {
  const running = task({ taskId: "task-27", phase: "RUNNING", rev: "3", currentRunId: "run-28", currentRunEpoch: "1" });
  for (const kind of ["REQUEST_STOP", "CANCEL_RUN"]) {
    assert.equal(controlEligibility(running, kind).eligible, true, kind);
  }
  assert.equal(controlEligibility(running, "REQUEST_REPLAN").eligible, false);
  assert.equal(controlEligibility(running, "REQUEST_REPLAN").denial, "PHASE_NOT_ALLOWED");
  const holding = task({ phase: "HOLDING", currentRunEpoch: "2" });
  assert.equal(controlEligibility(holding, "REQUEST_REPLAN").eligible, true);
  for (const phase of ["PREPARING", "RUNNING", "HOLDING", "WAITING_DECISION", "CORRECTING", "VERIFYING", "AWAITING_ACCEPTANCE", "BLOCKED"]) {
    assert.equal(controlEligibility(task({ phase }), "REQUEST_STOP").eligible, true, phase);
    assert.equal(controlEligibility(task({ phase }), "CANCEL_RUN").eligible, true, phase);
  }
  for (const phase of ["DONE", "QUEUED", "CANCELLED", "STOPPING"]) {
    assert.equal(controlEligibility(task({ phase }), "REQUEST_STOP").eligible, false, phase);
  }
  assert.equal(controlEligibility(task({ currentRunId: "" }), "REQUEST_STOP").denial, "NO_ACTIVE_RUN");
  assert.equal(controlEligibility(task({ currentRunEpoch: "" }), "CANCEL_RUN").denial, "NO_EPOCH");
  const busy = running;
  busy.latestControlCommand = { commandId: "cmd-46", kind: "REQUEST_STOP", status: "PENDING", expectedPhase: "STOPPING" };
  assert.equal(controlEligibility(busy, "REQUEST_STOP").denial, "BUSY");
  assert.equal(controlBusy(busy.latestControlCommand).commandId, "cmd-46");
  // STOPPING degraded retry context.
  const degraded = task({
    taskId: "task-31", phase: "STOPPING", rev: "4", currentRunId: "run-32", currentRunEpoch: "1",
    latestControlCommand: { commandId: "cmd-37", kind: "CANCEL_RUN", status: "UNSUPPORTED", expectedPhase: "STOPPING", nativeReceipt: { status: "UNSUPPORTED", reason: "native turn cancellation is not supported" } },
  });
  const retry = retryableStopping(degraded);
  assert.equal(retry.control.commandId, "cmd-37");
  assert.equal(retry.epoch, "1");
  assert.equal(retryableStopping({ ...degraded, latestControlCommand: { ...degraded.latestControlCommand, status: "PENDING" } }), null);
  assert.equal(retryableStopping({ ...degraded, latestControlCommand: undefined }).control, null); // absent control still retryable (legacy)
  // Busy APPLIED control is not busy and not retryable.
  const applied = { ...degraded, latestControlCommand: { ...degraded.latestControlCommand, status: "APPLIED" } };
  assert.equal(retryableStopping(applied), null);
  assert.equal(controlReceipt(degraded).degraded, true);
  assert.equal(controlReceipt(degraded).status, "UNSUPPORTED");
});

test("P4 control body/idempotency/retry parity and error map", () => {
  const running = task({ taskId: "task-27", phase: "RUNNING", rev: "3", currentRunId: "run-28", currentRunEpoch: "1" });
  const stop = controlSubmitSpec(running, "REQUEST_STOP");
  assert.deepEqual(stop.body, { expectedTaskRev: "3", runId: "run-28", epoch: "1", kind: "REQUEST_STOP", reason: "web client: request stop" });
  assert.equal(stop.key, "ui-control:task-27:REQUEST_STOP:3:run-28:1");
  const custom = controlSubmitSpec(running, "CANCEL_RUN", "custom cancel reason");
  assert.equal(custom.body.reason, "custom cancel reason");
  assert.equal(custom.body.kind, "CANCEL_RUN");
  assert.equal(custom.key, "ui-control:task-27:CANCEL_RUN:3:run-28:1");
  const blank = controlSubmitSpec(running, "REQUEST_REPLAN", "  ");
  assert.equal(blank.body, null);
  assert.equal(blank.error, "PHASE_NOT_ALLOWED");
  const replan = controlSubmitSpec(task({ taskId: "task-29", phase: "HOLDING", rev: "4", currentRunId: "run-30", currentRunEpoch: "1" }), "REQUEST_REPLAN");
  assert.equal(replan.body.reason, CONTROL_REASONS.REQUEST_REPLAN);
  assert.equal(replan.key, "ui-control:task-29:REQUEST_REPLAN:4:run-30:1");
  // Retry key/reason parity.
  const degraded = task({
    taskId: "task-31", phase: "STOPPING", rev: "4", currentRunId: "run-32", currentRunEpoch: "1",
    latestControlCommand: { commandId: "cmd-37", kind: "CANCEL_RUN", status: "UNSUPPORTED", expectedPhase: "STOPPING" },
  });
  const retry = controlSubmitSpec(degraded, "REQUEST_STOP", "", { retry: true });
  assert.deepEqual(retry.body, { expectedTaskRev: "4", runId: "run-32", epoch: "1", kind: "REQUEST_STOP", reason: "web client: retry request stop after UNSUPPORTED" });
  assert.equal(retry.key, "ui-control-retry:task-31:REQUEST_STOP:4:run-32:1:cmd-37");
  assert.equal(retryReason("CANCEL_RUN", degraded.latestControlCommand), "web client: retry cancel run after UNSUPPORTED");
  assert.equal(retryIdempotencyKey("task-31", "REQUEST_STOP", "4", "run-32", "1", null), "ui-control-retry:task-31:REQUEST_STOP:4:run-32:1:none");
  assert.equal(controlSubmitSpec(degraded, "REQUEST_REPLAN", "", { retry: true }).error, "NOT_RETRYABLE");
  const rev = controlErrorInfo({ status: 409, code: "REV_CONFLICT", message: "HTTP 409 (REV_CONFLICT): changed" });
  assert.equal(rev.key, "wbControlErrorConflict");
  assert.equal(rev.refresh, true);
  assert.equal(rev.params.message, "changed");
  assert.equal(controlErrorInfo({ status: 409, code: "CONTROL_IN_PROGRESS", message: "x" }).key, "wbControlErrorInProgress");
  assert.equal(controlErrorInfo({ status: 409, code: "CONTROL_NOT_RETRYABLE", message: "x" }).refresh, true);
  assert.equal(controlErrorInfo({ status: 403, code: "FORBIDDEN", message: "x" }).key, "wbControlErrorForbidden");
  assert.equal(controlErrorInfo({ message: "offline" }).key, "wbControlErrorNetwork");
});

test("steer gating, validation, body, attempt/key parity", () => {
  const running = task({ taskId: "task-32", phase: "RUNNING", rev: "3", currentRunId: "run-33", currentRunEpoch: "1" });
  assert.equal(steerEligibility(running).eligible, true);
  for (const phase of ["PREPARING", "CORRECTING", "RUNNING"]) assert.equal(steerEligibility(task({ phase })).eligible, true, phase);
  for (const phase of ["HOLDING", "WAITING_DECISION", "AWAITING_ACCEPTANCE", "DONE", "QUEUED"]) assert.equal(steerEligibility(task({ phase })).eligible, false, phase);
  const busyHard = { ...running, latestControlCommand: { commandId: "cmd-1", kind: "REQUEST_STOP", status: "PENDING" } };
  assert.equal(steerEligibility(busyHard).denial, "HARD_BUSY");
  const busySteer = { ...running, latestSteerCommand: { commandId: "cmd-2", kind: "STEER_RUN", status: "DELIVERED" } };
  assert.equal(steerEligibility(busySteer).denial, "STEER_BUSY");
  assert.equal(normalizeSteerInstruction("  ").error, "EMPTY");
  assert.equal(normalizeSteerInstruction("a\u0000b").error, "NUL");
  assert.equal(normalizeSteerInstruction("x".repeat(STEER_MAX_LENGTH + 1)).error, "TOO_LONG");
  assert.equal(normalizeSteerInstruction("x".repeat(STEER_MAX_LENGTH)).error, "");
  const instruction = "focus on timeline query bounds first";
  const body = steerBody(running, `  ${instruction}  `);
  assert.deepEqual(body.body, {
    expectedTaskRev: "3",
    runId: "run-33",
    epoch: "1",
    kind: STEER_KIND,
    instruction,
    reason: STEER_REASON,
  });
  const first = prepareSteerAttempt(null, running, instruction, 0);
  assert.equal(first.serial, 1);
  assert.equal(first.attempt.key, `ui-steer:task-32:3:run-33:1:${instruction.length}:${fnvIndependent(instruction)}:1`);
  const retry = prepareSteerAttempt(first.attempt, running, instruction, first.serial);
  assert.equal(retry.serial, 1);
  assert.equal(retry.attempt.key, first.attempt.key);
  const changed = prepareSteerAttempt(first.attempt, running, instruction + "!", first.serial);
  assert.equal(changed.serial, 2);
  assert.equal(changed.attempt.key.endsWith(":2"), true);
  const accepted = prepareSteerAttempt({ ...first.attempt, accepted: true }, running, instruction, first.serial);
  assert.equal(accepted.serial, 2);
  const receipt = steerReceipt({ latestSteerCommand: { commandId: "cmd-49", status: "APPLIED", nativeReceipt: { status: "APPLIED", reason: "ok", nativeRef: "n1" } } });
  assert.equal(receipt.status, "APPLIED");
  assert.equal(receipt.detail.includes("nativeRef: n1"), true);
  const err = steerErrorInfo({ status: 409, code: "STEER_IN_PROGRESS", message: "HTTP 409 (STEER_IN_PROGRESS): busy" });
  assert.equal(err.key, "wbSteerErrorInProgress");
  assert.equal(err.refresh, true);
  assert.equal(err.params.message, "busy");
  assert.equal(steerErrorInfo({ status: 403, code: "FORBIDDEN", message: "no" }).key, "wbSteerErrorForbidden");
});

test("P6 takeover eligibility, source target/nodes, body, attempt/key parity", () => {
  const holding = task({ taskId: "task-34", phase: "HOLDING", rev: "4", currentRunId: "run-35", currentRunEpoch: "1", currentRunNodeId: "N10" });
  const elig = takeoverEligibility(holding);
  assert.equal(elig.available, true);
  assert.equal(elig.visible, true);
  assert.equal(elig.sourceNodeId, "N10");
  for (const phase of ["HOLDING", "WAITING_DECISION", "AWAITING_ACCEPTANCE"]) assert.equal(takeoverEligibility(task({ phase })).available, true, phase);
  for (const phase of ["RUNNING", "QUEUED", "DONE", "STOPPING"]) assert.equal(takeoverEligibility(task({ phase })).available, false, phase);
  assert.equal(takeoverEligibility({ ...holding, latestControlCommand: { commandId: "c1", kind: "REQUEST_STOP", status: "PENDING" } }).denial, "CONTROL_BUSY");
  assert.equal(takeoverEligibility(holding, { controlRequestBusy: true }).denial, "CONTROL_IN_FLIGHT");
  assert.equal(takeoverEligibility(holding, { takeoverRequestInFlight: true }).denial, "TAKEOVER_IN_FLIGHT");
  const inProgress = { ...holding, latestTakeover: { takeoverId: "takeover-1", state: "EXPORT_PENDING", targetNodeId: "N11" } };
  assert.equal(takeoverEligibility(inProgress).denial, "TAKEOVER_IN_PROGRESS");
  assert.equal(takeoverEligibility(inProgress).inProgress, undefined);
  assert.equal(takeoverEligibility(inProgress).takeoverInProgress, true);
  assert.equal(takeoverEligibility(inProgress).visible, true);
  assert.equal(takeoverSourceNodeId({ currentRunId: "", latestTakeover: { sourceNodeId: "N9" } }), "N9");
  const nodes = takeoverNodesFor(holding, [
    { nodeId: "N10", online: true, lastSeen: "now" },
    { nodeId: "N11", online: true, lastSeen: "now" },
    { nodeId: "N3", online: false, lastSeen: "old" },
  ]);
  assert.deepEqual(nodes.otherNodes.map((n) => n.nodeId), ["N11", "N3"]);
  assert.equal(nodes.otherNodes[0].selectable, true);
  assert.equal(nodes.otherNodes[1].selectable, false);
  assert.equal(nodes.hasOtherNodes, true);
  assert.equal(takeoverNodesFor(holding, []).hasOtherNodes, false);
  // Body/key parity: same-node and cross-node.
  const same = takeoverBody(holding, "takeover reason");
  assert.deepEqual(same.body, { expectedTaskRev: "4", runId: "run-35", epoch: "1", reason: "takeover reason" });
  const cross = takeoverBody(holding, "takeover reason", "N11");
  assert.equal(cross.body.targetNodeId, "N11");
  const first = prepareTakeoverAttempt(null, holding, "takeover reason", "", 0);
  assert.equal(first.serial, 1);
  assert.equal(first.attempt.key, `ui-takeover:task-34:4:run-35:1:${"takeover reason".length}:${fnvIndependent("takeover reason")}:1`);
  const retry = prepareTakeoverAttempt(first.attempt, holding, "takeover reason", "", first.serial);
  assert.equal(retry.serial, 1);
  assert.equal(retry.attempt.key, first.attempt.key);
  const crossAttempt = prepareTakeoverAttempt(first.attempt, holding, "takeover reason", "N11", first.serial);
  assert.equal(crossAttempt.serial, 2);
  assert.equal(crossAttempt.attempt.key, `ui-takeover:task-34:4:run-35:1:N11:${"takeover reason".length}:${fnvIndependent("takeover reason")}:2`);
  assert.equal(validateTakeoverReason("  ").error, "EMPTY");
  assert.equal(validateTakeoverReason("x".repeat(TAKEOVER_MAX_REASON + 1)).error, "TOO_LONG");
  assert.equal(validateTakeoverReason("ok").error, "");
});

test("P6 progress normalization + takeover error map", () => {
  const ok = normalizeTakeoverProgress({ takeoverId: "takeover-1", state: "EXPORT_PENDING", targetNodeId: "N11", sourceNodeId: "N10", bundleSize: 1234, error: null });
  assert.equal(ok.status, "ok");
  assert.equal(ok.preview.state, "EXPORT_PENDING");
  assert.equal(ok.preview.bundleSizeText, "1234 bytes");
  assert.equal(ok.preview.stateKnown, true);
  assert.equal(ok.warnings.length, 0);
  const unknown = normalizeTakeoverProgress({ state: "WEIRD", bundleSize: "big" });
  assert.equal(unknown.warnings.length, 2);
  assert.equal(unknown.preview.stateKnown, false);
  assert.equal(unknown.preview.bundleSize, null);
  assert.equal(normalizeTakeoverProgress("bad").status, "malformed");
  // Absent latestTakeover is NOT malformed (no false progress warning).
  const none = normalizeTakeoverProgress(null);
  assert.equal(none.status, "none");
  assert.equal(none.preview, null);
  assert.equal(normalizeTakeoverProgress(undefined).status, "none");
  const noTakeover = task({ taskId: "task-34", phase: "HOLDING", rev: "4", currentRunId: "run-35", currentRunEpoch: "1", currentRunNodeId: "N10" });
  const noTakeoverElig = takeoverEligibility(noTakeover);
  assert.equal(noTakeoverElig.latestRaw, null);
  assert.equal(noTakeoverElig.normalized, null);
  assert.equal(noTakeoverElig.progressState, "");
  assert.equal(noTakeoverElig.takeoverInProgress, false);
  // Real non-null malformed payloads stay malformed.
  assert.equal(normalizeTakeoverProgress("not-an-object").status, "malformed");
  assert.equal(normalizeTakeoverProgress([1, 2]).status, "malformed");
  const target = takeoverErrorInfo({ status: 409, code: "TARGET_NODE_UNAVAILABLE", message: "HTTP 409 (TARGET_NODE_UNAVAILABLE): offline" });
  assert.equal(target.key, "wbTakeoverErrorTarget");
  assert.equal(target.refresh, true);
  assert.equal(target.refreshNodes, true);
  assert.equal(target.params.message, "offline");
  assert.equal(takeoverErrorInfo({ status: 403, code: "FORBIDDEN", message: "creator only" }).key, "wbTakeoverErrorForbidden");
  assert.equal(takeoverErrorInfo({ status: 409, code: "KEY_REUSED", message: "x" }).refresh, true);
  assert.equal(takeoverErrorInfo({ status: 409, code: "INVALID_TASK_STATE", message: "x" }).key, "wbTakeoverErrorState");
  assert.equal(takeoverErrorInfo({ message: "offline" }).key, "wbTakeoverErrorNetwork");
});

test("empty source-ref rows stay editable, preflight blocks them, and submit filters them", () => {
  const draft = goal({ sourceRefs: [{ ref: "requirement#chars:0-1" }, { ref: "", locator: "" }] });
  const normalized = normalizeGoalDraft(draft);
  assert.equal(normalized.sourceRefs.length, 2);
  assert.deepEqual(normalized.sourceRefs[1], { ref: "", locator: "" });
  const validation = validateGoalDraft(normalized, { task: task(), reason: "x", baseline: { goalVersion: "2" } });
  assert.ok(validation.errors.some((e) => e.code === "SOURCE_REF_EMPTY"));
  // Diff ignores empty rows while still detecting a real ref change.
  const diffEmpty = diffGoals(goal({ sourceRefs: [{ ref: "requirement#chars:0-1" }] }), normalized);
  assert.equal(diffEmpty.sourceRefs.count, 0);
  const diffReal = diffGoals(goal(), goal({ sourceRefs: [{ ref: "requirement#chars:0-1" }, { ref: "issue#9" }, { ref: "" }] }));
  assert.equal(diffReal.sourceRefs.added.length, 1);
  assert.equal(diffReal.sourceRefs.added[0].ref, "issue#9");
  // Submit body filters empty rows; a valid draft without empties stays intact.
  const body = goalSubmitSpec(task(), goal({ sourceRefs: [{ ref: "requirement#chars:0-1" }, { ref: "" }] }), "x").body;
  assert.deepEqual(body.goal.sourceRefs, [{ ref: "requirement#chars:0-1" }]);
  const okBody = goalSubmitSpec(task(), goal(), "x").body;
  assert.deepEqual(okBody.goal.sourceRefs, [{ ref: "requirement#chars:0-1" }]);
  // Compiler baseGoal drops empty source rows (or falls back to acceptanceRefs only).
  const req = buildCompilerRequest(goal({ sourceRefs: [{ ref: "" }] }), "req", []);
  assert.equal("baseGoal" in req, false);
  assert.deepEqual(buildCompilerRequest(goal({ sourceRefs: [{ ref: "requirement#chars:0-1" }, { ref: "" }] }), "req").baseGoal.sourceRefs, [{ ref: "requirement#chars:0-1" }]);
});

test("Stage 3B zh/en keys exist and legacy retirement copy is current", () => {
  const wbKeys = Object.keys(STRINGS.en).filter((k) => k.startsWith("wb"));
  for (const key of wbKeys) assert.equal(typeof STRINGS.zh[key], "string", `zh ${key}`);
  const needed = [
    "wbGoalTitle", "wbGoalNote", "wbGoalUnavailable", "wbGoalSubmit", "wbGoalNotice",
    "wbGoalErrorConflict", "wbGoalErrorVersion", "wbGoalErrorState", "wbGoalErrorKey",
    "wbGoalDiffTitle", "wbGoalCandidateTitle", "wbGoalApplyCandidate", "wbGoalJsonSummary",
    "wbControlsTitle", "wbControlStop", "wbControlCancel", "wbControlReplan", "wbControlConfirmStop",
    "wbControlRetryStop", "wbControlErrorConflict", "wbControlStateSTOPPING_DEGRADED",
    "wbSteerTitle", "wbSteerNote", "wbSteerSend", "wbSteerStatusPENDING", "wbSteerStatusAPPLIED",
    "wbSteerErrorInProgress", "wbTakeoverTitle", "wbTakeoverNote", "wbTakeoverReview", "wbTakeoverConfirmSame",
    "wbTakeoverConfirmCross", "wbTakeoverStateEXPORT_PENDING", "wbTakeoverErrorTarget", "wbTakeoverErrorKey",
    "wbLegacyControlsLabel", "wbLegacyControlsNote", "wbLegacyCardsShow", "wbLegacyCardsHide",
  ];
  for (const key of needed) {
    assert.equal(typeof STRINGS.en[key], "string", `en ${key}`);
    assert.equal(typeof STRINGS.zh[key], "string", `zh ${key}`);
  }
  assert.match(STRINGS.en.wbControlConfirmStop, /NOT confirmed|not cancelled|NOT cancelled|CANCELLED appears only after/i);
  assert.match(STRINGS.en.wbSteerValidationLong, /4000|too long/i);
  assert.match(STRINGS.zh.wbSteerValidationLong, /4000|过长/);
  assert.match(STRINGS.zh.wbControlConfirmCancelRun, /取消尚未确认|不会立即取消/);
  assert.match(STRINGS.en.wbSteerNote, /Queued|queued|APPLIED/i);
  assert.match(STRINGS.en.wbTakeoverNote, /creator-only|not complete/i);
  assert.match(STRINGS.zh.wbTakeoverConfirmCross, /EXPORT_PENDING/);
  assert.equal(/Stage 3B migration/i.test(STRINGS.en.wbLegacyControlsLabel + STRINGS.en.wbLegacyControlsNote), false);
  assert.equal(/Stage 3B 迁移/.test(STRINGS.zh.wbLegacyControlsLabel + STRINGS.zh.wbLegacyControlsNote), false);
  assert.match(STRINGS.en.workspaceLegacyNote, /Legacy operation cards/);
  assert.match(STRINGS.en.workspaceLegacyNote, /\?legacy=1/);
  assert.doesNotMatch(STRINGS.en.workspaceLegacyNote, /remain legacy controls until Stage 3B/i);
  const zt = createTranslator("zh");
  assert.equal(zt("wbControlStop"), "请求停止");
  assert.equal(zt("wbTakeoverConfirmSubmit"), "确认接管");
  assert.match(zt("wbControlConfirmStop", { taskId: "t", runId: "r", epoch: "1" }), /只有 APPLIED 控制回执后才会出现 CANCELLED/);
});

// Action-level regression for the requirement receipt on a goal revision.
{
  const { createGoalActions } = await import("../console/actions/goal.js");
  const checks = { version: "1", caseCount: 3, topics: {}, fingerprint: "f".repeat(64) };
  const old = "a".repeat(64), fresh = "b".repeat(64);
  const base = task({ requirementReview: { digest: old, checks }, goal: goal({
    acceptanceRefs: ["CODEUNIT"], sourceRefs: [{ ref: "project:code" }, { ref: "requirement-checks:" + old, locator: "code" }],
  }) });
  const draft = { goal: editableGoalFromTask(base), reason: "Clarify behavior", baseline: { goalVersion: "2" } };
  assert.deepEqual(draft.goal.sourceRefs, [{ ref: "project:code" }]);
  draft.goal.instructionRef = "quote(1) → 4";
  const state = { goal: { submitSeq: 0 } };
  let writes = 0, confirmations = 0, edited = false;
  globalThis.document = { createElement: () => ({ setAttribute() {}, children: [], append(item) { this.children.push(item); } }) };
  try {
    const actions = createGoalActions({
      workbenchTask: () => base, stage3bTaskState: () => state, goalDraftFor: () => draft,
      renderWorkbenchGoal() {}, renderWorkbenchOverview() {}, refreshStage3bAfterMutation() {},
      getDraftState: () => ({}),
      bridge: { async api(path, options) {
        if (path === "/v1/requirement-checks") {
          assert.deepEqual(options.body, { instruction: draft.goal.instructionRef, checks });
          if (edited) draft.goal.instructionRef = "quote(1) → 5";
          return { plan: { checks, digest: fresh, exampleLines: [1], topics: [], caseCount: 3 } };
        }
        assert.equal(path, "/v1/tasks/task-24/goals");
        writes++;
        const body = options.body;
        assert.deepEqual(body.goal.sourceRefs.map((s) => s.ref), ["project:code", "requirement-checks:" + fresh]);
        assert.equal(body.goal.instructionRef, "quote(1) → 4");
        assert.equal(options.idempotencyKey, goalIdempotencyKey(base.taskId, base.rev, base.goalVersion, body.reason, body.goal));
        return { phase: "QUEUED", goalVersion: "3" };
      } },
      async openConfirmDialog(dialog, controls) {
        confirmations++;
        assert.ok(JSON.stringify(dialog.contentNodes).includes("quote(1) → 4"));
        assert.ok(!JSON.stringify(dialog.contentNodes).includes("requirement-checks:"));
        assert.equal(controls.isStale(), false);
        if (confirmations === 1) draft.goal.instructionRef = "edited while confirming";
        return controls.onConfirm();
      },
    });
    assert.equal((await actions.openGoalConfirm(base)).stale, true);
    assert.equal(writes, 0);
    draft.goal.instructionRef = "quote(1) → 4";
    edited = true;
    assert.equal((await actions.openGoalConfirm(base)).confirmed, false);
    assert.equal(confirmations, 1);
    edited = false;
    draft.goal.instructionRef = "quote(1) → 4";
    assert.equal((await actions.openGoalConfirm(base)).ok, true);
    assert.equal(writes, 1);
    tests.push("P3 requirement receipt, stale preview and stale confirmation");
  } finally {
    delete globalThis.document;
  }
}

if (failures) {
  process.stderr.write(`${failures} Stage 3B behaviour check(s) failed\n`);
  process.exitCode = 1;
} else {
  process.stdout.write(`${tests.length} Stage 3B behaviour checks passed\n`);
}
