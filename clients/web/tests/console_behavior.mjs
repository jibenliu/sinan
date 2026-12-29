/*
 * Console Stage 1A pure-module checks (Node, no DOM/browser dependencies).
 * Covers i18n, theme, formatting/grouping/title fallback, prefs storage rules
 * and the bounded task-title detail cache.
 */

import assert from "node:assert/strict";
import {
  STRINGS,
  createTranslator,
  groupLabelFor,
  localeFromQuery,
  normalizeLocale,
  phaseLabelFor,
  resolveLocale,
} from "../console/core/i18n.js";
import {
  applyThemeToDocument,
  detectSystemTheme,
  effectiveTheme,
  nextThemePreference,
  normalizeTheme,
  resolveThemePreference,
  systemTheme,
  themeFromQuery,
} from "../console/core/theme.js";
import {
  buildNeedsYou,
  cleanText,
  deriveTaskTitle,
  formatTime,
  groupTasks,
  issueOriginOf,
  makerCheckerBadgeText,
  needsYouTaskIds,
  pendingBadgeText,
  quorumText,
  remainingText,
  safeDeepLinkId,
  timeLabel,
} from "../console/core/format.js";
import * as prefs from "../console/core/prefs.js";
import {
  createDetailCache,
  detailKey,
  titleForTask,
} from "../console/core/tasks.js";

const tests = [];
function test(name, fn) {
  tests.push({ name, fn });
}

class FakeStorage {
  constructor() {
    this.map = new Map();
    this.failSet = false;
  }
  get length() {
    return this.map.size;
  }
  key(index) {
    return [...this.map.keys()][index] ?? null;
  }
  getItem(key) {
    return this.map.has(key) ? this.map.get(key) : null;
  }
  setItem(key, value) {
    if (this.failSet) throw new Error("quota exceeded");
    this.map.set(String(key), String(value));
  }
  removeItem(key) {
    this.map.delete(String(key));
  }
  clear() {
    this.map.clear();
  }
}

function withStorage(storage, fn) {
  const previous = globalThis.localStorage;
  globalThis.localStorage = storage;
  try {
    return fn();
  } finally {
    if (previous === undefined) delete globalThis.localStorage;
    else globalThis.localStorage = previous;
  }
}

test("i18n dictionaries cover every new UI key in zh and en", () => {
  const enKeys = Object.keys(STRINGS.en).filter((key) => key !== "phaseLabels" && key !== "groupLabels");
  for (const key of enKeys) {
    assert.equal(typeof STRINGS.zh[key], "string", `zh missing ${key}`);
    assert.ok(STRINGS.en[key].length > 0, `en empty ${key}`);
    assert.ok(STRINGS.zh[key].length > 0, `zh empty ${key}`);
  }
  const enPhases = Object.keys(STRINGS.en.phaseLabels);
  assert.deepEqual(Object.keys(STRINGS.zh.phaseLabels).sort(), enPhases.slice().sort());
  for (const phase of enPhases) {
    assert.ok(STRINGS.zh.phaseLabels[phase], `zh phase ${phase}`);
  }
  assert.equal(phaseLabelFor("zh", "WAITING_DECISION"), "等待决定");
  assert.equal(phaseLabelFor("en", "DONE"), "Done");
  assert.equal(phaseLabelFor("en", "UNKNOWN_PHASE"), "UNKNOWN_PHASE");
  assert.equal(groupLabelFor("zh", "needs"), "待你处理");
  assert.equal(groupLabelFor("en", "progress"), "In progress");
});

