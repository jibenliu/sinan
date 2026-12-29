/* Stage 16 pure checks: 7C-slim palette attention order/tabs/frozen order,
 * honest approval-queue badge states, and blocked/expired Overview hero keys. */
import assert from "node:assert/strict";
import {
  PALETTE_TABS,
  applyPaletteFrozenOrder,
  approvalQueueBadgeState,
  buildPaletteModel,
  paletteTabAllowsGroup,
} from "../console/core/control.js";
import { overviewHeroStatusKey as heroStatus, overviewNextStepKey as heroNext } from "../console/core/defaultview.js";

const tests = [];
let failures = 0;
function test(name, fn) { tests.push(name); try { fn(); } catch (e) { failures += 1; process.stderr.write(`not ok - ${name}\n${e.stack || e}\n`); } }
const task = (id, over = {}) => ({ taskId: `task-${id}`, title: `Task ${id}`, phase: "RUNNING", updatedAt: `2026-12-25T0${id % 9}:00:00Z`, ...over });
const need = (id) => ({ taskId: `task-${id}`, approvalId: `approval-${id}`, title: `Needs ${id}`, kind: "CORRECTION" });

test("empty-query attention order: needs → recent (newest first) → done → actions → navigation → sections", () => {
  const tasks = [
    task(1, { phase: "DONE", updatedAt: "2026-12-25T05:00:00Z" }),
    task(2, { phase: "QUEUED", updatedAt: "2026-12-25T01:00:00Z" }),
    task(3, { phase: "RUNNING", updatedAt: "2026-12-25T04:00:00Z" }),
    task(4, { phase: "DONE", updatedAt: "2026-12-25T06:00:00Z" }),
  ];
  const model = buildPaletteModel({ query: "", tasks, needsRows: [need(2)], hasWorkspace: false });
  assert.deepEqual(model.groups.map((g) => g.id), ["needs", "tasks", "actions", "navigation"]);
  const taskItems = model.groups.find((g) => g.id === "tasks").items;
  assert.deepEqual(taskItems.map((i) => i.taskId), ["task-3", "task-2", "task-4", "task-1"]);
  assert.equal(taskItems[0].phase, "RUNNING");
  assert.equal(taskItems[2].phase, "DONE");
  assert.equal(model.groups[0].items[0].approvalId, "approval-2");
  assert.equal(model.items[0].kind, "needs");
  // Workspace empty-query still keeps all 13 sections under the 31 cap.
  const ws = buildPaletteModel({ query: "", tasks, needsRows: [need(2)], hasWorkspace: true });
  assert.deepEqual(ws.groups.map((g) => g.id), ["needs", "tasks", "actions", "navigation", "sections"]);
  assert.equal(ws.groups.find((g) => g.id === "sections").items.length, 13);
});

test("query results keep relevance order and all sections; tabs filter Actions/Tasks/Needs/Tabs", () => {
  assert.deepEqual(PALETTE_TABS.map((t) => t.id), ["all", "actions", "tasks", "needs", "tabs"]);
  const tasks = Array.from({ length: 20 }, (_, i) => task(i + 1));
  const needs = [need(1), need(2)];
  const all = buildPaletteModel({ query: "", tasks, needsRows: needs, hasWorkspace: true });
  assert.deepEqual(all.groups.map((g) => g.id), ["needs", "tasks", "actions", "navigation", "sections"]);
  const actions = buildPaletteModel({ query: "", tasks, needsRows: needs, hasWorkspace: true, tab: "actions" });
  assert.ok(actions.groups.every((g) => ["actions", "navigation"].includes(g.id)));
  assert.equal(actions.groups.some((g) => g.id === "tasks"), false);
  const tasksOnly = buildPaletteModel({ query: "", tasks, needsRows: needs, hasWorkspace: true, tab: "tasks" });
  assert.deepEqual(tasksOnly.groups.map((g) => g.id), ["tasks"]);
  const needsOnly = buildPaletteModel({ query: "", tasks, needsRows: needs, hasWorkspace: true, tab: "needs" });
  assert.deepEqual(needsOnly.groups.map((g) => g.id), ["needs"]);
  const tabsOnly = buildPaletteModel({ query: "", tasks, needsRows: needs, hasWorkspace: true, tab: "tabs" });
  assert.deepEqual(tabsOnly.groups.map((g) => g.id), ["sections"]);
  assert.equal(tabsOnly.groups[0].items.length, 13);
  assert.equal(paletteTabAllowsGroup("actions", "navigation"), true);
  assert.equal(paletteTabAllowsGroup("tasks", "needs"), false);
  // Search still scores (bulk) and filters by tab.
  const q = buildPaletteModel({ query: "Task 7", tasks, needsRows: needs, hasWorkspace: true });
  assert.ok(q.groups.find((g) => g.id === "tasks").items.some((i) => i.taskId === "task-7"));
});

