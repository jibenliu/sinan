/* Stage 4 pure checks: palette matching/scoring/grouping/limits over loaded
 * data, g-shortcut sequence parser, section nav definitions, deterministic
 * approval decision preflight, and bounded/honest copy invariants. */

import assert from "node:assert/strict";
import {
  G_SHORTCUT_MAP,
  PALETTE_ACTIONS,
  PALETTE_MAX_NEEDS,
  PALETTE_MAX_RESULTS,
  PALETTE_MAX_SECTIONS,
  PALETTE_MAX_TASKS,
  PALETTE_NAV,
  SECTION_TAB_MAP,
  SHORTCUT_ROWS,
  SHORTCUT_SEQUENCE_TIMEOUT_MS,
  WORKBENCH_PALETTE_SECTIONS,
  WORKBENCH_SECTIONS,
  WORKBENCH_TABS,
  buildDecisionPreflight,
  buildPaletteModel,
  overviewQueueState,
  matchScore,
  positiveChoiceForKind,
  sectionByTarget,
  sectionNavItems,
  tabForSectionTarget,
  shortcutSequenceStep,
  tokenizeQuery,
} from "../console/core/control.js";

const tests = [];
let failures = 0;
function test(name, fn) {
  tests.push(name);
  try { fn(); } catch (e) { failures += 1; process.stderr.write(`not ok - ${name}\n${e.stack || e}\n`); }
}
const NOW = Date.parse("2026-12-25T02:00:00Z");
function task(i, over = {}) {
  return {
    taskId: `task-${i}`,
    clientTaskId: `client-${i}`,
    paletteTitle: `Stage 4 bulk ${String(i).padStart(3, "0")}: timeline filters for task ${i}`,
    palettePhase: "Queued",
    paletteScenario: "frontend-change@1.0.0",
    paletteIssue: i === 7 ? "octo/demo#7" : "",
    phase: "QUEUED",
    creator: "carol@example.com",
    rev: "1",
    ...over,
  };
}
function need(i, over = {}) {
  return {
    taskId: `task-${i}`,
    approvalId: `approval-${100 + i}`,
    kind: i % 2 ? "FINAL" : "CORRECTION",
    paletteTitle: `Approval ${i}: review the change`,
    paletteKindLabel: i % 2 ? "Acceptance" : "Correction required",
    paletteRemaining: "2m remaining",
    state: "PENDING",
    remainingSeconds: 120,
    creator: "alice@example.com",
    ...over,
  };
}
function gov(over = {}) {
  return {
    approvalId: "approval-27",
    taskId: "task-232",
    kind: "FINAL",
    state: "PENDING",
    effectiveState: "PENDING",
    required: 2,
    count: 1,
    remaining: 1,
    executable: true,
    selfApproval: false,
    actorAlreadyDecided: false,
    canDecide: true,
    denialCode: "",
    choices: ["ACCEPT", "RETURN"],
    boundDigest: "sha256:a5525906dac31db0566c07aefa918fee210a59d5fc29683f2ad2bc5a875e001f",
    actor: "carol@example.com",
    creator: "alice@example.com",
    ...over,
  };
}

test("query tokenization and match scoring are deterministic and bounded", () => {
  assert.deepEqual(tokenizeQuery("  Bulk   Stage4  "), ["bulk", "stage4"]);
  assert.deepEqual(tokenizeQuery(""), []);
  assert.deepEqual(tokenizeQuery(null), []);
  assert.equal(tokenizeQuery("a b c d e f g h i j k").length, 8);
  assert.equal(matchScore("Stage 4 bulk 001: timeline filters", ["bulk"]), 14);
  assert.equal(matchScore("Stage 4 bulk 001: timeline filters", ["bulk", "timeline"]), 28);
  assert.equal(matchScore("Stage 4 bulk 001: timeline filters", ["timeline", "bulk"]), 28);
  assert.equal(matchScore("Stage 4 bulk 001: timeline filters", ["missing"]), 0);
  assert.equal(matchScore("", ["x"]), 0);
  assert.equal(matchScore("anything", []), 0);
  // Token at the start scores higher than mid-string; exact text highest.
  assert.ok(matchScore("bulk task", ["bulk"]) > matchScore("stage bulk", ["bulk"]));
  assert.ok(matchScore("bulk", ["bulk"]) > matchScore("bulk task", ["bulk"]));
});