test("i18n locale resolution and interpolation", () => {
  assert.equal(normalizeLocale("zh-CN"), "zh");
  assert.equal(normalizeLocale("en_US"), "en");
  assert.equal(normalizeLocale("fr"), "");
  assert.equal(resolveLocale({ browser: "zh-CN" }), "zh");
  assert.equal(resolveLocale({ browser: "en-US" }), "en");
  assert.equal(resolveLocale({ query: "en", stored: "zh", browser: "zh-CN" }), "en");
  assert.equal(resolveLocale({ stored: "zh", browser: "en-US" }), "zh");
  assert.equal(resolveLocale({}), "en");
  assert.equal(localeFromQuery("?lang=zh"), "zh");
  assert.equal(localeFromQuery("?lang=fr"), "");
  const t = createTranslator("en");
  assert.equal(t("pendingIndicator", { count: 3 }), "Needs you: 3");
  assert.equal(t("badgeIssue", { number: 7 }), "GitHub #7");
  assert.equal(t("missingKey"), "missingKey");
  const zh = createTranslator("zh");
  assert.equal(zh("pendingIndicator", { count: 2 }), "待你处理：2");
  assert.equal(zh("openIssueAria", { repo: "octo/demo", number: 7 }), "打开 GitHub 议题 octo/demo#7");
});

test("theme preference resolution, system fallback and overrides", () => {
  assert.equal(normalizeTheme("DARK"), "dark");
  assert.equal(normalizeTheme("blue"), "");
  assert.equal(resolveThemePreference({ query: "dark", stored: "light" }), "dark");
  assert.equal(resolveThemePreference({ stored: "light" }), "light");
  assert.equal(resolveThemePreference({}), "system");
  assert.equal(resolveThemePreference({ query: "bad", stored: "dark" }), "dark");
  assert.equal(systemTheme("dark"), "dark");
  assert.equal(systemTheme("system"), "light");
  assert.equal(effectiveTheme("system", "dark"), "dark");
  assert.equal(effectiveTheme("light", "dark"), "light");
  assert.equal(effectiveTheme("dark", "light"), "dark");
  assert.equal(nextThemePreference("system"), "light");
  assert.equal(nextThemePreference("light"), "dark");
  assert.equal(nextThemePreference("dark"), "system");
  assert.equal(themeFromQuery("?theme=dark"), "dark");
  assert.equal(themeFromQuery("?theme=neon"), "");
  const root = { dataset: {}, style: {} };
  const previousDocument = globalThis.document;
  globalThis.document = { documentElement: root };
  try {
    assert.equal(applyThemeToDocument("system", "dark"), "dark");
    assert.equal(root.dataset.theme, "dark");
    assert.equal(root.dataset.themePreference, "system");
    assert.equal(root.style.colorScheme, "dark");
    assert.equal(applyThemeToDocument("light", "dark"), "light");
    assert.equal(root.dataset.theme, "light");
    const previousMatch = globalThis.matchMedia;
    globalThis.matchMedia = () => ({ matches: true });
    try {
      assert.equal(detectSystemTheme(), "dark");
    } finally {
      if (previousMatch === undefined) delete globalThis.matchMedia;
      else globalThis.matchMedia = previousMatch;
    }
  } finally {
    if (previousDocument === undefined) delete globalThis.document;
    else globalThis.document = previousDocument;
  }
});

test("safe text, first line, time and safe deep-link ids", () => {
  assert.equal(cleanText("  a\n\tb  ", 40), "a b");
  assert.equal(cleanText("x".repeat(10), 5), "xxxx…");
  assert.equal(cleanText("<script>alert(1)</script>", 100), "<script>alert(1)</script>");
  assert.equal(cleanText("  \u0000  ", 10), "");
  assert.equal(safeDeepLinkId("task-1"), "task-1");
  assert.equal(safeDeepLinkId("../task"), "");
  assert.equal(safeDeepLinkId("<script>"), "");
  assert.equal(safeDeepLinkId("P10", { project: true }), "P10");
  assert.equal(safeDeepLinkId("P 10", { project: true }), "");
  assert.equal(formatTime("2026-12-24T13:30:00Z"), "2026-12-24 13:30 UTC");
  assert.equal(formatTime(""), "");
  assert.equal(formatTime("not-a-date"), "not-a-date");
  const t = createTranslator("en");
  assert.equal(
    timeLabel({ updatedAt: "2026-12-24T13:30:00Z" }, t),
    "Updated 2026-12-24 13:30 UTC"
  );
  assert.equal(
    timeLabel({ createdAt: "2026-12-24T13:30:00Z" }, t),
    "Created 2026-12-24 13:30 UTC"
  );
  // A queue item has only createdAt: label it Created, never "Updated".
  assert.equal(
    timeLabel({ updatedAt: "", createdAt: "2026-12-24T13:30:00Z" }, t),
    "Created 2026-12-24 13:30 UTC"
  );
  assert.equal(timeLabel({}, t), "time unknown");
});

