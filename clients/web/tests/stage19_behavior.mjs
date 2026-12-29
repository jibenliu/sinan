/* Stage 19 pure checks: DONE-only node-local delivery guidance command. */
import assert from "node:assert/strict";
import { deliveryExportCommand } from "../console/core/defaultview.js";

const tests = [];
let failures = 0;
function test(name, fn) { tests.push(name); try { fn(); } catch (e) { failures += 1; process.stderr.write(`not ok - ${name}\n${e.stack || e}\n`); } }

test("DONE task command includes actual taskId + placeholders for all node-local inputs", () => {
  const command = deliveryExportCommand({ taskId: "task-236", phase: "DONE" });
  assert.ok(command.startsWith("uv run python -m node.export_result \\\n"));
  assert.ok(command.includes("--task task-236"));
  for (const flag of ["--coordinator", "--store", "--workspace-root", "--source", "--node-id", "--out"]) {
    assert.ok(command.includes(flag), flag);
  }
  assert.ok(command.includes('--coordinator "<COORDINATOR_URL>"'));
  assert.ok(command.includes('--store "<NODE_STORE_PATH>"'));
  assert.ok(command.includes('--workspace-root "<NODE_WORKSPACE_ROOT>"'));
  assert.ok(command.includes('--source "<BASELINE_SOURCE_DIR>"'));
  assert.ok(command.includes('--out "<NEW_EXPORT_DIR>"'));
  assert.ok(command.includes("--json"));
  assert.equal(command.includes("http://"), false);
  assert.equal(command.includes("approval-"), false);
});

test("non-DONE tasks have no delivery guidance command (absent)", () => {
  for (const phase of ["RUNNING", "WAITING_DECISION", "AWAITING_ACCEPTANCE", "BLOCKED", "HOLDING", "QUEUED", "", "FAILED", "CANCELLED"]) {
    assert.equal(deliveryExportCommand({ taskId: "task-236", phase }), "", phase);
  }
  assert.equal(deliveryExportCommand(null), "");
  assert.equal(deliveryExportCommand(undefined), "");
  assert.equal(deliveryExportCommand({ taskId: "task-236" }), "");
});

test("lowercase done is normalized; unsafe taskId never injects raw shell text", () => {
  assert.ok(deliveryExportCommand({ taskId: "task-7", phase: "done" }).includes("--task task-7"));
  for (const unsafe of ["task-7; rm -rf /", "task-7 && echo x", "$(whoami)", "task 7", "a\nb"]) {
    const command = deliveryExportCommand({ taskId: unsafe, phase: "DONE" });
    assert.ok(command.includes("--task <TASK_ID>"), unsafe);
    assert.equal(command.includes(unsafe), false, unsafe);
  }
});

test("guidance is copy-only: command text contains no export-result claim or download URL", () => {
  const command = deliveryExportCommand({ taskId: "task-236", phase: "DONE" });
  assert.equal(/\b(exported|downloaded|delivered)\b/i.test(command), false);
  assert.equal(command.includes("--overwrite"), false);
  assert.equal(command.includes("--node-token "), false);
});

console.log(`Stage 19 behaviour checks: ${tests.length - failures}/${tests.length} passed`);
if (failures) process.exit(1);
console.log("Stage 19 behaviour checks passed");
