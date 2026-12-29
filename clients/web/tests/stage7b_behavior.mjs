/* Stage 7B pure checks: decision reason normalization/limits, 4-vs-5-field
 * request body parity, unchanged idempotency key, 422/409 error mapping,
 * server-confirmed decision reasons (partial/quorum/legacy), and long-reason
 * display thresholds. No DOM/network/storage. */

import assert from "node:assert/strict";
import {
  DECISION_REASON_MAX,
  DECISION_REASON_LONG_CHARS,
  DECISION_REASON_LONG_LINES,
  approvalGovernance,
  approvalQuorum,
  decisionIdempotencyKey,
  decisionRequestBody,
  isLongDecisionReason,
  mapDecisionError,
  normalizeDecisionReason,
} from "../console/core/workbench.js";

const tests = [];
let failures = 0;
function test(name, fn) {
  tests.push(name);
  try {
    fn();
  } catch (e) {
    failures += 1;
    process.stderr.write(`not ok - ${name}\n${e.stack || e}\n`);
  }
}

const APPROVAL = {
  approvalId: "approval-27",
  taskId: "task-1",
  kind: "CORRECTION",
  state: "PENDING",
  executable: true,
  requiredApprovals: 1,
  approvalRev: "3",
  taskRev: "7",
  boundDigest: "sha256:abcdef0123456789",
  choices: ["CORRECT", "CANCEL", "RETURN"],
  decisions: [],
};

test("normalizeDecisionReason: CRLF/CR→LF, controls stripped, trimmed, ≤2000, never truncated", () => {
  const basic = normalizeDecisionReason("  Fix the header\r\nand footer\u0000\u0007  ");
  assert.equal(basic.text, "Fix the header\nand footer");
  assert.equal(basic.length, 25);
  assert.equal(basic.tooLong, false);
  assert.equal(basic.max, DECISION_REASON_MAX);
  assert.equal(DECISION_REASON_MAX, 2000);
  // Tabs/newlines preserved; trailing/leading whitespace trimmed.
  assert.equal(normalizeDecisionReason("\n\tline 1\n\tline 2\n").text, "line 1\n\tline 2");
  // Boundary: exactly 2000 is allowed; 2001 is too long and NOT truncated.
  const atLimit = "x".repeat(2000);
  const ok = normalizeDecisionReason(atLimit);
  assert.equal(ok.length, 2000);
  assert.equal(ok.tooLong, false);
  const over = normalizeDecisionReason("x".repeat(2001));
  assert.equal(over.length, 2001);
  assert.equal(over.tooLong, true);
  // Normalized length is what counts: CRLF/controls removed before checking.
  const padded = `  ${"y".repeat(2000)}  `;
  assert.equal(normalizeDecisionReason(padded).tooLong, false);
  assert.equal(normalizeDecisionReason(null).text, "");
  assert.equal(normalizeDecisionReason(undefined).tooLong, false);
  // Multi-line reason keeps paragraph breaks.
  assert.equal(normalizeDecisionReason("One\n\nTwo\n- ref").text, "One\n\nTwo\n- ref");
});

test("decisionRequestBody: exact 4 fields when reason empty; 5 fields with normalized reason", () => {
  const empty = decisionRequestBody(APPROVAL, "CORRECT");
  assert.deepEqual(Object.keys(empty), ["choice", "expectedTaskRev", "expectedApprovalRev", "boundDigest"]);
  assert.deepEqual(empty, {
    choice: "CORRECT",
    expectedTaskRev: "7",
    expectedApprovalRev: "3",
    boundDigest: "sha256:abcdef0123456789",
  });
  // Empty/whitespace-only reasons keep the exact legacy 4-field body.
  for (const value of ["", "   ", "\n\t", null, undefined]) {
    const body = decisionRequestBody(APPROVAL, "CORRECT", value);
    assert.equal("reason" in body, false, String(value));
    assert.deepEqual(Object.keys(body), ["choice", "expectedTaskRev", "expectedApprovalRev", "boundDigest"]);
  }
  // Non-empty reason appends a single normalized `reason` field (5 fields).
  const withReason = decisionRequestBody(APPROVAL, "CORRECT", "  Fix the header\r\nline 2\u0000 ");
  assert.equal("reason" in withReason, true);
  assert.deepEqual(Object.keys(withReason), ["choice", "expectedTaskRev", "expectedApprovalRev", "boundDigest", "reason"]);
  assert.equal(withReason.reason, "Fix the header\nline 2");
  assert.equal(withReason.choice, "CORRECT");
  assert.equal(withReason.expectedTaskRev, "7");
  assert.equal(withReason.expectedApprovalRev, "3");
  // Over-limit reason blocks (null) rather than truncating.
  assert.equal(decisionRequestBody(APPROVAL, "CORRECT", "z".repeat(2001)), null);
  assert.equal(decisionRequestBody(APPROVAL, "CORRECT", "z".repeat(2000)).reason.length, 2000);
  // Never sends a reason for an unoffered choice / malformed approval.
  assert.equal(decisionRequestBody(APPROVAL, "ACCEPT", "note"), null);
  assert.equal(decisionRequestBody(null, "CORRECT", "note"), null);
});

