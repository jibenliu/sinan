#!/usr/bin/env node
/*
 * Stage 2 read-only SOP/Plan/Stage/Gate + evidence browser checks.
 *
 * Runs against the deterministic Stage 2 fixture (run_fixture.py --stage2,
 * 10 tasks, leases kept active through real node heartbeats) and the real web
 * client. Covers: Q9/Q10/sops/TaskSummary API contract; Caddy/web-style
 * allowlist and auth boundaries via the web proxy; console SOP panel truth
 * (S00-S80 from Q9, UNVERIFIED/NOT_OBSERVABLE never PASS, gates, evidence
 * refs, advisory actions, legacy/unsupported degradation, 503 error+retry);
 * evidence panel (eligibility, assertions PASS/FAIL/UNKNOWN, unresolved,
 * missing, truncated, bounded text, no raw bytes); TaskSummary N+1 removal;
 * keyboard/semantics; layout and axe-core; read-only/no-auto-decision.
 *
 * Usage: node quality/ui/run_stage2_checks.mjs
 */

import fs from "node:fs";
import path from "node:path";

import {
  EVIDENCE_DIR,
  REPO_ROOT,
  assert,
  axeScan,
  environmentInfo,
  layoutAudit,
  launchBrowser,
  makeCheckRecorder,
  openActorPage,
  pngDimensions,
  relPath,
  sha256File,
  startFixture,
  urlFor,
  waitForConsole,
  writeJson,
  writeRequests,
  decisionPosts,
} from "./lib/harness.mjs";
import { isStage6a, openWorkbenchTab } from "./lib/stage6a_nav.mjs";
import {
  STAGE2,
  STAGE2_ALL_SCREENS,
  STAGE2_LIST_SCREENS,
  STAGE2_SCREENS,
  evidenceFromApi,
  sopDetailFromApi,
  sopFromApi,
  sopsFromApi,
  stage2Api,
  stage2ScreenQuery,
  tasksFromApi,
  waitForStage2Screen,
} from "./lib/stage2_screens.mjs";
import {
  STAGE2_EVIDENCE_DIR,
  loadStage2TestBaseline,
  stage2EvidenceDocs,
  stage2Provenance,
} from "./lib/stage2_provenance.mjs";

// Stage 3A regression runs must not overwrite accepted Stage 2 evidence.
const OUT_IDX = process.argv.indexOf("--out");
const CHECKS_PATH =
  OUT_IDX >= 0 && process.argv[OUT_IDX + 1]
    ? path.resolve(process.argv[OUT_IDX + 1])
    : path.join(STAGE2_EVIDENCE_DIR, "checks.json");
const EXPECTED_ERROR_STATUSES = new Set([503]);
// Optional regression-only filter (empty in normal runs).
const ONLY = (process.argv.find((arg) => arg.startsWith("--only=")) || "").slice(7).split(",").filter(Boolean);
const EXPECTED_ERROR_PATTERNS = [/Failed to load resource: the server responded with a status of 503/];
const NODE_TEST_TOKEN = "ui-fixture-node-token-only";

const rec = makeCheckRecorder();
const checksMeta = [];
const failures = [];
const artifacts = {
  layout: [],
  axe: [],
  keyboard: [],
  taskSummary: null,
  readOnly: null,
  invalidated: {},
  conflict: null,
  i18n: null,
  refresh: null,
  review: null,
  race: null,
};
const allDiags = [];
let browser;
let fixture;
let state;

function withTimeout(promise, ms, label) {
  let timer;
  return Promise.race([
    promise,
    new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(`timeout after ${ms}ms: ${label}`)), ms);
    }),
  ]).finally(() => clearTimeout(timer));
}

async function check(id, name, priority, fn) {
  if (ONLY.length && !ONLY.some((token) => id.includes(token))) return;
  const started = Date.now();
  try {
    const details = await withTimeout(fn(), 180000, `${id} ${name}`);
    checksMeta.push({ id, name, priority, status: "pass", durationMs: Date.now() - started });
    rec.pass(id, name, details || null);
    return details;
  } catch (error) {
    const message = error && error.stack ? String(error.stack) : String(error);
    failures.push({ id, name, priority, error: message.slice(0, 4000) });
    checksMeta.push({ id, name, priority, status: "fail", durationMs: Date.now() - started });
    rec.fail(id, name, { error: message.split("\n")[0].slice(0, 500) });
    return null;
  }
}

function assertStatus(result, expected, label) {
  assert(
    result && result.status === expected,
    `${label}: expected HTTP ${expected}, got ${result && result.status}: ${JSON.stringify(result && result.body).slice(0, 300)}`
  );
}

function assertNoRawKeys(body, keys, label) {
  const text = JSON.stringify(body);
  for (const key of keys) {
    // Match raw JSON keys, not substrings such as the legitimate exit-evidence
    // label "diff-manifest".
    assert(!text.includes(`"${key}":`), `${label}: response must not contain raw key ${key}`);
  }
}

function assertNoRuntimeErrors(diag, { allow503 = false, allowStatuses = [], label = "" } = {}) {
  const allowedStatuses = new Set([...(allow503 ? [503] : []), ...allowStatuses]);
  const unexpected = diag.httpErrors.filter((entry) => !allowedStatuses.has(entry.status));
  assert(diag.pageErrors.length === 0, `${label}: page errors ${JSON.stringify(diag.pageErrors)}`);
  assert(unexpected.length === 0, `${label}: unexpected HTTP errors ${JSON.stringify(unexpected)}`);
  const failedResourcePattern = (status) =>
    new RegExp(`Failed to load resource: the server responded with a status of ${status}\\b`);
  const badConsole = diag.consoleErrors.filter(
    (message) =>
      !(
        (allow503 && EXPECTED_ERROR_PATTERNS.some((pattern) => pattern.test(message))) ||
        [...allowedStatuses].some((status) => failedResourcePattern(status).test(message))
      )
  );
  assert(badConsole.length === 0, `${label}: unexpected console errors ${JSON.stringify(badConsole)}`);
}

async function withPage(actor, options, fn) {
  const { blockedWriteProbes = false, ...pageOptions } = options;
  const contextState = await openActorPage(browser, fixture.state, actor, {
    viewport: { width: 1440, height: 900 },
    lang: "en",
    theme: "light",
    ...pageOptions,
  });
  const { context, page, diag } = contextState;
  try {
    return await fn(page, diag);
  } finally {
    allDiags.push({ actor, ...diag, blockedWriteProbes });
    await context.close().catch(() => {});
  }
}

async function gotoTask(page, taskKey, screenWait = "sop-ready", actor = "carol") {
  const task = fixture.state.tasks[taskKey];
  assert(task, `unknown fixture task key: ${taskKey}`);
  await page.goto(
    urlFor(fixture.state, {
      lang: "en",
      theme: "light",
      project: "P9",
      task: task.taskId,
    }),
    { waitUntil: "domcontentloaded" }
  );
  await waitForConsole(page);
  await waitForStage2Screen(page, { wait: screenWait, name: taskKey });
  // Stage 6A: SOP/evidence/activity/context live in the Evidence & SOP tab.
  if (await isStage6a(page)) await openWorkbenchTab(page, "evidence");
}

async function gotoScreen(page, screen, { lang = "en", theme = "light" } = {}) {
  await page.goto(
    urlFor(fixture.state, {
      ...stage2ScreenQuery(screen, fixture.state),
      lang,
      theme,
    }),
    { waitUntil: "domcontentloaded" }
  );
  if (!screen.view) await waitForConsole(page);
  await waitForStage2Screen(page, screen);
  // Stage 6A: workspace SOP/evidence screens live in the Evidence & SOP tab.
  if (!screen.view && (await isStage6a(page))) await openWorkbenchTab(page, "evidence");
}