test("issue origin links are allowlisted to the constructed GitHub URL", () => {
  const good = issueOriginOf({
    provider: "github",
    repo: "octo/demo",
    issueNumber: 7,
    issueUrl: "https://github.com/octo/demo/issues/7",
    title: "Fix <b>login</b>",
    author: "alice",
  });
  assert.equal(good.linkable, true);
  assert.equal(good.url, "https://github.com/octo/demo/issues/7");
  assert.equal(good.title, "Fix <b>login</b>");
  const rawGood = {
    provider: "github",
    repo: "octo/demo",
    issueNumber: 7,
    issueUrl: "https://github.com/octo/demo/issues/7",
    title: "Fix <b>login</b>",
    author: "alice",
  };
  for (const bad of [
    { ...rawGood, issueUrl: "javascript:alert(1)" },
    { ...rawGood, issueUrl: "https://evil.example/octo/demo/issues/7" },
    { ...rawGood, issueUrl: "http://github.com/octo/demo/issues/7" },
    { ...rawGood, issueUrl: "https://github.com/octo/demo/issues/7?x=1" },
    { ...rawGood, issueNumber: 8 },
    { ...rawGood, repo: "../evil", issueUrl: "https://github.com/evil/../x/issues/7" },
    { ...rawGood, issueNumber: "7" },
  ]) {
    const origin = issueOriginOf(bad);
    assert.equal(origin.linkable, false, JSON.stringify(bad));
    assert.equal(origin.url, "");
  }
  assert.equal(issueOriginOf({ provider: "gitlab", repo: "a/b", issueNumber: 1 }), null);
  assert.equal(issueOriginOf(null), null);
});

test("title fallback priority: issue title -> detail instruction -> cache -> id", () => {
  const task = {
    taskId: "task-1",
    clientTaskId: "ui-task-1",
    rev: "5",
    issueOrigin: {
      provider: "github",
      repo: "octo/demo",
      issueNumber: 7,
      issueUrl: "https://github.com/octo/demo/issues/7",
      title: "Issue title",
    },
  };
  assert.equal(deriveTaskTitle(task).source, "issue");
  assert.equal(deriveTaskTitle(task).title, "Issue title");
  const noIssue = { ...task, issueOrigin: null };
  const detail = { taskId: "task-1", rev: "5", goal: { instructionRef: "First line\nsecond line" } };
  const fromDetail = deriveTaskTitle(noIssue, { detail });
  assert.equal(fromDetail.source, "detail");
  assert.equal(fromDetail.title, "First line");
  const fromCache = deriveTaskTitle(noIssue, { cachedTitle: "Cached title" });
  assert.equal(fromCache.source, "cache");
  assert.equal(fromCache.title, "Cached title");
  const fallback = deriveTaskTitle(noIssue);
  assert.equal(fallback.source, "id");
  assert.equal(fallback.title, "ui-task-1");
  assert.equal(deriveTaskTitle({ taskId: "task-9" }).title, "task-9");
  assert.equal(deriveTaskTitle({}).title, "");
});