test("empty-query workspace palette is bounded to 31 with every group represented", () => {
  const tasks = Array.from({ length: 200 }, (_, i) => task(i + 1));
  const needs = Array.from({ length: 20 }, (_, i) => need(i + 1));
  const model = buildPaletteModel({ query: "", tasks, needsRows: needs, hasWorkspace: true });
  assert.equal(model.loadedCount, 200);
  assert.equal(model.loadedNeeds, 20);
  assert.equal(model.items.length, PALETTE_MAX_RESULTS);
  assert.ok(model.items.length <= 31);
  assert.equal(model.limited, true);
  // Stage 16 attention order: needs → recent/done tasks → actions → navigation → tabs/sections.
  assert.deepEqual(model.groups.map((g) => g.id), ["needs", "tasks", "actions", "navigation", "sections"]);
  const byId = Object.fromEntries(model.groups.map((g) => [g.id, g.items]));
  assert.equal(byId.actions.length, PALETTE_ACTIONS.length);
  assert.equal(byId.navigation.length, PALETTE_NAV.length);
  assert.equal(byId.sections.length, WORKBENCH_PALETTE_SECTIONS.length);
  assert.equal(byId.sections.length, 13);
  assert.ok(byId.tasks.length >= 2 && byId.tasks.length <= PALETTE_MAX_TASKS);
  assert.ok(byId.needs.length >= 2 && byId.needs.length <= PALETTE_MAX_NEEDS);
  assert.equal(byId.sections.filter((item) => item.kind === "tab").length, 4);
  assert.equal(byId.sections.filter((item) => item.kind === "section").length, 9);
  // Stable result ids/ordinals, 1..N, unique.
  const ids = model.items.map((item) => item.resultId);
  assert.equal(new Set(ids).size, model.items.length);
  assert.deepEqual(ids, model.items.map((_, i) => `palette-item-${i + 1}`));
  assert.deepEqual(model.items.map((i) => i.ordinal), model.items.map((_, i) => i + 1));
});

test("loaded tasks/needs are capped and searchable by title, id and clientTaskId", () => {
  const tasks = Array.from({ length: 200 }, (_, i) => task(i + 1));
  const needs = Array.from({ length: 20 }, (_, i) => need(i + 1));
  // Title search returns at most 12 tasks.
  const bulk = buildPaletteModel({ query: "bulk", tasks, needsRows: needs, hasWorkspace: true });
  const taskGroup = bulk.groups.find((g) => g.id === "tasks");
  assert.equal(taskGroup.items.length, PALETTE_MAX_TASKS);
  assert.ok(bulk.items.length <= 31);
  assert.ok(taskGroup.items.every((item) => /bulk/i.test(item.label)));
  assert.ok(taskGroup.items[0].score >= taskGroup.items[taskGroup.items.length - 1].score);
  // taskId / clientTaskId matching.
  const byId = buildPaletteModel({ query: "task-177", tasks, needsRows: [], hasWorkspace: false });
  assert.equal(byId.groups.find((g) => g.id === "tasks").items[0].taskId, "task-177");
  const byClient = buildPaletteModel({ query: "client-42", tasks, needsRows: [], hasWorkspace: false });
  assert.equal(byClient.groups.find((g) => g.id === "tasks").items[0].taskId, "task-42");
  const byIssue = buildPaletteModel({ query: "octo/demo#7", tasks, needsRows: [], hasWorkspace: false });
  assert.equal(byIssue.groups.find((g) => g.id === "tasks").items[0].taskId, "task-7");
  // Needs search returns at most 8 rows; task+approval ids carried; no approve action.
  const needsModel = buildPaletteModel({ query: "Approval", tasks: [], needsRows: needs, hasWorkspace: true });
  const needsGroup = needsModel.groups.find((g) => g.id === "needs");
  assert.equal(needsGroup.items.length, PALETTE_MAX_NEEDS);
  assert.ok(needsGroup.items.every((item) => item.kind === "needs" && item.taskId && item.approvalId));
  assert.ok(needsGroup.items.every((item) => !/approve|accept change|submit/i.test(item.label)));
  // No match → empty, no fabricated rows.
  const none = buildPaletteModel({ query: "zzzz-no-such-item", tasks, needsRows: needs, hasWorkspace: true });
  assert.equal(none.empty, true);
  assert.equal(none.items.length, 0);
  assert.equal(none.groups.length, 0);
  assert.equal(none.loadedCount, 200);
});