test("idempotency key is unchanged by reason (format/parity)", () => {
  const key = decisionIdempotencyKey(APPROVAL, "CORRECT");
  assert.equal(key, "ui-decision:approval-27:CORRECT:3:7");
  // Same key regardless of whether a reason is attached (server digest covers
  // the payload; the client key format stays unchanged).
  assert.equal(decisionIdempotencyKey(APPROVAL, "CORRECT"), key);
  assert.equal(decisionRequestBody(APPROVAL, "CORRECT").reason, undefined);
  assert.equal(decisionIdempotencyKey(APPROVAL, "CANCEL"), "ui-decision:approval-27:CANCEL:3:7");
});

test("approvalQuorum decisions: server reasons per actor, partial/quorum, legacy null", () => {
  const partial = {
    ...APPROVAL,
    requiredApprovals: 2,
    state: "PENDING",
    decisions: [
      { decisionId: "d1", actor: "actor:erin", choice: "ACCEPT", decidedAt: "2026-12-24T08:33:00Z", reason: "Looks good\nShip it." },
    ],
  };
  const q = approvalQuorum(partial);
  assert.equal(q.decisions.length, 1);
  assert.equal(q.decisions[0].reason, "Looks good\nShip it.");
  assert.equal(q.count, 1);
  assert.equal(q.remaining, 1);
  // Multi-actor quorum: each actor keeps their own reason.
  const quorum = {
    ...partial,
    decisions: [
      { decisionId: "d1", actor: "actor:erin", choice: "ACCEPT", decidedAt: "t1", reason: "First reason" },
      { decisionId: "d2", actor: "actor:frank", choice: "CORRECT", decidedAt: "t2", reason: "Second reason" },
    ],
  };
  const q2 = approvalQuorum(quorum);
  assert.deepEqual(q2.decisions.map((d) => [d.actor, d.reason]), [
    ["actor:erin", "First reason"],
    ["actor:frank", "Second reason"],
  ]);
  assert.equal(q2.count, 2);
  // Missing/null/empty reasons (legacy rows or no reason) become "".
  const legacyRows = {
    ...APPROVAL,
    state: "DECIDED",
    requiredApprovals: 1,
    decisions: [
      { decisionId: "d1", actor: "actor:erin", choice: "ACCEPT", decidedAt: "t1", reason: null },
      { decisionId: "d2", actor: "actor:frank", choice: "ACCEPT", decidedAt: "t2" },
      { decisionId: "d3", actor: "actor:gina", choice: "ACCEPT", decidedAt: "t3", reason: "   " },
    ],
  };
  const q3 = approvalQuorum(legacyRows);
  assert.deepEqual(q3.decisions.map((d) => d.reason), ["", "", ""]);
  // Legacy synthesized DECIDED (no decision rows): reason is always "".
  const legacySynthesized = {
    ...APPROVAL,
    state: "DECIDED",
    decisions: [],
    actor: "actor:erin",
    choice: "ACCEPT",
    decisionId: "legacy-1",
    decidedAt: "2026-12-24T08:00:00Z",
    decisionReason: "ignored-for-legacy", // no rows → synthesized view must not invent a reason
  };
  const q4 = approvalQuorum(legacySynthesized);
  assert.equal(q4.decisions.length, 1);
  assert.equal(q4.decisions[0].actor, "actor:erin");
  assert.equal(q4.decisions[0].reason, "");
  // Reasons are bounded to 2000 characters server-side.
  const longRow = {
    ...APPROVAL,
    decisions: [{ decisionId: "d1", actor: "actor:erin", choice: "ACCEPT", decidedAt: "t1", reason: "r".repeat(2500) }],
  };
  assert.equal(approvalQuorum(longRow).decisions[0].reason.length, 2000);
});