test("task grouping: terminal, needs-you and in-progress", () => {
  const tasks = [
    { taskId: "t1", phase: "WAITING_DECISION", pendingApprovalExecutable: true, pendingApprovalCount: 1, pendingApprovalKinds: ["CORRECTION"] },
    { taskId: "t2", phase: "RUNNING" },
    { taskId: "t3", phase: "DONE" },
    { taskId: "t4", phase: "CANCELLED" },
    { taskId: "t5", phase: "FAILED" },
    { taskId: "t6", phase: "WAITING_DECISION", pendingApprovalExecutable: false, pendingApprovalCount: 1 },
    { taskId: "t7", phase: "HOLDING" },
  ];
  const groups = groupTasks(tasks);
  assert.deepEqual(groups.needs.map((task) => task.taskId), ["t1"]);
  assert.deepEqual(groups.progress.map((task) => task.taskId), ["t2", "t6", "t7"]);
  assert.deepEqual(groups.done.map((task) => task.taskId), ["t3", "t4", "t5"]);
  const withIds = groupTasks(tasks, { needsYouTaskIds: new Set(["t6"]) });
  assert.deepEqual(withIds.needs.map((task) => task.taskId), ["t1", "t6"]);
  const t = createTranslator("en");
  assert.equal(pendingBadgeText(tasks[0], t), "Review changes");
  assert.equal(pendingBadgeText({ pendingApprovalCount: 1, pendingApprovalKinds: ["FINAL"] }, t), "Review result");
  assert.equal(pendingBadgeText({ pendingApprovalCount: 1, pendingApprovalKinds: ["CUSTOM"] }, t), "1 pending");
  const zh = createTranslator("zh");
  assert.equal(pendingBadgeText(tasks[0], zh), "待确认改动");
  assert.equal(makerCheckerBadgeText({ makerCheckerRequired: true, requiredApprovals: 2 }, zh), "需另 2 人确认");
  assert.equal(pendingBadgeText({ pendingApprovalCount: 2, pendingApprovalKinds: ["FINAL"] }, t), "2 pending");
  assert.equal(pendingBadgeText({ pendingApprovalCount: 0 }, t), "");
  assert.equal(makerCheckerBadgeText({ makerCheckerRequired: true, requiredApprovals: 1 }, t), "Independent review");
  assert.equal(makerCheckerBadgeText({ approvalPolicy: { makerChecker: true, requiredApprovals: 2 } }, t), "2 independent reviewers");
  assert.equal(makerCheckerBadgeText({}, t), "");
});

test("Needs you derives only actionable, unexpired queue rows", () => {
  const t = createTranslator("en");
  const overview = {
    generatedAt: "2026-12-24T14:00:00Z",
    queue: [
      { taskId: "task-1", approvalId: "approval-1", state: "PENDING", remainingSeconds: 100, expiresAt: "2026-12-24T14:10:00Z", kind: "CORRECTION", requiredApprovals: 2, decisionCount: 1 },
      { taskId: "task-2", approvalId: "approval-2", state: "PENDING", remainingSeconds: 0, expiresAt: "2026-12-24T14:10:00Z" },
      { taskId: "task-3", approvalId: "approval-3", state: "DECIDED", remainingSeconds: 100 },
      { taskId: "bad/../id", approvalId: "approval-4", state: "PENDING", remainingSeconds: 100 },
      { taskId: "task-5", approvalId: "approval-5", state: "PENDING", remainingSeconds: 100, expiresAt: "2026-12-24T13:59:59Z" },
      { taskId: "task-6", approvalId: "approval-6", state: "PENDING", remainingSeconds: 100, expiresAt: "2026-12-24T14:10:00Z" },
      { taskId: "task-1", approvalId: "approval-1", state: "PENDING", remainingSeconds: 100, expiresAt: "2026-12-24T14:10:00Z" },
    ],
  };
  const tasks = [
    { taskId: "task-1", pendingApprovalIds: ["approval-1"], pendingApprovalExecutable: true },
    { taskId: "task-6", pendingApprovalIds: ["approval-6"], pendingApprovalExecutable: false },
  ];
  const rows = buildNeedsYou(overview, tasks, { generatedAt: overview.generatedAt });
  assert.deepEqual(rows.map((row) => row.approvalId), ["approval-1"]);
  assert.equal(rows[0].task.taskId, "task-1");
  assert.deepEqual([...needsYouTaskIds(rows)], ["task-1"]);
  assert.equal(quorumText(rows[0], t), "approvals 1/2");
  assert.equal(quorumText({ requiredApprovals: 1, decisionCount: 0 }, t), "");
  assert.equal(remainingText({ remainingSeconds: 100 }, t), "Expires in ~2 min");
  assert.equal(remainingText({ remainingSeconds: 59 }, t), "Expires in <1 min");
  assert.equal(remainingText({ remainingSeconds: 7200 }, t), "Expires in ~2 h");
  assert.equal(remainingText({ remainingSeconds: 0 }, t), "expired");
  assert.equal(remainingText({}, t), "");
  assert.deepEqual(buildNeedsYou(null, null), []);
});

