/* Stage 21 pure checks: UI-only takeover FAILED → BLOCKED guidance model.
 * BLOCKED+FAILED only; bounded/redacted error; source→target; no recovery op. */
import assert from "node:assert/strict";
import { takeoverBlockedGuidance } from "../console/core/stage3b.js";

const tests = [];
let failures = 0;
function test(name, fn) { tests.push(name); try { fn(); } catch (e) { failures += 1; process.stderr.write(`not ok - ${name}\n${e.stack || e}\n`); } }

const failedTakeover = (over = {}) => ({
  takeoverId: "takeover-1",
  state: "FAILED",
  sourceNodeId: "N10",
  targetNodeId: "N11",
  fromRunId: "run-1",
  fromEpoch: "1",
  error: "EXPORT_WORKSPACE receipt REJECTED: bundle exceeds 8 MiB limit",
  reason: "UI fixture takeover",
  bundleSize: 8388609,
  ...over,
});
const blockedTask = (over = {}) => ({ taskId: "task-77", phase: "BLOCKED", latestTakeover: failedTakeover(), ...over });

test("BLOCKED + latestTakeover FAILED yields bounded guidance fields", () => {
  const g = takeoverBlockedGuidance(blockedTask());
  assert.ok(g);
  assert.equal(g.taskId, "task-77");
  assert.equal(g.takeoverId, "takeover-1");
  assert.equal(g.sourceNodeId, "N10");
  assert.equal(g.targetNodeId, "N11");
  assert.equal(g.state, "FAILED");
  assert.equal(g.phase, "BLOCKED");
  assert.equal(g.error, "EXPORT_WORKSPACE receipt REJECTED: bundle exceeds 8 MiB limit");
  assert.equal(g.errorTruncated, false);
  assert.equal(g.bundleSize, 8388609);
  // lowercase phase/state is normalized (still the same real fact)
  assert.ok(takeoverBlockedGuidance(blockedTask({ phase: "blocked", latestTakeover: failedTakeover({ state: "failed" }) })));
});

test("guidance absent unless task phase BLOCKED AND latestTakeover FAILED", () => {
  for (const phase of ["RUNNING", "HOLDING", "WAITING_DECISION", "AWAITING_ACCEPTANCE", "DONE", "CANCELLED", "QUEUED", "FAILED", ""]) {
    assert.equal(takeoverBlockedGuidance(blockedTask({ phase })), null, phase);
  }
  for (const state of ["EXPORT_PENDING", "READY", "CLAIMED", "UNKNOWN", ""]) {
    assert.equal(takeoverBlockedGuidance(blockedTask({ latestTakeover: failedTakeover({ state }) })), null, state);
  }
  assert.equal(takeoverBlockedGuidance(blockedTask({ latestTakeover: null })), null);
  assert.equal(takeoverBlockedGuidance(blockedTask({ latestTakeover: "FAILED" })), null);
  assert.equal(takeoverBlockedGuidance({ taskId: "task-77", phase: "BLOCKED" }), null);
  assert.equal(takeoverBlockedGuidance(null), null);
  assert.equal(takeoverBlockedGuidance(undefined), null);
});

test("error/reason bounded and credential-shaped fragments redacted (no raw secrets)", () => {
  const long = "E".repeat(500);
  const g = takeoverBlockedGuidance(blockedTask({ latestTakeover: failedTakeover({ error: long, reason: "R".repeat(500) }) }));
  assert.equal(g.error.length, 240);
  assert.equal(g.errorTruncated, true);
  assert.equal(g.reason.length, 200);
  assert.equal(g.reasonTruncated, true);
  const secret = takeoverBlockedGuidance(blockedTask({ latestTakeover: failedTakeover({
    error: "upload failed: Authorization: Bearer abc123.def token=supersecret password: hunter2 api_key=xyz789",
  }) }));
  assert.ok(secret.error.includes("[redacted]"));
  for (const raw of ["abc123.def", "supersecret", "hunter2", "xyz789"]) {
    assert.equal(JSON.stringify(secret).includes(raw), false, raw);
  }
  // missing error falls back to reason; empty both stays empty (main shows honest fallback copy)
  const onlyReason = takeoverBlockedGuidance(blockedTask({ latestTakeover: failedTakeover({ error: "", reason: "export rejected" }) }));
  assert.equal(onlyReason.error, "export rejected");
  const none = takeoverBlockedGuidance(blockedTask({ latestTakeover: failedTakeover({ error: "", reason: "" }) }));
  assert.equal(none.error, "");
  assert.equal(none.reason, "");
});

test("missing source/target/bundle stay empty/null (no fabricated ids/sizes); long ids bounded", () => {
  const g = takeoverBlockedGuidance(blockedTask({ taskId: "t".repeat(300), latestTakeover: failedTakeover({ sourceNodeId: "", targetNodeId: "", bundleSize: -1, takeoverId: "x".repeat(300) }) }));
  assert.equal(g.sourceNodeId, "");
  assert.equal(g.targetNodeId, "");
  assert.equal(g.bundleSize, null);
  assert.equal(g.taskId.length, 128);
  assert.equal(g.takeoverId.length, 128);
  // No recovery action is represented anywhere in the model.
  assert.equal(JSON.stringify(g).includes("CANCEL_BLOCKED"), false);
  assert.equal(JSON.stringify(g).includes("retry"), false);
});

console.log(`Stage 21 behaviour checks: ${tests.length - failures}/${tests.length} passed`);
if (failures) process.exit(1);
console.log("Stage 21 behaviour checks passed");