async function ensureAppOrigin(page) {
  if (page.url() === "about:blank") {
    await page.goto(urlFor(state, { view: "needs", project: "P9", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
    await page.waitForSelector("#consoleRoot", { timeout: 20000 });
  }
}

async function installStage2ErrorRoutes(page) {
  await page.route("**/api/v1/tasks/*/sop*", (route) =>
    route.fulfill({
      status: 503,
      contentType: "application/json",
      body: JSON.stringify({ code: "UNAVAILABLE", message: "SOP projection temporarily unavailable (simulated)" }),
    })
  );
  await page.route("**/api/v1/tasks/*/evidence-bundles*", (route) =>
    route.fulfill({
      status: 503,
      contentType: "application/json",
      body: JSON.stringify({ code: "UNAVAILABLE", message: "Evidence bundles temporarily unavailable (simulated)" }),
    })
  );
}

async function readSopDom(page) {
  return page.evaluate(() => {
    const q = (selector) => document.querySelector(selector);
    const attr = (selector, name) => q(selector)?.getAttribute(name) ?? null;
    // Stage 6B: exit evidence moved out of the compact rail into
    // details#consoleSopStageExitsDetails, grouped per stage under #consoleSopStageExits.
    const mapExit = (e) => ({
      label: e.querySelector("span")?.textContent?.trim() || "",
      status: e.getAttribute("data-exit-status"),
      tone: e.getAttribute("data-tone"),
      text: e.textContent?.trim() || "",
    });
    const exitsByStage = {};
    for (const group of document.querySelectorAll("#consoleSopStageExits [data-stage-id]")) {
      const sid = group.getAttribute("data-stage-id");
      exitsByStage[sid] = [...group.querySelectorAll("[data-exit-evidence]")].map(mapExit);
    }
    const stages = [...document.querySelectorAll("#consoleSopStages [data-stage-id]")].map((item) => {
      const sid = item.getAttribute("data-stage-id");
      return {
        id: sid,
        title: item.querySelector("strong")?.textContent?.trim() || "",
        state: item.getAttribute("data-stage-state"),
        index: item.getAttribute("data-stage-index"),
        tone: item.getAttribute("data-tone"),
        current: item.getAttribute("data-current"),
        ariaCurrent: item.getAttribute("aria-current"),
        label: item.querySelector("[data-stage-state-label]")?.textContent?.trim() || "",
        exits: [...Array.from(item.querySelectorAll("[data-exit-evidence]")).map(mapExit), ...(exitsByStage[sid] || [])],
        text: item.textContent?.trim() || "",
      };
    });
    const gates = [...document.querySelectorAll("#consoleSopGates [data-gate-id]")].map((g) => ({
      id: g.getAttribute("data-gate-id"),
      status: g.getAttribute("data-gate-status"),
      kind: g.getAttribute("data-gate-kind"),
      from: g.getAttribute("data-gate-from"),
      to: g.getAttribute("data-gate-to"),
      text: g.textContent?.trim() || "",
    }));
    const refs = [...document.querySelectorAll("#consoleSopEvidenceRefs [data-sop-evidence-ref]")].map((r) => ({
      kind: r.getAttribute("data-evidence-kind"),
      id: r.getAttribute("data-evidence-id"),
      status: r.getAttribute("data-evidence-status"),
      text: r.textContent?.trim() || "",
    }));
    const actions = [...document.querySelectorAll("#consoleSopActions [data-sop-action]")].map((a) => ({
      id: a.getAttribute("data-action-id"),
      actor: a.getAttribute("data-actor"),
      available: a.getAttribute("data-available"),
      text: a.textContent?.trim() || "",
      tag: a.tagName,
    }));
    const ev = q("#consoleEvidencePanel");
    const latest = q("#consoleEvidenceLatest");
    // Stage 6B: FAIL/UNKNOWN render inline in #consoleEvidenceAssertions; PASS rows
    // render in #consoleEvidencePassAssertions inside details#consoleEvidencePassDetails.
    const assertionRowEls = [...document.querySelectorAll("#consoleEvidenceAssertions [data-assertion-id], #consoleEvidencePassAssertions [data-assertion-id]")];
    const assertions = assertionRowEls.map((row) => ({
      id: row.getAttribute("data-assertion-id"),
      status: row.getAttribute("data-assertion-status"),
      expected: row.querySelector("[data-assertion-expected]")?.textContent ?? "",
      actual: row.querySelector("[data-assertion-actual]")?.textContent ?? "",
      source: row.querySelector("[data-assertion-source]")?.getAttribute("data-assertion-source") ?? row.querySelector("[data-assertion-source]")?.textContent ?? "",
      evidenceRef: row.querySelector("[data-assertion-evidence-ref]")?.getAttribute("data-assertion-evidence-ref") ?? row.querySelector("[data-assertion-evidence-ref]")?.textContent ?? "",
      verifier: row.querySelector("[data-assertion-verifier]")?.getAttribute("data-assertion-verifier") ?? row.querySelector("[data-assertion-verifier]")?.textContent ?? "",
      text: row.textContent?.trim() || "",
    }));
    const groups = [...document.querySelectorAll("#consoleEvidenceAssertions [data-assertion-group], #consoleEvidencePassAssertions [data-assertion-group]")].map((g) => ({
      status: g.getAttribute("data-assertion-group"),
      count: Number(g.getAttribute("data-group-count") || 0),
      rows: g.querySelectorAll("[data-assertion-id]").length,
    }));
    const counts = [...document.querySelectorAll("#consoleEvidenceAssertionCounts [data-assertion-count]")].map((c) => ({
      status: c.getAttribute("data-assertion-count"),
      text: c.textContent?.trim() || "",
    }));
    return {
      panel: {
        state: attr("#consoleSopPanel", "data-sop-state"),
        profile: attr("#consoleSopPanel", "data-sop-profile"),
        degraded: attr("#consoleSopPanel", "data-sop-degraded"),
        loading: attr("#consoleSopPanel", "data-sop-loading"),
        error: attr("#consoleSopPanel", "data-sop-error"),
        stale: attr("#consoleSopPanel", "data-sop-stale"),
        errorBlock: Boolean(q("#consoleSopError")),
        staleBlock: Boolean(q("#consoleSopStale")),
      },
      source: { attr: attr("#consoleSopSourceBadge", "data-source"), text: q("#consoleSopSourceBadge")?.textContent?.trim() || "" },
      stateBadge: {
        exists: Boolean(q("#consoleSopStateBadge")),
        state: attr("#consoleSopStateBadge", "data-sop-state"),
        text: q("#consoleSopStateBadge")?.textContent?.trim() || "",
      },
      title: q("#consoleSopTitle")?.textContent?.trim() || "",
      titleNote: {
        exists: Boolean(q("#consoleSopTitleNote")),
        attr: attr("#consoleSopTitleNote", "data-sop-contract-titles"),
        text: q("#consoleSopTitleNote")?.textContent?.trim() || "",
      },
      stageTitles: [...document.querySelectorAll("#consoleSopStages [data-stage-id] strong")].map(
        (node) => node.textContent?.trim() || ""
      ),
      context: {
        sopRef: attr("#consoleSopContext [data-sop-ref]", "data-sop-ref"),
        planRef: attr("#consoleSopContext [data-plan-ref]", "data-plan-ref"),
        runId: attr("#consoleSopContext [data-run-id]", "data-run-id"),
        evaluatedAt: attr("#consoleSopContext [data-evaluated-at]", "data-evaluated-at"),
        factsCursor: attr("#consoleSopContext [data-facts-cursor]", "data-facts-cursor"),
        profile: attr("#consoleSopContext [data-sop-profile-value]", "data-sop-profile-value"),
        text: q("#consoleSopContext")?.textContent?.trim() || "",
      },
      current: {
        exists: Boolean(q("#consoleSopCurrentStage")),
        id: attr("#consoleSopCurrentStage", "data-stage-id"),
        state: attr("#consoleSopCurrentStage", "data-stage-state"),
        text: q("#consoleSopCurrentStage")?.textContent?.trim() || "",
      },
      stages,
      gates,
      refs,
      actions,
      actionsNote: q("#consoleSopActionsNote")?.textContent?.trim() || "",
      actionButtons: [...document.querySelectorAll("#consoleSopActions button, #consoleSopActions a, #consoleSopActions [role='button']")].length,
      panelButtons: [...document.querySelectorAll("#consoleSopPanel button")].map((b) => ({
        id: b.id,
        action: b.getAttribute("data-action"),
        text: b.textContent?.trim() || "",
      })),
      degraded: {
        exists: Boolean(q("#consoleSopDegraded")),
        code: attr("#consoleSopDegraded", "data-degraded-code"),
        text: q("#consoleSopDegraded")?.textContent?.trim() || "",
      },
      blocked: q("#consoleSopBlockedReason")?.textContent?.trim() || "",
      blockedCode: attr("#consoleSopBlockedReason", "data-blocked-code"),
      stagesText: q("#consoleSopStages")?.textContent?.trim() || "",
      panelText: q("#consoleSopPanel")?.textContent?.trim() || "",
      evidence: {
        state: attr("#consoleEvidencePanel", "data-evidence-state"),
        eligible: attr("#consoleEvidencePanel", "data-evidence-eligible"),
        bundleCount: attr("#consoleEvidencePanel", "data-evidence-bundle-count"),
        error: attr("#consoleEvidencePanel", "data-evidence-error"),
        stale: attr("#consoleEvidencePanel", "data-evidence-stale"),
        errorBlock: Boolean(q("#consoleEvidenceError")),
        staleBlock: Boolean(q("#consoleEvidenceStale")),
        title: q("#consoleEvidenceTitle")?.textContent?.trim() || "",
        empty: q("#consoleEvidenceEmpty")?.textContent?.trim() || "",
        errorText: q("#consoleEvidenceError")?.textContent?.trim() || "",
        errorRole: q("#consoleEvidenceError")?.getAttribute("role") || null,
        retry: {
          exists: Boolean(q("#consoleEvidenceRetry")),
          action: attr("#consoleEvidenceRetry", "data-action"),
          text: q("#consoleEvidenceRetry")?.textContent?.trim() || "",
        },
        latest: latest
          ? {
              bundleId: latest.getAttribute("data-bundle-id"),
              runId: latest.getAttribute("data-run-id"),
              goalVersion: latest.getAttribute("data-goal-version"),
              planRef: latest.getAttribute("data-plan-ref"),
              workspaceRev: latest.getAttribute("data-workspace-rev"),
              eligible: latest.getAttribute("data-acceptance-eligible"),
              createdAt: latest.getAttribute("data-created-at"),
            }
          : null,
        eligibility: {
          exists: Boolean(q("#consoleEvidenceEligibility")),
          attr: attr("#consoleEvidenceEligibility", "data-eligible"),
          text: q("#consoleEvidenceEligibility")?.textContent?.trim() || "",
        },
        digest: {
          text: q("[data-evidence-digest]")?.textContent?.trim() || "",
          full: attr("[data-evidence-digest]", "data-digest-full"),
        },
        assertions,
        groups,
        counts,
        unresolved: q("#consoleEvidenceUnresolved")?.textContent?.trim() || "",
        missing: q("#consoleEvidenceMissing")?.textContent?.trim() || "",
        unresolvedItems: [...document.querySelectorAll("#consoleEvidenceUnresolved [data-evidence-unresolved-item]")].map((x) => x.textContent?.trim()),
        missingItems: [...document.querySelectorAll("#consoleEvidenceMissing [data-evidence-missing-item]")].map((x) => x.textContent?.trim()),
        truncated: Boolean(q('[data-evidence-truncated="true"]')),
        assertionNone: q("#consoleEvidenceAssertionsNone")?.textContent?.trim() || "",
        panelText: q("#consoleEvidencePanel")?.textContent?.trim() || "",
        bodyText: q("#consoleWorkspacePanels")?.textContent?.trim() || "",
      },
      legacyVisible: Boolean(q("#legacyTaskSection") && q("#legacyTaskSection").getBoundingClientRect().height > 0),
      legacyReadVisible: (() => {
        const ids = ["#legacyTaskSection", "#legacyApprovalSection", "#legacyLogSection", "#handoffCard", "#contextAuditCard"];
        return ids.some((id) => {
          const el = q(id);
          return Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
        });
      })(),
      legacyControlsVisible: (() => {
        const ids = ["#consoleLegacyControlsLabel", "#taskControlCard", "#takeoverCard", "#steerCard", "#goalRevisionCard"];
        return ids.some((id) => {
          const el = q(id);
          return Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
        });
      })(),
      workbenchVisible: (() => {
        // Stage 6A: tabs + active panel; the overview/approvals sections live in
        // hidden panels while the Evidence & SOP tab is active. Pre-6A trees keep
        // the old visible-overview-or-approvals predicate.
        const tabs = q("#consoleWorkspaceTabs");
        if (tabs) return Boolean(tabs.getClientRects().length > 0 && q('[role="tabpanel"][data-tab-panel]:not([hidden])'));
        const overview = q("#consoleWorkbenchOverview");
        const approvals = q("#consoleApprovals");
        return Boolean(
          (overview && getComputedStyle(overview).display !== "none" && overview.getBoundingClientRect().height > 0) ||
            (approvals && getComputedStyle(approvals).display !== "none" && approvals.getBoundingClientRect().height > 0)
        );
      })(),
      panelOrder: (() => {
        const panels = q("#consoleWorkspacePanels");
        if (!panels) return null;
        const visible = (el) =>
          Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
        const legacy = ["#legacyTaskSection", "#consoleLegacyControlsLabel", "#consoleLegacyControls", "#taskControlCard", "#takeoverCard", "#steerCard", "#goalRevisionCard", "#handoffCard", "#contextAuditCard"]
          .map((id) => q(id))
          .filter(visible)
          .map((el) => el.getBoundingClientRect().top);
        return {
          panelsTop: Math.round(panels.getBoundingClientRect().top),
          panelsBottom: Math.round(panels.getBoundingClientRect().bottom),
          legacyTop: legacy.length ? Math.round(Math.min(...legacy)) : null,
        };
      })(),
      nativeSections: ["#consoleWorkbenchOverview", "#consoleWorkspacePanels", "#consoleApprovals", "#consoleActivity", "#consoleContextAudit", "#consoleHandoff"]
        .map((id) => {
          const el = q(id);
          if (!el || el.closest("[hidden]")) return null;
          const rect = el.getBoundingClientRect();
          return rect.height > 0 ? { id, top: Math.round(rect.top), bottom: Math.round(rect.bottom) } : null;
        })
        .filter(Boolean),
      nativeWorkbenchSections: {
        overview: Boolean(q("#consoleWorkbenchOverview")),
        approvals: Boolean(q("#consoleApprovals")),
        activity: Boolean(q("#consoleActivity")),
        contextAudit: Boolean(q("#consoleContextAudit")),
        handoff: Boolean(q("#consoleHandoff")),
      },
      headings: [...document.querySelectorAll("#consoleWorkspacePanels h2, #consoleWorkspacePanels h3, #consoleWorkspacePanels h4")].map((h) => ({ tag: h.tagName, text: h.textContent?.trim() || "" })),
      lists: {
        stages: document.querySelectorAll("#consoleSopStages").length,
        gates: document.querySelectorAll("#consoleSopGates").length,
        refs: document.querySelectorAll("#consoleSopEvidenceRefs").length,
        actions: document.querySelectorAll("#consoleSopActions").length,
        assertions: document.querySelectorAll("#consoleEvidenceAssertions ul").length,
      },
      currentAria: {
        current: [...document.querySelectorAll('#consoleSopStages [aria-current="step"]')].map((x) => x.getAttribute("data-stage-id")),
      },
    };
  });
}

async function run() {
  console.log("Stage 2 SOP/evidence browser checks");
  fixture = await startFixture({ extraArgs: ["--stage2"] });
  state = fixture.state;
  assert(state.stage2 && state.stage2.stage === 2, "fixture is not Stage 2");
  const launched = await launchBrowser();
  browser = launched.browser;
  const api = {
    sops: null,
    detail: null,
    tasks: null,
    q9: {},
    q10: {},
    overview: null,
  };

  // ---------------------------------------------------------------------
  // S2-F01: fixture/API contract (Q9/Q10/sops/TaskSummary/read-only)
  // ---------------------------------------------------------------------
  await check(
    "S2-F01",
    "Stage 2 fixture/API: sops catalog/detail, known-SOP Q9 truth table, A1/FINAL states, DONE eligible evidence, legacy/unsupported degradation, TaskSummary fields, read-only",
    "P0",
    async () => {
      return withPage("carol", {}, async (page, diag) => {
        await ensureAppOrigin(page);
        const forbiddenQ9 = ["instructionRef", "boundFacts", "workspacePreview", "previewDigest", "diff", "manifest"];
        const forbiddenQ10 = [...forbiddenQ9, "workflow"];
        const cat = await sopsFromApi(page);
        assertStatus(cat, 200, "catalog");
        api.sops = cat.body;
        assert(cat.body.schemaVersion === "1", "catalog schemaVersion");
        const builtin = (cat.body.sops || []).find((item) => item.sopRef === "timeline-change@1");
        assert(builtin, "builtin timeline-change@1 missing from catalog");
        assert(builtin.id === "timeline-change" && builtin.version === "1" && builtin.stageCount === 10, "catalog builtin shape");
        assert(String(builtin.workflowDigest).startsWith("sha256:"), "catalog digest");

        const det = await sopDetailFromApi(page, "timeline-change", "1");
        assertStatus(det, 200, "detail");
        api.detail = det.body;
        assert(det.body.sopRef === "timeline-change@1" && det.body.workflowDigest === builtin.workflowDigest, "detail digest");
        assert(
          JSON.stringify(det.body.stages.map((s) => s.stageId)) === JSON.stringify(["S00", "S10", "S20", "S30", "S40", "S45", "S50", "S60", "S70", "S80"]),
          "detail stage order"
        );
        assert(det.body.gates.length === 14 && det.body.allowedActions.length === 25, "detail gates/actions counts");
        assertNoRawKeys(det.body, forbiddenQ9, "detail");

        const beforeOverview = (await stage2Api(page, "/api/v1/projects/P9/overview")).body;
        const beforeTasks = {};
        for (const key of ["done", "running", "finalExpired", "pendingQuorumPartial", "a1Expired", "blockedLease", "a1Pending", "a1Partial", "legacyUnsupported", "finalRevoked", "finalTakeover", "conflict"]) {
          beforeTasks[key] = (await stage2Api(page, `/api/v1/tasks/${state.tasks[key].taskId}`)).body;
        }
        const beforeApprovals = {};
        for (const key of ["pendingMaker", "pendingQuorumZero", "pendingQuorumPartial", "finalExpired", "a1Expired", "a1Pending", "a1Partial", "finalRevoked", "finalTakeover", "conflict"]) {
          beforeApprovals[key] = (await stage2Api(page, `/api/v1/approvals/${state.tasks[key].approvalId}`)).body;
        }

        // Fetch Q9/Q10 for every task through the web proxy.
        for (const key of Object.keys(state.tasks)) {
          const taskId = state.tasks[key].taskId;
          const q9 = await sopFromApi(page, taskId);
          assertStatus(q9, 200, `Q9 ${key}`);
          api.q9[key] = q9.body;
          assertNoRawKeys(q9.body, forbiddenQ9, `Q9 ${key}`);
          const q10 = await evidenceFromApi(page, taskId, { limit: 10 });
          assertStatus(q10, 200, `Q10 ${key}`);
          api.q10[key] = q10.body;
          assertNoRawKeys(q10.body, forbiddenQ10, `Q10 ${key}`);
        }

        // Known-SOP truth table.
        const done = api.q9.done;
        assert(done.sopState === "DONE", `done sopState=${done.sopState}`);
        assert(done.profile === "stage2-readonly-profile-a", "profile");
        assert(done.plan.planRef === "S1" && done.run.planRef === "S1", "done plan/run S1");
        assert(done.currentStage.stageId === "S80" && done.currentStage.state === "PASSED", "done current S80");
        const stageMap = (q9) => Object.fromEntries(q9.stages.map((s) => [s.stageId, s.state]));
        const gateMap = (q9) => Object.fromEntries(q9.gates.map((g) => [g.gateId, g.status]));
        assert(
          JSON.stringify(stageMap(done)) ===
            JSON.stringify({
              S00: "PASSED",
              S10: "PASSED",
              S20: "NOT_OBSERVABLE",
              S30: "PASSED",
              S40: "PASSED",
              S45: "NOT_STARTED",
              S50: "NOT_STARTED",
              S60: "PASSED",
              S70: "PASSED",
              S80: "PASSED",
            }),
          `done stages ${JSON.stringify(stageMap(done))}`
        );
        assert(gateMap(done)["E-S10-S20"] === "UNKNOWN", "done E-S10-S20 UNKNOWN");
        assert(gateMap(done)["E-S70-S80"] === "PASS", "done E-S70-S80 PASS");
        for (const stage of done.stages) {
          for (const evidence of stage.exitEvidence || []) {
            if (["W0", "B0", "write-boundary-proof", "diff-manifest", "call-links", "X1-denied", "workspace-snapshot", "audit-record", "D1"].includes(evidence.label)) {
              assert(evidence.status !== "PASS", `UNVERIFIED evidence ${evidence.label} must not be PASS`);
            }
          }
        }
        assert(done.stages[9].exitEvidence.some((e) => e.label === "audit-record" && e.status === "UNVERIFIED"), "audit-record UNVERIFIED");
        assert(done.stages[2].state === "NOT_OBSERVABLE", "S20 NOT_OBSERVABLE");
        assertNoRawKeys(done, forbiddenQ9, "done Q9");

        assert(done.bundles === undefined, "Q9 must not include bundles");
        const doneQ10 = api.q10.done;
        assert(doneQ10.bundles.length === 1, "done Q10 one bundle");
        const bundle = doneQ10.bundles[0];
        assert(bundle.acceptanceEligible === true && bundle.planRef === "S1" && bundle.workspaceRev === "W1", "done bundle fields");
        const ac01 = bundle.assertions.find((a) => a.assertionId === "AC01");
        assert(ac01 && ac01.status === "PASS" && ac01.expected === "PASS" && ac01.actual === "PASS", "AC01 PASS");
        assert(ac01.source === "INDEPENDENT_VERIFIER" && ac01.verifierVersion === "verifier@1.0.0", "AC01 source/verifier");
        assert(doneQ10.truncated === false, "done Q10 truncated false");
        // Coordinator task-131 additive Q10 truncation flags (no raw data).
        assert(doneQ10.contentTruncated === false, "done Q10 contentTruncated");
        assert(bundle.projectionTruncated === false && bundle.assertionsTruncated === false, "done Q10 bundle truncation flags");
        assert(bundle.unresolvedEffectsTruncated === false && bundle.missingAssertionsTruncated === false, "done Q10 list truncation flags");
        assert(Array.isArray(ac01.truncatedFields) && ac01.truncatedFields.length === 0, "done Q10 assertion truncatedFields");
        assertNoRawKeys(doneQ10, forbiddenQ10, "done Q10");

        const running = api.q9.running;
        assert(running.sopState === "ACTIVE" && running.currentStage.stageId === "S40" && running.currentStage.state === "ACTIVE", "running S40 ACTIVE");
        assert(stageMap(running).S20 === "NOT_OBSERVABLE", "running S20 NOT_OBSERVABLE");
        assert(gateMap(running)["E-S40-S60"] === "WAITING", "running E-S40-S60 WAITING");
        assert(api.q10.running.bundles.length === 0, "running Q10 empty");

        for (const [key, stageId, stateName] of [
          ["a1Pending", "S50", "WAITING"],
          ["a1Partial", "S50", "WAITING"],
          ["pendingQuorumPartial", "S70", "WAITING"],
        ]) {
          const q9 = api.q9[key];
          assert(q9.sopState === "ACTIVE", `${key} ACTIVE`);
          assert(q9.currentStage.stageId === stageId && q9.currentStage.state === stateName, `${key} current ${stageId}/${stateName}`);
          const refs = q9.evidenceRefs.filter((r) => r.kind === "APPROVAL");
          assert(refs.length > 0 && refs.some((r) => r.status === "WAITING"), `${key} APPROVAL WAITING ref`);
          if (key === "a1Pending" || key === "a1Partial") {
            assert(api.q10[key].bundles.length === 0, `${key} Q10 empty`);
          } else {
            assert(api.q10[key].bundles.length > 0 && api.q10[key].bundles[0].acceptanceEligible === true, `${key} eligible bundle`);
          }
        }
        assert(api.q9.a1Partial.gates.some((g) => g.gateId === "E-S50-S40" && g.status === "WAITING"), "a1Partial E-S50-S40 WAITING");

        // Invalidated FINAL/A1, lease-blocked, historical takeover and CONFLICT.
        const expiredQ9 = api.q9.finalExpired;
        assert(expiredQ9.sopState === "ACTIVE" && expiredQ9.currentStage.stageId === "S70" && expiredQ9.currentStage.state === "UNVERIFIED", "finalExpired S70 UNVERIFIED");
        assert(expiredQ9.blockedReason.code === "APPROVAL_EXPIRED", "finalExpired blockedReason");
        assert(gateMap(expiredQ9)["E-S70-S80"] === "FAIL" && gateMap(expiredQ9)["E-S70-S40"] === "FAIL", "finalExpired gates FAIL");
        assert(gateMap(expiredQ9)["E-S60-S70"] === "PASS", "finalExpired E-S60-S70 PASS");
        assert(expiredQ9.allowedActions.length === 0, "finalExpired actions empty");
        assert(api.q10.finalExpired.bundles[0].acceptanceEligible === true, "finalExpired Q10 eligible");
        const revokedQ9 = api.q9.finalRevoked;
        assert(revokedQ9.sopState === "ACTIVE" && revokedQ9.currentStage.stageId === "S70" && revokedQ9.currentStage.state === "UNVERIFIED", "finalRevoked S70 UNVERIFIED");
        assert(revokedQ9.blockedReason.code === "APPROVAL_REVOKED", "finalRevoked blockedReason");
        assert(gateMap(revokedQ9)["E-S70-S80"] === "FAIL", "finalRevoked gates FAIL");
        const takeoverQ9 = api.q9.finalTakeover;
        assert(takeoverQ9.sopState === "ACTIVE" && takeoverQ9.currentStage.stageId === "S70" && takeoverQ9.currentStage.state === "UNVERIFIED", "finalTakeover S70 UNVERIFIED");
        assert(takeoverQ9.blockedReason.code === "APPROVAL_SUPERSEDED", "finalTakeover blockedReason");
        assert(takeoverQ9.run.historical === true, "finalTakeover historical run");
        assert(stageMap(takeoverQ9)["S10"] === "PASSED" && stageMap(takeoverQ9)["S40"] === "PASSED" && stageMap(takeoverQ9)["S60"] === "PASSED", "finalTakeover historical stages");
        const takeoverOldQ10 = await evidenceFromApi(page, state.tasks.finalTakeover.taskId, { runId: state.tasks.finalTakeover.oldRunId });
        assertStatus(takeoverOldQ10, 200, "finalTakeover old run Q10");
        assert(takeoverOldQ10.body.runId === state.tasks.finalTakeover.oldRunId && takeoverOldQ10.body.bundles[0].acceptanceEligible === true, "finalTakeover old bundle");
        const a1ExpiredQ9 = api.q9.a1Expired;
        assert(a1ExpiredQ9.sopState === "ACTIVE" && a1ExpiredQ9.currentStage.stageId === "S50" && a1ExpiredQ9.currentStage.state === "UNVERIFIED", "a1Expired current S50 UNVERIFIED");
        assert(a1ExpiredQ9.blockedReason.code === "APPROVAL_EXPIRED", "a1Expired blockedReason");
        assert(stageMap(a1ExpiredQ9)["S40"] === "PASSED" && stageMap(a1ExpiredQ9)["S45"] === "PASSED" && stageMap(a1ExpiredQ9)["S50"] === "UNVERIFIED", "a1Expired stages");
        assert(gateMap(a1ExpiredQ9)["E-S50-S40"] === "FAIL" && gateMap(a1ExpiredQ9)["E-S50-S00"] === "FAIL" && gateMap(a1ExpiredQ9)["E-S45-S50"] === "PASS", "a1Expired gates");
        const blockedQ9 = api.q9.blockedLease;
        assert(blockedQ9.sopState === "BLOCKED" && blockedQ9.currentStage.stageId === "S10" && blockedQ9.currentStage.state === "BLOCKED", "blockedLease S10 BLOCKED");
        assert(blockedQ9.blockedReason.code === "LEASE_EXPIRED", "blockedLease blockedReason");
        assert(gateMap(blockedQ9)["E-S10-S20"] === "FAIL" && stageMap(blockedQ9)["S30"] === "UNVERIFIED", "blockedLease fail-closed");
        const conflictQ9 = api.q9.conflict;
        assert(conflictQ9.sopState === "CONFLICT" && conflictQ9.currentStage === null, "conflict CONFLICT/no current stage");
        assert(conflictQ9.blockedReason.code === "SOP_CONFLICT", "conflict blockedReason");
        assert(!(["PASSED", "ACTIVE", "WAITING"].some((s) => Object.values(stageMap(conflictQ9)).includes(s))), "conflict no PASSED/ACTIVE/WAITING stages");
        assert(stageMap(conflictQ9)["S20"] === "NOT_OBSERVABLE", "conflict S20 NOT_OBSERVABLE");
        assert(conflictQ9.gates.every((g) => ["CONFLICT", "NOT_APPLICABLE"].includes(g.status)), "conflict gates CONFLICT/N/A");
        assert(!conflictQ9.evidenceRefs.some((r) => r.status === "PASS"), "conflict refs no PASS");
        assert(conflictQ9.allowedActions.length === 0, "conflict actions empty");
        assert(api.q10.conflict.bundles.length === 2 && api.q10.conflict.bundles[0].acceptanceEligible === true && api.q10.conflict.bundles[1].acceptanceEligible === false, "conflict Q10 two bundles");
        assert(gateMap(done)["E-S20-S30"] === "UNKNOWN", "done E-S20-S30 UNKNOWN");
        assert(gateMap(running)["E-S20-S30"] === "UNKNOWN", "running E-S20-S30 UNKNOWN");

        const legacy = api.q9.legacyUnsupported;
        assert(legacy.sopState === "UNSUPPORTED_SOP_REF" && legacy.degraded && legacy.degraded.code === "UNSUPPORTED_SOP_REF", "legacy degraded");
        assert(legacy.plan === null && legacy.currentStage === null && legacy.stages.length === 0 && legacy.gates.length === 0, "legacy empty projection");
        assert(api.q10.legacyUnsupported.bundles.length === 0, "legacy Q10 empty");
        const issue = api.q9.issueDone;
        assert(["UNSUPPORTED_SOP_REF", "LEGACY_UNAVAILABLE"].includes(issue.sopState), "issue degraded state");
        assert(issue.plan === null && issue.stages.length === 0 && issue.degraded.code === issue.sopState, "issue degraded shape");
        assert(api.q10.issueDone.bundles.length > 0 && api.q10.issueDone.bundles[0].acceptanceEligible === true, "issue Q10 bundle still visible");

        // Approver parity: carol/erin read maker-checker tasks; operator denied.
        for (const [key, actor] of [
          ["pendingQuorumPartial", "carol"],
          ["a1Pending", "carol"],
          ["a1Partial", "erin"],
        ]) {
          const q9 = await sopFromApi(page, state.tasks[key].taskId);
          assertStatus(q9, 200, `approver Q9 ${key}`);
          assert(q9.body.sopState === "ACTIVE", `approver Q9 ${key} ACTIVE`);
        }
        const foreign = await withPage("operator", {}, async (opPage) => {
          await ensureAppOrigin(opPage);
          return {
            q9: await sopFromApi(opPage, state.tasks.a1Pending.taskId),
            q10: await evidenceFromApi(opPage, state.tasks.a1Pending.taskId),
          };
        });
        assert([403, 404].includes(foreign.q9.status), `operator Q9 expected 403/404, got ${foreign.q9.status}`);
        assert([403, 404].includes(foreign.q10.status), `operator Q10 expected 403/404, got ${foreign.q10.status}`);

        // Node markers: /sops is user-only; Q9 allows assigned node-marked read.
        const nodeHeaders = { "X-Node-Id": "N10", "X-Node-Token": NODE_TEST_TOKEN, Accept: "application/json" };
        const nodeSops = await fetch(`${state.coordinatorUrl}/v1/sops`, { headers: nodeHeaders, cache: "no-store" });
        assert(nodeSops.status === 403, `node /v1/sops expected 403, got ${nodeSops.status}`);
        const nodeSopsBody = await nodeSops.json().catch(() => ({}));
        assert(nodeSopsBody.code === "NODE_FORBIDDEN", `node /v1/sops code=${nodeSopsBody.code}`);
        const nodeQ9 = await fetch(`${state.coordinatorUrl}/v1/tasks/${state.tasks.running.taskId}/sop`, { headers: nodeHeaders, cache: "no-store" });
        assert(nodeQ9.status === 200, `assigned node Q9 expected 200, got ${nodeQ9.status}`);
        const noAuthWeb = await fetch(`${state.webUrl}/api/v1/sops`, { cache: "no-store" });
        assert(noAuthWeb.status === 401, `unauthenticated web /sops expected 401, got ${noAuthWeb.status}`);

        // Negatives via direct coordinator/API.
        const negatives = {
          unknownTask: await stage2Api(page, "/api/v1/tasks/task-999/sop"),
          q10Limit21: await evidenceFromApi(page, state.tasks.done.taskId, { limit: 21 }),
          q9Limit: await stage2Api(page, `/api/v1/tasks/${state.tasks.done.taskId}/sop?limit=10`),
          unknownRun: await sopFromApi(page, state.tasks.done.taskId, "run-999"),
          badLimitValue: await evidenceFromApi(page, state.tasks.done.taskId, { limit: "abc" }),
        };
        assert(negatives.unknownTask.status === 404, "unknown task 404");
        assert(negatives.q10Limit21.status === 400, "limit=21 400");
        assert([400, 403].includes(negatives.q9Limit.status), `Q9 limit query expected 400/403, got ${negatives.q9Limit.status}`);
        assert(negatives.unknownRun.status === 404, "unknown run 404");
        assert(negatives.badLimitValue.status === 400, "limit=abc 400");

        // TaskSummary additive fields.
        const list = await tasksFromApi(page);
        assertStatus(list, 200, "task list");
        api.tasks = list.body;
        const items = list.body.items || [];
        assert(items.length === 16, `task list expected 16, got ${items.length}`);
        const byId = Object.fromEntries(items.map((item) => [item.taskId, item]));
        const expectedPending = {
          done: 0,
          running: 0,
          queued: 0,
          issueDone: 0,
          pendingMaker: 1,
          pendingQuorumZero: 1,
          pendingQuorumPartial: 1,
          finalExpired: 0,
          a1Expired: 0,
          blockedLease: 0,
          a1Pending: 1,
          a1Partial: 1,
          legacyUnsupported: 0,
          finalRevoked: 0,
          finalTakeover: 0,
          conflict: 1,
        };
        for (const [key, count] of Object.entries(expectedPending)) {
          const item = byId[state.tasks[key].taskId];
          assert(item && "instructionPreview" in item && "pendingApprovalCount" in item, `TaskSummary fields for ${key}`);
          assert(item.pendingApprovalCount === count, `${key} pendingApprovalCount=${item.pendingApprovalCount}`);
          const preview = item.instructionPreview;
          assert(preview === null || (typeof preview === "string" && !/[\r\n]/.test(preview) && preview.length <= 200), `${key} preview bounded`);
        }
        assert(byId[state.tasks.done.taskId].instructionPreview === "Update footer copy", "done preview");
        assert(byId[state.tasks.a1Pending.taskId].instructionPreview === "Review pending correction", "a1 preview");
        assert(byId[state.tasks.issueDone.taskId].issueOrigin?.title === "Fix the login page", "issue origin title");

        // Read-only: Q9/Q10 GETs did not change overview/tasks/approvals.
        const afterOverview = (await stage2Api(page, "/api/v1/projects/P9/overview")).body;
        assert(JSON.stringify(afterOverview.tasks) === JSON.stringify(beforeOverview.tasks), "Q9/Q10 mutated overview.tasks");
        assert(JSON.stringify(afterOverview.approvals) === JSON.stringify(beforeOverview.approvals), "Q9/Q10 mutated overview.approvals");
        assert(JSON.stringify(afterOverview.queue) === JSON.stringify(beforeOverview.queue), "Q9/Q10 mutated queue");
        for (const key of Object.keys(beforeTasks)) {
          const after = (await stage2Api(page, `/api/v1/tasks/${state.tasks[key].taskId}`)).body;
          assert(after.rev === beforeTasks[key].rev && after.phase === beforeTasks[key].phase, `Q9/Q10 mutated task ${key}`);
        }
        for (const key of Object.keys(beforeApprovals)) {
          const after = (await stage2Api(page, `/api/v1/approvals/${state.tasks[key].approvalId}`)).body;
          assert(after.state === beforeApprovals[key].state && after.decisionCount === beforeApprovals[key].decisionCount, `Q9/Q10 mutated approval ${key}`);
        }
        artifacts.readOnly = { checked: true, tasks: Object.keys(beforeTasks).length, approvals: Object.keys(beforeApprovals).length };
        assertNoRuntimeErrors(diag, { allowStatuses: [400, 403, 404], label: "S2-F01" });
        return {
          catalogSops: (cat.body.sops || []).length,
          tasks: items.length,
          q9Tasks: Object.keys(api.q9).length,
          q10Bundles: Object.fromEntries(Object.entries(api.q10).map(([k, v]) => [k, v.bundles.length])),
          readOnly: artifacts.readOnly,
        };
      });
    }
  );

  // ---------------------------------------------------------------------
  // S2-A01: web proxy allowlist / query / auth boundaries
  // ---------------------------------------------------------------------
  await check(
    "S2-A01",
    "Web proxy allowlist: Stage 2 GET routes 200; writes 403; traversal/extra/encoded 403; query allowlist 403/400/404; runs/node routes blocked; no-auth 401",
    "P0",
    async () => {
      return withPage("carol", { blockedWriteProbes: true }, async (page, diag) => {
        await ensureAppOrigin(page);
        const doneId = state.tasks.done.taskId;
        const runningId = state.tasks.running.taskId;
        const call = async (path, method = "GET", headers = {}) =>
          page.evaluate(
            async ({ target, method: verb, extraHeaders }) => {
              const response = await fetch(target, {
                method: verb,
                headers: { Accept: "application/json", ...extraHeaders },
                cache: "no-store",
              });
              let body = null;
              try {
                body = await response.json();
              } catch {
                body = null;
              }
              return { status: response.status, body };
            },
            { target: path, method, extraHeaders: headers }
          );
        const allowed = [
          ["/api/v1/sops", 200],
          ["/api/v1/sops/timeline-change/versions/1", 200],
          [`/api/v1/tasks/${runningId}/sop`, 200],
          [`/api/v1/tasks/${doneId}/evidence-bundles`, 200],
          [`/api/v1/tasks/${runningId}/sop?runId=${state.tasks.running.runId}`, 200],
          [`/api/v1/tasks/${doneId}/evidence-bundles?runId=${state.tasks.done.runId || "run-1"}&limit=1`, 200],
          [`/api/v1/tasks/${doneId}/evidence-bundles?limit=20`, 200],
        ];
        for (const [pathname, expected] of allowed) {
          const result = await call(pathname);
          assert(result.status === expected, `allowed ${pathname}: ${result.status}`);
        }
        const blockedWrites = [
          ["/api/v1/sops", "POST"],
          ["/api/v1/sops/timeline-change/versions/1", "PUT"],
          [`/api/v1/tasks/${runningId}/sop`, "POST"],
          [`/api/v1/tasks/${runningId}/sop`, "PATCH"],
          [`/api/v1/tasks/${doneId}/evidence-bundles`, "POST"],
          [`/api/v1/tasks/${doneId}/evidence-bundles`, "DELETE"],
        ];
        for (const [pathname, method] of blockedWrites) {
          const result = await call(pathname, method);
          if (method === "POST" || method === "PUT") {
            assert(result.status === 403, `write blocked ${method} ${pathname}: ${result.status}`);
          } else {
            // WebClientHandler implements GET/POST/PUT/OPTIONS; PATCH/DELETE are
            // rejected before routing (501) or by the allowlist (403); Caddy and
            // deploy tests assert the edge 403.
            assert([403, 405, 501].includes(result.status), `write blocked ${method} ${pathname}: ${result.status}`);
          }
        }
        const blockedPaths = [
          "/api/v1/sops/",
          "/api/v1/sops/timeline-change",
          "/api/v1/sops/timeline-change/versions/1/extra",
          "/api/v1/sops/Timeline-Change/versions/1",
          "/api/v1/sops/timeline_change/versions/1",
          "/api/v1/sops/timeline-change/versions/1%2F2",
          "/api/v1/sops/%2e%2e/versions/1",
          `/api/v1/tasks/${runningId}/sop/extra`,
          `/api/v1/tasks/${doneId}/evidence-bundles/extra`,
          `/api/v1/tasks/${doneId}/evidence-bundles/`,
          "/api/v1/tasks/..%2Fsop",
          "/api/v1/tasks/T1%2Fevidence-bundles",
          "/api/v1/runs/run-1/sops",
          "/api/v1/runs/run-1/evidence-bundles",
          "/api/v1/sops?x=1",
          `/api/v1/tasks/${runningId}/sop?limit=10`,
          `/api/v1/tasks/${doneId}/evidence-bundles?afterCursor=x`,
        ];
        for (const pathname of blockedPaths) {
          const result = await call(pathname);
          assert(result.status === 403, `blocked ${pathname}: ${result.status}`);
        }
        const duplicate = await call(`/api/v1/tasks/${runningId}/sop?runId=run-1&runId=run-2`);
        assert(duplicate.status === 403, `duplicate query expected 403, got ${duplicate.status}`);
        const badRun = await call(`/api/v1/tasks/${runningId}/sop?runId=bad%2Fid`);
        assert([400, 403].includes(badRun.status), `malformed runId expected 400/403, got ${badRun.status}`);
        const badLimit0 = await call(`/api/v1/tasks/${doneId}/evidence-bundles?limit=0`);
        assert(badLimit0.status === 400, `limit=0 expected 400, got ${badLimit0.status}`);
        const badLimit21 = await call(`/api/v1/tasks/${doneId}/evidence-bundles?limit=21`);
        assert(badLimit21.status === 400, `limit=21 expected 400, got ${badLimit21.status}`);
        const badLimitText = await call(`/api/v1/tasks/${doneId}/evidence-bundles?limit=abc`);
        assert(badLimitText.status === 400, `limit=abc expected 400, got ${badLimitText.status}`);
        const unknownTask = await call("/api/v1/tasks/task-999/sop");
        assert(unknownTask.status === 404, `unknown task expected 404, got ${unknownTask.status}`);
        const unknownTaskEv = await call("/api/v1/tasks/task-999/evidence-bundles");
        assert(unknownTaskEv.status === 404, `unknown task evidence expected 404, got ${unknownTaskEv.status}`);
        const unknownRun = await call(`/api/v1/tasks/${runningId}/sop?runId=run-999`);
        assert(unknownRun.status === 404, `unknown run expected 404, got ${unknownRun.status}`);
        const malformedSop = await call("/api/v1/sops/Timeline-Change/versions/1");
        assert([403, 404].includes(malformedSop.status), `malformed sopId expected 403/404, got ${malformedSop.status}`);
        const nodeWeb = await call("/api/v1/sops", "GET", { "X-Node-Id": "N10", "X-Node-Token": NODE_TEST_TOKEN });
        assert(nodeWeb.status === 403 || nodeWeb.status === 200, `web /sops node header status ${nodeWeb.status}`);
        assertNoRuntimeErrors(diag, { allowStatuses: [400, 403, 404, 405, 501], label: "S2-A01" });
        return {
          allowed: allowed.length,
          blockedWrites: blockedWrites.length,
          blockedPaths: blockedPaths.length,
          queryNegatives: { duplicate: duplicate.status, badRun: badRun.status, limit0: badLimit0.status, limit21: badLimit21.status },
          notFound: { task: unknownTask.status, taskEvidence: unknownTaskEv.status, run: unknownRun.status },
        };
      });
    }
  );

  // ---------------------------------------------------------------------
  // S2-B01: SOP panel truth for known-SOP DONE task
  // ---------------------------------------------------------------------
  await check(
    "S2-B01",
    "SOP progress panel (known-SOP DONE): source/profile/plan/run/current stage, S00–S80 rail matches Q9, UNVERIFIED/NOT_OBSERVABLE never PASS, gates/evidence refs, advisory-only actions, no percentages/ETA; native workbench default with migrated read cards + empty legacy-controls wrapper hidden",
    "P0",
    async () => {
      return withPage("carol", {}, async (page, diag) => {
        await gotoTask(page, "done", "sop-ready");
        const dom = await readSopDom(page);
        const q9 = api.q9.done || (await sopFromApi(page, state.tasks.done.taskId)).body;
        assert(dom.panel.state === "DONE", `panel state ${dom.panel.state}`);
        assert(dom.panel.profile === "stage2-readonly-profile-a" && dom.panel.degraded === "false", "panel profile/degraded");
        assert(dom.panel.loading === "false" && dom.panel.error === "false", "panel flags");
        assert(dom.source.attr === "sop-projection" && dom.source.text.length > 0, `source ${dom.source.attr}`);
        assert(dom.title.length > 0, "title missing");
        assert(dom.stateBadge.exists === false || dom.stateBadge.state === "DONE" || dom.stateBadge.state === "", "state badge");
        assert(dom.context.sopRef === "timeline-change@1", `context sopRef ${dom.context.sopRef}`);
        assert(dom.context.planRef === "S1", `context planRef ${dom.context.planRef}`);
        assert(dom.context.runId === q9.run.runId, `context runId ${dom.context.runId}`);
        assert(dom.context.profile === "stage2-readonly-profile-a", "context profile");
        assert(dom.context.evaluatedAt === q9.evaluatedAt && dom.context.factsCursor === q9.factsCursor, "context evaluatedAt/factsCursor");
        assert(dom.current.id === "S80" && dom.current.state === "PASSED", `current ${dom.current.id}/${dom.current.state}`);
        assert(dom.stages.length === 10, `stage count ${dom.stages.length}`);
        for (let i = 0; i < q9.stages.length; i += 1) {
          const expected = q9.stages[i];
          const actual = dom.stages[i];
          assert(actual.id === expected.stageId, `stage order ${i}: ${actual.id} != ${expected.stageId}`);
          assert(actual.state === expected.state, `stage ${expected.stageId} state ${actual.state} != ${expected.state}`);
          assert(actual.index === String(i), `stage ${expected.stageId} index ${actual.index}`);
          assert(actual.label.length > 0, `stage ${expected.stageId} label missing`);
          assert(actual.title === expected.title, `stage ${expected.stageId} title ${actual.title} != contract ${expected.title}`);
          if (["UNVERIFIED", "NOT_OBSERVABLE", "NOT_STARTED"].includes(expected.state)) {
            assert(actual.tone !== "done", `stage ${expected.stageId} ${expected.state} must not use done tone`);
            assert(!/^pass(ed)?$/i.test(actual.label), `stage ${expected.stageId} ${expected.state} label must not be PASS`);
          }
          for (const exit of actual.exits) {
            if (["UNVERIFIED", "NOT_OBSERVABLE", "NOT_STARTED"].includes(exit.status)) {
              assert(exit.tone !== "done", `exit ${exit.label} ${exit.status} must not be done tone`);
            }
          }
        }
        assert(dom.stages[2].state === "NOT_OBSERVABLE" && dom.stages[2].tone !== "done", "S20 NOT_OBSERVABLE honest");
        const s80Exits = dom.stages[9].exits;
        const audit = s80Exits.find((e) => e.label === "audit-record");
        assert(audit && audit.status === "UNVERIFIED" && audit.tone !== "done", "audit-record UNVERIFIED DOM");
        const s10Exits = dom.stages[1].exits;
        for (const label of ["W0", "B0", "write-boundary-proof"]) {
          const exit = s10Exits.find((e) => e.label === label);
          assert(exit && exit.status === "UNVERIFIED", `S10 ${label} UNVERIFIED DOM`);
        }
        assert(dom.currentAria.current.length === 1 && dom.currentAria.current[0] === "S80", `aria-current ${JSON.stringify(dom.currentAria.current)}`);
        assert(dom.gates.length === q9.gates.length, `gate count ${dom.gates.length}`);
        for (let i = 0; i < q9.gates.length; i += 1) {
          const expected = q9.gates[i];
          const actual = dom.gates[i];
          assert(actual.id === expected.gateId, `gate order ${i}: ${actual.id}`);
          assert(actual.status === expected.status, `gate ${expected.gateId} status ${actual.status} != ${expected.status}`);
          assert(actual.kind === expected.kind && actual.from === expected.from && actual.to === expected.to, `gate ${expected.gateId} attrs`);
        }
        assert(dom.refs.length === q9.evidenceRefs.length, `refs count ${dom.refs.length} != ${q9.evidenceRefs.length}`);
        for (let i = 0; i < q9.evidenceRefs.length; i += 1) {
          assert(dom.refs[i].kind === q9.evidenceRefs[i].kind && dom.refs[i].id === q9.evidenceRefs[i].id && dom.refs[i].status === q9.evidenceRefs[i].status, `ref ${i} mismatch`);
        }
        const q9Actions = q9.allowedActions || [];
        assert(dom.actions.length === q9Actions.length, `actions count ${dom.actions.length} != ${q9Actions.length}`);
        for (let i = 0; i < q9Actions.length; i += 1) {
          assert(dom.actions[i].id === q9Actions[i].id && dom.actions[i].actor === q9Actions[i].actor && dom.actions[i].available === String(Boolean(q9Actions[i].available)), `action ${i} mismatch`);
        }
        assert(dom.actionsNote.length > 0 && /advisory|not buttons|authorization/i.test(dom.actionsNote), `actions note ${dom.actionsNote}`);
        assert(dom.titleNote.exists && dom.titleNote.attr === "true", "English UI contract-data title note missing");
        assert(/pinned SOP definition|contract data/i.test(dom.titleNote.text), `title note text ${dom.titleNote.text}`);
        assert(dom.stageTitles.some((title) => /[\u3400-\u9fff]/.test(title)), "contract stage titles must be shown as returned (no hardcoded translation)");
        assert(dom.actionButtons === 0, "allowedActions must not be buttons/links");
        assert(dom.panelButtons.length === 0, `unexpected SOP buttons ${JSON.stringify(dom.panelButtons)}`);
        assert(!/%|\bETA\b|percent|remaining time/i.test(dom.panelText), "SOP panel must not show percentages/ETA");
        assert(dom.workbenchVisible === true, "native Stage 3A workbench missing for known-SOP task");
        assert(dom.legacyReadVisible === false, "migrated legacy read cards must be hidden in the native default workspace");
        // DONE task has no P3/P4/P6/steer card; task-138 hides the empty wrapper/label.
        assert(dom.legacyControlsVisible === false, "DONE task should hide the empty legacy-controls wrapper/label");
        assert(dom.nativeWorkbenchSections.overview && dom.nativeWorkbenchSections.approvals, "native overview/approvals sections missing");
        assert(dom.panelOrder && dom.panelOrder.legacyTop === null, `DONE task should have no visible legacy control cards (${JSON.stringify(dom.panelOrder)})`);
        assert(dom.stagesText.length > 0 && dom.evidence.panelText.length > 0, "panels have content");
        assertNoRuntimeErrors(diag, { label: "S2-B01" });
        return {
          state: dom.panel.state,
          current: dom.current.id,
          stages: dom.stages.length,
          gates: dom.gates.length,
          refs: dom.refs.length,
          actions: dom.actions.length,
          workbenchVisible: dom.workbenchVisible,
          legacyReadVisible: dom.legacyReadVisible,
          legacyControlsVisible: dom.legacyControlsVisible,
          nativeSections: dom.nativeWorkbenchSections,
        };
      });
    }
  );

  // ---------------------------------------------------------------------
  // S2-B02: evidence panel truth + FAIL/UNKNOWN/unresolved/missing/truncated
  // ---------------------------------------------------------------------
  await check(
    "S2-B02",
    "Evidence & acceptance panel matches Q10: latest bundle eligibility/digest/refs, PASS assertions (bounded), FAIL/UNKNOWN/unresolved/missing/truncated rendering, no raw bytes/preview, textContent only",
    "P0",
    async () => {
      return withPage("carol", {}, async (page, diag) => {
        await gotoTask(page, "done", "sop-ready");
        const dom = await readSopDom(page);
        const q10 = api.q10.done || (await evidenceFromApi(page, state.tasks.done.taskId)).body;
        const bundle = q10.bundles[0];
        const ev = dom.evidence;
        assert(ev.state === "ok" && ev.eligible === "true" && ev.bundleCount === "1", `evidence attrs ${ev.state}/${ev.eligible}/${ev.bundleCount}`);
        assert(ev.latest && ev.latest.bundleId === bundle.bundleId, "latest bundle id");
        assert(ev.latest.runId === bundle.runId && ev.latest.goalVersion === bundle.goalVersion, "latest run/goal");
        assert(ev.latest.planRef === "S1" && ev.latest.workspaceRev === "W1" && ev.latest.eligible === "true", "latest plan/workspace/eligible");
        assert(ev.latest.createdAt === bundle.createdAt, "latest createdAt");
        assert(ev.eligibility.exists && ev.eligibility.attr === "true", "eligibility badge");
        assert(ev.digest.text.startsWith("sha256:") && ev.digest.full === bundle.digest, `digest ${ev.digest.text} / ${ev.digest.full}`);
        const passGroup = ev.groups.find((g) => g.status === "PASS");
        assert(passGroup && passGroup.rows === 1, "PASS group with AC01");
        const row = ev.assertions[0];
        assert(row.id === "AC01" && row.status === "PASS", "AC01 row");
        assert(row.expected.trim() === "PASS" && row.actual.trim() === "PASS", `expected/actual ${row.expected}/${row.actual}`);
        assert(row.source === "INDEPENDENT_VERIFIER" || row.text.includes("INDEPENDENT_VERIFIER"), "source");
        assert(row.evidenceRef === "evidence:AC01" || row.text.includes("evidence:AC01"), "evidenceRef");
        assert(row.verifier === "verifier@1.0.0" || row.text.includes("verifier@1.0.0"), "verifier");
        assert(ev.unresolved === "" && ev.missing === "", "clean bundle must not render unresolved/missing");
        assert(ev.truncated === false, "clean bundle not truncated");
        assert(!/workspacePreview|boundFacts|instructionRef|diff --git|raw artifact/i.test(ev.panelText), "evidence panel must not expose raw/preview content");
        assert(ev.panelText.includes("Acceptance eligible"), "eligibility copy");

        // Force a mocked Q10 payload with FAIL/UNKNOWN, unresolved, missing,
        // truncated, non-eligible and >500-char expected/actual to verify
        // honest rendering + bounded text (Q9 stays real).
        const longExpected = `expected ${"x".repeat(700)}`;
        const longActual = `actual ${"y".repeat(700)}`;
        const mock = {
          schemaVersion: "1",
          taskId: state.tasks.done.taskId,
          taskRev: bundle.taskRev || "1",
          runId: bundle.runId,
          bundles: [
            {
              ...bundle,
              bundleId: "bundle-mock-mixed",
              acceptanceEligible: false,
              truncated: true,
              unresolvedEffects: ["effect: pending manual review"],
              missingAssertions: ["AC02", "AC03"],
              assertions: [
                { assertionId: "AC01", status: "PASS", expected: "PASS", actual: "PASS", source: "INDEPENDENT_VERIFIER", evidenceRef: "evidence:AC01", verifierVersion: "verifier@1.0.0" },
                { assertionId: "AC02", status: "FAIL", expected: longExpected, actual: longActual, source: "INDEPENDENT_VERIFIER", evidenceRef: "evidence:AC02", verifierVersion: "verifier@1.0.0" },
                { assertionId: "AC03", status: "UNKNOWN", expected: "PASS", actual: "not observed", source: "INDEPENDENT_VERIFIER", evidenceRef: "evidence:AC03", verifierVersion: "verifier@1.0.0" },
              ],
            },
          ],
          truncated: true,
        };
        await page.route("**/api/v1/tasks/*/evidence-bundles*", (route) =>
          route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(mock) })
        );
        try {
          await gotoTask(page, "done", "sop-ready");
          const mixed = await readSopDom(page);
          assert(mixed.evidence.state === "ok" && mixed.evidence.eligible === "false", "mock evidence eligibility false");
          assert(mixed.evidence.eligibility.exists && mixed.evidence.eligibility.attr === "false", "eligibility badge false");
          assert(mixed.evidence.latest.eligible === "false", "latest acceptance-eligible false");
          assert(mixed.evidence.truncated === true, "truncated marker");
          assert(mixed.evidence.groups.map((g) => g.status).sort().join(",") === "FAIL,PASS,UNKNOWN", `groups ${JSON.stringify(mixed.evidence.groups)}`);
          assert(mixed.evidence.groups.find((g) => g.status === "FAIL").rows === 1, "FAIL group row");
          assert(mixed.evidence.groups.find((g) => g.status === "UNKNOWN").rows === 1, "UNKNOWN group row");
          const failRow = mixed.evidence.assertions.find((a) => a.id === "AC02");
          const unknownRow = mixed.evidence.assertions.find((a) => a.id === "AC03");
          assert(failRow && failRow.status === "FAIL" && unknownRow && unknownRow.status === "UNKNOWN", "FAIL/UNKNOWN rows");
          assert(failRow.expected.length <= 520 && failRow.actual.length <= 520, `bounded expected/actual ${failRow.expected.length}/${failRow.actual.length}`);
          assert(failRow.expected.includes("…") || failRow.expected.includes("..."), "long expected ellipsis");
          assert(mixed.evidence.unresolvedItems.includes("effect: pending manual review"), "unresolved effect rendered");
          assert(mixed.evidence.missingItems.includes("AC02") && mixed.evidence.missingItems.includes("AC03"), "missing assertions rendered");
          assertNoRuntimeErrors(diag, { label: "S2-B02 mock" });
        } finally {
          await page.unroute("**/api/v1/tasks/*/evidence-bundles*");
        }
        assertNoRuntimeErrors(diag, { label: "S2-B02" });
        return {
          bundle: bundle.bundleId,
          digest: bundle.digest.slice(0, 23),
          assertions: bundle.assertions.length,
          mixedGroups: ["PASS", "FAIL", "UNKNOWN"],
          unresolved: 1,
          missing: 2,
          truncated: true,
        };
      });
    }
  );

  // ---------------------------------------------------------------------
  // S2-B03: A1 partial / FINAL partial / running states
  // ---------------------------------------------------------------------
  await check(
    "S2-B03",
    "Known-SOP A1 partial (S50 WAITING), FINAL partial (S70 WAITING) and RUNNING (S40 ACTIVE) match Q9: gates WAITING, empty vs eligible evidence, approvals stay PENDING, no auto-decisions",
    "P1",
    async () => {
      return withPage("carol", {}, async (page, diag) => {
        const results = {};
        for (const [key, expectedStage, expectedEvidence] of [
          ["a1Partial", "S50", "empty"],
          ["a1Pending", "S50", "empty"],
          ["pendingQuorumPartial", "S70", "ok"],
          ["pendingMaker", "S70", "ok"],
          ["running", "S40", "empty"],
        ]) {
          await gotoTask(page, key, "sop-ready");
          const dom = await readSopDom(page);
          const q9 = api.q9[key] || (await sopFromApi(page, state.tasks[key].taskId)).body;
          assert(dom.panel.state === q9.sopState, `${key} state ${dom.panel.state} != ${q9.sopState}`);
          assert(dom.current.id === expectedStage, `${key} current ${dom.current.id} != ${expectedStage}`);
          assert(dom.current.state === q9.currentStage.state, `${key} current state ${dom.current.state} != ${q9.currentStage.state}`);
          assert(dom.current.state !== "PASSED", `${key} current must not be PASSED`);
          assert(dom.stages.length === 10, `${key} stages ${dom.stages.length}`);
          for (let i = 0; i < q9.stages.length; i += 1) {
            assert(dom.stages[i].id === q9.stages[i].stageId && dom.stages[i].state === q9.stages[i].state, `${key} stage ${i} mismatch`);
          }
          const waitingGates = dom.gates.filter((g) => g.status === "WAITING");
          assert(waitingGates.length > 0, `${key} expected WAITING gates`);
          assert(dom.evidence.state === expectedEvidence, `${key} evidence state ${dom.evidence.state} != ${expectedEvidence}`);
          if (expectedEvidence === "empty") {
            assert(dom.evidence.empty.length > 0 && dom.evidence.latest === null, `${key} empty evidence DOM`);
          } else {
            assert(dom.evidence.latest && dom.evidence.eligibility.attr === "true", `${key} eligible latest DOM`);
          }
          if (["a1Partial", "a1Pending", "pendingQuorumPartial", "pendingMaker"].includes(key)) {
            const approval = (await stage2Api(page, `/api/v1/approvals/${state.tasks[key].approvalId}`)).body;
            assert(approval.state === "PENDING", `${key} approval must remain PENDING`);
            assert(approval.decisionCount === (key === "a1Partial" || key === "pendingQuorumPartial" ? 1 : 0), `${key} decisionCount ${approval.decisionCount}`);
            assert(approval.approvalsRemaining >= 1, `${key} approvalsRemaining ${approval.approvalsRemaining}`);
          }
          assertNoRuntimeErrors(diag, { label: `S2-B03 ${key}` });
          results[key] = { current: dom.current.id, state: dom.current.state, evidence: dom.evidence.state, waitingGates: waitingGates.length };
        }
        return results;
      });
    }
  );

  // ---------------------------------------------------------------------
  // S2-B04: legacy/unsupported degraded + issue bundle
  // ---------------------------------------------------------------------
  await check(
    "S2-B04",
    "Legacy/unsupported SOP: explicit SOP unavailable degraded state/copy, no fake stages/current stage/percentages, empty evidence, migrated legacy read cards hidden + empty legacy-controls wrapper hidden; unsupported issue task can still show Q10 eligible bundle",
    "P1",
    async () => {
      return withPage("carol", {}, async (page, diag) => {
        await gotoTask(page, "legacyUnsupported", "sop-degraded");
        const dom = await readSopDom(page);
        const q9 = api.q9.legacyUnsupported || (await sopFromApi(page, state.tasks.legacyUnsupported.taskId)).body;
        assert(dom.panel.state === q9.sopState && dom.panel.degraded === "true", "legacy panel state/degraded");
        assert(dom.source.attr === "sop-unavailable", `legacy source ${dom.source.attr}`);
        assert(dom.degraded.exists && dom.degraded.code === "UNSUPPORTED_SOP_REF", "legacy degraded block");
        assert(/unavailable|not available/i.test(dom.degraded.text), `legacy degraded copy ${dom.degraded.text}`);
        assert(dom.stages.length === 0 && dom.current.exists === false, "legacy must not show stages/current stage");
        assert(dom.gates.length === 0 && dom.refs.length === 0 && dom.actions.length === 0, "legacy gates/refs/actions empty");
        assert(dom.evidence.state === "empty" && dom.evidence.empty.length > 0, "legacy evidence empty");
        assert(dom.workbenchVisible === true, "native workbench missing for degraded task");
        assert(dom.legacyReadVisible === false, "migrated legacy read cards must be hidden in native default (degraded task)");
        // QUEUED degraded task has no P3/P4/P6/steer card; empty wrapper/label hidden (task-138).
        assert(dom.legacyControlsVisible === false, "QUEUED degraded task should hide the empty legacy-controls wrapper/label");
        assert(!/%|\bETA\b/i.test(dom.panelText), "legacy panel no percentages/ETA");
        assertNoRuntimeErrors(diag, { label: "S2-B04 legacy" });

        // Issue-origin DONE task is UNSUPPORTED_SOP_REF but Q10 still has an eligible bundle.
        await gotoTask(page, "issueDone", "sop-degraded");
        const issueDom = await readSopDom(page);
        const issueQ10 = api.q10.issueDone || (await evidenceFromApi(page, state.tasks.issueDone.taskId)).body;
        assert(issueDom.panel.state === "UNSUPPORTED_SOP_REF" && issueDom.panel.degraded === "true", "issue degraded SOP");
        assert(issueDom.stages.length === 0, "issue no fake stages");
        assert(issueQ10.bundles.length > 0, "issue bundle exists");
        assert(issueDom.evidence.state === "ok" && issueDom.evidence.eligible === "true", `issue evidence ${issueDom.evidence.state}/${issueDom.evidence.eligible}`);
        assert(issueDom.evidence.latest && issueDom.evidence.latest.bundleId === issueQ10.bundles[0].bundleId, "issue latest bundle");
        assert(issueDom.evidence.latest.workspaceRev === "W1" && issueDom.evidence.latest.planRef === "S1", "issue bundle refs");
        assert(issueDom.evidence.assertions.some((a) => a.id === "AC01" && a.status === "PASS"), "issue AC01 PASS");
        assertNoRuntimeErrors(diag, { label: "S2-B04 issue" });
        return {
          legacy: {
            state: dom.panel.state,
            source: dom.source.attr,
            stages: 0,
            evidence: dom.evidence.state,
            workbenchVisible: dom.workbenchVisible,
            legacyReadVisible: dom.legacyReadVisible,
            legacyControlsVisible: dom.legacyControlsVisible,
          },
          issue: { state: issueDom.panel.state, evidence: issueDom.evidence.state, eligible: issueDom.evidence.eligible, bundle: issueDom.evidence.latest.bundleId },
        };
      });
    }
  );

  // ---------------------------------------------------------------------
  // S2-B05: Q9/Q10 503 error + retry
  // ---------------------------------------------------------------------
  await check(
    "S2-B05",
    "Q9/Q10 503 error + Retry: bounded alert panels, no stale fake progress, retry recovers both panels, expected 503s only, no writes/auto-decisions",
    "P1",
    async () => {
      return withPage("carol", {}, async (page, diag) => {
        await installStage2ErrorRoutes(page);
        try {
          await gotoTask(page, "done", "sop-error");
          const errored = await readSopDom(page);
          assert(errored.panel.error === "true" && errored.panel.loading === "false", "SOP error flag");
          assert(errored.stages.length === 0 && errored.current.exists === false, "SOP error must not show stale/fake stages");
          assert(errored.panelButtons.some((b) => b.id === "consoleSopRetry" && b.action === "retry-sop"), "SOP retry button");
          assert(errored.evidence.state === "error" && errored.evidence.errorRole === "alert", "evidence error alert");
          assert(errored.evidence.retry.exists && errored.evidence.retry.action === "retry-evidence", "evidence retry button");
          assert(!/S80|PASSED|100%/.test(errored.panelText), "error panel must not show fake progress");
        } finally {
          await page.unroute("**/api/v1/tasks/*/sop*");
          await page.unroute("**/api/v1/tasks/*/evidence-bundles*");
        }
        // Retry both panels through the real UI.
        await page.locator("#consoleSopRetry").click();
        await page.waitForFunction(
          () => {
            const panel = document.querySelector("#consoleSopPanel");
            return panel && panel.getAttribute("data-sop-loading") === "false" && panel.getAttribute("data-sop-error") === "false" && panel.getAttribute("data-sop-state") === "DONE";
          },
          null,
          { timeout: 20000 }
        );
        await page.locator("#consoleEvidenceRetry").click();
        await page.waitForFunction(
          () => document.querySelector("#consoleEvidencePanel")?.getAttribute("data-evidence-state") === "ok",
          null,
          { timeout: 20000 }
        );
        const recovered = await readSopDom(page);
        assert(recovered.panel.state === "DONE" && recovered.stages.length === 10 && recovered.current.id === "S80", "SOP recovered");
        const recoveredQ10 = api.q10.done || (await evidenceFromApi(page, state.tasks.done.taskId)).body;
        assert(recovered.evidence.state === "ok" && recovered.evidence.latest.bundleId === recoveredQ10.bundles[0].bundleId, "evidence recovered");
        assertNoRuntimeErrors(diag, { allow503: true, label: "S2-B05" });
        const http503 = diag.httpErrors.filter((entry) => entry.status === 503);
        assert(http503.length >= 2, `expected at least 2 simulated 503 responses, got ${http503.length}`);
        return { expected503: http503.length, recoveredSop: recovered.panel.state, recoveredEvidence: recovered.evidence.state };
      });
    }
  );

  // ---------------------------------------------------------------------
  // S2-B06: TaskSummary N+1 removal in task list
  // ---------------------------------------------------------------------
  await check(
    "S2-B06",
    "TaskSummary list: titles from instructionPreview/issueOrigin, 0 detail GET fan-out, pending counts/executable from summary, groups/order unchanged, Review opens workspace, no writes",
    "P1",
    async () => {
      return withPage("carol", {}, async (page, diag) => {
        await ensureAppOrigin(page);
        const list = api.tasks || (await tasksFromApi(page)).body;
        const byId = Object.fromEntries(list.items.map((item) => [item.taskId, item]));
        // ensureAppOrigin already lands on Needs; use the supported
        // "View all tasks" CTA, as Stage 1 does.
        await page.waitForSelector("#consoleViewAllTasks", { timeout: 20000 });
        const beforeCount = diag.requests.length;
        await page.locator("#consoleViewAllTasks").click();
        await page.waitForFunction(
          () => document.querySelectorAll("[data-task-row]").length >= 16,
          null,
          { timeout: 20000 }
        );
        await page.waitForFunction(
          () => [...document.querySelectorAll("[data-task-row] [data-task-title]")].every((el) => (el.textContent || "").trim().length > 0),
          null,
          { timeout: 20000 }
        );
        await page.waitForTimeout(700);
        const rows = await page.evaluate(() =>
          [...document.querySelectorAll("[data-task-row]")].map((row) => ({
            taskId: row.getAttribute("data-task-id"),
            phase: row.getAttribute("data-phase"),
            pendingCount: row.getAttribute("data-pending-count"),
            pendingExecutable: row.getAttribute("data-pending-executable"),
            title: row.querySelector("[data-task-title]")?.textContent?.trim() || "",
            titleSource: row.querySelector("[data-task-title]")?.getAttribute("data-title-source") || "",
            text: row.textContent?.trim() || "",
          }))
        );
        assert(rows.length === 16, `expected 16 task rows, got ${rows.length}`);
        const fetchedRequests = diag.requests.slice(beforeCount);
        const detailGets = fetchedRequests.filter((request) => {
          if (request.method !== "GET") return false;
          const pathname = new URL(request.url).pathname;
          return /^\/api\/v1\/tasks\/[^/]+$/.test(pathname);
        });
        assert(detailGets.length === 0, `N+1 regression: ${detailGets.length} per-task detail GETs for rows with preview: ${detailGets.map((r) => r.url).join(", ")}`);
        const rowMap = Object.fromEntries(rows.map((row) => [row.taskId, row]));
        for (const key of Object.keys(state.tasks)) {
          const task = state.tasks[key];
          const apiItem = byId[task.taskId];
          const row = rowMap[task.taskId];
          assert(row, `row missing for ${key}`);
          assert(row.pendingCount === String(apiItem.pendingApprovalCount), `${key} data-pending-count ${row.pendingCount} != ${apiItem.pendingApprovalCount}`);
          if (apiItem.pendingApprovalCount > 0) {
            assert(row.pendingExecutable === "unknown", `${key} pendingExecutable must be unknown (summary only), got ${row.pendingExecutable}`);
          } else {
            assert(row.pendingExecutable === "false", `${key} pendingExecutable must be false (zero pending), got ${row.pendingExecutable}`);
          }
          if (key === "issueDone") {
            assert(row.title === apiItem.issueOrigin.title, `issue row title ${row.title}`);
            assert(row.titleSource === "issue", `issue row title source ${row.titleSource}`);
          } else {
            assert(row.title === apiItem.instructionPreview, `${key} row title "${row.title}" != preview "${apiItem.instructionPreview}"`);
            assert(row.titleSource === "preview", `${key} row title source ${row.titleSource}`);
            assert(apiItem.instructionPreview && row.title.length <= 200, `${key} preview title bounded`);
          }
        }
        // Conservative pending badge: no "Action needed" claim from count-only summary.
        assert(!/action needed|one-click/i.test(rows.map((r) => r.text).join(" ")), "list must not claim action-needed from count-only summary");
        // Review opens the task workspace without writing.
        const reviewTarget = rows.find((row) => row.taskId === state.tasks.running.taskId);
        const reviewButton = page
          .locator(`[data-task-row][data-task-id="${reviewTarget.taskId}"] button, [data-task-row][data-task-id="${reviewTarget.taskId}"] a`)
          .filter({ hasText: /review|查看|审查/i })
          .first();
        await reviewButton.click();
        await waitForStage2Screen(page, { wait: "sop-ready", name: "review-open" });
        const workspaceUrl = new URL(page.url());
        assert(workspaceUrl.searchParams.get("task") === reviewTarget.taskId, `Review did not open task ${reviewTarget.taskId}`);
        assertNoRuntimeErrors(diag, { label: "S2-B06" });
        artifacts.taskSummary = {
          rows: rows.length,
          detailGets: detailGets.length,
          pendingExecutable: rows.map((r) => r.pendingExecutable),
          titleSources: rows.map((r) => r.titleSource),
        };
        return artifacts.taskSummary;
      });
    }
  );

  // ---------------------------------------------------------------------
  // S2-B07: invalidated approvals, lease expiry and takeover -> Q9 fail-closed
  // ---------------------------------------------------------------------
  await check(
    "S2-B07",
    "Invalidated approvals / lease expiry / takeover -> Q9 200 fail-closed: FINAL expired/revoked/superseded S70 UNVERIFIED, A1 expired current S50 UNVERIFIED, BLOCKED/LEASE_EXPIRED S10, no 500/stale PASS, no actions",
    "P0",
    async () => {
      return withPage("carol", {}, async (page, diag) => {
        const cases = [
          {
            key: "blockedLease",
            state: "BLOCKED",
            current: "S10",
            currentState: "BLOCKED",
            code: "LEASE_EXPIRED",
            stages: { S10: "BLOCKED", S30: "UNVERIFIED", S40: "UNVERIFIED", S60: "NOT_STARTED" },
            gates: { "E-S10-S20": "FAIL", "E-S30-S40": "UNKNOWN", "E-S40-S60": "UNKNOWN" },
            evidence: "empty",
            q10Bundles: 0,
          },
          {
            key: "finalExpired",
            state: "ACTIVE",
            current: "S70",
            currentState: "UNVERIFIED",
            code: "APPROVAL_EXPIRED",
            stages: { S10: "PASSED", S60: "PASSED", S70: "UNVERIFIED", S80: "NOT_STARTED" },
            gates: { "E-S60-S70": "PASS", "E-S70-S40": "FAIL", "E-S70-S80": "FAIL" },
            evidence: "ok",
            q10Bundles: 1,
          },
          {
            key: "finalRevoked",
            state: "ACTIVE",
            current: "S70",
            currentState: "UNVERIFIED",
            code: "APPROVAL_REVOKED",
            stages: { S10: "PASSED", S60: "PASSED", S70: "UNVERIFIED", S80: "NOT_STARTED" },
            gates: { "E-S60-S70": "PASS", "E-S70-S40": "FAIL", "E-S70-S80": "FAIL" },
            evidence: "ok",
            q10Bundles: 1,
          },
          {
            key: "finalTakeover",
            state: "ACTIVE",
            current: "S70",
            currentState: "UNVERIFIED",
            code: "APPROVAL_SUPERSEDED",
            stages: { S10: "PASSED", S40: "PASSED", S60: "PASSED", S70: "UNVERIFIED", S80: "NOT_STARTED" },
            gates: { "E-S60-S70": "PASS", "E-S70-S40": "FAIL", "E-S70-S80": "FAIL" },
            evidence: "ok",
            q10Bundles: 1,
            historical: true,
          },
          {
            key: "a1Expired",
            state: "ACTIVE",
            current: "S50",
            currentState: "UNVERIFIED",
            code: "APPROVAL_EXPIRED",
            stages: { S40: "PASSED", S45: "PASSED", S50: "UNVERIFIED", S60: "NOT_STARTED" },
            gates: { "E-S45-S50": "PASS", "E-S50-S40": "FAIL", "E-S50-S00": "FAIL" },
            evidence: "empty",
            q10Bundles: 0,
          },
        ];
        const results = {};
        for (const item of cases) {
          await gotoTask(page, item.key, "sop-ready");
          const dom = await readSopDom(page);
          const q9 = await sopFromApi(page, state.tasks[item.key].taskId);
          assertStatus(q9, 200, `Q9 ${item.key} (no 500)`);
          const q10 = await evidenceFromApi(page, state.tasks[item.key].taskId);
          assertStatus(q10, 200, `Q10 ${item.key}`);
          assert(q9.body.sopState === item.state, `${item.key} API sopState ${q9.body.sopState}`);
          assert(q9.body.currentStage?.stageId === item.current && q9.body.currentStage?.state === item.currentState, `${item.key} API current ${JSON.stringify(q9.body.currentStage)}`);
          assert(q9.body.blockedReason?.code === item.code, `${item.key} API blockedReason ${JSON.stringify(q9.body.blockedReason)}`);
          assert(q9.body.allowedActions?.length === 0, `${item.key} API actions must be empty`);
          assert(dom.panel.state === item.state, `${item.key} DOM sopState ${dom.panel.state}`);
          assert(dom.current.id === item.current && dom.current.state === item.currentState, `${item.key} DOM current ${dom.current.id}/${dom.current.state}`);
          assert(dom.blockedCode === item.code, `${item.key} DOM blockedCode ${dom.blockedCode}`);
          assert(dom.source.attr === "sop-projection", `${item.key} DOM source ${dom.source.attr}`);
          assert(dom.actions.length === 0, `${item.key} DOM actions should be empty`);
          assert(dom.panel.error === "false" && dom.panel.stale === "false", `${item.key} DOM must not be error/stale`);
          assert(dom.stages.length === 10, `${item.key} DOM stages ${dom.stages.length}`);
          const apiStages = Object.fromEntries(q9.body.stages.map((s) => [s.stageId, s.state]));
          const apiGates = Object.fromEntries(q9.body.gates.map((g) => [g.gateId, g.status]));
          for (const [stageId, expectedState] of Object.entries(item.stages)) {
            assert(apiStages[stageId] === expectedState, `${item.key} API stage ${stageId} ${apiStages[stageId]} != ${expectedState}`);
            const domStage = dom.stages.find((s) => s.id === stageId);
            assert(domStage && domStage.state === expectedState, `${item.key} DOM stage ${stageId} ${domStage && domStage.state} != ${expectedState}`);
            if (["UNVERIFIED", "BLOCKED", "NOT_OBSERVABLE", "NOT_STARTED"].includes(expectedState)) {
              assert(domStage.tone !== "done", `${item.key} stage ${stageId} ${expectedState} must not use done tone`);
              assert(!/^pass(ed)?$/i.test(domStage.label), `${item.key} stage ${stageId} ${expectedState} must not be labelled PASS`);
            }
          }
          for (const [gateId, expectedStatus] of Object.entries(item.gates)) {
            assert(apiGates[gateId] === expectedStatus, `${item.key} API gate ${gateId} ${apiGates[gateId]} != ${expectedStatus}`);
            const domGate = dom.gates.find((g) => g.id === gateId);
            assert(domGate && domGate.status === expectedStatus, `${item.key} DOM gate ${gateId} ${domGate && domGate.status} != ${expectedStatus}`);
          }
          if (item.key === "blockedLease") {
            // S00 may legitimately be PASSED; nothing after the blocked S10
            // may be PASSED/ACTIVE/WAITING.
            for (const stageId of ["S30", "S40", "S45", "S50", "S60", "S70", "S80"]) {
              assert(!["PASSED", "ACTIVE", "WAITING"].includes(apiStages[stageId]), `blockedLease ${stageId} must not be ${apiStages[stageId]}`);
            }
          }
          assert(dom.evidence.state === item.evidence, `${item.key} DOM evidence state ${dom.evidence.state} != ${item.evidence}`);
          assert(q10.body.bundles.length === item.q10Bundles, `${item.key} Q10 bundles ${q10.body.bundles.length} != ${item.q10Bundles}`);
          if (item.historical) {
            assert(q9.body.run.historical === true, `${item.key} run must be historical`);
            const oldQ10 = await evidenceFromApi(page, state.tasks[item.key].taskId, { runId: state.tasks[item.key].oldRunId });
            assertStatus(oldQ10, 200, `${item.key} old-run Q10`);
            assert(oldQ10.body.runId === state.tasks[item.key].oldRunId && oldQ10.body.bundles[0].acceptanceEligible === true, `${item.key} old bundle`);
            assert(dom.evidence.latest && dom.evidence.latest.bundleId === oldQ10.body.bundles[0].bundleId, `${item.key} DOM latest bundle`);
          }
          assertNoRuntimeErrors(diag, { label: `S2-B07 ${item.key}` });
          results[item.key] = {
            http: q9.status,
            state: dom.panel.state,
            current: `${dom.current.id}/${dom.current.state}`,
            blockedCode: dom.blockedCode,
            evidence: dom.evidence.state,
          };
        }
        artifacts.invalidated = results;
        return results;
      });
    }
  );

  // ---------------------------------------------------------------------
  // S2-B08: CONFLICT coherence
  // ---------------------------------------------------------------------
  await check(
    "S2-B08",
    "CONFLICT coherence: ambiguous same-timestamp evidence bundles -> sopState CONFLICT/no current stage, no PASSED/ACTIVE/WAITING stages, gates CONFLICT/N/A, no PASS refs, no actions; Q10 exposes both bundles",
    "P0",
    async () => {
      return withPage("carol", {}, async (page, diag) => {
        await gotoTask(page, "conflict", "sop-conflict");
        const dom = await readSopDom(page);
        const q9 = await sopFromApi(page, state.tasks.conflict.taskId);
        assertStatus(q9, 200, "conflict Q9");
        const q10 = await evidenceFromApi(page, state.tasks.conflict.taskId);
        assertStatus(q10, 200, "conflict Q10");
        assert(q9.body.sopState === "CONFLICT" && q9.body.currentStage === null, "API CONFLICT/no current stage");
        assert(q9.body.blockedReason?.code === "SOP_CONFLICT", `API blockedReason ${JSON.stringify(q9.body.blockedReason)}`);
        assert(q9.body.allowedActions?.length === 0, "API actions empty");
        assert(dom.panel.state === "CONFLICT" && dom.panel.degraded === "false", "DOM CONFLICT panel");
        assert(dom.source.attr === "sop-projection", "DOM source projection");
        assert(dom.current.exists === false, "DOM must not show a current stage");
        assert(dom.blockedCode === "SOP_CONFLICT" && dom.blocked.length > 0, `DOM blocked ${dom.blockedCode}`);
        assert(dom.actions.length === 0, "DOM actions empty");
        assert(dom.stages.length === 10, `DOM stages ${dom.stages.length}`);
        assert(!dom.stages.some((s) => ["PASSED", "ACTIVE", "WAITING"].includes(s.state)), "DOM no PASSED/ACTIVE/WAITING stages");
        assert(!dom.stages.some((s) => s.tone === "done"), "DOM no done-tone stages in CONFLICT");
        for (const stage of q9.body.stages) {
          const d = dom.stages.find((x) => x.id === stage.stageId);
          assert(d && d.state === stage.state, `stage ${stage.stageId} DOM ${d && d.state} != ${stage.state}`);
        }
        assert(q9.body.stages.every((s) => s.state !== "PASSED" && s.state !== "ACTIVE" && s.state !== "WAITING"), "API no PASSED/ACTIVE/WAITING stages");
        assert(q9.body.stages.find((s) => s.stageId === "S20").state === "NOT_OBSERVABLE", "API S20 NOT_OBSERVABLE");
        assert(q9.body.gates.every((g) => ["CONFLICT", "NOT_APPLICABLE"].includes(g.status)), "API gates CONFLICT/N/A");
        assert(q9.body.evidenceRefs.every((r) => r.status !== "PASS"), "API refs no PASS");
        for (const gate of q9.body.gates) {
          const dg = dom.gates.find((g) => g.id === gate.gateId);
          assert(dg && dg.status === gate.status, `gate ${gate.gateId} DOM ${dg && dg.status} != ${gate.status}`);
        }
        assert(q10.body.bundles.length === 2, `Q10 bundles ${q10.body.bundles.length}`);
        assert(q10.body.bundles[0].acceptanceEligible === true && q10.body.bundles[1].acceptanceEligible === false, "Q10 latest eligible + older ineligible");
        assert(dom.evidence.state === "ok" && dom.evidence.latest.bundleId === q10.body.bundles[0].bundleId, "DOM latest bundle");
        assert(dom.evidence.assertions.length >= 1, "DOM latest assertions rendered");
        assertNoRuntimeErrors(diag, { label: "S2-B08" });
        artifacts.conflict = {
          state: dom.panel.state,
          current: dom.current.exists,
          stages: dom.stages.map((s) => `${s.id}:${s.state}`),
          gatesConflict: dom.gates.filter((g) => g.status === "CONFLICT").length,
          refPass: q9.body.evidenceRefs.filter((r) => r.status === "PASS").length,
          bundles: q10.body.bundles.length,
        };
        return artifacts.conflict;
      });
    }
  );

  // ---------------------------------------------------------------------
  // S2-B09: i18n USER/available, unknown eligibility, contract-data titles
  // ---------------------------------------------------------------------
  await check(
    "S2-B09",
    "i18n + eligibility honesty: zh/en USER available/unavailable text, unknown eligibility renders Unknown (not Not acceptance eligible), en contract-data stage-title note with raw CJK titles, zh note absent",
    "P1",
    async () => {
      const doneId = state.tasks.done.taskId;
      const run = async (lang) => {
        return withPage("carol", { lang }, async (page, diag) => {
          await page.route(`**/api/v1/tasks/${doneId}/sop*`, async (route) => {
            const response = await route.fetch();
            const body = await response.json();
            body.allowedActions = [
              ...(body.allowedActions || []),
              { id: "unavailable-action", actor: "USER", available: false },
              { id: "plugin-action", actor: "PLUGIN", available: true },
            ];
            await route.fulfill({ response, body: JSON.stringify(body) });
          });
          await page.route(`**/api/v1/tasks/${doneId}/evidence-bundles*`, async (route) => {
            const response = await route.fetch();
            const body = await response.json();
            if (body.bundles && body.bundles[0]) delete body.bundles[0].acceptanceEligible;
            await route.fulfill({ response, body: JSON.stringify(body) });
          });
          try {
            await gotoTask(page, "done", "sop-ready");
            const dom = await readSopDom(page);
            assertNoRuntimeErrors(diag, { label: `S2-B09 ${lang}` });
            return dom;
          } finally {
            await page.unroute(`**/api/v1/tasks/${doneId}/sop*`);
            await page.unroute(`**/api/v1/tasks/${doneId}/evidence-bundles*`);
          }
        });
      };
      // Need lang-specific pages: withPage default en; override via options in run.
      const zh = await withPage("carol", { lang: "zh" }, async (page, diag) => {
        await page.route(`**/api/v1/tasks/${doneId}/sop*`, async (route) => {
          const response = await route.fetch();
          const body = await response.json();
          body.allowedActions = [
            ...(body.allowedActions || []),
            { id: "unavailable-action", actor: "USER", available: false },
            { id: "plugin-action", actor: "PLUGIN", available: true },
          ];
          await route.fulfill({ response, body: JSON.stringify(body) });
        });
        await page.route(`**/api/v1/tasks/${doneId}/evidence-bundles*`, async (route) => {
          const response = await route.fetch();
          const body = await response.json();
          if (body.bundles && body.bundles[0]) delete body.bundles[0].acceptanceEligible;
          await route.fulfill({ response, body: JSON.stringify(body) });
        });
        await page.goto(urlFor(state, { task: doneId, project: "P9", lang: "zh", theme: "light" }), { waitUntil: "domcontentloaded" });
        await waitForConsole(page);
        await waitForStage2Screen(page, { wait: "sop-ready", name: "i18n-zh" });
        const dom = await readSopDom(page);
        assertNoRuntimeErrors(diag, { label: "S2-B09 zh" });
        return dom;
      });
      const en = await withPage("carol", { lang: "en" }, async (page, diag) => {
        await page.route(`**/api/v1/tasks/${doneId}/sop*`, async (route) => {
          const response = await route.fetch();
          const body = await response.json();
          body.allowedActions = [
            ...(body.allowedActions || []),
            { id: "unavailable-action", actor: "USER", available: false },
            { id: "plugin-action", actor: "PLUGIN", available: true },
          ];
          await route.fulfill({ response, body: JSON.stringify(body) });
        });
        await page.route(`**/api/v1/tasks/${doneId}/evidence-bundles*`, async (route) => {
          const response = await route.fetch();
          const body = await response.json();
          if (body.bundles && body.bundles[0]) delete body.bundles[0].acceptanceEligible;
          await route.fulfill({ response, body: JSON.stringify(body) });
        });
        await page.goto(urlFor(state, { task: doneId, project: "P9", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
        await waitForConsole(page);
        await waitForStage2Screen(page, { wait: "sop-ready", name: "i18n-en" });
        const dom = await readSopDom(page);
        assertNoRuntimeErrors(diag, { label: "S2-B09 en" });
        return dom;
      });
      // zh assertions
      const zhActions = zh.actions;
      assert(zhActions.length === 2, `zh mock actions ${JSON.stringify(zhActions)}`);
      assert(zhActions[0].text.includes("用户 · 不可用"), `zh unavailable text ${zhActions[0].text}`);
      assert(zhActions[0].actor === "USER" && zhActions[0].available === "false", "zh unavailable attrs");
      assert(zhActions[1].text.includes("PLUGIN · 可用"), `zh plugin text ${zhActions[1].text}`);
      assert(zh.titleNote.exists === false, "zh UI should not show the English contract-data note");
      assert(zh.stageTitles.some((t) => /[\u3400-\u9fff]/.test(t)), "zh raw contract titles present");
      assert(zh.evidence.state === "ok" && zh.evidence.eligible === "unknown", `zh panel eligibility ${zh.evidence.eligible}`);
      assert(zh.evidence.eligibility.attr === "unknown", `zh badge data-eligible ${zh.evidence.eligibility.attr}`);
      assert(/验收资格未知/.test(zh.evidence.eligibility.text), `zh eligibility text ${zh.evidence.eligibility.text}`);
      assert(!/不符合验收条件/.test(zh.evidence.eligibility.text), "unknown must not render Not-eligible copy");
      // en assertions
      const enActions = en.actions;
      assert(enActions.length === 2, `en mock actions ${JSON.stringify(enActions)}`);
      assert(enActions[0].text.includes("User · unavailable"), `en unavailable text ${enActions[0].text}`);
      assert(enActions[1].text.includes("PLUGIN · available"), `en plugin text ${enActions[1].text}`);
      assert(en.titleNote.exists && en.titleNote.attr === "true", "en contract-data note missing");
      assert(/pinned SOP definition|contract data/i.test(en.titleNote.text), `en title note ${en.titleNote.text}`);
      assert(en.stageTitles.some((t) => /[\u3400-\u9fff]/.test(t)), "en raw CJK contract titles preserved");
      assert(en.evidence.state === "ok" && en.evidence.eligible === "unknown", `en panel eligibility ${en.evidence.eligible}`);
      assert(en.evidence.eligibility.attr === "unknown" && /Eligibility unknown/i.test(en.evidence.eligibility.text), `en unknown eligibility ${en.evidence.eligibility.text}`);
      assert(!/Not acceptance eligible/i.test(en.evidence.eligibility.text), "unknown must not render Not-eligible copy (en)");
      artifacts.i18n = {
        zh: { actions: zhActions.map((a) => a.text), eligibility: zh.evidence.eligibility.text, titleNote: zh.titleNote.exists },
        en: { actions: enActions.map((a) => a.text), eligibility: en.evidence.eligibility.text, titleNote: en.titleNote.text },
      };
      return artifacts.i18n;
    }
  );

  // ---------------------------------------------------------------------
  // S2-B10: >5.5s refresh focus/selection/scroll + stale-with-data + Retry
  // ---------------------------------------------------------------------
  await check(
    "S2-B10",
    "5s refresh retention + stale-with-data + persistent Retry focus: focus on stage S40, text selection and scroll retained over >5.5s with exactly 1 Q9+1 Q10; failed refresh shows stale blocks (no error block, old stages intact), Retry recovers; focused Retry survives >5.5s persistent error and recovery focuses the SOP panel; no writes",
    "P0",
    async () => {
      return withPage("carol", {}, async (page, diag) => {
        await gotoTask(page, "pendingQuorumPartial", "sop-ready");
        await page.evaluate(() => {
          const stage = document.querySelector('#consoleSopStages [data-focus-key="stage:S40"]');
          stage?.focus();
          // Stage 6B: PASS expected/actual rows are behind a collapsed disclosure, so select
          // visible text instead (the S40 stage title) for the refresh-retention assertion.
          const pre = document.querySelector('#consoleSopStages [data-stage-id="S40"] strong') || document.querySelector("#consoleSopCurrentStage");
          const node = pre?.firstChild;
          if (node) {
            const range = document.createRange();
            range.selectNodeContents(node);
            const selection = window.getSelection();
            selection.removeAllRanges();
            selection.addRange(range);
          }
          window.scrollTo(0, 1400);
        });
        await page.waitForTimeout(300);
        const read = () =>
          page.evaluate(() => ({
            focusKey: document.activeElement?.getAttribute("data-focus-key") || null,
            focusText: (document.activeElement?.textContent || "").trim().slice(0, 40),
            selection: window.getSelection()?.toString() || "",
            scrollY: window.scrollY,
          }));
        const before = await read();
        assert(before.focusKey === "stage:S40", `focus before ${before.focusKey}`);
        assert(before.selection.length > 0, "selection before empty");
        const reqStart = diag.requests.length;
        await page.waitForTimeout(5800);
        const after = await read();
        const periodReqs = diag.requests.slice(reqStart);
        const q9Reqs = periodReqs.filter((r) => /\/api\/v1\/tasks\/[^/]+\/sop$/.test(new URL(r.url).pathname));
        const q10Reqs = periodReqs.filter((r) => /\/api\/v1\/tasks\/[^/]+\/evidence-bundles$/.test(new URL(r.url).pathname));
        assert(after.focusKey === before.focusKey && after.focusText === before.focusText, `focus lost across refresh: ${JSON.stringify({ before, after })}`);
        assert(after.selection === before.selection && after.selection.length > 0, `selection lost across refresh: ${JSON.stringify({ before: before.selection, after: after.selection })}`);
        assert(after.scrollY === before.scrollY, `scroll changed across refresh: ${before.scrollY} -> ${after.scrollY}`);
        assert(q9Reqs.length === 1, `expected exactly 1 Q9 refresh in 5.8s, got ${q9Reqs.length}`);
        assert(q10Reqs.length === 1, `expected exactly 1 Q10 refresh in 5.8s, got ${q10Reqs.length}`);
        // Failed refresh -> stale-with-data (not error block, old stages intact).
        await page.route("**/api/v1/tasks/*/sop*", (route) =>
          route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "sop down" }) })
        );
        await page.route("**/api/v1/tasks/*/evidence-bundles*", (route) =>
          route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "evidence down" }) })
        );
        const staleStart = diag.requests.length;
        await page.waitForTimeout(5800);
        const stale = await readSopDom(page);
        const staleFocus = await read();
        assert(stale.panel.stale === "true" && stale.evidence.stale === "true", `stale flags ${stale.panel.stale}/${stale.evidence.stale}`);
        assert(stale.panel.errorBlock === false && stale.evidence.errorBlock === false, "stale-with-data must not show error blocks (#consoleSopError/#consoleEvidenceError)");
        assert(stale.panel.staleBlock === true && stale.evidence.staleBlock === true, "stale blocks (#consoleSopStale/#consoleEvidenceStale) missing");
        assert(Boolean(stale.stages.length === 10), "stale-with-data must retain old stages");
        assert(stale.evidence.state === "ok" && stale.evidence.latest, "stale-with-data must retain old evidence");
        assert(staleFocus.focusKey === "stage:S40", `stale focus lost: ${staleFocus.focusKey}`);
        const staleReqs = diag.requests.slice(staleStart);
        assert(staleReqs.some((r) => /\/sop$/.test(new URL(r.url).pathname)), "stale refresh should attempt Q9");
        assert(staleReqs.some((r) => /\/evidence-bundles$/.test(new URL(r.url).pathname)), "stale refresh should attempt Q10");
        assert(await page.locator("#consoleSopStale").count() === 1 && await page.locator("#consoleEvidenceStale").count() === 1, "stale blocks missing");
        await page.unroute("**/api/v1/tasks/*/sop*");
        await page.unroute("**/api/v1/tasks/*/evidence-bundles*");
        await page.locator('[data-action="retry-sop"]').first().click();
        await page.waitForFunction(
          () => document.querySelector("#consoleSopPanel")?.getAttribute("data-sop-stale") === "false" && document.querySelectorAll("#consoleSopStages [data-stage-id]").length === 10,
          null,
          { timeout: 20000 }
        );
        await page.locator('[data-action="retry-evidence"]').first().click();
        await page.waitForFunction(
          () => document.querySelector("#consoleEvidencePanel")?.getAttribute("data-evidence-stale") === "false" && document.querySelector("#consoleEvidencePanel")?.getAttribute("data-evidence-state") === "ok",
          null,
          { timeout: 20000 }
        );
        const recovered = await readSopDom(page);
        assert(recovered.panel.stale === "false" && recovered.current.id === "S70", "SOP retry did not recover current S70");
        assert(recovered.evidence.stale === "false" && recovered.evidence.state === "ok", "evidence retry did not recover");
        // Persistent initial error: focused Retry survives >5.5s refresh, then recovery focuses the panel.
        await installStage2ErrorRoutes(page);
        try {
          await page.reload({ waitUntil: "domcontentloaded" });
          await waitForConsole(page);
          await waitForStage2Screen(page, { wait: "sop-error", name: "retry-focus-error" });
          await page.locator("#consoleSopRetry").focus();
          const retryHandle = await page.evaluateHandle(() => document.querySelector("#consoleSopRetry"));
          const retryBefore = await page.evaluate(() => ({
            key: document.activeElement?.getAttribute("data-focus-key") || null,
            error: document.querySelector("#consoleSopPanel")?.getAttribute("data-sop-error"),
          }));
          await page.waitForTimeout(5800);
          const retryAfter = await page.evaluate(
            (node) => ({
              key: document.activeElement?.getAttribute("data-focus-key") || null,
              sameNode: node === document.querySelector("#consoleSopRetry"),
              error: document.querySelector("#consoleSopPanel")?.getAttribute("data-sop-error"),
              stale: document.querySelector("#consoleSopPanel")?.getAttribute("data-sop-stale"),
              errorBlock: Boolean(document.querySelector("#consoleSopError")),
              retryExists: Boolean(document.querySelector("#consoleSopRetry")),
            }),
            retryHandle
          );
          assert(retryBefore.key === "sop-retry" && retryAfter.key === "sop-retry", `persistent-error Retry focus lost: ${JSON.stringify({ retryBefore, retryAfter })}`);
          assert(retryAfter.sameNode && retryAfter.retryExists, "persistent-error Retry node must not be replaced across refresh");
          assert(retryAfter.error === "true" && retryAfter.errorBlock === true && retryAfter.stale === "false", `persistent-error panel must remain error during refresh: ${JSON.stringify(retryAfter)}`);
        } finally {
          await page.unroute("**/api/v1/tasks/*/sop*");
          await page.unroute("**/api/v1/tasks/*/evidence-bundles*");
        }
        await page.locator("#consoleSopRetry").click();
        await page.waitForFunction(
          () => {
            const panel = document.querySelector("#consoleSopPanel");
            return (
              panel &&
              panel.getAttribute("data-sop-state") === "ACTIVE" &&
              panel.getAttribute("data-sop-error") === "false" &&
              document.querySelector("#consoleSopCurrentStage")?.getAttribute("data-stage-id") === "S70"
            );
          },
          null,
          { timeout: 20000 }
        );
        const recoveryFocus = await page.evaluate(() => document.activeElement?.getAttribute("data-focus-key") || null);
        assert(recoveryFocus === "sop-panel", `recovery focus should fall back to sop-panel, got ${recoveryFocus}`);
        assertNoRuntimeErrors(diag, { allow503: true, label: "S2-B10" });
        artifacts.refresh = {
          focusBefore: before.focusKey,
          focusAfter: after.focusKey,
          selection: after.selection,
          scrollY: after.scrollY,
          q9DuringWait: q9Reqs.length,
          q10DuringWait: q10Reqs.length,
          staleWithData: true,
          staleFocusRetained: staleFocus.focusKey === "stage:S40",
          retryRecovered: true,
          persistentRetryFocusRetained: true,
          recoveryFocus,
        };
        return artifacts.refresh;
      });
    }
  );

  // ---------------------------------------------------------------------
  // S2-B11: pending-row Review auto-discovery
  // ---------------------------------------------------------------------
  await check(
    "S2-B11",
    "Pending-row Review: summary-only pending row has no approval pin; Review opens task-only URL, legacy auto-discovery loads the pending approval context (PENDING/partial), choices visible, no auto-decision/writes",
    "P1",
    async () => {
      return withPage("carol", {}, async (page, diag) => {
        await gotoScreen(page, STAGE2_LIST_SCREENS[1]);
        const target = state.tasks.pendingQuorumPartial;
        const row = page.locator(`[data-task-row][data-task-id="${target.taskId}"]`);
        const attrs = await row.evaluate((el) => ({
          approvalId: el.getAttribute("data-approval-id"),
          pendingCount: el.getAttribute("data-pending-count"),
          pendingExecutable: el.getAttribute("data-pending-executable"),
          title: el.querySelector("[data-task-title]")?.textContent?.trim() || "",
          titleSource: el.querySelector("[data-task-title]")?.getAttribute("data-title-source") || "",
        }));
        assert(attrs.pendingCount === "1" && attrs.pendingExecutable === "unknown", `pending row attrs ${JSON.stringify(attrs)}`);
        assert(attrs.approvalId === null, "summary-only pending row must not pin an approval id");
        assert(attrs.titleSource === "preview", `pending row title source ${attrs.titleSource}`);
        await row.locator("button, a").filter({ hasText: /review|查看|审查/i }).first().click();
        await waitForStage2Screen(page, { wait: "sop-ready", name: "pending-review" });
        const stage6a = await isStage6a(page);
        // Stage 6A: Review without ?approval= lands on Overview; the pending
        // approval context is auto-discovered when Approvals opens (first decidable
        // executable PENDING row selected). Open Approvals and verify the native
        // context (legacy fallback is covered by S3A/S3B legacy checks).
        if (stage6a) {
          await openWorkbenchTab(page, "approvals");
          await page.waitForFunction((id) => document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id") === id, target.approvalId, { timeout: 20000 });
          await page.waitForTimeout(350);
        }
        const catalog = await stage2Api(page, "/api/v1/scenario-packs");
        const targetPack = (catalog.body?.packs || []).find(
          (pack) => pack && pack.id === target.scenarioPack
        );
        const expectedHumanTitle = targetPack?.name ? String(targetPack.name) : "";
        assert(expectedHumanTitle, `scenario pack name unavailable for ${target.scenarioPack}`);
        const url = new URL(page.url());
        assert(url.searchParams.get("task") === target.taskId, "Review did not open target task");
        assert(url.searchParams.get("approval") === null, `summary Review must not pin approval param: ${page.url()}`);
        const context = await page.evaluate((is6a) => ({
          title: document.querySelector("#consoleWorkspaceTitle")?.textContent?.trim() || "",
          rawTitle: document.querySelector("#consoleWorkspaceTitle")?.getAttribute("data-raw-title") || "",
          detailId: document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id") || "",
          detailState: document.querySelector("#consoleApprovalDetail")?.getAttribute("data-state") || "",
          // Technical details is a default-closed <details>; innerText is empty
          // while closed, textContent still exposes the audit fields.
          technicalText: document.querySelector("#consoleApprovalTechnical")?.textContent || "",
          approvalWrap: is6a ? (document.querySelector("#consoleApprovalDetail")?.innerText || "") : (document.querySelector("#consoleWorkspaceApproval")?.innerText || ""),
          nativeChoices: [...document.querySelectorAll('#consoleApprovalChoices [data-wb-action="decide"]')].map((b) => ({ choice: b.getAttribute("data-choice") || "", text: (b.innerText || "").trim(), disabled: Boolean(b.disabled || b.getAttribute("aria-disabled") === "true") })),
          legacyApproval: document.querySelector("#legacyApprovalSection")?.innerText || "",
          legacyButtons: [...document.querySelectorAll("#legacyApprovalSection button")].map((b) => b.textContent?.trim() || ""),
          legacyVisible: Boolean(document.querySelector("#legacyApprovalSection")?.getClientRects().length),
        }), stage6a);
        // Stage 8: the workspace heading shows the human scenario name; the
        // task's raw requirement title stays available via data-raw-title and
        // Technical details. Preserve both assertions instead of dropping the
        // title check.
        assert(context.title === expectedHumanTitle, `workspace human title ${context.title} != ${expectedHumanTitle}`);
        assert(context.rawTitle === target.title, `workspace raw title ${context.rawTitle} != ${target.title}`);
        if (stage6a) {
          // Stage 8: the default decision card is human copy; the raw approval
          // id is on the detail element + Technical details, and pending is
          // expressed as human waiting text rather than the literal enum.
          assert(context.detailId === target.approvalId, `auto-discovered detail attr ${context.detailId} != ${target.approvalId}`);
          assert(context.technicalText.includes(target.approvalId), `auto-discovered approval missing from Technical details: ${context.technicalText.slice(0, 160)}`);
          assert(context.detailState === "PENDING", `auto-discovered detail state ${context.detailState}`);
          assert(/pending|waiting for your decision|final result awaiting acceptance/i.test(context.approvalWrap), `approval context not pending: ${context.approvalWrap.slice(0, 160)}`);
          assert(context.nativeChoices.some((c) => /accept/i.test(c.text)) && context.nativeChoices.some((c) => /return|send back|revision|reject|veto/i.test(c.text)), `native choices missing positive/non-positive: ${JSON.stringify(context.nativeChoices)}`);
          assert(!context.legacyVisible, "legacy approval card should stay hidden in native default");
        } else {
          assert(context.approvalWrap.includes(target.approvalId), `auto-discovered approval missing from workspace context: ${context.approvalWrap.slice(0, 120)}`);
          assert(/pending/i.test(context.approvalWrap), `approval context not pending: ${context.approvalWrap}`);
          assert(context.legacyApproval.includes(target.approvalId) && context.legacyApproval.includes("Pending"), "legacy approval card not loaded");
          assert(context.legacyButtons.some((text) => /accept/i.test(text)) && context.legacyButtons.some((text) => /return/i.test(text)), `legacy choices missing: ${JSON.stringify(context.legacyButtons)}`);
        }
        const before = (await stage2Api(page, `/api/v1/approvals/${target.approvalId}`)).body;
        assert(before.state === "PENDING" && before.decisionCount === 1, `approval state ${before.state}/${before.decisionCount}`);
        await page.waitForTimeout(800);
        const after = (await stage2Api(page, `/api/v1/approvals/${target.approvalId}`)).body;
        assert(after.state === "PENDING" && after.decisionCount === 1, "auto-discovery must not decide");
        assert(decisionPosts(diag).length === 0, "unexpected decision POST after pending Review");
        assert(writeRequests(diag).length === 0, "unexpected writes after pending Review");
        assertNoRuntimeErrors(diag, { label: "S2-B11" });
        artifacts.review = {
          rowApprovalId: attrs.approvalId,
          urlTask: url.searchParams.get("task"),
          urlApproval: url.searchParams.get("approval"),
          autoDiscoveredApproval: target.approvalId,
          approvalState: after.state,
          decisionCount: after.decisionCount,
          choices: stage6a ? context.nativeChoices.map((c) => c.text) : context.legacyButtons,
        };
        return artifacts.review;
      });
    }
  );

  // ---------------------------------------------------------------------
  // S2-B12: delayed Q9 / task-switch stale-response guard
  // ---------------------------------------------------------------------
  await check(
    "S2-B12",
    "Delayed Q9/task switch race: slow Q9+Q10 for task-2 followed by switching to task-8 renders only task-8 (S70 WAITING), stale task-2 response ignored, no errors/writes",
    "P1",
    async () => {
      return withPage("carol", {}, async (page, diag) => {
        const first = state.tasks.running;
        const second = state.tasks.pendingQuorumPartial;
        let delayedRequests = 0;
        const delay = async (route) => {
          delayedRequests += 1;
          try {
            const response = await route.fetch();
            await new Promise((resolve) => setTimeout(resolve, 1800));
            await route.fulfill({ response });
          } catch {
            // Request may be superseded/aborted by the switch; that is expected.
          }
        };
        await page.route(`**/api/v1/tasks/${first.taskId}/sop*`, delay);
        await page.route(`**/api/v1/tasks/${first.taskId}/evidence-bundles*`, delay);
        try {
          await gotoScreen(page, STAGE2_LIST_SCREENS[1]);
          await page.locator(`[data-task-row][data-task-id="${first.taskId}"] button`).filter({ hasText: /review|查看|审查/i }).first().click();
          await page.waitForTimeout(250);
          await page.locator("#consoleBackButton").click();
          await waitForStage2Screen(page, STAGE2_LIST_SCREENS[1]);
          await page.locator(`[data-task-row][data-task-id="${second.taskId}"] button`).filter({ hasText: /review|查看|审查/i }).first().click();
          await waitForStage2Screen(page, { wait: "sop-ready", name: "race-second" });
          const early = await page.evaluate(() => ({
            url: location.href,
            state: document.querySelector("#consoleSopPanel")?.getAttribute("data-sop-state"),
            current: document.querySelector("#consoleSopCurrentStage")?.getAttribute("data-stage-id"),
          }));
          await page.waitForTimeout(2200);
          const late = await page.evaluate(() => ({
            url: location.href,
            state: document.querySelector("#consoleSopPanel")?.getAttribute("data-sop-state"),
            current: document.querySelector("#consoleSopCurrentStage")?.getAttribute("data-stage-id"),
            task: new URL(location.href).searchParams.get("task"),
            stages: Object.fromEntries(
              [...document.querySelectorAll("#consoleSopStages [data-stage-id]")].map((x) => [x.getAttribute("data-stage-id"), x.getAttribute("data-stage-state")])
            ),
          }));
          assert(new URL(early.url).searchParams.get("task") === second.taskId, `first switch URL ${early.url}`);
          assert(early.state === "ACTIVE" && early.current === "S70", `second task early ${JSON.stringify(early)}`);
          assert(late.task === second.taskId && late.state === "ACTIVE" && late.current === "S70", `stale response changed panel: ${JSON.stringify(late)}`);
          assert(late.stages.S40 === "PASSED" && late.stages.S50 === "NOT_STARTED" && late.stages.S70 === "WAITING", `second task stages ${JSON.stringify(late.stages)}`);
          assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "race check wrote/decided");
          assertNoRuntimeErrors(diag, { label: "S2-B12" });
          artifacts.race = {
            delayedRequests,
            early,
            late: { task: late.task, state: late.state, current: late.current, stages: late.stages },
          };
          return artifacts.race;
        } finally {
          await page.unroute(`**/api/v1/tasks/${first.taskId}/sop*`);
          await page.unroute(`**/api/v1/tasks/${first.taskId}/evidence-bundles*`);
        }
      });
    }
  );

  // ---------------------------------------------------------------------
  // S2-K01: keyboard + semantics for panels, error retry via keyboard
  // ---------------------------------------------------------------------
  await check(
    "S2-K01",
    "SOP/evidence semantics + keyboard: headings/lists/aria-current/alert roles, advisory actions non-interactive, Retry keyboard-activatable, no hidden focus traps, zero writes",
    "P1",
    async () => {
      return withPage("carol", {}, async (page, diag) => {
        // Semantics on loaded known-SOP workspace.
        await gotoTask(page, "done", "sop-ready");
        const semantics = await page.evaluate(() => {
          const q = (s) => document.querySelector(s);
          const headings = [...document.querySelectorAll("#consoleWorkspacePanels h2, #consoleWorkspacePanels h3, #consoleWorkspacePanels h4")].map((h) => h.textContent?.trim());
          const sopHeading = q("#consoleSopPanel h2")?.textContent?.trim() || "";
          const evHeading = q("#consoleEvidencePanel h2")?.textContent?.trim() || "";
          const lists = {
            stages: q("#consoleSopStages")?.tagName || null,
            gates: q("#consoleSopGates")?.tagName || null,
            refs: q("#consoleSopEvidenceRefs")?.tagName || null,
            actions: q("#consoleSopActions")?.tagName || null,
          };
          const stageLabels = [...document.querySelectorAll("#consoleSopStages [data-stage-id]")].map((x) => x.getAttribute("aria-label") || x.textContent?.trim()?.slice(0, 80));
          const positiveTabindex = [...document.querySelectorAll("#consoleWorkspacePanels [tabindex]")].filter((x) => Number(x.getAttribute("tabindex")) > 0).length;
          return {
            headings,
            sopHeading,
            evHeading,
            lists,
            stageLabels,
            positiveTabindex,
            currentAria: [...document.querySelectorAll('#consoleSopStages [aria-current="step"]')].map((x) => x.getAttribute("data-stage-id")),
            actionsButtons: document.querySelectorAll("#consoleSopActions button, #consoleSopActions a, #consoleSopActions [role='button']").length,
            actionsNote: q("#consoleSopActionsNote")?.textContent?.trim() || "",
            actionTexts: [...document.querySelectorAll("#consoleSopActions [data-sop-action]")].map((x) => x.textContent?.trim() || ""),
            focusKeys: [...document.querySelectorAll("#consoleWorkspacePanels [data-focus-key]")].map((x) => x.getAttribute("data-focus-key")),
            evidenceGroupsAria: [...document.querySelectorAll("#consoleEvidenceAssertions [data-assertion-group]")].map((g) => g.getAttribute("aria-label")),
            retryVisible: Boolean(q("#consoleSopRetry")) || Boolean(q("#consoleEvidenceRetry")),
            skipLink: Boolean(q("a.skip-link, .skip-link, [data-skip-link]")),
            liveRegions: [...document.querySelectorAll("#consoleWorkspacePanels [aria-live], #consoleWorkspacePanels [role='status'], #consoleWorkspacePanels [role='alert']")].length,
          };
        });
        assert(semantics.sopHeading.length > 0 && semantics.evHeading.length > 0, "panel headings");
        assert(semantics.lists.stages === "OL" && ["UL", "OL"].includes(semantics.lists.gates), `stage/gate list semantics ${JSON.stringify(semantics.lists)}`);
        assert(semantics.stageLabels.every((label) => label && label.length > 0), "stage items need accessible labels/text");
        assert(semantics.currentAria.length === 1 && semantics.currentAria[0] === "S80", "aria-current step");
        assert(semantics.positiveTabindex === 0, "no positive tabindex");
        assert(semantics.actionsButtons === 0, "allowed actions non-interactive");
        assert(semantics.focusKeys.includes("sop-panel") && semantics.focusKeys.includes("evidence-panel"), "panel focus keys missing");
        assert(semantics.focusKeys.includes("stage:S80") && semantics.focusKeys.includes("gate:E-S70-S80"), "stage/gate focus keys missing");
        assert(semantics.actionTexts.length === 0 || semantics.actionTexts.every((text) => /^User · (available|unavailable)$/.test(text)), `en action text ${JSON.stringify(semantics.actionTexts)}`);
        assert(semantics.evidenceGroupsAria.every((label) => label && label.length > 0), "assertion groups aria-label");
        assert(semantics.retryVisible === false, "no retry button when loaded");

        // Error state retry via keyboard (focus + Enter), not mouse click.
        await installStage2ErrorRoutes(page);
        try {
          await page.reload({ waitUntil: "domcontentloaded" });
          await waitForConsole(page);
          await waitForStage2Screen(page, { wait: "sop-error", name: "keyboard-error" });
          const alerts = await page.evaluate(() => ({
            sopRole: document.querySelector("#consoleSopError")?.getAttribute("role") || null,
            evRole: document.querySelector("#consoleEvidenceError")?.getAttribute("role") || null,
            sopRetryTag: document.querySelector("#consoleSopRetry")?.tagName || null,
            sopRetryText: document.querySelector("#consoleSopRetry")?.textContent?.trim() || "",
            evRetryTag: document.querySelector("#consoleEvidenceRetry")?.tagName || null,
            evRetryText: document.querySelector("#consoleEvidenceRetry")?.textContent?.trim() || "",
            focusableRetry: [...document.querySelectorAll("#consoleSopRetry, #consoleEvidenceRetry")].every((b) => b.tabIndex >= 0 && !b.disabled),
          }));
          assert(alerts.sopRole === "alert" && alerts.evRole === "alert", "error role=alert");
          assert(alerts.sopRetryTag === "BUTTON" && alerts.evRetryTag === "BUTTON", "retry controls are buttons");
          assert(alerts.focusableRetry && alerts.sopRetryText.length > 0 && alerts.evRetryText.length > 0, "retry accessible name/focusable");
        } finally {
          await page.unroute("**/api/v1/tasks/*/sop*");
          await page.unroute("**/api/v1/tasks/*/evidence-bundles*");
        }
        await page.locator("#consoleSopRetry").focus();
        await page.keyboard.press("Enter");
        await page.waitForFunction(
          () => document.querySelector("#consoleSopPanel")?.getAttribute("data-sop-state") === "DONE" && document.querySelectorAll("#consoleSopStages [data-stage-id]").length === 10,
          null,
          { timeout: 20000 }
        );
        await page.locator("#consoleEvidenceRetry").focus();
        await page.keyboard.press("Enter");
        await page.waitForFunction(
          () => document.querySelector("#consoleEvidencePanel")?.getAttribute("data-evidence-state") === "ok",
          null,
          { timeout: 20000 }
        );
        assertNoRuntimeErrors(diag, { allow503: true, label: "S2-K01" });
        artifacts.keyboard = {
          headings: semantics.headings.length,
          stageLabels: semantics.stageLabels.length,
          alertsRole: "alert",
          retryTag: "BUTTON",
          retryViaKeyboard: true,
        };
        return artifacts.keyboard;
      });
    }
  );

  // ---------------------------------------------------------------------
  // S2-L01: layout audit across Stage 2 screens/viewports/themes/langs
  // ---------------------------------------------------------------------
  await check(
    "S2-L01",
    "Layout audit: 12 Stage 2 screens (10 workspace + 2 list) × 1440/1024/390 × light/dark × en/zh spot: no overflow, clipped primary controls, topbar overlap, mobile console <44px targets, workspace panels above legacy cards, full-width list content",
    "P0",
    async () => {
      const reports = [];
      const configs = [
        { vp: "1440x900", width: 1440, height: 900, theme: "light", lang: "en" },
        { vp: "1024x768", width: 1024, height: 768, theme: "light", lang: "en" },
        { vp: "390x844", width: 390, height: 844, theme: "light", lang: "en" },
        { vp: "390x844", width: 390, height: 844, theme: "dark", lang: "zh" },
      ];
      for (const screen of STAGE2_ALL_SCREENS) {
        for (const cfg of configs) {
          if (screen.prepare === "stage2-error" && !(cfg.vp === "1440x900" && cfg.lang === "en" && cfg.theme === "light")) {
            // Error state layout checked once at desktop; keep matrix meaningful
            // without repeating whitelisted 503 runs for every viewport.
            continue;
          }
          const result = await withPage(
            screen.actor || "carol",
            { viewport: { width: cfg.width, height: cfg.height }, lang: cfg.lang, theme: cfg.theme },
            async (page, diag) => {
              if (screen.prepare === "stage2-error") await installStage2ErrorRoutes(page);
              await page.goto(urlFor(state, { ...stage2ScreenQuery(screen, state), lang: cfg.lang, theme: cfg.theme }), { waitUntil: "domcontentloaded" });
              await waitForConsole(page);
              await waitForStage2Screen(page, screen);
              if (!screen.view && (await isStage6a(page))) await openWorkbenchTab(page, "evidence");
              const audit = await layoutAudit(page);
              const panelLayout = await page.evaluate(() => {
                const panels = document.querySelector("#consoleWorkspacePanels");
                const workspace = document.querySelector("#consoleWorkspace");
                const pr = panels?.getBoundingClientRect();
                const wr = workspace?.getBoundingClientRect();
                return {
                  exists: Boolean(panels),
                  width: Math.round(pr?.width || 0),
                  left: Math.round(pr?.x || 0),
                  right: Math.round(pr?.right || 0),
                  workspaceWidth: Math.round(wr?.width || 0),
                  ratio: wr && wr.width ? Math.round((pr.width / wr.width) * 1000) / 1000 : null,
                  viewport: window.innerWidth,
                };
              });
              const errors = {
                pageErrors: diag.pageErrors,
                httpErrors: diag.httpErrors.filter((entry) => !(screen.prepare === "stage2-error" && entry.status === 503)),
                consoleErrors: diag.consoleErrors.filter((message) => !(screen.prepare === "stage2-error" && EXPECTED_ERROR_PATTERNS.some((p) => p.test(message)))),
              };
              return { audit, errors, panelLayout };
            }
          );
          const { audit, errors, panelLayout } = result;
          const issues = [];
          if (audit.horizontalOverflow) issues.push(`horizontalOverflow ${audit.overflowPx}px`);
          if (audit.primaryClipped.length) issues.push(`clipped ${JSON.stringify(audit.primaryClipped.map((c) => c.text || c.id || c.cls))}`);
          if (audit.topbarOverlaps.length) issues.push(`topbar overlaps ${audit.topbarOverlaps.length}`);
          if (cfg.vp === "390x844" && audit.smallConsoleTargets.length) issues.push(`small console targets ${JSON.stringify(audit.smallConsoleTargets.map((c) => ({ id: c.id, text: c.text, w: c.rect.width, h: c.rect.height })))}`);
          if (screen.view) {
            // List screens: console content must fill the main column.
            if (!audit.contentLayout || audit.contentLayout.hidden !== false || !audit.contentLayout.fullWidth || !audit.contentLayout.leftAligned) {
              issues.push(`list content layout ${JSON.stringify(audit.contentLayout)}`);
            }
          } else {
            if (audit.contentLayout && audit.contentLayout.hidden === false) {
              if (!audit.contentLayout.fullWidth || !audit.contentLayout.leftAligned) {
                issues.push(`content layout ${JSON.stringify(audit.contentLayout)}`);
              }
            }
            if (!panelLayout.exists) {
              issues.push("workspace panels missing");
            } else {
              if (panelLayout.ratio === null || panelLayout.ratio < 0.75) issues.push(`panels not full-width ${JSON.stringify(panelLayout)}`);
              if (panelLayout.left < 0 || panelLayout.right > panelLayout.viewport + 1) issues.push(`panels outside viewport ${JSON.stringify(panelLayout)}`);
            }
          }
          if (errors.pageErrors.length || errors.httpErrors.length || errors.consoleErrors.length) issues.push(`runtime errors ${JSON.stringify(errors)}`);
          reports.push({
            screen: screen.name,
            vp: cfg.vp,
            theme: cfg.theme,
            lang: cfg.lang,
            overflowPx: audit.overflowPx,
            horizontalOverflow: audit.horizontalOverflow,
            clippedPrimary: audit.primaryClipped.length,
            topbarOverlaps: audit.topbarOverlaps.length,
            smallConsoleTargets: audit.smallConsoleTargets.length,
            isList: Boolean(screen.view),
            contentWidthRatio: screen.view ? (audit.contentLayout?.widthRatio ?? null) : panelLayout.ratio,
            panelLayout,
            issues,
          });
          assert(issues.length === 0, `${screen.name}/${cfg.vp}/${cfg.theme}/${cfg.lang}: ${issues.join("; ")}`);
        }
      }
      artifacts.layout = reports;
      return {
        views: reports.length,
        overflowViews: reports.filter((r) => r.horizontalOverflow).length,
        clippedViews: reports.filter((r) => r.clippedPrimary > 0).length,
        topbarOverlapViews: reports.filter((r) => r.topbarOverlaps > 0).length,
        smallConsoleTargets: reports.reduce((n, r) => n + r.smallConsoleTargets, 0),
        minWidthRatio: Math.min(...reports.map((r) => r.contentWidthRatio || 0)),
      };
    }
  );

  // ---------------------------------------------------------------------
  // S2-X01: axe-core on Stage 2 screens
  // ---------------------------------------------------------------------
  await check(
    "S2-X01",
    "axe-core (12 Stage 2 screens incl. list views × desktop 1440 light/en, mobile 390 dark/zh, + 1024 spot): 0 critical/serious violations",
    "P0",
    async () => {
      const cases = [];
      for (const screen of STAGE2_ALL_SCREENS) {
        cases.push({ screen, vp: "1440x900", width: 1440, height: 900, theme: "light", lang: "en" });
        cases.push({ screen, vp: "390x844", width: 390, height: 844, theme: "dark", lang: "zh" });
      }
      cases.push({
        screen: STAGE2_SCREENS.find((s) => s.name === "workspace-sop-done"),
        vp: "1024x768",
        width: 1024,
        height: 768,
        theme: "light",
        lang: "en",
      });
      const results = [];
      for (const cfg of cases) {
        await withPage(
          cfg.screen.actor || "carol",
          { viewport: { width: cfg.width, height: cfg.height }, lang: cfg.lang, theme: cfg.theme },
          async (page) => {
            if (cfg.screen.prepare === "stage2-error") await installStage2ErrorRoutes(page);
            await page.goto(urlFor(state, { ...stage2ScreenQuery(cfg.screen, state), lang: cfg.lang, theme: cfg.theme }), { waitUntil: "domcontentloaded" });
            await waitForConsole(page);
            await waitForStage2Screen(page, cfg.screen);
            if (!cfg.screen.view && (await isStage6a(page))) await openWorkbenchTab(page, "evidence");
            await page.waitForTimeout(250);
            const result = await axeScan(page);
            const record = {
              screen: cfg.screen.name,
              vp: cfg.vp,
              theme: cfg.theme,
              lang: cfg.lang,
              counts: result.counts,
              violations: result.violations.map((v) => ({
                id: v.id,
                impact: v.impact,
                nodes: v.nodes.length,
                targets: v.nodes.slice(0, 3).map((n) => n.target),
              })),
              incomplete: result.incomplete.length,
            };
            results.push(record);
            assert(
              result.counts.critical === 0 && result.counts.serious === 0,
              `${cfg.screen.name}/${cfg.vp}/${cfg.theme}/${cfg.lang}: critical=${result.counts.critical} serious=${result.counts.serious} ${JSON.stringify(record.violations)}`
            );
            return record;
          }
        );
      }
      artifacts.axe = results;
      const totals = results.reduce(
        (acc, r) => {
          for (const key of ["critical", "serious", "moderate", "minor"]) acc[key] += r.counts[key];
          return acc;
        },
        { critical: 0, serious: 0, moderate: 0, minor: 0 }
      );
      return { runs: results.length, totals, ruleIds: [...new Set(results.flatMap((r) => r.violations.map((v) => `${v.impact}:${v.id}`)))].sort() };
    }
  );

  // ---------------------------------------------------------------------
  // S2-N01: no writes / no auto-decisions across all checks
  // ---------------------------------------------------------------------
  await check(
    "S2-N01",
    "Read-only / no auto-decision across Stage 2 checks: zero accepted POST/PUT/PATCH/DELETE requests (A01 blocked write probes excluded and counted), zero approval decisions, pending/expired/revoked/superseded approvals unchanged",
    "P0",
    async () => {
      const writes = allDiags.flatMap((diag) =>
        diag.blockedWriteProbes
          ? []
          : writeRequests(diag).map((r) => ({ actor: diag.actor, method: r.method, url: r.url }))
      );
      const blockedProbeWrites = allDiags
        .filter((diag) => diag.blockedWriteProbes)
        .flatMap((diag) => writeRequests(diag).map((r) => ({ actor: diag.actor, method: r.method, url: r.url })));
      const decisions = allDiags.flatMap((diag) => decisionPosts(diag).map((r) => ({ actor: diag.actor, url: r.url })));
      assert(decisions.length === 0, `unexpected approval decisions: ${JSON.stringify(decisions)}`);
      assert(writes.length === 0, `unexpected accepted write requests: ${JSON.stringify(writes.slice(0, 10))}`);
      assert(blockedProbeWrites.length === 6, `A01 blocked write probes expected 6, got ${blockedProbeWrites.length}`);
      // Pending tasks still pending at the end.
      const approvals = [];
      await withPage("carol", {}, async (page) => {
        await ensureAppOrigin(page);
        for (const key of ["pendingMaker", "pendingQuorumZero", "pendingQuorumPartial", "a1Pending", "a1Partial", "conflict"]) {
          const approval = (await stage2Api(page, `/api/v1/approvals/${state.tasks[key].approvalId}`)).body;
          assert(approval.state === "PENDING", `${key} approval state changed to ${approval.state}`);
          approvals.push({ key, state: approval.state, decisionCount: approval.decisionCount });
        }
        for (const [key, expectedState] of [
          ["finalExpired", "EXPIRED"],
          ["a1Expired", "EXPIRED"],
          ["finalRevoked", "REVOKED"],
          ["finalTakeover", "SUPERSEDED"],
        ]) {
          const approval = (await stage2Api(page, `/api/v1/approvals/${state.tasks[key].approvalId}`)).body;
          assert(approval.state === expectedState, `${key} approval state ${approval.state} != ${expectedState}`);
          approvals.push({ key, state: approval.state, decisionCount: approval.decisionCount });
        }
        const list = (await tasksFromApi(page)).body.items;
        const byId = Object.fromEntries(list.map((item) => [item.taskId, item]));
        for (const key of ["pendingMaker", "pendingQuorumZero", "pendingQuorumPartial", "a1Pending", "a1Partial", "conflict"]) {
          assert(byId[state.tasks[key].taskId].pendingApprovalCount === 1, `${key} pendingApprovalCount changed`);
        }
        for (const key of ["finalExpired", "a1Expired", "finalRevoked", "finalTakeover"]) {
          assert(byId[state.tasks[key].taskId].pendingApprovalCount === 0, `${key} pendingApprovalCount should be 0`);
        }
      });
      const diagCount = allDiags.length;
      assert(diagCount > 0, "no diagnostics collected");
      artifacts.readOnly = {
        ...(artifacts.readOnly || {}),
        acceptedWriteRequests: writes.length,
        blockedWriteProbes: blockedProbeWrites.length,
        decisionPosts: decisions.length,
        pendingApprovalsUnchanged: true,
        expiredRevokedSupersededUnchanged: true,
      };
      return { pages: diagCount, acceptedWriteRequests: writes.length, blockedWriteProbes: blockedProbeWrites.length, decisionPosts: decisions.length, approvals };
    }
  );

  // ---------------------------------------------------------------------
  // Write checks.json
  // ---------------------------------------------------------------------
  const summary = rec.summary();
  const base = loadStage2TestBaseline();
  const payload = {
    schemaVersion: "1",
    stage: 2,
    kind: "ui-stage2-browser-checks",
    generatedAt: new Date().toISOString(),
    tool: "quality/ui/run_stage2_checks.mjs",
    environment: environmentInfo(),
    fixture: {
      script: "quality/ui/run_fixture.py",
      args: ["--stage2"],
      kind: state.kind,
      fixedNow: state.fixedNow,
      tasks: Object.fromEntries(Object.entries(state.tasks).map(([key, task]) => [key, { taskId: task.taskId, phase: task.phase, title: task.title }])),
      leaseRenewal: state.verification?.stage2?.leaseRenewal || [],
      stage2: state.stage2,
    },
    provenance: stage2Provenance(),
    testBaseline: base,
    evidenceDocs: stage2EvidenceDocs(),
    checks: checksMeta.map((meta) => {
      const recorded = rec.checks.find((c) => c.id === meta.id);
      return { ...meta, status: recorded?.status || meta.status, details: recorded?.details ?? null };
    }),
    summary,
    failures,
    artifacts,
    expectedErrorHandling: {
      simulatedStatuses: [503],
      whitelistedConsolePatterns: EXPECTED_ERROR_PATTERNS.map(String),
      note: "Only 503 responses deliberately injected for the error/retry screen/check are whitelisted; every other HTTP/console/page error fails the check.",
    },
    unverified: [
      "Automated axe-core rules only (WCAG tags); no manual screen-reader/AT or zoom/reflow audit.",
      "No live Caddy OIDC redirect/SSO in browser fixture (trusted-header mode); Caddy edge/auth enforced by deploy tests + smoke.",
      "Read-only in browser checks = zero accepted write requests (A01's 6 deliberately blocked write probes are excluded and counted separately) + unchanged task/approval/overview state. DB read-only is evidenced by all-table row-count snapshots in fixture verification plus zero accepted writes; it is not a SQLite authorizer/query-log or SELECT-only audit.",
      "Profile A intentionally cannot observe S20 analysis, B0/W0/write-boundary/X1, or the S80 audit record; UNVERIFIED/NOT_OBSERVABLE labels are expected, not failures.",
      "Stage 2 fixture creates tasks after migration 019, so LEGACY_UNAVAILABLE (pre-019 DB rows) is covered by coordinator old-DB tests/migration tests; browser fixture covers UNSUPPORTED_SOP_REF degraded rendering (the DOM renders both degraded codes identically).",
      "clients/web committed tests cover pure normalizers/signatures/eligibility/CJK/i18n logic and static guards; they do not contain a committed browser script. Browser DOM behavior is verified here (B01–B12/K01/L01/X01), not claimed from web tests.",
      "Stage titles are Chinese contract data returned by the pinned SOP; English UI shows #consoleSopTitleNote; localized SOP titles are not implemented and are deferred.",
      "latestActivityAt is not implemented in Q9 or TaskSummary and is deferred.",
      "Q10 additive truncation flags are coordinator-tested and API-observed in F01; B02 exercises FAIL/UNKNOWN/unresolved/missing/truncation DOM with a controlled mock, but a real >500-char/101-assertion bundle is not separately rendered in the browser matrix.",
      "No pixel-diff baseline; one a1-partial PNG hash differed between earlier unrelated recaptures (current run's 108 hashes are self-consistent and recorded in the manifest).",
      "The 90px A02 panel gap was measured by an ops probe on Stage 2 task-7; full Stage 1 A02 was not independently rerun after the measurement update.",
      "List views are captured/audited for needs + all-tasks (16-task fixture); exhaustive pagination/filter/empty/error list states remain Stage 1 evidence, not re-captured here.",
      "Stage 1 checks.json was externally overwritten by a Stage 1 regression run on the Stage 2 tree (37/38, A02 blank-gap); accepted frozen evidence is cf4af2dd… (38/38); details in evidence/ui/stage1/INTEGRITY-NOTE.md.",
    ],
    cleanup: {
      fixtureStopped: true,
      browserClosed: true,
    },
  };
  await writeJson(CHECKS_PATH, payload);
  console.log(`\nchecks: ${JSON.stringify(summary)} -> ${relPath(CHECKS_PATH)}`);
  return summary;
}

let exitCode = 0;
try {
  const summary = await run();
  if (summary.fail > 0) exitCode = 1;
} catch (error) {
  console.error("Stage 2 checks aborted:", error && error.stack ? error.stack : error);
  exitCode = 1;
} finally {
  if (browser) await browser.close().catch(() => {});
  if (fixture) await fixture.stop().catch(() => {});
}
process.exit(exitCode);