test("prefs: versioned, actor+project scoped, allowlisted values only", () => {
  const storage = new FakeStorage();
  withStorage(storage, () => {
    assert.equal(prefs.storageAvailable(), true);
    assert.equal(prefs.hasStoredPrefs(), false);
    assert.equal(prefs.setPref("actor:U7", "P9", "locale", "zh").ok, true);
    assert.equal(prefs.setPref("actor:U7", "P9", "theme", "dark").ok, true);
    assert.equal(prefs.setPref("actor:U7", "P9", "autoRefresh", false).ok, true);
    assert.equal(prefs.setPref("actor:U7", "P9", "approverQueue", true).ok, true);
    assert.equal(prefs.setPref("actor:U7", "P9", "draft", { requirement: "Fix login", step: 2 }).ok, true);
    assert.equal(prefs.getPref("actor:U7", "P9", "locale"), "zh");
    assert.equal(prefs.getPref("actor:U7", "P9", "theme"), "dark");
    assert.equal(prefs.getPref("actor:U7", "P9", "autoRefresh"), false);
    assert.equal(prefs.getPref("actor:U7", "P9", "approverQueue"), true);
    assert.deepEqual(prefs.getDraft("actor:U7", "P9"), { requirement: "Fix login", step: 2 });
    assert.equal(prefs.hasStoredPrefs(), true);
    // Scope isolation by actor and project.
    assert.equal(prefs.getPref("actor:U8", "P9", "locale"), null);
    assert.equal(prefs.getPref("actor:U7", "P10", "locale"), null);
    prefs.setPref("actor:U7", "P10", "locale", "en");
    assert.equal(prefs.getPref("actor:U7", "P9", "locale"), "zh");
    assert.equal(prefs.getPref("actor:U7", "P10", "locale"), "en");
    // Every key is versioned under ac.ui.v1.
    for (const key of storage.map.keys()) {
      assert.ok(key.startsWith("ac.ui.v1."), `unversioned key ${key}`);
    }
    // Invalid values and keys are rejected, never written.
    const before = storage.map.size;
    for (const [name, value] of [
      ["token", "secret"],
      ["claims", ["P9"]],
      ["task", { taskId: "task-1" }],
      ["approval", { approvalId: "approval-1" }],
      ["evidence", []],
      ["boundFacts", {}],
      ["preview", {}],
      ["manifest", {}],
      ["locale", "fr"],
      ["theme", "neon"],
      ["autoRefresh", "yes"],
      ["defaultProject", "../bad"],
      ["draft", { task: { taskId: "task-1" } }],
      ["draft", "not-an-object"],
      ["draft", { requirement: "x".repeat(40000) }],
    ]) {
      const result = prefs.setPref("actor:U7", "P9", name, value);
      assert.equal(result.ok, false, `${name} should be rejected`);
    }
    assert.equal(prefs.setPref("actor:U7", "P9", "draft", { nested: { previewText: "x" } }).ok, false);
    assert.equal(storage.map.size, before);
    // Safe Goal extension fields (e.g. evidenceRefs) are allowed in drafts;
    // secrets and server-data/preview/manifest payloads stay forbidden at any
    // depth, including inside goal/clause extension fields.
    const extensionDraft = {
      requirement: "Update page",
      step: 2,
      goal: {
        instructionRef: "Update page",
        allow: [
          {
            clauseId: "C-ALLOW-1",
            sourceRef: "requirement#chars:0-10",
            subject: "DEVELOPMENT",
            polarity: "ALLOW",
            objectRef: "path:web/index.html",
            action: "write",
            evidenceRefs: ["EV-1"],
            xNote: { keep: true },
          },
        ],
        deny: [],
        acceptanceRefs: ["AC01"],
        sourceRefs: [{ ref: "requirement", locator: "chars:0-10" }],
        evidenceRefs: ["EV-2"],
        xGoalExtension: "kept",
      },
    };
    assert.equal(prefs.setPref("actor:U7", "P9", "draft", extensionDraft).ok, true);
    assert.deepEqual(prefs.getDraft("actor:U7", "P9"), extensionDraft);
    for (const badDraft of [
      { requirement: "x", goal: { preview: { id: "p" } } },
      { requirement: "x", goal: { manifest: {} } },
      { requirement: "x", goal: { boundFacts: { secret: true } } },
      { requirement: "x", goal: { accessToken: "tok" } },
      { requirement: "x", goal: { allow: [{ clauseId: "c", evidence: [{ id: "ev" }] }] } },
      { requirement: "x", goal: { approvals: [] } },
      { requirement: "x", goal: { taskId: "task-1" } },
      { requirement: "x", task: { taskId: "task-1" } },
    ]) {
      assert.equal(
        prefs.setPref("actor:U7", "P9", "draft", badDraft).ok,
        false,
        `forbidden draft should be rejected: ${JSON.stringify(badDraft)}`
      );
    }
    // Corrupted JSON is ignored safely.
    storage.map.set(prefs.prefKey("actor:U7", "P9", "locale"), "{not json");
    assert.equal(prefs.getPref("actor:U7", "P9", "locale"), null);
    // Quota/write errors are caught.
    storage.failSet = true;
    assert.equal(prefs.setPref("actor:U7", "P9", "locale", "en").reason, "storage-write-failed");
    storage.failSet = false;
    // Actor-scoped default project and cleanup.
    assert.equal(prefs.setActorPref("actor:U7", "defaultProject", "P10").ok, true);
    assert.equal(prefs.getActorPref("actor:U7", "defaultProject"), "P10");
    assert.equal(prefs.getActorPref("actor:U8", "defaultProject"), null);
    assert.equal(prefs.setActorPref("actor:U7", "token", "x").ok, false);
    const cleared = prefs.clearScope("actor:U7", "P9");
    assert.equal(cleared.ok, true);
    assert.equal(prefs.getPref("actor:U7", "P9", "locale"), null);
    assert.equal(prefs.getPref("actor:U7", "P10", "locale"), "en");
    const all = prefs.clearAll();
    assert.equal(all.ok, true);
    assert.equal(storage.map.size, 0);
    assert.equal(prefs.hasStoredPrefs(), false);
  });
  // Storage unavailable / throwing access is handled without exceptions.
  withStorage(undefined, () => {
    assert.equal(prefs.storageAvailable(), false);
    assert.equal(prefs.getPref("actor:U7", "P9", "locale"), null);
    assert.equal(prefs.setPref("actor:U7", "P9", "locale", "en").ok, false);
    assert.equal(prefs.clearAll().ok, false);
  });
  const hostile = {
    get length() {
      throw new Error("blocked");
    },
    key() {
      throw new Error("blocked");
    },
    getItem() {
      throw new Error("blocked");
    },
    setItem() {
      throw new Error("blocked");
    },
    removeItem() {
      throw new Error("blocked");
    },
  };
  withStorage(hostile, () => {
    assert.equal(prefs.getPref("actor:U7", "P9", "locale"), null);
    assert.equal(prefs.setPref("actor:U7", "P9", "locale", "en").ok, false);
    assert.equal(prefs.clearAll().ok, false);
  });
});