test("palette includes actions/nav/sections and excludes sections outside workspace", () => {
  const without = buildPaletteModel({ query: "", tasks: [], needsRows: [], hasWorkspace: false });
  assert.equal(without.groups.some((g) => g.id === "sections"), false);
  assert.ok(without.groups.find((g) => g.id === "actions").items.some((item) => item.action === "new-task"));
  assert.ok(without.groups.find((g) => g.id === "actions").items.some((item) => item.action === "help"));
  assert.ok(without.groups.find((g) => g.id === "navigation").items.some((item) => item.view === "tasks"));
  assert.ok(without.groups.find((g) => g.id === "navigation").items.some((item) => item.view === "needs-you"));
  const withWs = buildPaletteModel({ query: "takeover", tasks: [], needsRows: [], hasWorkspace: true });
  const sections = withWs.groups.find((g) => g.id === "sections");
  assert.ok(
    sections.items.some((item) => item.kind === "section" && item.sectionTarget === "consoleTakeover" && item.tabTarget === "goal")
  );
  assert.ok(sections.items.some((item) => item.kind === "tab" && item.tabTarget === "goal"));
  // Actions/nav have localized labels supplied by the caller and keywords still match.
  const localized = buildPaletteModel({
    query: "新建",
    tasks: [],
    needsRows: [],
    hasWorkspace: false,
    actionDefs: PALETTE_ACTIONS.map((d) => ({ ...d, label: d.id === "new-task" ? "新建任务" : d.id })),
  });
  assert.equal(localized.groups.find((g) => g.id === "actions").items[0].action, "new-task");
});

test("g-shortcut sequence parser: mapping, timeout, reset", () => {
  assert.deepEqual(Object.keys(G_SHORTCUT_MAP).sort(), ["a", "d", "e", "n", "o", "p", "s", "t"]);
  assert.equal(G_SHORTCUT_MAP.n, "needs-you");
  assert.equal(G_SHORTCUT_MAP.p, "in-progress");
  assert.equal(G_SHORTCUT_MAP.d, "done");
  assert.equal(G_SHORTCUT_MAP.t, "tasks");
  assert.equal(G_SHORTCUT_MAP.o, "overview");
  assert.equal(G_SHORTCUT_MAP.s, "settings");
  assert.equal(G_SHORTCUT_MAP.a, "advanced");
  assert.equal(G_SHORTCUT_MAP.e, "nodes");
  // Start sequence.
  const start = shortcutSequenceStep("", "g", NOW, 0);
  assert.deepEqual({ prefix: start.prefix, handled: start.handled, hint: start.hint }, { prefix: "g", handled: true, hint: true });
  // Second key within timeout.
  const nav = shortcutSequenceStep("g", "n", NOW + 500, NOW);
  assert.equal(nav.view, "needs-you");
  assert.equal(nav.handled, true);
  assert.equal(nav.prefix, "");
  // Timeout (1.2s) clears prefix: 'n' no longer navigates.
  const late = shortcutSequenceStep("g", "n", NOW + SHORTCUT_SEQUENCE_TIMEOUT_MS + 1, NOW);
  assert.equal(late.handled, false);
  assert.equal(late.view, "");
  assert.equal(late.prefix, "");
  // Unknown second key resets without navigating.
  const unknown = shortcutSequenceStep("g", "x", NOW + 100, NOW);
  assert.equal(unknown.handled, false);
  assert.equal(unknown.view, "");
  assert.equal(unknown.prefix, "");
  // Uppercase second key works; a bare non-g key does nothing.
  assert.equal(shortcutSequenceStep("g", "O", NOW + 100, NOW).view, "overview");
  const plain = shortcutSequenceStep("", "n", NOW, 0);
  assert.equal(plain.handled, false);
  assert.equal(plain.prefix, "");
});