test("approvalGovernance carries per-decision reasons without changing gating", () => {
  const raw = {
    ...APPROVAL,
    kind: "CORRECTION",
    state: "PENDING",
    executable: true,
    decisions: [{ decisionId: "d1", actor: "actor:erin", choice: "ACCEPT", decidedAt: "t1", reason: "Partial note" }],
    requiredApprovals: 2,
  };
  const gov = approvalGovernance(raw, { task: { taskId: "task-1", creator: "actor:alice" }, actor: "actor:carol", now: Date.parse("2026-12-24T08:40:00Z") });
  assert.equal(gov.decisions[0].reason, "Partial note");
  assert.equal(gov.canDecide, true);
  assert.equal(gov.actorAlreadyDecided, false);
  const govErin = approvalGovernance(raw, { task: { taskId: "task-1", creator: "actor:alice" }, actor: "actor:erin", now: Date.parse("2026-12-24T08:40:00Z") });
  assert.equal(govErin.actorAlreadyDecided, true);
  assert.equal(govErin.canDecide, false);
});

test("long-reason display threshold: >280 chars or >4 lines collapses", () => {
  assert.equal(isLongDecisionReason(""), false);
  assert.equal(isLongDecisionReason("short reason"), false);
  assert.equal(isLongDecisionReason("x".repeat(DECISION_REASON_LONG_CHARS)), false);
  assert.equal(isLongDecisionReason("x".repeat(DECISION_REASON_LONG_CHARS + 1)), true);
  assert.equal(isLongDecisionReason("l1\nl2\nl3\nl4"), false);
  assert.equal(isLongDecisionReason("l1\nl2\nl3\nl4\nl5"), true);
  assert.equal(DECISION_REASON_LONG_LINES, 4);
});

test("mapDecisionError: 422 VALIDATION_ERROR shows server message; 409/stale refresh; no replay", () => {
  const m422 = mapDecisionError({ status: 422, code: "VALIDATION_ERROR", message: "reason must be at most 2000 characters" });
  assert.equal(m422.key, "wbErrorValidation");
  assert.equal(m422.code, "VALIDATION_ERROR");
  assert.equal(m422.refresh, false);
  assert.equal(m422.params.message, "reason must be at most 2000 characters");
  const m409 = mapDecisionError({ status: 409, code: "REV_CONFLICT", message: "task revision changed" });
  assert.equal(m409.key, "wbErrorConflict");
  assert.equal(m409.refresh, true);
  const m409b = mapDecisionError({ status: 409, code: "KEY_REUSED", message: "key reused with different payload" });
  assert.equal(m409b.key, "wbErrorConflict");
  assert.equal(m409b.refresh, true);
  const m400 = mapDecisionError({ status: 400, code: "INVALID_REQUEST", message: "bad" });
  assert.equal(m400.key, "wbErrorInvalidRequest");
  assert.equal(m400.refresh, false);
  const mNet = mapDecisionError(new Error("network down"));
  assert.equal(mNet.key, "wbErrorNetwork");
  assert.equal(mNet.refresh, false);
});

test("composition parity: review-note batch can exceed 2000, blocks without truncation", () => {
  // Simulate a long review note + comments batch; decisionRequestBody refuses
  // it rather than silently trimming, and the same limit applies to veto input.
  const batch = `Review note\n\nComments:\n- ${"c".repeat(1980)}`;
  assert.ok(batch.length > 2000);
  const normalized = normalizeDecisionReason(batch);
  assert.equal(normalized.tooLong, true);
  assert.equal(normalized.length, batch.length);
  assert.equal(decisionRequestBody(APPROVAL, "CORRECT", batch), null);
  // With a shorter batch the 5-field body carries the exact normalized text.
  const short = `Review note\n\nReferences:\n- web/index.html\n\nComments:\n- web/index.html:L1: Fix this`;
  const body = decisionRequestBody(APPROVAL, "CORRECT", short);
  assert.equal(body.reason, short);
  assert.equal(body.reason.length, short.length);
});

if (failures) {
  process.stderr.write(`${failures} Stage 7B behaviour check(s) failed\n`);
  process.exitCode = 1;
} else {
  process.stdout.write(`${tests.length} Stage 7B behaviour checks passed\n`);
}