test("detail cache: bounded concurrency, rev keys, failures and visibility", async () => {
  let active = 0;
  let maxActive = 0;
  const calls = [];
  const revs = new Map([
    ["t1", "1"],
    ["t2", "1"],
    ["t3", "1"],
    ["t4", "1"],
    ["t5", "1"],
    ["t6", "1"],
  ]);
  const loader = async (taskId) => {
    active += 1;
    maxActive = Math.max(maxActive, active);
    calls.push(taskId);
    await new Promise((resolve) => setTimeout(resolve, 2));
    active -= 1;
    if (taskId === "t3") throw new Error("detail unavailable");
    return {
      taskId,
      rev: revs.get(taskId),
      goal: { instructionRef: `${taskId} instruction\nsecond line` },
    };
  };
  const cache = createDetailCache({ loader, limit: 8, concurrency: 2 });
  const tasks = ["t1", "t2", "t3", "t4", "t5"].map((taskId) => ({
    taskId,
    rev: "1",
    clientTaskId: `client-${taskId}`,
  }));
  const results = await cache.ensure(tasks);
  assert.equal(results.length, 5);
  assert.equal(maxActive, 2);
  assert.equal(calls.length, 5);
  assert.equal(cache.peek("t1", "1").title, "t1 instruction");
  assert.equal(cache.peek("t5", "1").title, "t5 instruction");
  assert.equal(cache.peek("t3", "1").ok, false);
  assert.equal(cache.size(), 5);
  // Second ensure does not refetch anything (including cached failures).
  const second = await cache.ensure(tasks);
  assert.equal(second.length, 0);
  assert.equal(calls.length, 5);
  // Rev change fetches a new detail entry and titleForTask picks the cache.
  revs.set("t2", "2");
  const changed = { taskId: "t2", rev: "2", clientTaskId: "client-t2" };
  await cache.ensure([changed]);
  assert.equal(calls.filter((id) => id === "t2").length, 2);
  assert.equal(titleForTask(changed, { cache }).title, "t2 instruction");
  assert.equal(cache.has("t2", "1"), true);
  assert.equal(cache.has("t2", "2"), true);
  // Bounded cache evicts oldest entries once over its limit.
  const smallCache = createDetailCache({
    loader: async (id) => ({ taskId: id, rev: "1", goal: { instructionRef: `${id} title` } }),
    limit: 2,
    concurrency: 2,
  });
  await smallCache.ensure([
    { taskId: "a", rev: "1" },
    { taskId: "b", rev: "1" },
    { taskId: "c", rev: "1" },
  ]);
  assert.equal(smallCache.size(), 2);
  assert.equal(smallCache.peek("a", "1"), null);
  assert.equal(smallCache.peek("c", "1").title, "c title");
  // Hidden tabs never fetch; known detail skips a fetch; issue titles skip.
  const hiddenCalls = [];
  const hidden = createDetailCache({ loader: async (id) => { hiddenCalls.push(id); return { taskId: id, rev: "1", goal: { instructionRef: "x" } }; } });
  await hidden.ensure([{ taskId: "never", rev: "1" }], { hidden: true });
  assert.deepEqual(hiddenCalls, []);
  await hidden.ensure([{ taskId: "issue", rev: "1", issueOrigin: { provider: "github", repo: "octo/demo", issueNumber: 7, issueUrl: "https://github.com/octo/demo/issues/7", title: "Issue" } }]);
  assert.deepEqual(hiddenCalls, []);
  const known = { taskId: "known", rev: "1", goal: { instructionRef: "Known detail" } };
  await hidden.ensure([{ taskId: "known", rev: "1" }], { knownDetail: known });
  assert.deepEqual(hiddenCalls, []);
  const detailTitle = titleForTask({ taskId: "known", rev: "1", clientTaskId: "c" }, { knownDetail: known, cache: hidden });
  assert.equal(detailTitle.source, "detail");
  assert.equal(detailTitle.title, "Known detail");
  assert.equal(detailKey("t1", "1"), "t1@1");
  assert.throws(() => createDetailCache({}), /loader/);
  assert.throws(() => createDetailCache({ loader, limit: 0 }), /limit/);
  assert.throws(() => createDetailCache({ loader, concurrency: 0 }), /concurrency/);
});

let failures = 0;
for (const { name, fn } of tests) {
  try {
    await fn();
    process.stdout.write(`ok - ${name}\n`);
  } catch (error) {
    failures += 1;
    process.stderr.write(`not ok - ${name}\n${error.stack || error}\n`);
  }
}
if (failures) {
  process.stderr.write(`${failures} console behaviour check(s) failed\n`);
  process.exitCode = 1;
} else {
  process.stdout.write(`${tests.length} console behaviour checks passed\n`);
}