test("tabs + section mapping: 4 tabs, 11 section targets, heading ids, labels, lookup", () => {
  const tabs = WORKBENCH_TABS;
  assert.equal(tabs.length, 4);
  assert.deepEqual(tabs.map((tab) => tab.id), ["overview", "approvals", "evidence", "goal"]);
  assert.deepEqual(tabs.map((tab) => tab.labelKey), ["wbTabOverview", "wbTabApprovals", "wbTabEvidence", "wbTabGoal"]);
  assert.equal(tabs[0].headingId, "consoleTabHeading-overview");
  assert.equal(tabs[3].panelId, "consoleTabPanel-goal");
  assert.equal(tabForSectionTarget("consoleControls").tab, "goal");
  assert.equal(tabForSectionTarget("consoleSopPanel").tab, "evidence");
  assert.equal(tabForSectionTarget("consoleApprovals").tab, "approvals");
  assert.equal(tabForSectionTarget("consoleHandoff").tab, "overview");
  assert.equal(tabForSectionTarget("consoleHandoff").disclosure, "handoff");
  assert.equal(tabForSectionTarget("nope").tab, "overview");
  assert.equal(Object.keys(SECTION_TAB_MAP).length, 11);
  const items = sectionNavItems();
  assert.equal(items.length, 11);
  assert.deepEqual(items.map((i) => i.target), [
    "consoleWorkbenchOverview", "consoleApprovals", "consoleSopPanel", "consoleEvidencePanel",
    "consoleActivity", "consoleContextAudit", "consoleHandoff", "consoleGoalRevision",
    "consoleControls", "consoleSteer", "consoleTakeover",
  ]);
  assert.equal(sectionByTarget("consoleGoalRevision").labelKey, "wbNavGoal");
  assert.equal(sectionByTarget("consoleControls").labelKey, "wbNavControls");
  assert.equal(sectionByTarget("nope"), null);
  for (const item of items) {
    assert.ok(item.labelKey.startsWith("wbNav"));
  }
  assert.equal(new Set(items.map((i) => i.target)).size, 11);
});

test("shortcut help rows cover palette/help/escape and g navigation", () => {
  const actions = SHORTCUT_ROWS.map((row) => row.action);
  for (const action of ["open-palette", "open-help", "close-overlay", "nav-needs-you", "nav-in-progress", "nav-done", "nav-tasks", "nav-overview", "nav-settings", "nav-advanced", "nav-nodes"]) {
    assert.ok(actions.includes(action), action);
  }
  assert.equal(SHORTCUT_ROWS.find((row) => row.action === "open-palette").keys, "Ctrl/⌘+K");
  assert.equal(SHORTCUT_ROWS.find((row) => row.action === "open-help").keys, "?");
  assert.equal(SHORTCUT_ROWS.find((row) => row.action === "close-overlay").keys, "Esc");
  assert.equal(new Set(SHORTCUT_ROWS.map((row) => row.action)).size, SHORTCUT_ROWS.length);
});

