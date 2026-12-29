/* Solo-developer start-up checks: auto-start must never imply auto-accept. */

import assert from "node:assert/strict";
import {
  autoDecisionForApproval,
  createSimpleAutoAdvance,
} from "../console/actions/auto.js";

const tests = [];
function test(name, fn) {
  tests.push([name, fn]);
}

function approval(kind, over = {}) {
  return {
    approvalId: "approval-1",
    kind,
    state: "PENDING",
    taskRev: "3",
    approvalRev: "1",
    boundDigest: "sha256:test",
    choices: kind === "CORRECTION" ? ["CORRECT", "REQUEST_REVISION", "CANCEL"] : ["ACCEPT", "RETURN"],
    ...over,
  };
}

function task(phase, approvals = []) {
  return { taskId: "task-1", acceptanceMode: "LEGACY", phase, approvals,
    approvalPolicy: { makerChecker: false, requiredApprovals: 1 }, goalVersion: "1" };
}

test("autoDecisionForApproval starts only CORRECTION by default", () => {
  assert.equal(autoDecisionForApproval(approval("CORRECTION")), "CORRECT");
  assert.equal(autoDecisionForApproval(approval("FINAL")), "");
  assert.equal(autoDecisionForApproval(approval("FINAL"), { acceptFinal: false }), "");
  assert.equal(autoDecisionForApproval(approval("FINAL"), { acceptFinal: true }), "ACCEPT");
});

test("autoAdvanceSimpleTask folds only the start checkpoint and stops", async () => {
  const calls = [];
  const notices = [];
  let refreshed = 0;
  const pending = approval("CORRECTION");
  const { autoAdvanceSimpleTask: advance } = createSimpleAutoAdvance({
    bridge: {
      api: async (path, options) => {
        calls.push({ path, method: options?.method || "GET", body: options?.body });
        if (path === "/v1/tasks/task-1") {
          return task("RUNNING", calls.some((call) => call.method === "POST")
            ? [approval("CORRECTION", { state: "DECIDED" })]
            : [pending]);
        }
        return {};
      },
      refreshAll: async () => { refreshed += 1; },
    },
    setNotice: (message, tone) => notices.push({ message, tone }),
  });
  await advance("task-1");
  assert.equal(calls.filter((call) => call.method === "POST").length, 1);
  assert.equal(calls.find((call) => call.method === "POST").body.choice, "CORRECT");
  assert.equal(refreshed, 1);
  assert.equal(notices.at(-1).tone, "info");
  assert.match(notices.at(-1).message, /started automatically/i);
});

test("autoAdvanceSimpleTask leaves FINAL acceptance for the human", async () => {
  const calls = [];
  const notices = [];
  let refreshed = 0;
  const { autoAdvanceSimpleTask: advance } = createSimpleAutoAdvance({
    bridge: {
      api: async (path, options) => {
        calls.push({ path, method: options?.method || "GET" });
        return task("AWAITING_ACCEPTANCE", [approval("FINAL")]);
      },
      refreshAll: async () => { refreshed += 1; },
    },
    setNotice: (message, tone) => notices.push({ message, tone }),
  });
  await advance("task-1");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].method, "GET");
  assert.equal(refreshed, 1);
  assert.equal(notices.at(-1).tone, "info");
  assert.match(notices.at(-1).message, /not auto-accepted/i);
});

test("autoAdvanceSimpleTask can opt in to final acceptance", async () => {
  const calls = [];
  const notices = [];
  let decided = false;
  const { autoAdvanceSimpleTask: advance } = createSimpleAutoAdvance({
    bridge: {
      api: async (path, options) => {
        calls.push({ path, method: options?.method || "GET", body: options?.body });
        if (path === "/v1/tasks/task-1") {
          const result = decided ? task("DONE") : task("AWAITING_ACCEPTANCE", [approval("FINAL")]);
          delete result.acceptanceMode;
          return result;
        }
        decided = true;
        return {};
      },
      refreshAll: async () => {},
    },
    setNotice: (message, tone) => notices.push({ message, tone }),
  });
  await advance("task-1", { acceptFinal: true });
  assert.equal(calls.find((call) => call.method === "POST").body.choice, "ACCEPT");
  assert.equal(notices.at(-1).tone, "info");
  assert.match(notices.at(-1).message, /DONE/);
});

test("a prior personal preference cannot accept a changed, team, or code task", async () => {
  for (const overrides of [
    { goalVersion: "2" }, { scenarioPack: { id: "pack" } }, { approvalPolicy: null }, { requirementReview: { digest: "fixed" } },
    { goal: { acceptanceRefs: ["CODEUNIT"] } }, { acceptanceMode: "ACCEPTANCE_V1" },
    { approvalPolicy: { requiredApprovals: 2, makerChecker: true } },
  ]) {
    const writes = [];
    const { autoAdvanceSimpleTask } = createSimpleAutoAdvance({
      bridge: {
        api: async (path, opts) => {
          if (opts?.method === "POST") writes.push(path);
          return { ...task("AWAITING_ACCEPTANCE", [approval("FINAL")]), ...overrides };
        },
        refreshAll: async () => {},
      },
      setNotice: () => {},
    });
    await autoAdvanceSimpleTask("task-1", { acceptFinal: true });
    assert.deepEqual(writes, []);
  }
});

test("no duplicate writes after a lost response", async () => {
  const writes = [];
  const { autoAdvanceSimpleTask } = createSimpleAutoAdvance({
    bridge: {
      api: async (path, opts) => {
        if (opts?.method === "POST") {
          writes.push(opts.body.choice);
          throw new Error("connection interrupted");
        }
        return task("RUNNING", [approval("CORRECTION")]);
      },
      refreshAll: async () => {},
    },
    setNotice: () => {},
  });
  await autoAdvanceSimpleTask("task-1", { acceptFinal: true });
  assert.deepEqual(writes, ["CORRECT"]);
});

let failed = false;
for (const [name, fn] of tests) {
  try {
    await fn();
    process.stdout.write(`ok - ${name}\n`);
  } catch (error) {
    failed = true;
    process.stderr.write(`not ok - ${name}\n${error.stack || error}\n`);
  }
}
assert(!failed, "solo start-up checks failed");
process.stdout.write("solo experience checks passed\n");