test("frozen order at open: known items keep order, new loaded items append only", () => {
  const tasks = [task(1), task(2), task(3)];
  const base = buildPaletteModel({ query: "", tasks, needsRows: [need(1)], hasWorkspace: false });
  const frozen = base.items.map((i) => i.id);
  assert.equal(frozen[0], "needs:task-1:approval-1");
  const next = buildPaletteModel({ query: "", tasks: [...tasks, task(4)], needsRows: [need(1), need(2)], hasWorkspace: false });
  const ordered = applyPaletteFrozenOrder(next, frozen);
  const knownOrder = ordered.items.filter((i) => frozen.includes(i.id)).map((i) => i.id);
  assert.deepEqual(knownOrder, frozen.filter((id) => knownOrder.includes(id)));
  const firstNew = ordered.items.findIndex((i) => !frozen.includes(i.id));
  assert.ok(firstNew >= 0);
  assert.ok(ordered.items.slice(firstNew).every((i) => !frozen.includes(i.id)));
  assert.ok(ordered.items.some((i) => i.id === "needs:task-2:approval-2"));
  assert.ok(ordered.items.some((i) => i.id === "task:task-4"));
  assert.deepEqual(ordered.items.map((i) => i.resultId), ordered.items.map((_, i) => `palette-item-${i + 1}`));
  assert.equal(ordered.items[0].id, "needs:task-1:approval-1");
});

test("approval queue badge honest states: ok / empty / loading / unavailable / offline / stale / gap", () => {
  const overviewData = { projectId: "P9", queue: [{ taskId: "task-1" }, { taskId: "task-2" }] };
  assert.deepEqual(approvalQueueBadgeState({ overview: { data: overviewData }, needsRows: [{}], connection: "online" }), { state: "ok", count: 1, queueTotal: 2, hasData: true });
  assert.equal(approvalQueueBadgeState({ overview: { data: { queue: [] } }, needsRows: [], connection: "online" }).state, "empty");
  assert.equal(approvalQueueBadgeState({ overview: null, needsRows: [], loadingOverview: true, connection: "checking" }).state, "loading");
  assert.equal(approvalQueueBadgeState({ overview: { data: null, error: { code: "UNAVAILABLE" } }, needsRows: [], connection: "online" }).state, "unavailable");
  const off = approvalQueueBadgeState({ overview: { data: null, error: null }, needsRows: [], connection: "offline" });
  assert.deepEqual([off.state, off.count, off.hasData], ["offline", 0, false]);
  const stale = approvalQueueBadgeState({ overview: { data: overviewData }, needsRows: [{}], connection: "offline" });
  assert.deepEqual([stale.state, stale.count, stale.queueTotal], ["stale", 1, 2]);
  const errStale = approvalQueueBadgeState({ overview: { data: overviewData, error: { code: "X" } }, needsRows: [{}], connection: "online" });
  assert.equal(errStale.state, "stale");
});

test("blocked / expired hero copy wins over stale phase/pending labels", () => {
  assert.equal(heroStatus({ phase: "RUNNING", blockedCode: "LEASE_EXPIRED" }), "wbDefaultStatusLeaseExpired");
  assert.equal(heroStatus({ phase: "AWAITING_ACCEPTANCE", blockedCode: "APPROVAL_EXPIRED" }), "wbDefaultStatusApprovalExpired");
  assert.equal(heroStatus({ phase: "RUNNING", pendingKinds: ["CORRECTION"], blockedCode: "LEASE_EXPIRED" }), "wbDefaultStatusLeaseExpired");
  assert.equal(heroStatus({ phase: "RUNNING", blockedCode: "TASK_BLOCKED" }), "wbDefaultStatusBlocked");
  assert.equal(heroStatus({ phase: "CANCELLED", blockedCode: "TASK_CANCELLED" }), "wbDefaultStatusCancelled");
  assert.equal(heroStatus({ phase: "CANCELLED", blockedCode: "LEASE_EXPIRED" }), "wbDefaultStatusCancelled");
  assert.equal(heroNext("wbDefaultStatusLeaseExpired"), "wbDefaultNextBlocked");
  assert.equal(heroNext("wbDefaultStatusApprovalExpired"), "wbDefaultNextBlocked");
  // Unblocked hero mapping unchanged.
  assert.equal(heroStatus({ phase: "RUNNING", pendingKinds: [], canDecideAny: false }), "wbDefaultStatusRunning");
  assert.equal(heroStatus({ phase: "AWAITING_ACCEPTANCE" }), "wbDefaultStatusAwaiting");
  assert.equal(heroNext("wbDefaultStatusLeaseExpired"), "wbDefaultNextBlocked");
});

console.log(`Stage 16 behaviour checks: ${tests.length - failures}/${tests.length} passed`);
if (failures) process.exit(1);
console.log("Stage 16 behaviour checks passed");