test("decision preflight FINAL eligible: positive ACCEPT, quorum, veto, eligibility, digest, revalidate", () => {
  const pre = buildDecisionPreflight(gov(), { choices: ["ACCEPT", "RETURN"] }, { now: NOW });
  assert.equal(pre.positiveChoice, "ACCEPT");
  assert.equal(pre.positiveLabelKey, "wbChoiceAccept");
  assert.equal(pre.positiveOffered, true);
  assert.deepEqual([pre.required, pre.recorded, pre.remaining], [2, 1, 1]);
  assert.equal(pre.eligibility, "eligible");
  assert.equal(pre.eligibilityKey, "preflightEligibilityEligible");
  assert.equal(pre.veto, true);
  assert.equal(pre.expired, false);
  assert.equal(pre.selfApproval, false);
  assert.equal(pre.advisoryKey, "preflightAdvisory");
  assert.equal(pre.decidable, true);
  const ids = pre.items.map((item) => item.id);
  assert.deepEqual(ids, ["state", "quorum", "positive", "veto", "eligibility", "bound-digest", "revalidate"]);
  const byId = Object.fromEntries(pre.items.map((item) => [item.id, item]));
  assert.equal(byId.quorum.params.required, "2");
  assert.equal(byId.positive.key, "preflightPositive");
  assert.equal(byId.boundDigest, undefined);
  assert.equal(byId["bound-digest"].params.digest.startsWith("sha256:a5525906d"), true);
  assert.equal(byId.revalidate.key, "preflightRevalidate");
  // Quorum N=1 with 0 recorded.
  const single = buildDecisionPreflight(gov({ required: 1, count: 0, remaining: 1 }), { choices: ["ACCEPT", "RETURN"] }, { now: NOW });
  assert.equal(single.items.find((i) => i.id === "quorum").params.required, "1");
  assert.equal(single.items.find((i) => i.id === "quorum").params.remaining, "1");
});

test("decision preflight CORRECTION→CORRECT and unknown kind makes no positive claim", () => {
  const correction = buildDecisionPreflight(
    gov({ kind: "CORRECTION", choices: ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"] }),
    { choices: ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"] },
    { now: NOW }
  );
  assert.equal(correction.positiveChoice, "CORRECT");
  assert.equal(correction.positiveLabelKey, "wbChoiceCorrect");
  assert.equal(correction.items.find((i) => i.id === "positive").key, "preflightPositive");
  const unknown = buildDecisionPreflight(
    gov({ kind: "CUSTOM", choices: ["GO", "NO_GO"] }),
    { choices: ["GO", "NO_GO"] },
    { now: NOW }
  );
  assert.equal(unknown.positiveChoice, "");
  assert.equal(unknown.positiveLabelKey, "");
  assert.equal(unknown.positiveOffered, false);
  assert.equal(unknown.items.find((i) => i.id === "positive").key, "preflightUnknownKind");
  assert.equal(unknown.items.find((i) => i.id === "positive").params.kind, "CUSTOM");
  assert.equal(positiveChoiceForKind("FINAL"), "ACCEPT");
  assert.equal(positiveChoiceForKind("correction"), "CORRECT");
  assert.equal(positiveChoiceForKind("CUSTOM"), "");
  // Positive choice known but absent from server choices → explicit note, no false claim.
  const notOffered = buildDecisionPreflight(gov({ choices: ["RETURN"] }), { choices: ["RETURN"] }, { now: NOW });
  assert.equal(notOffered.positiveOffered, false);
  assert.equal(notOffered.items.find((i) => i.id === "positive").key, "preflightPositiveNotOffered");
});

test("decision preflight recaps self/already/expired/decided/non-executable/no-choices", () => {
  const self = buildDecisionPreflight(gov({ selfApproval: true, canDecide: false, denialCode: "SELF_APPROVAL_FORBIDDEN" }), { choices: ["ACCEPT", "RETURN"] }, { now: NOW });
  assert.equal(self.eligibility, "self_blocked");
  assert.equal(self.eligibilityKey, "preflightEligibilitySelfBlocked");
  assert.equal(self.decidable, false);
  assert.ok(self.items.some((i) => i.id === "self" && i.key === "preflightSelf"));
  assert.ok(self.items.some((i) => i.id === "no-decision" && i.key === "preflightNoDecision"));
  assert.equal(self.items.some((i) => i.id === "positive"), false);
  assert.equal(self.items.some((i) => i.id === "veto"), false);
  const already = buildDecisionPreflight(gov({ actorAlreadyDecided: true, canDecide: false, count: 2, required: 2, remaining: 0 }), { choices: ["ACCEPT", "RETURN"] }, { now: NOW });
  assert.equal(already.eligibility, "already_decided");
  assert.ok(already.items.some((i) => i.id === "already"));
  const expired = buildDecisionPreflight(gov({ effectiveState: "EXPIRED", executable: false, canDecide: false }), { choices: ["ACCEPT", "RETURN"] }, { now: NOW });
  assert.equal(expired.eligibility, "expired");
  assert.ok(expired.items.some((i) => i.id === "expired"));
  assert.equal(expired.items.some((i) => i.id === "non-executable"), false);
  const decided = buildDecisionPreflight(gov({ effectiveState: "DECIDED", executable: false, canDecide: false, remaining: 0, count: 2 }), { choices: ["ACCEPT", "RETURN"] }, { now: NOW });
  assert.equal(decided.eligibility, "decided");
  assert.ok(decided.items.some((i) => i.id === "decided"));
  const notExec = buildDecisionPreflight(gov({ effectiveState: "PENDING", executable: false, canDecide: false }), { choices: ["ACCEPT", "RETURN"] }, { now: NOW });
  assert.equal(notExec.eligibility, "not_executable");
  assert.ok(notExec.items.some((i) => i.id === "non-executable"));
  const noChoices = buildDecisionPreflight(gov({ choices: [], canDecide: false }), { choices: [] }, { now: NOW });
  assert.equal(noChoices.eligibility, "no_choices");
  assert.equal(noChoices.decidable, false);
  assert.ok(noChoices.items.some((i) => i.id === "no-choices"));
  assert.ok(noChoices.items.some((i) => i.id === "no-decision"));
  for (const blocked of [self, already, expired, decided, notExec, noChoices]) {
    assert.equal(blocked.items.some((i) => i.id === "positive" || i.id === "veto"), false);
    assert.equal(blocked.items.some((i) => i.id === "no-decision"), true);
  }
  // No positive next-state / ETA strings in structured output.
  const serialized = JSON.stringify([self, already, expired, decided, notExec, noChoices]);
  assert.equal(/next phase|ETA|will become approved|auto-approve/i.test(serialized), false);
});

test("blocked preflight hides positive/veto; decidable keeps full preflight", () => {
  const eligible = buildDecisionPreflight(gov(), { choices: ["ACCEPT", "RETURN"] }, { now: NOW });
  assert.equal(eligible.decidable, true);
  assert.ok(eligible.items.some((i) => i.id === "positive"));
  assert.ok(eligible.items.some((i) => i.id === "veto"));
  assert.equal(eligible.items.some((i) => i.id === "no-decision"), false);
  // Creator/self, canDecide=false, expired, decided, non-executable, already decided, no choices.
  const blockedCases = [
    buildDecisionPreflight(gov({ selfApproval: true, canDecide: false }), { choices: ["ACCEPT"] }, { now: NOW }),
    buildDecisionPreflight(gov({ canDecide: false }), { choices: ["ACCEPT"] }, { now: NOW }),
    buildDecisionPreflight(gov({ effectiveState: "EXPIRED", executable: false, canDecide: false }), { choices: ["ACCEPT"] }, { now: NOW }),
    buildDecisionPreflight(gov({ effectiveState: "DECIDED", executable: false, canDecide: false }), { choices: ["ACCEPT"] }, { now: NOW }),
    buildDecisionPreflight(gov({ executable: false, canDecide: false }), { choices: ["ACCEPT"] }, { now: NOW }),
    buildDecisionPreflight(gov({ actorAlreadyDecided: true, canDecide: false }), { choices: ["ACCEPT"] }, { now: NOW }),
    buildDecisionPreflight(gov({ choices: [], canDecide: false }), { choices: [] }, { now: NOW }),
  ];
  for (const blocked of blockedCases) {
    assert.equal(blocked.decidable, false);
    assert.equal(blocked.items.some((i) => i.id === "positive" || i.id === "veto"), false);
    const noDecision = blocked.items.find((i) => i.id === "no-decision");
    assert.ok(noDecision);
    assert.equal(noDecision.key, "preflightNoDecision");
    assert.equal(noDecision.params.reason, "");
    // State/quorum/eligibility/digest/revalidate remain for context.
    assert.ok(blocked.items.some((i) => i.id === "state"));
    assert.ok(blocked.items.some((i) => i.id === "quorum"));
    assert.ok(blocked.items.some((i) => i.id === "eligibility"));
    assert.ok(blocked.items.some((i) => i.id === "bound-digest"));
    assert.ok(blocked.items.some((i) => i.id === "revalidate"));
  }
  // Unknown kind remains decidable (canDecide true): no positive claim line + veto.
  const unknown = buildDecisionPreflight(gov({ kind: "CUSTOM", choices: ["GO"] }), { choices: ["GO"] }, { now: NOW });
  assert.equal(unknown.decidable, true);
  assert.equal(unknown.items.find((i) => i.id === "positive").key, "preflightUnknownKind");
  assert.equal(unknown.items.some((i) => i.id === "veto"), true);
});

test("palette workbench group: 4 tab items + 9 sub-targets with data mapping", () => {
  const defs = WORKBENCH_PALETTE_SECTIONS;
  assert.equal(defs.length, 13);
  assert.equal(defs.filter((d) => d.kind === "tab").length, 4);
  assert.equal(defs.filter((d) => d.kind === "section").length, 9);
  assert.deepEqual(defs.filter((d) => d.kind === "tab").map((d) => d.target), ["overview", "approvals", "evidence", "goal"]);
  assert.deepEqual(defs.filter((d) => d.kind === "section").map((d) => d.target), [
    "consoleSopPanel", "consoleEvidencePanel", "consoleActivity", "consoleContextAudit",
    "consoleGoalRevision", "consoleControls", "consoleSteer", "consoleTakeover", "consoleHandoff",
  ]);
  // Distinct labels between tabs and sub-targets (no duplicate "Evidence & SOP").
  const tabLabels = new Set(defs.filter((d) => d.kind === "tab").map((d) => d.labelKey));
  const sectionLabels = defs.filter((d) => d.kind === "section").map((d) => d.labelKey);
  for (const label of sectionLabels) assert.equal(tabLabels.has(label), false, `sub-target reuses tab label ${label}`);
  assert.equal(new Set(sectionLabels).size, sectionLabels.length);
  const handoff = defs.find((d) => d.target === "consoleHandoff");
  assert.equal(handoff.tab, "overview");
  assert.equal(handoff.disclosure, "handoff");
  for (const def of defs) {
    assert.ok(["overview", "approvals", "evidence", "goal"].includes(def.tab), def.target);
    assert.equal(def.tab, tabForSectionTarget(def.target).tab, def.target);
    assert.ok(def.labelKey);
  }
  const model = buildPaletteModel({
    query: "takeover",
    tasks: [],
    needsRows: [],
    hasWorkspace: true,
    sectionDefs: defs.map((d) => ({ ...d, label: d.labelKey })),
  });
  const group = model.groups.find((g) => g.id === "sections");
  assert.ok(group);
  assert.ok(group.items.some((item) => item.sectionTarget === "consoleTakeover" && item.tabTarget === "goal"));
  const tabSearch = buildPaletteModel({
    query: "evidence",
    tasks: [],
    needsRows: [],
    hasWorkspace: true,
    sectionDefs: defs.map((d) => ({ ...d, label: d.labelKey })),
  });
  const tabItems = tabSearch.groups.find((g) => g.id === "sections").items;
  assert.ok(tabItems.some((item) => item.kind === "tab" && item.tabTarget === "evidence"));
  assert.ok(tabItems.some((item) => item.kind === "section" && item.sectionTarget === "consoleSopPanel"));
  // Outside a workspace there are no tab/section items.
  const noWs = buildPaletteModel({ query: "evidence", tasks: [], needsRows: [], hasWorkspace: false, sectionDefs: defs });
  assert.equal(noWs.groups.some((g) => g.id === "sections"), false);
});

test("palette model is read-only data: no fabricated tasks/needs or approval actions", () => {
  const model = buildPaletteModel({
    query: "",
    tasks: [task(1), null, "bad", { taskId: "" }],
    needsRows: [need(1), null, { taskId: "" }],
    hasWorkspace: true,
  });
  assert.equal(model.loadedCount, 1);
  assert.equal(model.loadedNeeds, 1);
  for (const item of model.items) {
    assert.ok(["action", "nav", "section", "tab", "task", "needs"].includes(item.kind));
    if (item.kind === "action") {
      assert.ok(["new-task", "refresh", "toggle-theme", "toggle-language", "open-legacy", "help"].includes(item.action));
    }
  }
  const taskItem = model.items.find((i) => i.kind === "task");
  assert.equal(taskItem.taskId, "task-1");
  assert.equal(taskItem.clientTaskId, "client-1");
  assert.ok(taskItem.subtitle.includes("task-1") && taskItem.subtitle.includes("client-1"));
  const needsItem = model.items.find((i) => i.kind === "needs");
  assert.equal(needsItem.taskId, "task-1");
  assert.equal(needsItem.approvalId, "approval-101");
  assert.equal(needsItem.approvalKind, "FINAL");
  assert.ok(needsItem.subtitle.includes("Acceptance"));
  // No "approve" action exists anywhere; needs selection only carries ids.
  assert.equal(model.items.some((item) => /approve/i.test(item.action || "")), false);
});

test("overviewQueueState: unavailable on error/no data, empty only on loaded data", () => {
  const data = { projectId: "P9", queue: [] };
  assert.equal(overviewQueueState({ overview: { data: null, error: null }, needsRows: [], loadingOverview: true }), "loading");
  assert.equal(overviewQueueState({ overview: { data: null, error: { code: "UNAVAILABLE" } }, needsRows: [], loadingOverview: false }), "unavailable");
  // No loaded overview data and no error still cannot claim a valid empty queue.
  assert.equal(overviewQueueState({ overview: { data: null, error: null }, needsRows: [], loadingOverview: false }), "unavailable");
  assert.equal(overviewQueueState({ overview: null, needsRows: [], loadingOverview: false }), "unavailable");
  // Error with a previously loaded snapshot keeps showing rows (stale) rather than unavailable.
  assert.equal(overviewQueueState({ overview: { data, error: { code: "UNAVAILABLE" } }, needsRows: [], loadingOverview: false }), "empty");
  assert.equal(overviewQueueState({ overview: { data, error: null }, needsRows: [], loadingOverview: false }), "empty");
  // Refresh in flight with a loaded snapshot keeps the loaded/empty state.
  assert.equal(overviewQueueState({ overview: { data, error: null }, needsRows: [], loadingOverview: true }), "empty");
  assert.equal(overviewQueueState({ overview: { data, error: null }, needsRows: [{ taskId: "task-1" }], loadingOverview: false }), "rows");
  assert.equal(overviewQueueState({ overview: { data: null, error: { code: "UNAVAILABLE" } }, needsRows: [{ taskId: "task-1" }], loadingOverview: false }), "rows");
  assert.equal(overviewQueueState(), "unavailable");
});

test("section/shortcut/preflight constants are stable for static guards", () => {
  assert.equal(PALETTE_MAX_RESULTS, 31);
  assert.equal(PALETTE_MAX_TASKS, 12);
  assert.equal(PALETTE_MAX_NEEDS, 8);
  assert.equal(SHORTCUT_SEQUENCE_TIMEOUT_MS, 1200);
  assert.equal(WORKBENCH_SECTIONS.length, 11);
  assert.equal(WORKBENCH_TABS.length, 4);
  assert.equal(PALETTE_MAX_SECTIONS, 13);
  // buildDecisionPreflight tolerates null governance without fabricating claims.
  assert.equal(buildDecisionPreflight(null, null, { now: NOW }), null);
  assert.equal(buildDecisionPreflight(undefined, {}, { now: NOW }), null);
  // Unknown raw state falls back safely.
  const pre = buildDecisionPreflight(gov({ effectiveState: "", state: "" }), { choices: ["ACCEPT"] }, { now: NOW });
  assert.equal(pre.effectiveState, "UNKNOWN");
  assert.equal(pre.rawState, "UNKNOWN");
  assert.equal(pre.positiveChoice, "ACCEPT");
});

if (failures) {
  process.stderr.write(`${failures} Stage 4 control behaviour check(s) failed\n`);
  process.exitCode = 1;
} else {
  process.stdout.write(`${tests.length} Stage 4 control behaviour checks passed\n`);
}
